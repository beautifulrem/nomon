"""From domain shares to the two mechanism weight plans and exact u16 chain rows.

docs/engine.md, section 7, and docs/formats.md, section 7. Each mechanism gets a non-empty vector
of registered hotkeys whose parts per million sum to 1,000,000: a hotkey's share is summed across
domains and rounded down once, unregistered hotkeys get nothing, and every vacant or unallocated
part goes to the owner's hotkey, where the chain burns miner emission. Before sending, hotkeys are
resolved to current UIDs, missing ones move to the owner, and values are quantized to u16 with
ties to even and zeros dropped, matching SDK 11 `SetWeights` and subtensor's `I32F32` upscale.
"""

from collections import Counter

from .codes import Refused
from .formats import DOMAINS
from .params import PPM
from .steering import mechanism_vectors

U16_MAX = 65_535
FIXED_SHIFT, I32F32_THRESHOLD = 32, 32_768
KNOWN_DOMAINS = set(DOMAINS)


def _valid_shares(mapping: dict[str, int], limit: int = PPM) -> bool:
    return all(type(v) is int and v >= 0 for v in mapping.values()) and sum(mapping.values()) <= limit


def hotkey_weights(
    domain_shares: dict[str, dict[str, int]],
    mechanism_domains: dict[str, int],
    registered: list[str] | set[str],
    owner: str,
) -> dict[str, int]:
    """{hotkey: ppm} for one mechanism, non-empty and summing to 1,000,000, with the rest on `owner`."""
    allowed = set(registered)
    if owner not in allowed:
        raise Refused("W_CHECK", "owner hotkey is not registered")
    if not set(mechanism_domains) <= KNOWN_DOMAINS or not _valid_shares(mechanism_domains):
        raise Refused("W_CHECK", "mechanism domain shares out of bounds")
    if not set(domain_shares) <= KNOWN_DOMAINS or not all(_valid_shares(s) for s in domain_shares.values()):
        raise Refused("W_CHECK", "domain shares out of bounds")

    out: dict[str, int] = {}
    for hotkey in sorted(allowed - {owner}):
        ppm = sum(domain_shares.get(d, {}).get(hotkey, 0) * w for d, w in mechanism_domains.items()) // PPM
        if ppm > 0:
            out[hotkey] = ppm
    burned = PPM - sum(out.values())
    if burned > 0:
        out[owner] = burned
    return dict(sorted(out.items()))


def weights(
    domain_shares: dict[str, dict[str, int]],
    base: dict[str, int],
    claims: dict[str, int],
    registered: list[str] | set[str],
    owner: str,
    p: dict[str, int],
) -> tuple[dict[str, int], dict[str, int]]:
    """({hotkey: ppm} for mechanism 0, {hotkey: ppm} for mechanism 1)."""
    if set(base) != KNOWN_DOMAINS or not _valid_shares(base) or sum(base.values()) != PPM:
        raise Refused("W_CHECK", "invalid base domain weights")
    if not set(claims) <= KNOWN_DOMAINS or not _valid_shares(claims, p["steer_pool_ppm"]):
        raise Refused("W_CHECK", "steered claims out of bounds")
    zero, one = mechanism_vectors(base, claims, p)
    return (
        hotkey_weights(domain_shares, zero, registered, owner),
        hotkey_weights(domain_shares, one, registered, owner),
    )


def plans(
    vectors: tuple[dict[str, int], dict[str, int]],
    owner: str,
    team: list[str] | set[str],
    round_: int,
    block: int,
    version_key: int,
) -> list[dict]:
    """The two elements of `weights.json`, with each recipient marked `outside`, `team` or `burned`."""
    team_keys = set(team)
    out = []
    for mechanism, vector in enumerate(vectors):
        rows = [
            [h, ppm, "burned" if h == owner else "team" if h in team_keys else "outside"]
            for h, ppm in sorted(vector.items())
        ]
        out.append(
            {"block": block, "mechanism": mechanism, "round": round_, "rows": rows, "v": 1, "version_key": version_key}
        )
    return out


def quantize_u16(raw: dict[int, int]) -> dict[int, int]:
    """Scale `{uid: weight}` to u16 with ties to even and drop zeros, matching `bittensor.intents.weights.normalize`."""
    if not raw or any(
        type(uid) is not int or type(w) is not int or uid < 0 or uid > U16_MAX or w < 0 for uid, w in raw.items()
    ):
        raise Refused("W_CHECK", "invalid weight vector")
    top = max(raw.values())
    if top <= 0:
        raise Refused("W_CHECK", "all weights are zero")
    out: dict[int, int] = {}
    for uid, w in sorted(raw.items()):
        q, r = divmod(w * U16_MAX, top)
        value = q + int(2 * r > top or (2 * r == top and q % 2 == 1))
        if value > 0:
            out[uid] = value
    return out


def chain_upscale_u16(values: list[int]) -> list[int]:
    """Subtensor `vec_u16_max_upscale_to_u16` in `I32F32` (Q32.32 signed fixed-point) integer arithmetic."""
    if any(type(v) is not int or v < 0 or v > U16_MAX for v in values):
        raise Refused("W_CHECK", "u16 weight out of range")
    top = max(values, default=0)
    if top == 0:
        return list(values)
    half = 1 << (FIXED_SHIFT - 1)
    if top > I32F32_THRESHOLD:
        factor = (U16_MAX << FIXED_SHIFT) // top
        return [((v * factor) + half) >> FIXED_SHIFT for v in values]
    return [(((v * U16_MAX) << FIXED_SHIFT) // top + half) >> FIXED_SHIFT for v in values]


def to_u16(vector: dict[str, int], hotkeys: list[str], owner: str) -> dict[int, int]:
    """Resolve `{hotkey: ppm}` against UID-ordered `hotkeys` at send time, moving missing keys to `owner`, and scale."""
    if len(hotkeys) != len(set(hotkeys)) or owner not in hotkeys:
        raise Refused("W_CHECK", "owner hotkey is not registered")
    if (
        not vector
        or not _valid_shares(vector, sum(v for v in vector.values() if type(v) is int))
        or sum(vector.values()) <= 0
    ):
        raise Refused("W_CHECK", "empty weight vector")
    uid_of = {hotkey: uid for uid, hotkey in enumerate(hotkeys)}
    by_uid: Counter[int] = Counter()
    for hotkey, ppm in vector.items():
        if ppm > 0:
            by_uid[uid_of.get(hotkey, uid_of[owner])] += ppm
    return quantize_u16(dict(by_uid))
