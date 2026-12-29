"""Coldkey stakes in alpha pools. Spec 602, primitives/share-pool/src/lib.rs.

Keep SafeFloat as [mantissa, decimal exponent], including its truncations. A take or a miner payment
buys shares first. A pool dividend increases only the value those shares divide.
"""

from copy import deepcopy

LIMIT = 10**21
ZERO = [0, 0]


def normalized(m: int, e: int = 0) -> list[int]:
    if not m:
        return ZERO
    while m > LIMIT:
        m //= 10
        e += 1
    while m <= LIMIT // 10:
        m *= 10
        e -= 1
    return [m, e]


def add(a: list, b: list) -> list[int]:
    if not a[0] or not b[0]:
        return a if a[0] else b
    high, low = (a, b) if a[1] >= b[1] else (b, a)
    return normalized(high[0] + low[0] // 10 ** min(22, high[1] - low[1]), high[1])


def mul_div(amount: int, part: list, total: list) -> list[int]:
    m, e = normalized(amount)
    return normalized(m * part[0] // total[0], e + part[1] - total[1])


def deposit(pool: dict, cold: str, amount: int) -> None:
    total = pool["total"]
    if not total[0] or not pool["value"]:
        pool["total"] = normalized(amount)
        pool["shares"] = {cold: pool["total"]}
        return
    minted = mul_div(amount, total, normalized(pool["value"]))
    new = add(total, minted)
    # sub_exact_floor uses the finer exponent. Ordinary SafeFloat subtraction can give a member too much.
    gain = normalized(new[0] * 10 ** (new[1] - total[1]) - total[0], total[1])
    pool["total"] = new
    pool["shares"][cold] = add(pool["shares"].get(cold, ZERO), gain)


def apply(before: dict, credits: list) -> dict:
    after = deepcopy(before)
    for credit in credits:
        if credit["kind"] == "root dividend":  # queued for a basket, outside the local share pool
            continue
        pool = after[credit["hotkey"]]
        if credit["cold"] is not None:
            deposit(pool, credit["cold"], credit["alpha"])
        pool["value"] += credit["alpha"]
    return after


def stake(pool: dict, cold: str) -> int:
    if not pool["total"][0]:
        return 0
    m, e = mul_div(pool["value"], pool["shares"].get(cold, ZERO), pool["total"])
    return min(pool["value"], m // 10 ** min(-e, 22) if e < 0 else m * 10 ** min(e, 22))


def changes(before: dict, after: dict) -> dict:
    return {
        h: {c: stake(new, c) - stake(before[h], c) for c in sorted(new["shares"].keys() | before[h]["shares"].keys())}
        for h, new in after.items()
    }
