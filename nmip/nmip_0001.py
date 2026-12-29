"""NMIP-1, reference code and simulation. nmip/replay.py judges the stored rounds. The live rule stays `spec/steering.py` until the proposal is active.

uv run --locked python -m nmip.nmip_0001
"""

import json
from collections.abc import Callable
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

from spec import steering
from spec.params import PPM, domains, load

DATA = Path(__file__).resolve().parents[1] / "research/steering"


def moves(before: dict[str, int], after: dict[str, int], base: dict[str, int]) -> dict[str, Fraction]:
    """Change of each domain's whole share, in ppm of miner emission: its claim and its part of the unclaimed pool."""
    claimed = sum(after.values()) - sum(before.values())
    return {d: after[d] - before[d] - Fraction(claimed * w, PPM) for d, w in base.items()}


def steer(
    backing: dict[str, Fraction], previous: dict[str, int], base: dict[str, int], p: dict[str, int]
) -> dict[str, int]:
    """Today's rule, then one factor for all claims so that no whole share moves by more than one step."""
    before = {d: previous.get(d, 0) for d in base}
    after = steering.steer(backing, previous, p)
    largest = max(abs(m) for m in moves(before, after, base).values())
    if largest <= p["season_step_ppm"]:
        return after
    # Rounding down keeps the sum inside the pool and can add less than 1 ppm to a move, which the 1 pays for.
    factor = (p["season_step_ppm"] - 1) / largest
    return {d: int(before[d] + factor * (after[d] - before[d])) for d in base}


def settled(rule: Callable, backing: dict[str, Fraction], claims: dict[str, int], p: dict[str, int]) -> list[dict]:
    """The claims of each season until they stop changing under steady support."""
    seasons = [claims]
    while (claims := rule(backing, claims, p)) != seasons[-1]:
        seasons.append(claims)
    return seasons


def simulate() -> dict[str, dict]:
    """The stored season, and the largest holder of 139 real subnets who moves from two domains to the third."""
    p, base = load("testnet"), domains()

    def new(backing, claims, p):
        return steer(backing, claims, base, p)

    season = json.loads((DATA / "season0.json").read_text())["stakes"]
    support = {d: Fraction(int(n), int(season["total"]) or 1) for d, n in season["support"].items()}
    old_claims, new_claims = [rule(support, {}, p) for rule in (steering.steer, new)]
    assert old_claims == season["claims"]
    stored = {
        "claims before": sum(old_claims.values()),
        "claims after": sum(new_claims.values()),
        "payments changed": sum(old_claims[d] != new_claims[d] for d in base),
    }

    found = {"old": [], "new": []}
    for row in json.loads((DATA / "stake.json").read_text())["subnets"].values():
        total = row["total"] - row["unassigned"] - row["rounding"] - row["owner"]
        stakes = {"voter": row["largest"], "silent": total - row["largest"]}
        split = steering.support(stakes, {"voter": {"native": PPM // 2, "weights": PPM // 2}}, list(base))
        pivot = steering.support(stakes, {"voter": {"android": PPM}}, list(base))
        start = settled(steering.steer, split, dict.fromkeys(base, 0), p)[-1]
        for name, rule in (("old", steering.steer), ("new", new)):
            path = settled(rule, pivot, start, p)
            steps = [max(map(abs, moves(a, b, base).values())) for a, b in pairwise(path)]
            found[name].append((float(max(steps)), len(steps), path[-1]))
    assert [row[2] for row in found["old"]] == [row[2] for row in found["new"]]

    def table(rows):
        largest, seasons = [row[0] for row in rows], sorted(row[1] for row in rows)
        return {
            "Subnets where a whole share moves by more than five points in a season": sum(
                m > p["season_step_ppm"] for m in largest
            ),
            "Largest move, smallest over the subnets, ppm": f"{min(largest):,.0f}",
            "Largest move, largest over the subnets, ppm": f"{max(largest):,.0f}",
            "Seasons until the new preference has its full effect, median": seasons[len(seasons) // 2],
            "Seasons until the new preference has its full effect, longest": seasons[-1],
        }

    old, new_rows = table(found["old"]), table(found["new"])
    return {"season 0": stored, "139 subnets": {k: {"old": old[k], "new": new_rows[k]} for k in old}}


if __name__ == "__main__":
    print(json.dumps(simulate(), indent=1))
