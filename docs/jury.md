# Questions for the jury

Read each question aloud before looking at the answer. Ask for the evidence, then ask where it stops. The [judging guide](judges.md) gives the dated chain reading. Some study reports named below are internal and do not open in public. Count a point that rests only on such a report as not shown. The calculator includes the inputs that it needs.

## Q1 Why start when another subnet stopped paying for compression?

**Answer.** SOMA paid for shorter inputs to AI agents, said that this already served its app, and redirected incentives to growth and services. That is a reason to stop paying for a solved problem. Exact updates are not solved: our start line, one fixed program, makes patches for native software 31.7% smaller than the best of zstd, xdelta3, bsdiff and HDiffPatch for each pair, or 27.2% with its unpacker counted. That is a geometric mean over 48 pairs, all for 64-bit ARM. We improved the program after we had seen these pairs, so a test on fresh updates is still missing. On one later update for x86-64, Zucchini, HDiffPatch and zstd beat it. Our test is whether a program beats an unpaid team codec on fresh updates and restores every byte. A free tool that only ties earns no gain.

**Evidence.** SOMA's December announcement (@SomaSubnet, post 2128594128430936333) and the review failures in `research/reports/10-contests.md` distinguish product fit from high raw scores. Apex changed its public text benchmark. Gradients allows loss. Hippius reports storage on a separate chain (`research/reports/08-subnets.md`). The pairs come from a study of 173 pairs of real versions (`claims.toml`). Here, `tests/test_tasks.py` excludes pre-cutoff content, the runner compares the restored hash, and `tests/test_spec.py` gives a copy zero proven gain. Credit fades.

**Unknowns.** Neither saturation nor cheating explains every exit. A synthetic benchmark can reward memorisation. Open competition on real releases still has to show repeatable gains, resistance to gaming and a useful stopping point.

## Q2 Who pays when open-source tools are free?

**Answer.** No outside buyer has agreed or paid. A fleet operator could commission a public track or buy a supported release by invoice. Free codecs remain the right choice if integration, support and decoding cost more than the bytes saved.

**Evidence.** The [Mender plans](https://mender.io/pricing/plans) in `claims.toml` list Basic at $34 per month for up to 50 devices and Professional with robust deltas at $291 for up to 250. The upgrade bundles other features. For 13 apps, compare shipped APK sizes in `research/domain-study/results/sizes.jsonl` with the native codec patches in `research/wasm-cost/native/server.jsonl` by app name. At the paid rate below, that mean byte difference across 250 devices is worth $0.11. For SN127, keeping the parent, a 1,705,971,840-byte tensor body became a 553,286,540-byte patch. That saves $0.025 per stored month or $0.097 per paid download. See `research/weight-steps/README.md` and `research/reports/11-subnets-as-users.md`.

**Unknowns.** The patches restore unpacked trees. This comparison establishes neither delivery of signed APKs nor an Android start line. SN127 downloads can be free. Its trial and paid support are proposals. Neither a matched tensor hash nor an advertised price proves demand.

## Q3 Why Bittensor instead of a normal server, Kaggle bounty or in-house research?

**Answer.** Use a server for trusted teams or private data, and a bounty for a fixed target. A server can also draw fresh tasks. The case for Bittensor is a shared ordering of commitments, public settlement and stake steering across successive contests run by competing parties.

**Evidence.** Under `docs/formats.md` and `spec/tasks.py`, a time lock seals code claims before releases qualify. A later finalized block hash draws tasks. The team sets an unpaid start line. Bundles name source, build and a listed licence such as Apache-2.0 or MIT. Stakers can steer the smaller side of a 70/30 split between domains, never select a winner.

**Unknowns.** A public draw cannot force a complete candidate list. Independent replay and the value of shared settlement over a cheaper hosted contest remain open.

## Q4 What does a validator spend compared with a miner, and can junk exhaust it?

**Answer.** Junk costs a validator time, but within limits: each job has a cap on fuel and memory, a clearly worse entry is screened out early, and a round admits new entries up to a budget of bytes. Two things may go over that budget: entries that already run go on, and the first entry in the queue may start alone. A validator that checks a patch only needs unpacking. Scoring also requires packing. One pass of both codecs on 48 weights pairs consumed 3.89 times the fuel and 4.84 times the elapsed guest time of one start-line evaluation on 24 pairs at the sample mean. Use fuel for the work comparison. Other jobs competed for time on the busy M4.

**Evidence.** Run `uv run --locked deploy/costs.py` or `uv run --locked deploy/costs.py --json`. On the arm64 weights study, unpack costs $0.00011109 per batch, pack plus unpack $0.00036822. The validator example with start line and challenger costs $0.00073644 per round or $0.02209329 per month. With one repeated search and upload per testnet season of 3 rounds, the miner spends $0.00179274 per round or $0.05378215 per month including hosting. With the mainnet setting of 30 rounds, that falls below the validator at $0.00017937 per round or $0.00538124 per month.

- **Work.** In `rules.toml`, 24 tasks per domain, screening after 6 below half starting wealth, and 3 sealed batches on admission. Screening saves execution only. Admission counts full batches against 18,000 MiB across codecs. Existing work continues over budget and the first queued entry can start if otherwise idle (`spec/entries.py`). Missing historical holder jobs add work. Fuel, guest memory and module limits constrain individual jobs. A byte budget cannot bound CPU time.
- **Clocks.** X11 counted 62 native and 16 Android pairs on a Xeon Platinum 8255C and an Apple M4. The calculator uses mean runner CPU including compilation, plus the difference in median Linux bubblewrap and plain starts per job. The all-domain rows add the measured jailed wall time of an older weights codec averaged over three pairs per architecture. Peak non-guest RSS reached 222.1 MiB and 111.5 MiB respectively. The separate module admission row prices both checks once per submission. The x86 all-domain validator example costs $0.83990489 per month. Keeping both slots allocated costs $71.09.
- **Comparison.** X11 weights kept the shortest guest time of three trials on each of 48 pairs on the M4. The study warns these times may be roughly twice as long as on an idle machine (`research/wasm-cost/weights/README.md`). The template took longer despite using less fuel. Multiplying the minima by the trial count gives a floor for this benchmark under contention. Each miner example prices that workload once per season, keeps one bundle available with both text files at their size limits and serves one complete download per submission. These are workloads, not observations of participation. The separate SN127 rows price four processes times elapsed seconds on a whole submission, outside the contest.
- **Rates.** At [AWS Linux rates](https://aws.amazon.com/ecs/pricing/) for Northern Virginia, price each occupied second as one vCPU plus two GB in a shared pool. [S3 Standard](https://aws.amazon.com/s3/pricing/) storage, [requests](https://docs.aws.amazon.com/solutions/latest/data-transfer-hub/cost.html) and [outbound transfer](https://aws.amazon.com/blogs/industries/hosting-qr-code-restaurant-menus-on-amazon-s3/) use first paid tiers. These rates include hardware and power. A month means 30 days at the block interval in `networks.toml`.

**Unknowns.** These dollar amounts price the observed times. Idle costs and actual search frequency are unknown. Cloud speeds, task minimums, real adversarial load, compilation of the weights samples, other downloads, training, engineering, chain fees and actual invoices are outside the comparison. A lucky first try can cost less than validation.

## Q5 What stops copying, splitting gains, Condorcet cycles or Sybil projects?

**Answer.** Earlier commitments have priority. A tie proves nothing. Log credit makes equivalent compounded gains nearly additive. Challenges compare against a holder in order, so a majority vote among all pairs never picks the winner. That leaves a risk of cycling. Against invented projects, a project gives at most one task in a draw, and only a few young projects get in.

**Evidence.** `tests/test_entries.py` rejects early opening. `tests/test_spec.py` compares split credit and a single step. `tests/test_tasks.py` checks project age, one task per project and the limit on young projects. The simulations in `research/record-rule/README.md` show a follower can still pass first.

**Unknowns.** Timing and caps can change pay. An aged project farm or a sequence of specialists beating successive holders remains a threat. The seal alone cannot rule either out.

## Q6 Can arm64 and x86-64 disagree on a winner?

**Answer.** Yes, a runtime defect could matter. The runner pins a fuel table, canonicalizes arithmetic NaNs and permits ordinary SIMD while disabling relaxed SIMD. Wall time does not decide the score.

**Evidence.** Compare `research/wasm-cost/native/mac.jsonl` with `research/wasm-cost/native/server.jsonl`. All 78 pairs agree on fuel, guest memory and output hashes. The Linux jail study also compared both architectures (`research/jail/README.md`).

**Unknowns.** The full weights timing set covers the M4 alone. Matching samples cannot certify all modules or runtime upgrades.

## Q7 Can a hostile Wasm module escape or a package take over the host?

**Answer.** We cannot rule it out, so we treat both as hostile. The runner limits fuel and memory. Linux isolation adds bubblewrap, a syscall filter and cgroup limits. The fetcher checks addresses, sizes and hashes. Archive readers build trees without installing packages.

**Evidence.** The Linux study in `research/jail/README.md` reports all 11 probe attempts refused on both architectures. Check the refusal paths in `tests/test_jail.py`, `tests/test_fetch.py` and `tests/test_tree.py`.

**Unknowns.** A probe tests specific protections. It cannot exclude a kernel, compiler or parser defect, or prove that a production host has the same configuration.

## Q8 Can a flash stake steer the contest towards its own miner?

**Answer.** Only the minimum across three finalized snapshots counts. A spike at one contributes nothing. Owner stake is excluded. A domain's claim is at most 20 points and moves at most 5 points per season. The share released by other domains can add 2.

**Evidence.** `tests/test_preferences.py` exercises the minimum and marks a staker mining in the favoured domain. `tests/test_spec.py` checks caps and wallet splits.

**Unknowns.** Holding across snapshots can buy influence. A second coldkey can hide common ownership. A mark does not block self-interest.

## Q9 What did Diffgolf win in Shenzhen and what changed since 2026-12-23?

**Answer.** Diffgolf won third prize. The idea, steering formula, manifest and fixed demonstration came first. Nomon adds measured domain selection, a betting test, decaying credit, block-drawn tasks and byte-level vectors.

**Evidence.** Compare the earlier-work table in `README.md` with the prototype linked there, `spec/records.py`, `spec/rewards.py` and `tests/test_vectors.py`.

**Unknowns.** The prototype link does not verify the award. The public history starts a day after internal work began. Eligibility is the organiser's decision.

## Q10 What does not work today?

**Answer.** The contest as a whole. Its parts pass their tests one by one, and [what works today](status.md) gives the state on chain. The evidence does not establish an end-to-end paid improvement, independent replay, hostile participation, sustained operation or a customer. A component benchmark cannot establish any of these.

**Evidence.** Read [the open claims](open.md) alongside `claims.toml`. The engine, wallet-free verification, outside check and buyer each have a separate evidence gap. The target for uninterrupted operation is 2027-01-06.

**Unknowns.** A target date proves nothing about delivery. Look for receipts, a matching outside recomputation and a purchase before crediting those claims.
