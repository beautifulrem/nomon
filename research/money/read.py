"""Reads what X14 needs at fixed block hashes, runs `payout.py` on it, and compares the result with what the chain did.

    uv run python -m research.money.read --netuid 611 --from 8733000 --epochs 10 --out research/money/epochs-611.json

It takes the epochs of one subnet whose block lies after `--from` and up to `--to` (default: the finalized head), the
first `--epochs` of them. For each it reads the state of the block before the epoch and what the epoch block wrote,
from the endpoints of `networks.toml` that answer, which have to agree. It signs nothing and sends nothing.

Exit codes: 0 all match, 1 differences, 2 refused, 3 nothing to compare, 4 all match but fewer epochs than asked for.
"""

import argparse
import json
import sys
import tomllib
from pathlib import Path

from nomon.chain import Block, Chain, _held
from research.money import payout
from spec.codes import Refused

ROOT = Path(__file__).resolve().parents[2]
S = "SubtensorModule"
MECHANISM_STRIDE = 4096  # `GLOBAL_MAX_SUBNET_COUNT`, subnets/mechanism.rs:28
FORMULA_SPEC = 602
SAME_PAYOUT = (602, 603)  # 603 changed none of the lines that README.md cites
NOTHING = 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--netuid", type=int, required=True)
    parser.add_argument("--from", dest="first", type=int, required=True, help="epochs after this block")
    parser.add_argument("--to", type=int, help="epochs up to this block; default: the finalized head")
    parser.add_argument("--epochs", type=int, default=10)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.epochs < 1 or args.first < 0 or (args.to is not None and args.to <= args.first):
        parser.error("give a positive epoch count and an increasing block range")
    network = tomllib.loads((ROOT / "networks.toml").read_text())["testnet"]
    chain = Chain(network)
    try:
        report = run(chain, args.netuid, args.first, args.to, args.epochs, args.out)
    except Refused as refused:
        print(refused, file=sys.stderr)
        return 2
    print(summary(report))
    if not report["epochs"]:
        return NOTHING
    if any(epoch["differences"] for epoch in report["epochs"]):
        return 1
    if len(report["epochs"]) < args.epochs:
        print(f"Only {len(report['epochs'])} of {args.epochs} requested epochs", file=sys.stderr)
        return 4
    return 0


def run(chain: Chain, netuid: int, first: int, last: int | None, count: int, out: Path | None) -> dict:
    """The report, written to `out` after every epoch. An epoch takes minutes, and the endpoints fail now and then: what
    `out` holds of an earlier run is not read again if the chain still has the same two blocks there."""
    old = json.loads(out.read_text()) if out and out.exists() else {}
    stored = {epoch["block"]: epoch for epoch in old["epochs"]} if old.get("netuid") == netuid else {}
    head = chain.head() if last is None else chain.block(last)
    spec = chain.agreed(lambda link: version(link, _held(link, head)))
    started = chain.agreed(lambda link: link.query((S, "FirstEmissionBlockNumber"), [netuid], block=_held(link, head)))
    report = {"netuid": netuid, "spec_version": spec, "formula_spec": FORMULA_SPEC, "head": vars(head), "epochs": []}
    report["emission_since"] = started
    if started is None:
        report["reason"] = f"subnet {netuid} has no emission at block {head.number}: its start call is not on chain"
        return save(report, out)
    blocks = epoch_blocks(chain, netuid, max(first, started - 1), head)[:count]
    for number in blocks:
        before, at = chain.block(number - 1), chain.block(number)
        epoch = {"block": number, "hashes": {"before": before.hash, "at": at.hash}}
        if number in stored and stored[number]["hashes"] == epoch["hashes"]:
            state, seen = stored[number]["inputs"], stored[number]["observed"]
        else:
            state, seen = chain.agreed(lambda link, before=before, at=at: read_epoch(link, netuid, before, at))
        predicted = payout.epoch_payout(state)
        epoch |= {"inputs": state, "observed": seen, "predicted": shown(predicted)}
        report["epochs"].append(epoch | {"differences": compare(state, predicted, seen)})
        if number not in stored:  # else the file has it, and maybe more than the report has so far
            save(report, out)
    if not blocks:
        report["reason"] = f"no epoch of subnet {netuid} between block {first} and block {head.number}"
    return save(report, out)


def save(report: dict, out: Path | None) -> dict:
    if out:
        out.write_text(json.dumps(report, separators=(",", ":")) + "\n")
    return report


def version(link, number: int) -> int:
    spec = link.query(("System", "LastRuntimeUpgrade"), block=number)["spec_version"]
    if spec not in SAME_PAYOUT:
        raise Refused("I_CHAIN", f"block {number} has runtime {spec}, expected one of {SAME_PAYOUT}")
    return spec


def epoch_blocks(chain: Chain, netuid: int, first: int, head: Block) -> list[int]:
    """The epoch blocks after `first`, oldest first. Each epoch block names the one before it."""
    found, number = [], head.number
    while number > first:
        at = head if number == head.number else chain.block(number)
        number = chain.agreed(lambda link, at=at: link.query((S, "LastEpochBlock"), [netuid], block=_held(link, at)))
        if number > at.number:
            raise Refused("I_CHAIN", "epoch in the future")
        if number <= first:
            break
        found.append(number)
        number -= 1
    return found[::-1]


def summary(report: dict) -> str:
    lines = [f"subnet {report['netuid']}, runtime {report['spec_version']} (formula read at {report['formula_spec']})"]
    if not report["epochs"]:
        return "\n".join([*lines, report["reason"], "nothing to compare"])
    for epoch in report["epochs"]:
        result = "matches" if not epoch["differences"] else f"{len(epoch['differences'])} differences"
        lines.append(f"epoch at block {epoch['block']} ({epoch['hashes']['at']}): {result}")
        lines += [f"  {d}" for d in epoch["differences"]]
    return "\n".join(lines)


# --- One endpoint, at blocks whose hashes are fixed ---


def read_epoch(link, netuid: int, before: Block, at: Block) -> tuple[dict, dict]:
    b, a = _held(link, before), _held(link, at)
    version(link, b)
    version(link, a)

    def q(item: str, params: list | None = None, block: int = b, pallet: str = S):
        return link.query((pallet, item), params or [], block=block)

    sub = {name: q(name, [netuid]) for name in SUBNET}
    if sub["SubnetEpochConsensus"] != "Yuma" or not sub["Yuma3On"] or sub["LiquidAlphaOn"]:
        raise Refused("I_CHAIN", f"subnet {netuid} runs a consensus that payout.py does not compute")
    keys = sorted(link.query_map((S, "Keys"), [netuid], block=b))
    if [uid for uid, _ in keys] != list(range(q("SubnetworkN", [netuid]))):
        raise Refused("I_CHAIN", "incomplete UID list")
    hotkeys = [hotkey for _, hotkey in keys]
    registered = link.query_batch((S, "BlockAtRegistration"), [[netuid, uid] for uid, _ in keys], block=b)
    permits = list(sub["ValidatorPermit"]) + [False] * (len(keys) - len(sub["ValidatorPermit"]))
    accounts = read_accounts(link, netuid, hotkeys, sub["SubnetOwnerHotkey"], b)
    count = sub["MechanismCountCurrent"]
    epoch_index = q("SubnetEpochIndex", [netuid], a)
    state = {
        "netuid": netuid,
        "block": block_inputs(link, netuid, sub, b),
        "pending": {name: q(item, [netuid]) for name, item in PENDING.items()},
        "mechanism_count": count,
        "split": sub["MechanismEmissionSplit"],
        "subnet": subnet_inputs(sub, at.number)
        | {
            "stake_threshold": q("StakeThreshold"),
            "owner_uid": q("Uids", [netuid, sub["SubnetOwnerHotkey"]]),
        },
        "tao_weight": q("TaoWeight"),
        "ck_burn": q("CKBurn"),
        "neurons": [
            {"uid": uid, "hotkey": hotkey, "registered": registered[uid], "permit": permits[uid]}
            for uid, hotkey in keys
        ],
        "accounts": accounts,
        "owner": {
            "hotkey": sub["SubnetOwnerHotkey"],
            "cold": sub["SubnetOwner"],
            "recycle": sub["RecycleOrBurn"] == "Recycle",
        },
        "owner_hotkeys": owner_hotkeys(link, netuid, sub, b),
        "mechanisms": [
            read_mechanism(link, netuid + m * MECHANISM_STRIDE, hotkeys, sub, epoch_index, b, a) for m in range(count)
        ],
    }
    if sub["SubnetUidToLeaseId"] is not None or link.query_map((S, "MinerCollateral"), [netuid], block=b):
        raise Refused("I_CHAIN", f"subnet {netuid} is leased or holds miner collateral, which payout.py leaves out")
    seen = observe(link, netuid, state, b, a)
    balances(link, netuid, state, seen, b, a)
    return state, seen


SUBNET = [
    "SubnetEpochConsensus",
    "Yuma3On",
    "LiquidAlphaOn",
    "CommitRevealWeightsEnabled",
    "RevealPeriodEpochs",
    "Tempo",
    "ActivityCutoffFactorMilli",
    "Kappa",
    "BondsPenalty",
    "BondsMovingAverage",
    "MaxAllowedValidators",
    "MechanismCountCurrent",
    "MechanismEmissionSplit",
    "SubnetOwner",
    "SubnetOwnerHotkey",
    "RecycleOrBurn",
    "SubnetEmissionWeights",
    "SubnetGammaEmission",
    "LastYumaStepBlock",
    "LastMechansimStepBlock",
    "ValidatorPermit",
    "SubnetUidToLeaseId",
]
PENDING = {
    "miner": "PendingServerEmission",
    "validator": "PendingValidatorEmission",
    "root": "PendingRootAlphaDivs",
    "owner": "PendingOwnerCut",
}


def subnet_inputs(sub: dict, block: int) -> dict:
    tempo = sub["Tempo"]
    last = sub["LastYumaStepBlock"]
    if last is None:
        last = block - tempo - 1 if sub["LastMechansimStepBlock"] == 0 else sub["LastMechansimStepBlock"]
    return {
        "block": block,
        "activity_cutoff": max(sub["ActivityCutoffFactorMilli"] * tempo // 1000, 1),
        "max_validators": sub["MaxAllowedValidators"],
        "commit_reveal": sub["CommitRevealWeightsEnabled"],
        "kappa": sub["Kappa"],
        "bonds_penalty": sub["BondsPenalty"],
        "bonds_moving_average": sub["BondsMovingAverage"],
        "bond_cutoff": last + 1,
    }


def block_inputs(link, netuid: int, sub: dict, b: int) -> dict:
    """What the epoch block's own emission needs; it is added to the pending amounts before they are drained."""
    rows = link.runtime(("SubnetInfoRuntimeApi", "get_all_emission_gate_info"), [], block=b)
    gate = next((row for row in rows if row["netuid"] == netuid), None)
    if gate is None:
        raise Refused("I_CHAIN", f"subnet {netuid} is outside the emission gate at {b}")
    reserve = link.query((S, "SubnetAlphaIn"), [netuid], block=b)
    dynamic = link.query((S, "SubnetMechanism"), [netuid], block=b) == 1
    return {
        "issuance": reserve
        + link.query((S, "SubnetAlphaOut"), [netuid], block=b)
        + link.query(("Swap", "BalancerAlphaReservoir"), [netuid], block=b),
        "tao_issuance": link.query((S, "TotalIssuance"), block=b),
        "weight": gate["final_weight"],
        "alpha_reserve": reserve,
        "tao_reserve": link.query((S, "SubnetTAO"), [netuid], block=b),
        "quote": link.query(("Swap", "SwapBalancer"), [netuid], block=b)["quote"] if dynamic else None,
        "vector": (list(sub["SubnetEmissionWeights"]) + [0] * 5)[:5],
        "gamma": sum(share for _, share in sub["SubnetGammaEmission"]),
        "root_tao": link.query((S, "SubnetTAO"), [0], block=b),
        "tao_weight": link.query((S, "TaoWeight"), block=b),
        "owner_cut": link.constant((S, "InitialSubnetOwnerCut")),
        "root_sell": sum(row["raw_price"] for row in rows) > 1 << 64,
    }


def read_accounts(link, netuid: int, hotkeys: list[str], owner_hotkey: str, b: int) -> dict:
    """Coldkey, stake, takes and childkeys of every hotkey of the subnet and of their parents."""

    def batch(item: str, keys: list) -> list:
        return link.query_batch((S, item), keys, block=b) if keys else []

    def basic(keys: list[str]) -> dict:
        coldkeys = batch("Owner", [[k] for k in keys])
        alpha = batch("TotalHotkeyAlpha", [[k, netuid] for k in keys])
        root = batch("TotalHotkeyAlpha", [[k, 0] for k in keys])
        on_root = batch("Uids", [[0, k] for k in keys])
        suspended = batch("ChildkeyThresholdSuspended", [[k] for k in keys])
        return {
            k: {
                "cold": coldkeys[i],
                "alpha": alpha[i],
                "root": root[i],
                "root_registered": on_root[i] is not None,
                "suspended": suspended[i] is not None and k != owner_hotkey,
            }
            for i, k in enumerate(keys)
        }

    accounts = basic(hotkeys)
    parents = batch("ParentKeys", [[k, netuid] for k in hotkeys])
    others = sorted({p for row in parents for _, p in row} - set(accounts))
    accounts |= basic(others)
    everyone = hotkeys + others
    takes = batch("Delegates", [[k] for k in everyone])
    for i, k in enumerate(everyone):
        accounts[k] |= {"take": takes[i], "has_stakers": accounts[k]["alpha"] > 0}
    children = batch("ChildKeys", [[k, netuid] for k in hotkeys])
    child_takes = batch("ChildkeyTake", [[k, netuid] for k in hotkeys])
    least = max(
        link.query((S, "MinChildkeyTake"), block=b), link.query((S, "MinChildkeyTakePerSubnet"), [netuid], block=b)
    )
    stakes_to = batch("AutoStakeDestination", [[accounts[k]["cold"], netuid] for k in hotkeys])
    for i, k in enumerate(hotkeys):
        accounts[k] |= {
            "childkey_take": max(child_takes[i], least),
            "children": [] if accounts[k]["suspended"] else [list(edge) for edge in children[i]],
            "parents": [list(edge) for edge in parents[i] if not accounts[edge[1]]["suspended"]],
            "auto_stake": stakes_to[i],
        }
    return accounts


def owner_hotkeys(link, netuid: int, sub: dict, b: int) -> list[str]:
    """`get_owner_hotkeys`: the owner coldkey's hotkeys that hold a UID here, and the subnet's owner hotkey."""
    owned = list(link.query((S, "OwnedHotkeys"), [sub["SubnetOwner"]], block=b)) + [sub["SubnetOwnerHotkey"]]
    uids = link.query_batch((S, "Uids"), [[netuid, k] for k in owned], block=b)
    return sorted({k for k, uid in zip(owned, uids) if uid is not None})


def read_mechanism(link, index: int, hotkeys: list[str], sub: dict, epoch: int, b: int, a: int) -> dict:
    """Weights, bonds and activity of one mechanism as the epoch sees them.

    With commit-reveal on, weights change only when the chain reveals them, at the start of a block and before the
    epoch, so they are read from the epoch block. Nothing else may set them then (`set_weights` refuses)."""
    reveal = sub["CommitRevealWeightsEnabled"]
    weights = link.query_map((S, "Weights"), [index], block=a if reveal else b)
    commits: list[int | None] = [None] * len(hotkeys)
    if reveal:
        uid = {hotkey: at for at, hotkey in enumerate(hotkeys)}
        period = sub["RevealPeriodEpochs"]
        live = []  # (hotkey, block) of every commit that has not expired
        for commit_epoch, rows in link.query_map((S, "TimelockedWeightCommits"), [index], block=a):
            if not epoch > commit_epoch + period:
                live += [(row[0], row[1]) for row in rows]
        for hotkey, rows in link.query_map((S, "WeightCommits"), [index], block=a):
            live += [(hotkey, row[2]) for row in rows if not epoch > row[1] + period][:1]
        for hotkey, block in live:
            if hotkey in uid:
                at = uid[hotkey]
                prev = commits[at]
                commits[at] = block if prev is None else min(prev, block)
    return {
        "last_update": (list(link.query((S, "LastUpdate"), [index], block=b)) + [0] * len(hotkeys))[: len(hotkeys)],
        "weights": {str(i): [list(x) for x in row] for i, row in weights},
        "bonds": {str(i): [list(x) for x in row] for i, row in link.query_map((S, "Bonds"), [index], block=b)},
        "commit_blocks": commits,
    }


def observe(link, netuid: int, state: dict, b: int, a: int) -> dict:
    """What the epoch block shows: stored scores, the miners' amounts of its events, dividends and stakes."""
    count = state["mechanism_count"]
    indices = [netuid + m * MECHANISM_STRIDE for m in range(count)]
    events = link.query(("System", "Events"), block=a)
    miners = {
        e["attributes"]["netuid"]: e["attributes"]["emissions"]
        for e in events
        if name(e) == "IncentiveAlphaEmittedToMiners"
    }
    touched = set(state["accounts"]) | {
        acc["auto_stake"] for acc in state["accounts"].values() if acc.get("auto_stake")
    }
    touched.add(state["owner"]["hotkey"])
    touched = sorted(touched)
    extra = sorted(set(touched) - state["accounts"].keys())
    if extra:
        amounts = link.query_batch((S, "TotalHotkeyAlpha"), [[k, netuid] for k in extra], block=b)
        owners = link.query_batch((S, "Owner"), [[k] for k in extra], block=b)
        for k, amount, owner in zip(extra, amounts, owners, strict=True):
            state["accounts"][k] = {"alpha": amount, "root": 0, "cold": owner}
    stake = [
        [state["accounts"][k]["alpha"] for k in touched],
        link.query_batch((S, "TotalHotkeyAlpha"), [[k, netuid] for k in touched], block=a),
    ]

    def delta(pallet, item):
        return link.query((pallet, item), [netuid], block=a) - link.query((pallet, item), [netuid], block=b)

    return {
        "previous": link.query((S, "LastEpochBlock"), [netuid], block=b),
        "created": link.query((S, "SubnetAlphaOutEmission"), [netuid], block=a),
        "alpha_out_change": delta(S, "SubnetAlphaOut"),
        "withheld": link.query((S, "MinerBurned"), [netuid], block=a)["bits"],
        "permits": link.query((S, "ValidatorPermit"), [netuid], block=a),
        "liquidity": {
            "alpha_in": link.query((S, "SubnetAlphaInEmission"), [netuid], block=a)
            + delta("Swap", "BalancerAlphaReservoir"),
            "tao_in": link.query((S, "SubnetTaoInEmission"), [netuid], block=a) + delta("Swap", "BalancerTaoReservoir"),
            "excess": link.query((S, "SubnetExcessTao"), [netuid], block=a),
        },
        "incentive": [link.query((S, "Incentive"), [i], block=a) for i in indices],
        "bonds": [
            {str(i): [list(x) for x in row] for i, row in link.query_map((S, "Bonds"), [i], block=a)} for i in indices
        ],
        "server": [miners.get(i) for i in indices],
        "dividends": link.query((S, "Dividends"), [netuid], block=a),
        "emission": link.query((S, "Emission"), [netuid], block=a),
        "alpha_dividends": dict(link.query_map((S, "AlphaDividendsPerSubnet"), [netuid], block=a)),
        "root_dividends": dict(link.query_map((S, "RootAlphaDividendsPerSubnet"), [netuid], block=a)),
        "stake_change": {
            k: after - before for k, before, after in zip(touched, *stake, strict=True) if after != before
        },
        "pending_after": {name: link.query((S, item), [netuid], block=a) for name, item in PENDING.items()},
        "extrinsic_events": [
            {"index": e["extrinsic_idx"], "event": name(e), "attributes": e["attributes"]}
            for e in events
            if e["phase"] != "Initialization" and touches(e, netuid, touched)
        ],
    }


def share(amount: dict) -> list:
    return [amount["mantissa"], amount["exponent"]]


def read_pools(link, netuid: int, accounts: dict, keys: list, changes: dict, block: int) -> dict:
    """A stale row can equal the new total after a pool reopens. Read all holders and check their generation."""
    if not keys:
        return {}
    pairs = [[h, netuid] for h in keys]
    totals = link.query_batch((S, "TotalHotkeySharesV2"), pairs, block=block)
    epochs = link.query_batch((S, "AlphaSharePoolEpoch"), pairs, block=block)
    pools = {}
    stamps = []
    for h, total, generation in zip(keys, totals, epochs, strict=True):
        rows = link.query_map((S, "AlphaV2"), [h], block=block)
        shares = {c: share(amt) for (c, n), amt in rows if n == netuid and amt["mantissa"]}
        pools[h] = {"value": accounts[h]["alpha"] + changes.get(h, 0), "total": share(total), "shares": shares}
        if generation:
            stamps.extend((h, c, generation) for c in shares)
    if stamps:
        rows = link.query_batch((S, "AlphaShareEpoch"), [[h, c, netuid] for h, c, _ in stamps], block=block)
        for (h, c, generation), stamp in zip(stamps, rows, strict=True):
            if generation != stamp:
                del pools[h]["shares"][c]
    return pools


def balances(link, netuid: int, state: dict, seen: dict, b: int, a: int) -> None:
    credits = payout.epoch_payout(state)["credits"]
    keys = sorted(set(seen["stake_change"]) | {c["hotkey"] for c in credits if c["kind"] != "root dividend"})
    state["pools"] = read_pools(link, netuid, state["accounts"], keys, {}, b)
    seen["pools"] = read_pools(link, netuid, state["accounts"], keys, seen["stake_change"], a)
    for h, pool in state["pools"].items():
        state["accounts"][h]["has_stakers"] = bool(pool["total"][0])
    cold = sorted({c for snapshot in (state, seen) for p in snapshot["pools"].values() for c in p["shares"]})
    for snapshot, block in ((state, b), (seen, a)):
        rows = link.query_batch(("System", "Account"), [[c] for c in cold], block=block) if cold else []
        snapshot["free"] = {c: row["data"]["free"] for c, row in zip(cold, rows, strict=True)}


def name(event: dict) -> str:
    return f"{event['module_id']}.{event['event_id']}" if event["module_id"] != S else event["event_id"]


def touches(event: dict, netuid: int, hotkeys: list[str]) -> bool:
    text = json.dumps(event["attributes"], default=str)
    return str(netuid) in text and any(hotkey in text for hotkey in hotkeys)


# --- Formula against chain ---


def shown(predicted: dict) -> dict:
    """The prediction without the raw fixed-point vectors, which `stored` already shows as the chain stores them."""
    keep = ("budget", "miners", "server", "validator", "emission", "new_permits")
    mechanisms = [{key: out[key] for key in keep} for out in predicted["mechanisms"]]
    return {**predicted, "mechanisms": mechanisms}


def compare(state: dict, predicted: dict, seen: dict) -> list[str]:
    """Keep differences even if an extrinsic names the same account. Events are evidence, never an exemption."""
    out, stored = [], predicted["stored"]
    created = sum(predicted["block"].values())
    withheld = sum(m["miners"]["withheld"] for m in predicted["mechanisms"])
    total = sum(map(sum, stored["server"]))
    checks = {
        "liquidity": predicted["liquidity"],
        "created": created,
        "alpha_out_change": created - predicted["block"]["recycle"] - predicted["recycled"],
        "withheld": (withheld << 32) // total if total else 0,
        "permits": predicted["mechanisms"][-1]["new_permits"],
        "dividends": stored["dividends"],
        "emission": stored["emission"],
    }
    for key, value in checks.items():
        if seen[key] != value:
            out.append(f"{key} {seen[key]}, formula {value}")
    out += _compare_mechanisms(state["mechanism_count"], stored, seen)
    out += _compare_accounts(state, predicted, seen)
    if any(seen["pending_after"].values()):
        out.append(f"pending amounts left after the epoch: {seen['pending_after']}")
    return out


def _compare_mechanisms(count: int, stored: dict, seen: dict) -> list[str]:
    out = []
    for m in range(count):
        if seen["server"][m] != stored["server"][m]:
            out.append(f"mechanism {m}: miners got {seen['server'][m]}, formula {stored['server'][m]}")
        if seen["incentive"][m] != stored["incentive"][m]:
            out.append(f"mechanism {m}: incentive {seen['incentive'][m]}, formula {stored['incentive'][m]}")
        bonds = {str(i): [list(x) for x in row] for i, row in enumerate(stored["bonds"][m]) if row}
        if seen["bonds"][m] != bonds:
            out.append(f"mechanism {m}: bonds {seen['bonds'][m]}, formula {bonds}")
    return out


def _compare_accounts(state: dict, predicted: dict, seen: dict) -> list[str]:
    out = []
    for key, expected in (("pools", predicted["pools"]), ("free", state["free"])):
        for account in sorted(expected.keys() | seen[key].keys()):
            if expected.get(account) != seen[key].get(account):
                out.append(f"{key} {account}: {seen[key].get(account)}, formula {expected.get(account)}")
    for label, kind, chain in (
        ("alpha dividends", "dividend", seen["alpha_dividends"]),
        ("root dividends", "root dividend", seen["root_dividends"]),
    ):
        formula = {c["hotkey"]: c["alpha"] for c in predicted["credits"] if c["kind"] == kind}
        if {k: v for k, v in chain.items() if v} != formula:
            out.append(f"{label} {chain}, formula {formula}")
    credited: dict[str, int] = {}
    for credit in predicted["credits"]:
        if credit["kind"] != "root dividend":
            credited[credit["hotkey"]] = credited.get(credit["hotkey"], 0) + credit["alpha"]
    for hotkey in sorted(set(credited) | set(seen["stake_change"])):
        change, formula = seen["stake_change"].get(hotkey, 0), credited.get(hotkey, 0)
        if change != formula:
            out.append(f"stake of {hotkey} changed by {change}, formula {formula}")
    return out


if __name__ == "__main__":
    sys.exit(main())
