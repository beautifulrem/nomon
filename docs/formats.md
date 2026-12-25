# Formats

The exact bytes that miners, stakers, validators and outside checkers exchange. **Version 1**, implemented by `spec/formats.py`, whose tables hold every key and type as data; `vectors/` has examples. Nothing on a public network uses them yet. The pages N2, N3, N8, N9 and N10 are generated from there.

## 1. Rules for every format

- JSON in UTF-8, keys in ASCII, sorted by key, no spaces, no line break at the end. Integers only: a floating-point number is an error. An integer that can exceed 2^53, by its field and not by its value, is always written as a decimal string, because browsers would round it: wealth, stake and fuel. There is no `true` or `false`: yes is 1 and no is 0.
- Strings are printable ASCII, 1 to 1,000 characters; other characters in an address are percent-encoded. Only the signed text of a preference may also hold line breaks. For such values this form is the same as RFC 8785, so any library for that standard writes it. A reader checks it by writing the value again and comparing the bytes.
- An unknown key, a missing key or a duplicate key is an error. A value that does not exist is `null`, its key stays. Every file that is one object, and every object in a file that is a list, has the key `v`, now 1; because keys are sorted it is not the first one. Objects inside them have none.
- Hashes are SHA-256, written as 64 lower-case hex digits. The hash of an object is `sha256("nomon:<type>:1\n" + bytes)`. `<type>` is the file name without its extension: `manifest`, `tasks`, `results`, `round`, `rules`, `fuel`. The prefix prevents that one kind of object is accepted as another. Files of other people, modules, trees and the text of a claim are hashed plainly, without prefix. Where several texts go into one hash, they are joined as shown, in UTF-8, with hashes in hex.
- Times are Unix seconds in UTC. Blocks are numbers together with the block hash. Accounts are SS58 addresses with prefix 42.
- Ratios are in ppm, as in `rules.toml`.
- Limits are checked before parsing: `max_manifest_bytes`, `max_preference_bytes` and `max_round_file_bytes` in `rules.toml`.

## 2. Submission on chain

What has to be hidden: the location, until the entry opens, three rounds after its cutoff (`engine.md`, section 5). What has to be fixed: everything. Two ways exist; X12 decides between them on testnet.

The **claim** is the same text in both cases:

```text
n1r|<domains>|<manifest hash>|<hotkey>|<base address>
```

- `domains`: letters in alphabetical order, `a` Android, `n` native, `w` weights. One entry covers all of them with one bundle.
- `base address`: starts with `https://`, at most 300 bytes, no user name, no query, no fragment, no `/` at the end; lower-case host name, no empty part and no `.` or `..` in the path. A file is at base address, `/`, name. A Hugging Face or GitHub address must name a commit, not a branch: one part of its path is 40 hex digits.
- The hotkey is inside so that nobody can copy a commitment they cannot read yet and claim the content later.

| | A. Time lock | B. Hash first |
|---|---|---|
| On chain | one `TimelockEncrypted` field with the claim, readable from a drand round `sealed_rounds` rounds and `reveal_reserve_blocks` after the expected time of its cutoff: 3 days and 2 hours | first `n1c\|<sha256 of the claim>` (68 bytes, field `Raw68`), then the claim itself (`BigRaw`) three rounds after the cutoff |
| Miner has to come back | no | yes, within 1,800 blocks after the opening |
| Known to work | the field exists in the chain source; we have not tried it | the same pattern was used by subnet 117 |
| Fails if | the miner's tool guesses the time of the cutoff wrong by more than the reserve | the miner forgets, or is offline |

The claim must not become readable much before the cutoff of its opening round: otherwise a reader could copy the bundle and commit a round earlier than the seal allows. A drand round is a moment in time, the cutoff is a block, and blocks can be late. The rule therefore looks only at what the miner controls: the opening time must lie at least 3 days (`sealed_rounds` times `round_blocks` times the block time in `networks.toml`) after the time of the block of its own cutoff. Earlier than that is `C_EARLY`; the 2 hours are the reserve for guessing that time up to a day ahead. If the chain slows down during the seal, the claim opens a little early and nobody is charged; the round shows by how much. Under B, a miner who does not like the first tasks can stay silent. Such an entry is over and still uses up its test.

One hotkey has one entry per season. A commitment made after a cutoff simply belongs to the next one. The chain keeps only the latest commitment, so our reader stores each one it sees, with block and hash. The commitment that stands at the end of the block before the cutoff block counts.

**What is checked, in this order.** At the cutoff: `C_UNREGISTERED`; `C_SECOND`; `C_FORMAT` for anything but one time-locked field; `C_EARLY`. At the opening: `C_LATE` if the moment of the seal lies after the block `open_blocks` of the opening round, whatever the seal holds; `C_FORMAT` if it does not open with the signature of its drand round, or holds no text of ours; `C_VERSION` for a text of another version, whatever its letter; `C_FORMAT` for a text that is no claim; `C_MISMATCH`. Every commitment that stands at the cutoff is an entry and uses the hotkey's place in the season, also a refused one. The only exception is a commitment that holds nothing but the texts of a validator, below. Round *r* of the drand network quicknet is published at second 1,692,803,367 + 3 (*r* - 1). If that network itself stops, nobody is late: the seals stay shut, and their opening round is the first one whose block `open_blocks` comes after the signature.

**Lists.** By `list_deadline_block`, the party that makes the lists commits `n1l|<round>|<hash of candidates.json>|<hash of bundles.json>` with its validator hotkey, and after the draw `n1t|<round>|<hash of tasks.json>` (`engine.md`, section 5). Every validator commits `n1s|<round>|<hash>` with hash = `sha256("nomon:seen:1\n" + hotkey + "\n" + result hash)` before it exchanges results (WGT-11). The first is longer than 128 bytes and needs `BigRaw`. The three texts are the three fields of one commitment and are always written together (`engine.md`, section 7).

## 3. Bundle

**No archive.** A bundle is four files with fixed names under the base address. An archive parser is a favourite target, and without one there are no path tricks, no links and no compression bombs.

| File | Content |
|---|---|
| `manifest.json` | below; its hash is on chain |
| `pack.wasm`, `unpack.wasm` | the two modules |
| `LICENSE` | full text of the licence |

```json
{"build":{"command":"make","image":"docker.io/library/rust@sha256:…"},"domains":"nw","files":{"LICENSE":{"sha256":"…","size":11357},"pack.wasm":{"sha256":"…","size":812345},"unpack.wasm":{"sha256":"…","size":201345}},"hotkey":"5…","licence":"Apache-2.0","name":"example codec","source":{"commit":"…","url":"https://…"},"terms":1,"v":1}
```

(In a real manifest, `…` is a full value.) `licence` is an SPDX name from `list.licences` in `rules.toml`, shown on page M6. `terms` is the version of the submission terms that the miner accepts (LAW-03). `source` and `build` are what FET-06 needs to rebuild the modules. Files are fetched in this order, each with its stated size as the limit and without content encoding.

| What the host does | Result |
|---|---|
| name not found, TLS error, any status but 200, body shorter than stated, no reply within `max_first_byte_seconds`, longer than `max_bundle_seconds` for all four files together | `F_UNREACHABLE` |
| private address, more than `max_redirects` redirects, not HTTPS, a `Content-Encoding` header | `F_ADDRESS` |
| more bytes than stated; more than `max_manifest_bytes` for the manifest, whose size is stated nowhere | `F_SIZE` |
| the stated number of bytes with another hash; a manifest with another hash than the one in the claim | `F_HASH` |

Only `F_UNREACHABLE` is tried again. Every other code ends the entry (FET-05). An address is private unless it belongs to the public internet: loopback, link-local, private, shared, multicast and reserved ranges are refused, also when an IPv6 address contains them. If a name leads to several addresses, one private one is enough. Each redirect is checked like the first address.

The manifest is checked in this order, before another file is fetched:

| What the manifest says | Result |
|---|---|
| wrong key, type or value, also a key in `files` other than the three above or a missing one; `domains` or `hotkey` differ from the claim | `B_MANIFEST` |
| a `licence` that is not on the list, or a `LICENSE` of 0 bytes | `B_LICENCE` |
| a `LICENSE` larger than `max_manifest_bytes` | `F_SIZE` |
| a `pack.wasm` larger than `max_packer_bytes`, an `unpack.wasm` larger than `max_unpacker_bytes` | `B_SIZE` |

`C_MISMATCH` never comes from here: it is for a claim that contradicts its own commitment. A folder on a disk is judged in the same way before it is uploaded; there, a `LICENSE` that is missing or empty is `B_LICENCE` as well.

The mirror keeps them as `bundles/<manifest hash>/<name>`. `mirror` in `bundles.json` is the address of that folder, without a `/` at the end. It takes the place of the base address, and everything is checked as if it came from the miner. So a mirror can withhold a bundle, but not change it.

## 4. Tree stream

A folder of files as one sequence of bytes, so that a codec needs no file system:

```text
for each regular file, ordered by the bytes of its path:
    path, one zero byte, size as decimal digits, one line break, content
```

- Paths are relative, separated by `/`, without `.` or `..`, valid UTF-8, at most 1,024 bytes.
- **What is unpacked:** of a `.deb` the member `data.tar.*`; of a wheel or an app the entries of the ZIP directory, without folders (an app's signing block is outside them and is not content); of a `tar` its regular files. Archives inside, `.gz` files among them, stay closed. One leading `./` is removed and nothing else is changed: no version number in a path is replaced. A path that breaks these rules or appears twice makes the task `T_FORMAT`.
- Links, hard links included, permissions, owners and times are not part of the task. The task record lists how many were left out.
- A single file, such as a tensor file, is a tree with one entry.
- The result is right only if the SHA-256 of the whole stream is right.

The domain study measured nearly this form; it also replaced version numbers in paths, so sizes can differ slightly. A task in AI weights is a tree with one entry, the piece of `engine.md`, section 6. Old and new tree of one task are made by the same version of `tree.py`, whose hash is in the task record.

## 5. Round files

Every round is a folder of static files. It never changes after it is published, except that `chain.json` is added when the weights have been read back; the next round's file fixes its hash. A correction is a new folder with `corrects` set, and both stay.

```text
rounds/<network>/<round>/
  round.json          the summary; its hash is signed
  tasks.json          the selected tasks, in order, and those passed over with their code
  results.json        one line per entry and task, also for tasks of earlier rounds
  measured.json       memory and time on this validator's machine; differs between validators
  evidence.json       wealth values after this round; the ones before are in the previous folder
  records.json        new entries of the record book
  preferences.json    new entries of the preference log
  weights.json        the two plans of section 7
  stakes.json         first round of a season only: the stake snapshot and the new claims
  candidates.json     all candidates, fixed before the selection block
  bundles.json        all commitments with their state, and the mirror of admitted ones
  round.sig           signature
  chain.json          what the chain returned; added later, not signed here
```

**Exact keys.** "List" means a JSON list of objects with these keys. `spec/formats.py` holds the same table as data, and page R1 prints it.

| File | Form | Keys |
|---|---|---|
| `round.json` | object | `corrects`, `cutoff_block`, `cutoff_hash`, `files` (name to hash, all signed files but `measured.json`), `netuid`, `network`, `own` (hash of `measured.json`), `plan_block`, `previous` (hash of the last `round.json`), `previous_chain` (of its `chain.json`), `reason`, `round`, `rules`, `runner`, `selection_block`, `selection_hash`, `spec`, `state`, `wasmtime` |
| `tasks.json` | object with two lists | `tasks`: `domain`, `first_seen`, `index`, `licence`, `links_left_out`, `new_files`, `new_tree_bytes`, `new_tree_sha256`, `old_files`, `old_tree_bytes`, `old_tree_sha256`, `platform`, `position` (place in the drawn order), `project`, `published`, `published_from`, `sample_offset`, `source`, `tree_tool` (hash of `tree.py`), `version_new`, `version_old`. `passed`: `code`, `domain`, `found_sha256`, `new_files`, `old_files`, `position`, `project`, `source`, `version_new`, `version_old` |
| `results.json` | list | `code`, `cost`, `domain`, `entry`, `fuel_pack`, `fuel_unpack`, `index`, `output_sha256`, `patch_bytes`, `patch_sha256`, `role`, `round`, `saving_ppm` |
| `measured.json` | list | `domain`, `entry`, `fuel_pack`, `fuel_unpack`, `index`, `machine`, `pack_ms`, `pack_peak_bytes`, `round`, `unpack_ms`, `unpack_peak_bytes` |
| `evidence.json` | list | `domain`, `entry`, `proven_ppm`, `rival`, `rounds`, `state`, `tasks`, `test` (which of the season's tests), `wealth` (margin to bet to value), `wealth_peak` (margin to value) |
| `records.json` | list | `bundle`, `credit_ppm`, `decay_ppb`, `domain`, `entry`, `gain_ppm`, `hotkey`, `kind` (`start`, `record`, `gain`, `end`), `previous`, `reason`, `round`, `sequence` |
| `candidates.json` | list | `domain`, `first_seen`, `licence`, `new_files`, `old_files`, `platform`, `project`, `project_since`, `published`, `published_from`, `source`, `version_new`, `version_old` |
| `bundles.json` | list | `block`, `block_hash`, `charged_bytes` (share of the unpacker per task), `cutoff_round`, `domains`, `entry`, `hotkey`, `manifest`, `mirror`, `reason`, `rules` (hash of the `rules.toml` that judges it, GOV-05), `state`, `team` |
| `preferences.json` | list | `block`, `coldkey`, `origin` (`log` or `remark`), `previous`, `sequence`, `signature`, `text` |
| `stakes.json` | object | `blocks` (the three snapshots, number and hash), `claims` (domain to ppm), `excluded` (coldkeys), `rows` (list of `alpha`, `coldkey`, `mines` (domains), `sequence` of the preference), `season`, `support` (domain to alpha), `total` |
| `weights.json` | list of two | `block`, `mechanism`, `round`, `rows` (`[hotkey, ppm, kind]`, kind `outside`, `team` or `burned`), `version_key` |
| `chain.json` | list | `block`, `hotkey`, `mechanism`, `planned`, `returned`, `uid` |

- `old_files`, `new_files`: list of `[address, bytes, sha256, "computed" or "stated"]`, because a model can have many files. A size or hash that the source does not state is `null` in `candidates.json` and never in `tasks.json`.
- `published_from` names the field or header that the time came from. `sample_offset` is `null` except for AI weights.
- **Names and order.** An entry is called `<hotkey>:<block of its commitment>`; the start line is `start:<domain>`. `results.json` and `measured.json` are sorted by round of the task, domain (`android`, `native`, `weights`), index, entry; `tasks` by domain and index, `passed` by domain and position; `evidence.json` by domain, entry and rival; `candidates.json` by domain, source, project and new version; `bundles.json` by block and hotkey; `chain.json` by mechanism and UID; rows of stakes and weights by their account; the two logs by sequence. All strings in byte order.
- `role` is `challenger`, `holder` or `start`; as long as the start line is the holder it has one row, `start`. `saving_ppm` is the capped saving against the holder, and `null` for holder and start line.
- **A failed job:** `cost`, sizes, hashes and fuel are `null`, and `saving_ppm` of a challenger is minus `cap_ppm`. What a failure costs a holder is decided by X3.
- Tasks that screening skipped have no line; `tasks` in `evidence.json` shows how many counted.

One line of each main file, with `…` for a full value:

```json
{"code":"ok","cost":104857,"domain":"native","entry":"5F…:8730011","fuel_pack":"91827364554","fuel_unpack":"1827364","index":0,"output_sha256":"…","patch_bytes":100000,"patch_sha256":"…","role":"challenger","round":17,"saving_ppm":41200,"v":1}
{"domain":"native","first_seen":1798300000,"index":0,"licence":"MIT","links_left_out":2,"new_files":[["https://…",5242880,"…","computed"]],"new_tree_bytes":7340032,"new_tree_sha256":"…","old_files":[["https://…",5240000,"…","computed"]],"old_tree_bytes":7330000,"old_tree_sha256":"…","platform":"linux-arm64","position":3,"project":"github.com/example/tool","published":1798290000,"published_from":"snapshot:first_seen","sample_offset":null,"source":"debian","tree_tool":"…","version_new":"1.3-1","version_old":"1.2-4"}
{"domain":"native","entry":"5F…:8730011","proven_ppm":30000,"rival":"start:native","rounds":7,"state":"testing","tasks":168,"test":1,"v":1,"wealth":{"10000":{"1":"18446744073709551616","2":"…"}},"wealth_peak":{"10000":"…"}}
```

**Results of a sealed entry** stand in the folder of the run that produced them, not in the folder of the round that drew the tasks, because that one is closed. Each line names the round of its task.

**What validators compare.** The result hash is the hash of `results.json` as section 1 defines it. `evidence.json`, `records.json` and `weights.json` follow from it and are identical too. `measured.json` is never compared; `round.json` lists its hash apart, under `own`.

A receipt (SCO-06) is one line of `results.json` together with the task and the round it names. `nomon verify` needs these files, the bundles and the original files, and nothing from our servers. Files of other people are not in the folder (`decisions.md`, D12).

**Signature.** The publisher signs only the 32 bytes of the hash of `round.json`, with the validator's hotkey. It makes this hash itself from the file and never signs 32 bytes that another program hands to it, because the chain accepts such a signature under any long call of the hotkey. The signature shows who published, not that the content is right. For that, recompute.

## 6. Preference of a staker

The staker signs this text with the coldkey that holds the stake:

```text
nomon preference 1
network <genesis hash>
netuid <n>
nonce <number, larger than the last one used>
until <last block at which this may be accepted>
native <ppm>
android <ppm>
weights <ppm>
```

- The sum is at most 1,000,000. What is left follows the base weights. All zeros withdraws a preference.
- sr25519. Browser wallets wrap a message in `<Bytes>…</Bytes>` before signing, so both forms are accepted.
- Genesis hash, netuid, nonce and `until` prevent that an old or foreign message is used again.
- It counts from the first season whose snapshot block comes after its entry in the log.
- **Snapshot.** Stake is read at three finalized blocks: the last one before the first cutoff of the season, and the ones `season_rounds // 3` and twice as many rounds earlier, so 10 and 20 days on mainnet, 1 and 2 on testnet. Each is read and stored when its block is final. For each coldkey the smallest of the three amounts of this subnet's alpha counts, over all hotkeys. The total is the sum of these smallest amounts, without the coldkeys that `networks.toml` marks as `owner`: the owner's own and those of validators that the owner runs (`decisions.md`, D6). Labelled test stakers count and are shown as ours.
- If the log and a remark on chain disagree, the valid message with the highest nonce wins, whatever its origin.
- The log is append-only and each entry holds the hash of the one before. If our server refuses or loses a message, `System.remark_with_event` with the same text is the way around us; the reader accepts both.

## 7. Weights

From record book to chain, integers only:

1. For each domain, `shares()` gives the share of each hotkey and the vacant rest in ppm.
2. For each mechanism, multiply with the domain shares of that mechanism and sum per hotkey.
3. The registered hotkeys are read once per round, at the finalized block `plan_block` after the cutoff, so that every validator plans the same. In each mechanism a hotkey gets `floor(sum over domains(share * domain share) / 1,000,000)`, rounded once and not per domain. A hotkey that is not registered gets nothing.
4. The owner's UID gets 1,000,000 minus the sum of all others: the vacant part and what rounding leaves.
5. The plan is one element of `weights.json`, section 5.
6. Before each send, step 3 is repeated with the UIDs of that moment, and values are scaled so that the largest is 65,535, as the chain expects: `u16 = (2 * ppm * 65,535 + max) // (2 * max)`.

**Which gains count.** `shares()` gets every proven gain whose holder is still in place or was beaten (`R_BEATEN`). Any other reason for the end of a record stops its credit for good. A hotkey that only lost its registration is `R_LEFT` from that round on; registering again does not bring the credit back. The age of a gain is the round of the plan minus the round in which it was proven, void rounds included.

## 8. Job and result

The only words between orchestrator and runner. Sizes in bytes.

| `job.json` | `result.json` |
|---|---|
| `kind`: `pack`, `unpack` or `check` | `code`: `ok` or one `X_`, `B_` or `I_` code; `B_` only from `check` |
| `module`, `inputs`: file names inside the job directory, each with SHA-256 | `output`: size and SHA-256 |
| `limits`: `compile_ms`, `fuel`, `memory`, `output`, `wall_ms` | `fuel`: used, exact |
| `expect`: SHA-256 of the right output, `null` unless `kind` is `unpack`; the module cannot see it | `memory`: largest size |
| `rules`: hash of the fuel table | `wasmtime`, `machine`, `compile_ms`, `run_ms`: for information, never for scoring |
| | `compressed`: size of the module after the pinned zstd, level 19; `null` unless `kind` is `check` |

```json
{"expect":"…","inputs":[{"file":"old","sha256":"…"},{"file":"patch","sha256":"…"}],"kind":"unpack","limits":{"compile_ms":120000,"fuel":"60000000000","memory":1073741824,"output":7340032,"wall_ms":600000},"module":{"file":"unpack.wasm","sha256":"…"},"rules":"…","v":1}
```

If `code` is not `ok`, then `output`, `fuel` and `compressed` are `null`. For `check` the list of inputs is empty. The runner that does not come back within `wall_ms` is killed by the orchestrator, which then writes the result with `I_TIMEOUT` itself.

**Fuel table**, `runner/fuel.json`, hashed as type `fuel`: `{"host":{"byte":1,"call":100},"memory_grow_page":255,"ops":{"<operator>":<cost>, …},"v":1}`. `ops` lists every operator that is allowed; one that is missing is refused.

**Test vectors**, `vectors/<function>.jsonl`, one JSON object per line: `fn`, `id`, `in`, `v`, and either `out` or `error`. A history is one line whose `in.steps` lists the steps and whose `out` lists the hash of the state after each. Vectors exist for what the rules decide: every `C_` and `T_` code, `B_MANIFEST`, `B_LICENCE` and the `R_` codes. The codes of fetching, running and the host have tests with a server or a module instead (FET-02, SBX-03, TST-04).

## 9. Networks file

`networks.toml` holds, per network: genesis hash (`genesis`), NetUID (`netuid`), owner address (`owner`), block time (`block_seconds`), block of cutoff 0 (`first_cutoff`), endpoints (`endpoints`), coldkeys with a role (`owner`, `staker`), our miners' hotkeys in the order in which they start, each with a kind (`improvement`, `hostile`, `reference`), address of the round files, and per validator its hotkey and the static address of its results. The first listed validator makes the lists. Page S4 is generated from it, and `nomon` refuses a chain with another genesis hash.

## 10. Patch for a whole model

What `nomon-patch` writes. A codec of the subnet handles one piece; this file says how the pieces make a folder. *Proposed*; CLI-08 makes it binding.

```text
8 bytes    NOMONPT1
4 bytes    length of the header, little-endian, at most 16 MiB
header     JSON as in section 1
payloads   of all pieces, in order, without gaps
```

| Key | Content |
|---|---|
| `v` | 1 |
| `codec` | SHA-256 of the `unpack.wasm` that reads the pieces |
| `old` | list of `path`, `root`, `size`, `sha256` of every old file that is used. `root` is 0 for the first old folder, 1 to 5 for others |
| `new` | the same for every new file, in the order in which they are written |
| `pieces` | list of `from`, `kind`, `len`, `size`, `type`, in the order of the bytes of the new files |

- `size` is the length of the piece in the new file, at most 8 MiB, `len` that of its payload.
- `from` lists the old ranges, each as `[number of the file in old, offset, length]`. Put one after the other they are the old side of the piece. The packer chooses them by tensor name and shape. They may come from more than one old version (X16).
- `type` is the kind of number: `bf16`, `f16`, `f32` or `raw`. The codec gets both sides as a tree with one entry whose path is the type, just like a sample in a round.
- `kind`: `codec`; `copy`, where the new bytes equal the old ones and the payload is empty; `stored`, where the payload is the content.
- The reader treats the file as hostile and checks before it runs anything:
  - paths follow section 4; no two new ones are equal, and no two old ones of the same root;
  - the old files have the stated hashes, and all ranges lie inside them;
  - the ranges of one piece add up to at most 16 MiB, for `copy` to exactly `size`; for `stored`, `len` equals `size`; for `copy`, `len` is 0;
  - the sums of `size` equal the sizes of the new files, together at most the caller's limit (64 GiB if none is given), and the disk has room for them;
  - the sum of `len` equals the rest of the file.
- The codec runs with the memory and fuel limits of the release, and its output must have exactly `size` bytes.
- A new file gets its name only when its SHA-256 equals the header's. This shows a damaged patch, not a forged one: the caller compares with its own hash afterwards.

## 11. Reason codes

A closed list. Each refusal, void round and retry carries exactly one. The first letter says where it happened. A retired code is never used again. Page R3 is generated from the code's list and adds what to do.

**Who carries it:** *miner* means the entry or the task counts as failed. *nobody* means it is run again, or passed over for **all** entries before any codec runs. A job that still fails after two more tries counts as failed for its entry even with an `I_` code (`engine.md`, section 3).

| Code | Meaning | Who carries it |
|---|---|---|
| `C_FORMAT` | commitment cannot be parsed | miner |
| `C_VERSION` | unknown version | miner |
| `C_LATE` | claim not readable by block 1,800 of the opening round | miner; the entry is over and uses up a test |
| `C_EARLY` | claim set to open sooner than the seal allows | miner; the entry is over and uses up a test |
| `C_MISMATCH` | claim does not match the hash, or names another hotkey | miner |
| `C_SECOND` | a second entry in one season | miner |
| `C_UNREGISTERED` | the hotkey has no UID at the cutoff | miner |
| `F_UNREACHABLE` | host does not answer | nobody while it is tried again; miner, if the files have not arrived by block 1,800 of the opening round |
| `F_ADDRESS` | private address, too many redirects, not HTTPS | miner |
| `F_SIZE` | larger than stated | miner |
| `F_HASH` | content does not match its hash | miner |
| `B_MANIFEST` | wrong key, type or value | miner |
| `B_SIZE` | a module is over its limit | miner |
| `B_MODULE` | not valid Wasm, or a feature, import or count that is not allowed | miner |
| `B_COMPILE` | does not compile within the limit, three times | miner |
| `B_LICENCE` | licence missing or not on the list | miner |
| `B_KNOWN` | same modules as an earlier entry of another hotkey | miner |
| `X_FUEL` | out of fuel | miner |
| `X_MEMORY` | asked for more memory than allowed | miner |
| `X_OUTPUT` | wrote more than allowed | miner |
| `X_BAD_CALL` | host call with a bad address or length | miner |
| `X_TRAP` | the program stopped itself, or its own error code | miner |
| `X_HASH` | the result is not the new tree | miner |
| `X_UNSTABLE` | different results on two machines, also when repeated | miner; the entry is refused, a record ends as after a failed re-test |
| `T_SIZE` | task over the size limit, or a second large task in one round | nobody; next in order |
| `T_EARLY` | content was public before the cutoff | nobody; not listed |
| `T_PROJECT` | project already in this evaluation, below the age floor, or over the limit for young projects or for one source | nobody; not listed, or next in order |
| `T_TERMS` | the rules do not list this source for the domain, or its terms do not allow the use | nobody; not listed |
| `T_GONE` | file vanished or changed after listing | nobody; next in order |
| `T_FORMAT` | package cannot be unpacked exactly | nobody; next in order |
| `T_SAME` | old and new content are equal | nobody; next in order |
| `T_FEW` | too few projects; domain `insufficient` | nobody |
| `R_BEATEN` | record passed on | holder; credit fades as before |
| `R_FAILED` | holder failed the re-test | holder, as X3 decides |
| `R_LEFT` | hotkey deregistered | holder |
| `R_BROKEN_TERMS` | disqualified, with the term that was broken | holder |
| `R_NOT_REBUILT` | the source does not give the same modules | holder, after the grace period |
| `W_KEY` | our version key is lower than the chain's | nobody; no weights are sent |
| `W_CHECK` | the vector failed a check | nobody; the last good vector stays |
| `W_UNCONFIRMED` | chain does not show what was sent | nobody; sent again |
| `I_TIMEOUT` | wall clock | run again; miner if it repeats |
| `I_STACK` | native stack overflow | run again; miner if it repeats |
| `I_HOST` | crash, disk, memory of the host | run again; miner if it repeats |
| `I_DISAGREE` | two validators got different results, and the difference went away when repeated | nobody; the repeated result counts |
| `I_LIST` | lists not on chain by `list_deadline_block` | nobody; the round is void |
| `I_CHAIN` | stale or contradictory chain data | nobody; wait |

Two cases are unfair on purpose and are named here. A miner whose host is down until 6 hours after the opening cutoff loses the entry. The time lock opens about 2 of these hours after the cutoff, so 4 are left. It is this short, because a second chance could be used to look at the tasks first. And a job that our machine fails three times counts against the entry, because the alternative can be abused.
