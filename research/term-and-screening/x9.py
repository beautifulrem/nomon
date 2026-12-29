"""X9 and X10: how long is the term of an entry, what does screening cost and save, how often a large task?

One command, fixed seeds. Writes x9.json and prints the tables of README.md. From the root of the repository:

    uv run --locked --with numpy python research/term-and-screening/x9.py
"""

import json
import math
import os
import sys
from collections import defaultdict
from multiprocessing import Pool
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE.parent / "reward-rules")]

from contest import DOMAINS, FIRST, SHARED, START, TASKS, TERM, P, Track, codec, laws, noise, table

from spec.formats import digest
from spec.params import PPM, RULES, load, version_path

RUNS, BATCH, ROUNDS, CHECKED = 20_000, 2_500, 60, 40
TERMS, GAINS, ENTRIES, WAYS = (10, 20, 30), (0.03, 0.05), (5, 20, 128), ("all", "screened")
CAP, MARGIN, SCREEN, FLOOR = P["cap_ppm"] / PPM, P["margin_ppm"] / PPM, P["screen_tasks"], P["screen_wealth_ppm"] / PPM
SEALED = P["sealed_rounds"]
KINDS = {
    "native": ("deb", "wheelnat", "native", "container"),
    "android": ("apk",),
    "weights": ("ai_finetune", "ai_step"),
}
TOOLS = {
    "native": ("hdiff", "zstd_patch", "xdelta3", "bsdiff", "g1", "g2", "g3"),
    "android": ("hdiff", "zstd_patch", "xdelta3", "bsdiff", "g2", "dex_aware"),
    "weights": ("hdiff", "zstd_patch", "xor2", "ulp2"),
}
MIB, FIREFOX = 1 << 20, 774


def play(x, screening):
    """(round of the first look that sees a pass, or rounds + 1; tasks run in every round) for savings x."""
    runs, rounds = x.shape[:2]
    # The rules round every saving down to a millionth, and a wealth can miss the goal by that.
    y, bets = np.clip(np.floor(x * PPM) / PPM, -CAP, CAP) - MARGIN, np.array(P["bets"])[:, None, None]
    wealth, first = np.ones((len(bets), runs)), np.full(runs, rounds + 1)
    ran = np.full((runs, rounds), TASKS)
    for r in range(rounds):
        path = wealth[:, :, None] * np.cumprod(1 + bets * y[None, :, r], axis=2)
        total = path.mean(0)
        proven = (first <= rounds) | (total[:, :SCREEN].max(1) >= FIRST)
        cut = screening & ~proven & (total[:, SCREEN - 1] < FLOOR)
        ran[cut, r] = SCREEN
        now = np.where(cut, total[:, :SCREEN].max(1), total.max(1)) >= FIRST
        first = np.where((first > rounds) & now, max(r, SEALED) + 1, first)
        wealth = np.where(cut, path[:, :, SCREEN - 1], path[:, :, -1])
    return first, ran


def cell(job):
    """The same histories with and without screening."""
    seed, domain, shared, gain = job
    rng, first = np.random.default_rng([20261228, seed]), {True: [], False: []}
    for part in range(RUNS // BATCH):
        x = noise(rng, laws()[f"{domain} x1"], shared, BATCH, ROUNDS) + gain
        for screening, parts in first.items():
            parts.append(play(x, screening)[0])
        if not part:
            check(x[:CHECKED])
    row = {"domain": domain, "shared": shared, "gain": gain}
    for screening, parts in first.items():
        f = np.concatenate(parts)
        row["screened" if screening else "all"] = {
            "median": float(np.median(f)),
            "proven": {str(t): int((f <= t).sum()) for t in TERMS},
        }
    return row


def check(x):
    """The rules themselves must see the same first pass, and skip the same rounds before it."""
    for screening in (True, False):
        first, ran = play(x, screening)
        for i, savings in enumerate(x):
            track = Track(codec("entry", 0, savings), START, 0, screening)
            seen = next((r + 1 for r in range(SEALED, len(savings)) if track.proven(r)), len(savings) + 1)
            cut = [track.skipped(r) for r in range(min(seen, len(savings)))]
            if seen != first[i] or cut != (ran[i, : len(cut)] < TASKS).tolist():
                raise ValueError(f"history {i}: the rules pass in round {seen}, this program in {first[i]}")


def tools():
    """{domain: {tool: {pair: bytes}}}, from the pairs that hdiff was measured on."""
    out = {d: defaultdict(dict) for d in DOMAINS}
    lines = (HERE.parent / "domain-study/results/sizes.jsonl").read_text().splitlines()
    for n, row in enumerate(map(json.loads, lines)):
        for domain, kinds in KINDS.items():
            if row["kind"] in kinds:
                for tool in TOOLS[domain]:
                    if tool in row["size"]:
                        out[domain][tool][n] = row["size"][tool]
    return out


def savings(sizes, tool, holder):
    return np.array([1 - own / sizes[holder][n] for n, own in sizes[tool].items() if n in sizes[holder]])


def strongest(sizes):
    """The tool with the smallest geometric mean against hdiff, each on the pairs that it has."""
    return min(sizes, key=lambda tool: np.log(1 - savings(sizes, tool, "hdiff")).mean())


def cost(job):
    """Tasks that one entry runs in a round of its life, as a mean, with screening."""
    seed, domain, holder, tool, law = job
    mean = np.mean(law)  # `noise` mixes two draws, which keeps the spread but not a mean other than zero
    rng, spent, lived, passed = np.random.default_rng([20261229, seed]), 0, 0, 0
    for _ in range(RUNS // BATCH):
        first, ran = play(noise(rng, np.array(law) - mean, SHARED[1], BATCH, TERM) + mean, True)
        life = np.minimum(first, TERM)
        spent += int(ran[np.arange(TERM) < life[:, None]].sum())
        lived += int(life.sum())
        passed += int((first <= TERM).sum())
    row = {"domain": domain, "holder": holder, "tool": tool, "pairs": len(law), "mean_saving": float(mean)}
    return row | {"spent": spent, "lived": lived, "passed": passed}


def saved(rows, count):
    """Part of all tasks of a round that screening saves with `count` entries in each domain, equally often each of
    its rows, and the start line and the holder beside them."""
    left = sum(np.mean([r["spent"] / r["lived"] for r in rows if r["domain"] in (d, "every")]) for d in DOMAINS)
    return float(count * (TASKS * len(DOMAINS) - left) / (TASKS * len(DOMAINS) * (count + 2)))


def interval(k):
    """Lower end of the Wilson 95% interval of k in RUNS."""
    z, rate = 1.96, k / RUNS
    wide = z * math.sqrt(rate * (1 - rate) / RUNS + (z / (2 * RUNS)) ** 2)
    return (rate + z * z / (2 * RUNS) - wide) / (1 + z * z / RUNS)


def large():
    """Entries that fit beside the start line and the holder, with and without a Firefox update in the round."""
    results = HERE.parent / "native-sources/results"
    native = json.loads((results / "tasks.recorded-day-2026-12-25.linux-x86_64.json").read_text())["tasks"]
    lines = (HERE.parent / "wasm-cost/android/baselines.jsonl").read_text().splitlines()
    android = [r["old_bytes"] + r["new_bytes"] for r in map(json.loads, lines) if r["kind"] == "fresh"]
    sizes = {
        "native": [t["old_tree_bytes"] + t["new_tree_bytes"] for t in native],
        "android": android,
        "weights": [2 * P["sample_bytes"]],
    }
    mean = {d: float(np.mean(s)) / MIB for d, s in sizes.items()}
    # Version 1 counts only the trees of a task. Later versions count another load (README.md, "The large task").
    room = load("testnet", version_path(1))["max_run_bytes"] / MIB
    out = {"mean_mib": mean, "tasks": {d: len(s) for d, s in sizes.items()}}
    out["above_the_limit"] = {d: sum(b > P["large_task_bytes"] for b in s) for d, s in sizes.items()}
    for name, extra in (("without", 0), ("with", FIREFOX - mean["native"])):
        every = TASKS * sum(mean.values()) + extra
        own = TASKS * mean["native"] + extra
        out[name] = {
            "round_mib": every,
            "in_all_domains": int(room / every - 2),
            "in_native": int((room - 2 * every) / own),
        }
    # In three rounds: with the large task in one of them, less with it in all of them, divided by three.
    out["more_entries_with_every_third"] = 2 * (out["without"]["in_all_domains"] - out["with"]["in_all_domains"]) / 3
    return out


def entries(data, late):
    """The jobs of `cost`: every tool against the early and the late holder, and one copy of a holder."""
    jobs = [("every", "any", "copy", [0.0])]
    for domain in DOMAINS:
        for holder in ("hdiff", late[domain]):
            others = [tool for tool in TOOLS[domain] if tool != holder]
            jobs += [(domain, holder, tool, savings(data[domain], tool, holder).tolist()) for tool in others]
    return [(seed, *job) for seed, job in enumerate(jobs)]


def choose(rows, costs, late):
    """(what screening saves, what the rule of choice gives)"""
    ways = {"early holder": dict.fromkeys(DOMAINS, "hdiff"), "late holder": late, "copies": {"every": "any"}}
    share = {}
    for name, holder in ways.items():
        some = [c for c in costs if c["holder"] == holder.get(c["domain"])]
        share[name] = {str(n): saved(some, n) for n in ENTRIES}
    main_rows = [r for r in rows if r["shared"] == SHARED[1]]
    slower = max(r["screened"]["median"] - r["all"]["median"] for r in main_rows)
    cheaper = min(share[holder][str(n)] for holder in ("early holder", "late holder") for n in (20, 128))
    screening = slower <= 1 and cheaper >= 1 / 3
    proven = [r["screened" if screening else "all"]["proven"] for r in main_rows if r["gain"] == 0.05]
    enough = [t for t in TERMS if all(interval(p[str(t)]) >= 0.8 for p in proven)]
    return share, {"screening": screening, "term": min(enough, default=None)}


def report(result):
    percent = "{:.1%}".format
    print(f"rules.toml: {result['rules']['sha256']}; need {FIRST}; {RUNS} histories")
    lines = [
        [r["domain"], f"{r['shared']:.0%}", f"{r['gain']:.0%}"]
        + [f"{r[w]['median']:.0f}" for w in WAYS]
        + [percent(r[w]["proven"][str(t)] / RUNS) for t in TERMS for w in WAYS]
        for r in result["cells"]
    ]
    heads = ["Domain", "Shared", "Gain", *WAYS, *(f"{t} rounds, {w}" for t in TERMS for w in WAYS)]
    table("Median round of the first pass, and share proven", heads, lines)
    lines = [
        [c["domain"], c["holder"], c["tool"], str(c["pairs"]), percent(c["mean_saving"])]
        + [f"{c['spent'] / c['lived']:.1f}", percent(c["passed"] / RUNS)]
        for c in result["costs"]
    ]
    table("Entries", ["Domain", "Holder", "Entry", "Pairs", "Mean saving", "Tasks a round", "Passed"], lines)
    lines = [[name, *map(percent, s.values())] for name, s in result["saved"].items()]
    table("Tasks saved", ["Entries", *map(str, ENTRIES)], lines)
    print(json.dumps(result["large"], indent=1), json.dumps(result["chosen"]))


def main():
    data = tools()
    late = {d: strongest(data[d]) for d in DOMAINS}
    cells = [(d, s, g) for d in DOMAINS for s in SHARED for g in GAINS]
    with Pool(int(os.environ.get("THREADS", "3"))) as pool:
        rows = pool.map(cell, [(i, *c) for i, c in enumerate(cells)], chunksize=1)
        costs = pool.map(cost, entries(data, late), chunksize=1)
    share, chosen = choose(rows, costs, late)
    result = {
        "rules": {"sha256": digest("rules", RULES.read_bytes()), "values": P},
        "runs": RUNS,
        "need": FIRST,
        "cells": rows,
        "late_holder": late,
        "costs": costs,
        "saved": share,
        "large": (big := large()),
        "chosen": chosen | {"large_task_every_rounds": 3 if big["more_entries_with_every_third"] >= 1 else 1},
    }
    (HERE / "x9.json").write_text(json.dumps(result) + "\n")
    report(result)


if __name__ == "__main__":
    main()
