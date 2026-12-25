# Changelog

What people who mine, validate, stake or check have to know, newest first, in the form of [Keep a Changelog](https://keepachangelog.com/en/2.0.0/). Each version begins with who must act.

## Unreleased

**Who must act:** nobody. No round has run on a public network yet, and there is no release.

### Added

- Subnet 772 on testnet: `networks.toml`.
- The exact bytes of everything that miners, stakers, validators and checkers exchange: [docs/formats.md](docs/formats.md) and `spec/formats.py`.
- How a commitment becomes an entry, and which entry starts: `spec/entries.py`.
- How updates become tasks, drawn by the hash of a block: `spec/tasks.py`.
- A closed list of reason codes, each with the one who carries it: `spec/codes.py`.
- Miners: a bundle needs a licence from `list.licences` in `rules.toml` and a `LICENSE` file with its text, or it is refused as `B_LICENCE`: `spec/entries.py`.
- How a bundle is fetched from the miner's host, and what makes a host or a file refused: `nomon/fetch.py`.
- What these rules answer to fixed inputs, for a second implementation: `vectors/`.
- Clock, limits and sources in `rules.toml`.
- One command for every check, `deploy/check.sh`. CI runs it for each change.
- `nomon submit <folder> <address> --network testnet --wallet <name>`: checks a bundle as a validator would, seals the claim for it until the tasks of its first rounds are known, and puts it on chain with the hotkey. It ends with 0, with 1 and a reason code when it is refused, or with 2 when it could not start. Until there is a release it runs from a checkout of this repository, as `uv run nomon submit`.
- Cutoff 0 on testnet is block 8,734,300: `first_cutoff` in `networks.toml`. Every later cutoff follows 7,200 blocks after the one before.

### Changed

- Credit for a gain fades with each round instead of each day. At one round a day this is the same.

### Removed

- The split by largest remainder. What rounding leaves over now belongs to the vacant share.
