"""Compare record rules on noise measured in the domain study.

noise.json holds, per domain, the paired relative savings between two real codecs of similar
strength, centred on zero. A challenger with true gain g draws g + noise for each task.
"""

import json
import pathlib
import sys
import tomllib

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
P = {k: v["value"] for k, v in tomllib.loads((HERE.parent.parent / "rules.toml").read_text())["param"].items()}
RNG = np.random.default_rng(20261223)


def draw(noise, gain, runs, rounds, tasks, shared):
    """Savings [runs, rounds, tasks]; `shared` is the part of the variance common to one round."""
    a = RNG.choice(noise, (runs, rounds, tasks)) * np.sqrt(1 - shared)
    return gain + a + RNG.choice(noise, (runs, rounds, 1)) * np.sqrt(shared)


def streak(x, margin=0.02, need=3):
    """Old testnet rule: total ahead by `margin` in `need` rounds in a row. Returns first pass or -1."""
    ok = x.mean(2) >= margin
    run = np.zeros(len(x), int)
    out = np.full(len(x), -1)
    for r in range(x.shape[1]):
        run = np.where(ok[:, r], run + 1, 0)
        out = np.where((out < 0) & (run >= need), r + 1, out)
    return out


def betting(x, cap, margin, entries, error=0.05):
    """The rule in spec/records.py, in floating point."""
    bets = np.array([b for b in (1, 2, 4, 8, 16, 32) if b * (cap + margin) < 1])
    y = np.clip(x, -cap, cap).reshape(len(x), -1) - margin
    logw = np.cumsum(np.log1p(bets[:, None, None] * y[None]), 2)
    top = logw.max(0)
    wealth = top + np.log(np.exp(logw - top).mean(0))
    hit = wealth >= np.log(entries / error)
    first = np.where(hit.any(1), hit.argmax(1) // x.shape[2] + 1, -1)
    return first


def report(name, noise, tasks, rounds=30, runs=1000):
    noise = np.array(noise) - np.mean(noise)
    print(f"\n### {name}: spread {noise.std():.1%} per task, {tasks} tasks a round, {rounds} rounds\n")
    print(
        "| True gain | Shared noise | Old rule: passed | median rounds | Betting, cap 10% | rounds | cap 25% | rounds | cap 50% | rounds |"
    )
    print("|---:|---:|" + "---:|" * 8)
    for gain, shared in [
        (0, 0),
        (0, 0.03),
        (0, 0.3),
        (0.02, 0),
        (0.03, 0),
        (0.05, 0),
        (0.05, 0.3),
        (0.08, 0),
        (0.15, 0),
    ]:
        x = draw(noise, gain, runs, rounds, tasks, shared)
        cells = []
        for f in [streak(x)] + [betting(x, c, P["margin_ppm"] / 1e6, P["max_entries"]) for c in (0.1, 0.25, 0.5)]:
            cells += [f"{(f > 0).mean():.1%}", f"{np.median(f[f > 0]):.0f}" if (f > 0).any() else "-"]
        print(f"| {gain:.0%} | {shared:.0%} | " + " | ".join(cells) + " |")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        for sd in (0.04, 0.1, 0.2):
            report(f"normal {sd}", RNG.normal(0, sd, 4000), int(sys.argv[1]))
    else:
        for name, d in json.loads((HERE / "noise.json").read_text()).items():
            report(name, d["saving"], d["tasks"])
