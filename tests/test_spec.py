import random
import tomllib
from fractions import Fraction

import pytest

from spec.params import PPM, RULES, domains, load
from spec.records import Evidence, capped_saving, threshold
from spec.rewards import Gain, credit, shares
from spec.rounding import apportion
from spec.steering import mechanism_vectors, steer, support

P = load("testnet")
BASE = domains()
D = list(BASE)


def run(prefs, stakes, seasons=1, start=None):
    claims = start or dict.fromkeys(D, 0)
    for _ in range(seasons):
        claims = steer(support(stakes, prefs, D), claims, P)
    return claims


def test_apportion_is_exact():
    assert apportion({"a": 1, "b": 1, "c": 1}, 65535) == {"a": 21845, "b": 21845, "c": 21845}
    assert apportion({"a": 1, "b": 1}, 3) == {"a": 2, "b": 1}


def test_no_preferences_means_base_weights():
    zero, one = mechanism_vectors(BASE, run({}, {"w": 5}), P)
    assert zero == BASE
    assert all(abs(one[d] - BASE[d]) <= 2 for d in D)


def test_caps_hold_for_random_histories():
    rng = random.Random(1)
    claims = dict.fromkeys(D, 0)
    for _ in range(3000):
        stakes = {f"w{i}": rng.randrange(10**12) for i in range(5)}
        prefs = {w: {d: rng.randrange(PPM) for d in D} for w in stakes if rng.random() < 0.7}
        new = steer(support(stakes, prefs, D), claims, P)
        assert sum(new.values()) <= P["steer_pool_ppm"]
        assert all(0 <= v <= P["domain_cap_ppm"] for v in new.values())
        assert all(abs(new[d] - claims[d]) <= P["season_step_ppm"] for d in D)
        claims = new


def test_splitting_a_wallet_changes_nothing():
    whole = run({"w": {D[0]: PPM}}, {"w": 900, "x": 9100})
    split = run({f"w{i}": {D[0]: PPM} for i in range(9)}, {**{f"w{i}": 100 for i in range(9)}, "x": 9100})
    assert whole == split


def test_half_support_gives_half_the_cap():
    half = Fraction(P["half_support_ppm"], PPM)
    backing = {d: half if d == D[0] else Fraction(0) for d in D}
    claims = dict.fromkeys(D, 0)
    for _ in range(10):
        claims = steer(backing, claims, P)
    assert claims[D[0]] == P["domain_cap_ppm"] // 2


def test_capped_saving():
    assert capped_saving(100, 95, 250_000) == 50_000
    assert capped_saving(100, 900, 250_000) == -250_000
    with pytest.raises(ValueError):
        capped_saving(100, 0, 250_000)


def feed(savings):
    ev = Evidence.new(P)
    for s in savings:
        ev.add(max(-P["cap_ppm"], min(P["cap_ppm"], int(s * PPM))))
    return ev.proven_ppm(threshold(P))


def test_real_gain_is_proven_and_copy_is_not():
    rng = random.Random(2)
    assert feed(rng.gauss(0.08, 0.05) for _ in range(400)) >= P["margin_ppm"]
    assert feed(rng.gauss(0.0, 0.05) for _ in range(400)) == 0
    assert feed([0.0] * 5000) == 0


def test_wealth_is_a_fair_game():
    """Exact expectation over a two-point law whose mean equals the margin is at most one."""
    ev, m = Evidence.new(P), P["margin_ppm"]
    lo, hi = -P["cap_ppm"], P["cap_ppm"]
    q = Fraction(m - lo, hi - lo)
    for b in ev.bets[m]:
        assert q * (PPM + b * (hi - m)) + (1 - q) * (PPM + b * (lo - m)) == PPM
        assert PPM + b * (lo - m) > 0


def test_credit_of_two_steps_equals_one_step():
    a, b = 120_000, 80_000
    both = PPM - (PPM - a) * (PPM - b) // PPM
    assert abs(credit(a) + credit(b) - credit(both)) <= 3
    assert credit(250_000) == 287_682


def test_rewards_are_linear_below_full_gain():
    g = P["full_gain_ppm"] // 4
    whole, vacant = shares([Gain("a", 2 * g, 3)], P)
    parts, _ = shares([Gain("a", g, 3), Gain("a", g, 3)], P)
    assert abs(whole["a"] - parts["a"]) <= 1
    assert whole["a"] + vacant == PPM
    assert shares([], P) == ({}, PPM)


def test_every_parameter_says_where_it_comes_from():
    for name, entry in tomllib.loads(RULES.read_text())["param"].items():
        assert entry["status"] in {"measured", "simulated", "proposed", "testnet"}, name
        assert entry["unit"] and entry["note"], name
