"""Does it stop followers if code stays sealed for K rounds and is then tested on all of them at once?

A follower can first copy when the code opens, and its own entry is sealed as well.
"""

import json

import numpy as np
from payment import first, proven
from simulate import HERE, draw

RUNS, ROUNDS = 2000, 30


def overtakes(author, passes, earliest, late, extra):
    """How often a follower with `extra` more gain passes before the author, and in the same round."""
    f = first(proven(author[:, late:] + extra), 0)
    f = np.where(f < 99, np.maximum(f, earliest) + late, 99)
    return f"{(f < passes).mean():.1%}, tie {((f == passes) & (f < 99)).mean():.1%}"


def main():
    noise = {
        k: np.array(d["saving"]) - np.mean(d["saving"])
        for k, d in json.loads((HERE / "noise.json").read_text()).items()
    }
    print(
        "| Domain | Shared | Sealed for | 5% gain passes in | 15% gain passes in | Follower +1% first | Follower +2% first |"
    )
    print("|---|---:|---:|---:|---:|---:|---:|")
    for name, n in noise.items():
        for shared in (0, 0.03, 0.3):
            rng_runs = {g: draw(n, g, RUNS, ROUNDS, 24, shared) for g in (0.05, 0.15)}
            a = {g: first(proven(x)) for g, x in rng_runs.items()}
            for k in (0, 3, 4, 5):
                earliest = k + 1  # opened after k rounds, first scored with the round after them
                late = k + 1  # copied when it opens, entered at the next cutoff
                seen = {g: np.where(f < 99, np.maximum(f, earliest), 99) for g, f in a.items()}
                cells = " | ".join(overtakes(rng_runs[0.05], seen[0.05], earliest, late, e) for e in (0.01, 0.02))
                medians = " | ".join(f"{np.median(seen[g]):.0f}" for g in (0.05, 0.15))
                print(f"| {name} | {shared:.0%} | {k} | {medians} | {cells} |")


if __name__ == "__main__":
    main()
