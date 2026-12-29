# X9 and X10. Term of an entry, screening and the large task

Question, values and rule of choice were written down before the first run. [`x9.py`](x9.py) plays 20,000 histories in every cell, the same for every option, and writes [`x9.json`](x9.json).

| Question | What the rule of choice gives |
|---|---|
| Screening after 6 tasks | Stays. It delays the median by at most one round and saves 42% to 70% of the tasks |
| Term of an entry | 10 rounds, by a margin of 3 points. An older rule refuses 10. **Kept at 20** by decision, not by this rule |
| A task above 256 MiB | In every third round instead of every round. **Not changed:** with the load of a run as version 2 of the rules counts it, the rule of choice keeps it in every round |

`rules.toml` has not been changed. The reasons for each decision stand with its section below.

## Term

Share of real gains that an entry proves within its term, with screening and 3% of the noise shared by a round. In brackets the 95% interval.

| Domain | Gain | Median round | Term of 10 | Term of 20 | Term of 30 |
|---|---:|---:|---:|---:|---:|
| Native software | 5% | 7 | 83.0% (82.5 to 83.5) | 99.5% | 100.0% |
| Android | 5% | 6 | 99.9% | 100.0% | 100.0% |
| AI weights | 5% | 6 | 100.0% | 100.0% | 100.0% |
| Native software | 3% | 23 | 11.6% (11.2 to 12.1) | 43.0% (42.3 to 43.7) | 65.1% (64.4 to 65.8) |
| Android | 3% | 12 | 27.9% | 95.7% | 99.9% |
| AI weights | 3% | 12 | 30.3% | 98.7% | 100.0% |

The rule of choice asks for 80% of the 5% gains in every domain, and a term of 10 is enough for that. `tests/test_rules.py` also asks that the median proof of a 3% gain lies within the term, and refuses 10. It counts only the histories that end with a proof (14 rounds in native software); over all histories the median is 23. So it excludes 10 and does not prove 20, and it admits 30 as well. We wrote down before the run that the choice is open again in this case. The term stays at 20 by judgement: with 30, an entry that does not prove itself holds its place 50% longer, for a 3% gain that is proven in 65% instead of 43% of the cases.

- With 10 rounds most gains of 3% would be sent away: seven of ten in Android and AI weights, nearly nine of ten in native software.
- 83% in native software rests on the noise of 28 pairs. The interval counts the histories, not the choice of these pairs. With 30% of the noise shared it is 74.8%.
- Twenty rounds do not settle it either: a gain of 3% in native software is proven in 43% of the cases only. None of the three terms reaches 80%.
- A round is a day, so a term of 20 is 20 days. AI weights runs in every third round from rules version 2 on: its term of 20 takes 60 days, and the median proof of a 5% gain takes 18.

## Screening

Median round of the first pass, without and with screening, 3% shared:

| Gain | Native software | Android | AI weights |
|---|---:|---:|---:|
| 3% | 22, 23 | 12, 12 | 12, 12 |
| 5% | 7, 7 | 6, 6 | 6, 6 |

Tasks that screening saves in a round of all three domains. The start line and the holder always run all 24. The entries are real tools on recorded pairs, each equally often.

| Entries in each domain | 5 | 20 | 128 |
|---|---:|---:|---:|
| Early in a contest, the holder is HDiffPatch | 33.1% | 42.1% | 45.6% |
| Late in a contest, the holder is the strongest tool | 50.6% | 64.4% | 69.8% |
| Every entry is a copy of the holder | 48.2% | 61.4% | 66.5% |

A tool that is clearly worse runs 6 tasks in nearly every round, a copy of the holder 7.8 on average, and one that wins runs all 24 until it does. Screening also costs a little: within 20 rounds it loses 2 points of the 3% gains in native software, and 0.2 points or less in the other domains.

## The large task

`max_run_bytes` leaves room for 7 entries that enter all three domains, beside the start line and the holder. With a Firefox update of 774 MiB in the round there is room for 5. One such task in every third round instead of every round therefore lets 1.3 more entries run on average, and the rule asks for 1.

- With up to 5 such entries nothing changes while two codecs always run: they fit in both cases. While the holder before still runs as a third, 6 fit without Firefox and 4 with it. Entries that catch up on sealed rounds need room for those too, which is not counted here.
- 1 of the 24 native tasks of the recorded day 2026-12-25 was above 256 MiB. It had 299 MiB, far less than Firefox.
- That day gives a mean of 41 MiB for a native task. Our plan for the servers counts with 70, from four sources.

**Later, 2026-12-28.** The numbers above count only the bytes of a task. Most of the fuel of a job does not depend on the size, so version 2 of the rules, which is being written, counts 370 MiB for every task beside its bytes ([study](../two-jobs/README.md)). Then 7 entries fit without a Firefox update and 6 to 7 with it. One such task in every third round lets at most 0.7 more entries run on average, and the rule asks for 1. So it stays in every round.

## What this does not show

- The histories have one real gain each. Miners who improve their codec during a term are not in them.
- The first test of an entry needs a wealth of 5,120. Every later test needs twice as much as the one before, and takes longer than these numbers say.
- The tools are ours and public ones. What miners send may differ.

## Repeat

```sh
uv run --locked --with numpy python research/term-and-screening/x9.py
```

It takes a few minutes with three processes; `THREADS=1` uses one. The program compares 40 histories of every cell, with and without screening, with `spec/records.py` and stops if one differs. The first run stopped there: in 1 of 1,440 comparisons a history passed a round early, because the program did not round a saving down to a millionth as the rules do. No result had been written by then. A review found a second fault after the first result: the mean savings of the tools were 1.16 times too large in the part on cost. The numbers above are from the corrected program; before, the two rows of tools were up to 1.2 points higher. The part on the term was not affected.
