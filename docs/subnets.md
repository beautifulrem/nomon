# Other subnets

**Reader:** somebody who runs a subnet that moves model files. **Questions:** would this shrink our downloads, what would we have to do, and what is not shown? **Owner:** Nomon maintainers. **Source:** `research/weight-steps/`, `research/score/`. **Review:** 2027-01-17.

Some subnets pass AI models around: a miner trains a model, and every validator downloads all of it. Whoever has the parent needs only a patch.

## What was measured

One submission of subnet 127, with its parent at hand: 1,705,971,840 bytes of numbers became a patch of 553,286,540 bytes. That is 32% of the size. The study (`research/weight-steps/`) has the machines and the times.

Only the numbers were packed. The restored bytes were compared with the original by hash.

## The daily line

Not on this page yet. The plan is one row for each new model: its commitment on chain, full size, patch, seconds, and match or mismatch.

## What you would do

1. The miner, or anybody who has both models, makes the patch.
2. The patch lies beside the model. The model stays where it is.
3. A validator that has the parent fetches the patch, and compares the hash of the result with the one that it knows.
4. If anything fails, it downloads the whole model as today.

Nothing of your scoring changes, and nobody has to trust us: the hash decides. The tool for whole models is not on `main` yet, so there is no command to copy here.

## Where it does not help

- Low-rank updates. They are smaller than any patch.
- A long training run. Too many numbers have changed.
- A fast line. If the download takes a minute, packing costs more than it saves.
- A validator without the parent.

## No agreement

**No subnet has agreed to anything or uses this.** We read public data only. The saved money is small: [question 2 of the jury](jury.md#q2-who-pays-when-open-source-tools-are-free) works it out.
