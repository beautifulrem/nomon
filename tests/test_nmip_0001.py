"""NMIP-1: the reference rule keeps every old limit and adds the one that the old rule misses."""

import random
from fractions import Fraction

from nmip import nmip_0001 as draft
from nmip.check import complete, read
from spec.params import PPM, domains, load
from spec.steering import mechanism_vectors, steer
from tests.test_links import ROOT

P = load("testnet")
BASE = domains()
STEP, POOL, CAP = P["season_step_ppm"], P["steer_pool_ppm"], P["domain_cap_ppm"]


def backing(rng):
    parts = [rng.random() ** 3 for _ in range(len(BASE) + 1)]
    return {d: Fraction(int(PPM * part / sum(parts)), PPM) for d, part in zip(BASE, parts, strict=False)}


def test_a_whole_share_moves_by_at_most_one_step_in_random_histories():
    rng, limited = random.Random(1), 0
    for _ in range(300):
        claims = dict.fromkeys(BASE, 0)
        for _ in range(12):
            support = backing(rng)
            old, new = steer(support, claims, P), draft.steer(support, claims, BASE, P)
            assert all(0 <= c <= CAP and abs(c - claims[d]) <= STEP for d, c in new.items())
            assert sum(new.values()) <= POOL
            assert max(map(abs, draft.moves(claims, new, BASE).values())) <= STEP
            largest = max(map(abs, draft.moves(claims, old, BASE).values()))
            assert largest <= STEP * Fraction(PPM + max(BASE.values()), PPM)
            assert largest > STEP or new == old
            limited += largest > STEP
            claims = new
    assert limited > 100


def test_steady_support_reaches_the_same_claims():
    rng = random.Random(2)
    for _ in range(300):
        start = draft.settled(steer, backing(rng), dict.fromkeys(BASE, 0), P)[-1]
        support = backing(rng)
        old = draft.settled(steer, support, start, P)
        new = draft.settled(lambda s, c, p: draft.steer(s, c, BASE, p), support, start, P)
        assert old[-1] == new[-1]
        assert len(old) <= len(new) <= len(old) + 2


def test_the_move_is_what_the_two_mechanisms_pay():
    before, after = {"native": 60_000, "android": 0, "weights": 60_000}, {"native": 10_000, "android": 50_000}
    after["weights"] = 10_000
    paid = [mechanism_vectors(BASE, claims, P)[1] for claims in (before, after)]
    for d, move in draft.moves(before, after, BASE).items():
        assert abs((paid[1][d] - paid[0][d]) * POOL / PPM - move) <= 2


def test_the_page_states_what_the_simulation_prints():
    head, page = read(ROOT / "nmip/0001-season-step.md")
    result = draft.simulate()
    assert result["season 0"] == {"claims before": 0, "claims after": 0, "payments changed": 0}
    table = [f"| {name} | {row['old']} | {row['new']} |" for name, row in result["139 subnets"].items()]
    assert len(table) == 5
    for line in table:
        assert line in page
    assert complete(ROOT / "nmip", head, page) == []
