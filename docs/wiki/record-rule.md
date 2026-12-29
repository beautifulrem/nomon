# Noise and the record rule

**Reader:** a miner who waits for a record with a better codec. **Questions:** why is 'two percent better, three times' not enough, and how long does a real gain take? **Owner:** Nomon maintainers. **Source:** `research/record-rule/`, `spec/records.py`. **Review:** 2027-01-17.

## Two equal codecs never tie

On one update the first wins, on the next the second. We compared pairs of real methods of about the same strength. Their difference on a single task spreads by 10.7% in native software, 6.7% for Android and 5.8% for AI weights (measured, 70 tasks). A gain of 3% hides in that easily.

## What happens to simple rules

"Two percent better for three rounds in a row" sounds strict. In a simulation, codecs with **no gain at all** met it in 10.8% of the seasons in native software. Whoever sends enough entries wins by luck.

Others met the same effect (read):

- In a contest for DEFLATE programs in 2026, the program with the smallest output kept 7% of its lead on new data ([results](https://conjectures.io/blog/deflate-competition-results)).
- In a contest of AI models, 56 leaders were tested again. Their mean lead fell from 1.79 to 0.04 points.

## The betting test

Think of a gambler who bets on each task that the new codec is better by more than a margin. The odds are fair if it is not. A gambler with fair odds rarely gets rich: the chance to ever reach 5,120 times the stake is at most 1 in 5,120 (Ville's inequality). So wealth is evidence, and one may look at it after every task without spoiling it.

[Records and scoring](../spec/scoring.md) has the rule, and [scoring explained](../concepts/scoring.md) an example.

## How long a real gain takes

<!-- begin provable-gain -->
| Domain | Gain over holder | Passes (0% shared noise, 1 entry) | Pass rate | Median round if pass |
|---|---|---|---|---|
| native | 2% | 27 / 2,000 | 1.35% | 16 |
| native | 5% | 2,000 / 2,000 | 100.00% | 8 |
| android | 2% | 239 / 2,000 | 11.95% | 18 |
| android | 5% | 2,000 / 2,000 | 100.00% | 6 |
| weights | 2% | 312 / 2,000 | 15.60% | 18 |
| weights | 5% | 2,000 / 2,000 | 100.00% | 6 |
<!-- end provable-gain -->

## What depends on independence

The guarantee holds if tasks do not go wrong together. Ten updates of one project do: they share 18% to 46% of their noise (archived: 1,641 pairs of earlier work). So a project gives one task at most. Between the tasks of a round it was 0% to 3%, in the same data. At 30% the guarantee fails ([table](../spec/scoring.md#how-often-is-a-record-false)).

## Repeat it

<!-- run -->
```sh
uv run --locked python research/paper_numbers.py E2
```

The scripts that made the numbers lie in `research/record-rule/`: `simulate.py`, `bets.py` and `power.py`.
