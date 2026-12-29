# Whole-model `nomon-patch` proof and Experiment X16

Measured on 2026-12-26 with `rules.toml` version 1, `nomon-runner` 0.1.0 (Wasmtime 48.0.12 LTS, fuel table `1d258188b06d60371f3a66e5c481729eb54f574d405b770abd752d027daef178`), and the frozen start-line weights codec (`codecs/start/weights`: `pack.wasm` `5f4a0801dd16657455d9cb3150dd4906b672b797786210684dde707e474cf614`, `unpack.wasm` `6dc148cfc9d73e7905384023d2fc9b29c09682be080598f1939abecad08115eb`).

## 1. Real 9 GB sharded model and cross-architecture proof

`sharded_9g.py` packs and unpacks a real submission to the `d3-mini` pool of SN127 against its declared parent:

- **Parent (`old`):** `Qwen/Qwen3.5-4B` at `851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a` (9,342,907,469 bytes across 14 files, including 2 shards: `model.safetensors-00001-of-00002.safetensors` 5,329,398,688 bytes and `model.safetensors-00002-of-00002.safetensors` 3,990,429,408 bytes).
- **Submission (`new`):** `wenxingwang/mini-decision-v1` at `272a9d139f435ce794d996307f7354c927790fbf` (9,078,691,233 bytes across 8 files, including 2 differently named and differently split shards: `model-00001-of-00002.safetensors` 4,973,332,144 bytes, SHA-256 `7cf76f7c1aee461a008d03a2522aaeeff7c37ebe027dd5e71041a08f1b6a984b`, and `model-00002-of-00002.safetensors` 4,105,283,936 bytes, SHA-256 `a4ba3214b9ea952fae0a50fa93c61164183263ff3887afa2b077e77d7c881398`; on-chain SN127 body hash `1d8d0581fe713c8769340339d617cb3a5833e6c2ef4b8d800c8dd335c0a837a4`).

| Run | Machine | Workers | Patch bytes | Share | Pack | Unpack | Peak child RSS | Patch SHA-256 |
|---|---|---:|---:|---:|---:|---:|---:|---|
| CLI (`sharded_9g_arm64.json`) | arm64 macOS (Apple M4) | 3 | 2,247,683,270 | 24.76% | 225.1 s | 112.5 s | 194.3 MiB | `1cbaf783…9930bac5e` |
| Python (`sharded_9g_arm64.json`) | arm64 macOS (Apple M4) | 3 | 2,247,683,270 | 24.76% | 278.9 s | 117.0 s | — | `1cbaf783…9930bac5e` |
| CLI (`sharded_9g_x86_64.json`) | x86-64 Linux (Debian 13) | 1 | 2,247,683,270 | 24.76% | 1721.9 s | 716.1 s | 75.7 MiB | `1cbaf783…9930bac5e` |

All three runs produced the same 2,247,683,270-byte `NOMONPT1` patch (`1cbaf783fa22f281ba60d67b74be178436b14b1d9b4acfd7883780d9930bac5e`) and restored every file byte for byte, matching the SN127 on-chain body hash. For these runs the memory figure is the peak across CLI children. The current script measures each step separately.

## 2. Experiment X16: one old version or several, for AI weights?

`x16.py` ran on 20 publicly readable submissions to SN127's smallest pool (`d3-lite`, 34,170,115,138 bytes total, recorded by our SN127 recorder in commitment order), comparing:

- **(a)** Declared parent (`Qwen/Qwen3.5-0.8B` at `2fc06364715b967f1860aea9cf38778875588b17`, 1,769,980,465 bytes) only.
- **(b)** Best single old version per piece among the parent and up to the last 5 submissions (`root` 0 to 5 in `NOMONPT1`, chosen by fast strided step-magnitude scoring in `nomon/patch.py`).

| Metric | Option (a): parent only | Option (b): parent + last 5 | Difference |
|---|---:|---:|---:|
| Median patch size (20 models) | 510,529,981.5 B (510.5 MB) | 171,744,280 B (171.7 MB) | **-66.36%** |
| Total patch bytes (34.17 GB total) | 9,549,681,982 B (27.95%) | 4,600,939,211 B (13.46%) | **-51.82%** |
| Median pack time (3 workers, M4) | 56.34 s | 43.86 s | -22.2% |
| Median unpack time (3 workers, M4) | 27.66 s | 24.47 s | -11.5% |
| Receiver storage required | 1.77 GB | up to 10.32 GB | +8.55 GB |

The first submission had no earlier version. Both options used the same result there (`reused_a` in `x16.json`). The first run discarded that patch before counting pieces, so its two counts are unknown. New runs count pieces from the original patch. The 39 restorations behind 40 results matched every file SHA-256 and each SN127 body hash. The options use the same 20 accessible submissions in commitment order. One intervening submission was unavailable. The comparison can miss differences among models that have since gone offline.

**Decision (D210):** By X16's pre-written rule (`(a)` unless `(b)` is at least 10% smaller in the median), **option (b) wins** (-66.36% median reduction). `nomon-patch` keeps multi-old support (`--old`, up to 5 extra old versions). On early submissions without a close predecessor (rows 2 to 4), option (b) was 0.01% to 0.07% larger than (a) because multi-root mode leaves per-tensor pieces uncoalesced. Because a multi-old patch becomes unreadable if a referenced earlier submission is deleted, a round of Nomon compares against the declared parent alone, and external callers can choose single-parent or rolling-window packing based on their retention policy.

## Rerun

Use fresh work directories. The downloads are large. Each command writes a new report and checks the restored files. The scripts refuse an existing report so that an earlier measurement cannot stand in for a new run.

```sh
uv run --locked python research/nomon-patch/sharded_9g.py --work /path/to/shards --workers 3 --out /path/to/shards/result.json
uv run --locked python research/nomon-patch/x16.py --work /path/to/x16 --workers 3 --out /path/to/x16/result.json
```
