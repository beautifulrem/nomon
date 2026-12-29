"""Engine database, content-addressed blob storage and structured event log (docs/engine.md, section 8).

SQLite runs in WAL mode with `synchronous = FULL` and explicit `BEGIN IMMEDIATE` transactions so every arrow of the
round state machine commits atomically (STO-01). `PRAGMA user_version` counts the migrations that a database has had.
Large files are written via temporary file, `fsync`, atomic rename and parent directory `fsync` under their SHA-256
before any database row points to them.
"""

import fcntl
import hashlib
import json
import os
import secrets
import sqlite3
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Self

from spec.codes import Refused
from spec.entries import cutoff_block
from spec.formats import fits

CHUNK = 65_536
ENDED = ("published", "weighed", "missed", "void")
ROUND_STATES = frozenset(
    (
        "open",
        "collecting",
        "listed",
        "selected",
        "running",
        "compared",
        "scored",
        "published",
        "weighed",
        "missed",
        "void",
    )
)

# Entry N makes version N+1. An entry that a validator has run never changes: add one, and record the database of the
# version before it first (tests/old_database.py).
MIGRATIONS = (
    """
CREATE TABLE IF NOT EXISTS block (number INTEGER PRIMARY KEY, hash TEXT NOT NULL, time INTEGER NOT NULL, finalized INTEGER NOT NULL) STRICT;
CREATE TABLE IF NOT EXISTS commitment (hotkey TEXT NOT NULL, block INTEGER NOT NULL, block_hash TEXT NOT NULL, cutoff_round INTEGER NOT NULL, fields TEXT NOT NULL, state TEXT NOT NULL, reason TEXT, domains TEXT, manifest TEXT, base TEXT, rules TEXT NOT NULL, team INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (hotkey, block)) STRICT;
CREATE TABLE IF NOT EXISTS bundle (manifest TEXT PRIMARY KEY, hotkey TEXT NOT NULL, domains TEXT NOT NULL, files TEXT NOT NULL, sizes TEXT NOT NULL, mirror_path TEXT, mirror_url TEXT, charged_bytes INTEGER, checks TEXT NOT NULL, state TEXT NOT NULL, reason TEXT, pack_sha256 TEXT, unpack_sha256 TEXT, terms INTEGER) STRICT;
CREATE TABLE IF NOT EXISTS candidate (source TEXT NOT NULL, project TEXT NOT NULL, version_new TEXT NOT NULL, domain TEXT NOT NULL, version_old TEXT NOT NULL, platform TEXT NOT NULL, published INTEGER NOT NULL, published_from TEXT NOT NULL, first_seen INTEGER NOT NULL, project_since INTEGER NOT NULL, licence TEXT NOT NULL, old_files TEXT NOT NULL, new_files TEXT NOT NULL, row_json TEXT NOT NULL, PRIMARY KEY (source, project, version_new)) STRICT;
CREATE TABLE IF NOT EXISTS task (round INTEGER NOT NULL, domain TEXT NOT NULL, idx INTEGER NOT NULL, candidate_json TEXT NOT NULL, old_tree_sha256 TEXT NOT NULL, new_tree_sha256 TEXT NOT NULL, old_tree_bytes INTEGER NOT NULL, new_tree_bytes INTEGER NOT NULL, task_json TEXT NOT NULL, PRIMARY KEY (round, domain, idx)) STRICT;
CREATE TABLE IF NOT EXISTS job (id INTEGER PRIMARY KEY AUTOINCREMENT, round INTEGER NOT NULL, domain TEXT NOT NULL, task_round INTEGER NOT NULL, task_index INTEGER NOT NULL, entry TEXT NOT NULL, kind TEXT NOT NULL, state TEXT NOT NULL, attempt INTEGER NOT NULL, result_json TEXT, fuel TEXT, machine TEXT, UNIQUE (round, domain, task_round, task_index, entry, kind)) STRICT;
CREATE TABLE IF NOT EXISTS evidence (round INTEGER NOT NULL, entry TEXT NOT NULL, rival TEXT NOT NULL, domain TEXT NOT NULL, row_json TEXT NOT NULL, tasks INTEGER NOT NULL, PRIMARY KEY (round, entry, rival, domain)) STRICT;
CREATE TABLE IF NOT EXISTS record (sequence INTEGER PRIMARY KEY, previous TEXT, round INTEGER NOT NULL, domain TEXT NOT NULL, kind TEXT NOT NULL, entry TEXT NOT NULL, hotkey TEXT, bundle TEXT, gain_ppm INTEGER, credit_ppm INTEGER, decay_ppb INTEGER, reason TEXT, row_json TEXT NOT NULL) STRICT;
CREATE TABLE IF NOT EXISTS preference (sequence INTEGER PRIMARY KEY, block INTEGER NOT NULL, coldkey TEXT NOT NULL, origin TEXT NOT NULL, previous TEXT, signature TEXT, text TEXT NOT NULL, row_json TEXT NOT NULL) STRICT;
CREATE TABLE IF NOT EXISTS snapshot (block INTEGER PRIMARY KEY, hash TEXT NOT NULL, stakes_json TEXT NOT NULL) STRICT;
CREATE TABLE IF NOT EXISTS season (number INTEGER PRIMARY KEY, stakes_hash TEXT NOT NULL, claims_json TEXT NOT NULL, stakes_json TEXT NOT NULL) STRICT;
CREATE TABLE IF NOT EXISTS round (number INTEGER PRIMARY KEY, state TEXT NOT NULL, reason TEXT, cutoff_block INTEGER, cutoff_hash TEXT, selection_block INTEGER, selection_hash TEXT, plan_block INTEGER, rules_hash TEXT, spec_hash TEXT, candidates_hash TEXT, bundles_hash TEXT, tasks_hash TEXT, results_hash TEXT, round_hash TEXT, state_blob TEXT, round_dir TEXT, updated_at INTEGER NOT NULL, own_judged INTEGER NOT NULL DEFAULT 1, archive_checked INTEGER NOT NULL DEFAULT 1) STRICT;
CREATE TABLE IF NOT EXISTS plan (round INTEGER NOT NULL, mechanism INTEGER NOT NULL, block INTEGER NOT NULL, version_key INTEGER NOT NULL, vector_json TEXT NOT NULL, hash TEXT NOT NULL, PRIMARY KEY (round, mechanism)) STRICT;
CREATE TABLE IF NOT EXISTS event (id INTEGER PRIMARY KEY AUTOINCREMENT, round INTEGER, process TEXT NOT NULL, code TEXT NOT NULL, detail TEXT NOT NULL, at INTEGER NOT NULL) STRICT;
CREATE INDEX IF NOT EXISTS idx_event_round ON event (round, id);
CREATE INDEX IF NOT EXISTS idx_job_round ON job (round, domain, task_round, task_index, entry);
CREATE INDEX IF NOT EXISTS idx_record_round ON record (round, sequence);
""",
    # A charge belongs to an entry, because the rules of its cutoff set it. Two entries may name one bundle.
    # A result belongs to a version of the scoring (`[meta] scoring`); all of them so far have version 1.
    """
ALTER TABLE commitment ADD COLUMN charged_bytes INTEGER;
UPDATE commitment SET charged_bytes = (SELECT b.charged_bytes FROM bundle b WHERE b.manifest = commitment.manifest) WHERE state = 'admitted';
ALTER TABLE bundle DROP COLUMN charged_bytes;
ALTER TABLE job ADD COLUMN scoring INTEGER NOT NULL DEFAULT 1;
CREATE INDEX idx_job_scoring ON job (domain, task_round, task_index, entry, scoring);
""",
    # The last block whose remarks are in `preference`. A block without one leaves nothing else.
    """
CREATE TABLE remarks_read (one INTEGER PRIMARY KEY CHECK (one = 1), block INTEGER NOT NULL) STRICT;
""",
)
SCHEMA_VERSION = len(MIGRATIONS)


class SchemaVersionError(ValueError):
    """Database schema version does not match what this release understands."""


def sync_dir(folder: Path) -> None:
    """Flush directory entries to disk so atomic renames survive power loss."""
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path: Path, data: bytes) -> None:
    """Write `data` to `path` via temp file, fsync, atomic replace and directory fsync."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp")
    try:
        with tmp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    sync_dir(path.parent)


@contextmanager
def alone(database: Path) -> Generator[None]:
    """Two processes on one file would each do, or send, what the other is doing."""
    database.parent.mkdir(parents=True, exist_ok=True)
    database = database.resolve()  # a link is another name of the same file
    with database.with_name(database.name + ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("W_CHECK", f"another process runs on {database}") from None
        yield


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


@contextmanager
def transaction(db: sqlite3.Connection) -> Generator[None]:
    """All of it is written, or nothing."""
    if db.in_transaction:
        raise RuntimeError("nested transactions are not allowed")
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


class Store:
    """Durable SQLite WAL store + content-addressed blob directory for one validator engine."""

    def __init__(
        self,
        db_path: Path,
        *,
        blobs_dir: Path | None = None,
        read_only: bool = False,
    ):
        self.db_path = Path(db_path)
        self.blobs = Path(blobs_dir) if blobs_dir is not None else self.db_path.parent / "blobs"
        self.read_only = read_only
        if read_only:
            self.db = sqlite3.connect(f"{self.db_path.resolve().as_uri()}?mode=ro", uri=True, autocommit=True)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA busy_timeout = 30000")
            self._check_version()
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.blobs.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.db_path, autocommit=True)
        self.db.row_factory = sqlite3.Row
        # A second program waits here. Otherwise it could replace the copy of the old database by one of the new.
        folder = os.open(self.db_path.parent, os.O_RDONLY)
        try:
            fcntl.flock(folder, fcntl.LOCK_EX)
            for pragma in ("journal_mode = WAL", "synchronous = FULL", "foreign_keys = ON", "busy_timeout = 30000"):
                self.db.execute(f"PRAGMA {pragma}")
            # The last one to close would remove the -wal file, and the publisher's user, who cannot make one, could
            # read nothing while the engine is down.
            self.db.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
            self._migrate()
        finally:
            os.close(folder)

    def _check_version(self) -> int:
        ver = int(self.db.execute("PRAGMA user_version").fetchone()[0])
        if ver != SCHEMA_VERSION:
            self.db.close()
            raise SchemaVersionError(f"unsupported schema version {ver}, expected {SCHEMA_VERSION}")
        return ver

    def _migrate(self) -> None:
        ver = int(self.db.execute("PRAGMA user_version").fetchone()[0])
        if ver > SCHEMA_VERSION:
            self._check_version()
        if 0 < ver < SCHEMA_VERSION:
            # The program before this one refuses the new schema. This copy is the way back.
            copy = self.db_path.with_name(f"{self.db_path.name}.{ver}")
            copy.unlink(missing_ok=True)
            self.db.execute("VACUUM INTO ?", (str(copy),))
        for number, script in enumerate(MIGRATIONS[ver:], ver + 1):
            with self.tx():
                for sql in filter(str.strip, script.split(";")):
                    self.db.execute(sql)
                self.db.execute(f"PRAGMA user_version = {number}")

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def tx(self) -> Generator[None]:
        """Run one state-table arrow inside an atomic `BEGIN IMMEDIATE` transaction."""
        if self.read_only:
            raise RuntimeError("cannot write to a read-only store")
        with transaction(self.db):
            yield

    # --- Content-addressed blobs ---

    def blob_path(self, sha256: str) -> Path:
        if not fits("hash", sha256):
            raise ValueError(f"invalid blob sha256: {sha256!r}")
        return self.blobs / sha256

    def put_blob(self, data: bytes) -> str:
        """Store `data` under its SHA-256 atomically and return the hex digest."""
        if self.read_only:
            raise RuntimeError("cannot write to a read-only store")
        h = hashlib.sha256(data).hexdigest()
        dest = self.blob_path(h)
        if not (dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == h):
            atomic_write(dest, data)
        return h

    def put_blob_file(self, src: Path) -> tuple[str, int]:
        """Stream a file into content-addressed storage atomically; return `(sha256, size)`."""
        if self.read_only:
            raise RuntimeError("cannot write to a read-only store")
        self.blobs.mkdir(parents=True, exist_ok=True)
        tmp = self.blobs / f".blob.{os.getpid()}.{secrets.token_hex(6)}.tmp"
        hasher, total = hashlib.sha256(), 0
        try:
            with src.open("rb") as inp, tmp.open("wb") as out:
                while chunk := inp.read(CHUNK):
                    hasher.update(chunk)
                    out.write(chunk)
                    total += len(chunk)
                out.flush()
                os.fsync(out.fileno())
            h = hasher.hexdigest()
            # A filename alone does not prove an older copy survived intact.
            os.replace(tmp, self.blob_path(h))
            sync_dir(self.blobs)
            return h, total
        finally:
            tmp.unlink(missing_ok=True)

    def get_blob(self, sha256: str) -> bytes:
        """Read a blob and verify its SHA-256 before returning."""
        data = self.blob_path(sha256).read_bytes()
        if hashlib.sha256(data).hexdigest() != sha256:
            raise ValueError(f"blob {sha256} hash mismatch on disk")
        return data

    # --- Blocks & rounds ---

    def save_block(self, number: int, block_hash: str, timestamp: int, finalized: bool = True) -> None:
        sql = (
            "INSERT INTO block (number, hash, time, finalized) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(number) DO UPDATE SET hash = excluded.hash, time = excluded.time, finalized = excluded.finalized"
        )
        self.db.execute(sql, (number, block_hash, timestamp, int(finalized)))

    def get_block(self, number: int) -> tuple[int, str, int] | None:
        return self.db.execute("SELECT number, hash, time FROM block WHERE number = ?", (number,)).fetchone()

    def save_round(self, number: int, state: str, **cols: Any) -> None:
        if state not in ROUND_STATES:
            raise ValueError(f"unknown round state {state!r}")
        now = int(cols.pop("updated_at", time.time()))
        if self.get_round(number) is None:
            data = {"number": number, "state": state, "updated_at": now} | cols
            keys, marks = ", ".join(data), ", ".join("?" for _ in data)
            self.db.execute(f"INSERT INTO round ({keys}) VALUES ({marks})", tuple(data.values()))
        else:
            updates = {"state": state, "updated_at": now} | cols
            clause = ", ".join(f"{k} = ?" for k in updates)
            self.db.execute(f"UPDATE round SET {clause} WHERE number = ?", (*updates.values(), number))

    def get_round(self, number: int) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM round WHERE number = ?", (number,)).fetchone()
        return None if row is None else dict(row)

    def rounds_all(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute("SELECT * FROM round ORDER BY number").fetchall()]

    def missed_cutoffs(self, earlier: dict, later: dict, p: dict) -> dict[str, str]:
        """Only a local, finalized history can explain gaps between signed publications."""
        start, end = earlier["round"], later["round"]
        sql = """
        SELECT r.number, r.cutoff_block, r.cutoff_hash FROM round r
        JOIN block b ON b.number=r.cutoff_block AND b.hash=r.cutoff_hash
        WHERE r.number BETWEEN :start AND :end AND b.finalized=1 AND r.archive_checked=1
          AND (r.number IN (:start, :end) OR (r.state='missed' AND r.round_hash IS NULL AND r.own_judged=0))
        ORDER BY r.number
        """
        rows = self.db.execute(sql, {"start": start, "end": end}).fetchall()
        if start >= end or len(rows) != end - start + 1:
            raise ValueError("missing finalized cutoff history")
        for row, head in ((rows[0], earlier), (rows[-1], later)):
            if row["cutoff_hash"] != head["cutoff_hash"] or row["cutoff_block"] != head["cutoff_block"]:
                raise ValueError("signed cutoff differs from local history")
        for offset, row in enumerate(rows):
            if row["cutoff_block"] != cutoff_block(offset, earlier["cutoff_block"], p):
                raise ValueError("cutoffs do not follow the round schedule")
        return {str(row["number"]): row["cutoff_hash"] for row in rows[1:-1]}

    # --- Commitments & bundles ---

    def save_commitment(
        self,
        hotkey: str,
        block: int,
        block_hash: str,
        cutoff_round: int,
        fields: list,
        state: str,
        rules: str,
        *,
        reason: str | None = None,
        domains: str | None = None,
        manifest: str | None = None,
        base: str | None = None,
        team: int = 0,
        charged_bytes: int | None = None,
    ) -> None:
        sql = (
            "INSERT INTO commitment (hotkey, block, block_hash, cutoff_round, fields, state, reason, "
            "domains, manifest, base, rules, team, charged_bytes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(hotkey, block) DO UPDATE SET state = excluded.state, reason = excluded.reason, "
            "domains = coalesce(excluded.domains, commitment.domains), "
            "manifest = coalesce(excluded.manifest, commitment.manifest), "
            "base = coalesce(excluded.base, commitment.base), "
            "charged_bytes = coalesce(commitment.charged_bytes, excluded.charged_bytes)"
        )
        vals = (
            hotkey,
            block,
            block_hash,
            cutoff_round,
            _dump(fields),
            state,
            reason,
            domains,
            manifest,
            base,
            rules,
            team,
            charged_bytes,
        )
        self.db.execute(sql, vals)

    def all_commitments(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM commitment ORDER BY block, hotkey").fetchall()
        return [dict(r) | {"fields": json.loads(r["fields"])} for r in rows]

    def save_bundle(
        self,
        manifest: str,
        hotkey: str,
        domains: str,
        files: dict,
        sizes: dict,
        checks: dict,
        state: str,
        *,
        mirror_url: str | None = None,
        reason: str | None = None,
        pack_sha256: str | None = None,
        unpack_sha256: str | None = None,
        terms: int | None = None,
    ) -> None:
        sql = (
            "INSERT INTO bundle (manifest, hotkey, domains, files, sizes, mirror_url, "
            "checks, state, reason, pack_sha256, unpack_sha256, terms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(manifest) DO UPDATE SET mirror_url = coalesce(excluded.mirror_url, bundle.mirror_url), "
            "checks = excluded.checks, "
            "state = excluded.state, reason = excluded.reason, "
            "pack_sha256 = coalesce(excluded.pack_sha256, bundle.pack_sha256), "
            "unpack_sha256 = coalesce(excluded.unpack_sha256, bundle.unpack_sha256), "
            "terms = coalesce(excluded.terms, bundle.terms)"
        )
        vals = (
            manifest,
            hotkey,
            domains,
            _dump(files),
            _dump(sizes),
            mirror_url,
            _dump(checks),
            state,
            reason,
            pack_sha256,
            unpack_sha256,
            terms,
        )
        self.db.execute(sql, vals)

    def get_bundle(self, manifest: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM bundle WHERE manifest = ?", (manifest,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        return d | {"files": json.loads(d["files"]), "sizes": json.loads(d["sizes"]), "checks": json.loads(d["checks"])}

    def entries_with_modules(self, pack_sha256: str, unpack_sha256: str) -> list[dict[str, Any]]:
        """The entries that have arrived with these two modules, whether somebody has read them or not."""
        return [
            entry
            for entry in self.all_commitments()
            if entry["state"] != "refused"
            and self.db.execute(
                "SELECT 1 FROM bundle WHERE manifest = ? AND pack_sha256 = ? AND unpack_sha256 = ?",
                (entry["manifest"], pack_sha256, unpack_sha256),
            ).fetchone()
        ]

    # --- Candidates, tasks & jobs ---

    def save_candidate(self, row: dict[str, Any]) -> None:
        sql = (
            "INSERT OR REPLACE INTO candidate (source, project, version_new, domain, version_old, platform, "
            "published, published_from, first_seen, project_since, licence, old_files, new_files, row_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        )
        vals = (
            row["source"],
            row["project"],
            row["version_new"],
            row["domain"],
            row["version_old"],
            row["platform"],
            row["published"],
            row["published_from"],
            row["first_seen"],
            row["project_since"],
            row["licence"],
            _dump(row["old_files"]),
            _dump(row["new_files"]),
            _dump(row),
        )
        self.db.execute(sql, vals)

    def save_task(self, round_: int, task_row: dict[str, Any]) -> None:
        sql = (
            "INSERT OR REPLACE INTO task (round, domain, idx, candidate_json, old_tree_sha256, new_tree_sha256, "
            "old_tree_bytes, new_tree_bytes, task_json) VALUES (?, ?, ?, '{}', ?, ?, ?, ?, ?)"
        )
        vals = (
            round_,
            task_row["domain"],
            task_row["index"],
            task_row["old_tree_sha256"],
            task_row["new_tree_sha256"],
            task_row["old_tree_bytes"],
            task_row["new_tree_bytes"],
            _dump(task_row),
        )
        self.db.execute(sql, vals)

    def tasks_for_round(self, round_: int) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT task_json FROM task WHERE round = ? ORDER BY domain, idx", (round_,)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def save_job(
        self,
        round_: int,
        domain: str,
        task_round: int,
        task_index: int,
        entry: str,
        kind: str,
        state: str,
        attempt: int,
        scoring: int,
        *,
        result: dict[str, Any] | None = None,
        fuel: str | None = None,
        machine: str | None = None,
    ) -> None:
        sql = (
            "INSERT INTO job (round, domain, task_round, task_index, entry, kind, state, attempt, scoring, result_json, fuel, machine) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(round, domain, task_round, task_index, entry, kind) DO UPDATE SET state = excluded.state, "
            "attempt = excluded.attempt, scoring = excluded.scoring, result_json = excluded.result_json, fuel = excluded.fuel, machine = excluded.machine"
        )
        vals = (
            round_,
            domain,
            task_round,
            task_index,
            entry,
            kind,
            state,
            attempt,
            scoring,
            None if result is None else _dump(result),
            fuel,
            machine,
        )
        self.db.execute(sql, vals)

    def jobs_for_round(self, round_: int) -> list[dict[str, Any]]:
        sql = "SELECT * FROM job WHERE round = ? ORDER BY task_round, domain, task_index, entry, kind"
        rows = self.db.execute(sql, (round_,)).fetchall()
        return [dict(r) | {"result": None if r["result_json"] is None else json.loads(r["result_json"])} for r in rows]

    def job_progress(self, key: tuple) -> tuple[int, dict | None]:
        row = self.db.execute(
            "SELECT attempt, result_json FROM job WHERE round=? AND domain=? AND task_round=? AND task_index=? "
            "AND entry=? AND kind=?",
            key,
        ).fetchone()
        if row is None:
            return 0, None
        return row["attempt"], json.loads(row["result_json"]) if row["result_json"] is not None else None

    def earlier_results(self, key: tuple, scoring: int) -> list[dict]:
        """What this codec did on this task in earlier rounds under the same scoring, a repeat before a first run."""
        round_, *run, _ = key
        rows = self.db.execute(
            "SELECT result_json FROM job WHERE domain=? AND task_round=? AND task_index=? AND entry=? AND scoring=? "
            "AND round<? AND result_json IS NOT NULL ORDER BY kind='rerun' DESC, round DESC",
            (*run, scoring, round_),
        )
        return [json.loads(row[0]) for row in rows]

    # --- Evidence, records, preferences, snapshots, seasons, plans ---

    def save_evidence(self, round_: int, rows: list[dict[str, Any]]) -> None:
        self.db.execute("DELETE FROM evidence WHERE round = ?", (round_,))
        sql = "INSERT INTO evidence (round, entry, rival, domain, row_json, tasks) VALUES (?, ?, ?, ?, ?, ?)"
        for row in rows:
            self.db.execute(sql, (round_, row["entry"], row["rival"], row["domain"], _dump(row), row["tasks"]))

    def append_record(self, row: dict[str, Any]) -> None:
        sql = (
            "INSERT INTO record (sequence, previous, round, domain, kind, entry, hotkey, bundle, "
            "gain_ppm, credit_ppm, decay_ppb, reason, row_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        )
        vals = (
            row["sequence"],
            row["previous"],
            row["round"],
            row["domain"],
            row["kind"],
            row["entry"],
            row["hotkey"],
            row["bundle"],
            row["gain_ppm"],
            row["credit_ppm"],
            row["decay_ppb"],
            row["reason"],
            _dump(row),
        )
        self.db.execute(sql, vals)

    def records_all(self) -> list[dict[str, Any]]:
        return [json.loads(r[0]) for r in self.db.execute("SELECT row_json FROM record ORDER BY sequence").fetchall()]

    def records_for_round(self, round_: int) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT row_json FROM record WHERE round = ? ORDER BY sequence", (round_,)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def append_preference(self, row: dict[str, Any]) -> None:
        sql = (
            "INSERT INTO preference (sequence, block, coldkey, origin, previous, signature, text, row_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
        )
        vals = (
            row["sequence"],
            row["block"],
            row["coldkey"],
            row["origin"],
            row["previous"],
            row["signature"],
            row["text"],
            _dump(row),
        )
        self.db.execute(sql, vals)

    def preferences_all(self) -> list[dict[str, Any]]:
        return [
            json.loads(r[0]) for r in self.db.execute("SELECT row_json FROM preference ORDER BY sequence").fetchall()
        ]

    def save_remarks_read(self, block: int) -> None:
        self.db.execute("INSERT OR REPLACE INTO remarks_read (one, block) VALUES (1, ?)", (block,))

    def remarks_read(self) -> int | None:
        row = self.db.execute("SELECT block FROM remarks_read").fetchone()
        return None if row is None else row[0]

    def save_snapshot(self, block: int, block_hash: str, stakes: dict[str, str]) -> None:
        self.db.execute(
            "INSERT INTO snapshot (block, hash, stakes_json) VALUES (?, ?, ?)",
            (block, block_hash, _dump(stakes)),
        )

    def get_snapshot(self, block: int) -> dict[str, Any] | None:
        row = self.db.execute("SELECT block, hash, stakes_json FROM snapshot WHERE block = ?", (block,)).fetchone()
        return None if row is None else {"block": [row[0], row[1]], "stakes": json.loads(row[2])}

    def save_season(self, number: int, stakes_hash: str, stakes_doc: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO season (number, stakes_hash, claims_json, stakes_json) VALUES (?, ?, ?, ?)",
            (number, stakes_hash, _dump(stakes_doc["claims"]), _dump(stakes_doc)),
        )

    def get_season(self, number: int) -> dict[str, Any] | None:
        row = self.db.execute("SELECT * FROM season WHERE number = ?", (number,)).fetchone()
        if row is None:
            return None
        return {
            "number": row["number"],
            "stakes_hash": row["stakes_hash"],
            "claims": json.loads(row["claims_json"]),
            "stakes": json.loads(row["stakes_json"]),
        }

    def save_plan(
        self, round_: int, mechanism: int, block: int, version_key: int, vector: dict[str, Any], plan_hash: str
    ) -> None:
        sql = (
            "INSERT OR REPLACE INTO plan (round, mechanism, block, version_key, vector_json, hash) "
            "VALUES (?, ?, ?, ?, ?, ?)"
        )
        self.db.execute(sql, (round_, mechanism, block, version_key, _dump(vector), plan_hash))

    def plans_for_round(self, round_: int) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM plan WHERE round = ? ORDER BY mechanism", (round_,)).fetchall()
        return [dict(r) | {"vector": json.loads(r["vector_json"])} for r in rows]

    # --- Structured events & round reconstruction (OBS-01) ---

    def log_event(
        self, round_: int | None, process: str, code: str, detail: dict[str, Any] | str, *, at: int | None = None
    ) -> int:
        """Record a structured event sharing `round_` across processes (OBS-01)."""
        moment = int(time.time()) if at is None else at
        encoded = _dump(detail) if isinstance(detail, dict) else _dump({"message": detail})
        cur = self.db.execute(
            "INSERT INTO event (round, process, code, detail, at) VALUES (?, ?, ?, ?, ?)",
            (round_, process, code, encoded, moment),
        )
        return int(cur.lastrowid or 0)

    def reconstruct_round(self, round_: int) -> dict[str, Any]:
        """Single query reconstructing a round from commitment through weights across all processes (OBS-01)."""
        # One snapshot even if another process commits a transition during this query.
        sql = """
        SELECT r.*,
          (SELECT json_group_array(json_object(
             'id',id, 'round',round, 'process',process, 'code',code, 'detail',json(detail), 'at',at))
             FROM (SELECT * FROM event WHERE round = :n ORDER BY id)) AS events,
          (SELECT json_group_array(json_object(
             'hotkey',hotkey, 'block',block, 'block_hash',block_hash, 'cutoff_round',cutoff_round,
             'fields',json(fields), 'state',state, 'reason',reason, 'domains',domains,
             'manifest',manifest, 'base',base, 'rules',rules, 'team',team))
             FROM (SELECT * FROM commitment WHERE cutoff_round = :n ORDER BY block,hotkey)) AS commitments,
          (SELECT json_group_array(json_object(
             'id',id, 'round',round, 'domain',domain, 'task_round',task_round, 'task_index',task_index,
             'entry',entry, 'kind',kind, 'state',state, 'attempt',attempt,
             'result',json(result_json), 'fuel',fuel, 'machine',machine))
             FROM (SELECT * FROM job WHERE round = :n ORDER BY task_round,domain,task_index,entry,kind)) AS jobs,
          (SELECT json_group_array(json_object(
             'round',round, 'mechanism',mechanism, 'block',block, 'version_key',version_key,
             'vector',json(vector_json), 'hash',hash))
             FROM (SELECT * FROM plan WHERE round = :n ORDER BY mechanism)) AS plans,
          (SELECT json_group_array(json(row_json))
             FROM (SELECT row_json FROM record WHERE round = :n ORDER BY sequence)) AS records,
          (SELECT json_group_array(json(task_json))
             FROM (SELECT task_json FROM task WHERE round = :n ORDER BY domain,idx)) AS tasks
        FROM (SELECT :n AS id) q LEFT JOIN round r ON r.number = q.id
        """
        row = dict(self.db.execute(sql, {"n": round_}).fetchone())
        trace = {
            key: json.loads(row.pop(key)) for key in ("events", "commitments", "jobs", "plans", "records", "tasks")
        }
        return trace | {"round": row if row["number"] is not None else None}
