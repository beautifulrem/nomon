"""Builds a codec and writes the four files that a miner publishes (docs/formats.md, section 3).

    uv run python -m nomon.bundle FOLDER DOMAINS HOTKEY [--dirty | --commit REV]

FOLDER is the folder of the codec. DOMAINS are the letters of the domains it enters, in alphabetical order:
a for Android, n for native software, w for AI weights. HOTKEY is the address of the miner's hotkey.

The manifest names the commit and the public address of the source, so that anybody can build the modules again. So a
repository with changes that are not committed is refused; --dirty writes the files anyway, for a trial, and
--commit REV records an ancestor commit whose files under FOLDER equal HEAD. A clone whose remote `origin` has no
https address gets NO_ADDRESS in its manifest, and the command says so. The finished files are judged like a bundle
that a validator fetched, with the limits of testnet.
"""

import fcntl
import hashlib
import ipaddress
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urlsplit

from nomon.fetch import TERMS, _is_public, _sync, local
from spec.codes import Refused
from spec.entries import licensed
from spec.formats import ACCOUNT, digest, dump, fits
from spec.params import load

WASM = "wasm32-unknown-unknown"
START_PATHS = {domain: Path("codecs/start", domain) for domain in ("android", "native", "weights")}
START_HOTKEY = "5DFwbqZ2Z8dXSCHVDdXoAF5z3WV52khR4KBqPGfzcLSVxpN9"
START_SOURCE = "https://github.com/beautifulrem/nomon.git"
# The compiler of rust-toolchain.toml, as its makers ship it, for everybody who builds the modules again.
IMAGE = "docker.io/library/rust:1.100.0@sha256:e84068000361bf3d4a5ba2b7647f62893528b1eb9f847d7a23b493f5ce8ea254"
# Stands in a manifest whose source has no public address. No host of this name can exist (RFC 6761).
NO_ADDRESS = "https://source.invalid"
LIMITS = load("testnet")
# The terms of each licence that _detect_licence knows, by the SHA-256 of their words. Apache-2.0 is known with and
# without its appendix. The tests work the hashes out again from the texts.
LICENCE_TERMS = {
    "0649bc87ac07c40d996369e9e058b11734e3eedb25ae8be9e6293f1efb340353": "Apache-2.0",
    "59d8f0ba87ad9a2f1a431123c8d16646e5b89ba53653e818f16d136d77263c99": "Apache-2.0",
    "fe2a9817987f862eaced948f0468c7f51d2fedfc48c5c505b246a49a3870e9a5": "MIT",
    "971850f7f84e5dc88bd6b52e0d0c1fbffdaec4eae2fd311b1511d42bf7855c51": "BSD-2-Clause",
    "70435d703f5e4bdca9a1fa6b9291501b0dd850d2ad5457b491ce936217b1e063": "BSD-3-Clause",
}
OWN_LINE = re.compile(r"(The )?(MIT|BSD [23]-Clause) License( \(MIT\))?|Copyright .*|All rights reserved\.")
_ISOLATE_TARGET: ContextVar[bool] = ContextVar("isolate_target", default=False)


def run(*command, cwd: Path) -> str:
    isolated = ("CARGO_TARGET_DIR", "CARGO_BUILD_TARGET_DIR")
    env = {k: v for k, v in os.environ.items() if k not in isolated} if _ISOLATE_TARGET.get() else None
    return subprocess.run(command, cwd=cwd, env=env, check=True, stdout=subprocess.PIPE, text=True).stdout.strip()


def _detect_licence(data: bytes, display: Path) -> str:
    """The name of a licence, if the file has its whole terms and nothing else. The title, the lines that begin with
    "Copyright" and the line breaks may differ, because every author has their own."""
    lines = [line.strip() for line in data.decode("utf-8", errors="replace").splitlines()]
    words = " ".join(line for line in lines if not OWN_LINE.fullmatch(line)).split()
    if name := LICENCE_TERMS.get(hashlib.sha256(" ".join(words).encode()).hexdigest()):
        return name
    raise ValueError(f"Cannot identify SPDX licence in {display}: it is not the whole text of one that we know.")


def _is_make_codec(folder: Path) -> bool:
    """Whether a Makefile builds this codec, as for C, C++ and Zig. It puts both modules into build/, and beside them the
    LICENSE with the notices of the libraries that are compiled in. It also fetches a compiler that IMAGE lacks."""
    return (folder / "Makefile").is_file() and not (folder / "Cargo.toml").exists()


def _make_package(folder: Path) -> dict:
    root = repository(folder).resolve()
    rel = _relative_in_tree(folder, root)
    # The licence of a repository is not silently that of a codec that somebody else put into it.
    lic_path = _find_licence(root, rel, folder) if rel in START_PATHS.values() else root / rel / "LICENSE"
    lic_bytes = _read_regular(lic_path, (root,), LIMITS["max_manifest_bytes"], "F_SIZE")
    return {
        "name": (root / rel).name,
        "license": _detect_licence(lic_bytes, lic_path),
        "target": str((root / rel) / "build"),
        "rel": str(rel),
        "make": True,
    }


def package(folder: Path) -> dict:
    """What Cargo (or Makefile) knows about the codec in a folder. This also adds a new Cargo codec to Cargo.lock."""
    if _is_make_codec(folder):
        return _make_package(folder)
    path = folder.resolve() / "Cargo.toml"
    known = json.loads(run("cargo", "metadata", "--format-version=1", "--manifest-path", path, cwd=repository(folder)))
    return next(p for p in known["packages"] if p["manifest_path"] == str(path)) | {"target": known["target_directory"]}


def repository(folder: Path) -> Path:
    return Path(run("git", "rev-parse", "--show-toplevel", cwd=folder))


def build_command(folder: Path, *options: str) -> list[str]:
    """The command that builds the codec in the root folder of its repository."""
    rel = _relative_in_tree(folder, repository(folder).resolve())
    if _is_make_codec(folder):
        return ["make", "-C", str(rel), "build/pack.wasm", "build/unpack.wasm", "build/LICENSE"]
    path = rel / "Cargo.toml"
    return ["cargo", "build", "--release", "--locked", "--manifest-path", str(path), *options]


def build(folder: Path, target: str = "") -> tuple[Path, Path]:
    """Builds packer and unpacker, as modules or for this computer, and says where they are."""
    known = package(folder)
    root = repository(folder)
    if known.get("make"):
        if target == WASM:
            cmd = build_command(folder)
        elif not target:
            cmd = ["make", "-C", known["rel"], "native"]
        else:
            raise ValueError(f"Unsupported Makefile target: {target}")
        run(*cmd, cwd=root)
        end = ".wasm" if target == WASM else ""
        out = Path(known["target"])
        return out / f"pack{end}", out / f"unpack{end}"
    run(*build_command(folder, *(["--target", target] if target else [])), cwd=root)
    release, end = Path(known["target"], target, "release"), ".wasm" if target == WASM else ""
    pack, unpack = sorted(t["name"] for t in known["targets"] if t["kind"] == ["bin"])
    return release / (pack + end), release / (unpack + end)


_BUILD = build


SCP = re.compile(r"^[A-Za-z0-9._-]+@([A-Za-z0-9.-]+):([^/].*)$")
DNS = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
SEGMENT = re.compile(r"^(?:[A-Za-z0-9._~+-]|%[0-9A-Fa-f]{2})+$")


def _public_host(host: str | None) -> str | None:
    if not host or host in ("source.invalid", "localhost") or host.endswith(".localhost"):
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host if DNS.fullmatch(host) else None
    return (f"[{ip}]" if ip.version == 6 else str(ip)) if _is_public(host) else None


def address(remote: str) -> str:
    """The public address of a git remote, which may be written for ssh or hold a password. NO_ADDRESS without one."""
    if not remote or not re.fullmatch(r"[!-~]+", remote) or "?" in remote or "#" in remote:
        return NO_ADDRESS
    scp = None if "://" in remote else SCP.fullmatch(remote)
    is_ssh = bool(scp) or remote.lower().startswith("ssh://")
    candidate = f"https://{scp[1]}/{scp[2]}" if scp else remote
    try:
        parts = urlsplit(candidate)
        port = parts.port
    except ValueError:
        return NO_ADDRESS
    if parts.scheme not in (("ssh", "https") if is_ssh else ("https",)) or port == 0:
        return NO_ADDRESS
    host = _public_host(parts.hostname)
    segments = parts.path.rstrip("/").split("/")[1:]
    if not host or not segments or any(s in (".", "..") or not SEGMENT.fullmatch(s) for s in segments):
        return NO_ADDRESS
    place = f"{host}:{port}" if not is_ssh and port not in (None, 443) else host
    public = f"https://{place}/{'/'.join(segments)}"
    return public if fits("link", public) else NO_ADDRESS


def _relative_in_tree(path: Path, root: Path) -> Path:
    """Relative path inside `root`, refusing anything outside `root` or crossing a symbolic link."""
    base, raw = root.resolve(), Path(os.path.abspath(path))
    anchor = next((p for p in reversed((raw, *raw.parents)) if p.exists() and p.resolve() == base), None)
    if anchor is None:
        raise ValueError(f"{path} is outside the repository.")
    cur, parts = base, raw.relative_to(anchor).parts
    for part in parts:
        cur = cur / part
        if part in ("", ".", "..") or cur.is_symlink():
            raise ValueError(f"{path} may not be or cross a symbolic link.")
    return Path(*parts)


def _read_regular(path: Path, roots: tuple[Path, ...] | None, limit: int, code: str) -> bytes:
    """Read at most `limit` bytes from a regular file without following symbolic links."""
    target = path
    if roots is not None:
        target = roots[0].resolve() / _relative_in_tree(path, roots[0])
    elif path.is_symlink():
        raise ValueError(f"{path} may not be a symbolic link.")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(target, flags)
    except OSError as err:
        raise ValueError(f"{path} is not a regular file.") from err
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"{path} is not a regular file.")
        chunks, total = [], 0
        while piece := os.read(fd, min(65_536, limit + 1 - total)):
            chunks.append(piece)
            total += len(piece)
            if total > limit:
                raise Refused(code, path.name)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _snapshot(root: Path, commit: str, scratch: Path) -> Path:
    """Check out the exact files of `commit` into an isolated folder."""
    snap = scratch / "source"
    snap.mkdir()
    env = os.environ | {"GIT_INDEX_FILE": str(scratch / "index")}
    subprocess.run(["git", "read-tree", commit], cwd=root, env=env, check=True)
    subprocess.run(["git", "checkout-index", "--all", f"--prefix={snap}/"], cwd=root, env=env, check=True)
    subprocess.run(["git", "init", "--quiet"], cwd=snap, check=True)
    return snap


@contextmanager
def _locked(lock_file: Path):
    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _clear_out(out: Path, bundle_root: Path) -> None:
    if out.is_symlink() or out.is_file():
        out.unlink()
    elif out.exists():
        trash = Path(tempfile.mkdtemp(prefix=f".old-{out.name}.", dir=bundle_root))
        try:
            out.rename(trash / "out")
        finally:
            shutil.rmtree(trash, ignore_errors=True)


def _find_licence(active_root: Path, rel_folder: Path, display: Path) -> Path:
    for parent in (rel_folder, *rel_folder.parents):
        candidate = active_root / parent / "LICENSE"
        if candidate.exists() or candidate.is_symlink():
            return candidate
    raise ValueError(f"No file LICENSE in {display} or above it in the repository.")


def _collect(active_root: Path, rel_folder: Path, display: Path) -> tuple[dict, dict[str, bytes]]:
    active_folder = active_root / rel_folder
    known = package(active_folder)
    licence = _find_licence(active_root, rel_folder, display)
    licence_bytes = _read_regular(licence, (active_root,), LIMITS["max_manifest_bytes"], "F_SIZE")
    licensed(known["license"], len(licence_bytes))
    pack, unpack = build(active_folder, WASM)
    roots = (active_root,) if build is _BUILD else None
    if known.get("make"):
        licence_bytes = _read_regular(
            active_folder / "build/LICENSE", (active_root,), LIMITS["max_manifest_bytes"], "F_SIZE"
        )
        licensed(known["license"], len(licence_bytes))
    contents = {
        "LICENSE": licence_bytes,
        "pack.wasm": _read_regular(pack, roots, LIMITS["max_packer_bytes"], "B_SIZE"),
        "unpack.wasm": _read_regular(unpack, roots, LIMITS["max_unpacker_bytes"], "B_SIZE"),
    }
    return known, contents


def _resolve_commit(root: Path, rel_folder: Path, commit: str | None, dirty: bool) -> str:
    if commit is None:
        return run("git", "rev-parse", "HEAD", cwd=root)
    if dirty:
        raise ValueError("Cannot combine --dirty with --commit.")
    try:
        resolved = run("git", "rev-parse", "--verify", f"{commit}^{{commit}}", cwd=root)
    except subprocess.CalledProcessError as err:
        raise ValueError(f"Unknown commit: {commit}") from err
    if subprocess.run(["git", "merge-base", "--is-ancestor", resolved, "HEAD"], cwd=root, check=False).returncode != 0:
        raise ValueError(f"Commit {commit} is not an ancestor of HEAD.")
    if (
        subprocess.run(
            ["git", "diff", "--quiet", resolved, "HEAD", "--", str(rel_folder)], cwd=root, check=False
        ).returncode
        != 0
    ):
        raise ValueError(f"{rel_folder} differs between {commit} and HEAD.")
    return resolved


def _stage_and_publish(bundle_root: Path, out: Path, contents: dict[str, bytes], hotkey: str) -> None:
    staging = Path(tempfile.mkdtemp(prefix=f".{out.name}.", dir=bundle_root))
    try:
        for name, content in contents.items():
            (staging / name).write_bytes(content)
        local(staging, hotkey, LIMITS)
        _sync(staging)
        staging.rename(out)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    _sync(bundle_root)


def bundle(folder: Path, domains: str, hotkey: str, dirty: bool = False, *, commit: str | None = None) -> Path:
    root = repository(folder).resolve()
    rel_folder = _relative_in_tree(folder, root)
    outer = package(root / rel_folder)
    bundle_root = Path(outer["target"], "bundle")
    bundle_root.mkdir(parents=True, exist_ok=True)
    out = bundle_root / outer["name"]
    with _locked(bundle_root / f".{outer['name']}.lock"):
        _clear_out(out, bundle_root)
        changed = run("git", "status", "--porcelain", cwd=root)
        if changed and not dirty:
            raise ValueError(f"Not committed, so nobody could build these modules again:\n{changed}")
        resolved_commit = _resolve_commit(root, rel_folder, commit, dirty)
        remote = address(run("git", "config", "--default", "", "--get", "remote.origin.url", cwd=root))
        if (
            hotkey == START_HOTKEY
            and rel_folder in START_PATHS.values()
            and remote == START_SOURCE.removesuffix(".git")
        ):
            remote = START_SOURCE
        with tempfile.TemporaryDirectory() as scratch:
            active_root = root if dirty else _snapshot(root, resolved_commit, Path(scratch))
            token = _ISOLATE_TARGET.set(not dirty)
            try:
                known, contents = _collect(active_root, rel_folder, folder)
            finally:
                _ISOLATE_TARGET.reset(token)
        manifest = {
            "build": {"command": shlex.join(build_command(root / rel_folder, "--target", WASM)), "image": IMAGE},
            "domains": domains,
            "files": {k: {"sha256": hashlib.sha256(v).hexdigest(), "size": len(v)} for k, v in contents.items()},
            "hotkey": hotkey,
            "licence": known["license"],
            "name": known["name"],
            "source": {"commit": resolved_commit, "url": remote},
            "terms": TERMS,
            "v": 1,
        }
        contents["manifest.json"] = dump("manifest", manifest)
        _stage_and_publish(bundle_root, out, contents, hotkey)
    return out


def main(folder: str, domains: str, hotkey: str, *flags: str) -> None:
    dirty = False
    commit: str | None = None
    if flags == ("--dirty",):
        dirty = True
    elif len(flags) == 2 and flags[0] == "--commit" and flags[1]:
        commit = flags[1]
    elif flags and flags != ("",):
        sys.exit(__doc__)
    if not re.fullmatch(ACCOUNT, hotkey):
        raise ValueError(f"This is not an SS58 address: {hotkey}")
    out = bundle(Path(folder), domains, hotkey, dirty, commit=commit)
    for path in sorted(out.iterdir()):
        print(f"{path.stat().st_size:9} {path}")
    data = (out / "manifest.json").read_bytes()
    print("manifest hash", digest("manifest", data))
    if dirty:
        print("For a trial only: the manifest names a commit that does not hold all of these files.")
    if json.loads(data)["source"]["url"] == NO_ADDRESS:
        print(f"For a trial only: the remote `origin` has no public address, so the manifest says {NO_ADDRESS}.")


if __name__ == "__main__":
    if len(sys.argv) not in (4, 5, 6):
        sys.exit(__doc__)
    try:
        main(*sys.argv[1:])
    except ValueError as refusal:
        sys.exit(str(refusal))
