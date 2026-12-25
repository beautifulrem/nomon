# Judging guide

Nomon is a Bittensor subnet that pays for smaller updates, and only when they are provably exact. This page is for a judge of the [2026 Bittensor Global Hackathon](https://www.hackquest.io/hackathons/2026-Bittensor-Global-Hackathon) with five minutes: what exists, how to check it, and what is missing.

<!-- begin status -->
> **Testnet, subnet 772, read at block 8,739,356 on 2026-12-25 at 16:35 UTC.** Registered at block 8,730,599. Emission has not started. No weights are on chain. No round has run. Registered keys: 4. With a validator permit: 2.
<!-- end status -->

A program reads this status from the chain and writes it here. The rules, the formats of the files and their tests exist. The engine that runs them is being built.

<!-- begin counts -->
20 of 49 claims have a proof that is run or opened. 29 say "not yet".
<!-- end counts -->

[One list](open.md) has all of them.

## Check it yourself

You need this repository and [uv](https://docs.astral.sh/uv/). No step needs a wallet, and nothing is signed.

<!-- begin steps -->
| Do this | See that | What it printed for us |
|---|---|---|
| `uv run --locked deploy/state.py testnet` | One line for each entry of state.toml, checked at the finalized block of the reading and beginning with ok, followed by a head line that checks the latest finalized block for drift. An endpoint is asked up to three times, and each try without an answer is a line that begins with no answer from. If none answers, it prints not checked and ends with exit code 75. The library may add errors of its own about such an endpoint. | [tests/recorded/judges/state.txt](../tests/recorded/judges/state.txt) |
| `uv run --locked pytest -q tests/test_spec.py tests/test_spec_source.py tests/test_tasks.py tests/test_vectors.py` | A last line that counts the tests that passed and names none that failed. It counts a test that is expected to fail as xfailed, and the list of what is not done names each of those. | [tests/recorded/judges/rules.txt](../tests/recorded/judges/rules.txt) |
| not yet, 2026-12-30 | The weight that one update earned, read back from the chain at its block, is the one that its receipt gives. | not yet, 2026-12-30 |
| not yet, 2027-01-03 | For one result of a round, the command says match, mismatch or not checked. | not yet, 2027-01-03 |
| not yet, 2027-01-10 | A copy and a flipped bit are refused, each with the code of its reason, and earn nothing. | not yet, 2027-01-10 |
| not yet, 2027-01-11 | The payment for one record, found on chain at its block. | not yet, 2027-01-11 |
<!-- end steps -->

A step that cannot be made says "not checked" and never passes. Without a network the first command says so, and the tests name what they could not check. The last column is a copy of what each command printed when we ran it; tests are added, so your run may count more. `deploy/check.sh` runs these and every other check; it needs [mise](https://mise.jdx.dev).

## The criteria of the contest

Each row is one claim. A row without evidence says "not yet" and the day by which it is due. The last column says what the evidence leaves open.

<!-- begin criteria -->
| Criterion, points | Our claim | Evidence | Link | What this does not show |
|---|---|---|---|---|
| Incentive mechanism design, 30 | A new program takes the record only after a betting test. The test limits how often chance alone wins. | `uv run --locked pytest -q tests/test_spec.py::test_wealth_is_a_fair_game tests/test_spec.py::test_real_gain_is_proven_and_copy_is_not` | [spec/records.py](../spec/records.py) | The tests use made-up series of savings. How often a false record happens on real rounds is not measured. |
| Incentive mechanism design, 30 | Only a proven gain earns credit, and the credit halves every 30 rounds. What nobody has earned stays vacant. | `uv run --locked python -c "from spec.params import load; from spec.rewards import Gain, shares; p = load('testnet'); new, old = (shares([Gain('a', 40_000, age)], p)[0]['a'] for age in (0, 30)); assert abs(new - 2 * old) <= 2 and shares([], p) == ({}, 1_000_000)"` | [spec/rewards.py](../spec/rewards.py) | The gain in this command is made up. It shows the rule, not that anything was paid. The payment rules are decided on 2026-12-28, so this code may still change. |
| Incentive mechanism design, 30 | A program stays sealed for its first three rounds, and the earlier commitment goes first. | `uv run --locked pytest -q tests/test_entries.py` | [spec/entries.py](../spec/entries.py) | These tests show the rules for a seal, not a seal on chain. Whether the time lock holds there is being measured until 2026-12-27. |
| Incentive mechanism design, 30 | Stakers move at most 30% of the budget between domains. One domain gains at most 20 points, and at most 5 in a season. Splitting a wallet changes nothing. | `uv run --locked pytest -q tests/test_spec.py::test_caps_hold_for_random_histories tests/test_spec.py::test_splitting_a_wallet_changes_nothing` | [spec/steering.py](../spec/steering.py) | The split between the two mechanisms is on chain, as state.toml shows. No staker has stated a preference, so nothing has been steered. |
| Incentive mechanism design, 30 | What nobody has earned is burned, and we do not get it either. | not yet, 2026-12-28 | not yet, 2026-12-28 | The rule is not decided. Four payment rules are being compared. |
| Incentive mechanism design, 30 | Cheaters enter every season and earn nothing: a copy, a flipped bit, too much output, a claim that opens too early. | not yet, 2027-01-10 | not yet, 2027-01-10 | No hostile miner has entered. A wrong byte, a copy and an early claim are refused in tests of the rules only. |
| Incentive mechanism design, 30 | One record was proven, paid and recomputed. | not yet, 2027-01-11 | not yet, 2027-01-11 | No program has challenged the start line, and nothing has been paid. |
| Incentive mechanism design, 30 | Stake has moved the mix of tasks twice, traced from the stake to the weights on chain. | not yet, 2027-01-11 | not yet, 2027-01-11 | No preference has been stated. |
| Incentive mechanism design, 30 | Each attack that we list has a program and a result, and a table shows who would be paid with each defence switched off. | not yet, 2027-01-12 | not yet, 2027-01-12 | No such program has run. |
| Incentive mechanism design, 30 | Anybody can repeat the simulations behind the record rule and the seal. | not yet, 2027-01-13 | not yet, 2027-01-13 | The simulations are done, but their scripts are not public. Until then their results are our word. |
| Incentive mechanism design, 30 | The rate of false records is measured on 30 real rounds for each domain. | not yet, 2027-02-03 | not yet, 2027-02-03 | This needs 30 rounds, so it cannot be had before the submission. |
| Technical execution, 25 | What this page says about the subnet on chain was read from the chain, and one command reads it again: registration, emission, permits, split and weights. | `uv run --locked deploy/state.py testnet` | [state.toml](../state.toml) | It shows what is on chain and nothing about work done: a permit and a split come before any work. Rounds and records are not read from the chain: the command counts the round files in this repository and says so in those two lines. |
| Technical execution, 25 | The rules exist as code with tests. They use integers and exact fractions only, and they answer fixed inputs as the published vectors say. | `uv run --locked pytest -q tests/test_spec.py tests/test_spec_source.py tests/test_tasks.py tests/test_vectors.py` | [vectors](../vectors) | No validator imports these rules yet. Nobody outside has written a second implementation. |
| Technical execution, 25 | Every file that miners, stakers, validators and checkers exchange is fixed to the byte. | `uv run --locked pytest -q tests/test_formats.py` | [docs/formats.md](../docs/formats.md) | The tests write and read these files themselves. They do not show that a validator has read a bundle that a miner sent. |
| Technical execution, 25 | A file of a miner is fetched only over HTTPS and from no private address, within limits for size and time, and it appears on the disk only when its hash is right. | `uv run --locked pytest -q tests/test_fetch.py` | [nomon/fetch.py](../nomon/fetch.py) | No test leaves this machine: every connection ends at a server of the test, which sends what the test tells it. The tests do not show a download from the host of a stranger. |
| Technical execution, 25 | The settings that only the owner of the subnet can change stand in one file, and one command compares them with the chain and names each difference. | `uv run --locked pytest -q tests/test_settings.py` | [deploy/settings.py](../deploy/settings.py) | The tests show which differences the command finds and which transactions would remove them. They do not read the chain. The command itself does and prints both sides, but it has no answer of its own for an endpoint that is down, so it is not among the proofs. |
| Technical execution, 25 | One command runs every check: tests, types, lint, secrets, links, known holes and licences of dependencies. | the file | [deploy/check.sh](../deploy/check.sh) | The file shows which checks exist. Only a run shows that they pass. |
| Technical execution, 25 | A check that could not be made says "not checked" and ends with exit code 75. It never counts as passed. | `uv run --locked pytest -q tests/test_state.py::test_no_endpoint_means_not_checked tests/test_claims.py::test_a_proof_holds_is_broken_or_was_not_checked` | [deploy/check.sh](../deploy/check.sh) | These two tests take the network away by pretending. That deploy/check.sh passes the 75 on is tested in deploy/test_check.py, which needs mise and some minutes. |
| Technical execution, 25 | CI runs the check command on Linux for x86-64 and arm64 and on macOS, and compares the vectors of all three. | the page | [github.com/beautifulrem/nomon/actions/workflows/ci.yml](https://github.com/beautifulrem/nomon/actions/workflows/ci.yml) | The page lists each run and whether it passed. A run makes the checks that the public files hold. Whether the proofs of these claims and the opening of the addresses are among them is a claim of its own in this table. |
| Technical execution, 25 | CI in public runs the proof of every claim on this page and opens every address. | the page | [github.com/beautifulrem/nomon/actions/runs/51861827062](https://github.com/beautifulrem/nomon/actions/runs/51861827062) | The page shows the run of 2026-12-26 on Linux for x86-64 and arm64 and on macOS; later runs stand under ci.yml. |
| Technical execution, 25 | Every constant of the rules stands in rules.toml, with its unit, its status and where it comes from. | not yet, 2026-12-28 | not yet, 2026-12-28 | The bets of the record rule still stand in spec/records.py, until an experiment has chosen them. The test that asks for them in rules.toml is marked as an expected failure. |
| Technical execution, 25 | One real update goes through the whole path: fetched, run in the sandbox, checked, scored, and put on chain as a weight. | not yet, 2026-12-30 | not yet, 2026-12-30 | The engine is being built. No update has gone the whole way from a fetched file to a weight. |
| Technical execution, 25 | A miner's program runs in a jail, and a probe that tries everything forbidden is refused at every start. | not yet, 2027-01-03 | not yet, 2027-01-03 | No program of a miner has run on a validator. |
| Technical execution, 25 | Anybody checks a result in five minutes with one command, without a wallet and without our servers. It says match, mismatch or not checked. | not yet, 2027-01-03 | not yet, 2027-01-03 | The command does not exist, and there is no result to check. |
| Technical execution, 25 | A round runs every day on testnet, without a gap. | not yet, 2027-01-04 | not yet, 2027-01-04 | The engine that runs a round is not finished. |
| Technical execution, 25 | Somebody outside the team recomputed a round and got the same bytes. | not yet, 2027-01-13 | not yet, 2027-01-13 | There is nothing to recompute, and nobody has been asked. |
| Market relevance and commercial potential, 15 | Mender advertises robust delta updates on its Professional plan at $291 a month for up to 250 devices, and not on its Basic plan at $34 a month for up to 50 devices. | the page | [mender.io/pricing/plans](https://mender.io/pricing/plans) | The page shows an advertised price tier that bundles scheduled deployments and retries as well, not a purchase receipt or a buyer for a smaller delta. |
| Market relevance and commercial potential, 15 | A stranger's two files give a table with size, memory and time, first for the public releases of three update tools. | not yet, 2027-01-06 | not yet, 2027-01-06 | The command does not exist. |
| Market relevance and commercial potential, 15 | On 173 pairs of real versions our best method left patches 27% to 43% smaller than the best general tool for native software, 32% for Android apps, 28% for fine-tuned models and 15% for training checkpoints. For firmware, source code and JavaScript packages it gained nothing. | not yet, 2027-01-12 | not yet, 2027-01-12 | The study is done, but its scripts and results are not public. Until then these numbers are our word. They show size only, not memory or time. |
| Market relevance and commercial potential, 15 | One organisation outside the team pays for a commissioned track or a supported release of a winning codec. | not yet, 2027-02-03 | not yet, 2027-02-03 | We have asked no buyer, and nobody has paid or agreed to pay for a smaller delta. |
| Suitability for Bittensor, 10 | The work does not end with a first winner: tasks are updates that were published after the program was committed, drawn by the hash of a block that nobody knew before. | `uv run --locked pytest -q tests/test_tasks.py` | [spec/tasks.py](../spec/tasks.py) | These are the rules of the selection. No source is read yet, and no task has been drawn on the subnet. |
| Suitability for Bittensor, 10 | A miner from outside the team was scored. | not yet, 2027-01-08 | not yet, 2027-01-08 | Nobody has been invited, and nothing has been scored. The guide counts the keys whose coldkey is not listed as ours. |
| Suitability for Bittensor, 10 | Checking a result costs far less than finding it: one validator and one miner are calculated in dollars from measured cost. | not yet, 2027-01-12 | not yet, 2027-01-12 | Nothing has been measured on a validator. |
| Scalability and economic sustainability, 10 | The rules know three domains with base weights and listed sources: native software 35%, Android apps 40%, AI weights 25%. | `uv run --locked python -c "from spec.params import domains; assert domains() == {'native': 350_000, 'android': 400_000, 'weights': 250_000}"` | [rules.toml](../rules.toml) | Only the rules know the domains. No source is read, and Android apps have no start line. |
| Scalability and economic sustainability, 10 | A round with 128 entries in each domain runs on our machines. | not yet, 2027-01-10 | not yet, 2027-01-10 | Not measured, because the engine is not finished. |
| Scalability and economic sustainability, 10 | An offer for a first paying user stands on one page, with price, content and who does what. | not yet, 2027-01-15 | not yet, 2027-01-15 | Nobody pays. The only income that the rules know is emission. |
| Go-to-market strategy, 10 | The codec is tried every day on the models that another subnet really moves, and each restored file is compared with the hash on that subnet's chain. | not yet, 2027-01-08 | not yet, 2027-01-08 | Nothing runs daily, and no subnet has agreed to anything. |
| Go-to-market strategy, 10 | An English whitepaper states the rules, the proof behind the record rule and the measured numbers. | not yet, 2027-01-17 | not yet, 2027-01-17 | Not written. |
| Go-to-market strategy, 10 | A documentation site says how to mine, validate, steer and check, and its commands are tested. | not yet, 2027-01-17 | not yet, 2027-01-17 | Only the home page, this guide and the list of what is not proven exist, and they are not hosted. |
| Go-to-market strategy, 10 | A short page and a deck name the first customer, the price and the way to mainnet. | not yet, 2027-01-17 | not yet, 2027-01-17 | Not written. No customer has been asked. |
<!-- end criteria -->

## The main numbers

<!-- begin numbers -->
| Number | We said beforehand | Measured again in public | Recomputed by somebody outside |
|---|---|---|---|
| Native software: how much smaller a patch is than that of the best general tool | 27% to 43% | not yet, 2027-01-12 | not yet, 2027-01-13 |
| Android apps: the same | 32% | not yet, 2027-01-12 | not yet, 2027-01-13 |
| Fine-tuned models: the same | 28% | not yet, 2027-01-12 | not yet, 2027-01-13 |
| Training checkpoints: the same | 15% | not yet, 2027-01-12 | not yet, 2027-01-13 |
<!-- end numbers -->

We measured these numbers ourselves, and the scripts and results are not public yet. Until they are, the numbers are our word. They are about size only, not memory or time. The check from outside is planned for a round of the subnet. Nobody outside has been asked to repeat the study.

## What is ours

<!-- begin ours -->
Testnet: the coldkey that owns the subnet is `5DFwbqZ2Z8dXSCHVDdXoAF5z3WV52khR4KBqPGfzcLSVxpN9`. Registered keys: 4. With a validator permit: 2. With a coldkey that `networks.toml` lists as ours: 4. With another coldkey: 0.
<!-- end ours -->

A program compares the coldkey of every key on the subnet with the coldkeys that [`networks.toml`](../networks.toml) lists as ours, and writes the line above. A key with another coldkey is a stranger's, or one of ours that the list still misses. The list of our keys by address and role is not complete yet; [the list of what is not done](open.md) has its day. We have invited nobody. Count us as one participant, whatever the number of keys.

## What existed before the contest

Nomon began as Diffgolf. Its prototype won third prize at the Shenzhen Proof of Intelligence AI Ideathon on 2026-12-13: [the prototype](https://github.com/beautifulrem/diffgolf-shenzhen). Work on this repository started on 2026-12-23, and no code was copied from the prototype. The public history begins one day later, with [this commit](https://github.com/beautifulrem/nomon/commit/de405e018e2360abfd288656bef79bce5910140d).

[The table in the README](../README.md#earlier-work-and-award) says for each part what the prototype had and what is new. We ask to be judged only on what is new.

## What does not work

[The list of what is not done or not proven](open.md) names every claim that still waits, with the day by which it is due, and what each proof leaves open. Nothing is left out of it on purpose. If you find something that is, please [open an issue](https://github.com/beautifulrem/nomon/issues/new/choose).
