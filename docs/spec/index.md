# Specification

**Reader:** someone who writes a second implementation. **Questions:** what is binding, which text wins, and how do I prove that my program follows it? **Owner:** Nomon maintainers. **Source:** `spec/`, `vectors/`, `rules.toml`. **Review:** 2027-01-17.

The specification fixes what two honest validators must compute alike, down to the byte.

## Which text wins

1. **The code in `spec/`** and the numbers in `rules.toml`. Each round names the hash of both.
2. **[Formats](../formats.md)**: the bytes that are exchanged.
3. The pages of this section. They explain the first two and give every rule an identifier.
4. Every other page of this site.

If two of them disagree, the higher one counts, and the lower one has a mistake that we want to hear about.

## How to read a rule

Each page has a table of rules. A rule has an identifier such as `scoring.3`, one sentence, and the test that fails if the rule is broken. A test in `tests/test_site.py` checks that each named test exists.

`spec/` knows whole numbers and exact fractions only. No rule rounds with floating point.

## Prove that your program follows it

The test vectors are inputs with the exact answers of the rules. [The guide](../../vectors/guide.md) says how a program reads them.

<!-- begin vectors -->
| Rule | Cases | Of them refused | File |
|---|---|---|---|
| `cost` | 10 | 4 | `vectors/cost.jsonl` |
| `credit` | 8 | 2 | `vectors/credit.jsonl` |
| `decode` | 29 | 22 | `vectors/decode.jsonl` |
| `digest` | 21 | 0 | `vectors/digest.jsonl` |
| `domain_shares` | 5 | 0 | `vectors/domain_shares.jsonl` |
| `eligible` | 10 | 5 | `vectors/eligible.jsonl` |
| `enter` | 19 | 17 | `vectors/enter.jsonl` |
| `fix` | 24 | 0 | `vectors/fix.jsonl` |
| `is_entry` | 8 | 0 | `vectors/is_entry.jsonl` |
| `job_limits` | 18 | 3 | `vectors/job_limits.jsonl` |
| `licensed` | 21 | 11 | `vectors/licensed.jsonl` |
| `manifest` | 34 | 32 | `vectors/manifest.jsonl` |
| `open_claim` | 21 | 18 | `vectors/open_claim.jsonl` |
| `order` | 7 | 2 | `vectors/order.jsonl` |
| `order_entries` | 2 | 0 | `vectors/order_entries.jsonl` |
| `project` | 14 | 0 | `vectors/project.jsonl` |
| `read_preference` | 18 | 15 | `vectors/read_preference.jsonl` |
| `read_text` | 64 | 46 | `vectors/read_text.jsonl` |
| `result_row` | 12 | 2 | `vectors/result_row.jsonl` |
| `sample_offset` | 8 | 3 | `vectors/sample_offset.jsonl` |
| `season_at` | 4 | 0 | `vectors/season_at.jsonl` |
| `shares` | 6 | 0 | `vectors/shares.jsonl` |
| `snapshot_blocks` | 3 | 0 | `vectors/snapshot_blocks.jsonl` |
| `starts` | 20 | 0 | `vectors/starts.jsonl` |
| `steer` | 5 | 1 | `vectors/steer.jsonl` |
| `step` | 4 | 0 | `vectors/step.jsonl` |
| `tagged` | 4 | 0 | `vectors/tagged.jsonl` |
| `to_u16` | 12 | 1 | `vectors/to_u16.jsonl` |
| `tree` | 18 | 9 | `vectors/tree.jsonl` |
| `weights` | 12 | 5 | `vectors/weights.jsonl` |
<!-- end vectors -->

The [Go checker](../../checker) is a second implementation, written from the text, and passes them all. To compare your own program:

<!-- run -->
```sh
uv run --locked pytest -q tests/test_vectors.py::test_the_rules_still_give_the_published_answers
```

A rule without a vector: how a package is unpacked is tested with built archives in `tests/test_tree.py`; the sandbox has the tests of [its page](sandbox.md); reading the chain has recorded answers in `tests/test_chain.py`.

## The pages

| What | Page |
|---|---|
| What a miner signs and commits | [Submission](submission.md) |
| What a codec may call | [Codec interface](codec-interface.md) |
| How tasks are drawn | [Question selection](question-selection.md) |
| Where a codec runs | [Sandbox](sandbox.md) |
| What a result costs | [Verification and cost](verification.md) |
| Who takes the record | [Records and scoring](scoring.md) |
| What stake moves | [Stake steering](steering.md) |
| What goes on chain | [Weights](weights.md) |
| What is published | [Evidence bundle](evidence-bundle.md) |
| Native packages as tasks | [Native software](domains/native.md) |
