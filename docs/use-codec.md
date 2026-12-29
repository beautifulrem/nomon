# Use a winning codec

**Reader:** engineers who put a codec into another program or subnet. **Questions:** how do I pack and unpack a whole model, how do I check it and fall back to the full file, and what are the licence, speed and limits? **Owner:** Nomon maintainers. **Source:** `nomon/patch.py`, [`tests/test_patch.py`](../tests/test_patch.py). **Review:** 2027-03-26.

Checked on 2026-12-27 with version 1 of `rules.toml`, `nomon-runner` 0.1.0 and Wasmtime 48.0.12 LTS.

## What `nomon-patch` does

A codec bundle on Nomon handles one piece of at most 8 MiB (`sample_bytes` in `rules.toml`). `nomon-patch` (`nomon/patch.py`) applies a frozen Wasm codec to whole files and sharded `.safetensors` model folders using the `NOMONPT1` patch format (`docs/formats.md`, section 10):

- Matches tensors by name and shape across shards, tensor order, and optional `model.` prefixes.
- Reads safetensors headers of up to 8 MiB. A file with a larger or a broken header is packed as plain bytes.
- Splits tensors into independent pieces of at most 8 MiB and runs them in parallel through `nomon-runner batch`.
- Never emits a piece larger than the raw bytes: unchanged pieces use `copy` (0 payload bytes), and pieces that do not shrink use `stored`.
- Runs offline with no network, key, or account.
- Validates all paths, parent SHA-256 hashes, range bounds, payload lengths, output cap (64 GiB default), and free disk space before writing anything.
- Renames output files into place only after every file's SHA-256 matches the patch header.

## Licence and support

- **Licence:** Apache-2.0 for both `nomon-patch` (`nomon/patch.py`), `nomon-runner`, and the start-line weights codec (`codecs/start/weights`). Winning miner bundles on Nomon carry an SPDX licence from `list.licences` in `rules.toml`, which all permit mirroring and redistribution.
- **Support:** Pin `nomon-runner`, `pack.wasm`, and `unpack.wasm` by SHA-256. Report bugs through the repository issue tracker and security issues through `SECURITY.md`. Every release reads every `NOMONPT1` v1 patch created by earlier releases. A supported release is a contract outside the chain.

## Command line

Use a source checkout with its `rules.toml`, because a standalone wheel lacks that file. With [rustup](https://rustup.rs/) and uv, build the runner, the start-line codec and the environment for both commands and the Python example:

<!-- not run: CI builds the runner and the codecs in jobs of its own -->
```sh
cargo build --release --locked --manifest-path runner/Cargo.toml
cargo build --release --locked --manifest-path codecs/Cargo.toml -p weights --target wasm32-unknown-unknown
uv sync --locked
```

Both are found where they were built. For another codec, set `NOMON_CODEC` to the directory with its `pack.wasm` and `unpack.wasm`, and `NOMON_RUNNER` to a runner in another place.

Choose a new path for `PATCH`. Packing refuses to overwrite an existing file. Restore to a new path or an empty directory.

<!-- test: tests/test_patch.py::test_single_file_pack_and_unpack_python_and_cli -->
```sh
nomon-patch pack   OLD NEW PATCH
nomon-patch unpack OLD PATCH NEW
```

Optional flags:

- `--old PATH`: pass up to five extra old model folders or files (`root` 1 to 5 in `NOMONPT1`).
- `--codec PATH`: path to a codec bundle folder (containing `pack.wasm` and `unpack.wasm`) or a `.wasm` file.
- `--runner PATH`: path to `nomon-runner` (or set `NOMON_RUNNER`).
- `--workers N`: number of `nomon-runner batch` processes.
- `--max-output BYTES` (`unpack` only): maximum total restored bytes (default 64 GiB).
- `--timeout SECONDS`: wall-clock deadline; stops workers and removes staged files if exceeded.

## Python API

```python
from nomon.patch import PatchError, pack, unpack

pack("Qwen3.5-4B", "mini-decision-v1", "update.npt", workers=4)
unpack("Qwen3.5-4B", "update.npt", "restored-model", workers=4)
```

Both `pack` and `unpack` accept `extra_old=()`, `codec=None`, `runner=None`, `workers=None`, `timeout_seconds=None` and `guard=None`. The decoder also accepts `max_output_bytes=64 << 30`. The optional guard takes no arguments. It runs on the caller's thread after each piece and before publication. With one worker it can stop the next piece by raising an exception. The exception reaches the caller after cleanup.

Both functions raise `PatchError` on invalid input, a parent mismatch, a damaged patch, a hostile header, timeout or a full disk. The subclass `PayloadError` identifies deterministic codec refusals and restored data that fails a size, type or digest check. A missing parent or a host failure cannot by itself establish that a damaged patch was detected.

## Security boundary and fallback to the full file

**A clean exit from `nomon-patch unpack` proves that the patch is undamaged and consistent with its own header, not that the model is authentic.** Whoever created the patch wrote its header hashes. Your program must compare the restored model against its own expected hash (for example, a commitment on chain or a manifest from your server).

If `nomon-patch unpack` exits non-zero (or raises `PatchError`) or your own hash check fails, discard the result and fall back to fetching the full model file as you do today.

### Example: restore an SN127 submission and verify its chain hash

This example takes a parent directory, a patch, a fresh output directory and the expected SN127 body hash from the chain. It reads one tensor at a time on a little-endian machine. It assumes a valid checkpoint with finite `BF16` or `F32` values and unique names. It rounds `F32` to `BF16` with ties to even. Check the file hashes separately because SN127 leaves out some tensors.

```python
import array, hashlib, json, os, pathlib, sys
from nomon.patch import unpack

unpack(sys.argv[1], sys.argv[2], out := pathlib.Path(sys.argv[3]), workers=1)
expected, tensors, h = sys.argv[4], {}, hashlib.sha256()
for p in sorted(out.glob("*.safetensors")):
    with p.open("rb") as f:
        n = int.from_bytes(f.read(8), "little")
        for key, t in json.loads(f.read(n)).items():
            if (name := key.removeprefix("model.")).startswith(("language_model.", "visual.")):
                tensors[name] = p, 8 + n, t
for name, (p, base, t) in sorted(tensors.items()):
    lo, hi = t["data_offsets"]
    with p.open("rb") as f:
        raw = os.pread(f.fileno(), hi - lo, base + lo)
    h.update(f"{name}\0{','.join(map(str, t['shape']))}\0".encode())
    if t["dtype"] == "F32":
        raw = array.array("H", ((u + 0x7FFF + (u >> 16 & 1)) >> 16 & 65535 for u in memoryview(raw).cast("I")))
    h.update(raw)
sys.exit(None if h.hexdigest() == expected else "SN127 body hash mismatch")
```

Run the example as a separate process. On any nonzero exit, discard its output and download the full model.

## Measured size and speed

Measured with the frozen start-line weights codec (`codecs/start/weights`, `pack.wasm` 13,487 bytes, `unpack.wasm` 12,412 bytes) and `nomon-runner batch` (Wasmtime 48.0.12). The [scripts and results](../research/nomon-patch/README.md) are public.

| Pair | Full size | Patch | Share | Machine | Pack | Unpack | Peak RSS |
|---|---:|---:|---:|---|---:|---:|---:|
| SN127 `d3-lite` (`JoshMe1/zils-lite-r8`, 1 file) | 1.71 GB | 547.5 MB | 32.1% | arm64 macOS (1 worker) | 150.0 s | 105.8 s including body check | — |
| SN127 `d3-lite` X16 median (20 models, parent only) | 1.71 GB | 510.5 MB | 27.9% total | arm64 macOS (3 workers) | 56.3 s | 27.7 s | — |
| SN127 `d3-lite` X16 median (20 models, parent + last 5) | 1.71 GB | 171.7 MB | 13.5% total | arm64 macOS (3 workers) | 43.9 s | 24.5 s | — |
| SN127 `d3-mini` (`wenxingwang/mini-decision-v1`, 2 shards) | 9.08 GB | 2.25 GB | 24.8% | arm64 macOS (3 workers) | 225.1 s | 112.5 s | 194 MiB |
| SN127 `d3-mini` (`wenxingwang/mini-decision-v1`, 2 shards) | 9.08 GB | 2.25 GB | 24.8% | x86-64 Linux (1 worker) | 1721.9 s | 716.1 s | 76 MiB |

- **Cross-architecture equality:** Both arm64 macOS and x86-64 Linux produced the exact same 2,247,683,270-byte `NOMONPT1` patch (`sha256` `1cbaf783fa22f281ba60d67b74be178436b14b1d9b4acfd7883780d9930bac5e`) and restored all 8 files of `wenxingwang/mini-decision-v1` byte-for-byte to SN127 chain hash `1d8d0581fe713c8769340339d617cb3a5833e6c2ef4b8d800c8dd335c0a837a4`, across differently named and differently split parent shards (`Qwen/Qwen3.5-4B`).
- **Multiple old versions (`--old`, X16):** Passing up to five recent submissions alongside the declared parent cut median patch size across 20 real SN127 `d3-lite` submissions by 66.4% (510.5 MB to 171.7 MB) and cut median pack time from 56.3 s to 43.9 s, at the cost of keeping up to 10.3 GB of reference models on the receiver (`docs/decisions.md`, D210). Note that a multi-old patch cannot be unpacked if any referenced earlier submission is deleted.
- The 19-line example above restored `JoshMe1/zils-lite-r8` at `438135f7792bcc1ac01be4eb39248e27b526a0cb` on 2026-12-27. Its SN127 body hash was `1bf1c7da6ffddaa03ba8600d9aca38c4bf63039d2bce7e5eaf811bcf61537e4d`. The complete 1,706,027,688-byte file separately matched SHA-256 `b933e81d8c9fee1eafd3ece74bfa345350ba38acca3fb3d4ef2dfe9e4734fdd4`. The CLI memory figures for the sharded runs are peaks across children.
- **When unpacking beats downloading:** With 3 Apple M4 cores unpacking a ~25% patch at 80.7 MB/s (9.08 GB full, 2.25 GB patch, 112.5 s unpack), downloading the patch plus unpacking beats downloading the full model on links up to about 0.5 Gbit/s (~0.49 Gbit/s sequential break-even; faster links need more unpack cores). On 1 to 10 Gbit/s links with few cores, `nomon-patch` saves disk storage (keeping ~3x to 4x more models in the same disk budget) rather than transfer time.
