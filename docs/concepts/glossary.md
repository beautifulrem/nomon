# Glossary

**Reader:** anyone who meets a word they do not know. **Questions:** what does this word mean here, and which word do we use for a thing? **Owner:** Nomon maintainers. **Source:** `rules.toml`, `docs/formats.md`. **Review:** 2027-01-17.

One thing has one name on this site. The terms are in English in every translation.

## The contest

| Term | Meaning |
|---|---|
| `bundle` | The four files of an entry: `manifest.json`, `LICENSE`, `pack.wasm`, `unpack.wasm` |
| `codec` | A packer and an unpacker that belong together |
| `cost` | Bytes of the patch plus a share of the compressed unpacker. Lower is better |
| `domain` | A kind of data with its own record: native software, Android apps, AI weights |
| `entry` | One bundle of one hotkey, committed before a cutoff |
| `evidence` | How much the tasks so far speak for an entry against the holder |
| `gain` | How much smaller the cost is than that of the holder |
| `holder` | The entry that has the record of a domain |
| `margin` | The gain that an entry has to prove at least |
| `patch` | What the packer writes, and all that the unpacker gets beside the old version |
| `record` | The proven best codec of a domain |
| `start line` | Our own free codec. It earns nothing and is the first to beat |
| `task` | One update: an old and a new version of one project |
| `tree` | The content of a package as one stream of bytes |

## Time

| Term | Meaning |
|---|---|
| `block` | The clock of the chain, about 12 seconds |
| `cutoff` | The first block of a round. What was committed before it belongs to the round |
| `round` | One draw of tasks and its evaluation, one day |
| `season` | A number of rounds. A hotkey enters once in a season, and claims of stakers change once |
| `seal` | Encryption that opens by itself at a set time |
| `term` | How many rounds an entry has to prove its gain |

## Chain and money

| Term | Meaning |
|---|---|
| `alpha` | The token of one subnet |
| `burned` | Paid to nobody. The alpha stays counted as issued |
| `coldkey` | The key that owns money. Keep it off servers |
| `credit` | What a proven gain earns. It fades with every round |
| `emission` | New alpha that the chain gives out |
| `hotkey` | The key that acts: it signs an entry or a vector of weights |
| `mechanism` | One of two parallel parts of the emission, each with a vector of its own |
| `ppm` | One millionth. 10,000 ppm are 1% |
| `preference` | Which domains a staker wants to back |
| `vacant` | A domain without a holder, or the part of a share that no gain has earned |
| `weights` | What a validator tells the chain about who earned what |

## The machine

| Term | Meaning |
|---|---|
| `fuel` | A count of the steps of a program. It is the same on every machine, unlike seconds |
| `jail` | The walls of the operating system around the runner |
| `reason code` | The one word that says why something was refused, such as `X_HASH` ([all of them](../reference/errors.md)) |
| `runner` | Our program that runs the modules of a codec |
| `Wasm` | WebAssembly, the form in which a codec is handed in |

## Words that we do not use

| Not this | But this |
|---|---|
| champion, incumbent, king of the hill | holder |
| leaderboard | records |
| decompressor | unpacker |
