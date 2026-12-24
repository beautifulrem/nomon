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

## Earlier work

This work was started on 2026-12-23 for the 2026 Bittensor Global Hackathon. The project was called Diffgolf until 2026-12-24. It builds on things made before it, and they are not claimed as new:

- Three delta engines for executables and studies on Firefox, Debian and Python wheels, made before 2026-12-13. They will serve as the unpaid start line.
- A [prototype](https://github.com/beautifulrem/diffgolf-shenzhen) shown at the Shenzhen ideathon in December 2026: a local demonstration without a chain connection.

## License

[Apache-2.0](LICENSE)
