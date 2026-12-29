"""What the public tools need for the tasks of a published round (SCO-09).

    uv run --locked python deploy/public_tools.py rounds/testnet/3 [--kept rounds/source-cache]

Fetches the tasks again, runs each tool of `nomon bench` on them, and writes the rows of the round into `public.json`
beside the round folders. Nobody signs this file and no validator compares it: anybody can make it again. Sizes come out
the same everywhere. Time and memory belong to the computer named in the row.
"""

import argparse
import json
import platform
import shutil
import tempfile
from collections.abc import Callable
from hashlib import file_digest
from pathlib import Path

from nomon.bench import public_tools, run_public
from nomon.fetch import Reply, download, download_name
from nomon.job import File
from nomon.sources.tasks import restore_task
from spec.formats import load
from spec.params import load as parameters

TOOLS = ("bsdiff", "hdiffz", "xdelta3", "zstd_patch")  # those that start from the old version


def from_kept(kept: Path | None, task: dict) -> Callable:
    """A download that first looks into the folder of source files that a validator keeps (docs/formats.md, section 5)."""
    hashes = {url: sha256 for url, _, sha256, _ in task["old_files"] + task["new_files"]}

    def get(url: str, path: Path, size: int, *more, headers: dict | None = None) -> Reply:
        name = download_name(url, headers) if headers else hashes.get(url)  # none for a look whether the host is up
        if not (kept and name and (kept / name).is_file()):
            return download(url, path, size, *more, headers=headers)
        shutil.copyfile(kept / name, path)
        return Reply(url, None, None, path.stat().st_size, file_of(path).sha256)

    return get


def file_of(path: Path) -> File:
    with path.open("rb") as data:
        return File(path, path.stat().st_size, file_digest(data, "sha256").hexdigest())


def measure(folder: Path, kept: Path | None) -> list[dict]:
    p = parameters(json.loads((folder / "round.json").read_bytes())["network"])
    head, tasks, candidates = (
        load(name, (folder / f"{name}.json").read_bytes(), p["max_round_file_bytes"])
        for name in ("round", "tasks", "candidates")
    )
    rows, machine = [], f"{platform.system()} {platform.machine()}"
    for task in tasks["tasks"]:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            restore_task(candidates, head["selection_hash"], task, work, p, from_kept(kept, task))
            old, new = (file_of(next(work.glob(f"*/*/{side}.tree"))) for side in ("old", "new"))
            if (old.sha256, new.sha256) != (task["old_tree_sha256"], task["new_tree_sha256"]):
                raise SystemExit(f"{task['domain']} {task['index']}: these are not the trees of the round")
            known = {"domain": task["domain"], "index": task["index"], "machine": machine, "round": head["round"]}
            commands = public_tools(old, new)
            rows += [known | run_public(name, commands[name], old, new, work) for name in TOOLS]
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path, help="the folder of one round")
    parser.add_argument("--kept", type=Path, help="source files by hash; what is not there is downloaded")
    args = parser.parse_args()
    number, rows = json.loads((args.folder / "round.json").read_bytes())["round"], measure(args.folder, args.kept)
    path = args.folder.parent / "public.json"
    known = json.loads(path.read_bytes()) if path.exists() else []
    rows = sorted([row for row in known if row["round"] != number] + rows, key=lambda row: row["round"])
    path.write_text(json.dumps(rows, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
