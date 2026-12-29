"""Round 1 of testnet again, from its files and the two Debian packages of its task.

    uv run --locked research/thin-line/recompute.py WORK

WORK is a new folder. The command builds our codec from its source, takes the two packages from the archive of Debian
by their SHA-256, unpacks them, makes the patch, and then lets `nomon.thin` compare trees, patch, fuel, cost, record
book, both weight plans and the rows that the chain returned with the signed files. README.md says what is only hashed.
Exit 0 only if every one of them is equal. Run again on the same WORK, it needs no network. No wallet is used.

It needs the runner (`cargo build --release` in runner/) and the tools of codecs/start/native/README.md.
"""

import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen

from nomon.bundle import START_PATHS, WASM, build
from nomon.job import find_runner
from nomon.sources.tasks import _prepare_candidate
from nomon.thin import _score_pair, _store_path, recompute
from spec.params import load

HERE = Path(__file__).resolve().parent
ROOT, ROUND = HERE.parents[1], HERE / "round-1"
# The mirror drops old builds. This is the state of the archive in which both stood.
MIRROR, ARCHIVE = "https://deb.debian.org/debian/", "https://snapshot.debian.org/archive/debian/20261226T151646Z/"


def stage(work: Path) -> None:
    """What the signed files only name by hash: bundle, packages, trees and patch."""
    p, receipt = load("testnet"), json.loads((ROUND / "receipt.json").read_bytes())
    task, objects, bundle = receipt["task"], work / "sha256", work / "bundles" / receipt["bundle"]
    objects.mkdir(parents=True, exist_ok=True)
    bundle.mkdir(parents=True, exist_ok=True)
    for file in ROUND.iterdir():
        shutil.copy(file, bundle if file.name == "manifest.json" else work)
    pack, unpack = build(ROOT / START_PATHS["native"], WASM)
    for file in (pack, unpack, pack.with_name("LICENSE")):
        shutil.copy(file, bundle)
    stored = {}
    for url, size, sha256, _ in task["old_files"] + task["new_files"]:
        stored[url] = objects / sha256
        if not stored[url].exists():
            with urlopen(url.replace(MIRROR, ARCHIVE), timeout=60) as reply:
                data = reply.read(size + 1)
            if hashlib.sha256(data).hexdigest() != sha256:
                sys.exit(f"{url}: another file than the round names")
            stored[url].write_bytes(data)
    with tempfile.TemporaryDirectory() as name:
        slot = Path(name)
        _prepare_candidate(task, slot, p, lambda url, path, *_: shutil.copyfile(stored[url], path), True)
        old, new = (_store_path(objects, slot / f"{side}.tree") for side in ("old", "new"))
    manifest = json.loads((bundle / "manifest.json").read_bytes())
    _score_pair(find_runner(), bundle, manifest, old, new, 1, objects, p, jailed=sys.platform == "linux")


def main(work: Path) -> None:
    stage(work)
    print(json.dumps(recompute(work), indent=1, sort_keys=True))
    print("Round 1: everything that was computed again is equal, and every signature and hash holds.", file=sys.stderr)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
