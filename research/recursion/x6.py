"""X6: how deep may a module call itself on each processor, and what does it cost to count the depth?

    python3 -I research/recursion/x6.py make <directory>
    python3 -I research/recursion/x6.py depth <runner> <directory> > depth/<target>.json
    python3 -I research/recursion/x6.py counts <runner> <directory> depth/*.json > counts.json
    python3 research/recursion/x6.py pairs <lab> <pairs>
    python3 -I research/recursion/x6.py ours <runner> <directory> <codecs> <pairs> > ours.json
    python3 -I research/recursion/x6.py slow <runner> <directory> <codecs> <pairs> > slow.json

`make` writes the seven modules that call themselves as often as their input says, each as it is and with the two
counts. It needs wasm-tools. `depth` needs nothing but the runner, and finds the deepest call that ends with `ok`.
`counts` says how high each count stands there.
<codecs> holds <name>/pack.wasm and unpack.wasm, <pairs> holds <name>/<pair>/old and new, which `pairs` copies from the work folder of
research/domain-study. `ours` finds the highest
count that our codecs reach, and `slow` runs them with and without the count, on macOS.
"""

import json
import re
import resource
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "runner"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fuel import codec_job, start, version

NO_LIMIT, ROUNDS, UPPER = 2**31 - 1, 21, 16  # the 6th and the 16th of 21 enclose the median in 97% of the cases
PAIRS = {
    "native": ("native/sharkdp_bat", "native/BurntSushi_ripgrep", "wheelnat/uuid-utils"),
    "android": ("apk/com.berdik.letmedowngrade", "apk/com.monstera.harbor", "apk/com.smartpack.packagemanager"),
    "weights": (
        "ai_step/EleutherAI_pythia-14m_step143000",
        "ai_step/HuggingFaceTB_SmolLM2-135M-intermediate-checkpoints_step-1680000",
        "ai_finetune/mistralai_Mistral-7B-Instruct-v0.1",
    ),
}
COUNTS = ("calls", "frames")  # one for each call; and the parameters and locals of the caller on top


def frame(many, kind, load, add):
    """A function $down that keeps `many` values of one kind across the call of itself."""
    names = [f"$v{i}" for i in range(many)]
    head = "".join(f"(local {n} {kind})" for n in names)
    fill = "".join(f"(local.set {n} {load(i)})" for i, n in enumerate(names))
    total = "".join(f"(global.set $sum ({add} (global.get $sum) (local.get {n})))" for n in names)
    return f"(func $down (param $n i32) {head} (if (i32.eqz (local.get $n)) (then (return))) {fill} CALL {total})"


def modules():
    word = lambda i: f"(i32.load (i32.const {4 * i}))"
    vector = lambda i: f"(v128.load (i32.const {16 * i}))"
    less = "(i32.sub (local.get $n) (i32.const 1))"
    call = f"(call $down {less})"
    names = [f"$p{i}" for i in range(60)]
    more = "".join(f"(param {n} i32)" for n in names)
    given = "".join(f"(local.get {n})" for n in names)
    values = "".join(word(i) for i in range(200))
    indirect = f"(call_indirect (type $t) {less} (i32.const 0))"
    stop = "(if (i32.eqz (local.get $n)) (then (return)))"
    sums = "".join(f"(global.set $sum (local.get {n}))" for n in names)
    passes = f"(func $down (param $n i32){more} {stop} (call $down {less}{given}) {sums})"
    holds = f"(func $down (param $n i32) {stop} {values} {call} {'(i32.add)' * 199} (global.set $sum))"
    out = {
        "one local": (frame(1, "i32", word, "i32.add").replace("CALL", call), "i32"),
        "200 locals": (frame(200, "i32", word, "i32.add").replace("CALL", call), "i32"),
        "100 vectors": (frame(100, "v128", vector, "i32x4.add").replace("CALL", call), "v128"),
        "60 parameters": (passes, "i32"),
        "200 operands": (holds, "i32"),
        "through a table": (
            "(type $t (func (param i32))) (table 1 1 funcref) (elem (i32.const 0) $down)"
            + frame(1, "i32", word, "i32.add").replace("CALL", indirect),
            "i32",
        ),
        "two in turn": (
            frame(1, "i32", word, "i32.add").replace("CALL", call.replace("$down", "$other"))
            + frame(50, "i32", word, "i32.add").replace("$down", "$other").replace("CALL", call),
            "i32",
        ),
    }
    zero = {"i32": "(i32.const 0)", "v128": "(v128.const i64x2 0 0)"}
    for name, (text, kind) in out.items():
        rest = "(i32.const 7)" * 60 if name == "60 parameters" else ""
        yield (
            name,
            f"""(module (import "nomon" "read" (func $read (param i32 i64 i32 i32) (result i32)))
            (memory (export "memory") 1) (global $sum (mut {kind}) {zero[kind]}) {text}
            (func (export "nomon_run") (result i32)
              (drop (call $read (i32.const 0) (i64.const 0) (i32.const 0) (i32.const 4)))
              (call $down (i32.load (i32.const 0)) {rest}) (i32.const 0)))""",
        )


def tool(*command, text=None):
    return subprocess.run(["wasm-tools", *command], input=text, capture_output=True, check=True).stdout


def counted(module: Path, count: str, limit: int) -> bytes:
    """The module with a global that every call of a function of its own raises, and a trap above `limit`."""
    lines = tool("print", str(module)).decode().splitlines()
    imports = sum(line.lstrip().startswith("(import") and "(func" in line for line in lines)
    depth = sum(line.startswith("  (global") for line in lines)
    out, price = [], 0
    for at, line in enumerate(lines):
        if line.startswith("  (func"):
            size = sum(len(m.split()) for m in re.findall(r"\(param ([^)]*)\)", line))
            size += sum(len(m.split()) for m in re.findall(r"\(local ([^)]*)\)", lines[at + 1]))
            price = 1 + size * (count == "frames")
        what = line.split()
        own = what and (what[0] == "call_indirect" or (what[0] == "call" and int(what[1]) >= imports))
        if own:
            up = f"global.get {depth} i32.const {price} i32.add global.set {depth}"
            out.append(f"{up} global.get {depth} i32.const {limit} i32.gt_u if unreachable end")
        out.append(line)
        if own:
            out.append(f"global.get {depth} i32.const {price} i32.sub global.set {depth}")
    # The list of globals ends before the first export, and a module has one: nomon_run.
    first = next(i for i, line in enumerate(out) if line.startswith("  (export"))
    out.insert(first, f"  (global (;{depth};) (mut i32) i32.const 0)")
    return tool("parse", "-", text="\n".join(out).encode())


def make(to: str) -> None:
    folder = Path(to)
    folder.mkdir(parents=True)
    for name, text in modules():
        plain = folder / f"{name}.wasm"
        plain.write_bytes(tool("strip", "--all", "-", text=tool("parse", "-", text=text.encode())))
        for count in COUNTS:
            (folder / f"{name}.{count}.wasm").write_bytes(counted(plain, count, NO_LIMIT))


def code(runner: str, kind: str, module: Path, inputs: list, new: Path, front: tuple = ()) -> dict:
    with tempfile.TemporaryDirectory() as work:
        job = codec_job(Path(work), runner, kind, module, inputs, new)
        (out := Path(work) / "out").mkdir()
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        answer = start(runner, job, out, front)
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        if front:  # processor time grows on a busy machine, the number of instructions hardly does
            answer["instructions"] = int(re.search(r"(\d+)  instructions retired", Path(front[-1]).read_text())[1])
        answer["cpu_us"] = round(1e6 * (after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime))
        if kind == "pack" and answer["code"] == "ok" and inputs[-1] == new:
            shutil.copy(out / "out", inputs[-1].parent / "patch")
        return answer


def greatest(fits, low: int, high: int) -> int:
    """The greatest number for which `fits` holds, if it holds up to there and `low` fits."""
    while high - low > 1:
        mid = (low + high) // 2
        low, high = (mid, high) if fits(mid) else (low, mid)
    return low


def depth(runner: str, directory: str) -> None:
    rows = {}
    with tempfile.TemporaryDirectory() as work:
        file, empty = Path(work) / "depth", Path(work) / "empty"
        empty.touch()

        def fits(module, n):
            file.write_bytes(n.to_bytes(4, "little"))
            answer = code(runner, "pack", module, [file, empty], file)
            if answer["code"] not in ("ok", "I_STACK"):
                sys.exit(f"{module}: {answer}")
            return answer["code"] == "ok"

        for module in sorted(Path(directory).glob("*.wasm")):
            rows[module.stem] = greatest(lambda n, m=module: fits(m, n), 1, 1 << 20)
    print(json.dumps({"version": version(runner), "deepest": rows}, indent=1))


def counts(runner: str, directory: str, *files: str) -> None:
    """How high each count stands at the deepest call of every machine. Two calls deeper always add the same, also where
    two functions take turns."""
    rows = []
    with tempfile.TemporaryDirectory() as work:
        file, empty, module = Path(work) / "depth", Path(work) / "empty", Path(work) / "counted.wasm"
        empty.touch()
        for name, _ in modules():
            for count in COUNTS:

                def ends(limit, name=name, count=count):
                    module.write_bytes(counted(Path(directory) / f"{name}.wasm", count, limit))
                    return code(runner, "pack", module, [file, empty], file)["code"] != "ok"

                at = []
                for n in (100, 101, 102):
                    file.write_bytes(n.to_bytes(4, "little"))
                    at.append(greatest(ends, 0, 1 << 16) + 1)
                row = {"module": name, "count": count}
                for path in files:
                    found = json.loads(Path(path).read_text())
                    deepest = found["deepest"][f"{name}.{count}"]
                    row[found["version"]["target"]] = at[deepest % 2] + (deepest // 2 - 50) * (at[2] - at[0])
                rows.append(row)
    print(json.dumps(rows, indent=1))


def pairs(lab: str, to: str) -> None:
    """The pairs as the runner gets them. Model weights are cut and wrapped as X11 did it."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from importlib import import_module

    cut = import_module("research.wasm-cost.weights.measure")
    for codec, names in PAIRS.items():
        for name in names:
            for end in ("old", "new"):
                data = (Path(lab) / "data" / f"{name}.{end}").read_bytes()
                if codec == "weights":
                    data = cut.tree({"f16" if "pythia" in name else "bf16": cut.middle(data)})
                for user in (codec, "template") if codec == "weights" else (codec,):
                    file = Path(to) / user / name.replace("/", "-") / end
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_bytes(data)


def trees(codecs: str, pairs: str):
    for codec in sorted(Path(codecs).iterdir()):
        yield codec, sorted(p for p in (Path(pairs) / codec.name).iterdir() if p.is_dir())


def jobs(folders):
    """(kind, inputs, new) for one codec; the patch of a pair is made by its packer before."""
    for folder in folders:
        old, new = folder / "old", folder / "new"
        yield "pack", [old, new], new
        yield "unpack", [old, folder / "patch"], new


def ours(runner: str, _: str, codecs: str, pairs: str) -> None:
    rows = {}
    for codec, folders in trees(codecs, pairs):
        for kind, inputs, new in jobs(folders):
            for count in COUNTS:
                module = Path(tempfile.gettempdir()) / f"x6-{codec.name}-{kind}.wasm"

                def fits(limit, m=module, c=count, k=kind, i=inputs, n=new, source=codec):
                    m.write_bytes(counted(source / f"{k}.wasm", c, limit))
                    return code(runner, k, m, i, n)["code"] != "ok"

                key = f"{codec.name} {kind}, {count}"
                if key not in rows or fits(rows[key]):  # `fits`: the limit is too low, so the job ends with a trap
                    rows[key] = greatest(fits, rows.get(key, 0), 1 << 16) + 1
                module.unlink()
    print(json.dumps(rows, indent=1))


def slow(runner: str, directory: str, codecs: str, pairs: str) -> None:
    rows, front = [], ("/usr/bin/time", "-l", "-o", str(Path(directory) / "time"))
    for codec, folders in trees(codecs, pairs):
        for kind in ("pack", "unpack"):
            plain, other = codec / f"{kind}.wasm", Path(directory) / f"{codec.name}-{kind}.wasm"
            other.write_bytes(counted(plain, "frames", NO_LIMIT))
            some = [(k, i, n) for k, i, n in jobs(folders) if k == kind]
            ratios, fuel, run_only, steps = [], [], [], []
            for turn in range(ROUNDS):
                total = {}
                for module in (plain, other) if turn % 2 else (other, plain):
                    answers = [code(runner, kind, module, i, n, front) for _, i, n in some]
                    if any(a["code"] != "ok" for a in answers):
                        sys.exit(f"{module}: {answers}")
                    total[module] = [
                        sum(int(a[key]) for a in answers) for key in ("cpu_us", "fuel", "run_ms", "instructions")
                    ]
                cpu, burnt, run, step = (b / a for a, b in zip(total[plain], total[other], strict=True))
                ratios.append(cpu)
                fuel.append(burnt)
                run_only.append(run)
                steps.append(step)
            rows.append(
                {
                    "codec": codec.name,
                    "kind": kind,
                    "pairs": [f.name for f in folders],
                    "plain_cpu_ms": total[plain][0] // 1000,
                    "ratios": ratios,
                    "median": statistics.median(ratios),
                    "interval": [sorted(ratios)[ROUNDS - UPPER], sorted(ratios)[UPPER - 1]],
                    "run_median": statistics.median(run_only),
                    "fuel": fuel[0],
                    "instructions": statistics.median(steps),
                }
            )
            print(rows[-1], file=sys.stderr, flush=True)
    print(json.dumps(rows, indent=1))


if __name__ == "__main__":
    {"make": make, "depth": depth, "counts": counts, "pairs": pairs, "ours": ours, "slow": slow}[sys.argv[1]](
        *sys.argv[2:]
    )
