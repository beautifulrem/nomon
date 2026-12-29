# Proposals and decisions

**Reader:** someone who asks why a rule is as it is. **Questions:** which rules were decided, on what evidence, and what is still proposed? **Owner:** Nomon maintainers. **Source:** `docs/decisions.md`, `rules.toml`. **Review:** 2027-01-17.

A change of `spec/`, `rules.toml`, a domain or the bundle format needs a proposal. [How rules change](governance.md) has its states and periods.

## Proposals

| Proposal | State | What it would change |
|---|---|---|
| [NMIP-1](../nmip/0001-season-step.md) | **Draft, not in force** | A season would move the whole share of a domain by at most five points. Today that limit holds for its claim only, and the whole share can move by up to 7 |

It is public as a draft since 2026-12-29, so that objections can come early. The seven days of its review start later, not before 2027-01-08, and nothing changes before it is accepted.

No proposal has been accepted. Until the rules are used in a round, the maintainer decides, and each decision is written down with its evidence and with what would change it.

## Findings that led to no proposal

| Finding | Why not |
|---|---|
| A task above 256 MiB in every third round instead of every round would leave room for more entries ([study](../research/term-and-screening/README.md)) | From version 2 on the load of a run counts 370 MiB for every task beside its bytes. A Firefox update then takes the room of less than one entry, and the change would gain at most 0.7 entries on average. The rule that we had written down before asks for 1 |

## The four rules of the contest

| Question | Chosen on 2026-12-25 | Because | What would change it |
|---|---|---|---|
| When is a gain paid? | At once with what is proven, then more as the proof grows | A gain that waits for its full proof is paid late; one that is paid at once in full overpays luck | Real entries whose proven gain falls again |
| Can somebody copy an open entry? | Entries stay sealed until their first tasks are drawn, and an earlier entry comes first | Without a seal a follower takes the record in simulations | A follower that still passes first in real rounds |
| What does a holder owe? | The holder runs on every task, and the first failure ends the record | A codec that sometimes fails is useless | Failures that turn out to be ours |
| Does a holder get something that does not fade? | A small standing part | Without it nobody has a reason to keep a codec working | A holder who lives off it for a season |

The simulations are in [the study of the reward rules](../research/reward-rules/report.py) and of the record rule (`research/record-rule/`).

## What is still proposed

A value in the [parameters](reference/parameters.md) with the status *proposed* has a reason but no measurement yet.
