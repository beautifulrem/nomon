# Quickstart

**Reader:** a developer with 15 minutes. **Questions:** can I get a real score without a wallet, what happens if one byte of a patch flips, and what comes next? **Owner:** Nomon maintainers. **Source:** `runner/`, `codecs/template/`, `tests/recorded/`. **Review:** 2027-01-17.

Score a sample codec on three recorded updates. Building it for the first time downloads tools and locked dependencies. Scoring the local files needs no network, wallet or tokens.

## 1. Requirements

- On Debian or Ubuntu with systemd, review [the jail setup script](../deploy/jail/setup.sh) and run `sudo deploy/jail/setup.sh` once. It installs bubblewrap and configures subordinate IDs for your user.
- On macOS the sample below uses only the Wasm runner. Use this path only for code you have reviewed. Linux runs it inside the OS jail as well.
- Install Git, rustup and uv. Run the commands below in the root of a fresh clone. The Rust version and Wasm target are in `rust-toolchain.toml`. The Python dependencies and their hashes are in `uv.lock`.

## 2. Build the runner and start-line modules

Install the Python package and build the runner. Record its hash for this machine. The weights start line provides the decoder used by the offline demo.

<!-- test: deploy/check.sh::check_rust -->
```sh
uv sync --locked
cargo build --release --locked --manifest-path runner/Cargo.toml
shasum -a 256 runner/target/release/nomon-runner
cargo build --release --locked --manifest-path codecs/Cargo.toml -p weights --target wasm32-unknown-unknown
shasum -a 256 codecs/target/wasm32-unknown-unknown/release/weights-pack.wasm codecs/target/wasm32-unknown-unknown/release/weights-unpack.wasm
```

Expected SHA-256 digests (`codecs/start/weights/MODULES.sha256`):

```text
5f4a0801dd16657455d9cb3150dd4906b672b797786210684dde707e474cf614  pack.wasm
6dc148cfc9d73e7905384023d2fc9b29c09682be080598f1939abecad08115eb  unpack.wasm
```

## 3. Score the sample on three updates

Build the [sample](../codecs/template) and run it on [three Debian updates](../tests/recorded/README.md#debian-updates-for-the-quickstart) in order. The sample address is public development data. The `--dirty` option packages the files on disk for a local trial. No key is opened and nothing is submitted.

<!-- test: tests/test_first_texts.py::test_s3_quickstart_commands_run -->
```sh
uv run --locked python -m nomon.bundle codecs/template n 5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY --dirty
option=
if [ "$(uname)" = Darwin ]; then option=--without-jail; fi
for name in atty getch process-alive; do
  uv run --locked nomon score codecs/target/bundle/template tests/recorded/debian/librust-"$name"-dev_*_arm64.deb $option
done
```

These are the three scores on macOS arm64. Times vary. The last line of each Linux score names bubblewrap.

```text
cost    873 bytes: 841 of the patch, 32 for the unpacker
trees   16,961 bytes to 16,569 bytes, domain native
pack    0.00 s, 3.1 MiB of memory at most, 3,899,311 fuel
unpack  0.00 s, 3.1 MiB of memory at most, 3,203,972 fuel
result  1be5530e42f42477396458ebc3add6412b49a1358fe5ed66f193911242e143b3, the new tree byte for byte
jail    none: only the runner keeps the codec from files, network and clock
cost    508 bytes: 476 of the patch, 32 for the unpacker
trees   6,306 bytes to 6,257 bytes, domain native
pack    0.00 s, 3.1 MiB of memory at most, 3,027,116 fuel
unpack  0.00 s, 3.1 MiB of memory at most, 2,715,513 fuel
result  2154a593d50023f64c1a3bba740b2e5ecf6dcf0e87fe400cfeac4e9e91b1f0bb, the new tree byte for byte
jail    none: only the runner keeps the codec from files, network and clock
cost    630 bytes: 598 of the patch, 32 for the unpacker
trees   13,768 bytes to 12,574 bytes, domain native
pack    0.00 s, 3.1 MiB of memory at most, 3,462,386 fuel
unpack  0.00 s, 3.1 MiB of memory at most, 2,946,889 fuel
result  cd9b58295425c97881b1aad2832a2477365d50ac52a516d4fc63f94f63263d53, the new tree byte for byte
jail    none: only the runner keeps the codec from files, network and clock
```

Pass `--json` for the canonical `score` object defined in [the formats specification](formats.md). These local examples cannot earn credit.

## 4. Flip one byte of a patch and see `X_HASH`

When a changed patch restores the wrong bytes, the runner returns `X_HASH` and `spec/cost.py` sets `cost` to `None`. [Build the site](../website/README.md), open `website/dist/try.html` and select **Flip byte**. To see the same check in the runner, run this test.

<!-- run -->
```sh
uv run --locked pytest -q tests/test_first_texts.py::test_s3_quickstart_commands_run
```

## 5. Change one line of the sample codec and compare

In a disposable clone, change `const BLOCK: usize = 16;` to `const BLOCK: usize = 32;` in `codecs/template/src/lib.rs`. Repeat step 3. Compare patch size, pack and unpack fuel, memory and final hash on each update. The hash must stay the same.

## 6. Next

- Read [how a round works](concepts/round.md) and [scoring explained](concepts/scoring.md).
- Read [what works today](status.md) and [what is not proven](open.md).
- [Build a codec](mine/build-a-codec.md) of your own, and [submit it](mine/submit.md).
- [Recompute a result](validate/recompute.md) without trusting us.
