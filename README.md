# Nomon

[![ci](https://github.com/beautifulrem/nomon/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/beautifulrem/nomon/actions/workflows/ci.yml)

**A Bittensor subnet that pays for smaller updates, and only when they are provably exact.**

Most of an update repeats what you already have. Miners submit a program that turns the old version and a small patch into the new version. Validators test it on updates that were published after the program was committed. The result must match byte for byte. One number decides: the bytes it takes to deliver an update, against the best program so far. Only a proven improvement is paid.

<!-- begin status -->
> **Testnet, subnet 772, read at block 8,739,356 on 2026-12-25 at 16:35 UTC.** Registered at block 8,730,599. Emission has not started. No weights are on chain. No round has run. Registered keys: 4. With a validator permit: 2.
<!-- end status -->

This repository holds the rules as tested code, and the parts of the engine that are finished. The rest is being built and follows here part by part. For judges: [what you can check](docs/judges.md), and [what is not done or not proven](docs/open.md).

## Try the rules

With [uv](https://docs.astral.sh/uv/):

```sh
git clone https://github.com/beautifulrem/nomon
cd nomon
uv run pytest
```

| Path | What it is |
|---|---|
| [`rules.toml`](rules.toml) | Constants of the rules, each with its unit, its status (measured, simulated or only proposed) and where it comes from |
| [`networks.toml`](networks.toml) | Where the subnet lives: chain, number, owner, and the keys of our own validator and miners |
| [`spec/records.py`](spec/records.py) | Has a new program really beaten the best one? A betting test that limits how often chance wins |
| [`spec/rewards.py`](spec/rewards.py) | What a proven gain earns, and how that halves every 30 days |
| [`spec/steering.py`](spec/steering.py) | How stakers move a limited part of the budget between domains |
| [`spec/entries.py`](spec/entries.py) | How a commitment becomes an entry, and which entry starts |
| [`spec/tasks.py`](spec/tasks.py) | Which updates become tasks: drawn by the hash of a block that nobody knew before |
| [`spec/formats.py`](spec/formats.py) | The exact bytes that miners, stakers, validators and outside checkers exchange. [Description](docs/formats.md) |
| [`vectors/`](vectors) | What these rules answer to fixed inputs, for a second implementation |
| [`nomon/fetch.py`](nomon/fetch.py) | Downloads a miner's files from a host that the miner chooses: only HTTPS, no private address, limits for size and time, and a file appears only when its hash is right |
| [`deploy/settings.py`](deploy/settings.py) | The settings that only the owner of the subnet can change, compared with the chain. [The values for testnet](deploy/settings/testnet.toml) |
| [`deploy/check.sh`](deploy/check.sh) | Every check in one command: tests, types, lint, secrets, known holes and licences of dependencies. Needs [mise](https://mise.jdx.dev) |

The rules use integers and exact fractions only, so every machine gets the same answer. CI works out all vectors again on x86-64 and arm64 and compares them.

## Three domains

| Domain | Base weight | Updates come from |
|---|---:|---|
| Native software | 35% | Debian, PyPI, GitHub releases |
| Android apps | 40% | F-Droid |
| AI weights | 25% | Fine-tuned models and training checkpoints |

Stakers can steer 30% of the budget between domains, within the limits in `rules.toml`.

We chose the domains by measuring 173 pairs of real versions from 13 kinds of data. The best method we have left patches that were 27% to 43% smaller than those of the best general tool (zstd, xdelta3, bsdiff, HDiffPatch) for native software, 32% for Android apps, 28% for fine-tuned models and 15% for training checkpoints. That is where miners start, unpaid. For firmware, source code and JavaScript packages we gained nothing, so they are not in the subnet. The weights are less certain than the choice of domains.

## Short answers

- **Why a subnet and not one prize?** The data change every day, finding a better program is hard, and checking one is exact and far cheaper than finding it. A prize ends with its first winner.
- **What if somebody copies the winner?** A program stays sealed for its first three rounds, and the earlier commitment goes first. In our simulations the seal alone is not enough in every case.
- **What if nobody improves?** Then nobody is paid for it, and we do not get it either: the plan is to burn that share. Whether this is the best rule is still being tested.

## Not published yet

The experiments behind these numbers, the design documents, the runner for the programs of miners, the home page, the tests on a chain of our own and the setup of the second validator's machine are not public yet. Until they are, the measurements above are our word. Files here name some of them: folders under `research/`, `runner/`, `website/`, `tests/localnet/` and `deploy/validator2/`, the pages `docs/engine.md`, `docs/decisions.md` and `docs/launch.md`, and codes such as X11, RQ-05 or TSK-10, which stand for experiments, open questions and requirements.

## Earlier work and award

This project began as **Diffgolf**. Its prototype won **third prize at the Shenzhen Proof of Intelligence AI Ideathon** on 2026-12-13 ([prototype](https://github.com/beautifulrem/diffgolf-shenzhen)). Work on this repository started on 2026-12-23, and the project was renamed Nomon on 2026-12-24. No code was copied from the prototype. We ask to be judged only on what is new.

| Part | In the awarded prototype | New since 2026-12-23 |
|---|---|---|
| Idea: commit code first, test it on later updates, byte-exact, smallest wins | yes | unchanged |
| Stake steering | the formula, the 70/30 split and the limits of 20 and 5 points | rewritten; support now counts as a share of the subnet's stake, with the half-way point compared with holders on 139 subnets |
| Domains and base weights | four domains, weights assumed | three domains, derived from 173 measured pairs from 13 kinds of data |
| Record rule | a fixed threshold in two batches | replaced by a betting test with a bounded rate of false records |
| Rewards | another formula | replaced by a credit that halves every 30 days |
| Tasks and file formats | a manifest for miners; a block hash was read, but the tasks were always the same demo files | tasks are drawn by a block hash; every exchanged file is fixed to the byte, with test vectors |
| Chain | 60 transactions on a local chain; the public testnet was only read | a subnet of its own; the status above says where it lives and what it holds |
| Engine for daily rounds | none; an interactive web demo | not finished yet |
| Codecs: three delta engines for executables, and ordered differences for AI weights, a published method (ULPack) | yes, older than the prototype or shown in it | not claimed as new; they are the unpaid start line |

## Take part

- [Contributing](CONTRIBUTING.md) says how to run the checks and what a change needs.
- [Open an issue](https://github.com/beautifulrem/nomon/issues/new/choose) for a question, a mistake or a better rule. Please report a hole [in private](SECURITY.md).
- [The changelog](CHANGELOG.md) says who has to act after a change.

The licence is [Apache-2.0](LICENSE).
