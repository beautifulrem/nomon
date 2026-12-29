# Schemas

**Reader:** someone who reads our files with a program. **Questions:** which keys does a file have, and which values fit? **Owner:** Nomon maintainers. **Source:** `spec/formats.py`. **Review:** 2027-01-17.

Every file that miners, stakers, validators and checkers exchange, with its keys. The [formats](../formats.md) say what the values mean. An unknown, missing or repeated key is an error. A type with `?` may be `null`.

## Types

<!-- begin types -->
| Type | What fits |
|---|---|
| `one` | whole number from 1 to 1 |
| `flag` | whole number from 0 to 1 |
| `ppm` | whole number from 0 to 1,000,000 |
| `int` | whole number from 0 to 9,007,199,254,740,991 |
| `signed` | whole number from -9,007,199,254,740,991 to 9,007,199,254,740,991 |
| `hash` | text that matches `[0-9a-f]{64}` |
| `commit` | text that matches `[0-9a-f]{40}\|[0-9a-f]{64}` |
| `signature` | text that matches `[0-9a-f]{128}` |
| `image` | text that matches `[a-z0-9./:_-]+@sha256:[0-9a-f]{64}` |
| `account` | text that matches `5[1-9A-HJ-NP-Za-km-z]{47}` |
| `entry` | text that matches `5[1-9A-HJ-NP-Za-km-z]{47}:(0\|[1-9][0-9]{0,15})\|start:(native\|android\|weights)` |
| `big` | text that matches `0\|[1-9][0-9]{0,999}` |
| `text` | text that matches `[ -~]{1,1000}` |
| `signed text` | text that matches `[\n -~]+` |
| `link` | text that matches `https://[!-~]{1,2000}` |
| `domain` | text that matches `native\|android\|weights` |
| `letters` | text that matches `a\|n\|w\|an\|aw\|nw\|anw` |
| `code` | text that matches `ok\|C_FORMAT\|C_VERSION\|C_LATE\|C_EARLY\|C_MISMATCH\|C_SECOND\|C_UNREGISTERED\|F_UNREACHABLE\|F_ADDRESS\|F_SIZE\|F_HASH\|B_MANIFEST\|B_SIZE\|B_MODULE\|B_COMPILE\|B_LICENCE\|B_KNOWN\|X_FUEL\|X_MEMORY\|X_OUTPUT\|X_BAD_CALL\|X_TRAP\|X_HASH\|X_UNSTABLE\|T_SIZE\|T_EARLY\|T_PROJECT\|T_TERMS\|T_GONE\|T_FORMAT\|T_SAME\|T_FEW\|R_BEATEN\|R_FAILED\|R_LEFT\|R_BROKEN_TERMS\|R_NOT_REBUILT\|W_KEY\|W_CHECK\|W_UNCONFIRMED\|P_FORMAT\|P_DOMAIN\|P_SHARES\|P_FOREIGN\|P_SEASON\|P_EXPIRED\|P_REPLAY\|P_SIGNATURE\|P_HOTKEY\|P_LOG\|I_TIMEOUT\|I_STACK\|I_HOST\|I_DISAGREE\|I_LIST\|I_CHAIN` |
| `file` | text that matches `[a-z_.]{1,64}` |
| `operator` | text that matches `[A-Za-z0-9]{1,64}` |
| `state` | text that matches `committed\|readable\|fetched\|admitted\|waiting\|testing\|record\|expired\|refused` |
| `round state` | text that matches `published\|missed\|void` |
| `role` | text that matches `challenger\|holder\|previous\|start` |
| `event` | text that matches `start\|record\|gain\|end` |
| `job` | text that matches `pack\|unpack\|check` |
| `receiver` | text that matches `outside\|team\|burned` |
| `origin` | text that matches `log\|remark` |
| `source of hash` | text that matches `computed\|stated` |
<!-- end types -->

<!-- begin schemas -->
## manifest

One object.

| Key | Type |
|---|---|
| `build` | `{command: text, image: image}` |
| `domains` | `letters` |
| `files` | `{LICENSE: {sha256: hash, size: int}, pack.wasm: {sha256: hash, size: int}, unpack.wasm: {sha256: hash, size: int}}` |
| `hotkey` | `account` |
| `licence` | `text` |
| `name` | `text` |
| `source` | `{commit: commit, url: link}` |
| `terms` | `int` |
| `v` | `one` |

## round

One object.

| Key | Type |
|---|---|
| `corrects` | `hash?` |
| `cutoff_block` | `int` |
| `cutoff_hash` | `hash` |
| `files` | `{<file>: hash}` |
| `netuid` | `int` |
| `network` | `text` |
| `own` | `hash?` |
| `plan_block` | `int?` |
| `previous` | `hash?` |
| `previous_chain` | `hash?` |
| `reason` | `code?` |
| `round` | `int` |
| `rules` | `hash` |
| `runner` | `hash?` |
| `selection_block` | `int?` |
| `selection_hash` | `hash?` |
| `spec` | `hash` |
| `state` | `round state` |
| `v` | `one` |
| `wasmtime` | `text?` |

## tasks

One object.

| Key | Type |
|---|---|
| `passed` | `list of {code: code, domain: domain, found_sha256: hash?, new_files: list of [link, int?, hash?, source of hash], old_files: list of [link, int?, hash?, source of hash], position: int, project: text, source: text, version_new: text, version_old: text}` |
| `tasks` | `list of {domain: domain, first_seen: int, index: int, licence: text, links_left_out: int, new_files: list of [link, int, hash, source of hash], new_tree_bytes: int, new_tree_sha256: hash, old_files: list of [link, int, hash, source of hash], old_tree_bytes: int, old_tree_sha256: hash, platform: text, position: int, project: text, published: int, published_from: text, sample_offset: int?, source: text, tree_tool: hash, version_new: text, version_old: text}` |
| `v` | `one` |

## results

A list of objects, sorted by round, domain, index, entry.

| Key | Type |
|---|---|
| `code` | `code` |
| `cost` | `int?` |
| `domain` | `domain` |
| `entry` | `entry` |
| `fuel_pack` | `big?` |
| `fuel_unpack` | `big?` |
| `index` | `int` |
| `output_sha256` | `hash?` |
| `patch_bytes` | `int?` |
| `patch_sha256` | `hash?` |
| `role` | `role` |
| `round` | `int` |
| `saving_ppm` | `signed?` |
| `v` | `one` |

## receipt

One object.

| Key | Type |
|---|---|
| `bundle` | `hash` |
| `charged_bytes` | `int` |
| `entry_rules` | `hash` |
| `fuel` | `hash` |
| `netuid` | `int` |
| `network` | `text` |
| `result` | `{code: code, cost: int?, domain: domain, entry: entry, fuel_pack: big?, fuel_unpack: big?, index: int, output_sha256: hash?, patch_bytes: int?, patch_sha256: hash?, role: role, round: int, saving_ppm: signed?}` |
| `rules` | `hash` |
| `runner` | `hash?` |
| `spec` | `hash` |
| `task` | `{domain: domain, first_seen: int, index: int, licence: text, links_left_out: int, new_files: list of [link, int, hash, source of hash], new_tree_bytes: int, new_tree_sha256: hash, old_files: list of [link, int, hash, source of hash], old_tree_bytes: int, old_tree_sha256: hash, platform: text, position: int, project: text, published: int, published_from: text, sample_offset: int?, source: text, tree_tool: hash, version_new: text, version_old: text}` |
| `terms` | `int?` |
| `v` | `one` |
| `wasmtime` | `text` |

## measured

A list of objects, sorted by round, domain, index, entry.

| Key | Type |
|---|---|
| `domain` | `domain` |
| `entry` | `entry` |
| `fuel_pack` | `big?` |
| `fuel_unpack` | `big?` |
| `index` | `int` |
| `machine` | `text` |
| `pack_ms` | `int?` |
| `pack_peak_bytes` | `int?` |
| `round` | `int` |
| `unpack_ms` | `int?` |
| `unpack_peak_bytes` | `int?` |
| `v` | `one` |

## evidence

A list of objects, sorted by domain, entry, rival.

| Key | Type |
|---|---|
| `domain` | `domain` |
| `entry` | `entry` |
| `proven_ppm` | `ppm` |
| `rival` | `entry` |
| `rounds` | `int` |
| `start_ppm` | `int` |
| `start_wealth` | `{<big>: {<big>: big}}` |
| `start_wealth_peak` | `{<big>: big}` |
| `state` | `state` |
| `tasks` | `int` |
| `test` | `int` |
| `v` | `one` |
| `wealth` | `{<big>: {<big>: big}}` |
| `wealth_peak` | `{<big>: big}` |

## records

A list of objects, sorted by sequence.

| Key | Type |
|---|---|
| `bundle` | `hash?` |
| `credit_ppm` | `int?` |
| `decay_ppb` | `int?` |
| `domain` | `domain` |
| `entry` | `entry` |
| `gain_ppm` | `ppm?` |
| `hotkey` | `account?` |
| `kind` | `event` |
| `previous` | `hash?` |
| `reason` | `code?` |
| `round` | `int` |
| `sequence` | `int` |
| `v` | `one` |

## state

One object.

| Key | Type |
|---|---|
| `domains` | `{<domain>: {charged: {<big>: int}, entries: list of {bundle: hash, cutoff_round: int, entry: entry, grows: int, hotkey: account, place: [int, int, hash], reason: code?, rules: hash, season: int, sealed: list of [int, int, int], state: state, waited: int}, line: list of {bundle: hash, entry: entry, gains: list of [int, int, int], hotkey: account?, proven_ppm: int, spent_ppm: int}, recent: list of [int, int, int], waited: int?}}` |
| `previous` | `hash?` |
| `round` | `int?` |
| `sequence` | `int` |
| `v` | `one` |

## candidates

A list of objects, sorted by domain, source, project, version_new.

| Key | Type |
|---|---|
| `domain` | `domain` |
| `first_seen` | `int` |
| `licence` | `text` |
| `new_files` | `list of [link, int?, hash?, source of hash]` |
| `old_files` | `list of [link, int?, hash?, source of hash]` |
| `platform` | `text` |
| `project` | `text` |
| `project_since` | `int` |
| `published` | `int` |
| `published_from` | `text` |
| `source` | `text` |
| `v` | `one` |
| `version_new` | `text` |
| `version_old` | `text` |

## bundles

A list of objects, sorted by block, hotkey.

| Key | Type |
|---|---|
| `block` | `int` |
| `block_hash` | `hash` |
| `charged_bytes` | `int?` |
| `cutoff_round` | `int` |
| `domains` | `letters?` |
| `entry` | `entry` |
| `hotkey` | `account` |
| `manifest` | `hash?` |
| `mirror` | `link?` |
| `reason` | `code?` |
| `rules` | `hash` |
| `state` | `state` |
| `team` | `flag` |
| `v` | `one` |

## signed

One object.

| Key | Type |
|---|---|
| `coldkey` | `account` |
| `signature` | `signature` |
| `text` | `signed text` |
| `v` | `one` |

## preferences

A list of objects, sorted by sequence.

| Key | Type |
|---|---|
| `block` | `int` |
| `coldkey` | `account` |
| `origin` | `origin` |
| `previous` | `hash?` |
| `sequence` | `int` |
| `signature` | `signature?` |
| `text` | `signed text` |
| `v` | `one` |

## stakes

One object.

| Key | Type |
|---|---|
| `blocks` | `[[int, hash], [int, hash], [int, hash]]` |
| `claims` | `{<domain>: ppm}` |
| `excluded` | `list of account` |
| `rows` | `list of {alpha: big, coldkey: account, mines: list of domain, sequence: int?}` |
| `season` | `int` |
| `support` | `{<domain>: big}` |
| `total` | `big` |
| `v` | `one` |

## weights

One object, sorted by mechanism.

`[{block: int, mechanism: int, round: int, rows: list of [account, ppm, receiver], v: one, version_key: int}, {block: int, mechanism: int, round: int, rows: list of [account, ppm, receiver], v: one, version_key: int}]`

## chain

A list of objects, sorted by mechanism, uid.

| Key | Type |
|---|---|
| `block` | `int` |
| `hotkey` | `account` |
| `mechanism` | `int` |
| `planned` | `int` |
| `returned` | `int` |
| `uid` | `int` |
| `v` | `one` |

## job

One object.

| Key | Type |
|---|---|
| `expect` | `hash?` |
| `inputs` | `list of {file: file, sha256: hash}` |
| `kind` | `job` |
| `limits` | `{compile_ms: int, fuel: big, memory: int, output: int, wall_ms: int}` |
| `module` | `{file: file, sha256: hash}` |
| `rules` | `hash` |
| `v` | `one` |

## result

One object.

| Key | Type |
|---|---|
| `code` | `code` |
| `compile_ms` | `int?` |
| `compressed` | `int?` |
| `fuel` | `big?` |
| `machine` | `text` |
| `memory` | `int?` |
| `output` | `{sha256: hash, size: int} or null` |
| `run_ms` | `int?` |
| `v` | `one` |
| `wasmtime` | `text` |

## score

One object.

| Key | Type |
|---|---|
| `bundle` | `hash?` |
| `charged_bytes` | `int?` |
| `code` | `code` |
| `cost` | `int?` |
| `domain` | `domain?` |
| `fuel` | `hash` |
| `fuel_pack` | `big?` |
| `fuel_unpack` | `big?` |
| `jail` | `flag` |
| `machine` | `text` |
| `new_tree_bytes` | `int?` |
| `new_tree_sha256` | `hash?` |
| `old_tree_bytes` | `int?` |
| `old_tree_sha256` | `hash?` |
| `output_sha256` | `hash?` |
| `pack_ms` | `int?` |
| `pack_peak_bytes` | `int?` |
| `patch_bytes` | `int?` |
| `patch_sha256` | `hash?` |
| `rules` | `hash` |
| `spec` | `hash` |
| `tree_tool` | `hash` |
| `unpack_ms` | `int?` |
| `unpack_peak_bytes` | `int?` |
| `v` | `one` |
| `wasmtime` | `text` |

## fuel

One object.

| Key | Type |
|---|---|
| `host` | `{byte: int, call: int}` |
| `memory_grow_page` | `int` |
| `ops` | `{<operator>: int}` |
| `v` | `one` |
<!-- end schemas -->

## Versions and sizes

Every object has the key `v`. A change that an old reader would misread gets a new number. A reader looks at the size of a file before it parses it: `max_manifest_bytes`, `max_preference_bytes` and `max_round_file_bytes` in the [parameters](parameters.md). There is no server that answers questions, so there are no pages of results. A round is a folder of whole files with these limits.
