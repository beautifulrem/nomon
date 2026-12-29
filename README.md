# Nomon

[![ci](https://github.com/beautifulrem/nomon/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/beautifulrem/nomon/actions/workflows/ci.yml)

**A Bittensor subnet built to pay for smaller updates, and only when they are provably exact.**

Most of an update repeats what you already have. Miners submit a program that turns the old version and a small patch into the new version. Validators test it on updates that were published after the program was committed. The result must match byte for byte. One number decides: the bytes it takes to deliver an update, against the best program so far. Only a proven improvement is paid.

<!-- begin status -->
> **Testnet, subnet 772, read at block 8,762,246 on 2026-12-28 at 20:53 UTC.** Registered at block 8,730,599. Emission has not started, so nobody has been paid. Weights were set once, from block 8,752,722, and burn everything. Validators that set them: 1 for mechanism 0 and 1 for mechanism 1. No round is published. Registered keys: 13. With a validator permit: 2.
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
| [`paper/`](paper/nomon.pdf) | The whitepaper, a draft. `paper/build.py` takes every number in it from files of this repository |
| [`vectors/`](vectors) | What these rules answer to fixed inputs, for a second implementation |
| [`nomon/fetch.py`](nomon/fetch.py) | Downloads a miner's files from a host that the miner chooses: only HTTPS, no private address, limits for size and time, and a file appears only when its hash is right |
| [`nomon/sources/`](nomon/sources) | Records what each source publishes, and draws, downloads and unpacks the tasks of a round. [`sources/`](sources) has the terms of each source and the limits that we keep |
| [`nomon/bundle.py`](nomon/bundle.py) | Builds a codec from a committed checkout and writes its four-file bundle (`manifest.json`, `LICENSE`, `pack.wasm`, `unpack.wasm`) |
| [`kits/`](kits/README.md) | The same small codec in Rust, C and Zig, to start your own from |
| [`deploy/settings.py`](deploy/settings.py) | The settings that only the owner of the subnet can change, compared with the chain. [The values for testnet](deploy/settings/testnet.toml) |
| [`deploy/check.sh`](deploy/check.sh) | Every check in one command: tests, types, lint, secrets, known holes and licences of dependencies. Needs [mise](https://mise.jdx.dev) |

The rules use integers and exact fractions only, so every machine gets the same answer. CI works out all vectors again on x86-64 and arm64 and compares them.

## Three domains

| Domain | Base weight | Updates come from |
|---|---:|---|
| Native software | 35% | Debian, PyPI, GitHub releases |
| Android apps | 40% | F-Droid |
| AI weights | 25% | 8 MiB samples of fine-tuned models and accepted subnet submissions |

In AI weights, every task is an 8 MiB sample of matching tensors (`BF16`, `F16` or `F32`) drawn from the finalized block hash, not a whole model. Often too few models are usable, and then this domain gets [no task in the round](docs/spec/domains/weights.md#many-days-have-too-few-tasks). In native software and Android apps, tasks compare unpacked content trees rather than compressed containers.

Firefox releases and OCI container image layers have tested adapters. Both are planned sources for native software and need a rules update before task selection.

Stakers can steer 30% of the budget between domains, within the limits in `rules.toml`.

Our start line for native software is one fixed program. Its patches are 31.7% smaller than those of the best general tool of each pair (zstd, xdelta3, bsdiff, HDiffPatch), or 27.2% with its unpacker counted. That is a geometric mean over 48 pairs of real versions, all for 64-bit ARM. For the Debian packages among them it is 17.5% and 7.9%. The start line for AI weights makes patches 45.1% smaller on 14 fine-tuned models and 26.1% on 15 training checkpoints. The start line for Android apps makes them 50.4% smaller on 13 pairs of apps, or 50.1% with its unpacker counted. All three programs were improved after we had seen these pairs. On 20 app updates that we had not used before, the one for Android makes patches 54.7% smaller than the best of zstd, bsdiff and HDiffPatch, or 53.4% with its unpacker. xdelta3 has not run on these 20. For the other two, a test on fresh updates is still missing. Miners start from these three programs, unpaid.

We chose the domains by measuring 173 pairs of real versions from 13 kinds of data. There the better of our methods for each pair, picked after the fact, saved 27% to 43% for native software. For Android apps the study had only an estimate, which the start line above replaces. For firmware, source code and JavaScript packages we gained nothing, so they are not in the subnet. The weights are less certain than the choice of domains.

## Short answers

- **Why a subnet and not one prize?** The data change every day. In the [measured example](docs/jury.md), checking a weights patch costs far less than searching both measured codecs. A prize ends with its first winner.
- **What if somebody copies the winner?** A program stays sealed for its first three rounds, and the earlier commitment goes first. In our simulations the seal alone is not enough in every case.
- **What if nobody improves?** Then nobody is paid for it, and we do not get it either: that share is burned. Only the holder of the record keeps a small standing part: 2% of the full level, on top of its credit, and less if the credits fill the domain. In a simulated year with a gain of 10%, nine tenths are burned.

## Try a codec

The [quickstart](docs/quickstart.md) builds the [runner](runner) and the unpaid [weights codec](codecs/start/weights). The start lines for [native software](codecs/start/native) and [Android apps](codecs/start/android) include their own build instructions and library notices. The [sample](codecs/template) shows how to write a codec. Score your bundle on two versions of a file to see its cost, fuel, time and memory.

```sh
uv run nomon score my_bundle tool_1.2_arm64.deb tool_1.3_arm64.deb
```

To compare our start line for the domain, the record holder and public tools (`zstd`, `xdelta3`, `bsdiff`, `hdiffz`) on two versions of your own, run [`nomon bench`](nomon/bench.py). It needs no wallet, and no file leaves your computer. [Three measured release pairs](research/benchmarks/README.md) show what it prints.

```sh
uv run nomon bench tool_1.2.snap tool_1.3.snap
```

The [offline demo](website/README.md) lets you damage a patch and see the hash check fail in your browser.

## Publication scope

The [paper tables](research/paper-tables/OPEN.md) give the measurements and simulations behind the figures above. The remaining experiments, design documents, other codecs, our trials with the models of another subnet, local chain tests and setup of the second validator remain private. Files here name some of them: `nomon/daily.py`, the script `deploy/export.py` that makes this copy, folders under `research/`, `codecs/`, `tests/localnet/` and `deploy/validator2/`, and the pages `docs/engine.md`, `docs/decisions.md` and `docs/launch.md`.

## Earlier work and award

Nomon scores lossless updates. Diffgolf won third prize at the Shenzhen Proof of Intelligence AI Ideathon on 2026-12-13 with fixed demo files. Since 2026-12-23 we measured domains and built new steering, a betting test, decaying rewards, task draws by block hash, test vectors and a testnet reader.

[The prototype](https://github.com/beautifulrem/diffgolf-shenzhen) shows the earlier work. Work on this repository started on 2026-12-23, and the project was renamed Nomon on 2026-12-24. No code was copied from the prototype. We ask to be judged only on what is new.

| Part | In the awarded prototype | New since 2026-12-23 |
|---|---|---|
| Idea: commit code first, test it on later updates, byte-exact, smallest wins | yes | unchanged |
| Stake steering | the formula, the 70/30 split and the limits of 20 and 5 points for a claim | rewritten; support now counts as a share of the subnet's stake, with the half-way point compared with holders on 139 subnets |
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

Nomon's code uses [Apache-2.0](LICENSE). The [recorded packages](tests/recorded/README.md), [font](website/src/OFL.txt) and [dependencies](docs/dependencies.md) keep their own licences.
