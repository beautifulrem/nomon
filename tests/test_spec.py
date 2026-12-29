import json
import random
import re
import shutil
import tomllib
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

import pytest

from rules.freeze import COMMAND, check_frozen, freeze
from spec.formats import encode
from spec.params import PPM, RULES, domains, load, meta, names, subnet, version_path
from spec.records import Evidence, StartEvidence, capped_saving, goal, log_gain, threshold
from spec.rewards import credit, shares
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
            # The whole share also has a part of the unclaimed pool, so it may move by up to 7 points.
            whole = [step * PPM - sum(steps) * w for step, w in zip(steps, BASE.values(), strict=True)]
            assert max(map(abs, whole)) <= most * (PPM + max(BASE.values())), (number, claims, new)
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


def test_all_tests_of_an_entry_share_one_stake():
    """However often an entry starts again, its chances of a false record add up to less than one in `threshold`."""
    assert goal(P, 1) == 2 * threshold(P) == 5_120
    assert all(goal(P, test + 1) == 2 * goal(P, test) for test in range(1, 200))
    assert sum(Fraction(1, goal(P, test)) for test in range(1, 200)) < Fraction(1, threshold(P))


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
    for b in ev.bets:
        assert q * (PPM + b * (hi - m)) + (1 - q) * (PPM + b * (lo - m)) == PPM


def test_no_single_task_can_take_the_whole_wealth():
    ev = Evidence.new(P)
    assert max(ev.bets) * (P["cap_ppm"] + max(ev.ladder_ppm)) < PPM


def test_credit_of_two_steps_equals_one_step():
    a, b = 120_000, 80_000
    both = PPM - (PPM - a) * (PPM - b) // PPM
    assert abs(credit(a) + credit(b) - credit(both)) <= 3
    assert credit(250_000) == 287_682


def test_dry_cut_burns_the_difference_until_a_new_credited_record():
    from spec.rewards import domain_shares

    line = [{"hotkey": "a", "gains": [[0, 33_333, P["decay_ppb"]]]}]
    record = {"domain": "native", "round": 0, "kind": "record", "credit_ppm": 33_333}
    book = [record]

    def pay(day, ran=True):
        return domain_shares(line, book, "native", day, ran, P)

    assert pay(59) == shares(line, 59, P)
    book.extend(
        [record | {"round": 60, **change} for change in ({"kind": "gain"}, {"domain": "android"}, {"credit_ppm": 0})]
    )
    cut = shares(line, 60, P)[0]["a"] // 2
    assert pay(60) == ({"a": cut}, PPM - cut)
    assert pay(61, False) == pay(61)
    book.append(record | {"round": 62})
    assert pay(62) == shares(line, 62, P)


def test_future_records_cannot_reset_an_earlier_dry_cut():
    from spec.rewards import domain_shares

    line = [{"hotkey": "a", "gains": [[0, 33_333, P["decay_ppb"]]]}]
    record = {"domain": "native", "round": 0, "kind": "record", "credit_ppm": 33_333}
    book = [record, record | {"round": 100}]
    assert domain_shares(line, book, "native", 65, True, P) == domain_shares(line, book[:1], "native", 65, True, P)


def test_rewards_are_linear_below_full_gain():
    """Three rounds after two codecs of one hotkey were credited, and after one codec with the credit of both."""
    g = P["full_gain_ppm"] // 4
    whole, vacant = shares([{"hotkey": "a", "gains": [[0, 2 * g, P["decay_ppb"]]]}], 3, P)
    parts, _ = shares([{"hotkey": "a", "gains": [[0, g, P["decay_ppb"]]]}] * 2, 3, P)
    assert abs(whole["a"] - parts["a"]) <= 1
    assert whole["a"] + vacant == PPM
    assert shares([], 3, P) == ({}, PPM)


def test_the_holder_has_a_standing_part_that_does_not_fade():
    """The last codec of the line counts for 2% of the full level more than its live gains (X4). Our start line gets
    nothing, a holder who has left gets nothing, and a domain that is full pays its share and no more."""
    start, standing, decay = {"hotkey": None, "gains": []}, P["standing_ppm"], P["decay_ppb"]
    a, b = ({"hotkey": k, "gains": [[0, P["full_gain_ppm"] // 10, decay]]} for k in "ab")
    assert shares([start], 3, P) == ({}, PPM)
    assert shares([start, a, b], 0, P)[0] == {"a": PPM // 10, "b": PPM // 10 + standing}
    assert shares([start, a, b], 5_000, P) == ({"b": standing}, PPM - standing)
    assert shares([start, a, b | {"gains": []}], 0, P)[0] == {"a": PPM // 10}
    large = {"hotkey": "c", "gains": [[0, 3 * P["full_gain_ppm"], decay]]}
    got, vacant = shares([start, a, large], 0, P)
    assert vacant == 1 and got["a"] < PPM // 30  # of 3.12 times the full level, 0.1 are those of a


def test_log_gain_never_overestimates_exact_logarithm():
    import math

    cap_loss, cap_gain = P["cap_ppm"], P["start_cap_ppm"]
    assert log_gain(None, 900_000, cap_loss, cap_gain) is None
    assert log_gain(1_000_000, None, cap_loss, cap_gain) == -cap_loss
    assert log_gain(1_000_000, 1_000_000, cap_loss, cap_gain) == 0
    for base, own in (
        (1_000_000, 900_000),
        (1_000_000, 600_000),
        (1_000_000, 250_000),
        (1_000_000, 100_000),
        (1_000_000, 1_100_000),
        (1_000_000, 1_250_000),
        (1_000_000, 1_500_000),
        (1_000_000, 4_000_000),
        (4, 5),
        (774_600, 600_000),
    ):
        exact = math.floor(PPM * math.log(base / own))
        got = log_gain(base, own, cap_loss, cap_gain)
        assert got is not None
        assert -cap_loss <= got <= cap_gain
        if -cap_loss < got < cap_gain:
            assert exact - 5 <= got <= exact
    with pytest.raises(ValueError, match="positive"):
        log_gain(0, 1, cap_loss, cap_gain)
    # StartEvidence never uses a bet that can drive wealth negative on the worst loss.
    ev = StartEvidence.new(P)
    for m, _, bs, _, _, _ in ev.rows:
        assert all(b * (P["cap_ppm"] + m) < 4 * PPM for b in bs)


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


def _v1_fixture(root: Path, target: Path) -> Path:
    target.mkdir()
    v1_text = re.sub(r"(?m)^from_round\s*=\s*\d+", "from_round = 10", version_path(1).read_text(), count=1)
    (target / "rules.toml").write_text(v1_text)
    shutil.copytree(root / "spec", target / "spec", ignore=shutil.ignore_patterns("__pycache__"))
    (target / "runner").mkdir()
    shutil.copy2(root / "runner/fuel.json", target / "runner")
    freeze(target)
    return target


def test_rules_and_spec_are_frozen_and_unbumped_changes_fail(tmp_path: Path):
    """Changing rules.toml or spec/ without increasing [meta] version and freezing fails CI and names the command."""
    root = RULES.parent
    active_ver = meta(RULES)["version"]
    check_frozen(root)
    assert version_path(1).exists() and version_path(active_ver).exists()
    assert load("testnet", version_path(active_ver)) == load("testnet")

    # Mutate an isolated copy of the live tree without assuming which version is active.
    live = tmp_path / "live"
    live.mkdir()
    shutil.copy2(root / "rules.toml", live / "rules.toml")
    shutil.copytree(root / "rules", live / "rules")
    shutil.copytree(root / "spec", live / "spec", ignore=shutil.ignore_patterns("__pycache__"))
    (live / "runner").mkdir()
    shutil.copy2(root / "runner/fuel.json", live / "runner")
    check_frozen(live)

    original_rules = (live / "rules.toml").read_text()
    (live / "rules.toml").write_text(original_rules + "# unbumped edit\n")
    with pytest.raises(AssertionError, match=COMMAND):
        check_frozen(live)
    (live / "rules.toml").write_text(original_rules)
    check_frozen(live)

    cost_py = live / "spec" / "cost.py"
    original_cost = cost_py.read_text()
    cost_py.write_text(original_cost + "\n# changed rule comment\n")
    with pytest.raises(AssertionError, match=COMMAND):
        check_frozen(live)
    cost_py.write_text(original_cost)
    check_frozen(live)

    fuel = live / "runner/fuel.json"
    fuel.write_bytes(fuel.read_bytes().replace(b'"byte":1', b'"byte":2'))
    with pytest.raises(AssertionError, match=COMMAND):
        check_frozen(live)


def test_freeze_upgrades_and_refuses_rollbacks_overwrites_stale_files_and_tampering(tmp_path: Path):
    """Isolated v1 -> v2 lifecycle: archives stay immutable, rollbacks and re-freezes of v2+ fail, and tampered
    metadata or unrecorded files in rules/ or spec/ fail check_frozen."""
    box = _v1_fixture(RULES.parent, tmp_path / "v1")
    check_frozen(box)
    v1_bytes = (box / "rules" / "1.toml").read_bytes()
    v1_tasks = load("testnet", box / "rules" / "1.toml")["tasks_per_round"]

    # Corrupting rules/1.toml before upgrading is refused by freeze().
    v2_text = re.sub(r"(?m)^version\s*=\s*1\b", "version = 2", v1_bytes.decode(), count=1)
    v2_text = re.sub(r"(?m)^from_round\s*=\s*10\b", "from_round = 20", v2_text, count=1)
    v2_text = v2_text.replace(f"value = {v1_tasks}", f"value = {v1_tasks + 1}", 1)
    (box / "rules" / "1.toml").write_bytes(v1_bytes + b"# corrupt\n")
    (box / "rules.toml").write_text(v2_text)
    with pytest.raises(ValueError, match="rules/1.toml"):
        freeze(box)
    (box / "rules" / "1.toml").write_bytes(v1_bytes)

    # Skipping from 1 to 3 or moving from_round backwards (10 -> 5) is refused.
    (box / "rules.toml").write_text(re.sub(r"(?m)^version\s*=\s*2\b", "version = 3", v2_text, count=1))
    with pytest.raises(ValueError, match="skips|missing"):
        freeze(box)
    (box / "rules.toml").write_text(re.sub(r"(?m)^from_round\s*=\s*20\b", "from_round = 5", v2_text, count=1))
    with pytest.raises(ValueError, match="from_round"):
        freeze(box)

    # Valid upgrade 1 -> 2 keeps rules/1.toml intact and creates rules/2.toml.
    (box / "rules.toml").write_text(v2_text)
    with pytest.raises(AssertionError, match=COMMAND):
        check_frozen(box)
    freeze(box)
    check_frozen(box)
    assert (box / "rules" / "1.toml").read_bytes() == v1_bytes
    assert (box / "rules" / "2.toml").read_text() == v2_text
    assert load("testnet", box / "rules" / "1.toml")["tasks_per_round"] == v1_tasks
    assert load("testnet", box / "rules" / "2.toml")["tasks_per_round"] == v1_tasks + 1

    # Re-freezing an edited version 2 without raising version to 3 is refused.
    (box / "rules.toml").write_text(v2_text.replace(f"value = {v1_tasks + 1}", f"value = {v1_tasks + 2}", 1))
    with pytest.raises(ValueError, match="already frozen"):
        freeze(box)
    (box / "rules.toml").write_text(v2_text)

    # Rolling [meta] version backwards from 2 to 1 is refused.
    (box / "rules.toml").write_text(re.sub(r"(?m)^version\s*=\s*2\b", "version = 1", v2_text, count=1))
    with pytest.raises(ValueError, match="lower"):
        freeze(box)
    (box / "rules.toml").write_text(v2_text)
    check_frozen(box)

    # Unrecorded rules/*.toml or unexpected files in spec/ fail check_frozen.
    stale = box / "rules" / "3.toml"
    stale.write_text(v2_text)
    with pytest.raises(AssertionError, match="rules"):
        check_frozen(box)
    stale.unlink()
    stray = box / "spec" / "table.json"
    stray.write_text("{}")
    with pytest.raises(AssertionError, match="spec"):
        check_frozen(box)
    stray.unlink()

    # Corrupting rules/1.toml or tampering with archived metadata in frozen.json fails check_frozen.
    (box / "rules" / "1.toml").write_bytes(v1_bytes + b"# tampered\n")
    with pytest.raises(AssertionError, match="1.toml"):
        check_frozen(box)
    (box / "rules" / "1.toml").write_bytes(v1_bytes)

    good_frozen = (box / "rules" / "frozen.json").read_bytes()
    base_doc = json.loads(good_frozen)
    for bad_change in (
        lambda d: d["versions"]["1"].__setitem__("from_round", 99),
        lambda d: d["versions"]["2"].__setitem__("scoring", 9),
        lambda d: d["versions"]["2"].__setitem__("spec", "00" * 32),
        lambda d: d["versions"]["1"].__setitem__("spec", "zz" * 32),
    ):
        tampered = json.loads(good_frozen)
        bad_change(tampered)
        (box / "rules" / "frozen.json").write_bytes(encode(tampered))
        with pytest.raises(AssertionError):
            check_frozen(box)
    assert base_doc["version"] == 2
    (box / "rules" / "frozen.json").write_bytes(good_frozen)
    check_frozen(box)
