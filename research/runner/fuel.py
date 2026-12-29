"""X5 and SCO-05: the same jobs give the same code, output and fuel wherever and however fast they run.

    python3 -I research/runner/fuel.py pair <old> <new>
    python3 -I research/runner/fuel.py jobs <directory> <runner> [<codec directory> <old> <new>]...
    python3 -I research/runner/fuel.py run <directory> <runner> <times> [<command in front> ...] > <name>.csv
    python3 -I research/runner/fuel.py same <name>.csv ...

`pair` writes two trees that need no download. `jobs` collects what is run. The hostile modules come as the jobs that the tests of the runner left in
runner/target/tmp, so run `cargo nextest run` there first. Every codec directory holds pack.wasm and unpack.wasm
and is given one pair of trees: it packs the pair once, and the patch becomes the input of its unpack job.

`run` runs every job `times` times and prints one line for each run. The name of the runner says which fuel table
it has: one that ends in `-engine` has the table of Wasmtime itself.

`same` compares the files. Code, output and memory must be equal in all of them, and fuel in all that have the same
fuel table. A job that fails is compared by its code alone (`docs/engine.md`, section 3). Every file must hold the
same jobs, and at least one: a file that is empty or cut short is no agreement. Exit code 1 if not.
"""

import csv
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LEFT_BY_TESTS = ROOT / "runner/target/tmp"
COLUMNS = ("target", "wasmtime", "table", "job", "code", "fuel", "sha256", "size", "memory", "ms")
GUEST = 1 << 30


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def version(runner: str) -> dict:
    return json.loads(subprocess.run([runner, "version"], capture_output=True, check=True).stdout)


def start(runner: str, job: Path, out: Path, front: tuple[str, ...] = ()) -> dict:
    """Runs one job. Every code has an exit status below 2; anything else is no result."""
    exit_ = subprocess.run([*front, runner, "run", job, out], capture_output=True, text=True, check=False)
    if exit_.returncode > 1:
        sys.exit(f"{job}: exit {exit_.returncode}\n{exit_.stderr}")
    return json.loads((out / "result.json").read_bytes())


def codec_job(to: Path, runner: str, kind: str, module: Path, inputs: list[Path], new: Path) -> Path:
    job = to / "job"
    job.mkdir(parents=True)
    shutil.copy(module, job / "codec.wasm")
    names = ["old", "second"]
    for name, source in zip(names, inputs, strict=True):
        shutil.copy(source, job / name)
    value = {
        "expect": sha256(new) if kind == "unpack" else None,
        "inputs": [{"file": name, "sha256": sha256(job / name)} for name in names],
        "kind": kind,
        "limits": {
            "compile_ms": 600_000,
            "fuel": str(10**13),
            "memory": GUEST,
            "output": new.stat().st_size,
            "wall_ms": 3_600_000,
        },
        "module": {"file": "codec.wasm", "sha256": sha256(module)},
        "rules": version(runner)["fuel"],
        "v": 1,
    }
    (job / "job.json").write_text(json.dumps(value, sort_keys=True, separators=(",", ":")))
    return job


def jobs(to: str, runner: str, *codecs: str) -> None:
    left = sorted(LEFT_BY_TESTS.glob("hostile_*/job"))
    if not left:
        sys.exit(f"no jobs in {LEFT_BY_TESTS}: run the tests of the runner first")
    for job in left:
        shutil.copytree(job, Path(to, job.parent.name, "job"))
    for codec, old, new in zip(codecs[0::3], codecs[1::3], codecs[2::3], strict=True):
        name = f"{Path(codec).name}_{Path(new).name.replace('.', '_')}"
        pack = codec_job(
            Path(to, f"{name}_pack"), runner, "pack", Path(codec, "pack.wasm"), [Path(old), Path(new)], Path(new)
        )
        with tempfile.TemporaryDirectory() as out:
            result = start(runner, pack, Path(out))
            if result["code"] != "ok":
                sys.exit(f"{name}: packing ends with {result['code']}")
            patch = Path(out, "out")
            codec_job(
                Path(to, f"{name}_unpack"), runner, "unpack", Path(codec, "unpack.wasm"), [Path(old), patch], Path(new)
            )
    print(f"{len(list(Path(to).iterdir()))} jobs in {to}")


def run(directory: str, runner: str, times: str, *front: str) -> None:
    build = version(runner)
    table = "engine" if Path(runner).name.endswith("-engine") else "ours"
    rows = csv.writer(sys.stdout, lineterminator="\n")
    print(
        f"# rules.toml {hashlib.sha256((ROOT / 'rules.toml').read_bytes()).hexdigest()[:16]}, {' '.join(front) or 'as it is'}"
    )
    rows.writerow(COLUMNS)
    for job in sorted(Path(directory).glob("*/job")):
        for _ in range(int(times)):
            with tempfile.TemporaryDirectory() as out:
                result = start(runner, job, Path(out), front)
            output = result["output"] or {"sha256": None, "size": None}
            ms = (result["compile_ms"] or 0) + (result["run_ms"] or 0)
            found = (result["code"], result["fuel"], output["sha256"], output["size"], result["memory"], ms)
            rows.writerow((build["target"], build["wasmtime"], table, job.parent.name, *found))
            sys.stdout.flush()


def answers(files: tuple[str, ...]) -> tuple[dict, list[str]]:
    """What is compared -> job -> the answers, each with its file; and the files that hold other jobs than the first.

    Prints one line for each file.
    """
    seen, first, other = defaultdict(lambda: defaultdict(set)), None, []
    for file in files:
        lines = Path(file).read_text().splitlines()
        rows = list(csv.DictReader(line for line in lines if not line.startswith("#")))
        jobs_, ms = {row["job"] for row in rows}, sum(int(row["ms"]) for row in rows)
        print(f"{file}: {len(rows)} runs of {len(jobs_)} jobs in {ms} ms")
        first = jobs_ if first is None else first
        if not jobs_ or jobs_ != first:
            other.append(f"OTHER JOBS in {file}: {sorted(jobs_ ^ first) or 'none at all'}")
        for row in rows:
            seen["output"][row["job"]].add((row["code"], row["sha256"], row["size"], row["memory"], file))
            seen[f"fuel with the table of {row['table']}"][row["job"]].add((row["fuel"], file))
    return seen, other


def same(*files: str) -> None:
    seen, differences = answers(files)
    differences += [
        f"DIFFERENT {what}, {job}: {sorted(found)}"
        for what, jobs_ in sorted(seen.items())
        for job, found in sorted(jobs_.items())
        if len({answer[:-1] for answer in found}) > 1
    ]
    print(*differences, f"{len(differences)} differences", sep="\n")
    sys.exit(1 if differences or not files else 0)


def pair(old: str, new: str) -> None:
    """Two trees for a codec to work on: bytes without any order and text, with changes of each kind."""
    sys.path.insert(0, str(ROOT))
    from spec.formats import tree

    def noise(seed: str, size: int) -> bytes:
        return b"".join(hashlib.sha256(f"{seed}:{block}".encode()).digest() for block in range(size // 32))

    tool, text = noise("tool", 1 << 20), b"".join(b"line %d of a text\n" % (line * line) for line in range(40_000))
    files = {"bin/tool": tool, "lib/data": noise("data", 1 << 18), "share/words.txt": text}
    Path(old).write_bytes(tree(files))
    moved = tool[:500_000] + noise("more", 4_096) + tool[600_000:]
    changed = {"bin/tool": moved, "share/new.txt": b"a new file\n" * 1_000, "share/words.txt": text[100_000:]}
    Path(new).write_bytes(tree(changed))


if __name__ == "__main__":
    {"jobs": jobs, "pair": pair, "run": run, "same": same}[sys.argv[1]](*sys.argv[2:])
