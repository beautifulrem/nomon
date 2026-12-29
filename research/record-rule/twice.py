"""X3, added on 2026-12-25: what does a miner earn in a year who lets its record fail, or get worse, on purpose?

One miner alone, played through `needed`, `step` and `shares` of spec/ with the rules of rules.toml. It has one gain and
sends it in four ways:

keep   one codec that holds the record for the whole year
fail   the record fails every so many rounds, and the same codec is committed so that its seal is just over then
weak   the same, but a weaker codec takes the record first, and the good one beats it
worse  the record never fails, but sends the whole new file from then on, and the same codec follows it

Writes twice.json, or the file that is named. Usage, from the root of the repository:

    uv run --locked --with numpy python research/record-rule/twice.py [name]
"""

import hashlib
import json
import math
import sys
from itertools import cycle
from multiprocessing import Pool

import numpy as np
from bets import HERE, ROOT, RULES, SHARED, TASKS, TEXT, P, laws, noise, table

from spec.formats import digest
from tests.world import World

RUNS, SEED, DAYS, SEAL = 50, 20270101, 365, P["sealed_rounds"]
START, WHOLE = 10**6, 4 * 10**6  # what the start line costs, and a whole file: any loss above the cap counts the same
WAYS, PERIODS, PERIOD = ("keep", "fail", "weak", "worse"), (30, 60, 90), 45
EXACT = {0.10: (0.04, 0.05), 0.20: (0.04, 0.05)}  # gain: the weaker codecs that are tried before it
NOISY = {0.08: 0.035, 0.10: 0.04, 0.20: 0.05}
LEAST = {"native": 0.045, "android": 0.0, "weights": 0.0}  # a weaker codec has to pass within a term


class Miner:
    """Before each round it may commit a codec, and decide from which round on the codecs that it has sent turn bad."""

    def __init__(self, way, good, weak, period):
        self.w, self.period, self.keeps = World(), period, way == "keep"
        self.sends = [weak, good] if way == "weak" else [good]
        self.bad = WHOLE if way == "worse" else "X_HASH"
        # A line fails from its end, one codec in a round; the next cycle opens when the start line is to beat again. A
        # codec that turns worse is still the one to beat, and what follows it wants no task from before that.
        self.ahead = 0 if way == "worse" else SEAL - len(self.sends)
        self.at, self.sent, self.falls, self.turned = 0, None, None, {}
        self.letters = cycle("ABCD")

    def commit(self):
        costs, me = self.sends[self.at], len(self.w.bundles)
        self.sent = self.w.commit(
            next(self.letters), lambda _, r, i: self.bad if r >= self.turned.get(me, DAYS) else costs[r][i]
        )

    def move(self):
        now = self.w.round
        if not now or (self.w.line()[-1] != self.sent and now > self.opens() and not self.w.entry(self.sent)):
            self.commit()  # the first one, or once more if the term ended without a proof
        elif self.w.line()[-1] == self.sent and self.at + 1 < len(self.sends):
            self.at += 1
            self.commit()
        elif self.w.line()[-1] == self.sent and not self.keeps:
            self.falls = self.falls or now + self.period
            if now == self.falls - self.ahead:
                self.turned |= dict.fromkeys(range(len(self.w.bundles)), self.falls)
                self.at, self.falls = 0, None
                self.commit()

    def opens(self):
        return self.w.bundles[-1]["cutoff_round"] + SEAL

    def year(self):
        """(days of the full pay of the domain, credit in the record book, records)"""
        pay = 0
        for _ in range(DAYS):
            self.move()
            self.w.play()
            pay += sum(self.w.shares()[0].values())
        credit = sum(row["credit_ppm"] or 0 for row in self.w.book)
        return pay / 1e6, credit, sum(row["kind"] == "record" for row in self.w.book)


def costs(savings, base=START):
    return np.maximum(1, base * (1 - savings)).round().astype(int)


def exact(job):
    gain, way, weak, period = job
    good, weaker = (costs(np.full((DAYS, TASKS), x)).tolist() for x in (gain, weak or 0))
    pay, credit, records = Miner(way, good, weaker, period).year()
    return {"gain": gain, "way": way, "weak": weak, "period": period, "pay": pay, "credit": credit, "records": records}


def noisy(job):
    """The good codec is built on the weaker one and has a quarter of the noise against it, as X4 assumes for slices."""
    seed, domain, gain, run = job
    weak, law = max(NOISY[gain], LEAST[domain]), laws()[f"{domain} x1"]
    rng = np.random.default_rng([SEED, seed, run])
    first, second = noise(rng, law, SHARED[1], 2, DAYS)
    weaker = costs(first + weak)
    good = costs(second / 4 + 1 - (1 - gain) / (1 - weak), weaker).tolist()
    ways = {way: Miner(way, good, weaker.tolist(), PERIOD).year() for way in WAYS}
    return {"domain": domain, "gain": gain, "weak": weak, "ways": ways}


def ratio(a, b):
    """Mean of a divided by mean of b, with its 95% interval."""
    a, b = np.array(a), np.array(b)
    r = a.mean() / b.mean()
    wide = 1.96 * (a - r * b).std(ddof=1) / math.sqrt(len(a)) / b.mean()
    return [r, r - wide, r + wide]


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "twice"
    code = hashlib.sha256((ROOT / "spec" / "records.py").read_bytes()).hexdigest()  # two files differ in this alone
    alone = [(gain, "keep", None, None) for gain in EXACT]
    alone += [(gain, way, None, n) for gain in EXACT for way in ("fail", "worse") for n in PERIODS]
    alone += [(gain, "weak", weak, n) for gain, weaker in EXACT.items() for weak in weaker for n in PERIODS]
    cells = [(domain, gain) for domain in LEAST for gain in NOISY]
    with Pool(3) as pool:
        alone = pool.map(exact, alone, 1)
        runs = pool.map(noisy, [(i, *cell, run) for i, cell in enumerate(cells) for run in range(RUNS)], 1)
    kept = {row["gain"]: row["pay"] for row in alone if row["way"] == "keep"}
    alone = [row | {"times": row["pay"] / kept[row["gain"]]} for row in alone]
    noise_rows = []
    for domain, gain in cells:
        mine = [run["ways"] for run in runs if (run["domain"], run["gain"]) == (domain, gain)]
        pays = {way: [run[way][0] for run in mine] for way in WAYS}
        noise_rows.append(
            {"domain": domain, "gain": gain, "weak": max(NOISY[gain], LEAST[domain])}
            | {"pay": pays, "records": {way: sum(run[way][2] for run in mine) / RUNS for way in WAYS}}
            | {"times": {way: ratio(pays[way], pays["keep"]) for way in WAYS[1:]}}
        )
    result = {"rules": {"version": RULES["meta"]["version"], "sha256": digest("rules", TEXT)}, "records_py": code}
    result |= {"runs": RUNS, "seed": SEED, "period": PERIOD, "exact": alone, "noise": noise_rows}
    (HERE / f"{name}.json").write_text(json.dumps(result) + "\n")
    table(
        "Pay of a year, the same saving on every task, against the miner who keeps the record",
        ["Gain", "Way", "Weaker codec", "Every", "Days of full pay", "Times", "Records"],
        [
            [f"{r['gain']:.0%}", r["way"], f"{r['weak'] or 0:.0%}", str(r["period"] or "-"), f"{r['pay']:.1f}"]
            + [f"{r['times']:.2f}", str(r["records"])]
            for r in alone
        ],
    )
    table(
        f"The same with the measured noise, every {PERIOD} rounds, {RUNS} runs: times, with the 95% interval",
        ["Domain", "Gain", "Weaker codec", *WAYS[1:]],
        [
            [r["domain"], f"{r['gain']:.0%}", f"{r['weak']:.1%}"]
            + ["{:.2f} ({:.2f} to {:.2f})".format(*r["times"][way]) for way in WAYS[1:]]
            for r in noise_rows
        ],
    )
    print(f"\nrules: {json.dumps(result['rules'])}, records.py: {code}")


if __name__ == "__main__":
    main()
