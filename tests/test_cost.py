"""Cost of one task, what a wrong hash or failed run means, and separation of domains."""

import random
from typing import Any

import pytest

from spec.cost import charged_cost, cost, result_row, unpacker_share
from spec.formats import dump
from spec.params import PPM, load
from spec.params import domains as base_domains
from spec.records import Evidence, needed, new, step
from spec.rewards import credit, faded, shares
from spec.weights import weights

P = load("mainnet")
RULES = "aa" * 32
GOOD_HASH = "ab" * 32
PATCH_HASH = "cd" * 32


def key(letter: str) -> str:
    return "5" + letter * 47


def report(code: str = "ok", size: int | None = 1_000, sha256: str = GOOD_HASH, fuel: str | None = "500") -> dict:
    output = None if code != "ok" or size is None else {"sha256": sha256, "size": size}
    return {
        "code": code,
        "compile_ms": 1,
        "compressed": None,
        "fuel": None if code != "ok" else fuel,
        "machine": "arm64",
        "memory": 1_024,
        "output": output,
        "run_ms": 1,
        "v": 1,
        "wasmtime": "48.0.12",
    }


def job(role: str = "challenger", entry: str | None = None, domain: str = "native", round_: int = 0, index: int = 0):
    return {
        "domain": domain,
        "entry": entry or f"{key('A')}:100",
        "index": index,
        "rival": f"start:{domain}" if role == "challenger" else None,
        "role": role,
        "round": round_,
    }


# --- Hand-worked task costs ---


def test_unpacker_share_rounds_up_and_matches_hand_calculation():
    share = P["unpacker_share_ppm"]
    # At 10,000 ppm (1%), 485,700 compressed bytes give 4,857 bytes per task; 100,000 patch bytes then cost 104,857,
    # the worked line of docs/formats.md, section 5.
    exact = 485_700 * share // PPM
    assert unpacker_share(485_700, P) == exact
    assert cost(100_000, 485_700, P) == 100_000 + exact

    # One byte above an exact multiple rounds up by one byte.
    step_bytes = PPM // share
    assert unpacker_share(0, P) == 0
    assert unpacker_share(1, P) == 1
    assert unpacker_share(step_bytes, P) == 1
    assert unpacker_share(step_bytes + 1, P) == 2
    assert unpacker_share(485_701, P) == exact + 1

    # Explicit framing bytes add to patch bytes and the unpacker's share.
    assert cost(100_000, 485_701, P, framing_bytes=340) == 100_000 + 340 + exact + 1
    assert charged_cost(0, 3, framing_bytes=0) == 3


@pytest.mark.parametrize(
    ("patch_bytes", "unpacker_bytes", "framing_bytes"),
    [(-1, 100, 0), (100, -1, 0), (100, 100, -1), (0, 0, 0), (100.5, 100, 0), (True, 100, 0), (100, True, 0)],
)
def test_negative_or_zero_total_cost_is_refused(patch_bytes, unpacker_bytes, framing_bytes):
    with pytest.raises(ValueError, match="negative|positive|integer"):
        cost(patch_bytes, unpacker_bytes, P, framing_bytes=framing_bytes)


def test_result_row_rejects_invalid_hashes_unknown_codes_and_non_positive_rival_cost():
    bad_none_hash: Any = None
    for bad_hash in ("AB" * 32, GOOD_HASH[:-1], bad_none_hash):
        with pytest.raises(ValueError, match="expected_sha256"):
            result_row(job(), bad_hash, 500, report(code="X_FUEL", size=None, fuel=None), None, P, rival_cost=20_000)
    with pytest.raises(ValueError, match="code"):
        result_row(job(), GOOD_HASH, 500, report(code="NOPE", size=None, fuel=None), None, P, rival_cost=20_000)
    with pytest.raises(ValueError, match="code"):
        result_row(job(), GOOD_HASH, 500, report(size=1_000), report(code="C_SECOND", size=None, fuel=None), P, 20_000)
    for bad_rival in (0, -10, True):
        with pytest.raises(ValueError, match="rival_cost"):
            result_row(
                job(),
                GOOD_HASH,
                500,
                report(code="X_FUEL", size=None, fuel=None),
                None,
                P,
                rival_cost=bad_rival,
            )
    # Infrastructure codes from the runner (such as I_TIMEOUT) remain valid non-ok result rows.
    timed_out = result_row(
        job(), GOOD_HASH, 500, report(code="I_TIMEOUT", size=None, fuel=None), None, P, rival_cost=20_000
    )
    assert timed_out["code"] == "I_TIMEOUT" and timed_out["cost"] is None


def test_result_row_charges_framing_preserves_fuel_order_and_clears_saving_outside_challenger():
    ok_challenger = result_row(
        job("challenger"),
        GOOD_HASH,
        charged_bytes=4_857,
        pack=report(size=100_000, sha256=PATCH_HASH, fuel="900"),
        unpack=report(size=200_000, sha256=GOOD_HASH, fuel="400"),
        p=P,
        rival_cost=120_000,
        framing_bytes=340,
    )
    assert dump("results", [ok_challenger])
    assert (ok_challenger["code"], ok_challenger["cost"]) == ("ok", 105_197)
    assert (ok_challenger["fuel_pack"], ok_challenger["fuel_unpack"]) == ("900", "400")
    assert ok_challenger["saving_ppm"] == (120_000 - 105_197) * PPM // 120_000

    for role in ("holder", "previous", "start"):
        ok_other = result_row(
            job(role, entry="start:native" if role == "start" else None),
            GOOD_HASH,
            charged_bytes=4_857,
            pack=report(size=100_000, sha256=PATCH_HASH, fuel="900"),
            unpack=report(size=200_000, sha256=GOOD_HASH, fuel="400"),
            p=P,
            rival_cost=120_000,
            framing_bytes=340,
        )
        assert (ok_other["code"], ok_other["cost"], ok_other["saving_ppm"]) == ("ok", 105_197, None)
        assert dump("results", [ok_other])

    # Even against a multi-terabyte rival cost, a failed challenger gets -cap_ppm rather than a synthetic finite cost.
    huge_rival_fail = result_row(
        job("challenger"),
        GOOD_HASH,
        charged_bytes=4_857,
        pack=report(code="X_FUEL", size=None, fuel=None),
        unpack=None,
        p=P,
        rival_cost=2_000_000_000_000,
    )
    assert (huge_rival_fail["code"], huge_rival_fail["cost"], huge_rival_fail["saving_ppm"]) == (
        "X_FUEL",
        None,
        -P["cap_ppm"],
    )


# --- Wrong SHA-256 and failed jobs ---


def test_wrong_hash_is_x_hash_without_numbers_and_largest_loss_for_challenger():
    wrong = "00" + GOOD_HASH[2:]
    row = result_row(
        job("challenger"),
        GOOD_HASH,
        charged_bytes=500,
        pack=report(size=10_000, sha256=PATCH_HASH, fuel="900"),
        unpack=report(size=50_000, sha256=wrong, fuel="400"),
        p=P,
        rival_cost=20_000,
    )
    assert dump("results", [row])
    assert row["code"] == "X_HASH"
    assert row["saving_ppm"] == -P["cap_ppm"]
    assert all(
        row[k] is None for k in ("cost", "fuel_pack", "fuel_unpack", "output_sha256", "patch_bytes", "patch_sha256")
    )

    # If the rival also failed, the task counts for nobody.
    both_failed = result_row(
        job("challenger"),
        GOOD_HASH,
        charged_bytes=500,
        pack=report(size=10_000, sha256=PATCH_HASH),
        unpack=report(size=50_000, sha256=wrong),
        p=P,
        rival_cost=None,
    )
    assert both_failed["code"] == "X_HASH"
    assert both_failed["saving_ppm"] is None

    # Non-challenger rows carry no saving_ppm on the line itself.
    for role in ("holder", "previous", "start"):
        other = result_row(
            job(role, entry="start:native" if role == "start" else None),
            GOOD_HASH,
            charged_bytes=500,
            pack=report(size=10_000, sha256=PATCH_HASH),
            unpack=report(size=50_000, sha256=wrong),
            p=P,
            rival_cost=20_000,
        )
        assert (other["code"], other["cost"], other["saving_ppm"]) == ("X_HASH", None, None)
        assert dump("results", [other])


def test_pack_and_unpack_failures_keep_their_code_and_clear_all_numbers():
    failed_pack = result_row(
        job("challenger"),
        GOOD_HASH,
        charged_bytes=500,
        pack=report(code="X_FUEL", size=None, fuel=None),
        unpack=None,
        p=P,
        rival_cost=20_000,
    )
    assert (failed_pack["code"], failed_pack["cost"], failed_pack["saving_ppm"]) == ("X_FUEL", None, -P["cap_ppm"])
    assert dump("results", [failed_pack])

    failed_unpack = result_row(
        job("challenger"),
        GOOD_HASH,
        charged_bytes=500,
        pack=report(size=1_000, sha256=PATCH_HASH, fuel="900"),
        unpack=report(code="X_MEMORY", size=None, fuel=None),
        p=P,
        rival_cost=20_000,
    )
    assert (failed_unpack["code"], failed_unpack["cost"], failed_unpack["saving_ppm"]) == (
        "X_MEMORY",
        None,
        -P["cap_ppm"],
    )
    assert failed_unpack["patch_bytes"] is None and failed_unpack["fuel_pack"] is None
    assert dump("results", [failed_unpack])


def test_property_wrong_hash_is_always_the_largest_possible_loss():
    rng = random.Random(11)
    for _ in range(500):
        rival_cost = rng.randint(1, 10_000_000)
        patch_bytes = rng.randint(0, 20_000_000)
        charged = unpacker_share(rng.randint(1, P["max_unpacker_bytes"]), P)
        framing = rng.randint(0, 4_096)
        # Flip one nibble in the expected SHA-256.
        pos = rng.randrange(64)
        flipped = f"{(int(GOOD_HASH[pos], 16) ^ rng.randint(1, 15)):x}"
        wrong = GOOD_HASH[:pos] + flipped + GOOD_HASH[pos + 1 :]

        bad = result_row(
            job("challenger"),
            GOOD_HASH,
            charged_bytes=charged,
            pack=report(size=patch_bytes, sha256=PATCH_HASH),
            unpack=report(size=rival_cost, sha256=wrong),
            p=P,
            rival_cost=rival_cost,
            framing_bytes=framing,
        )
        good = result_row(
            job("challenger"),
            GOOD_HASH,
            charged_bytes=charged,
            pack=report(size=patch_bytes, sha256=PATCH_HASH),
            unpack=report(size=rival_cost, sha256=GOOD_HASH),
            p=P,
            rival_cost=rival_cost,
            framing_bytes=framing,
        )
        assert bad["code"] == "X_HASH"
        assert bad["saving_ppm"] == -P["cap_ppm"] <= good["saving_ppm"]

        ev_bad, ev_good = Evidence.new(P), Evidence.new(P)
        ev_bad.add(bad["saving_ppm"])
        ev_good.add(good["saving_ppm"])
        assert all(ev_bad.wealth[k] <= ev_good.wealth[k] for k in ev_bad.wealth)


# --- End-to-end contest runs with result_row and step ---


def _play_contest(domains: tuple[str, ...], codecs: dict, bundles: list[dict], rounds: int, scale: dict[str, int]):
    """Run `rounds` rounds through `needed`, `result_row`, `dump('results', ...)` and `step`."""
    rules = {RULES: P}
    state, book = new(), []
    start = {d: f"{i + 1:02x}" * 32 for i, d in enumerate(domains)}
    tasks_per_round = P["tasks_per_round"]

    for r in range(rounds):
        visible = []
        for row in bundles:
            if row["cutoff_round"] > r:
                continue
            opens = row["cutoff_round"] + P["sealed_rounds"]
            visible.append(row | ({"reason": None, "state": "committed"} if r < opens else {}))
        tasks = [
            {"domain": d, "new_tree_bytes": 500 * scale.get(d, 1), "old_tree_bytes": 500 * scale.get(d, 1)}
            for d in domains
            for _ in range(tasks_per_round)
        ]
        facts = {
            "bundles": visible,
            "cutoff_hashes": {str(k): f"{k:064x}" for k in range(r + 1)},
            "registered": sorted({row["hotkey"] for row in bundles}),
            "results": [],
            "round": r,
            "rules": RULES,
            "start": start,
            "tasks": tasks,
            "team": [],
            "void": 0,
        }
        known_costs: dict[tuple[str, str, int, int], int | None] = {}
        while jobs := needed(state, facts, rules):
            # Score non-challengers first so rival costs are ready for challengers in the same batch.
            ordered = sorted(jobs, key=lambda item: item["role"] == "challenger")
            for item in ordered:
                d, entry, task_r, idx = item["domain"], item["entry"], item["round"], item["index"]
                patch_b, unpack_b, framing_b, out_hash = codecs[entry](d, task_r, idx)
                mult = scale.get(d, 1)
                charged = unpacker_share(unpack_b * mult, P)
                rival = item["rival"]
                if rival and (d, rival, task_r, idx) not in known_costs:
                    rp, ru, rf, rh = codecs[rival](d, task_r, idx)
                    r_row = result_row(
                        item | {"entry": rival, "rival": None, "role": "holder"},
                        GOOD_HASH,
                        unpacker_share(ru * mult, P),
                        report(size=rp * mult, sha256=PATCH_HASH),
                        report(size=1_000, sha256=rh),
                        P,
                        framing_bytes=rf * mult,
                    )
                    known_costs[d, rival, task_r, idx] = r_row["cost"]
                rival_cost = known_costs[d, rival, task_r, idx] if rival else None
                row = result_row(
                    item,
                    GOOD_HASH,
                    charged,
                    report(size=patch_b * mult, sha256=PATCH_HASH),
                    report(size=1_000, sha256=out_hash),
                    P,
                    rival_cost=rival_cost,
                    framing_bytes=framing_b * mult,
                )
                known_costs[d, entry, task_r, idx] = row["cost"]
                facts["results"].append(row)
        facts["results"].sort(key=lambda item: (item["round"], item["domain"], item["index"], item["entry"]))
        assert dump("results", facts["results"])
        state, added = step(state, facts, rules)
        book += added
    return state, book


def test_end_to_end_wrong_hash_refuses_challenger_and_ends_holder_record():
    """docs/decisions.md, D25: a wrong SHA-256 gives -cap_ppm on that task, refuses a challenger in all domains, and
    ends a holder's record with R_FAILED without paying the already-faded part twice."""
    seal = P["sealed_rounds"]
    a_entry, b_entry, c_entry = f"{key('A')}:100", f"{key('B')}:200", f"{key('C')}:300"
    bundles = [
        {
            "block": 100,
            "cutoff_round": 0,
            "domains": "an",
            "entry": a_entry,
            "hotkey": key("A"),
            "manifest": "11" * 32,
            "reason": None,
            "rules": RULES,
            "state": "admitted",
        },
        {
            "block": 200,
            "cutoff_round": 0,
            "domains": "n",
            "entry": b_entry,
            "hotkey": key("B"),
            "manifest": "22" * 32,
            "reason": None,
            "rules": RULES,
            "state": "admitted",
        },
        {
            "block": 300,
            "cutoff_round": 4,
            "domains": "n",
            "entry": c_entry,
            "hotkey": key("C"),
            "manifest": "33" * 32,
            "reason": None,
            "rules": RULES,
            "state": "admitted",
        },
    ]
    wrong = "ff" + GOOD_HASH[2:]
    codecs = {
        "start:native": lambda d, r, i: (99_000, 100_000, 0, GOOD_HASH),
        "start:android": lambda d, r, i: (99_000, 100_000, 0, GOOD_HASH),
        # A saves 20% everywhere except one wrong SHA-256 in android: refused in both android and native.
        a_entry: lambda d, r, i: (79_000, 100_000, 0, wrong if (d, r, i) == ("android", 2, 5) else GOOD_HASH),
        # B saves 10% in native, takes the record in round 3, then produces one wrong SHA-256 in round 7.
        b_entry: lambda d, r, i: (89_000, 100_000, 0, wrong if (d, r, i) == ("native", 7, 3) else GOOD_HASH),
        # C saves 10% in native as well and opens in round 7, proving the gain over start:native after B fails.
        c_entry: lambda d, r, i: (89_000, 100_000, 0, GOOD_HASH),
    }
    state, book = _play_contest(("android", "native"), codecs, bundles[:2], seal + 1, {})
    for d in ("android", "native"):
        entry_a = next(e for e in state["domains"][d]["entries"] if e["entry"] == a_entry)
        assert (entry_a["state"], entry_a["reason"]) == ("refused", "X_HASH")
    assert [r["entry"] for r in book if r["kind"] == "record"] == [b_entry]

    # Play through round 10 with C entering: B fails in round 7 with R_FAILED, C restarts on test 2 against
    # start:native (60 tasks needed at 10% saving, rounds 8..10) and takes the record with B's paid part deducted.
    state, book = _play_contest(("android", "native"), codecs, bundles, 11, {})
    ends = [r for r in book if r["entry"] == b_entry and r["kind"] == "end"]
    assert len(ends) == 1 and (ends[0]["round"], ends[0]["reason"]) == (7, "R_FAILED")
    b_paid = sum(
        faded(r["credit_ppm"], 7 - r["round"], r["decay_ppb"])
        for r in book
        if r["entry"] == b_entry and r["credit_ppm"]
    )
    c_rec = next(r for r in book if r["entry"] == c_entry and r["kind"] == "record")
    assert c_rec["round"] == 10
    assert c_rec["credit_ppm"] == credit(c_rec["gain_ppm"]) - b_paid


# --- Domains never share raw bytes ---


def test_property_scaling_one_domains_sizes_never_changes_another_domains_score():
    rng = random.Random(29)
    domains = ("android", "native", "weights")
    for trial in range(24):
        a_entry = f"{key('A')}:{100 + trial}"
        b_entry = f"{key('B')}:{200 + trial}"
        bundles = [
            {
                "block": 100,
                "cutoff_round": 0,
                "domains": "anw",
                "entry": a_entry,
                "hotkey": key("A"),
                "manifest": "11" * 32,
                "reason": None,
                "rules": RULES,
                "state": "admitted",
            },
            {
                "block": 200,
                "cutoff_round": 1,
                "domains": "nw",
                "entry": b_entry,
                "hotkey": key("B"),
                "manifest": "22" * 32,
                "reason": None,
                "rules": RULES,
                "state": "admitted",
            },
        ]
        # Draw random byte sizes per domain, round and task index.
        table: dict[tuple[str, str, int, int], tuple[int, int, int, str]] = {}
        for d in domains:
            base_patch = rng.randint(5_000, 500_000)
            base_unpack = rng.randint(10_000, 400_000)
            for r in range(6):
                for i in range(P["tasks_per_round"]):
                    table[f"start:{d}", d, r, i] = (
                        base_patch + rng.randint(0, 2_000),
                        base_unpack,
                        rng.randint(0, 64),
                        GOOD_HASH,
                    )
                    table[a_entry, d, r, i] = (
                        (base_patch * rng.randint(82, 95)) // 100,
                        (base_unpack * 9) // 10,
                        rng.randint(0, 64),
                        GOOD_HASH,
                    )
                    table[b_entry, d, r, i] = (
                        (base_patch * rng.randint(88, 104)) // 100,
                        base_unpack,
                        rng.randint(0, 64),
                        GOOD_HASH,
                    )

        codecs = {
            name: (lambda d, r, i, name=name, t=table: t[name, d, r, i])
            for name in (*(f"start:{d}" for d in domains), a_entry, b_entry)
        }
        scaled_domain = domains[trial % len(domains)]
        factor = rng.choice([2, 7, 100, 1_000, 10_000])
        base_state, base_book = _play_contest(domains, codecs, bundles, 6, {})
        scaled_state, scaled_book = _play_contest(domains, codecs, bundles, 6, {scaled_domain: factor})

        other_domains = [d for d in domains if d != scaled_domain]
        for other in other_domains:
            assert scaled_state["domains"][other] == base_state["domains"][other]
            assert [r for r in scaled_state["evidence"] if r["domain"] == other] == [
                r for r in base_state["evidence"] if r["domain"] == other
            ]
            assert [r for r in scaled_book if r["domain"] == other] == [r for r in base_book if r["domain"] == other]
            assert shares(scaled_state["domains"][other]["line"], 5, P) == shares(
                base_state["domains"][other]["line"], 5, P
            )
        owner = key("W")
        reg = [owner, key("A"), key("B")]
        base_w = weights(
            {d: shares(base_state["domains"][d]["line"], 5, P)[0] for d in other_domains},
            base_domains(),
            {},
            reg,
            owner,
            P,
        )
        scaled_w = weights(
            {d: shares(scaled_state["domains"][d]["line"], 5, P)[0] for d in other_domains},
            base_domains(),
            {},
            reg,
            owner,
            P,
        )
        assert scaled_w == base_w
