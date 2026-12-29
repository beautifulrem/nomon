# Compared with others

**Reader:** someone who asks whether this exists already. **Questions:** who else pays for compression or lets stake vote, and what is different here? **Owner:** Nomon maintainers. **Source:** `research/reports/`. **Review:** 2027-01-17.

Read on 2026-12-23 and 2026-12-24 from public pages and code. Contests change quickly. If a line is out of date, [tell us](../support.md).

**The difference in one sentence:** others compress one file well; here a program turns the version that you have into the next one, exactly, on updates that did not exist when it was handed in.

## Contests for smaller data

| Contest | What is made smaller | Exact? | Test data | Old version known? |
|---|---|---|---|---|
| **Nomon** | updates of programs, apps and AI models | yes, one wrong byte ends an entry | published after the entry was fixed | yes |
| [Apex](https://apex.macrocosmos.ai/docs/competitions/wiki-compression), subnet 1 | text of an encyclopedia | yes | moved away from public text within two weeks | no |
| [Gradients](https://github.com/gradients-ai/G.O.D/blob/main/docs/miner_compression.md), subnet 56 | whole AI models | no, some loss is allowed | weekly tournaments | no |
| Conjectures, DEFLATE contest | files, in a fixed format | yes | a public set and one that was held back | no |
| [Hutter Prize](http://prize.hutter1.net/) | one file of one gigabyte | yes | always the same file | no |

History: SOMA (subnet 114) paid for shorter prompts until December 2026. Glyph (subnet 117) paid for codecs, and its number belongs to another project today.

## Formats that send AI models as changes

| Who | How | Compared with a patch |
|---|---|---|
| Grail, and until December 2026 Reliquary, subnet 81 | positions and new values of the changed numbers | faster to unpack, and larger: 4.4% against 0.8% for five small steps (measured with our own build of the format) |
| Subnets 3 and 120 | send the low-rank update and apply it again | smaller than any patch, if the model was made that way |

## Votes with stake

| Where | Who votes | What we took | What we left |
|---|---|---|---|
| [Subnet 13](https://github.com/macrocosm-os/data-universe/blob/main/docs/dynamic_desirability.md) | validators | a fixed part that no vote moves | that only validators vote |
| [Curve](https://docs.curve.finance/) | holders who lock tokens | a vote that stands until it is changed | the lock: this chain has none for us, so three readings of the stake replace it |
| [Balancer](https://docs.balancer.fi/concepts/governance/veBAL) | the same, until 2026 | the warning: markets paid holders for their votes, and the project ended these votes in 2026 | everything else |

Votes can be bought here as well. The [caps](../concepts/steering.md) limit what a bought vote moves.

## A prize instead

A prize ends with its winner. New updates come every day, so the question is never answered for good. If one codec stays the best for months, that is a reason to pay less, and [the rules do](../spec/scoring.md#credit-and-pay).
