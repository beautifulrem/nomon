"""What the chain says about the subnet, kept in state.toml for every page that states it (DOC-14).

    uv run deploy/state.py testnet            compares state.toml with the chain at its block and at the head
    uv run deploy/state.py testnet --write    writes what the chain says into state.toml, or that the reading failed

It only reads. Every endpoint of networks.toml is asked at the same finalized block, a chain with another genesis hash
is refused, and the endpoints that answer have to agree. One that answers is enough. An endpoint gets three tries, and
each try that it does not answer is named.
What has moved since the file was written is a line DRIFT. The file says of which block it speaks, and a stranger who
registers a key moves the chain, so that alone is no fault. That the weights stopped is one: no page may call something
running that is not.
The time of a reading that failed is no fault either: the chain cannot contradict it, and the values beside it are
compared as always.
Exit code: 0 the file is true, 1 it is contradicted or the weights have stopped, 75 no endpoint answered in time.
"""

import argparse
import json
import signal
import sys
import tomllib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import bittensor as bt

from nomon.chain import MECHANISM_STEP, connect
from spec.formats import FILES, check, digest

ROOT = Path(__file__).resolve().parent.parent
PALLET = "SubtensorModule"
NOT_CHECKED = 75  # "try again later" in sysexits.h
BOUND_SECONDS = 180
TRIES = 3  # as `links` in deploy/check.sh: one handshake that fails must not turn the check into "not checked"
HEAD = ("block", "hash", "time")
# `weights_block` of weights that somebody set once and on purpose, with no service that sets them again. The pages say
# so, and nobody waits for the next ones: round 1 on testnet (research/thin-line). Newer weights are held to 24 hours.
SET_ONCE = {8_752_722}
WEIGHTS_HEAD = ("weights_block", "weights_time")
COUNTS = ("registered", "emission", "uids", "validators", "miners")
BESIDE = {
    "alerts.json",
    "audit",
    "context.json",
    "inputs.json",
    "peer",
    "public.json",
    "results",
    "steps.jsonl",
}  # what stands beside the round folders (docs/formats.md, section 5)
LOCAL = ("rounds", "records")  # counted from the round files of this repository; no endpoint is asked for them
HEADER = """\
# What the chain said about the subnet at one finalized block. `uv run deploy/state.py <network> --write` writes this
# file, and nobody types here. README, the judging guide, the home page and the text for the contest form take the
# state and the counts from it; the NetUID stands in networks.toml. `deploy/check.sh claims` asks the chain again.
#
# block, hash, time       the finalized block of the reading, its hash and its timestamp on chain
# registered, emission    the block of the registration and of the first emission; 0 means not yet
# validators, miners      UIDs with a validator permit, and the others
# coldkeys                the coldkey of each UID, in the order of the UIDs
# split                   what each mechanism gets of the emission, in parts of 65,535
# weights                 validators whose weights are on chain, for each mechanism
# burning                 those of them that give everything to the key of the subnet's owner, which the chain burns
# weights_block, _time    the block and chain timestamp of the newest weights, in the mechanism that has waited longest;
#                         0 means none
# rounds, records         from the round files in this repository (docs/formats.md, section 5), not from the chain
# failed                  only if the last reading of the chain failed: its time. The pages say "unknown" until one works.
#                         Without any good reading so far, only this and the two counts above stand here
"""


class NotChecked(Exception):
    """No endpoint answered. This is not a result."""


def facts(link: Any, netuid: int, block: int) -> dict:
    """What one endpoint says about the subnet at one finalized block."""

    def ask(name: str, key: int = netuid):
        return link.query((PALLET, name), [key], block=block)

    block_hash = link.query(("System", "ParentHash"), block=block + 1)
    time = datetime.fromtimestamp(link.query(("Timestamp", "Now"), block=block) // 1_000, UTC)
    found: dict = {"block": block, "hash": block_hash, "time": time} | dict.fromkeys(COUNTS, 0)
    found |= {"coldkeys": [], "split": [], "weights": [], "burning": [], "weights_block": 0, "weights_time": 0}
    if not ask("NetworksAdded"):
        return found
    uids, validators = ask("SubnetworkN"), sum(ask("ValidatorPermit"))
    found |= {"registered": ask("NetworkRegisteredAt"), "emission": ask("FirstEmissionBlockNumber") or 0}
    found |= {"uids": uids, "validators": validators, "miners": uids - validators}
    hotkeys = link.query_batch((PALLET, "Keys"), [[netuid, uid] for uid in range(uids)], block=block)
    found |= {"coldkeys": link.query_batch((PALLET, "Owner"), [[hotkey] for hotkey in hotkeys], block=block)}
    found |= {"split": ask("MechanismEmissionSplit") or []}
    owner = ask("SubnetOwnerHotkey")
    newest: list[int] = []
    for mechanism in range(ask("MechanismCountCurrent")):
        index = netuid + mechanism * MECHANISM_STEP
        rows = link.query_batch((PALLET, "Weights"), [[index, uid] for uid in range(uids)], block=block)
        changed = [at for row, at in zip(rows, ask("LastUpdate", index), strict=True) if row]
        found["weights"].append(len(changed))
        owned = [row for row in rows if row and all(hotkeys[uid] == owner for uid, _ in row)]
        found["burning"].append(len(owned))
        newest += [max(changed)] if changed else []
    found["weights_block"] = min(newest, default=0)
    if found["weights_block"]:
        at = link.query(("Timestamp", "Now"), block=found["weights_block"]) // 1_000
        found["weights_time"] = datetime.fromtimestamp(at, UTC)
    return found


def _read_folder(folder: Path, name: str) -> tuple[str, dict, list[dict], str]:
    rel = folder.relative_to(ROOT).as_posix()
    if not folder.is_dir():
        raise ValueError(f"{rel}: expected a round folder")
    if not (folder / "round.json").is_file():
        raise ValueError(f"{rel}: missing round.json")
    try:
        raw_round = (folder / "round.json").read_bytes()
        summary = json.loads(raw_round.decode())
        check(FILES["round"], summary)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise ValueError(f"{rel}/round.json: {error}") from error
    if summary["network"] != name:
        raise ValueError(f"{rel}/round.json: network is {summary['network']!r}, expected {name!r}")
    if not summary["files"]:  # a void round
        return digest("round", raw_round), summary, [], rel
    if not (folder / "records.json").is_file():
        raise ValueError(f"{rel}: missing records.json")
    try:
        raw_records = (folder / "records.json").read_bytes()
        rows = json.loads(raw_records.decode())
        check(FILES["records"], rows)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise ValueError(f"{rel}/records.json: {error}") from error
    if summary["files"].get("records.json") != digest("records", raw_records):
        raise ValueError(f"{rel}/records.json: hash does not match round.json")
    if any(a["sequence"] >= b["sequence"] for a, b in pairwise(rows)) or any(
        row["round"] != summary["round"] for row in rows
    ):
        raise ValueError(f"{rel}/records.json: rows out of order or for another round")
    return digest("round", raw_round), summary, rows, rel


def _standing_records(active: list[tuple[dict, list[dict], str]]) -> int:
    standing: dict[str, str] = {}
    last_sequence = -1
    for _, rows, rel in sorted(active, key=lambda item: item[0]["round"]):
        for row in rows:
            if row["sequence"] <= last_sequence:
                raise ValueError(f"{rel}/records.json: sequence {row['sequence']} is not after {last_sequence}")
            last_sequence = row["sequence"]
            kind, domain, entry = row["kind"], row["domain"], row["entry"]
            if kind == "start":
                if entry != f"start:{domain}" or domain in standing:
                    raise ValueError(f"{rel}/records.json: invalid start row for {domain}")
            elif kind == "record":
                if entry.startswith("start:") or domain in standing:
                    raise ValueError(f"{rel}/records.json: {domain} already has an un-ended record")
                standing[domain] = entry
            elif kind == "gain":
                if standing.get(domain) != entry:
                    raise ValueError(f"{rel}/records.json: gain in {domain} without a standing record for {entry}")
            elif standing.get(domain) != entry or not (row["reason"] or "").startswith("R_"):
                raise ValueError(f"{rel}/records.json: invalid end row in {domain} for {entry}")
            else:
                standing.pop(domain)
    return len(standing)


def folders(base: Path) -> list[Path]:
    """The round folders of one network, without what stands beside them."""
    if hidden := [
        folder.name for folder in base.iterdir() if folder.name in BESIDE and (folder / "round.json").exists()
    ]:
        raise ValueError(f"{base}: a round in a folder called {hidden[0]}")
    # A name with a dot in front is a file that a program was writing when it was killed.
    return [entry for entry in sorted(base.iterdir()) if entry.name not in BESIDE and entry.name[0] != "."]


def corrected(heads: dict[str, tuple[dict, str]]) -> set[str]:
    """The hashes of the rounds that a later folder corrects, from {hash: (round.json, folder)}."""
    superseded: set[str] = set()
    for summary, rel in heads.values():
        target = summary["corrects"]
        if target is None:
            continue
        if target not in heads or heads[target][0]["round"] != summary["round"] or target in superseded:
            raise ValueError(f"{rel}/round.json: unknown corrects {target}")
        superseded.add(target)
    return superseded


def rounds(name: str) -> dict:
    """Distinct rounds and standing records from the round files in this repository (docs/formats.md, section 5)."""
    base = ROOT / "rounds" / name
    if not base.exists():
        return {"rounds": 0, "records": 0}
    by_hash: dict[str, tuple[dict, list[dict], str]] = {}
    for folder in folders(base):
        round_hash, summary, rows, rel = _read_folder(folder, name)
        if round_hash in by_hash:
            raise ValueError(f"{rel}/round.json: identical to {by_hash[round_hash][2]}/round.json")
        by_hash[round_hash] = (summary, rows, rel)
    superseded = corrected({key: (summary, rel) for key, (summary, _, rel) in by_hash.items()})
    active = [item for round_hash, item in by_hash.items() if round_hash not in superseded]
    seen: set[int] = set()
    for summary, _, rel in active:
        if summary["round"] in seen:
            raise ValueError(f"{rel}: duplicate publication for round {summary['round']} without corrects")
        seen.add(summary["round"])
    if seen != {summary["round"] for summary, _, _ in by_hash.values()}:
        raise ValueError(f"rounds/{name}: cycle in corrects")
    return {"rounds": len(active), "records": _standing_records(active)}


def open_links(network: dict, opener: Callable[[str], Any] | None = None) -> tuple[list[Any], int]:
    """All endpoints that answer and match genesis, and the last block whose hash is final on every one."""
    make = opener or connect
    links = {}
    for url in network["endpoints"]:
        for number in range(1, TRIES + 1):
            try:
                link = make(url)
                genesis, final = link.query(("System", "BlockHash"), [0]), link.finalized_block
            except (bt.BittensorError, OSError) as error:
                # At once, because the bound or a later error may end the reading: no retry is silent (TST-14).
                print(f"no answer from {url}, try {number} of {TRIES}: {error}", flush=True)
                continue
            if genesis != network["genesis"]:
                sys.exit(f"{url} is another chain")
            links[link] = final
            break
    if not links:
        raise NotChecked("no endpoint answered")
    # One before the last block that is final for every endpoint: a block's hash is read from the block after it.
    return list(links), min(links.values()) - 1


def at_block(links: list[Any], netuid: int, block: int) -> dict:
    """What all answering endpoints agree on at one finalized block."""
    first, *others = [facts(link, netuid, block) for link in links]
    if any(answer != first for answer in others):
        sys.exit("the endpoints differ")
    return first


def read(name: str, network: dict, connect: Callable[[str], Any] | None = None) -> dict:
    """The current state on which all endpoints that answer agree. It prints every try that an endpoint did not answer."""
    links, head = open_links(network, connect)
    return at_block(links, network["netuid"], head) | rounds(name)


def text(tables: dict) -> str:
    """state.toml with these networks."""

    def value(v) -> str:
        if isinstance(v, datetime):
            return v.strftime("%Y-%m-%dT%H:%M:%SZ")
        if isinstance(v, str):
            return f'"{v}"'
        return f"[{', '.join(value(item) for item in v)}]" if isinstance(v, list) else f"{v:_}"

    parts = [
        f"[{name}]\n" + "".join(f"{key} = {value(v)}\n" for key, v in table.items()) for name, table in tables.items()
    ]
    return "\n".join([HEADER, *parts])


def running(reading: dict) -> bool:
    """Weights that are at most a day old."""
    made = reading["weights_time"]
    return isinstance(made, datetime) and reading["time"] - made <= timedelta(days=1)


def differences(stated: dict, then: dict | None, now: dict) -> tuple[list[str], list[str]]:
    """(wrong, drifted): entries contradicted at the recorded block or in round files, and entries that moved since."""
    if stated.keys() != now.keys():
        return list(now), []
    local_wrong = [key for key in LOCAL if stated[key] != now[key]]
    if then is None:
        return ["block", *local_wrong], []
    registered = stated["registered"] or now["registered"]
    wrong = ["block"] if registered and stated["block"] < registered else []
    wrong += [key for key in now if key not in LOCAL and key not in wrong and stated[key] != then[key]]
    wrong += local_wrong
    drifted = [key for key in now if key not in (*HEAD, *WEIGHTS_HEAD, *LOCAL) and now[key] != then[key]]
    if stated["weights_block"] in SET_ONCE:
        stale = now["weights_block"] != stated["weights_block"]
    else:
        stale = running(stated) != running(now)
    if any(stated["weights"]) and stale:
        drifted += [key for key in WEIGHTS_HEAD if key not in wrong]
    return wrong, drifted


def compare(network: dict, local: dict, stated: dict, write: bool) -> tuple[dict, dict | None, dict]:
    """Read the current head and, unless writing, the recorded block as well."""
    links, head = open_links(network)
    now = at_block(links, network["netuid"], head) | local
    if write:
        return now, now, now
    block = stated.get("block")
    if not (isinstance(block, int) and 0 < block <= head):
        return stated, None, now
    then = now if block == head else (at_block(links, network["netuid"], block) | local)
    return stated, then, now


def out_of_time(*_):
    raise NotChecked(f"no answer within {BOUND_SECONDS} seconds")


def run(name: str, write: bool = False) -> int:
    path = ROOT / "state.toml"
    try:
        tables = tomllib.loads(path.read_text()) if path.exists() else {}
    except ValueError as problem:
        print(f"state.toml cannot be read: {problem}")
        if not write:
            return 1
        tables = {}  # it is written anew
    network = tomllib.loads((ROOT / "networks.toml").read_text())[name]
    try:
        local = rounds(name)
    except ValueError as problem:
        print(f"invalid round files: {problem}")
        return 1
    given = dict(tables.get(name, {}))
    failed = given.pop("failed", None)
    signal.signal(signal.SIGALRM, out_of_time)
    signal.alarm(BOUND_SECONDS)
    worked = False
    try:
        stated, then, now = compare(network, local, given, write)
        worked = True
    except (NotChecked, bt.BittensorError, OSError) as reason:  # also an endpoint that stops half way
        print(f"not checked: {reason}")
        return NOT_CHECKED
    finally:
        signal.alarm(0)
        # However the reading of the chain ended, also with a refusal: the pages may not go on as if it had worked.
        if write and not worked:
            good = tables.get(name, {})
            good = good if LOCAL[-1] in good else {}  # without its last line it was cut off
            tables[name] = good | local | {"failed": datetime.now(UTC).replace(microsecond=0)}
            path.write_text(text(tables))
    if write:
        path.write_text(text(tables | {name: now}))
    wrong, drifted = differences(stated, then, now)
    for key in now:
        checked = now[key] if (then is None or key in LOCAL) else then[key]
        source = "round files" if key in LOCAL else "chain"
        print(f"{'DIFF ' if key in wrong else 'ok   '} {key:14} file {stated.get(key)!s:28} {source} {checked!s}")
    if failed and not write:
        print(f"note  the reading of {failed} failed, so the pages say unknown until one works")
    for key in drifted:
        assert then is not None
        print(f"DRIFT {key:14} then {then[key]!s:28} now {now[key]!s} (block {now['block']})")
    moved = then is not None and now["weights_block"] != then["weights_block"]
    note = f"weights_block {then['weights_block']} -> {now['weights_block']}" if moved and then else "no drift"
    print(f"head  block {now['block']} at {now['time']}: {f'{len(drifted)} entries have moved' if drifted else note}")
    return int(bool(wrong) or (then is not None and running(then) and not running(now)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("network")
    parser.add_argument("--write", action="store_true", help="write what the chain says into state.toml")
    args = parser.parse_args()
    sys.exit(run(args.network, args.write))
