"""Cross-language comparison of the exported cases and an on-disk chain of example rounds."""

import json
import os
import subprocess
from itertools import islice
from shutil import copytree

import pytest

from spec import formats, params, records
from vectors import compare, make
from vectors.cases import example, payment
from vectors.export import export
from vectors.make import BLOCK, HERE, HOTKEY, OWNER, P


def archive(root, network="testnet"):
    """Persist actual scoring output with synthetic task and chain observations."""
    digest = formats.rules_hash()
    p = params.load(network)
    context = {"owner": OWNER, "team": [], "registered": [OWNER, HOTKEY], "start": {"native": BLOCK}}
    inputs, cutoffs = {}, {}
    state, previous = records.new(), None
    for n in range(P["sealed_rounds"] + 4):
        label = f"{network}/{n}"
        folder = root / label
        folder.mkdir(parents=True)
        inputs[label] = context
        cutoffs[str(n)] = f"{n:064x}"
        block = n * p["round_blocks"] + p["plan_block"]
        tasks = [
            example(formats.TASK_ROW) | {"index": i, "project": str(i), "new_tree_bytes": 500, "old_tree_bytes": 500}
            for i in range(P["tasks_per_round"])
        ]
        stage = "committed" if n < P["sealed_rounds"] else "admitted"
        bundle = example(formats.FILES["bundles"][0]) | make._bundle(HOTKEY, 1, 0, stage) | {"rules": digest}
        results = []
        facts = context | {
            "rules": digest,
            "bundles": [bundle],
            "tasks": tasks,
            "results": results,
            "round": n,
            "void": 0,
            "cutoff_hashes": cutoffs,
        }
        while jobs := records.needed(state, facts, {digest: p}):
            for job in jobs:
                size = 100_000 if job["role"] == "start" else 70_000
                case = make.RESULT_ROW_CASES[0] | {
                    "job": job,
                    "charged_bytes": 0,
                    "framing_bytes": 0,
                    "pack": make._report(size=size),
                    "rival_cost": 100_000,
                }
                results.append(make.answer("result_row", case)["out"])
        state, rows = records.step(state, facts, {digest: p})
        plan = payment(state, rows, {}, context["registered"], [], OWNER, n, block, 1, p)
        results.sort(key=lambda r: tuple(r[k] for k in formats.ORDER["results"]))
        files = {
            "tasks": {"v": 1, "tasks": tasks, "passed": []},
            "bundles": [bundle],
            "results": results,
            "state": {k: v for k, v in state.items() if k != "evidence"},
            "evidence": state["evidence"],
            "weights": plan["weights"],
            "records": rows,
        }
        if n % P["season_rounds"] == 0:
            files["stakes"] = example(formats.FILES["stakes"]) | {"claims": {}, "season": n // P["season_rounds"]}
        hashes = {}
        for name, value in files.items():
            data = formats.dump(name, value)
            (folder / f"{name}.json").write_bytes(data)
            hashes[name] = formats.digest(name, data)
        head = example(formats.FILES["round"]) | {
            "network": network,
            "round": n,
            "rules": digest,
            "previous": previous,
            "files": hashes,
            "cutoff_hash": cutoffs[str(n)],
            "plan_block": block,
            "corrects": None,
        }
        data = formats.dump("round", head)
        (folder / "round.json").write_bytes(data)
        previous = formats.digest("round", data)
    (root / "inputs.json").write_bytes(formats.encode(inputs))


def test_checker(tmp_path, monkeypatch, capsys):
    package, rounds = tmp_path / "package", tmp_path / "rounds"
    export(package)
    archive(rounds)
    checker = HERE.parent / "checker"
    env = os.environ | {"NOMON_PACKAGE": str(package), "GOMAXPROCS": "3", "GOTOOLCHAIN": "local"}
    for command in (["./build.sh"], ["go", "test", "-count=1", "./..."], ["go", "vet", "./..."]):
        subprocess.run(command, cwd=checker, env=env, check=True, timeout=180)
    generate = compare.random_histories
    monkeypatch.setattr(compare, "random_histories", lambda: islice(generate(), 12))
    thin = HERE.parent / "research/thin-line/round-1"
    assert compare.compare(package, rounds, checker / "checker", thin) == 0
    output = capsys.readouterr().err
    assert "rounds 7 differences so far 0" in output
    assert "thin-line checks 7 differences so far 0" in output
    rows = list(compare.stored(thin))
    rows[0]["out"]["cost"] += 1
    assert compare.batch([checker / "checker", package / "rules.toml"], rows) == 1
    assert "cost-thin-line/round-1/0" in capsys.readouterr().out
    rows = [r for r in compare.verify_package(package) if r["id"] in {"round-android", "split_mechanisms-fail"}]
    assert len(rows) == 2
    for row in rows:
        if row["fn"] == "round":
            row["out"]["shares"]["android"][0][HOTKEY] += 1
        else:
            row["out"][0] -= 1
        assert compare.batch([checker / "checker", package / "rules.toml"], [row]) == 1
        assert row["id"] in capsys.readouterr().out
    wrong = tmp_path / "wrong"
    wrong.write_text('#!/bin/sh\nprintf \'%s\\n\' \'{"id":"credit-0","out":1}\'\n')
    wrong.chmod(0o755)
    monkeypatch.setattr(
        compare, "published", lambda _: [{"id": "credit-0", "fn": "credit", "in": {"saving_ppm": 0}, "out": 0, "v": 1}]
    )
    monkeypatch.setattr(compare, "random_histories", list)
    assert compare.compare(package, tmp_path / "empty", wrong) == 1
    assert "checker differs" in capsys.readouterr().out


@pytest.mark.parametrize("peers", [1, 2])
def test_local_recording(tmp_path, peers):
    archive(tmp_path, "localnet")
    inputs = json.loads((tmp_path / "inputs.json").read_bytes())
    snapshots = list(inputs.values())
    validators = [OWNER, HOTKEY, make.SECOND][: peers + 1]
    context = snapshots[0] | {"rounds": snapshots, "validators": validators}
    (tmp_path / "context.json").write_bytes(formats.encode(context))
    for n in range(len(snapshots)):
        folder = (tmp_path / "localnet" / str(n)).rename(tmp_path / str(n))
        for who in validators[1:]:
            peer = tmp_path / "peer" / (who if peers > 1 else "") / str(n)
            peer.mkdir(parents=True)
            data = json.loads((folder / "round.json").read_bytes())
            if peers == 1:
                data["own"] = None
            (peer / "round.json").write_bytes(formats.dump("round", data))
    rows = list(compare.stored(tmp_path))
    assert not any("problem" in row for row in rows), rows[0]
    assert [r["id"] for r in rows] == [f"round-localnet/{n}" for n in range(len(snapshots))]
    header = peer / "round.json"
    data = json.loads(header.read_bytes())
    data["files"]["results"] = "0" * 64
    header.write_bytes(formats.dump("round", data))
    assert "local headers differ" in next(compare.stored(tmp_path))["problem"]


def test_bad_inputs(tmp_path):
    (tmp_path / "inputs.json").write_text("bad")
    assert "problem" in next(compare.stored(tmp_path))


def test_missing_trial(tmp_path):
    assert "problem" in next(compare.stored(tmp_path / "round-1"))


def test_trial_needs_candidate(tmp_path):
    trial = HERE.parent / "research/thin-line"
    folder = copytree(trial / "round-1", tmp_path / "thin-line/round-1")
    study = tmp_path / "wasm-cost/native/mac.jsonl"
    study.parent.mkdir(parents=True)
    with (trial.parent / "wasm-cost/native/mac.jsonl").open("rb") as stream:
        study.write_bytes(stream.readline())
    (folder / "candidates.json").write_bytes(b"[]")
    header = folder / "round.json"
    data = json.loads(header.read_bytes())
    data["files"]["candidates.json"] = formats.digest("candidates", b"[]")
    header.write_bytes(formats.dump("round", data))
    rows = list(compare.stored(folder))
    assert "candidate" in rows[0].get("problem", ""), (len(rows), sum("problem" in row for row in rows))


def test_trial_patch_hash():
    row = next(r for r in compare.stored(HERE.parent / "research/thin-line/round-1") if r["fn"] == "result_row")
    reply = compare.answer(row)
    reply["out"] = reply["out"] | {"patch_sha256": "0" * 64}
    assert compare.check_reply(row, formats.encode(reply)) == 0
    reply["out"]["cost"] += 1
    assert compare.check_reply(row, formats.encode(reply)) == 1


def test_signed_preference():
    from vectors.cases import observations, vector

    signed = [vector(fn, label, given) for fn, label, given in observations() if label == "signed"]
    assert len(signed) == 1
    assert signed[0]["out"]["origin"] == "log"
    assert signed[0]["out"]["signature"] == signed[0]["in"]["signature"]
