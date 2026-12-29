"""Tests for `nomon/store.py`: SQLite WAL + full sync, atomic blobs, schema version, STO-01 500 kills, OBS-01."""

import hashlib
import os
import random
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from nomon.store import (
    SCHEMA_VERSION,
    SchemaVersionError,
    Store,
    atomic_write,
)
from spec.formats import digest, encode

TABLES = {
    "block",
    "commitment",
    "bundle",
    "candidate",
    "task",
    "job",
    "evidence",
    "record",
    "preference",
    "snapshot",
    "season",
    "round",
    "plan",
    "event",
}


def test_store_opens_with_wal_full_sync_schema_version_and_all_tables(tmp_path: Path):
    db_path = tmp_path / "engine.db"
    with Store(db_path) as store:
        assert tuple(store.db.execute("PRAGMA journal_mode").fetchone()) == ("wal",)
        assert tuple(store.db.execute("PRAGMA synchronous").fetchone()) == (2,)
        assert tuple(store.db.execute("PRAGMA foreign_keys").fetchone()) == (1,)
        assert tuple(store.db.execute("PRAGMA user_version").fetchone()) == (SCHEMA_VERSION,)
        found = {
            row[0]
            for row in store.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
            if not row[0].startswith("sqlite_")
        }
        assert TABLES <= found
    with Store(db_path, read_only=True) as ro:
        assert ro.rounds_all() == []
        with pytest.raises(RuntimeError, match="read-only"), ro.tx():
            pass


def test_store_refuses_unknown_schema_version(tmp_path: Path):
    db_path = tmp_path / "future.db"
    conn = sqlite3.connect(db_path)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    with pytest.raises(SchemaVersionError):
        Store(db_path)


def test_atomic_write_and_content_addressed_blobs(tmp_path: Path):
    target = tmp_path / "sub" / "file.bin"
    payload = b"nomon exact bytes" * 100
    atomic_write(target, payload)
    assert target.read_bytes() == payload
    assert [p.name for p in target.parent.iterdir()] == ["file.bin"]

    with Store(tmp_path / "engine.db") as store:
        h = store.put_blob(payload)
        assert h == hashlib.sha256(payload).hexdigest()
        assert store.get_blob(h) == payload
        assert store.blob_path(h).is_file()
        # Writing the same bytes again is idempotent.
        assert store.put_blob(payload) == h
        # Streaming from a file produces the same hash.
        src = tmp_path / "source.bin"
        src.write_bytes(b"streamed payload")
        h2, size2 = store.put_blob_file(src)
        assert (h2, size2) == (hashlib.sha256(b"streamed payload").hexdigest(), len(b"streamed payload"))
        assert store.get_blob(h2) == b"streamed payload"
        store.blob_path(h2).write_bytes(b"truncated")
        assert store.put_blob_file(src) == (h2, size2)
        assert store.get_blob(h2) == src.read_bytes()
        # Corruption on disk is refused on read.
        store.blob_path(h).write_bytes(b"corrupted")
        with pytest.raises(ValueError, match="hash mismatch"):
            store.get_blob(h)


def test_transaction_rolls_back_atomically_on_error(tmp_path: Path):
    with Store(tmp_path / "engine.db") as store:
        with pytest.raises(RuntimeError, match="boom"), store.tx():
            store.save_round(0, "open", cutoff_block=100, cutoff_hash="ab" * 32)
            store.log_event(0, "engine", "round_open", {"cutoff_block": 100})
            raise RuntimeError("boom")
        assert store.get_round(0) is None
        assert store.reconstruct_round(0)["events"] == []

        with store.tx():
            store.save_round(0, "open", cutoff_block=100, cutoff_hash="ab" * 32)
            store.log_event(0, "engine", "round_open", {"cutoff_block": 100})
        row = store.get_round(0)
        assert row is not None and row["state"] == "open"
        assert len(store.reconstruct_round(0)["events"]) == 1


def test_busy_writer_can_retry_the_same_transaction(tmp_path: Path):
    db = tmp_path / "engine.db"
    with Store(db) as first, Store(db) as second:
        second.db.execute("PRAGMA busy_timeout = 0")
        with first.tx(), pytest.raises(sqlite3.OperationalError, match="locked"), second.tx():
            pytest.fail("a second writer got the lock")
        with second.tx():
            second.save_round(1, "open")
        row = first.get_round(1)
        assert row is not None and row["state"] == "open"


def test_obs01_single_query_reconstructs_round_across_all_processes(tmp_path: Path):
    with Store(tmp_path / "engine.db") as store:
        with store.tx():
            store.save_round(7, "open", cutoff_block=700, cutoff_hash="11" * 32)
            store.log_event(7, "chain", "cutoff_final", {"block": 700}, at=1000)
            store.log_event(7, "fetch", "bundle_fetched", {"entry": "5A:699"}, at=1010)
            store.log_event(7, "engine", "lists_committed", {"block": 710}, at=1020)
            store.log_event(7, "runner", "job_ok", {"entry": "start:native", "index": 0}, at=1030)
            store.log_event(7, "publisher", "weights_confirmed", {"mechanism": 0, "block": 800}, at=1040)
            store.log_event(8, "chain", "cutoff_final", {"block": 800}, at=1050)
            row = {
                "bundle": "22" * 32,
                "credit_ppm": None,
                "decay_ppb": None,
                "domain": "native",
                "entry": "start:native",
                "gain_ppm": None,
                "hotkey": None,
                "kind": "start",
                "previous": None,
                "reason": None,
                "round": 7,
                "sequence": 0,
                "v": 1,
            }
            store.append_record(row)
            plan_vec = {"block": 750, "mechanism": 0, "round": 7, "rows": [], "v": 1, "version_key": 1}
            store.save_plan(7, 0, 750, 1, plan_vec, digest("weights", encode([plan_vec, plan_vec | {"mechanism": 1}])))

        with pytest.raises(sqlite3.IntegrityError), store.tx():
            store.append_record(row | {"domain": "android"})
        queries = []
        store.db.set_trace_callback(queries.append)
        trace = store.reconstruct_round(7)
        assert len(queries) == 1
        assert trace["round"]["number"] == 7
        assert [ev["process"] for ev in trace["events"]] == ["chain", "fetch", "engine", "runner", "publisher"]
        assert [ev["code"] for ev in trace["events"]] == [
            "cutoff_final",
            "bundle_fetched",
            "lists_committed",
            "job_ok",
            "weights_confirmed",
        ]
        assert len(trace["records"]) == 1
        assert trace["records"] == [row]
        assert len(trace["plans"]) == 1
        assert trace["plans"][0]["vector"] == plan_vec


def _writer_script() -> str:
    return """
import itertools, sys
from pathlib import Path
from nomon.store import Store

db_path = Path(sys.argv[1])
marker_path = Path(sys.argv[2])
rounds = itertools.count(int(sys.argv[3])) if len(sys.argv) > 3 else (0,)

with Store(db_path) as store:
    for r in rounds:
        payload = f"round-{r}-state-payload".encode() * 64
        marker_path.write_text("in_write")
        blob_hash = store.put_blob(payload)
        with store.tx():
            store.save_round(r, "scored", cutoff_block=r * 100, cutoff_hash=f"{r:064x}", state_blob=blob_hash)
            store.log_event(r, "engine", "scored", {"blob": blob_hash})
            plan = {"block": r * 100 + 50, "mechanism": 0, "round": r, "rows": [], "v": 1, "version_key": 1}
            store.save_plan(r, 0, r * 100 + 50, 1, plan, blob_hash)
        marker_path.write_text("idle")
"""


def test_sto01_500_random_kills_leave_no_corrupt_or_partly_applied_round(tmp_path: Path):
    """STO-01: 500 random SIGKILLs during writes leave no corrupt DB and no partly applied round."""
    db_path = tmp_path / "sto01.db"
    marker = tmp_path / "marker"
    script = tmp_path / "writer.py"
    script.write_text(_writer_script())

    # A slow disk can put every random kill before the first commit. Keep one
    # completed round in the same database to check after all 500 interruptions.
    worker = [sys.executable, str(script), str(db_path), str(marker)]
    root = Path(__file__).resolve().parent.parent
    subprocess.run(worker, cwd=root, check=True, timeout=15)

    rng = random.Random(1701)
    kills = 500
    kills_in_write = 0
    next_round = 1

    for i in range(kills):
        marker.write_text("boot")
        proc = subprocess.Popen(
            [*worker, str(next_round)],
            cwd=root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        # Wait until the worker enters a write, then kill after a tiny random delay so kills hit inside writes.
        deadline = time.monotonic() + 2.0
        while proc.poll() is None and marker.read_text() == "boot" and time.monotonic() < deadline:
            time.sleep(0.0005)
        time.sleep(rng.uniform(0.0, 0.004))
        in_write = marker.read_text() == "in_write"
        os.kill(proc.pid, signal.SIGKILL)
        assert proc.wait(timeout=5) == -signal.SIGKILL
        kills_in_write += int(in_write)
        # Advance next_round past whatever committed so every kill exercises fresh transactions.
        with Store(db_path) as store:
            latest = next(reversed(store.rounds_all()), None)
            assert latest is not None
            next_round = latest["number"] + 1

    # Verify DB integrity, no partly applied round, and every referenced blob intact.
    with Store(db_path) as store:
        assert [tuple(r) for r in store.db.execute("PRAGMA integrity_check").fetchall()] == [("ok",)]
        rounds = [
            tuple(r) for r in store.db.execute("SELECT number, state, state_blob FROM round ORDER BY number").fetchall()
        ]
        assert len(rounds) > 0
        assert rounds[0][0] == 0
        for number, state, state_blob in rounds:
            assert state == "scored"
            assert state_blob is not None
            blob = store.get_blob(state_blob)
            assert blob == f"round-{number}-state-payload".encode() * 64
            events = [
                tuple(r) for r in store.db.execute("SELECT code FROM event WHERE round = ?", (number,)).fetchall()
            ]
            plans = [tuple(r) for r in store.db.execute("SELECT hash FROM plan WHERE round = ?", (number,)).fetchall()]
            assert events == [("scored",)]
            assert plans == [(state_blob,)]
        # No orphan events or plans for uncommitted rounds.
        round_nums = {r[0] for r in rounds}
        event_rounds = {r[0] for r in store.db.execute("SELECT DISTINCT round FROM event").fetchall()}
        plan_rounds = {r[0] for r in store.db.execute("SELECT DISTINCT round FROM plan").fetchall()}
        assert event_rounds == round_nums
        assert plan_rounds == round_nums

    print(
        f"STO-01: {kills} random kills completed, {kills_in_write} hit inside a write, {len(rounds)} atomic rounds intact"
    )
    assert kills_in_write > 0
