"""X4: where does the share go that nobody earned?

uv run --with numpy python research/reward-rules/x4.py
"""

import math
from multiprocessing import Pool

import numpy as np
from contest import (
    DAYS,
    DOMAINS,
    KEEP,
    OPTIONS,
    PPM,
    SHARED,
    TASKS,
    TERM,
    Contest,
    P,
    codec,
    laws,
    noise,
    passes,
    steps,
)
from report import save, table

from spec.params import domains

GROW, RULE = P["growth_rounds"], OPTIONS["g"]  # what X1 and X2 chose
# X15: proven within the term in 80% of the runs, by one test that asks 2,560. The run of X4 used these. With the 5,120
# of a first test they are 0.037, 0.027 and 0.026 (research/record-rule/first_test.json).
SMALLEST = {"native": 0.037, "android": 0.026, "weights": 0.025}
SEED, YEARS, RUNS, YEAR, WARM = 20261230, 200, 1_000, 365, 120
MINERS, YEARLY, STEP = (2, 5, 20), (0.05, 0.1, 0.2, 0.5), 0.04
GAINS, SLICES, GAPS, HELD, OTHERS = (0.05, 0.1, 0.2), (2, 4), (0, 30, 60), (0, 30, 60, 90), 5
PAYS = {
    "a": "burn",
    "b2": "holder gets 2%",
    "b5": "holder gets 5%",
    "c": "full at 5%",
    "d1": "move once",
    "d": "move all",
    "e": "grows with silence",
}
FULL, WEIGHT = P["full_gain_ppm"] / PPM, np.array([domains()[d] for d in DOMAINS]) / PPM
LAWS, FADE = laws(), KEEP ** np.arange(1_000)


def size(gain):
    return -math.log(1 - gain)


def entry(rng, domain, gain, commit, scale=1.0):
    """A codec that is `gain` better than the holder. Its costs begin in the round of its commitment."""
    x = noise(rng, LAWS[f"{domain} x1"] * scale, SHARED[1], 1, TERM + GROW + 1)[0] + gain
    out = codec(commit, commit, x)
    out.costs = dict(enumerate(out.costs, commit))
    return out


def play(rngs, domain, found, days):
    """[(round, miner, evidence)] of one domain. `found` lists (day, miner, credit); every miner has its own chance.

    A miner adds what it found to the best public codec, so all start again after a record, and send it as soon as it
    can be proven.
    """
    race, sealed, owner, have, out = Contest(RULE, {}), [], {}, [0.0] * len(rngs), []
    for r in range(days):
        for day, m, credit in found:
            have[m] += credit if day == r else 0
        for m, credit in enumerate(have):
            if credit >= size(SMALLEST[domain]) and m not in owner.values():
                sealed.append(entry(rngs[m], domain, 1 - math.exp(-credit), r))
                sealed[-1].name = m, r
                owner[sealed[-1]] = m
        while sealed and sealed[0].commit + RULE.sealed == r:
            race.enter(sealed.pop(0))
        won = race.play(r)
        if won:
            out.append((r, owner[won], race.records[-1][2]))
            have[owner[won]] = sum(credit for day, m, credit in found if m == owner[won] and won.commit < day <= r)
            race, sealed, owner = Contest(RULE, {}), [], {}
        owner = {c: m for c, m in owner.items() if c in race.running or c in sealed}
    return out


def live(records, miners, days, grows=False):
    """(live credit, 1 for the holder), both [day, miner]. With `grows` a record counts for more after a silence."""
    credit, holds, before = np.zeros((days, miners)), np.zeros((days, miners)), -1
    for i, (at, m, track) in enumerate(records):
        end = min([at + GROW, days - 1, *(r for r, *_ in records[i + 1 : i + 2])])
        factor = 1 + min(1, math.sqrt((at - before) / 60)) if grows else 1
        for r, new in steps(track, at, end):
            credit[r:, m] += factor * new / PPM * FADE[: days - r]
        holds[at:] = 0
        holds[at:, m] = 1
        before = at
    return credit, holds


def paid(option, credit, holds):
    """Shares of the whole emission, from arrays [domain, day, miner]."""
    full = FULL / 2 if option == "c" else FULL
    mass = credit + holds * FULL * {"b2": 0.02, "b5": 0.05}.get(option, 0)
    total = mass.sum(2, keepdims=True)
    level = total / np.maximum(full, total)
    pool = np.broadcast_to(WEIGHT[:, None, None], level.shape)
    if option in ("d1", "d"):
        pays = pool * (level > 0)
        spare = (pool * (1 - level)).sum(0)
        pool = pool + spare * pays / np.maximum(pays.sum(0), 1e-12)
        if option == "d":
            pool = pool / np.maximum((pool * level).sum(0), 1e-12)
    return mass / np.maximum(full, total) * pool


def pays(records, miners, days):
    """{option: shares [domain, day, miner]} for the records of the three domains."""
    plain = [np.stack(x) for x in zip(*(live(r, miners, days) for r in records), strict=True)]
    grown = [np.stack(x) for x in zip(*(live(r, miners, days, True) for r in records), strict=True)]
    return {o: paid(o, *(grown if o == "e" else plain)) for o in PAYS}


def only(domain, records):
    return [records if d == domain else [] for d in DOMAINS]


def arrivals(rng, miners, yearly, days):
    """Steps of progress: (day, miner, credit)."""
    n = rng.poisson(size(yearly) / STEP * days / YEAR)
    found = zip(rng.integers(0, days, n), rng.integers(0, miners, n), rng.exponential(STEP, n), strict=True)
    return [(int(day), int(m), float(credit)) for day, m, credit in found]


def longest(dry):
    best = run = 0
    for x in dry:
        run = run + 1 if x else 0
        best = max(best, run)
    return best


def year_cell(job, miners, yearly):
    """Burned share, income of the best and the median miner in days of a full domain, longest time without pay."""
    rows = {o: [] for o in PAYS}
    records_seen = 0
    for y in range(YEARS):
        records = []
        for d, domain in enumerate(DOMAINS):
            rngs = [np.random.default_rng([SEED, job, y, d, m]) for m in range(miners + 1)]
            records.append(play(rngs[:-1], domain, arrivals(rngs[-1], miners, yearly, WARM + YEAR), WARM + YEAR))
        records_seen += sum(at >= WARM for part in records for at, *_ in part)
        for o, got in pays(records, miners, WARM + YEAR).items():
            got = got[:, WARM:] / WEIGHT[:, None, None]
            income = got.sum(1)
            dry = [longest(day) for day in got.sum(2) < 0.01]
            rows[o].append(
                [
                    1 - WEIGHT @ got.sum((1, 2)) / YEAR,
                    WEIGHT @ income.max(1),
                    WEIGHT @ np.median(income, 1),
                    WEIGHT @ dry,
                ]
            )
    keys = ("burned", "best", "median", "dry")
    return [
        {"option": o, "records": records_seen / YEARS / 3, **dict(zip(keys, np.mean(r, 0).tolist(), strict=True))}
        for o, r in rows.items()
    ]


def ratio(a, b):
    """Mean of a divided by mean of b, with its 95% interval."""
    a, b = np.array(a), np.array(b)
    r = a.mean() / b.mean()
    wide = 1.96 * (a - r * b).std(ddof=1) / math.sqrt(len(a)) / b.mean()
    return {"ratio": float(r), "low": float(r - wide), "high": float(r + wide)}


def nothing_cell(job, domain):
    """Pay for days 90 to 180 after a record beyond its fading credit, against the first 90 days of a new gain."""
    new, idle = {o: [] for o in PAYS}, {o: [] for o in PAYS}
    for k in range(RUNS):
        found = passes(entry(np.random.default_rng([SEED, job, k]), domain, 0.05, 0), 0, RULE.sealed)
        records = only(domain, [(found[1], 0, found[0])] if found else [])
        at = found[1] if found else 0
        got = pays(records, 1, TERM + 2 * DAYS)
        for o, x in got.items():
            alone = np.stack([live(r, 1, TERM + 2 * DAYS, o == "e")[0] for r in records]) * WEIGHT[:, None, None]
            fading = alone / (FULL / 2 if o == "c" else FULL)
            new[o].append(x[:, :DAYS].sum())
            idle[o].append(max(0.0, (x - np.minimum(fading, x))[:, at + DAYS : at + 2 * DAYS].sum()))
    return [{"option": o, **ratio(idle[o], new[o])} for o in PAYS]


def sliced(rng, domain, gain, parts, gap):
    """Records of a lone miner who sends one gain in equal parts, each on top of what is recognised by then."""
    out, commit, sent, done = [], 0, 0, 0
    while done < parts and commit < YEAR:
        sent = min(parts, sent + 1)
        part = entry(rng, domain, 1 - math.exp(-size(gain) * (sent - done) / parts), commit, 0.25 if out else 1)
        found = passes(part, commit, commit + RULE.sealed)
        if found:
            out.append((found[1], 0, found[0]))
            done = sent
        commit = commit + gap if gap else found[1] + GROW + 1 if found else commit + TERM
    return out


def slicing_cell(job, domain, gain):
    """Pay over a year for a gain in several parts, against the same gain at once."""
    ways = [(1, 0), *((n, gap) for n in SLICES for gap in GAPS)]
    total = {(o, way): [] for o in PAYS for way in ways}
    for k in range(RUNS):
        for w, way in enumerate(ways):
            records = sliced(np.random.default_rng([SEED, job, k, w]), domain, gain, *way)
            for o, x in pays(only(domain, records), 1, YEAR).items():
                total[o, way].append(x.sum())
    return [
        {"option": o, "parts": way[0], "gap": way[1], **ratio(total[o, way], total[o, ways[0]])}
        for o in PAYS
        for way in ways[1:]
    ]


def among_others(seed, d, more=()):
    """A year of the domain with five miners who gain 10% together, and a sixth with only what `more` lists."""
    rngs = [np.random.default_rng([*seed, d, m]) for m in range(OTHERS + 2)]
    return play(rngs[:-1], DOMAINS[d], [*arrivals(rngs[-1], OTHERS, 0.1, YEAR), *more], YEAR)


def holding_cell(job, domain):
    """Pay over a year for a finished gain of 5% that is sent later."""
    total, at = {(o, wait): [] for o in PAYS for wait in HELD}, DOMAINS.index(domain)
    for k in range(5 * RUNS):
        records = [among_others([SEED, job, k], d) for d in range(len(DOMAINS))]
        for wait in HELD:
            records[at] = among_others([SEED, job, k], at, [(wait, OTHERS, size(0.05))])
            for o, x in pays(records, OTHERS + 1, YEAR).items():
                total[o, wait].append(x[:, :, OTHERS].sum())
    return [{"option": o, "wait": w, **ratio(total[o, w], total[o, 0])} for o in PAYS for w in HELD[1:]]


KINDS = {"year": year_cell, "nothing": nothing_cell, "slicing": slicing_cell, "holding": holding_cell}


def cell(job):
    i, kind, *args = job
    names = {"year": ("miners", "yearly"), "slicing": ("domain", "gain")}.get(kind, ("domain",))
    return [{"kind": kind, **dict(zip(names, args, strict=True)), **row} for row in KINDS[kind](i, *args)]


def fails(r):
    """What a row says against its option, by the selection rule for X4, or None."""
    limit = {"nothing": 0.25, "holding": 1.0, "slicing": 1.2 if r.get("gain") == 0.2 else 1.0}.get(r["kind"])
    if limit is None or r["low"] <= limit:
        return None
    return (
        " ".join(f"{r[k]}" for k in ("kind", "domain", "gain", "parts", "gap", "wait") if k in r)
        + f": {r['ratio']:.2f}"
    )


def choose(rows):
    against = {o: [why for r in rows if r["option"] == o and (why := fails(r))] for o in PAYS}
    burned = {
        o: float(np.mean([r["burned"] for r in rows if (r["kind"], r["option"], r.get("yearly")) == ("year", o, 0.1)]))
        for o in PAYS
    }
    left = [o for o in PAYS if not against[o]]
    # (e) ran without the rule of D18, so it cannot be built yet: the best of the others is named beside it.
    best = {
        name: min(among, key=burned.get, default=None)
        for name, among in (("chosen", left), ("without_e", [o for o in left if o != "e"]))
    }
    return {"against": against, "burned_at_10_percent": burned} | best


def report(rows):
    def grid(kind, keys, value):
        lines = {}
        for r in rows:
            if r["kind"] == kind:
                lines.setdefault(tuple(r[k] for k in keys), {})[r["option"]] = value(r)
        return [
            [*(f"{k:.0%}" if isinstance(k, float) else str(k) for k in key), *cells.values()]
            for key, cells in lines.items()
        ]

    keys, names = ["miners", "yearly"], [f"{o}: {text}" for o, text in PAYS.items()]
    table("Share of the emission that is burned", [*keys, *names], grid("year", keys, lambda r: f"{r['burned']:.0%}"))
    text = "Income of the best and of the median miner in one domain, in days of its full pay; longest time under 1%"
    table(
        text,
        [*keys, *names],
        grid("year", keys, lambda r: f"{r['best']:.0f}, {r['median']:.1f}; {r['dry']:.0f}"),
    )

    def between(r):
        return f"{r['ratio']:.2f} ({r['low']:.2f} to {r['high']:.2f})"

    table(
        "Doing nothing for 90 days, against a new gain of 5%", ["domain", *names], grid("nothing", ["domain"], between)
    )
    keys = ["domain", "gain", "parts", "gap"]
    table("A gain in parts, against the same gain at once", [*keys, *names], grid("slicing", keys, between))
    keys = ["domain", "wait"]
    table("A gain that is held back, against sending it at once", [*keys, *names], grid("holding", keys, between))


def main():
    cells = [("year", n, y) for n in MINERS for y in YEARLY] + [("nothing", d) for d in DOMAINS]
    cells += [("slicing", d, g) for d in DOMAINS for g in GAINS] + [("holding", d) for d in DOMAINS]
    with Pool(3) as pool:
        rows = [r for part in pool.imap(cell, [(i, *c) for i, c in enumerate(cells)]) for r in part]
    choice = choose(rows)
    save("x4", {"runs": RUNS, "years": YEARS, "tasks": TASKS, "choice": choice, "cells": rows})
    report(rows)
    print(choice)


if __name__ == "__main__":
    main()
