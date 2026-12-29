"""The contest as a whole: histories that were worked out by hand, one end for each reason, and random contests."""

import random
from collections import defaultdict

import pytest

from spec.formats import FILES, check, decode, digest, encode
from spec.params import PPM
from spec.records import ONE, Evidence, enter, goal, needed, step
from spec.rewards import credit, shares
from tests.world import LETTERS, RULES, Ledger, P, World, beaten_and_holder, key

SEAL, TERM, GROWTH, WAIT = P["sealed_rounds"], P["term_rounds"], P["growth_rounds"], P["wait_rounds"]


# --- Known histories -------------------------------------------------------------------------------------------------
# A codec that saves 10% on every task multiplies its stakes by 1 + 0.09 and 1 + 0.18 at the lowest margin. The mean of
# both reaches 5,120, twice the threshold because the first test has half of the stake, after 56 tasks. Its proven gain
# after 4, 5, 6, 7, 8 and 24 rounds of 24 tasks is 4.5%, 6%, 6.5%, 7%, 7.5% and 9%; worked out with exact fractions.


def test_a_record_and_the_growth_of_its_pay():
    w = World()
    a = w.commit("A", 900_000)
    assert w.play(SEAL) == [(0, "start", "start:native", None)]
    assert w.row(a) is None
    assert w.play() == [(3, "record", a, 45_000)]
    assert w.book[-1]["credit_ppm"] == credit(45_000) == 46_043
    assert w.shares() == ({"A": 480_430}, 519_570)  # the credit and the standing 2% of the holder, of a full 10%
    assert w.row(a) | {"start_wealth": 0, "start_wealth_peak": 0, "wealth": 0, "wealth_peak": 0} == {
        "domain": "native",
        "entry": a,
        "proven_ppm": 45_000,
        "rival": "start:native",
        "rounds": 4,
        "start_ppm": credit(50_000),
        "start_wealth": 0,
        "start_wealth_peak": 0,
        "state": "record",
        "tasks": 96,
        "test": 1,
        "v": 1,
        "wealth": 0,
        "wealth_peak": 0,
    }
    assert w.play(4) == [(3 + i, "gain", a, g) for i, g in enumerate((60_000, 65_000, 70_000, 75_000), 1)]
    w.play(GROWTH - 4)
    assert w.book[-1]["gain_ppm"] == 90_000
    assert sum(r["credit_ppm"] or 0 for r in w.book) == credit(90_000)
    assert w.row(a) is None
    assert w.play(5) == []


def test_the_tasks_of_the_sealed_rounds_count_first_and_in_order():
    """Good results, then bad ones: 10% better in the rounds under seal, 10% worse when it starts."""
    w = World()
    a = w.commit("A", lambda d, r, i: 900_000 if r < SEAL else 1_100_000)
    w.play(SEAL)
    assert w.play() == [(3, "record", a, 30_000)]
    assert [(r["round"], r["index"]) for r in w.asked if r["entry"] == a] == [
        (r, i) for r in range(4) for i in range(24)
    ]


def test_screening_skips_the_rest_of_a_round():
    """10% worse on every task leaves 0.89^6 and 0.78^6 of the stakes after six tasks: 36% on average."""
    w = World()
    a = w.commit("A", 1_100_000)
    w.play(SEAL + 1)
    assert w.row(a)["tasks"] == 4 * P["screen_tasks"]
    assert w.row(a)["rounds"] == 4
    assert {r["index"] for r in w.asked if r["entry"] == a} == set(range(6))


def test_a_term_ends_without_a_proof():
    """The same codec as the holder never proves anything."""
    w = World()
    a = w.commit("A", 1_000_000)
    w.play(TERM - 1)
    assert w.entry(a)["state"] == "testing"
    assert w.play() == []
    assert (w.entry(a)["state"], w.row(a)["state"], w.row(a)["rounds"]) == ("expired", "expired", TERM)
    w.play()
    assert w.entry(a) is w.row(a) is None


def test_a_second_record():
    """B is 10% better than A, C a little better than A. B wins in its first run, and C begins again against B."""
    w = World()
    a = w.commit("A", 900_000)
    w.play(4)
    b, c = w.commit("B", 810_000), w.commit("C", 880_000)
    w.play(SEAL)
    assert w.play() == [(7, "gain", a, 75_000), (7, "end", a, "R_BEATEN"), (7, "record", b, 45_000)]
    assert w.line() == ["start:native", a, b]
    row = w.row(c)
    assert (row["rival"], row["test"], row["rounds"], row["tasks"], row["proven_ppm"]) == (b, 2, 0, 0, 0)
    assert set(row["wealth_peak"].values()) == {str(ONE)}
    assert w.row(a) is None
    pay, vacant = w.shares()
    assert pay["A"] > pay["B"] > 0
    assert sum(pay.values()) + vacant == PPM


def tasks_until_proven(test, saving_ppm=100_000):
    ev, tasks = Evidence.new(P), 0
    while not ev.proven_ppm(goal(P, test)):
        ev.add(saving_ppm)
        tasks += 1
    return tasks


def test_every_new_test_needs_twice_the_evidence():
    """With 10% on every task the first test needs 56 tasks, the second one 60: more than two rounds, so three."""
    assert [goal(P, 1), goal(P, 2)] == [5_120, 10_240]
    assert [tasks_until_proven(1), tasks_until_proven(2)] == [56, 60]
    w = World()
    w.commit("A", 900_000)
    w.play(SEAL)
    b = w.commit("B", lambda d, r, i: 900_000 if r < 7 else 810_000 * 9 // 10)
    c = w.commit("C", 810_000)
    w.play(SEAL + 1)
    assert w.line()[-1] == c
    assert w.row(b)["test"] == 2
    w.play(2)
    assert (w.row(b)["tasks"], w.row(b)["proven_ppm"]) == (48, 0)
    assert w.play() == [(9, "gain", c, 70_000), (9, "end", c, "R_BEATEN"), (9, "record", b, 25_000)]


# --- Order -----------------------------------------------------------------------------------------------------------


def test_ties_go_to_the_earlier_commitment_and_ours_come_last():
    w = World()
    w.team = [key("T")]
    w.commit("T", 700_000, block=1)
    late, early = w.commit("A", 700_000, block=20), w.commit("B", 900_000, block=10)
    assert w.play(4)[-1] == (3, "record", early, 45_000)
    assert [e["entry"] for e in w.state["domains"]["native"]["entries"]][-1].startswith(key("T"))
    assert w.row(late)["test"] == 2


def test_a_tie_in_one_block_is_drawn_by_the_cutoff():
    winners = set()
    for r in range(8):
        w = World()
        w.play(r)
        w.commit("A", 900_000, block=10), w.commit("B", 900_000, block=10)
        winners.add(w.play(4)[-1][2][1])
    assert winners == {"A", "B"}


def slow(until, before=990_000, after=700_000):
    """1% better, which proves nothing but keeps the stake, and very good from one round on."""
    return lambda d, r, i: before if r < until else after


def test_a_later_entry_waits_for_an_earlier_one_that_it_could_have_read():
    w = World()
    a = w.commit("A", slow(99, 985_000))
    w.play(SEAL + 1)
    b = w.commit("B", 900_000)
    w.play(SEAL)
    assert w.play(WAIT) == []
    assert w.row(b)["proven_ppm"] > 0
    assert w.play()[0][:3] == (4 + SEAL + WAIT, "record", b)
    assert w.row(a)["test"] == 2


def test_a_void_round_does_not_hide_that_code_was_open():
    """A opens with round 3, which is void, so the contest reads it in round 4. B is committed for the cutoff of round
    4, and its author could have read A by then: a time lock opens by the clock and does not wait for a round."""
    w = World()
    w.commit("A", slow(99, 985_000))
    w.play(SEAL)
    w.play(void=1)
    b = w.commit("B", 900_000)
    w.play(SEAL)
    assert w.play(WAIT) == []
    assert w.row(b)["proven_ppm"] > 0
    assert w.play()[0][:3] == (4 + SEAL + WAIT, "record", b)


def test_the_earlier_one_takes_the_record_if_it_passes_in_the_wait():
    w = World()
    a = w.commit("A", slow(8, 985_000))
    w.play(SEAL + 1)
    w.commit("B", 900_000)
    w.play(SEAL + 1)
    assert w.play(2)[0][1:3] == ("record", a)


def test_nobody_waits_for_code_that_was_still_sealed_or_that_loses():
    w = World()
    w.commit("A", slow(99, 985_000))
    w.play(SEAL)
    b = w.commit("B", 900_000)
    assert w.play(SEAL + 1)[-1][:3] == (2 * SEAL, "record", b)
    w = World()
    w.commit("A", 1_005_000)
    w.play(SEAL + 1)
    b = w.commit("B", 900_000)
    assert w.play(SEAL + 1)[-1][:3] == (2 * SEAL + 1, "record", b)


def test_the_wait_ends_when_the_term_of_the_earlier_one_does():
    """A is 1.5% better and proves nothing. B passes in round 18, when A has one round of its term left."""
    w = World()
    a = w.commit("A", 985_000)
    w.play(15)
    b = w.commit("B", 900_000)
    assert w.play(SEAL + 2) == []
    assert (w.entry(a)["state"], w.row(a)["rounds"], w.row(b)["proven_ppm"] > 0) == ("expired", TERM, True)
    assert w.play()[0][:3] == (20, "record", b)


# --- Seasons and queue -----------------------------------------------------------------------------------------------


def test_a_season_has_a_number_of_entries_and_silence_uses_one_up():
    w = World(max_entries=2, season_rounds=6)
    a = w.commit("A", 1_000_000)
    w.commit("B", 1_000_000, state="refused", reason="C_LATE", domains=None)
    c = w.commit("C", 1_000_000)
    w.play(6)
    assert w.entry(a)["state"] == "testing"
    assert w.entry(c)["state"] == "waiting"
    assert w.state["domains"]["native"]["charged"] == {"0": 2, "1": 1}
    w.play()
    assert w.entry(c)["state"] == "testing"
    # Its three sealed rounds and this one. C is as good as the holder, so its wealth is below a half after two
    # rounds, and screening stops the other two after six tasks.
    assert {r["round"] for r in w.asked if r["entry"] == c} == {0, 1, 2, 6}
    assert (w.row(c)["rounds"], w.row(c)["tasks"]) == (4, 2 * 24 + 2 * 6)


def test_a_commitment_arrives_once_whatever_the_lists_say():
    """The lists of these tests name every commitment in every round. A silent one is still charged once, and an entry
    that is over does not come back, because a commitment is read in its opening round and never again."""
    w = World()
    a = w.commit("A", 1_000_000)
    w.commit("B", 1_000_000, state="refused", reason="C_LATE", domains=None)
    w.play(TERM)
    assert (w.entry(a)["state"], w.row(a)["rounds"]) == ("expired", TERM)
    w.play(3)
    assert w.entry(a) is w.row(a) is None
    assert not [r for r in w.asked if r["entry"] == a]
    assert w.state["domains"]["native"]["charged"] == {"0": 2}


def test_a_commitment_is_open_or_refused_in_its_opening_round():
    w = World()
    w.commit("A", 900_000)
    w.play(SEAL)
    sealed = [row | {"state": "readable"} for row in w.bundles]
    with pytest.raises(ValueError, match="bundles"):
        step(w.state, w.facts(bundles=sealed), w.rules)


def test_a_second_entry_of_a_hotkey_ends_the_first():
    w = World()
    old = w.commit("A", 1_000_000)
    w.play(4)
    w.commit("A", 1_000_000)
    w.play(SEAL)
    assert w.entry(old)["state"] == "testing"
    w.play()
    assert w.entry(old)["state"] == "expired"


def test_who_does_not_fit_into_a_run_waits():
    """The start line and one new entry with four rounds are five loads of 24,000 bytes: exactly what fits."""
    w = World(max_run_bytes=5 * 24_000)
    a, b = w.commit("A", 1_000_000), w.commit("B", 1_000_000)
    w.play(4)
    assert [w.entry(e)["state"] for e in (a, b)] == ["testing", "waiting"]
    w.play(TERM - 4)
    assert w.entry(b)["state"] == "waiting"
    w.play()
    assert w.row(b)["rounds"] == 4
    assert {r["round"] for r in w.asked if r["entry"] == b} == {0, 1, 2, TERM}


def test_an_entry_that_nobody_has_read_waits_and_holds_up_nobody():
    w = World()
    a, b = w.commit("A", 900_000, state="fetched"), w.commit("B", 1_000_000)
    w.play(5)
    assert [w.entry(e)["state"] for e in (a, b)] == ["waiting", "testing"]
    w.change(a, state="admitted")
    assert w.play() == [(5, "record", a, 45_000)]
    assert {r["round"] for r in w.asked if r["entry"] == a} == {0, 1, 2, 5}


# --- Rounds ----------------------------------------------------------------------------------------------------------


def test_a_void_round_changes_nothing():
    w = World()
    w.commit("A", 900_000)
    w.play(2)
    before = encode(w.state)
    assert w.play(3, void=1) == []
    assert encode(w.state) == before
    w.play()
    assert w.row(w.bundles[0]["entry"])["tasks"] == 3 * 24


def test_an_outage_in_the_middle_of_an_entry_costs_it_nothing():
    """INC-08: rounds that we fail to publish add nothing and take nothing. The entry ends as if we had been there."""
    calm, broken = World(), World()
    for w in (calm, broken):
        w.commit("A", 950_000)
        w.play(2)
    entry, before = broken.bundles[0]["entry"], broken.row(broken.bundles[0]["entry"])
    assert broken.play(4, void=1) == []
    assert broken.row(entry) == before
    ends = [w.play(TERM - 2) for w in (calm, broken)]
    assert ends[0] and [end[1:] for end in ends[0]] == [end[1:] for end in ends[1]]
    assert [end[0] + 4 for end in ends[0]] == [end[0] for end in ends[1]]


def test_a_domain_without_tasks_stands_still():
    w = World("na")
    a = w.commit("A", 960_000, domains="an")
    w.play(4)
    w.quiet = {"android"}
    before = w.row(a, "android")
    w.play(3)
    assert w.row(a, "android") == before
    assert w.row(a, "native")["rounds"] == 7


def test_nothing_ends_with_a_season():
    """Evidence, a record and the growth of its pay go on over the end of a season. Only the count of entries begins
    anew. A season has five rounds here: A and B open in season 0 and C in season 1, and the pay of B, who takes the
    record in round 3, grows in rounds 4 to 9 as in the first test."""
    w = World("na", season_rounds=5)
    a, b = w.commit("A", 985_000), w.commit("B", 900_000, domains="a")
    assert w.play(4)[-1] == (3, "record", b, 45_000)
    c = w.commit("C", 985_000)
    gains = [(4, 60_000), (5, 65_000), (6, 70_000), (7, 75_000), (9, 80_000)]
    assert w.play(8) == [(r, "gain", b, gain) for r, gain in gains]
    assert (w.row(a)["test"], w.row(a)["rounds"]) == (1, 12)
    assert (w.row(c)["test"], w.row(c)["rounds"]) == (1, 8)
    assert [w.state["domains"][d]["charged"] for d in ("native", "android")] == [{"0": 1, "1": 1}, {"0": 1}]


# --- The book and the state ------------------------------------------------------------------------------------------


def rebuilt(book):
    lines = defaultdict(list)
    for row in book:
        enter(lines[row["domain"]], row)
    return lines


def test_the_book_is_a_chain_and_says_who_is_to_beat_and_paid():
    w, *_ = beaten_and_holder()
    check(FILES["records"], w.book)
    assert [r["sequence"] for r in w.book] == list(range(len(w.book)))
    hashes = [digest("record", encode(r)) for r in w.book]
    assert [r["previous"] for r in w.book] == [None, *hashes[:-1]]
    assert w.state["previous"] == hashes[-1]
    assert rebuilt(w.book)["native"] == w.state["domains"]["native"]["line"]


def test_results_that_nobody_asked_for_are_missing_or_are_wrong():
    w = World()
    w.commit("A", 900_000)
    w.play(SEAL)
    facts = w.facts()
    while jobs := needed(w.state, facts, w.rules):
        facts["results"] += [w.run(job) for job in jobs]
    rows = facts["results"]
    step(w.state, facts, w.rules)
    for wrong in (rows[1:], [*rows, rows[0] | {"index": 24}], [*rows, rows[0]]):
        with pytest.raises(ValueError, match="results"):
            step(w.state, facts | {"results": wrong}, w.rules)
    for change in ({"saving_ppm": 1}, {"role": "holder"}):
        with pytest.raises(ValueError, match="results"):
            step(w.state, facts | {"results": [*rows[:-1], rows[-1] | change]}, w.rules)
    wrong = [row | {"saving_ppm": 5} if row["role"] == "start" else row for row in rows]  # only a challenger has one
    with pytest.raises(ValueError, match="has no saving"):
        step(w.state, facts | {"results": wrong}, w.rules)
    with pytest.raises(ValueError, match="round"):
        step(w.state, facts | {"round": SEAL - 1}, w.rules)


def test_an_entry_keeps_the_rules_of_its_cutoff():
    w = World()
    a = w.commit("A", 985_000)
    w.version = "ab" * 32
    w.rules[w.version] = P | {"margin_ppm": 5_000}
    b = w.commit("B", 985_000)
    w.play(4)
    assert min(map(int, w.row(a)["wealth"])) == 10_000
    assert min(map(int, w.row(b)["wealth"])) == 5_000


@pytest.mark.parametrize("key", ["max_entries", "season_error_ppm", "season_rounds"])
def test_a_round_refuses_an_entry_that_counts_a_season_otherwise(key):
    """The bound of a season needs one count and one threshold, `max_entries` / season error, for all its entries. Four
    entries of a file that allows two, counted by a file that allows four, could give twice the false records. So the
    three values have to be the same for a round and for every entry that it reads or that is still in the contest."""
    for rounds in (SEAL, SEAL + 1):  # A opens in a round of the other version; A is tested when the version changes
        w = World()
        w.commit("A", 985_000)
        w.play(rounds)
        w.version = "ab" * 32
        w.rules[w.version] = P | {key: 2 * P[key]}
        with pytest.raises(ValueError, match="rules"):
            w.play()


# --- Random contests -------------------------------------------------------------------------------------------------


def random_world(seed, rounds=40):
    """Three domains with entries of every quality, failures, silence, departures, quiet domains and void rounds.

    Seasons, terms and the growth of pay are short, so that 40 rounds see them all, and the ladder has steps of 2%,
    which is as much as these promises need."""
    rng, short = random.Random(seed), {"season_rounds": 8, "term_rounds": 8, "growth_rounds": 5}
    w = World("naw", max_entries=6, ladder_step_ppm=20_000, max_run_bytes=40 * 24_000, **short)
    w.team = [key("T")]
    states = []
    for r in range(rounds):
        for letter in rng.sample("ABCDEFGHT", rng.choice([0, 0, 1, 2, 3])):
            level = {d: rng.choice([700, 850, 900, 950, 1000, 1100]) for d in LETTERS.values()}
            fails = rng.choice([0, 0, 0, 0.002])
            seeds = rng.randrange(10**9)

            def cost(d, r, i, level=level, fails=fails, seeds=seeds):
                draw = random.Random(f"{seeds} {d} {r} {i}")
                return "X_HASH" if draw.random() < fails else level[d] * draw.randrange(950, 1050)

            more = rng.choice([{}, {}, {}, {}, {"state": "refused", "reason": "C_LATE", "domains": None}])
            if not any(row["hotkey"] == key(letter) and row["cutoff_round"] == r for row in w.bundles):
                w.commit(letter, cost, **{"domains": rng.choice(["a", "n", "w", "an", "anw"])} | more)
        w.quiet = {d for d in LETTERS.values() if rng.random() < 0.1}
        w.gone = {key(k) for k in "ABCDEFGHT" if rng.random() < 0.02}
        w.play(void=int(rng.random() < 0.1))
        states.append((w.state, w.round))
    return w, states


@pytest.mark.parametrize("seed", range(12))
def test_random_contests_keep_the_promises(seed):
    w, states = random_world(seed)
    assert {r["kind"] for r in w.book} >= {"start", "record", "gain", "end"}
    check(FILES["records"], w.book)
    for state, now in states:
        assert decode(encode(state), 10**8) == state  # canonical: no float, no key that is not a text
        check(FILES["evidence"], state["evidence"])
        check(FILES["state"], {k: v for k, v in state.items() if k != "evidence"})
        assert all(int(v) >= 0 for row in state["evidence"] for v in row["wealth_peak"].values())
        for dom in state["domains"].values():
            assert dom["charged"].keys() <= {str(s) for s in range(20)}
            assert max(dom["charged"].values(), default=0) <= 6
            got, vacant = shares(dom["line"], now - 1, w.rules[RULES])
            assert min([vacant, *got.values()]) >= 0
            assert sum(got.values()) + vacant == PPM
    lines = rebuilt(w.book)
    assert all(lines[d] == dom["line"] for d, dom in w.state["domains"].items())
    ledgers = {name: Ledger(P["decay_ppb"]) for name in w.state["domains"]}
    assert not [row for row in w.book if ledgers[row["domain"]].read(row)]


def test_the_order_of_the_facts_changes_nothing():
    """The rows of a file may be read in any order, and an entry does not feel those of other domains."""
    for seed in range(3):
        w, _ = random_world(seed, 14)
        facts = w.facts()
        while jobs := needed(w.state, facts, w.rules):
            facts["results"] += [w.run(job) for job in jobs]
        want = step(w.state, facts, w.rules)
        rng = random.Random(seed)
        for _ in range(5):
            mixed = {k: rng.sample(v, len(v)) if isinstance(v, list) and k != "team" else v for k, v in facts.items()}
            assert step(w.state, mixed, w.rules) == want


def test_unrelated_entries_change_nothing():
    """A contest in Android beside it, or many losers behind it, leave a record in native software as it is."""

    def history(more):
        w = World("na")
        a = w.commit("A", 900_000, block=1)
        for i, (letter, domains) in enumerate(more):
            w.commit(letter, 1_050_000, domains=domains, block=2 + i)
        w.play(12)
        return [(r["round"], r["kind"], r["gain_ppm"], r["credit_ppm"]) for r in w.book if r["entry"] == a]

    alone = history([])
    assert history([("B", "a"), ("C", "a")]) == alone
    assert history([(x, "n") for x in "BCDEFG"]) == alone
    assert history([(x, "an") for x in "GFEDCB"]) == alone


def test_false_records_stay_below_the_bound():
    """The bound is a proof; this plays it with the real functions, at limits that a test can reach.

    Four entries a season, all exactly as good as the margin says they must not be, and a record in half of the seasons
    allowed. Independent results, worth plus or minus 25%.
    """
    rng, false, seasons = random.Random(4), 0, 300
    change = {"max_entries": 4, "season_error_ppm": 500_000, "ladder_step_ppm": 200_000}
    change |= {"screen_tasks": 24, "screen_wealth_ppm": 0}  # no screening: a round is asked for in one piece
    for _ in range(seasons):
        w = World(**change)
        for letter in "ABCD":
            draws = {}

            def cost(d, r, i, draws=draws):
                up = draws.setdefault((r, i), rng.random() < 0.52)  # 0.52 * 25% - 0.48 * 25% = 1%, the margin
                return 750_000 if up else 1_250_000

            w.commit(letter, cost)
        w.play(TERM)
        false += any(r["kind"] == "record" for r in w.book)
    assert 0 < false <= seasons // 2
