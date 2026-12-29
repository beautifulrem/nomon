"""Does a gain pay more when it is split over hotkeys, or sent in steps (INC-03)?

It does not, with four exceptions that the paper states (docs/decisions.md, D5). Three of them are bounds here: a gain
above the full level of its domain, a gain above the cap of one task, and slices that keep a domain from running dry.
The fourth, the rounding to the ladder, is measured for the rules as they are in research/reward-rules/split.py.
"""

import random
from collections import Counter
from itertools import islice, pairwise

from spec import records
from spec.params import PPM
from spec.records import LIVE
from spec.rewards import credit, domain_shares, shares
from tests.world import P, World


def test_parts_are_credited_and_paid_no_more_than_their_sum():
    """10,000 random splits of one saving into steps, with exact numbers. The credits of the steps add up to that of
    the whole, and as many hotkeys together are paid what one hotkey is paid for all of it, in every round."""
    rng, decay = random.Random(5), P["decay_ppb"]
    for _ in range(10_000):
        whole = rng.randrange(1, P["cap_ppm"])
        parts, left = [], PPM - whole  # `left` is the size that the whole leaves, in ppm
        for _ in range(rng.randrange(1, 6)):
            keeps = rng.randrange(left, PPM + 1)
            parts.append(PPM - keeps)
            left = -(-left * PPM // keeps)
        credits = [credit(x) for x in (*parts, PPM - left)]
        assert sum(credits) <= credit(whole) + 1  # `credit` rounds down
        now = rng.randrange(120)
        one = shares([{"hotkey": "a", "gains": [[0, sum(credits), decay]]}], now, P)[0]
        many = shares([{"hotkey": f"k{i}", "gains": [[0, c, decay]]} for i, c in enumerate(credits)], now, P)[0]
        assert sum(many.values()) <= sum(one.values())


PLAIN = P | {"standing_ppm": 0}  # the credit alone, without the standing part of the holder


def at_once(credit_ppm, p, rounds):
    """Pay over so many rounds of one credit, in ppm of the pool of one round. Its owner holds the record all the
    time."""
    line = [{"hotkey": "a", "gains": [[0, credit_ppm, p["decay_ppb"]]]}]
    return sum(sum(shares(line, r, p)[0].values()) for r in range(rounds))


def most(credit_ppm, p, rounds):
    """The most that the same credit can be paid in slices: every slice as if the domain were never full, and the
    standing part of the holder in every round.

    Below the full level the pay of a credit is in proportion to it. So this is the pay of the full level, times what
    the credit is of it; slices that are far enough apart come as close to it as one likes.
    """
    plain = p | {"standing_ppm": 0}
    return at_once(p["full_gain_ppm"], plain, rounds) * credit_ppm // p["full_gain_ppm"] + rounds * p["standing_ppm"]


def test_slices_pay_more_only_above_the_full_level_and_then_by_this_much():
    """The first exception, with the decay, the full level and the standing part of rules.toml.

    Up to the full level a credit is paid the same in slices. Above it the whole fills the domain for some rounds, and
    a domain pays its share and no more. For the credit alone, twice the full level is paid at most 1.19 times as much
    in slices as at once, and the largest gain that the ladder can prove, 24.5%, at most 1.4 times.

    The standing part of the holder is inside the share while the whole fills the domain, and slices that never fill it
    get it on top: 2% of a round for each of those rounds. Counted against what the whole is paid for its credit, the
    two bounds are then 1.2 and 1.41.
    """
    full, rounds = P["full_gain_ppm"], 700
    whole = at_once(full, PLAIN, rounds)
    assert whole == at_once(full, PLAIN, rounds - 50)  # by then nothing is left of a credit
    assert abs(2 * at_once(full // 2, PLAIN, rounds) - whole) <= rounds
    assert most(full, PLAIN, rounds) == whole
    twice, top = 2 * full, credit(max(range(P["margin_ppm"], P["cap_ppm"], P["ladder_step_ppm"])))
    assert twice < top < 3 * full
    for credit_ppm, filled, low, high, with_standing in ((twice, 31, 118, 119, 120), (top, 46, 139, 140, 141)):
        alone = at_once(credit_ppm, PLAIN, rounds)
        more = most(credit_ppm, PLAIN, rounds) - alone
        assert low * alone < 100 * (alone + more) <= high * alone
        kept = most(credit_ppm, P, rounds) - at_once(credit_ppm, P, rounds) - more
        assert 0 < kept <= filled * P["standing_ppm"]
        assert 100 * (alone + more + kept) <= with_standing * alone


def in_slices(saving_ppm, parts, p, rounds):
    """Pay over so many rounds of one saving in equal slices, each `dry_rounds` after the one before, in ppm of the pool
    of one round. Every gain is exact, and the last slice holds the record until the end."""
    part = int((1 - (1 - saving_ppm / PPM) ** (1 / parts)) * PPM)
    line: list[dict] = [{"hotkey": None, "gains": []}]
    book, pay = [], 0
    for r in range(rounds):
        if r % P["dry_rounds"] == 0 and len(book) < parts:
            line.append({"hotkey": f"k{r}", "gains": [[r, credit(part), p["decay_ppb"]]]})
            book.append({"round": r, "domain": "native", "kind": "record", "credit_ppm": credit(part)})
        pay += sum(domain_shares(line, book, "native", r, True, p)[0].values())
    return pay


def dry_factor(saving_ppm, p, rounds):
    """Pay of the finest equal slices, none below the lowest margin, against the whole at once. Fewer slices are paid
    less."""
    parts = next(n for n in range(1, 99) if (1 - p["margin_ppm"] / PPM) ** (n + 1) < 1 - saving_ppm / PPM)
    return in_slices(saving_ppm, parts, p, rounds) / in_slices(saving_ppm, 1, p, rounds)


def test_slices_that_keep_a_domain_from_running_dry_are_paid_more():
    """The fourth exception. A record ends the dry cut (D140) for the older credits too, so a gain in slices of 60
    rounds is never cut, and the whole is cut after 60. Without the cut the same slices are paid no more."""
    assert 1.10 < dry_factor(50_000, PLAIN, 1_300) < 1.11
    assert 1.12 < dry_factor(95_000, PLAIN, 1_300) < 1.13
    assert 1.20 < dry_factor(95_000, P, 700) < 1.21  # with the standing part of the holder over 700 rounds
    assert dry_factor(95_000, PLAIN | {"dry_rounds": 10**9}, 1_300) < 1.001


# A small world, so that 10,000 contests can be played. An entry has one round of ten tasks to pass and one more round
# in which its pay grows; nothing is sealed, and a credit halves in every round.
TASKS, ROUNDS = 10, 40  # the last part is committed by round 15; 20 rounds later a credit is a millionth of itself
SMALL = {
    "decay_ppb": 500_000_000,
    "growth_rounds": 1,
    "ladder_step_ppm": 15_000,
    "max_entries": 1,
    "screen_tasks": TASKS,
    "sealed_rounds": 0,
    "season_error_ppm": PPM,
    "season_rounds": 1,
    "term_rounds": 1,
    "wait_rounds": 0,
}
SLACK = 4 * ROUNDS  # in ppm of one round: a share is rounded down in every round, for every hotkey

# The world of the splits. A split can only be paid more if its parts are credited more than the whole, and a credit
# that is not the logarithm does that by about the product of two parts. With the bets and the cap of rules.toml two
# parts of a gain below the cap multiply to 1.8% at most, and a proof of 20 tasks loses 2.3% of every part: there
# every split loses, whatever the credit is, and the test would show nothing. With one bet of 1 a proof holds up to a
# cap of 49%. Two parts then multiply to as much as 7% and a proof loses 3.6%, so a wrong credit shows; the control
# below plays one. A proof still loses more than the rounding to a step of 1.5% can give back, so the third exception
# does not occur here, and the bounds are exact.
WIDE = {"bets": [1], "cap_ppm": 490_000}
LEAST = 90_000  # a part saves 9% or more of the codec before it, which one round of ten tasks proves
FULL = (P["full_gain_ppm"], 350_000, 1_000_000)  # full levels: below the credit of every whole, among them, above


def career(entries, **change):
    """(pay of all hotkeys over ROUNDS rounds, in ppm of the pool of one round; credit in the record book; records),
    for codecs that are committed as (round, letter of the hotkey, cost).

    A round in which nothing is entered, tested or growing is void, and a void round changes nothing but the date.
    """
    w, pay = World(tasks=TASKS, **SMALL | change), 0
    for r in range(ROUNDS):
        for _, letter, cost in (e for e in entries if e[0] == r):
            w.commit(letter, cost)
        if (
            r == 0
            or w.bundles[-1]["cutoff_round"] == r
            or any(e["state"] in LIVE for e in w.state["domains"]["native"]["entries"])
        ):
            w.look()
        else:
            w.round += 1
        pay += sum(w.shares()[0].values())
    return pay, sum(row["credit_ppm"] or 0 for row in w.book), sum(row["kind"] == "record" for row in w.book)


def split(rng, whole):
    """One to three codecs between the start line and `whole`, and `whole` itself. Each saves LEAST or more of the one
    before it. Hotkeys and the rounds between two commitments are drawn; a hotkey commits once in a round."""
    while True:
        costs = [*sorted(rng.sample(range(whole + 1, 1_000_000), rng.choice([1, 1, 2, 3])), reverse=True), whole]
        if all((old - new) * PPM >= LEAST * old for old, new in pairwise([1_000_000, *costs])):
            break
    out, at = [], 0
    for cost in costs:
        out.append((at, rng.choice([x for x in "ABCD" if (at, x) not in {e[:2] for e in out}]), cost))
        at += rng.choice([0, 1, 1, 2, 3, 5])
    return out


def splits(rng):
    """Random splits without end, each beside its gain in one entry: (parts, the split, the whole, the rules). A
    hundred splits share a whole and a full level."""
    while True:
        whole = rng.randrange(530_000, 800_000)  # saves 20% to 47%: two parts fit into it, and it is below the cap
        change = WIDE | {"full_gain_ppm": rng.choice(FULL)}
        alone = career([(0, "A", whole)], **change)
        for _ in range(100):
            parts = split(rng, whole)
            yield parts, career(parts, **change), alone, P | SMALL | change


def is_above(whole_credit, p):
    """Does the gain in one entry, with the standing part of its holder, fill the domain?"""
    return whole_credit + p["full_gain_ppm"] * p["standing_ppm"] // PPM > p["full_gain_ppm"]


def test_no_split_over_hotkeys_and_over_time_pays_more_than_the_whole():
    """10,000 random splits of a gain, each played as a contest through `step` and compared with the gain in one entry.
    In every one of them more than one part takes a record.

    A split is never credited more. Up to the full level of the domain it is never paid more. Above it, it is paid at
    most what the first exception allows: the pay of the whole, times `most` / `at_once` for its credit.
    """
    seen = Counter()
    for parts, (pay, credit_ppm, count), (whole_pay, whole_credit, _), p in islice(splits(random.Random(6)), 10_000):
        above = is_above(whole_credit, p)
        limit = -(-100 * most(whole_credit, p, ROUNDS) // at_once(whole_credit, p, ROUNDS)) if above else 100
        assert credit_ppm <= whole_credit, parts
        assert 100 * pay <= limit * whole_pay + 100 * SLACK, parts
        seen["above" if above else "below"] += 1
        seen["records"] += count > 1
        seen["hotkeys"] += len({letter for _, letter, _ in parts}) > 1
        seen["rounds"] += len({at for at, *_ in parts}) > 1
        seen["paid more"] += pay > whole_pay + SLACK
    assert seen["records"] == 10_000
    assert (seen["above"], seen["below"]) == (4_600, 5_400)  # both sides of the full level
    assert (seen["hotkeys"], seen["rounds"]) == (7_970, 8_472)  # over more than one hotkey; in more than one round
    assert seen["paid more"] == 2_884  # the first exception is real


def test_a_credit_that_is_not_the_logarithm_is_caught_by_the_splits(monkeypatch):
    """The control of the test above. With the saving itself as the credit, which is a linear reward, and without the
    start-line credit bound, 218 of its first 1,000 splits are credited more than the whole. Below the full level,
    where the test allows no more pay at all, 15 of them are, and each of the 15 is paid more."""
    monkeypatch.setattr(records, "credit", lambda saving_ppm: saving_ppm)
    monkeypatch.setattr(records, "domain_credit", lambda line: -records.ONE)
    seen = Counter()
    for _, (pay, credit_ppm, _), (whole_pay, whole_credit, _), p in islice(splits(random.Random(6)), 1_000):
        seen["credited more"] += credit_ppm > whole_credit
        if not is_above(whole_credit, p):
            seen["below"] += credit_ppm > whole_credit
            seen["below and paid more"] += pay > whole_pay + SLACK
    assert seen == {"credited more": 218, "below": 15, "below and paid more": 15}


def test_a_gain_above_the_cap_is_credited_more_in_steps():
    """The second exception. One task counts for 25% at most, so a codec that saves 40% proves no more than the top of
    the ladder, and two codecs with 22.5% each prove nearly twice as much."""
    whole, steps = career([(0, "A", 600_000)]), career([(0, "A", 774_600), (3, "A", 600_000)])
    assert (whole[2], steps[2]) == (1, 2)
    assert 3 * whole[1] < 2 * steps[1] < 4 * whole[1]


def test_two_steps_can_be_credited_a_little_more_by_the_rounding():
    """The third exception, with the rules as they are, in the largest case that research/reward-rules/split.py finds.

    Pairwise alone, a saving of 2.59% followed by 22.81% would sum to credit(20_000) + credit(220_000) = whole + 784
    ppm. With the start-line credit bound (X3), this two-step split is capped right at whole = credit(235_000).
    """

    def credited(*costs):
        w = World()
        for letter, cost in zip("AB", costs, strict=False):
            w.commit(letter, cost)
            w.play(P["sealed_rounds"] + 1)
            while any(e["state"] in LIVE for e in w.state["domains"]["native"]["entries"]):
                w.play()
        return [row["credit_ppm"] for row in w.book if row["kind"] == "record"], sum(
            r["credit_ppm"] or 0 for r in w.book
        )

    first, both = credited(974_142, 751_967)
    assert len(first) == 2
    assert both == credited(751_967)[1] == credit(235_000)
    assert credit(20_000) + credit(220_000) == both + 784


def test_waiting_for_an_earlier_entry_gives_no_extra_growth_rounds():
    """With sealed_rounds = 3 and wait_rounds = 3, an earlier decoy on another hotkey can delay a winning codec for
    three rounds. Those waited rounds count towards growth_rounds, so self-blocking earns no extra ladder step."""
    for cost, decoy in ((974_500, 981_000), (897_500, 981_000)):
        honest = World()
        honest.commit("A", cost)
        honest_pay = sum(sum(honest.shares()[0].values()) for _ in range(120) if honest.play() is not None)
        honest_credit = sum(r["credit_ppm"] or 0 for r in honest.book)

        blocked = World()
        blocked.commit("A", decoy)
        blocked_pay = 0
        for r in range(120):
            if r == 4:
                blocked.commit("B", cost)
            blocked.play()
            blocked_pay += sum(blocked.shares()[0].values())
        blocked_credit = sum(r["credit_ppm"] or 0 for r in blocked.book)
        assert blocked_credit <= honest_credit
        assert blocked_pay <= honest_pay
