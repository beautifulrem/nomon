# Staking overview

**Reader:** someone who thinks about buying alpha. **Questions:** what do I get for stake, what can I lose, and how do I leave? **Owner:** Nomon maintainers. **Source:** `research/money/`, `docs/launch.md`. **Review:** 2027-01-17.

Stake on a subnet is held in its own token, alpha. You buy alpha with TAO in a pool, choose a validator, and get a part of what the chain pays to that validator. Besides, your stake can say [which domains matter](publish.md).

## What it could bring

Most of the part for validators goes to stake on root. Stake in alpha alone gets about 2% of all new alpha, with the settings of a new subnet. Before the fee of the validator:

<!-- begin stake-income -->
Prices of block 9,818,865 on mainnet, 2026-12-28 04:07 UTC. The pools of rank 48 and rank 80 held 15,171 and 9,894 TAO. A new subnet begins with less than 200, and the chain gives almost no TAO to so small a pool: the 7 started subnets below 200 got 0.004 TAO a day together, at the rate of that block. There the price of these ranks would not last.

| Part of all alpha stake | Alpha in 30 days | in TAO at rank 48 | in TAO at rank 80 |
|---|---|---|---|
| 1% | 43 | 0.3 | 0.1 |
| 5% | 216 | 1.5 | 0.7 |
| 20% | 864 | 5.8 | 2.8 |
| 50% | 2,160 | 14.5 | 7.0 |
<!-- end stake-income -->

The [calculator](../../website/src/calculate.html) takes your own numbers. **This is no promise**, and it leaves out the price of alpha. The table says how small this income is beside the risk.

## What you can lose

- **The price.** Alpha can lose all of its value.
- **The way in and out.** You buy from a pool, so a large order moves the price against you. Ask for a quote before you sign.
- **Dilution.** New alpha comes out in every block.
- **The key.** Nobody can bring back a lost or stolen coldkey.

The [risks](../terms.md#risks-for-stakers) have the full list.

## The price effect

In a pool with `T` TAO and `A` alpha, a purchase of `x` TAO gives about `A × x / (T + x)` alpha. If `x` is 1% of `T`, you pay about 1% more than the shown price. If it is 10%, you pay about 10% more. The same happens again when you sell.

## Buy, move, leave

`btcli` shows the cost of each step before it signs. [Networks](../networks.md) has the number of the subnet.

<!-- not run: each of these commands moves money of a real wallet -->
```sh
uv run --locked btcli stake add --netuid N --amount-tao 1 --hotkey VALIDATOR --wallet my_stake --network test
uv run --locked btcli stake list --wallet my_stake --network test
uv run --locked btcli stake remove --netuid N --amount all --hotkey VALIDATOR --wallet my_stake --network test
```

You can leave at any time. There is no notice period of ours. A preference that you signed counts nothing once the stake is gone.

## Choose a validator

Look at three things. Does it have a permit? How old are its weights? Which part does it keep? While there is no second one, there is no choice, and [the page on trust](../concepts/trust-model.md) says so.
