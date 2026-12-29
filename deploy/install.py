"""Check, install, roll back and remove a signed release (REL-02, REL-05, REL-11).

    install.py verify   --release FOLDER --signers FILE [--digest HASH]
    install.py install  --release FOLDER [--signers FILE] [--digest HASH] [--season N] [--prefix DIR]
    install.py image    --release FOLDER --signers FILE [--digest HASH] [--season N]
    install.py rollback [--prefix DIR]
    install.py remove   [--prefix DIR]

Start it with `uv run --no-project --no-config --python 3.14 python -I`, so that no module and no project in the folder
where you stand runs. Never stand in the folder of the release: uv would run a Python from a `.venv` there. It needs uv and the ssh-keygen of OpenSSH, and nothing else of this repository. FILE is a list of allowed signers
as ssh-keygen reads it. Take this program and that list from the repository and never from the place of the release: a
changed release could bring a program that accepts it. DIR is ~/.nomon if not given.

`install` refuses what is not signed, was changed, is older than what is installed, or no longer supports the season.
It puts the new version beside the old one, tries it, and only then turns DIR/nomon to it. The version before stays for
`rollback`, and older ones go. The first install keeps the list of signers, and an upgrade has to fit that one. If a
call was cut off, call it again. `image` loads the container image of a release into Docker if it is the signed one,
tries it and prints its digest. Nothing here runs by itself: there is no automatic update.
"""

import sys

if __name__ == "__main__" and not sys.flags.safe_path:
    del sys.path[0]  # the folder of this file, where somebody may have put a module that runs before every check

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import time
from pathlib import Path

NAMESPACE = "nomon-release"
IDENTITY = "nomon-release"  # the name of the signer in the list of allowed signers
PLATFORMS = ("linux-aarch64", "linux-x86_64", "macos-aarch64")
RUNNER = "runner/target/release/nomon-runner"  # where nomon/job.py looks for it
NEEDED = {"provenance.json", "sbom.cdx.json", "sbom.spdx.json"}
OURS = "install.json"  # what holds. A folder without this file was not made here, and is never removed
SIGNERS = "allowed_signers"  # those of the first install


def sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def version_of(text: str) -> tuple[int, ...]:
    if not re.fullmatch(r"\d+\.\d+\.\d+", text):
        raise ValueError(f"not a version: {text!r}")
    return tuple(int(part) for part in text.split("."))


def archive_name(version: str, system: str) -> str:
    return f"nomon-{version}-{system}.tar.gz"


def this_platform() -> str:
    machine = {"arm64": "aarch64", "amd64": "x86_64"}.get(platform.machine().lower(), platform.machine().lower())
    found = f"{ {'Darwin': 'macos'}.get(platform.system(), platform.system().lower()) }-{machine}"
    if found not in PLATFORMS:
        raise ValueError(f"no release for {found}")
    return found


def verify(release: Path, signers: Path, digest: str | None = None) -> dict:
    """What a release says about itself, after its signature and the hash of every file were checked."""
    sums, signature = release / "SHA256SUMS", release / "SHA256SUMS.sig"
    if not signature.is_file():
        raise ValueError("this release is not signed")
    listed = sums.read_bytes()
    command = ["ssh-keygen", "-Y", "verify", "-f", str(signers), "-I", IDENTITY, "-n", NAMESPACE, "-s", str(signature)]
    done = subprocess.run(command, input=listed, capture_output=True, check=False)
    if done.returncode:
        raise ValueError(f"the signature is not valid: {(done.stderr + done.stdout).decode(errors='replace').strip()}")
    digest_found = hashlib.sha256(listed).hexdigest()
    if digest and digest != digest_found:
        raise ValueError(f"this is release {digest_found} and not {digest}")
    hashes = {}
    for line in listed.decode().splitlines():
        expected, _, name = line.partition("  ")
        if not re.fullmatch(r"[0-9a-f]{64}", expected) or not re.fullmatch(r"[\w.-]+", name) or name.startswith("."):
            raise ValueError(f"SHA256SUMS has a line that cannot be read: {line!r}")
        path = release / name
        if path.is_symlink() or not path.is_file() or sha256(path) != expected:
            raise ValueError(f"{name} is not the file that was signed")
        hashes[name] = expected
    if missing := NEEDED - hashes.keys():
        raise ValueError(f"the release lacks {sorted(missing)}")
    return json.loads((release / "provenance.json").read_text()) | {"digest": digest_found, "files": hashes}


def accept(release: Path, signers: Path, digest: str | None, season: int | None) -> dict:
    """`verify`, and what the signature does not say: whether this is the release that you want."""
    said = verify(release, signers, digest)
    if not digest:
        print(
            f"WARNING: no --digest given. The signature shows who made this release, and not that it is the newest one. "
            f"This is version {said['version']}, digest {said['digest']}, for use up to season {said['last_season']}. "
            f"Compare it with docs/releases.md in the repository.",
            file=sys.stderr,
        )
    if season is not None and season > said["last_season"]:
        raise ValueError(
            f"{said['version']} supports season {said['last_season']} at most, and this is season {season}"
        )
    return said


def unpack(archive: Path, target: Path) -> None:
    with tarfile.open(archive, "r:gz") as tar:
        if wrong := [member.name for member in tar if not member.isfile()]:
            raise ValueError(f"the archive has more than files: {wrong}")
        tar.extractall(target, filter="data")


def prepare(folder: Path) -> None:
    """Install the locked packages with their hashes, and see that the program starts and that the runner belongs to it."""
    clean = {
        k: v
        for k, v in os.environ.items()
        if k not in ("NOMON_RUNNER", "PYTHONPATH", "UV_PROJECT_ENVIRONMENT", "VIRTUAL_ENV")
    }
    for command in (
        # Without --no-build and --no-install-project uv would run programs that uv.lock does not name.
        [
            "uv",
            "sync",
            "--quiet",
            "--locked",
            "--no-dev",
            "--no-build",
            "--no-install-project",
            "--project",
            str(folder),
        ],
        [str(folder / "deploy/nomon.sh"), "--help"],
        [str(folder / ".venv/bin/python"), "-c", "from nomon.job import find_runner; find_runner()"],
    ):
        done = subprocess.run(command, cwd=folder, env=clean, capture_output=True, text=True, check=False)
        if done.returncode:
            raise ValueError(f"{' '.join(command)}: {(done.stderr or done.stdout).strip()[-1000:]}")


def turn(link: Path, target: str) -> None:
    """Replace a symbolic link in one step, so that there is no moment without it."""
    new = link.with_name(f".{link.name}.new")
    new.unlink(missing_ok=True)
    new.symlink_to(target)
    new.replace(link)


def installed(prefix: Path) -> dict:
    state = prefix / OURS
    return json.loads(state.read_text()) if state.is_file() else {"current": None, "previous": None, "v": 1}


def replace(path: Path, content: bytes) -> None:
    new = path.with_name(f".{path.name}.new")
    new.write_bytes(content)
    new.replace(path)


def write_state(prefix: Path, state: dict) -> None:
    replace(prefix / OURS, (json.dumps(state, sort_keys=True) + "\n").encode())


def settle(prefix: Path) -> bool:
    """Let the links follow install.json, which is written first. Returns whether a call before was cut off there."""
    links = {"current": f"versions/{installed(prefix)['current']}", "nomon": "current/deploy/nomon.sh"}
    late = [n for n, to in links.items() if not (prefix / n).is_symlink() or os.readlink(prefix / n) != to]
    for name in late:
        turn(prefix / name, links[name])
    return bool(late)


def prune(prefix: Path) -> None:
    """Remove the versions that install.json does not name: older ones, and those of an install that was cut off."""
    state = installed(prefix)
    for old in (prefix / "versions").glob("*"):
        if old.name not in (state["current"], state["previous"]):
            shutil.rmtree(old)


def install(release: Path, signers: Path | None, prefix: Path, digest: str | None, season: int | None) -> dict:
    before, kept = installed(prefix), prefix / SIGNERS
    if before["current"]:
        if signers and signers.read_bytes() != kept.read_bytes():
            raise ValueError(
                f"{signers} are not the signers of the first install, {kept}. If you trust the new list, for example "
                f"because a key was stolen, call `remove` and install again"
            )
        signers = kept
    if signers is None:
        raise ValueError("the first install needs --signers")
    said = accept(release, signers, digest, season)
    version = said["version"]
    if before["current"]:
        settle(prefix)
        if before.get("digest") == said["digest"]:
            prune(prefix)
            return before
        if version_of(version) <= version_of(before["current"]):
            raise ValueError(f"{before['current']} is installed, and {version} is not newer. `rollback` goes back")
        if version == before.get("left"):
            print(f"WARNING: you went back from {version} before. This installs it again.", file=sys.stderr)
    name = archive_name(version, this_platform())
    if name not in said["files"]:
        raise ValueError(f"the release has no {name}")
    if not (prefix / OURS).is_file():
        if prefix.exists() and any(path.name != f".{OURS}.new" for path in prefix.iterdir()):
            raise ValueError(f"{prefix} has files that are not ours")
        prefix.mkdir(parents=True, exist_ok=True)
        write_state(prefix, before)
    prune(prefix)
    target = prefix / "versions" / version
    target.mkdir(parents=True)
    try:
        unpack(release / name, target)
        prepare(target)
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        if not before["current"]:
            remove(prefix)
        raise
    if not before["current"]:
        replace(kept, signers.read_bytes())
    state = {
        "current": version,
        "digest": said["digest"],
        "previous": before["current"],
        "previous_digest": before.get("digest"),
        "v": 1,
    }
    write_state(prefix, state)
    settle(prefix)
    prune(prefix)
    return state


def rollback(prefix: Path) -> dict:
    """Back to the version before. A second call goes nowhere, because the version that failed is not a way back."""
    started, state = time.monotonic(), installed(prefix)
    if state["previous"]:
        prepare(prefix / "versions" / state["previous"])
        state = {
            "current": state["previous"],
            "digest": state.get("previous_digest"),
            "left": state["current"],
            "previous": None,
            "v": 1,
        }
        write_state(prefix, state)
        settle(prefix)
    elif not state["current"] or not settle(prefix):
        raise ValueError(f"{prefix} has no version to go back to")
    return state | {"seconds": round(time.monotonic() - started, 3)}


def remove(prefix: Path) -> dict:
    if not (prefix / OURS).is_file():
        raise ValueError(f"{prefix} was not made by this program")
    if (prefix / "versions").exists():
        shutil.rmtree(prefix / "versions")
    for name in ("nomon", "current", SIGNERS, OURS):  # OURS last, or a second call would refuse
        (prefix / f".{name}.new").unlink(missing_ok=True)
        (prefix / name).unlink(missing_ok=True)
    if not any(prefix.iterdir()):
        prefix.rmdir()
    return {"removed": str(prefix)}


def load_image(release: Path, signers: Path, digest: str | None, season: int | None) -> dict:
    """Give Docker the image of a signed release, and say under which digest it runs there."""
    said = accept(release, signers, digest, season)
    machine = this_platform().split("-")[1]
    row = next((i for i in said["images"] if i["platform"] == f"linux-{machine}"), None)
    if row is None or row["file"] not in said["files"]:
        raise ValueError(f"the release has no image for linux-{machine}")
    done = subprocess.run(["docker", "load", "--quiet", "--input", str(release / row["file"])], check=True,
                          capture_output=True, text=True)  # fmt: skip
    name = done.stdout.strip().split(": ", 1)[1]
    asked = ["docker", "image", "inspect", "--format", "{{.Id}}", name]
    found = subprocess.run(asked, check=True, capture_output=True, text=True).stdout.strip()
    if found not in (row["manifest"], row["config"]):
        raise ValueError(f"Docker loaded {found}, and the signed image is {row['manifest']}")
    subprocess.run(["docker", "run", "--rm", "--network=none", found, "--help"], check=True, capture_output=True)
    return {"image": found, "version": said["version"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("verify", "install", "image", "rollback", "remove"):
        command = commands.add_parser(name)
        if name in ("verify", "install", "image"):
            command.add_argument("--release", type=Path, required=True)
            command.add_argument("--signers", type=Path, required=name != "install")
            command.add_argument("--digest", help="the SHA-256 of SHA256SUMS that you expect")
        if name in ("install", "rollback", "remove"):
            command.add_argument("--prefix", type=Path, default=Path.home() / ".nomon")
        if name in ("install", "image"):
            command.add_argument("--season", type=int, help="the season that runs now")
    args = parser.parse_args()
    try:
        if args.command == "verify":
            said = verify(args.release, args.signers, args.digest)
        elif args.command == "install":
            said = install(args.release, args.signers, args.prefix.absolute(), args.digest, args.season)
        elif args.command == "image":
            said = load_image(args.release, args.signers, args.digest, args.season)
        elif args.command == "rollback":
            said = rollback(args.prefix.absolute())
        else:
            said = remove(args.prefix.absolute())
    except (OSError, ValueError, KeyError, tarfile.TarError, subprocess.CalledProcessError) as error:
        sys.exit(f"refused: {error}")
    print(json.dumps(said, sort_keys=True))


if __name__ == "__main__":
    main()
