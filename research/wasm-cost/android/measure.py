"""Measure codecs/start/android on the 16 study pairs and >=16 fresh untuned F-Droid pairs across two processors.

    python3 research/wasm-cost/android/measure.py prepare-fresh FRESH_JSONL OUT_LAB APK_DIR...
    python3 research/wasm-cost/android/measure.py run RUNNER BUILD WORK RESULTS LAB... [--at-once 1]
    python3 research/wasm-cost/android/measure.py baselines RUNNER ANDROID_BUILD NATIVE_BUILD FALLBACK_BUILD BIN WORK OUT_JSONL LAB...
    python3 research/wasm-cost/android/measure.py table MAC_JSONL SERVER_JSONL [--baselines BASELINES_JSONL]

Needs Python 3.11+ standard library only so the exact same script runs on macOS arm64 and Debian 13 x86-64.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
RULES_PATH = HERE / "rules.toml" if (HERE / "rules.toml").is_file() else REPO / "rules.toml"
RULES = tomllib.loads(RULES_PATH.read_text())
JOBS = ("pack", "unpack")
MIB = 1 << 20
UNPACKER_SHARE_PPM = RULES["param"]["unpacker_share_ppm"]["value"]
FUEL_PACK_FIXED = RULES["param"]["fuel_pack_fixed"]["value"]
FUEL_PACK_PER_MIB = RULES["param"]["fuel_pack_per_mib"]["value"]
FUEL_UNPACK_FIXED = RULES["param"]["fuel_unpack_fixed"]["value"]
FUEL_UNPACK_PER_MIB = RULES["param"]["fuel_unpack_per_mib"]["value"]
GUEST_MEM_LIMIT = RULES["param"]["guest_memory_bytes"]["value"]
MAX_PACKER_BYTES = RULES["param"]["max_packer_bytes"]["value"]
MAX_UNPACKER_BYTES = RULES["param"]["max_unpacker_bytes"]["value"]

LIMITS = {
    "compile_ms": 1000 * RULES["param"]["max_compile_seconds"]["value"],
    "fuel": str(10**15),
    "memory": GUEST_MEM_LIMIT,
    "wall_ms": 14_400_000,
}
RSS_UNIT = 1 if sys.platform == "darwin" else 1024


def sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run_proc(*command) -> tuple[int, str, int, int]:
    proc = subprocess.Popen([str(c) for c in command], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    err = proc.stderr.read() if proc.stderr is not None else ""
    _, status, usage = os.wait4(proc.pid, 0)
    code = os.waitstatus_to_exitcode(status)
    return code, err, round(1000 * (usage.ru_utime + usage.ru_stime)), usage.ru_maxrss * RSS_UNIT


def run_native(program: Path, first: Path, second: Path, out: Path) -> dict:
    code, err, ms, rss = run_proc(program, first, second, out)
    if code != 0:
        raise ValueError(f"{program.name} failed ({code}): {err}")
    return {"cpu_ms": ms, "rss": rss, "sha256": sha256(out), "size": out.stat().st_size}


def unpacker_charge(zstd19_bytes: int) -> int:
    return -(-(zstd19_bytes * UNPACKER_SHARE_PPM) // 1_000_000)


def pair_mib(old_bytes: int, new_bytes: int) -> int:
    return -(-(old_bytes + new_bytes) // MIB)


class Host:
    def __init__(self, runner: Path, build: Path, work: Path):
        self.runner, self.build = runner, build
        self.version = json.loads(subprocess.run([runner, "version"], check=True, capture_output=True).stdout)
        self.modules = {job: sha256(build / f"{job}.wasm") for job in JOBS}
        self.has_native = all((build / job).is_file() for job in JOBS)
        with tempfile.TemporaryDirectory(dir=work) as td:
            self.checked = {job: self.check(job, Path(td)) for job in JOBS}

    def made(self, row: dict, pair: dict) -> bool:
        same = (row.get("modules"), row.get("runner")) == (self.modules, self.version)
        same_in = (row.get("old_sha256"), row.get("new_sha256")) == (pair["old_sha256"], pair["new_sha256"])
        ok = row.get("pack", {}).get("code") == "ok" and row.get("unpack", {}).get("code") == "ok"
        has_nat = not self.has_native or ("native_pack" in row and "native_unpack" in row)
        return same and same_in and ok and has_nat

    def run_job(self, kind: str, files: dict[str, Path], folder: Path, limits: dict, expect: str | None = None) -> dict:
        job_dir, out_dir = folder / f"job-{kind}", folder / f"out-{kind}"
        job_dir.mkdir()
        out_dir.mkdir()
        for name, path in files.items():
            (job_dir / name).symlink_to(path.resolve())
        mod_entry, *in_entries = ({"file": name, "sha256": sha256(path)} for name, path in files.items())
        payload = {
            "expect": expect,
            "inputs": in_entries,
            "kind": kind,
            "limits": limits,
            "module": mod_entry,
            "rules": self.version["fuel"],
            "v": 1,
        }
        (job_dir / "job.json").write_text(json.dumps(payload, sort_keys=True, separators=(",", ":")))
        t0 = time.monotonic()
        _, err, cpu_ms, rss = run_proc(self.runner, "run", job_dir, out_dir)
        res = json.loads((out_dir / "result.json").read_text())
        used = {"cpu_ms": cpu_ms, "wall_ms": round(1000 * (time.monotonic() - t0)), "rss": rss}
        return res | used | ({} if res["code"] == "ok" else {"error": err[-300:]})

    def check(self, kind: str, folder: Path) -> dict:
        mod = self.build / f"{kind}.wasm"
        sub = folder / kind
        sub.mkdir()
        res = self.run_job("check", {mod.name: mod}, sub, LIMITS | {"output": 0})
        if res["code"] != "ok":
            raise ValueError(f"{mod} refused by runner check: {res}")
        return {"bytes": mod.stat().st_size, "zstd19": res["compressed"], "compile_ms": res["compile_ms"]}

    def codec_pair(self, old: Path, new: Path, new_bytes: int, new_sha: str, folder: Path) -> tuple[dict, dict | None]:
        pack_res = self.run_job(
            "pack",
            {"module.wasm": self.build / "pack.wasm", "old": old, "second": new},
            folder,
            LIMITS | {"output": new_bytes},
        )
        unpack_res = None
        if pack_res["code"] == "ok":
            unpack_res = self.run_job(
                "unpack",
                {"module.wasm": self.build / "unpack.wasm", "old": old, "second": folder / "out-pack/out"},
                folder,
                LIMITS | {"output": new_bytes},
                expect=new_sha,
            )
        return pack_res, unpack_res


def load_labs(lab_Args: list[str]) -> list[tuple[str, Path, dict]]:
    out = []
    for raw in lab_Args:
        # Format Either KIND=PATH or PATH (discovers pairs/apk.jsonl -> study, pairs/fresh.jsonl -> fresh)
        if "=" in raw:
            kind, p_str = raw.split("=", 1)
            lab = Path(p_str).resolve()
            pfile = lab / "pairs" / f"{kind}.jsonl"
            sub = kind
        else:
            lab = Path(raw).resolve()
            if (lab / "pairs/apk.jsonl").is_file():
                kind, sub, pfile = "study", "apk", lab / "pairs/apk.jsonl"
            else:
                kind, sub, pfile = "fresh", "fresh", lab / "pairs/fresh.jsonl"
        for line in pfile.read_text().splitlines():
            if line.strip():
                row = json.loads(line)
                row["_sub"] = sub
                out.append((kind, lab, row))
    return out


def prepare_fresh(args: argparse.Namespace) -> int:
    sys.path.insert(0, str(REPO))
    from nomon import tree as nomon_tree
    from spec import params

    fresh_rows = [json.loads(l) for l in Path(args.fresh_jsonl).read_text().splitlines() if l.strip()]
    out_lab = Path(args.out_lab).resolve()
    apk_dirs = [Path(d).resolve() for d in args.apk_dirs]
    data_dir = out_lab / "data/fresh"
    pairs_dir = out_lab / "pairs"
    data_dir.mkdir(parents=True, exist_ok=True)
    pairs_dir.mkdir(parents=True, exist_ok=True)
    p = params.load("testnet")
    limit = p["max_task_bytes"]

    def find_apk(sha: str) -> Path:
        for d in apk_dirs:
            if (d / sha).is_file():
                return d / sha
            if (d / f"{sha}.apk").is_file():
                return d / f"{sha}.apk"
        raise FileNotFoundError(sha)

    pair_records = []
    for item in fresh_rows:
        fam = item["package"]
        old_apk = find_apk(item["old"]["sha256"])
        new_apk = find_apk(item["new"]["sha256"])
        old_out = data_dir / f"{fam}.old"
        new_out = data_dir / f"{fam}.new"
        o_info = nomon_tree.unpack("apk", old_apk, old_out, limit, p)
        n_info = nomon_tree.unpack("apk", new_apk, new_out, limit, p)
        pair_records.append(
            {
                "domain": "apk",
                "family": fam,
                "old_version": item["old"]["version"],
                "new_version": item["new"]["version"],
                "old_apk_sha256": item["old"]["sha256"],
                "new_apk_sha256": item["new"]["sha256"],
                "old_bytes": o_info["bytes"],
                "old_sha256": o_info["sha256"],
                "new_bytes": n_info["bytes"],
                "new_sha256": n_info["sha256"],
                "shipped": item["new"]["size"],
            }
        )
        print(f"prepared fresh/{fam}: old={o_info['bytes']:,} B -> new={n_info['bytes']:,} B", flush=True)

    (pairs_dir / "fresh.jsonl").write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in pair_records),
        encoding="utf-8",
    )
    print(f"Prepared {len(pair_records)} fresh held-out pairs in {out_lab}", flush=True)
    return 0


def measure_one(host: Host, work: Path, kind: str, lab: Path, pair: dict) -> dict:
    sub = pair["_sub"]
    fam = pair["family"]
    old = lab / "data" / sub / f"{fam}.old"
    new = lab / "data" / sub / f"{fam}.new"
    if (sha256(old), sha256(new)) != (pair["old_sha256"], pair["new_sha256"]):
        raise ValueError(f"{kind}/{fam}: tree SHA-256 mismatch")
    row = {
        "kind": kind,
        "family": fam,
        "old_bytes": pair["old_bytes"],
        "new_bytes": pair["new_bytes"],
        "old_sha256": pair["old_sha256"],
        "new_sha256": pair["new_sha256"],
        "shipped": pair.get("shipped", pair["new_bytes"]),
        "modules": host.modules,
        "module_sizes": host.checked,
        "runner": host.version,
    }
    with tempfile.TemporaryDirectory(dir=work) as td:
        folder = Path(td)
        pack_res, unpack_res = host.codec_pair(old, new, pair["new_bytes"], pair["new_sha256"], folder)
        row["pack"] = pack_res
        if unpack_res is not None:
            row["unpack"] = unpack_res
        if host.has_native:
            row["native_pack"] = run_native(host.build / "pack", old, new, folder / "nat.patch")
            row["native_unpack"] = run_native(host.build / "unpack", old, folder / "nat.patch", folder / "nat.tree")
    return row


def cmd_run(args: argparse.Namespace) -> int:
    runner = Path(args.runner).resolve()
    build = Path(args.build).resolve()
    work = Path(args.work).resolve()
    results = Path(args.results).resolve()
    work.mkdir(parents=True, exist_ok=True)
    results.parent.mkdir(parents=True, exist_ok=True)
    host = Host(runner, build, work)
    items = load_labs(args.labs)
    pair_by_key = {(kind, pair["family"]): pair for kind, _, pair in items}
    existing = {}
    if results.is_file():
        for line in results.read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                key = (r["kind"], r["family"])
                if key in pair_by_key and host.made(r, pair_by_key[key]):
                    existing[key] = r
    todo = [it for it in items if (it[0], it[2]["family"]) not in existing]
    todo.sort(key=lambda it: it[2]["old_bytes"] + it[2]["new_bytes"])
    print(f"{len(items)} pairs, {len(existing)} cached, {len(todo)} to measure", flush=True)
    with concurrent.futures.ThreadPoolExecutor(args.at_once) as pool:
        for row in pool.map(lambda it: measure_one(host, work, *it), todo):
            existing[(row["kind"], row["family"])] = row
            part = results.with_name(results.name + ".part")
            part.write_text("".join(json.dumps(existing[k], sort_keys=True) + "\n" for k in sorted(existing)))
            part.replace(results)
            p_sz = row["pack"].get("output", {}).get("size", -1)
            print(
                f"{row['kind']}/{row['family']}: pack={row['pack']['code']} ({p_sz:,} B) unpack={row.get('unpack', {}).get('code')}",
                flush=True,
            )
    return 0


def cmd_baselines(args: argparse.Namespace) -> int:
    runner = Path(args.runner).resolve()
    work = Path(args.work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    out_path = Path(args.out_jsonl).resolve()
    bin_dir = Path(args.bin_dir).resolve()

    hosts = {
        "android_start": Host(runner, Path(args.android_build).resolve(), work),
        "native_start": Host(runner, Path(args.native_build).resolve(), work),
        "hdiff_wasm_fallback": Host(runner, Path(args.fallback_build).resolve(), work),
    }
    shares = {k: unpacker_charge(h.checked["unpack"]["zstd19"]) for k, h in hosts.items()}
    print("Unpacker zstd-19 charges (1%):", shares, flush=True)

    items = load_labs(args.labs)
    pair_by_key = {(kind, pair["family"]): pair for kind, _, pair in items}

    pre_android = {}
    if args.android_results and Path(args.android_results).is_file():
        for line in Path(args.android_results).read_text().splitlines():
            if line.strip():
                ar = json.loads(line)
                key = (ar["kind"], ar["family"])
                pair = pair_by_key.get(key)
                if (
                    pair is not None
                    and ar.get("modules") == hosts["android_start"].modules
                    and (ar.get("old_sha256"), ar.get("new_sha256")) == (pair["old_sha256"], pair["new_sha256"])
                    and ar.get("pack", {}).get("code") == "ok"
                    and ar.get("unpack", {}).get("code") == "ok"
                ):
                    pre_android[key] = ar["pack"]["output"]["size"]

    existing = {}
    if out_path.is_file():
        for line in out_path.read_text().splitlines():
            if line.strip():
                er = json.loads(line)
                key = (er["kind"], er["family"])
                pair = pair_by_key.get(key)
                same_in = pair is not None and (
                    er.get("old_sha256") in (None, pair["old_sha256"])
                    and er.get("new_sha256") in (None, pair["new_sha256"])
                    and (er.get("old_bytes"), er.get("new_bytes")) == (pair["old_bytes"], pair["new_bytes"])
                )
                same_mods = er.get("modules") in (None, {k: h.modules for k, h in hosts.items()})
                if same_in and same_mods and er.get("unpacker_charge") == shares:
                    existing[key] = er

    out_path.parent.mkdir(parents=True, exist_ok=True)
    for kind, lab, pair in items:
        sub, fam = pair["_sub"], pair["family"]
        if (kind, fam) in existing:
            continue
        old = lab / "data" / sub / f"{fam}.old"
        new = lab / "data" / sub / f"{fam}.new"
        rec = {
            "kind": kind,
            "family": fam,
            "old_bytes": pair["old_bytes"],
            "new_bytes": pair["new_bytes"],
            "old_sha256": pair["old_sha256"],
            "new_sha256": pair["new_sha256"],
            "shipped": pair.get("shipped", pair["new_bytes"]),
            "modules": {k: h.modules for k, h in hosts.items()},
            "unpacker_charge": shares,
            "patch_bytes": {},
            "charged_cost": {},
        }
        with tempfile.TemporaryDirectory(dir=work) as td:
            folder = Path(td)
            for name, h in hosts.items():
                if name == "android_start" and (kind, fam) in pre_android:
                    psz = pre_android[(kind, fam)]
                else:
                    sub_f = folder / name
                    sub_f.mkdir()
                    p_res, u_res = h.codec_pair(old, new, pair["new_bytes"], pair["new_sha256"], sub_f)
                    if p_res["code"] != "ok" or not u_res or u_res["code"] != "ok":
                        raise RuntimeError(f"{name} failed on {kind}/{fam}: pack={p_res}, unpack={u_res}")
                    psz = p_res["output"]["size"]
                rec["patch_bytes"][name] = psz
                rec["charged_cost"][name] = psz + shares[name]

            out_file = folder / "tool.patch"
            if (bin_dir / "hdiffz").is_file():
                subprocess.run(
                    [bin_dir / "hdiffz", "-f", "-SD", "-p-4", "-m-4", "-c-lzma2-9-64m", old, new, out_file],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                rec["patch_bytes"]["hdiffz"] = out_file.stat().st_size
                rec["charged_cost"]["hdiffz"] = out_file.stat().st_size
            if (bin_dir / "bsdiff").is_file() and max(pair["old_bytes"], pair["new_bytes"]) <= (64 << 20):
                subprocess.run(
                    [bin_dir / "bsdiff", old, new, out_file],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                rec["patch_bytes"]["bsdiff"] = out_file.stat().st_size
                rec["charged_cost"]["bsdiff"] = out_file.stat().st_size
            if (bin_dir / "zstd").is_file():
                lvl = "-19" if max(pair["old_bytes"], pair["new_bytes"]) < 60 * MIB else "-12"
                subprocess.run(
                    [bin_dir / "zstd", "-q", "-f", "-T1", lvl, "--long=31", f"--patch-from={old}", new, "-o", out_file],
                    check=True,
                )
                rec["patch_bytes"]["zstd_patch"] = out_file.stat().st_size
                rec["charged_cost"]["zstd_patch"] = out_file.stat().st_size
        existing[(kind, fam)] = rec
        part = out_path.with_name(out_path.name + ".part")
        part.write_text(
            "".join(json.dumps(existing[k], sort_keys=True) + "\n" for k in sorted(existing)), encoding="utf-8"
        )
        part.replace(out_path)
        print(
            f"{kind}/{fam}: android={rec['charged_cost']['android_start']:,} "
            f"native={rec['charged_cost']['native_start']:,} "
            f"hdiff_wasm={rec['charged_cost']['hdiff_wasm_fallback']:,} "
            f"hdiffz={rec['patch_bytes'].get('hdiffz', -1):,}",
            flush=True,
        )
    return 0


def check_row_budget(row: dict) -> list[str]:
    errs = []
    key = f"{row['kind']}/{row['family']}"
    if row["module_sizes"]["pack"]["bytes"] > MAX_PACKER_BYTES:
        errs.append(f"{key}: pack.wasm exceeds max_packer_bytes")
    if row["module_sizes"]["unpack"]["bytes"] > MAX_UNPACKER_BYTES:
        errs.append(f"{key}: unpack.wasm exceeds max_unpacker_bytes")
    for job in JOBS:
        if row.get(job, {}).get("code") != "ok":
            errs.append(f"{key}: {job} ended with {row.get(job, {}).get('code')}")
            return errs
    if row["unpack"]["output"] != {"sha256": row["new_sha256"], "size": row["new_bytes"]}:
        errs.append(f"{key}: unpacked tree mismatch")
    if "native_pack" in row and row["native_pack"]["sha256"] != row["pack"]["output"]["sha256"]:
        errs.append(f"{key}: Wasm and native patch SHA-256 differ")
    if "native_unpack" in row and row["native_unpack"]["sha256"] != row["new_sha256"]:
        errs.append(f"{key}: native unpack SHA-256 mismatch")

    m = pair_mib(row["old_bytes"], row["new_bytes"])
    pack_allow = FUEL_PACK_FIXED + FUEL_PACK_PER_MIB * m
    unpack_allow = FUEL_UNPACK_FIXED + FUEL_UNPACK_PER_MIB * m
    if int(row["pack"]["fuel"]) > pack_allow:
        errs.append(f"{key}: pack fuel {row['pack']['fuel']} > limit {pack_allow}")
    if int(row["unpack"]["fuel"]) > unpack_allow:
        errs.append(f"{key}: unpack fuel {row['unpack']['fuel']} > limit {unpack_allow}")
    for job in JOBS:
        if row[job]["memory"] > GUEST_MEM_LIMIT:
            errs.append(f"{key}: {job} memory {row[job]['memory']} > guest_memory_bytes")
    return errs


def gmean(vals: list[float]) -> float:
    return math.exp(statistics.fmean(math.log(v) for v in vals))


def print_machine_table(path: str, rows: list[dict]) -> None:
    mach = rows[0]["pack"]["machine"]
    msz = rows[0]["module_sizes"]
    ucharge = unpacker_charge(msz["unpack"]["zstd19"])
    print(f"\n{path}: {len(rows)} pairs, machine={mach}")
    print(
        f"  pack.wasm: {msz['pack']['bytes']:,} B ({msz['pack']['zstd19']:,} B zstd-19) | "
        f"unpack.wasm: {msz['unpack']['bytes']:,} B ({msz['unpack']['zstd19']:,} B zstd-19, 1% charge = {ucharge:,} B)"
    )
    for kind in ("study", "fresh", "all"):
        sub = rows if kind == "all" else [r for r in rows if r["kind"] == kind]
        if not sub:
            continue
        tot_mib = sum(pair_mib(r["old_bytes"], r["new_bytes"]) for r in sub)
        tot_patch = sum(r["pack"]["output"]["size"] for r in sub)
        pfuel = [int(r["pack"]["fuel"]) / 1e9 for r in sub]
        ufuel = [int(r["unpack"]["fuel"]) / 1e9 for r in sub]
        pmem = max(r["pack"]["memory"] for r in sub) / MIB
        umem = max(r["unpack"]["memory"] for r in sub) / MIB
        print(
            f"  {kind:5} ({len(sub):2d} pairs, {tot_mib:4d} MiB): patches={tot_patch:,} B "
            f"(charged={tot_patch + ucharge * len(sub):,} B), pack_fuel={sum(pfuel):.1f}B "
            f"(max {max(pfuel):.1f}B, mem {pmem:.1f} MiB), unpack_fuel={sum(ufuel):.2f}B "
            f"(max {max(ufuel):.2f}B, mem {umem:.1f} MiB)"
        )


def cross_check_machines(files: list[list[dict]]) -> list[str]:
    errs = []
    first_map = {(r["kind"], r["family"]): r for r in files[0]}
    for idx, rows in enumerate(files[1:], start=2):
        cur_map = {(r["kind"], r["family"]): r for r in rows}
        for k in sorted(set(first_map) - set(cur_map)):
            errs.append(f"{k[0]}/{k[1]}: missing from file #{idx}")
        for k in sorted(set(cur_map) - set(first_map)):
            errs.append(f"{k[0]}/{k[1]}: unexpected extra pair in file #{idx}")
        shared = [r for r in rows if (r["kind"], r["family"]) in first_map]
        for r in shared:
            ref = first_map[(r["kind"], r["family"])]
            errs.extend(
                f"{r['kind']}/{r['family']}: {job}.{field} differs on file #{idx}"
                for job in JOBS
                for field in ("code", "fuel", "memory", "output")
                if r.get(job, {}).get(field) != ref.get(job, {}).get(field)
            )
        print(f"\nCross-processor check (#{idx}): {len(shared)} shared pairs compared.")
    return errs


def print_baseline_table(baselines_path: str) -> None:
    brows = [json.loads(l) for l in Path(baselines_path).read_text().splitlines() if l.strip()]
    print("\n=== Per-group compression comparison (charged cost, geometric mean ratio vs android_start) ===")
    for kind in ("study", "fresh", "all"):
        sub = brows if kind == "all" else [r for r in brows if r["kind"] == kind]
        if not sub:
            continue
        totals = {
            t: sum(r["charged_cost"].get(t, 0) for r in sub)
            for t in ("android_start", "native_start", "hdiff_wasm_fallback", "hdiffz")
        }
        r_nat = gmean([r["charged_cost"]["android_start"] / r["charged_cost"]["native_start"] for r in sub])
        r_fw = gmean([r["charged_cost"]["android_start"] / r["charged_cost"]["hdiff_wasm_fallback"] for r in sub])
        hz_vals = [
            r["charged_cost"]["android_start"] / r["charged_cost"]["hdiffz"]
            for r in sub
            if "hdiffz" in r["charged_cost"]
        ]
        w_nat = sum(1 for r in sub if r["charged_cost"]["android_start"] < r["charged_cost"]["native_start"])
        hz_part = "android/hdiffz_raw=n/a"
        if hz_vals:
            r_hz = gmean(hz_vals)
            w_hz = sum(1 for r in sub if r["charged_cost"]["android_start"] < r["charged_cost"].get("hdiffz", 10**18))
            hz_part = f"android/hdiffz_raw={r_hz:.3f} ({1 - r_hz:+.1%}, wins {w_hz}/{len(hz_vals)})"
        print(
            f"  {kind:5} ({len(sub):2d} pairs): total charged bytes android={totals['android_start']:,} "
            f"vs native={totals['native_start']:,} vs hdiff_wasm={totals['hdiff_wasm_fallback']:,} "
            f"vs hdiffz_raw={totals['hdiffz']:,} | gmean android/native={r_nat:.3f} "
            f"({1 - r_nat:+.1%} saved, wins {w_nat}/{len(sub)}), android/hdiff_wasm={r_fw:.3f} ({1 - r_fw:+.1%}), "
            f"{hz_part}"
        )


def cmd_table(args: argparse.Namespace) -> int:
    files = [[json.loads(l) for l in Path(p).read_text().splitlines() if l.strip()] for p in args.results]
    errs = [f"{p}: empty results file" for p, rows in zip(args.results, files) if not rows]
    errs.extend(e for rows in files for r in rows for e in check_row_budget(r))
    if errs:
        print("\nFAILURES:\n" + "\n".join(errs))
        return 1
    for path, rows in zip(args.results, files):
        print_machine_table(path, rows)
    if len(files) >= 2:
        errs.extend(cross_check_machines(files))
    if args.baselines:
        print_baseline_table(args.baselines)
    if errs:
        print("\nFAILURES:\n" + "\n".join(errs))
        return 1
    print("\nAll budget, exactness, and cross-processor equality checks passed.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    pf = sub.add_parser("prepare-fresh")
    pf.add_argument("fresh_jsonl")
    pf.add_argument("out_lab")
    pf.add_argument("apk_dirs", nargs="+")

    rn = sub.add_parser("run")
    rn.add_argument("runner")
    rn.add_argument("build")
    rn.add_argument("work")
    rn.add_argument("results")
    rn.add_argument("labs", nargs="+")
    rn.add_argument("--at-once", type=int, default=1)

    bl = sub.add_parser("baselines")
    bl.add_argument("runner")
    bl.add_argument("android_build")
    bl.add_argument("native_build")
    bl.add_argument("fallback_build")
    bl.add_argument("bin_dir")
    bl.add_argument("work")
    bl.add_argument("out_jsonl")
    bl.add_argument("labs", nargs="+")
    bl.add_argument("--android-results")

    tb = sub.add_parser("table")
    tb.add_argument("results", nargs="+")
    tb.add_argument("--baselines")

    ns = ap.parse_args()
    if ns.cmd == "prepare-fresh":
        return prepare_fresh(ns)
    if ns.cmd == "run":
        return cmd_run(ns)
    if ns.cmd == "baselines":
        return cmd_baselines(ns)
    return cmd_table(ns)


if __name__ == "__main__":
    sys.exit(main())
