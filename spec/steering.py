"""Stake steering: stakers move a bounded part of the emission between domains.

Mechanism 0 always follows the base weights. Mechanism 1 holds the steerable part. A domain backed
by a share s of all stake claims `domain_cap * s / (half + s)`. Whatever is not claimed follows the
base weights, so with no preferences both mechanisms are identical.
"""

from fractions import Fraction

from .params import PPM


def support(stakes: dict[str, int], preferences: dict[str, dict[str, int]], domains: list[str]) -> dict[str, Fraction]:
    """Share of all stake behind each domain. Splitting a wallet changes nothing."""
    total = sum(stakes.values())
    out = dict.fromkeys(domains, Fraction(0))
    if total <= 0:
        return out
    for key, prefs in preferences.items():
        if any(d not in out or v < 0 for d, v in prefs.items()):
            raise ValueError("unknown domain or negative preference")
        spread = max(PPM, sum(prefs.values()))
        for d, v in prefs.items():
            out[d] += Fraction(stakes.get(key, 0) * v, total * spread)
    return out


def steer(backing: dict[str, Fraction], previous: dict[str, int], p: dict[str, int]) -> dict[str, int]:
    """Next season's claims in ppm of total emission, after all three limits."""
    cap, pool, half = p["domain_cap_ppm"], p["steer_pool_ppm"], Fraction(p["half_support_ppm"], PPM)
    want = {d: Fraction(cap * s, half + s) if s else Fraction(0) for d, s in backing.items()}
    mass = sum(want.values())
    if mass > pool:
        want = {d: Fraction(w * pool, mass) for d, w in want.items()}
    out = {}
    for d, w in want.items():
        before = previous.get(d, 0)
        out[d] = max(before - p["season_step_ppm"], min(before + p["season_step_ppm"], int(w)))
    # Falling claims are also rate-limited, so rising ones wait until there is room.
    excess = sum(out.values()) - pool
    if excess > 0:
        rise = {d: out[d] - previous.get(d, 0) for d in out if out[d] > previous.get(d, 0)}
        for d, r in rise.items():
            out[d] -= -(-r * excess // sum(rise.values()))
    return out


def mechanism_vectors(
    base: dict[str, int], claims: dict[str, int], p: dict[str, int]
) -> tuple[dict[str, int], dict[str, int]]:
    """Domain shares inside mechanisms 0 and 1, each in ppm."""
    free = p["steer_pool_ppm"] - sum(claims.values())
    if free < 0:
        raise ValueError("claims exceed the steerable pool")
    one = {d: (claims.get(d, 0) + free * w // PPM) * PPM // p["steer_pool_ppm"] for d, w in base.items()}
    return dict(base), one
