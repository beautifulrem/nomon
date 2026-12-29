# Mining overview

**Reader:** someone who thinks about mining. **Questions:** should I mine, what does it cost, what could it bring, and why might I earn nothing? **Owner:** Nomon maintainers. **Source:** `spec/rewards.py`, `research/money/ranks.json`, `deploy/costs.py`. **Review:** 2027-01-17.

A miner here is a programmer, not a machine. You hand in a codec once. Validators run it. There is no server to keep up and nothing to win with a faster computer.

## Who should not do it

- You need income that you can plan with. Most entries earn nothing.
- You do not write low-level code or like to measure.
- Your best idea is to call an existing compressor. The start line already does that.
- You cannot publish your source. A winning codec has to be open.

## The way

1. [Build a codec](build-a-codec.md) from the sample.
2. [Test it](test-locally.md) with the runner of a round.
3. [Register and submit](submit.md). The entry stays sealed for some rounds.
4. [Follow it](after-submission.md).
5. Read the [rules and terms](rules.md) before you register.

## What it costs

| What | How much | Comes back? |
|---|---|---|
| Registration of a hotkey | the price of the moment: `btcli subnets burn-cost N`, where N is the number of the subnet | no |
| Computing for your own tests | cents, for the workloads of [our calculator](../jury.md#q4-what-does-a-validator-spend-compared-with-a-miner-and-can-junk-exhaust-it) | no |
| Hosting four files | a static host. They have to be there while the entry opens | no |
| Your time | by far the most | no |

## What a record could bring

The testnet pays nothing of value. This table asks: what would the only record of a domain be paid at the prices of rank 48 and rank 80?

<!-- begin miner-income -->
Prices of block 9,818,865 on mainnet, 2026-12-28 04:07 UTC: one alpha was worth 0.0067 TAO at rank 48 and 0.0032 at rank 80. Miners share 41% of the 7,200 alpha of a day. At the rate of that block 20.5 and 2.8 TAO a day entered the two pools, so nobody could have sold more than that for long without a lower price. Read the TAO columns as an upper limit.

**On a new subnet they are far too high.** The pools of rank 48 and rank 80 held 15,171 and 9,894 TAO. A new subnet begins with less than 200, and the chain gives almost no TAO to so small a pool: the 7 started subnets below 200 got 0.004 TAO a day together, at the rate of that block. The chain multiplies the price of a subnet by `pool / (pool + 1,000 TAO)` before it shares out new TAO. So hardly anything stands behind the alpha of a record there except what other people pay for it. A rank by price says nothing about the size of the pool: 17 of the first 80 subnets had less than 1,000 TAO in theirs.

| Domain | Proven gain | Alpha on the first day | Alpha in 30 days | in TAO at rank 48 | in TAO at rank 80 |
|---|---|---|---|---|---|
| native | 3% | 335 | 7,509 | 50.5 | 24.3 |
| native | 5% | 551 | 12,221 | 82.3 | 39.6 |
| native | 10% | 1,033 | 24,293 | 163.5 | 78.7 |
| native | 25% | 1,033 | 30,996 | 208.6 | 100.4 |
| android | 3% | 383 | 8,582 | 57.8 | 27.8 |
| android | 5% | 629 | 13,967 | 94.0 | 45.3 |
| android | 10% | 1,181 | 27,764 | 186.9 | 90.0 |
| android | 25% | 1,181 | 35,424 | 238.4 | 114.8 |
| weights | 3% | 240 | 5,364 | 36.1 | 17.4 |
| weights | 5% | 393 | 8,730 | 58.8 | 28.3 |
| weights | 10% | 738 | 17,352 | 116.8 | 56.2 |
| weights | 25% | 738 | 22,140 | 149.0 | 71.7 |
<!-- end miner-income -->

The functions are those that a round uses. To repeat it, run `research/money/ranks.py` and then `deploy/pages.py`. The [calculator](../../website/src/calculate.html) takes your own numbers. **This is no promise.** It leaves out that others compete, that the chain gives almost no new TAO to a subnet with a small pool ([what a small pool gets](../concepts/emission.md#what-a-small-pool-gets)), and that your first proof takes days. Your price is the one on the day when you sell.

## Why you may earn nothing

1. Your gain is real but small. A gain of 2% mostly ends unproven ([scoring](../concepts/scoring.md)). In simulations with the noise of real pairs, a gain of 3% in native software was proven within the 20 rounds of an entry in only 43% of the cases; in Android and AI weights it was 96% and 99%. A gain of 5% was proven in more than 99% in every domain ([study](../../research/term-and-screening/README.md)).
2. Another entry was committed earlier and proves the gain first.
3. One task of dozens restored a wrong byte, or ran out of fuel.
4. The four files could not be fetched when the seal opened.
5. Your hotkey uses the coldkey of the subnet's owner, or has lost its place.
6. Your record is old. Credit fades by half in 30 rounds.

## How to stop

Do nothing. An entry that is over needs no care. Do not give up the place of the hotkey while credit is being paid: without it the rest is gone (`R_LEFT`).
