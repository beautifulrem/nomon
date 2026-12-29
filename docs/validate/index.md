# Validator overview

**Reader:** someone who thinks about becoming a validator. **Questions:** what does it do, what does it need, and what is left for its owner? **Owner:** Nomon maintainers. **Source:** `deploy/costs.py`, `research/jail/`, `rules.toml`. **Review:** 2027-01-17.

A validator fetches the entries and the updates, runs each codec in the sandbox, computes evidence and weights with the rules, and tells the chain. Two honest validators get the same bytes.

**The service that does all this in one program is not on `main` yet.** You can run its parts: the runner, the jail and `nomon score`.

## What it needs

| What | Value | Where it comes from |
|---|---|---|
| System | Linux with systemd, `bubblewrap` and user namespaces | the jail uses them |
| Processor | x86-64 with AVX2 (level v3), or arm64 | an older one runs no job |
| Memory | 1,408 MiB for each job that runs at the same time | the limit of the jail |
| Programs | Rust and Python in pinned versions | `rust-toolchain.toml`, `uv.lock` |
| Chain | two endpoints. The two public ones of testnet belong to one operator, so a second operator or a node of your own is better | a value counts only if both agree |
| Stake | enough for a permit. The main network has a threshold | `btcli subnets metagraph N`, where N is the number of the subnet |

## What it costs

This prints the measured work at the list prices of one cloud provider:

<!-- run -->
```sh
uv run --locked deploy/costs.py
```

```text
x86 validator start + challenger             0.02799683     0.83990489
x86 two slots always allocated               2.36977920    71.09337600
```

The first number is US dollars for a round, the second for a month. The first line counts only the seconds in use, for one challenger in each domain. The second pays for a machine that waits. More entries cost more. [Question 4 of the jury](../jury.md#q4-what-does-a-validator-spend-compared-with-a-miner-and-can-junk-exhaust-it) names what was measured and what was not.

## What it could bring

A validator keeps a part of what its stakers get. The chain allows 18% at most (block 9,811,910 of mainnet). With alpha alone, all stakers of a validator together get:

<!-- begin stake-income -->
Prices of block 9,818,865 on mainnet, 2026-12-28 04:07 UTC. The pools of rank 48 and rank 80 held 15,171 and 9,894 TAO. A new subnet begins with less than 200, and the chain gives almost no TAO to so small a pool: the 7 started subnets below 200 got 0.004 TAO a day together, at the rate of that block. There the price of these ranks would not last.

| Part of all alpha stake | Alpha in 30 days | in TAO at rank 48 | in TAO at rank 80 |
|---|---|---|---|
| 1% | 43 | 0.3 | 0.1 |
| 5% | 216 | 1.5 | 0.7 |
| 20% | 864 | 5.8 | 2.8 |
| 50% | 2,160 | 14.5 | 7.0 |
<!-- end stake-income -->

So at rank 80 a validator with half of all alpha stake and nothing on root keeps a little more than 1 TAO a month. Whether that pays for a machine depends on the price of TAO. **This is no promise.** Most of the emission for validators goes to those with stake on root.

## What can be lost

- The registration and the monthly costs.
- Income, while the machine is down or runs an old version.
- The hotkey, if somebody breaks out of the sandbox. Keep the coldkey elsewhere, always.

## Why a validator may earn nothing

It has no permit. Its weights are too old. It is alone with stake in alpha while root takes the rest. Its version key is below the one of the chain (`W_KEY`).

Next: [install the parts that exist](install.md).
