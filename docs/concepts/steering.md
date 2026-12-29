# Stake steering explained

**Reader:** someone who holds alpha. **Questions:** what can my stake change, how much, and what can it never change? **Owner:** Nomon maintainers. **Source:** `rules.toml`, `spec/steering.py`. **Review:** 2027-01-17.

Stakers say which domains matter to them. The answer moves a bounded part of the emission between domains. It never decides who wins inside a domain, and it changes no rule.

## Two parts of the emission

There are two mechanisms. The first always follows the base weights of the [domains](domains.md). The second, smaller one can move. Without any preference both are the same.

## What a share of the stake gives

If a share `s` of all counted stake backs one domain, that domain claims `cap × s / (half + s)`. The curve rises fast at first and then flattens, so a small holder is heard and a large one does not get everything. The table comes from the function that a round uses. One point is 1% of the emission for miners.

<!-- begin steering-curve -->
| Share of the stake behind one domain | Points in the first season | Points in the end | Seasons until then |
|---|---|---|---|
| 1% | 1.82 | 1.82 | 1 |
| 5% | 5.00 | 6.67 | 2 |
| 10% | 5.00 | 10.00 | 2 |
| 25% | 5.00 | 14.29 | 3 |
| 50% | 5.00 | 16.67 | 4 |
| 100% | 5.00 | 18.18 | 4 |
<!-- end steering-curve -->

**One large staker can still push a domain close to its cap.** The curve and the limits make this slower and smaller. They do not prevent it.

## The limits

<!-- begin rules-steering -->
| Parameter | Value | Unit |
|---|---|---|
| `steer_pool_ppm` | 300,000 | ppm of miner emission |
| `domain_cap_ppm` | 200,000 | ppm of miner emission |
| `season_step_ppm` | 50,000 | ppm of miner emission per season |
| `half_support_ppm` | 100,000 | ppm of the subnet's alpha stake, owner excluded |
| `season_rounds` | 30 (3 on testnet, 3 on localnet) | rounds |
| `max_preference_bytes` | 4,096 | bytes |
<!-- end rules-steering -->

- A claim moves by at most `season_step_ppm` in a season, up or down.
- If all claims together exceed the pool, each is cut in proportion.
- What nobody claims follows the base weights. So a domain also gets a part of what others give up, and its whole share can move by up to 7 points in a season.

## Which stake counts

- Stake is read at three blocks before a season, and the smallest of the three amounts counts. Stake that is borrowed for a moment counts nothing.
- Splitting it over several wallets changes nothing.
- The stake of the owner's own keys does not count. [Networks](../networks.md) lists them.
- A preference counts from the next season on. It stays until you replace it.

[State a preference](../steer/publish.md) has the command. [Stake steering](../spec/steering.md) is the exact rule.

## Why it may change little

If a domain has no holder, its share is burned, whatever stakers prefer. Moving weight to an empty domain burns more. It attracts miners at best.
