"""The runner and the rest of the program exchange exactly the files of formats.md, section 8."""

import hashlib
import os
import subprocess
from pathlib import Path

import pytest

from spec.formats import digest, dump, load

RUNNER = Path(__file__).resolve().parent.parent / "runner"
PROGRAM = RUNNER / "target/debug/nomon-runner"  # built by `cargo build` in runner/
LIMIT = 100_000
HOUR = 3_600_000  # in milliseconds: no clock may end these jobs, however busy the machine is

# A module that writes nothing and returns a number: (memory (export "memory") 1), (func (export "nomon_run") …).
RETURNS = (
    "0061736d010000000105016000017f030201000503010001071602066d656d6f72790200096e6f6d6f6e5f72756e00000a06010400410{}0b"
)
NOTHING = hashlib.sha256(b"").hexdigest()


def named(folder: Path, file: str, data: bytes) -> dict:
    (folder / file).write_bytes(data)
    return {"file": file, "sha256": hashlib.sha256(data).hexdigest()}


# deploy/check.sh sets this variable, and its check `rust` has built the runner before this one runs. There a missing
# program is a failure. Only a bare `pytest` skips the test.
@pytest.mark.skipif(not PROGRAM.exists() and "NOMON_PINNED" not in os.environ, reason="run `cargo build` in runner/")
@pytest.mark.parametrize(
    ("kind", "returned", "expect", "code"),
    [
        ("check", 0, None, "ok"),
        ("pack", 0, None, "ok"),
        ("pack", 1, None, "X_TRAP"),
        ("unpack", 0, NOTHING, "ok"),
        ("unpack", 0, "ab" * 32, "X_HASH"),
    ],
)
def test_job_result_and_fuel_table_have_the_agreed_form(tmp_path, kind, returned, expect, code):
    table = (RUNNER / "fuel.json").read_bytes()
    load("fuel", table, LIMIT)
    job, out = tmp_path / "job", tmp_path / "out"
    job.mkdir()
    out.mkdir()
    value = {
        "expect": expect,
        "inputs": [] if kind == "check" else [named(job, "old", b"old"), named(job, "second", b"")],
        "kind": kind,
        "limits": {"compile_ms": HOUR, "fuel": "1000", "memory": 65_536, "output": 0, "wall_ms": HOUR},
        "module": named(job, "unpack.wasm", bytes.fromhex(RETURNS.format(returned))),
        "rules": digest("fuel", table),
        "v": 1,
    }
    (job / "job.json").write_bytes(dump("job", value))
    subprocess.run([PROGRAM, "run", job, out], check=False)
    assert load("result", (out / "result.json").read_bytes(), LIMIT)["code"] == code
