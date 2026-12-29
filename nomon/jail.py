"""OS jail around the runner (`docs/engine.md`, section 3; SBX-04, SBX-06).

Every jailed run checks `nomon-runner probe` in the same jail first and refuses to run the job if any single attempt
on the probe's list is not `"refused"`. Outside Linux, or where `bubblewrap`, `systemd-run` or subordinate user IDs are
missing, `run_in_jail` refuses unless `without_jail=True` (`--without-jail`).
"""

import itertools
import json
import os
import platform
import pwd
import select
import shutil
import struct
import subprocess
import sys
import tempfile
from collections.abc import Generator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import BinaryIO, NamedTuple

ROOT = Path(__file__).resolve().parent.parent
SECCOMP_PATH = ROOT / "deploy/jail/seccomp.json"
UNIT_PATH = ROOT / "deploy/jail/nomon-jail@.service"

AUDIT_ARCH_X86_64 = 0xC000003E
AUDIT_ARCH_AARCH64 = 0xC00000B7
SECCOMP_RET_KILL_PROCESS = 0x80000000
SECCOMP_RET_ERRNO = 0x00050000
SECCOMP_RET_ALLOW = 0x7FFF0000
LINUX_ENOSYS = 38
CLONE_THREAD = 0x00010000
CLONE_NEW_MASK = 0x7E020080  # all Linux CLONE_NEW* bits, including CLONE_NEWTIME (0x80)
JAIL_UID = 10001
WAIT_SECONDS = 30  # for systemd and bwrap, which answer in far less than a second
EXPECTED_OUTPUTS = ("out", "result.json")
_CLEANUP_ARGS = ("--uid", "0", "--gid", "0", "--cap-add", "CAP_DAC_OVERRIDE", "--cap-add", "CAP_FOWNER")
_STAGE1_CAPS = tuple(
    item
    for cap in ("CAP_CHOWN", "CAP_DAC_OVERRIDE", "CAP_FOWNER", "CAP_SETUID", "CAP_SETGID")
    for item in ("--cap-add", cap)
)
_STAGE2_NS = ("bwrap", "--unshare-user", "--disable-userns", "--unshare-ipc", "--unshare-pid")
_STAGE2_ISOLATE = ("--clearenv", "--as-pid-1", "--new-session", "--die-with-parent", "--seccomp")

_SCOPE_SEQ = itertools.count(1)


class JailRefused(Exception):
    """The OS jail is unavailable or its startup probe found a leak."""


class _HostContext(NamedTuple):
    uid: int
    gid: int
    subuid: int
    subgid: int
    user_cgroup: str
    env: dict[str, str]


def unit_limits(path: Path = UNIT_PATH) -> dict[str, str]:
    """Resource and OOM properties declared in `deploy/jail/nomon-jail@.service`."""
    wanted = {"MemoryMax", "MemorySwapMax", "OOMPolicy", "TasksMax"}
    found: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";", "[")) or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key in wanted:
            found[key] = value
    missing = wanted - found.keys()
    if missing:
        raise JailRefused(f"{path} is missing {', '.join(sorted(missing))}")
    return found


def _stmt(code: int, k: int) -> bytes:
    return struct.pack("<HBBI", code, 0, 0, k)


def _jump(code: int, k: int, jt: int, jf: int) -> bytes:
    if not (0 <= jt <= 255 and 0 <= jf <= 255):
        raise ValueError(f"cBPF jump offset out of range: jt={jt}, jf={jf}")
    return struct.pack("<HBBI", code, jt, jf, k)


def build_seccomp_bpf(arch: str, policy: dict | None = None) -> bytes:
    """Compile `deploy/jail/seccomp.json` for `arch` (`x86_64` or `aarch64`) into Linux cBPF bytecode."""
    loaded = json.loads(SECCOMP_PATH.read_text()) if policy is None else policy
    if arch not in ("x86_64", "aarch64"):
        raise JailRefused(f"no seccomp allowlist for architecture {arch!r}")
    calls: dict[str, int] = loaded["syscalls"][arch]
    audit_arch = AUDIT_ARCH_X86_64 if arch == "x86_64" else AUDIT_ARCH_AARCH64
    clone_nr = calls["clone"]
    clone3_nr = calls["clone3"]
    require_thread = loaded.get("clone_flag_allow", "CLONE_THREAD") == "CLONE_THREAD"
    others = sorted(nr for name, nr in calls.items() if name not in ("clone", "clone3"))

    x32_len = 1 if arch == "x86_64" else 0
    clone_len = 5 if require_thread else 1
    header_len = 5 + x32_len + clone_len
    idx_kill = header_len + len(others)
    idx_allow = idx_kill + 1
    idx_enosys = idx_kill + 2

    ins: list[bytes] = []

    def emit_jeq(k: int, target_true: int, target_false: int | None = None) -> None:
        nxt = len(ins) + 1
        jt = target_true - nxt
        jf = 0 if target_false is None else (target_false - nxt)
        ins.append(_jump(0x15, k, jt, jf))

    ins.append(_stmt(0x20, 4))
    emit_jeq(audit_arch, len(ins) + 1, idx_kill)
    ins.append(_stmt(0x20, 0))
    if arch == "x86_64":
        nxt = len(ins) + 1
        ins.append(_jump(0x35, 0x40000000, idx_kill - nxt, 0))
    emit_jeq(clone3_nr, idx_enosys)
    emit_jeq(clone_nr, len(ins) + 1, header_len)
    if require_thread:
        ins.append(_stmt(0x20, 16))
        nxt = len(ins) + 1
        ins.append(_jump(0x45, CLONE_THREAD, 0, idx_kill - nxt))
        nxt = len(ins) + 1
        ins.append(_jump(0x45, CLONE_NEW_MASK, idx_kill - nxt, 0))
        ins.append(_stmt(0x20, 20))
        emit_jeq(0, idx_allow, idx_kill)
    else:
        nxt = len(ins) + 1
        ins.append(_jump(0x05, idx_allow - nxt, 0, 0))

    for nr in others:
        emit_jeq(nr, idx_allow)

    ins.append(_stmt(0x06, SECCOMP_RET_KILL_PROCESS))
    ins.append(_stmt(0x06, SECCOMP_RET_ALLOW))
    ins.append(_stmt(0x06, SECCOMP_RET_ERRNO | LINUX_ENOSYS))
    return b"".join(ins)


def _arch_name() -> str:
    raw = platform.machine().lower()
    if raw in ("aarch64", "arm64"):
        return "aarch64"
    if raw in ("x86_64", "amd64"):
        return "x86_64"
    raise JailRefused(f"unsupported Linux processor architecture {raw!r}; pass --without-jail to run without a jail")


def _subid_start(table: Path, username: str, uid: int) -> int:
    if not table.is_file():
        raise JailRefused(f"{table} is missing; run `sudo deploy/jail/setup.sh` or pass --without-jail")
    for line in table.read_text().splitlines():
        parts = line.strip().split(":")
        if len(parts) >= 3 and parts[0] in (username, str(uid)) and int(parts[2]) >= 1:
            return int(parts[1])
    raise JailRefused(f"no subordinate ID range for {username} in {table}; run `sudo deploy/jail/setup.sh`")


def _host_context() -> _HostContext:
    if sys.platform != "linux":
        raise JailRefused(
            f"the runner jail requires Linux (this host is {sys.platform}); pass --without-jail to run without a jail"
        )
    missing = [tool for tool in ("bwrap", "newgidmap", "newuidmap", "setpriv", "systemd-run") if not shutil.which(tool)]
    if missing:
        raise JailRefused(
            f"missing jail tool(s): {', '.join(missing)}; run `sudo deploy/jail/setup.sh` or pass --without-jail"
        )
    uid, gid = os.getuid(), os.getgid()
    username = pwd.getpwuid(uid).pw_name
    subuid = _subid_start(Path("/etc/subuid"), username, uid)
    subgid = _subid_start(Path("/etc/subgid"), username, uid)
    user_cgroup = f"/sys/fs/cgroup/user.slice/user-{uid}.slice"
    if not Path(user_cgroup).is_dir():
        raise JailRefused(f"cgroup v2 user slice {user_cgroup} is unavailable; pass --without-jail")
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    bus = Path(env["XDG_RUNTIME_DIR"]) / "bus"
    if bus.exists():
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={bus}")
    return _HostContext(uid=uid, gid=gid, subuid=subuid, subgid=subgid, user_cgroup=user_cgroup, env=env)


def _mkdir_tree(base: Path, rel: str = "", mode: int = 0o755) -> Path:
    """Create `base / rel` and set `mode` on every directory regardless of the caller's process umask."""
    base.mkdir(parents=True, exist_ok=True)
    base.chmod(mode)
    cur = base
    for part in Path(rel).parts:
        if part in ("", "/", "."):
            continue
        cur = cur / part
        cur.mkdir(exist_ok=True)
        cur.chmod(mode)
    return cur


def _safe_signal_block(blk_w: int) -> None:
    try:
        os.write(blk_w, b"1")
    except OSError:
        pass
    finally:
        os.close(blk_w)


def _kill_scope(proc: subprocess.Popen[bytes], unit_name: str, env: dict[str, str]) -> bytes:
    """End every process of the job and return its stderr. A child of bwrap may outlive bwrap and hold our pipes, so
    pipes that stay open mean that a process is left. A scope that ended by itself just before is no fault."""
    said = "systemctl did not answer"
    with suppress(subprocess.TimeoutExpired):
        done = subprocess.run(
            ["systemctl", "--user", "kill", "-s", "SIGKILL", f"{unit_name}.scope"],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=WAIT_SECONDS,
        )
        said = f"systemctl ended with {done.returncode}: {done.stderr.strip()}"
    proc.kill()
    try:
        return proc.communicate(timeout=WAIT_SECONDS)[1]
    except subprocess.TimeoutExpired as error:
        raise JailRefused(f"a process of {unit_name}.scope may be left, {said}") from error


def _reap_failed_start(proc: subprocess.Popen[bytes], unit_name: str, env: dict[str, str], detail: str) -> JailRefused:
    try:
        _, err = proc.communicate(timeout=1.0)
    except subprocess.TimeoutExpired:
        try:
            err = _kill_scope(proc, unit_name, env)
        except JailRefused as left:
            return JailRefused(f"{detail}; {left}")
    err_text = err.decode(errors="replace").strip() if isinstance(err, bytes) else ""
    msg = f"{detail}: {err_text}" if err_text else detail
    return JailRefused(msg)


@contextmanager
def _stage_dir() -> Generator[Path]:
    base = Path("/var/tmp") if Path("/var/tmp").is_dir() else None
    stage = Path(tempfile.mkdtemp(prefix="nomon-jail-", dir=base))
    stage.chmod(0o711)
    try:
        yield stage
    finally:
        for child in (stage, stage / "root", stage / "job", stage / "out"):
            if child.is_dir():
                try:
                    child.chmod(0o700)
                except OSError:
                    pass
        shutil.rmtree(stage, ignore_errors=True)
        if stage.exists():
            _cleanup_subuid_tree(stage)
            shutil.rmtree(stage, ignore_errors=True)


def _map_subids(cpid: str, ctx: _HostContext, *, check: bool) -> None:
    for tool, host_id, sub_id in (("newuidmap", ctx.uid, ctx.subuid), ("newgidmap", ctx.gid, ctx.subgid)):
        subprocess.run(
            [tool, cpid, "0", str(host_id), "1", str(JAIL_UID), str(sub_id), "1"],
            check=check,
            capture_output=True,
            text=True,
        )


def _cleanup_subuid_tree(stage: Path) -> None:
    try:
        ctx = _host_context()
    except JailRefused:
        return
    info_r, info_w = os.pipe()
    blk_r, blk_w = os.pipe()
    cmd = [
        "bwrap",
        "--unshare-user",
        "--userns-block-fd",
        str(blk_r),
        "--info-fd",
        str(info_w),
        *_CLEANUP_ARGS,
        "--bind",
        "/",
        "/",
        "--",
        "/bin/rm",
        "-rf",
        str(stage / "out"),
        str(stage / "job"),
    ]
    proc = subprocess.Popen(cmd, pass_fds=(blk_r, info_w), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    os.close(blk_r)
    os.close(info_w)
    try:
        _map_subids(_read_child_pid(info_r), ctx, check=False)
    except JailRefused:
        proc.kill()
    finally:
        _safe_signal_block(blk_w)
    with suppress(subprocess.TimeoutExpired):
        proc.communicate(timeout=WAIT_SECONDS)


def _read_child_pid(info_r: int) -> str:
    raw, ready = b"", select.poll()
    ready.register(info_r, select.POLLIN)
    try:
        while b"}" not in raw:
            if not ready.poll(WAIT_SECONDS * 1000):
                raise JailRefused("bubblewrap did not report child-pid in time")
            chunk = os.read(info_r, 4096)
            if not chunk:
                break
            raw += chunk
    except OSError as error:
        raise JailRefused(f"failed reading bubblewrap info pipe: {error}") from error
    finally:
        os.close(info_r)
    try:
        return str(int(json.loads(raw.decode())["child-pid"]))
    except (ValueError, KeyError) as error:
        raise JailRefused("bubblewrap exited before reporting child-pid") from error


def _prepare_stage(stage: Path, runner: Path, user_cgroup: str) -> tuple[Path, Path, Path, Path]:
    root_dir = stage / "root"
    job_dir = stage / "job"
    out_dir = stage / "out"
    staged_runner = stage / "nomon-runner"
    for rel in ("usr/lib", "usr/lib64", "job", "out", "proc", user_cgroup.lstrip("/")):
        _mkdir_tree(root_dir, rel, 0o755)
    (root_dir / "lib").symlink_to("usr/lib")
    if Path("/usr/lib64").is_dir():
        (root_dir / "lib64").symlink_to("usr/lib64")
    placeholder = root_dir / "nomon-runner"
    placeholder.write_bytes(b"")
    placeholder.chmod(0o444)
    root_dir.chmod(0o555)

    job_dir.mkdir(mode=0o500)
    job_dir.chmod(0o500)
    out_dir.mkdir(mode=0o700)
    out_dir.chmod(0o700)
    # Copy rather than hardlink so permissions set on the staged binary never mutate the caller's inode.
    shutil.copyfile(runner, staged_runner)
    staged_runner.chmod(0o500)
    return root_dir, job_dir, out_dir, staged_runner


def _run_one_attempt(
    *,
    ctx: _HostContext,
    limits: dict[str, str],
    cbpf: bytes,
    root_dir: Path,
    runner_path: Path,
    job_dir: Path,
    out_dir: Path,
    inner_args: list[str],
    stderr: BinaryIO | int | None = subprocess.PIPE,
    timeout: float | None = 60.0,
    extra_ro: list[tuple[str, str]] | None = None,
    writable_job: bool = False,
    unshare_net: bool = True,
    same_user: bool = False,
    keep_cap: bool = False,
) -> tuple[int, str]:
    sec_r, sec_w = os.pipe()
    os.write(sec_w, cbpf)
    os.close(sec_w)

    ro_binds = [
        (str(root_dir), "/"),
        ("/usr/lib", "/usr/lib"),
        *(("/usr/lib64", "/usr/lib64") for _ in (1,) if Path("/usr/lib64").is_dir()),
        (ctx.user_cgroup, ctx.user_cgroup),
        (str(runner_path), "/nomon-runner"),
        *(extra_ro or []),
    ]
    target_uid = str(ctx.uid if same_user else JAIL_UID)
    target_gid = str(ctx.gid if same_user else JAIL_UID)

    stage2 = [
        *_STAGE2_NS,
        *(["--unshare-net"] if unshare_net else []),
        "--unshare-uts",
        "--uid",
        target_uid,
        "--gid",
        target_gid,
        *(["--cap-add", "CAP_NET_RAW"] if keep_cap else ["--cap-drop", "ALL"]),
        *_STAGE2_ISOLATE,
        str(sec_r),
        *(item for src, dst in ro_binds for item in ("--ro-bind", src, dst)),
        "--bind" if writable_job else "--ro-bind",
        str(job_dir),
        "/job",
        "--bind",
        str(out_dir),
        "/out",
        "--proc",
        "/proc",
        "--",
        "/nomon-runner",
        *inner_args,
    ]
    unit_name = f"nomon-jail-{os.getpid()}-{next(_SCOPE_SEQ)}"
    scope_prefix = ["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit_name}"]
    props = [item for key, value in sorted(limits.items()) for item in ("-p", f"{key}={value}")]

    if same_user:
        runner_path.chmod(0o500)
        job_dir.chmod(0o700 if writable_job else 0o500)
        out_dir.chmod(0o700)
        cmd = [*scope_prefix, *props, "/bin/bash", "-c", 'umask 027; exec "$@"', "bash", *stage2]
        proc = subprocess.Popen(cmd, pass_fds=(sec_r,), stdout=subprocess.PIPE, stderr=stderr, env=ctx.env)
        os.close(sec_r)
        return _finish_process(proc, unit_name, ctx.env, timeout)

    info_r, info_w = os.pipe()
    blk_r, blk_w = os.pipe()
    job_mode = "0770" if writable_job else "0550"
    prep_script = (
        f"exec {int(blk_r)}>&- {int(info_w)}>&-; "
        'chown 0:10001 "$1" "$2" && chmod 0550 "$1" && chmod "$4" "$2" && '
        'for f in "$2"/*; do [ -f "$f" ] && chown 0:10001 "$f" && chmod 0440 "$f"; done; '
        'chown 10001:0 "$3" && chmod 2770 "$3" && umask 027 && shift 4 && exec "$@"'
    )
    stage1 = [
        "bwrap",
        "--unshare-user",
        "--userns-block-fd",
        str(blk_r),
        "--info-fd",
        str(info_w),
        "--uid",
        "0",
        "--gid",
        "0",
        *_STAGE1_CAPS,
        "--die-with-parent",
        "--bind",
        "/",
        "/",
        "--",
        "/bin/bash",
        "-c",
        prep_script,
        "bash",
        str(runner_path),
        str(job_dir),
        str(out_dir),
        job_mode,
        "/usr/bin/setpriv",
        f"--reuid={JAIL_UID}",
        f"--regid={JAIL_UID}",
        "--clear-groups",
        "--",
        *stage2,
    ]
    cmd = [*scope_prefix, *props, *stage1]
    proc = subprocess.Popen(cmd, pass_fds=(blk_r, info_w, sec_r), stdout=subprocess.PIPE, stderr=stderr, env=ctx.env)
    os.close(blk_r)
    os.close(info_w)
    os.close(sec_r)
    startup_err: JailRefused | None = None
    try:
        _map_subids(_read_child_pid(info_r), ctx, check=True)
    except JailRefused as error:
        startup_err = _reap_failed_start(proc, unit_name, ctx.env, str(error))
    except subprocess.CalledProcessError as error:
        startup_err = _reap_failed_start(
            proc, unit_name, ctx.env, f"subordinate ID map failed: {(error.stderr or '').strip()}"
        )
    finally:
        _safe_signal_block(blk_w)
    if startup_err is not None:
        raise startup_err
    return _finish_process(proc, unit_name, ctx.env, timeout)


def _finish_process(
    proc: subprocess.Popen[bytes], unit_name: str, env: dict[str, str], timeout: float | None
) -> tuple[int, str]:
    try:
        _, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_scope(proc, unit_name, env)
        raise
    text = err.decode(errors="replace") if isinstance(err, bytes) else ""
    return proc.returncode, text


def classify_probe(attempt: str, code: int, stderr: str) -> str:
    """Turn one `nomon-runner probe <attempt>` exit code and log into `"refused"`, `"possible"`, or `"could not look"`."""
    if code == 0 and f"{attempt}: refused" in stderr:
        return "refused"
    if code == 1 and f"{attempt}: possible" in stderr:
        return "possible"
    if code == 3 or "could not look" in stderr:
        return "could not look"
    if attempt in ("process", "seccomp", "socket") and code in (-31, 159):
        return "refused"
    if attempt == "memory" and code in (-9, 137):
        return "refused"
    return f"error (exit {code})"


def require_refused(report: str) -> None:
    """Refuse to start a job if the probe report is empty or any single line is not `"refused"`."""
    lines = [line for line in report.splitlines() if line.strip()]
    if not lines:
        raise JailRefused("jail probe produced no lines")
    open_lines = [line for line in lines if line.partition(": ")[2] != "refused"]
    if open_lines:
        raise JailRefused(f"jail probe did not refuse every attempt:\n{report}")


def probe_jail(runner: Path) -> str:
    """Run every attempt of `nomon-runner probe` inside the jail and return one `<name>: <verdict>` line per attempt."""
    ctx = _host_context()
    cbpf = build_seccomp_bpf(_arch_name())
    limits = unit_limits()
    listed = subprocess.run([runner, "probe"], check=True, capture_output=True, text=True, timeout=30)
    names = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    if not names:
        raise JailRefused(f"{runner} listed no probe attempts")

    with _stage_dir() as stage:
        root_dir, job_dir, out_dir, staged_runner = _prepare_stage(stage, runner, ctx.user_cgroup)
        secret = stage / "secret"
        secret.write_bytes(b"nomon-probe-secret")
        secret.chmod(0o600)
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
            )
            lines.append(f"{name}: {classify_probe(name, rc, err)}")
    return "\n".join(lines)


def _execute_jailed(
    runner: Path,
    inner_args: list[str],
    job: Path,
    out: Path,
    *,
    stderr: BinaryIO | int | None,
    timeout: float | None,
) -> subprocess.CompletedProcess[bytes]:
    ctx = _host_context()
    cbpf = build_seccomp_bpf(_arch_name())
    limits = unit_limits()
    with _stage_dir() as stage:
        root_dir, job_dir, out_dir, staged_runner = _prepare_stage(stage, runner, ctx.user_cgroup)
        job_dir.chmod(0o700)
        for item in job.iterdir():
            if item.is_file() and not item.is_symlink():
                dest = job_dir / item.name
                shutil.copyfile(item, dest)
                dest.chmod(0o400)
        job_dir.chmod(0o500)
        rc, err_text = _run_one_attempt(
            ctx=ctx,
            limits=limits,
            cbpf=cbpf,
            root_dir=root_dir,
            runner_path=staged_runner,
            job_dir=job_dir,
            out_dir=out_dir,
            inner_args=inner_args,
            stderr=stderr,
            timeout=timeout,
        )
        for name in EXPECTED_OUTPUTS:
            produced = out_dir / name
            if produced.is_file() and not produced.is_symlink():
                shutil.copyfile(produced, out / name)
    return subprocess.CompletedProcess([str(runner), *inner_args], rc, b"", err_text.encode())


def run_in_jail(
    runner: Path,
    job: Path,
    out: Path,
    *,
    stderr: BinaryIO | int | None = None,
    timeout: float | None = None,
    without_jail: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    """Start one runner job inside the OS jail, checking `nomon-runner probe` in the same jail first.

    Refuses with `JailRefused` when the host has no jail unless `without_jail=True`, or when any probe line is not
    `"refused"`.
    """
    if without_jail:
        return subprocess.run(
            [runner, "run", job, out], check=False, stdout=subprocess.PIPE, stderr=stderr, timeout=timeout
        )
    require_refused(probe_jail(runner))
    return _execute_jailed(runner, ["run", "/job", "/out"], job, out, stderr=stderr, timeout=timeout)
