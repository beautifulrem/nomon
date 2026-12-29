"""The public tree of the rounds: `python -m nomon.public --help`.

The engine's folders come in, checked and signed. Out goes what the pages, `nomon verify` and `nomon/audit.py` read
(docs/formats.md, section 5): one folder for each round and for each correction of one, `context.json` with what the
chain says about it, and the bundles. It needs no key and no access to the engine's database: every text is found on
chain and has to name the files, so the endpoints have to keep the state of old blocks. It can be killed and started
again at any moment, and it never changes a file that is out.
"""

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Any

import bittensor as bt

from spec.codes import Refused
from spec.entries import cutoff_block
from spec.formats import digest, encode, tagged, write_text

from .chain import Chain, validator_text
from .fetch import Reply, download_name, local
from .receipts import verify_round_dir
from .sources.tasks import may_include_file, restore_task
from .store import atomic_write
from .versions import Version, at, corrections, finished, signers, versions

NETWORKS = Path(__file__).resolve().parent.parent / "networks.toml"
LATER = "chain.json"  # the only file that a published round still gets


def _folders(base: Path, network: dict) -> list[tuple[int, Path, str | None]]:
    """The finished rounds: (round, folder, hash of the round.json that it corrects), the oldest first. A corrected one
    follows the one before it and goes out only if networks.toml names the correction (INC-08)."""
    done = {folder for folder in base.glob("*") if (folder / "round.json").is_file()}  # round.json comes last
    found = []
    for number in sorted(int(folder.name) for folder in done if folder.name.isdecimal()):
        folders = finished(base, network, number)
        for fix, (_, replaced) in zip(corrections(network, number, sys.maxsize), folders[1:], strict=False):
            if number == fix["round"] and replaced != fix["corrects"]:
                raise Refused("C_MISMATCH", f"networks.toml corrects another round {number} than {base / str(number)}")
        found += [(number, *row) for row in folders]
    if strange := done - {folder for _, folder, _ in found}:
        names = ", ".join(sorted(folder.name for folder in strange))
        raise Refused("C_MISMATCH", f"{base}: networks.toml names no correction for {names}")
    return found


def _add(source: Path, target: Path) -> bool:
    """Copy a folder, which appears whole or not at all. Of one that is there, only `chain.json` can be new."""
    if not target.exists():
        part = target.with_name(f".{target.name}.part")
        shutil.rmtree(part, ignore_errors=True)
        shutil.copytree(source, part)
        for path in (part, *part.rglob("*")):  # the engine keeps its files from other users
            path.chmod(0o755 if path.is_dir() else 0o644)
        part.replace(target)
        return True
    changed = False
    for file in sorted(source.iterdir()):
        there = target / file.name
        if file.name == LATER and not there.exists():
            atomic_write(there, file.read_bytes())
            changed = True
        elif not there.exists() or there.read_bytes() != file.read_bytes():
            raise Refused("C_MISMATCH", f"{there} is published and would change")
    return changed


def _originals(results: Path, number: int, signed: str) -> dict[str, bytes]:
    """What the engine had found itself, if that is not what was signed: {hash: file}."""
    found = {file.stem: file.read_bytes() for file in sorted((results / str(number)).glob("*.json"))}
    for name, raw in found.items():
        if digest("results", raw) != name:
            raise Refused("C_MISMATCH", f"{results / str(number) / name}.json is not what its name says")
    return {name: raw for name, raw in found.items() if name != signed}


def _text(chain: Chain, validator: str, text: str, deadline: int) -> dict:
    """Where a text of the validator stood at its deadline."""
    letter, number = text[2], int(text.split("|")[1])
    found = validator_text(chain.commitments(chain.block(deadline)), validator, letter, number)
    if found is None or write_text(*found[1]) != text:
        raise Refused("I_CHAIN", f"round {number}: the chain does not hold {text} at block {deadline}")
    return {"block": found[0], "hash": chain.block(found[0]).hash, "text": text}


def report(head: dict, originals: dict, chain: Chain, validator: str, p: dict) -> dict | None:
    """What `context.json` says about a round with files. None for a void one."""
    files, number, cut = head["files"], head["round"], head["cutoff_block"]
    if head["state"] != "published":
        return None
    plan = chain.block(head["plan_block"])
    lists = write_text("l", number, files["candidates.json"], files["bundles.json"])
    tasks = write_text("t", number, files["tasks.json"])
    commits = {
        "lists_committed": _text(chain, validator, lists, cut + p["list_deadline_block"]),
        "tasks_selected": _text(chain, validator, tasks, cut + p["start_block"]),
    }
    if head["own"] is not None:  # one that caught up judged nothing itself and has no result text
        # After a disagreement the signed results are not those behind the text that the validator had put on chain.
        deadline = cut + p["publish_block"]
        found = validator_text(chain.commitments(chain.block(deadline)), validator, "s", number)
        own = {tagged("seen", validator, name) for name in (files["results.json"], *originals)}
        if found is None or found[1][2] not in own:
            raise Refused("I_CHAIN", f"round {number}: the results behind the text on chain are missing")
        commits["result_committed"] = _text(chain, validator, write_text("s", number, found[1][2]), deadline)
    return {
        "commits": [commits],
        "owner": chain.owner_hotkey(plan),
        "plan_hash": plan.hash,
        "registered": chain.hotkeys(plan),
    }


def _bundles(checked: dict, starts: dict[str, Path], mirror: Path, materials: Path, p: dict) -> dict[str, str]:
    """Put the bundles of a round and the start lines among the materials. Returns the hashes of the start lines."""
    # The engine has made public what it admitted. The address of a mirror is null while the network names none.
    rows = [row for row in checked["files"].get("bundles", []) if row["state"] == "admitted"]
    wanted = {row["manifest"]: mirror / row["manifest"] for row in rows}
    own = {domain: local(folder, None, p)[1] for domain, folder in starts.items()}
    for manifest, folder in (wanted | {own[domain]: folder for domain, folder in starts.items()}).items():
        if (materials / manifest).exists():
            continue
        if local(folder, None, p)[1] != manifest:
            raise Refused("B_MANIFEST", f"{folder} is another bundle than {manifest}")
        _add(folder, materials / manifest)
    return own


def _sources(folder: Path, kept: Path, archive: Path, p: dict) -> list[str]:
    """Copy the original files of the drawn tasks out of the engine's downloads. Returns the projects left out: their
    terms or their licence forbid it, or the files are gone. `tasks.json` names those files by address and hash.

    Each task is restored from the kept files alone, so its two trees show that they are the right ones. Never copied
    are the engine's notes beside them, whose addresses can hold a signature, and files of candidates passed over,
    whose licence nobody has found to be open."""
    tasks, rows, head = (
        json.loads((folder / f"{name}.json").read_bytes()) for name in ("tasks", "candidates", "round")
    )
    left_out = []
    for task in tasks["tasks"]:
        found = {}

        def take(address: str, path: Path, *_, headers: dict | None = None, found: dict = found) -> Reply:
            name = download_name(address, headers)
            shutil.copyfile(kept / name, path)
            with path.open("rb") as file:
                whole = hashlib.file_digest(file, "sha256").hexdigest()
            found[name] = name if headers else whole
            return Reply(address, None, None, path.stat().st_size, whole)

        with tempfile.TemporaryDirectory(prefix="nomon-sources-") as work:
            try:
                if not may_include_file(task["source"], task["licence"]):
                    raise Refused("T_TERMS", task["project"])
                restore_task(rows, head["selection_hash"], task, Path(work), p, take)
                slot = Path(work) / task["domain"] / f"{task['position']:04d}"
                for side in ("old", "new"):
                    with (slot / f"{side}.tree").open("rb") as tree:
                        if hashlib.file_digest(tree, "sha256").hexdigest() != task[f"{side}_tree_sha256"]:
                            raise Refused("T_GONE", task["project"])
            except Refused, FileNotFoundError:
                left_out.append(task["project"])
                continue
        for name, public_name in found.items():
            if not (archive / public_name).exists():
                part = archive / f".{public_name}.part"
                shutil.copyfile(kept / name, part)
                part.replace(archive / public_name)
    return left_out


def publish(
    name: str,
    network: dict,
    rounds: Path,
    results: Path,
    out: Path,
    starts: dict[str, Path],
    mirror: Path,
    chain: Chain,
    release: tuple[Version, ...],
    downloads: Path | None = None,
) -> list[int]:
    """Bring the tree up to date. Returns the rounds that are new or have a new reading of their weights."""
    validator = network["validators"][0]["hotkey"]
    source, target = rounds / name, out / name
    (out / "materials").mkdir(parents=True, exist_ok=True)
    said = target / "context.json"
    before = json.loads(said.read_bytes()) if said.exists() else {}
    known, changed = before.get("rounds", []), []
    fixed = before["start"] if any(known) else None  # the start lines, once a round was scored. A void one used none
    for number, folder, replaced in _folders(source, network):
        signed_by = signers(network, number)
        if len(signed_by) > 1:
            raise Refused(
                "I_CHAIN",
                f"round {number}: the folders of the other validators are needed as well, and nothing fetches them yet",
            )
        rules = at(release, number)
        p = rules.p
        checked = verify_round_dir(folder, validator_hotkey=validator, max_bytes=p["max_round_file_bytes"])
        head = checked["round"]
        if (head["round"], head["network"], head["cutoff_block"], head["corrects"]) != (
            number,
            name,
            cutoff_block(number, network["first_cutoff"], p),
            replaced,
        ):
            raise Refused("C_MISMATCH", f"{folder} holds another round")
        if (head["rules"], head["spec"]) != (rules.rules, rules.spec):
            raise Refused("C_MISMATCH", f"round {number} has other rules than this release gives it")
        lines = _bundles(checked, starts, mirror, out / "materials", p)
        if fixed not in (None, lines):
            raise Refused("C_MISMATCH", "the start lines are not those of the rounds that are out")
        # What the engine had found itself, and what the chain said then, went out with the folder that is corrected.
        originals = {} if replaced else _originals(results, number, head["files"].get("results.json", ""))
        if number >= len(known):
            known += [None] * (number - len(known)) + [report(head, originals, chain, validator, p)]
        context = {
            "genesis": network["genesis"],
            "rounds": known,
            "start": lines,
            "team": [row["hotkey"] for row in network["miners"]],
            "validators": signed_by,
        }
        target.mkdir(exist_ok=True)  # not before: a network without a round has no folder
        atomic_write(said, encode(context))
        for original, raw in originals.items():
            file = target / "results" / str(number) / f"{original}.json"
            file.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(file, raw)
        if downloads and head["state"] == "published" and not (target / folder.name).exists():
            (out / "source-cache").mkdir(exist_ok=True)
            if left_out := _sources(folder, downloads / str(number), out / "source-cache", p):
                print(f"round {number}: original files not copied of {', '.join(left_out)}")
        if _add(folder, target / folder.name):
            changed.append(number)
    return sorted(set(changed))


def tell(target: Path, own: list[dict], files: dict[str, Path]) -> None:
    """Put beside the rounds when each program last lived and what it wants somebody to see. nomon/monitor.py reads it
    and an issue goes to a person. Codes and rounds alone: a detail can hold a path of ours or the words of a stranger."""
    states: dict[str, Any] = {"public": {"alerts": own, "at": int(time.time())}}
    for name, file in files.items():
        try:
            states[name] = json.loads(file.read_bytes())
        except OSError, ValueError:
            states[name] = {"alerts": [], "at": 0}  # it never ran, or we may not read it
    programs = {}
    for name, state in states.items():
        # Weights that grow old are the only note without a code.
        rows = {(note.get("code", "old_weights"), note.get("round")) for note in state["alerts"]}
        alerts = [{"code": code, "round": number} for code, number in sorted(rows, key=str)]
        programs[name] = {"alerts": alerts, "at": state["at"]}
    atomic_write(target / "alerts.json", encode({"programs": programs, "v": 1}))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    networks = tomllib.loads(NETWORKS.read_text())
    parser.add_argument("network", choices=networks)
    parser.add_argument("--rounds", type=Path, required=True, help="the engine's folder of round files; only read")
    parser.add_argument("--results", type=Path, required=True, help="the engine's folder of its own results; only read")
    parser.add_argument(
        "--bundles", type=Path, required=True, help="the engine's folder of admitted bundles; only read"
    )
    parser.add_argument(
        "--start", type=Path, required=True, help="folder with the bundle of each start line, by domain"
    )
    parser.add_argument("--out", type=Path, required=True, help="the public folder `rounds`")
    parser.add_argument(
        "--downloads",
        type=Path,
        help="the engine's folder of downloads: also hand on the original files of the tasks (docs/decisions.md, D612)",
    )
    parser.add_argument("--engine", type=Path, required=True, help="the engine's file engine.json; only read")
    parser.add_argument("--publisher", type=Path, required=True, help="the publisher's file publisher.json; only read")
    args = parser.parse_args()
    network, target, own = networks[args.network], args.out / args.network, []
    starts = {folder.name: folder for folder in sorted(args.start.iterdir()) if folder.is_dir()}
    try:
        changed = publish(
            args.network,
            network,
            args.rounds,
            args.results,
            args.out,
            starts,
            args.bundles,
            Chain(network),
            versions(args.network),
            args.downloads,
        )
    except (Refused, ValueError, OSError, bt.BittensorError) as error:
        print(error, file=sys.stderr)
        own = [{"code": getattr(error, "code", type(error).__name__)}]
    if target.is_dir():  # there is none before the first round
        tell(target, own, {"engine": args.engine, "publisher": args.publisher})
    if own:
        return 1
    print(f"{args.network}: rounds {', '.join(map(str, changed)) or 'none'} added or completed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
