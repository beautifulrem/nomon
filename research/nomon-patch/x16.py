"""Experiment X16: one old version or several, for AI weights?

    uv run --locked python research/nomon-patch/x16.py --work /path/to/work --workers 3 --out /path/to/work/x16.json

Measures 20 accepted submissions of SN127's smallest pool (`d3-lite`, ~0.8B) in commitment order,
comparing:
  (a) declared parent (`Qwen/Qwen3.5-0.8B` at `2fc06364715b967f1860aea9cf38778875588b17`) only
  (b) best single old version per piece among the parent and up to the last five accepted submissions
      (`root` 0..5 in `NOMONPT1`)

Applies X16's pre-written decision rule: choose (a) unless (b) is at least 10% smaller in the median.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import shutil
import statistics
import struct
import sys
import time
import tomllib
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sharded_9g import _download_hf_repo, _reserve_report, _sha256_file, _sn127_body_hash

from nomon.patch import MAGIC, find_codec, find_runner, pack, unpack
from spec.formats import decode

PARENT = ("Qwen/Qwen3.5-0.8B", "2fc06364715b967f1860aea9cf38778875588b17")
WINDOW = 5

# 20 public, readable submissions to SN127's `d3-lite` pool, in commitment order,
# read from `/var/lib/nomon-recorder/state/sn127.sqlite3` on 2026-12-26.
SUBMISSIONS: tuple[tuple[int, str, str, str], ...] = (
    (
        1794496356,
        "brainclark/zils-d3-lite-body",
        "b069e226ab08864acd65a26970b974c1a96e62d7",
        "28cb9b127b1056c310f0e141ef40b880b56d2237d56cce98a6feefdda3de263f",
    ),
    (
        1794560160,
        "tk0331/zils-d3-lite-body-1",
        "7b73a91a3e08e41d157cf6d3252824419d152814",
        "9c31bf43fd2dbbbb9e5229d2f53f5a03d6347a69eefcda5cd821c5d8d2debf7e",
    ),
    (
        1794560208,
        "tk0331/zils-d3-lite-body-2",
        "729c4a013d2c5dc29fe96588bb5050f50342a5ee",
        "9b8d42cb2dabe0be51d0d7c8384ccb6718c0fc04fae07948e0ce0df6be0d75fd",
    ),
    (
        1794594312,
        "tk0331/zils-d3-lite-body-3",
        "0c5f56cffc4c1a9146cdc18aca87507f70ebc8c7",
        "3def0ee1f647225eb8d9a883ad698405f91d4c343063d801b9d0cfc6470e440f",
    ),
    (
        1794830880,
        "GAOEULEE/zils-lite-r1",
        "01b891dcba3817714f86a77ea8da0fec201a523c",
        "3403ca443d7e0360de48dc08ebe2e305949949c30483fdffdb63fe9bd49df116",
    ),
    (
        1795048980,
        "wenxingwang/lite-decision-v5",
        "4f325d4803f6ed28eb7cf3da8418109040a8a7e2",
        "26e4048a70f206cdb9a9e010d7dcd22a64f1bbd6512bfb397a4950f2ec5e973d",
    ),
    (
        1795063284,
        "VadymPikulyk/zils-lite-dh19v3",
        "c115e86575b815602fde2deedf02815d999d6fd8",
        "c6787218622f460e1634334943e61f884d687316c564753e971cc0787782f1af",
    ),
    (
        1795091604,
        "wenxingwang/lite-decision-v6",
        "e7684d8b361f30cedc7d7e1f96444d77c353327d",
        "1e9be756ae3b700d50299dbe639f3e1cdb39a3d11796141b493e873596fd596c",
    ),
    (
        1795097352,
        "BashirEmran/d3-lite-body-a4",
        "38ce74a35da68520f8cd41c795eaa7788b9247d2",
        "8c79dda02add2d8f320d6706f11c365eb5174509c3d25308fbcc55804f231214",
    ),
    (
        1795114476,
        "VadymPikulyk/zils-lite-dh20m",
        "87a66973d15b89b509fd72053ea8bb762e8c590f",
        "b9751e7c8c1038eeb7aaa01d2ea897840beb5f975884fa0f9ea24bf485abcb66",
    ),
    (
        1795150776,
        "Caroline123123123/zils-lite-r2",
        "a25a14f64c78c9e44eedd8972520d6f23649f160",
        "909f59e570db8e947db28ae0eed3055eab6b769e97f8c2b712261c3885342025",
    ),
    (
        1795159800,
        "VadymPikulyk/zils-lite-dh21m",
        "7656fce1a5591125c24585ba6a9f4cd9939cc9b8",
        "78db08584a94a49bd7276e85889e54d3f8dbf24103cd76f62578b89561a9d2f5",
    ),
    (
        1795180968,
        "VadymPikulyk/zils-lite-dh22d",
        "e3204a1e4ffc991df75ec5b87e2fe27b90bbc1e5",
        "48c4de9de33cbcd765dce5efe620ba97962a8fbd5bb4a6ec92c1128f9edbe246",
    ),
    (
        1795230912,
        "TLyonns/zils-lite-a1",
        "efc488868ad44764ea5d8cd140d2bf68c6698df5",
        "855e3867538c17ee245b4ac17da0bc70ef0ed4b5cb5fb3b14bab896877a2b411",
    ),
    (
        1795275720,
        "lh2labs/zl3a-d3-lite",
        "f1798a9ed5d09662ba0e24681d81d2fb9c91054a",
        "4709927e54cdd67f9fa58a9412cdf84bf34fbec3bf1df05b7e024dd72ab7d0b0",
    ),
    (
        1795442592,
        "joamCriff123/zils-lite-l1123q",
        "ee390fb1ac176ed3f8594e1174d7d839dddc20ad",
        "27ff48918070060b54ab360009dc8c6aa21f1255f444bc2f47caf89e903c0719",
    ),
    (
        1795467204,
        "tyrant35/zils-lite-au13",
        "5ea7f2bc5413530d283bb772e86764e189839985",
        "7107e5d56344607856cbfe01dab179ebaee176e13e28821883f545c694cfb969",
    ),
    (
        1795472748,
        "tyrant35/zils-lite-av13",
        "4f0cc60ef8269b587dfdd8e8e94f09544024b99b",
        "21bb21692267376a472250ba29ae21424d42185e477ed836872b7acce72ec0a6",
    ),
    (
        1795477404,
        "tyrant35/zils-lite-g513",
        "c73ad754e23eee7983de884ec66338d06bd5956e",
        "94042e639d4f675d87f2ac3c9e2461e57ca89ba295e5127dfb4dc4b3c3ba7d33",
    ),
    (
        1795484448,
        "tyrant35/zils-lite-gzx13",
        "8cd54a4074250d0d558f5f65e521361bfe292e66",
        "a2318e8b8336ae60db2e53dc79c9776dff663481e361d7400df61e2d73e62343",
    ),
)


def _rules_version() -> int:
    return tomllib.loads((ROOT / "rules.toml").read_text())["meta"]["version"]


def _patch_root_stats(patch_path: Path) -> tuple[dict[str, int], dict[str, int]]:
    with open(patch_path, "rb") as fh:
        prefix = fh.read(12)
        assert prefix[:8] == MAGIC
        hlen = struct.unpack("<I", prefix[8:12])[0]
        hdr = decode(fh.read(hlen), 16 << 20)
    old_roots = [e["root"] for e in hdr["old"]]
    piece_roots: Counter[str] = Counter()
    piece_kinds: Counter[str] = Counter()
    for p in hdr["pieces"]:
        piece_kinds[p["kind"]] += 1
        if p["from"]:
            roots = sorted({old_roots[seg[0]] for seg in p["from"]})
            piece_roots[",".join(map(str, roots))] += 1
        else:
            piece_roots["none"] += 1
    return dict(piece_roots), dict(piece_kinds)


def _verify_dir(restored: Path, expected_files: dict[str, dict], expected_body_hash: str) -> None:
    for rel, info in expected_files.items():
        p = restored / rel
        assert p.is_file() and p.stat().st_size == info["size"] and _sha256_file(p) == info["sha256"], f"mismatch {rel}"
    found = _sn127_body_hash(restored)
    assert found == expected_body_hash, f"SN127 body hash mismatch: {found} != {expected_body_hash}"


def _prepare_parent(work: Path) -> tuple[Path, int]:
    parent_dir = work / "parent"
    files = _download_hf_repo(*PARENT, parent_dir)
    return parent_dir, sum(v["size"] for v in files.values())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--keep-models", action="store_true")
    args = parser.parse_args()
    _reserve_report(parser, args.out)

    rules_v = _rules_version()
    print(f"rules.toml version: {rules_v}")
    runner_bin = find_runner(None)
    pack_wasm = find_codec(None, "pack.wasm")
    unpack_wasm = find_codec(None, "unpack.wasm")
    parent_dir, parent_bytes = _prepare_parent(args.work)
    rows: list[dict] = []
    window_dirs: list[tuple[str, Path, int]] = []  # (repo, dir, total_bytes)
    prefetch = 3
    ready: dict[int, cf.Future[dict[str, dict]]] = {}
    next_submit = 0

    with cf.ThreadPoolExecutor(max_workers=prefetch) as dl_pool:
        try:
            while next_submit < min(prefetch, len(SUBMISSIONS)):
                _, r_repo, r_rev, _ = SUBMISSIONS[next_submit]
                ready[next_submit] = dl_pool.submit(
                    _download_hf_repo, r_repo, r_rev, args.work / f"sub_{next_submit:02d}"
                )
                next_submit += 1

            for idx, (published, repo, rev, committed_hash) in enumerate(SUBMISSIONS):
                sub_dir = args.work / f"sub_{idx:02d}"
                print(f"\n[{idx + 1:2d}/{len(SUBMISSIONS)}] {repo}@{rev[:10]} (published={published})", flush=True)
                sub_files = ready.pop(idx).result()
                while next_submit < min(idx + 1 + prefetch, len(SUBMISSIONS)):
                    _, r_repo, r_rev, _ = SUBMISSIONS[next_submit]
                    ready[next_submit] = dl_pool.submit(
                        _download_hf_repo, r_repo, r_rev, args.work / f"sub_{next_submit:02d}"
                    )
                    next_submit += 1
                sub_bytes = sum(v["size"] for v in sub_files.values())

                patch_a = args.work / f"patch_a_{idx:02d}.npt"
                out_a = args.work / f"out_a_{idx:02d}"
                t0 = time.perf_counter()
                pack(parent_dir, sub_dir, patch_a, runner=runner_bin, workers=args.workers)
                pack_a_s = time.perf_counter() - t0
                t0 = time.perf_counter()
                unpack(parent_dir, patch_a, out_a, runner=runner_bin, workers=args.workers)
                unpack_a_s = time.perf_counter() - t0
                _verify_dir(out_a, sub_files, committed_hash)
                shutil.rmtree(out_a, ignore_errors=True)
                a_bytes = patch_a.stat().st_size
                a_sha = _sha256_file(patch_a)
                if not window_dirs:
                    b_roots, b_kinds = _patch_root_stats(patch_a)
                patch_a.unlink(missing_ok=True)

                extras = [d for _, d, _ in window_dirs]
                extra_repos = [r for r, _, _ in window_dirs]
                recv_b_bytes = parent_bytes + sum(sz for _, _, sz in window_dirs)
                if not extras:
                    b_bytes, pack_b_s, unpack_b_s, b_sha = a_bytes, pack_a_s, unpack_a_s, a_sha
                else:
                    patch_b = args.work / f"patch_b_{idx:02d}.npt"
                    out_b = args.work / f"out_b_{idx:02d}"
                    t0 = time.perf_counter()
                    pack(parent_dir, sub_dir, patch_b, extra_old=extras, runner=runner_bin, workers=args.workers)
                    pack_b_s = time.perf_counter() - t0
                    b_roots, b_kinds = _patch_root_stats(patch_b)
                    t0 = time.perf_counter()
                    unpack(parent_dir, patch_b, out_b, extra_old=extras, runner=runner_bin, workers=args.workers)
                    unpack_b_s = time.perf_counter() - t0
                    _verify_dir(out_b, sub_files, committed_hash)
                    shutil.rmtree(out_b, ignore_errors=True)
                    b_bytes = patch_b.stat().st_size
                    b_sha = _sha256_file(patch_b)
                    patch_b.unlink(missing_ok=True)

                saving = (a_bytes - b_bytes) / a_bytes
                print(
                    f"  a={a_bytes:,} ({a_bytes / sub_bytes:.1%}, {pack_a_s:.1f}s) | "
                    f"b={b_bytes:,} ({b_bytes / sub_bytes:.1%}, {pack_b_s:.1f}s) | "
                    f"delta={saving:+.2%} | roots={b_roots}",
                    flush=True,
                )
                row = {
                    "index": idx,
                    "published": published,
                    "repo": repo,
                    "revision": rev,
                    "committed_body_hash": committed_hash,
                    "model_bytes": sub_bytes,
                    "window_repos": extra_repos,
                    "option_a": {
                        "patch_bytes": a_bytes,
                        "patch_ratio": round(a_bytes / sub_bytes, 6),
                        "pack_s": round(pack_a_s, 2),
                        "unpack_s": round(unpack_a_s, 2),
                        "patch_sha256": a_sha,
                        "receiver_storage_bytes": parent_bytes,
                    },
                    "option_b": {
                        "patch_bytes": b_bytes,
                        "patch_ratio": round(b_bytes / sub_bytes, 6),
                        "pack_s": round(pack_b_s, 2),
                        "unpack_s": round(unpack_b_s, 2),
                        "patch_sha256": b_sha,
                        "receiver_storage_bytes": recv_b_bytes,
                        "pieces_by_root": b_roots,
                        "pieces_by_kind": b_kinds,
                    },
                    "saving_b_vs_a": round(saving, 6),
                }
                if not extras:
                    row["option_b"]["reused_a"] = True
                rows.append(row)

                window_dirs.append((repo, sub_dir, sub_bytes))
                while len(window_dirs) > WINDOW:
                    _old_repo, old_dir, _ = window_dirs.pop(0)
                    if not args.keep_models:
                        shutil.rmtree(old_dir, ignore_errors=True)

                _write_summary(args.out, rules_v, parent_bytes, pack_wasm, unpack_wasm, rows)
        finally:
            for fut in ready.values():
                fut.cancel()

    if not args.keep_models:
        for _, old_dir, _ in window_dirs:
            shutil.rmtree(old_dir, ignore_errors=True)
    return 0


def _write_summary(
    out_path: Path, rules_v: int, parent_bytes: int, pack_wasm: Path, unpack_wasm: Path, rows: list[dict]
) -> None:
    a_sizes = [r["option_a"]["patch_bytes"] for r in rows]
    b_sizes = [r["option_b"]["patch_bytes"] for r in rows]
    a_times = [r["option_a"]["pack_s"] for r in rows]
    b_times = [r["option_b"]["pack_s"] for r in rows]
    # Twice the median keeps half-byte boundaries exact when comparing the two options.
    twice_a = statistics.median_low(a_sizes) + statistics.median_high(a_sizes)
    twice_b = statistics.median_low(b_sizes) + statistics.median_high(b_sizes)
    med_reduction = (twice_a - twice_b) / twice_a if twice_a else 0.0
    per_model_savings = [r["saving_b_vs_a"] for r in rows]
    max_recv_b = max(r["option_b"]["receiver_storage_bytes"] for r in rows)
    chosen = "b" if twice_a and 10 * twice_b <= 9 * twice_a else "a"

    summary = {
        "rules_version": rules_v,
        "parent": {"repo": PARENT[0], "revision": PARENT[1], "bytes": parent_bytes},
        "codec": {"pack_sha256": _sha256_file(pack_wasm), "unpack_sha256": _sha256_file(unpack_wasm)},
        "count": len(rows),
        "median_patch_a_bytes": twice_a / 2,
        "median_patch_b_bytes": twice_b / 2,
        "median_reduction_b_vs_a": round(med_reduction, 6),
        "median_per_model_saving": round(statistics.median(per_model_savings), 6),
        "median_pack_a_s": round(statistics.median(a_times), 2),
        "median_pack_b_s": round(statistics.median(b_times), 2),
        "receiver_storage_a_bytes": parent_bytes,
        "receiver_storage_b_max_bytes": max_recv_b,
        "decision_rule": "(a) unless (b) is at least 10% smaller in the median",
        "chosen": chosen,
        "submissions": rows,
    }
    out_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
