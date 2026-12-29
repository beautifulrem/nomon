# X11, addition. How much two jobs at once slow each other down

Our server has two cores and runs two jobs at once. X11 had timed one job at a time and counted the two cores as twice one core. **That was wrong: with two at once, a real job takes 1.65 times as long.** Measured on 2026-12-28.

## Result

[`two_jobs.py`](two_jobs.py) runs one job alone and the same job twice at once, three times in turn. The jobs ran at the lowest priority on the server that judges our testnet rounds, 2 cores of an Intel Xeon Platinum 8255C, with no other run of ours beside them. The table has the mean time of one job in seconds, from the start to the end of the runner.

| Pair | Job | Alone | Two at once | Factor | Factor in each turn |
|---|---|---:|---:|---:|---|
| Native software, 98 MiB | pack | 37.38 | 61.21 | 1.64 | 1.65, 1.63, 1.63 |
| | unpack | 2.98 | 5.56 | 1.86 | 1.83, 1.87, 1.89 |
| | both | 40.37 | 66.77 | **1.65** | |
| Android, 54 MiB | pack | 19.05 | 31.32 | 1.64 | 1.63, 1.65, 1.65 |
| | unpack | 1.36 | 2.29 | 1.68 | 1.63, 1.70, 1.72 |
| | both | 20.41 | 33.61 | **1.65** | |
| None | a loop that uses no memory | 7.10 | 7.01 and 6.95 | 0.99 and 0.98 | |

The MiB are old and new tree together. The loop shows that the second core is a whole core. The codecs probably wait for the same memory and cache; that was not measured.

390 small jobs of our three start lines, which mostly compile, took 1.60 times as long with two workers on the same day.

## What follows for a run

The rules limit the work of a run with `max_run_bytes`, so that a round fits into 20 hours on this server. The hours below hold if every codec burns all the fuel that it gets, with version 1 of the rules, 18,000 MiB. `uv run python research/wasm-cost/rules.py` prints them.

| A run of nothing but | MiB of a task, mean | As X11 counted | With the factor |
|---|---:|---:|---:|
| Native software | 34.2 | 9.8 hours | 16.2 hours |
| Android | 18.2 | 17.7 hours | 29.2 hours |
| AI weights | 16.0 | 20.0 hours | 33.0 hours |

Bytes alone are also the wrong measure. A job gets a fixed amount of fuel and a part for each MiB, and the fixed part is worth 370 MiB, far more than most tasks have. **So version 2 of the rules, which is being written, counts 370 MiB for every task beside its bytes.** Then one limit holds for every mix of domains and sizes: 20 hours are enough for 263,264 MiB, and version 2 takes 262,300.

With the task sizes above, 7 entries in all three domains fit beside the start line and the holder. With an update of Firefox in the round it is 6 to 7.

## What this does not show

- It is one server, two pairs and our own codecs. There is no pair of AI weights among them.
- The hours use the mean speed of our start line for native software on this server, 6.6 billion fuel a second. A codec that is slow for its fuel, for example because it jumps about in memory, takes longer. A single job ends at a third of that speed (`min_fuel_per_second`), so 20 hours is what we plan with, not a proven bound.
- The sizes are 24 tasks of one recorded day for native software, 20 recorded pairs for Android, and full samples for AI weights.

## Repeat

The head of [`two_jobs.py`](two_jobs.py) has the commands. [`native.jsonl`](native.jsonl) and [`android.jsonl`](android.jsonl) hold every run.

- **Native software:** `pdd-cli` 0.2.11 to 0.2.12 from PyPI, task 13 of the draw of 2026-12-27. The new tree has the SHA-256 `ff47389e…5b49cc`. The modules are those of `codecs/start/native`.
- **Android:** `org.emunix.insteadlauncher` from F-Droid. The new tree has the SHA-256 `bc688d00…db1ae9`. The modules are those of `codecs/start/android`.
- In every second turn the two jobs at once come first, so that a slow moment of the machine does not always hit the same side.
- After the native run the script was moved here, and it now takes the two trees as files instead of making them from the draw. What it times did not change. The Android run used the script as it is here.
