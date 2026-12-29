"""The thin line: one real Debian package from recorded feed to finalized weights on chain, and offline recomputation.

    uv run nomon thin --recorded DAY --out DIR --network testnet --round N --bundle BUNDLE --wallet VALIDATOR
    uv run python -m nomon.thin --recompute DIR

docs/engine.md, sections 1, 5, 6 and 7, and docs/formats.md, sections 1 to 8. Every intermediate file (both `.deb`
packages, both unpacked tree streams, all four start-line bundle files, the patch and every canonical JSON record) is
stored by its plain SHA-256 under `<out>/sha256/<sha256>`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import bittensor as bt
from bittensor.keyfiles import KeyfileError
from bittensor.sp_core import Keypair

from spec.codes import Refused
from spec.cost import result_row, unpacker_share
from spec.entries import cutoff_block, enter, is_entry, season
from spec.formats import digest, dump, encode, load, rules_hash, spec_hash, tagged, write_text
from spec.params import domains
from spec.params import load as load_params
from spec.records import NO_ENTRY
from spec.rewards import credit
from spec.tasks import eligible, fix, order
from spec.weights import to_u16

from .chain import Block, Chain
from .fetch import PARTS, _sync, download, local
from .jail import JailRefused
from .job import CannotStart, File, Runner, check_codec, find_runner, run_task
from .journal import rebuild
from .publisher import Publisher
from .score import is_ours
from .sources.tasks import (
    _assemble_tasks,
    _prepare_candidate,
    candidates_of,
    check_receipt_law,
    read_recorded,
    tree_tool_hash,
)

ROOT = Path(__file__).resolve().parent.parent
NETWORKS = ROOT / "networks.toml"
MAINNET_GENESIS = bt.settings.FINNEY_GENESIS_HASH


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    _sync(path.parent)


def _store_bytes(cas: Path, data: bytes) -> File:
    sha = hashlib.sha256(data).hexdigest()
    dest = cas / sha
    if dest.exists():
        return _read_cas(cas, sha, len(data))
    _atomic_write(dest, data)
    return File(dest, len(data), sha)


def _store_path(cas: Path, path: Path) -> File:
    with path.open("rb") as src:
        sha = hashlib.file_digest(src, "sha256").hexdigest()
    dest = cas / sha
    if not dest.exists():
        cas.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cas, delete_on_close=False) as tmp:
            with path.open("rb") as src:
                shutil.copyfileobj(src, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name, dest)
        _sync(cas)
    return _read_cas(cas, sha, path.stat().st_size)


def _read_cas(cas: Path, expected_sha: str, expected_size: int) -> File:
    target = cas / expected_sha
    if target.is_symlink() or not target.is_file():
        raise Refused("F_UNREACHABLE", f"missing object {expected_sha}")
    with target.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != expected_sha:
            raise Refused("F_HASH", expected_sha)
    if target.stat().st_size != expected_size:
        raise Refused("F_SIZE", expected_sha)
    return File(target, expected_size, expected_sha)


def _save(folder: Path, name: str, value) -> bytes:
    raw = dump(name, value)
    _store_bytes(folder / "sha256", raw)
    path = folder / f"{name}.json"
    if path.exists() and path.read_bytes() != raw:
        raise Refused("C_MISMATCH", f"another {path.name} is already on disk")
    if not path.exists():
        _atomic_write(path, raw)
    return raw


def _stage_given_bundle(folder: Path, cas: Path, bundles_dir: Path, p: dict[str, int]) -> tuple[Path, str, dict]:
    domains_str, manifest_hash = local(folder, None, p)
    if "n" not in domains_str:
        raise CannotStart(f"bundle {folder} does not enter native software ({domains_str})")
    manifest_bytes = (folder / "manifest.json").read_bytes()
    manifest = load("manifest", manifest_bytes, p["max_manifest_bytes"])
    dest = bundles_dir / manifest_hash
    for name in PARTS:
        content = (folder / name).read_bytes()
        _store_bytes(cas, content)
        _atomic_write(dest / name, content)
    _store_bytes(cas, manifest_bytes)
    _atomic_write(dest / "manifest.json", manifest_bytes)
    return dest, manifest_hash, manifest


def select_one(candidates: list[dict], cutoff: Block, draw: Block, out: Path, p: dict, get=download) -> dict:
    """Follow the real draw up to the first usable Debian pair. No evidence is awarded for this sample."""
    if draw.number != cutoff.number + p["round_blocks"]:
        raise Refused("I_LIST", "wrong selection block")
    for item in candidates:
        eligible(item, cutoff.time, p)
        if item["source"] != "debian":
            raise Refused("T_TERMS", "expected only Debian candidates")
    drawn = {"native": order(candidates, draw.hash)["native"]}
    outcomes, found = {}, {}
    cas = out / "sha256"
    with tempfile.TemporaryDirectory(prefix="nomon-debian-") as scratch:
        work = Path(scratch)
        while (state := fix(drawn, outcomes, cutoff.time, p))["needed"] is not None:
            domain, pos = key = state["needed"]
            row = drawn[domain][pos]
            with tempfile.TemporaryDirectory(dir=work) as name:
                slot = Path(name)

                def keep(url, dest, limit, deadline, params, *, here=slot, old=row["old_files"][0][0]):
                    get(url, dest, limit, deadline, params)
                    (here / ("old" if url == old else "new")).hardlink_to(dest)

                try:
                    info = _prepare_candidate(row, slot, p, keep, True)
                except Refused as error:
                    outcomes[key] = (error.code, None)
                    found[key] = getattr(error, "found_sha256", None)
                    continue
                for side in ("old", "new"):
                    for suffix in ("", ".tree"):
                        _store_path(cas, slot / (side + suffix))
                state["tasks"][domain].append(pos)
                tasks = _assemble_tasks(drawn, state, {key: info}, found, work, False)
                _save(out, "tasks", tasks)
                return tasks["tasks"][0]
    raise Refused("T_FEW", "no usable Debian update in the committed list")


def _score_pair(
    runner: Runner,
    bundle_dir: Path,
    manifest: dict,
    old_tree: File,
    new_tree: File,
    round_: int,
    cas: Path,
    p: dict[str, int],
    *,
    jailed: bool,
) -> tuple[int, dict, dict]:
    modules = {name: File(bundle_dir / name, **manifest["files"][name]) for name in ("pack.wasm", "unpack.wasm")}
    if not is_ours(modules):
        raise CannotStart("only the reviewed start-line modules can run in the thin line")
    with tempfile.TemporaryDirectory(prefix="nomon-thin-run-") as scratch:
        work = Path(scratch)
        checked = check_codec(runner, modules, work / "check", p, without_jail=not jailed)
        if checked["code"] != "ok":
            raise Refused(checked["code"], "start-line bundle failed check_codec")
        charged = unpacker_share(checked["compressed"], p)
        packed, unpacked = run_task(runner, modules, old_tree, new_tree, work / "task", p, without_jail=not jailed)
        place = {"domain": "native", "entry": "start:native", "index": 0, "role": "start", "round": round_}
        judged = result_row(place, new_tree.sha256, charged, packed, unpacked, p)
        if judged["code"] != "ok":
            raise Refused(judged["code"], f"task run ended with {judged['code']}")
        patch_file = _store_path(cas, work / "task/pack/out/out")
        out_file = _store_path(cas, work / "task/unpack/out/out")
        if patch_file.sha256 != judged["patch_sha256"] or out_file.sha256 != new_tree.sha256:
            raise Refused("X_HASH", "stored patch or unpacked output digest mismatch")
        measured = {
            "pack_ms": packed.get("run_ms"),
            "pack_peak_bytes": packed.get("memory"),
            "unpack_ms": (unpacked or {}).get("run_ms"),
            "unpack_peak_bytes": (unpacked or {}).get("memory"),
        }
        return charged, judged, measured


def evaluate(out: Path, bundle: Path, task: dict, round_: int, network: str, netuid: int, p: dict) -> tuple[dict, dict]:
    """Run on the machine with the jail. No wallet or publisher is needed here."""
    cas = out / "sha256"
    b_dir, manifest_hash, manifest = _stage_given_bundle(bundle, cas, out / "bundles", p)
    runner = find_runner()
    jailed = sys.platform == "linux"
    if network == "testnet":
        pinned = (ROOT / "codecs/start/native/MODULES.sha256").read_text().splitlines()
        if not jailed or any(manifest["files"][name]["sha256"] != sha for sha, name in map(str.split, pinned)):
            raise CannotStart("testnet requires the native start line in a Linux jail")
    before, after = (_read_cas(cas, task[side + "_tree_sha256"], task[side + "_tree_bytes"]) for side in ("old", "new"))
    charged, result, measured = _score_pair(runner, b_dir, manifest, before, after, round_, cas, p, jailed=jailed)
    receipt = {
        "bundle": manifest_hash,
        "charged_bytes": charged,
        "entry_rules": rules_hash(),
        "fuel": runner.fuel,
        "netuid": netuid,
        "network": network,
        "result": {k: v for k, v in result.items() if k != "v"},
        "rules": rules_hash(),
        "runner": hashlib.sha256(runner.program.read_bytes()).hexdigest(),
        "spec": spec_hash(),
        "task": task,
        "terms": manifest["terms"],
        "v": 1,
        "wasmtime": runner.wasmtime,
    }
    check_receipt_law(receipt)
    _save(out, "receipt", receipt)
    _save(out, "results", [result])
    measurement = measured | _measurement_keys(result)
    _save(out, "measured", [measurement | {"machine": runner.target}])
    return receipt, measured


def _measurement_keys(result):
    return {k: result[k] for k in ("entry", "domain", "index", "round", "fuel_pack", "fuel_unpack")} | {"v": 1}


def _network(chain: Chain, wallet, test_miner: str | None) -> str:
    net = chain.network
    testnet = tomllib.loads(NETWORKS.read_text())["testnet"]
    if net["genesis"] == MAINNET_GENESIS:
        raise Refused("W_CHECK", "no mainnet signatures")
    if net["genesis"] == testnet["genesis"]:
        if test_miner is not None:
            raise Refused("W_CHECK", "no test records on testnet")
        if net != testnet:
            raise Refused("I_CHAIN", "wrong test network")
    if wallet.hotkey.ss58_address != net["validators"][0]["hotkey"]:
        raise Refused("W_CHECK", "only validator 1 makes the lists")
    if net == testnet:
        return "testnet"
    return "localnet-test" if test_miner else "localnet"


def _build_record_book(
    round_: int,
    manifest_hash: str,
    p: dict[str, int],
    *,
    test_miner: str | None,
    test_gain_ppm: int,
) -> list[dict]:
    if test_miner is None:
        return []
    start_row = {
        "bundle": manifest_hash,
        "credit_ppm": None,
        "decay_ppb": None,
        "domain": "native",
        "entry": "start:native",
        "gain_ppm": None,
        "hotkey": None,
        "kind": "start",
        "previous": None,
        "reason": None,
        "round": round_,
        "sequence": 0,
        "v": 1,
    }
    rec_row = start_row | {
        "credit_ppm": credit(test_gain_ppm),
        "decay_ppb": p["decay_ppb"],
        "entry": f"{test_miner}:0",
        "gain_ppm": test_gain_ppm,
        "hotkey": test_miner,
        "kind": "record",
        "previous": digest("record", encode(start_row)),
        "sequence": 1,
    }
    return [start_row, rec_row]


def _read(folder: Path, kind: str, p: dict):
    return load(kind, (folder / f"{kind}.json").read_bytes(), p["max_round_file_bytes"])


def _commit(pub: Publisher, text: str, deadline: int) -> int:
    block = pub.commit(text, deadline)
    if block is None or block > deadline:
        raise Refused("I_LIST", f"missed {text[:3]} deadline {deadline}")
    return block


def _write_plans(out: Path, pub: Publisher, receipt: dict, at: Block, p: dict, test_miner: str | None, gain: int):
    round_ = receipt["result"]["round"]
    network = pub.chain.network
    registered = pub.chain.hotkeys(at)
    owner = pub.chain.owner_hotkey(at)
    team = [row["hotkey"] for row in network.get("miners", [])]
    if test_miner is not None and (test_miner not in registered or test_miner == owner):
        raise Refused("W_CHECK", "test miner is not a registered non-owner")
    records = _build_record_book(round_, receipt["bundle"], p, test_miner=test_miner, test_gain_ppm=gain)
    _save(out, "records", records)
    version_key = tomllib.loads((ROOT / "deploy/settings/testnet.toml").read_text())["hyperparameters"][
        "weights_version"
    ]
    book = {
        "label": "test" if test_miner is not None else "empty",
        "network": receipt["network"],
        "owner": owner,
        "plan_block": at.number,
        "plan_hash": at.hash,
        "records": records,
        "registered": registered,
        "round": round_,
        "team": team,
        "v": 1,
        "validator": pub.wallet.hotkey.ss58_address,
        "version_key": version_key,
    }
    _atomic_write(out / "book.json", encode(book))
    _store_bytes(out / "sha256", encode(book))
    proposed = rebuild(book, {}, {"native"}, p, domains())
    _save(out, "weights", proposed)
    return proposed, owner


def _hashes(out: Path) -> dict:
    files = ("tasks", "results", "candidates", "bundles", "records", "weights", "receipt", "book")
    return {f"{k}.json": digest(k, (out / f"{k}.json").read_bytes()) for k in files}


def _round_record(out: Path, receipt: dict, cutoff: Block, selection: Block, plan: Block) -> bytes:
    row = {
        "corrects": None,
        "cutoff_block": cutoff.number,
        "cutoff_hash": cutoff.hash,
        "files": _hashes(out),
        "netuid": receipt["netuid"],
        "network": receipt["network"],
        "own": digest("measured", (out / "measured.json").read_bytes()),
        "plan_block": plan.number,
        "previous": None,
        "previous_chain": None,
        "reason": None,
        "round": receipt["result"]["round"],
        "rules": receipt["rules"],
        "runner": receipt["runner"],
        "selection_block": selection.number,
        "selection_hash": selection.hash,
        "spec": receipt["spec"],
        "state": "published",
        "v": 1,
        "wasmtime": receipt["wasmtime"],
    }
    return _save(out, "round", row)


def _sample(out: Path, p: dict) -> dict:
    receipt = _read(out, "receipt", p)
    check_receipt_law(receipt)
    result = receipt["result"]
    expected = {"code": "ok", "role": "start", "entry": "start:native", "index": 0, "domain": "native"}
    if not expected.items() <= result.items() or receipt["task"]["tree_tool"] != tree_tool_hash():
        raise Refused("C_MISMATCH", "not a successful start-line result")
    if (receipt["entry_rules"], receipt["rules"], receipt["spec"]) != (rules_hash(), rules_hash(), spec_hash()):
        raise Refused("C_MISMATCH", "rules or spec differ from the receipt")
    if _read(out, "tasks", p)["tasks"] != [receipt["task"]] or _read(out, "results", p) != [result | {"v": 1}]:
        raise Refused("C_MISMATCH", "receipt does not match tasks and results")
    measured = _read(out, "measured", p)
    if len(measured) != 1 or not _measurement_keys(result).items() <= measured[0].items():
        raise Refused("C_MISMATCH", "wrong or missing job measurement")
    if None in measured[0].values():
        raise Refused("C_MISMATCH", "incomplete job measurement")
    return receipt


def publish_sample(
    out: Path,
    pub: Publisher,
    cutoff: Block,
    selection: Block,
    at: Block,
    p: dict,
    *,
    test_miner: str | None = None,
    test_gain_ppm: int = 50_000,
) -> dict:
    """Sign the sample and queue both plans before either leaves."""
    receipt = _sample(out, p)
    result = receipt["result"]
    round_ = result["round"]
    net = pub.chain.network
    label = _network(pub.chain, pub.wallet, test_miner)
    if (receipt["netuid"], receipt["network"]) != (net["netuid"], label):
        raise Refused("C_MISMATCH", "sample network does not match")
    first = cutoff_block(round_, net["first_cutoff"], p)
    if (cutoff.number, selection.number, at.number) != (first, first + p["round_blocks"], first + p["plan_block"]):
        raise Refused("I_CHAIN", "wrong cutoff, draw or plan block")
    verify_job(out, receipt, find_runner(), p)
    proposed, owner = _write_plans(out, pub, receipt, at, p, test_miner, test_gain_ppm)
    summary = _round_record(out, receipt, cutoff, selection, at)
    for plan in proposed:
        pub.dry_run(plan, owner)
    for kind, data in (("receipt", dump("receipt", receipt)), ("round", summary)):
        _atomic_write(out / f"{kind}.sig", (pub.sign(data, kind) + "\n").encode())
    pub.publish(proposed, owner)
    rows = pub.chain_rows(round_)
    chain_data = _save(out, "chain", rows)
    run = {
        "cost": result["cost"],
        "round": round_,
        "network": receipt["network"],
        "mechanisms": {str(m): pub.metadata(round_, m) for m in (0, 1)},
        "chain": digest("chain", chain_data),
        "summary": digest("round", summary),
        "validator": pub.wallet.hotkey.ss58_address,
    }
    raw = encode(run)
    _store_bytes(out / "sha256", raw)
    _atomic_write(out / "run.json", raw)
    _atomic_write(out / "run.sig", (pub.sign(raw, "run") + "\n").encode())
    return run


def _unopened(chain: Chain, round_: int, p: dict) -> list[dict]:
    """Before the first opening, list all commitments at their original cutoff, including refusals."""
    if not 0 <= round_ < p["sealed_rounds"]:
        raise Refused("I_LIST", "a round with opening entries needs the full validator")
    net = chain.network
    team = {item["hotkey"] for item in net.get("miners", [])}
    rows, counted = [], set()
    for number in range(round_ + 1):
        cutoff = chain.block(cutoff_block(number, net["first_cutoff"], p))
        keys = chain.hotkeys(cutoff)
        owner = chain.owner_hotkey(cutoff)
        for item in chain.entries(cutoff, p):
            if not is_entry(item["fields"]):
                continue
            key, block = item["hotkey"], item["block"]
            ticket = (season(number, p), key)
            reason = None
            try:
                enter(item["fields"], key in keys, ticket in counted, cutoff.time, net["block_seconds"], p)
            except Refused as error:
                reason = error.code
            if reason not in NO_ENTRY:
                counted.add(ticket)
            rows.append(
                {
                    "block": block,
                    "block_hash": chain.block(block).hash,
                    "cutoff_round": number,
                    "entry": f"{key}:{block}",
                    "hotkey": key,
                    "team": int(key == owner or key in team),
                    "rules": rules_hash(),
                    "reason": reason,
                    "state": "refused" if reason else "committed",
                    "domains": None,
                    "manifest": None,
                    "mirror": None,
                    "charged_bytes": None,
                    "v": 1,
                }
            )
    return sorted(rows, key=lambda row: (row["block"], row["hotkey"]))


def run_thin(
    *,
    recorded: Path,
    out: Path,
    chain: Chain,
    p: dict,
    wallet: Any,
    bundle_folder: Path,
    round_number: int,
    test_miner: str | None = None,
    test_gain_ppm: int = 50_000,
    get: Callable = download,
) -> dict:
    """Resume at the same numbered cutoff. An early invocation stops at the next non-final block."""
    net = chain.network
    label = _network(chain, wallet, test_miner)
    cutoff = chain.block(cutoff_block(round_number, net["first_cutoff"], p))
    close = chain.block(cutoff.number + p["list_block"])
    raw = read_recorded([recorded], ["debian"])
    candidates = candidates_of(raw, cutoff.time, close_time=close.time, p=p)
    if not candidates:
        raise Refused("T_FEW", "no eligible Debian candidates")
    out.mkdir(exist_ok=True, parents=True)
    pub = Publisher(out / "outbox.db", chain, wallet)
    bundles = _unopened(chain, round_number, p)
    texts = [digest(k, _save(out, k, v)) for k, v in (("candidates", candidates), ("bundles", bundles))]
    _commit(pub, write_text("l", round_number, *texts), cutoff.number + p["list_deadline_block"])
    draw = chain.block(cutoff.number + p["round_blocks"])
    if not (out / "tasks.json").exists():
        select_one(candidates, cutoff, draw, out, p, get)
    tasks = _read(out, "tasks", p)
    (task,) = tasks["tasks"]
    task_hash = digest("tasks", dump("tasks", tasks))
    _commit(pub, write_text("t", round_number, task_hash), cutoff.number + p["start_block"])
    if not (out / "measured.json").exists():
        evaluate(out, bundle_folder, task, round_number, label, net["netuid"], p)
    receipt = _sample(out, p)
    if receipt["result"]["round"] != round_number or receipt["netuid"] != net["netuid"]:
        raise Refused("C_MISMATCH", "another round occupies the sample folder")
    results = digest("results", (out / "results.json").read_bytes())
    seen = tagged("seen", wallet.hotkey.ss58_address, results)
    _commit(pub, write_text("s", round_number, seen), cutoff.number + p["publish_block"])
    at = chain.block(cutoff.number + p["plan_block"])
    return publish_sample(out, pub, cutoff, draw, at, p, test_miner=test_miner, test_gain_ppm=test_gain_ppm)


def _check_signature(folder: Path, name: str, validator: str):
    raw = (folder / f"{name}.json").read_bytes()
    signature = bytes.fromhex((folder / f"{name}.sig").read_text().strip())
    if not Keypair(ss58_address=validator).verify(bytes.fromhex(digest(name, raw)), signature):
        raise Refused("C_MISMATCH", f"{name}.sig does not match its file")


def verify_job(folder: Path, receipt: dict, runner: Runner, p: dict) -> None:
    """Rebuild trees and the patch, without network access. Binary hashes may differ across architectures."""
    task, cas = receipt["task"], folder / "sha256"
    if (receipt["fuel"], receipt["wasmtime"]) != (runner.fuel, runner.wasmtime):
        raise Refused("B_MANIFEST", "runner version or fuel differs")
    archives = {url: _read_cas(cas, sha, size) for url, size, sha, _ in task["old_files"] + task["new_files"]}

    def offline(url, path, *_):
        shutil.copyfile(archives[url].path, path)

    with tempfile.TemporaryDirectory(prefix="nomon-replay-") as tmp:
        work = Path(tmp)
        info = _prepare_candidate(task, work, p, offline, True)
        if any(task[k] != value for k, value in info.items()):
            raise Refused("F_HASH", "recomputed Debian trees or licence differ")
        bundle = folder / "bundles" / receipt["bundle"]
        if local(bundle, None, p)[1] != receipt["bundle"]:
            raise Refused("F_HASH", "bundle digest differs")
        manifest = load("manifest", (bundle / "manifest.json").read_bytes(), p["max_manifest_bytes"])
        if manifest["terms"] != receipt["terms"]:
            raise Refused("B_MANIFEST", "wrong terms")
        old, new = (_read_cas(cas, task[k + "_tree_sha256"], task[k + "_tree_bytes"]) for k in ("old", "new"))
        result = receipt["result"]
        _read_cas(cas, result["patch_sha256"], result["patch_bytes"])
        charged, judged, _ = _score_pair(
            runner, bundle, manifest, old, new, result["round"], work / "cas", p, jailed=sys.platform == "linux"
        )
    if (charged, judged) != (receipt["charged_bytes"], result | {"v": 1}):
        raise Refused("X_HASH", "recomputed cost, fuel or patch digest differs")


def _verify_book(folder: Path, receipt: dict, book: dict, p: dict):
    records = _read(folder, "records", p)
    if records != book["records"] or book["round"] != receipt["result"]["round"]:
        raise Refused("F_HASH", "record book disagrees with sample")
    if receipt["network"] == "localnet-test":
        if book["label"] != "test" or not records:
            raise Refused("W_CHECK", "missing test label or records")
    elif records or book["label"] != "empty":
        raise Refused("W_CHECK", "one sample cannot prove a gain")
    weights_ = rebuild(book, {}, {"native"}, p, domains())
    if weights_ != _read(folder, "weights", p):
        raise Refused("W_CHECK", "recomputed weights differ")
    return weights_, _verify_readings(folder, weights_, book, p)


def _verify_readings(folder: Path, proposed: list[dict], book: dict, p: dict):
    # The sample has no successor to authenticate chain.json. The validator signs its hash in run.json.
    run = json.loads((folder / "run.json").read_bytes())
    rows = _read(folder, "chain", p)
    if run["chain"] != digest("chain", dump("chain", rows)) or run["summary"] != digest(
        "round", (folder / "round.json").read_bytes()
    ):
        raise Refused("W_UNCONFIRMED", "read-back is for a different publication")
    wanted, vectors = [], []
    for m, plan in enumerate(proposed):
        meta = run["mechanisms"][str(m)]
        registered = meta["attempt"]["registered"]
        vector = to_u16({hk: value for hk, value, _ in plan["rows"]}, registered, book["owner"])
        vectors.append(vector)
        for uid, value in vector.items():
            wanted.append((m, uid, registered[uid], value, value, meta["confirmed_block"]))
    actual = [(x["mechanism"], x["uid"], x["hotkey"], x["planned"], x["returned"], x["block"]) for x in rows]
    if actual != wanted or any(x["block"] < book["plan_block"] for x in rows):
        raise Refused("W_UNCONFIRMED", "chain rows differ from the two vectors")
    return vectors


def recompute(folder: Path) -> dict:
    """A missing signature, missing chain rows or an altered input is never a match."""
    book = json.loads((folder / "book.json").read_bytes())
    validator = book["validator"]
    if book["network"] == "testnet":
        network = tomllib.loads(NETWORKS.read_text())["testnet"]
        validator = network["validators"][0]["hotkey"]
        if validator != book["validator"]:
            raise Refused("C_MISMATCH", "unexpected validator")
    for name in ("round", "receipt", "run"):
        _check_signature(folder, name, validator)
    p = load_params("localnet" if book["network"] in ("localnet", "localnet-test") else "testnet")
    summary = _read(folder, "round", p)
    receipt = _sample(folder, p)
    if summary["files"] != _hashes(folder) or summary["own"] != digest(
        "measured", (folder / "measured.json").read_bytes()
    ):
        raise Refused("F_HASH", "signed file digests differ")
    if receipt["network"] != book["network"] or summary["plan_block"] != book["plan_block"]:
        raise Refused("C_MISMATCH", "wrong network or plan block")
    runner = find_runner()
    verify_job(folder, receipt, runner, p)
    weight_plans, u16_rows = _verify_book(folder, receipt, book, p)
    return receipt["result"] | {
        "jail": int(sys.platform == "linux"),
        "machine": runner.target,
        "receipt_digest": digest("receipt", dump("receipt", receipt)),
        "u16": u16_rows,
        "weights": weight_plans,
    }


def add_arguments(parser: argparse.ArgumentParser, networks: dict) -> None:
    parser.add_argument("--recompute", type=Path, metavar="DIR", help="check a completed sample offline")
    parser.add_argument("--recorded", type=Path, help="recorded day with debian.candidates.jsonl")
    parser.add_argument("--out", type=Path, help="folder for the receipt and durable outbox")
    parser.add_argument("--network", choices=networks.keys() & {"testnet"})
    parser.add_argument("--wallet", help="validator wallet")
    parser.add_argument("--bundle", type=Path, help="reviewed native start-line bundle")
    parser.add_argument("--round", dest="round_", type=int, help="round number to run or resume")


def run_cli(args: argparse.Namespace, networks: dict) -> int:
    try:
        if args.recompute is not None:
            ans = recompute(args.recompute)
        else:
            if None in (args.recorded, args.out, args.bundle, args.network, args.wallet, args.round_):
                raise CannotStart("give --recorded, --out, --bundle, --network, --wallet and --round")
            net = networks[args.network]
            wallet = bt.Wallet(
                name=args.wallet,
                hotkey="default",
                path=os.environ.get("BT_WALLET_PATH") or str(Path.home() / ".bittensor/wallets"),
            )
            ans = run_thin(
                recorded=args.recorded,
                out=args.out,
                chain=Chain(net),
                p=load_params(args.network),
                wallet=wallet,
                bundle_folder=args.bundle,
                round_number=args.round_,
            )
        print(json.dumps(ans, sort_keys=True))
        return 0
    except (ValueError, KeyError, bt.BittensorError) as err:
        print(err, file=sys.stderr)
        return 1
    except (CannotStart, JailRefused, OSError, KeyfileError) as err:
        print(err, file=sys.stderr)
        return 2


def main() -> int:
    networks = tomllib.loads(NETWORKS.read_text())
    parser = argparse.ArgumentParser(prog="python -m nomon.thin", description="Run or recompute the thin line.")
    add_arguments(parser, networks)
    return run_cli(parser.parse_args(), networks)


if __name__ == "__main__":
    sys.exit(main())
