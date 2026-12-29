"""Stake held briefly, concentrated stake, and the cost of a proposed season change."""

import asyncio
import hashlib
import json
import random
import tomllib
from datetime import UTC, datetime
from itertools import product
from pathlib import Path

import pytest

from nomon.preferences import Log, mining, season_file
from nomon.season import main, markdown, report
from spec.formats import DOMAINS, dump
from spec.params import PPM, domains, load
from spec.steering import mechanism_vectors, snapshot_blocks, steer, support
from tests.test_chain import at
from tests.test_links import today
from tests.test_preferences import (
    ALICE,
    BOB,
    CAROL,
    FIRST,
    NETWORK,
    OURS,
    OWNER,
    SEASON,
    P,
    alpha,
    enter,
    message,
    stored,
)
from tests.test_stakes import ONE, Stakes

HERE = Path(__file__).resolve().parents[1] / "research/steering"
MAIN = load("mainnet")


def voting(*keys):
    log = Log(NETWORK, P)
    for key in keys:
        enter(log, FIRST, message(key, FIRST, native=PPM))
    return log


@pytest.mark.parametrize("spike", [1, 2**64 - 1, 10**300])
def test_flash_stake_at_any_one_or_two_snapshots_moves_nothing(spike):
    for p in (P, MAIN):
        end = FIRST + p["season_rounds"] * p["round_blocks"] - 1
        apart = p["season_rounds"] // 3 * p["round_blocks"]
        assert snapshot_blocks(1, FIRST, p) == [end - 2 * apart, end - apart, end]
    log = voting(ALICE)
    zero = dict.fromkeys(DOMAINS, 0)
    for mask in product((False, True), repeat=3):
        if all(mask):
            continue
        for absent in ({}, {ALICE: 0}):
            held = [{CAROL: 1} | ({ALICE: spike} if present else absent) for present in mask]
            file = json.loads(dump("stakes", season_file(log, 1, stored(1, *held), {}, {})))
            assert alpha(file)[ALICE.ss58_address] == file["support"]["native"] == "0"
            assert file["total"] == "1"
            assert file["claims"] == zero
            assert mechanism_vectors(domains(), file["claims"], P) == (domains(), domains())


def test_every_transfer_of_a_small_balance_and_random_large_transfers():
    log = voting(ALICE, BOB)
    rng = random.Random(55)
    for whole, paths in (
        (10, product(range(11), repeat=3)),
        (2**64 - 1, ([rng.getrandbits(64) for _ in range(3)] for _ in range(500))),
    ):
        still = season_file(log, 1, stored(1, {ALICE: whole, CAROL: 9 * whole}), {}, {})
        for path in paths:
            held = [{ALICE: n, BOB: whole - n, CAROL: 9 * whole} for n in path]
            file = season_file(log, 1, stored(1, *held), {}, {})
            effective = whole - (max(path) - min(path))
            assert int(file["support"]["native"]) == effective <= int(still["support"]["native"])
            assert int(file["total"]) == effective + 9 * whole
            assert file["claims"]["native"] <= still["claims"]["native"]
            if effective == 0:
                assert file["claims"]["native"] == 0


def test_repeated_borrowing_cannot_sustain_a_claim_or_hide_self_mining():
    log = voting(ALICE, OWNER, OURS)
    enter(log, FIRST + 5 * SEASON - 1, message(ALICE, FIRST + 5 * SEASON - 1))
    miners = mining(
        [{"hotkey": "h", "domains": "nw"}, {"hotkey": "sealed", "domains": None}],
        {"h": ALICE.ss58_address, "sealed": BOB.ss58_address},
    )
    claims = {}
    for season, steps in enumerate((1, 2, 1, 0, 0, 0), start=1):
        held = [
            {OWNER: 10**20, OURS: 10**20, CAROL: 10, ALICE: 10 if season <= 2 or i == season % 3 else 0}
            for i in range(3)
        ]
        file = season_file(log, season, stored(season, *held), miners, claims)
        assert set(file["excluded"]) == {OWNER.ss58_address, OURS.ss58_address}
        assert file["total"] == ("20" if season <= 2 else "10")
        row = next(r for r in file["rows"] if r["coldkey"] == ALICE.ss58_address)
        assert row["mines"] == (["native"] if season < 5 else [])
        assert row["alpha"] == ("10" if season <= 2 else "0")
        assert file["claims"] == season_file(log, season, stored(season, *held), {}, claims)["claims"]
        claims = file["claims"]
        assert claims["native"] == steps * P["season_step_ppm"]


def test_conviction_counts_total_once_even_when_none_is_available():
    from nomon.chain import Chain
    from tests.test_chain import NETWORK as chain_network

    class Locked(Stakes):
        def runtime(self, method, params, block):
            rows = super().runtime(method, params, block)
            rows[ONE][7].update(locked=rows[ONE][7]["total"], available=0)
            return rows

    chain = Chain(chain_network, connect=lambda _: Locked())
    assert chain.stakes(at(989))[ONE] == 150
    assert chain.stakes(at(990))[ONE] == 110


def baseline():
    return json.loads((HERE / "season0-input.json").read_text())


def recorded():
    return json.loads((HERE / "season0.json").read_text())


def test_baseline_is_the_two_final_reads_before_round_zero(tmp_path):
    out = tmp_path / "report"
    main([str(HERE / "season0.json"), str(HERE / "season0-input.json"), str(out)])
    for ext in (".json", ".md"):
        assert out.with_suffix(ext).read_bytes() == (HERE / ("season0-report" + ext)).read_bytes()
    report = json.loads(out.with_suffix(".json").read_bytes())
    assert report["estimate"] == report["base"] == domains()
    assert report["new"]["stakes"] == recorded()["stakes"]
    assert report["old"]["inputs"] == report["new"]["inputs"]
    assert report["replay"] == {}
    assert "before the first round (index 0)" in out.with_suffix(".md").read_text()
    assert report["netuid"] == recorded()["netuid"]


def live():
    network = tomllib.loads((HERE.parents[1] / "networks.toml").read_text())["testnet"]
    first = network["first_cutoff"]
    log = Log(network, P)
    enter(log, first, message(ALICE, first, network, native=PPM))
    snapshots = stored(1, {ALICE: 3, CAROL: 17})
    for snap, number in zip(snapshots, snapshot_blocks(1, first, P), strict=True):
        snap["block"][0] = number
    stakes = season_file(log, 1, snapshots, {ALICE.ss58_address: {"native"}}, {})
    data = baseline()
    data["old"] = report(recorded(), data)["new"]
    data["preferences"] = log.entries
    for n in range(P["season_rounds"]):
        rows = {
            d: {"tasks": P["tasks_per_round"], "status": "active", "headroom_ppm": data["study"][d]["headroom_ppm"]}
            for d in DOMAINS
        }
        data["rounds"].append({"round": n, "domains": rows})
    return stakes, data


def proposal(shift):
    base = domains()
    base["native"] += shift
    base["android"] -= shift
    return {"nmip": "NMIP-12", "version": 2, "base": base}


def evidence(data):
    key = ALICE.ss58_address
    for row in data["rounds"]:
        row["owner"] = OWNER.ss58_address
        row["registered"] = [key, row["owner"]]
        row["lines"] = {d: [] for d in DOMAINS}
        row["lines"]["native"] = [{"hotkey": key, "gains": [[row["round"], P["full_gain_ppm"], P["decay_ppb"]]]}]


def test_exactly_five_points_needs_a_versioned_proposal_but_no_large_shift_replay():
    stakes, data = live()
    data["proposal"] = proposal(50_000)
    result = report(stakes, data)
    assert result["replay"] == {}
    assert result["base"] == domains() != result["proposal"]["base"]
    assert result["new"]["stakes"]["claims"]["native"] == P["season_step_ppm"]
    assert result["new"]["stakes"]["support"]["native"] == "3"
    assert result["new"]["stakes"]["rows"] == stakes["rows"]
    for bad in ({"version": 1}, {"nmip": ""}, {"base": dict.fromkeys(DOMAINS, 0)}):
        with pytest.raises(ValueError):
            report(stakes, data | {"proposal": proposal(1) | bad})


@pytest.mark.parametrize("changes", [{"estimate"}, {"proposal"}, {"estimate", "proposal"}])
def test_over_five_points_replays_every_round_or_refuses(changes):
    stakes, data = live()
    if "estimate" in changes:
        for row in data["rounds"]:
            row["domains"]["native"]["headroom_ppm"] *= 3
    if "proposal" in changes:
        data["proposal"] = proposal(50_001)
    with pytest.raises(ValueError, match="replay"):
        report(stakes, data)
    evidence(data)
    result = report(stakes, data)
    assert result == report(stakes, data)
    assert set(result["replay"]) == changes
    for name, replay in result["replay"].items():
        assert [r["round"] for r in replay] == list(range(P["season_rounds"]))
        expected = result["estimate"] if name == "estimate" else data["proposal"]["base"]
        for row in replay:
            for side, base in (("old", domains()), ("new", expected)):
                for plan, vector in zip(row[side], mechanism_vectors(base, {}, P), strict=True):
                    assert plan["domains"] == vector
                    assert plan["payouts"] == {ALICE.ss58_address: vector["native"]}
                    assert plan["burned"] == PPM - vector["native"]
    assert ALICE.ss58_address in markdown(result)
    del data["rounds"][-1]["lines"]["weights"]
    with pytest.raises(ValueError):
        report(stakes, data)


def test_dry_burns_and_insufficient_preserves_the_last_measurement():
    stakes, data = live()
    data["proposal"] = proposal(60_000)
    evidence(data)
    for row in data["rounds"]:
        row["domains"]["android"]["status"] = "dry"
        row["domains"]["weights"] = {"status": "insufficient", "tasks": 0, "headroom_ppm": None}
        row["lines"]["weights"] = row["lines"]["native"]
    result = report(stakes, data)
    assert result["base"] == result["estimate"] == domains()
    assert result["new"]["inputs"]["weights"]["supply"] == 0
    assert result["new"]["inputs"]["android"]["dry"] == len(data["rounds"])
    assert result["replay"]["proposal"][0]["old"][0]["burned"] == domains()["android"]
    assert result["replay"]["proposal"][0]["new"][0]["burned"] == data["proposal"]["base"]["android"]
    data["rounds"][0]["lines"]["android"] = data["rounds"][0]["lines"]["native"]
    with pytest.raises(ValueError, match="dry"):
        report(stakes, data)


def test_a_missing_round_log_or_wrong_claim_cannot_make_a_report():
    stakes, data = live()
    for bad in ({"rounds": []}, {"rounds": data["rounds"][1:]}, {"preferences": []}):
        with pytest.raises(ValueError):
            report(stakes, data | bad)
    with pytest.raises(ValueError):
        report(stakes | {"claims": dict.fromkeys(DOMAINS, 0)}, data)
    source = recorded()
    source["reads"][1]["stakes_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        report(source, baseline())
    with pytest.raises(ValueError, match="replay"):
        report(recorded(), baseline() | {"proposal": proposal(50_001)})


def test_a_small_change_is_only_an_estimate_and_uses_only_supplied_tasks():
    stakes, data = live()
    data["rounds"][0]["domains"]["native"]["headroom_ppm"] += 10_000
    data["rounds"][1]["domains"]["native"] = {"status": "insufficient", "tasks": 0, "headroom_ppm": None}
    result = report(stakes, data)
    assert result["new"]["inputs"]["native"]["headroom_ppm"] == 114_000
    assert result["new"]["inputs"]["native"]["supply"] == 2 * P["tasks_per_round"]
    assert result["estimate"] == {"native": 360_271, "android": 393_679, "weights": 246_050}
    assert result["base"] == domains()
    assert result["replay"] == {}
    data["rounds"][1]["domains"]["native"]["tasks"] = 1
    with pytest.raises(ValueError, match="insufficient"):
        report(stakes, data)


def test_replay_uses_prior_claims_and_only_registered_gains(tmp_path):
    from spec.formats import encode
    from spec.params import RULES

    current, data = live()
    data["old"] = report(current, data)["new"]
    previous = current["claims"]
    network = tomllib.loads(RULES.with_name("networks.toml").read_text())["testnet"]
    log = Log(network, P, data["preferences"])
    snaps = stored(2, {ALICE: 3, CAROL: 17})
    for snap, n in zip(snaps, snapshot_blocks(2, network["first_cutoff"], P), strict=True):
        snap["block"][0] = n
    second = season_file(log, 2, snaps, {}, previous)
    data["proposal"] = proposal(50_001)
    evidence(data)
    for row in data["rounds"]:
        row["round"] += P["season_rounds"]
        row["lines"]["native"][0]["gains"][0][0] = row["round"]
        row["lines"]["android"] = [
            {"hotkey": BOB.ss58_address, "gains": [[row["round"] - 1, P["full_gain_ppm"], P["decay_ppb"]]]}
        ]
    before = RULES.read_bytes()
    src, inputs, out = (tmp_path / name for name in ("stakes.json", "inputs.json", "season2"))
    src.write_bytes(dump("stakes", second))
    inputs.write_bytes(encode(data))
    main([str(src), str(inputs), str(out)])
    result = report(second, data)
    assert RULES.read_bytes() == before
    assert out.with_suffix(".json").read_bytes() == encode(result)
    assert out.with_suffix(".md").read_text() == markdown(result)
    assert result["new"]["stakes"]["claims"]["native"] == 2 * P["season_step_ppm"]
    assert result["old"]["stakes"]["rows"] == current["rows"]
    plans = result["replay"]["proposal"][0]["old"]
    assert plans[0] != plans[1]
    assert plans[1]["domains"] == mechanism_vectors(domains(), previous, P)[1]
    assert plans[1]["payouts"] == {ALICE.ss58_address: plans[1]["domains"]["native"]}
    assert plans[1]["burned"] == PPM - plans[1]["domains"]["native"]


def test_replay_uses_record_order_standing_and_the_decay_of_each_gain():
    stakes, data = live()
    data["proposal"] = proposal(50_001)
    evidence(data)
    row = data["rounds"][1]
    key = ALICE.ss58_address
    row["lines"]["native"] = [{"hotkey": key, "gains": [[0, 40_000, 500_000_000]]}]
    replay = report(stakes, data)["replay"]["proposal"][1]
    assert replay["old"][0]["payouts"] == {key: 77_000}
    row["lines"]["native"].append({"hotkey": BOB.ss58_address, "gains": []})
    replay = report(stakes, data)["replay"]["proposal"][1]
    assert replay["old"][0]["payouts"] == {key: 70_000}
    row["lines"]["native"][0]["gains"][0][0] = 2
    with pytest.raises(ValueError, match="impossible"):
        report(stakes, data)


def test_a_gain_of_the_owner_goes_to_burn():
    stakes, data = live()
    data["proposal"] = proposal(50_001)
    evidence(data)
    row = data["rounds"][0]
    row["lines"]["native"][0]["hotkey"] = row["owner"]
    for plan in report(stakes, data)["replay"]["proposal"][0]["old"]:
        assert plan["payouts"] == {}
        assert plan["burned"] == PPM


def test_currency_units_cancel_before_support_and_claims_are_rounded():
    rng = random.Random(7)
    for _ in range(1000):
        stakes = {"a": rng.randrange(1, 2**64), "b": rng.randrange(1, 2**64), "silent": rng.randrange(2**64)}
        native = rng.randrange(PPM + 1)
        prefs = {"a": {"native": native, "android": PPM - native}, "b": {"weights": rng.randrange(PPM)}}
        backing = support(stakes, prefs, DOMAINS)
        factor = rng.randrange(1, 10**40)
        other = support({k: n * factor for k, n in stakes.items()}, prefs, DOMAINS)
        assert backing == other
        previous = dict.fromkeys(DOMAINS, rng.randrange(P["steer_pool_ppm"] // len(DOMAINS)))
        assert steer(backing, previous, MAIN) == steer(other, previous, P)


def test_live_measurement_expires_after_one_mainnet_season():
    data = json.loads((HERE / "stake.json").read_text())
    assert data["network"] == "finney"
    metagraph = json.loads((HERE / "hotkeys.json").read_text())
    assert data["block"] == metagraph["block"] == 9_786_307
    assert data["subnets"].keys() == metagraph["subnets"].keys()
    assert len(data["subnets"]) == 139
    assert MAIN["season_rounds"] == 30
    measured = datetime.fromtimestamp(data["timestamp"], UTC).date()
    assert 0 <= (today() - measured).days <= MAIN["season_rounds"], "refresh stake_distribution.py"


def test_each_largest_non_owner_across_all_live_subnets():
    raw = (HERE / "stake.json").read_bytes()
    data = json.loads(raw)
    assert len(data["subnets"]) == 139
    step, cap = MAIN["season_step_ppm"], MAIN["domain_cap_ppm"]
    assert (step, cap, MAIN["half_support_ppm"]) == (50_000, 200_000, 100_000)
    shifts = []
    for n, row in data["subnets"].items():
        assert 0 <= row["rounding"] <= row["tolerance"]
        largest = row["largest"]
        total = row["total"] - row["unassigned"] - row["rounding"] - row["owner"]
        assert 0 <= largest <= total
        assert (row["holders"] == 0) == (largest == total == 0)
        stakes = {"voter": largest, "silent": total - largest}
        # Independent closed form, including complete control of all eligible stake.
        target = cap * 10 * largest // (total + 10 * largest) if total else 0
        assert target <= 181_818
        for d in DOMAINS:
            backing = support(stakes, {"voter": {d: PPM}}, DOMAINS)
            previous = dict.fromkeys(DOMAINS, 0)
            for season in range(1, 6):
                claims = steer(backing, previous, MAIN)
                assert claims[d] == min(target, season * step), (n, d)
                assert sum(claims.values()) == claims[d]
                assert 0 <= claims[d] - previous[d] <= step
                previous = claims
        shifts.append((min(target, step), target))
    columns = [sorted(values) for values in zip(*shifts, strict=True)]
    distribution = [[values[i] for i in (0, 13, 69, 125, 138)] for values in columns]
    assert distribution == [[50_000] * 5, [62_084, 98_676, 133_540, 166_926, 177_845]]
    assert hashlib.sha256(raw).hexdigest() == "4763f4a3355c728be23328db509f52f9c4a20db10d02abd5d81b547d4b68ae25"


def test_a_partial_refresh_cannot_turn_the_owner_or_a_delegate_into_the_largest_holder(tmp_path):
    from research.steering.stake_distribution import summary

    class ChainRead:
        async def runtime(self, method, params):
            assert method == ("StakeInfoRuntimeApi", "get_stake_availability_for_coldkeys")
            keys, subnets = params
            assert subnets == [7]
            return {k: {7: {"total": v}} for k, v in {"owner": 100, "a": 4, "b": 7}.items() if k in keys}

    keys = ["owner", "a", "b"]
    row = asyncio.run(summary(ChainRead(), 7, keys, 4, "owner", 112, tmp_path))
    assert row == {"holders": 2, "largest": 7, "owner": 100, "rounding": 1, "tolerance": 4, "total": 112}
    for incomplete in (keys[:-1], [*keys, "missing"]):
        with pytest.raises(ValueError, match="missing"):
            asyncio.run(summary(ChainRead(), 7, incomplete, 4, "owner", 112, tmp_path))
    with pytest.raises(ValueError, match="missing"):
        asyncio.run(summary(ChainRead(), 7, keys, 4, "owner", 117, tmp_path))


def test_interrupted_partition_is_fetched_again(tmp_path):
    from types import SimpleNamespace

    from research.steering import stake_distribution as read

    async def codec_at(block_hash):
        return SimpleNamespace(storage_key=lambda *_: b"prefix", storage_entry=lambda *_: None)

    class Archive:
        _runtimes = SimpleNamespace(codec_at=codec_at)

        async def rpc_request(self, method, params):
            assert method == "state_getKeysPaged"
            assert params[0] == "0x" + b"prefix".hex() + "03"
            return []

    for n in range(256):
        (tmp_path / f"part{n:03d}.json").write_text("[" if n == 3 else "[]")
    asyncio.run(read.positions(Archive(), "hash", {7}, tmp_path))
    assert json.loads((tmp_path / "part003.json").read_bytes()) == []


def test_a_fraction_of_a_rao_is_rounded_only_for_display():
    log = Log(NETWORK, P)
    enter(log, FIRST, message(ALICE, FIRST, native=PPM // 3))
    small, big = [season_file(log, 1, stored(1, {ALICE: n, BOB: 99 * n}), {}, {}) for n in (1, 10**25)]
    assert small["support"]["native"] == "0"
    assert int(big["support"]["native"]) == 10**25 * (PPM // 3) // PPM
    assert small["claims"]["native"] > 0
    assert small["claims"] == big["claims"]


def test_a_nonzero_preference_leaves_mechanism_zero_unchanged():
    base = domains()
    claims = steer(support({"voter": 1}, {"voter": {"native": PPM}}, DOMAINS), {}, MAIN)
    assert claims["native"] > 0
    zero, one = mechanism_vectors(base, claims, MAIN)
    assert zero == domains()
    assert one["native"] > zero["native"]


def test_switching_two_preferences_to_one_can_move_more_than_the_claim_step():
    """A claim is rate-limited. Its domain also receives part of the pool that the other two release."""
    data = json.loads((HERE / "stake.json").read_bytes())
    step, pool = MAIN["season_step_ppm"], MAIN["steer_pool_ppm"]
    shifts = []
    for row in data["subnets"].values():
        total = row["total"] - row["unassigned"] - row["rounding"] - row["owner"]
        stakes = {"voter": row["largest"], "silent": total - row["largest"]}
        split = support(stakes, {"voter": {"native": PPM // 2, "weights": PPM // 2}}, DOMAINS)
        before = steer(split, steer(split, {}, MAIN), MAIN)
        pivot = support(stakes, {"voter": {"android": PPM}}, DOMAINS)
        after = steer(pivot, before, MAIN)
        assert all(abs(after[d] - before[d]) <= step for d in DOMAINS)
        old, new = [mechanism_vectors(domains(), claims, MAIN)[1] for claims in (before, after)]
        # Mechanism 0 is unchanged. Compare the paid ppm inside mechanism 1 at its share of the budget.
        shifts.append(new["android"] * pool // PPM - old["android"] * pool // PPM)
    assert (min(shifts), max(shifts)) == (59_397, 70_001)
    assert sum(s > step for s in shifts) == 139


def test_an_unassigned_pool_must_be_empty_on_a_second_read(tmp_path):
    from research.steering.stake_distribution import unassigned

    class Pools:
        subnet = 8

        def ss58_decode(self, address):
            return address

        async def query_map(self, item, params=None):
            if item[1] == "TotalHotkeyAlpha":
                return [(("empty", 7), 100), (("held", 7), 400)]
            assert item[1] == "AlphaV2" and params == ["empty"]
            return [(("key", self.subnet), 1)]

    chain = Pools()
    args = chain, chain, {7: {"held"}}, {7: 500}, {7: 4}, tmp_path
    assert asyncio.run(unassigned(*args)) == {7: 100}
    chain.subnet = 7
    with pytest.raises(ValueError, match="missing position"):
        asyncio.run(unassigned(*args))
