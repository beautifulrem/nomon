"""One domain of the contest, played with the functions of spec/ and the options that X1 to X4 compare.

A codec is a table of costs, [round][task]; None is a failed task. Its savings are drawn against the start line, which
costs BASE everywhere, with the noise of research/record-rule/noise.json.
"""

import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent.parent), str(HERE.parent / "record-rule")]

from bets import laws, lower, noise, table  # noqa: F401  (the experiments take them from here)

from spec.params import PPM, load
from spec.records import ONE, Evidence, capped_saving, goal, threshold  # noqa: F401  (X2 compares with `threshold`)
from spec.rewards import credit

P = load("mainnet")
FIRST, TERM, TASKS = goal(P, 1), P["term_rounds"], P["tasks_per_round"]
SCREEN, FLOOR = P["screen_tasks"], P["screen_wealth_ppm"]
DOMAINS, SHARED = ("native", "android", "weights"), (0.0, 0.03, 0.3)
BASE, ROUNDS, DAYS = 10**9, 64, 90
LADDER = range(P["margin_ppm"], P["cap_ppm"], P["ladder_step_ppm"])
KEEP = P["decay_ppb"] / 1e9


@dataclass(eq=False)
class Codec:
    name: str
    commit: int
    costs: list
    queued: bool = False  # it read the leader's code, but both had to wait and start together


def codec(name, commit, savings):
    """`savings` is an array [rounds, tasks] against the start line."""
    return Codec(name, commit, (BASE * (1 - savings)).round().astype(int).tolist())


START = Codec("start", 0, [[BASE] * TASKS] * 600)


def saving(own, other):
    """A failed task of a challenger is the largest loss. One of the holder counts as the whole new file."""
    if own is None:
        return -P["cap_ppm"]
    return P["cap_ppm"] if other is None else capped_saving(other, own, P["cap_ppm"])


class Track:
    """Evidence of one codec against another from round `first` on. `need` is the wealth that this test asks.

    The rule needs 48 margins on every task. Here each margin is worked out with the same functions, but only as far
    as somebody asks for it, which gives the same answers in a tenth of the time.
    """

    def __init__(self, codec, rival, first, screened=True, need=FIRST):
        self.codec, self.rival, self.first, self.screened, self.need = codec, rival, first, screened, need
        self.savings, self.ends, self.present, self.cut = [], [], [], []
        self.margins = {}

    def _margin(self, m):
        """[evidence for the one margin m, tasks counted so far, number of tasks after which it was proven]"""
        if m not in self.margins:
            wealth = {(m, b): ONE for b in P["bets"]}
            self.margins[m] = [Evidence(P["cap_ppm"], (m,), tuple(P["bets"]), wealth, {m: ONE}), 0, None]
        return self.margins[m]

    def _advance(self, m, count):
        entry = self._margin(m)
        ev = entry[0]
        while entry[1] < count and entry[2] is None:
            ev.add(self.savings[entry[1]])
            entry[1] += 1
            if ev.proven_ppm(self.need):
                entry[2] = entry[1]
        return entry[2]

    def _extend(self, r):
        """Count the tasks up to round r. Screening looks at the present wealth, until the lowest margin is proven."""
        low = P["margin_ppm"]
        ev = self._margin(low)[0]
        while self.first + len(self.ends) <= r:
            at = self.first + len(self.ends)
            cut = False
            for t, (own, other) in enumerate(zip(self.codec.costs[at], self.rival.costs[at], strict=True)):
                if t == SCREEN and self.screened and self.margins[low][2] is None:
                    cut = wealth(ev, low) * PPM < ONE * FLOOR
                    if cut:
                        break
                self.savings.append(saving(own, other))
                self._advance(low, len(self.savings))
            self.ends.append(len(self.savings))
            self.present.append(wealth(ev, low))
            self.cut.append(cut)

    def proven(self, r):
        """The gain in ppm that is proven after round r."""
        self._extend(r)
        best = 0
        for m in LADDER:
            hit = self._advance(m, self.ends[r - self.first])
            if hit is None or hit > self.ends[r - self.first]:
                break
            best = m
        return best

    def racing(self, r):
        """Is the present evidence not below what it started with?"""
        self._extend(r)
        return self.present[r - self.first] >= ONE

    def skipped(self, r):
        """Did screening stop round r after its first tasks?"""
        self._extend(r)
        return self.cut[r - self.first]


def wealth(ev, m):
    return sum(ev.wealth[m, b] for b in ev.bets) // len(ev.bets)


@dataclass(frozen=True)
class Rule:
    """An option of X2: rounds under seal, an evidence for every pair of entries, rounds that a change waits.

    With `readable`, an entry waits only for those that were open when it was committed. With `split`, a holder is paid
    only for what it proves above the entries that were committed before it.
    """

    sealed: int
    pairs: bool
    wait: int
    readable: bool = False
    split: bool = False


OPTIONS = {
    "a": Rule(0, False, 0),
    "b": Rule(0, True, 0),
    "d": Rule(3, False, 0),
    "e": Rule(3, True, 0),
    "f": Rule(3, False, 3),
    "g": Rule(3, False, 3, True),
    "g4": Rule(4, False, 3, True),
    "g5": Rule(5, False, 3, True),
    "c": Rule(0, False, 0, split=True),
}
SIMPLEST_FIRST = ["a", "d", "f", "g", "g4", "g5", "b", "e", "c"]


class Above:
    """What (c) pays a holder for: the smaller of what it has proven against the old holder and against each entry
    that was committed before it, while that entry is in its term, and for good if it passes there."""

    def __init__(self, own, earlier):
        self.own, self.earlier = own, earlier  # earlier: [(evidence against it, its own evidence, its last round)]

    def proven(self, r):
        counted = [pair for pair, track, last in self.earlier if r <= last or track.proven(last)]
        return min(t.proven(r) for t in (self.own, *counted))


class Contest:
    """Entries come in the order of their commitment. `records` lists (round, codec, evidence against the one it beat).

    An entry runs as (evidence, round in which this test began, number of the test). Under (c), `beside` holds those
    that go on against the old holder, and `second` what they are paid for: (round, codec, evidence).
    """

    def __init__(self, rule, tracks):
        self.rule, self.tracks, self.records = rule, tracks, []
        self.holder, self.running, self.since = START, {}, None
        self.beside, self.second = {}, []

    def enter(self, c):
        self.running[c] = (self.track(c, self.holder, c.commit), c.commit, 1)

    def play(self, r):
        for c, (t, begun) in list(self.beside.items()):
            if t.proven(r):
                self.second.append((r, c, t))
            if t.proven(r) or r - begun >= TERM - 1:
                del self.beside[c]
        winner = self.by_pairs(r) if self.rule.pairs else self.by_order(r)
        if winner:
            self.change(r, winner)
        else:
            self.running = {c: v for c, v in self.running.items() if v[0].proven(r) or r - v[1] < TERM - 1}
        return winner

    def track(self, c, rival, first, screened=True, test=1):
        """The same evidence serves every option that asks for it."""
        key = c.name, rival.name, first, screened, test
        if key not in self.tracks:
            self.tracks[key] = Track(c, rival, first, screened, goal(P, test))
        return self.tracks[key]

    def pair(self, c, other):
        return self.track(c, other, max(c.commit, other.commit), screened=False)

    def by_order(self, r):
        """(a), (c), (d), (f), (g): the earliest commitment among those that have passed, after a wait for earlier
        ones."""
        racing = []
        for c, (t, *_) in self.running.items():
            if t.proven(r):
                self.since = r if self.since is None else self.since
                waits = [e for e in racing if not self.rule.readable or self.read(c, e)]
                return c if not waits or r - self.since >= self.rule.wait else None
            if t.racing(r):
                racing.append(c)
        return None

    def read(self, c, earlier):
        """Can the author of c have read the earlier entry on chain before the commitment?"""
        return c.queued or earlier.commit + self.rule.sealed < c.commit

    def by_pairs(self, r):
        """(b), (e): whoever has beaten the holder and all earlier entries that are still in the race."""
        earlier = []
        for c, (t, *_) in self.running.items():
            if t.proven(r) and all(self.pair(c, e).proven(r) for e in earlier):
                return c
            if not t.skipped(r):
                earlier.append(c)
        return None

    def change(self, r, winner):
        """Whoever starts again against the new holder does so in its next test, which asks twice as much."""
        names = list(self.running)
        earlier = names[: names.index(winner)] if self.rule.split else []
        track = self.running.pop(winner)[0]
        if earlier:
            moved = {c: self.running.pop(c)[:2] for c in earlier}
            track = Above(track, [(self.pair(winner, c), t, begun + TERM - 1) for c, (t, begun) in moved.items()])
            self.beside |= {c: v for c, v in moved.items() if r - v[1] < TERM - 1}  # the others end with this round
        self.records.append((r, winner, track))
        self.holder, self.since = winner, None
        if self.rule.pairs:
            self.running = {c: (self.pair(c, winner), b, n) for c, (_, b, n) in self.running.items()}
        else:
            self.running = {
                c: (self.track(c, winner, r + 1, test=n + 1), r + 1, n + 1) for c, (*_, n) in self.running.items()
            }


def play(codecs, rule, tracks):
    """A contest over ROUNDS rounds."""
    contest = Contest(rule, tracks)
    for r in range(ROUNDS):
        for c in codecs:
            if c.commit + rule.sealed == r:
                contest.enter(c)
        contest.play(r)
    return contest


def passes(entry, commit, opens, refuse=False, tracks=None):
    """(evidence, round) in which an entry without rivals takes the record, or None.

    With `refuse`, its first failed task ends it. `tracks` keeps the evidence of one entry by the round of its
    commitment, for a caller that asks about the same entry under several rules.
    """
    track, clean = Track(entry, START, commit), True
    if tracks is not None:
        track = tracks.setdefault(commit, track)
    for r in range(commit, commit + TERM):
        proven = track.proven(r)
        clean &= None not in entry.costs[r][: SCREEN if track.skipped(r) else None]
        if refuse and not clean:
            return None
        if proven and r >= opens:
            return track, r
    return None


def fading(n):
    """Pay of one unit of credit over n rounds."""
    return (1 - KEEP**n) / (1 - KEEP) if n > 0 else 0.0


def steps(track, first, last, spent=0):
    """The new credit in each round from `first` to `last`, as the proven gain grows: (round, credit).

    `spent` is what was paid before for a gain over the same codec.
    """
    had = 0
    for r in range(first, last + 1):
        now = max(0, credit(track.proven(r)) - spent)
        if now > had:
            yield r, now - had
            had = now


def pay(contest, grow):
    """{name: pay over DAYS rounds, in units of one round of full credit}; a proven gain grows for `grow` rounds, or
    until the next record."""
    out, records = {}, contest.records
    ends = [r for r, *_ in records[1:]] + [ROUNDS - 1] * (bool(records) + len(contest.second))
    for (r, c, track), end in zip([*records, *contest.second], ends, strict=True):
        got = sum(new * fading(DAYS - at) for at, new in steps(track, r, min(r + grow, end)))
        out[c.name] = out.get(c.name, 0) + got / PPM
    return out
