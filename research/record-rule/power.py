"""E4. First-pass races against a fixed holder, on the study noise of X15.

Each season has independent entries. A round shock is shared by tasks within an
entry. The null counts any pass. A single genuine challenger must beat every
null strictly, so a tie counts against detection. Reuse prefixes across cells.
"""

import json
import sys
from pathlib import Path

import numpy as np
from bets import CAP, FLOOR, HERE, MARGIN, SCREEN, SHARED, TERM, P, laws, lower, noise

from spec.records import goal

SEASONS = 2000
NEED = goal(P, 1)
MISS = TERM + 1


def first(x):
    """X15 floating-point approximation, with screening and the seal of X2."""
    wealth = np.ones((len(P["bets"]), len(x)))
    result = np.full(len(x), MISS)
    for r in range(TERM):
        y = np.clip(x[:, r], -CAP, CAP) - MARGIN
        path = wealth[:, :, None] * np.cumprod(1 + np.array(P["bets"])[:, None, None] * y, axis=2)
        mean = path.mean(0)
        full = mean[:, SCREEN - 1] >= FLOOR
        hit = np.where(full, mean.max(1), mean[:, :SCREEN].max(1)) >= NEED
        result[hit & (result == MISS)] = max(r + 1, P["sealed_rounds"] + 1)
        wealth = np.where(full, path[:, :, -1], path[:, :, SCREEN - 1])
    return result


def races(rng, law, shared):
    def draw(gain):
        return first(noise(rng, law, shared, SEASONS, TERM) + gain)

    null = np.array([draw(0) for _ in range(P["max_entries"])])
    for gain in (0, 0.02, 0.03, 0.05, 0.10):
        genuine = draw(gain) if gain else None
        for entries in (1, 10, 100, P["max_entries"]):
            if genuine is None:
                times = null[:entries].min(0)
            else:
                rival = null[: entries - 1].min(0, initial=MISS)
                times = np.where(genuine < rival, genuine, MISS)
            passed = times[times < MISS]
            upper = 1 - lower(SEASONS - len(passed), SEASONS)
            yield {
                "entries": entries,
                "gain": gain,
                "passes": len(passed),
                "rate": len(passed) / SEASONS,
                "upper95": round(upper, 8),
                "median_round_if_pass": float(np.median(passed)) if len(passed) else None,
            }


if __name__ == "__main__":
    seed = 20261226
    rng = np.random.default_rng(seed)
    samples = {name.split()[0]: (law, SHARED) for name, law in laws().items() if name.endswith(" x1")}
    if sys.argv[1:]:
        # E3 supplies paired savings and the measured common variance fraction.
        live = json.loads(Path(sys.argv[1]).read_text())
        samples = {name: (np.array(d["saving"]) - np.mean(d["saving"]), [d["shared"]]) for name, d in live.items()}
    rows = [
        {"domain": name, "shared": shared, **row}
        for name, (law, levels) in samples.items()
        for shared in levels
        for row in races(rng, law, shared)
    ]
    report = {"seed": seed, "seasons": SEASONS, "goal": NEED, "term": TERM, "cells": rows}
    if sys.argv[1:]:
        print(json.dumps(report))
    else:
        (HERE / "power.json").write_text(json.dumps(report) + "\n")
