"""Receipts, score rebuild verification (SCO-06), and hash-chained record book verification (REC-03).

`nomon verify` (WP-18) and independent checkers call `build_receipts`, `verify_receipt`, `verify_record_book`, and
`verify_round_dir` to recompute every score and confirm every published round file fail-closed.
"""

from pathlib import Path
from typing import Any

from bittensor.sp_core import Keypair

from spec.formats import RESULT_NUMBERS, digest, dump, encode, fits, load
from spec.params import load as parameters
from spec.records import saving

from .fetch import _read_regular
from .job import CannotStart, Runner
from .score import score
from .store import Store
from .versions import versions

FILE_LIMIT = parameters("testnet")["max_round_file_bytes"]
ROUND_LIMIT = 8_192  # bytes of round.json, which has about 1,700
ROUND_FILES = frozenset(
    ("tasks", "results", "evidence", "records", "state", "preferences", "weights", "candidates", "bundles")
)


class ReceiptMismatch(ValueError):
    """A receipt failed verification or disagreed with its rebuilt score."""


class RecordBookMismatch(ValueError):
    """A record book broke sequence numbering or its hash chain."""


def make_receipt(
    round_doc: dict[str, Any],
    result: dict[str, Any],
    task: dict[str, Any],
    bundle_info: dict[str, Any],
    *,
    fuel_hash: str,
) -> dict[str, Any]:
    """Build and validate one canonical `receipt` object (docs/formats.md, section 5)."""
    inner_result = {k: v for k, v in result.items() if k != "v"}
    receipt = {
        "bundle": bundle_info["manifest"],
        "charged_bytes": int(bundle_info["charged_bytes"]),
        "entry_rules": bundle_info.get("rules") or round_doc["rules"],
        "fuel": fuel_hash,
        "netuid": round_doc["netuid"],
        "network": round_doc["network"],
        "result": inner_result,
        "rules": round_doc["rules"],
        "runner": round_doc["runner"],
        "spec": round_doc["spec"],
        "task": task,
        "terms": bundle_info.get("terms"),
        "v": 1,
        "wasmtime": round_doc["wasmtime"],
    }
    dump("receipt", receipt)
    return receipt


def build_receipts(
    round_dir: Path,
    *,
    fuel_hash: str,
    start_bundles: dict[str, dict[str, Any]],
    past_tasks: dict[tuple[int, str, int], dict[str, Any]] | None = None,
    terms: dict[str, int] | None = None,
    max_bytes: int = FILE_LIMIT,
) -> list[dict[str, Any]]:
    """Build canonical receipts for every result row in a published round folder.

    `terms` holds the version of the terms that each manifest accepts, by its hash. bundles.json does not have it.
    """
    checked = verify_round_dir(round_dir, max_bytes=max_bytes)
    round_doc, files = checked["round"], checked["files"]
    if not files:
        return []
    tasks_doc, results_doc, bundles_doc = files["tasks"], files["results"], files["bundles"]

    tasks_by_key: dict[tuple[int, str, int], dict[str, Any]] = dict(past_tasks or {})
    for t in tasks_doc["tasks"]:
        tasks_by_key[round_doc["round"], t["domain"], t["index"]] = t
    bundles_by_entry = {b["entry"]: b for b in bundles_doc}

    out: list[dict[str, Any]] = []
    for res in results_doc:
        task = tasks_by_key.get((res["round"], res["domain"], res["index"]))
        if task is None:
            raise ReceiptMismatch(f"missing task ({res['round']}, {res['domain']}, {res['index']})")
        entry = res["entry"]
        if entry == f"start:{res['domain']}":
            binfo = start_bundles[res["domain"]]
        else:
            if entry not in bundles_by_entry:
                raise ReceiptMismatch(f"missing bundle entry {entry!r} in bundles.json")
            binfo = bundles_by_entry[entry]
            binfo = binfo | {"terms": (terms or {}).get(binfo["manifest"])}
        out.append(make_receipt(round_doc, res, task, binfo, fuel_hash=fuel_hash))
    return out


def _check_entry(receipt: dict, bundle_dir: Path, p: dict) -> None:
    task, result = receipt["task"], receipt["result"]
    if any(task[k] != result[k] for k in ("domain", "index")):
        raise ReceiptMismatch("task and result refer to different jobs")
    raw = _read_regular(bundle_dir / "manifest.json", p["max_manifest_bytes"], "F_SIZE")
    if digest("manifest", raw) != receipt["bundle"]:
        raise ReceiptMismatch("bundle hash mismatch")
    manifest = load("manifest", raw, p["max_manifest_bytes"])
    if receipt["terms"] not in (None, manifest["terms"]):
        raise ReceiptMismatch("receipt terms differ from manifest")
    if result["role"] == "start":
        if result["entry"] != f"start:{task['domain']}":
            raise ReceiptMismatch("wrong start line")
    elif result["entry"].partition(":")[0] != manifest["hotkey"]:
        raise ReceiptMismatch("entry belongs to another hotkey")


def verify_receipt(
    receipt: dict[str, Any],
    bundle_dir: Path,
    old_file: Path,
    new_file: Path,
    runner: Runner,
    p: dict[str, int],
    *,
    rival_cost: int | None = None,
    without_jail: bool = False,
) -> dict[str, Any]:
    """Rebuild every score field using the miner's scoring path. A failed rival has no cost."""
    try:
        load("receipt", dump("receipt", receipt), p["max_round_file_bytes"])
        _check_entry(receipt, bundle_dir, p)
    except (OSError, ValueError) as err:
        raise ReceiptMismatch(f"invalid receipt or bundle: {err}") from err
    known = {version.rules: version for version in versions(receipt["network"])}
    now, entered = known.get(receipt["rules"]), known.get(receipt["entry_rules"])
    if now is None or entered is None or (p, receipt["spec"]) != (now.p, now.spec):
        raise ReceiptMismatch("receipt needs a different rules version")
    # What an entry pays for its unpacker and what a task can count for are part of its bet, so they never change.
    p = p | {name: entered.p[name] for name in ("cap_ppm", "unpacker_share_ppm")}
    task, expected = receipt["task"], receipt["result"]
    row, reason = score(runner, bundle_dir, old_file, new_file, p, task["domain"], without_jail)
    if row["code"].startswith("I_") and row["code"] != expected["code"]:
        raise CannotStart(f"this computer could not run the job: {row['code']} {reason}")
    for field in ("bundle", "fuel", "wasmtime", "charged_bytes"):
        if receipt[field] != row[field]:
            raise ReceiptMismatch(f"{field} mismatch: {reason}")
    if row["tree_tool"] != task["tree_tool"]:
        raise ReceiptMismatch("tree tool version differs from the task")
    for side in ("old", "new"):
        if any(row[k] != task[k] for k in (f"{side}_tree_bytes", f"{side}_tree_sha256")):
            raise ReceiptMismatch(f"{side} tree bytes or hash do not match receipt")
    rebuilt = {key: row[key] for key in ("code", *RESULT_NUMBERS)}
    rebuilt["saving_ppm"] = saving(row["cost"], rival_cost, p["cap_ppm"]) if expected["role"] == "challenger" else None
    diffs = {key: (val, expected[key]) for key, val in rebuilt.items() if val != expected[key]}
    if diffs:
        raise ReceiptMismatch(f"rebuilt score differs from receipt: {diffs}")
    return expected | {"v": 1}


def verify_record_book(
    rows: list[dict[str, Any]],
    *,
    start_sequence: int = 0,
    start_previous: str | None = None,
    max_bytes: int = FILE_LIMIT,
) -> str | None:
    """Verify the append-only hash chain of a record book (REC-03). Returns the head digest."""
    try:
        load("records", dump("records", rows), max_bytes)
    except ValueError as err:
        raise RecordBookMismatch(f"invalid record book format: {err}") from err
    prev = start_previous
    for offset, row in enumerate(rows):
        expected_seq = start_sequence + offset
        if row["sequence"] != expected_seq:
            raise RecordBookMismatch(f"sequence {row['sequence']} != expected {expected_seq}")
        if row["previous"] != prev:
            raise RecordBookMismatch(f"row {row['sequence']} previous hash {row['previous']!r} != {prev!r}")
        prev = digest("record", encode(row))
    return prev


def refuse_crowd(name: str, data: bytes) -> None:
    """For a file that somebody else wrote. Its size alone does not limit what it takes: 16 MiB of `{}` become 1 GiB
    before their form is looked at. So the values are counted first. In our files each has 11 bytes or more, and in the
    large ones 17. With 16 or more, 16 MiB take less than 500 MiB (tests/test_receipts.py)."""
    values = sum(map(data.count, (b"{", b"[", b",")))
    if values > max(1 << 16, len(data) // 16):
        raise ReceiptMismatch(f"{name}: {values} values in {len(data)} bytes")


def load_foreign(name: str, data: bytes, limit: int) -> Any:
    refuse_crowd(name, data)
    return load(name, data, limit)


def check_signature(raw: bytes, signature: bytes, hotkey: str) -> None:
    """Whether the validator signed these bytes of round.json. Nobody has to parse them for that."""
    try:
        text = signature.decode("ascii").strip()
    except UnicodeDecodeError:
        text = ""
    key = Keypair(ss58_address=hotkey, ss58_format=42)
    if not fits("signature", text) or not key.verify(bytes.fromhex(digest("round", raw)), bytes.fromhex(text)):
        raise ReceiptMismatch("round.sig signature verification failed")


def _read(files: Path | dict[str, bytes], name: str, limit: int) -> bytes:
    try:
        return files[name] if isinstance(files, dict) else _read_regular(files / name, limit, "F_SIZE")
    except (KeyError, OSError) as error:
        raise ReceiptMismatch(f"missing {name}") from error


def _check_record_head(
    docs: dict, number: int, previous: str | None, sequence: int | None, max_bytes: int
) -> str | None:
    recs, state = docs["records"], docs["state"]
    # An isolated round has no trusted predecessor. Its signed state still pins the end of its own records.
    if sequence is None:
        sequence = state["sequence"] - len(recs) if number else 0
        if previous is None and sequence:
            previous = recs[0]["previous"] if recs else state["previous"]
    head = verify_record_book(recs, start_sequence=sequence, start_previous=previous, max_bytes=max_bytes)
    if (head, sequence + len(recs)) != (state["previous"], state["sequence"]):
        raise RecordBookMismatch("record head or sequence differs from state")
    if state["round"] != number or any(row["round"] != number for row in recs):
        raise RecordBookMismatch("records or state belong to another round")
    return head


def _signed_files(summary: dict, files: Path | dict[str, bytes], max_bytes: int) -> dict:
    if summary["state"] == "void":
        empty = dump("records", [])
        if (summary["own"], summary["files"]) != (None, {"records.json": digest("records", empty)}):
            raise ReceiptMismatch("invalid void round")
        if not summary["reason"] or _read(files, "records.json", max_bytes) != empty:
            raise RecordBookMismatch("void round lacks a reason or changes the record book")
        return {}
    hashes = dict(summary["files"])
    required = {f"{name}.json" for name in ROUND_FILES}
    if summary["state"] != "published" or hashes.keys() not in (required, required | {"stakes.json"}):
        raise ReceiptMismatch("incomplete or unexpected signed round files")
    if summary["own"] is not None:
        hashes["measured.json"] = summary["own"]
    docs, left = {}, max_bytes  # for all together, as all are in memory at once
    for filename, expected in hashes.items():
        raw = _read(files, filename, max_bytes)
        left -= len(raw)
        name = filename.removesuffix(".json")
        if digest(name, raw) != expected:
            raise ReceiptMismatch(f"{filename} hash mismatch")
        if left < 0:
            raise ReceiptMismatch(f"the files of the round have more than {max_bytes} bytes")
        docs[name] = load_foreign(name, raw, max_bytes)
    return docs


def verify_round_dir(
    round_dir: Path | dict[str, bytes],
    *,
    previous_round_hash: str | None = None,
    previous_chain_hash: str | None = None,
    previous_record_hash: str | None = None,
    next_record_sequence: int | None = None,
    validator_hotkey: str | None = None,
    max_bytes: int = FILE_LIMIT,
) -> dict[str, Any]:
    """Check a round's files and record chain, plus the links and signature when supplied."""
    raw = _read(round_dir, "round.json", ROUND_LIMIT)
    if validator_hotkey is not None:
        check_signature(raw, _read(round_dir, "round.sig", ROUND_LIMIT), validator_hotkey)
    summary = load("round", raw, ROUND_LIMIT)
    round_hash = digest("round", raw)
    if previous_round_hash is not None and summary["previous"] != previous_round_hash:
        raise ReceiptMismatch("previous round hash mismatch")
    if previous_chain_hash is not None and summary["previous_chain"] != previous_chain_hash:
        raise ReceiptMismatch("previous chain hash mismatch")
    docs = _signed_files(summary, round_dir, max_bytes)
    head = previous_record_hash
    if docs:
        head = _check_record_head(docs, summary["round"], head, next_record_sequence, max_bytes)
    return {"round": summary, "round_hash": round_hash, "record_head": head, "files": docs}


def missed_rounds(earlier: Path, later: Path, validator_hotkey: str, p: dict[str, int]) -> dict[str, str]:
    """{round: cutoff hash} between two publications, from the engine.db beside `rounds/`. The signed files alone cannot
    say whether a round was missed or is withheld."""
    database = later.parents[2] / "engine.db"
    if not database.is_file():
        raise ReceiptMismatch("missing engine.db for publication gap")
    heads = []
    with Store(database, read_only=True) as store:
        for folder in (earlier, later):
            signed = verify_round_dir(folder, validator_hotkey=validator_hotkey)
            local = store.get_round(signed["round"]["round"])
            if local is None or local["round_hash"] != signed["round_hash"]:
                raise ReceiptMismatch("signed publication differs from the local checkpoint")
            heads.append(signed["round"])
        return store.missed_cutoffs(*heads, p)
