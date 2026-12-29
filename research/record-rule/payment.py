"""What the record rule leaves open: when a gain is paid, who overtakes whom, what is left unpaid."""

import json
import math

import numpy as np
from simulate import HERE, P, draw

CAP = P["cap_ppm"] / 1e6
LADDER = np.arange(P["margin_ppm"], P["cap_ppm"], P["ladder_step_ppm"]) / 1e6
NEED = math.log(P["max_entries"] * 1e6 / P["season_error_ppm"])


def proven(x):
    """Largest proven gain after each round, [runs, rounds]: spec/records.py in floating point."""
    runs, rounds, tasks = x.shape
    y = np.clip(x, -CAP, CAP).reshape(runs, -1)
    best, alive = np.zeros((runs, rounds)), np.ones((runs, rounds), bool)
    for m in LADDER:
        bets = np.array([b for b in (1, 2, 4, 8, 16, 32) if b * (CAP + m) < 1])
        logw = np.cumsum(np.log1p(bets[:, None, None] * (y - m)[None]), 2)
        top = logw.max(0)
        wealth = top + np.log(np.exp(logw - top).mean(0))
        alive &= np.maximum.accumulate(wealth, 1)[:, tasks - 1 :: tasks] >= NEED
        best = np.where(alive, m, best)
    return best


def first(p, late=0):
    """Round in which each run first proves a gain; 99 means never."""
    return np.where((p > 0).any(1), (p > 0).argmax(1) + 1 + late, 99)


def main():
    noise = {
        k: np.array(d["saving"]) - np.mean(d["saving"])
        for k, d in json.loads((HERE / "noise.json").read_text()).items()
    }
    print(
        "| Domain | True gain | First passes in round | Proven then | Proven after 30 rounds |\n|---|---:|---:|---:|---:|"
    )
    for name, n in noise.items():
        for gain in (0.05, 0.08, 0.15, 0.4):
            p = proven(draw(n, gain, 400, 30, 24, 0))
            f = first(p)
            ok = f < 99
            print(
                f"| {name} | {gain:.0%} | {np.median(f[ok]):.0f} | {p[ok, f[ok] - 1].mean():.1%} | {p[:, -1].mean():.1%} |"
            )

    print("\n| Follower's extra gain | Rounds later | Passes first | Same round |\n|---:|---:|---:|---:|")
    for extra in (0, 0.01, 0.02):
        for late in (1, 2):
            x = draw(noise["native"], 0.05, 1500, 30, 24, 0)
            a, b = first(proven(x)), first(proven(x[:, late:] + extra), late)
            print(f"| {extra:.0%} | {late} | {(b < a).mean():.0%} | {((a == b) & (a < 99)).mean():.0%} |")

    print("\n| Best patch shrinks per year | Pool paid on average |\n|---:|---:|")
    for y in (0.05, 0.1, 0.2, 0.5):
        live = -math.log(1 - y) / 365 / (1 - P["decay_ppb"] / 1e9)
        print(f"| {y:.0%} | {min(1, live * 1e6 / P['full_gain_ppm']):.0%} |")


if __name__ == "__main__":
    main()
