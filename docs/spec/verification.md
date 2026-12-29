# Verification and cost

**Reader:** someone who checks a score by hand. **Questions:** when is a result right, what does it cost, and what happens after a wrong byte? **Owner:** Nomon maintainers. **Source:** `spec/cost.py`, `nomon/tree.py`. **Review:** 2027-01-17.

## One task

1. The packer gets the old and the new tree and writes a patch.
2. The unpacker gets the old tree and the patch, in a new process, and writes a tree.
3. The SHA-256 of that tree must be the one of the new tree. Nothing is "almost right".

A package is unpacked to a [tree stream](../formats.md#4-tree-stream) first. So the comparison is about content. Names, order and bytes of the files count. Owner, time and permissions do not.

## Cost

```text
cost = bytes of the patch + bytes of framing + share of the unpacker
share of the unpacker = compressed size of unpack.wasm × unpacker_share_ppm / 1,000,000, rounded up
```

<!-- begin rules-cost -->
| Parameter | Value | Unit |
|---|---|---|
| `unpacker_share_ppm` | 10,000 | ppm of the unpacker's compressed size, charged to every task |
| `cap_ppm` | 250,000 | ppm of the record's cost |
<!-- end rules-cost -->

The saving of a challenger on a task is `(cost of the holder − own cost) / cost of the holder`, in ppm, rounded down, and never outside of plus or minus `cap_ppm`. [Scoring explained](../concepts/scoring.md) works out an example.

## Rules

| Rule | What must hold | Test |
|---|---|---|
| `verification.1` | A wrong hash is `X_HASH`: no numbers, and the largest loss for a challenger | `tests/test_cost.py::test_wrong_hash_is_x_hash_without_numbers_and_largest_loss_for_challenger` |
| `verification.2` | The first wrong result ends an entry, and ends the record of a holder | `tests/test_cost.py::test_end_to_end_wrong_hash_refuses_challenger_and_ends_holder_record` |
| `verification.3` | One flipped bit in a patch is refused | `tests/test_score.py::test_one_flipped_bit_in_the_patch_is_refused_with_its_code` |
| `verification.4` | One flipped bit in a module or a package is refused | `tests/test_score.py::test_one_flipped_bit_in_a_module_or_a_package_is_refused_with_its_code` |
| `verification.5` | The share of the unpacker is rounded up | `tests/test_cost.py::test_unpacker_share_rounds_up_and_matches_hand_calculation` |
| `verification.6` | The unpacker gets the old tree and the patch, and nothing else | `tests/test_score.py::test_the_unpacker_gets_the_old_tree_and_the_patch_and_nothing_else` |
| `verification.7` | A failed job has no numbers, only its code | `tests/test_cost.py::test_pack_and_unpack_failures_keep_their_code_and_clear_all_numbers` |
| `verification.8` | Sizes in one domain never change a score in another | `tests/test_cost.py::test_property_scaling_one_domains_sizes_never_changes_another_domains_score` |
| `verification.9` | A package that readers understand differently is no task | `tests/test_tree.py::test_zips_that_are_refused` |

## Failures of the host

A crash, a full disk or a stopped clock is no fault of the codec at first. The job runs again, at most twice. If it still fails, the task counts as failed for a challenger. Leaving it out would let a codec crash on purpose when it is about to lose. A task that our own start line fails counts for nobody.
