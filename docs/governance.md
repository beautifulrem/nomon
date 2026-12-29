# How rules change

**Reader:** a miner who fears a changed rule. **Questions:** who decides, how much warning do I get, and which special rights exist? **Owner:** Nomon maintainers. **Source:** `networks.toml`, `SECURITY.md`. **Review:** 2027-01-17.

During the public trial phase, the maintainers decide rule changes, and every change is published in this repository. Stake steers the task mix between domains and never decides a rule.

## Current key holders

Generated from [`networks.toml`](../networks.toml) by `deploy/pages.py`:

<!-- begin special-rights-holders -->
| Network | Chain owner coldkey | Listed validator hotkeys | Listed miner hotkeys | Configured proxies |
|---|---|---|---|---|
| Testnet | `5DFwbqZ2Z8dXSCHVDdXoAF5z3WV52khR4KBqPGfzcLSVxpN9` | 1 (`5GpkdRLsRv1EB9MsfJGaRaDDFyHypC3YUNjtmBW7fZsNaAAS`) | 11 | 0 (none configured) |
<!-- end special-rights-holders -->

## Special rights

Every privileged right is listed below with its holder count, end condition, and how any use becomes visible. There is no right to change a score, a finished round, or someone's earned share.

The maintainer chose the [model excerpt for the browser demo](../website/README.md#reproduce-the-offline-example). That example carries no credit. The task draw and reward rules apply independently of the demo.

| Right | Holder | Holders | Scope and limit | When it ends | How its use becomes visible |
|---|---|---:|---|---|---|
| Chain owner key | Owner coldkey in `networks.toml` | 1 | Hyperparameters, mechanism count and split, and on-chain subnet identity. Protected by hardware/key controls; cannot alter scores, finished rounds, or earned shares. | Lasts as long as the chain gives owner rights (subtensor has no on-chain timelock). Mainnet handoff is open research. | On-chain extrinsic at the execution block; `deploy/settings.py <network>` diffs chain values against versioned TOML files. |
| Proxy | None configured | 0 | No proxy key is delegated. If a proxy is ever added, it must be named in `networks.toml` and here before use. | Revocable on chain by the owner coldkey at any time. | On-chain `Proxy.Proxies` storage and proxy extrinsic events. |
| Merge | Repository maintainer | 1 | Merges commits to `main` and publishes the public repository export. Cannot rewrite finished round hashes or chain state. | Ends when second-human review ([`CODEOWNERS`](../.github/CODEOWNERS) names who has to read a change; nothing enforces it yet) and multi-party governance replace single-maintainer merges. | Public git commit history, pull requests, and CI workflow logs. |
| Release | Repository maintainer | 1 | Signs and publishes software releases and `rules.toml` versions. Validators choose when to upgrade. | Remains while releases ship; multi-maintainer release signing requires an NMIP. | Release tags, `CHANGELOG.md`, `rules/frozen.json`, and on-chain `weights_version`. |
| Domain | Repository maintainer | 1 | Controls DNS records for the public site and HTTPS hosts. Cannot forge chain commitments or alter offline round verification. | Ends when DNS moves to a multi-party or community-controlled registrar (planned). | Certificate Transparency logs, public DNS records, and outside status monitoring (`P6`). |
| Data host | Archive and mirror operator (planned) | 1 | Serves historical round files, source snapshots, and mirror bundles. Cannot alter committed hashes or hide an entry already on chain. | Ends as independent validators and outside mirrors replicate archives. | SHA-256 verification against on-chain commitments and [independent recomputation](validate/recompute.md). |
| Making the daily list of candidates and bundles | First validator hotkey in `networks.toml` | 1 | Publishes `candidates.json` and `bundles.json` before the draw block hash is known. Cannot swap selected items after the draw; a candidate omitted before the list block cannot be seen from the list alone. | Ends when multi-validator list agreement replaces single-list publication (open research). | List hashes committed on chain before the draw block and cross-checked against upstream sources. |
| Pause of new miner code | Repository maintainer | 1 | Stops admitting new miner bundles and drawing tasks, in one domain or in all, with a row in [`pauses.toml`](../pauses.toml) and without a key. Records and evidence stay as they are, but the paused rounds count towards the 60 after which a domain without a new record is paid half. An entry that opens meanwhile keeps its place and waits. | Ends automatically after 72 hours; another pause requires a public incident entry. | [`pauses.toml`](../pauses.toml), which keeps every pause, and the public incident log (`O2`). |
| Refusal of a bundle | Repository maintainer | 1 | Only for a reason on the closed list in [formats](formats.md) section 11 (and future rules page `M6`). | Ends when the stage 1 reviewed-code restriction lifts (`docs/launch.md`). | `bundles.json` entry with its reason code and public round record. |

## Proposal states (NMIP)

Any change to `spec/`, `rules.toml`, a domain, or the bundle format requires a Nomon Improvement Proposal (NMIP). [How to write one](../nmip/README.md) lists the steps and the checks. Text and tooling fixes need none.

| State | Leaves this state when |
|---|---|
| Draft | Motivation, exact change, replay on stored rounds, security notes, reference code, and the author's mining, validating, and staking interests are present. |
| Review | 7 days of public comment, with every objection answered. |
| Accepted | Activation block is set at least 7 days ahead. |
| Active | The activation block has passed. |
| Rejected or withdrawn | The reason is written in the proposal file. |

A proposal idle for 90 days closes after a warning.

## Emergency limits

An emergency change may skip the waiting period only to protect funds or stop a sandbox escape. It may pause new code, block a broken bundle, or restore the last good vector. It may **not** raise anyone's share or change a finished round, and it expires automatically unless a normal NMIP confirms it within 14 days. A public incident notice follows within 60 minutes.

## How to object

Open a repository issue citing the proposal, commit, or extrinsic hash, or report a security issue privately via [`SECURITY.md`](../SECURITY.md). Every objection in the 7-day review window receives a written answer before activation.
