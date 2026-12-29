"""Stage 3, measure: every size of results/sizes.jsonl and results/dex.jsonl, measured again.

Which pair was measured with which method is a fact of 2026-12-23: five scripts ran by hand, some with a time limit,
some until the day ended. So the list of cells is read from the two result files, and no number is. A cell that
fails is written as null and the stage fails; an old number never stays in its place.

Everything that could differ from run to run is named: the threads of each tool, an empty environment, and the
names of files in a folder tree. Times go to seconds.csv in the cache, which nothing compares.
"""

import concurrent.futures
import filecmp
import json
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

import dex
import numpy as np
import tools
from fetch import PAIRS, SIDES, confined_file, files, fingerprint, lines, tree

HERE = Path(__file__).resolve().parent
SIZES = HERE / "results/sizes.jsonl"
DEX = HERE / "results/dex.jsonl"
MIB = 1 << 20
SAMPLE = 8 * MIB  # of a pair of numbers, from its middle
NUMERIC = ("ai_finetune", "ai_step", "scifloat")
OURS = ("g1", "g2", "g3", "x")
LIMIT = 4 * 3600  # seconds for one program, against a hang; 2026-12-23 allowed 280 to 900
# The first panel of 2026-12-23 changed while it ran, and no copy of its first version is left. That version packed
# transforms of software at level 19, and had no rule for large pairs yet. The second panel packed the transforms of
# 16 bits again at level 15 where it got to before the day ended: not at these two kinds and three pairs. It never
# packed those of 32 bits.
EARLY_KINDS = ("deb", "wheel")
EARLY_PAIRS = (
    ("firmware", "bcm53xx_generic_meraki_mr26"),
    ("firmware", "lantiq_xrx200_arcadyan_vgv7510kw22-nor"),
    ("firmware", "qualcommax_ipq807x_aliyun_ap8220"),
)


@dataclass
class Bench:
    """What one pair is measured on: the programs, an empty folder, a clock, and a list of what went wrong."""

    bin: Path
    folder: Path
    seconds: dict[str, float] = field(default_factory=dict)
    failed: list[str] = field(default_factory=list)

    def run(self, clock: str, *command: object) -> int:
        """Run one program, whose last argument is the file that it writes. The size of that file."""
        start = time.monotonic()
        kept = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}  # for `cell`, if the program fails
        # Without an environment: zstd and xdelta3 would take options from one.
        subprocess.run([str(c) for c in command], check=True, env={}, timeout=LIMIT, **kept)
        self.seconds[clock] = round(time.monotonic() - start, 2)
        return Path(str(command[-1])).stat().st_size

    def cell(self, method: str, measure: Callable[[], int]) -> int | None:
        try:
            return measure()
        except (subprocess.SubprocessError, OSError, ValueError) as e:
            # The ends: a command with long paths comes before the exit code, and a program's progress before its error.
            said = (getattr(e, "output", None) or b"").decode(errors="replace").strip()
            self.failed.append(f"{method}: {type(e).__name__}: {str(e)[-150:]} {said[-150:]}".rstrip())
            return None

    def general(self, method: str, old: Path, new: Path, level: str, window: int) -> int:
        """zstd, xdelta3 or bsdiff with the options of 2026-12-23, and one thread, which was the default then."""
        out = self.folder / "packed"
        zstd = [self.bin / "zstd", "-q", "-f", "-T1", level]
        commands = {
            "zstd_full": [*zstd, "--long=27", new, "-o", out],
            "zstd_patch": [*zstd, "--long=31", f"--patch-from={old}", new, "-o", out],
            "xdelta3": [self.bin / "xdelta3", "-e", "-9", "-S", "lzma", "-f", "-B", window, "-s", old, new, out],
            "bsdiff": [self.bin / "bsdiff", old, new, out],
        }
        return self.run(method, *commands[method])

    def hdiff(self, clock: str, old: Path, new: Path) -> int:
        """HDiffPatch. Its patch depends on its threads, so the 4 that were its default are named."""
        options = ["-f", "-SD", "-p-4", "-m-4", "-c-lzma2-9-64m"]
        return self.run(clock, self.bin / "hdiffz", *options, old, new, self.folder / "packed")

    def packed(self, method: str, level: str, data: bytes) -> int:
        """Bytes that a transform made, packed by zstd alone."""
        plain = self.folder / "plain"
        plain.write_bytes(data)
        return self.run(method, self.bin / "zstd", "-q", "-f", "-T1", level, plain, "-o", self.folder / "packed")

    def engine(self, name: str) -> int:
        """A patch of one of our engines from the folder `old` to the folder `new`. It counts only if it restores."""
        old, new, patch, back = (self.folder / n for n in ("old", "new", f"{name}.patch", f"{name}.back"))
        size = self.run(name, self.bin / f"{name}pack", old, new, patch)
        back.mkdir()
        self.run(f"{name}_unpack", self.bin / f"{name}unpack", old, patch, back)
        if not same(new, back):
            raise ValueError("the patch does not restore the new files")
        return size


def same(a: Path, b: Path) -> bool:
    in_a = sorted(p.relative_to(a) for p in a.rglob("*") if p.is_file())
    in_b = sorted(p.relative_to(b) for p in b.rglob("*") if p.is_file())
    return in_a == in_b and all(filecmp.cmp(a / f, b / f, shallow=False) for f in in_a)


# --- Transforms of numbers: the new values given the old ones at the same place ---


def plane(a: np.ndarray, width: int) -> bytes:
    """The first byte of every value, then the second, and so on."""
    return a.view(np.uint8).reshape(-1, width).T.tobytes()


def zigzag(d: np.ndarray, bits: int) -> np.ndarray:
    d = d.astype(f"<i{bits // 8}")
    return ((d << 1) ^ (d >> (bits - 1))).astype(f"<u{bits // 8}")


def ordered(u: np.ndarray, bits: int) -> np.ndarray:
    """The bit patterns of floats as whole numbers in the order of the floats."""
    sign = np.dtype(f"<u{bits // 8}").type(1 << (bits - 1))
    return np.where(u & sign, ~u, u | sign)


def transform(kind: str, old: bytes, new: bytes) -> bytes:
    """`xor`, or `ulp` (steps from one float to the other), at 2 or 4 bytes a value. A tail without partner stays."""
    width = int(kind[3])
    whole = min(len(old), len(new)) // width * width
    a, b = (np.frombuffer(x[:whole], dtype=f"<u{width}") for x in (old, new))
    if kind.startswith("xor"):
        rest = a ^ b
    else:
        rest = zigzag(ordered(b, width * 8) - ordered(a, width * 8), width * 8)
    return plane(rest, width) + new[whole:]


# --- One pair ---


def software(bench: Bench, pair: dict, old: Path, new: Path, methods: list[str]) -> dict:
    size = max(pair["old_bytes"], pair["new_bytes"])
    # Level 12 from 60 MiB on. Not for firmware: its four pairs of that size are of the first version, at level 19.
    level = "-19" if size < 60 * MIB or pair["domain"] == "firmware" else "-12"
    early = pair["domain"] in EARLY_KINDS or (pair["domain"], pair["family"]) in EARLY_PAIRS
    o, n = old.read_bytes(), new.read_bytes()
    if set(methods) & set(OURS):
        tree(o, bench.folder / "old")
        tree(n, bench.folder / "new")

    def measure(method: str) -> int:
        if method in OURS:
            return bench.engine(method)
        if method[:3] in ("xor", "ulp"):
            return bench.packed(method, "-19" if early or method[3] == "4" else "-15", transform(method, o, n))
        if method == "hdiff":
            return bench.hdiff(method, old, new)
        return bench.general(method, old, new, level, max(64 * MIB, size))

    sizes = {method: bench.cell(method, partial(measure, method)) for method in methods if method != "dex_aware"}
    return {"shipped": pair["shipped"], "size": sizes}


def numeric(bench: Bench, pair: dict, old: Path, new: Path, methods: list[str]) -> dict:
    """The middle 8 MiB of both files: general tools, and transforms at the width of the values."""
    o, n = old.read_bytes(), new.read_bytes()
    start = max(0, min(len(o), len(n)) // 2 - SAMPLE // 2) // 8 * 8
    o, n = o[start : start + SAMPLE], n[start : start + SAMPLE]
    width = 4 if pair.get("dtype") == ["F32"] else 2  # so arrays of weather count as 16 bits, as on 2026-12-23
    whole = min(len(o), len(n)) // width * width
    a, b = (np.frombuffer(x[:whole], f"<u{width}") for x in (o, n))
    for name, data in (("old", o), ("new", n)):
        (bench.folder / name).mkdir()
        (bench.folder / name / "w.bin").write_bytes(data)
    old, new = bench.folder / "old/w.bin", bench.folder / "new/w.bin"
    cells = {
        "hdiff": lambda: bench.hdiff("hdiff", old, new),
        "planes_full": lambda: bench.packed("planes_full", "-12", plane(b, width)),
        "xor2": lambda: bench.packed("xor2", "-12", transform(f"xor{width}", o, n)),
        "ulp2": lambda: bench.packed("ulp2", "-12", transform(f"ulp{width}", o, n)),
        "g2": lambda: bench.engine("g2"),
    }
    sizes = {}
    for method in methods:
        sizes[method] = bench.cell(method, cells.get(method) or partial(bench.general, method, old, new, "-12", 0))
    changed = round(float((a != b).mean()), 4)
    return {"shipped": len(n), "changed": changed, "dtype": pair.get("dtype"), "size": sizes}


def no_bytecode(pair: dict) -> dict:
    """The line of dex.jsonl of a pair that could not be measured: no number of 2026-12-23 stays in it."""
    nothing = dict.fromkeys(("dex_bytes", "raw", "dex_aware", "rest"))
    return {"family": pair["family"], "shipped": pair["shipped"], **nothing}


def bytecode(bench: Bench, pair: dict, old: Path, new: Path) -> dict:
    """The line of dex.jsonl: HDiffPatch on Android bytecode as it is, on the rewrite of dex.py, and on the rest."""
    found = dex.runs(*(dict(files(path.read_bytes())) for path in (old, new)))
    if found is None:
        bench.failed.append("dex: one side has no bytecode")
        return no_bytecode(pair)
    row = {"family": pair["family"], "dex_bytes": len(found["raw"][1]), "shipped": pair["shipped"]}
    sides = [bench.folder / f"dex.{side}" for side in SIDES]
    for name, runs in found.items():
        for path, data in zip(sides, runs, strict=True):
            path.write_bytes(data)
        row[name] = bench.cell(name, partial(bench.hdiff, f"dex_{name}", *sides))
    return row


def one(
    cache: Path, pair: dict, methods: list[str] | None, with_bytecode: bool, data_root: Path
) -> tuple[dict | None, dict | None, Bench]:
    """One pair: its line of sizes.jsonl, its line of dex.jsonl, and the bench with times and failures."""
    kind, family = pair["domain"], pair["family"]
    old, new = (data_root / kind / f"{family}.{side}" for side in SIDES)
    with tempfile.TemporaryDirectory(dir=cache / "tmp") as folder:
        bench = Bench(cache / "tools/bin", Path(folder))
        if not (confined_file(old, data_root) and confined_file(new, data_root)):
            bench.failed.append("cached file is missing, a symlink, or outside the authorized data root")
            row = {"kind": kind, "family": family, "size": dict.fromkeys(methods)} if methods else None
            return row, no_bytecode(pair) if with_bytecode else None, bench
        pins = [(pair[f"{side}_bytes"], pair[f"{side}_sha256"]) for side in SIDES]
        if [fingerprint(old), fingerprint(new)] != pins:
            bench.failed.append("the cache has not the pinned files of this pair")
            row = {"kind": kind, "family": family, "size": dict.fromkeys(methods)} if methods else None
            return row, no_bytecode(pair) if with_bytecode else None, bench
        code = bytecode(bench, pair, old, new) if with_bytecode else None
        if not methods:
            return None, code, bench
        row = (numeric if kind in NUMERIC else software)(bench, pair, old, new, methods)
        if "dex_aware" in methods:  # the whole app: bytecode after the rewrite, and all other files
            parts = [code[name] for name in ("dex_aware", "rest")] if code else [None]
            row["size"]["dex_aware"] = None if None in parts else sum(parts)
        return {"kind": kind, "family": family, **row}, code, bench


def write(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows))


def keep_times(cache: Path, done: dict) -> None:
    """Seconds of the last run of every program on every pair. Of this machine at this hour: not a result."""
    path, times = cache / "seconds.csv", {}
    if path.exists():
        times = {tuple(line.split(",")[:3]): line.split(",")[3] for line in path.read_text().splitlines()[1:]}
    for (kind, family), (_, _, bench) in done.items():
        times |= {(kind, family, name): str(seconds) for name, seconds in bench.seconds.items()}
    body = "".join(",".join([*key, value]) + "\n" for key, value in sorted(times.items()))
    path.write_text("kind,family,program,seconds\n" + body)


def run(
    cache: Path,
    wanted: set[tuple[str, str]] | None,
    jobs: int,
    *,
    cross_platform: bool = False,
    out_dir: Path | None = None,
    data_dir: Path | None = None,
) -> bool:
    """Measure the wanted pairs again and write both result files. Lines of other pairs stay as they are."""
    stamp = tools.read_stamp(cache / "tools/bin")
    if stamp is None:
        print("measure: tools are missing or do not match built.json; run tools first", file=sys.stderr)
        return False
    if not cross_platform and not tools.is_reference(stamp):
        ref = tools.reference()
        print(
            f"measure: host toolchain ({stamp.get('os')} {stamp.get('machine')}, {stamp.get('cc')}) is not the "
            f"byte-exact reference ({ref['os']} {ref['machine']}, {ref['compiler_prefix']}*); pass --cross-platform "
            "to write measurements to a separate output directory without overwriting committed results/",
            file=sys.stderr,
        )
        return False
    if cross_platform and (out_dir is None or out_dir.resolve() == SIZES.parent.resolve()):
        print(
            "measure: --cross-platform requires an explicit out_dir separate from committed results/",
            file=sys.stderr,
        )
        return False
    pairs = {(p["domain"], p["family"]): p for p in lines(PAIRS)}
    rows, code = lines(SIZES), lines(DEX)
    plan = {(row["kind"], row["family"]): [list(row["size"]), False] for row in rows}
    for row in code:
        plan.setdefault(("apk", row["family"]), [None, False])[1] = True
    if wanted is not None:
        if not wanted:
            print("measure: empty pair selection", file=sys.stderr)
            return False
        if unknown := sorted(f"{k}/{f}" for k, f in wanted - set(pairs)):
            print("measure: unknown pairs: " + ", ".join(unknown), file=sys.stderr)
            return False
        if fetch_only := sorted(f"{k}/{f}" for k, f in wanted - set(plan)):
            print(f"measure: skipping {len(fetch_only)} fetch-only pair(s): {', '.join(fetch_only)}")
    todo = [key for key in sorted(plan) if wanted is None or key in wanted]
    if wanted is not None and not todo:
        print("measure: no measurable pairs in selection", file=sys.stderr)
        return False
    data_root = data_dir.resolve() if data_dir is not None else cache / "data"
    (cache / "tmp").mkdir(parents=True, exist_ok=True)
    done = {}
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        for key, result in zip(
            todo, pool.map(lambda key: one(cache, pairs[key], *plan[key], data_root), todo), strict=True
        ):
            done[key] = result
            failed = "".join(f"\n  failed {reason}" for reason in result[2].failed)
            print(f"measured {key[0]}/{key[1]} in {sum(result[2].seconds.values()):.0f} s{failed}", flush=True)
    target_sizes, target_dex = SIZES, DEX
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        target_sizes, target_dex = out_dir / "sizes.jsonl", out_dir / "dex.jsonl"
    write(target_sizes, [done[key][0] if (key := (row["kind"], row["family"])) in done else row for row in rows])
    fresh = {key[1]: result[1] for key, result in done.items() if result[1]}
    write(target_dex, [fresh.get(row["family"], row) for row in code])
    keep_times(cache, done)
    failures = sum(len(result[2].failed) for result in done.values())
    print(f"measure: {len(done)} pairs, {failures} failures")
    return not failures
