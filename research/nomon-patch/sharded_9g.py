"""Pack and unpack a real ~9 GB sharded SN127 model (`d3-mini`) via CLI and Python (WP-39, CLI-08).

    uv run --locked python research/nomon-patch/sharded_9g.py --work /path/to/work --workers 3 --out /path/to/work/sharded_9g.json

Downloads `Qwen/Qwen3.5-4B` (declared parent, 2 shards, 9.34 GB) and `wenxingwang/mini-decision-v1`
(SN127 `d3-mini` accepted submission, 2 differently-split shards, 9.08 GB), packs and unpacks from
both `nomon-patch` CLI and `nomon.patch` Python API, verifies exact shard SHA-256s and the SN127
on-chain body hash, and records patch size, wall time, and peak RSS.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import resource
import shutil
import struct
import subprocess
import sys
import time
import tomllib
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nomon.patch import find_codec, find_runner, pack, unpack

PARENT = ("Qwen/Qwen3.5-4B", "851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a")
SUBMISSION = ("wenxingwang/mini-decision-v1", "272a9d139f435ce794d996307f7354c927790fbf")
COMMITTED_HASH = "1d8d0581fe713c8769340339d617cb3a5833e6c2ef4b8d800c8dd335c0a837a4"


def _rules_version() -> int:
    return tomllib.loads((ROOT / "rules.toml").read_text())["meta"]["version"]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _download_hf_repo(repo: str, rev: str, dest: Path, *, safetensors_only: bool = False) -> dict[str, dict]:
    dest.mkdir(parents=True, exist_ok=True)
    api = f"https://huggingface.co/api/models/{repo}/tree/{rev}"
    with urllib.request.urlopen(api, timeout=30) as resp:
        items = json.loads(resp.read())
    files: dict[str, dict] = {}
    for item in sorted(items, key=lambda x: x["path"]):
        if item.get("type") != "file":
            continue
        rel = item["path"]
        if safetensors_only and not (rel.endswith((".safetensors", ".index.json")) or rel == "config.json"):
            continue
        size = int(item["size"])
        expected_oid = item.get("lfs", {}).get("oid")
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not (target.is_file() and target.stat().st_size == size):
            url = f"https://huggingface.co/{repo}/resolve/{rev}/{rel}"
            part = target.with_suffix(target.suffix + ".part")
            subprocess.run(
                ["curl", "-fL", "--retry", "5", "--retry-delay", "3", "-C", "-", "-o", str(part), url],
                check=True,
            )
            if part.stat().st_size != size:
                raise RuntimeError(f"size mismatch for {repo}/{rel}: {part.stat().st_size} != {size}")
            os.replace(part, target)
        sha = _sha256_file(target)
        if expected_oid and sha != expected_oid:
            raise RuntimeError(f"LFS sha256 mismatch for {repo}/{rel}: {sha} != {expected_oid}")
        files[rel] = {"size": size, "sha256": sha}
    return files


def _sn127_body_hash(model_dir: Path) -> str:
    """SN127 chain hash: language_model.* and visual.* tensors sorted by normalized name, BF16 values."""
    entries: list[tuple[str, Path, list[int], str, int, int]] = []
    for st_file in sorted(model_dir.glob("*.safetensors")):
        with open(st_file, "rb") as fh:
            hlen = struct.unpack("<Q", fh.read(8))[0]
            hdr = json.loads(fh.read(hlen))
        base = 8 + hlen
        for key, info in hdr.items():
            if key == "__metadata__":
                continue
            name = key.removeprefix("model.")
            if name.startswith(("language_model.", "visual.")):
                a, b = info["data_offsets"]
                entries.append((name, st_file, info["shape"], info["dtype"], base + a, b - a))
    entries.sort(key=lambda e: e[0])
    h = hashlib.sha256()
    for name, st_file, shape, dtype, off, length in entries:
        h.update(f"{name}\0{','.join(map(str, shape))}\0".encode())
        with open(st_file, "rb") as fh:
            fh.seek(off)
            raw = fh.read(length)
        if dtype == "BF16":
            h.update(raw)
        elif dtype == "F32":
            out = bytearray(length // 2)
            for i in range(0, length, 4):
                bits = int.from_bytes(raw[i : i + 4], "little")
                bf16 = ((bits + 0x7FFF + ((bits >> 16) & 1)) >> 16) & 0xFFFF
                out[i // 2 : i // 2 + 2] = bf16.to_bytes(2, "little")
            h.update(out)
        else:
            raise RuntimeError(f"unexpected dtype {dtype} for {name}")
    return h.hexdigest()


def _maxrss_bytes(usage: resource.struct_rusage) -> int:
    return usage.ru_maxrss if sys.platform == "darwin" else usage.ru_maxrss * 1024


_RSS_WRAPPER = (
    "import json, resource, subprocess, sys; "
    "r = subprocess.run(sys.argv[1:], capture_output=True, text=True, check=False); "
    "u = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss; "
    "rss = u if sys.platform == 'darwin' else u * 1024; "
    "print(json.dumps({'rc': r.returncode, 'rss': rss, 'stdout': r.stdout, 'stderr': r.stderr}))"
)


def _run_cli(args: list[str]) -> tuple[float, int, str]:
    t0 = time.perf_counter()
    wrap = subprocess.run([sys.executable, "-c", _RSS_WRAPPER, *args], capture_output=True, text=True, check=True)
    dt = time.perf_counter() - t0
    info = json.loads(wrap.stdout)
    if info["rc"] != 0:
        raise RuntimeError(f"CLI failed ({info['rc']}): {info['stderr']}")
    return dt, int(info["rss"]), info["stdout"].strip()


def _reserve_report(parser, path):
    if not __debug__:
        parser.error("restoration checks require assertions")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.touch(exist_ok=False)
    except FileExistsError:
        parser.error("choose a new report path for each measurement")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--codec", default=None)
    parser.add_argument("--runner", default=None)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--skip-python", action="store_true", help="Only run CLI pack/unpack (e.g. for x86-64 cross-check)"
    )
    args = parser.parse_args()
    _reserve_report(parser, args.out)

    print(f"rules.toml version: {_rules_version()}")
    parent_dir = args.work / "parent"
    sub_dir = args.work / "submission"
    print(f"Downloading parent {PARENT[0]}@{PARENT[1][:10]}...")
    parent_files = _download_hf_repo(*PARENT, parent_dir)
    print(f"Downloading submission {SUBMISSION[0]}@{SUBMISSION[1][:10]}...")
    sub_files = _download_hf_repo(*SUBMISSION, sub_dir)

    runner_bin = find_runner(args.runner)
    pack_wasm = find_codec(args.codec, "pack.wasm")
    unpack_wasm = find_codec(args.codec, "unpack.wasm")
    runner_ver = json.loads(subprocess.check_output([str(runner_bin), "version"], text=True))

    cli_patch = args.work / "cli.npt"
    cli_out = args.work / "cli_restored"

    base_cli = [sys.executable, "-m", "nomon.patch"]
    common = ["--workers", str(args.workers), "--runner", str(runner_bin)]
    if args.codec:
        common += ["--codec", args.codec]

    print("Running CLI pack...")
    cli_pack_s, cli_pack_rss, cli_pack_msg = _run_cli(
        [*base_cli, "pack", str(parent_dir), str(sub_dir), str(cli_patch), *common]
    )
    cli_patch_sha = _sha256_file(cli_patch)
    cli_patch_bytes = cli_patch.stat().st_size
    print(f"  CLI pack: {cli_pack_msg} in {cli_pack_s:.1f}s, patch_sha256={cli_patch_sha}")

    print("Running CLI unpack...")
    cli_unpack_s, cli_unpack_rss, cli_unpack_msg = _run_cli(
        [*base_cli, "unpack", str(parent_dir), str(cli_patch), str(cli_out), *common]
    )
    cli_restored_files = {
        rel: {"size": (cli_out / rel).stat().st_size, "sha256": _sha256_file(cli_out / rel)} for rel in sub_files
    }
    assert cli_restored_files == sub_files, "CLI restored files differ from original submission!"
    body_hash = _sn127_body_hash(cli_out)
    assert body_hash == COMMITTED_HASH, f"SN127 chain hash mismatch: {body_hash} != {COMMITTED_HASH}"
    print(f"  CLI unpack: {cli_unpack_msg} in {cli_unpack_s:.1f}s, SN127 chain hash matched: {body_hash}")
    shutil.rmtree(cli_out, ignore_errors=True)

    py_result = None
    if not args.skip_python:
        py_patch = args.work / "py.npt"
        py_out = args.work / "py_restored"
        print("Running Python pack...")
        t0 = time.perf_counter()
        pack(parent_dir, sub_dir, py_patch, codec=args.codec, runner=runner_bin, workers=args.workers)
        py_pack_s = time.perf_counter() - t0
        py_patch_sha = _sha256_file(py_patch)
        assert py_patch_sha == cli_patch_sha, "Python patch differs from CLI patch!"

        print("Running Python unpack...")
        t0 = time.perf_counter()
        unpack(parent_dir, py_patch, py_out, codec=args.codec, runner=runner_bin, workers=args.workers)
        py_unpack_s = time.perf_counter() - t0
        py_restored_files = {
            rel: {"size": (py_out / rel).stat().st_size, "sha256": _sha256_file(py_out / rel)} for rel in sub_files
        }
        assert py_restored_files == sub_files, "Python restored files differ from original submission!"
        py_body_hash = _sn127_body_hash(py_out)
        assert py_body_hash == COMMITTED_HASH
        py_rss = max(
            _maxrss_bytes(resource.getrusage(resource.RUSAGE_SELF)),
            _maxrss_bytes(resource.getrusage(resource.RUSAGE_CHILDREN)),
        )
        py_result = {
            "pack_s": round(py_pack_s, 2),
            "unpack_s": round(py_unpack_s, 2),
            "patch_bytes": py_patch.stat().st_size,
            "patch_sha256": py_patch_sha,
            "peak_rss_bytes": py_rss,
            "sn127_body_hash": py_body_hash,
            "files_match": True,
        }
        print(f"  Python pack {py_pack_s:.1f}s, unpack {py_unpack_s:.1f}s, identical patch_sha256={py_patch_sha}")
        shutil.rmtree(py_out, ignore_errors=True)
        py_patch.unlink(missing_ok=True)

    cli_patch.unlink(missing_ok=True)
    new_total = sum(v["size"] for v in sub_files.values())
    record = {
        "rules_version": _rules_version(),
        "machine": {"system": platform.system(), "machine": platform.machine(), "workers": args.workers},
        "runner": runner_ver,
        "codec": {
            "pack_sha256": _sha256_file(pack_wasm),
            "unpack_sha256": _sha256_file(unpack_wasm),
        },
        "parent": {
            "repo": PARENT[0],
            "revision": PARENT[1],
            "total_bytes": sum(v["size"] for v in parent_files.values()),
            "files": parent_files,
        },
        "submission": {
            "repo": SUBMISSION[0],
            "revision": SUBMISSION[1],
            "committed_body_hash": COMMITTED_HASH,
            "total_bytes": new_total,
            "files": sub_files,
        },
        "cli": {
            "pack_s": round(cli_pack_s, 2),
            "unpack_s": round(cli_unpack_s, 2),
            "patch_bytes": cli_patch_bytes,
            "patch_ratio": round(cli_patch_bytes / new_total, 6),
            "patch_sha256": cli_patch_sha,
            "pack_peak_rss_bytes": cli_pack_rss,
            "unpack_peak_rss_bytes": cli_unpack_rss,
            "sn127_body_hash": body_hash,
            "files_match": True,
        },
        "python": py_result,
    }
    args.out.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
