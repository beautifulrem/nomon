"""From domain shares to mechanism weight plans and exact u16 chain rows."""

import random
from math import gcd

import pytest
from bittensor.intents.weights import normalize

from spec.codes import Refused
from spec.formats import dump
from spec.params import PPM, domains, load
from spec.records import enter
from spec.rewards import shares
from spec.weights import U16_MAX, chain_upscale_u16, hotkey_weights, plans, quantize_u16, to_u16, weights

P = load("testnet")
BASE = domains()


def key(letter: str) -> str:
    return "5" + letter * 47


OWNER = key("W")
ALICE, BOB, CAROL, TEAM = key("A"), key("B"), key("C"), key("T")
REGISTERED = [OWNER, ALICE, BOB, CAROL, TEAM]


def refused(code: str, call, *args, **kwargs):
    with pytest.raises(Refused) as e:
        call(*args, **kwargs)
    assert e.value.code == code


# --- Vacant domains: all, several, one, none ---


def test_all_domains_vacant_burns_everything_to_the_owner_and_is_never_empty():
    for empty in ({}, {"native": {}, "android": {}, "weights": {}}):
        zero, one = weights(empty, BASE, {}, REGISTERED, OWNER, P)
        assert zero == {OWNER: PPM}
        assert one == {OWNER: PPM}
        built = plans((zero, one), OWNER, [TEAM], round_=0, block=10_800, version_key=1)
        assert dump("weights", built)
        assert built[0]["rows"] == [[OWNER, PPM, "burned"]]
        assert built[1]["rows"] == [[OWNER, PPM, "burned"]]
        assert to_u16(zero, REGISTERED, OWNER) == {0: U16_MAX}


def test_several_domains_vacant_pays_only_the_active_domain_and_burns_the_rest():
    """Android and weights are vacant; Alice holds half of native software."""
    half = PPM // 2
    domain_shares = {"native": {ALICE: half}, "android": {}, "weights": {}}
    claims = {"native": P["season_step_ppm"]}  # stake steers 50,000 ppm toward native in mechanism 1
    zero, one = weights(domain_shares, BASE, claims, REGISTERED, OWNER, P)

    want_zero = half * BASE["native"] // PPM
    free = P["steer_pool_ppm"] - claims["native"]
    mech1_native = (claims["native"] + free * BASE["native"] // PPM) * PPM // P["steer_pool_ppm"]
    want_one = half * mech1_native // PPM

    assert zero == dict(sorted({ALICE: want_zero, OWNER: PPM - want_zero}.items()))
    assert one == dict(sorted({ALICE: want_one, OWNER: PPM - want_one}.items()))
    assert one[ALICE] > zero[ALICE]
    assert sum(zero.values()) == sum(one.values()) == PPM


def test_one_domain_vacant_sums_before_rounding_and_labels_team_outside_and_burned():
    """Android is vacant. Alice earns in both native and weights so that rounding per domain would lose 1 ppm, while
    rounding once after summing keeps it (docs/formats.md, section 7, step 3)."""
    # native weight is 350,000 (0.35), weights is 250,000 (0.25).
    # Give Alice 3 ppm in native (3 * 0.35 = 1.05) and 3 ppm in weights (3 * 0.25 = 0.75):
    # per-domain floor would be 1 + 0 = 1 ppm, whereas floor((1,050,000 + 750,000) / 1,000,000) = 1.8 -> 1;
    # with 5 ppm in native (1.75) and 3 ppm in weights (0.75): per-domain floor gives 1 + 0 = 1, summed gives floor(2.5) = 2!
    domain_shares = {
        "native": {ALICE: 5, TEAM: 200_000},
        "android": {},
        "weights": {ALICE: 3, BOB: 400_000},
    }
    zero, one = weights(domain_shares, BASE, {}, REGISTERED, OWNER, P)
    per_domain_floor = (5 * BASE["native"] // PPM) + (3 * BASE["weights"] // PPM)
    summed_once = (5 * BASE["native"] + 3 * BASE["weights"]) // PPM
    assert summed_once == per_domain_floor + 1 == 2
    assert zero[ALICE] == summed_once
    assert zero[TEAM] == 200_000 * BASE["native"] // PPM
    assert zero[BOB] == 400_000 * BASE["weights"] // PPM
    assert zero[OWNER] == PPM - zero[ALICE] - zero[TEAM] - zero[BOB]
    assert sum(zero.values()) == sum(one.values()) == PPM

    built = plans((zero, one), OWNER, [TEAM], round_=4, block=40_000, version_key=7)
    assert dump("weights", built)
    kinds = {account: kind for account, _, kind in built[0]["rows"]}
    assert kinds == {ALICE: "outside", BOB: "outside", TEAM: "team", OWNER: "burned"}

    # A 1 ppm hotkey payout is kept, and owner stays labeled "burned" even when owner earns a share and is in team.
    one_ppm, _ = weights({"native": {ALICE: 3, OWNER: 200_000}}, BASE, {}, REGISTERED, OWNER, P)
    assert one_ppm == {ALICE: 1, OWNER: PPM - 1}
    owner_in_team = plans((one_ppm, one_ppm), OWNER, [OWNER, TEAM], round_=5, block=41_000, version_key=7)
    assert {account: kind for account, _, kind in owner_in_team[0]["rows"]} == {ALICE: "outside", OWNER: "burned"}


def test_full_domains_and_unregistered_hotkeys_flow_from_record_book_lines():
    """When all three domains pay 100% to a registered hotkey, burned is omitted; an unregistered hotkey gets nothing
    and its share goes to the owner."""
    full_credit = P["full_gain_ppm"]
    decay = P["decay_ppb"]
    lines: dict[str, list[dict]] = {d: [] for d in BASE}
    for seq, d in enumerate(BASE):
        enter(lines[d], {"bundle": "00" * 32, "domain": d, "entry": f"start:{d}", "hotkey": None, "kind": "start"})
        enter(
            lines[d],
            {
                "bundle": "11" * 32,
                "credit_ppm": full_credit,
                "decay_ppb": decay,
                "domain": d,
                "entry": f"{ALICE}:{100 + seq}",
                "gain_ppm": 96_000,
                "hotkey": ALICE,
                "kind": "record",
                "round": 5,
            },
        )
    domain_shares = {d: shares(lines[d], 5, P)[0] for d in BASE}
    zero, _ = weights(domain_shares, BASE, {}, REGISTERED, OWNER, P)
    assert zero == {ALICE: PPM}  # nothing left to burn, so owner has no zero row

    # If Alice is no longer registered at plan_block, her entire share is burned on the owner's hotkey.
    without_alice = [h for h in REGISTERED if h != ALICE]
    zero_gone, one_gone = weights(domain_shares, BASE, {}, without_alice, OWNER, P)
    assert zero_gone == one_gone == {OWNER: PPM}


# --- UID resolution and validation ---


def test_send_time_uid_resolution_moves_missing_hotkeys_to_owner_and_refuses_missing_owner():
    vector = {ALICE: 600_000, BOB: 300_000, OWNER: 100_000}
    # Bob deregistered before send, and Alice moved to UID 2 while Owner is at UID 1.
    live_hotkeys = [CAROL, OWNER, ALICE]
    row = to_u16(vector, live_hotkeys, OWNER)
    # Alice has 600,000 at UID 2 (max -> 65,535); Owner now has 100,000 + 300,000 = 400,000 at UID 1.
    _, want_vals = normalize([1, 2], [400_000, 600_000])
    assert row == {1: want_vals[0], 2: U16_MAX}

    refused("W_CHECK", hotkey_weights, {}, BASE, [ALICE, BOB], OWNER)
    refused("W_CHECK", to_u16, vector, [ALICE, BOB], OWNER)
    refused("W_CHECK", to_u16, {}, REGISTERED, OWNER)
    refused("W_CHECK", quantize_u16, {0: 0, 1: 0})
    refused("W_CHECK", hotkey_weights, {"native": {ALICE: PPM + 1}}, BASE, REGISTERED, OWNER)


def test_boundary_validation_rejects_non_int_shares_and_unknown_domains():
    bad_float: dict = {"native": {ALICE: 333_333.7}}
    bad_bool: dict = {"native": {ALICE: True}}
    refused("W_CHECK", hotkey_weights, bad_float, BASE, REGISTERED, OWNER)
    refused("W_CHECK", hotkey_weights, bad_bool, BASE, REGISTERED, OWNER)
    refused("W_CHECK", hotkey_weights, {"nativ": {ALICE: 100_000}}, BASE, REGISTERED, OWNER)
    refused("W_CHECK", hotkey_weights, {}, {"nativ": 100_000}, REGISTERED, OWNER)
    refused("W_CHECK", hotkey_weights, {}, {"native": PPM + 1}, REGISTERED, OWNER)
    refused("W_CHECK", weights, {"native": {ALICE: PPM}}, BASE, {"nativ": 50_000}, REGISTERED, OWNER, P)
    refused("W_CHECK", weights, {}, BASE, {"native": PPM}, REGISTERED, OWNER, P)
    bad_claim: dict = {"native": 10.5}
    refused("W_CHECK", weights, {}, BASE, bad_claim, REGISTERED, OWNER, P)
    bad_vec: dict = {OWNER: 500_000.0}
    refused("W_CHECK", to_u16, bad_vec, REGISTERED, OWNER)
    bad_raw: dict = {0: True}
    refused("W_CHECK", quantize_u16, bad_raw)
    bad_u16: list = [True]
    refused("W_CHECK", chain_upscale_u16, bad_u16)


# --- Exact SDK and subtensor u16 rounding ---


def test_quantize_u16_uses_ties_to_even_and_drops_zeros_like_sdk_normalize():
    """SDK 11 `bittensor.intents.weights.normalize` rounds ties to even and drops zeros, where ties-up would differ."""
    # 1,165 * 65,535 / 655,350 = 116.5 (even 116); 3,115 * 65,535 / 655,350 = 311.5 (even 312);
    # 4 * 65,535 / 655,350 = 0.4 -> 0 (dropped).
    raw = {0: 655_350, 1: 1_165, 2: 3_115, 3: 4}
    got = quantize_u16(raw)
    sdk_uids, sdk_vals = normalize(list(raw.keys()), list(raw.values()))
    assert got == dict(zip(sdk_uids, sdk_vals, strict=True)) == {0: U16_MAX, 1: 116, 2: 312}
    # Ties-up `(2 * w * 65,535 + top) // (2 * top)` would have given 117 for UID 1 instead of 116.
    ties_up = (2 * 1_165 * U16_MAX + 655_350) // (2 * 655_350)
    assert ties_up == 117 != got[1]
    # And the chain's vec_u16_max_upscale_to_u16 leaves the max-upscaled row unchanged.
    assert chain_upscale_u16(list(got.values())) == list(got.values())

    # Exact half-step 0.5 rounds to even 0 and is dropped, and up to 7 ppm against 1,000,000 ppm drops to 0.
    assert quantize_u16({0: 131_070, 1: 1}) == {0: U16_MAX}
    assert to_u16({OWNER: 917_490, BOB: 82_503, ALICE: 7}, REGISTERED, OWNER) == {0: U16_MAX, 2: 5_893}
    assert to_u16({OWNER: 999_993, ALICE: 7}, REGISTERED, OWNER) == {0: U16_MAX}
    assert to_u16({OWNER: 999_992, ALICE: 8}, REGISTERED, OWNER) == {0: U16_MAX, 1: 1}


def test_all_half_integer_ties_up_to_one_million_ppm_agree_with_float64():
    """All 5,771,884 exact half-integer (ppm, top) pairs for 1 <= ppm <= top <= 1,000,000 round identically under
    IEEE 754 float64 `round((ppm / top) * 65535)` and integer ties-to-even (docs/decisions.md, D40)."""
    ties = 0
    for top in range(2, PPM + 1, 2):
        g = gcd(2 * U16_MAX, top)
        if ((2 * U16_MAX // g) & 1) == 0:
            continue
        step = top // g
        q_step = (step * U16_MAX) // top
        two_q_step = 2 * q_step + 1
        q = q_step
        for ppm in range(step, top + 1, 2 * step):
            ties += 1
            if round((ppm / top) * U16_MAX) != q + (q & 1):
                pytest.fail(f"float64 tie mismatch at ppm={ppm}, top={top}")
            q += two_q_step
    assert ties == 5_771_884


def test_chain_upscale_u16_matches_subtensor_fixed_point_math():
    """Vectors from `pallets/subtensor/src/tests/math.rs::test_vec_u16_max_upscale_to_u16`, plus the I32F32 Q32.32
    factor truncation above 32,768."""
    cases = [
        ([], []),
        ([0], [0]),
        ([0, 0], [0, 0]),
        ([1], [65_535]),
        ([0, 1], [0, 65_535]),
        ([65_534], [65_535]),
        ([65_535], [65_535]),
        ([65_535, 65_535], [65_535, 65_535]),
        ([0, 1, 65_534], [0, 1, 65_535]),
        ([0, 1, 2, 3, 4, 65_533, 65_535], [0, 1, 2, 3, 4, 65_533, 65_535]),
        # Above threshold 32,768: I32F32 truncates `65,535 / top` before multiplying.
        ([34_342, 17_171], [65_535, 32_767]),
        ([32_770, 3_277], [65_535, 6_553]),
        # At or below threshold 32,768: multiplies by 65,535 before dividing.
        ([32_768, 16_384], [65_535, 32_768]),
        ([32_766, 5_461], [65_535, 10_923]),
    ]
    for given, want in cases:
        assert chain_upscale_u16(given) == want


def test_property_integer_u16_row_matches_sdk_and_chain_on_random_distributions():
    rng = random.Random(41)
    pool = [f"5{i:047d}" for i in range(1, 40)]
    owner = pool[0]
    for _ in range(300):
        n_uids = rng.randint(2, len(pool))
        hotkeys = pool[:n_uids]
        domain_shares = {}
        for d in BASE:
            if rng.random() < 0.25:
                domain_shares[d] = {}
                continue
            rem = PPM
            chosen = rng.sample(hotkeys[1:], rng.randint(1, min(6, n_uids - 1)))
            shares_d = {}
            for h in chosen:
                part = rng.randint(0, rem)
                if part:
                    shares_d[h] = part
                    rem -= part
            domain_shares[d] = shares_d
        claims = {d: rng.randint(0, P["season_step_ppm"]) for d in BASE}
        zero, one = weights(domain_shares, BASE, claims, hotkeys, owner, P)
        for vec in (zero, one):
            assert vec and min(vec.values()) > 0 and sum(vec.values()) == PPM
            planned = to_u16(vec, hotkeys, owner)
            # Passing raw ppm to SDK normalize gives the exact same row as passing our integer u16 row,
            # and subtensor's on-chain upscale leaves it identical.
            uid_ppm = sorted((hotkeys.index(h), ppm) for h, ppm in vec.items())
            sdk_from_ppm = dict(zip(*normalize([u for u, _ in uid_ppm], [w for _, w in uid_ppm]), strict=True))
            sdk_from_u16 = dict(zip(*normalize(list(planned.keys()), list(planned.values())), strict=True))
            on_chain = dict(zip(planned.keys(), chain_upscale_u16(list(planned.values())), strict=True))
            assert planned == sdk_from_ppm == sdk_from_u16 == on_chain
