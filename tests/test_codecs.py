"""What the codecs do as Wasm inside the runner: fuel of the start line's unpacker, and sample heap growth.

The tests in codecs/ show that every patch gives a tree or an error on a computer. They cannot see Wasm fuel or the Wasm
allocator: an unpacker that looks ahead at every calm stretch and reads what it finds passes them all and runs out of
fuel here, and a broken realloc in codecs/guest/src/heap.rs corrupts the sample module here.
"""

import csv
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from nomon.bundle import WASM, build
from spec.formats import digest, dump, tree
from tests.test_runner import PROGRAM, RUNNER, named

ROOT = Path(__file__).resolve().parent.parent
NUMBERS = 1 << 20
HOUR = 3_600_000  # in milliseconds: no clock may end these jobs, however busy the machine is
# deploy/check.sh sets NOMON_PINNED and runs `rust` before `pytest`, so a missing runner fails the gate instead of
# skipping these tests. Only a bare local `pytest` without a built runner may skip.
NEEDS_RUNNER = pytest.mark.skipif(
    not PROGRAM.exists() and "NOMON_PINNED" not in os.environ,
    reason="run `cargo build` in runner/ first",
)


def run(work: Path, kind: str, module: Path, old: bytes, second: bytes, new: bytes, fuel: int) -> dict:
    """One job of the runner (docs/formats.md, section 8). Returns its result, with the output if there is one."""
    assert PROGRAM.exists(), f"missing {PROGRAM}: run `cargo build` in runner/ first"
    job, out = work / "job", work / "out"
    job.mkdir(exist_ok=True)
    out.mkdir(exist_ok=True)
    value = {
        "expect": hashlib.sha256(new).hexdigest() if kind == "unpack" else None,
        "inputs": [named(job, "old", old), named(job, "second", second)],
        "kind": kind,
        "limits": {"compile_ms": HOUR, "fuel": str(fuel), "memory": 1 << 30, "output": len(new), "wall_ms": HOUR},
        "module": named(job, "module", module.read_bytes()),
        "rules": digest("fuel", (RUNNER / "fuel.json").read_bytes()),
        "v": 1,
    }
    (job / "job.json").write_bytes(dump("job", value))
    (out / "result.json").unlink(missing_ok=True)
    done = subprocess.run([PROGRAM, "run", job, out], check=False, capture_output=True, text=True)
    assert done.returncode in (0, 1), done.stderr
    result = json.loads((out / "result.json").read_text())
    return result | {"out": (out / "out").read_bytes() if result["code"] == "ok" else b""}


def test_the_gate_never_skips_the_runner_checks(monkeypatch, tmp_path):
    script = (ROOT / "deploy/check.sh").read_text()
    checks = next(line for line in script.splitlines() if line.startswith("CHECKS=("))
    assert checks.index("rust") < checks.index("pytest")
    missing = tmp_path / "missing-runner"
    monkeypatch.setattr(sys.modules[__name__], "PROGRAM", missing)
    module = tmp_path / "empty.wasm"
    module.write_bytes(b"\0asm")
    with pytest.raises(AssertionError, match="missing"):
        run(tmp_path, "pack", module, b"", b"", b"", 1000)


def test_the_start_line_for_weights_is_built_to_the_recorded_bytes():
    """`nomon score` takes these hashes as the sign that a bundle holds our own code."""
    folder = ROOT / "codecs/start/weights"
    built = zip(build(folder, WASM), ("pack.wasm", "unpack.wasm"), strict=True)
    lines = [f"{hashlib.sha256(module.read_bytes()).hexdigest()}  {name}\n" for module, name in built]
    assert "".join(lines) == (folder / "MODULES.sha256").read_text(), (
        "if the change is meant, write the new hashes there"
    )


@NEEDS_RUNNER
def test_fuel_memory_and_output_are_those_recorded_on_other_machines(tmp_path):
    """X5 (research/runner/README.md, section 4): CI runs this on machines that took no part in it."""
    recorded = {}
    for file in sorted((ROOT / "research/runner/results/fuel").glob("*/48.0.12.csv")):
        rows = csv.DictReader(line for line in file.read_text().splitlines() if not line.startswith("#"))
        for row in rows:
            answer = tuple(row[key] for key in ("code", "fuel", "sha256", "size", "memory"))
            recorded.setdefault(row["job"], set()).add(answer)
    old, new = tmp_path / "old", tmp_path / "new"
    subprocess.run([sys.executable, "-I", ROOT / "research/runner/fuel.py", "pair", old, new], check=True)
    pack, unpack = build(ROOT / "codecs/start/weights", WASM)
    second = new.read_bytes()
    for kind, module in (("pack", pack), ("unpack", unpack)):
        done = run(tmp_path, kind, module, old.read_bytes(), second, new.read_bytes(), 10**13)
        output = done["output"]
        assert recorded[f"weights_new_{kind}"] == {
            (done["code"], done["fuel"], output["sha256"], str(output["size"]), str(done["memory"]))
        }
        second = done["out"]


@NEEDS_RUNNER
def test_the_unpacker_stays_inside_the_fuel_of_its_packer(tmp_path):
    pack, unpack = build(ROOT / "codecs/start/weights", WASM)
    numbers = bytearray(hashlib.shake_256(b"weights").digest(2 * NUMBERS))
    old = tree({"bf16": bytes(numbers)})
    # One number in 300 moves by one step. Between two of them lies a calm stretch, 3,496 in all.
    for at in range(0, 2 * NUMBERS, 600):
        numbers[at] ^= 1
    new = tree({"bf16": bytes(numbers)})

    packed = run(tmp_path, "pack", pack, old, new, new, 10**13)
    assert packed["code"] == "ok"
    patch, budget = packed["out"], int(packed["fuel"])
    assert len(patch) < len(new) // 100

    # The packer codes every number twice and looks ahead. An unpacker that needs more does what it should not.
    unpacked = run(tmp_path, "unpack", unpack, old, patch, new, budget)
    assert (unpacked["code"], unpacked["out"]) == ("ok", new)
    assert int(unpacked["fuel"]) < budget // 4

    # A damaged patch is an error or a wrong tree. It is never a reason to work longer than that.
    half = len(patch) // 2
    damaged = {
        # The patch then names the method that codes every number anew. No accident that we know costs more.
        "the first bit of the code flipped": patch[:1] + bytes([patch[1] ^ 0x80]) + patch[2:],
        "one bit in the middle flipped": patch[:half] + bytes([patch[half] ^ 1]) + patch[half + 1 :],
        "cut in half": patch[:half],
        "the last byte flipped": patch[:-1] + bytes([patch[-1] ^ 0xFF]),
    }
    for damage, data in damaged.items():
        assert run(tmp_path, "unpack", unpack, old, data, new, budget)["code"] in ("X_TRAP", "X_HASH"), damage


@NEEDS_RUNNER
def test_the_sample_modules_give_the_bytes_of_the_native_programs(tmp_path):
    """The sample allocates Model after its output buffer, so both pack and unpack grow non-last blocks in heap.rs."""
    native_pack, native_unpack = build(ROOT / "codecs/template")
    wasm_pack, wasm_unpack = build(ROOT / "codecs/template", WASM)

    program = hashlib.shake_256(b"program").digest(48_000)
    shifted = program[:12_000] + hashlib.shake_256(b"inserted").digest(4_096) + program[12_200:]
    weights_old = bytearray(hashlib.shake_256(b"sample-weights").digest(32_000))
    weights_new = bytes(b ^ (i & 1) for i, b in enumerate(weights_old))
    old = tree({"bin/tool": program, "gone": b"old\n", "weights": bytes(weights_old)})
    new = tree({"bin/tool": shifted, "fresh": hashlib.shake_256(b"fresh").digest(8_192), "weights": weights_new})

    (tmp_path / "old").write_bytes(old)
    (tmp_path / "new").write_bytes(new)
    subprocess.run([native_pack, tmp_path / "old", tmp_path / "new", tmp_path / "patch"], check=True)
    subprocess.run([native_unpack, tmp_path / "old", tmp_path / "patch", tmp_path / "back"], check=True)
    native_patch = (tmp_path / "patch").read_bytes()
    assert (tmp_path / "back").read_bytes() == new

    packed = run(tmp_path, "pack", wasm_pack, old, new, new, 10**13)
    assert packed["code"] == "ok"
    assert packed["out"] == native_patch

    unpacked = run(tmp_path, "unpack", wasm_unpack, old, native_patch, new, 10**13)
    assert (unpacked["code"], unpacked["out"]) == ("ok", new)


@NEEDS_RUNNER
def test_raw_patches_are_bounded_by_the_runner_output_cap_and_hash(tmp_path):
    """A patch whose first byte is not 0 is written out verbatim; the runner caps its size and checks its hash."""
    pack, unpack = build(ROOT / "codecs/start/weights", WASM)
    small, large = tree({"bf16": b"ab"}), tree({"bf16": b"abcd"})

    packed = run(tmp_path, "pack", pack, small, large, large, 1_000_000)
    assert (packed["code"], packed["out"]) == ("ok", large)
    assert packed["out"][0] != 0

    honest = run(tmp_path, "unpack", unpack, small, large, large, 1_000_000)
    assert (honest["code"], honest["out"]) == ("ok", large)

    too_long = run(tmp_path, "unpack", unpack, small, large, small, 1_000_000)
    assert too_long["code"] == "X_OUTPUT"

    wrong_bytes = run(tmp_path, "unpack", unpack, large, small, large, 1_000_000)
    assert wrong_bytes["code"] == "X_HASH"
