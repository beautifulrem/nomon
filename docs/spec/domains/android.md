# Domain: Android apps

**Reader:** a miner who works on Android apps. **Questions:** how do two versions of an app become a task, which updates count, and what does the start line do? **Owner:** Nomon maintainers. **Source:** `nomon/sources/fdroid.py`, `nomon/tree.py`, `codecs/start/android/`, `rules.toml`. **Review:** 2027-03-26.

Android apps carry the base weight `domain.android.weight_ppm` in [`rules.toml`](../../../rules.toml) (see `research/domain-study/` and `DOM-01`). Every task compares the **content** of two consecutive versions of one app from F-Droid, unpacked into the canonical tree stream of [`docs/formats.md`](../../formats.md), section 4, never the compressed `.apk` container around it. Rebuilding a signed `.apk` container byte for byte from restored content remains an open research question (`RQ-03`, `RQ-16`).

## The parts and their tests

| Part | Tests |
|---|---|
| F-Droid index and RFC 7396 difference-file polling over HTTPS, without a check of the index signature (`nomon/sources/fdroid.py`, `list`) | [`tests/test_sources_contract.py`](../../../tests/test_sources_contract.py), [`tests/test_fdroid.py`](../../../tests/test_fdroid.py) |
| Streamed download and stated SHA-256 verification (`fetch`, `verify`) | [`tests/test_sources_contract.py`](../../../tests/test_sources_contract.py), [`tests/test_fdroid.py`](../../../tests/test_fdroid.py) |
| Strict APK content unpacking (`nomon/tree.py`, `normalise`) | [`tests/test_tree.py`](../../../tests/test_tree.py), [`tests/test_sources_contract.py`](../../../tests/test_sources_contract.py) |
| Curated SPDX licence gate with bundled-notice protection (`nomon/sources/tasks.py`) | [`tests/test_fdroid.py`](../../../tests/test_fdroid.py) |
| Exact DEX `035`–`041` start-line codec with index mapping and ARM64 ELF support (`codecs/start/android`) | [`codecs/start/android/test_codec.py`](../../../codecs/start/android/test_codec.py), [`research/wasm-cost/android/README.md`](../../../research/wasm-cost/android/README.md) |
| Prepared `01-09` HDiffPatch-as-Wasm fallback (`codecs/start/android/fallback`) | [`codecs/start/android/test_codec.py`](../../../codecs/start/android/test_codec.py) |

Two parts are *planned*: scored Android rounds in the validator engine (`DOM-06`, `WP-47`) and a byte-exact `.apk` container from the restored content (`RQ-03`, `RQ-16`).

## 1. From two APK files to two content streams

An Android `.apk` is a ZIP archive holding Dalvik bytecode (`classes.dex`, `classes2.dex`, …), optional native shared libraries (`lib/arm64-v8a/*.so`), compiled resources (`AndroidManifest.xml`, `resources.arsc`, `res/**`), assets (`assets/**`), and optional JAR signature metadata (`META-INF/**`).

`nomon.sources.fdroid.normalise` invokes [`nomon/tree.py`](../../../nomon/tree.py) with `kind = "apk"` under the bounds of [`rules.toml`](../../../rules.toml):

1. **Strict ZIP directory check.** The end-of-central-directory record (`PK\x05\x06`) must sit at the end of the file with no archive comment and follow immediately after the central directory. Every entry must use compression method `0` (stored) or `8` (deflate), carry no unsupported flags or `up` / mismatched `ZIP64` extra fields, agree between local header and central directory, and never overlap another entry. Bytes outside listed ZIP entries (including the APK Signing Block v2/v3 between the last entry and the central directory) are not part of any entry and are not read. Any ambiguous or damaged archive is refused as `T_FORMAT`.
2. **Bounds on overhead and size.** Non-content ZIP framing and compressed stream headers spend from `max_package_overhead_bytes`; exceeding that budget fails with `T_FORMAT`. Decoded entry paths and bytes spend from `max_task_bytes` (and `large_task_bytes` after the round's single large task); exceeding the size limit fails with `T_SIZE`.
3. **Canonical tree stream.** Deflated entries are inflated and verified against their 32-bit CRC. All regular files are sorted in UTF-8 byte order of their normalised relative path (with `./` stripped; duplicate paths, non-UTF-8 names, traversal segments and links under files fail as `T_FORMAT`) and emitted as `<path>\0<decimal-byte-length>\n<raw-bytes>`. If the old and new content streams have identical SHA-256 digests, the candidate is passed over as `T_SAME`.

## 2. How F-Droid updates become tasks

[`nomon/sources/fdroid.py`](../../../nomon/sources/fdroid.py) exports only the four adapter functions of `docs/engine.md`, section 6 (`list`, `fetch`, `verify`, `normalise`), with source limits and origins pinned in [`sources/fdroid.toml`](../../../sources/fdroid.toml) (`TSK-01`, `LAW-01`).

- **Entry and difference files.** The index comes over HTTPS from `f-droid.org`. F-Droid signs `entry.jar`, but the adapter does not check that signature, so whoever could replace the file at that address could name other apps (`D131`). `list(since)` polls `https://f-droid.org/repo/entry.jar` conditionally via `ETag`. When a new archive arrives, `_read_entry` requires `META-INF/MANIFEST.MF` to be present, enforces `most_entry_bytes` on both `META-INF/MANIFEST.MF` and `entry.json`, and verifies `entry.json`'s SHA-256 digest against the `Name: entry.json` stanza of `META-INF/MANIFEST.MF` inside `entry.jar`, which finds a damaged archive and not a forged one. If the recorder already holds the previous `timestamp` and pruned `packages` state and `entry.json` lists `diffs[str(timestamp)]`, the adapter fetches only that RFC 7396 JSON Merge Patch (`diff/<timestamp>.json`, hundreds of kilobytes instead of ~80 MB for `index-v2.json`), verifies its SHA-256 against the `entry.json` record, and merges it into stored package metadata. Otherwise, and also when the difference file does not come (a status such as 404 or 503, or a broken connection), it fetches and verifies the full `index-v2.json`.
- **Suggested version and processor match.** Within each package, only stable builds without `releaseChannels` whose `manifest.signer.sha256` equals `[metadata.preferredSigner]` and whose sorted `manifest.nativecode` list is either empty (ABI-independent bytecode/resources) or contains `"arm64-v8a"` are kept, ordered by integer `manifest.versionCode`. When a higher `versionCode` appears, its old side is the highest earlier `versionCode` from the previous index that has the **exact same** sorted `nativecode` processor list (`D31`).
- **Project key, publication time and age.** The canonical project key comes from the first upstream repository URL (`metadata.sourceCode`, `metadata.issueTracker`, `metadata.webSite`) on a host in `list.code_hosts`, normalised to `host/owner/repo`, or `fdroid:<package>` when none matches. `published` is `entry.timestamp // 1000` (`entry:timestamp`), paired with our recorder's `first_seen`; both must lie strictly after the round cutoff (`T_EARLY`). Project age comes from `metadata.added // 1000` and must reach `project_min_age_days`, with at most `young_project_max` tasks under `young_project_days` (`T_PROJECT`).
- **Licences.** F-Droid builds apps from source and curates `metadata.license` as an SPDX expression, whereas APKs often bundle dependency notices (`META-INF/LICENSE*`, `LICENSE-junit.txt`) under other open licences. [`nomon/sources/tasks.py`](../../../nomon/sources/tasks.py) evaluates F-Droid's curated `metadata.license` first as a fail-closed SPDX boolean expression against `list.task_licences` and `list.task_exceptions`, and refuses an app with `T_TERMS` if that licence is closed or unknown. It then scans the licence files in the app for `list.task_closed_words` and refuses the app if one is found. A licence file in the app whose text is not recognised refuses nothing: the licence of the index holds. An update is also refused if F-Droid marks one of its two versions `NonFreeAssets`, because the index licence speaks of the code and not of such parts (`D131`).
- **Index cadence and `insufficient` rounds.** F-Droid publishes a new index roughly every two to four days. On days without a new index (or with fewer than `tasks_per_round` eligible distinct projects), Android has fewer than `tasks_per_round` tasks and the round marks the domain `insufficient`: no evidence is added, no entry loses a round of its term, and no alarm fires (`docs/engine.md`, section 6).

## 3. Start-line codec (`codecs/start/android`) and dated fallback

[`codecs/start/android`](../../../codecs/start/android/README.md) is our unpaid start-line bundle for Android (`DOM-05`). Both `pack.wasm` and `unpack.wasm` execute **integers only** (zero Wasm floating-point types or instructions, enforced at build time by [`codecs/start/android/check_modules.py`](../../../codecs/start/android/check_modules.py)), import only `input_len`, `read` and `write` from `nomon`, stay within `max_packer_bytes`, `max_unpacker_bytes`, `guest_memory_bytes` and the four `fuel_*` rows of [`rules.toml`](../../../rules.toml), and charge `unpacker_share_ppm` of the runner's zstd-19 compressed `unpack.wasm` size on every task (`SCO-02`).

1. **Exact DEX `035` to `041` decoder and writer (`OP_DEX` with `OP_PLAIN` fallback).** [`codecs/start/android/src/dex_parse.h`](../../../codecs/start/android/src/dex_parse.h) parses single DEX files (`035`, `037`, `038`, `039`, `040`) and `041` multi-DEX containers (`header_size = 0x78`, physical offsets from `0`, per-header `container_size` and `header_offset`) into all 18 structured `map_list` section types (`header`, `string_ids`, `type_ids`, `proto_ids`, `field_ids`, `method_ids`, `class_defs`, `call_site_ids`, `method_handles`, `map_list`, `type_list`, `annotation_set_ref_list`, `annotation_set_item`, `class_data_item`, `code_item` with Dalvik bytecode, switch/array payloads and try/catch handlers, `string_data_item`, `debug_info_item`, `annotation_item`, `encoded_array_item`, `annotations_directory_item`, `hiddenapi_class_data_item` and `link_data`), re-serializes every parsed item, and verifies byte-for-byte equality with the input (`D130`). A 2-bit header flag omits the 20-byte SHA-1 `signature` and 4-byte Adler-32 `checksum` when standard, and preserves raw header bytes when incremental D8 `DexMerger` builds carry a custom signature. Any file that does not come back byte-for-byte identical is coded with the plain-bytes flag (`OP_PLAIN`). A string id may also point outside the string section of its part, as version `041` allows for strings that a later part holds. Such a file comes back exactly too, but these strings are not mapped, so the indices that name them cost more: the unpacker has not rebuilt the other place yet when it builds the maps.
2. **Bottom-up index and offset mapping across DEX shards.** Adding one string or class renumbers sorted DEX tables and shifts file offsets throughout bytecode, debug info, annotations and class data. [`codecs/start/android/src/dex_map.h`](../../../codecs/start/android/src/dex_map.h), [`pack_dex.h`](../../../codecs/start/android/src/pack_dex.h) and [`unpack_dex.h`](../../../codecs/start/android/src/unpack_dex.h) reconstruct sections in strict topological dependency order—`string_data` → predicted `string_ids` → `type_ids` → `type_list` → `proto_ids` → `field_ids`, `method_ids`, `method_handles` → `annotation_item`, `encoded_array_item`, `call_site_ids`, annotation sets/directories → `debug_info_item` → `code_item` (rewriting every Dalvik `035`–`041` reference operand and ULEB128 catch-handler `type_idx` / `handler_off`) → `class_data_item` (`code_off` and ULEB128 deltas) → `class_defs`—so both sides build identical maps without transmitting any mapping table. Up to 24 MiB of changed old `.dex` shards are pooled so classes spilled across `classes.dex` and `classes2.dex` still match without dragging unchanged `OP_SAME` shards (`D130`).
3. **Native libraries and resources.** `lib/arm64-v8a/*.so` files use the ARM64 ELF model (`OP_ELF`), nested uncompressed ZIP files use `OP_ZIP`, unchanged files cost only their paths (`OP_SAME`), and resources (`resources.arsc`, binary XML, assets) use copy-plan + sparse-residual coding (`OP_PLAIN`), compressed with pure-integer LZMA2 (byte, 16-bit halfword for Dalvik code, and 32-bit word contexts) and the integer range mixer.
4. **Dated `01-09` fallback.** [`codecs/start/android/fallback`](../../../codecs/start/android/fallback/NOTICES) packages single-threaded HDiffPatch 5.1.3 + liblzma as pure-integer Wasm (`make -C codecs/start/android fallback`). Because the exact DEX-aware start line writes all 50 study DEX files and 263 F-Droid corpus DEX files back exactly and produces smaller patches ahead of `2027-01-09`, `codecs/start/android` is the active start line and the fallback remains documented and tested in reserve (`D132`).

## 4. Worked task with public hashes

Update of **KISS Launcher** (`fr.neamar.kiss`) from `3.30.1 (231)` to `3.30.2 (232)` on F-Droid:

| Field | Value |
|---|---|
| Canonical project | `github.com/neamar/kiss` (`https://github.com/Neamar/KISS`) |
| F-Droid `metadata.added` | `1438905600000` (`2015-08-07T00:00:00Z`) |
| Curated SPDX licence | `GPL-3.0-only` |
| Preferred signer SHA-256 | `ec038e5b12c9fb8df23b5ecc1f71dd251bc503b30cec8d58a00cfae2c31abf1b` |
| Processor set (`nativecode`) | `[]` (ABI-independent, platform `android`) |
| Old APK (`3.30.1 (231)`) | `https://f-droid.org/repo/fr.neamar.kiss_231.apk` (`2,941,248` bytes, SHA-256 `930fe27152be8a102f4695c7ec93d1892808a3fff5f5d35910daee0ff3705de8`) |
| New APK (`3.30.2 (232)`) | `https://f-droid.org/repo/fr.neamar.kiss_232.apk` (`2,949,440` bytes, SHA-256 `382f4f405601eb09ae464152d671f93129e8cac9285431b14d685a3a25963c19`) |
| Old content stream (`nomon.tree`) | `4,311,631` bytes, SHA-256 `3aee248923687980a9d841c90616253ce9b7759eab8786339f1cb2984cff240d` (`classes.dex` `1,465,888` B, `classes2.dex` `290,572` B) |
| New content stream (`nomon.tree`) | `4,317,349` bytes, SHA-256 `07ad4f0240a9878bd8f67837c0a932543de786e7df04c09dcb95e8026bf09111` (`classes.dex` `1,466,812` B, `classes2.dex` `290,572` B) |

Reproduce the verified download and canonical content streams from a checkout of this repository:

<!-- run: network -->
```sh
curl --fail --location --silent --show-error -o "$TMPDIR/old.apk" https://f-droid.org/repo/fr.neamar.kiss_231.apk
curl --fail --location --silent --show-error -o "$TMPDIR/new.apk" https://f-droid.org/repo/fr.neamar.kiss_232.apk
printf '%s  %s\n' \
  930fe27152be8a102f4695c7ec93d1892808a3fff5f5d35910daee0ff3705de8 "$TMPDIR/old.apk" \
  382f4f405601eb09ae464152d671f93129e8cac9285431b14d685a3a25963c19 "$TMPDIR/new.apk" | shasum -a 256 -c -
uv run --locked python -m nomon.tree testnet apk "$TMPDIR/old.apk" "$TMPDIR/old.tree" 1073741824
uv run --locked python -m nomon.tree testnet apk "$TMPDIR/new.apk" "$TMPDIR/new.tree" 1073741824
```

```text
…old.apk: OK
…new.apk: OK
{"bytes":4311631,"code":"ok","links_left_out":0,"sha256":"3aee248923687980a9d841c90616253ce9b7759eab8786339f1cb2984cff240d"}
{"bytes":4317349,"code":"ok","links_left_out":0,"sha256":"07ad4f0240a9878bd8f67837c0a932543de786e7df04c09dcb95e8026bf09111"}
```
