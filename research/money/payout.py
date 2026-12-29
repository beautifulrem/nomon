"""What one epoch of one subnet pays, computed from chain state with the runtime's own rounding (X14, RQ-06).

The code that pays is subtensor's at spec 602: `pallets/subtensor/src/coinbase/run_coinbase.rs`, with the split
between mechanisms of `subnets/mechanism.rs` and the epoch of `yuma.py`. Every function here is pure and works on the
integers that `read.py` takes from the chain at fixed block hashes. Amounts are rao of the subnet's alpha.
`cold` is a coldkey: with an address behind it, a field name that ends in "key" looks like a secret to `gitleaks`.

This is separate code on purpose: the check of WP-22 (INC-06) uses it against our own publisher, so it shares nothing
with the engine's weights or rewards.
"""

from research.money import pools, yuma
from research.money.fixed import U16_MAX, U64_MAX, U64F64, U96F32, largest_remainder

SUPPLY = 21_000_000_000_000_000  # `TotalSupply`, lib.rs:1076
BLOCK_ALPHA = 1_000_000_000  # `DefaultBlockEmission`, lib.rs:1124
SLOTS = ("burn", "recycle", "owner", "validator", "miner")  # `SubnetEmissionWeights`, in this order
ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def block_alpha(issuance: int) -> int:
    """Alpha a subnet creates in one block (`get_block_emission_for_issuance`, `coinbase/block_emission.rs` 38-81):
    1 alpha, halved each time the subnet's issuance passes another half of what is left of the supply.

    The runtime takes the whole part of log2(1 / (1 - issuance / supply)) from two I96F32 quotients, each rounded
    down. A rounded-down quotient reaches a whole number exactly when the exact one does, so up to 32 halvings this
    comparison of integers is the same test, and after 30 the result is 0 either way."""
    if issuance >= SUPPLY:
        return 0
    halvings = 0
    while issuance << (halvings + 1) >= SUPPLY * ((1 << (halvings + 1)) - 1):
        halvings += 1
    return BLOCK_ALPHA >> halvings


def validator_default(owner_cut: int) -> int:
    """`default_validator_emission`: half of what the chain's default owner cut (a u16 part) leaves, in u64 parts."""
    return (U64_MAX - owner_cut * U64_MAX // U16_MAX) // 2


def root_proportion(issuance: int, root_tao: int, stored_tao_weight: int) -> int:
    weighted = U96F32.mul(U96F32.num(root_tao), yuma.tao_weight(stored_tao_weight))
    return U96F32.div(weighted, U96F32.add(weighted, U96F32.num(issuance)))


def liquidity(block: dict) -> dict:
    """From the runtime gate's Q64 final weight to pool inputs before the reservoir, run_coinbase.rs:310-373."""
    q = block["quote"]
    price = U64F64.one
    if q is not None:
        ratio = U64F64.div(U64F64.num(10**18 - q), U64F64.num(q))
        reserves = U64F64.div(U64F64.num(block["tao_reserve"]), U64F64.num(block["alpha_reserve"]))
        price = U64F64.mul(ratio, reserves)
    price = U96F32.num(price, U64F64)
    emission = U64F64.mul(U64F64.num(block_alpha(block["tao_issuance"])), block["weight"])
    tao = U96F32.num(emission, U64F64)
    alpha = U96F32.div(tao, price)
    proportion = root_proportion(block["issuance"], block["root_tao"], block["tao_weight"])
    cap = U96F32.mul(proportion, U96F32.num(block_alpha(block["issuance"])))
    injection = U96F32.mul(cap, price) if alpha > cap else tao
    return {
        "alpha_in": U96F32.to_u64(min(alpha, cap)),
        "tao_in": U96F32.to_u64(injection),
        "excess": U96F32.to_u64(tao - injection),
    }


def root_share(issuance: int, root_tao: int, stored_tao_weight: int, owner_cut: int) -> int:
    """Root's baseline share of the block (`baseline_root_emission_share`, `subnets/emission_weights.rs`):
    `V0 * x / (x + A)` with `x` the TAO staked on root times the TAO weight and `A` the subnet's alpha issuance. U96F32."""
    proportion = root_proportion(issuance, root_tao, stored_tao_weight)
    default = U96F32.div(U96F32.num(validator_default(owner_cut)), U96F32.num(U64_MAX))
    return U96F32.mul(proportion, default)


def block_split(block: dict) -> dict:
    """Where one block's alpha goes (`emit_to_subnets`, `run_coinbase.rs` 380-485).

    The alpha is cut into the slots of the subnet's emission vector by largest remainder, so the parts add up to the
    block. Root takes its baseline off the top of the validator slot. `issuance` is the subnet's alpha issuance after
    the block before, `alpha_in` what this block adds to the pool before root's share is computed."""
    alpha = block_alpha(block["issuance"])
    parts = dict(zip((*SLOTS, "gamma"), largest_remainder([*block["vector"], block["gamma"]], alpha)))
    issuance = block["issuance"] + block["alpha_in"] + sum(parts.values()) - parts["recycle"]
    share = root_share(issuance, block["root_tao"], block["tao_weight"], block["owner_cut"])
    if block["vector"][3] <= U96F32.to_u64(U96F32.mul(share, U96F32.num(U64_MAX))):
        root = parts["validator"]
    else:
        root = min(U96F32.to_u64(U96F32.mul(U96F32.num(alpha), share)), parts["validator"])
    parts["validator"] -= root
    # Without root sales root's part is recycled at once (`root_sell_flag`, total moving price at or below 1).
    parts["root"], parts["recycle"] = (root, parts["recycle"]) if block["root_sell"] else (0, parts["recycle"] + root)
    return parts


def split_mechanisms(amount: int, split: list[int] | None, count: int) -> list[int]:
    """`split_emissions` (`subnets/mechanism.rs` 777-806): by the owner's split, or evenly; mechanism 0 gets what the
    rounding down leaves."""
    if split and len(split) == count:
        parts = [amount * share // U16_MAX for share in split]
    else:
        parts = [amount // count] * count
    parts[0] += amount - sum(parts)
    return parts


def account(ss58: str) -> bytes:
    """The 32 bytes of an address with a one-byte prefix. The runtime orders accounts by these bytes, and ties of
    rounding go by that order."""
    number = 0
    for letter in ss58:
        number = number * 58 + ALPHABET.index(letter)
    return number.to_bytes(35, "big")[1:33]


def epoch_payout(state: dict) -> dict:
    """Everything one epoch pays: the drained pending amounts, the epoch of each mechanism, and who gets what."""
    pending = dict(state["pending"])
    injection = liquidity(state["block"])
    block = block_split(state["block"] | injection)
    for name in ("miner", "validator", "root", "owner"):
        pending[name] += block[name]
    count, split = state["mechanism_count"], state["split"]
    miners, locals_, roots = (split_mechanisms(pending[name], split, count) for name in ("miner", "validator", "root"))
    totals = split_mechanisms(pending["miner"] + pending["validator"] + pending["root"], split, count)
    sub = subnet_inputs(state)
    mechanisms = []
    for m in range(count):
        out = yuma.epoch(sub, state["mechanisms"][m], totals[m], miners[m])
        out["budget"] = {"total": totals[m], "miner": miners[m], "validator": locals_[m], "root": roots[m]}
        withheld = sum(out["server"][n["uid"]] for n in state["neurons"] if n["hotkey"] in state["owner_hotkeys"])
        # The miner budget of a mechanism: paid to miners, withheld from the owner's hotkeys (burned or recycled),
        # and what no incentive claims, which goes to the validators' dividends.
        paid = sum(out["server"]) - withheld
        out["miners"] = {"paid": paid, "withheld": withheld, "to_validators": miners[m] - paid - withheld}
        mechanisms.append(out)
    paid = distribute(state, pending, mechanisms)
    if "pools" in state:
        after = pools.apply(state["pools"], paid["credits"])
        paid["pools"] = after
        paid["coldkey_change"] = pools.changes(state["pools"], after)
    return {
        "block": block,
        "liquidity": injection,
        "pending": pending,
        "mechanisms": mechanisms,
        **paid,
        "stored": stored(state, mechanisms),
    }


def subnet_inputs(state: dict) -> dict:
    neurons = state["neurons"]
    hotkeys = [neuron["hotkey"] for neuron in neurons]
    accounts = state["accounts"]
    stakes = {hotkey: (a["alpha"], a["root"]) for hotkey, a in accounts.items()}
    links = {h: (accounts[h]["children"], accounts[h]["parents"]) for h in hotkeys}
    return {
        **state["subnet"],
        "n": len(neurons),
        "registered": [n["registered"] for n in neurons],
        "permits": [n["permit"] for n in neurons],
        "stake": yuma.stake_weights(hotkeys, stakes, links, state["tao_weight"]),
    }


def stored(state: dict, mechanisms: list) -> dict:
    """What the epoch writes, to compare with the chain: scores per mechanism, and the subnet's dividends and
    emission folded over the mechanisms (`epoch_per_mechanism_with_budgets`)."""
    total = sum(m["budget"]["total"] for m in mechanisms)
    n = len(state["neurons"])
    dividends, emission = [0] * n, [0] * n
    for m, out in enumerate(mechanisms):
        share = (
            U64F64.div(U64F64.num(out["budget"]["total"]), U64F64.num(total))
            if total
            else (U64F64.one if m == 0 else 0)
        )
        for uid in range(n):
            added = U64F64.mul(U64F64.num(yuma.u16(out["dividends"][uid])), share)
            dividends[uid] = min(U64F64.to_u64(U64F64.add(U64F64.num(dividends[uid]), added)), U16_MAX)
            emission[uid] += out["emission"][uid]
    return {
        "incentive": [[yuma.u16(x) for x in out["incentive"]] for out in mechanisms],
        "bonds": [out["bonds"] for out in mechanisms],
        "server": [out["server"] for out in mechanisms],
        "dividends": dividends,
        "emission": emission,
    }


def distribute(state: dict, pending: dict, mechanisms: list) -> dict:
    """`distribute_emission` and `distribute_dividends_and_incentives` (`run_coinbase.rs` 735-1090)."""
    neurons = state["neurons"]
    incentive = {n["hotkey"]: sum(m["server"][n["uid"]] for m in mechanisms) for n in neurons}
    dividend = {n["hotkey"]: sum(m["validator"][n["uid"]] for m in mechanisms) for n in neurons}
    to_validators = pending["miner"] + pending["validator"] - sum(incentive.values())
    alpha_divs, root_divs, recycled = dividends(state, dividend, to_validators, pending["root"])
    credits, burned = [], 0
    owner = state["owner"]
    opened = set()  # hotkeys whose pool got a member in this epoch, by a credit to one coldkey
    if pending["owner"]:
        credits.append({"kind": "owner", "hotkey": owner["hotkey"], "cold": owner["cold"], "alpha": pending["owner"]})
        opened.add(owner["hotkey"])
    for hotkey, amount in sorted(incentive.items(), key=lambda item: account(item[0])):
        if not amount:
            continue
        if hotkey in state["owner_hotkeys"]:
            burned, recycled = (burned, recycled + amount) if owner["recycle"] else (burned + amount, recycled)
            continue
        neuron = state["accounts"][hotkey]
        credits.append(
            {
                "kind": "incentive",
                "hotkey": neuron["auto_stake"] or hotkey,
                "cold": neuron["cold"],
                "alpha": amount,
            }
        )
        opened.add(credits[-1]["hotkey"])
    for kind, divs in (("dividend", alpha_divs), ("root dividend", root_divs)):
        for hotkey, total in divs.items():
            info = state["accounts"][hotkey]
            take = U96F32.to_u64(
                U96F32.mul(U96F32.div(U96F32.num(info["take"]), U96F32.num(U16_MAX)), U96F32.num(total))
            )
            if take:
                credits.append({"kind": kind + " take", "hotkey": hotkey, "cold": info["cold"], "alpha": take})
                opened.add(hotkey)
            if total - take:
                # No coldkey: the members of the hotkey's pool by their shares, or for root the hotkey's root
                # stakers, who get it later from a queue. A pool without members pays its hotkey's owner.
                rest = {"kind": kind, "hotkey": hotkey, "alpha": total - take, "cold": None}
                if kind == "dividend" and not info["has_stakers"] and hotkey not in opened:
                    rest["cold"] = info["cold"]
                credits.append(rest)
    return {"credits": credits, "burned": burned, "recycled": recycled, "to_validators": to_validators}


def dividends(state: dict, dividend: dict, budget: int, root_budget: int) -> tuple[dict, dict, int]:
    """`calculate_dividend_and_incentive_distribution_inner` (`run_coinbase.rs` 920-1023): each validator's dividend
    is shared with its parents, then the local and the root budget are each cut by largest remainder. What has no
    recipient, and the childkey burn, is recycled."""
    units: dict[str, list[int]] = {}
    burn_alpha = burn_root = 0
    for hotkey in sorted(dividend, key=account):
        slices, b_alpha, b_root = parent_child(state, hotkey, dividend[hotkey])
        burn_alpha, burn_root = U96F32.add(burn_alpha, b_alpha), U96F32.add(burn_root, b_root)
        for recipient, parts in slices:
            entry = units.setdefault(recipient, [0, 0, 0])
            for at in range(3):
                entry[at] = U96F32.add(entry[at], parts[at])
    order = sorted(units, key=account)
    alpha = largest_remainder([units[h][0] for h in order] + [burn_alpha], budget)
    root = largest_remainder([x for h in order for x in units[h][1:]] + [burn_root], root_budget)
    alpha_divs = {h: alpha[at] + root[2 * at + 1] for at, h in enumerate(order)}
    root_divs = {h: root[2 * at] for at, h in enumerate(order)}
    recycled = budget - sum(alpha[:-1]) + root_budget - sum(root[:-1])
    return alpha_divs, root_divs, recycled


def parent_child(state: dict, hotkey: str, dividend: int) -> tuple[list, int, int]:
    """`split_parent_child_dividends` (`run_coinbase.rs` 1110-1270): parents get the part of their stake that they lend
    the hotkey, less its childkey take and the childkey burn; alpha and root each by their own stake. U96F32."""
    info, weight = state["accounts"][hotkey], yuma.tao_weight(state["tao_weight"])
    if dividend == 0:
        return [(parent, (0, 0, 0)) for _, parent in info["parents"]] + [(hotkey, (0, 0, 0))], 0, 0
    whole = U96F32.num(dividend)
    remaining, burn = whole, U96F32.div(U96F32.num(state["ck_burn"]), U96F32.num(U64_MAX))
    child_take = U96F32.div(U96F32.num(info["childkey_take"]), U96F32.num(U16_MAX))
    kept = U96F32.one
    for proportion, _ in info["children"]:
        kept = U96F32.sub(kept, U96F32.div(U96F32.num(proportion), U96F32.num(U64_MAX)))
    own_alpha, own_root = stake_parts(state, hotkey, weight)
    own = U96F32.add(U96F32.mul(own_alpha, kept), U96F32.mul(own_root, kept))
    total, lent = own, []
    for proportion, parent in info["parents"]:
        fraction = U96F32.div(U96F32.num(proportion), U96F32.num(U64_MAX))
        alpha, root = stake_parts(state, parent, weight)
        part = U96F32.add(U96F32.mul(alpha, fraction), U96F32.mul(root, fraction))
        total = U96F32.add(total, part)
        lent.append((parent, part, U96F32.checked_div(alpha, U96F32.add(alpha, root)) or 0))
    slices, takes, burns = [], [0, 0], [0, 0]  # alpha and root
    for parent, part, alpha_prop in lent:
        paid = U96F32.mul(whole, U96F32.checked_div(part, total) or 0)
        remaining = U96F32.sub(remaining, paid)
        cut = [0, 0]  # burn, take
        if state["accounts"][parent]["cold"] != info["cold"]:
            cut = [U96F32.mul(burn, paid), U96F32.mul(child_take, paid)]
            paid = U96F32.sub(U96F32.sub(paid, cut[0]), cut[1])
        alphas = [U96F32.mul(x, alpha_prop) for x in (paid, cut[1], cut[0])]
        roots = [U96F32.sub(x, a) for x, a in zip((paid, cut[1], cut[0]), alphas)]
        if not state["accounts"][parent]["root_registered"]:
            roots = [0, 0, 0]
        takes = [U96F32.add(takes[0], alphas[1]), U96F32.add(takes[1], roots[1])]
        burns = [U96F32.add(burns[0], alphas[2]), U96F32.add(burns[1], roots[2])]
        slices.append((parent, (alphas[0], roots[0], 0)))
    own_total = U96F32.add(own_alpha, own_root)
    if total == 0 and own_total == 0:
        mine = (remaining, 0)
    elif total > 0 and own == 0:
        mine = (0, 0)
    else:
        alpha = U96F32.mul(remaining, U96F32.checked_div(own_alpha, own_total) or 0)
        mine = (alpha, U96F32.sub(remaining, alpha) if info["root_registered"] else 0)
    slices.append((hotkey, (U96F32.add(mine[0], takes[0]), mine[1], takes[1])))
    return slices, burns[0], burns[1]


def stake_parts(state: dict, hotkey: str, weight: int) -> tuple[int, int]:
    """A hotkey's own alpha on the subnet and its root stake times the TAO weight, as U96F32."""
    stake = state["accounts"][hotkey]
    return U96F32.num(stake["alpha"]), U96F32.mul(U96F32.num(stake["root"]), weight)
