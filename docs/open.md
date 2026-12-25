# What is not done or not proven

This is the one list. `deploy/pages.py` writes its tables from [`claims.toml`](../claims.toml), which holds every claim that the README, the [judging guide](judges.md) and the home page make. Nobody types in the tables.

<!-- begin status -->
> **Testnet, subnet 772, read at block 8,739,356 on 2026-12-25 at 16:35 UTC.** Registered at block 8,730,599. Emission has not started. No weights are on chain. No round has run. Registered keys: 4. With a validator permit: 2.
<!-- end status -->

<!-- begin counts -->
20 of 49 claims have a proof that is run or opened. 29 say "not yet".
<!-- end counts -->

## Not done

Sorted by the day by which each is due. The last column names the work package that closes it. Our plan is not public yet.

<!-- begin open -->
| Due | Claim | What is missing | Made in | Package |
|---|---|---|---|---|
| 2026-12-28 | What nobody has earned is burned, and we do not get it either. | The rule is not decided. Four payment rules are being compared. | README, judging guide | WP-09 |
| 2026-12-28 | Every constant of the rules stands in rules.toml, with its unit, its status and where it comes from. | The bets of the record rule still stand in spec/records.py, until an experiment has chosen them. The test that asks for them in rules.toml is marked as an expected failure. | README, judging guide | WP-09 |
| 2026-12-30 | One real update goes through the whole path: fetched, run in the sandbox, checked, scored, and put on chain as a weight. | The engine is being built. No update has gone the whole way from a fetched file to a weight. | README, judging guide | WP-11 |
| 2027-01-03 | A miner's program runs in a jail, and a probe that tries everything forbidden is refused at every start. | No program of a miner has run on a validator. | judging guide | WP-13 |
| 2027-01-03 | Anybody checks a result in five minutes with one command, without a wallet and without our servers. It says match, mismatch or not checked. | The command does not exist, and there is no result to check. | judging guide | WP-18 |
| 2027-01-04 | A round runs every day on testnet, without a gap. | The engine that runs a round is not finished. | judging guide | WP-22 |
| 2027-01-04 | Every key of ours is listed by address and role, and every round names each recipient as outside, team or burned. | The guide counts the keys whose coldkey is listed as ours. It does not name each key with its role, and nothing has been paid whose recipient could be named. | judging guide | WP-22 |
| 2027-01-06 | A stranger's two files give a table with size, memory and time, first for the public releases of three update tools. | The command does not exist. | judging guide | WP-36 |
| 2027-01-08 | A miner from outside the team was scored. | Nobody has been invited, and nothing has been scored. The guide counts the keys whose coldkey is not listed as ours. | judging guide | WP-89 |
| 2027-01-08 | The codec is tried every day on the models that another subnet really moves, and each restored file is compared with the hash on that subnet's chain. | Nothing runs daily, and no subnet has agreed to anything. | judging guide | WP-38 |
| 2027-01-10 | Cheaters enter every season and earn nothing: a copy, a flipped bit, too much output, a claim that opens too early. | No hostile miner has entered. A wrong byte, a copy and an early claim are refused in tests of the rules only. | judging guide | WP-23 |
| 2027-01-10 | A round with 128 entries in each domain runs on our machines. | Not measured, because the engine is not finished. | judging guide | WP-54 |
| 2027-01-11 | One record was proven, paid and recomputed. | No program has challenged the start line, and nothing has been paid. | judging guide | WP-26 |
| 2027-01-11 | Stake has moved the mix of tasks twice, traced from the stake to the weights on chain. | No preference has been stated. | judging guide | WP-27 |
| 2027-01-12 | Each attack that we list has a program and a result, and a table shows who would be paid with each defence switched off. | No such program has run. | judging guide | WP-53 |
| 2027-01-12 | On 173 pairs of real versions our best method left patches 27% to 43% smaller than the best general tool for native software, 32% for Android apps, 28% for fine-tuned models and 15% for training checkpoints. For firmware, source code and JavaScript packages it gained nothing. | The study is done, but its scripts and results are not public. Until then these numbers are our word. They show size only, not memory or time. | README, judging guide | WP-45 |
| 2027-01-12 | Checking a result costs far less than finding it: one validator and one miner are calculated in dollars from measured cost. | Nothing has been measured on a validator. | README, judging guide | WP-37 |
| 2027-01-13 | Anybody can repeat the simulations behind the record rule and the seal. | The simulations are done, but their scripts are not public. Until then their results are our word. | README, judging guide | WP-29 |
| 2027-01-13 | Somebody outside the team recomputed a round and got the same bytes. | There is nothing to recompute, and nobody has been asked. | judging guide | WP-30 |
| 2027-01-13 | The backing that earns a domain half of its cap was set by looking at the holders of 139 subnets. | The comparison is done, but its script and data are not public. | README | WP-29 |
| 2027-01-13 | From SmolLM2-135M to its Instruct version, 269.1 MB, zstd alone needs 210.4 MB, the BitX method 153.1 MB and ordered differences 140.7 MB. | Measured before the contest, in a repository that is not public. The run is repeated here before the submission. | home page | WP-29 |
| 2027-01-15 | An offer for a first paying user stands on one page, with price, content and who does what. | Nobody pays. The only income that the rules know is emission. | judging guide | WP-80 |
| 2027-01-17 | An English whitepaper states the rules, the proof behind the record rule and the measured numbers. | Not written. | judging guide | WP-31 |
| 2027-01-17 | A documentation site says how to mine, validate, steer and check, and its commands are tested. | Only the home page, this guide and the list of what is not proven exist, and they are not hosted. | judging guide | WP-46 |
| 2027-01-17 | A short page and a deck name the first customer, the price and the way to mainnet. | Not written. No customer has been asked. | judging guide | WP-32 |
| 2027-01-17 | The three reliefs of the home page are computed from real files: ripgrep 15.0.0 to 15.1.0, AntennaPod 3.12.3 to 3.13.0, and a slice of SmolLM2-135M against its Instruct version. | The home page and the script that computes the reliefs are not public. The numbers describe the change, not the size of a patch. | home page | WP-46 |
| 2027-01-18 | Nomon is an entry in the first track of the 2026 Bittensor Global Hackathon. | The project has no page on the contest's site yet. Only the owner can send the forms. | judging guide, home page | WP-33 |
| 2027-02-03 | The rate of false records is measured on 30 real rounds for each domain. | This needs 30 rounds, so it cannot be had before the submission. | judging guide | WP-70 |
| 2027-02-03 | One organisation outside the team pays for a commissioned track or a supported release of a winning codec. | We have asked no buyer, and nobody has paid or agreed to pay for a smaller delta. | judging guide | WP-80 |
<!-- end open -->

## Proven, and what the proof leaves open

<!-- begin limits -->
| Claim | Proof | What the proof does not show |
|---|---|---|
| A new program takes the record only after a betting test. The test limits how often chance alone wins. | `uv run --locked pytest -q tests/test_spec.py::test_wealth_is_a_fair_game tests/test_spec.py::test_real_gain_is_proven_and_copy_is_not` in [spec/records.py](../spec/records.py) | The tests use made-up series of savings. How often a false record happens on real rounds is not measured. |
| Only a proven gain earns credit, and the credit halves every 30 rounds. What nobody has earned stays vacant. | `uv run --locked python -c "from spec.params import load; from spec.rewards import Gain, shares; p = load('testnet'); new, old = (shares([Gain('a', 40_000, age)], p)[0]['a'] for age in (0, 30)); assert abs(new - 2 * old) <= 2 and shares([], p) == ({}, 1_000_000)"` in [spec/rewards.py](../spec/rewards.py) | The gain in this command is made up. It shows the rule, not that anything was paid. The payment rules are decided on 2026-12-28, so this code may still change. |
| A program stays sealed for its first three rounds, and the earlier commitment goes first. | `uv run --locked pytest -q tests/test_entries.py` in [spec/entries.py](../spec/entries.py) | These tests show the rules for a seal, not a seal on chain. Whether the time lock holds there is being measured until 2026-12-27. |
| Stakers move at most 30% of the budget between domains. One domain gains at most 20 points, and at most 5 in a season. Splitting a wallet changes nothing. | `uv run --locked pytest -q tests/test_spec.py::test_caps_hold_for_random_histories tests/test_spec.py::test_splitting_a_wallet_changes_nothing` in [spec/steering.py](../spec/steering.py) | The split between the two mechanisms is on chain, as state.toml shows. No staker has stated a preference, so nothing has been steered. |
| What this page says about the subnet on chain was read from the chain, and one command reads it again: registration, emission, permits, split and weights. | `uv run --locked deploy/state.py testnet` in [state.toml](../state.toml) | It shows what is on chain and nothing about work done: a permit and a split come before any work. Rounds and records are not read from the chain: the command counts the round files in this repository and says so in those two lines. |
| The rules exist as code with tests. They use integers and exact fractions only, and they answer fixed inputs as the published vectors say. | `uv run --locked pytest -q tests/test_spec.py tests/test_spec_source.py tests/test_tasks.py tests/test_vectors.py` in [vectors](../vectors) | No validator imports these rules yet. Nobody outside has written a second implementation. |
| Every file that miners, stakers, validators and checkers exchange is fixed to the byte. | `uv run --locked pytest -q tests/test_formats.py` in [docs/formats.md](../docs/formats.md) | The tests write and read these files themselves. They do not show that a validator has read a bundle that a miner sent. |
| A file of a miner is fetched only over HTTPS and from no private address, within limits for size and time, and it appears on the disk only when its hash is right. | `uv run --locked pytest -q tests/test_fetch.py` in [nomon/fetch.py](../nomon/fetch.py) | No test leaves this machine: every connection ends at a server of the test, which sends what the test tells it. The tests do not show a download from the host of a stranger. |
| The settings that only the owner of the subnet can change stand in one file, and one command compares them with the chain and names each difference. | `uv run --locked pytest -q tests/test_settings.py` in [deploy/settings.py](../deploy/settings.py) | The tests show which differences the command finds and which transactions would remove them. They do not read the chain. The command itself does and prints both sides, but it has no answer of its own for an endpoint that is down, so it is not among the proofs. |
| One command runs every check: tests, types, lint, secrets, links, known holes and licences of dependencies. | the file in [deploy/check.sh](../deploy/check.sh) | The file shows which checks exist. Only a run shows that they pass. |
| A check that could not be made says "not checked" and ends with exit code 75. It never counts as passed. | `uv run --locked pytest -q tests/test_state.py::test_no_endpoint_means_not_checked tests/test_claims.py::test_a_proof_holds_is_broken_or_was_not_checked` in [deploy/check.sh](../deploy/check.sh) | These two tests take the network away by pretending. That deploy/check.sh passes the 75 on is tested in deploy/test_check.py, which needs mise and some minutes. |
| CI runs the check command on Linux for x86-64 and arm64 and on macOS, and compares the vectors of all three. | the page in [github.com/beautifulrem/nomon/actions/workflows/ci.yml](https://github.com/beautifulrem/nomon/actions/workflows/ci.yml) | The page lists each run and whether it passed. A run makes the checks that the public files hold. Whether the proofs of these claims and the opening of the addresses are among them is a claim of its own in this table. |
| CI in public runs the proof of every claim on this page and opens every address. | the page in [github.com/beautifulrem/nomon/actions/runs/51861827062](https://github.com/beautifulrem/nomon/actions/runs/51861827062) | The page shows the run of 2026-12-26 on Linux for x86-64 and arm64 and on macOS; later runs stand under ci.yml. |
| Mender advertises robust delta updates on its Professional plan at $291 a month for up to 250 devices, and not on its Basic plan at $34 a month for up to 50 devices. | the page in [mender.io/pricing/plans](https://mender.io/pricing/plans) | The page shows an advertised price tier that bundles scheduled deployments and retries as well, not a purchase receipt or a buyer for a smaller delta. |
| The work does not end with a first winner: tasks are updates that were published after the program was committed, drawn by the hash of a block that nobody knew before. | `uv run --locked pytest -q tests/test_tasks.py` in [spec/tasks.py](../spec/tasks.py) | These are the rules of the selection. No source is read yet, and no task has been drawn on the subnet. |
| The rules know three domains with base weights and listed sources: native software 35%, Android apps 40%, AI weights 25%. | `uv run --locked python -c "from spec.params import domains; assert domains() == {'native': 350_000, 'android': 400_000, 'weights': 250_000}"` in [rules.toml](../rules.toml) | Only the rules know the domains. No source is read, and Android apps have no start line. |
| The prototype, Diffgolf, won third prize at the Shenzhen Proof of Intelligence AI Ideathon on 2026-12-13. It had the idea, the steering formula, a manifest for miners and 60 transactions on a local chain. | the page in [github.com/beautifulrem/diffgolf-shenzhen](https://github.com/beautifulrem/diffgolf-shenzhen) | The address shows the prototype, not the prize. We found no public page of the organisers that names the winners. |
| Work on this repository started on 2026-12-23, and no code was copied from the prototype. | the page in [github.com/beautifulrem/nomon/commits/main](https://github.com/beautifulrem/nomon/commits/main) | The public history begins on 2026-12-24, a day later than our own. Whether code was copied can be checked file by file against the prototype. |
| Everything here is under the Apache License 2.0. | the file in [LICENSE](../LICENSE) | It covers this repository. Each entry of a miner names its own licence. |
| Tests compare the list of what is not done with the code. A day that has passed, a file that has appeared, a test that is not marked to fail any more and a published page whose words have changed each fail. | `uv run --locked pytest -q tests/test_claims.py tests/test_pages.py tests/test_links.py` in [tests/test_claims.py](../tests/test_claims.py) | The tests pass when the list agrees with the code of today. They cannot show that a reader found every claim on a page, and a claim that waits for something outside this repository is compared with nothing before its day. |
<!-- end limits -->

## How this list stays true

The tests compare the list with the code at every commit that the checks see, and so at every release:

- Every command of a proof is run, and every address is opened. A proof that could not be checked is called "not checked". That is no pass, and where CI runs the checks it fails.
- A claim that says "not yet" fails on the day after its date. Then it gets its proof, or a new day and the reason.
- A claim can name the files that will make it true and do not exist yet. When one appears, the test fails until the claim has its proof or says what is still missing.
- A test that is marked as an expected failure, or skipped on every machine, must be named by a claim here. When it is not marked any more, that claim fails until it has its proof.
- The tables here must be what the program writes from `claims.toml` today.
- A number in the README or in the judging guide that no claim covers fails.
- When the words of a published page change, a test fails until somebody has read the page again: for a claim that this list does not have, and for a state of the chain that somebody typed.

Is something missing here? Please [open an issue](https://github.com/beautifulrem/nomon/issues/new/choose).
