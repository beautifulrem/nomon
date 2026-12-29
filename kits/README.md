# Starter kits in Rust, C and Zig

Three small codecs that do the same, one in each language. Copy the one whose language you know and make it better. They use no other package and no standard library, and they import only the functions of the module `nomon` (`docs/engine.md`, section 2).

| Folder | Language | Compiler |
|---|---|---|
| [`rust/`](rust/) | Rust with `#![no_std]` | the one in `rust-toolchain.toml` |
| [`c/`](c/) | C without a C library | `zig cc`, which `fetch.sh` downloads |
| [`zig/`](zig/) | Zig without `std` | Zig, which `fetch.sh` downloads |

A kit finds what the old and the new version have in common at the start and at the end, and stores only the middle. So its patches are large. `codecs/template/` is a Rust codec that does more, with a reader for trees and a range coder.

## From a checkout to a score

You need `uv`, `rustup`, a C compiler, which Rust links with, `make`, `curl`, `xz` and `shasum`, which comes with Perl. This builds the runner, the kit and its bundle, and then scores it on a recorded update of a Debian package:

<!-- test: tests/test_kits.py::test_kits_score_identically_on_recorded_deb_and_weights -->
```sh
kits/score.sh rust
kits/score.sh c
kits/score.sh zig
```

On Linux, run `sudo deploy/jail/setup.sh "$(id -un)"` once before. On macOS the runner has no jail of the system, and the result says so. CI runs the three commands on a fresh machine for each language.

`make -C kits/c` and `make -C kits/zig` build the modules alone.

## The patch format of the kits

- `0x00`, then the whole new version.
- `0x01`, then the length of the common start and of the common end as 64-bit little-endian numbers, then the middle.

All three make the same patch from the same two versions. `MODULES.sha256` has the hashes of their modules.

## Your own entry

1. Copy one folder, and `fetch.sh` to the folder above it if the kit is in C or Zig. Your repository also needs `rust-toolchain.toml` if it is in Rust.
2. Keep `LICENSE`, or take another licence from `list.licences` in `rules.toml`. In Rust, change `LICENSE` and `license` in `Cargo.toml` together. In C and Zig, the command below reads the name from the text in `LICENSE`. It knows the usual texts of Apache-2.0, MIT, BSD-2-Clause and BSD-3-Clause, as [spdx.org](https://spdx.org/licenses/) has them. The title and the lines that begin with `Copyright` are yours, and it does not read them: write only years and names there. It refuses any other text.
3. Commit everything, then run `uv run python -m nomon.bundle FOLDER DOMAINS HOTKEY` with your own hotkey.

The manifest names an image and a build command, so that anybody can build your modules again. The command has to work inside that image and nowhere else, so everything that the image lacks has to come with a pinned hash, as `fetch.sh` does for Zig.
