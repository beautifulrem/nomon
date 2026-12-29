# How many tasks AI weights has in a day

A round needs 24 tasks in each domain. On four recorded days AI weights had 10 to 16. With terms of three days and up to four places for each sample, every draw had its 24. That chose two values for version 2 of the rules. It does not confirm them. That test was fixed on 2026-12-28, before most of its data, and runs on 2026-12-31: on the term of rounds 3 to 5 each of three draws has to get its 24 tasks with at most 1,500 requests. If one fails, version 2 does not start with these values. That term begins at 23:44 UTC on 12-27, so it shares 16 minutes with the last day counted here. The result will be given with and without them.

## The counts

Every model that the recorder saw in the term and that passes the rules before a fetch was fetched for real, at up to four places, for three seeds. The draw is that of rules version 1: one task per project, at most two projects younger than a year. Three numbers in a cell are the three seeds.

| Term, UTC days | Projects | Usable, 1 place | Usable, 2 places | Usable, 4 places | Requests until 24 tasks or the end, 4 places |
|---|---:|---:|---:|---:|---:|
| 12-24 (recorded from 11:42) | 28 | 10, 12, 12 | 13, 12, 14 | 14, 13, 14 | 372, 354, 332 |
| 12-25 | 46 | 16, 13, 15 | 16, 17, 16 | 17, 17, 16 | 452, 462, 507 |
| 12-26 | 36 | 12, 13, 11 | 13, 13, 12 | 13, 13, 14 | 408, 374, 344 |
| 12-27 | 35 | 12, 11, 12 | 12, 12, 12 | 12, 14, 13 | 479, 624, 523 |
| 12-24 and 12-25 | 66 | 21, 20, 24 | 24, 24, 26 | 26, 25, 26 | 623, 726, 723 |
| 12-26 and 12-27 | 60 | 18, 19, 17 | 19, 20, 18 | 20, 22, 22 | 751, 742, 697 |
| **12-24 to 12-26** | 92 | 25, 25, 27 | 29, 29, 30 | **31, 30, 32** | 667, 890, 675 |
| **12-25 to 12-27** | 96 | 27, 25, 25 | 28, 30, 27 | **30, 32, 31** | 781, 931, 669 |

Two days looked enough on the first pair of days and failed on the second. Three days with one place are full with one task to spare, so two more lost files would empty a round.

## Why models are lost

- **More young projects than two.** About half of the projects are younger than a year. The limit stays, because of the attack below.
- **The same bytes on both sides (`T_SAME`).** A sample is 8 MiB of a model. Many fine-tunes change only some layers, and then most places hold the same bytes as before. This is the loss that further places repair.
- **Other numbers or other tensors (`T_SIZE`).** The new model stores its numbers in another type than its base, or names its tensors differently, so the two sides cannot be cut at the same place.
- **Gone (`T_GONE`).** The files were no longer at the address that the recorder had noted.
- **Too many files (`T_FORMAT`).** A model may take 150 requests.

## What invented projects gain

The attack of [X13](../invented-projects/README.md) on the two terms that are full: records won in 1,000 simulated contests by an entry that cheats on the invented projects and gains nothing on the honest ones. "A year" means 365 days or more.

| Publisher accounts | 12-24 to 12-26, 1 place | 4 places | 12-25 to 12-27, 1 place | 4 places |
|---|---:|---:|---:|---:|
| 5, 90 days old | 0 | 0 | 0 | 0 |
| 20, 90 days old | 0 | 0 | 0 | 0 |
| 2, a year old | 5 | 0 | 2 | 1 |
| 3, a year old | 456 | 76 | 249 | 95 |
| 5, a year old | 1000 | 955 | 995 | 974 |

More honest tasks make the attack weaker, but five accounts of a year still win, as in X13. Four places are no new way in: they make it likelier that a model with few changes counts, but whoever invents a model can change all of it, and then one place is enough.

## What this does not show

- Four days, all around Christmas, and the first is half a day. The two terms of three days share two days.
- The files were fetched up to four days after they were published. A validator fetches within an hour of the draw and may lose fewer.
- One machine, and three seeds of our own, not the hashes of blocks.
- The numbers say nothing about how well a codec does on these tasks.

## Run it again

```sh
uv run --locked python -m research.weights-supply.supply > research/weights-supply/supply.json
```

This rebuilds the tables from `outcomes.jsonl` in about two minutes. That file has one line for each project and seed: the code at each place, and the requests that each place added. Projects are numbered within a term, because the names of their authors are not needed. `fetch.py` made such lines from the recorder's folders. A second fetch today would find other losses, since models disappear.
