# AI weights 8 MiB sample reproduction on macOS arm64 and Linux x86-64

Two independent machines ran `nomon/sources/huggingface.py`, `nomon/sources/sn127.py`, and `nomon/sources/weights.py` (`fetch`, `verify`, `normalise`) against public Hugging Face repositories from the recorded `2026-12-25` candidate feed at finalized Bittensor testnet selection block `8,738,237` (`116975db5fd0d3685bdf7d929e72cb764d43e3696e4bb1280644d88019f357ba`).

## Machines

- **macOS arm64:** Darwin arm64, Python 3.14.11 (`darwin-arm64`).
- **Linux x86-64:** Debian 13 x86-64, Python 3.14.11 (`linux-x86_64`).

Each run read only safetensors shard headers and the selected `8,388,608`-byte (`8 MiB`) tensor slice spans via HTTP `Range` (`206 Partial Content`) requests under each source's `pause_ms` rate limit, verified the stated whole-file `lfs.oid` SHA-256 metadata and locally computed sample SHA-256 digests, and wrapped both sides offline into canonical `bf16` tree streams.

## Command

```sh
uv run python -B research/weights-sources/reproduce.py \
  --work /var/tmp/nomon-weights-sample \
  --out research/weights-sources/results
```

Comparison of the recorded outputs:

```sh
jq -S .results research/weights-sources/results/samples.darwin-arm64.json > /tmp/a.json
jq -S .results research/weights-sources/results/samples.linux-x86_64.json > /tmp/b.json
cmp -s /tmp/a.json /tmp/b.json
```

## Parent revisions

For SN127, `version_old` is the pool's fixed repository revision. The download URLs use the last commit that touched its weights. On 2026-12-27 we checked the [Hub tree at the fixed d3-mini revision](https://huggingface.co/api/models/Qwen/Qwen3.5-4B/tree/851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a?recursive=true&expand=true). Both shards at `851bf6e8` have `lastCommit.id` starting with `1eef1f4e`. The names, sizes and stated `lfs.oid` digests for all 25 shards at the four pinned parent revisions matched [the saved file lists](../../sources/sn127.parents.json).

## Results

| Source | Repository (`version_new` / `version_old`) | Project | Dtype & stream bytes | `sample_offset` | `old` sample SHA-256 | `new` sample SHA-256 | `old` tree SHA-256 (`8,388,621` B) | `new` tree SHA-256 (`8,388,621` B) |
|---|---|---|---|---:|---|---|---|---|
| `huggingface` | `abliterant/Qwen3.5-4B-RANA-abliterated` (`6778159d...` vs `Qwen/Qwen3.5-4B` `1eef1f4e...`, 2 shards) | `huggingface:abliterant` | `bf16`, `9,319,722,496` B | `3,475,885,156` | `6a1894118df22d843ba275035a6571fc937bb6dc93d0ef97ed920dc0b3300b3a` | `6a1894118df22d843ba275035a6571fc937bb6dc93d0ef97ed920dc0b3300b3a` | `aa97710d3a2c178660fbbbcfdd6b7b25fc1f556b6e7a90285d9bbabef735d9db` | `aa97710d3a2c178660fbbbcfdd6b7b25fc1f556b6e7a90285d9bbabef735d9db` |
| `sn127` | `AImused/r-e40031085a2111fc2a32` (`51dc9fa9...` vs fixed `d3-mini` parent `Qwen/Qwen3.5-4B` `851bf6e8...`, 2 shards) | `sn127` | `bf16`, `9,078,523,392` B | `5,721,384,520` | `9b18e09beb7dab6f60a758200ef9ca77a7089945c794848fcb8366ebb3c00d60` | `bc6d6a204d07c816f16b1be03820a00d89d18c03ed22ab398dad342277f6d4ab` | `be6fb87c040ea780ec5ed63c6270c5d60bae5260a00d44f98b2d9bf011e038c3` | `d738161b3e1904482b8b8da6ef8bc22f09d2f3afb605c6aed967b7a6150538c4` |

Every HTTP `Range` request, tensor slice tuple, `8,388,608`-byte sample SHA-256, and `8,388,621`-byte tree stream SHA-256 matched identically between `samples.darwin-arm64.json` and `samples.linux-x86_64.json` (`0` differences). Note that in the `abliterant/Qwen3.5-4B-RANA-abliterated` slice at offset `3,475,885,156`, the abliteration edit did not alter those tensors (`old_tree_sha256 == new_tree_sha256`, which `select_tasks` passes over as `T_SAME`), whereas the `sn127` submission `AImused/r-e40031085a2111fc2a32` differs across all sliced `bf16` tensors.
