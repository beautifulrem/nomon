"""Upgrade the validators one after the other (REL-05). The second one waits for a full round with equal results.

    upgrade.py first --from-round N --state FILE [options of install.py]
    upgrade.py compare --state FILE ROUND_OF_THE_FIRST ROUND_OF_THE_SECOND
    upgrade.py recompute --state FILE --advisory URL --home DIR --network NAME [--prefix DIR]
    upgrade.py next --state FILE [options of install.py]

Start it with the same words as install.py.

`first` installs the release on this validator. N is the first round that begins after that. `compare` reads the folders
of one round from the upgraded validator and from one that still runs the old version. Both have to hold a published
round from N on, with the same results, evidence, records, state and weights, byte for byte, and to come from two
validators with two programs. `next` installs the same release, and refuses until `compare` has passed. FILE of --state
goes from one validator to the next. After a difference, go back with `install.py rollback`, and begin again with
`first` when there is a new release.

`recompute` stands in for `compare` when a published advisory touches us and a full round would take too long. The
release that `first` installed runs every job of the newest published round again, on the files of this validator in the
folder of its engine (--home). It needs a round that the version before judged, and a release that changes nothing in
`spec/`. If all results are equal, `next` may follow at once. If one differs, this release goes no further.
"""

import argparse
import json
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from deploy.install import OURS, RUNNER, install, sha256
from nomon.versions import finished
from spec.codes import Refused
from spec.formats import digest, load, spec_hash

SAME = ("results.json", "evidence.json", "records.json", "state.json", "weights.json")  # docs/formats.md, section 5
# `own` is the validator's own measuring, and with it the hash of every earlier summary differs. The program differs by
# design. The files are compared one by one.
PROGRAM = ("runner", "spec", "wasmtime")
MAY_DIFFER = ("files", "own", "previous", "previous_chain", *PROGRAM)
MOST = 1 << 30


def read_round(folder: Path) -> tuple[dict, dict[str, str]]:
    """The summary of a round and the hashes of the files that validators compare, worked out from the files."""
    summary = load("round", (folder / "round.json").read_bytes(), MOST)
    hashes = {name: digest(name.removesuffix(".json"), (folder / name).read_bytes()) for name in SAME}
    if wrong := [name for name, found in hashes.items() if summary["files"].get(name) != found]:
        raise ValueError(f"{folder}: round.json gives another hash for {wrong}")
    return summary, hashes


def alike(prefix: Path, current: str, previous: str | None) -> bool:
    """Whether a round cannot tell two installed versions apart: it names the runner and the rules that judged it, and a
    release that brings new rules judges by the old ones until those begin."""
    if previous is None:
        return False
    new, old = (prefix / "versions" / version for version in (current, previous))
    return sha256(new / RUNNER) == sha256(old / RUNNER)


def differences(new: Path, old: Path) -> tuple[int, list[str]]:
    (a, files_a), (b, files_b) = read_round(new), read_round(old)
    found = [key for key in a if key not in MAY_DIFFER and a[key] != b[key]]
    return a["round"], found + [name for name in SAME if files_a[name] != files_b[name]]


def compare(state: dict, new: Path, old: Path) -> dict:
    number, wrong = differences(new, old)
    first, second = (read_round(folder)[0] for folder in (new, old))
    if first["state"] != "published":
        raise ValueError(f"round {number} was not published, so it proves nothing")
    if number < state["from_round"]:
        raise ValueError(f"round {number} began before the upgrade, which counts from round {state['from_round']}")
    if state["differed"] is not None:
        raise ValueError(f"round {state['differed']} differed with this release. It does not go further")
    if first["own"] == second["own"]:
        raise ValueError("both folders are of the same validator")
    if not state["alike"] and all(first[name] == second[name] for name in PROGRAM):
        raise ValueError("both validators ran the same program, so this says nothing about the new one")
    return state | ({"differed": number, "in": wrong} if wrong else {"equal": number})


def newest(rounds: Path, network: dict) -> Path:
    """The folder of the newest round that was judged, as its last correction left it."""
    for number in sorted((int(path.name) for path in rounds.iterdir() if path.name.isdecimal()), reverse=True):
        folder, _ = finished(rounds, network, number)[-1]
        if load("round", (folder / "round.json").read_bytes(), MOST)["state"] == "published":
            return folder
    raise ValueError(f"{rounds} has no published round")


def recompute(state: dict, prefix: Path, home: Path, network: str, advisory: str, *options: str) -> dict:
    """The exception for a critical hole: the installed release repeats the newest round of the version before."""
    if not advisory.startswith("https://"):
        raise ValueError("--advisory needs the https address of a published advisory that touches us")
    if state["differed"] is not None:
        raise ValueError(f"round {state['differed']} differed with this release. It does not go further")
    held = json.loads((prefix / OURS).read_text())
    if held["digest"] != state["digest"] or held["previous"] is None:
        raise ValueError(f"{prefix} does not have the release of `first`")
    new, old = (prefix / "versions" / held[key] for key in ("current", "previous"))
    if spec_hash(new / "spec") != spec_hash(old / "spec"):
        raise ValueError("this release changes spec/, so it waits for a full round")
    networks = tomllib.loads((new / "networks.toml").read_text())
    folder = newest(home / "rounds" / network, networks[network])
    summary, _ = read_round(folder)
    if summary["runner"] != sha256(old / RUNNER):
        raise ValueError(f"round {summary['round']} was not judged by {held['previous']}, so it proves nothing")
    command = [".venv/bin/python", "-m", "nomon.recompute", home.absolute(), summary["round"], "--network", network]
    done = subprocess.run([*map(str, command), *options], cwd=new, stdout=subprocess.PIPE, text=True, check=False)
    said = json.loads(done.stdout)
    if done.returncode not in (0, 1) or not said["jobs"]:
        raise ValueError(f"round {summary['round']} could not be repeated: {said.get('error', 'it has no jobs')}")
    if said["differed"]:
        domains = sorted({row[1] for row in said["differed"]})
        return state | {"differed": summary["round"], "in": domains}
    return state | {"equal": summary["round"], "advisory": advisory, "jobs": said["jobs"], "domains": said["domains"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("first", "compare", "next"):
        command = commands.add_parser(name)
        command.add_argument("--state", type=Path, required=True)
        if name != "compare":
            command.add_argument("--release", type=Path, required=True)
            command.add_argument("--signers", type=Path)
            command.add_argument("--prefix", type=Path, default=Path.home() / ".nomon")
            command.add_argument("--season", type=int)
    commands.choices["first"].add_argument("--from-round", type=int, required=True)
    commands.choices["first"].add_argument("--digest")
    commands.choices["compare"].add_argument("folders", type=Path, nargs=2)
    again = commands.add_parser("recompute")
    for name in ("--state", "--home"):
        again.add_argument(name, type=Path, required=True)
    again.add_argument("--prefix", type=Path, default=Path.home() / ".nomon")
    again.add_argument("--network", required=True)
    again.add_argument("--advisory", required=True)
    again.add_argument("--without-jail", action="store_true")
    args = parser.parse_args()
    try:
        if args.command in ("compare", "recompute"):
            state = json.loads(args.state.read_text())
            if args.command == "compare":
                state = compare(state, *args.folders)
            else:
                options = ["--without-jail"] if args.without_jail else []
                state = recompute(state, args.prefix.absolute(), args.home, args.network, args.advisory, *options)
            args.state.write_text(json.dumps(state, sort_keys=True) + "\n")
            if state["differed"] is not None:
                raise ValueError(
                    f"round {state['differed']} differs in {state['in']}. Go back with install.py rollback"
                )
        else:
            if args.command == "next":
                state = json.loads(args.state.read_text())
                if state["equal"] is None or state["differed"] is not None:
                    raise ValueError("no round with equal results of both versions yet")
            wanted = state["digest"] if args.command == "next" else args.digest
            done = install(args.release, args.signers, args.prefix.absolute(), wanted, args.season)
            if args.command == "first":
                state = {"differed": None, "digest": done["digest"], "equal": None, "from_round": args.from_round}
                state["alike"] = alike(args.prefix.absolute(), done["current"], done["previous"])
                args.state.write_text(json.dumps(state, sort_keys=True) + "\n")
    except (OSError, ValueError, KeyError, Refused, tarfile.TarError, subprocess.CalledProcessError) as error:
        sys.exit(f"refused: {error}")
    print(json.dumps(state, sort_keys=True))


if __name__ == "__main__":
    main()
