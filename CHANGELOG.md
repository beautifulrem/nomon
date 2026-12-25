# Changelog

What people who mine, validate, stake or check have to know, newest first, in the form of [Keep a Changelog](https://keepachangelog.com/en/2.0.0/). Each version begins with who must act.

## Unreleased

**Who must act:** nobody. There is no release yet, and the README says what the subnet holds on chain.

### Added

- What the chain says about the subnet, in one file that a command reads again: `state.toml` and `deploy/state.py`. The pages take the NetUID, the state and the counts from it.
- Every claim with its proof, or "not yet" and a day: `claims.toml`. From it come the [judging guide](docs/judges.md) and the [list of what is not done or not proven](docs/open.md).
- `deploy/check.sh links` opens every address that the pages name.
- Where the subnet lives, with chain, number, owner and our keys: `networks.toml`.
- The exact bytes of everything that miners, stakers, validators and checkers exchange: [docs/formats.md](docs/formats.md) and `spec/formats.py`.
- How a commitment becomes an entry, and which entry starts: `spec/entries.py`.
- How updates become tasks, drawn by the hash of a block: `spec/tasks.py`.
- How a `.deb`, a tar, a wheel or an app becomes the tree that a task compares: `nomon/tree.py`, with every rule in [docs/formats.md](docs/formats.md), section 4.
- A closed list of reason codes, each with the one who carries it: `spec/codes.py`.
- Miners: a bundle needs a licence from `list.licences` in `rules.toml` and a `LICENSE` file with its text, or it is refused as `B_LICENCE`: `spec/entries.py`.
- How a bundle is fetched from the miner's host, and what makes a host or a file refused: `nomon/fetch.py`.
- What these rules answer to fixed inputs, for a second implementation: `vectors/`.
- Clock, limits and sources in `rules.toml`.
- One command for every check, `deploy/check.sh`. CI runs it for each change.
- `nomon submit <folder> <address> --network testnet --wallet <name>`: checks a bundle as a validator would, seals the claim for it until the tasks of its first rounds are known, and puts it on chain with the hotkey. It ends with 0, with 1 and a reason code when it is refused, or with 2 when it could not start. Until there is a release it runs from a checkout of this repository, as `uv run nomon submit`.
- Stakers: what a preference looks like, how it is signed, when it counts and which stake counts for it: [docs/formats.md](docs/formats.md), section 6, and `nomon/preferences.py`. No round reads preferences yet.
- `nomon prefer <domain>=<ppm> ... --network testnet --wallet <name>`: shows the preference that a staker would sign. With `--out <file>` it signs with the coldkey of that wallet and writes the signed file. It sends nothing, and it ends like `nomon submit`.
- Cutoff 0 on testnet is block 8,734,300: `first_cutoff` in `networks.toml`. Every later cutoff follows 7,200 blocks after the one before.
- The fuel of a job: a packer gets 792 billion and 1.82 billion for each MiB of old plus new tree, an unpacker 19.2 billion and 0.136 billion (`fuel_pack_fixed` and the three rows after it in `rules.toml`). The numbers come from the start line for native software and may rise when the start line for AI weights is measured.

### Changed

- Credit for a gain fades with each round instead of each day. At one round a day this is the same.

### Removed

- The split by largest remainder. What rounding leaves over now belongs to the vacant share.
