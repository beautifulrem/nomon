# Build a codec

**Reader:** a programmer with a first idea. **Questions:** how do I get from the sample to a codec of my own, and what makes a good first change? **Owner:** Nomon maintainers. **Source:** `codecs/template/`, `codecs/guest/`. **Review:** 2027-01-17.

Every command runs in the root of a clone of your fork, unless a line says otherwise. You need Git, [rustup](https://rustup.rs) and [uv](https://docs.astral.sh/uv/). No wallet. If your uv comes from mise, run `mise trust` in the clone first.

## 1. Copy the sample

<!-- test: tests/test_bundle.py::test_a_copy_of_the_sample_is_a_codec_of_its_own -->
```sh
cp -r codecs/template codecs/mine
perl -pi -e 's/\btemplate\b/mine/g' codecs/mine/Cargo.toml codecs/mine/src/bin/*.rs codecs/mine/tests/*.rs
```

The name may have letters, digits and `_`. The `README.md` of the copy is still the one of the sample, so write your own.

## 2. Read it

`lib.rs` of your copy is the whole codec. It copies blocks that the old version already has, and codes every other byte with the old byte at its place as a hint. `nomon_guest`, the library beside it, has the functions of the host, a reader for the [tree](../formats.md#4-tree-stream), and the coder.

## 3. Change one thing

Good first changes, from small to large:

- Look for copies at more places, or shorter ones.
- Give the coder a better hint: the last bytes, the place in a four-byte word, the kind of file.
- For AI weights, read the bytes as numbers. `codecs/start/weights` shows how much that brings.
- For programs, undo what moved: addresses and branches. `codecs/start/native` shows how.

## 4. Test it

<!-- test: tests/test_bundle.py::test_a_copy_of_the_sample_is_a_codec_of_its_own -->
```sh
(cd codecs && cargo test -p mine)
```

The tests damage patches on purpose. Whatever a patch contains, the unpacker has to end.

## 5. Make the bundle

Commit your work first, with `codecs/Cargo.lock`, which now lists your codec. The manifest names the commit, so the command refuses what is not committed.

<!-- test: tests/test_bundle.py::test_the_sample_becomes_a_bundle -->
```sh
uv run --locked python -m nomon.bundle codecs/mine n 5YourHotkey
```

Put your own address in place of `5YourHotkey`. The letters name the domains: `a` Android, `n` native, `w` weights, or several, such as `nw`. The result is a folder with `pack.wasm`, `unpack.wasm`, `LICENSE` and `manifest.json`. `--dirty` at the end makes a bundle for a trial.

**A real entry needs a public source.** The manifest takes its address from the remote `origin` of your clone. If that is no public `https://` address, the command says `For a trial only`, and the bundle cannot win. So push the commit to your public fork before you make the bundle that you submit.

The licence comes from `license` in the `Cargo.toml` of your copy, and its text from the nearest file `LICENSE`. The sample has Apache-2.0. [Rules for miners](rules.md) names the others.

Next: [test it in the sandbox](test-locally.md).

## The same bytes for everybody

A winner has to show that the source gives the two modules. `build` in the manifest has the image with its digest, and the command to run in it. Build twice in two folders and compare the hashes before you enter. Rust code of ours gave the same hashes in clean containers (study (`research/score/`)).

## In another language

Any compiler that makes WebAssembly will do. The module exports `memory` and `nomon_run` and imports only the [five functions](../spec/codec-interface.md). The start line for native software is C++.
