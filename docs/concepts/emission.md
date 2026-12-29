# Emission and rewards

**Reader:** someone who wants to know how alpha is split. **Questions:** who gets what, what is burned, and what can change? **Owner:** Nomon maintainers. **Source:** `research/money/`, `spec/weights.py`. **Review:** 2027-01-17.

This page makes no promise of income, yield, or future token value. Run `uv run --locked python research/paper_numbers.py X14` to compare the [payout calculation](../../research/money/payout.py) for subtensor runtime version 602 with the [recorded epochs](../../research/money/epochs-611.json).

## Current state

<!-- begin emission-status -->
Testnet, subnet 772: no record has run yet at block 8,762,246; no round credit or burned round share exists yet.
<!-- end emission-status -->

## One real testnet epoch

The replay below checks the payout formula against a real recorded testnet epoch from `research/money/epochs-611.json` (subnet 611 shares the same consensus settings as Nomon: Yuma 3, liquid alpha off, encrypted weights, two mechanisms):

<!-- begin epoch -->
Testnet subnet 611, block 8,733,264, runtime spec 602 (formula spec 602). Differences between formula and chain across all 10 recorded epochs: 0. Pots before the block: owner 64,618,356,498, miners 147,190,821,751, validators 122,068,781,197, root 25,122,040,554 rao.

| Destination | Rao of alpha |
|---|---|
| Owner cut, staked | 64,798,351,920 |
| Miners (mechanism 0 + mechanism 1) | 147,600,824,040 |
| Validators (takes) | 22,033,030,980 |
| Stakers behind validators | 100,375,809,793 |
| Burned | 0 |
| Recycled (root pot, no paid validator UID on root) | 25,191,983,267 |
| **Total** | **360,000,000,000** |
<!-- end epoch -->

Across all ten recorded epochs of subnet 611, every miner payout, validator take, pool share, burned amount, and recycled amount matched the chain to the last rao.

## Payout formula of runtimes 602 and 603

All amounts are whole rao (`10^9` rao per token). Rao of alpha and rao of TAO are different units.

1. **Per block:** alpha emission `E = 10^9 >> h`, where `h = floor(log2(1 / (1 - A / (21 * 10^15))))` and `A` is total alpha issuance. `E` is split by largest remainder into burn, recycle, owner, validator, miner, and Gamma slots (default vector: 0%, 0%, 18%, 41%, 41%).
2. **Root slot:** root takes a share out of the validators' slot based on `r = (X / (X + A)) * (V / M)` rounded down to 32 fractional bits, where `X` is root stake scaled by `tao_weight`. If smoothed prices of eligible subnets sum to 1 or less, this share is recycled immediately.
3. **Epoch block:** encrypted weights due in the block open first, block emission enters the four pots, and the pots empty in order: owner cut goes directly to the owner coldkey's stake; miner, validator, and root pots split across mechanisms by `floor(amount * share / 65535)` with the remainder to mechanism 0.
4. **Miners:** paid by incentive in UID order so the cumulative total equals `floor(budget * sum_so_far / sum)`. Any incentive assigned to a hotkey on the owner coldkey is withheld (burned, or recycled if configured).
5. **Validators and stakers:** scores sum across mechanisms, validator takes are floored at `floor(take * amount)`, and the remainder lifts the value of each validator's share pool.
6. **Burned vs recycled:** *burned* alpha remains counted in issuance; *recycled* alpha leaves issuance and can be emitted again later.

## What a small pool gets

Alpha is one thing, new TAO another. Miners, validators and owner are paid in alpha, and a started subnet creates one alpha a block whatever its size. The chain also shares out new TAO among the pools of all subnets, and that TAO is what stands behind the price of alpha.

Since runtime 603 the chain can lower the price of a subnet, before it shares out this TAO, by a factor that depends on the pool: `(pool - new money) / (pool + K)`. New money is what was bought lately and the registration lock, and it fades within weeks. `K` does not fade, and the root key of the chain can change it at any time without a new runtime: the first value stood for less than two hours (`coinbase/subnet_emissions.rs` of [v603](https://github.com/RaoFoundation/subtensor/tree/8f13c4442fd62a29c7f850e1244cc9053104ebb1), `effective_price_factor`).

<!-- begin small-pool -->
Read on mainnet at final block 9,818,865, 2026-12-28 04:07 UTC, with `K` at 1,000 TAO. What would one more subnet get after 60 days at the smoothed price of rank 48, 0.0066 TAO, if nothing else changed? The amounts are at the rate of that block.

| TAO in the pool | TAO a day without the discount | TAO a day with it | Price for 10 TAO a day without it | Price for 10 TAO a day with it |
|---|---|---|---|---|
| 150 | 13.67 | 0.02 | 0.0059 | 0.0359 |
| 231 | 13.67 | 0.09 | 0.0059 | 0.0250 |
| 500 | 13.67 | 0.84 | 0.0059 | 0.0141 |
| 1,000 | 13.67 | 3.55 | 0.0059 | 0.0094 |
| 5,000 | 13.67 | 14.59 | 0.0059 | 0.0056 |

The pools of rank 48 and rank 80 held 15,171 and 9,894 TAO. A new subnet begins with less than 200, and the chain gives almost no TAO to so small a pool: the 7 started subnets below 200 got 0.004 TAO a day together, at the rate of that block. Testnet has `K = 0`, so nothing there shows this. A plan for mainnet must not count on new TAO from the chain.
<!-- end small-pool -->

`research/money/ranks.py` makes the table. It first computes the share of every subnet and stops if the chain has another result.

## Four cases

- **Normal case:** proven records earn decaying credit; the unused share of each domain is withheld (burned) rather than sent to team keys.
- **Empty domain:** when a domain has no proven record, its entire miner share is vacant. If no hotkey has incentive in a mechanism, subtensor routes that mechanism's miner pot to validators.
- **Late or missing weights:** if drand signatures are missing, encrypted weights stay closed and the epoch pays using the previous weights.
- **Single validator:** one validator with a permit sets the consensus weights until independent validators join with stake.

## Delays from commitment to spendable stake

- Weights committed during epoch `n` open at the next epoch block under commit-reveal period 1 (on the usual 360-block schedule, 1 to 360 blocks, about 72 minutes for a full epoch).
- Epoch payouts arrive as stake in that same block. Turning alpha stake into TAO requires an unstake transaction and moves pool price; that cost was not measured here.

## Chain rule changes

Subtensor's payout logic can change with any runtime upgrade. `research/money/read.py` refuses every runtime whose code nobody has compared with the formula. Runtime 603 left the payout as it was and changed what [a small pool gets](#what-a-small-pool-gets). No Nomon-specific chain rule change has been activated yet.
