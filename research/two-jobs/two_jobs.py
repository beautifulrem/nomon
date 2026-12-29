"""How much slower is a job while a second one runs beside it? One job alone and two at once, three times in turn.

    sed 's/i64.const FIXED/i64.const 60000000000/; s/i64.const PER_MIB/i64.const 0/' research/size/burn.wat > burn.wat
    wasm-tools parse burn.wat -o burn.wasm
    uv run python research/two-jobs/two_jobs.py RUNNER CODEC BURN OLD NEW WORK > native.jsonl

RUNNER is a release build of nomon-runner, CODEC the folder with pack.wasm and unpack.wasm of the start line, OLD and
NEW are the two trees of a task, and WORK is an empty folder. The machine should do nothing else.
"""

import json
import shutil
import sys
import tempfile
import time
from multiprocessing import get_context
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "recursion"))

from x6 import code


def one(job):
    start = time.monotonic()
    answer = code(*job)
    return {k: answer.get(k) for k in ("code", "compile_ms", "run_ms", "cpu_us")} | {
        "wall_ms": round(1000 * (time.monotonic() - start))
    }


def main(runner, codec, burn, old, new, work):
    codec, work = Path(codec), Path(work).resolve()
    for copy in "ab":  # each job has its own files, as in a round
        (work / copy).mkdir()
        shutil.copy(old, work / copy / "old")
        shutil.copy(new, work / copy / "new")
        (work / copy / "small").write_bytes(b"small")
    # name: (kind, module, input 0, input 1, the tree that must come back)
    kinds = {
        "burn": ("pack", Path(burn), "small", "small", "small"),
        "pack": ("pack", codec / "pack.wasm", "old", "new", "new"),
        "unpack": ("unpack", codec / "unpack.wasm", "old", "patch", "new"),
    }

    def job(name, copy):
        kind, module, first, second, tree = kinds[name]
        return runner, kind, module, [work / copy / first, work / copy / second], work / copy / tree

    with get_context("spawn").Pool(2) as pool:
        pool.map(one, [job("pack", copy) for copy in "ab"], 1)  # makes both patches, and is not counted
        for turn in range(3):
            for name in kinds:
                for count in (1, 2) if turn % 2 == 0 else (2, 1):
                    rows = pool.map(one, [job(name, copy) for copy in "ab"[:count]], 1)
                    print(json.dumps({"job": name, "at_once": count, "turn": turn, "rows": rows}), flush=True)


if __name__ == "__main__":
    tempfile.tempdir = sys.argv[6]
    main(*sys.argv[1:])
