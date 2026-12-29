"""X3: what does a failed task mean?

uv run --with numpy python research/reward-rules/x3.py
"""

from itertools import pairwise
from multiprocessing import Pool

import numpy as np
from contest import (
    BASE,
    DAYS,
    DOMAINS,
    KEEP,
    PPM,
    SHARED,
    START,
    TASKS,
    TERM,
    Codec,
    P,
    Track,
    codec,
    fading,
    laws,
    noise,
    passes,
    steps,
)
from report import save, table

RUNS, SEED, SEALED, GROW, YEAR = 2_000, 20261228, P["sealed_rounds"], P["growth_rounds"], 365
RATES, GAIN, BETTER, SEASON = (0.001, 0.01, 0.05), 0.08, 0.03, P["season_rounds"]
NEW = 0.05  # the gain of a new holder, beside whom the codec that it beat fails
# What a failure means for a challenger and for a holder, the shortest rule first. "loss a" is also the yardstick: it
# pays exactly what a codec earns that sends the whole new file instead of failing.
RULES = ["loss a", "refuse d", "refuse a", "loss d", "refuse b", "loss b", "refuse c", "loss c"]


def failed(costs, r):
    return sum(c is None for c in costs[r])


def end_of(costs, at, holder, last):
    """Round in which a record that was taken in round `at` ends by a failure, or `last`."""
    bad = [r for r in range(at + 1, last) for _ in range(failed(costs, r))]
    if holder == "d":
        return min(bad, default=last)
    if holder == "c":
        return next((b for a, b in pairwise(bad) if b - a < 10), last)
    return last


def paid(new, costs, end, holder):
    """Pay in credit times rounds for the steps of one record. Under (b) a round with a failure is not paid."""
    total = sum(c * fading(end - r) for r, c in new)
    if holder == "b":
        total -= sum(c * KEEP ** (q - r) for r, c in new for q in range(r, end) if failed(costs, q))
    return total


def used(new, end):
    """The part of the credit that had faded when the record ended."""
    return round(sum(c * (1 - KEEP ** (end - r)) for r, c in new))


def career(entry, rule, again, tracks):
    """Pay over DAYS rounds. A miner without a record enters the same codec again when a season begins.

    `again` is "full" if a gain that was paid before is credited in full once more, or "rest" for what was not paid yet.
    `tracks` holds the evidence of this entry, which is the same under every rule.
    """
    challenger, holder = rule.split()
    total, spent, commit = 0.0, 0, 0
    while commit + SEALED < DAYS:
        found = passes(entry, commit, commit + SEALED, challenger == "refuse", tracks)
        commit += SEASON
        if found and found[1] < DAYS:
            track, at = found
            end = end_of(entry.costs, at, holder, DAYS)
            new = list(steps(track, at, min(at + GROW, end - 1), spent))
            total += paid(new, entry.costs, end, holder)
            spent += used(new, end) if again == "rest" else 0
            commit = max(commit, -(-end // SEASON) * SEASON)
    return total / PPM


def table_of(x, fails):
    entry = codec("failing", 0, x)
    entry.costs = [
        [None if f else c for c, f in zip(*row, strict=True)] for row in zip(entry.costs, fails, strict=True)
    ]
    return entry


def pay_cell(rng, domain, rate):
    totals = {(rule, again): 0.0 for rule in RULES for again in ("full", "rest")}
    length = DAYS + SEASON
    for x in noise(rng, laws()[f"{domain} x1"], SHARED[1], RUNS, length) + GAIN:
        entry, tracks = table_of(x, rng.random((length, TASKS)) < rate), {}
        for rule, again in totals:
            totals[rule, again] += career(entry, rule, again, tracks)
    return [{"rule": rule, "again": again, "pay": t / RUNS} for (rule, again), t in totals.items()]


def replace_cell(rng, domain, rate):
    """Median round in which a failing holder loses the record to a codec that is better by BETTER, or by a failure."""
    lost = {h: [] for h in "abcd"}
    length = 60
    for x in noise(rng, laws()[f"{domain} x1"], SHARED[1], RUNS // 4, length) + BETTER:
        costs = [[None if f else BASE for f in row] for row in (rng.random((length, TASKS)) < rate).tolist()]
        track = Track(codec("better", 0, x), Codec("failing", 0, costs), 0)
        beaten = next((r for r in range(SEALED, length) if track.proven(r)), length)
        for h, rounds in lost.items():
            rounds.append(min(beaten, end_of(costs, -1, h, length)) + 1)
    return [{"holder": h, "median": float(np.median(r))} for h, r in lost.items()]


def twice_cell(rng, domain, _):
    """Pay over a year of a record that fails every 30 rounds with the same codec waiting, against one that stays."""
    totals, length = {"stays": 0.0, "full": 0.0, "rest": 0.0}, YEAR + SEASON
    for x in noise(rng, laws()[f"{domain} x1"], SHARED[1], RUNS // 10, length) + GAIN:
        entry = codec("again", 0, x)
        for way in totals:
            spent, found = 0, passes(entry, 0, SEALED)
            while found and found[1] < YEAR:
                track, at = found
                end = YEAR if way == "stays" else min(at + 30, YEAR)
                new = list(steps(track, at, min(at + GROW, end - 1), spent))
                totals[way] += paid(new, entry.costs, end, "a")
                spent += used(new, end) if way == "rest" else 0
                # The author knows when it will fail, so the seal of the waiting entry is just over.
                found = passes(entry, end + 1 - SEALED, end + 1) if end < YEAR else None
    return [{"way": way, "pay": t / (RUNS // 10) / PPM} for way, t in totals.items()]


def beside_cell(rng, domain, rate):
    """Pay of a new holder when the codec that it beat fails tasks from the round after the record on.

    (p) The beaten codec ends, and the pay stops growing with the round before. (q) Each of these tasks is the largest
    loss for the new holder, which is what a failure of its own is, so the failures stand in its own table here.
    """
    totals, length = {"none": 0.0, "p": 0.0, "q": 0.0}, TERM + GROW + 1
    for x in noise(rng, laws()[f"{domain} x1"], SHARED[1], RUNS, length) + NEW:
        fails = rng.random((length, TASKS)) < rate
        found = passes(codec("new", 0, x), 0, SEALED)
        if not found:
            continue
        track, at = found
        fails[: at + 1] = False
        first = next((r for r in range(at + 1, length) if fails[r].any()), length)
        hurt, last = table_of(x, fails), at + GROW
        ways = {"none": (track, last), "p": (track, min(last, first - 1)), "q": (Track(hurt, START, 0), last)}
        for way, (evidence, until) in ways.items():
            totals[way] += paid(list(steps(evidence, at, until)), hurt.costs, DAYS, "a")
    return [{"way": way, "pay": t / RUNS / PPM} for way, t in totals.items()]


KINDS = {"pay": pay_cell, "replace": replace_cell, "twice": twice_cell, "beside": beside_cell}


def cell(job):
    seed, kind, domain, rate = job
    return [
        {"kind": kind, "domain": domain, "rate": rate, **r}
        for r in KINDS[kind](np.random.default_rng([SEED, seed]), domain, rate)
    ]


def ratios(rows):
    """{(domain, rate, rule, again): pay divided by that of a codec that sends the whole file instead of failing}"""
    pays = {(r["domain"], r["rate"], r["rule"], r["again"]): r["pay"] for r in rows if r["kind"] == "pay"}
    return {(d, f, rule, a): v / pays[d, f, "loss a", a] for (d, f, rule, a), v in pays.items()}


def main():
    cells = [("pay", d, f) for d in DOMAINS for f in RATES] + [
        ("replace", d, f) for d in DOMAINS for f in (0.0, *RATES)
    ]
    cells += [("twice", d, 0.0) for d in DOMAINS] + [("beside", d, f) for d in DOMAINS for f in RATES]
    with Pool(3) as pool:
        rows = [r for part in pool.imap(cell, [(i, *c) for i, c in enumerate(cells)]) for r in part]
    ratio = ratios(rows)
    twice = {(r["domain"], r["way"]): r["pay"] for r in rows if r["kind"] == "twice"}
    pays_twice = {w: [twice[d, w] / twice[d, "stays"] for d in DOMAINS] for w in ("full", "rest")}
    again = "full" if max(pays_twice["full"]) <= 1 else "rest"
    worst = {rule: max(ratio[d, 0.01, rule, again] for d in DOMAINS) for rule in RULES}
    beside = {(r["domain"], r["rate"], r["way"]): r["pay"] for r in rows if r["kind"] == "beside"}
    left = {(d, f, w): beside[d, f, w] / beside[d, f, "none"] for d in DOMAINS for f in RATES for w in "pq"}
    choice = {
        "again": again,
        "worst_ratio_at_1_percent": worst,
        "chosen": next((r for r in RULES if worst[r] < 0.25), None),
        "left_at_the_lowest_rate": {w: sum(left[d, RATES[0], w] for d in DOMAINS) for w in "pq"},
    }
    choice["beaten"] = max("pq", key=choice["left_at_the_lowest_rate"].get)
    save("x3", {"runs": RUNS, "choice": choice, "pays_twice": pays_twice, "cells": rows})
    for a in ("full", "rest"):
        table(
            f"Pay of a failing codec against one that sends the whole file in doubt; a second proof is credited: {a}",
            ["Domain", "Fails", *RULES],
            [[d, f"{f:.1%}", *(f"{ratio[d, f, rule, a]:.0%}" for rule in RULES)] for d in DOMAINS for f in RATES],
        )
    table(
        "Median round in which a failing holder loses the record to a codec that is 3% better",
        ["Domain", "Fails", *"abcd"],
        [
            [
                d,
                f"{f:.1%}",
                *(f"{r['median']:.0f}" for r in rows if (r["kind"], r["domain"], r["rate"]) == ("replace", d, f)),
            ]
            for d in DOMAINS
            for f in (0.0, *RATES)
        ],
    )
    table(
        "Pay of a new holder with 5% when the codec that it beat fails, against none failing: (p) it ends, (q) a loss",
        ["Domain", "Fails", "p", "q"],
        [[d, f"{f:.1%}", *(f"{left[d, f, w]:.0%}" for w in "pq")] for d in DOMAINS for f in RATES],
    )
    print(
        "\nPay over a year of a miner who lets the record fail every 30 rounds, against one who keeps it:", pays_twice
    )
    print(choice)


if __name__ == "__main__":
    main()
