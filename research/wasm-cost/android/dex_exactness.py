"""Clause 1 proof: run the C++ DEX 035..041 parser and serializer (dex_check) on every study and F-Droid DEX file.

    python3 research/wasm-cost/android/dex_exactness.py run codecs/start/android/build/dex_check \
        STUDY_APK_DIR FDROID_CORPUS_JSONL OUT_JSONL APK_DIR...
    python3 research/wasm-cost/android/dex_exactness.py summary OUT_JSONL
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter
from pathlib import Path


def iter_tree_files(data: bytes):
    at = 0
    while at < len(data):
        nul = data.index(0, at)
        nl = data.index(10, nul + 1)
        path = data[at:nul].decode("utf-8")
        sz = int(data[nul + 1 : nl])
        yield path, data[nl + 1 : nl + 1 + sz]
        at = nl + 1 + sz


def check_dex_bytes(dex_check: Path, raw: bytes, tmp: Path) -> dict:
    dex_file = tmp / "sample.dex"
    dex_file.write_bytes(raw)
    proc = subprocess.run([dex_check, dex_file], check=False, capture_output=True, text=True)
    if proc.returncode not in (0, 1):
        raise RuntimeError(f"dex_check failed ({proc.returncode}): {proc.stderr}")
    return json.loads(proc.stdout.strip())


def find_apk(sha256: str, apk_dirs: list[Path]) -> Path:
    for d in apk_dirs:
        cand = d / sha256
        if cand.is_file():
            return cand
        cand_ext = d / f"{sha256}.apk"
        if cand_ext.is_file():
            return cand_ext
    raise FileNotFoundError(f"missing cached APK for sha256={sha256}")


def cmd_run(args: argparse.Namespace) -> int:
    dex_check = Path(args.dex_check).resolve()
    study_dir = Path(args.study_dir).resolve()
    corpus_jsonl = Path(args.fdroid_jsonl).resolve()
    out_jsonl = Path(args.out_jsonl).resolve()
    apk_dirs = [Path(p).resolve() for p in args.apk_dirs]

    rows: list[dict] = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # 1. Every DEX file across all 16 study apps (.old and .new trees)
        for tree_path in sorted(study_dir.glob("*.*")):
            if tree_path.suffix not in (".old", ".new"):
                continue
            tree_bytes = tree_path.read_bytes()
            tree_sha = hashlib.sha256(tree_bytes).hexdigest()
            family = tree_path.stem
            side = tree_path.suffix.lstrip(".")
            for inner_path, body in iter_tree_files(tree_bytes):
                if not (inner_path.endswith(".dex") or body[:4] == b"dex\n"):
                    continue
                res = check_dex_bytes(dex_check, body, tmp)
                rows.append(
                    {
                        "corpus": "study",
                        "package": family,
                        "side": side,
                        "container_sha256": tree_sha,
                        "dex_path": inner_path,
                        "dex_bytes": len(body),
                        "dex_sha256": hashlib.sha256(body).hexdigest(),
                        "exact": res["exact"],
                        "reason": res["reason"],
                        "ver": res["ver"],
                        "parts": res["parts"],
                        "hdr_flags": res["hdr_flags"],
                    }
                )

        # 2. >= 200 further distinct non-study F-Droid apps
        corpus_apps = [json.loads(line) for line in corpus_jsonl.read_text().splitlines() if line.strip()]
        for app in corpus_apps:
            apk_path = find_apk(app["sha256"], apk_dirs)
            apk_bytes = apk_path.read_bytes()
            actual_sha = hashlib.sha256(apk_bytes).hexdigest()
            if actual_sha != app["sha256"]:
                raise ValueError(f"{app['package']}: APK SHA-256 mismatch ({actual_sha} != {app['sha256']})")
            with zipfile.ZipFile(apk_path) as zf:
                for inner_path in sorted(zf.namelist()):
                    if not inner_path.endswith(".dex"):
                        continue
                    body = zf.read(inner_path)
                    if body[:4] != b"dex\n":
                        continue
                    res = check_dex_bytes(dex_check, body, tmp)
                    rows.append(
                        {
                            "corpus": "fdroid",
                            "package": app["package"],
                            "version": app["version"],
                            "container_sha256": actual_sha,
                            "dex_path": inner_path,
                            "dex_bytes": len(body),
                            "dex_sha256": hashlib.sha256(body).hexdigest(),
                            "exact": res["exact"],
                            "reason": res["reason"],
                            "ver": res["ver"],
                            "parts": res["parts"],
                            "hdr_flags": res["hdr_flags"],
                        }
                    )

    out_jsonl.parent.mkdir(parents=True, exist_ok=True)
    out_jsonl.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8")
    return print_summary(rows)


def print_summary(rows: list[dict]) -> int:
    for corpus in ("study", "fdroid", "all"):
        sub = rows if corpus == "all" else [r for r in rows if r["corpus"] == corpus]
        apps = len({r["package"] for r in sub})
        exact = sum(1 for r in sub if r["exact"])
        total = len(sub)
        total_bytes = sum(r["dex_bytes"] for r in sub)
        vers = sorted(Counter(r["ver"] for r in sub).items())
        flags = sorted(Counter(r["hdr_flags"] for r in sub).items())
        reasons = dict(Counter(r["reason"] for r in sub if not r["exact"]))
        pct = 100.0 * exact / total if total else 0.0
        print(
            f"{corpus:6}: apps={apps:3d}, dex_files={exact}/{total} ({pct:.2f}% exact), "
            f"bytes={total_bytes:,}, versions={vers}, hdr_flags={flags}, non_exact={reasons}"
        )
    study_apps = len({r["package"] for r in rows if r["corpus"] == "study"})
    fdroid_apps = len({r["package"] for r in rows if r["corpus"] == "fdroid"})
    return 0 if study_apps >= 16 and fdroid_apps >= 200 else 1


def cmd_summary(args: argparse.Namespace) -> int:
    rows = [json.loads(line) for line in Path(args.out_jsonl).read_text().splitlines() if line.strip()]
    return print_summary(rows)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("dex_check")
    r.add_argument("study_dir")
    r.add_argument("fdroid_jsonl")
    r.add_argument("out_jsonl")
    r.add_argument("apk_dirs", nargs="+")
    s = sub.add_parser("summary")
    s.add_argument("out_jsonl")
    ns = ap.parse_args()
    return cmd_run(ns) if ns.cmd == "run" else cmd_summary(ns)


if __name__ == "__main__":
    sys.exit(main())
