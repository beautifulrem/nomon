"""The metrics of a validator, its alert rules and the dashboard (OBS-02, OBS-06). The rules themselves are tried by
`deploy/check.sh alerts`."""

import json
import re
import sqlite3

import pytest

from nomon import metrics
from spec.entries import cutoff_block
from tests import test_monitor as chain
from tests.test_links import ROOT

KIT = ROOT / "deploy" / "monitoring"
# What the recorders of the validator that makes the lists write. The tests of the recorders hold them to it.
RECORDERS = {"nomon_source_last_ok_seconds", "nomon_records_bytes", "nomon_watch_time_seconds"}
# The columns that the metrics read, as the engine's store has them.
TABLES = """
CREATE TABLE round (number INTEGER PRIMARY KEY, state TEXT NOT NULL, cutoff_block INTEGER) STRICT;
CREATE TABLE event (id INTEGER PRIMARY KEY, round INTEGER, process TEXT NOT NULL, code TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '{}') STRICT;
"""


@pytest.fixture
def folder(tmp_path):
    with sqlite3.connect(tmp_path / "engine.db") as db:
        db.executescript(TABLES)
        rounds = [(1, "weighed", 1_000), (2, "missed", 2_000), (3, "running", 3_000), (4, "collecting", 4_000)]
        db.executemany("INSERT INTO round VALUES (?, ?, ?)", rounds)
        codes = ["ok", "ok", "I_TIMEOUT", "X_MEMORY"]
        db.executemany("INSERT INTO event (round, process, code) VALUES (3, 'runner', ?)", [(c,) for c in codes])
        db.execute("INSERT INTO event (round, process, code) VALUES (3, 'engine', 'round_open')")
        db.execute("INSERT INTO event (round, process, code) VALUES (3, 'sources', 'not_understood')")
    db.close()
    for name in ("6.12.9-amd64", "6.12.74-amd64"):
        (tmp_path / "modules" / name).mkdir(parents=True)
    return tmp_path


def lines(folder, *ends, running="6.12.74-amd64", monkeypatch):
    urls = dict(zip((chain.ONE, chain.TWO), ends, strict=True))

    def connect(url):
        if isinstance(urls[url], Exception):
            raise urls[url]
        return urls[url]

    monkeypatch.setattr(chain.monitor, "TRIES", 1)
    monkeypatch.setattr(metrics, "MODULES", folder / "modules")
    monkeypatch.setattr(metrics, "release", lambda: running)
    head = max((end.finalized_block for end in ends if isinstance(end, chain.Endpoint)), default=0)
    now = chain.T0 + chain.STEP * head
    metrics.run(chain.NETWORK, chain.P, folder / "engine.db", folder / "nomon.prom", connect, lambda: now)
    text = (folder / "nomon.prom").read_text()
    return dict(line.rsplit(" ", 1) for line in text.splitlines() if not line.startswith("#"))


def test_a_healthy_validator(folder, monkeypatch):
    end = chain.Endpoint(4_800, ([4_700], [4_600]))
    said = lines(folder, end, end, monkeypatch=monkeypatch)
    disk = float(said.pop("nomon_disk_free_ratio"))
    assert 0 < disk < 1
    assert {name: value for name, value in said.items() if name.startswith("nomon_jobs") and value != "0"} == {
        'nomon_jobs_total{code="I_TIMEOUT"}': "1",
        'nomon_jobs_total{code="X_MEMORY"}': "1",
        'nomon_jobs_total{code="ok"}': "2",
    }
    assert said['nomon_jobs_total{code="I_HOST"}'] == "0"  # there before the first fault, or its rise is not seen
    assert {name: value for name, value in said.items() if not name.startswith("nomon_jobs")} == {
        "nomon_metrics_time_seconds": str(chain.T0 + chain.STEP * 4_800),
        "nomon_chain_head_age_seconds": "0",
        "nomon_endpoints_ok": "2",
        "nomon_endpoints_agree": "1",
        'nomon_weight_age_blocks{hotkey="hot-1",mechanism="0"}': "99",
        'nomon_weight_age_blocks{hotkey="hot-1",mechanism="1"}': "199",
        'nomon_not_understood_total{code="not_understood"}': "1",
        'nomon_not_understood_total{code="nothing_understood"}': "0",
        'nomon_not_understood_total{code="strange"}': "0",
        "nomon_round_number": "4",
        "nomon_round_open_age_blocks": "1799",  # round 3: the oldest that is not finished
        'nomon_rounds{state="collecting"}': "1",
        'nomon_rounds{state="missed"}': "1",
        'nomon_rounds{state="published"}': "0",
        'nomon_rounds{state="running"}': "1",
        'nomon_rounds{state="void"}': "0",
        'nomon_rounds{state="weighed"}': "1",
        "nomon_kernel_current": "1",
    }


def test_what_cannot_be_seen_is_left_out_and_not_called_well(folder, monkeypatch):
    dead = OSError("no route")
    said = lines(folder, dead, dead, monkeypatch=monkeypatch)
    assert said["nomon_chain_head_age_seconds"] == "+Inf" and said["nomon_endpoints_ok"] == "0"
    assert not [name for name in said if name.startswith(("nomon_weight", "nomon_endpoints_agree", "nomon_round_open"))]
    said = lines(folder, chain.Endpoint(4_800), chain.Endpoint(4_800, fork="ff"), monkeypatch=monkeypatch)
    assert said["nomon_endpoints_agree"] == "0" and 'nomon_weight_age_blocks{hotkey="hot-1",mechanism="0"}' not in said


def test_a_mechanism_without_weights_is_older_than_every_limit(folder, monkeypatch):
    end = chain.Endpoint(4_800, ([4_700], ()))
    said = lines(folder, end, end, monkeypatch=monkeypatch)
    assert said['nomon_weight_age_blocks{hotkey="hot-1",mechanism="1"}'] == "+Inf"


def test_a_validator_that_lost_its_uid_is_older_than_every_limit(folder, monkeypatch):
    gone = chain.Endpoint(4_800, ([4_700], [4_700]), keys=("hot-0",))
    said = lines(folder, gone, gone, monkeypatch=monkeypatch)
    assert said['nomon_weight_age_blocks{hotkey="hot-1",mechanism="0"}'] == "+Inf"


def test_a_round_that_nobody_opens_grows_old_from_its_cutoff_on(folder, monkeypatch):
    """The engine opens a round at its cutoff. One that stops when all rounds are finished opens the next one never."""
    with sqlite3.connect(folder / "engine.db") as db:
        db.execute("UPDATE round SET state = 'weighed'")
        db.execute("INSERT INTO round VALUES (5, 'missed', NULL)")  # it was never opened, so it has no cutoff block
    db.close()
    cutoff = cutoff_block(6, chain.NETWORK["first_cutoff"], chain.P)
    for head, age in (cutoff - 100, "0"), (cutoff + 1, "0"), (cutoff + 14_102, "14101"):
        end = chain.Endpoint(head)
        assert lines(folder, end, end, monkeypatch=monkeypatch)["nomon_round_open_age_blocks"] == age


def test_an_engine_that_never_opened_a_round_is_late_from_the_first_cutoff_on(folder, monkeypatch):
    with sqlite3.connect(folder / "engine.db") as db:
        db.execute("DELETE FROM round")
    db.close()
    first = chain.NETWORK["first_cutoff"]
    for head, age in (first - 100, "0"), (first + 14_102, "14101"):
        end = chain.Endpoint(head)
        said = lines(folder, end, end, monkeypatch=monkeypatch)
        assert said["nomon_round_open_age_blocks"] == age and "nomon_round_number" not in said


@pytest.mark.parametrize(
    ("said", "then", "labels"),
    [
        (
            "F_UNREACHABLE: deb.debian.org: F_UNREACHABLE: status 503, None",
            "I_LIST",
            'host="deb.debian.org",status="503"',
        ),
        (
            "F_UNREACHABLE: deb.debian.org: F_UNREACHABLE: TimeoutError()",
            "I_LIST",
            'host="deb.debian.org",status="none"',
        ),
        ("F_UNREACHABLE: deb.debian.org: F_UNREACHABLE: status 503, None", "tasks_selected", None),
        ("F_UNREACHABLE: deb.debian.org: F_UNREACHABLE: status 503, None", "tasks_verified", None),
        ("F_UNREACHABLE: status 503, None", "I_LIST", None),
        ('F_UNREACHABLE: a"} 1: status 503', "I_LIST", None),
    ],
)
def test_a_lost_round_names_the_host_that_ended_its_draw(folder, monkeypatch, said, then, labels):
    """A later try of the same draw may have come through. Then the round was lost for another reason."""
    with sqlite3.connect(folder / "engine.db") as db:
        entry, draw = '{"entry": "hot:1"}', json.dumps({"state": "listed", "why": said})
        first = draw.replace("deb.debian.org", "pypi.org")  # an earlier try, which another host ended
        rows = [(2, "F_UNREACHABLE", first), (3, "F_UNREACHABLE", draw), (2, "F_UNREACHABLE", draw)]
        rows += [(2, "F_UNREACHABLE", entry), (2, then, "{}")]
        db.executemany("INSERT INTO event (round, process, code, detail) VALUES (?, 'engine', ?, ?)", rows)
    db.close()
    end = chain.Endpoint(4_800, ([4_700], [4_600]))
    told = {name: value for name, value in lines(folder, end, end, monkeypatch=monkeypatch).items() if "lost" in name}
    assert told == ({f"nomon_round_lost_host{{{labels}}}": "2"} if labels else {})


def test_the_database_of_the_engine_is_opened_for_reading_only(folder, monkeypatch):
    opened, connect = [], sqlite3.connect

    def look_inside(*arguments, **options):
        db = connect(*arguments, **options)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("DELETE FROM round")
        opened.append(arguments)
        return db

    monkeypatch.setattr(sqlite3, "connect", look_inside)
    end = chain.Endpoint(4_800)
    lines(folder, end, end, monkeypatch=monkeypatch)
    assert len(opened) == 1


def test_a_newer_kernel_that_does_not_run_is_told(folder, monkeypatch):
    end = chain.Endpoint(4_800)
    assert lines(folder, end, end, running="6.12.9-amd64", monkeypatch=monkeypatch)["nomon_kernel_current"] == "0"
    monkeypatch.setattr(metrics, "MODULES", folder / "none")  # in a container there is no list
    assert metrics.kernel(folder / "none", "6.12.9-amd64") is None


# --- The kit ---


def names(text: str) -> set[str]:
    return set(re.findall(r"\bnomon_[a-z_]+", text))


def test_the_kit_shows_itself_to_its_own_machine_only_and_nobody_can_log_in():
    text = (KIT / "compose.yaml").read_text()
    assert re.findall(r"^    ports: (.*)$", text, re.MULTILINE) == [
        '["127.0.0.1:9090:9090"]',
        '["127.0.0.1:3000:3000"]',
    ]
    assert text.count("ports:") == 2 and "network_mode" not in text
    settings = dict(re.findall(r'^      GF_AUTH_(\w+): "?(\w+)"?', text, re.MULTILINE))
    # Without the last one, admin with the password admin can change everything through the API.
    wanted = {"ANONYMOUS_ENABLED": "true", "ANONYMOUS_ORG_ROLE": "Viewer", "DISABLE_LOGIN_FORM": "true"}
    assert settings == wanted | {"BASIC_ENABLED": "false"}


def test_every_metric_has_its_place():
    """The list, the program, the alert rules, the dashboard and the table in the documentation name the same metrics."""
    known = set(metrics.METRICS) | RECORDERS
    assert names((ROOT / "nomon" / "metrics.py").read_text()) == set(metrics.METRICS)
    shown, alarmed = (names((KIT / name).read_text()) for name in ("dashboard.json", "alerts.json"))
    assert shown == known
    assert alarmed <= known
    assert names((ROOT / "docs" / "monitoring.md").read_text()) == known


def test_every_alert_has_a_severity_a_runbook_and_a_test():
    rules = [rule for group in json.loads((KIT / "alerts.json").read_text())["groups"] for rule in group["rules"]]
    tried = json.loads((KIT / "alerts-test.json").read_text())["tests"]
    fired = {case["alertname"] for test in tried for case in test["alert_rule_test"] if case.get("exp_alerts")}
    quiet = {case["alertname"] for test in tried for case in test["alert_rule_test"] if not case.get("exp_alerts")}
    runbook = (ROOT / "docs" / "monitoring.md").read_text().split("## When an alert fires")[1].split("\n## ")[0]
    for rule in rules:
        assert rule["labels"]["severity"] in ("warn", "page")
        assert f"| {rule['annotations']['runbook']} |" in runbook, rule["alert"]
    assert {rule["alert"] for rule in rules} == fired == quiet
