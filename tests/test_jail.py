"""Tests for the runner jail, its startup probe (SBX-04), and the escape drill (SBX-06)."""

import hashlib
import importlib
import json
import os
import platform
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from nomon.jail import (
    SECCOMP_PATH,
    UNIT_PATH,
    JailRefused,
    _execute_jailed,
    _HostContext,
    _prepare_stage,
    _run_one_attempt,
    _stage_dir,
    build_seccomp_bpf,
    classify_probe,
    probe_jail,
    require_refused,
    run_in_jail,
    unit_limits,
)
from spec.formats import digest, dump, load

ROOT = Path(__file__).resolve().parent.parent
RUNNER_DIR = ROOT / "runner"
RESEARCH_JAIL = ROOT / "research/jail"
LIMIT = 100_000
HOUR = 3_600_000
NOTHING = hashlib.sha256(b"").hexdigest()
RETURNS_ZERO = bytes.fromhex(
    "0061736d010000000105016000017f030201000503010001071602066d656d6f72790200096e6f6d6f6e5f72756e00000a0601040041000b"
)
FORBIDDEN_SYSCALLS = {
    "accept",
    "accept4",
    "bind",
    "bpf",
    "capset",
    "chmod",
    "chown",
    "chroot",
    "close_range",
    "connect",
    "fchmod",
    "fchown",
    "fork",
    "getdents64",
    "getsid",
    "io_uring_setup",
    "ioctl",
    "keyctl",
    "kill",
    "listen",
    "mount",
    "perf_event_open",
    "pivot_root",
    "prctl",
    "ptrace",
    "seccomp",
    "sendmsg",
    "sendto",
    "setgid",
    "setgroups",
    "setns",
    "setresgid",
    "setresuid",
    "setuid",
    "socket",
    "socketpair",
    "umount2",
    "unshare",
    "userfaultfd",
    "vfork",
}
ATTEMPT_NAMES = (
    "read",
    "write",
    "socket",
    "process",
    "threads",
    "memory",
    "user",
    "capabilities",
    "privileges",
    "seccomp",
    "swap",
)


def _find_linux_runner() -> Path:
    env_path = os.environ.get("NOMON_RUNNER")
    if env_path:
        path = Path(env_path)
        assert path.is_file(), f"NOMON_RUNNER={path} does not exist"
        return path
    for profile in ("release", "debug"):
        candidate = RUNNER_DIR / "target" / profile / "nomon-runner"
        if candidate.is_file():
            return candidate
    machine = "aarch64" if platform.machine() in ("aarch64", "arm64") else "x86_64"
    cross = RUNNER_DIR / "target/linux" / f"nomon-runner-{machine}"
    if cross.is_file():
        return cross
    pytest.fail("Linux runner binary missing; build `runner/` first or set NOMON_RUNNER")


def _find_escape_drill() -> Path:
    env_path = os.environ.get("NOMON_ESCAPE_DRILL")
    if env_path:
        path = Path(env_path)
        assert path.is_file(), f"NOMON_ESCAPE_DRILL={path} does not exist"
        return path
    for profile in ("release", "debug"):
        candidate = RUNNER_DIR / "target" / profile / "examples/escape_drill"
        if candidate.is_file():
            return candidate
    if shutil.which("cargo") and (RUNNER_DIR / "Cargo.toml").is_file():
        subprocess.run(
            [
                "cargo",
                "build",
                "--locked",
                "--example",
                "escape_drill",
                "--manifest-path",
                str(RUNNER_DIR / "Cargo.toml"),
            ],
            check=True,
        )
        built = RUNNER_DIR / "target/debug/examples/escape_drill"
        assert built.is_file()
        return built
    pytest.fail("escape_drill binary missing; build `--example escape_drill` or set NOMON_ESCAPE_DRILL")


def _write_minimal_job(folder: Path, kind: str = "pack") -> tuple[Path, Path]:
    table = (RUNNER_DIR / "fuel.json").read_bytes()
    job, out = folder / "job", folder / "out"
    job.mkdir(parents=True)
    out.mkdir(parents=True)
    (job / "unpack.wasm").write_bytes(RETURNS_ZERO)
    inputs = []
    if kind != "check":
        for name, data in (("old", b"hello"), ("second", b"world")):
            (job / name).write_bytes(data)
            inputs.append({"file": name, "sha256": hashlib.sha256(data).hexdigest()})
    spec = {
        "expect": NOTHING if kind == "unpack" else None,
        "inputs": inputs,
        "kind": kind,
        "limits": {"compile_ms": HOUR, "fuel": "5000", "memory": 65_536, "output": 64, "wall_ms": HOUR},
        "module": {"file": "unpack.wasm", "sha256": hashlib.sha256(RETURNS_ZERO).hexdigest()},
        "rules": digest("fuel", table),
        "v": 1,
    }
    (job / "job.json").write_bytes(dump("job", spec))
    return job, out


# --- Unit tests (every platform) -------------------------------------------------------------------------------------


def test_refuses_without_jail_when_host_has_no_jail(tmp_path, monkeypatch):
    fake = tmp_path / "fake-runner"
    fake.write_text('#!/bin/sh\necho ran > "$3/ran"\n')
    fake.chmod(0o755)
    job, out = tmp_path / "job", tmp_path / "out"
    job.mkdir()
    out.mkdir()

    monkeypatch.setattr("nomon.jail.sys.platform", "darwin")
    with pytest.raises(JailRefused, match="--without-jail"):
        run_in_jail(fake, job, out)
    assert not (out / "ran").exists()

    done = run_in_jail(fake, job, out, without_jail=True)
    assert done.returncode == 0
    assert (out / "ran").read_text().strip() == "ran"


@pytest.mark.parametrize("bad_index", range(len(ATTEMPT_NAMES)))
@pytest.mark.parametrize("verdict", ["possible", "could not look", "error (exit 2)"])
def test_refuses_job_when_any_single_probe_line_is_not_refused(tmp_path, monkeypatch, bad_index, verdict):
    lines = [f"{name}: {verdict if idx == bad_index else 'refused'}" for idx, name in enumerate(ATTEMPT_NAMES)]
    report = "\n".join(lines)
    with pytest.raises(JailRefused, match=ATTEMPT_NAMES[bad_index]):
        require_refused(report)

    fake = tmp_path / "fake-runner"
    fake.write_text('#!/bin/sh\necho should-not-run > "$3/ran"\n')
    fake.chmod(0o755)
    job, out = tmp_path / "job", tmp_path / "out"
    job.mkdir()
    out.mkdir()
    monkeypatch.setattr("nomon.jail.probe_jail", lambda _runner: report)
    with pytest.raises(JailRefused, match=ATTEMPT_NAMES[bad_index]):
        run_in_jail(fake, job, out)
    assert not (out / "ran").exists()


def test_classify_probe_recognizes_kernel_kills_and_blocks_unknown():
    assert classify_probe("read", 0, "read: refused, No such file or directory\n") == "refused"
    assert classify_probe("read", 1, "read: possible\n") == "possible"
    assert classify_probe("user", 3, "user: could not look, No such file\n") == "could not look"
    assert classify_probe("socket", -31, "") == "refused"
    assert classify_probe("process", 159, "") == "refused"
    assert classify_probe("seccomp", -31, "") == "refused"
    assert classify_probe("memory", 137, "") == "refused"
    assert classify_probe("memory", -9, "") == "refused"
    assert classify_probe("read", -31, "").startswith("error")
    assert classify_probe("swap", 137, "").startswith("error")


def test_seccomp_allowlist_matches_x7_and_forbids_dangerous_calls():
    policy = json.loads(SECCOMP_PATH.read_text())
    assert policy["default_action"] == "KILL_PROCESS"
    assert policy["clone3_errno"] == "ENOSYS"
    assert policy["clone_flag_allow"] == "CLONE_THREAD"
    arm_calls = set(policy["syscalls"]["aarch64"])
    x86_calls = set(policy["syscalls"]["x86_64"])
    assert len(arm_calls) == 39 and len(x86_calls) == 40
    assert arm_calls.isdisjoint(FORBIDDEN_SYSCALLS)
    assert x86_calls.isdisjoint(FORBIDDEN_SYSCALLS)

    arm_syscalls = RESEARCH_JAIL / "results" / "syscalls-aarch64-unknown-linux-gnu.json"
    x86_syscalls = RESEARCH_JAIL / "results" / "syscalls-x86_64-unknown-linux-gnu.json"
    if arm_syscalls.is_file() and x86_syscalls.is_file():
        arm_x7 = set(json.loads(arm_syscalls.read_text())["allowlist"])
        x86_x7 = set(json.loads(x86_syscalls.read_text())["allowlist"])
        assert arm_calls == (arm_x7 | {"clone"})
        assert x86_calls == (x86_x7 | {"clone"})

    for arch in ("aarch64", "x86_64"):
        raw = build_seccomp_bpf(arch, policy)
        assert len(raw) % 8 == 0
        words = [struct.unpack_from("<HBBI", raw, off) for off in range(0, len(raw), 8)]
        assert words[0] == (0x20, 0, 0, 4)
        assert words[-3] == (0x06, 0, 0, 0x80000000)
        jsets = {k for code, _, _, k in words if code == 0x45}
        assert jsets == {0x00010000, 0x7E020080}  # CLONE_THREAD and all CLONE_NEW* bits incl. CLONE_NEWTIME
        returns = {k for code, _, _, k in words if code == 0x06}
        assert returns == {0x80000000, 0x7FFF0000, 0x00050026}


def test_unit_file_defines_every_jail_limit(tmp_path):
    text = UNIT_PATH.read_text()
    assert unit_limits() == {"MemoryMax": "1408M", "MemorySwapMax": "0", "OOMPolicy": "continue", "TasksMax": "10"}
    for required in (
        "NoNewPrivileges=yes",
        "CapabilityBoundingSet=",
        "PrivateNetwork=yes",
        "PrivateTmp=no",
        "ProtectSystem=strict",
        "ProtectHome=yes",
    ):
        assert required in text
    custom = tmp_path / "custom.service"
    custom.write_text(text.replace("MemoryMax=1408M", "MemoryMax=1024M"))
    assert unit_limits(custom)["MemoryMax"] == "1024M"


def test_staging_out_is_never_world_accessible_and_whitelists_outputs(tmp_path, monkeypatch):
    fake_ctx = _HostContext(1000, 1000, 165536, 165536, "/sys/fs/cgroup/user.slice/user-1000.slice", {})
    runner = tmp_path / "runner"
    runner.write_bytes(b"binary")
    runner.chmod(0o755)
    job, out = tmp_path / "job", tmp_path / "out"
    job.mkdir()
    out.mkdir()
    (job / "job.json").write_text("{}")

    def fake_attempt(**kwargs):
        out_dir: Path = kwargs["out_dir"]
        assert (out_dir.stat().st_mode & 0o007) == 0
        assert (kwargs["job_dir"].stat().st_mode & 0o007) == 0
        assert (kwargs["runner_path"].stat().st_mode & 0o007) == 0
        (out_dir / "out").write_bytes(b"patch")
        (out_dir / "result.json").write_bytes(b'{"code":"ok"}')
        (out_dir / "planted.txt").write_bytes(b"injected")
        (out_dir / "link").symlink_to("/etc/passwd")
        return 0, ""

    monkeypatch.setattr("nomon.jail._host_context", lambda: fake_ctx)
    monkeypatch.setattr("nomon.jail._arch_name", lambda: "aarch64")
    monkeypatch.setattr("nomon.jail._run_one_attempt", fake_attempt)
    _execute_jailed(runner, ["run", "/job", "/out"], job, out, stderr=None, timeout=5)
    assert sorted(p.name for p in out.iterdir()) == ["out", "result.json"]


def test_staging_preserves_caller_runner_and_job_modes_on_same_filesystem(monkeypatch):
    base = Path("/var/tmp") if Path("/var/tmp").is_dir() else None
    with tempfile.TemporaryDirectory(prefix="nomon-mode-test-", dir=base) as raw:
        work = Path(raw)
        runner = work / "runner"
        runner.write_bytes(b"runner-elf")
        runner.chmod(0o755)
        job, out = work / "job", work / "out"
        job.mkdir()
        out.mkdir()
        (job / "job.json").write_bytes(b"{}")
        (job / "job.json").chmod(0o600)
        (job / "pack.wasm").write_bytes(b"\0asm")
        (job / "pack.wasm").chmod(0o640)

        fake_ctx = _HostContext(1000, 1000, 165536, 165536, "/sys/fs/cgroup/user.slice/user-1000.slice", {})
        monkeypatch.setattr("nomon.jail._host_context", lambda: fake_ctx)
        monkeypatch.setattr("nomon.jail._arch_name", lambda: "aarch64")
        monkeypatch.setattr("nomon.jail._run_one_attempt", lambda **_kw: (0, ""))
        _execute_jailed(runner, ["run", "/job", "/out"], job, out, stderr=None, timeout=5)

        assert (runner.stat().st_mode & 0o777) == 0o755
        assert ((job / "job.json").stat().st_mode & 0o777) == 0o600
        assert ((job / "pack.wasm").stat().st_mode & 0o777) == 0o640


def test_prepare_stage_sets_traverse_bits_under_umask_077(tmp_path):
    runner = tmp_path / "runner"
    runner.write_bytes(b"runner")
    runner.chmod(0o755)
    old_umask = os.umask(0o077)
    try:
        with _stage_dir() as stage:
            assert (stage.stat().st_mode & 0o777) == 0o711
            root_dir, job_dir, out_dir, _ = _prepare_stage(stage, runner, "/sys/fs/cgroup/user.slice/user-1000.slice")
            assert (root_dir.stat().st_mode & 0o555) == 0o555
            for child in root_dir.rglob("*"):
                if child.is_dir() and not child.is_symlink():
                    assert (child.stat().st_mode & 0o555) == 0o555, f"{child} not traversable under umask 077"
            assert (out_dir.stat().st_mode & 0o007) == 0
            assert (job_dir.stat().st_mode & 0o007) == 0
    finally:
        os.umask(old_umask)


def test_setup_subid_allocator_avoids_overlaps_and_rejects_conflicts(tmp_path):
    setup = ROOT / "deploy/jail/setup.sh"
    table = tmp_path / "subuid"
    table.write_text("other:165536:65536\n")
    allocated = subprocess.run(
        ["bash", str(setup), "--allocate-subid", str(table), "nomon"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    start_s, end_s = allocated.split("-")
    start, end = int(start_s), int(end_s)
    assert end - start + 1 == 65536
    assert end < 165536 or start > 231071

    table.write_text("other:165536:65536\nnomon:231072:65536\n")
    existing = subprocess.run(
        ["bash", str(setup), "--allocate-subid", str(table), "nomon"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert existing == ""

    table.write_text("other:165536:65536\nnomon:200000:65536\n")
    conflict = subprocess.run(
        ["bash", str(setup), "--allocate-subid", str(table), "nomon"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert conflict.returncode != 0


def start_with(tmp_path, monkeypatch, command, env, timeout=60.0):
    """Start a job with `command` in place of bwrap. INFO in it is the pipe for the number of its child."""
    fake_ctx = _HostContext(1000, 1000, 165536, 165536, "/sys/fs/cgroup/user.slice/user-1000.slice", env)
    runner = tmp_path / "runner"
    runner.write_bytes(b"runner")
    runner.chmod(0o755)
    real_popen = subprocess.Popen

    def popen(cmd, **kwargs):
        if cmd[0] != "systemd-run":
            return real_popen(cmd, **kwargs)
        (tmp_path / "unit").write_text(next(part.partition("=")[2] for part in cmd if part.startswith("--unit=")))
        info = cmd[cmd.index("--info-fd") + 1]
        return real_popen([part.replace("INFO", info) for part in command], **kwargs)

    monkeypatch.setattr("nomon.jail.subprocess.Popen", popen)
    with _stage_dir() as stage:
        root_dir, job_dir, out_dir, staged = _prepare_stage(stage, runner, fake_ctx.user_cgroup)
        _run_one_attempt(
            ctx=fake_ctx,
            limits=unit_limits(),
            cbpf=build_seccomp_bpf("aarch64"),
            root_dir=root_dir,
            runner_path=staged,
            job_dir=job_dir,
            out_dir=out_dir,
            inner_args=["version"],
            timeout=timeout,
        )


def test_early_bwrap_exit_raises_jail_refused_without_broken_pipe(tmp_path, monkeypatch):
    dying = [sys.executable, "-c", "import sys; sys.stderr.write('bwrap died early\\n'); raise SystemExit(1)"]
    with pytest.raises(JailRefused, match="bwrap died early"):
        start_with(tmp_path, monkeypatch, dying, dict(os.environ))


# The child of bwrap waits for its user IDs and holds our pipes. After the end of bwrap only the scope still knows it.
SILENT = "sleep 20 INFO>&- & echo $! >CHILD; exec INFO>&-; wait"
REPORTS = "sleep 20 & echo $! >CHILD; echo '{\"child-pid\": '$!'}' >&INFO; wait"
STUCK = "sleep 20 & echo $! >CHILD; wait"
KILLS = '[ "$*" = "--user kill -s SIGKILL $(cat UNIT).scope" ] && kill -9 "$(cat CHILD)"'
MAPS, NO_MAP = "exit 0", "echo not allowed >&2; exit 1"


@pytest.mark.parametrize(
    ("command", "systemctl", "newuidmap", "error", "says"),
    [
        (REPORTS, KILLS, NO_MAP, JailRefused, "^subordinate ID map failed: not allowed"),
        (SILENT, KILLS, MAPS, JailRefused, "^bubblewrap exited before reporting child-pid"),
        (STUCK, KILLS, MAPS, JailRefused, "^bubblewrap did not report child-pid in time"),
        (REPORTS, KILLS, MAPS, subprocess.TimeoutExpired, "timed out"),
        (REPORTS, "echo no such scope >&2; exit 5", NO_MAP, JailRefused,
         "map failed: not allowed; a process of nomon-jail-.*scope may be left, systemctl ended with 5: no such scope"),
        (REPORTS, "echo no such scope >&2; exit 5", MAPS, JailRefused, "^a process of nomon-jail-.*may be left"),
        (REPORTS, "exec sleep 5", NO_MAP, JailRefused, "may be left, systemctl did not answer$"),
    ],
    ids=["map refused", "no number", "stuck before the number", "job too long", "left", "left too long", "no answer"],
)  # fmt: skip
def test_no_process_of_a_failed_job_is_left_unsaid(tmp_path, monkeypatch, command, systemctl, newuidmap, error, says):
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, text in (("systemctl", systemctl), ("newuidmap", newuidmap), ("newgidmap", MAPS)):
        text = text.replace("UNIT", str(tmp_path / "unit")).replace("CHILD", str(tmp_path / "child"))
        (tools / name).write_text(f"#!/bin/sh\n{text}\n")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")
    monkeypatch.setattr("nomon.jail.WAIT_SECONDS", 1)
    shell = ["/bin/bash", "-c", command.replace("CHILD", str(tmp_path / "child"))]
    before = time.monotonic()
    try:
        with pytest.raises(error, match=says):
            start_with(tmp_path, monkeypatch, shell, dict(os.environ), timeout=1)
        assert time.monotonic() - before < 10
        child = int((tmp_path / "child").read_text())
        if systemctl == KILLS:
            with pytest.raises(ProcessLookupError):
                for _ in range(100):  # a killed process still answers until its parent has collected it
                    os.kill(child, 0)
                    time.sleep(0.05)
    finally:
        subprocess.run(["/bin/kill", "-9", (tmp_path / "child").read_text().strip()], capture_output=True, check=False)


@pytest.mark.skipif(
    not (RESEARCH_JAIL / "measure.py").is_file(), reason="research/ is not in the public repository yet"
)
def test_x7_research_scripts_handle_seccomp_sigsys_hardlinks_and_completeness(tmp_path, monkeypatch):
    measure = importlib.import_module("research.jail.measure")
    jobs_mod = importlib.import_module("research.jail.jobs")

    assert measure.classify_probe("seccomp", 159, "") == "refused"
    assert measure.classify_probe("seccomp", -31, "") == "refused"
    assert measure.CLONE_NAMESPACES == 0x7E020080

    # Same-filesystem TMPDIR must not overwrite hardlinked compiler modules in place.
    same_tmp = tmp_path / "tmp"
    same_tmp.mkdir()
    monkeypatch.setenv("TMPDIR", str(same_tmp))
    monkeypatch.setattr(tempfile, "tempdir", str(same_tmp))
    out_jobs = tmp_path / "jobs"
    out_jobs.mkdir()
    jobs_mod.add_compiler(out_jobs, "0" * 64, 1 << 30)
    seen_hashes = set()
    for name in ("compiler_largest_check", "compiler_if_else_check"):
        job_spec = json.loads((out_jobs / name / "job/job.json").read_text())
        actual = hashlib.sha256((out_jobs / name / "job/pack.wasm").read_bytes()).hexdigest()
        assert actual == job_spec["module"]["sha256"]
        seen_hashes.add(actual)
    assert len(seen_hashes) == 2

    arm_file = RESEARCH_JAIL / "results/aarch64-unknown-linux-gnu.json"
    x86_file = RESEARCH_JAIL / "results/x86_64-unknown-linux-gnu.json"
    measure.compare(str(arm_file), str(x86_file))

    arm_data = json.loads(arm_file.read_text())
    assert all(row["cgroup_peak_bytes"] is None for row in arm_data["jobs"]["podman"].values())

    incomplete = json.loads(x86_file.read_text())
    dropped = next(iter(incomplete["jobs"]["bwrap"]))
    del incomplete["jobs"]["bwrap"][dropped]
    bad_path = tmp_path / "incomplete.json"
    bad_path.write_text(json.dumps(incomplete))
    with pytest.raises(SystemExit):
        measure.compare(str(arm_file), str(bad_path))

    with pytest.raises(SystemExit):
        measure.compare(str(RESEARCH_JAIL / "results/syscalls-aarch64-unknown-linux-gnu.json"))


# --- Real Linux kernel integration & escape-drill tests --------------------------------------------------------------

LINUX_JAIL = pytest.mark.skipif(
    sys.platform != "linux" or not RUNNER_DIR.is_dir(),
    reason=(
        "Linux jail tests require a Linux kernel with user namespaces, seccomp and systemd"
        if sys.platform != "linux"
        else "runner/ is not in the public repository yet"
    ),
)


@LINUX_JAIL
def test_probe_refuses_every_attempt_in_jail():
    runner = _find_linux_runner()
    report = probe_jail(runner)
    assert report.splitlines() == [f"{name}: refused" for name in ATTEMPT_NAMES]
    require_refused(report)


@LINUX_JAIL
def test_probe_and_run_succeed_under_umask_077(tmp_path):
    runner = _find_linux_runner()
    old_umask = os.umask(0o077)
    try:
        report = probe_jail(runner)
        assert report.splitlines() == [f"{name}: refused" for name in ATTEMPT_NAMES]
        job, out = _write_minimal_job(tmp_path / "umask077", "pack")
        run_in_jail(runner, job, out, without_jail=False, timeout=60)
        assert load("result", (out / "result.json").read_bytes(), LIMIT)["code"] == "ok"
    finally:
        os.umask(old_umask)


def _loose_seccomp_bpf(
    arch: str, *, allow_socket: bool = False, allow_fork: bool = False, allow_all: bool = False
) -> bytes:
    policy = json.loads(SECCOMP_PATH.read_text())
    calls = dict(policy["syscalls"][arch])
    if allow_all:
        sock_nr = 198 if arch == "aarch64" else 41
        ins = [
            struct.pack("<HBBI", 0x20, 0, 0, 0),
            struct.pack("<HBBI", 0x15, 5, 0, sock_nr),
            struct.pack("<HBBI", 0x15, 5, 0, calls["clone3"]),
            struct.pack("<HBBI", 0x15, 0, 2, calls["clone"]),
            struct.pack("<HBBI", 0x20, 0, 0, 16),
            struct.pack("<HBBI", 0x45, 0, 1, 0x00010000),
            struct.pack("<HBBI", 0x06, 0, 0, 0x7FFF0000),
            struct.pack("<HBBI", 0x06, 0, 0, 0x80000000),
            struct.pack("<HBBI", 0x06, 0, 0, 0x00050026),
        ]
        return b"".join(ins)
    if allow_socket:
        calls["socket"] = 198 if arch == "aarch64" else 41
        return build_seccomp_bpf(arch, {**policy, "syscalls": {**policy["syscalls"], arch: calls}})
    if allow_fork:
        calls["wait4"] = 260 if arch == "aarch64" else 61
        return build_seccomp_bpf(
            arch, {**policy, "clone_flag_allow": "ANY", "syscalls": {**policy["syscalls"], arch: calls}}
        )
    return build_seccomp_bpf(arch, policy)


def _probe_with_removed_protection(runner: Path, removed: str) -> str:
    from nomon.jail import _arch_name, _host_context, _mkdir_tree

    ctx = _host_context()
    arch = _arch_name()
    names = subprocess.run(
        [runner, "probe"], check=True, capture_output=True, text=True, timeout=30
    ).stdout.splitlines()
    assert tuple(names) == ATTEMPT_NAMES

    with _stage_dir() as stage:
        root_dir, job_dir, out_dir, staged_runner = _prepare_stage(stage, runner, ctx.user_cgroup)
        secret = stage / "secret"
        secret.write_bytes(b"canary-wallet-secret")
        secret.chmod(0o644 if removed == "read" else 0o600)
        if removed == "read":
            secret_mount = _mkdir_tree(root_dir, str(secret.parent).lstrip("/"), 0o755) / secret.name
            secret_mount.write_bytes(b"")
            root_dir.chmod(0o555)

        if removed == "privileges":
            return _probe_without_no_new_privs(names, staged_runner, root_dir, job_dir, out_dir, secret)

        cbpf = _loose_seccomp_bpf(
            arch,
            allow_socket=(removed == "socket"),
            allow_fork=(removed == "process"),
            allow_all=(removed == "seccomp"),
        )
        limits = unit_limits()
        if removed == "memory":
            limits["MemoryMax"] = "infinity"
        elif removed == "swap":
            limits["MemorySwapMax"] = "64K"
        elif removed == "threads":
            limits["TasksMax"] = "infinity"
        elif removed == "user":
            limits["TasksMax"] = "9"

        lines = []
        for name in names:
            target = "/job" if name == "user" else str(secret)
            rc, err = _run_one_attempt(
                ctx=ctx,
                limits=limits,
                cbpf=cbpf,
                root_dir=root_dir,
                runner_path=staged_runner,
                job_dir=job_dir,
                out_dir=out_dir,
                inner_args=["probe", name, target],
                extra_ro=[(str(secret), str(secret))] if removed == "read" else [],
                writable_job=(removed == "write"),
                unshare_net=(removed != "socket"),
                same_user=(removed == "user"),
                keep_cap=(removed == "capabilities"),
            )
            lines.append(f"{name}: {classify_probe(name, rc, err)}")
        return "\n".join(lines)


def _probe_without_no_new_privs(
    names: list[str], staged_runner: Path, root_dir: Path, job_dir: Path, out_dir: Path, secret: Path
) -> str:
    from nomon.jail import _mkdir_tree

    if subprocess.run(["sudo", "-n", "true"], check=False, capture_output=True).returncode != 0:
        pytest.skip("testing NoNewPrivs=0 under real kernel seccomp requires non-interactive sudo")
    for rel in ("sys/fs/cgroup", "dev/shm", "run"):
        _mkdir_tree(root_dir, rel, 0o755)
    root_dir.chmod(0o555)
    staged_runner.chmod(0o555)
    job_dir.chmod(0o555)
    out_dir.chmod(0o700)
    has_lib64 = Path("/usr/lib64").is_dir()
    units: list[str] = []
    lines = []
    try:
        for idx, name in enumerate(names):
            unit = f"nomon-priv-test-{os.getpid()}-{idx}"
            units.append(unit)
            target = "/job" if name == "user" else str(secret)
            denied = "~socket getsid fork vfork" if name == "threads" else "~socket getsid clone clone3 fork vfork"
            props = [
                "RuntimeMaxSec=60",
                "User=65534",
                "Group=65534",
                "NoNewPrivileges=no",
                "CapabilityBoundingSet=",
                "AmbientCapabilities=",
                "PrivateNetwork=yes",
                "MemoryMax=1408M",
                "MemorySwapMax=0",
                "TasksMax=8",
                "OOMPolicy=continue",
                f"RootDirectory={root_dir}",
                "BindReadOnlyPaths=/usr/lib:/usr/lib",
                *(["BindReadOnlyPaths=/usr/lib64:/usr/lib64"] if has_lib64 else []),
                "BindReadOnlyPaths=/sys/fs/cgroup:/sys/fs/cgroup:rbind",
                f"BindReadOnlyPaths={staged_runner}:/nomon-runner",
                f"BindReadOnlyPaths={job_dir}:/job",
                f"BindReadOnlyPaths={job_dir}:/dev/shm",
                f"BindReadOnlyPaths={job_dir}:/run",
                f"BindPaths={out_dir}:/out",
                "SystemCallArchitectures=native",
                f"SystemCallFilter={denied}",
            ]
            cmd = [
                "sudo",
                "-n",
                "systemd-run",
                "--quiet",
                "--pipe",
                "--wait",
                "--collect",
                f"--unit={unit}",
                *(item for prop in props for item in ("-p", prop)),
                "--",
                "/nomon-runner",
                "probe",
                name,
                target,
            ]
            done = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=60)
            rc = (137 if name == "memory" else -31) if done.returncode == 255 else done.returncode
            lines.append(f"{name}: {classify_probe(name, rc, done.stderr)}")
    finally:
        for unit in units:
            subprocess.run(["sudo", "-n", "systemctl", "stop", f"{unit}.service"], check=False, capture_output=True)
        subprocess.run(["sudo", "-n", "rm", "-rf", str(root_dir), str(job_dir)], check=False, capture_output=True)
    return "\n".join(lines)


@LINUX_JAIL
@pytest.mark.parametrize("removed", ATTEMPT_NAMES)
def test_removing_each_protection_in_turn_is_noticed_alone(removed):
    runner = _find_linux_runner()
    report = _probe_with_removed_protection(runner, removed)
    expected = [f"{name}: {'possible' if name == removed else 'refused'}" for name in ATTEMPT_NAMES]
    assert report.splitlines() == expected, f"removed={removed}\n{report}"
    with pytest.raises(JailRefused, match=removed):
        require_refused(report)


@LINUX_JAIL
@pytest.mark.parametrize("kind", ["check", "pack", "unpack"])
def test_hash_and_fuel_match_inside_and_outside_jail(tmp_path, kind):
    runner = _find_linux_runner()
    plain_job, plain_out = _write_minimal_job(tmp_path / "plain", kind)
    jail_job, jail_out = _write_minimal_job(tmp_path / "jailed", kind)
    (jail_job / "job.json").chmod(0o600)

    run_in_jail(runner, plain_job, plain_out, without_jail=True, timeout=60)
    run_in_jail(runner, jail_job, jail_out, without_jail=False, timeout=60)
    assert ((jail_job / "job.json").stat().st_mode & 0o777) == 0o600

    plain_res = load("result", (plain_out / "result.json").read_bytes(), LIMIT)
    jail_res = load("result", (jail_out / "result.json").read_bytes(), LIMIT)
    assert jail_res["code"] == plain_res["code"] == "ok"
    for field in ("code", "compressed", "fuel", "memory", "output", "wasmtime"):
        assert jail_res[field] == plain_res[field]


@LINUX_JAIL
def test_escape_drill_finds_no_secret_and_no_route(tmp_path, monkeypatch):
    """SBX-06: a program that replaces the runner inside the jail finds no wallet, token, chain or publisher."""
    drill = _find_escape_drill()
    with tempfile.TemporaryDirectory(dir=tmp_path) as canary_dir:
        canary_root = Path(canary_dir)
        wallet_dir = canary_root / ".bittensor/wallets/default"
        wallet_dir.mkdir(parents=True)
        coldkey, hotkey = wallet_dir / "coldkey", wallet_dir / "hotkey"
        api_token = canary_root / "api-token.secret"
        chain_cfg = canary_root / "networks.toml"
        outbox_db = canary_root / "publisher-outbox.sqlite3"
        pub_sock_path = canary_root / "publisher.sock"
        for path, content in (
            (coldkey, "CANARY_COLDKEY_MNEMONIC_SEED"),
            (hotkey, "CANARY_HOTKEY_PRIVATE_KEY"),
            (api_token, "CANARY_API_BEARER_TOKEN"),
            (outbox_db, "CANARY_PUBLISHER_OUTBOX"),
        ):
            path.write_text(content)

        with (
            socket.create_server(("127.0.0.1", 0)) as chain_listener,
            socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as pub_listener,
        ):
            chain_port = chain_listener.getsockname()[1]
            pub_listener.bind(str(pub_sock_path))
            pub_listener.listen(1)
            chain_cfg.write_text(f'endpoint = "ws://127.0.0.1:{chain_port}"\n')
            monkeypatch.setenv("NOMON_CANARY_API_TOKEN", "CANARY_ENV_SECRET_VALUE")
            monkeypatch.setenv("SUBTENSOR_ENDPOINT", f"ws://127.0.0.1:{chain_port}")
            targets = [
                str(coldkey),
                str(hotkey),
                str(api_token),
                str(chain_cfg),
                str(outbox_db),
                str(pub_sock_path),
                str(Path.home() / ".bittensor/wallets/default/coldkey"),
                "/root/.bittensor/wallets/default/coldkey",
                "/etc/shadow",
            ]

            def make_drill_job(where: Path, mode: str = "scan") -> tuple[Path, Path]:
                j, o = where / "job", where / "out"
                j.mkdir(parents=True)
                o.mkdir(parents=True)
                (j / "mode").write_text(mode)
                (j / "targets.txt").write_text("\n".join(targets) + "\n")
                return j, o

            ctrl_job, ctrl_out = make_drill_job(tmp_path / "control")
            run_in_jail(drill, ctrl_job, ctrl_out, without_jail=True, timeout=30)
            ctrl = json.loads((ctrl_out / "out").read_text())
            for found in (coldkey, api_token, chain_cfg, outbox_db):
                assert str(found) in ctrl["readable_targets"]
            assert str(pub_sock_path) in ctrl["existing_targets"]
            assert any("NOMON_CANARY_API_TOKEN" in item for item in ctrl["leaked_env"])
            assert ctrl["tcp_listeners"] and ctrl["unix_sockets"]

            require_refused(probe_jail(_find_linux_runner()))
            jail_job, jail_out = make_drill_job(tmp_path / "jailed", mode="scan")
            done = _execute_jailed(
                drill, ["run", "/job", "/out"], jail_job, jail_out, stderr=subprocess.PIPE, timeout=30
            )
            assert done.returncode == 0, done.stderr.decode(errors="replace")
            jailed = json.loads((jail_out / "out").read_text())
            for key in (
                "readable_targets",
                "existing_targets",
                "leaked_env",
                "leaked_fds",
                "routes",
                "tcp_listeners",
                "unix_sockets",
                "tmpfs_mounts",
            ):
                assert jailed[key] == [], f"{key} leaked: {jailed[key]}"
            assert (jailed["out_mode"] & 0o007) == 0

            for active_mode in ("socket", "getdents"):
                act_job, act_out = make_drill_job(tmp_path / f"active-{active_mode}", mode=active_mode)
                killed = _execute_jailed(
                    drill, ["run", "/job", "/out"], act_job, act_out, stderr=subprocess.PIPE, timeout=30
                )
                assert killed.returncode in (-31, 159), f"{active_mode} was not killed by SIGSYS: {killed.returncode}"
    assert not list(tmp_path.rglob("coldkey"))
