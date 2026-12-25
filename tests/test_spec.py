import random
import re
import tomllib
from fractions import Fraction
from itertools import pairwise

import pytest

from spec.params import PPM, RULES, domains, load, names, subnet
from spec.records import Evidence, capped_saving, threshold
from spec.rewards import Gain, credit, shares
from spec.steering import mechanism_vectors, season_at, season_start, snapshot_blocks, steer, support

P = load("testnet")
BASE = domains()
D = list(BASE)


def run(prefs, stakes, seasons=1, start=None):
    claims = start or dict.fromkeys(D, 0)
    for _ in range(seasons):
        claims = steer(support(stakes, prefs, D), claims, P)
    return claims


def test_no_preferences_means_base_weights():
    zero, one = mechanism_vectors(BASE, run({}, {"w": 5}), P)
    assert zero == BASE
    assert all(abs(one[d] - BASE[d]) <= 2 for d in D)


def wish(rng) -> dict[str, int]:
    """Any preference that can be signed, and more often than by chance one that asks for all or for nothing."""
    cuts = sorted(rng.choice((0, PPM, rng.randrange(PPM + 1))) for _ in D)
    return {d: high - low for d, low, high in zip(D, [0, *cuts], cuts, strict=False)}


def amount(rng) -> int:
    """Stake from nothing up to the whole supply, small and large ones equally often."""
    return rng.randrange(10 ** rng.randrange(1, 17))


def test_caps_hold_for_random_histories(capsys):
    """STR-02. A history has 1 to 12 seasons; in each one a wallet may get another stake, and one changes its mind.

    With half_support as the rules have it, no backing gets a domain to its cap. So half of the histories have a smaller
    one, and the count at the end shows that every limit was reached and not only respected.
    """
    histories, seasons, rng = 100_000, 0, random.Random(20)
    pool, cap, most = P["steer_pool_ppm"], P["domain_cap_ppm"], P["season_step_ppm"]
    reached = dict.fromkeys(("pool", "cap", "step up", "step down"), 0)
    for number in range(histories):
        p = P if number % 2 else P | {"half_support_ppm": rng.randrange(1, 100)}
        wallets = "abcd"[: rng.randrange(1, 5)]
        stakes: dict[str, int] = {w: amount(rng) for w in wallets}
        prefs: dict[str, dict[str, int]] = {}
        claims = dict.fromkeys(D, 0)
        for _ in range(rng.randrange(1, 13)):
            if rng.random() < 0.5:
                stakes[rng.choice(wallets)] = amount(rng)
            prefs[rng.choice(wallets)] = wish(rng)
            new = steer(support(stakes, prefs, D), claims, p)
            steps = [new[d] - claims[d] for d in D]
            assert sum(new.values()) <= pool, (number, claims, new)
            assert min(new.values()) >= 0 and max(new.values()) <= cap, (number, claims, new)
            assert max(steps) <= most and min(steps) >= -most, (number, claims, new)
            reached["pool"] += sum(new.values()) == pool
            reached["cap"] += max(new.values()) >= cap - 20  # what all stake together gets if 99 ppm give half
            reached["step up"] += max(steps) == most
            reached["step down"] += min(steps) == -most
            claims, seasons = new, seasons + 1
    with capsys.disabled():
        print(f"\nSTR-02: {histories} random histories with {seasons} seasons; limits reached: {reached}")
    assert min(reached.values()) >= 1_000


def test_splitting_a_wallet_changes_nothing():
    """STR-03. Each wallet is cut into up to six parts of any size, also of nothing, that all want the same."""
    rng = random.Random(21)
    for _ in range(10_000):
        wallets = {
            f"w{n}": (amount(rng), wish(rng) if rng.random() < 0.8 else None) for n in range(rng.randrange(1, 5))
        }
        parts = {}
        for name, (stake, want) in wallets.items():
            cuts = sorted(rng.randrange(stake + 1) for _ in range(rng.randrange(6)))
            for n, (low, high) in enumerate(pairwise([0, *cuts, stake])):
                parts[f"{name}.{n}"] = (high - low, want)
        before = steer(support({"w": 1}, {"w": wish(rng)}, D), dict.fromkeys(D, 0), P)
        whole, split = (
            support({w: s for w, (s, _) in of.items()}, {w: want for w, (_, want) in of.items() if want}, D)
            for of in (wallets, parts)
        )
        assert whole == split
        assert steer(whole, before, P) == steer(split, before, P)


@pytest.mark.parametrize(("network", "apart"), [("mainnet", 72_000), ("testnet", 7_200), ("localnet", 720)])
def test_stake_is_read_at_three_blocks_before_a_season(network, apart):
    p, first = load(network), 1_000_000
    for season in range(4):
        start = season_start(season, first, p)
        assert snapshot_blocks(season, first, p) == [start - 1 - 2 * apart, start - 1 - apart, start - 1]
        assert (season_at(start - 1, first, p), season_at(start, first, p)) == (season - 1, season)
    assert season_start(0, first, p) == first
    # All three lie in the season before, so what is staked in its first block has its full weight in the next one.
    assert season_at(snapshot_blocks(1, first, p)[0], first, p) == 0


def test_claims_above_the_pool_are_cut_in_proportion():
    """Six and four tenths of all stake claim 171,428 and 160,000 ppm, and the pool has 300,000."""
    claims = run({"a": {D[0]: PPM}, "b": {D[1]: PPM}}, {"a": 6, "b": 4}, seasons=20)
    assert claims == {D[0]: 155_172, D[1]: 144_827, D[2]: 0}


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


def test_every_listed_subnet_fixes_an_age_and_the_parents_of_its_pools():
    for name in names("subnets"):
        fixed = subnet(name)
        assert type(fixed["since"]) is int and fixed["note"], name
        assert fixed["parents"], name
        for repository, revision in fixed["parents"].values():
            assert "/" in repository and re.fullmatch(r"[0-9a-f]{40}", revision), name
