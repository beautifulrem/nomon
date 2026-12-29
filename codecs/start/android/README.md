# Start line for Android apps

The first codec for Android application contents unpacked from `.apk` archives. It is the **start line** of the Android domain: every entry is measured against the patches it writes, and it is never paid (DOM-05).

It parses Dalvik Executable (`DEX`) files of versions `035` to `041` into their structured sections, maps moved string, type, prototype, field, method, call-site, method-handle and file-offset references between old and new releases (and across multi-DEX shards), handles ARM64 shared libraries (`lib/arm64-v8a/*.so`) with the ARM64 ELF model, and writes every DEX file back to **exact** bytes. Any `.dex` file that does not re-serialize byte for byte is coded with a plain-bytes flag (`OP_PLAIN`).

## Build

```sh
make                          # build primary modules, fallback modules, native reference binaries, and run tests
make modules                  # fetch pinned archives, build pack.wasm, unpack.wasm and LICENSE, check and verify hashes
make fallback                 # build prepared 01-09 HDiffPatch-as-Wasm fallback modules and verify fallback/MODULES.sha256
make native                   # build/pack, build/unpack and build/dex_check from the same C++ source
make test                     # run test_codec.py through nomon-runner
make WASI_SDK=/opt/wasi-sdk   # use an existing WASI SDK 35 checkout
```

`make modules` and `make fallback` use the pinned archives in `fetch.sh`: WASI SDK 35, liblzma of XZ Utils 5.8.5, and HDiffPatch 5.1.3 (commit `069613613400`, linked only into `build/fallback/`). Source files are compiled directly with fixed flags and `-fno-lto`, and no upstream build script or `wasm-opt` is used. `MODULES.sha256` and `fallback/MODULES.sha256` hold the deterministic module hashes:

| Module | Raw bytes | zstd-19 bytes | 1% task charge | Functions | Max locals | Table | Globals | Floats | SHA-256 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `build/pack.wasm` | 299,718 | 89,840 | — | 405 | 80 | 30 | 1 | 0 | `f8e8fd7e…4bba4250` |
| `build/unpack.wasm` | 205,095 | 60,350 | 604 B | 319 | 34 | 30 | 1 | 0 | `6a8b19eb…3107cce4` |
| `build/fallback/pack.wasm` | 131,552 | 48,842 | — | 169 | 80 | 37 | 1 | 0 | `2e983d19…f14271264` |
| `build/fallback/unpack.wasm` | 32,041 | 12,677 | 127 B | 108 | 34 | 30 | 1 | 0 | `518939cc…919be0aec` |

`check_modules.py` enforces two contracts at every build:
1. Only `input_len`, `read`, `write`, `output_len` and `read_output` from module `nomon` may be imported, and only `memory` and `nomon_run` are exported (`docs/engine.md`, section 2).
2. Neither `pack.wasm` nor `unpack.wasm` contains any Wasm floating-point value type (`f32`, `f64`) in function signatures, block types, typed `select`, globals or locals, or any floating-point opcode (`0x2a`..`0x2b`, `0x38`..`0x39`, `0x43`..`0x44`, `0x5b`..`0x66`, `0x8b`..`0xab`, `0xae`..`0xbf`, `0xfc` saturating float-to-int, or `0xfd` float SIMD): **integers only**.

## Exact DEX `035` to `041` decoder and writer

`src/dex.h` and `src/dex_parse.h` parse single DEX files (`035`, `037`, `038`, `039`, `040`) and Android 15+ `041` multi-DEX containers (`header_size = 0x78`, physical offsets from `0` of the shared container, per-header `container_size` and `header_offset`) across all 18 `map_list` item codes:

- Header (`magic`, `checksum`, `signature`, `file_size`, `header_size`, `endian_tag = 0x12345678`, `link`, `map_off`, seven ID/definition table counts and offsets, `data_size`, `data_off`, plus `container_size` and `header_offset` on `041`).
- Fixed-width sorted reference tables: `string_id_item`, `type_id_item`, `proto_id_item`, `field_id_item`, `method_id_item`, `class_def_item`, `call_site_id_item` (`038`+), `method_handle_item` (`038`+).
- Variable-width data items in exact physical file order, recording exact `[start, end]` spans and inter-item alignment padding bytes: `map_list`, `type_list`, `annotation_set_ref_list`, `annotation_set_item`, `class_data_item` (ULEB128 static/instance fields and direct/virtual methods with `code_off`), `code_item` (registers, ins/outs, tries, `debug_info_off`, 16-bit Dalvik instruction stream with `packed-switch`, `sparse-switch` and `fill-array-data` payloads, `try_item` array and `encoded_catch_handler_list`), `string_data_item` (`utf16_size` ULEB128 + MUTF-8 bytes + trailing `0x00`), `debug_info_item` (`line_start`, `parameters_size`, `DBG_*` bytecode state machine), `annotation_item`, `encoded_array_item`, `annotations_directory_item`, `hiddenapi_class_data_item` (`039`+), and `link_data`.

Before emitting an `OP_DEX` record, `parse_dex` runs `parse_logical` and `write_logical_frame`, verifies that every structural constraint holds (including unique `map_list` section types, sorted non-overlapping section bounds, zero-filled alignment gaps, and canonical minimal LEB128s) and that the rebuilt byte vector equals the input file **byte for byte**, and records whether `header.signature` equals `SHA-1(bytes[hoff + 32 : hoff + fsize])` and `header.checksum` equals `Adler-32(bytes[hoff + 12 : hoff + fsize])`:

- `hdr_flags` bit 0 (`1`) = `1` when `signature` equals standard SHA-1 (the 20 bytes are omitted from `ST_DEX_META` and recomputed by `write_logical_frame`), or `0` when incremental D8 `DexMerger` builds leave a custom 20-byte merger tag (preserved verbatim).
- `hdr_flags` bit 1 (`2`) = `1` when `checksum` equals standard Adler-32 (omitted and recomputed), or `0` when non-standard (preserved verbatim).
- Any file that uses non-minimal LEB128 encodings, duplicate `map_list` section types, non-zero alignment padding, overlapping regions, unparsed gaps, or fails the byte-for-byte rebuild check falls back to `OP_PLAIN` (copy plan + sparse byte residuals).

Measured by `build/dex_check` (`research/wasm-cost/android/dex_exactness.py`) across all **50** DEX files of the 16 domain-study apps and **263** DEX files of **215** additional F-Droid apps (**313** real DEX files with **311** different contents): **313 / 313 (100.00%)** re-serialize to the exact input bytes (`291` standard SHA-1 + Adler-32 headers, `22` D8 `DexMerger` custom-signature + standard-Adler-32 headers). This shows that they are read and written exactly. That a patch gives the new file back is shown by the 36 pairs of `research/wasm-cost/android/README.md`, by the crafted files of `test_codec.py` and by `fuzz.py --dex`.

## Pitfalls and open decoders read before writing our own code

Read from Android's primary specification and four open implementations before finalizing `src/dex*.h` (zero code copied from GPL or third-party Java/C++ parsers; all DEX code in `src/` is our own Apache-2.0 C++):

| Source | Licence | Pitfalls and insights noted | How our codec handles them |
|---|---|---|---|
| [Android `dex-format` & `dalvik-bytecode`](https://source.android.com/docs/core/runtime/dex-format) | Apache-2.0 / CC-BY-2.5 docs | `041` multi-DEX containers share `data` sections across headers (`header_size = 0x78`, `container_size`, `header_offset`), `NO_INDEX` is `0xffffffff` (`-1` in `ULEB128p1`), `fill-array-data-payload` with 1-byte elements has odd byte length padded to 16-bit code units, and `45cc` / `4rcc` (`invoke-polymorphic`) carry dual method + proto indices | `parse_dex` / `parse_logical` parses chained `041` headers, `translate_debug_info` maps `ULEB128p1` in `debug_info_item`, `dex_insn_step_bytes` steps cleanly over padded odd `fill-array-data` payloads, and `translate_code_items` maps both `BBBB` (`method_idx`) and `HHHH` (`proto_idx`) on `0xfa`..`0xfb`, plus `call_site_idx` (`0xfc`..`0xfd`) and `method_handle_idx` / `proto_idx` (`0xfe`..`0xff`) |
| [dexlib2 (`smali`)](https://github.com/google/smali) | BSD-3-Clause (with AOSP Apache-2.0 notices) | Rebuilding from abstract class trees re-sorts pools, drops unused items, normalizes non-minimal LEB128s, and loses physical layout order when D8 deduplicates `code_item`, `debug_info_item` or `type_list` bodies across classes | We parse items in exact physical file order (`map_list` + `[start, end]` spans), reject non-minimal LEB128s to `OP_PLAIN`, preserve shared/deduplicated item offsets directly, and verify `rebuilt == raw` byte for byte before emitting `OP_DEX` |
| [Android `D8` / `r8`](https://r8.googlesource.com/r8) | BSD-3-Clause | Incremental `DexMerger` builds sometimes leave a non-SHA-1 merger tag in `header.signature` `[12..32]` while `header.checksum` `[8..12]` is valid Adler-32; multi-DEX apps spill classes between `classes.dex` and `classes2.dex` across releases | 2-bit `hdr_flags` makes custom-signature DEX files 100% exact without falling back to `OP_PLAIN`, and `OldDexPool` pools up to 24 MiB of changed old `.dex` shards so moved classes match across shards without re-parsing unchanged `OP_SAME` shards |
| [Chromium Zucchini](https://chromium.googlesource.com/chromium/src/+/main/components/zucchini/) | BSD-3-Clause | Maps DEX string/type/field/method/proto/code indices across versions, but operates on raw byte slices without re-packing variable-length ULEB128s (`class_data_item`, `debug_info_item`, `annotation_item`), where a 1-byte ULEB128 crossing element `127 -> 128` shifts every subsequent byte and file offset | We decode ULEB128/SLEB128 items structurally, map referenced indices and section offsets in strict bottom-up dependency order, re-encode predicted new bytes at their new ULEB128 widths, and diff the new file against the predicted canonical byte stream |
| [Google `archive-patcher`](https://github.com/google/archive-patcher) | Apache-2.0 | Searches `zlib` parameters to recompress deflate entries into an outer `.apk`, which has no DEX index model | Nomon tasks unpack `.apk` entries into `nomon/tree.py` content streams (`docs/engine.md`, section 6), eliminating redundant outer deflate guesswork and letting the codec model DEX tables, Dalvik instructions and ARM64 `.so` libraries directly |

## Bottom-up index and offset mapping

Adding a single string or class shifts sorted `string_ids` (`4 * N` bytes), `type_ids`, `proto_ids`, `field_ids` and `method_ids`, every Dalvik reference operand (`0x1a`..`0x25`, `0x52`..`0x78`, `0xfa`..`0xff`), and ULEB128 file offsets (`code_off`, `debug_info_off`, annotation offsets). Both `DexPacker` (`src/pack_dex.h`) and `DexUnpacker` (`src/unpack_dex.h`) translate pooled old sections and build identical `IdMap` and `OffMap` tables (`src/dex_map.h`) in topological dependency order without transmitting any mapping table:

1. `TY_STRING_DATA` & `TY_STRING_ID`: `string_data_item` bytes are coded against pooled old `string_data` sections with a copy plan (`Index` + `match` on `ST_DEX_ADD`, `ST_DEX_NEW`, `ST_DEX_SEEK`) and residuals (`ST_DEX_DATA_DIFF`, `ST_DEX_DATA_EXTRA`); `predict_string_ids` predicts `string_ids` offsets sequentially from the reconstructed `string_data` section (coded via `write_sparse` / `add_sparse` on `ST_DEX_ID_DIFF`), and `StrIndex` builds `maps[r].str` by content hash with monotonic nearest-neighbor fallback for unmapped old strings. A string id may also point outside the string section of its part, as version `041` allows for strings that a later part holds. Such a file comes back exactly too, but these strings are not mapped, so the indices that name them cost more: the unpacker has not rebuilt the other place yet when it builds the maps.
2. `TY_TYPE_ID`: `translate_types` remaps old `descriptor_idx` entries through `maps[r].str`, `write_planned` / `read_planned` codes the table at 4-byte record alignment (`ST_DEX_ID_DIFF`, `ST_DEX_ID_EXTRA`), and `FixedIndex` builds `maps[r].type`.
3. `TY_TYPE_LIST` -> `TY_PROTO_ID`: `translate_type_lists` remaps 16-bit `type_idx` lists (2-byte alignment), `scan_section_offs` recovers item boundaries on the unpacker, and `OffIndex` maps old-to-new item offsets (`maps[r].tlist`, advancing per-bucket unused links in `O(N)` on duplicate items); `translate_protos` remaps `(shorty_idx, return_type_idx, parameters_off)` and `FixedIndex` builds `maps[r].proto`.
4. `TY_FIELD_ID`, `TY_METHOD_ID` & `TY_METHOD_HANDLE`: `translate_members` and `translate_method_handles` remap `(class_idx, type_or_proto_idx, name_idx)` and method-handle targets in place, `write_planned` / `read_planned` codes each table at 4-byte alignment into `ST_DEX_ID_DIFF` and `ST_DEX_ID_EXTRA`, and `FixedIndex` builds `maps[r].field`, `maps[r].method` and `maps[r].mh`.
5. `TY_ANNOTATION`, `TY_ENCODED_ARRAY`, `TY_CALL_SITE_ID`, `TY_ANNOT_SET`, `TY_ANNOT_REF_LIST` & `TY_ANNOT_DIR`: `translate_annotations` and `translate_encoded_arrays` (`map_ev_annot`, `map_ev_array`, `emit_ev_index`) recursively remap variable-width `encoded_value` index payloads; `translate_call_sites` remaps `call_site_off` via `maps[r].earr`; and `translate_off_lists` and `translate_annot_dirs` remap and `merge_sort` sorted offset and member-annotation tables, producing `maps[r].ann`, `maps[r].earr`, `maps[r].cs`, `maps[r].aset`, `maps[r].aref` and `maps[r].adir`.
6. `TY_DEBUG_INFO`: `translate_debug_info` remaps `ULEB128p1` parameter names and `DBG_START_LOCAL`, `DBG_START_LOCAL_EXTENDED` and `DBG_SET_FILE` string and type operands, producing `maps[r].dbg`.
7. `TY_CODE`: `translate_code_items` remaps `debug_info_off` via `maps[r].dbg`, rewrites Dalvik `035`–`041` reference operands in place (`REF_STR16`, `REF_STR32`, `REF_TYPE`, `REF_FIELD`, `REF_METHOD`, `REF_POLY`, `REF_CS`, `REF_MH`, `REF_PROTO`), and re-encodes `encoded_catch_handler_list` `type_idx` ULEB128s and `try_item.handler_off` offsets; `write_planned` / `read_planned` codes `TY_CODE` at 2-byte alignment into `ST_DEX_CODE_DIFF` (compressed with 16-bit halfword LZMA2 `lc=0, lp=1, pb=1`) and `ST_DEX_CODE_EXTRA`, producing `maps[r].code`.
8. `TY_CLASS_DATA`, `TY_CLASS_DEF`, `TY_HIDDENAPI` & `link_data`: `translate_class_data` remaps field/method indices and `code_off`, re-sorts via `merge_sort` so `field_idx_diff` and `method_idx_diff` remain non-negative ULEB128 deltas, and builds `maps[r].cdata`; `translate_class_defs` remaps all eight 32-bit words of `class_def_item`; `TY_HIDDENAPI` and `link_data` diff against pooled old sections; and `write_logical_frame` writes `map_list`, `header_item`, and the SHA-1 / Adler-32 checksums.

## Prepared `01-09` fallback (`fallback/`)

Clause 4 sets a dated fallback: if the DEX-aware start line were not exact and smaller by `2027-01-09`, HDiffPatch compiled to Wasm would serve as the Android start line. `fallback/` (`make fallback`) compiles single-threaded HDiffPatch 5.1.3 + liblzma 5.8.5 to pure-integer Wasm (`build/fallback/pack.wasm`, `build/fallback/unpack.wasm`, verified by `check_modules.py` and `test_codec.py`). Because the primary DEX-aware start line writes 313 of 313 real DEX files back exactly and is significantly smaller on both the 16 study pairs and 20 fresh pairs that were kept aside (`research/wasm-cost/android/README.md`), the primary codec is active and `fallback/` stays built and tested in reserve.

## Patches from strangers

The unpacker validates every varint, ULEB128/SLEB128 width, stream slice, copy range, DEX count, section boundary and container total against remaining input and output budgets before allocating or writing (`test_codec.py`, plus mutation fuzzing in `research/wasm-cost/android/fuzz.py`). `test_codec.py` runs every crafted patch in the runner and in a native build with the address and undefined-behaviour sanitizers.

The unpacker takes at most 4,096 old DEX files, 32 DEX files in one container and 64 sections in one DEX file (`src/dex.h`). The packer keeps to the same limits: an old DEX file beyond them is not used, and a new one is coded as plain bytes. The same holds for a DEX file whose header words do not fit in 31 bits or whose map does not name the header and itself at their places. `fuzz.py --dex` damages the DEX files of an update, also by pointing string ids at other places, and asks for the same bytes back.

## Licences

The codec is under the Apache License 2.0, like the repository. `build/LICENSE` concatenates the repository's `LICENSE` and `NOTICES` (`build/fallback/LICENSE` adds `fallback/NOTICES` for HDiffPatch).

| Part | In | Licence | Its text |
|---|---|---|---|
| Our DEX, archive and stream source (`src/*`, `../native/src/*`) | primary `pack.wasm`, `unpack.wasm` | Apache-2.0 | `LICENSE` of the repository |
| bsdiff search loop structure (`../native/src/match.h`) | primary `pack.wasm` | BSD-2-Clause | `NOTICES` |
| liblzma of XZ Utils 5.8.5 | primary & fallback modules | 0BSD | asks for none |
| HDiffPatch 5.1.3 by HouSisong (`069613613400`) | `fallback/pack.wasm`, `fallback/unpack.wasm` only | MIT | `fallback/NOTICES` |
| musl through wasi-libc (`memchr`, `memcmp`, `memcpy`, `memset`, `strnlen`, `strlen`) | primary & fallback modules | MIT | `NOTICES` |
| wasi-libc & libc++ of WASI SDK 35 (`abort`, `sbrk`, `errno`, `string.cpp`) | primary & fallback modules | Apache-2.0 WITH LLVM-exception | asks for none in a compiled program |
| dlmalloc through wasi-libc | primary & fallback modules | CC0-1.0 | asks for none |
