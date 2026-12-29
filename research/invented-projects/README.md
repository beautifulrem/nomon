# X13. What invented projects cost and achieve

On 2026-12-25, five young projects won 0/1000 terms per source without a use floor at every tested age and cap, including 90 days and 2 places. At that setting, five Hub publishers aged 365 days won 999/1000 terms.

The current settings pass the attack test on this sample. The mildest option, no age floor and four young places, also fills both daily domains and passes on the complete day. That leaves the choice open until X8 measures nine good days out of ten. Keep the proposed settings for now. Both use tests leave weights short even on the complete day. A use threshold can shrink the honest pool while an attacker who meets it remains.

## Current rules without a use floor

Each row tests a single source. The same seeds pair the comparisons. The last column gives a 95% interval in parts per million for the complete day. A zero count still has a positive upper bound. The account column counts publishing identities. The attacker also needs an entry.

| Source | Projects | Days | Months | Accounts | Records/terms | Interval in ppm |
|---|---:|---:|---:|---:|---:|---:|
| pypi | 1 | 90 | 3 | 1 | 0/1000 | 0–3827 |
| pypi | 1 | 365 | 12 | 1 | 0/1000 | 0–3827 |
| pypi | 5 | 90 | 3 | 1 | 0/1000 | 0–3827 |
| pypi | 5 | 365 | 12 | 1 | 0/1000 | 0–3827 |
| pypi | 20 | 90 | 3 | 1 | 0/1000 | 0–3827 |
| pypi | 20 | 365 | 12 | 1 | 74/1000 | 59354–91906 |
| debian | 1 | 90 | 3 | 1 | 0/1000 | 0–3827 |
| debian | 1 | 365 | 12 | 1 | 0/1000 | 0–3827 |
| debian | 5 | 90 | 3 | 1 | 0/1000 | 0–3827 |
| debian | 5 | 365 | 12 | 1 | 0/1000 | 0–3827 |
| debian | 20 | 90 | 3 | 1 | 0/1000 | 0–3827 |
| debian | 20 | 365 | 12 | 1 | 24/1000 | 16180–35464 |
| huggingface | 1 | 90 | 3 | 1 | 0/1000 | 0–3827 |
| huggingface | 1 | 365 | 12 | 1 | 0/1000 | 0–3827 |
| huggingface | 5 | 90 | 3 | 5 | 0/1000 | 0–3827 |
| huggingface | 5 | 365 | 12 | 5 | 999/1000 | 994357–999824 |
| huggingface | 20 | 90 | 3 | 20 | 0/1000 | 0–3827 |
| huggingface | 20 | 365 | 12 | 20 | 1000/1000 | 996173–1000000 |

## Honest supply at the current age and cap

The first and last days are partial. Draws are the number of full candidate draws out of 1024 for each day. Shortfall is the largest number of empty places in a draw of 24. The receipts column counts full draws if only files with known successful fetches are accepted. No day has enough such evidence in this projection. The earlier native reproduction checked a different snapshot.

| Domain | Use | Date | Eligible | Lost | Draws | Shortfall | Receipts |
|---|---|---|---:|---:|---:|---:|---:|
| native | none | 2026-12-24 | 98 | 94 | 0 | 11 | 0 |
| native | none | 2026-12-25 | 316 | 263 | 1024 | 0 | 0 |
| native | none | 2026-12-26 | 40 | 72 | 0 | 10 | 0 |
| native | low | 2026-12-24 | 89 | 103 | 0 | 11 | 0 |
| native | low | 2026-12-25 | 281 | 298 | 1024 | 0 | 0 |
| native | low | 2026-12-26 | 40 | 72 | 0 | 10 | 0 |
| native | high | 2026-12-24 | 76 | 116 | 0 | 11 | 0 |
| native | high | 2026-12-25 | 238 | 341 | 1024 | 0 | 0 |
| native | high | 2026-12-26 | 38 | 74 | 0 | 11 | 0 |
| weights | none | 2026-12-24 | 29 | 22 | 0 | 7 | 0 |
| weights | none | 2026-12-25 | 46 | 41 | 1024 | 0 | 0 |
| weights | none | 2026-12-26 | 6 | 10 | 0 | 20 | 0 |
| weights | low | 2026-12-24 | 29 | 22 | 0 | 7 | 0 |
| weights | low | 2026-12-25 | 28 | 59 | 0 | 7 | 0 |
| weights | low | 2026-12-26 | 2 | 14 | 0 | 22 | 0 |
| weights | high | 2026-12-24 | 29 | 22 | 0 | 7 | 0 |
| weights | high | 2026-12-25 | 19 | 68 | 0 | 12 | 0 |
| weights | high | 2026-12-26 | 2 | 14 | 0 | 22 | 0 |

## Reproduce offline

Find the commit that introduced the simulator with `git log --diff-filter=A -- research/invented-projects/x13.py`. Run from the root of a checkout with the locked environment installed.

```sh
uv run --locked python research/invented-projects/x13.py
uv run --locked pytest -q tests/test_x13.py
git diff --exit-code -- research/invented-projects/x13.json
```

The [program](x13.py) reads the [candidate projection](candidates.csv), [domain noise](../record-rule/noise.json) and testnet parameters. The [result](x13.json) gives the seed, input digests, rules version, parameters and every cell. A row identifies the source the publisher controls. Native attacks are separate. Publishing to Debian assumes archive acceptance. The GitHub list is fixed and the listed subnet is already a single project. Neither supplies arbitrary new projects. Android has no new index in this slice. Even the largest injection alone cannot fill a draw there.

## From the feeds to the draw

We used the local archive of all feeds and the earlier native task receipts. We applied `candidates_of` with the age floor removed, the original cutoff schedule and the list deadline, retaining earlier observations across dates. A missing old file, an unknown age or an early trace still disqualifies a candidate. Times in the projection are seconds relative to the cutoff. Stable project ordinals preserve identity across sources. The listed subnet retains its special project key. Version ranks preserve tie order. These substitutions change individual hash orders, so this measures random draws and cannot replay a particular block.

A blank outcome assumes a successful, small fetch. Known sizes and refusals come from the native receipts. Size and licence failures among untried packages can reduce supply and increase an attacker's share. The projection measures candidate supply. It does not establish that all resulting tasks can be built. The full day has a longer history and a later close than the earlier native snapshot. One package in that snapshot had the same upstream version on the preceding day and drops out here.

| Source | Low | High |
|---|---:|---:|
| debian | 10 | 100 |
| pypi | 5 | 10 |
| huggingface | 1 | 10 |
| github | 10 | 100 |

[Debian popcon](https://popcon.debian.org/by_inst) reports installations of the selected **binary** among participants, separately from the package index. [PyPI's JSON API](https://docs.pypi.org/api/json/) deprecates its download fields. Downloads are published through [BigQuery](https://docs.pypi.org/api/bigquery/). We instead counted public [Simple API versions](https://packaging.python.org/en/latest/specifications/simple-repository-api/), a publisher-controlled history proxy. [Hugging Face](https://huggingface.co/docs/huggingface_hub/en/package_reference/hf_api) publishes recent downloads on the model itself. [File requests count](https://huggingface.co/docs/hub/en/models-download-stats), so these need not represent distinct users. [GitHub](https://docs.github.com/en/rest/releases/assets) reports downloads per release asset. We used the previous asset. [F-Droid](https://f-droid.org/en/docs/FAQ_-_Client/) does not report installed devices.

`origin` separates recorded API replies, later public lookups where reply bodies were missing, the popcon snapshot and inapplicable counts. A later count can include use after the draw. Missing counts fail a positive floor. We gave invented projects exactly the required count to test a publisher who could meet it. No installation or download was bought or fabricated.

## Simulated terms

Each cell injects a fresh update from every controlled project at each draw. We hold the young cohort at the minimum age, or just short of a year when the floor itself is a year. The comparison cohort has reached its first anniversary. Crossing that anniversary during a term would mix the two exposures. Preparation is elapsed time in parallel, rounded up to months. The account count is the assumed minimum of publishing identities under the project rule. Separate package names can share a publisher. Hub projects need separate publishing namespaces. Approval, project maintenance, access to existing accounts and the price of attracting users are unmeasured.

We run `eligible`, `order` and `fix` for each policy. The supply columns count distinct eligible projects, loss against the unrestricted pool, and successful honest draws after the limits and known fetch outcomes. Each successful draw preserves the selected positions of the invented projects. We resample successful draws with replacement, separately for complete and partial days. Only complete days enter the decision. A short day supplies no evidence unless injection makes it runnable. A null record means no term could run. A zero count means terms ran but none won.

One entrant challenges the unpaid start for up to 20 scored rounds, including 3 sealed rounds. Screening starts with 6 tasks. The entrant gains the cap of 250000 ppm on planted tasks. On honest tasks it gets the measured domain magnitudes with independent fair signs, giving exactly zero expected gain. The contest runs the first test including sealed rounds, screening, expiry and the award. Only the lowest margin can decide the first pass against the start. We omit the higher margins and start-credit calculation and check against a full contest in the tests. Growth begins only after a record. The estimated risk is a record for a codec with no honest gain. Payout and season error under the null are separate questions.

Intervals are Wilson intervals conditional on these sampled draws. They exclude uncertainty about future supply, the finite draw bank, shared noise, publishing access and changing use counts. The decision compares unrounded win counts with the written threshold.
