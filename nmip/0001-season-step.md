+++
number = 1
title = "A season moves the whole share of a domain by at most five points"
authors = ["Nomon maintainers"]
state = "draft"
updated = 2026-12-29
+++

# NMIP-1: a season moves the whole share of a domain by at most five points

| | |
|---|---|
| **Changes** | The step limit in `spec/steering.py`. No value in `rules.toml` changes, but the rules version does |
| **Review** | 7 days, not before 2027-01-08. The draft is public since 2026-12-29, and an objection may come at once |
| **Active** | At the first season that starts after the activation block. That block lies at least 7 days after acceptance, so not before 2027-01-22 |

The states are explained in [how rules change](../docs/governance.md#proposal-states-nmip).

## Motivation

Stakers steer 30% of the miner emission. A domain's *claim* is the part that stakers have moved to it. The rule limits how fast a claim moves: five points of the emission in a season. A miner reads this as "my domain cannot lose more than five points before I can react".

That is not what the rule does. What a domain receives is its claim **plus** its part of the steerable pool that nobody has claimed. When stakers leave two domains for the third, both old claims release budget, and the third domain gets its new claim and a part of what was released. Its whole share then moves by up to seven points.

This is not a rare corner. We took the largest holder other than the owner on each of 139 subnets of Bittensor's main network, let it back software and AI weights in equal parts and then switch to Android apps. The whole share of a domain moved by more than five points on every one of them. A test, [`tests/test_steering_attacks.py`](../tests/test_steering_attacks.py), keeps the case visible. No page may promise the five points for the whole share until this proposal is active.

## Exact change

Let `w` be the base weight of a domain, `c` its claims in the season before and `c'` the claims that today's rule returns. All sums run over the three domains.

```text
move of a domain  =  (c' - c)  -  w * (sum of all c' - sum of all c)
largest           =  the largest move of the three, without its sign

largest <= step:  the claims are c'
otherwise:        the claims are floor(c + (c' - c) * (step - 1) / largest)
```

`step` stays `season_step_ppm`, 50,000 ppm of the miner emission. One factor applies to all three claims, so their proportions stay those of today's rule. Calculated with exact fractions. The base weights are those of the new season on both sides. A change of the base weights themselves has its own rule and its own replay. A domain that is removed has its claim set to zero by the rule for base weights, not by this one.

What follows from it:

- Every limit of today still holds: 20 points for a claim, 30 for all claims, five points for the step of a claim. The new claims lie between the old ones and today's result, and both keep these limits.
- The result depends only on the support of each domain, so splitting a wallet still changes nothing.
- With steady support the claims end where they end today. They arrive later.

**Turned down.** *Change only the text.* The text is corrected in any case. But a limit that a miner cannot apply to their own income is of little use to them. *Lower the step to 35,714 ppm.* This also gives the five points, with one number. It slows down every move by more than a quarter, also the ordinary ones that never came near the limit.

## Replay

`uv run --locked python -m nmip.nmip_0001` prints both parts. The replay on stored rounds (`nmip/replay.py`) is made before the review, when there are rounds.

**Stored seasons.** One season exists, season 0. No staker had stated a preference, so all claims are zero under both rules. **Nobody would have been paid differently.** The [status page](../docs/status.md) says what has been paid at all. The replay has to be repeated on every season that is stored on the day of acceptance.

**Version 2 of the rules comes first.** It has a proposal of its own. When that one is accepted, this one becomes a later version, and its replay is made again on top of version 2 before the review goes on.

**The switch described above, on the stake of 139 subnets of the main network at its finalized block 9,786,307.** This is a simulation with real holdings. No holder there has stated such a preference.

| Largest non-owner holder moves from two domains to the third | Today | Proposed |
|---|---:|---:|
| Subnets where a whole share moves by more than five points in a season | 139 | 0 |
| Largest move, smallest over the subnets, ppm | 59,396 | 49,999 |
| Largest move, largest over the subnets, ppm | 70,000 | 50,000 |
| Seasons until the new preference has its full effect, median | 3 | 4 |
| Seasons until the new preference has its full effect, longest | 4 | 5 |

**The price is time:** in this case one season more. Its length in rounds is `season_rounds` in [`rules.toml`](../rules.toml).

## Security

- **Can somebody use the new factor to slow down others?** Yes, a little. A holder who causes a large move uses up part of the step for everybody. With the base weights of version 1 the factor is never below 49,999/70,000, about five sevenths; with a larger base weight it can be lower. Nobody can delay another domain by more than about two sevenths of its step in a season, and only while their own claims move. A new signed preference is enough for that. Delays add up: in our search the full effect came at most two seasons later.
- **Does it help a flash loan?** No. Support is computed before this rule and still counts only what is held at three snapshots.
- **New failure.** The rule needs the base weights as an input. A validator that uses other base weights computes other claims. The rule of today has the same weakness, and the comparison of result hashes shows it.
- **Rounding.** Claims are rounded down, so their sum never exceeds the pool. A weight on chain is a 16-bit number and adds its own rounding, under both rules.

## Reference code

[`nmip_0001.py`](nmip_0001.py) holds the rule in one function that calls today's `steer`, and the simulation. [`tests/test_nmip_0001.py`](../tests/test_nmip_0001.py) checks 300 random histories of 12 seasons against every limit, checks that both rules end at the same claims, and compares the table above with what the simulation prints. On activation the function replaces `steer` in `spec/steering.py`, and the rules version, the test vectors and the wording in [the claims](../claims.toml) change in the same commit.

## Interests of the author

The author is the Nomon maintainers. They hold the owner key of the testnet subnet and run its first validator and its reference miners. Stake of the owner does not count in steering, under either rule. The reference miners gain or lose from a slower shift like any other miner who holds a record in the domain that the stake leaves or enters.
