# Follow a submission

**Reader:** a miner after the submission. **Questions:** where is my code now, why do I earn nothing, and how do I leave? **Owner:** Nomon maintainers. **Source:** `docs/formats.md`, `spec/records.py`. **Review:** 2027-01-17.

Your entry is a line in `bundles.json` of each [round](../rounds.md). Its `state` is one of these.

## States

| State | Meaning | Next |
|---|---|---|
| `committed` | On chain and sealed | `readable`, or `refused` |
| `readable` | The seal has opened, and the address is known | `fetched`, or `refused` |
| `fetched` | All four files are here with the right hashes | `admitted`, or `refused` |
| `admitted` | Licence and modules pass the checks | `testing`, or `waiting` |
| `waiting` | There is no room yet, or nobody has read the code yet while only code that was read may run | `testing`, or `refused` |
| `testing` | Tasks are being counted | `record`, `expired`, or `refused` |
| `record` | The gain is proven, and you are the holder | ends with a code that begins with `R_` |
| `expired` | The term ended without a proof | enter again next season |
| `refused` | Over, with one reason code | repair, and enter again next season |

## Why do I earn nothing?

| Question | Where to look | If yes |
|---|---|---|
| Is the entry still sealed? | `state` is `committed` | Wait. The time stands in the output of `nomon submit` |
| Was it refused? | `reason` in `bundles.json` | Look up the [code](../reference/errors.md) |
| Is the gain unproven? | `proven_ppm` in `evidence.json` is 0 | Wait until the term ends, or improve the codec |
| Did it fail a task? | a `code` other than `ok` in `results.json` | Repeat that task with `nomon score` |
| Did somebody else take the record? | `records.json` has a later row of the domain | Your entry begins again against the new holder |
| Was the credit paid before? | `credit_ppm` in `records.json` is 0 | Only what goes beyond earlier credit is paid |
| Does the chain show it? | `returned` in `chain.json` | Compare with `planned`, and report a difference |

Read a file of a round with any JSON tool. For the rows of one hotkey:

<!-- not run: there is no published file of a round to read -->
```sh
jq '.[] | select(.entry | startswith("5YourHotkey:"))' results.json
```

## Repeat a failed task

`tasks.json` has the official address and the hash of both files. Download them, compare the hashes, and run `nomon score` with your bundle. The answer has to be the same as in the round. If it is not, [report it](https://github.com/beautifulrem/nomon/issues/new?template=score.yml), or [appeal](rules.md#appeal-proposal-not-in-force).

## Leave

There is nothing to switch off. Credit is paid while the hotkey has its place. If you stop caring for the hotkey, the chain may give its place to somebody else, and the rest of your credit goes with it. The record stays the one to beat until another codec beats it.
