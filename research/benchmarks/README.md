# Three public release pairs

`nomon bench` printed these tables on 2026-12-27 on one Apple M4 with macOS. They measure the **content, container not rebuilt**: each package becomes one stream of its files (`docs/formats.md`, section 4), so the patches do not say how large a delta for the finished container is. The size of the shipped file stands beside the content. Every result was unpacked again and has the SHA-256 of the new content.

The computer had other work to do. So each time is the shortest of 3 runs for snapd and of 5 for the other two, and still longer than on an idle computer. Memory is the largest of these runs. Every run gave the same patch sizes.

Time and memory are those of the whole process, from its start to its end. For our codecs that is the runner, which first compiles the codec. `nomon score` shows less, because it leaves out the compiler and the runner.

None of these projects is a partner or a user of ours, and nobody there was contacted.

Tools: zstd 1.6.0, xdelta3 3.2.2, bsdiff 4.3 with the `bspatch` of macOS 27.2.1, HDiffPatch 5.1.3, unsquashfs 4.7.5. The options are those of `research/domain-study`, and `start:` is our [start line](../../codecs/start/native/README.md), which runs in the runner of a round. HDiffPatch may use 4 threads, all others one. No bundle of a record holder was named, so the row `holder` is empty.

## 1. snapd, revision 28332 to 28572 (amd64)

A pair that [canonical/snapd#16295](https://github.com/canonical/snapd/pull/16295) lists.

- old: <https://api.snapcraft.io/api/v1/snaps/download/PMrrV4ml8uWuEUDBT8dSGnKUYbevVhc4_28332.snap>
- new: <https://api.snapcraft.io/api/v1/snaps/download/PMrrV4ml8uWuEUDBT8dSGnKUYbevVhc4_28572.snap>

| | shipped bytes | SHA-256 of the shipped file | content bytes | links left out |
|---|---:|---|---:|---:|
| old | 34,091,008 | `96524647abf7c9d3158f2cd8b24ba7dbe7882a78f5ee8a996c45fac812731344` | 101,747,002 | 18 |
| new | 34,959,360 | `6fb997288cad912224b336506932c13c59873307a977d3e75ed52f6034bdbfe3` | 105,530,122 | 18 |

```sh
curl -fsSLO -H 'Snap-Device-Series: 16' https://api.snapcraft.io/api/v1/snaps/download/PMrrV4ml8uWuEUDBT8dSGnKUYbevVhc4_28332.snap
curl -fsSLO -H 'Snap-Device-Series: 16' https://api.snapcraft.io/api/v1/snaps/download/PMrrV4ml8uWuEUDBT8dSGnKUYbevVhc4_28572.snap
uv run nomon bench *_28332.snap *_28572.snap
```

| tool | patch bytes | % of new | % of shipped | pack ms | pack MiB | unpack ms | unpack MiB | exact |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| start:native | 13,192,976 | 12.50% | 37.74% | 31,066 | 368.1 | 1,136 | 130.7 | yes |
| holder | - | - | - | - | - | - | - | - |
| zstd_full | 26,246,937 | 24.87% | 75.08% | 2,132 | 169.8 | 83 | 106.6 | yes |
| zstd_patch | 17,980,075 | 17.04% | 51.43% | 2,291 | 401.9 | 76 | 203.7 | yes |
| xdelta3 | 20,560,695 | 19.48% | 58.81% | 12,843 | 699.2 | 943 | 126.3 | yes |
| bsdiff | 18,204,525 | 17.25% | 52.07% | 96,933 | 1,769.2 | 1,326 | 209.4 | yes |
| hdiffz | 11,996,536 | 11.37% | 34.32% | 10,540 | 874.9 | 531 | 40.4 | yes |

- `zstd_full`: `zstd -q -f -T1 -12 --long=27 NEW -o PATCH`
- `zstd_patch`: `zstd -q -f -T1 -12 --long=31 --patch-from=OLD NEW -o PATCH`
- `xdelta3`: `xdelta3 -e -9 -S lzma -f -B 105530122 -s OLD NEW PATCH`
- `bsdiff`: `bsdiff OLD NEW PATCH`
- `hdiffz`: `hdiffz -f -SD -p-4 -m-4 -c-lzma2-9-64m OLD NEW PATCH`

HDiffPatch left the smallest patch. Our start line knows the machine code of 64-bit ARM only and treats this code for x86-64 like any other data. The pull request reports 19 MB for `snap-1-1-xdelta3` and 14 MB for `snap-2-1-hdiffz`. Those deltas give the squashfs image back byte for byte, which is more than these patches do.

## 2. bootc, 1.17.6 to 1.17.7 (source release)

- old: <https://github.com/bootc-dev/bootc/releases/download/v1.17.6/bootc-1.17.6.tar.zstd>
- new: <https://github.com/bootc-dev/bootc/releases/download/v1.17.7/bootc-1.17.7.tar.zstd>

| | shipped bytes | SHA-256 of the shipped file | content bytes | links left out |
|---|---:|---|---:|---:|
| old | 1,324,886 | `f32959757c347ef8042361cae44cef6839856d01851ddead57ee07d1ac58b7f8` | 4,871,848 | 7 |
| new | 1,351,542 | `ccacd98defd93d307e7888638afa7ce7f8089bfe22899745af7ae5d9a831daf5` | 4,969,572 | 7 |

```sh
curl -fsSLO https://github.com/bootc-dev/bootc/releases/download/v1.17.6/bootc-1.17.6.tar.zstd
curl -fsSLO https://github.com/bootc-dev/bootc/releases/download/v1.17.7/bootc-1.17.7.tar.zstd
uv run nomon bench bootc-1.17.6.tar.zstd bootc-1.17.7.tar.zstd
```

| tool | patch bytes | % of new | % of shipped | pack ms | pack MiB | unpack ms | unpack MiB | exact |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| start:native | 51,500 | 1.04% | 3.81% | 944 | 52.8 | 142 | 22.1 | yes |
| holder | - | - | - | - | - | - | - | - |
| zstd_full | 1,040,631 | 20.94% | 77.00% | 1,324 | 94.5 | 7 | 10.2 | yes |
| zstd_patch | 34,795 | 0.70% | 2.57% | 1,395 | 181.4 | 5 | 12.8 | yes |
| xdelta3 | 42,615 | 0.86% | 3.15% | 50 | 81.2 | 12 | 11.8 | yes |
| bsdiff | 49,999 | 1.01% | 3.70% | 671 | 91.8 | 12 | 11.7 | yes |
| hdiffz | 42,429 | 0.85% | 3.14% | 44 | 15.8 | 6 | 8.1 | yes |

- `zstd_full`: `zstd -q -f -T1 -19 --long=27 NEW -o PATCH`
- `zstd_patch`: `zstd -q -f -T1 -19 --long=31 --patch-from=OLD NEW -o PATCH`
- `xdelta3`: `xdelta3 -e -9 -S lzma -f -B 67108864 -s OLD NEW PATCH`
- `bsdiff`: `bsdiff OLD NEW PATCH`
- `hdiffz`: `hdiffz -f -SD -p-4 -m-4 -c-lzma2-9-64m OLD NEW PATCH`

zstd left the smallest patch, on source code, for which our start line was not made.

We wanted to measure layers of the image `quay.io/fedora/fedora-bootc` as well. `nomon bench` refuses two layers of its version 42 with `T_FORMAT`: the names of some hard links have more bytes behind their closing zero byte. Common tar readers stop at that byte. Our format refuses it, because two readers could see two different names. The layers are `sha256:89500aef53bb2f7c5992faefdbdde68a66a30bae0eab02fe707dc1c9317f2112` (bootc) and `sha256:879d9406433d6076aa7961b9dad0a1d5b464ef5c49cc13132b5d3e970d708d76` (rpm-ostree).

## 3. A model that was submitted to SN127, 8 MiB of it

`joamCriff123/zils-lite-l1226a` was on the public list of SN127 (<https://training.zils.ai/v1/network/soup>, pool `d3-lite`, read on 2026-12-26 at 12:22 UTC). Its parent is `Qwen/Qwen3.5-0.8B`. The two files have 1,746,942,600 and 1,706,027,688 bytes, more than one task may hold, so this table is about one slice and not about the model: the 8 MiB from the middle of the BF16 numbers that both share. 96.94% of the numbers in it changed. [sn127_slice.py](sn127_slice.py) fetches these bytes and checks them.

- old: <https://huggingface.co/Qwen/Qwen3.5-0.8B/resolve/2fc06364715b967f1860aea9cf38778875588b17/model.safetensors-00001-of-00001.safetensors>
- new: <https://huggingface.co/joamCriff123/zils-lite-l1226a/resolve/f340f0a7c694d7347b9d3586ae2d92280e3a8069/model-00001-of-00001.safetensors>

| | shipped bytes | SHA-256 of the shipped file | content bytes | links left out |
|---|---:|---|---:|---:|
| old | 8,388,608 | `63b1aedf5704c666a65939669794f345f1632f76caeca365b13428b405f22405` | 8,388,621 | 0 |
| new | 8,388,608 | `0c61c9e08324992bc12a132bd431d64ab54ec12b0ee01377431917b22f395230` | 8,388,621 | 0 |

The sizes and hashes in this table are those of the slices. The full files have the SHA-256 `04b1c301231dd422b8860db31311ab2721511346a32cb1e079c4c4e5f1fe4696` and `cded9422028d58e44a4f33e23411549de7f7f06fe3ca12cb0832dabdaac9bdcf`.

```sh
uv run python research/benchmarks/sn127_slice.py pair
uv run nomon bench pair/old/bf16 pair/new/bf16
```

| tool | patch bytes | % of new | % of shipped | pack ms | pack MiB | unpack ms | unpack MiB | exact |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| start:weights | 3,476,314 | 41.44% | 41.44% | 616 | 47.6 | 343 | 33.6 | yes |
| holder | - | - | - | - | - | - | - | - |
| zstd_full | 6,514,663 | 77.66% | 77.66% | 1,415 | 106.8 | 17 | 13.8 | yes |
| zstd_patch | 6,463,232 | 77.05% | 77.05% | 4,768 | 196.6 | 24 | 21.9 | yes |
| xdelta3 | 6,678,621 | 79.62% | 79.62% | 2,651 | 170.0 | 218 | 33.4 | yes |
| bsdiff | 5,887,236 | 70.18% | 70.18% | 13,936 | 160.3 | 228 | 20.9 | yes |
| hdiffz | 6,051,453 | 72.14% | 72.14% | 1,804 | 164.4 | 186 | 10.4 | yes |

- `zstd_full`: `zstd -q -f -T1 -19 --long=27 NEW -o PATCH`
- `zstd_patch`: `zstd -q -f -T1 -19 --long=31 --patch-from=OLD NEW -o PATCH`
- `xdelta3`: `xdelta3 -e -9 -S lzma -f -B 67108864 -s OLD NEW PATCH`
- `bsdiff`: `bsdiff OLD NEW PATCH`
- `hdiffz`: `hdiffz -f -SD -p-4 -m-4 -c-lzma2-9-64m OLD NEW PATCH`

Our start line left the smallest patch and took 343 ms to unpack it. zstd took 24 ms.
