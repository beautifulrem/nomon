# Submission and commitment

**Reader:** someone who writes a tool that submits. **Questions:** what exactly is committed, when does it open, and in which order is it checked? **Owner:** Nomon maintainers. **Source:** `spec/entries.py`, `spec/formats.py`. **Review:** 2027-01-17.

A miner commits one text, the **claim**. [Formats, section 2](../formats.md#2-submission-on-chain) has its bytes:

```text
n1r|<domains>|<manifest hash>|<hotkey>|<base address>
```

The claim is encrypted with a time lock before it goes on chain. The bundle itself never goes on chain, only the hash of its manifest.

## Rules

| Rule | What must hold | Test |
|---|---|---|
| `submission.1` | A commitment belongs to the first cutoff after its block. One inside the cutoff block belongs to the next round | `tests/test_entries.py::test_a_commitment_belongs_to_the_first_cutoff_after_its_block` |
| `submission.2` | A seal must keep until the tasks of the sealed rounds are drawn. One that opens sooner is `C_EARLY` | `tests/test_entries.py::test_a_seal_that_opens_sooner_is_refused` |
| `submission.3` | A hotkey needs a UID at the cutoff, and has one entry in a season | `tests/test_entries.py::test_a_hotkey_needs_a_place_and_has_one_entry_per_season` |
| `submission.4` | The hotkey in the claim must be the one that committed it | `tests/test_entries.py::test_a_wrong_claim_is_refused` |
| `submission.5` | A claim that opens after the opening window is late, whatever it says | `tests/test_entries.py::test_a_claim_that_opens_after_the_last_moment_is_late_whatever_it_says` |
| `submission.6` | An overwritten commitment still counts, if it stood at the cutoff | `tests/test_chain.py::test_a_commitment_inside_the_cutoff_block_does_not_replace_an_entry` |
| `submission.7` | Every byte of the four files must have the hash that the manifest names | `tests/test_fetch.py::test_one_changed_bit_is_refused` |
| `submission.8` | The licence is on the list, and its text is not empty | `tests/test_entries.py::test_another_licence_or_one_without_its_text_is_refused` |
| `submission.9` | Entries are ordered by their commitment, and ours come last | `tests/test_entries.py::test_entries_come_in_the_order_of_their_commitments_and_ours_last` |

## Numbers

<!-- begin rules-submission -->
| Parameter | Value | Unit |
|---|---|---|
| `sealed_rounds` | 3 | rounds |
| `open_blocks` | 1,800 (180 on localnet) | blocks after the cutoff |
| `reveal_reserve_blocks` | 600 (60 on localnet) | blocks |
| `time_lock` | 1 | 1 time-locked claim on chain, 0 hash at the cutoff and the claim itself after the seal |
| `max_entries` | 128 | entries per season and domain; an entry has one stake for all its tests, also when the holder changes |
| `season_rounds` | 30 (3 on testnet, 3 on localnet) | rounds |
<!-- end rules-submission -->

<!-- begin rules-bundle -->
| Parameter | Value | Unit |
|---|---|---|
| `max_packer_bytes` | 16,777,216 | bytes |
| `max_unpacker_bytes` | 4,194,304 | bytes |
| `max_manifest_bytes` | 65,536 | bytes |
| `max_redirects` | 3 | redirects of one download, or of one question to a source |
| `max_first_byte_seconds` | 60 | seconds from asking one address to the head of its reply |
| `max_bundle_seconds` | 600 | seconds for the four files of a bundle together |
<!-- end rules-bundle -->

## Two forms, one switch

`time_lock` chooses the form. With 1 the chain opens the claim by itself. With 0 the miner first commits a hash and shows the claim after the seal. The reference program checks both forms, but our engine and `nomon submit` take only the first. The measured seals are in the study (`research/time-lock/`).

## Check your encoder

`read_text`, `is_entry`, `enter`, `open_claim` and `manifest` in the [vectors](index.md#prove-that-your-program-follows-it) hold good and bad texts with the expected answer or code. To write a commitment without our tool, encode the vectors first.
