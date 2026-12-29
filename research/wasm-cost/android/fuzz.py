"""Fuzz codecs/start/android under ASan + UBSan.

uv run --locked python research/wasm-cost/android/fuzz.py WORK SEED RUNS         damaged patches for the unpacker
uv run --locked python research/wasm-cost/android/fuzz.py WORK SEED RUNS --dex   damaged DEX files, which must come back
"""

import os
import random
import shutil
import signal
import struct
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CODEC = ROOT / "codecs/start/android"
NATIVE_SRC = ROOT / "codecs/start/native/src"
sys.path[:0] = [str(ROOT), str(CODEC)]

import test_codec

from spec import formats

SANITIZE = "-fsanitize=address,undefined -fno-sanitize-recover=undefined -g"
TRY_CODERS = "        if (raw.empty()) return;\n"
ENV = os.environ | {
    "ASAN_OPTIONS": "exitcode=99:allocator_may_return_null=1:detect_leaks=0:max_allocation_size_mb=1024",
    "UBSAN_OPTIONS": "exitcode=98:print_stacktrace=1",
}
EDGES = (0, 1, 0x7F, 0x80, 0xFF, 0x40, 0x20)
WORDS = (0, 1, 2, 28, 0x70, 0x78, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFC, 0xFFFFFFFF)
TWO_GIB = b"\xff\xff\xff\xff\x07"


def build(folder: Path, stored: bool) -> Path:
    shutil.copytree(CODEC, folder, ignore=shutil.ignore_patterns("build", "wasi-sdk", "hdiffpatch"), dirs_exist_ok=True)
    page = folder / "src/compress.h"
    if stored:
        assert page.read_text().count(TRY_CODERS) == 1
        page.write_text(page.read_text().replace(TRY_CODERS, "        return;\n"))
    command = [
        "make",
        "-j2",
        "-C",
        folder,
        "native",
        f"NATIVE={NATIVE_SRC}",
        f"CC=cc {SANITIZE}",
        f"CXX=c++ {SANITIZE}",
    ]
    subprocess.run(command, check=True, capture_output=True)
    return folder / "build"


def mutate(dice: random.Random, patch: bytes) -> bytes:
    out = bytearray(patch)
    for _ in range(dice.choice([1, 1, 1, 2, 3, 8])):
        if not out:
            break
        how, at, other = dice.randrange(7), dice.randrange(len(out)), dice.randrange(len(out))
        if how == 0:
            out[at] ^= 1 << dice.randrange(8)
        elif how == 1:
            out[at] = dice.choice(EDGES)
        elif how == 2:
            del out[at : at + dice.choice([1, 1, 2, 4, 16, 200])]
        elif how == 3:
            out[at:at] = bytes(dice.choice(EDGES) for _ in range(dice.choice([1, 2, 5])))
        elif how == 4:
            out[at : at + 5] = TWO_GIB
        elif how == 5:
            out[at] = dice.randrange(256)
        else:
            size = dice.choice([1, 4, 30])
            out[at : at + size], out[other : other + size] = out[other : other + size], out[at : at + size]
    return bytes(out)


def mutate_dex(dice: random.Random, dex: bytes) -> bytes:
    """Damages words of the header, entries of the map and the starts of sections, where counts and offsets stand."""
    at, entries = test_codec.map_entries(dex)
    if dice.randrange(4) == 0:
        dex = test_codec.with_empty_section(dex, dice.randrange(1, len(entries) - 1))
    out = bytearray(dex)
    for _ in range(dice.choice([0, 1, 1, 2, 3])):
        entry = dice.randrange(len(entries))
        _, _, count, start = entries[entry]
        how = dice.randrange(5)
        if how == 0:
            struct.pack_into("<I", out, dice.randrange(32, 112, 4), dice.choice([*WORDS, start, count]))
        elif how == 1:
            struct.pack_into(
                "<I", out, at + 4 + 12 * entry + dice.choice([4, 8]), dice.choice([*WORDS, start, count - 1])
            )
        elif how == 2:
            struct.pack_into("<H", out, at + 4 + 12 * entry, dice.choice(entries)[0])
        elif how == 3:  # some string ids point at any other place, of a string or not
            count, ids = struct.unpack_from("<II", out, 56)
            for i in dice.sample(range(count), dice.randrange(count)) if ids + 4 * count <= len(out) else ():
                other = struct.unpack_from("<I", out, ids + 4 * dice.randrange(count))[0]
                struct.pack_into("<I", out, ids + 4 * i, dice.choice([other, dice.randrange(len(out))]))
        else:
            struct.pack_into(
                "<I", out, min(start + 4 * dice.randrange(8), len(out) - 4), dice.choice([*WORDS, start, count])
            )
    return bytes(out)


def fuzz_dex(build: Path, work: Path, seed: str, runs: int) -> int:
    dice, ends, bad_count = random.Random(int(seed)), Counter(), 0
    files = [
        test_codec.build_single_dex(version, extra, class_count=2, methods_per_class=2)
        for version, extra in (("039", ()), ("039", ("!first",)), ("035", ()), ("040", ("!first", "zlast")))
    ]
    for run in range(runs):
        old, new = (formats.tree({"classes.dex": mutate_dex(dice, dice.choice(files))}) for _ in range(2))
        old = dice.choice([old, formats.tree({"classes.dex": dice.choice(files)})])
        (work / "old").write_bytes(old)
        (work / "new").write_bytes(new)
        end, said = run_one(build / "pack", work, "new", "patch", b"")
        if end == 0:
            as_dex = (work / "patch").read_bytes()[:1] == b"\0"
            end, said = run_one(build / "unpack", work, "patch", "out", new)
            end = ("came back" if as_dex else "stored") if end == "same tree" else f"unpack: {end}"
        ends[end] += 1
        if end not in ("came back", "stored"):
            bad_count += 1
            shutil.copy(work / "old", work / f"dex-{seed}-{run}.old")
            shutil.copy(work / "new", work / f"dex-{seed}-{run}.new")
            print(seed, run, end, said.strip().splitlines()[-1:], flush=True)
    print("dex seed", seed, dict(ends), flush=True)
    return 1 if bad_count else 0


def run_one(program: Path, work: Path, second: str, out: str, new: bytes) -> tuple[int | str, str]:
    limit = 'ulimit -S -t 30 && exec "$@"'
    cmd = ["/bin/sh", "-c", limit, "sh", str(program), str(work / "old"), str(work / second), str(work / out)]
    done = subprocess.run(cmd, check=False, env=ENV, capture_output=True)
    if done.returncode in (-signal.SIGXCPU, 128 + signal.SIGXCPU):
        return "too slow", ""
    err = done.stderr.decode(errors="replace")
    if done.returncode in (-signal.SIGABRT, 128 + signal.SIGABRT) and "AddressSanitizer: out-of-memory" in err:
        return "oom_refused", ""
    same = done.returncode == 0 and (work / out).read_bytes() == new
    return "same tree" if same else done.returncode, err[-300:]


def main(work_str: str, seed_str: str, runs_str: str, *mode: str) -> int:
    work = Path(work_str).resolve()
    work.mkdir(parents=True, exist_ok=True)
    as_it_is = build(work / "codec", False)
    if mode == ("--dex",):
        return fuzz_dex(as_it_is, work, seed_str, int(runs_str))
    stored = build(work / "stored", True)
    old, new = map(formats.tree, test_codec.CASES["apk_update"])
    (work / "old").write_bytes(old)
    (work / "new").write_bytes(new)
    patches = []
    for packer in (stored / "pack", as_it_is / "pack"):
        subprocess.run([packer, work / "old", work / "new", work / "patch"], check=True, env=ENV)
        patches.append((work / "patch").read_bytes())
    dice, ends = random.Random(int(seed_str)), Counter()
    bad_count = 0
    for run in range(int(runs_str)):
        patch = mutate(dice, dice.choice(patches if run % 4 else patches[:1]))
        (work / "patch").write_bytes(patch)
        end, said = run_one(as_it_is / "unpack", work, "patch", "out", new)
        ends[end] += 1
        if end not in (0, 1, "same tree", "too slow", "oom_refused"):
            bad_count += 1
            (work / f"patch-{seed_str}-{run}").write_bytes(patch)
            print(seed_str, run, end, said.strip().splitlines()[-1:], flush=True)
    print("seed", seed_str, dict(ends), flush=True)
    return 1 if bad_count else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
