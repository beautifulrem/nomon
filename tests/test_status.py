"""Tests for `nomon/status.py` and `nomon status` CLI (OBS-01)."""

import json
import sys
from pathlib import Path

from deploy import state
from nomon import cli
from nomon.receipts import verify_round_dir
from nomon.status import format_status, query_round, read_status
from spec.entries import cutoff_block
from spec.formats import dump
from spec.params import load
from tests.test_round import (
    ARCHIVE,
    OWNER,
    TO_COMPARED,
    TO_PUBLISHED,
    VAL1_KP,
    RecordedChain,
    _build_engine,
    _drive_round,
    _network,
    _rdir,
    _run_at,
)


def test_public_state_counts_signed_rounds_including_a_void(tmp_path, monkeypatch):
    net, p = _network(), load("localnet")
    chain = RecordedChain(net, start_block=net["first_cutoff"])
    eng, store, _ = _build_engine(tmp_path, chain)
    monkeypatch.setattr(state, "ROOT", eng.cfg.rounds_dir.parent)
    assert _drive_round(eng, chain, 0, p)[-1] == "published"
    assert state.rounds("localnet") == {"rounds": 1, "records": 0}
    chain.advance_to(cutoff_block(1, net["first_cutoff"], p) + p["list_deadline_block"] + 1)
    assert eng.run(1) == "void"
    checked = verify_round_dir(_rdir(store, 1), validator_hotkey=VAL1_KP.ss58_address)
    assert checked["round"]["state"] == "void" and not checked["files"]
    assert state.rounds("localnet") == {"rounds": 2, "records": 0}


def test_nomon_status_human_and_json_and_round_query(tmp_path: Path, monkeypatch, capsys):
    net = _network(first_cutoff=2000)
    p = load("localnet")
    cut = cutoff_block(0, 2000, p)
    chain = RecordedChain(net, start_block=cut)
    chain.keeps = ARCHIVE
    eng, st, _ = _build_engine(tmp_path, chain, network=net)
    assert _drive_round(eng, chain, 0, p)[-1] == "published"

    rdir = _rdir(st, 0)
    chain_rows = [
        {"block": 3500, "hotkey": OWNER, "mechanism": 0, "planned": 65535, "returned": 65535, "uid": 0, "v": 1},
        {"block": 3510, "hotkey": OWNER, "mechanism": 1, "planned": 65535, "returned": 65535, "uid": 0, "v": 1},
    ]
    chain.advance_to(3600)
    confirmed = chain.block(chain_rows[0]["block"]).time
    monkeypatch.setattr("nomon.store.time.time", lambda: confirmed + 3600)
    (rdir / "chain.json").write_bytes(dump("chain", chain_rows))
    assert eng.step(0) == "weighed"
    db_path = st.db_path
    st.close()

    # Round 1 has begun with the draw of round 0, and it is what the engine works on once round 0 is over.
    info = read_status(db_path, net, p, head_block=3600)
    assert info["round"] == 1
    assert info["state"] == "collecting"
    assert info["reason"] is None
    assert info["next_deadline"]["block"] == cutoff_block(1, 2000, p) + p["list_deadline_block"]
    assert info["weights"]["last_round"] == 0
    assert info["weights"]["age_blocks"] == 100
    assert info["weights"]["age_seconds"] == 1200
    assert read_status(db_path, net, p, now=confirmed + 3660)["weights"]["age_seconds"] == 3660
    assert query_round(db_path, 0)["events"][-1]["at"] == confirmed + 3600

    # The measured age comes from the validated reading, independent of later changes on disk.
    for row in chain_rows:
        row["block"] = 3600
    (rdir / "chain.json").write_bytes(dump("chain", chain_rows))
    assert read_status(db_path, net, p, head_block=3600)["weights"] == info["weights"]

    human = format_status(info)
    assert "state         collecting" in human
    assert "next deadline list_deadline" in human
    assert "weights age   1200 s, 100 blocks" in human

    # CLI `nomon status --json` and human mode.
    monkeypatch.setattr(sys, "argv", ["nomon", "status", "--db", str(db_path), "--network", "testnet", "--json"])
    assert cli.main() == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["state"] == "collecting" and parsed["round"] == 1

    monkeypatch.setattr(sys, "argv", ["nomon", "status", "--db", str(db_path), "--network", "testnet"])
    assert cli.main() == 0
    assert "collecting" in capsys.readouterr().out

    # OBS-01 single-query reconstruction from commitment through weights across processes.
    monkeypatch.setattr(sys, "argv", ["nomon", "status", "--db", str(db_path), "--round", "0", "--json"])
    assert cli.main() == 0
    rebuilt = json.loads(capsys.readouterr().out)
    procs = {ev["process"] for ev in rebuilt["events"]}
    codes = [ev["code"] for ev in rebuilt["events"]]
    assert {"chain", "engine", "runner", "publisher"} <= procs
    assert codes[0] == "round_open"
    assert "lists_committed" in codes
    assert "tasks_selected" in codes
    assert "result_committed" in codes
    assert "round_published" in codes
    assert sum(event["process"] == "runner" for event in rebuilt["events"]) == len(rebuilt["jobs"])
    assert codes[-1] == "round_weighed"
    assert len(rebuilt["plans"]) == 2
    assert query_round(db_path, 0) == rebuilt


def test_the_status_names_the_round_that_is_judged_and_not_the_one_after_it(tmp_path):
    chain = RecordedChain(_network(), start_block=2000)
    engine, store, _ = _build_engine(tmp_path, chain)

    def status():
        info = read_status(store.db_path, chain.network, engine.cfg.p)
        return info["round"], info["state"], info["next_deadline"]["name"]

    assert _run_at(engine, chain, 0, *TO_COMPARED) == "compared"
    assert len(store.rounds_all()) == 2 and status() == (0, "compared", "plan")
    _run_at(engine, chain, 0, *TO_PUBLISHED[4:])
    store.save_round(1, "open")
    assert status() == (0, "published", "next_cutoff")


def test_status_reports_a_missing_database_without_creating_one(tmp_path, monkeypatch, capsys):
    missing = tmp_path / "absent.db"
    monkeypatch.setattr(sys, "argv", ["nomon", "status", "--db", str(missing)])
    assert cli.main() == 2
    assert capsys.readouterr().err and not missing.exists()


def test_nomon_status_reports_void_reason_and_archive_warning(tmp_path: Path):
    net = _network(first_cutoff=2000)
    p = load("localnet")
    chain = RecordedChain(net, start_block=cutoff_block(0, 2000, p) + p["list_deadline_block"] + 5)
    eng, st, _ = _build_engine(tmp_path, chain, network=net)
    assert eng.run(0) == "void"
    with st.tx():
        st.save_round(0, "void", archive_checked=0)
    db_path = st.db_path
    st.close()

    info = read_status(db_path, net, p, head_block=3000)
    assert info["state"] == "void" and info["reason"] == "I_LIST"
    assert info["archive_warning"] is True and info["archive_unchecked_rounds"] == [0]
    text = format_status(info)
    assert "void (I_LIST)" in text
    assert "no archive node" in text
