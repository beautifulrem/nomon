"""`nomon score` takes one update through the path of a round and refuses whatever a round would refuse (CLI-04)."""

import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from nomon import cli, job, score
from nomon.fetch import PARTS
from nomon.jail import JailRefused
from nomon.job import File, find_runner, run_job, run_task
from spec.formats import dump, load, tree
from spec.limits import job_limits
from spec.params import load as parameters
from tests.test_fetch import MANIFEST

ROOT = Path(__file__).resolve().parent.parent
RUNNER_DIR = ROOT / "runner"
PROGRAM = RUNNER_DIR / "target/debug/nomon-runner"
WEIGHTS = ROOT / "codecs/start/weights"
PAIR = [ROOT / f"tests/recorded/debian/sniproxy_0.7.0-{n}_arm64.deb" for n in (2, 4)]
P = parameters("testnet")
OLD, NEW = tree({"bf16": bytes(4_000)}), tree({"bf16": bytes(3_990) + b"0123456789"})
needs_runner = pytest.mark.skipif(
    not RUNNER_DIR.is_dir() or (not PROGRAM.exists() and "NOMON_PINNED" not in os.environ),
    reason="runner/ is not in the public repository yet",
)


def file(path: Path, content: bytes) -> File:
    path.write_bytes(content)
    return File(path, len(content), hashlib.sha256(content).hexdigest())


def flip(path: Path, place: int) -> None:
    content = bytearray(path.read_bytes())
    content[place] ^= 1
    path.write_bytes(content)


def bundle_of(folder: Path, domains: str, parts: dict[str, bytes]) -> Path:
    folder.mkdir()
    sums = {name: file(folder / name, parts[name]) for name in PARTS}
    listed = {name: {"sha256": part.sha256, "size": part.size} for name, part in sums.items()}
    (folder / "manifest.json").write_bytes(dump("manifest", MANIFEST | {"domains": domains, "files": listed}))
    return folder


@pytest.fixture(scope="session")
def parts() -> dict[str, bytes]:
    bundle_mod = importlib.import_module("nomon.bundle")
    pack, unpack = bundle_mod.build(WEIGHTS, bundle_mod.WASM)
    return {"LICENSE": b"a licence", "pack.wasm": pack.read_bytes(), "unpack.wasm": unpack.read_bytes()}


@pytest.fixture
def nomon(monkeypatch, capsys, tmp_path):
    """The command as a user types it: exit code, standard output and standard error."""
    monkeypatch.setenv("NOMON_RUNNER", str(PROGRAM))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(score.tempfile, "tempdir", None)

    def call(*args) -> tuple[int, str, str]:
        monkeypatch.setattr(cli.sys, "argv", ["nomon", "score", *map(str, args)])
        code = cli.main()
        said = capsys.readouterr()
        return code, said.out, said.err

    return call


@needs_runner
def test_a_recorded_update_comes_back_and_has_a_cost(nomon, parts, tmp_path):
    bundle = bundle_of(tmp_path / "bundle", "w", parts)
    code, out, err = nomon(bundle, *PAIR, "--json")
    assert (code, err) == (0, "")
    row = load("score", out.removesuffix("\n").encode(), 65_536)
    expected_jail = int(sys.platform == "linux")
    assert (row["code"], row["domain"], row["jail"]) == ("ok", "weights", expected_jail)
    assert row["output_sha256"] == row["new_tree_sha256"] != row["old_tree_sha256"]
    assert row["cost"] == row["patch_bytes"] + row["charged_bytes"]
    assert min(row["pack_peak_bytes"], row["unpack_peak_bytes"], int(row["fuel_pack"]), int(row["fuel_unpack"])) > 0

    code, out, err = nomon(bundle, *PAIR)
    assert (code, err) == (0, "")
    jail_line = "jail    bubblewrap" if expected_jail else "jail    none"
    assert f"{row['cost']:,} bytes" in out and f"{int(row['fuel_unpack']):,} fuel" in out and jail_line in out
    assert [path.name for path in tmp_path.iterdir()] == ["bundle"]  # nothing of the work is left


@needs_runner
def test_one_flipped_bit_in_a_module_or_a_package_is_refused_with_its_code(nomon, parts, tmp_path):
    bundle = bundle_of(tmp_path / "bundle", "w", parts)
    damaged = tmp_path / PAIR[1].name
    shutil.copy(PAIR[1], damaged)
    flip(damaged, damaged.stat().st_size // 2)
    code, out, err = nomon(bundle, PAIR[0], damaged, "--json")
    assert (code, err.split(":")[0]) == (1, "T_FORMAT")
    assert load("score", out.removesuffix("\n").encode(), 65_536)["code"] == "T_FORMAT"

    flip(bundle / "unpack.wasm", 5_000)
    code, out, err = nomon(bundle, *PAIR)
    assert (code, err.split(":")[0]) == (1, "F_HASH")


@needs_runner
@pytest.mark.parametrize(
    ("place", "known", "codes"), [(-1, False, {"I_HOST"}), (1, True, {"X_TRAP", "X_HASH"}), (-1, True, {"X_HASH"})]
)
def test_one_flipped_bit_in_the_patch_is_refused_with_its_code(
    nomon, parts, tmp_path, monkeypatch, place, known, codes
):
    """On our disk it is our own fault. In a patch that was hashed like this, it is the fault of the codec."""

    def damaging(runner, kind, *args, **more):
        result = run_job(runner, kind, *args, **more)
        if kind == "pack":
            patch = args[2] / "out/out"
            flip(patch, place)
            if known:
                result["output"]["sha256"] = hashlib.sha256(patch.read_bytes()).hexdigest()
        return result

    monkeypatch.setattr(job, "run_job", damaging)
    old, new = tmp_path / "bf16", tmp_path / "new"
    old.write_bytes(OLD)
    new.write_bytes(NEW)
    code, out, err = nomon(bundle_of(tmp_path / "bundle", "w", parts), old, new, "--json")
    assert code == 1 and err.split(":")[0] in codes
    assert load("score", out.removesuffix("\n").encode(), 65_536)["cost"] is None


@needs_runner
def test_the_unpacker_gets_the_old_tree_and_the_patch_and_nothing_else(parts, tmp_path, monkeypatch):
    monkeypatch.setenv("NOMON_RUNNER", str(PROGRAM))
    modules = {name: file(tmp_path / name, parts[name]) for name in ("pack.wasm", "unpack.wasm")}
    old, new = file(tmp_path / "a", OLD), file(tmp_path / "b", NEW)
    packed, unpacked = run_task(
        find_runner(), modules, old, new, tmp_path / "work", P, without_jail=sys.platform != "linux"
    )
    assert packed["code"] == "ok" and unpacked and unpacked["output"] == {"sha256": new.sha256, "size": new.size}
    given = {path.name: path.read_bytes() for path in (tmp_path / "work/unpack/job").iterdir()}
    said = load("job", given.pop("job.json"), 65_536)
    assert said["limits"] == job_limits("unpack", old.size, new.size, P)
    patch = (tmp_path / "work/pack/out/out").read_bytes()
    assert given == {"old": OLD, "patch": patch, "unpack.wasm": parts["unpack.wasm"]}

    # A tree that changed after it was hashed is a failure of this machine, not of the codec.
    flip(new.path, 100)
    assert (
        run_task(find_runner(), modules, old, new, tmp_path / "again", P, without_jail=sys.platform != "linux")[0][
            "code"
        ]
        == "I_HOST"
    )


@needs_runner
@pytest.mark.parametrize(
    ("limits", "code"),
    [
        ({"fuel_pack_fixed": 1_000, "fuel_pack_per_mib": 0}, "X_FUEL"),
        ({"fuel_unpack_fixed": 1_000, "fuel_unpack_per_mib": 0}, "X_FUEL"),
        ({"guest_memory_bytes": 1 << 16}, "X_MEMORY"),
        ({"max_task_bytes": len(OLD) + len(NEW) - 1}, "T_SIZE"),
        ({"max_packer_bytes": 100}, "B_SIZE"),
    ],
)
def test_every_limit_ends_with_its_code(parts, tmp_path, monkeypatch, limits, code):
    monkeypatch.setenv("NOMON_RUNNER", str(PROGRAM))
    bundle = bundle_of(tmp_path / "bundle", "w", parts)
    old, new = file(tmp_path / "a", OLD), file(tmp_path / "b", NEW)
    row, why = score.score(find_runner(), bundle, old.path, new.path, P | limits)
    assert (row["code"], why.split(":")[0], row["cost"]) == (code, code, None)
    dump("score", row)


@needs_runner
def test_code_of_others_runs_only_when_it_is_asked_for(nomon, parts, tmp_path):
    other = parts | {"unpack.wasm": parts["unpack.wasm"] + b"\0\2\1x"}  # one more section, which means nothing
    bundle = bundle_of(tmp_path / "bundle", "nw", other)
    if sys.platform != "linux":
        code, out, err = nomon(bundle, *PAIR, "--domain", "weights")
        assert (code, out) == (2, "") and "--without-jail" in err
    else:
        code, out, err = nomon(bundle, *PAIR, "--domain", "weights", "--json")
        assert (code, err) == (0, "") and load("score", out.removesuffix("\n").encode(), 65_536)["jail"] == 1
    code, out, err = nomon(bundle, *PAIR, "--domain", "weights", "--without-jail", "--json")
    assert (code, err) == (0, "") and load("score", out.removesuffix("\n").encode(), 65_536)["jail"] == 0
    # It enters two domains and not the third.
    code, out, err = nomon(bundle, *PAIR, "--without-jail")
    assert (code, out) == (2, "") and "native and weights" in err
    assert nomon(bundle, *PAIR, "--without-jail", "--domain", "android")[:2] == (2, "")

    broken = bundle_of(tmp_path / "broken", "w", parts | {"pack.wasm": b"\0asm" + b"\1\0\0\0" + b"\x0b"})
    code, out, err = nomon(broken, *PAIR, "--without-jail")
    assert (code, err) == (1, "B_MODULE: unexpected end-of-file (at offset 0x9)\n")


def script(path: Path, text: str) -> Path:
    path.write_text(f"#!/bin/sh\n{text}\n")
    path.chmod(0o755)
    return path


def test_a_missing_runner_and_one_of_another_version_are_refused(nomon, tmp_path, monkeypatch):
    sources = tmp_path / "runner_src"
    sources.mkdir()
    fuel_bytes = b'{"v":1}\n'
    (sources / "fuel.json").write_bytes(fuel_bytes)
    (sources / "Cargo.lock").write_text(
        '[[package]]\nname = "nomon-runner"\nversion = "0.1.0"\n\n[[package]]\nname = "wasmtime"\nversion = "48.0.12"\n'
    )
    monkeypatch.setattr(job, "SOURCES", sources)
    fuel = hashlib.sha256(b"nomon:fuel:1\n" + fuel_bytes).hexdigest()
    said = {"fuel": fuel, "runner": "0.1.0", "target": "t", "wasmtime": "48.0.11"}
    for text, message in {
        None: "Build it with",
        f"echo '{json.dumps(said)}'": "wasmtime is 48.0.11, not 48.0.12",
        "echo hello": "does not answer like the runner",
        "exit 1": "does not answer like the runner",
    }.items():
        program = tmp_path / "runner" if text is None else script(tmp_path / "other", text)
        monkeypatch.setenv("NOMON_RUNNER", str(program))
        code, out, err = nomon(tmp_path, *PAIR)
        assert (code, out) == (2, "") and message in err


@pytest.mark.parametrize(("text", "code"), [("sleep 60", "I_TIMEOUT"), ("kill -9 $$", "I_HOST")])
def test_a_runner_that_hangs_or_dies_is_a_failure_of_the_host(tmp_path, text, code):
    # The real runner writes an I_HOST result.json at startup before compiling or running (runner/src/job.rs).
    startup = dump(
        "result",
        dict.fromkeys(("compile_ms", "compressed", "fuel", "memory", "output", "run_ms"))
        | {"code": "I_HOST", "machine": "target", "v": 1, "wasmtime": "48.0.12"},
    ).decode()
    if code == "I_TIMEOUT":
        body = f"printf '%s' '{startup}' > \"$3/result.json\"\nprintf 'partial' > \"$3/out\"\n{text}"
    else:
        body = text
    runner = job.Runner(script(tmp_path / "runner", body), "ab" * 32, "target", "48.0.12")
    limits = job_limits("check", 0, 0, P) | {"wall_ms": 500 if "sleep" in text else 60_000}
    work = tmp_path / "work"
    result = run_job(runner, "check", {"pack.wasm": file(tmp_path / "module", b"")}, limits, work, without_jail=True)
    assert load("result", dump("result", result), 65_536)["code"] == code
    if code == "I_TIMEOUT":
        assert not (work / "out/out").exists()
        assert load("result", (work / "out/result.json").read_bytes(), 65_536)["code"] == "I_TIMEOUT"


def test_run_job_defaults_to_jailed_and_score_uses_jail_on_linux(tmp_path, monkeypatch, capsys):
    runner = job.Runner(tmp_path / "nomon-runner", "ab" * 32, "x86_64-unknown-linux-gnu", "48.0.12")
    if sys.platform != "linux":
        with pytest.raises(JailRefused, match="requires Linux"):
            run_job(
                runner,
                "check",
                {"pack.wasm": file(tmp_path / "m", b"\0asm")},
                job_limits("check", 0, 0, P),
                tmp_path / "w",
            )

    # Simulate Linux: any bundle runs inside run_in_jail(without_jail=False) by default, and --without-jail disables it.
    monkeypatch.setattr(score.sys, "platform", "linux")
    monkeypatch.setattr(cli, "find_runner", lambda: runner)
    fake_parts = {"LICENSE": b"MIT", "pack.wasm": b"\0asm\1\0\0\0", "unpack.wasm": b"\0asm\1\0\0\0\0"}
    bundle = bundle_of(tmp_path / "stranger", "w", fake_parts)
    old, new = file(tmp_path / "old", OLD), file(tmp_path / "new", NEW)
    seen: list[bool] = []

    def fake_jail(program, job_dir, out_dir, *, stderr=None, timeout=None, without_jail=False):
        seen.append(without_jail)
        spec_job = load("job", (job_dir / "job.json").read_bytes(), 65_536)
        kind = spec_job["kind"]
        res: dict[str, object] = {
            "code": "ok",
            "compile_ms": 1,
            "compressed": None,
            "fuel": None,
            "machine": runner.target,
            "memory": None,
            "output": None,
            "run_ms": None,
            "v": 1,
            "wasmtime": runner.wasmtime,
        }
        if kind == "check":
            res["compressed"] = 400
        elif kind == "pack":
            (out_dir / "out").write_bytes(b"patch")
            res |= {
                "fuel": "1000",
                "memory": 65_536,
                "output": {"sha256": hashlib.sha256(b"patch").hexdigest(), "size": 5},
                "run_ms": 2,
            }
        else:
            (out_dir / "out").write_bytes(NEW)
            res |= {"fuel": "500", "memory": 65_536, "output": {"sha256": new.sha256, "size": new.size}, "run_ms": 1}
        (out_dir / "result.json").write_bytes(dump("result", res))
        return subprocess.CompletedProcess([str(program)], 0, b"", b"")

    monkeypatch.setattr(job, "run_in_jail", fake_jail)
    monkeypatch.setattr(cli.sys, "argv", ["nomon", "score", str(bundle), str(old.path), str(new.path), "--json"])
    assert cli.main() == 0
    row = load("score", capsys.readouterr().out.removesuffix("\n").encode(), 65_536)
    assert (row["code"], row["jail"], seen) == ("ok", 1, [False, False, False, False])
    assert "jail    bubblewrap" in score.show(row)

    seen.clear()
    monkeypatch.setattr(
        cli.sys, "argv", ["nomon", "score", str(bundle), str(old.path), str(new.path), "--without-jail", "--json"]
    )
    assert cli.main() == 0
    row = load("score", capsys.readouterr().out.removesuffix("\n").encode(), 65_536)
    assert (row["code"], row["jail"], seen) == ("ok", 0, [True, True, True, True])
    assert "jail    none" in score.show(row)

    def fail_jail(*args, **kwargs):
        raise JailRefused("probe failed: socket: possible")

    monkeypatch.setattr(job, "run_in_jail", fail_jail)
    monkeypatch.setattr(cli.sys, "argv", ["nomon", "score", str(bundle), str(old.path), str(new.path)])
    assert cli.main() == 2
    assert "probe failed" in capsys.readouterr().err


def test_a_tree_stream_stays_and_every_other_file_becomes_one(tmp_path):
    def made(name: str, content: bytes) -> bytes:
        given = tmp_path / name
        given.write_bytes(content)
        stream = score.tree_of(given, tmp_path / "out", 10_000, P)
        content = stream.path.read_bytes()
        assert (stream.size, stream.sha256) == (len(content), hashlib.sha256(content).hexdigest())
        return content

    stream = tree({"a": b"", "a/b": b"1\0002\n", "b": b"x" * 5_000})
    assert made("tree", stream) == stream
    for other in (
        stream[:-1],
        stream + b"x",
        b"b\0001\nxa\0001\nx",
        b"a\00001\nx",
        b"a\0-1\n",
        b"../a\0001\nx",
        b"plain",
    ):
        assert made("bf16", other) == tree({"bf16": other})


def test_oversized_tree_stream_is_refused_before_copying(tmp_path, monkeypatch):
    stream = tree({"bf16": b"x" * 2_000})
    given = tmp_path / "big"
    given.write_bytes(stream)
    out = tmp_path / "out"

    def fail_copy(*args, **kwargs):
        raise AssertionError("tree_of copied an oversized stream before refusing with T_SIZE")

    monkeypatch.setattr(score.shutil, "copyfile", fail_copy)
    with pytest.raises(score.Refused) as refused:
        score.tree_of(given, out, len(stream) - 1, P)
    assert refused.value.code == "T_SIZE"
    assert not out.exists()


def test_reason_reads_exact_job_log_and_strips_wrapper_lines_conditionally(tmp_path):
    job_dir = tmp_path / "pack"
    job_dir.mkdir()
    (job_dir / "log").write_bytes(
        b"Wasmtime 48.0.12 with SIMD\nX_TRAP: bad \xff byte\npeak memory of the process: 12 bytes\n"
    )
    assert score._reason(job_dir, "X_TRAP") == "X_TRAP: bad \ufffd byte"
    # Without wrapper lines (e.g. early exit or kill), the lone diagnostic line is preserved instead of sliced away.
    (job_dir / "log").write_text("killed before trailer\n")
    assert score._reason(job_dir, "I_HOST") == "I_HOST: killed before trailer"
    (job_dir / "log").unlink()
    assert score._reason(job_dir, "I_TIMEOUT") == "I_TIMEOUT"
