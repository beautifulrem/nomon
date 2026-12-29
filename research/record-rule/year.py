"""WP-53. Replay the X3 harness on calendar days, with the noise of X15."""

import sys
from collections import Counter
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(HERE.parent.parent))

from spec import records
from spec.params import PPM, domains
from spec.rewards import domain_shares
from spec.weights import weights
from tests.world import P, World, key

BASE = domains()
YEAR, SEED = 365, 20270112
# A synthetic 28-day cycle with 11 indexes, gaps of two to four days (engine.md, Android).
INDEXES = {day for day in range(YEAR) if day % 28 in (0, 2, 5, 7, 10, 12, 16, 18, 21, 23, 26)}
BURN = "burn"
GAINS = [(30, 2), (130, 5), (265, 10)]


class Year(World):
    """Keep the real record book, including failed jobs and sealed rounds, for a payment replay."""

    def __init__(self, domains="naw", **change):
        super().__init__(domains=domains, start=PPM, tasks=P["tasks_per_round"], **change)
        self.p = self.rules[self.version]
        self.active, self.paid = Counter(), Counter()
        self.history, self.first, self.names = [], {}, {}
        self.truth = {e: 0 for e in self.cost}
        self.false = Counter()
        self.false_seasons = set()
        self.null_seasons = set()

    def send(self, name, cost, domains="n", gain=0, **more):
        self.names[key(name)] = name
        entry = self.commit(name, cost, domains, **more)
        self.truth[entry] = gain
        return entry

    def until(self, end):
        # Answer a job when step asks for it. Replaying all the earlier bets for each
        # batch of six jobs dominates the cost of opening 128 entries at once.
        run = self.run

        class OnDemand(records._Round):
            def result(self, name, codec, number, index, rival=None):
                k = name, codec, number, index
                if super().result(*k, rival) is None:
                    job = dict(zip(("domain", "entry", "round", "index"), k, strict=True))
                    row = run(job | self.asked[k])
                    self.results[k] = row
                    self.facts["results"].append(row)
                return self.results[k]

        with patch.object(records, "_Round", OnDemand):
            while self.round < end:
                self.quiet = {"android"} if self.round not in INDEXES else set()
                self.active.update(self.start.keys() - self.quiet)
                self.close(self.facts())
                self.settle(self.round - 1)

    def count_trials(self, d, state, day):
        # The entry is charged at opening. Its proof can come in a later season.
        self.null_seasons.update((d, e["season"]) for e in state["entries"] if self.truth[e["entry"]] == 0)
        line = state["line"]
        new_record = line[-1]["gains"] and line[-1]["gains"][0][0] == day
        if new_record and self.truth[line[-1]["entry"]] <= self.truth[line[-2]["entry"]]:
            self.false[d] += 1
            charged = next(e["season"] for e in state["entries"] if e["entry"] == line[-1]["entry"])
            self.false_seasons.add((d, charged))

    def settle(self, day):
        daily = {}
        for d, state in self.state["domains"].items():
            self.count_trials(d, state, day)
            line = state["line"]
            paid, vacant = domain_shares(line, self.book, d, day, d not in self.quiet, self.p)
            assert sum(paid.values()) + vacant == PPM
            daily[d] = paid
        self.history.append(daily)
        got = self.money(daily)
        for domain, paid in daily.items():
            for hotkey in paid:
                name = self.names[hotkey]
                if got[name]:
                    self.first.setdefault((name, domain), day + 1)
        self.paid.update(got)

    def money(self, daily, claims=None):
        registered = (self.names.keys() - self.gone) | {BURN}
        a, b = weights(daily, BASE, claims or {}, registered, BURN, self.p)
        assert sum(a.values()) == sum(b.values()) == PPM
        pool = self.p["steer_pool_ppm"]
        paid = Counter()
        for h in (a.keys() | b.keys()) - {BURN}:
            paid[self.names[h]] = (a.get(h, 0) * (PPM - pool) + b.get(h, 0) * pool) // PPM
        paid[BURN] = PPM - paid.total()
        return paid

    def recipients(self):
        return ", ".join(f"{n} {self.paid[n]}" for n in sorted(self.names.values()) if self.paid[n]) or "none"


def sample(seed, gain, shared=0.03):
    """From X15, converted once from statistical draws to integer byte costs per task."""
    import numpy as np
    from bets import laws, noise

    rng = np.random.default_rng([SEED, seed])
    data = laws()
    values = {}
    for domain in BASE:
        x = noise(rng, data[f"{domain} x1"], shared, 1, YEAR)[0]
        values[domain] = (PPM - gain - (x * PPM).round().astype(int)).tolist()
    return lambda d, day, i: values[d][day][i]


def pressure(entries, shared):
    """One full season's budget of worthless entries per domain. Real miners then build on public releases."""
    w = Year()
    for i in range(entries):
        w.send(f"null{i}", sample(i, 0, shared), "naw")
    w.until(P["season_rounds"])
    assert all(state["charged"]["0"] == entries for state in w.state["domains"].values())
    for day, percent in GAINS:
        w.until(day)
        gain = percent * 10_000
        draw = sample(1000 + percent, gain)
        for d in BASE:
            holder = w.line(d)[-1]
            before = w.cost[holder]
            total = PPM - (PPM - w.truth[holder]) * (PPM - gain) // PPM
            w.send(f"g{percent}-{d}", relative(before, draw), d[0], total)
    w.until(YEAR)
    return w


def relative(before, draw):
    return lambda d, r, i: before(d, r, i) * draw(d, r, i) // PPM


def field(miners, progress):
    """A common research path with evenly spaced public steps. All other miners try a zero-gain idea."""
    w = Year()
    steps = progress // 5
    for i in range(1, miners):
        w.send(f"m{i}", sample(2000 + i, 0), "naw")
    for step in range(steps):
        w.until(step * YEAR // steps)
        total = (step + 1) * 50_000
        miner = 1 + (step - 1) % (miners - 1) if step else 0
        w.send(f"m{miner}", sample(3000 + step, total), "naw", total)
    w.until(YEAR)
    return w


def years():
    from bets import table

    rows = []
    for n in (2, 5, 20):
        for progress in (5, 10, 20, 50):
            w = field(n, progress)
            rows.append(
                [
                    str(n),
                    f"{progress}%",
                    w.recipients(),
                    str(w.paid["m0"] - 100_000),
                    f"{w.paid[BURN] / (YEAR * PPM):.4%}",
                    str(w.false.total()),
                ]
            )
    table("## Small fields, 100000 per miner in costs", ["Miners", "Gain", "Gross", "m0 net", "Burned", "False"], rows)
    rows, times = [], []
    for n, common in [(1, 3), (10, 3), (100, 3), (P["max_entries"], 3), (P["max_entries"], 30)]:
        w = pressure(n, common / 100)
        affected = len(w.false_seasons & w.null_seasons)
        seasons = len(w.null_seasons)
        rows.append(
            [
                str(n),
                f"{common}%",
                w.recipients(),
                f"{w.paid[BURN] / (YEAR * PPM):.4%}",
                str(w.false.total()),
                f"{affected}/{seasons} ({affected / seasons:.1%})",
            ]
        )
        for d in BASE:
            delays = []
            for day, gain in GAINS:
                paid = w.first.get((f"g{gain}-{d}", d))
                delays.append(str(paid - day) if paid else "unpaid")
            times.append([str(n), f"{common}%", d, str(w.active[d]), str(w.false[d]), *delays])
    table(
        "## Year under pressure",
        ["Null entries per domain", "Shared", "Gross", "Burned", "False", "Affected null-entry domain-seasons"],
        rows,
    )
    table(
        "## Calendar days until first pay", ["Entries", "Shared", "Domain", "Active", "False", "2%", "5%", "10%"], times
    )


if __name__ == "__main__":
    years()
