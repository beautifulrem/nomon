# Tools and reading

**Reader:** a miner or researcher who wants to know what exists. **Questions:** which tools make patches, what can I learn from each, and what should I read first? **Owner:** Nomon maintainers. **Source:** `codecs/start/native/README.md`, `research/domain-study/tools.py`, `research/size/`. **Review:** 2027-01-17.

Which release we compare with, and its result, stands on the page of the [baselines](../reference/baselines.md). This page says what each tool teaches.

## General

| Tool | Idea | Measured by us? |
|---|---|---|
| [zstd `--patch-from`](https://github.com/facebook/zstd/wiki/Zstandard-as-a-patching-engine) | The old file is a dictionary. Very fast | yes |
| [xdelta3](https://github.com/jmacd/xdelta) | Exact copies within a window | yes |
| [bsdiff](https://www.daemonology.net/bsdiff/) | Matches that tolerate wrong bytes, with their differences | yes |
| [HDiffPatch](https://github.com/sisong/HDiffPatch) | The same for whole folders, with bounded memory | yes, our strongest general tool |

## For programs and packages

| Tool | Idea | Measured by us? |
|---|---|---|
| [Zucchini](https://chromium.googlesource.com/chromium/src/+/main/components/zucchini/README.md) | References of a program are corrected apart from its bytes. Knows DEX too | on one update. It beat our start line there |
| [Courgette](https://www.chromium.org/developers/design-documents/software-updates-courgette/) | Its ancestor: take the program apart, name the addresses | no |
| [archive-patcher](https://github.com/google/archive-patcher) | Unpack ZIP entries and compress them again exactly | no |
| [presage](https://github.com/wjordan/presage) | Models compiler and linker to predict the new build, and sends what was predicted wrong | on one update |
| [debdelta](https://debdelta.debian.net/html/) | Opens Debian packages and gives their parts to xdelta or bsdiff | no |

## For AI weights

| Tool | Idea | Measured by us? |
|---|---|---|
| [BitX](https://www.usenix.org/system/files/nsdi26-wang-zirui.pdf) | XOR with the parent, two streams of bytes, then a general coder | on one update, and our own version of the idea |
| [ULPack](https://arxiv.org/abs/2610.14184) | Differences in the order of the numbers, coded by what the old exponent makes likely | our own version of the idea |
| [cmx](https://github.com/scaleapi/cmx) | Fits its own model to each file. With a parent it codes ordered differences too, and it is fast | on a few pairs |
| [wdelta](https://pypi.org/project/wdelta) | Ordered differences and a table coder that looks at the old exponent | on one update |
| [TensorDex](https://github.com/ds2-lab/TensorDex) | Finds the best parent for each tensor in a whole collection | no |

*On one update* means a single pair of files, on 2026-12-28: one Debian package of a program, or 8 MiB of one model. That shows how a tool behaves and gives no order of the tools. *No* means: we do not know whether a record here would beat it.

## Read first

1. Colin Percival, [*Naive Differences of Executable Code*](http://www.daemonology.net/papers/bsdiff.pdf), the paper behind bsdiff. Short, and the idea still holds.
2. The design page of Courgette, linked above. The best explanation of why addresses matter.
3. The README of Zucchini, linked above, on how references are found and matched.
4. The README of [our start line for native software](../../codecs/start/native/README.md): what it takes from each of them, and where it stops.
