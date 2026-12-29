# AI weights

**Reader:** a miner who starts with AI models. **Questions:** why is a fine-tune close to its parent, when is a patch large, and which tools were compared? **Owner:** Nomon maintainers. **Source:** `research/weight-steps/`, `research/weight-factors/`, `research/weights-supply/`, `codecs/start/weights/`. **Review:** 2027-01-17.

## The file

Safetensors is a list of names, shapes and types, and then the numbers in one piece. Most models store them in BF16: 16 bits, of which 8 are the exponent and 7 the mantissa. BF16 is the front half of an ordinary 32-bit number.

## Why neighbours are close

Training moves each number a little. In a type with only 7 bits of mantissa, a small move often rounds to the same number, or to the next one. So it helps to read the bits as an integer that keeps the order of the numbers, and to send the difference. The [methods](methods.md#numbers-instead-of-bytes) page has a runnable example.

## Which steps are small?

Measured on public models of other subnets on 2026-12-24, patch in percent of the file:

| Pair | Numbers changed | Patch of our small codec | Best general tool |
|---|---:|---:|---:|
| Five steps of reinforcement learning | 3% to 6% | 0.8% to 1.9% | 2.2% to 4.0% |
| A fine-tune and its parent | 80% to 81% | 26.1% to 27.6% | 55.6% to 63.5% |
| A training cycle with large steps | 100% | 76.6% | 70.4% |

The last row says when to stop: if every number has moved far, no patch helps.

## Compared, and not compared

Compared: zstd, HDiffPatch, a format for changed positions that another subnet published, XOR, ordered differences. cmx ran on a few pairs.

Three public tools for model files ran on one piece of 8 MiB from the model of a subnet, on 2026-12-28. cmx left 3.48 MB, wdelta 3.52 MB, and BitX as its authors ship it 4.58 MB. Our start line left 3.48 MB of the same numbers. That is one sample, so it does not rank the tools. The commands are in `research/size/`.

**Not compared:** TensorDex. On other models a miner who beats our start line may still be behind cmx or wdelta.

## Are there enough new models?

Not every day. On four recorded days, 12-24 to 12-27, 10 to 16 models a day could become tasks, and a round needs 24. So under version 1 of the rules this domain would have had no full round on any of them. Three days together had 30 to 32, if a sample that is the same on both sides is taken again at another place. A proposal that builds on that is being prepared. The [study](../../research/weights-supply/README.md) has the counts and what they do not show.

## When a patch is the wrong tool

If a model was made by an update of low rank, the update itself is far smaller than any patch of the result. Whoever has it should send it. For some published fine-tunes one can find it again: in an estimate the difference of three of 35 was almost exactly of low rank. The estimate used floating point and has no decoder.

## Traps

- **The place counts.** Two tensors of the same shape may stand in another order.
- **Rounding.** A codec that computes with floating point may restore another bit on another machine. Use integers.
- **Shapes.** A task is a piece of numbers, and its path names only the type. The width of a row has to be found in the numbers.
