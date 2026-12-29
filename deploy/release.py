"""Build and sign a release (REL-02). deploy/install.py checks and installs it.

    uv run deploy/release.py build --out DIR --runner linux-x86_64=FILE [--runner ...] [--commit HASH]
    uv run deploy/release.py image --out DIR --platform linux-aarch64 --archive FILE
    uv run deploy/release.py sign --out DIR --key FILE

`build` reads the files of the program from a commit and never from the folder, so the commit that it names is what it
holds. The version is the one in pyproject.toml at that commit. The same commit and runners give the same bytes.
`image` adds a container image, as `docker save` writes it, with the digest of its content. `sign` signs SHA256SUMS,
which has the hash of every other file, with a key of OpenSSH. It does not run in CI, where no signing key may be, and
refuses a commit that is on no branch of a remote, because nobody could look at the source of such a release. It also
refuses a runner that names a folder of the computer that built it: deploy/build-runner.sh builds runners that do not.
"""

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from deploy.install import NAMESPACE, PLATFORMS, RUNNER, archive_name, sha256, version_of

# What the program reads while it runs, at the places where it looks for it.
PROGRAM = re.compile(
    r"LICENSE|\.python-version|pyproject\.toml|uv\.lock|(rules|networks|pauses)\.toml|(nomon|spec)/.+\.py|sources/.+"
    r"|rules/(\d+\.toml|frozen\.json)|runner/(Cargo\.lock|fuel\.json)|codecs/start/[a-z]+/MODULES\.sha256"
    r"|deploy/(jail/.+|nomon\.sh|settings/testnet\.toml)|research/steering/season0-input\.json"
)
CI = ("CI", "GITHUB_ACTIONS")
# Where a computer keeps the files of its user. Cargo writes such paths into a program, often with the name of the user.
PRIVATE = re.compile(rb"/(Users|home|root|Volumes|private|var/folders)/[\w./-]*")


def git(*args: str) -> bytes:
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True).stdout


def program(commit: str) -> dict[str, tuple[bytes, int]]:
    """{path: (content, mode)} of the program at a commit."""
    rows = [row.split("\t") for row in git("ls-tree", "-r", "-z", commit).decode().split("\0") if row]
    modes = {name: head.split()[0] for head, name in rows if PROGRAM.fullmatch(name)}
    if wrong := [name for name, mode in modes.items() if mode not in ("100644", "100755")]:
        raise ValueError(f"not regular files: {wrong}")
    return {name: (git("show", f"{commit}:{name}"), int(mode[-3:], 8)) for name, mode in modes.items()}


def write_archive(path: Path, files: dict[str, tuple[bytes, int]]) -> None:
    """The same files give the same bytes: sorted, without owner, and with the time zero."""
    with (
        path.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as packed,
        tarfile.open(fileobj=packed, mode="w", format=tarfile.GNU_FORMAT) as tar,
    ):
        for name, (content, mode) in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(content), mode
            tar.addfile(info, io.BytesIO(content))


def components(uv_lock: str, cargo_lock: str) -> list[dict[str, str]]:
    """The packages that run: what nomon needs from uv.lock without the tools of the developers, and all of the runner."""
    locked = {row["name"]: row for row in tomllib.loads(uv_lock)["package"]}
    needed, open_ = set(), ["nomon"]
    while open_:
        name = open_.pop()
        if name not in needed:
            needed.add(name)
            open_ += [wish["name"] for wish in locked[name].get("dependencies", [])]
    found = [
        {
            "kind": "pypi",
            "name": n,
            "version": locked[n]["version"],
            "sha256": locked[n].get("sdist", {}).get("hash", ""),
        }
        for n in needed - {"nomon"}
    ]
    found += [
        {"kind": "cargo", "name": row["name"], "version": row["version"], "sha256": row["checksum"]}
        for row in tomllib.loads(cargo_lock)["package"]
        if "checksum" in row
    ]
    rows = [row | {"sha256": row["sha256"].removeprefix("sha256:")} for row in found]
    return sorted(rows, key=lambda row: (row["kind"], row["name"], row["version"]))


def address(row: dict[str, str]) -> str:
    return f"pkg:{row['kind']}/{row['name']}@{row['version']}"


def cyclonedx(version: str, rows: list[dict[str, str]]) -> dict:
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {"component": {"type": "application", "name": "nomon", "version": version}},
        "components": [
            {"type": "library", "name": row["name"], "version": row["version"], "purl": address(row)}
            | ({"hashes": [{"alg": "SHA-256", "content": row["sha256"]}]} if row["sha256"] else {})
            for row in rows
        ],
    }


def spdx(version: str, commit: str, created: str, rows: list[dict[str, str]]) -> dict:
    return {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": f"nomon-{version}",
        "documentNamespace": f"https://nomon.invalid/spdx/{version}/{commit}",
        "creationInfo": {"creators": ["Tool: deploy/release.py"], "created": created},
        "packages": [
            {
                "SPDXID": f"SPDXRef-package-{number}",
                "name": row["name"],
                "versionInfo": row["version"],
                "downloadLocation": "NOASSERTION",
                "externalRefs": [
                    {
                        "referenceCategory": "PACKAGE-MANAGER",
                        "referenceType": "purl",
                        "referenceLocator": address(row),
                    }
                ],
            }
            | ({"checksums": [{"algorithm": "SHA256", "checksumValue": row["sha256"]}]} if row["sha256"] else {})
            for number, row in enumerate(rows, 1)
        ],
    }


def write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def seal(out: Path) -> None:
    """Write SHA256SUMS over everything in the folder. A signature of before no longer fits, so it may not be there."""
    if (out / "SHA256SUMS.sig").exists():
        raise ValueError("this release is signed already")
    names = sorted(path.name for path in out.iterdir() if path.name != "SHA256SUMS")
    (out / "SHA256SUMS").write_text("".join(f"{sha256(out / name)}  {name}\n" for name in names))


def build(out: Path, runners: dict[str, Path], commit: str) -> dict:
    if unknown := runners.keys() - set(PLATFORMS):
        raise ValueError(f"unknown platforms: {sorted(unknown)}")
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"{out} is not empty")
    commit = git("rev-parse", "--verify", f"{commit}^{{commit}}").decode().strip()
    files = program(commit)
    version = tomllib.loads(files["pyproject.toml"][0].decode())["project"]["version"]
    version_of(version)
    networks = tomllib.loads(files["networks.toml"][0].decode()).values()
    seasons = [network["last_season"] for network in networks if "last_season" in network]
    if not seasons:
        raise ValueError("networks.toml names no last_season")
    out.mkdir(parents=True, exist_ok=True)
    for platform, runner in runners.items():
        members = files | {RUNNER: (runner.read_bytes(), 0o755)}
        write_archive(out / archive_name(version, platform), members)
    rows = components(files["uv.lock"][0].decode(), files["runner/Cargo.lock"][0].decode())
    created = datetime.fromtimestamp(int(git("show", "-s", "--format=%ct", commit)), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    write_json(out / "sbom.cdx.json", cyclonedx(version, rows))
    write_json(out / "sbom.spdx.json", spdx(version, commit, created, rows))
    toolchain = tomllib.loads(git("show", f"{commit}:rust-toolchain.toml").decode())["toolchain"]["channel"]
    provenance = {
        "commit": commit,
        "images": [],
        "last_season": min(seasons),
        "python": files[".python-version"][0].decode().strip(),
        "runners": {platform: sha256(path) for platform, path in runners.items()},
        "rust": toolchain,
        "v": 1,
        "version": version,
    }
    write_json(out / "provenance.json", provenance)
    seal(out)
    return provenance


def image_ids(archive: Path) -> dict[str, str]:
    """Two digests of an image that `docker save` wrote: of its manifest and of its settings. Docker calls the loaded
    image by one or the other, which depends on how it stores images."""
    with tarfile.open(archive) as tar:

        def blob(digest: str) -> bytes:
            member = tar.extractfile(f"blobs/sha256/{digest.removeprefix('sha256:')}")
            content = member.read() if member else b""
            if hashlib.sha256(content).hexdigest() != digest.removeprefix("sha256:"):
                raise ValueError(f"{archive.name}: the content of {digest} is not what it says")
            return content

        index = tar.extractfile("index.json")
        rows = json.loads(index.read())["manifests"] if index else []
        while len(rows) == 1 and "manifests" in (inner := json.loads(blob(rows[0]["digest"]))):
            rows = [row for row in inner["manifests"] if row.get("platform", {}).get("os") != "unknown"]
        if len(rows) != 1:
            raise ValueError(f"{archive.name}: one image is allowed, and it has {len(rows)}")
        return {"manifest": rows[0]["digest"], "config": json.loads(blob(rows[0]["digest"]))["config"]["digest"]}


def add_image(out: Path, platform: str, archive: Path) -> dict:
    provenance = json.loads((out / "provenance.json").read_text())
    name = archive_name(provenance["version"], platform).replace(".tar.gz", ".image.tar")
    row = {"file": name, "platform": platform} | image_ids(archive)
    (out / name).write_bytes(archive.read_bytes())
    provenance["images"] = [i for i in provenance["images"] if i["platform"] != platform] + [row]
    write_json(out / "provenance.json", provenance)
    seal(out)
    return row


def build_again(out: Path, said: dict, work: Path, again: Path) -> None:
    """The same release from its commit. The runners and the images come from the release: nobody can build them to the
    same bytes yet (REL-03)."""
    runners = {}
    for platform in said["runners"]:
        with tarfile.open(out / archive_name(said["version"], platform)) as tar:
            member = tar.extractfile(RUNNER)
            runners[platform] = work / platform
            runners[platform].write_bytes(member.read() if member else b"")
        if found := PRIVATE.search(runners[platform].read_bytes()):
            raise ValueError(f"the runner for {platform} names {found[0].decode()}")
    build(again, runners, said["commit"])
    for row in said["images"]:
        add_image(again, row["platform"], out / row["file"])


def sign(out: Path, key: Path) -> dict:
    if found := [name for name in CI if os.environ.get(name)]:
        raise ValueError(f"no signing in CI ({found[0]} is set)")
    said = json.loads((out / "provenance.json").read_text())
    commit = said["commit"]
    if not git("branch", "--remotes", "--contains", commit):
        raise ValueError(f"commit {commit} is not published")
    if (out / "SHA256SUMS.sig").exists():
        raise ValueError("this release is signed already")
    with tempfile.TemporaryDirectory() as work:
        again = Path(work, "again")
        build_again(out, said, Path(work), again)
        names = sorted({path.name for folder in (out, again) for path in folder.iterdir()})
        if wrong := [
            n for n in names if not all((f / n).is_file() for f in (out, again)) or sha256(out / n) != sha256(again / n)
        ]:
            raise ValueError(f"commit {commit} does not give these files: {wrong}")
    command = ["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", NAMESPACE, str(out / "SHA256SUMS")]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    if done.returncode:
        raise ValueError(done.stderr.strip())
    return {"signed": sha256(out / "SHA256SUMS")}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("build", "image", "sign"):
        commands.add_parser(name).add_argument("--out", type=Path, required=True)
    building, imaging, signing = (commands.choices[name] for name in ("build", "image", "sign"))
    building.add_argument("--runner", action="append", required=True, metavar="PLATFORM=FILE")
    building.add_argument("--commit", default="HEAD")
    imaging.add_argument("--platform", choices=PLATFORMS, required=True)
    imaging.add_argument("--archive", type=Path, required=True)
    signing.add_argument("--key", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "build":
            runners = {platform: Path(file) for platform, _, file in (r.partition("=") for r in args.runner)}
            said = build(args.out, runners, args.commit)
        elif args.command == "image":
            said = add_image(args.out, args.platform, args.archive)
        else:
            said = sign(args.out, args.key)
    except (OSError, ValueError, KeyError, tarfile.TarError, subprocess.CalledProcessError) as error:
        sys.exit(f"error: {error}")
    print(json.dumps(said, sort_keys=True))


if __name__ == "__main__":
    main()
