"""Run every job of a judged round again with the program that is installed now, on the validator's own files.

    python -m nomon.recompute HOME ROUND --network testnet

deploy/upgrade.py calls it after a security fix (docs/releases.md). HOME is the folder of the engine, with `rounds/`,
`blobs/`, `private/` and `start/`. `nomon verify` cannot answer this question: a round names its version of Wasmtime,
and for verify another one is a mismatch. It exits with 0 if every code, cost, fuel and hash comes out as published, with
1 if one differs, and with 2 if a job could not run here.
"""

import argparse
import json
import sys
import tempfile
import tomllib
from functools import cache
from pathlib import Path

from spec.cost import result_row
from spec.formats import RESULT_NUMBERS, encode

from .job import CannotStart, File, find_runner, run_task
from .receipts import verify_round_dir
from .round import HOST_CODES
from .season import NETWORKS
from .verdict import NotChecked
from .verify import _charge, _modules
from .versions import at, finished, versions


def recompute(home: Path, network: str, number: int, networks: dict, without_jail: bool = False) -> dict:
    rounds, runner, known = home / "rounds" / network, find_runner(), versions(network)
    folder, _ = finished(rounds, networks.get(network, {}), number)[-1]
    files = verify_round_dir(folder)["files"]
    if not files or not files["results"]:
        raise ValueError(f"round {number} has no results, so it proves nothing")
    entries = {row["entry"]: row for row in files["bundles"]}
    rules, p = {version.rules: version.p for version in known}, at(known, number).p
    # An entry that was sealed runs the tasks of earlier rounds. No correction changes the tasks of a round.
    past = {row["round"] for row in files["results"]}
    tasks = {
        (n, task["domain"], task["index"]): task
        for n in past
        for task in verify_round_dir(rounds / str(n))["files"]["tasks"]["tasks"]
    }

    @cache
    def codec(name: str, domain: str) -> tuple[dict[str, File], int]:
        """The modules of an entry, and what the runner that is installed now charges for them."""
        if entry := entries.get(name):
            copies = (home / place / entry["manifest"] for place in ("public/bundles", "private"))
            folder, own = next((copy for copy in copies if copy.is_dir()), None), rules[entry["rules"]]
        else:
            folder, own = home / "start" / domain, p
        if folder is None:
            raise NotChecked(f"no copy of the bundle of {name}")
        with tempfile.TemporaryDirectory(prefix="nomon-check-") as work:
            return _modules(folder, own)[1], _charge(folder, Path(work), runner, own, without_jail)

    differed, unstable = [], 0
    for row in files["results"]:
        if row["code"] == "X_UNSTABLE":  # one more run says nothing about it
            unstable += 1
            continue
        modules, charge = codec(row["entry"], row["domain"])
        task = tasks[row["round"], row["domain"], row["index"]]
        old, new = (
            File(home / "blobs" / task[f"{side}_tree_sha256"], task[f"{side}_tree_bytes"], task[f"{side}_tree_sha256"])
            for side in ("old", "new")
        )
        with tempfile.TemporaryDirectory(prefix="nomon-job-") as work:
            pack, unpack = run_task(runner, modules, old, new, Path(work), p, without_jail=without_jail)
        said = result_row(row, new.sha256, charge, pack, unpack, p)
        if said["code"] in HOST_CODES and said["code"] != row["code"]:
            raise NotChecked(f"this computer could not run the job of {row['entry']}: {said['code']}")
        if wrong := [name for name in ("code", *RESULT_NUMBERS) if said[name] != row[name]]:
            differed.append([row["round"], row["domain"], row["index"], row["entry"], wrong])
    return {
        "differed": differed,
        "domains": sorted({row["domain"] for row in files["results"]}),
        "jobs": len(files["results"]) - unstable,
        "round": number,
        "unstable": unstable,
        "wasmtime": runner.wasmtime,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("home", type=Path)
    parser.add_argument("round", type=int)
    parser.add_argument("--network", required=True)
    parser.add_argument("--without-jail", action="store_true", help="run codecs without the Linux jail: only our own")
    args = parser.parse_args()
    networks = tomllib.loads(NETWORKS.read_text())
    try:
        said = recompute(args.home, args.network, args.round, networks, args.without_jail)
    except (OSError, ValueError, CannotStart, NotChecked) as error:
        print(json.dumps({"error": str(error)}))
        return 2
    print(encode(said).decode())
    return int(bool(said["differed"]))


if __name__ == "__main__":
    sys.exit(main())
