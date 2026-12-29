# Weights and chain mapping

**Reader:** someone who compares the chain with a round. **Questions:** how do shares become weights, what happens to a missing hotkey, and what do we assume about the chain? **Owner:** Nomon maintainers. **Source:** `spec/weights.py`, `research/money/`. **Review:** 2027-01-17.

## From shares to two vectors

1. In each domain, credit gives each hotkey a share. What nobody earned is vacant.
2. Each mechanism has its own mix of domains ([stake steering](steering.md)).
3. The part of a hotkey is the sum over the domains, rounded down once.
4. Everything that is vacant goes to the hotkey of the subnet's owner. The chain pays no miner emission to that key, so the part is burned. A vector is therefore never empty.
5. Just before sending, hotkeys are turned into UIDs at a finalized block. The part of a hotkey that is gone goes to the owner's.
6. Values are scaled so that the largest is 65,535, with ties to even. Zeros are left out.

## Rules

| Rule | What must hold | Test |
|---|---|---|
| `weights.1` | If all domains are vacant, everything is burned and the vector is not empty | `tests/test_weights.py::test_all_domains_vacant_burns_everything_to_the_owner_and_is_never_empty` |
| `weights.2` | A vacant domain burns its own part only | `tests/test_weights.py::test_several_domains_vacant_pays_only_the_active_domain_and_burns_the_rest` |
| `weights.3` | Each receiver is marked as outside, team or burned | `tests/test_weights.py::test_one_domain_vacant_sums_before_rounding_and_labels_team_outside_and_burned` |
| `weights.4` | A missing hotkey moves to the owner at the time of sending | `tests/test_weights.py::test_send_time_uid_resolution_moves_missing_hotkeys_to_owner_and_refuses_missing_owner` |
| `weights.5` | The scaled row is the one that the SDK would send | `tests/test_weights.py::test_quantize_u16_uses_ties_to_even_and_drops_zeros_like_sdk_normalize` |
| `weights.6` | The row that the chain stores is known before | `tests/test_weights.py::test_chain_upscale_u16_matches_subtensor_fixed_point_math` |
| `weights.7` | A signature is made for our own bytes only | `tests/test_outbox.py::test_a_caller_cannot_choose_the_bytes_that_are_signed` |
| `weights.8` | A publisher that is killed at any step loses nothing and sends nothing twice | `tests/test_outbox.py::test_a_publisher_that_is_killed_at_any_step_loses_nothing_and_sends_nothing_twice` |

## What we assume about the chain

Read in the source of runtime 602 and compared with recorded epochs on 2026-12-26. Runtime 603 changed none of the lines that we cite. Every upgrade of the runtime can.

- The age of weights counts from the block of the commit, not of its reveal.
- The chain withholds the miner incentive of the owner's keys. It burns it, or recycles it if a setting says so.
- A mechanism without any incentive gives its miner part to the validators. This is why a vector is never empty.
- Each mechanism gets its part of an epoch rounded down. The rest goes to the first one.

This command replays the recorded epochs against the formula:

<!-- run -->
```sh
uv run --locked python research/paper_numbers.py X14
```

[Emission and rewards](../concepts/emission.md) shows one epoch in full.

## Not yet

The publisher is not on `main`. What is there: `tests/localnet/test_localnet.py` seals both vectors on a chain of our own, waits until they open, and compares the rows.
