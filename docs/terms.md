# Terms of Use, Privacy Notice, Content Removal, and Risks

> **Not yet reviewed by a lawyer.** This page is a draft published so participants can read our rules, privacy practices, content-removal process, and risk disclosures before mainnet launch. It has not received formal legal review (patents, trademarks, and liability wording await a dated opinion from qualified counsel).

**Version:** 1.

**Applies to:** the Nomon repositories, static website, documentation, public round records, and hosted mirrors published at `https://github.com/beautifulrem/nomon`.

**Maintainer contact:** open an issue at `https://github.com/beautifulrem/nomon/issues`, or send a private report through GitHub Security Advisories as described in [`SECURITY.md`](../SECURITY.md).

## 1. Terms of use

1. **No warranty.** The software, documentation, and published data are provided "as is", without warranty of any kind, express or implied, as stated in the [Apache-2.0 licence](../LICENSE).
2. **Code and data licences.** Repository code is licensed under Apache-2.0 unless a file specifies another licence. A submitted codec bundle must carry a `LICENSE` file from the allowed list in `rules.toml`. Upstream task files retain their own open licences; receipts publish hashes and official upstream links rather than redistributing unlicensed copies.
3. **Closed refusal list.** Submissions that violate the format, sandbox, licence, hash, or deadline rules are refused with a code from the closed list in [`formats.md`](formats.md). Refusing or scoring a submission grants no right to compensation.
4. **No promises of earnings or uptime.** Documentation and examples describe past measurements or protocol rules. Nothing published by Nomon promises token price, emission, payouts, continuous availability, or future governance decisions.
5. **Acceptable use.** You must not exploit vulnerabilities outside private reporting, attempt to escape the sandbox, attack infrastructure belonging to Nomon or upstream sources, impersonate maintainers, or submit unlawful, malicious, or unlicensed material.
6. **Changes to these terms.** Every change gets a new version number. The manifest of a bundle names the version that its miner accepts. That version binds for the entry until it ends, and the receipts of the entry name it. Earlier versions stay beside this page as `terms-<number>.md`.

## 2. Privacy notice

1. **Static website.** The Nomon static site sets no cookies, runs no analytics or advertising scripts, and makes no third-party network requests from the visitor's browser.
2. **Public blockchain data.** Interactions with Bittensor (hotkeys, coldkeys, commitments, stake preferences, weights, and transfers) are written to a public ledger that Nomon does not control and cannot edit or delete. Treat every key address and every public commitment as permanent.
3. **GitHub and hosting logs.** When you open an issue, pull request, or private security advisory on GitHub, GitHub processes your account data under its own privacy terms. Static file hosts and RPC endpoints may keep standard server access logs (such as IP address, time, and requested path) for abuse prevention and operations.
4. **Minimal collection.** Nomon does not ask visitors for names, postal addresses, identity documents, seed phrases, or private keys. Anyone claiming to represent Nomon who asks for a seed phrase or private key is an impostor.
5. **Data requests.** For questions about data stored in Nomon-controlled repositories or mirrors (excluding public blockchain records), open an issue or submit a private security advisory through [`SECURITY.md`](../SECURITY.md).

## 3. Content removal and takedown policy

You may request removal of material stored in a Nomon-controlled repository, website page, or hosted mirror if you believe it:

- infringes copyright, trademark, or another legal right,
- violates a software or data licence,
- exposes a secret, private key, or personal data, or
- comes from an upstream project asking not to be sampled as a task source.

### What to send

Send your request through the private advisory channel in [`SECURITY.md`](../SECURITY.md) (required if the report contains secrets, personal data, or non-public evidence), or through a GitHub issue for public licence or upstream opt-out requests. Include:

1. The exact repository, page URL, commit hash, or mirror path.
2. The reason removal is requested (for example, rights basis, licence conflict, secret exposure, or upstream opt-out).
3. Enough detail for a maintainer to verify the claim.
4. A contact channel for follow-up.

### Response times

| Step | Target window |
|---|---|
| First reply confirming receipt | Within **48 hours** |
| Assessment and written decision | Within **7 days** |
| Removal of confirmed exposed secrets or keys from hosted surfaces | Within **24 hours** of confirmation |
| Removal of other confirmed material from `main`, the site, and hosted mirrors | Within **72 hours** of confirmation |
| Short public notice (without repeating removed material or personal data) | Within **7 days** of removal |

If a target window cannot be met, the maintainer explains why in the thread. If a request is rejected, the maintainer states the reason in writing.

### Limits of removal

- **Blockchain records.** Nomon cannot erase or alter finalized Bittensor chain records, commitments, or transactions.
- **Third-party copies.** Removal covers repositories, websites, and mirrors controlled by Nomon; independent validators, mirrors, and Git forks outside our control are responsible for their own copies.

## 4. Risks for stakers, miners, and validators

Participating in a Bittensor subnet carries substantial financial and technical risk. You can lose everything you commit.

### Risks for stakers

- **Loss of value.** Alpha tokens are volatile and can lose all value. Buying or selling may incur slippage and fees.
- **Emission and dilution.** New subnets can receive low or zero TAO inflow for weeks, and stake is diluted by new emission and other participants.
- **Root-stake dominance.** At subnet launch, root validators attach automatically to the owner hotkey, so early consensus is concentrated until independent stake arrives.
- **Protocol and runtime risk.** Upstream chain upgrades, parameter changes, or bugs in Bittensor or Nomon software can alter rewards or halt operation.
- **Key loss.** A lost or stolen coldkey cannot be recovered.

### Risks for miners

- **Non-refundable costs.** Registration burns are never refunded. Compute, bandwidth, and hosting expenses are borne by the miner regardless of outcome.
- **Zero reward.** Only a gain that passes the statistical record test earns credit. Ties, marginal gains, or failed tasks earn zero.
- **Immunity and turnover.** A newcomer may be deregistered once its immunity period expires, even before a very small gain finishes testing.
- **Copying and timing.** Publicly revealed or poorly timed submissions risk losing priority to an earlier valid entry.
- **Third-party claims.** Miners are responsible for ensuring their submitted code respects applicable licences, patents, and laws.

### Risks for validators

- **Operating costs and stake.** Validators carry hardware, network, and storage costs plus any stake needed for a validator permit.
- **Downtime and disagreement.** Missed tempos or software version mismatches can reduce or erase validator rewards.
- **Key exposure.** Compromised hotkeys can send unwanted weights or transactions until rotated.

## 5. No professional advice

Nothing in this document is legal, financial, tax, or investment advice. Consult independent qualified advisers before staking tokens, registering keys, or publishing code.
