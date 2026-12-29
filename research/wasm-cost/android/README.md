# Android start-line codec: DEX exactness, two-processor Wasm cost and baseline comparison

Run on 2026-12-26 and on both machines again on 2026-12-27 and 2026-12-28, after repairs of both modules, for WP-47 (`DOM-05`, `DOM-06`). This directory holds the measurements for `codecs/start/android`, our unpaid start line for Android app content streams:

1. **Exact DEX `035` to `041` re-serialization (`dex_corpus.jsonl`, `dex_exactness.py`).** Every `.dex` file across all 16 domain-study Android apps (`50` DEX files, `254,933,280` bytes) and `215` further distinct F-Droid apps (`263` DEX files, `1,147,851,976` bytes; `313` real DEX files with `311` different contents and `1,402,785,256` bytes total) parses into structured sections and re-serializes to **100.00% identical bytes** (`313 / 313` exact, `0` fallbacks). This proves reading and writing; packing and unpacking are proven by the 36 pairs below (non-canonical inputs fall back to `OP_PLAIN` in `test_codec.py`).
2. **Two-processor Wasm determinism and budget compliance (`mac.jsonl`, `server.jsonl`, `measure.py`).** All `36` pairs (`16` study pairs, `517` MiB + `20` untuned F-Droid pairs that were kept aside, `374` MiB; `891` MiB total) packed and unpacked in separate `nomon-runner` processes on Apple M4 (`aarch64-apple-darwin`) and our Debian 13 server (`x86_64-unknown-linux-musl`). Both agree on every pair in job code (`ok`), output SHA-256, Wasm fuel (`1,148.87` billion pack, `87.02` billion unpack in all) and guest memory (`410.5` MiB peak pack, `112.1` MiB peak unpack), and every job stays below the size, memory and fuel rows of `rules.toml`.
3. **Index-mapping compression gain (`baselines.jsonl`).** With the 1% zstd-19 unpacker charge (`604` bytes per task) included, `codecs/start/android` reduces charged cost on the **16 study pairs** from `23,830,896` B (`codecs/start/native`) and `22,446,651` B (raw uncharged `hdiffz`) to **`17,271,513` B** (geometric mean ratio **`0.464`**, **+53.6% saved** vs `codecs/start/native`, winning `16 / 16`; **`0.501`**, **+49.9% saved** vs raw `hdiffz`, winning `16 / 16`), and on the **20 untuned fresh F-Droid pairs** from `17,109,920` B (`codecs/start/native`) and `16,066,677` B (`hdiffz`) to **`10,684,155` B** (geometric mean ratio **`0.367`**, **+63.3% saved** vs `codecs/start/native`, winning `18 / 20`; **`0.464`**, **+53.6% saved** vs raw `hdiffz`, winning `18 / 20`).

## 1. Modules and runner

- **Primary start line (`codecs/start/android`):**
  - `pack.wasm`: `299,718` bytes (`89,840` bytes after zstd-19), `405` functions, `80` max locals, `30` table entries, `1` global, `0` floating-point types or instructions, SHA-256 `f8e8fd7ea85f51dd897f9e54c3301743e45d4780e9b0b1d064b0a5284bba4250`.
  - `unpack.wasm`: `205,095` bytes (`60,350` bytes after zstd-19 -> **`604` bytes** per-task 1% `unpacker_share_ppm` charge), `319` functions, `34` max locals, `30` table entries, `1` global, `0` floating-point types or instructions, SHA-256 `6a8b19ebbc4e547f788dea772aeebd5f6debf2f62f8293b202da56c53107cce4`.
- **Prepared `01-09` fallback (`codecs/start/android/fallback`, HDiffPatch 5.1.3 + liblzma 5.8.5 as pure-integer Wasm):**
  - `fallback/pack.wasm`: `131,552` bytes (`48,842` bytes after zstd-19), `169` functions, `0` floats, SHA-256 `2e983d19cdf7b0c1cb4ec339182311606daaaa5ff747759a4eeccb5f14271264`.
  - `fallback/unpack.wasm`: `32,041` bytes (`12,677` bytes after zstd-19 -> **`127` bytes** per-task 1% charge), `108` functions, `0` floats, SHA-256 `518939cc2c4a99ea4a0cfa19c6913a27ee8498f021f3063a689dfec919be0aec`.
- **Runner:** `nomon-runner` `0.1.0` with Wasmtime `48.0.12`, fuel table SHA-256 `1d258188b06d60371f3a66e5c481729eb54f574d405b770abd752d027daef178`.

## 2. Exact DEX `035` to `041` decoder proof (`dex_corpus.jsonl`)

`dex_exactness.py` runs the C++ parser and byte-for-byte serializer (`dex_check`, which `make native` builds) across every `.dex` file of the 16 domain-study apps (`.old` and `.new` trees) and 215 distinct non-study F-Droid apps (every package name, APK/tree SHA-256, DEX path, DEX byte size, DEX SHA-256, DEX version and 2-bit `hdr_flags` recorded in `dex_corpus.jsonl`):

| Corpus | Distinct apps | DEX files | Exact (`rebuilt == raw`) | Total DEX bytes | Versions (`ver: count`) | Header flags (`3` = std SHA-1+Adler-32, `2` = custom D8 sig + std Adler-32) | Non-exact |
|---|---:|---:|---:|---:|---|---|---:|
| `study` | 16 | 50 | **50 / 50 (100.00%)** | 254,933,280 | `035`: 15, `037`: 16, `038`: 9, `039`: 10 | `3`: 50 | 0 |
| `fdroid` | 215 | 263 | **263 / 263 (100.00%)** | 1,147,851,976 | `035`: 125, `037`: 68, `038`: 44, `039`: 26 | `3`: 241, `2`: 22 | 0 |
| `all` | 231 | 313 | **313 / 313 (100.00%)** | 1,402,785,256 | `035`: 140, `037`: 84, `038`: 53, `039`: 36 | `3`: 291, `2`: 22 | 0 |

DEX versions `040` and `041` (Android 15+ multi-DEX containers with `header_size = 0x78`, `container_size` and `header_offset`), along with deliberately non-canonical DEX inputs (non-minimal LEB128s, duplicate `map_list` section types, non-zero alignment padding, corrupted headers) that fall back cleanly to `OP_PLAIN` without losing a byte, are tested in `codecs/start/android/test_codec.py`.

## 3. Wasm fuel, memory and cross-processor determinism (`mac.jsonl`, `server.jsonl`)

Apple M4 (`aarch64-apple-darwin`, 2 pairs at a time, plus native C++ reference `build/pack` and `build/unpack` checked for identical patch and tree SHA-256 on every pair; beside other work on 2026-12-28, so the times are longer than on a quiet machine):

| Set | Pairs | MiB | Patches, bytes | Job | Fuel / MiB, B | Fuel, B | Largest, B | Guest mem, MiB | Process, MiB | Run, s | CPU, s | Native CPU, s | Compile median, s | Largest, s |
|---|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `study` | 16 | 517 | 17,261,849 | pack | 1.09 | 561.5 | 183.2 | 410.5 | 383.1 | 55.9 | 54.2 | 30.3 | 0.30 | 0.56 |
| `study` | 16 | 517 | 17,261,849 | unpack | 0.09 | 45.7 | 9.1 | 108.2 | 131.9 | 8.7 | 8.2 | 2.5 | 0.22 | 0.38 |
| `fresh` | 20 | 374 | 10,672,075 | pack | 1.57 | 587.4 | 170.7 | 230.1 | 256.0 | 54.0 | 52.6 | 28.2 | 0.31 | 0.39 |
| `fresh` | 20 | 374 | 10,672,075 | unpack | 0.11 | 41.3 | 14.4 | 112.1 | 135.9 | 8.8 | 8.2 | 2.1 | 0.24 | 0.36 |
| `all` | 36 | 891 | 27,933,924 | pack | 1.29 | 1,148.9 | 183.2 | 410.5 | 383.1 | 109.9 | 106.8 | 58.5 | 0.31 | 0.56 |
| `all` | 36 | 891 | 27,933,924 | unpack | 0.10 | 87.0 | 14.4 | 112.1 | 135.9 | 17.5 | 16.4 | 4.6 | 0.23 | 0.38 |

Debian 13 server (`x86_64-unknown-linux-musl`, Intel Xeon Platinum 8255C, 1 pair at a time under `flock`, `nice -n 19` and `ionice -c3`), on 2026-12-28:

| Set | Pairs | MiB | Patches, bytes | Job | Fuel / MiB, B | Fuel, B | Largest, B | Guest mem, MiB | Process, MiB | Run, s | CPU, s | Compile median, s | Largest, s |
|---|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `study` | 16 | 517 | 17,261,849 | pack | 1.09 | 561.5 | 183.2 | 410.5 | 399.6 | 100.0 | 99.6 | 0.67 | 0.69 |
| `study` | 16 | 517 | 17,261,849 | unpack | 0.09 | 45.7 | 9.1 | 108.2 | 126.6 | 16.9 | 16.8 | 0.50 | 0.54 |
| `fresh` | 20 | 374 | 10,672,075 | pack | 1.57 | 587.4 | 170.7 | 230.1 | 249.3 | 101.0 | 100.8 | 0.67 | 0.69 |
| `fresh` | 20 | 374 | 10,672,075 | unpack | 0.11 | 41.3 | 14.4 | 112.1 | 130.6 | 17.2 | 17.1 | 0.50 | 0.55 |
| `all` | 36 | 891 | 27,933,924 | pack | 1.29 | 1,148.9 | 183.2 | 410.5 | 399.6 | 201.1 | 200.4 | 0.67 | 0.69 |
| `all` | 36 | 891 | 27,933,924 | unpack | 0.10 | 87.0 | 14.4 | 112.1 | 130.6 | 34.1 | 33.9 | 0.50 | 0.55 |

- **Equal bytes, fuel and guest memory:** `python3 research/wasm-cost/android/measure.py table research/wasm-cost/android/mac.jsonl research/wasm-cost/android/server.jsonl` compares all 36 pairs across both processor types: `0` differences in output hash, Wasm fuel or guest memory. The repairs of 2026-12-28 cost at most `107` millionths more fuel for packing and `452` for unpacking on one pair, and the patches are the same as before them.
- **Headroom under `rules.toml`:** peak packer fuel is `183.2` billion (against `> 800` billion allowed), peak unpacker fuel is `14.36` billion on the 99 MiB `dev.theolm.wwc` pair (`55.83` billion allowed) and `9.07` billion on the 81 MiB `net.yukh.currency` pair (`49.17` billion allowed), and peak guest memory is `410.5` MiB for packing and `112.1` MiB for unpacking (`1,024` MiB allowed). On the 16 study pairs, packing burns `561.5` billion fuel (`100.0` s on the server) against `1,615.3` billion (`254.9` s) for `codecs/start/native`.

## 4. Baseline comparison on 16 study pairs and 20 untuned fresh pairs (`baselines.jsonl`)

Charged task costs include the 1% zstd-19 unpacker share for Wasm bundles (`+604` B for `android_start`, `+989` B for `native_start`, `+127` B for `hdiff_wasm_fallback`) and `0` B for raw native CLI tools (`hdiffz -SD -c-lzma2-9-64m`, `bsdiff`, `zstd --patch-from`):

| Set | Pairs | `android_start` (+604 B) | `native_start` (+989 B) | `hdiff_wasm` (+127 B) | `hdiffz` (raw) | `bsdiff` (raw) | `zstd --patch-from` (raw) | gmean `android / native` | gmean `android / hdiffz` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `study` | 16 | **17,271,513** | 23,830,896 | 23,065,862 | 22,446,651 | 30,992,738 | 30,036,435 | **0.464** (+53.6% saved, 16/16) | **0.501** (+49.9% saved, 16/16) |
| `fresh` (untuned) | 20 | **10,684,155** | 17,109,920 | 16,411,668 | 16,066,677 | 22,535,292 | 23,621,448 | **0.367** (+63.3% saved, 18/20) | **0.464** (+53.6% saved, 18/20) |
| `all` | 36 | **27,955,668** | 40,940,816 | 39,477,530 | 38,513,328 | 53,528,030 | 53,657,883 | **0.407** (+59.3% saved, 34/36) | **0.480** (+52.0% saved, 34/36) |

F-Droid marks `io.github.herrerad85.tallybook` as `NonFreeAssets` (list of 2026-12-26), so this study pair could not be a task today (D131).

Per-pair charged cost in bytes:

| Pair | New tree, B | `android_start` | `native_start` | `hdiff_wasm` | `hdiffz` (raw) | `bsdiff` (raw) | `zstd` (raw) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `study/ar.kevinroberts.nicotind.tv` | 5,781,859 | 176,393 | 295,357 | 278,759 | 270,942 | 365,156 | 372,466 |
| `study/com.atharok.barcodescanner` | 10,334,552 | 1,186,519 | 1,427,900 | 1,407,204 | 1,376,543 | 1,866,785 | 1,766,278 |
| `study/com.berdik.letmedowngrade` | 2,062,030 | 139,963 | 256,485 | 255,058 | 248,207 | 305,679 | 364,814 |
| `study/com.daemon.ssh` | 8,751,687 | 1,405,415 | 2,590,916 | 1,814,816 | 1,794,449 | 2,604,829 | 2,079,584 |
| `study/com.deepanjanxyz.notepad` | 5,904,393 | 1,363,536 | 1,514,111 | 1,487,016 | 1,451,648 | 1,962,380 | 1,619,398 |
| `study/com.javimetallab.morselightcrypt` | 3,495,981 | 208,710 | 431,524 | 438,739 | 409,965 | 565,553 | 637,942 |
| `study/com.monstera.harbor` | 2,929,121 | 317,239 | 410,526 | 427,475 | 408,821 | 509,624 | 616,552 |
| `study/com.nkls.nekovideo` | 32,640,802 | 9,823,920 | 9,963,579 | 10,099,532 | 9,920,872 | 13,857,432 | 11,457,343 |
| `study/com.secninjaz.octolab` | 23,388,973 | 269,307 | 1,637,258 | 1,638,908 | 1,559,216 | 2,256,876 | 2,898,886 |
| `study/com.smartpack.packagemanager` | 4,236,774 | 198,015 | 285,020 | 279,503 | 269,822 | 353,203 | 435,108 |
| `study/fr.neamar.kiss` | 4,317,349 | 33,342 | 136,015 | 136,175 | 126,596 | 157,419 | 249,115 |
| `study/io.github.herrerad85.tallybook` | 30,372,254 | 378,691 | 2,351,641 | 2,326,496 | 2,211,931 | 3,243,134 | 3,702,387 |
| `study/io.github.yazanj082.momiji` | 15,990,332 | 31,720 | 160,816 | 139,319 | 135,536 | 182,505 | 267,223 |
| `study/me.timeto.app` | 9,298,125 | 1,657,314 | 1,769,368 | 1,776,276 | 1,727,538 | 2,032,775 | 2,231,410 |
| `study/net.yukh.currency` | 42,432,734 | 78,129 | 596,571 | 557,368 | 530,969 | 726,940 | 1,321,025 |
| `study/player.efis.pfd.ink` | 66,803,508 | 3,300 | 3,809 | 3,218 | 3,596 | 2,448 | 16,904 |
| `fresh/app.hexodus.ios` | 3,403,369 | 13,119 | 12,963 | 7,015 | 6,780 | 10,311 | 6,318 |
| `fresh/com.briankhuu.nfcmessageboard` | 2,068,562 | 6,764 | 132,102 | 93,546 | 88,742 | 140,588 | 191,734 |
| `fresh/com.example.booklistingapk` | 4,882,481 | 11,807 | 6,885 | 666 | 518 | 768 | 1,300 |
| `fresh/com.fearmikey.garage` | 10,562,856 | 1,533,912 | 1,663,522 | 1,651,676 | 1,620,371 | 2,180,099 | 2,109,561 |
| `fresh/com.firebirdberlin.nightdream.noGms` | 7,952,708 | 465,204 | 638,544 | 658,751 | 636,802 | 813,904 | 1,007,926 |
| `fresh/com.github.niqdev.ipcam` | 3,730,877 | 462,937 | 668,454 | 663,571 | 649,048 | 969,675 | 813,195 |
| `fresh/com.markusborg.test` | 5,238,012 | 278,756 | 359,571 | 349,371 | 345,406 | 508,806 | 450,772 |
| `fresh/com.monuk7735.nope.remote` | 7,460,978 | 78,555 | 496,598 | 560,583 | 478,165 | 646,547 | 863,050 |
| `fresh/com.yacgroup.yacguide` | 3,946,432 | 162,950 | 353,741 | 346,559 | 331,485 | 470,009 | 550,992 |
| `fresh/de.theiling.neatlauncher` | 3,545,205 | 15,806 | 100,131 | 102,595 | 101,175 | 96,617 | 238,386 |
| `fresh/dev.theolm.wwc` | 52,867,959 | 3,388,843 | 5,952,932 | 5,264,116 | 5,200,550 | 7,913,290 | 7,466,405 |
| `fresh/eu.tilk.cdlcplayer` | 10,155,842 | 25,883 | 234,030 | 160,375 | 156,665 | 245,339 | 403,262 |
| `fresh/eu.veldsoft.fish.rings` | 10,790,689 | 435,740 | 1,125,192 | 1,187,480 | 1,132,972 | 1,558,186 | 1,511,315 |
| `fresh/io.github.pic38.veilleuse` | 10,754,388 | 70,683 | 729,187 | 749,176 | 766,287 | 1,003,034 | 1,377,108 |
| `fresh/io.github.r0x4nk.nexnote` | 6,923,244 | 797,812 | 855,786 | 865,096 | 841,470 | 1,112,947 | 1,211,250 |
| `fresh/org.c_base.c_beam` | 12,390,653 | 35,098 | 367,788 | 375,775 | 342,238 | 373,687 | 929,430 |
| `fresh/org.emunix.insteadlauncher` | 28,286,478 | 2,148,112 | 2,355,952 | 2,366,632 | 2,386,091 | 3,077,763 | 3,264,534 |
| `fresh/org.projectmaxs.module.nfc` | 145,069 | 2,469 | 13,141 | 11,586 | 11,231 | 12,954 | 19,588 |
| `fresh/org.sorz.lab.tinykeepass` | 4,143,504 | 710,402 | 807,546 | 759,544 | 752,897 | 1,092,618 | 808,746 |
| `fresh/org.supersane.wgcontrol` | 3,571,764 | 39,303 | 235,855 | 237,555 | 217,784 | 308,150 | 396,576 |

Note on the two tiny fresh outliers (`app.hexodus.ios` and `com.example.booklistingapk`): in `com.example.booklistingapk` (`old_bytes == new_bytes == 4,882,481`), content moved across distinct resource paths where `HDiffPatch`'s single concatenated tree stream finds cross-file byte matches without per-stream headers (`666` B vs `11,807` B). Across all 20 untuned fresh pairs, `codecs/start/android` wins 18 of 20 and saves 53.6% geometric mean over raw `hdiffz` (`10.68` MB vs `16.07` MB).

## 5. Sanitizer fuzzing (`fuzz.py`)

`fuzz.py` mutates both compressed and uncompressed DEX+ELF+APK patches (`apk_update` in `codecs/start/android/test_codec.py`) and feeds them to a native unpacker compiled with `-fsanitize=address,undefined -fno-sanitize-recover=undefined`:

| Seed | Runs | Codec error (`1`) | Another tree (`0`, `X_HASH`) | Same tree | 1 GiB cap (`oom_refused`, `X_MEMORY`) | Memory or UB fault |
|---:|---:|---:|---:|---:|---:|---:|
| 11 | 2,000 | 1,746 | 225 | 17 | 12 | **0** |
| 12 | 2,000 | 1,723 | 245 | 14 | 18 | **0** |

With `--dex` it damages the DEX files of the update instead: header words, the map, an emptied section, the first words of the sections, and since 2026-12-28 string ids that point at any other place, in the old file, the new one or both. Packer and unpacker, both with the sanitizers, must give the damaged tree back byte for byte. Seed 21 did so in all 2,000 runs, and seed 22 with the string ids in all 2,000. The sources before the repairs of 2026-12-27 failed in 22 of 400 runs: 13 gave other bytes without an error and 9 patches were refused by the unpacker. Another fuzzer, which moves words anywhere in the DEX files and shares strings between the parts of a container, failed in 120 of 700 runs before the repairs of 2026-12-28 and in none after them.

## 6. Run it again

```sh
make -C codecs/start/android
uv run --locked python research/wasm-cost/android/dex_exactness.py summary research/wasm-cost/android/dex_corpus.jsonl
uv run --locked python research/wasm-cost/android/fuzz.py WORK 11 2000
uv run --locked python research/wasm-cost/android/fuzz.py WORK 22 2000 --dex
python3 research/wasm-cost/android/measure.py run RUNNER codecs/start/android/build WORK research/wasm-cost/android/mac.jsonl STUDY_LAB FRESH_LAB --at-once 2
python3 research/wasm-cost/android/measure.py table research/wasm-cost/android/mac.jsonl research/wasm-cost/android/server.jsonl --baselines research/wasm-cost/android/baselines.jsonl
```
