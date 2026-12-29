# Support and official channels

**Reader:** someone who needs help, or fears a fraud. **Questions:** where do I ask, how do I know that it is really you, and what do I do after a loss? **Owner:** Nomon maintainers. **Source:** `.github/ISSUE_TEMPLATE/`, `networks.toml`. **Review:** 2027-01-17.

## Official places

| Place | For |
|---|---|
| [The repository](https://github.com/beautifulrem/nomon) | code, rules, documentation, releases |
| [Its issues](https://github.com/beautifulrem/nomon/issues/new/choose) | questions, faults, disputed scores, appeals |
| [The private form](../SECURITY.md) | holes, and anything with a secret in it |
| [Networks and addresses](networks.md) | the number of the subnet and our keys |

**There is no other channel.** No chat group, no mail address, no support account. Whoever writes to you first and says they are from Nomon is not.

## What we never ask for

- The secret words of a wallet, a key file or a password.
- A payment, a deposit, or stake with a certain validator.
- A program that you should install to "verify" or "sync" a wallet.
- A private conversation about something that belongs in an issue.

## After a loss

1. Move what is left to a new wallet, made on another machine. Do this before you write to anybody.
2. Swap the hotkeys that belonged to the old wallet.
3. Write down the time, the addresses and the calls.
4. Tell the exchange if the money went there. Nobody, and that includes us, can take back a transfer.
5. Tell us [in private](../SECURITY.md) if our code or our pages had a part in it.

## Leave my project out

If you maintain a project and do not want its releases to become tasks, open an issue or use the private form. Name the project and show that it is yours, for example with a commit. You can ask us to take it off the list of sources. No time is promised yet. [The terms](terms.md#3-content-removal-and-takedown-policy) speak about copies of ours.

## How fast

One person answers. A report of a hole gets a first answer within 48 hours. For everything else there is no promise. For appeals there is [a proposal](mine/rules.md#appeal-proposal-not-in-force).

## A rehearsed appeal

On 2026-12-27 we played two appeals on a computer of ours. Nobody from outside took part, no real entry was concerned, and no issue was posted. It shows that the way works, not that anybody has used it.

| Step | A result of ours that was wrong | A result that was right |
|---|---|---|
| Published, for the rehearsal | the sample codec failed `librust-atty-dev` with `X_HASH` | a bundle was refused with `F_HASH` |
| Proof in the form | own run: 873 bytes, new tree `1be5530e…` | "my file is fine" |
| What the maintainer ran | `nomon score` with the bundle of the entry and the two recorded packages, 04:54:09 UTC | the same command, 04:54:10 UTC |
| What came out | exit code 0, cost 873, tree `1be5530e42f42477396458ebc3add6412b49a1358fe5ed66f193911242e143b3` | exit code 1, `F_HASH`: one byte of `unpack.wasm` is not the one that the manifest names |
| Decision | upheld: the round would get a correction as a new folder; the command for it, `nomon correct`, came later | not upheld: the refusal stays |
| Public answer | the two rows above, with the commit | the row above, and how to repair it: build the bundle again and enter next season |

The command of the first case is step 3 of the [quickstart](quickstart.md), so you can repeat it.
