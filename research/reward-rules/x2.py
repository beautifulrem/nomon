"""X2: who is paid when entries overlap?

uv run --with numpy python research/reward-rules/x2.py [seed]

Without a seed it draws the random numbers of the runs that chose, and writes x2.json. With another seed it is a run
that confirms, and writes x2-<seed>.json.
"""

import sys
from multiprocessing import Pool

import numpy as np
from contest import (
    DOMAINS,
    OPTIONS,
    ROUNDS,
    SHARED,
    SIMPLEST_FIRST,
    START,
    TASKS,
    TERM,
    P,
    Track,
    codec,
    goal,
    laws,
    noise,
    pay,
    play,
    threshold,
)
from report import save, table

RUNS, CHOSE, GROW = 2_000, 20261229, P["growth_rounds"]  # GROW is what X1 chose
SEED = int(sys.argv[1]) if sys.argv[1:] else CHOSE
EXTRA, LATE, LATER = (0.0, 0.01, 0.02), (1, 2), (0, 1, 3, 5)
BLOCKERS = ("copy", "equal", "better")


def draw(rng, domain, shared):
    return noise(rng, laws()[f"{domain} x1"], shared, RUNS, ROUNDS)


def follower(rng, domain, shared, gain):
    """Pay of a leader and of one who copies it and adds something, by option, extra gain and moment."""
    total = {}
    for x in draw(rng, domain, shared) + gain:
        tracks, leader = {}, codec("leader", 0, x)
        for extra in EXTRA:
            copy = codec(f"copy {extra}", 0, x + extra)
            for o, rule in OPTIONS.items():
                # After the code is public; or, learned outside the chain, with the leader or a round later; or after both
                # had to wait in the queue.
                moments = [(f"+{k}", rule.sealed + k) for k in LATE]
                for when, commit in [*moments, ("same round", 0), ("one later", 1), ("queued", 0)]:
                    copy.commit, copy.queued = commit, when == "queued"
                    race = play([leader, copy], rule, tracks)
                    got = pay(race, GROW)
                    row = total.setdefault((o, f"{extra:.0%}", when), [0.0, 0.0, 0])
                    row[0] += got.get("leader", 0)
                    row[1] += got.get(copy.name, 0)
                    row[2] += bool(race.records) and race.records[0][1] is copy
    return [
        {"option": o, "extra": e, "when": w, "leader": a, "follower": b, "first": n}
        for (o, e, w), (a, b, n) in total.items()
    ]


def taken(race, name):
    """Round in which this codec takes the record, or ROUNDS."""
    return next((r for r, c, _ in race.records if c.name == name), ROUNDS)


def blocker(rng, domain, shared, _):
    """How long does an early entry without a gain hold up an honest one with 5%?"""
    waits = {(o, b): [] for o in OPTIONS for b in BLOCKERS}
    lucky = dict.fromkeys(waits, 0)
    for x, y in zip(draw(rng, domain, shared) + 0.05, draw(rng, domain, shared), strict=True):
        tracks, honest = {}, codec("honest", 0, x)
        early = {"copy": y * 0, "equal": y, "better": y * 0 + 0.02}
        for o, rule in OPTIONS.items():
            alone = taken(play([honest], rule, tracks), "honest")
            for b in BLOCKERS:
                race = play([codec(b, 0, early[b]), honest], rule, tracks)
                if taken(race, b) < taken(race, "honest"):
                    lucky[o, b] += 1
                elif alone < ROUNDS:
                    waits[o, b].append(taken(race, "honest") - alone)
    return [
        {
            "option": o,
            "blocker": b,
            "runs": len(w),
            "delayed": sum(d > 0 for d in w),
            "over_3": sum(d > 3 for d in w),
            "longest": max(w),
            "took_it": lucky[o, b],
        }
        for (o, b), w in waits.items()
    ]


def honest(rng, domain, shared, gain):
    """A later entry with a method of its own beside a leader with 5%: delay, and pay compared with being alone."""
    rows = {}
    for x, y in zip(draw(rng, domain, shared) + 0.05, draw(rng, domain, shared) + gain, strict=True):
        tracks, leader, own = {}, codec("leader", 0, x), codec("own", 0, y)
        for o, rule in OPTIONS.items():
            for late in LATER:
                own.commit = late
                alone, both = play([own], rule, tracks), play([leader, own], rule, tracks)
                row = rows.setdefault((o, late), {"delay": [], "pay": 0.0, "alone": 0.0, "leader": 0.0})
                got = pay(both, GROW)
                row["delay"].append(taken(both, "own") - taken(alone, "own"))
                row["pay"] += got.get("own", 0)
                row["leader"] += got.get("leader", 0)
                row["alone"] += pay(alone, GROW).get("own", 0)
    return [
        {"option": o, "late": late, **row, "delay": float(np.median(row["delay"]))} for (o, late), row in rows.items()
    ]


def budget(entries, seasons=200):
    """Share of new starts that find no test left, when every change asks for one per running entry (option i)."""
    rng, wait, asked = np.random.default_rng(SEED), 0, 0
    length, changes = P["season_rounds"], range(5, P["season_rounds"], 10)
    for _ in range(seasons):
        starts = np.sort(rng.integers(-length, length, 2 * entries))
        left = P["max_entries"] - entries
        for at in changes:
            running = int(((starts <= at) & (starts > at - TERM)).sum())
            asked += running
            wait += max(0, running - max(left, 0))
            left -= running
    return {"entries": entries, "new_starts_per_season": asked / seasons, "wait": wait / asked}


def halves(rng, domain, shared, gain):
    """Round of the first pass when the first test asks what (i) asks, and what (ii) asks."""
    first = {threshold(P): [], goal(P, 1): []}
    for x in draw(rng, domain, shared) + gain:
        entry = codec("entry", 0, x)
        for need, rounds in first.items():
            track = Track(entry, START, 0, need=need)
            rounds.append(next((r + 1 for r in range(3, TERM) if track.proven(r)), TERM + 1))
    return [{"needs": n, "median": float(np.median(f)), "in_term": sum(r <= TERM for r in f)} for n, f in first.items()]


KINDS = {"follower": follower, "blocker": blocker, "honest": honest, "halves": halves}


def cell(job):
    seed, kind, domain, shared, gain = job
    rows = KINDS[kind](np.random.default_rng([SEED, seed]), domain, shared, gain)
    print(kind, domain, shared, gain, "done", file=sys.stderr, flush=True)
    return [{"kind": kind, "domain": domain, "shared": shared, "gain": gain, **row} for row in rows]


def share(row):
    return row["follower"] / max(row["leader"] + row["follower"], 1e-9)


def fails(r, free):
    """What a row says against its option, by the selection rule for X2, or None."""
    where = f"{r['domain']} {r['shared']:.0%}"
    if r["kind"] == "follower" and r["gain"] == 0.05 and r["extra"] == "1%" and r["when"][0] == "+" and share(r) > 0.1:
        return f"follower {where} {r['when']}: {share(r):.1%}"
    if r["kind"] == "blocker" and r["blocker"] != "better" and r["over_3"]:
        return f"{r['blocker']} blocker {where}: {r['over_3']} runs"
    if (r["kind"], r["gain"]) == ("honest", 0.08) and r["late"] <= 3 and r["pay"] < 0.9 * free[r["domain"], r["late"]]:
        return f"honest {where}, {r['late']} later: {r['pay'] / free[r['domain'], r['late']]:.0%}"
    return None


def choose(rows):
    """The selection rule for X2."""
    free = {
        (r["domain"], r["late"]): r["pay"]
        for r in rows
        if r["kind"] == "honest" and (r["option"], r["gain"]) == ("d", 0.08)
    }
    against = {o: [why for r in rows if r.get("option") == o and (why := fails(r, free))] for o in OPTIONS}
    return {"against": against, "chosen": next((o for o in SIMPLEST_FIRST if not against[o]), None)}


def new_starts(rows, budgets):
    """(i) or (ii), by the selection rule for X2."""
    median = {(r["domain"], r["needs"]): r["median"] for r in rows if (r["kind"], r["gain"]) == ("halves", 0.05)}
    delay = {d: median[d, goal(P, 1)] - median[d, threshold(P)] for d in DOMAINS}
    wait = budgets[-1]["wait"]
    return {"wait_at_128": wait, "delay": delay, "chosen": "ii" if wait > 0.05 and max(delay.values()) <= 1 else "i"}


def main():
    cells = [("follower", d, s, 0.05) for d in DOMAINS for s in SHARED]
    cells += [("follower", d, SHARED[1], g) for d in DOMAINS for g in (0.03, 0.08, 0.15)]
    cells += [("blocker", d, s, 0.05) for d in DOMAINS for s in SHARED]
    cells += [("honest", d, SHARED[1], g) for d in DOMAINS for g in (0.05, 0.08)]
    cells += [("halves", d, SHARED[1], g) for d in DOMAINS for g in (0.03, 0.05, 0.08)]
    with Pool(3) as pool:
        rows = [r for part in pool.imap(cell, [(i, *c) for i, c in enumerate(cells)]) for r in part]
    budgets = [budget(n) for n in (20, 60, 128)]
    choice, starts = choose(rows), new_starts(rows, budgets)
    result = {"runs": RUNS, "seed": SEED, "tasks": TASKS, "grow": GROW, "choice": choice, "new_starts": starts}
    save("x2" if SEED == CHOSE else f"x2-{SEED}", result | {"budget": budgets, "cells": rows})
    report(rows, budgets)
    print(choice, starts, sep="\n")


def report(rows, budgets):
    def of(kind):
        return [r for r in rows if r["kind"] == kind]

    def grid(kind, keys, value):
        """One line per combination of `keys`, one column per option."""
        lines = {}
        for r in of(kind):
            lines.setdefault(tuple(f"{r[k]:.0%}" if k in ("shared", "gain") else str(r[k]) for k in keys), []).append(r)
        return [[*key, *(value(next(r for r in rs if r["option"] == o)) for o in OPTIONS)] for key, rs in lines.items()]

    keys = ["domain", "shared", "gain", "extra", "when"]
    table(
        "Share of the pay that goes to the follower",
        [*keys, *OPTIONS],
        grid("follower", keys, lambda r: f"{share(r):.1%}"),
    )
    table(
        "Runs in which the follower takes the record first",
        [*keys, *OPTIONS],
        grid("follower", keys, lambda r: str(r["first"])),
    )
    keys = ["domain", "shared", "blocker"]
    table(
        "Honest entry behind a blocker: runs delayed, by more than 3 rounds, longest; blocker took the record",
        [*keys, *OPTIONS],
        grid("blocker", keys, lambda r: f"{r['delayed']}, {r['over_3']}, {r['longest']}; {r['took_it']}"),
    )
    keys = ["domain", "gain", "late"]
    table(
        "Honest later entry beside a leader with 5%: median delay, pay compared with being alone, pay of the leader",
        [*keys, *OPTIONS],
        grid("honest", keys, lambda r: f"{r['delay']:.0f}, {r['pay'] / r['alone']:.0%}, {r['leader'] / RUNS:.2f}"),
    )
    table(
        "New starts that find no test left",
        ["Entries in a season", "New starts in a season", "Wait"],
        [[str(b["entries"]), f"{b['new_starts_per_season']:.0f}", f"{b['wait']:.0%}"] for b in budgets],
    )
    table(
        "First pass when the first test asks what (i) asks, and what (ii) asks",
        ["Domain", "True gain", "Asks", "Median round", "Within the term"],
        [
            [r["domain"], f"{r['gain']:.0%}", f"{r['needs']:,}", f"{r['median']:.0f}", f"{r['in_term'] / RUNS:.1%}"]
            for r in of("halves")
        ],
    )


if __name__ == "__main__":
    main()
