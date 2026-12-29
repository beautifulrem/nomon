# Stake steering

**Reader:** someone who recomputes the claims of a season. **Questions:** which stake counts, how is a claim computed, and in which order do the limits apply? **Owner:** Nomon maintainers. **Source:** `spec/steering.py`, `nomon/preferences.py`. **Review:** 2027-01-17.

[Stake steering explained](../concepts/steering.md) has the idea and a table. [Formats, section 6](../formats.md#6-preference-of-a-staker) has the text that a staker signs.

## The computation

1. Read the alpha of every coldkey at three finalized blocks. Take the smallest of the three.
2. Leave out the coldkeys that `networks.toml` marks as the owner's. The rest is the total.
3. The support of a domain is the sum of stake times preference, divided by the total. A coldkey without a preference counts in the total and supports nothing.
4. The wish of a domain is `domain_cap × support / (half_support + support)`.
5. If all wishes exceed the pool, each is cut in proportion.
6. A claim moves towards the wish by at most `season_step`.
7. If falling claims have not made room yet, rising ones wait.
8. The first mechanism follows the base weights. The second one holds the claims. What is not claimed follows the base weights too.

<!-- begin rules-steering -->
| Parameter | Value | Unit |
|---|---|---|
| `steer_pool_ppm` | 300,000 | ppm of miner emission |
| `domain_cap_ppm` | 200,000 | ppm of miner emission |
| `season_step_ppm` | 50,000 | ppm of miner emission per season |
| `half_support_ppm` | 100,000 | ppm of the subnet's alpha stake, owner excluded |
| `season_rounds` | 30 (3 on testnet, 3 on localnet) | rounds |
| `max_preference_bytes` | 4,096 | bytes |
<!-- end rules-steering -->

## Rules

| Rule | What must hold | Test |
|---|---|---|
| `steering.1` | Without a preference both mechanisms follow the base weights | `tests/test_spec.py::test_no_preferences_means_base_weights` |
| `steering.2` | The caps hold for every history | `tests/test_spec.py::test_caps_hold_for_random_histories` |
| `steering.3` | Support of `half_support` gives half of the cap | `tests/test_spec.py::test_half_support_gives_half_the_cap` |
| `steering.4` | Splitting a wallet changes nothing | `tests/test_spec.py::test_splitting_a_wallet_changes_nothing` |
| `steering.5` | Stake that is there at one or two of the three blocks moves nothing | `tests/test_steering_attacks.py::test_flash_stake_at_any_one_or_two_snapshots_moves_nothing` |
| `steering.6` | A message is good once, in one season, on one subnet | `tests/test_preferences.py::test_a_message_that_was_used_is_refused` |
| `steering.7` | A message in any block of a season counts from the next season on | `tests/test_preferences.py::test_a_message_in_the_first_or_the_last_block_of_a_season_counts_from_the_next` |
| `steering.8` | Nobody can silence a staker by claiming the address as a hotkey | `tests/test_preferences.py::test_nobody_can_silence_a_staker_by_making_the_address_their_hotkey` |
| `steering.9` | A changed, moved or removed entry of the log is noticed | `tests/test_preferences.py::test_a_changed_entry_is_noticed` |

## Vectors

`steer`, `season_at`, `snapshot_blocks` and `read_preference` in the [vectors](index.md#prove-that-your-program-follows-it).
