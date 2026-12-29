# Rounds

**Reader:** someone who doubts a result. **Questions:** which rounds are published, what does a round contain, and how do I check one? **Owner:** Nomon maintainers. **Source:** the round folders, `spec/formats.py`. **Review:** 2027-01-17.

## Published rounds

<!-- begin rounds -->
Testnet: not yet. No round is published.
<!-- end rounds -->

The list above has the rounds with all their tasks. A trial with one update came first:

<!-- begin trial -->
Round 1 on testnet had one task: mp3diags from 1.5.01-2+b6 to 1.5.01-2+b7, a package of Debian. Our own codec needed 45,118 bytes for it. All weight was burned, as the chain says in blocks 8,752,886 and 8,752,917.
<!-- end trial -->

Its files, with the signatures of the validator, are in `research/thin-line/round-1/`. The texts that stand on chain for this trial do not count for the record book. It begins at `from_round` of the first validator in `networks.toml`, and every round before that is void.

## What a round folder holds

Each round is a folder of static files, and [formats, section 5](formats.md#5-round-files) gives every key. The folder does not change after it is published. A correction is a new folder that names the old one, and both stay.

| Question | File |
|---|---|
| Which block closed the round, and which block drew the tasks? | `round.json` |
| Which updates were the tasks, and which were passed over with which code? | `tasks.json` |
| What did each codec need for each task? | `results.json` |
| How did the evidence of each entry change? | `evidence.json` |
| Who holds the record, and what was proven? | `records.json` |
| Who is paid, and what is burned? | `weights.json` |
| What does the chain show? | `chain.json` |

## How to check one

The quick way needs no installation: [check a round in the browser](../website/src/check-round.html). It covers step 3. The full way:

1. Look up the two blocks of `round.json` on chain. The cutoff has to come before the tasks were drawn.
2. Order the candidates with the hash of the selection block.
3. Compute evidence, records and weights from `results.json`. The [Go checker](https://github.com/beautifulrem/nomon/tree/main/checker) does this without our Python code.
4. Run the codecs on the original files. Only this step shows that the sizes in `results.json` are true.

[Recompute a result](validate/recompute.md) has the commands for step 4, for the one update of the trial. For a round with all its tasks there is no single command yet.
