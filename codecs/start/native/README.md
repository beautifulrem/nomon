# Start line for native software

The first codec for programs, libraries and the packages around them. It is the **start line** of the domain: every entry is measured against the patches it writes. It is our own work, and it is never paid (DOM-05).

It knows ARM64 machine code. When code moves, thousands of addresses in it change, and all of them follow from where the code went. So the patch says where it went and keeps only what that does not explain.

## Build

```sh
make                          # all of the following
make modules                  # fetch what is missing, build pack.wasm, unpack.wasm and LICENSE, check and compare them
make native                   # build/pack OLD NEW PATCH and build/unpack OLD PATCH NEW, from the same source
make test                     # the tests, with the modules in the runner of this repository
make WASI_SDK=/opt/wasi-sdk   # with an SDK that is there already
```

`make modules` needs GNU make, `curl`, `shasum` and Python 3.14, which `uv` brings (`PYTHON=python3` takes another one). `make native` needs a C++ compiler, and `make test` needs `cargo` for the runner. `fetch.sh` has the pinned versions with their hashes: WASI SDK 35, liblzma of xz 5.8.5 and Brotli 1.2.1. The libraries are compiled file by file with the settings of the `Makefile`; their own build scripts never run.

**The modules are the same bytes on every machine.** `MODULES.sha256` holds their hashes, and `make modules` fails if the build gives others. On 2026-12-25 the same hashes came out of a clean clone on macOS on arm64 and in a container with Debian 13 on arm64, and out of the same files without Git on Debian 13 on x86-64. `deploy/check.sh` calls `make`, and CI runs that script on each kind of machine with every change. Nothing else on the machine takes part: the compiler is the pinned one, no path or time gets into a module, and `wasm-opt`, which clang would run if it found one, is off. After a change of the source the comparison fails. If the change is meant, record the new modules with it: `(cd build && shasum -a 256 pack.wasm unpack.wasm) > MODULES.sha256`.

The native programs are the reference. A module must write the same patch as `build/pack` and the same tree as `build/unpack`. `test_codec.py` shows that for small made-up trees, and `research/wasm-cost/native` for the 62 pairs of native software in the domain study and its 16 Android apps, on two kinds of processor. The other 121 pairs of the study belong to other domains and did not run.

## How it works

Old and new tree are streams of files (`docs/formats.md`, section 4). A new file is compared with the old file of the same path. Real trees carry version numbers in their paths, so where no old file has the path, the packer looks for the old file that the new one came from: it takes samples of every file at places that the bytes themselves choose, and the old file that shares the most samples with the new one is its origin, if it shares at least an eighth of them.

| New file | What the patch holds |
|---|---|
| Same bytes as its old file | the two paths |
| No old file of this path, and none that is alike | all of it |
| ZIP, and so an Android app | the archive around the entries, and each entry: same, corrected if both are stored without compression, or whole |
| ELF for ARM64 | see below, section by section |
| Anything else | copied pieces of the old file, corrected byte by byte, and new pieces |

For an ELF file the packer first finds out where code and constants went. It compares functions of the same name, then searches for the rest. Names count as the same if only their Rust or LLVM hashes differ. From these moves both sides predict every branch, every address built from two instructions, every pointer that the loader moves, and the tables for exceptions, relocations and symbols. The patch lists where the prediction is wrong.

**A patch** is one zero byte and 26 streams, one for each kind of value, in the order of `src/streams.h`. Every stream is compressed with five settings of LZMA, with Brotli and with a small coder of our own, and the smallest result stays. A stream above 2 MiB gets only the setting of LZMA that does best on sixteen pieces from all over it: on the pairs of the study, trying everything on the whole stream cost five times the work and saved 0.03% of the patch bytes (`research/wasm-cost/native`). If all that is longer than the new tree, **the patch is the new tree itself**: the runner refuses a patch that is longer (`docs/engine.md`, section 4). The unpacker tells the two apart by the first byte, because a tree starts with a path and a path is never empty.

## What keeps the bytes equal

- Integers decide. Only Brotli's cost model uses floating point: it gets its logarithm from `src/log2.c`, and the compiler may not fuse operations.
- The only sort is stable, and nothing depends on the order of a hash table or on an address.
- Sizes fit into 32 bits, or the codec ends.

`test_codec.py` holds the hash of a patch that reaches almost every line of the packer.

## What it takes from others

Read in their sources and papers before this engine was changed for the last time.

| Tool | What this engine takes | Where it differs |
|---|---|---|
| [bsdiff](https://www.daemonology.net/bsdiff/) | The walk over the new bytes that extends a match while more than half of the bytes agree, the three numbers per step (copy and correct, insert, seek), and the bytewise difference that compresses well | Asks an index of hashed keys instead of a suffix array: for a large file that is about 1 byte of memory per old byte, where bsdiff needs 9 to 17; counts in words of 4 bytes inside code; writes the differences as runs; compresses each stream with the best of several coders instead of bzip2. It remembers where long matches end: if the old file holds a block twice, the first time with one other byte, bsdiff compares the whole block again at every step, which takes the square of its length. [Chromium's copy](https://chromium.googlesource.com/chromiumos/third_party/bsdiff/+/refs/heads/master/bsdiff.c) leaves the search after 100 such steps; here the matches, and so the patch, stay the same |
| [Courgette](https://www.chromium.org/developers/design-documents/software-updates-courgette/) | The insight that most changed bytes of a program are addresses which follow from where code went | Courgette takes the program apart, gives every address a label and reorders the labels until two versions look alike. This engine keeps the bytes and predicts each address field from the copy plan |
| [Zucchini](https://chromium.googlesource.com/chromium/src/+/main/components/zucchini/README.md) | Reading only the instructions that hold a reference, each kind with its own stream of corrections | Zucchini knows Windows and ELF programs for four processors and Android bytecode, and leaves compression to an outer tool. This engine knows ARM64 ELF only, but uses what ELF says beyond the code: names of functions, exception tables, relocations and symbol tables. A stable sort decides every tie, which Zucchini had to repair in 2023 |
| [archive-patcher](https://github.com/google/archive-patcher) | A ZIP archive is patched entry by entry, and unchanged entries cost nothing | archive-patcher unpacks changed entries and compresses them again exactly as before, by trying the settings of zlib. This engine does not: a changed entry that is compressed is stored whole. Apps therefore need a start line of their own |
| [HDiffPatch](https://github.com/sisong/HDiffPatch) | Trees as lists of files, where an unchanged file is one reference | HDiffPatch puts all changed old files into one stream, so a new file finds its content under any name, and it has a mode that works in blocks with bounded memory. This engine pairs each new file with one old file, by path or else by sampled content, and holds both versions of a file in memory |
| [git](https://github.com/git/git/blob/master/diffcore-rename.c) | A file under a new path is paired with the old file that shares the most content with it | git compares every candidate pair by its common pieces and asks for half of the content. This engine samples each file once, at places that a hash of the bytes chooses, and asks for an eighth of the samples: a start that is alike only in part still saves bytes |
| [xdelta3](https://github.com/jmacd/xdelta) | Nothing directly | xdelta3 copies exact pieces within a source window of 64 MiB and so never needs more memory. This engine corrects inexact copies and has no window |
| [zstd `--patch-from`](https://github.com/facebook/zstd/wiki/Zstandard-as-a-patching-engine) | Nothing; it is the general tool to beat | zstd treats the old file as a dictionary and is many times faster. `research/domain-study` has the comparison: on command-line tools the best general tool left patches 63% larger than our engines; on Debian packages, many of which hold no program, it was ahead |

## A patch from a stranger

The unpacker also runs on patches that it did not write, so it trusts no number in them. Every length is checked against what is left of its stream, every copy against the old bytes, and whatever is wrong ends the run. In the runner such a patch ends with a reason code: `X_TRAP` when the unpacker stops itself, `X_MEMORY` or `X_FUEL` when a patch asks for more than a job may use, `X_OUTPUT` when it writes more than the new tree, `X_HASH` when the tree is another one. `test_codec.py` runs crafted patches for each of these.

Inside a module a wrong read can go unseen, so `research/wasm-cost/native/fuzz.py` changes patches at random and gives them to a native unpacker that the compiler built with its address and undefined-behaviour sanitizers. Of 13,000 such patches on 2026-12-25, none made it read or write outside its memory: 10,704 ended with the codec's own error, 2,253 gave another tree, 42 the same tree, and one asked for 2 GiB at once. The native program has no fuel and does not know how large the tree may get, so there a patch can still ask for much time or space. The limits of a job are what stops that.

## Limits

- **A file has one origin.** A new file that was put together from several old ones, or a small file under a new path that shares no sample with an old one, is stored as far as its one origin does not explain it.
- Only 64-bit ARM code is understood. Code for other processors is treated like any other data.
- An entry of an archive that is compressed is stored whole if it changed.
- **Memory grows with the largest file and with what is new.** A changed file needs about 1.8 times the bytes of its old and new version together. Content that matches nothing waits in memory until the end, and LZMA with its dictionary of 64 MiB needs 0.7 GiB beside it. The largest pair of the study, 774 MiB, needs 473 MiB. A program of 123 MiB that is new as a whole still fits, with 921 MiB. Two versions of one file of 512 MiB, or 256 MiB of new content, do not fit into the 1 GiB of a job: the runner ends the packer with `X_MEMORY`, and a task on which the start line fails counts for nobody. `research/wasm-cost/native` has the numbers.

## Files

`pack.cpp` and `unpack.cpp` are the programs, and `pack_*.h` and `unpack_*.h` belong to one of them. The other headers are shared or named after what they do. `host.h` declares the functions of the host, which `native.cpp` replaces for the native programs and `wasm.cpp` completes for the modules. `check_modules.py` refuses a module that imports or exports anything but what `docs/engine.md`, section 2, allows.

## Licences

The codec is under the Apache License 2.0, like the repository. `LICENSE` of a bundle is that text followed by `NOTICES`, which has the texts that the parts below ask for.

| Part | In | Licence | Its text |
|---|---|---|---|
| Our source | both modules | Apache-2.0 | `LICENSE` of the repository |
| bsdiff by Colin Percival: the search loop of `src/match.h` follows it | `pack.wasm` | BSD-2-Clause | `NOTICES` |
| liblzma of XZ Utils 5.8.5 | both | 0BSD | asks for none |
| Brotli 1.2.1 | both | MIT | `NOTICES` |
| musl through wasi-libc: `memchr`, `memcmp`, `strnlen`, and `strlen` in the packer | both | MIT | `NOTICES` |
| wasi-libc of WASI SDK 35: `abort`, `sbrk`, `errno` | both | Apache-2.0 WITH LLVM-exception | asks for none in a compiled program |
| dlmalloc through wasi-libc: the allocator | both | CC0-1.0 | asks for none |
| libc++ of LLVM 23.1.6: containers, strings, algorithms | both | Apache-2.0 WITH LLVM-exception | asks for none in a compiled program |

The list is what the linker really took: its map names `dlmalloc`, the seven functions of the C library above and `string.cpp` of libc++, and nothing of compiler-rt. Every licence is on the list of `rules.toml` or asks for less than those do.
