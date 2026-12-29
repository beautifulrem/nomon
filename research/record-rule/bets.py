"""X15: which bets should the record rule make?

One command, fixed seeds, 20,000 runs of 30 rounds in every cell. Writes bets.json and prints the tables of
README.md. Usage, from the root of the repository:

    uv run --with numpy python research/record-rule/bets.py
"""

import json
import math
import pathlib
import sys
import tomllib
from multiprocessing import Pool

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT))

from spec.formats import digest

TEXT = (ROOT / "rules.toml").read_bytes()
RULES = tomllib.loads(TEXT.decode())
P = {k: v["value"] for k, v in RULES["param"].items()}
CAP, MARGIN, TASKS, TERM = P["cap_ppm"] / 1e6, P["margin_ppm"] / 1e6, P["tasks_per_round"], P["term_rounds"]
SCREEN, FLOOR = P["screen_tasks"], P["screen_wealth_ppm"] / 1e6
NEED = P["max_entries"] * 1e6 / P["season_error_ppm"]
RUNS, ROUNDS, BATCH = 20_000, 30, 2_500
SHARED = (0.0, 0.03, 0.3)
GAINS = (0.0, MARGIN, 0.02, 0.03, 0.05)
LOG_FACTORIAL = np.concatenate([[0.0], np.cumsum(np.log(np.arange(1, 2 * RUNS + 1)))])


def bet_sets(margin_ppm):
    """The options as tenths of a bet, at one margin."""
    top = (10 * 1_000_000 - 1) // (P["cap_ppm"] + margin_ppm)
    c4, c5 = (tuple(sorted({round(5 * (top / 5) ** (i / (n - 1))) for i in range(n)})) for n in (4, 5))
    return {"a": (10, 20), "b": tuple(sorted({10, 20, top})), "c4": c4, "c5": c5}


BETS = bet_sets(P["margin_ppm"])


def laws():
    """{name: noise around zero}: each domain at three scales, and the codec that loses the cap on one task in 20."""
    out = {}
    for domain, d in json.loads((HERE / "noise.json").read_text()).items():
        noise = np.array(d["saving"]) - np.mean(d["saving"])
        out |= {f"{domain} x{scale}": noise * scale for scale in (1, 0.5, 0.25)}
    out["few large losses"] = np.array([CAP / 19] * 19 + [-CAP])
    return out


def noise(rng, law, shared, runs, rounds):
    """Noise [runs, rounds, tasks]; `shared` is the part of the variance common to one round."""
    x = rng.choice(law, (runs, rounds, TASKS)) * math.sqrt(1 - shared)
    return x + rng.choice(law, (runs, rounds, 1)) * math.sqrt(shared)


def first_pass(x):
    """Round of the first pass at the lowest margin for each option, or ROUNDS + 1. No screening."""
    y = np.clip(x, -CAP, CAP).reshape(len(x), -1) - MARGIN
    wealth = {b: np.cumprod(1 + b / 10 * y, axis=1) for b in sorted({b for s in BETS.values() for b in s})}
    out = {}
    for name, bets in BETS.items():
        hit = sum(wealth[b] for b in bets) >= NEED * len(bets)
        out[name] = np.where(hit.any(1), hit.argmax(1) // TASKS + 1, ROUNDS + 1)
    return out


def cell(job):
    """One cell of the experiment: how often and when does each option give a record?"""
    seed, law, shared, gain = job
    rng = np.random.default_rng([20261224, seed])
    first = {name: [] for name in BETS}
    for _ in range(RUNS // BATCH):
        for name, f in first_pass(noise(rng, laws()[law], shared, BATCH, ROUNDS) + gain).items():
            first[name].append(f)
    row = {"law": law, "shared": shared, "gain": gain}
    for name, parts in first.items():
        f = np.concatenate(parts)
        row[name] = {
            "passed": int((f <= ROUNDS).sum()),
            "in_term": int((f <= TERM).sum()),
            "median": float(np.median(f)),
        }
    return row


def passes_in_term(x, bets, screening, need=NEED):
    """Runs that pass within the term. With screening, a round stops after its first tasks if wealth is low."""
    y, wealth, passed = np.clip(x, -CAP, CAP) - MARGIN, np.ones((len(bets), len(x))), np.zeros(len(x), bool)
    for r in range(TERM):
        path = wealth[:, :, None] * np.cumprod(1 + np.array(bets)[:, None, None] / 10 * y[None, :, r], axis=2)
        total = path.mean(0)
        on = (total[:, SCREEN - 1] >= FLOOR) | (not screening)
        passed |= np.where(on, total.max(1), total[:, :SCREEN].max(1)) >= need
        wealth = np.where(on, path[:, :, -1], path[:, :, SCREEN - 1])
    return passed.sum()


def smallest(job, need=NEED):
    """Smallest gain, in steps of 0.1%, that is proven within the term in 80% of the runs."""
    seed, law, shared, option, screening = job
    x = noise(np.random.default_rng([20261225, seed]), laws()[law], shared, RUNS, TERM)
    low, high = 10, 150
    while high - low > 1:
        mid = (low + high) // 2
        won = sum(
            passes_in_term(part + mid / 1000, BETS[option], screening, need) for part in np.split(x, RUNS // BATCH)
        )
        low, high = (low, mid) if won >= 0.8 * RUNS else (mid, high)
    return {"law": law, "shared": shared, "option": option, "screening": screening, "gain": high / 1000}


def lower(k, n):
    """Lower end of the exact one-sided 95% interval of a rate, seen k times in n."""
    i, low, high = np.arange(k, n + 1), 0.0, 1.0
    choose = LOG_FACTORIAL[n] - LOG_FACTORIAL[i] - LOG_FACTORIAL[n - i]
    for _ in range(50 if k else 0):
        p = (low + high) / 2
        tail = np.exp(choose + i * math.log(p) + (n - i) * math.log1p(-p)).sum()
        low, high = (p, high) if tail < 0.05 else (low, p)
    return low


def too_many(row, option):
    """Does the number of false records in this cell drop the option?"""
    k, base = row[option]["passed"], row["a"]["passed"]
    if row["shared"] == SHARED[1]:
        return lower(k, RUNS) > 1 / NEED
    # With equal numbers of runs, a ratio above 2 means that more than two thirds of all false records are ours.
    return row["shared"] == SHARED[2] and lower(k, k + base) > 2 / 3


def table(title, columns, lines):
    print(f"\n{title}\n\n| " + " | ".join(columns) + " |\n|" + "---|" * len(columns))
    for line in lines:
        print("| " + " | ".join(line) + " |")


def report(false, real, small):
    names = [f"({n}) {', '.join(f'{b / 10:g}' for b in bets)}" for n, bets in BETS.items()]
    columns = ["Noise", "Shared", "True gain", *names]
    where = {id(r): [r["law"], f"{r['shared']:.0%}", f"{r['gain']:.0%}"] for r in false + real}
    title = f"Records for a codec without a real gain, in {RUNS} runs. The bound allows {RUNS / NEED:.1f}"
    table(title, columns, [where[id(r)] + [str(r[n]["passed"]) for n in BETS] for r in false])
    title = f"Median round of the first pass ({ROUNDS + 1}: never), and share proven within {TERM} rounds"
    cells = [[f"{r[n]['median']:.0f}, {r[n]['in_term'] / RUNS:.0%}" for n in BETS] for r in real]
    table(title, columns, [where[id(r)] + c for r, c in zip(real, cells, strict=True)])
    found = {(s["law"], s["shared"], s["screening"], s["option"]): f"{s['gain']:.1%}" for s in small}
    keys = sorted({k[:3] for k in found})
    title = f"Smallest gain that is proven within {TERM} rounds in 80% of the runs"
    lines = [[k[0], f"{k[1]:.0%}", "on" if k[2] else "off"] + [found[*k, n] for n in BETS] for k in keys]
    table(title, ["Noise", "Shared", "Screening", *names], lines)


def main():
    names = list(laws())
    cells = [(law, s, g) for law in names for s in SHARED for g in GAINS]
    more = [(3 * i + j, law, s) for i, law in enumerate(names) for j, s in enumerate(SHARED)]
    with Pool(3) as pool:
        rows = pool.map(cell, [(i, *c) for i, c in enumerate(cells)], chunksize=1)
        small = pool.map(smallest, [(*m, o, k) for m in more for o in BETS for k in (True, False)], chunksize=1)
    false, real = [r for r in rows if r["gain"] <= MARGIN], [r for r in rows if r["gain"] > MARGIN]
    main_cells = [r for r in real if r["law"].endswith(" x1") and r["shared"] == SHARED[1] and r["gain"] == 0.03]
    result = {
        "rules": {"version": RULES["meta"]["version"], "sha256": digest("rules", TEXT)},
        "runs": RUNS,
        "bets_in_tenths_at_the_lowest_margin": BETS,
        "dropped": {n: [[r["law"], r["shared"], r["gain"]] for r in false if too_many(r, n)] for n in BETS},
        "rounds_at_3_percent": {n: sum(r[n]["median"] for r in main_cells) for n in BETS},
        "cells": rows,
        "smallest_gain": small,
    }
    (HERE / "bets.json").write_text(json.dumps(result) + "\n")
    report(false, real, small)
    print()
    for key in ("rules", "dropped", "rounds_at_3_percent"):
        print(f"{key}: {json.dumps(result[key])}")


if __name__ == "__main__":
    main()
