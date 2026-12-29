# Records and weights

**Reader:** a miner or a judge. **Questions:** who leads each domain, by how much, and how old are the weights? **Owner:** Nomon maintainers. **Source:** `state.toml`, the round folders, `rules.toml`. **Review:** 2027-01-17.

<!-- begin status -->
> **Testnet, subnet 772, read at block 8,762,246 on 2026-12-28 at 20:53 UTC.** Registered at block 8,730,599. Emission has not started, so nobody has been paid. Weights were set once, from block 8,752,722, and burn everything. Validators that set them: 1 for mechanism 0 and 1 for mechanism 1. No round is published. Registered keys: 13. With a validator permit: 2.
<!-- end status -->

Everything here comes from the last reading of the chain and from the published round folders. A value that nobody has measured says "not yet". If a reading of the chain fails, this page says "unknown", with the time of the last good answer. Two tempos after the last weights the page calls itself stale, also when nobody builds it again.

<!-- begin live -->
## Testnet

The weights were already old at this reading: they counted as fresh until 2026-12-27 at 15:32 UTC.

| Domain | Holder of the record | Proven gain | Record since | Base weight |
|---|---|---|---|---|
| native | vacant | not yet | not yet | 35% |
| android | vacant | not yet | not yet | 40% |
| weights | vacant | not yet | not yet | 25% |

The share of a vacant domain is burned.

## Weights on chain

| Mechanism | Validators with weights on chain |
|---|---|
| 0 | 1 |
| 1 | 1 |

The newest weights of each mechanism are from block 8,752,722 or later, 9,524 blocks before the reading. The query: `uv run --locked deploy/state.py testnet`, at block 8,762,246, `0x7e2d72da145a5b243170e0a9a75091bd658c14021e745dc5a91ac3c9da87b11e`.
<!-- end live -->

## From which file each part comes

The parts about rounds appear with the first scored round. They read the [round folders](rounds.md), and each row names its round and the hash of the round.

| Part | File of the round |
|---|---|
| Entries in test: tasks seen, gain proven until now, time left | `evidence.json` |
| Failed challenges with their code | `results.json`, `bundles.json` |
| Sealed entries and the round in which they open | `state.json` |
| Attempts of each kind of cheat, and what it was paid | `bundles.json`, `weights.json` |
| Who is paid: outside, team, burned | `weights.json` |
| Target of the stakers beside the weights on chain | `stakes.json`, `chain.json` |
