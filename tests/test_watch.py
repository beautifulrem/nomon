"""A recorder that fails or has gone quiet is noticed."""

from types import SimpleNamespace

import pytest

from nomon.sources import record, watch
from nomon.sources.memory import P, Wait
from spec.params import sources
from tests.test_record import NOON, TERMS, Web

LISTED = sorted(source for names in sources().values() for source in names)
WARN, ALARM = P["record_quiet_warn_seconds"], P["record_quiet_alarm_seconds"]


def broken(since):
    raise ValueError("another reply than expected")
    yield


def slow(since):
    raise Wait(since.now() + 600, "slow down")
    yield


@pytest.fixture
def recorder(tmp_path, monkeypatch):
    """Run the real recorder for a source at a time, with an adapter that the test names."""
    monkeypatch.setattr(record, "terms_of", lambda source: TERMS)

    def run(source: str, at: int, work=lambda since: iter([])) -> None:
        monkeypatch.setattr(record, "import_module", lambda name: SimpleNamespace(list=work))
        web = Web()
        web.now = at
        record.run(source, tmp_path, fetch=web, clock=lambda: web.now)

    return run


def lines(tmp_path) -> dict[str, str]:
    rows = [line.rsplit(" ", 1) for line in (tmp_path / "watch.prom").read_text().splitlines() if line[0] != "#"]
    return dict(rows)


def test_each_source_of_the_rules_has_a_line_that_a_monitor_can_read(tmp_path, recorder, capsys):
    for source in LISTED:
        recorder(source, NOON)
    capsys.readouterr()  # what the recorders said about their own runs
    assert watch.run(tmp_path, clock=lambda: NOON + 900) == 0
    found = lines(tmp_path)
    assert {found.pop(f'nomon_source_last_ok_seconds{{source="{source}"}}') for source in LISTED} == {"900"}
    assert found.pop("nomon_watch_time_seconds") == str(NOON + 900)
    assert int(found.pop("nomon_records_bytes")) > 0
    assert found == {}
    assert "<" not in capsys.readouterr().out  # nothing to warn about


def test_only_a_good_run_counts(tmp_path, recorder, capsys):
    for source in LISTED:
        recorder(source, NOON)
    recorder("debian", NOON + WARN, broken)
    recorder("pypi", NOON + WARN, slow)
    recorder("github", NOON + WARN)
    capsys.readouterr()  # the recorders warned about their own runs
    assert watch.run(tmp_path, clock=lambda: NOON + WARN + 60) == 0
    found, said = lines(tmp_path), capsys.readouterr().out
    assert found['nomon_source_last_ok_seconds{source="debian"}'] == str(WARN + 60)
    assert found['nomon_source_last_ok_seconds{source="pypi"}'] == str(WARN + 60)
    assert found['nomon_source_last_ok_seconds{source="github"}'] == "60"
    assert [line.split(":")[0] for line in said.splitlines() if line.startswith("<4>")] == [
        "<4>debian",
        "<4>fdroid",
        "<4>huggingface",
        "<4>pypi",
        "<4>sn127",
    ]
    assert "<3>" not in said


def test_a_day_of_silence_is_an_alarm(tmp_path, recorder, capsys):
    for source in LISTED:
        recorder(source, NOON)
    for source in LISTED[1:]:
        recorder(source, NOON + ALARM)  # written into the files of the next day
    assert watch.run(tmp_path, clock=lambda: NOON + ALARM - 1) == 0
    capsys.readouterr()
    assert watch.run(tmp_path, clock=lambda: NOON + ALARM) == 1
    assert [line for line in capsys.readouterr().out.splitlines() if line[0] == "<"] == [
        f"<3>{LISTED[0]}: no good run for 24 hours"
    ]


def test_a_source_that_never_ran_is_an_alarm(tmp_path, recorder, capsys):
    for source in LISTED[1:]:
        recorder(source, NOON)
    recorder(LISTED[0], NOON, broken)
    assert watch.run(tmp_path, clock=lambda: NOON + 60) == 1
    assert lines(tmp_path)[f'nomon_source_last_ok_seconds{{source="{LISTED[0]}"}}'] == "+Inf"
    assert f"<3>{LISTED[0]}: no good run yet" in capsys.readouterr().out
