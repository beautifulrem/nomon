# Records and scoring

**Reader:** someone who recomputes a record. **Questions:** when does an entry take the record, how is credit counted, and how often is that wrong? **Owner:** Nomon maintainers. **Source:** `spec/records.py`, `spec/rewards.py`, `research/record-rule/`. **Review:** 2027-01-17.

[Scoring explained](../concepts/scoring.md) has the example. This page has the rules.

## The betting test

An entry starts with a wealth of 1 for each bet and margin. After each task, wealth is multiplied by `1 + bet × (saving − margin)`. An entry without a real gain expects its wealth not to grow, so a large wealth is evidence. `spec/records.py` computes it in whole numbers and rounds down.

- The record needs a mean wealth of `max_entries / season error`, doubled for the first test of an entry and doubled again for each new one.
- The tasks count in a fixed order: by round, then by index.
- The proven gain is the largest margin of the ladder at which the wealth has reached the goal.

<!-- begin rules-records -->
| Parameter | Value | Unit |
|---|---|---|
| `margin_ppm` | 10,000 | ppm of the record's cost |
| `ladder_step_ppm` | 5,000 | ppm of the record's cost |
| `cap_ppm` | 250,000 | ppm of the record's cost |
| `bets` | [1, 2] | bets on each task; the evidence is the mean of their wealth |
| `season_error_ppm` | 50,000 | ppm, probability |
| `max_entries` | 128 | entries per season and domain; an entry has one stake for all its tests, also when the holder changes |
| `term_rounds` | 20 | rounds in which the domain ran and the entry was scored, sealed ones included |
| `growth_rounds` | 20 | rounds after a record in which its proven gain, and so its pay, can still grow |
| `wait_rounds` | 3 | rounds after the first pass |
| `screen_tasks` | 6 | tasks at the start of a round |
| `screen_wealth_ppm` | 500,000 | ppm of the starting wealth, at the lowest margin |
<!-- end rules-records -->

## Rules

| Rule | What must hold | Test |
|---|---|---|
| `scoring.1` | A copy proves nothing, and a real gain is proven | `tests/test_spec.py::test_real_gain_is_proven_and_copy_is_not` |
| `scoring.2` | Without a gain the wealth does not grow on average | `tests/test_spec.py::test_wealth_is_a_fair_game` |
| `scoring.3` | All tests of an entry share one stake | `tests/test_spec.py::test_all_tests_of_an_entry_share_one_stake` |
| `scoring.4` | The earlier commitment comes first | `tests/test_records.py::test_ties_go_to_the_earlier_commitment_and_ours_come_last` |
| `scoring.5` | A winner waits a little for an earlier entry that it could have read | `tests/test_records.py::test_a_later_entry_waits_for_an_earlier_one_that_it_could_have_read` |
| `scoring.6` | When the holder changes, every other entry begins again, with new evidence | `tests/test_records.py::test_a_second_record` |
| `scoring.7` | A gain that was paid once is not paid again to a later codec | `tests/test_record_ends.py::test_what_two_failed_records_were_paid_is_credited_to_nobody_again` |
| `scoring.8` | Splitting a gain over hotkeys or over time pays no more than the whole, up to the full level | `tests/test_pay.py::test_no_split_over_hotkeys_and_over_time_pays_more_than_the_whole` |
| `scoring.9` | A void round changes nothing | `tests/test_records.py::test_a_void_round_changes_nothing` |
| `scoring.10` | Below the full level pay is in proportion to the credit | `tests/test_spec.py::test_rewards_are_linear_below_full_gain` |

## Credit and pay

A gain becomes credit through a logarithm, so that two steps of 5% earn as much as the one step that they add up to. Credit fades by a fixed part in each round.

<!-- begin rules-rewards -->
| Parameter | Value | Unit |
|---|---|---|
| `full_gain_ppm` | 100,000 | ppm of the record's cost |
| `standing_ppm` | 20,000 | ppm of full_gain_ppm, counted for the holder of the record on top of its live gains |
| `decay_ppb` | 977,159,968 | ppb per round |
| `dry_rounds` | 60 | calendar rounds without a newly credited record in the domain |
| `dry_share_ppm` | 500,000 | ppm of normal domain pay left during a drought |
| `start_cap_ppm` | 1,500,000 | ppm of natural-log gain over the start line; ceiling of the start-line credit bound |
<!-- end rules-rewards -->

What a domain does not pay is burned.

## How often is a record false?

A simulation let entries **without any gain** play 2,000 seasons. *Shared noise* says how much the tasks of one round go wrong together. The method uses the noise that two real codecs showed on the pairs of the domain study.

<!-- begin false-records -->
| Domain | Shared noise | Entries in the season | Seasons with a false record | Upper limit, 95% |
|---|---|---|---|---|
| native | 0% | 1 | 0 of 2,000 | 0.15% |
| native | 0% | 128 | 0 of 2,000 | 0.15% |
| native | 3% | 1 | 0 of 2,000 | 0.15% |
| native | 3% | 128 | 1 of 2,000 | 0.24% |
| native | 30% | 1 | 142 of 2,000 | 8.12% |
| native | 30% | 128 | 1,999 of 2,000 | 100.00% |
| android | 0% | 1 | 0 of 2,000 | 0.15% |
| android | 0% | 128 | 0 of 2,000 | 0.15% |
| android | 3% | 1 | 0 of 2,000 | 0.15% |
| android | 3% | 128 | 0 of 2,000 | 0.15% |
| android | 30% | 1 | 22 of 2,000 | 1.57% |
| android | 30% | 128 | 1,516 of 2,000 | 77.37% |
| weights | 0% | 1 | 0 of 2,000 | 0.15% |
| weights | 0% | 128 | 0 of 2,000 | 0.15% |
| weights | 3% | 1 | 0 of 2,000 | 0.15% |
| weights | 3% | 128 | 0 of 2,000 | 0.15% |
| weights | 30% | 1 | 12 of 2,000 | 0.97% |
| weights | 30% | 128 | 894 of 2,000 | 46.56% |
<!-- end false-records -->

Our measured pairs shared 0% to 3% of their noise within a round (study (`research/record-rule/`)). At 30% the bound does not hold. The noise is that of the study, so this table is a simulation, not an observation.
