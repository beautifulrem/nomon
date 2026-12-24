# Nomon

**A Bittensor subnet that pays for smaller updates, and only when they are provably exact.**

Most of an update repeats what you already have. Miners submit programs that turn the old version and a small patch into the new version. Validators test them on updates that were published after the program was committed. The result must match byte for byte. The smallest patch wins, and only a proven improvement is paid.

> **Status, 2026-12-24: not live on any network.** This repository holds the rules as tested code. The engine that runs them is being built and will follow here.

## Three domains

| Domain | Base weight | Drawn from |
|---|---:|---|
| Native software | 35% | Debian, PyPI, GitHub releases, container images, browsers |
| Android apps | 40% | F-Droid |
| AI weights | 25% | Fine-tunes and training checkpoints |

Stakers can steer 30% of the budget between domains, within fixed limits.

## Try the rules

With [uv](https://docs.astral.sh/uv/):

```sh
uv run pytest
```

| Path | What it is |
|---|---|
| [`spec/`](spec) | The rules: records, rewards, steering. Integers only |
| [`rules.toml`](rules.toml) | Every constant, with its status and where it comes from |
| [`tests/`](tests) | Tests of the rules |

Notes in `rules.toml` name studies under `research/`. They are not published yet.

## Earlier work and award

This project began as **Diffgolf**. Its prototype won **third prize at the Shenzhen Proof of Intelligence AI Ideathon** on 2026-12-13 ([prototype](https://github.com/beautifulrem/diffgolf-shenzhen)). Work on this repository started on 2026-12-23, and the project was renamed Nomon on 2026-12-24. No code was copied from the prototype. We ask to be judged only on what is new.

| Part | In the awarded prototype | New since 2026-12-23 |
|---|---|---|
| Idea: commit code first, test it on later updates, byte-exact, smallest wins | yes | unchanged |
| Stake steering | the formula, the 70/30 split and the limits of 20 and 5 points | rewritten; support now counts as a share of the subnet's stake, with the half-way point compared with holders on 139 live subnets |
| Domains and base weights | four domains, weights assumed | three domains, derived from 173 measured pairs out of 14 kinds of data |
| Record rule | a fixed threshold in two batches | replaced by a betting test with a bounded rate of false records |
| Rewards | another formula | replaced by a credit that halves every 30 days |
| Chain | 60 transactions on a local chain; the public testnet was only read | nothing on a public network yet |
| Engine for daily rounds | none; an interactive web demo | not built yet |
| Codecs: three delta engines for executables, and ordered differences for AI weights, a published method (ULPack) | yes, older than the prototype or shown in it | not claimed as new; they are the unpaid start line |

## License

[Apache-2.0](LICENSE)
