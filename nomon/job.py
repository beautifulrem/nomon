"""Starts the runner: the one place through which a codec runs (docs/formats.md, section 8).

`nomon score`, a round and whoever checks a round all call `run_task`, so the same files give the same bytes and the
same fuel in each of them. Every limit comes from spec/limits.py. `run_job` starts the runner inside
`nomon.jail.run_in_jail` by default (docs/engine.md, section 3), and refuses without a jail unless `without_jail=True`.
"""

import json
import os
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import NamedTuple

from spec.formats import digest, dump, load
from spec.limits import MS, job_limits

from .jail import run_in_jail

SOURCES = Path(__file__).resolve().parent.parent / "runner"
MAX_RESULT = 65_536  # bytes; the runner is ours, and what it writes is far below that
BUILD = "cargo build --release --locked --manifest-path runner/Cargo.toml"


class CannotStart(Exception):
    """A codec was not run, for a reason that lies neither in the codec nor in the task."""


class File(NamedTuple):
    path: Path
    size: int
    sha256: str


class Runner(NamedTuple):
    program: Path
    fuel: str  # hash of its fuel table
    target: str
    wasmtime: str


def find_runner() -> Runner:
    """The runner that the variable NOMON_RUNNER names, or else the one that was built in this checkout.

    One of another version would count other fuel, so it is refused before it runs anything.
    """
    program = Path(os.environ.get("NOMON_RUNNER") or SOURCES / "target/release/nomon-runner")
    if not program.is_file():
        raise CannotStart(f"There is no runner at {program}. Build it with `{BUILD}`, or name one in NOMON_RUNNER.")
    try:
        done = subprocess.run([program, "version"], check=True, capture_output=True, timeout=60)
        said = json.loads(done.stdout)
        found = Runner(program, said["fuel"], said["target"], said["wasmtime"])
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
        raise CannotStart(f"{program} does not answer like the runner: {error!r}"[:500]) from error
    locked = {row["name"]: row["version"] for row in tomllib.loads((SOURCES / "Cargo.lock").read_text())["package"]}
    wanted = {
        "fuel": digest("fuel", (SOURCES / "fuel.json").read_bytes()),
        "runner": locked["nomon-runner"],
        "wasmtime": locked["wasmtime"],
    }
    wrong = [f"{name} is {said.get(name)}, not {value}" for name, value in wanted.items() if said.get(name) != value]
    if wrong:
        raise CannotStart(f"{program} is not the runner of this checkout: {'; '.join(wrong)}. Build it with `{BUILD}`.")
    return found


def run_job(
    runner: Runner,
    kind: str,
    files: dict[str, File],
    limits: dict,
    work: Path,
    expect: str | None = None,
    *,
    without_jail: bool = False,
) -> dict:
    """Run one job in a process of its own and return its result.json.

    `files` are the module and then the inputs, by their names in the job. Nothing else goes into the job. `work` is a
    new folder. The output, if the code is ok, is `work`/out/out, and what the runner had to say is `work`/log.
    By default the runner starts inside `nomon.jail.run_in_jail`; pass `without_jail=True` to run unjailed.
    """
    job, out = work / "job", work / "out"
    job.mkdir(parents=True)
    out.mkdir()
    module, *inputs = [_give(file, job / name) for name, file in files.items()]
    value = {
        "expect": expect,
        "inputs": inputs,
        "kind": kind,
        "limits": limits,
        "module": module,
        "rules": runner.fuel,
        "v": 1,
    }
    (job / "job.json").write_bytes(dump("job", value))
    nothing = dict.fromkeys(("compile_ms", "compressed", "fuel", "memory", "output", "run_ms"))
    try:
        with (work / "log").open("wb") as log:
            run_in_jail(
                runner.program,
                job,
                out,
                stderr=log,
                timeout=limits["wall_ms"] / MS,
                without_jail=without_jail,
            )
    except subprocess.TimeoutExpired:
        (out / "out").unlink(missing_ok=True)
        result = nothing | {"code": "I_TIMEOUT", "machine": runner.target, "v": 1, "wasmtime": runner.wasmtime}
        tmp = out / ".result.json.tmp"
        tmp.write_bytes(dump("result", result))
        tmp.replace(out / "result.json")
        return result
    if (out / "result.json").exists():
        return load("result", (out / "result.json").read_bytes(), MAX_RESULT)
    return nothing | {"code": "I_HOST", "machine": runner.target, "v": 1, "wasmtime": runner.wasmtime}


def _give(file: File, path: Path) -> dict:
    """Put a file into a job, without a copy if both are on one disk. No symbolic link: it would lead out of a jail."""
    try:
        path.hardlink_to(file.path.resolve())
    except OSError:
        shutil.copyfile(file.path, path)
    return {"file": path.name, "sha256": file.sha256}


def check_codec(
    runner: Runner,
    modules: dict[str, File],
    work: Path,
    p: dict[str, int],
    *,
    without_jail: bool = False,
) -> dict:
    """Judge pack.wasm and unpack.wasm as for admission, before any of them runs.

    Returns the result of the first that is refused, or else that of the unpacker: a codec pays for its `compressed`
    size in every task (spec.cost.unpacker_share).
    """
    result = {}
    for name in ("pack.wasm", "unpack.wasm"):
        result = run_job(
            runner,
            "check",
            {name: modules[name]},
            job_limits("check", 0, 0, p),
            work / name,
            without_jail=without_jail,
        )
        if result["code"] != "ok":
            break
    return result


def run_task(
    runner: Runner,
    modules: dict[str, File],
    old: File,
    new: File,
    work: Path,
    p: dict[str, int],
    *,
    without_jail: bool = False,
) -> tuple[dict, dict | None]:
    """Pack one task and unpack it again in another process. Returns both results, for spec.cost.result_row.

    `old` and `new` are tree streams. The unpacker gets the old tree, the patch and its limits, and nothing else
    (SBX-05). It does not run if the packer failed. `work` is a new folder, which the caller deletes.
    """
    given = {"pack.wasm": modules["pack.wasm"], "old": old, "new": new}
    packed = run_job(
        runner, "pack", given, job_limits("pack", old.size, new.size, p), work / "pack", without_jail=without_jail
    )
    if packed["code"] != "ok":
        return packed, None
    patch = File(work / "pack/out/out", **packed["output"])
    given = {"unpack.wasm": modules["unpack.wasm"], "old": old, "patch": patch}
    limits = job_limits("unpack", old.size, new.size, p)
    return packed, run_job(
        runner, "unpack", given, limits, work / "unpack", expect=new.sha256, without_jail=without_jail
    )
