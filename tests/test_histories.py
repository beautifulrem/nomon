"""Can an author collect more credit than the best gain that was proven is worth (INC-03)?

tests/test_pay.py splits one gain. Here the author does everything else that the rules let one do: 10,000 random
histories with weak and strong codecs in any order, on top of each other, a codec sent again, all of them from four
hotkeys; codecs that fail on purpose, terms that turn out to be broken, hotkeys that leave and come back; void rounds.
Non-failing degradation, stateless Condorcet cycles and predecessor self-sabotage are bounded by the start-line credit
bound (docs/decisions.md, D25) and tested below.
"""

import random
from collections import Counter
from math import log

from spec import records
from spec.params import PPM
from tests.world import Ledger, P, World, key

# A small world: an entry has three rounds of five tasks to pass, and two more in which its pay grows. Nothing is sealed
# or screened, and 30% of what is left of a credit is paid in every round. The domain is never full and one task counts
# for as much as all gains of a history together, so the first two exceptions of tests/test_pay.py do not occur. The
# third, the rounding, is no matter here: the measure is what was proven, and not what one codec would have proven.
TASKS, ROUNDS, START = 5, 12, "start:native"
SMALL = {
    "bets": [1],
    "cap_ppm": 490_000,
    "decay_ppb": 700_000_000,
    "full_gain_ppm": PPM,
    "growth_rounds": 2,
    "ladder_step_ppm": 60_000,
    "max_entries": 1,
    "screen_tasks": TASKS,
    "sealed_rounds": 0,
    "season_error_ppm": PPM,
    "season_rounds": 1,
    "term_rounds": 3,
    "wait_rounds": 0,
}


def move(rng, w, level):
    """What the author does before a round. `level` has the cost of every codec that was sent."""
    line, what = w.line() if w.round else [START], rng.random()
    if len(line) == 1 or what < 0.6:
        holder = level[line[-1]]
        costs = [holder * keeps // 100 for keeps in (93, 90, 85, 80, 70)] + [x for x in level.values() if x < holder]
        cost = rng.choice(costs)
        if cost > 510_000:
            level[w.commit(rng.choice("ABCD"), cost)] = cost
    elif what < 0.75:
        w.cost[rng.choice([line[-1], *line[1:]])] = lambda *_: "X_HASH"
    elif what < 0.85:
        w.change(rng.choice(line[1:]), state="refused", reason="R_BROKEN_TERMS")
    elif what < 0.95:
        w.gone ^= {key(rng.choice("ABCD"))}


def play(seed):
    """One history: (what is wrong with its credit and its pay, what happened in it).

    Beside the author stands an honest miner with one codec. Whenever the best gain that was proven until then rises, it
    has proven the same, and it keeps its record to the end.
    """
    rng, w, level = random.Random(seed), World(tasks=TASKS, **SMALL), {START: PPM}
    book, wrong, seen = Ledger(SMALL["decay_ppb"]), set(), Counter()
    pay = honest = live = 0.0
    for _ in range(ROUNDS):
        move(rng, w, level)
        if w.round and rng.random() < 0.05:
            w.play(void=1)
        else:
            w.look()
        live *= book.decay
        for row in w.book[book.rows :]:
            seen["ended below the holder"] += row["reason"] not in (None, "R_BEATEN") and row["entry"] != book.line[-1]
            seen["record without credit"] += row["kind"] == "record" and not row["credit_ppm"]
            seen[row["reason"] or row["kind"]] += 1
            before = book.best
            wrong |= book.read(row)
            live += book.best - before
        pay += sum(w.shares()[0].values())
        honest += live + P["standing_ppm"] * (book.best > 0)
        if pay > honest + 2 * book.rows + w.round:  # a share is rounded too
            wrong.add("the author is paid more than the honest miner")
        if any(r["state"] == "record" and r["proven_ppm"] != book.gain[r["entry"]] for r in w.state["evidence"]):
            wrong.add("a gain was proven and is not in the book")
        if book.best > log(PPM / min(level[entry] for entry in book.value)) * PPM:
            wrong.add("more was proven than any codec saves")
    return wrong, seen


def test_no_history_is_credited_or_paid_more_than_the_best_gain_that_was_proven():
    """The credit that stands at any time, paid or not yet, is at most that of the best gain over the start line that
    was proven until then. And what is above all that was proven before is credited in full, whatever became of other
    codecs."""
    seen = Counter()
    for seed in range(10_000):
        wrong, more = play(seed)
        assert not wrong, seed
        seen += more
    assert seen["record"] > 30_000
    assert min(seen[what] for what in ("record without credit", "ended below the holder", "R_LEFT")) > 3_000


def test_the_histories_catch_a_rule_that_looks_at_the_last_codec_only(monkeypatch):
    """The control. Until 2026-12-25 only what was paid for gains over the codec that is beaten was taken off a credit,
    so a weaker codec that took the record after a failure hid the rest. With the start-line credit bound switched off
    to isolate `already_paid`, 41 of the first 1,000 histories break it."""
    monkeypatch.setattr(records, "already_paid", lambda line: line[-1]["spent_ppm"])
    monkeypatch.setattr(records, "domain_credit", lambda line: -records.ONE)
    wrong = Counter(what for seed in range(1_000) for what in play(seed)[0])
    assert wrong == {
        "more credit stands than the best gain is worth": 41,
        "the author is paid more than the honest miner": 6,
    }


def _condorcet_ring(gain: float) -> list[tuple[int, ...]]:
    """Stateless, time-invariant 12-bucket ramp + 6-codec Condorcet ring whose costs are never below START * (1 - gain)."""
    c_min = round(PPM * (1.0 - gain))
    huge = 10**12
    cur = [c_min] * 9 + [huge] * 3
    seq = [tuple(cur)]
    infected = {9, 10, 11}
    for u in range(8, -1, -1):
        nxt = [max(c_min * 6, c * 74 // 100) if i in infected else c for i, c in enumerate(cur)]
        nxt[u] = huge
        infected.add(u)
        cur = nxt
        seq.append(tuple(cur))
    levels = [c_min]
    for _ in range(5):
        levels.append(levels[-1] * 100 // 74 + 1)
    ring = [tuple(levels[(b % 6 - ph) % 6] for b in range(12)) for ph in range(6)]
    return seq + ring


def test_stateless_condorcet_cycle_earns_no_more_than_honest(monkeypatch):
    """Stateless, time-invariant, non-failing codecs exploiting the -25% loss cap form a 6-codec Condorcet cycle.
    With the start-line credit bound, cumulative credit never exceeds an honest single codec; without it, the same
    sequence earns more than 2x."""
    seq = _condorcet_ring(0.20)
    ramp, ring = seq[:-6], seq[-6:]

    def run_cycle() -> tuple[int, int, int]:
        w, pay, step_idx, cur = World(), 0, 0, None
        letters = "ABCDEFGHIJKLMNOP"
        for r in range(120):
            line = w.line() if r else []
            need = (
                cur is None
                or (line and line[-1] == cur)
                or (r > w.bundles[-1]["cutoff_round"] + 3 and not w.entry(cur))
            )
            if need:
                if line and line[-1] == cur:
                    step_idx += 1
                vec = ramp[step_idx] if step_idx < len(ramp) else ring[(step_idx - len(ramp)) % 6]
                cur = w.commit(
                    letters[len(w.bundles) % len(letters)], lambda _d, rnd, idx, v=vec: v[(rnd * 5 + idx) % 12]
                )
            w.play()
            pay += sum(w.shares()[0].values())
        return pay, sum(row["credit_ppm"] or 0 for row in w.book), sum(row["kind"] == "record" for row in w.book)

    honest = World()
    honest.commit("A", 800_000)
    honest_pay = sum(sum(honest.shares()[0].values()) for _ in range(120) if honest.play() is not None)
    honest_credit = sum(row["credit_ppm"] or 0 for row in honest.book)

    att_pay, att_credit, att_records = run_cycle()
    assert att_records == 1
    assert att_credit <= honest_credit
    assert att_pay <= honest_pay

    # Control: without the start-line credit bound, the ring cycles and earns > 1.3x over 120 rounds (> 3x over 365).
    monkeypatch.setattr(records, "domain_credit", lambda line: -records.ONE)
    bad_pay, bad_credit, bad_records = run_cycle()
    assert bad_records > 10
    assert bad_credit > 4 * honest_credit
    assert 10 * bad_pay > 13 * honest_pay


def test_pipelined_non_failing_degradation_is_bounded(monkeypatch):
    """A miner who lets each holder degrade to 4x start after 3 rounds without failing, followed by either the same
    10% codec or the 0%-gain start codec, cannot collect the gain repeatedly under the start-line bound."""
    honest = World()
    honest.commit("A", 900_000)
    honest_pay = sum(sum(honest.shares()[0].values()) for _ in range(120) if honest.play() is not None)
    honest_credit = sum(row["credit_ppm"] or 0 for row in honest.book)

    def run_degrade(follow_with_start: bool) -> tuple[int, int, int]:
        w, pay, cur, degrade_at = World(), 0, None, []
        letters = "ABCDEFGH"
        for r in range(120):
            line = w.line() if r else []
            need = (
                cur is None
                or (line and line[-1] == cur and degrade_at[-1] > 900)
                or (r > w.bundles[-1]["cutoff_round"] + 3 and not w.entry(cur))
            )
            if need:
                if line and line[-1] == cur and degrade_at[-1] > 900:
                    degrade_at[-1] = r + 3
                idx = len(degrade_at)
                degrade_at.append(9999)
                base_c = 900_000 if (idx == 0 or not follow_with_start) else PPM
                cur = w.commit(
                    letters[idx % len(letters)],
                    lambda _d, rnd, _i, j=idx, c=base_c: 4 * PPM if rnd >= degrade_at[j] else c,
                )
            w.play()
            pay += sum(w.shares()[0].values())
        return pay, sum(row["credit_ppm"] or 0 for row in w.book), sum(row["kind"] == "record" for row in w.book)

    pay_zero, cred_zero, rec_zero = run_degrade(True)
    assert rec_zero == 1
    assert cred_zero <= honest_credit
    assert pay_zero <= honest_pay

    pay_same, cred_same, rec_same = run_degrade(False)
    assert rec_same <= 5
    assert cred_same <= records.credit(100_000)  # never above the true 10% gain
    assert 100 * pay_same <= 105 * honest_pay

    # Control: without the start-line credit bound, even 0%-gain followers earn > 2.5x over 120 rounds (> 7x over 365).
    monkeypatch.setattr(records, "domain_credit", lambda line: -records.ONE)
    bad_pay, _, bad_rec = run_degrade(True)
    assert bad_rec > 15
    assert 2 * bad_pay > 5 * honest_pay


def test_forfeited_predecessor_credit_cannot_be_recaptured_by_self_failing():
    """Alice (10%) finishes growing, Bob (5% over Alice) takes the record and finishes growing, then Alice is removed
    for broken terms. Alice's whole granted credit moves into start's spent_ppm, so self-failing Bob cannot recapture
    Alice's forfeited credit."""
    w = World()
    alice = w.commit("A", 900_000)
    w.play(P["sealed_rounds"] + P["growth_rounds"] + 2)
    alice_credit = sum(r["credit_ppm"] or 0 for r in w.book if r["entry"] == alice)
    assert alice_credit == records.credit(90_000)

    bob = w.commit("B", 855_000)
    w.play(P["sealed_rounds"] + P["growth_rounds"] + 6)
    assert w.line() == ["start:native", alice, bob]
    bob_credit = sum(r["credit_ppm"] or 0 for r in w.book if r["entry"] == bob)

    w.change(alice, state="refused", reason="R_BROKEN_TERMS")
    w.play()
    # Whole granted credit of beaten predecessor Alice is locked in start's spent_ppm, not just the faded part.
    assert w.state["domains"]["native"]["line"][0]["spent_ppm"] == alice_credit

    w.cost[bob] = lambda *_: "X_HASH"
    w.play()
    bob2 = w.commit("C", 855_000)
    w.play(P["sealed_rounds"] + P["growth_rounds"] + 6)
    bob2_credit = sum(r["credit_ppm"] or 0 for r in w.book if r["entry"] == bob2)
    # Total domain credit across Alice + Bob + Bob2 never exceeds what one 14.5% codec proves over start.
    assert alice_credit + bob2_credit <= records.credit(145_000)
    assert bob2_credit < bob_credit + 15_000
