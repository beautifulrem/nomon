"""Statements P1 to P6 of the whitepaper against the code in spec/. Appendix C has the arguments.

What an argument uses about the code is checked here for the rules of every network. P3 and P4 are also played out
at random in tests/test_pay.py and tests/test_spec.py.
"""

import random
from decimal import Decimal, localcontext
from fractions import Fraction

import pytest

from spec.params import PPM, domains, load
from spec.records import ONE, Evidence, capped_saving, goal, log_gain, threshold
from spec.rewards import credit
from spec.steering import mechanism_vectors, steer, support

P = load("mainnet")
D = domains()
MOST = max(D.values())


@pytest.mark.parametrize("network", ["mainnet", "testnet", "localnet"])
def test_p1_budget_of_a_season(network):
    """Every factor stays positive, a fair task leaves the expected wealth as it is, and the stakes add up to a."""
    p = load(network)
    ev, cap = Evidence.new(p), p["cap_ppm"]
    for margin in ev.ladder_ppm:
        chance = Fraction(margin + cap, 2 * cap)  # of +cap against -cap, so that the mean saving is the margin
        for bet in ev.bets:
            low, high = PPM + bet * (-cap - margin), PPM + bet * (cap - margin)
            assert low > 0
            assert chance * high + (1 - chance) * low == PPM
    one_entry = sum(Fraction(1, goal(p, test)) for test in range(1, 60))
    assert one_entry < Fraction(1, threshold(p))
    assert p["max_entries"] * one_entry <= Fraction(p["season_error_ppm"], PPM)


def test_a_gain_is_a_mean_of_capped_savings_and_not_a_saving_of_bytes():
    """A tenth less on nine tasks of ten and three times the bytes on the tenth: a record, with a ninth more in all."""
    ev, costs = Evidence.new(P), ([900_000] * 9 + [3_000_000]) * 48
    for cost in costs:
        ev.add(capped_saving(PPM, cost, P["cap_ppm"]))
    assert len(costs) == P["term_rounds"] * P["tasks_per_round"]
    assert ev.proven_ppm(goal(P, 1)) >= P["margin_ppm"]
    assert sum(costs) == 1.11 * PPM * len(costs)


def test_p2_looking_after_every_task_is_free():
    """All 4,096 courses of 12 tasks, looked at after each: the wealth ever reaches x with a chance of at most 1/x."""
    cap, margin, tasks = P["cap_ppm"], P["margin_ppm"], 12
    up = Fraction(margin + cap, 2 * cap)
    courses = []
    for number in range(2**tasks):
        ev, chance = Evidence.new(P), Fraction(1)
        for task in range(tasks):
            won = number >> task & 1
            ev.add(cap if won else -cap)
            chance *= up if won else 1 - up
        courses.append((ev.peak[margin], ev.present(margin), chance))
    assert sum(chance for _, _, chance in courses) == 1
    assert sum(present * chance for _, present, chance in courses) <= ONE
    for reached in (2, 4, 8, 16, 32):
        ever = sum(chance for peak, _, chance in courses if peak >= reached * ONE)
        at_the_end = sum(chance for _, present, chance in courses if present >= reached * ONE)
        assert at_the_end < ever <= Fraction(1, reached)


def test_p3_credits_of_steps_add_up():
    """Two savings in a row are credited like their product, or up to 3 ppm less, because every rounding is down."""
    rng = random.Random(3)
    for _ in range(20_000):
        first, second = rng.randrange(250_001), rng.randrange(250_001)
        both = PPM - (PPM - first) * (PPM - second) // PPM
        assert -3 <= credit(first) + credit(second) - credit(both) <= 0


def random_backing(rng) -> dict[str, Fraction]:
    stakes = {str(n): rng.randrange(1, 10 ** rng.randrange(1, 16)) for n in range(4)}
    wants = {name: dict.fromkeys([rng.choice(list(D))], PPM) for name in stakes if rng.random() < 0.8}
    return support(stakes, wants, list(D))


def allocation(claims: dict[str, int]) -> dict[str, int]:
    """Share of all emission that goes to each domain, over both mechanisms."""
    zero, one = mechanism_vectors(D, claims, P)
    pool = P["steer_pool_ppm"]
    return {d: (zero[d] * (PPM - pool) + one[d] * pool) // PPM for d in D}


def test_p5_what_one_season_can_move():
    """A claim moves by one step at most. The share of a domain can move by more, because the others move as well."""
    step, rng, most = P["season_step_ppm"], random.Random(5), 0
    for _ in range(2_000):
        claims = dict.fromkeys(D, 0)
        for season in range(1, 9):
            before, claims = claims, steer(random_backing(rng), claims, P)
            assert sum(claims.values()) <= P["steer_pool_ppm"]
            for d in D:
                assert claims[d] <= min(P["domain_cap_ppm"], season * step)
                assert abs(claims[d] - before[d]) <= step
                moved = abs(allocation(claims)[d] - allocation(before)[d])
                assert moved <= step * (PPM + D[d]) // PPM + 2  # each of two mechanisms rounds
                most = max(most, moved)
    assert step < most <= step * (PPM + MOST) // PPM + 2


def test_p6_rounding_only_loses_evidence():
    rng = random.Random(6)
    for _ in range(100):
        ev = Evidence.new(P)
        exact = dict.fromkeys(ev.wealth, Fraction(ONE))
        for _ in range(24):
            saving = rng.randrange(-P["cap_ppm"], P["cap_ppm"] + 1)
            ev.add(saving)
            for margin, bet in exact:
                exact[margin, bet] *= Fraction(PPM + bet * (saving - margin), PPM)
                assert ev.wealth[margin, bet] <= exact[margin, bet]


def test_p6_the_whole_number_logarithm_stays_below_the_true_one():
    """Every saving that can count. Below the cap on a loss the bound of `log_gain` holds with no exception."""
    with localcontext() as context:
        context.prec = 30
        for saving in range(1, PPM // 2 + 1, 17):
            true = -(1 - Decimal(saving) / PPM).ln() * PPM
            assert credit(saving) <= true
        own, cap = PPM, P["cap_ppm"]
        for saving in range(1, 230_000):
            got = log_gain(own - saving, own, cap, P["start_cap_ppm"])
            assert got is not None
            if got > -cap:
                assert got <= (1 - Decimal(saving) / PPM).ln() * PPM
