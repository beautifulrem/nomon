"""What the chain says about the subnet, kept in state.toml for every page that states it (DOC-14).

    uv run deploy/state.py testnet            compares state.toml with the chain at its block and at the head
    uv run deploy/state.py testnet --write    writes what the chain says into state.toml

It only reads. Every endpoint of networks.toml is asked at the same finalized block, a chain with another genesis hash
is refused, and the endpoints that answer have to agree. One that answers is enough. An endpoint gets three tries, and
each try that it does not answer is named.
Exit code: 0 the file is true and current, 1 it is contradicted or stale, 75 no endpoint answered in time.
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

from nomon.chain import connect
from spec.formats import FILES, check, digest

ROOT = Path(__file__).resolve().parent.parent
PALLET = "SubtensorModule"
MECHANISM_STEP = 4_096  # the chain keeps mechanism m of subnet n under the number n + 4,096 m
NOT_CHECKED = 75  # "try again later" in sysexits.h
BOUND_SECONDS = 180
TRIES = 3  # as `links` in deploy/check.sh: one handshake that fails must not turn the check into "not checked"
HEAD = ("block", "hash", "time")
WEIGHTS_HEAD = ("weights_block", "weights_time")
COUNTS = ("registered", "emission", "uids", "validators", "miners")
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
# weights_block, _time    the block and chain timestamp of the newest weights; 0 means none
# rounds, records         from the round files in this repository (docs/formats.md, section 5), not from the chain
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
    found |= {"coldkeys": [], "split": [], "weights": [], "weights_block": 0, "weights_time": 0}
    if not ask("NetworksAdded"):
        return found
    uids, validators = ask("SubnetworkN"), sum(ask("ValidatorPermit"))
    found |= {"registered": ask("NetworkRegisteredAt"), "emission": ask("FirstEmissionBlockNumber") or 0}
    found |= {"uids": uids, "validators": validators, "miners": uids - validators}
    hotkeys = link.query_batch((PALLET, "Keys"), [[netuid, uid] for uid in range(uids)], block=block)
    found |= {"coldkeys": link.query_batch((PALLET, "Owner"), [[hotkey] for hotkey in hotkeys], block=block)}
    found |= {"split": ask("MechanismEmissionSplit") or []}
    for mechanism in range(ask("MechanismCountCurrent")):
        index = netuid + mechanism * MECHANISM_STEP
        rows = link.query_batch((PALLET, "Weights"), [[index, uid] for uid in range(uids)], block=block)
        changed = [at for row, at in zip(rows, ask("LastUpdate", index), strict=True) if row]
        found["weights"].append(len(changed))
        found["weights_block"] = max([found["weights_block"], *changed])
    if found["weights_block"]:
        at = link.query(("Timestamp", "Now"), block=found["weights_block"]) // 1_000
        found["weights_time"] = datetime.fromtimestamp(at, UTC)
    return found


def _read_folder(folder: Path, name: str) -> tuple[str, dict, list[dict], str]:
    rel = folder.relative_to(ROOT).as_posix()
    if not folder.is_dir():
        raise ValueError(f"{rel}: expected a round folder")
    for required in ("round.json", "records.json"):
        if not (folder / required).is_file():
            raise ValueError(f"{rel}: missing {required}")
    try:
        raw_round = (folder / "round.json").read_bytes()
        summary = json.loads(raw_round.decode())
        check(FILES["round"], summary)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise ValueError(f"{rel}/round.json: {error}") from error
    if summary["network"] != name:
        raise ValueError(f"{rel}/round.json: network is {summary['network']!r}, expected {name!r}")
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


def rounds(name: str) -> dict:
    """Distinct rounds and standing records from the round files in this repository (docs/formats.md, section 5)."""
    base = ROOT / "rounds" / name
    if not base.exists():
        return {"rounds": 0, "records": 0}
    by_hash: dict[str, tuple[dict, list[dict], str]] = {}
    for folder in sorted(base.iterdir()):
        round_hash, summary, rows, rel = _read_folder(folder, name)
        if round_hash in by_hash:
            raise ValueError(f"{rel}/round.json: identical to {by_hash[round_hash][2]}/round.json")
        by_hash[round_hash] = (summary, rows, rel)
    superseded: set[str] = set()
    for summary, _, rel in by_hash.values():
        target = summary["corrects"]
        if target is None:
            continue
        if target not in by_hash or by_hash[target][0]["round"] != summary["round"] or target in superseded:
            raise ValueError(f"{rel}/round.json: unknown corrects {target}")
        superseded.add(target)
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
    was_running = isinstance(stated["weights_time"], datetime) and (
        stated["time"] - stated["weights_time"] <= timedelta(days=1)
    )
    now_running = isinstance(now["weights_time"], datetime) and (now["time"] - now["weights_time"] <= timedelta(days=1))
    drifted = [key for key in now if key not in (*HEAD, *WEIGHTS_HEAD, *LOCAL) and now[key] != then[key]]
    if any(stated["weights"]) and was_running != now_running:
        drifted += [key for key in WEIGHTS_HEAD if key not in wrong]
    return wrong, drifted


def compare(name: str, network: dict, stated: dict, write: bool) -> tuple[dict, dict | None, dict]:
    """Read the current head and, unless writing, the recorded block as well."""
    local = rounds(name)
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
    tables = tomllib.loads(path.read_text()) if path.exists() else {}
    network = tomllib.loads((ROOT / "networks.toml").read_text())[name]
    signal.signal(signal.SIGALRM, out_of_time)
    signal.alarm(BOUND_SECONDS)
    try:
        stated, then, now = compare(name, network, tables.get(name, {}), write)
    except ValueError as problem:
        print(f"invalid round files: {problem}")
        return 1
    except (NotChecked, bt.BittensorError, OSError) as reason:  # also an endpoint that stops half way
        print(f"not checked: {reason}")
        return NOT_CHECKED
    finally:
        signal.alarm(0)
    if write:
        path.write_text(text(tables | {name: now}))
    wrong, drifted = differences(stated, then, now)
    for key in now:
        checked = now[key] if (then is None or key in LOCAL) else then[key]
        source = "round files" if key in LOCAL else "chain"
        print(f"{'DIFF ' if key in wrong else 'ok   '} {key:14} file {stated.get(key)!s:28} {source} {checked!s}")
    for key in drifted:
        assert then is not None
        print(f"DRIFT {key:14} then {then[key]!s:28} now {now[key]!s} (block {now['block']})")
    if not drifted:
        moved = then is not None and now["weights_block"] != then["weights_block"]
        note = f"weights_block {then['weights_block']} -> {now['weights_block']}" if moved and then else "no drift"
        print(f"head  block {now['block']} at {now['time']}: {note}")
    return int(bool(wrong or drifted))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("network")
    parser.add_argument("--write", action="store_true", help="write what the chain says into state.toml")
    args = parser.parse_args()
    sys.exit(run(args.network, args.write))
