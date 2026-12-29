"""Who was paid in a round (INC-06): `python -m nomon.audit rounds/testnet 17`.

It takes nothing from the engine, the publisher or `spec`: a fault that they share would pass a check that uses them.
It reads the published files, asks the chain itself, and takes the size of the pots from `research/money`, which is
separate code as well. It signs nothing and sends nothing.

    shares    the two plans of the round: whole, free of strangers to the record book, every recipient labelled
    weights   the chain holds these plans, and nothing else, under the hotkey of the validator
    amounts   in every epoch since then paid plus burned is the whole pot of each mechanism, to the last unit

Exit code 0: no fault. 1: at least one. 75: a part could not be checked. A subnet whose emission has not started pays
nothing. The answer then says so in its line about the amounts, and the other two parts count.
"""

import argparse
import hashlib
import json
import re
import sys
import tomllib
from collections import Counter
from pathlib import Path
from typing import Any

import bittensor as bt

from research.money.fixed import largest_remainder
from research.money.payout import SLOTS, block_alpha, split_mechanisms

ROOT = Path(__file__).resolve().parent.parent
PALLET = "SubtensorModule"
WHOLE, U16 = 1_000_000, 65_535
MECHANISMS = [0, 1]
STRIDE = 4_096  # the chain keeps mechanism m of subnet n under the number n + 4,096 m
FORMULA = 602  # the runtime whose pots research/money computes
LABELS = ("outside", "team", "burned")
PARTS = ("shares", "weights", "amounts")
NOT_CHECKED = 75


class Fault(ValueError):
    """The files or the chain say something that must not be."""


class NotChecked(Exception):
    """Nobody could be asked."""


# --- Files ---


def _hash(kind: str, data: bytes) -> str:
    return hashlib.sha256(f"nomon:{kind}:1\n".encode() + data).hexdigest()


def read_round(folder: Path, signer: str) -> dict:
    """What the validator signed: the summary, and of its files the two that say who is paid."""
    raw = (folder / "round.json").read_bytes()
    head, own = json.loads(raw), _hash("round", raw)
    signature = bytes.fromhex((folder / "round.sig").read_text())
    if not bt.sp_core.Keypair(ss58_address=signer).verify(bytes.fromhex(own), signature):
        raise Fault("round.json is not signed by the first validator")
    files = {}
    for name in ("records", "weights"):
        if (sha256 := head["files"].get(f"{name}.json")) is None:
            continue
        data = (folder / f"{name}.json").read_bytes()
        if _hash(name, data) != sha256:
            raise Fault(f"{name}.json is not the file that was signed")
        files[name] = json.loads(data)
    return {"hash": own, "head": head, **files}


def entitled(book: list[dict]) -> set[str]:
    """The hotkeys that the record book may pay: whoever took a record, until that record ended for a reason other
    than that somebody beat it."""
    standing = {}
    for row in book:
        if row["kind"] == "record":
            standing[row["domain"], row["entry"]] = row["hotkey"]
        elif row["kind"] == "end" and row["reason"] != "R_BEATEN":
            standing.pop((row["domain"], row["entry"]), None)
    return set(standing.values())


def label(hotkey: str, owner: str, team: set[str]) -> str:
    return "burned" if hotkey == owner else "team" if hotkey in team else "outside"


def check_shares(plans: list[dict], head: dict, owner: str, team: set[str], book: set[str]) -> list[str]:
    """What is wrong with the plans of one round."""
    faults = []
    if [plan["mechanism"] for plan in plans] != MECHANISMS:
        faults.append(f"plans for the mechanisms {[plan['mechanism'] for plan in plans]}, not for {MECHANISMS}")
    for plan in plans:
        say, rows = f"mechanism {plan['mechanism']}: ", plan["rows"]
        if (plan["round"], plan["block"]) != (head["round"], head["plan_block"]):
            faults.append(f"{say}the plan of another round or block")
        if len({hotkey for hotkey, _, _ in rows}) != len(rows):
            faults.append(f"{say}a recipient stands there twice")
        if (total := sum(ppm for _, ppm, _ in rows)) != WHOLE or any(ppm <= 0 for _, ppm, _ in rows):
            faults.append(f"{say}paid plus burned is {total:,} of {WHOLE:,}")
        for hotkey, _, said in rows:
            if said != (right := label(hotkey, owner, team)):
                faults.append(f"{say}{hotkey} is labelled {said} and is {right}")
            if hotkey != owner and hotkey not in book:
                faults.append(f"{say}{hotkey} is paid and not in the record book")
    return faults


# --- Chain ---


class Reader:
    """The endpoints of networks.toml. Those that answer have to agree on every reading of a final block."""

    def __init__(self, network: dict, connect=lambda url: bt.Subtensor(network=url)):
        self.netuid, self.links, lost = network["netuid"], [], []
        for url in network["endpoints"]:
            try:
                link = connect(url)
                if link.query(("System", "BlockHash"), [0]) != network["genesis"]:
                    raise Fault(f"{url} is another chain")
                self.links.append((link, link.finalized_block))
            except (bt.BittensorError, OSError) as error:
                lost.append(f"{url}: {error}")
        if not self.links:
            raise NotChecked("; ".join(lost))
        self.head = min(final for _, final in self.links)

    def _each(self, question) -> Any:
        try:
            first, *others = [question(link) for link, _ in self.links]
        except (bt.BittensorError, OSError) as error:
            raise NotChecked(str(error)) from error
        if any(answer != first for answer in others):
            raise NotChecked("the endpoints differ")
        return first

    def get(self, item: str, block: int, *keys, pallet: str = PALLET) -> Any:
        if block > self.head:
            raise NotChecked(f"block {block} is not final")
        return self._each(lambda link: link.query((pallet, item), list(keys), block=block))

    def many(self, item: str, block: int, keys: list[list]) -> list:
        return self._each(lambda link: link.query_batch((PALLET, item), keys, block=block)) if keys else []

    def hotkeys(self, block: int) -> list[str]:
        count = self.get("SubnetworkN", block, self.netuid)
        found = self.many("Keys", block, [[self.netuid, uid] for uid in range(count)])
        if len(found) != count or not all(found):
            raise NotChecked(f"a part of the hotkeys is missing at block {block}")
        return found


def team_of(network: dict, hotkeys: list[str], block: int, chain: Reader) -> set[str]:
    """Our keys: the listed miners, and whatever hotkey belongs to a coldkey that networks.toml lists as ours."""
    ours = {coldkey["address"] for coldkey in network["coldkeys"]}
    owners = chain.many("Owner", block, [[hotkey] for hotkey in hotkeys])
    listed = {miner["hotkey"] for miner in network["miners"]}
    return listed | {hotkey for hotkey, coldkey in zip(hotkeys, owners, strict=True) if coldkey in ours}


def check_weights(plans: list[dict], reading: list[dict], signer: str, owner: str, chain: Reader) -> list[str]:
    """The chain at the block of the reading against the plans. A hotkey without a place there gives its part to the
    owner. The chain keeps 16 bits of each weight, the largest being 65,535, so one step of rounding is no fault."""
    faults = []
    if {row["mechanism"] for row in reading} != set(MECHANISMS):
        faults.append("chain.json does not hold both mechanisms")
    for plan in plans:
        mechanism = plan["mechanism"]
        blocks = {row["block"] for row in reading if row["mechanism"] == mechanism}
        if len(blocks) != 1:
            faults.append(f"mechanism {mechanism}: chain.json names {len(blocks)} blocks")
            continue
        [block] = blocks
        keys = chain.hotkeys(block)
        parts: Counter[str] = Counter()
        for hotkey, ppm, _ in plan["rows"]:
            parts[hotkey if hotkey in keys else owner] += ppm
        top = max(parts.values())
        planned = {hotkey: round(ppm * U16 / top) for hotkey, ppm in parts.items()}
        stored = chain.get("Weights", block, chain.netuid + STRIDE * mechanism, keys.index(signer))
        found = {keys[uid]: weight for uid, weight in stored if weight}
        said = {row["hotkey"]: row["returned"] for row in reading if row["mechanism"] == mechanism}
        if found != said:
            faults.append(f"mechanism {mechanism}: chain.json differs from the chain at block {block}")
        for hotkey in sorted(planned.keys() | found.keys()):
            if abs(planned.get(hotkey, 0) - found.get(hotkey, 0)) > 1:
                weight = f"{found.get(hotkey, 0):,} on chain and {planned.get(hotkey, 0):,} in the plan"
                faults.append(f"mechanism {mechanism}: {hotkey} has {weight}")
    return faults


def epoch_blocks(chain: Reader, first: int, last: int) -> list[int]:
    """The epochs after `first` and up to `last`, oldest first. Each epoch block names the one before it."""
    found, number = [], last
    while (number := chain.get("LastEpochBlock", number, chain.netuid)) > first:
        found.append(number)
        number -= 1
    return found[::-1]


def read_epoch(chain: Reader, number: int) -> dict:
    """The pots of the miners in one epoch, and what the chain says that it gave to each hotkey."""
    netuid, before = chain.netuid, number - 1
    if (runtime := chain.get("LastRuntimeUpgrade", number, pallet="System")["spec_version"]) != FORMULA:
        raise NotChecked(f"block {number} has runtime {runtime}, and the pots are known for {FORMULA}")
    issuance = (
        chain.get("SubnetAlphaIn", before, netuid)
        + chain.get("SubnetAlphaOut", before, netuid)
        + chain.get("BalancerAlphaReservoir", before, netuid, pallet="Swap")
    )
    vector = (list(chain.get("SubnetEmissionWeights", before, netuid)) + [0] * len(SLOTS))[: len(SLOTS)]
    gamma = sum(share for _, share in chain.get("SubnetGammaEmission", before, netuid))
    added = largest_remainder([*vector, gamma], block_alpha(issuance))[SLOTS.index("miner")]
    pot = chain.get("PendingServerEmission", before, netuid) + added
    count = chain.get("MechanismCountCurrent", before, netuid)
    keys, given = chain.hotkeys(before), {}
    for event in chain.get("Events", number, pallet="System"):
        if (event["module_id"], event["event_id"]) == (PALLET, "IncentiveAlphaEmittedToMiners"):
            given[event["attributes"]["netuid"]] = event["attributes"]["emissions"]
    return {
        "block": number,
        "pots": split_mechanisms(pot, chain.get("MechanismEmissionSplit", before, netuid), count),
        "amounts": [
            {keys[uid]: amount for uid, amount in enumerate(given.get(netuid + STRIDE * m, [])) if amount}
            for m in range(count)
        ],
        "burns": chain.get("RecycleOrBurn", before, netuid) == "Burn",
    }


def check_epoch(epoch: dict, owned: set[str], team: set[str], book: set[str]) -> tuple[list[dict], list[str]]:
    """The amounts of an epoch by label, and what is wrong with them. The chain withholds what goes to a hotkey of the
    owner's coldkey (`owned`), and burns it if the subnet is set to that."""
    rows, faults = [], []
    if len(epoch["pots"]) != len(MECHANISMS):
        faults.append(f"epoch {epoch['block']}: {len(epoch['pots'])} mechanisms, not {len(MECHANISMS)}")
    for mechanism, (pot, amounts) in enumerate(zip(epoch["pots"], epoch["amounts"], strict=True)):
        say, sums = f"epoch {epoch['block']}, mechanism {mechanism}: ", Counter()
        for hotkey, amount in amounts.items():
            kind = "burned" if hotkey in owned else label(hotkey, "", team)
            sums[kind] += amount
            if kind != "burned" and hotkey not in book:
                faults.append(f"{say}{hotkey} got {amount:,} and is not in the record book")
        if sums["burned"] and not epoch["burns"]:
            faults.append(f"{say}{sums['burned']:,} was recycled and can be created again; it is not burned")
        if sums.total() != pot:
            faults.append(f"{say}paid plus burned is {sums.total():,} of {pot:,}")
        rows.append({"block": epoch["block"], "mechanism": mechanism, "pot": pot, **{k: sums[k] for k in LABELS}})
    return rows, faults


# --- One round ---


def _amounts(network: dict, last: list[dict], until: int, book: set[str], chain: Reader) -> dict:
    """From the reading of the weights up to the reading of the next round, or to the newest final block."""
    started = chain.get("FirstEmissionBlockNumber", chain.head, chain.netuid)
    if started is None:
        return {"amounts": f"no emission: the start call of subnet {chain.netuid} is not on chain at {chain.head}"}
    first = max(started, *(row["block"] for row in last))
    rows, faults = [], []
    for number in epoch_blocks(chain, first, until):
        epoch = read_epoch(chain, number)
        paid = sorted(set().union(*epoch["amounts"]))
        owners = dict(zip(paid, chain.many("Owner", number - 1, [[hotkey] for hotkey in paid]), strict=True))
        cold = chain.get("SubnetOwner", number - 1, chain.netuid)
        owned = {hotkey for hotkey, coldkey in owners.items() if coldkey == cold}
        found, wrong = check_epoch(epoch, owned, team_of(network, paid, number - 1, chain), book)
        rows, faults = rows + found, faults + wrong
    if not rows:
        return {"amounts": f"no epoch between block {first} and block {until}"}
    whole = "ok" if not faults else "wrong"
    return {"amounts": f"{whole}, {len(rows) // len(MECHANISMS)} epochs", "epochs": rows, "faults": faults}


def _folders(base: Path) -> list[tuple[int, Path]]:
    """(round, folder), oldest first. The folder of a correction has a word behind the number."""
    names = [(re.fullmatch(r"(\d+)(?:-[a-z0-9]+)*", folder.name), folder) for folder in base.iterdir()]
    return sorted((int(name[1]), folder) for name, folder in names if name)


def _history(base: Path, number: int, signer: str) -> list[dict]:
    """The rounds that the weights of this one were made from, the oldest first, and this one. Each names the round
    before it. So a round that was corrected counts as it was in the rounds until then, and corrected in the later ones.
    A correction itself pays nobody."""
    if not (base / str(number) / "round.json").exists():
        raise Fault(f"there is no round {number} of {base.name}")
    found = [read_round(base / str(number), signer)]
    if (found[0]["head"]["round"], found[0]["head"]["network"]) != (number, base.name):
        raise Fault(f"the folder {number} holds another round")
    before = {each["hash"]: each for n, folder in _folders(base) if n < number for each in [read_round(folder, signer)]}
    while (previous := found[-1]["head"]["previous"]) is not None:
        if previous not in before:
            raise Fault(f"round {found[-1]['head']['round']} was made from a round that is not here")
        found.append(before[previous])
    return found[::-1]


def _next_reading(base: Path, number: int) -> int | None:
    for n, folder in _folders(base):
        if n > number and (folder / "chain.json").exists():
            return min(row["block"] for row in json.loads((folder / "chain.json").read_bytes()))
    return None


def _on_chain(base: Path, now: dict, network: dict, book: set[str], chain: Reader, answer: dict) -> None:
    """The weights and the amounts, as far as the chain can be asked. What was found before that stays found."""
    signer, number = network["validators"][0]["hotkey"], now["head"]["round"]
    file = base / str(number) / "chain.json"
    if not file.exists():
        raise NotChecked("the weights were not read back yet")
    rows = json.loads(file.read_bytes())
    wrong = check_weights(now["weights"], rows, signer, answer["owner"], chain)
    answer["weights"] = "wrong" if wrong else "ok"
    answer["faults"] += wrong
    until = _next_reading(base, number)
    found = _amounts(network, rows, until or chain.head, book, chain)
    answer["faults"] += found.pop("faults", [])
    answer |= found | {"final": int(until is not None)}


def audit(base: Path, number: int, networks: dict, connect=None) -> dict:
    """The answer for one round of `base`, which is a folder `rounds/<network>`. `final` says that no later epoch
    belongs to this round."""
    context = json.loads((base / "context.json").read_bytes())
    network, signer = networks.get(base.name), context["validators"][0]
    if network is not None and (context["genesis"], signer) != (network["genesis"], network["validators"][0]["hotkey"]):
        raise Fault("context.json names another chain or validator than networks.toml")
    history = _history(base, number, signer)
    now = history[-1]
    head = now["head"]
    answer: dict[str, Any] = {
        "round": number,
        "network": base.name,
        "hash": now["hash"],
        "faults": [],
        "epochs": [],
        "final": 1,
    }
    if "weights" not in now:
        said = f"none: the round is {head['state']} ({head['reason']}), so the weights before it stay"
        return answer | dict.fromkeys(PARTS, said) | {"open": []}

    book = entitled([row for each in history for row in each.get("records", [])])
    plans, team = now["weights"], set(context["team"])
    answer |= {"owner": context["rounds"][number]["owner"], "final": 0}
    try:
        if network is None:
            raise NotChecked("the round is of a local chain, which is gone")
        chain = Reader(network, **({"connect": connect} if connect else {}))
        if chain.get("SubnetOwnerHotkey", head["plan_block"], chain.netuid) != answer["owner"]:
            answer["faults"].append("context.json names another owner than the chain")
        paid = sorted({hotkey for plan in plans for hotkey, _, _ in plan["rows"]})
        team = team_of(network, paid, head["plan_block"], chain)
        _on_chain(base, now, network, book, chain, answer)
    except NotChecked as error:
        answer = {**dict.fromkeys(PARTS, f"not checked: {error}"), **answer}
    wrong = check_shares(plans, head, answer["owner"], team, book)
    answer["faults"] += wrong
    answer["shares"] = "wrong" if wrong else "ok"
    return answer | {"open": [part for part in PARTS if answer[part].startswith("not checked")]}


def write_all(base: Path, networks: dict, connect=None) -> list[dict]:
    """The answers of all rounds that have no final one yet, each kept as `audit/<folder>.json` beside the rounds."""
    answers = []
    for number in sorted({n for n, _ in _folders(base)}):
        file = base / "audit" / f"{number}.json"
        if file.exists() and (old := json.loads(file.read_bytes()))["final"] and not old["faults"]:
            continue
        answers.append(audit(base, number, networks, connect))
        file.parent.mkdir(exist_ok=True)
        part = file.with_suffix(".part")
        part.write_text(json.dumps(answers[-1], sort_keys=True, separators=(",", ":")))
        part.replace(file)
    return answers


def show(answer: dict) -> str:
    lines = [f"{answer['network']}, round {answer['round']}, {answer['hash']}"]
    lines += [f"  {name}: {answer[name]}" for name in PARTS]
    for row in answer["epochs"]:
        parts = ", ".join(f"{name} {row[name]:,}" for name in LABELS)
        lines.append(f"    epoch {row['block']}, mechanism {row['mechanism']}: {parts} of {row['pot']:,}")
    return "\n".join([*lines, *(f"  FAULT {fault}" for fault in answer["faults"])])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path, help="folder rounds/<network>")
    parser.add_argument("round", type=int, nargs="?", help="without it: every round that has no final answer yet")
    parser.add_argument("--write", action="store_true", help="without a round: keep the answers in audit/")
    args = parser.parse_args()
    if args.write != (args.round is None):
        parser.error("give a round, or --write for all that are open")
    base, networks = args.folder.resolve(), tomllib.loads((ROOT / "networks.toml").read_text())
    if args.write and not base.exists():
        print(f"{base}: no round is out, so nothing was checked")
        return NOT_CHECKED
    try:
        answers = write_all(base, networks) if args.write else [audit(base, args.round, networks)]
    except (Fault, OSError, KeyError, ValueError) as error:
        print(f"FAULT {error}", file=sys.stderr)
        return 1
    print("\n".join(map(show, answers)))
    return 1 if any(a["faults"] for a in answers) else NOT_CHECKED if any(a["open"] for a in answers) else 0


if __name__ == "__main__":
    sys.exit(main())
