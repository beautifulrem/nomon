"""X1: when is a record paid, and does the pay grow?

uv run --with numpy python research/reward-rules/x1.py
"""

from multiprocessing import Pool

import numpy as np
from contest import DAYS, DOMAINS, LADDER, PPM, SHARED, START, TASKS, TERM, Track, codec, credit, fading, laws, noise
from report import lower, save, table

RUNS, GAINS, WAITS, SEALED = 2_000, (0.03, 0.05, 0.08, 0.15, 0.4), (5, 10, 20), 3
OPTIONS = ["a"] + [f"b{k}" for k in WAITS] + [f"c{k}" for k in WAITS]
SEED = 20261226


def paid(grown):
    """{option: credit times rounds over DAYS rounds from the first pass}, from the gain proven k rounds after it."""
    c = [credit(g) for g in grown]
    out = {"a": c[0] * fading(DAYS)}
    for k in WAITS:
        new = [c[0]] + [c[i] - c[i - 1] for i in range(1, k + 1)]
        out[f"b{k}"] = sum(x * fading(DAYS - i) for i, x in enumerate(new))
        out[f"c{k}"] = c[k] * fading(DAYS - k)
    return out


def last(option):
    """Rounds after the first pass until this option stops looking."""
    return int(option[1:] or 0)


def cell(job):
    seed, domain, shared, gain = job
    rng = np.random.default_rng([SEED, seed])
    true, full = round(gain * PPM), credit(round(gain * PPM)) * fading(DAYS)
    share, over, first, proven = {o: [] for o in OPTIONS}, dict.fromkeys(OPTIONS, 0), [], []
    for x in noise(rng, laws()[f"{domain} x1"], shared, RUNS, TERM + max(WAITS)) + gain:
        track = Track(codec("entry", 0, x), START, 0)
        at = next((r for r in range(SEALED, TERM) if track.proven(r)), None)
        if at is None:
            for o in OPTIONS:
                share[o].append(0.0)
            continue
        first.append(at + 1)
        grown = [track.proven(at + k) for k in range(max(WAITS) + 1)]
        proven.append(grown)
        for o, amount in paid(grown).items():
            share[o].append(amount / full)
            over[o] += grown[last(o)] > true
    return {
        "domain": domain,
        "shared": shared,
        "gain": gain,
        "passed": len(first),
        "median_first_pass": float(np.median(first)),
        "median_proven": {k: float(np.median([g[k] for g in proven])) / PPM for k in (0, *WAITS)},
        "median_share": {o: float(np.median(share[o])) for o in OPTIONS},
        "overpaid": over,
    }


def choose(rows):
    """The selection rule for X1."""
    main = [r for r in rows if r["shared"] == SHARED[1]]
    dropped = [o for o in OPTIONS if any(lower(r["overpaid"][o], RUNS) > 0.05 for r in main)]
    share = {o: float(np.mean([r["median_share"][o] for r in main if r["gain"] == 0.05])) for o in OPTIONS}
    left = [o for o in OPTIONS if o not in dropped]
    best = max(share[o] for o in left)
    close = [o for o in left if share[o] >= best - 0.05]
    return {"dropped": dropped, "share_at_5_percent": share, "chosen": min(close, key=lambda o: (last(o), -share[o]))}


def main():
    cells = [(d, s, g) for d in DOMAINS for s in SHARED for g in GAINS]
    with Pool(3) as pool:
        rows = pool.map(cell, [(i, *c) for i, c in enumerate(cells)], chunksize=1)
    choice = choose(rows)
    save("x1", {"runs": RUNS, "ladder_top_ppm": max(LADDER), "choice": choice, "cells": rows})
    head = [[r["domain"], f"{r['shared']:.0%}", f"{r['gain']:.0%}"] for r in rows]
    table(
        "Median share of the true credit that is paid over 90 rounds",
        ["Domain", "Shared", "True gain", "Passed", "First pass in round", *OPTIONS],
        [
            h
            + [f"{r['passed'] / RUNS:.0%}", f"{r['median_first_pass']:.0f}"]
            + [f"{r['median_share'][o]:.0%}" for o in OPTIONS]
            for h, r in zip(head, rows, strict=True)
        ],
    )
    table(
        f"Runs of {RUNS} that are paid for more than the true gain",
        ["Domain", "Shared", "True gain", *OPTIONS],
        [h + [str(r["overpaid"][o]) for o in OPTIONS] for h, r in zip(head, rows, strict=True)],
    )
    table(
        "Median proven gain, k rounds after the first pass",
        ["Domain", "Shared", "True gain", *(f"k = {k}" for k in (0, *WAITS))],
        [h + [f"{v:.1%}" for v in r["median_proven"].values()] for h, r in zip(head, rows, strict=True)],
    )
    print(f"\nExtra runs of the old holder per record: {', '.join(f'{o} {last(o) * TASKS}' for o in OPTIONS)}")
    print(choice)


if __name__ == "__main__":
    main()
