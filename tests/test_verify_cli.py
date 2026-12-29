"""A local archive can be checked with no wallet and incomplete evidence can never pass."""

import hashlib
import json
import os
import shutil
import sqlite3
import sys
from contextlib import nullcontext
from dataclasses import asdict
from pathlib import Path
from tempfile import mkdtemp
from types import SimpleNamespace

import pytest

from nomon import cli
from nomon.chain import Chain, Unavailable, drand, seal, validator_text
from nomon.job import find_runner, run_task
from nomon.preferences import write
from nomon.receipts import ReceiptMismatch
from nomon.sources.tasks import candidates_of, select_tasks
from nomon.verdict import verdict
from nomon.versions import versions
from spec.codes import Refused
from spec.cost import unpacker_share
from spec.entries import drand_round_at, drand_time
from spec.formats import RESULT_NUMBERS, digest, dump, encode, rules_hash, tagged, write_text
from spec.params import load
from spec.records import new
from spec.steering import snapshot_blocks
from tests.test_chain import ALICE, NETWORK, ROUND, SIGNATURE, Link
from tests.test_native_tasks import _raw
from tests.test_round import (
    ARCHIVE,
    MINER1_KP,
    MINER2_KP,
    OWNER,
    TO_PUBLISHED,
    VAL1_KP,
    VAL2_KP,
    MemoryPeers,
    RecordedChain,
    _build_engine,
    _drive_round,
    _network,
    _rdir,
    _run_at,
    _use_rules,
)
from tests.test_sources_contract import _deb_package, _fake_downloader, _wheel_package
from tests.test_weights_sources import _range_getter, _st_blob


@pytest.mark.parametrize("kind", ["file", "folder", "nothing", "pipe"])
@pytest.mark.parametrize(
    "place",
    [
        "rounds/x/context.json",
        "rounds/x/0",
        "rounds/x/0/state.json",
        "rounds/x/peer/0/.hidden",
        "rounds/source-cache",
        "rounds/source-cache/.ab.new",
        "rounds/materials/ab",
        "engine.db-wal",
    ],
)
def test_an_archive_with_links_is_not_read(tmp_path, monkeypatch, capsys, place, kind):
    home, path = tmp_path / "home", tmp_path / "archive" / place
    home.mkdir()
    (home / "file").write_text("precious")
    (tmp_path / "archive/rounds/x").mkdir(parents=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "pipe":
        os.mkfifo(path)
    else:
        path.symlink_to({"folder": home}.get(kind, home / kind))
    line = ["nomon", "verify", str(tmp_path / "archive/rounds/x/1"), "--network", "localnet", "--json"]
    monkeypatch.setattr(cli.sys, "argv", [*line, "--fetch", str(home)])
    assert cli.main() == 1
    said = json.loads(capsys.readouterr().out)
    assert said["status"] == "not checked" and "only files and folders" in said["reason"], said
    assert [file.read_text() for file in home.iterdir()] == ["precious"]


def test_verify_fails_closed_without_round_or_context(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "0"
    folder.mkdir()
    monkeypatch.setattr(cli.sys, "argv", ["nomon", "verify", str(folder), "--network", "localnet", "--json"])
    assert cli.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "not checked"
    assert "context.json" in result["reason"]


@pytest.mark.parametrize(
    ("lost", "shown"), [("peer/0/round.sig", "'peer/0/round.sig'"), ("../materials/ab", "'../materials/ab'")]
)
def test_a_missing_file_is_named_from_the_folder_of_the_rounds(tmp_path, monkeypatch, capsys, lost, shown):
    from nomon import verify

    root = tmp_path / "v1/recorded"
    (root / "0").mkdir(parents=True)

    def missing(folder, *_):
        (folder.parent.parent / "materials/ab" if "materials" in lost else folder.parent / lost).read_bytes()

    monkeypatch.setattr(verify, "verify", missing)
    monkeypatch.chdir(root)
    for target in (str(root / "0"), "0"):
        monkeypatch.setattr(cli.sys, "argv", ["nomon", "verify", target, "--network", "localnet", "--json"])
        assert cli.main() == 1
        reason = json.loads(capsys.readouterr().out)["reason"]
        assert shown in reason and str(tmp_path) not in reason


def test_recorded_commitments_check_the_text_hash_and_block_boundaries():
    from nomon.verify import check_text

    text = write_text("t", 2, digest("tasks", b"test"))
    row = {"text": text, "block": 50, "hash": "50" * 32}
    check_text(row, ALICE, text, 50, 60, None)
    check_text(row | {"block": 60}, ALICE, text, 50, 60, None)
    for change in ({"text": text + "1"}, {"hash": ""}, {"block": 49}, {"block": 61}):
        with pytest.raises(ValueError, match="commitment"):
            check_text(row | change, ALICE, text, 50, 60, None)


def test_live_commitment_is_read_at_the_stored_hash():
    from nomon.verify import check_text

    link = RecordedChain(_network(), start_block=2_400)
    link.keeps = ARCHIVE
    text = write_text("t", 0, digest("tasks", b"test"))
    row = {"text": text, "block": 2_100, "hash": link.block(2_100).hash}
    with pytest.raises(ValueError, match="commitment"):
        check_text(row, ALICE, text, 2_000, 2_300, link)


def test_verify_separates_a_missing_rpc_from_a_confirmed_difference(tmp_path, monkeypatch, capsys):
    from nomon import verify

    def down(endpoint):
        raise OSError("offline")

    monkeypatch.setattr(cli.sys, "argv", ["nomon", "verify", str(tmp_path), "--json"])

    def silent(*_):
        raise Refused("F_UNREACHABLE", "no host")

    cut_off, whole = Chain(NETWORK, down), Chain(NETWORK, lambda _: Link())
    for ask, status in (
        (lambda *_: cut_off.block(999, "0" * 64), "not checked"),
        (lambda *_: whole.block(999, "0" * 64), "mismatch"),
        (silent, "not checked"),
    ):
        monkeypatch.setattr(verify, "verify", ask)
        assert cli.main() == 1
        assert json.loads(capsys.readouterr().out)["status"] == status


def test_a_chain_that_gives_no_clear_answer_is_no_mismatch(tmp_path, monkeypatch, capsys):
    from nomon import verify

    def silent(_):
        raise ValueError("no relay")

    links = {"a": Link(), "b": Link()}
    links["b"].fork = 990
    for link in links.values():
        link.pulses = {}
    monkeypatch.setattr(drand, "get_signature_for_round", silent)
    monkeypatch.setattr(cli.sys, "argv", ["nomon", "verify", str(tmp_path), "--json"])
    reader = Chain(NETWORK, links.__getitem__)
    for ask, cause in ((lambda *_: reader.block(999), "differ"), (lambda *_: reader.signature(ROUND), "no relay")):
        monkeypatch.setattr(verify, "verify", ask)
        assert cli.main() == 1
        result = json.loads(capsys.readouterr().out)
        assert result["status"] == "not checked" and cause in result["reason"]


def test_verify_rejects_ambiguous_round_names_and_nonobject_start_lines(tmp_path, monkeypatch, capsys):
    (tmp_path / "context.json").write_text('{"validators":[],"start":[]}')
    for name, cause in [("00", "numbered"), ("0", "context")]:
        target = tmp_path / name
        target.mkdir()
        monkeypatch.setattr(cli.sys, "argv", ["nomon", "verify", str(target), "--network", "localnet", "--json"])
        assert cli.main() == 1
        verdict = json.loads(capsys.readouterr().out)
        assert verdict["status"] == "mismatch" and cause in verdict["reason"]


def _feed(chain, p, cache):
    cut = chain.block(chain.network["first_cutoff"])
    raw, files = [], {}
    for i in range(p["tasks_per_round"]):
        name = f"sample{i}"
        if i % 2:
            source = "debian"
            old, new = [_deb_package(name, data, "Files: *\nLicense: MIT\n")[0] for data in (b"old", b"new")]
        else:
            source = "pypi"
            old, new = [
                _wheel_package(name, version, version.encode(), "License-Expression: MIT")[0]
                for version in ("1.0.0", "1.1.0")
            ]
        row, blobs = _raw(
            source,
            name,
            old_blob=old,
            new_blob=new,
            published=cut.time + 1,
            first_seen=cut.time + 2,
            project_since=cut.time - 400 * 86400,
        )
        raw.append(row)
        files.update(blobs)
    cache.mkdir()
    for value in files.values():
        (cache / hashlib.sha256(value).hexdigest()).write_bytes(value)
    return candidates_of(raw, cut.time, p=p), _fake_downloader(files)[0]


def _drawn(tmp_path, change=None, get=None):
    """A signed draw and what draws it again. `change` edits the first two candidates; `get` replaces the download."""
    from nomon.verify import _draw

    p, net = load("localnet"), _network()
    chain = RecordedChain(net, start_block=net["first_cutoff"])
    chain.keeps = ARCHIVE
    rows, honest = _feed(chain, p, tmp_path / "source-cache")
    cut = chain.block(net["first_cutoff"]).time
    rows = [row | (change(cut) if change else {}) for row in rows[:2]] + rows[2:]
    get = get(rows, honest) if get else honest
    tasks = select_tasks(rows, "ab" * 32, cut, tmp_path / "first", p=p, get=get, keep_trees=True)["tasks"]
    files, header = {"candidates": rows, "tasks": tasks}, {"selection_hash": "ab" * 32}
    return files, lambda **how: _draw(
        tmp_path, Path(mkdtemp(dir=tmp_path)), files, header, (cut, cut + 10**6), p, **how
    )


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda _: {}, None),
        (lambda cut: {"published": cut}, "T_EARLY"),
        (lambda cut: {"project_since": cut - 5}, "T_PROJECT"),
    ],
)
def test_a_candidate_that_the_rules_forbid_is_found(tmp_path, change, code):
    _, draw = _drawn(tmp_path, change)
    if code is None:
        draw()
    else:
        with pytest.raises(ValueError, match=code):
            draw()


@pytest.mark.parametrize("found", [None, b"another file"])
def test_a_drawn_file_that_vanished_is_no_mismatch(tmp_path, found):
    from nomon.verify import NotChecked

    def get(rows, honest):
        lost = rows[0]["new_files"][0][0]

        def flaky(url, dest, *more):
            if url != lost:
                return honest(url, dest, *more)
            if found is None:
                raise Refused("F_UNREACHABLE", "status 404")
            dest.write_bytes(found)

        return flaky

    files, draw = _drawn(tmp_path, get=get)
    (gone,) = files["tasks"]["passed"]
    assert gone["code"] == "T_GONE" and (gone["found_sha256"] is None) == (found is None)
    kept = {sha for row in files["candidates"][1:] for _, _, sha, _ in row["old_files"] + row["new_files"]}
    for file in (tmp_path / "source-cache").iterdir():
        if file.name not in kept:
            file.unlink()
    assert draw() == [gone["project"]]
    # Whatever else is wrong is still found.
    gone["position"] += 1
    with pytest.raises(ReceiptMismatch, match="draw"):
        draw()
    gone["position"] -= 1
    # The archive lacks a file that nobody calls vanished: that is no proof against the validator either.
    (tmp_path / "source-cache" / files["candidates"][1]["new_files"][0][2]).unlink()
    with pytest.raises(NotChecked, match="source file"):
        draw()


def test_a_round_with_a_vanished_file_is_not_checked(tmp_path, monkeypatch, capsys):
    from nomon import verify

    root, *_ = _history(tmp_path, monkeypatch, "void")
    monkeypatch.setattr(verify, "_draw", lambda *_: ["pypi:lost"])
    monkeypatch.setattr(cli.sys, "argv", ["nomon", "verify", str(root / "0"), "--network", "localnet", "--json"])
    assert cli.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "not checked" and "pypi:lost T_GONE (round 0)" in result["reason"]


def test_a_refusal_on_the_word_of_the_list_maker_is_named_and_counted(tmp_path, monkeypatch, capsys):
    from nomon import verify

    who, first = MINER1_KP.ss58_address, _network()["first_cutoff"]

    def change(engine):
        honest = engine._build_bundles_list
        lie = {"domains": "n", "manifest": "12" * 32, "state": "refused", "reason": "F_UNREACHABLE"}
        engine._build_bundles_list = lambda number: [row | lie for row in honest(number)]

    root = _public(tmp_path, monkeypatch, change).root
    for extra, count in (([], 1), (["pypi:lost"], 2)):
        monkeypatch.setattr(verify, "_draw", lambda *_, extra=extra: extra)
        monkeypatch.setattr(cli.sys, "argv", ["nomon", "verify", str(root / "0"), "--network", "localnet", "--json"])
        assert cli.main() == 1
        result = json.loads(capsys.readouterr().out)
        assert result["status"] == "not checked" and f"{count} statement" in result["reason"]
        assert result["unproven"][0] == {"code": "F_UNREACHABLE", "name": f"{who}:{first - 3}", "round": 0}
        assert len(result["unproven"]) == count and result["hash"]
    monkeypatch.setattr(cli.sys, "argv", ["nomon", "verify", str(root / "0"), "--network", "localnet"])
    assert cli.main() == 1
    shown = capsys.readouterr()
    assert not shown.out and f"{who}:{first - 3} F_UNREACHABLE (round 0)" in shown.err


def _archive(tmp_path, monkeypatch):
    """A test feed and chain drive the real scorer, including every job of a full native draw."""
    from nomon.bundle import WASM, build
    from nomon.fetch import local
    from nomon.verify import _starts
    from tests.test_score import PROGRAM, WEIGHTS, bundle_of

    if "NOMON_RUNNER" not in os.environ and PROGRAM.exists():
        monkeypatch.setenv("NOMON_RUNNER", str(PROGRAM))
    runner = find_runner()
    p, net = load("localnet"), _network()
    chain = RecordedChain(net, start_block=net["first_cutoff"])
    chain.keeps = ARCHIVE
    cache = tmp_path / "v1/rounds"
    cache.mkdir(parents=True)
    rows, get = _feed(chain, p, cache / "source-cache")
    engine, store, _ = _build_engine(tmp_path, chain, cands_fn=lambda *_: rows, job_runner=run_task)
    pack, unpack = build(WEIGHTS, WASM)
    folder = bundle_of(
        tmp_path / "sample",
        "n",
        {"pack.wasm": pack.read_bytes(), "unpack.wasm": unpack.read_bytes(), "LICENSE": b"MIT"},
    )
    key = local(folder, None, p)[1]
    shutil.copytree(folder, cache / "materials" / key)
    starts = {"native": key}
    info = _starts({"start": starts}, cache, tmp_path / "check", runner, p, False)
    engine.cfg.start_bundles = {"native": info["native"] | {"dir": folder}}
    engine.runner = runner
    engine.cfg.without_jail = sys.platform != "linux"
    engine.task_selector = lambda rows, block, cut, work, p: select_tasks(
        rows, block, cut, work, p=p, get=get, keep_trees=True
    )
    assert _drive_round(engine, chain, 0, p)[-1] == "published"
    target = _rdir(store, 0)
    _write_context(target.parent, [engine], chain, starts, p)
    ctx = json.loads((target.parent / "context.json").read_bytes())
    return target, store, folder, ctx, info


def _write_context(root, engines, chain, starts, p, rounds=1):
    """What an observer of the chain notes beside the round folders."""
    net = chain.network
    blocks = [asdict(chain.block(net["first_cutoff"] + n)) for n in [0, p["list_block"]]]
    origin = encode({"blocks": blocks})
    (root / "inputs.json").write_bytes(origin)
    reports = []
    for number in range(rounds):
        at = chain.block(net["first_cutoff"] + number * p["round_blocks"] + p["plan_block"])
        commits = [_observed(chain, engine.cfg.validator_hotkey, number) for engine in engines]
        report = {"plan_hash": at.hash, "registered": chain.hotkeys(at), "owner": chain.owner_hotkey(at)}
        reports.append(report | {"commits": commits})
    ctx = {
        "genesis": net["genesis"],
        "team": [],
        "validators": [engine.cfg.validator_hotkey for engine in engines],
        "rounds": reports,
        "start": starts,
        "source_blocks": blocks,
        "inputs_sha256": hashlib.sha256(origin).hexdigest(),
    }
    (root / "context.json").write_bytes(encode(ctx))


def _observed(chain, who, number):
    found = {}
    for height, hotkey, fields in chain.commit_history:
        rows = [{"hotkey": hotkey, "block": height, "fields": fields}]
        for letter, event in (("l", "lists_committed"), ("t", "tasks_selected"), ("s", "result_committed")):
            row = validator_text(rows, who, letter, number)
            if row and event not in found:
                found[event] = {"block": height, "hash": chain.block(height).hash, "text": write_text(*row[1])}
    return found


def _compare_cli(store, folder, target, results, monkeypatch, capsys):
    tasks = json.loads((target / "tasks.json").read_bytes())["tasks"]
    for task, result in zip(tasks, results, strict=True):
        pair = [store.blob_path(task[side + "_tree_sha256"]) for side in ("old", "new")]
        monkeypatch.setattr(cli.sys, "argv", ["nomon", "score", str(folder), *map(str, pair), "--json"])
        assert cli.main() == 0
        score = json.loads(capsys.readouterr().out)
        assert result["index"] == task["index"]
        assert all(score[key] == result[key] for key in ("code", *RESULT_NUMBERS))
        for op in ("pack", "unpack"):
            assert score[op + "_peak_bytes"] > 0 and score[op + "_ms"] >= 0


def _add_peer(target, ctx, summary_hash):
    peer = target.parent / "peer" / target.name
    peer.mkdir(parents=True)
    for filename in ("round.json", "measured.json"):
        shutil.copyfile(target / filename, peer / filename)
    (peer / "round.sig").write_text(VAL2_KP.sign(bytes.fromhex(summary_hash)).hex())
    who = VAL2_KP.ss58_address
    ctx["validators"].append(who)
    commits = ctx["rounds"][0]["commits"]
    results_hash = digest("results", (target / "results.json").read_bytes())
    text = write_text("s", 0, tagged("seen", who, results_hash))
    commits.append({"result_committed": commits[0]["result_committed"] | {"text": text}})
    (target.parent / "context.json").write_bytes(encode(ctx))
    return peer


def test_a_judged_round_runs_again_with_the_real_runner(tmp_path, monkeypatch, capsys):
    from nomon import recompute

    target, store, folder, _, _ = _archive(tmp_path, monkeypatch)
    store.close()
    home = target.parents[2]
    shutil.copytree(folder, home / "start/native", dirs_exist_ok=True)
    words = ["recompute", str(home), "0", "--network", "localnet", "--without-jail"]
    monkeypatch.setattr(recompute.sys, "argv", words)
    assert recompute.main() == 0
    said = json.loads(capsys.readouterr().out)
    assert (said["differed"], said["jobs"]) == ([], load("localnet")["tasks_per_round"])
    assert (said["domains"], said["wasmtime"]) == (["native"], find_runner().wasmtime)


def test_actual_scoring_and_replay_with_one_bit_changed(tmp_path, monkeypatch, capsys):
    from nomon.receipts import build_receipts

    target, store, folder, ctx, info = _archive(tmp_path, monkeypatch)
    cache = target.parent.parent
    key = ctx["start"]["native"]

    def run(path, code):
        monkeypatch.setattr(cli.sys, "argv", ["nomon", "verify", str(path), "--network", "localnet", "--json"])
        assert cli.main() == code
        return json.loads(capsys.readouterr().out)

    result = run(target, 0)
    assert result["status"] == "match" and len(result["results"]) == load("localnet")["tasks_per_round"]
    _compare_cli(store, folder, target, result["results"], monkeypatch, capsys)
    store.close()
    for original, rebuilt in zip(json.loads((target / "results.json").read_bytes()), result["results"], strict=True):
        assert {key: rebuilt[key] for key in original} == original
        assert rebuilt["pack_peak_bytes"] and rebuilt["unpack_peak_bytes"]
    receipt = build_receipts(target, fuel_hash=find_runner().fuel, start_bundles=info)[0]
    single = target / "receipt.json"
    single.write_bytes(dump("receipt", receipt))
    peer = _add_peer(target, ctx, result["hash"])
    assert run(single, 0)["hash"] == result["hash"]
    # For a reader the time and the memory of both jobs stand beside the sizes.
    monkeypatch.setattr(cli.sys, "argv", ["nomon", "verify", str(target), "--network", "localnet"])
    assert cli.main() == 0
    title, *lines, jail = capsys.readouterr().out.splitlines()
    assert jail.startswith("jail    none" if sys.platform != "linux" else "jail    bubblewrap")
    assert result["hash"] in title and len(lines) == len(result["results"])
    for line, row in zip(lines, result["results"], strict=True):
        for op in ("pack", "unpack"):
            assert f"{op} {row[op + '_ms']} ms {row[op + '_peak_bytes']} B" in line
        assert f"{row['patch_bytes']} B patch, {row['cost']} B charged" in line
    assert run(target / "gone.json", 1)["status"] != "match"
    for path in (
        target / "round.sig",
        peer / "round.sig",
        peer / "measured.json",
        target / "results.json",
        cache / "materials" / key / "pack.wasm",
        next((cache / "source-cache").iterdir()),
    ):
        raw = path.read_bytes()
        path.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
        assert run(target, 1)["status"] != "match"
        path.write_bytes(raw)
    # A file that is not there says nothing about the round: docs/formats.md, section 5.
    source = next((cache / "source-cache").iterdir())
    source.rename(tmp_path / "away")
    result = run(target, 1)
    assert result["status"] == "not checked" and source.name in result["reason"]
    (tmp_path / "away").rename(source)
    signature = peer / "round.sig"
    raw = signature.read_bytes()
    signature.unlink()
    assert run(target, 1)["status"] != "match"
    signature.write_bytes(raw)
    ctx["rounds"][0]["commits"][0].pop("result_committed")
    (target.parent / "context.json").write_bytes(encode(ctx))
    assert run(target, 1)["status"] != "match"


def _without_codecs(monkeypatch):
    """For what is about signatures and the chain. The test above runs the real codecs."""
    from nomon import verify

    def starts(ctx, *_):
        return {d: {"manifest": key, "charged_bytes": 100, "terms": 1} for d, key in ctx["start"].items()}

    monkeypatch.setattr(verify, "_starts", starts)
    monkeypatch.setattr(verify, "find_runner", lambda: SimpleNamespace(fuel="ff" * 32))


def _public(tmp_path, monkeypatch, change=lambda engine: None):
    """One round without candidates, and what replays it with a chain to ask, as on a public network. A miner has
    sealed a claim for it. `change` turns the validator into a liar who signs what the rules do not give."""
    _without_codecs(monkeypatch)
    net, p = _network(), load("localnet")
    first = net["first_cutoff"]
    chain = RecordedChain(net, start_block=first)
    chain.keeps = ARCHIVE
    opens = drand_round_at(chain.block(first).time + p["sealed_rounds"] * p["round_blocks"] * net["block_seconds"])
    chain.set_commitment(first - 3, MINER1_KP.ss58_address, [["sealed", "00", opens]])
    engine = _build_engine(tmp_path, chain, cands_fn=lambda *_: [])[0]
    change(engine)
    assert _drive_round(engine, chain, 0, p)[-1] == "published"
    root = engine.cfg.rounds_dir / "localnet"
    _write_context(root, [engine], chain, {d: row["manifest"] for d, row in engine.cfg.start_bundles.items()}, p)
    return _with_chain(root, chain, tmp_path / "work")


def _with_chain(root, chain, work):
    """The same folders on a public network: no database of the engine, but a chain to ask."""
    from nomon.verify import Replay

    replay = Replay(root, "localnet", {}, work, True)
    replay.chain, replay.network = chain, chain.network
    return replay


@pytest.mark.parametrize(
    ("lie", "cause"),
    [
        (lambda row: [row], None),
        (lambda row: [], "omits or adds"),
        (
            lambda row: [row, row | {"entry": f"{VAL1_KP.ss58_address}:9", "hotkey": VAL1_KP.ss58_address}],
            "omits or adds",
        ),
        (lambda row: [row | {"block_hash": "ee" * 32}], "commitment changed"),
        (lambda row: [row | {"state": "refused", "reason": "C_FORMAT"}], "refused commitment changed"),
        (lambda row: [row | {"team": 1}], "commitment changed"),
    ],
)
def test_the_list_of_entries_is_read_from_the_chain_again(tmp_path, monkeypatch, lie, cause):
    def change(engine):
        honest = engine._build_bundles_list
        engine._build_bundles_list = lambda number: lie(*honest(number))

    replay = _public(tmp_path, monkeypatch, change)
    if cause is None:
        assert replay.step(0) == []
    else:
        with pytest.raises(ValueError, match=cause):
            replay.step(0)


def test_a_missed_round_is_one_where_no_result_text_ever_counted(tmp_path, monkeypatch):
    """A validator that takes its text back before the end of the round has judged it all the same."""
    root, chain, p = _history(tmp_path, monkeypatch, "missed")
    cut = chain.network["first_cutoff"] + p["round_blocks"]
    said = [["raw", write_text("s", 1, "ab" * 32).encode().hex(), None]]
    chain.commit_history += [
        (cut + p["publish_block"] - 5, VAL2_KP.ss58_address, said),
        (cut + p["publish_block"] - 4, VAL2_KP.ss58_address, []),
    ]
    chain.commit_history.sort(key=lambda row: row[0])
    replay = _with_chain(root, chain, tmp_path / "work")
    replay.step(0)
    with pytest.raises(ReceiptMismatch, match="without its files"):
        replay.step(2)


def test_what_a_validator_said_before_it_counts_is_not_read(tmp_path, monkeypatch):
    """On testnet the texts of a trial stand for round 1, and the record book begins with round 2. The second validator
    counts from round 3 on, and nobody asks for its earlier rounds."""
    _without_codecs(monkeypatch)
    net, p = _network(), load("localnet")
    net["validators"] = [{"hotkey": kp.ss58_address, "from_round": first} for kp, first in ((VAL1_KP, 2), (VAL2_KP, 3))]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    chain.keeps, cut, fields = ARCHIVE, net["first_cutoff"] + p["round_blocks"], []
    for block, letter, *hashes in ((704, "l", "ab" * 32, "cd" * 32), (722, "t", "ab" * 32), (724, "s", "ab" * 32)):
        fields = [*fields, ["raw", write_text(letter, 1, *hashes).encode().hex(), None]]
        chain.set_commitment(cut + block, VAL1_KP.ss58_address, fields)
    engines = [
        _build_engine(tmp_path, chain, validator_kp=kp, peers=peers, name=name, cands_fn=lambda *_: [])[0]
        for kp, name in ((VAL1_KP, "one"), (VAL2_KP, "other"))
    ]
    chain.advance_to(cut + p["round_blocks"])
    for engine in engines:
        assert [engine.run(number) for number in (0, 1)] == ["void"] * 2
    for number in (2, 3):
        for block in TO_PUBLISHED:
            states = [_run_at(engine, chain, number, block) for engine in engines]
    assert states == ["published"] * 2
    root, other = (engine.cfg.rounds_dir / "localnet" for engine in engines)
    shutil.copytree(other / "3", root / "peer/3")
    keys = {domain: row["manifest"] for domain, row in engines[0].cfg.start_bundles.items()}
    _write_context(root, engines, chain, keys, p, 4)
    context = json.loads((root / "context.json").read_bytes())
    context["rounds"][2]["commits"] = context["rounds"][2]["commits"][:1]
    (root / "context.json").write_bytes(encode(context))
    replay = _with_chain(root, chain, tmp_path / "work")
    for number in range(4):
        replay.step(number)
    assert (replay.missed, replay.late) == ([], [])
    replay.folder = None
    replay._gap(root / "2", 2)
    assert replay.missed == [0, 1]


@pytest.mark.parametrize("who", [VAL1_KP, VAL2_KP])
def test_two_result_texts_of_the_list_maker_leave_no_round_out(tmp_path, monkeypatch, who):
    """Nobody can tell which results it stands for, so the engine stops there. Another validator just does not count."""
    root, chain, p = _history(tmp_path, monkeypatch, "missed")
    cut = chain.network["first_cutoff"] + p["round_blocks"]
    for place, said in ((3, "ab"), (2, "cd")):
        fields = [["raw", write_text("s", 1, said * 32).encode().hex(), None]]
        chain.commit_history.append((cut + p["publish_block"] - place, who.ss58_address, fields))
    chain.commit_history.sort(key=lambda row: row[0])
    replay = _with_chain(root, chain, tmp_path / "work")
    replay.step(0)
    if who == VAL1_KP:
        with pytest.raises(ReceiptMismatch, match="without its files"):
            replay.step(2)
    else:
        assert replay.step(2) == [] and replay.missed == [1]


@pytest.mark.parametrize("instead", ["another text", "nothing"])
@pytest.mark.parametrize(
    ("letter", "named"), [("l", "list_deadline_block"), ("t", "start_block"), ("s", "publish_block")]
)
def test_a_text_counts_as_it_stands_at_the_named_block(tmp_path, monkeypatch, letter, named, instead):
    """The signer can replace a text until then, and other validators may have worked with the later one."""
    first, hashes = _network()["first_cutoff"], ["ab" * 32] * (2 if letter == "l" else 1)
    fields = [["raw", write_text(letter, 0, *hashes).encode().hex(), None]] if instead == "another text" else []
    found = []
    for late in (1, 0):
        replay = _public(tmp_path / str(late), monkeypatch)
        history = replay.chain.commit_history
        block = first + load("localnet")[named] + late
        history.append((block, VAL1_KP.ss58_address, fields))
        history.sort(key=lambda row: row[0])
        try:
            replay.step(0)
            found.append("match")
        except ReceiptMismatch as error:
            found.append(str(error))
    # A result counts also if its text was taken away again, because others may have read it.
    counts = letter == "s" and instead == "nothing"
    assert found[0] == "match" and (found[1] == "match" if counts else "stands" in found[1]), found


def test_a_round_whose_last_block_is_not_final_yet_is_no_mismatch(tmp_path, monkeypatch):
    replay = _public(tmp_path, monkeypatch)
    replay.chain.finalized = replay.chain.network["first_cutoff"] + load("localnet")["publish_block"] - 1
    with pytest.raises(Unavailable, match="not final"):
        replay.step(0)


def test_a_remark_has_to_stand_on_chain(tmp_path, monkeypatch):
    who, p = MINER2_KP.ss58_address, load("localnet")
    block = _network()["first_cutoff"] - 1
    text = write(_network(), p, block, {"weights": 1_000_000})

    def replay(name, on_chain, listed):
        """One round of a validator whose log says `listed`, on a chain with these remarks."""

        def change(engine):
            engine.chain.remarks_by_block[block] = [(who, text)] * listed

        made = _public(tmp_path / name, monkeypatch, change)
        made.chain.remarks_by_block[block] = [(who, text)] * on_chain
        return made

    assert replay("honest", 1, 1).step(0) == []
    with pytest.raises(ValueError, match="P_LOG"):
        replay("invented", 0, 1).step(0)


def test_an_opened_claim_decides_what_the_list_may_say():
    from nomon.listing import Listing

    p, net, who = load("localnet"), _network(), MINER1_KP.ss58_address
    first, opening = net["first_cutoff"], p["sealed_rounds"]
    cut = first + opening * p["round_blocks"]
    claim = write_text("r", "n", "12" * 32, who, "https://m.example.org/b").encode()

    def check(late=0, sealed=claim, **change):
        """The list of the opening round, where the seal opens `late` seconds after the cutoff."""
        chain = RecordedChain(net, cut + p["publish_block"], drand_time(ROUND) - late - cut * net["block_seconds"])
        chain.keeps = ARCHIVE
        chain.drand_sigs = {ROUND: SIGNATURE} if change.pop("drand", True) else {}
        chain.set_commitment(first - 3, who, [["sealed", seal(sealed, ROUND), ROUND]])
        row = {
            "block": first - 3,
            "block_hash": chain.block(first - 3).hash,
            "charged_bytes": None,
            "cutoff_round": 0,
            "domains": "n",
            "entry": f"{who}:{first - 3}",
            "hotkey": who,
            "manifest": "12" * 32,
            "mirror": None,
            "reason": None,
            "rules": rules_hash(),
            "state": "fetched",
            "team": 0,
            "v": 1,
        }
        return Listing("localnet", net, versions("localnet"), chain).check(
            opening, [row | change], new() | {"round": opening - 1}
        )

    never = {"domains": None, "manifest": None, "state": "refused"}
    assert check() == {f"{who}:{first - 3}": "fetched"}  # That it waits for a person is the word of the list maker.
    assert check(state="admitted", charged_bytes=7, mirror=f"https://mirror.example.org/bundles/{'12' * 32}") == {}
    assert check(late=p["open_blocks"] * net["block_seconds"] + 1, **never, reason="C_LATE") == {}
    assert check(sealed=b"no claim", **never, reason="C_FORMAT") == {}
    for code in ("F_UNREACHABLE", "B_LICENCE", "I_TIMEOUT", "R_NOT_REBUILT"):  # nothing on chain shows these
        assert check(state="refused", reason=code) == {f"{who}:{first - 3}": code}
    for lie in (
        never | {"reason": "C_LATE"},
        never | {"reason": "C_FORMAT"},
        {"state": "refused", "reason": "C_MISMATCH"},
        {"state": "refused", "reason": "T_GONE"},
        {"state": "refused", "reason": "I_CHAIN"},
        {"state": "refused", "reason": None},
        {"reason": "F_UNREACHABLE"},
        {"state": "committed", "domains": None, "manifest": None},
        {"state": "committed"},
        {"manifest": "13" * 32},
        {"domains": "nw"},
        {"state": "admitted", "charged_bytes": 7, "mirror": "https://elsewhere.example.org/"},
        {"sealed": b"no claim"},
        {"late": p["open_blocks"] * net["block_seconds"] + 1},
    ):
        with pytest.raises(ValueError, match="C_MISMATCH"):
            check(**lie)
    with pytest.raises(Unavailable):
        check(drand=False)


def _history(tmp_path, monkeypatch, gap):
    """Three rounds without candidates: the middle one is void or missed, and the second validator only catches up."""
    _without_codecs(monkeypatch)
    net, p = _network(), load("localnet")
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    chain.keeps = ARCHIVE
    maker = _build_engine(tmp_path, chain, peers=peers, cands_fn=lambda *_: [])[0]
    reader = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="reader")[0]
    assert _drive_round(maker, chain, 0, p)[-1] == reader.catch_up(0) == "published"
    cut = net["first_cutoff"] + p["round_blocks"]
    if gap == "missed":
        chain.advance_to(cut + p["list_block"])
        assert maker.run(1) == "listed"
        chain.advance_to(cut + p["list_deadline_block"])
        assert reader.run(1) == "listed"
        chain.advance_to(cut + p["round_blocks"])
        assert maker.step(1) == "selected"
        chain.advance_to(cut + p["start_block"])
        assert reader.step(1) == "selected"
    chain.advance_to(cut + p["publish_block"] + 1)
    assert maker.run(1) == reader.run(1) == gap
    assert _drive_round(maker, chain, 2, p)[-1] == reader.catch_up(2) == "published"
    root = maker.cfg.rounds_dir / "localnet"
    for folder in (reader.cfg.rounds_dir / "localnet").iterdir():
        (root / "peer" / folder.name).mkdir(parents=True)
        for name in ("round.json", "round.sig"):
            shutil.copyfile(folder / name, root / "peer" / folder.name / name)
    keys = {domain: row["manifest"] for domain, row in maker.cfg.start_bundles.items()}
    _write_context(root, [maker, reader], chain, keys, p, 3)
    return root, chain, p


@pytest.fixture(scope="module")
def honest(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        return _history(tmp_path_factory.mktemp("honest"), patch, "void")


def _sign_again(root, number, change, name=None, peer=True):
    """Change one file of a round, or its header, and let the validators sign that. `peer` is "only" if one of them
    lies alone."""
    folders = [(root / "peer" / str(number), VAL2_KP)] * bool(peer) + [(root / str(number), VAL1_KP)] * (peer != "only")
    if name:
        value = json.loads((root / str(number) / f"{name}.json").read_bytes())
        change(value)
        data = dump(name, value)
        (root / str(number) / f"{name}.json").write_bytes(data)
    for folder, who in folders:
        head = json.loads((folder / "round.json").read_bytes())
        if name:
            head["files"][f"{name}.json"] = digest(name, data)
        else:
            change(head)
        raw = dump("round", head)
        (folder / "round.json").write_bytes(raw)
        (folder / "round.sig").write_text(who.sign(bytes.fromhex(digest("round", raw))).hex())


def _set(*path, value):
    def change(found):
        for key in path[:-1]:
            found = found[key]
        found[path[-1]] = value(found[path[-1]]) if callable(value) else value

    return change


@pytest.mark.parametrize(
    ("public", "number", "name", "change", "peer", "cause"),
    [
        (True, 0, None, None, True, None),
        (False, 0, None, None, True, None),
        (True, 0, "weights", _set(0, "rows", 0, 0, value=MINER1_KP.ss58_address), True, "weight plans differ"),
        (True, 0, "weights", _set(1, "version_key", value=lambda old: old + 1), True, "weight plans differ"),
        (True, 0, "state", _set("domains", "native", "waited", value=7), True, "state.json differs"),
        (True, 0, "stakes", _set("total", value="7"), True, "stake table differs"),
        (False, 0, "stakes", _set("claims", value={"weights": 7}), True, "steering differs"),
        (True, 0, None, _set("plan_block", value=lambda old: old + 1), True, "plan_block"),
        (True, 0, None, _set("rules", value="ab" * 32), True, "rules"),
        (True, 2, None, _set("previous", value="ab" * 32), False, "broken link to its predecessor"),
        (True, 2, None, _set("previous_chain", value="ab" * 32), False, "broken link to its predecessor"),
        (True, 2, None, _set("previous", value="ab" * 32), "only", "round or predecessor differs"),
        (True, 2, None, _set("previous_chain", value="ab" * 32), "only", "round or predecessor differs"),
    ],
)
def test_a_lie_that_is_signed_well_is_found(tmp_path, monkeypatch, honest, public, number, name, change, peer, cause):
    from nomon.verify import Replay

    _without_codecs(monkeypatch)
    kept, chain, _ = honest
    root = shutil.copytree(kept.parents[1], tmp_path / "copy") / kept.relative_to(kept.parents[1])
    if change:
        _sign_again(root, number, change, name, peer)
    work = tmp_path / "work"
    replay = _with_chain(root, chain, work) if public else Replay(root, "localnet", {}, work, True)
    for earlier in range(number):
        replay.step(earlier)
    if cause is None:
        assert replay.step(number) == []
    else:
        with pytest.raises(ReceiptMismatch, match=cause):
            replay.step(number)


def _joined(tmp_path, honest, began):
    """The honest archive as it is when the second validator counts from round `began` on: nothing older is there."""
    root, chain, _ = honest
    shutil.copytree(root, tmp_path / "rounds")
    ctx = json.loads((tmp_path / "rounds/context.json").read_bytes())
    for number in range(began):
        shutil.rmtree(tmp_path / f"rounds/peer/{number}")
        del ctx["rounds"][number]["commits"][1:]
    (tmp_path / "rounds/context.json").write_bytes(encode(ctx))
    replay = _with_chain(tmp_path / "rounds", chain, tmp_path / "work")
    first, second = chain.network["validators"]
    replay.network = chain.network | {"validators": [first, second | {"from_round": began}]}
    return replay


@pytest.mark.parametrize("began", [1, 2])
def test_a_validator_counts_from_its_first_round_on(tmp_path, monkeypatch, honest, began):
    _without_codecs(monkeypatch)
    replay = _joined(tmp_path, honest, began)
    for number in range(3):
        replay.step(number)
    assert replay.unproven == []


def test_a_validator_that_joined_is_held_to_its_own_history(tmp_path, monkeypatch, honest):
    _without_codecs(monkeypatch)
    replay = _joined(tmp_path, honest, 1)
    _sign_again(replay.root, 2, _set("previous", value="ab" * 32), peer="only")
    replay.step(0)
    replay.step(1)
    with pytest.raises(ReceiptMismatch, match="predecessor differs"):
        replay.step(2)


@pytest.mark.parametrize(("began", "known"), [(0, True), (2, True), (3, False)])
def test_the_notes_name_the_validators_of_the_newest_round(monkeypatch, tmp_path, honest, began, known):
    from nomon import verify

    _without_codecs(monkeypatch)
    root, chain, _ = honest
    monkeypatch.setattr(verify, "Chain", lambda _: chain)
    first, second = chain.network["validators"]
    rows = [first, second | {"from_round": began}, {"hotkey": MINER1_KP.ss58_address, "from_round": 3}]
    net = chain.network | {"validators": rows, "miners": [], "weights_version": 1}
    with nullcontext() if known else pytest.raises(ReceiptMismatch, match="unexpected network or validator"):
        verify.Replay(root, "testnet", {"testnet": net}, tmp_path / "work", True)


def test_notes_that_the_chain_does_not_confirm_are_found(tmp_path, monkeypatch, honest):
    """Nobody signs context.json, so on a public network the chain decides."""
    from nomon.verify import Replay

    _without_codecs(monkeypatch)
    kept, chain, _ = honest
    root = shutil.copytree(kept, tmp_path / "rounds/localnet")
    ctx = json.loads((root / "context.json").read_bytes())
    for key, value in (("registered", ctx["rounds"][0]["registered"][:-1]), ("owner", MINER1_KP.ss58_address)):
        wrong = ctx | {"rounds": [ctx["rounds"][0] | {key: value}, *ctx["rounds"][1:]]}
        (root / "context.json").write_bytes(encode(wrong))
        with pytest.raises(ReceiptMismatch, match="hotkeys"):
            _with_chain(root, chain, tmp_path / key).step(0)
    known = {
        "genesis": ctx["genesis"],
        "weights_version": 1,
        "validators": [{"hotkey": who} for who in ctx["validators"]],
    }
    for key, value, cause in (
        ("miners", [{"hotkey": MINER1_KP.ss58_address}], "wrong team list"),
        ("genesis", "ab" * 32, "unexpected network"),
        ("validators", known["validators"][:1], "unexpected network or validator"),
    ):
        with pytest.raises(ReceiptMismatch, match=cause):
            Replay(root, "testnet", {"testnet": known | {"miners": []} | {key: value}}, tmp_path / "other", True)
    # The plans have to carry the version key of this network.
    networks = {"testnet": chain.network | known | {"miners": [], "weights_version": 7}}
    assert Replay(root, "testnet", networks, tmp_path / "other", True).version == 7


def test_what_only_validators_say_is_named_on_a_public_network(tmp_path, monkeypatch, honest):
    _without_codecs(monkeypatch)
    root, chain, _ = honest
    replay = _with_chain(root, chain, tmp_path / "work")
    refused, unstable = f"{MINER1_KP.ss58_address}:1", f"{MINER2_KP.ss58_address}:2"
    monkeypatch.setattr(replay.listing, "check", lambda *_: {refused: "B_SIZE"})
    monkeypatch.setattr(replay, "_unstable", lambda *_: {(0, "native", index, unstable) for index in range(2)})
    replay.step(0)
    assert replay.unproven == [
        {"code": "B_SIZE", "name": refused, "round": 0},
        {"code": "X_UNSTABLE", "name": unstable, "round": 0},
    ]


def test_each_round_is_replayed_by_its_own_rules(tmp_path, monkeypatch):
    """A second version holds from round 3 on. The entries of before keep the first one until they end."""
    from nomon import verify
    from tests import old_database as old
    from tests import test_versions as two

    engine, _, chain, _ = old.engine(tmp_path / "engine", monkeypatch, miners=(*old.MINERS, two.LATE))
    chain.keeps = ARCHIVE
    names = "domain_cap_ppm", "full_gain_ppm", "season_step_ppm", "steer_pool_ppm"
    later = two.LATER | {name: old.P[name] // 2 for name in names}
    engine = two._restart(engine, two._both(engine.cfg.versions[0], spec="cc" * 32, p=later))
    rounds, block = two.STARTS + 5, old.FIRST + two.STARTS * old.P["round_blocks"] - 1
    backed = write(chain.network, old.P, block, {"native": 1_000_000})
    chain.remarks_by_block[block] = [(two.STAKER, backed)]
    chain.stakes_by_block = {at: {two.STAKER: 10**9} for at in snapshot_blocks(1, old.FIRST, old.P)}
    old.play(engine, chain, range(rounds))
    _without_codecs(monkeypatch)
    monkeypatch.setattr(verify, "versions", lambda _: engine.cfg.versions)
    monkeypatch.setattr(verify, "_draw", lambda *_: [])
    monkeypatch.setattr(verify, "_check_charges", lambda *_: None)
    monkeypatch.setattr(verify, "verify_receipt", lambda item, *_, **__: item["result"] | {"v": 1})
    root = engine.cfg.rounds_dir / "localnet"
    starts = {domain: row["manifest"] for domain, row in engine.cfg.start_bundles.items()}
    _write_context(root, [engine], chain, starts, old.P, rounds)
    replay = _with_chain(root, chain, tmp_path / "work")
    claims = {}
    for number in range(rounds):
        replay.step(number)
        claims |= dict([replay.claims])
    records = [row for row in replay.book if row["kind"] == "record"]
    assert {row["decay_ppb"] for row in records} == {old.P["decay_ppb"], later["decay_ppb"]}
    assert claims[1]["native"] > 0


@pytest.mark.parametrize("public", [False, True])
def test_an_entry_that_waits_for_a_person_is_named(tmp_path, monkeypatch, public):
    from nomon import verify
    from tests import old_database as old

    engine, _, chain, _ = old.engine(tmp_path / "engine", monkeypatch)
    chain.keeps = ARCHIVE
    engine.cfg.reviewed.clear()
    rounds = old.SEALED + 1
    old.play(engine, chain, range(rounds))
    _without_codecs(monkeypatch)
    monkeypatch.setattr(verify, "versions", lambda _: engine.cfg.versions)
    monkeypatch.setattr(verify, "_draw", lambda *_: [])
    monkeypatch.setattr(verify, "verify_receipt", lambda item, *_, **__: item["result"] | {"v": 1})
    root = engine.cfg.rounds_dir / "localnet"
    starts = {domain: row["manifest"] for domain, row in engine.cfg.start_bundles.items()}
    _write_context(root, [engine], chain, starts, old.P, rounds)
    replay = _with_chain(root, chain, tmp_path / "work")
    if not public:
        replay = verify.Replay(root, "localnet", {}, tmp_path / "local", True)
    for number in range(rounds):
        replay.step(number)
    names = sorted(f"{row[0].ss58_address}:" for row in old.MINERS)
    assert sorted(row["name"].rstrip("0123456789") for row in replay.unproven) == names
    assert {(row["code"], row["round"]) for row in replay.unproven} == {("fetched", old.SEALED)}


def test_a_result_that_no_job_asked_for_is_found(tmp_path, monkeypatch):
    from nomon import verify

    _without_codecs(monkeypatch)
    monkeypatch.setattr(verify, "_draw", lambda *_: [])
    monkeypatch.setattr(verify, "verify_receipt", lambda item, *_, **__: item["result"] | {"v": 1})
    net, p = _network(), load("localnet")
    chain = RecordedChain(net, start_block=net["first_cutoff"])
    chain.keeps = ARCHIVE
    engine = _build_engine(tmp_path, chain)[0]
    assert _drive_round(engine, chain, 0, p)[-1] == "published"
    root = engine.cfg.rounds_dir / "localnet"
    starts = {d: row["manifest"] for d, row in engine.cfg.start_bundles.items()}
    _write_context(root, [engine], chain, starts, p)
    verify.Replay(root, "localnet", {}, tmp_path / "one", True).step(0)
    listed = verify.build_receipts

    def with_another(*args, **options):
        *_, last = receipts = listed(*args, **options)
        other = {"entry": f"{MINER1_KP.ss58_address}:7", "role": "challenger"}
        return [*receipts, last | {"result": last["result"] | other}]

    with monkeypatch.context() as patch:
        patch.setattr(verify, "build_receipts", with_another)
        with pytest.raises(ReceiptMismatch, match="extra or duplicate results"):
            verify.Replay(root, "localnet", {}, tmp_path / "two", True).step(0)
    # Of an entry that is unstable everywhere no job runs, so its charge has to be measured by itself.
    jobs = [verify._job(row) for row in json.loads((root / "0/results.json").read_bytes())]
    asked = []
    monkeypatch.setattr(verify, "_check_charges", lambda _, scored, *__: asked.append(scored))
    for left in (1, 0):
        replay = verify.Replay(root, "localnet", {}, tmp_path / f"unstable{left}", True)
        monkeypatch.setattr(replay, "_unstable", lambda *_, left=left: set(jobs[left:]))
        with pytest.raises(ReceiptMismatch, match="results differ"):
            replay.step(0)
    assert asked == [{jobs[0][3]}, set()]


def test_a_start_line_has_to_be_ours(tmp_path):
    from nomon.fetch import local
    from nomon.verify import _starts
    from tests.test_score import bundle_of

    p, files = load("localnet"), dict.fromkeys(("pack.wasm", "unpack.wasm"), b"\0asm\1\0\0\0")
    folder = bundle_of(tmp_path / "sample", "n", files | {"LICENSE": b"MIT"})
    key = local(folder, None, p)[1]
    shutil.copytree(folder, tmp_path / "materials" / key)
    with pytest.raises(ReceiptMismatch, match="unrecognized start-line modules"):
        _starts({"start": {"native": key}}, tmp_path, tmp_path / "work", None, p, True)


def test_a_charge_is_measured_also_where_no_job_used_it(tmp_path, monkeypatch):
    from nomon import verify
    from nomon.fetch import local
    from tests.test_score import bundle_of

    p, files = load("localnet"), dict.fromkeys(("pack.wasm", "unpack.wasm"), b"\0asm\1\0\0\0")
    folder = bundle_of(tmp_path / "sample", "n", files | {"LICENSE": b"MIT"})
    key = local(folder, None, p)[1]
    row = {
        "entry": "a:1",
        "state": "admitted",
        "manifest": key,
        "charged_bytes": unpacker_share(4000, p),
        "mirror": None,
        "rules": "ab",
    }

    def check(change, scored=()):
        verify._check_charges(
            [row | change], set(scored), tmp_path / "materials", tmp_path / "work", None, {"ab": p}, True
        )

    with pytest.raises(OSError):
        check({})
    shutil.copytree(folder, tmp_path / "materials" / key)
    monkeypatch.setattr(verify, "check_codec", lambda *_, **__: {"code": "ok", "compressed": 4000})
    check({})
    check({"charged_bytes": 1}, scored=["a:1"])  # its receipt is held against the measured charge
    check({"state": "committed", "charged_bytes": None})
    for lie in (
        {"charged_bytes": 1},
        {"state": "committed"},
        {"state": "refused", "charged_bytes": None, "mirror": "x"},
    ):
        with pytest.raises(ReceiptMismatch, match="a:1"):
            check(lie)
    monkeypatch.setattr(verify, "check_codec", lambda *_, **__: {"code": "X_TRAP"})
    with pytest.raises(Refused, match="X_TRAP"):
        check({})
    monkeypatch.setattr(verify, "check_codec", lambda *_, **__: {"code": "I_TIMEOUT"})  # a fault of this computer
    with pytest.raises(verify.NotChecked, match="I_TIMEOUT"):
        check({})


@pytest.mark.parametrize("public", [False, True])
def test_a_sealed_entry_has_no_charge(tmp_path, monkeypatch, public):
    from nomon.verify import Replay

    def change(engine):
        honest = engine._build_bundles_list
        engine._build_bundles_list = lambda number: [row | {"charged_bytes": 5} for row in honest(number)]

    replay = _public(tmp_path, monkeypatch, change)
    if not public:
        replay = Replay(replay.root, "localnet", {}, tmp_path / "local", True)
    with pytest.raises(ValueError, match="not admitted"):
        replay.step(0)


def test_an_entry_comes_in_under_known_rules(tmp_path, monkeypatch):
    replay = _public(tmp_path, monkeypatch)
    _sign_again(replay.root, 0, _set(0, "rules", value="ab" * 32), "bundles", peer=False)
    with pytest.raises(ReceiptMismatch, match="unknown rules"):
        replay.step(0)


def test_a_source_file_of_the_same_length_is_found(tmp_path):
    files, draw = _drawn(tmp_path)
    file = tmp_path / "source-cache" / files["tasks"]["tasks"][0]["new_files"][0][2]
    file.write_bytes(file.read_bytes()[:-1] + b"x")
    with pytest.raises(ReceiptMismatch, match="source hash mismatch"):
        draw()


@pytest.mark.parametrize("gap", ["void", "missed"])
def test_a_round_without_results_needs_proof(tmp_path, monkeypatch, capsys, gap):
    root, chain, p = _history(tmp_path, monkeypatch, gap)

    def run(code):
        monkeypatch.setattr(cli.sys, "argv", ["nomon", "verify", str(root / "2"), "--network", "localnet", "--json"])
        assert cli.main() == code
        return json.loads(capsys.readouterr().out)

    def replay():
        one = _with_chain(root, chain, tmp_path / "work")
        for number in range(3):
            if (root / str(number)).exists():
                one.step(number)
        return one.missed

    missed = [1] if gap == "missed" else []
    assert run(0)["missed"] == missed == replay()
    # Without the proof the gap stays open.
    lost = root.parents[1] / "engine.db" if missed else root / "1"
    lost.rename(tmp_path / "away")
    assert run(1)["status"] == "mismatch"
    (tmp_path / "away").rename(lost)
    # The chain shows what the folders leave out.
    letter, height = ("s", p["publish_block"]) if missed else ("t", p["start_block"])
    fields = [["raw", write_text(letter, 1, "ab" * 32).encode().hex(), None]]
    at = chain.network["first_cutoff"] + p["round_blocks"] + height
    chain.set_commitment(at, VAL1_KP.ss58_address, fields)
    chain.commit_history.sort(key=lambda row: row[0])
    with pytest.raises(ValueError, match="without its files"):
        replay()


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ("PRAGMA user_version = 1", "not checked"),  # of an older release
        ("UPDATE round SET cutoff_hash = 'zz' WHERE number = 1", "mismatch"),
        ("UPDATE round SET state = 'void' WHERE number = 1", "mismatch"),
    ],
)
def test_the_database_of_a_local_archive_may_hold_anything(tmp_path, monkeypatch, change, status):
    from nomon.verify import Replay

    root, *_ = _history(tmp_path, monkeypatch, "missed")
    with sqlite3.connect(root.parents[1] / "engine.db") as db:
        db.execute("PRAGMA foreign_keys = OFF")
        db.execute(change)
        db.execute(
            "UPDATE block SET hash = r.cutoff_hash FROM round r WHERE r.number = 1 AND block.number = r.cutoff_block"
        )
    replay = Replay(root, "localnet", {}, tmp_path / "work", True)
    replay.step(0)
    assert verdict(lambda: {"status": "match", "results": replay.step(2)})["status"] == status


@pytest.mark.parametrize("place", ["2", "peer/2"])
def test_a_reading_has_to_pay_what_the_plan_says(tmp_path, monkeypatch, capsys, place):
    root, chain, p = _history(tmp_path, monkeypatch, "void")
    block = chain.network["first_cutoff"] + 2 * p["round_blocks"] + p["plan_block"]
    honest = {"block": block, "hotkey": OWNER, "planned": 65535, "returned": 65535, "uid": 0, "v": 1}

    def read(folder, **change):
        rows = [honest | {"mechanism": 0}, honest | {"mechanism": 1} | change]
        (root / folder / "chain.json").write_bytes(dump("chain", rows))

    def replay():
        one = _with_chain(root, chain, tmp_path / "work")
        for number in range(3):
            one.step(number)

    def archive():
        monkeypatch.setattr(cli.sys, "argv", ["nomon", "verify", str(root / "2"), "--network", "localnet", "--json"])
        code, status = cli.main(), json.loads(capsys.readouterr().out)["status"]
        assert code == int(status != "match")
        return status

    read(place)
    replay()
    assert archive() == "match"
    for lie in ({"hotkey": VAL1_KP.ss58_address, "uid": 1}, {"returned": 65534}, {"block": block - 1}):
        read(place, **lie)
        with pytest.raises(ValueError, match="W_CHECK"):
            replay()
        assert archive() == "not checked"  # an archive does not hold the hotkeys of that block
    (root / place / "chain.json").unlink()
    read(place.replace("2", "1"))  # a void round has no plan
    with pytest.raises(ValueError, match="void"):
        replay()


def test_a_reading_is_linked_when_the_next_round_knew_it():
    from nomon.verify import _linked

    last = "aa" * 32, "bb" * 32
    head = {"previous": last[0], "previous_chain": last[1]}
    assert _linked(head, last) and _linked(head | {"previous_chain": None}, last)
    assert not _linked(head, (last[0], None)) and not _linked(head | {"previous": None}, last)


def _judged_by_two(tmp_path, monkeypatch, wrong_once=False):
    """One round that two validators judge. With `wrong_once` the first job of the list maker goes wrong the first
    time, so it corrects its results."""
    from nomon import verify

    _without_codecs(monkeypatch)
    monkeypatch.setattr(verify, "_draw", lambda *_: [])
    monkeypatch.setattr(verify, "verify_receipt", lambda item, *_, **__: item["result"] | {"v": 1})
    net, p = _network(), load("localnet")
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    chain.keeps = ARCHIVE
    maker = _build_engine(tmp_path, chain, peers=peers)[0]
    other = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="other")[0]
    normal = maker.job_runner

    def wrong(*args, **kwargs):
        maker.job_runner = normal
        pack, unpack = normal(*args, **kwargs)
        pack["output"]["size"] //= 2
        return pack, unpack

    if wrong_once:
        maker.job_runner = wrong
    for block in TO_PUBLISHED:
        ends = _run_at(maker, chain, 0, block), other.run(0)
    assert ends == ("published", "published")
    root = maker.cfg.rounds_dir / "localnet"
    shutil.copytree(other.cfg.rounds_dir / "localnet/0", root / "peer/0")
    starts = {d: row["manifest"] for d, row in maker.cfg.start_bundles.items()}
    _write_context(root, [maker, other], chain, starts, p)
    return root, chain, maker


def _caught_up(root, chain, who, text=True):
    """Let a validator sign round 0 like one that lost its data and took the files of another, after its result text
    or before."""
    number, folder = (0, root / "0") if who == VAL1_KP else (1, root / "peer/0")
    (folder / "measured.json").unlink()
    _sign_again(root, 0, _set("own", value=None), peer="only" if number else False)
    if not text:
        ctx = json.loads((root / "context.json").read_bytes())
        ctx["rounds"][0]["commits"][number].pop("result_committed")
        (root / "context.json").write_bytes(encode(ctx))
        chain.commit_history = [
            row for row in chain.commit_history if row[1] != who.ss58_address or b"n1s".hex() not in str(row[2])
        ]


@pytest.mark.parametrize("public", [False, True])
@pytest.mark.parametrize(("wrong_once", "text"), [(False, False), (False, True), (True, True)])
@pytest.mark.parametrize("who", [VAL1_KP, VAL2_KP])
def test_a_validator_that_caught_up_spoils_no_archive(tmp_path, monkeypatch, who, wrong_once, text, public):
    root, chain, _ = _judged_by_two(tmp_path, monkeypatch, wrong_once)
    _caught_up(root, chain, who, text)
    replay = _with_chain(root, chain, tmp_path / "work")
    if not public:
        replay = type(replay)(root, "localnet", {}, tmp_path / "local", True)
    assert replay.step(0)


def test_a_round_needs_a_result_text_and_its_corrections_an_explanation(tmp_path, monkeypatch):
    from nomon.verify import NotChecked, Replay

    root, chain, _ = _judged_by_two(tmp_path, monkeypatch, wrong_once=True)
    _caught_up(root, chain, VAL2_KP, text=False)  # and with its text went the only result that explains the correction
    with pytest.raises(NotChecked, match=VAL2_KP.ss58_address):
        Replay(root, "localnet", {}, tmp_path / "one", True).step(0)
    _caught_up(root, chain, VAL1_KP, text=False)
    for replay in (Replay(root, "localnet", {}, tmp_path / "two", True), _with_chain(root, chain, tmp_path / "three")):
        with pytest.raises(ReceiptMismatch, match="no result text"):
            replay.step(0)


def test_a_person_reads_what_does_not_count(capsys):
    from nomon.verify import show

    numbers = dict.fromkeys(RESULT_NUMBERS, 7) | {
        f"{op}_{part}": 7 for op in ("pack", "unpack") for part in ("ms", "peak_bytes")
    }
    row = numbers | {"domain": "native", "index": 0, "entry": "start:native", "code": "ok"}
    rounds = {"late": [{"name": "someone", "round": 3}], "missed": [1, 2]}
    show({"round": 4, "hash": "ab", "commitments": "finalized", "jail": 1, "results": [row]} | rounds)
    said = capsys.readouterr().out
    assert (
        "round 4 match ab (commitments from finalized)" in said
        and "someone had several result texts in round 3" in said
    )
    assert "no validator judged: 1, 2" in said and "native 0 start:native match ok  pack 7 ms" in said


def test_a_validator_with_two_result_texts_spoils_no_archive(tmp_path, monkeypatch, capsys):
    root, chain, _ = _judged_by_two(tmp_path, monkeypatch)
    said = [["raw", write_text("s", 0, "ab" * 32).encode().hex(), None]]
    for who, late in (
        (VAL2_KP.ss58_address, [{"name": VAL2_KP.ss58_address, "round": 0}]),
        (VAL1_KP.ss58_address, None),
    ):
        own = _observed(chain, who, 0)["result_committed"]["block"]
        beside = next(row[2] for row in chain.commit_history if row[:2] == (own, who))
        kept = [field for field in beside if not field[1].startswith(b"n1s".hex())]
        chain.commit_history.append((own + 1, who, [*kept, *said]))
        chain.commit_history.sort(key=lambda row: row[0])
        replay = _with_chain(root, chain, tmp_path / who)
        if late:
            replay.step(0)
            assert replay.late == late and replay.unproven == []
        else:
            with pytest.raises(ReceiptMismatch, match=f"more than one result text of the list maker {who}"):
                replay.step(0)


def test_a_list_maker_with_two_result_texts_hides_behind_no_catching_up(tmp_path, monkeypatch):
    root, chain, _ = _judged_by_two(tmp_path, monkeypatch)
    end, who = _observed(chain, VAL1_KP.ss58_address, 0)["result_committed"]["block"], VAL1_KP.ss58_address
    _caught_up(root, chain, VAL1_KP, text=False)
    for block, seen in ((end, "ab"), (end + 1, "cd")):
        chain.commit_history.append((block, who, [["raw", write_text("s", 0, seen * 32).encode().hex(), None]]))
    chain.commit_history.sort(key=lambda row: row[0])
    with pytest.raises(ReceiptMismatch, match=f"more than one result text of the list maker {who}"):
        _with_chain(root, chain, tmp_path / "work").step(0)


@pytest.mark.parametrize("public", [False, True])
def test_corrected_results_are_held_against_the_ones_behind_each_text(tmp_path, monkeypatch, public):
    from nomon import verify

    root, chain, maker = _judged_by_two(tmp_path, monkeypatch, wrong_once=True)
    (kept,) = (maker.cfg.results_dir / "0").iterdir()
    assert digest("results", (root / "0/results.json").read_bytes()) != kept.stem

    def replay():
        again = (
            _with_chain(root, chain, tmp_path / "work") if public else verify.Replay(root, "localnet", {}, tmp_path, 1)
        )
        again.step(0)
        return again.unproven

    assert replay() == []  # The other validator had each of these results on chain.
    monkeypatch.setattr(verify, "verify_round_dir", _signed_by_all(verify.verify_round_dir))
    with pytest.raises(verify.NotChecked, match=f"results that {VAL1_KP.ss58_address} had on chain"):
        replay()
    (root / "results/0").mkdir(parents=True)
    shutil.copy(kept, root / "results/0")
    with pytest.raises(Refused, match="nobody had this result"):
        replay()


def _signed_by_all(read):
    """The validators sign a result that none of them had on chain."""

    def changed(*args, **kwargs):
        found = read(*args, **kwargs)
        found["files"]["results"][0]["patch_bytes"] += 1
        return found

    return changed


def test_only_two_different_runs_can_make_a_codec_unstable(monkeypatch):
    from nomon import verify

    job = {"domain": "native", "index": 0, "round": 0}
    start = job | {"entry": "start:native", "role": "start", "cost": 100}
    lost = dict.fromkeys(RESULT_NUMBERS) | {"code": "X_UNSTABLE", "saving_ppm": -load("localnet")["cap_ppm"]}
    entry = job | {"entry": f"{MINER1_KP.ss58_address}:7", "role": "challenger"}
    items = [
        {"result": row, "task": {"position": 0}, "bundle": "ab", "rules": "ab", "entry_rules": "ab"}
        for row in (start, entry | lost)
    ]
    monkeypatch.setattr(verify, "build_receipts", lambda *_, **__: items)

    def rerun(item, *_, **__):
        if item["result"]["role"] == "challenger":
            raise ReceiptMismatch("rebuilt score differs from receipt")
        return start

    monkeypatch.setattr(verify, "verify_receipt", rerun)

    def scores(unstable):
        asked = [[start, entry | {"rival": "start:native"}], []]
        monkeypatch.setattr(verify.records, "needed", lambda *_: asked.pop(0))
        facts = {"rules": "ab", "results": []}
        folder, runner = SimpleNamespace(parent=SimpleNamespace(parent=Path())), SimpleNamespace(fuel="ff" * 32)
        verify._scores(folder, Path(), {}, runner, facts, {}, {"ab": load("localnet")}, {}, True, unstable)
        return facts["results"]

    assert entry | lost | {"v": 1} in scores({(0, "native", 0, entry["entry"])})
    with pytest.raises(ReceiptMismatch):
        scores(set())


@pytest.mark.parametrize("code", ["X_FUEL", "X_UNSTABLE", "ok"])
def test_a_failed_run_keeps_the_fuel_that_was_measured(code):
    from nomon.verify import _measured

    job = {"domain": "native", "entry": "start:native", "index": 0, "round": 0}
    spent = dict.fromkeys(("pack_ms", "pack_peak_bytes", "unpack_ms", "unpack_peak_bytes"), 1)
    row = job | {"code": code, "fuel_pack": None, "fuel_unpack": None}
    files = {"results": [row], "measured": [job | spent | {"fuel_pack": "7", "fuel_unpack": None}]}
    if code == "ok":
        with pytest.raises(ReceiptMismatch):
            _measured(files)
    else:
        assert _measured(files)[0]["fuel_pack"] == "7"


def _weights_round(tmp_path, monkeypatch):
    """A round with one weights task, under rules that ask for only one. Both models are made here: one tensor
    each, 16 bytes longer than the sample."""
    from nomon import verify

    _without_codecs(monkeypatch)
    monkeypatch.setattr(verify, "verify_receipt", lambda item, *_, **__: item["result"] | {"v": 1})
    net, p = _network(), load("localnet") | {"tasks_per_round": 1}
    chain = RecordedChain(net, start_block=net["first_cutoff"])
    chain.keeps = ARCHIVE
    cut, size = chain.block(net["first_cutoff"]).time, p["sample_bytes"] + 16
    models, sides = {}, {}
    for side, owner, revision in (("old", "base", "1" * 40), ("new", "org", "2" * 40)):
        url = f"https://huggingface.co/{owner}/m/resolve/{revision}/model.safetensors"
        data = models[url] = _st_blob({"w": ("BF16", [size // 2], side[:1].encode() * size)})
        sides |= {f"{side}_files": [[url, len(data), hashlib.sha256(data).hexdigest(), "stated"]]}
        sides |= {f"version_{side}": revision}
    row = sides | {
        "domain": "weights",
        "first_seen": cut + 2,
        "licence": "Apache-2.0",
        "platform": "any",
        "project": "huggingface:org",
        "project_since": cut - 400 * 86_400,
        "published": cut + 1,
        "published_from": "lastCommit:date",
        "source": "huggingface",
        "v": 1,
    }
    cache = tmp_path / "v1/rounds/source-cache"
    cache.mkdir(parents=True)
    read = _range_getter(models)

    def kept(url, path, *args, headers):
        reply = read(url, path, *args, headers=headers)
        shutil.copyfile(path, cache / hashlib.sha256(encode([url, [["Range", headers["Range"]]]])).hexdigest())
        return reply

    engine = _build_engine(tmp_path, chain, cands_fn=lambda *_: [row])[0]
    _use_rules(engine, p)
    monkeypatch.setattr(verify, "versions", lambda _: engine.cfg.versions)
    engine.task_selector = lambda rows, block, cutoff, work, p: select_tasks(
        rows, block, cutoff, work, p=p, get=kept, keep_trees=True
    )
    assert _drive_round(engine, chain, 0, p)[-1] == "published"
    root = engine.cfg.rounds_dir / "localnet"
    _write_context(root, [engine], chain, {d: row["manifest"] for d, row in engine.cfg.start_bundles.items()}, p)
    drawn = json.loads((root / "0/tasks.json").read_bytes())
    assert [task["domain"] for task in drawn["tasks"]] == ["weights"], drawn
    return root, chain, cache, models


@pytest.mark.parametrize("public", [False, True])
def test_a_weights_task_is_drawn_again_from_the_ranges(tmp_path, monkeypatch, public):
    from nomon.verify import NotChecked, Replay

    root, chain, cache, _ = _weights_round(tmp_path, monkeypatch)
    works = iter(range(9))

    def replay():
        work = tmp_path / f"work{next(works)}"
        again = _with_chain(root, chain, work) if public else Replay(root, "localnet", {}, work, True)
        again.step(0)
        return again.unproven

    assert replay() == []
    kept = sorted(cache.iterdir(), key=lambda file: file.stat().st_size)
    assert len(kept) == 6 and kept[0].stat().st_size == 8  # length, header and sample of each side
    sample, data = kept[-1], kept[-1].read_bytes()
    sample.write_bytes(b"x" + data[1:])
    with pytest.raises(ReceiptMismatch, match="task draw or unpacked content differs"):
        replay()
    sample.write_bytes(data[1:])
    with pytest.raises(ReceiptMismatch, match="invalid source file"):
        replay()
    sample.unlink()
    with pytest.raises(NotChecked, match="missing bytes=.*huggingface.co"):
        replay()


@pytest.mark.parametrize("fault", [TypeError, KeyError, AttributeError, IndexError, RuntimeError])
def test_a_fault_of_the_program_is_no_verdict(tmp_path, monkeypatch, capsys, fault):
    from nomon import verify

    def broken(*_):
        raise fault("planted")

    monkeypatch.setattr(verify, "verify", broken)
    monkeypatch.setattr(cli.sys, "argv", ["nomon", "verify", str(tmp_path), "--json"])
    assert cli.main() == 3
    shown = capsys.readouterr()
    assert not shown.out and "planted" in shown.err and "says nothing about the round" in shown.err


def test_notes_of_a_wrong_form_are_named(tmp_path, monkeypatch):
    """context.json is not signed. Whatever stands there, the answer is a mismatch or a missing file, not a crash."""
    from nomon import verify

    root, *_ = _weights_round(tmp_path, monkeypatch)
    monkeypatch.setattr(verify, "_draw", lambda *_: [])
    notes, crashes = root / "context.json", []
    whole = json.loads(notes.read_bytes())

    def places(value, path=()):
        yield path
        for key in value if isinstance(value, dict) else range(len(value)) if isinstance(value, list) else ():
            yield from places(value[key], (*path, key))

    for path in list(places(whole))[1:]:
        for wrong in (None, 7, "x", [], {}, "gone"):
            changed = json.loads(json.dumps(whole))
            inner = changed
            for key in path[:-1]:
                inner = inner[key]
            if wrong == "gone":
                del inner[path[-1]]
            else:
                inner[path[-1]] = wrong
            notes.write_bytes(encode(changed))
            try:
                verify.verify(root / "0", "localnet", {}, True)
            except ValueError, verify.NotChecked, OSError:
                continue
            except Exception as error:  # noqa: BLE001 - every kind of crash is what this test looks for
                crashes.append((path, wrong, repr(error)))
    assert not crashes
    for name, words in (("inputs.json", (b"[]", b"{}", b"[" * 200_000)), ("context.json", (b"[]", b"[" * 200_000))):
        for raw in words:
            notes.write_bytes(encode(whole | {"inputs_sha256": hashlib.sha256(raw).hexdigest()}))
            (root / name).write_bytes(raw)
            with pytest.raises(ReceiptMismatch):
                verify.verify(root / "0", "localnet", {}, True)


@pytest.mark.parametrize("name", ["chain.json", "context.json", "inputs.json"])
def test_a_file_that_nobody_signed_is_refused_before_its_many_values_take_the_memory(tmp_path, monkeypatch, name):
    from nomon import verify

    crowd = b"[" + b"{}," * (1 << 17) + b"{}]"
    (tmp_path / name).write_bytes(crowd)
    monkeypatch.setattr(verify.json, "loads", lambda *_: pytest.fail("parsed"))
    with pytest.raises(ValueError, match=f"{name.removesuffix('.json')}.*values in"):
        verify._readings(tmp_path, load("localnet")) if name == "chain.json" else verify._notes(crowd, name)
