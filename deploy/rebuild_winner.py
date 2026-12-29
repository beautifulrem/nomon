"""Build a winning codec again from its source, and publish it if the modules are the same (FET-06).

    uv run deploy/rebuild_winner.py --bundle DIR --out DIR [--source REPOSITORY]

It takes the commit, the image and the command from the manifest, and the source from there too unless --source names a
clone. The command runs twice in one container. The first run may download what it needs, such as a compiler. Then every
module is deleted, the network is cut off, and only what the second run makes counts. Files of the source that already
are one of the modules are deleted before, because a copy proves nothing.

Only equal bytes are published: OUT/<hash of the manifest>/ gets the four files of the bundle, the source as an archive
and rebuild.json. Exit code: 0 the same, 1 not the same or refused.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nomon.fetch import local
from spec.codes import Refused
from spec.formats import load
from spec.params import load as limits

MODULES = ("pack.wasm", "unpack.wasm")
SECONDS = 1800  # for each of the two runs
# The command is a stranger's. The capabilities are those that tar needs to unpack an archive as root.
LIMITS = ["--cpus=3", "--memory=3g", "--pids-limit=1024", "--security-opt=no-new-privileges", "--cap-drop=ALL"]
LIMITS += ["--cap-add=CHOWN", "--cap-add=DAC_OVERRIDE", "--cap-add=FOWNER"]


def check_out(source: str, commit: str, folder: Path) -> None:
    """The files of one commit. Only https and local folders: git knows ways to an address that start a program."""
    env = os.environ | {"GIT_ALLOW_PROTOCOL": "https:file", "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1"}
    subprocess.run(["git", "clone", "--quiet", "--no-checkout", "--", source, str(folder)], env=env, check=True)
    subprocess.run(["git", "-C", str(folder), "checkout", "--quiet", "--detach", commit], env=env, check=True)


def drop_copies(folder: Path, wanted: set[str]) -> list[str]:
    """Delete the files that are one of the wanted modules, and name them."""
    files = [path for path in folder.rglob("*") if path.is_file() and not path.is_symlink()]
    copies = [path for path in files if hashlib.sha256(path.read_bytes()).hexdigest() in wanted]
    for path in copies:
        path.unlink()
    return sorted(str(path.relative_to(folder)) for path in copies)


def in_container(image: str, command: str, source: Path, out: Path) -> None:
    """Run the command twice, the second time without the network, and copy the modules of the second run to `out`."""

    def docker(*args: str, seconds: int = 120) -> str:
        done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=seconds, check=False)
        if done.returncode:
            raise ValueError(f"docker {args[0]}: {(done.stderr or done.stdout).strip()[-1500:]}")
        return done.stdout.strip()

    network = docker("network", "create", f"nomon-rebuild-{os.getpid()}")
    try:
        wait = ["sleep", str(2 * SECONDS + 600)]
        box = docker("run", "--detach", "--rm", "--network", network, *LIMITS, image, *wait, seconds=900)
        try:
            docker("exec", box, "mkdir", "/source")
            docker("cp", f"{source}/.", f"{box}:/source")
            run = ["exec", "--workdir", "/source"]
            docker(*run, box, "sh", "-c", command, seconds=SECONDS)
            docker(*run, box, "find", ".", "-name", "*.wasm", "-type", "f", "-delete")
            docker("network", "disconnect", "--force", network, box)
            docker(*run, "--env", "CARGO_NET_OFFLINE=true", box, "sh", "-c", command, seconds=SECONDS)
            made = docker(*run, box, "find", ".", "-name", "*.wasm", "-type", "f").splitlines()
            for number, name in enumerate(made):
                docker("cp", f"{box}:/source/{name}", str(out / f"{number}.wasm"))
        finally:
            subprocess.run(["docker", "rm", "--force", box], capture_output=True, check=False)
    finally:
        subprocess.run(["docker", "network", "rm", network], capture_output=True, check=False)


def rebuild(
    bundle: Path, out: Path, source: str | None = None, build: Callable[[str, str, Path, Path], None] = in_container
) -> dict:
    p = limits("testnet")
    _, name = local(bundle, None, p)
    manifest = load("manifest", (bundle / "manifest.json").read_bytes(), p["max_manifest_bytes"])
    commit, target = manifest["source"]["commit"], out / name
    if target.exists():
        raise ValueError(f"{target} is published already")
    wanted = {module: manifest["files"][module]["sha256"] for module in MODULES}
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out, prefix=".rebuild-") as scratch:
        folder, made, ready = (Path(scratch, part) for part in ("source", "made", "ready"))
        check_out(source or manifest["source"]["url"], commit, folder)
        history = (folder / ".git").rename(Path(scratch, "history"))  # a module in an old commit proves nothing either
        made.mkdir()
        copies = drop_copies(folder, set(wanted.values()))
        build(manifest["build"]["image"], manifest["build"]["command"], folder, made)
        found = {hashlib.sha256(path.read_bytes()).hexdigest() for path in made.iterdir()}
        if missing := [module for module, sha256 in wanted.items() if sha256 not in found]:
            raise ValueError(f"not reproduced: {', '.join(missing)}. The build made {sorted(found)}")
        shutil.copytree(bundle, ready)
        with (ready / "source.tar.gz").open("wb") as file:
            command = ["git", "--git-dir", str(history), "archive", "--format=tar.gz", commit]
            subprocess.run(command, stdout=file, check=True)
        receipt = {"build": manifest["build"], "bundle": name, "commit": commit, "copies": copies, "modules": wanted}
        receipt |= {"source_sha256": hashlib.sha256((ready / "source.tar.gz").read_bytes()).hexdigest(), "v": 1}
        (ready / "rebuild.json").write_text(json.dumps(receipt, sort_keys=True) + "\n")
        ready.rename(target)
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--source")
    args = parser.parse_args()
    try:
        print(json.dumps(rebuild(args.bundle, args.out, args.source), sort_keys=True))
    except (OSError, ValueError, Refused, subprocess.SubprocessError) as error:
        sys.exit(f"refused: {error}")


if __name__ == "__main__":
    main()
