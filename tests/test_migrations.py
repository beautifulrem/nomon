"""STO-02: every schema that ever ran is upgraded in the middle of a round, and the round ends the same."""

import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from nomon.receipts import verify_round_dir
from nomon.store import MIGRATIONS, SCHEMA_VERSION, SchemaVersionError, Store
from tests import old_database as old

VERSIONS = range(1, SCHEMA_VERSION + 1)


def _database(path: Path) -> tuple[dict, dict]:
    """The columns and the rows of every table, and with them the indexes."""
    db = sqlite3.connect(path)
    names = [name for (name,) in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table' ORDER BY name")]
    schema = {name: sorted(row[1:] for row in db.execute(f"PRAGMA table_xinfo({name})")) for name in names}
    schema["indexes"] = sorted(db.execute("SELECT name, sql FROM sqlite_schema WHERE sql LIKE 'CREATE INDEX%'"))
    db.row_factory = sqlite3.Row
    rows = {name: [dict(row) for row in db.execute(f"SELECT * FROM {name} ORDER BY rowid")] for name in names}
    db.close()
    return schema, rows


def test_every_version_has_a_recorded_database():
    assert {int(path.stem) for path in old.FOLDER.glob("*.json")} == set(VERSIONS)
    assert len(MIGRATIONS) == SCHEMA_VERSION


def test_programs_that_open_an_old_database_together_upgrade_it_once(tmp_path):
    """Each reads the version, and a slower one must not take the new database for the old one."""
    path = tmp_path / "engine.db"
    old.restore(1, tmp_path, path)
    _, before = _database(path)
    program = (
        "import sys; from pathlib import Path; from nomon.store import Store; "
        "print(flush=True); sys.stdin.read(1); Store(Path(sys.argv[1])).close()"
    )
    command = [sys.executable, "-c", program, str(path)]
    started = [subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) for _ in range(4)]
    for process in started:
        assert process.stdin and process.stdout
        process.stdout.readline()
    for process in started:
        assert process.stdin
        process.stdin.close()
    assert [process.wait(60) for process in started] == [0] * 4
    assert _database(tmp_path / "engine.db.1")[1] == before, "the way back holds the old rows"


@pytest.mark.parametrize("version", VERSIONS)
def test_an_old_database_is_upgraded_and_ends_its_round_the_same(version, tmp_path, monkeypatch):
    numbers = (old.STOP, old.STOP + 1)
    whole, fresh, chain, _ = old.engine(tmp_path / "whole", monkeypatch)
    old.play(whole, chain, range(old.STOP + 2))
    fresh.close()

    made, today, chain, _ = old.stopped(tmp_path / "old", monkeypatch)
    chain.keeps = (
        old.rounds.ARCHIVE
    )  # An upgrade takes no hour, but the old release has not kept what the new one keeps.
    today.close()
    path = today.db_path
    shutil.rmtree(today.blobs)
    path.unlink()
    old.restore(version, tmp_path / "old", path)
    _, before = _database(path)

    with Store(path) as store:
        schema, after = _database(path)
        assert schema == _database(fresh.db_path)[0], "an upgraded database has another shape than a new one"
        for table, rows in before.items():
            kept = rows and set(rows[0]) & set(after[table][0])
            assert [{key: row[key] for key in kept} for row in after[table]] == [
                {key: row[key] for key in kept} for row in rows
            ]
        made.store = store
        old.play(made, chain, numbers)
    for number in numbers:
        first, second = (e.cfg.rounds_dir / e.cfg.network_name / str(number) for e in (whole, made))
        names = sorted(path.name for path in first.iterdir())
        assert names == sorted(path.name for path in second.iterdir())
        for name in set(names) - {"round.sig"}:
            assert (first / name).read_bytes() == (second / name).read_bytes(), f"round {number}: {name}"
        verify_round_dir(second, validator_hotkey=made.cfg.validator_hotkey)


def test_a_newer_database_is_refused_and_left_alone(tmp_path):
    path = tmp_path / "engine.db"
    Store(path).close()
    db = sqlite3.connect(path)
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    db.close()
    before = path.read_bytes()
    for read_only in (False, True):
        with pytest.raises(SchemaVersionError, match=f"schema version {SCHEMA_VERSION + 1}"):
            Store(path, read_only=read_only)
    assert path.read_bytes() == before


def test_a_migration_that_stops_half_way_changes_nothing(tmp_path, monkeypatch):
    path = tmp_path / "engine.db"
    old.restore(1, tmp_path, path)
    before = _database(path)
    monkeypatch.setattr("nomon.store.MIGRATIONS", (*MIGRATIONS[:1], "CREATE TABLE extra (n INTEGER) STRICT; WRONG"))
    with pytest.raises(sqlite3.OperationalError):
        Store(path)
    assert _database(path) == before
    monkeypatch.undo()
    with Store(path) as store:
        assert store.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


def test_a_copy_from_before_the_upgrade_is_kept(tmp_path):
    """The program before this one cannot read the new schema. Going back needs the database as it was."""
    path = tmp_path / "engine.db"
    old.restore(1, tmp_path, path)
    before = _database(path)
    Store(path).close()
    assert _database(tmp_path / "engine.db.1") == before
