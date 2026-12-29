"""How a record ends, one test for each reason."""

import pytest

from spec.rewards import credit, faded
from tests.world import P, World, beaten_and_holder, key

SEAL, GROWTH = P["sealed_rounds"], P["growth_rounds"]


def test_beaten():
    w, a, *_ = beaten_and_holder()
    assert [r["entry"] for r in w.book if r["reason"] == "R_BEATEN"] == [a]
    assert set(w.shares()[0]) == {"A", "B"}


def test_a_holder_that_fails_one_task_loses_the_record():
    w, a, b, c = beaten_and_holder()
    w.cost[b] = lambda d, r, i: "X_HASH" if (r, i) == (w.round, 7) else 810_000
    paid_for_b = sum(r["credit_ppm"] or 0 for r in w.book if r["entry"] == b)
    assert w.play() == [(10, "end", b, "R_FAILED")]
    assert w.line() == ["start:native", a]
    assert (w.row(c)["rival"], w.row(c)["test"], w.row(c)["tasks"]) == (a, 2, 0)
    assert set(w.shares()[0]) == {"A"}
    # Three rounds of B's credit are paid. The rest is there for whoever proves the same gain over A again.
    spent = w.state["domains"]["native"]["line"][-1]["spent_ppm"]
    assert 0 < spent < paid_for_b // 10
    w.play(4)
    record = next(r for r in w.book if r["entry"] == c and r["kind"] == "record")
    assert record["credit_ppm"] == credit(record["gain_ppm"]) - spent
    # The pay of C grows beside A, and with every step the same part stays out.
    while w.row(c):
        w.play()
    credits = [r for r in w.book if r["entry"] == c and r["credit_ppm"]]
    assert len(credits) > 1
    assert credits[-1]["gain_ppm"] > record["gain_ppm"]
    assert sum(r["credit_ppm"] for r in credits) == credit(credits[-1]["gain_ppm"]) - spent


def paid(w, entry):
    """What an entry had been paid for its gains when its record ended, worked out from the record book."""
    end = next(r["round"] for r in w.book if r["entry"] == entry and r["reason"] not in (None, "R_BEATEN"))
    rows = [r for r in w.book if r["entry"] == entry and r["credit_ppm"]]
    return sum(faded(r["credit_ppm"], end - r["round"], r["decay_ppb"]) for r in rows)


def test_what_two_failed_records_were_paid_is_credited_to_nobody_again():
    """A, B and C take the record one after the other. C fails a task, so B is the one to beat again; then B fails, and
    it is A. D is as good as C was. Its gain over A holds the gains of B and of C, and D is credited for what neither
    of them was paid."""
    w = World()
    a = w.commit("A", 900_000)
    w.play(SEAL + 1)
    b = w.commit("B", 810_000)
    w.play(SEAL + 1)
    c = w.commit("C", 700_000)
    w.play(SEAL + 1)
    assert w.line() == ["start:native", a, b, c]
    for entry, good in ((c, 700_000), (b, 810_000)):
        w.cost[entry] = lambda d, r, i, good=good, bad=w.round: "X_HASH" if (r, i) == (bad, 7) else good
        assert w.play()[-1][1:] == ("end", entry, "R_FAILED")
        assert w.line()[-1] == {c: b, b: a}[entry]
        before = w.state["domains"]["native"]["line"][-1]
        assert before["spent_ppm"] == (paid(w, c) if entry == c else paid(w, b) + paid(w, c))
    assert 0 < paid(w, c) < paid(w, b)
    d = w.commit("D", 700_000)
    w.play(SEAL + 1)
    record = w.book[-1]
    assert (record["kind"], record["entry"]) == ("record", d)
    assert record["credit_ppm"] == credit(record["gain_ppm"]) - paid(w, b) - paid(w, c)


def credited(w):
    """Credit that stands for gains over the start line: of the codecs in place, and what the others were paid."""
    ended = [r["entry"] for r in w.book if r["kind"] == "end" and r["reason"] != "R_BEATEN"]
    kept = sum(r["credit_ppm"] or 0 for r in w.book if r["entry"] not in ended)
    return kept + sum(paid(w, entry) for entry in ended)


def test_a_weaker_codec_in_between_does_not_let_a_gain_be_paid_again():
    """A saves 10% and fails when a part is paid. B with 4% takes the record for nothing, because more than that was
    paid. C is as good as A and beats B. It is credited for what A was not paid, as if it had beaten the start line.
    Then C and B fail, and D and E do the same once more."""
    w = World()
    good, weak = 900_000, 960_000
    for letters in ("A", "BC", "DE"):
        for letter, cost in zip(letters, (weak, good)[-len(letters) :], strict=True):
            entry = w.commit(letter, cost)
            while w.round < SEAL + 1 or w.line()[-1] != entry:
                w.play()
        w.play(GROWTH)
        assert w.line() == ["start:native", *(r["entry"] for r in w.bundles[-len(letters) :])]
        value = sum(credit(max(r["gain_ppm"] or 0 for r in w.book if r["entry"] == e)) for e in w.line()[1:])
        assert credited(w) == value <= credit(100_000)
        for entry in w.line()[:0:-1]:
            w.cost[entry] = lambda *_: "X_HASH"
            assert w.play()[-1][1:] == ("end", entry, "R_FAILED")
    # What B proves is in the book although it is credited for nothing, because C is credited for what is above it.
    assert [(r["gain_ppm"], r["credit_ppm"]) for r in w.book if r["hotkey"] == key("B") and r["kind"] != "end"] == [
        (10_000, 0),
        (15_000, 0),
        (20_000, 0),
    ]


def test_a_codec_that_goes_after_it_was_beaten_takes_nothing_from_later_gains():
    """B saves 20% more than A and most of that is paid. C saves 3% more than B, then the terms of B turn out to be
    broken. C has beaten B, so what B was paid for lies below C, and D is credited for all that it proves over C."""
    w = World()
    costs = [900_000, 720_000, 698_000, 628_000]
    for letter, cost in zip("ABC", costs, strict=False):
        entry = w.commit(letter, cost)
        while w.round < SEAL + 1 or w.line()[-1] != entry:
            w.play()
        w.play(3 * GROWTH if letter == "B" else GROWTH)
    a, b, c = w.line()[1:]
    w.change(b, state="refused", reason="R_BROKEN_TERMS")
    assert w.play()[-1][1:] == ("end", b, "R_BROKEN_TERMS")
    assert w.line() == ["start:native", a, c]
    d = w.commit("D", costs[-1])
    assert w.play(SEAL + 1)[-1][1:3] == ("record", d)
    assert w.book[-1]["credit_ppm"] == credit(w.book[-1]["gain_ppm"])


@pytest.mark.parametrize("code", ["X_FUEL", "I_HOST", "I_STACK", "I_TIMEOUT"])
def test_a_challenger_that_fails_one_task_is_refused_in_all_domains(code):
    """INC-08: a result has an I_ code after the third failure of our machine. It ends the entry like a failure of its own."""
    w = World("na")
    a = w.commit("A", lambda d, r, i: code if (d, r, i) == ("android", 3, 20) else 900_000, domains="an")
    w.play(4)
    assert [w.entry(a, d)["state"] for d in ("native", "android")] == ["refused", "refused"]
    assert {w.entry(a, d)["reason"] for d in ("native", "android")} == {code}
    assert w.line("native") == ["start:native"]
    w.play()
    assert w.entry(a) is None


def test_a_holder_that_fails_as_a_challenger_elsewhere_loses_the_record():
    w = World("na")
    a = w.commit("A", lambda d, r, i: 900_000 if d == "native" else "X_TRAP" if r == 6 else 990_000, domains="an")
    w.play(6)
    assert w.line() == ["start:native", a]
    assert w.play() == [(6, "end", a, "R_FAILED")]


def test_the_pay_of_a_holder_stops_growing_when_the_codec_that_it_beat_is_gone():
    """A holds the record in native software and is a challenger in Android. B beats it in round 7, and its pay would
    grow in round 8. There A fails in Android and is out everywhere, so nothing more can be proven against it, and
    nothing of that round is credited: an evidence must not end on a round that somebody chose."""
    w = World("na")
    a = w.commit("A", lambda d, r, i: 900_000 if d == "native" else "X_TRAP" if r == 8 else 990_000, domains="an")
    w.play(4)
    b = w.commit("B", 810_000)
    assert w.play(SEAL + 1)[-1] == (7, "record", b, 45_000)
    assert w.play() == [(8, "end", a, "R_FAILED")]
    assert w.line() == ["start:native", b]
    assert w.row(b) is None
    assert w.play(3) == []
    assert set(w.shares()[0]) == {"B"}


def test_a_challenger_that_passes_in_the_round_in_which_the_holder_fails_begins_again():
    """C is 10% better than B and proves it in round 11, where B fails a task. B's record ends first, so A is the one to
    beat, and C has proven nothing against A. It takes no record in this round and starts its second test."""
    w = World()
    a = w.commit("A", 900_000)
    w.play(SEAL + 1)
    b = w.commit("B", lambda d, r, i: "X_HASH" if (r, i) == (11, 23) else 810_000)
    w.play(SEAL + 1)
    c = w.commit("C", 729_000)
    w.play(SEAL)
    assert (w.round, w.line()) == (11, ["start:native", a, b])
    assert w.play() == [(11, "end", b, "R_FAILED")]
    assert w.line() == ["start:native", a]
    row = w.row(c)
    assert (row["state"], row["test"], row["rival"], row["tasks"], row["proven_ppm"]) == ("testing", 2, a, 0, 0)
    assert [row[1:3] for row in w.play(SEAL)][:2] == [("end", a), ("record", c)]


def test_a_task_that_the_beaten_codec_fails_is_the_largest_loss_for_the_new_holder():
    """A is beaten in round 7 and fails one task of round 8 beside B. A stays in the line and is paid as before. For B
    the task counts as a saving of minus the cap, so its pay grows later than in `test_a_second_record`, where it
    proves 6% after round 8."""
    w = World()
    a = w.commit("A", lambda d, r, i: "X_HASH" if (r, i) == (8, 7) else 900_000)
    w.play(4)
    b = w.commit("B", 810_000)
    assert w.play(SEAL + 1)[-1] == (7, "record", b, 45_000)
    assert w.play() == [(8, "gain", b, 55_000)]
    assert w.line() == ["start:native", a, b]
    assert w.row(b)["tasks"] == 5 * 24
    assert set(w.shares()[0]) == {"A", "B"}
    w.play(GROWTH - 1)
    assert (w.book[-1]["entry"], w.book[-1]["gain_ppm"]) == (b, 90_000)


def test_a_task_that_the_start_line_fails_counts_for_nobody():
    w = World(start=lambda d, r, i: "X_MEMORY" if i < 4 else 1_000_000)
    a = w.commit("A", 985_000)
    w.play(4)
    assert w.row(a)["tasks"] == 4 * 20


def test_a_task_that_the_start_line_fails_is_no_loss_for_the_first_holder():
    """Beside a first record the start line is the codec that was beaten. No miner decides where it fails, so these
    tasks are left out here too."""
    w = World(start=lambda d, r, i: "X_MEMORY" if i < 4 else 1_000_000)
    a = w.commit("A", 900_000)
    assert w.play(SEAL + 1)[-1][:3] == (3, "record", a)
    w.play()
    assert (w.row(a)["state"], w.row(a)["tasks"]) == ("record", 5 * 20)
    assert w.line() == ["start:native", a]


def test_a_holder_who_leaves_stays_the_one_to_beat():
    w, a, b, c = beaten_and_holder()
    w.gone = {key("B")}
    assert w.play()[-1] == (10, "end", b, "R_LEFT")
    assert w.line() == ["start:native", a, b]
    assert w.row(c)["rival"] == b
    assert set(w.shares()[0]) == {"A"}
    w.gone = set()
    assert w.play() == []
    assert set(w.shares()[0]) == {"A"}


def test_a_beaten_holder_who_leaves_is_paid_no_longer():
    w, a, *_ = beaten_and_holder()
    w.gone = {key("A")}
    assert (10, "end", a, "R_LEFT") in w.play()
    assert set(w.shares()[0]) == {"B"}


@pytest.mark.parametrize("reason", ["R_BROKEN_TERMS", "R_NOT_REBUILT", "R_FAILED"])
def test_a_holder_that_is_taken_out(reason):
    w, a, b, c = beaten_and_holder()
    w.change(b, state="refused", reason=reason)
    assert w.play() == [(10, "end", b, reason)]
    assert w.line() == ["start:native", a]
    assert (w.row(c)["rival"], w.row(c)["test"], w.row(c)["rounds"]) == (a, 2, 1)
    assert set(w.shares()[0]) == {"A"}


@pytest.mark.parametrize("reason", ["F_UNREACHABLE", "C_LATE", "B_LICENCE", "R_LEFT", "R_BEATEN"])
def test_a_list_ends_no_record_for_another_reason(reason):
    """A miner whose host is down keeps the record (REC-04), and a hotkey that left is seen on chain. So a list that
    names a codec of the line with such a reason is wrong, and nothing is worked out from it."""
    w, a, b, _ = beaten_and_holder()
    for entry in (a, b):
        with pytest.raises(ValueError, match="bundles"):
            w.play(bundles=[r | {"state": "refused", "reason": reason} for r in w.bundles if r["entry"] == entry])
    assert w.line() == ["start:native", a, b]


def test_an_unstable_result_ends_an_entry_and_a_record():
    w, _, b, c = beaten_and_holder()
    w.cost[b] = w.cost[c] = lambda *_: "X_UNSTABLE"
    assert w.play() == [(10, "end", b, "R_FAILED")]
    assert w.entry(c)["reason"] == "X_UNSTABLE"
