"""Tests for `nomon/receipts.py`: SCO-06 receipt score rebuilds and REC-03 record-book hash chain."""

import copy
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from nomon import tree as tree_tool
from nomon.job import CannotStart, File, check_codec, find_runner, run_task
from nomon.receipts import (
    ReceiptMismatch,
    RecordBookMismatch,
    build_receipts,
    load_foreign,
    make_receipt,
    verify_receipt,
    verify_record_book,
    verify_round_dir,
)
from spec.cost import result_row, unpacker_share
from spec.entries import cutoff_block
from spec.formats import digest, dump, encode, rules_hash, spec_hash, tree
from spec.params import load
from tests import test_score
from tests.test_round import (
    MINER1_KP,
    OWNER,
    VAL1_KP,
    FakeFetchQueue,
    RecordedChain,
    _build_engine,
    _drive_round,
    _fake_codec_checker,
    _fake_job_runner,
    _make_miner_bundle,
    _network,
    _rdir,
    _seal_and_open,
)

weights_parts = test_score.parts


def test_rec03_record_book_hash_chain_catches_every_single_old_entry_mutation(tmp_path: Path, monkeypatch):
    """REC-03: mutating EVERY old entry in a multi-round record book (one by one) fails verification."""
    from spec.entries import drand_round_at
    from spec.formats import write_text

    net = _network(first_cutoff=2000)
    p = load("localnet")
    cut0 = cutoff_block(0, 2000, p)
    chain = RecordedChain(net, start_block=cut0)
    chain.default_hotkeys = [OWNER, VAL1_KP.ss58_address, MINER1_KP.ss58_address]

    b1_dir = tmp_path / "b1"
    m1_hash, m1_doc = _make_miner_bundle(b1_dir, MINER1_KP.ss58_address, "n", b"rec03")
    opens_r = drand_round_at(
        chain.block(cut0).time
        + (p["sealed_rounds"] * p["round_blocks"] + p["reveal_reserve_blocks"]) * net["block_seconds"]
    )
    c1 = write_text("r", "n", m1_hash, MINER1_KP.ss58_address, "https://m1.example.org/b")
    chain.set_commitment(cut0 - 3, MINER1_KP.ss58_address, _seal_and_open(chain, c1, opens_r, monkeypatch))

    scales = {m1_doc["files"]["pack.wasm"]["sha256"]: 50}
    eng, st, _ = _build_engine(tmp_path, chain, network=net, job_runner=_fake_job_runner(scales), name="v1")
    eng.fetch_queue = FakeFetchQueue(eng.cfg.private_bundles, {"https://m1.example.org/b": b1_dir})
    eng.cfg.reviewed.add(m1_hash)
    eng.codec_checker = _fake_codec_checker()

    # Run rounds 0..6 so record book accumulates start rows + record + gain + end rows!
    for r in range(6):
        assert _drive_round(eng, chain, r, p)[-1] == "published"
    eng.disqualify_record(f"{MINER1_KP.ss58_address}:{cut0 - 3}", "R_BROKEN_TERMS")
    assert _drive_round(eng, chain, 6, p)[-1] == "published"

    book = st.records_all()
    assert len(book) >= 5  # 3 starts + record + gain/end rows
    head = verify_record_book(book)
    assert head == digest("record", encode(book[-1]))

    # Mutate EVERY SINGLE entry in the record book once, and confirm verify_record_book refuses every time!
    for idx in range(len(book)):
        tampered = copy.deepcopy(book)
        row = tampered[idx]
        if row["credit_ppm"] is not None:
            row["credit_ppm"] += 1
        elif row["reason"] is not None:
            row["reason"] = "R_FAILED" if row["reason"] != "R_FAILED" else "R_LEFT"
        else:
            row["bundle"] = ("00" if not str(row["bundle"]).startswith("00") else "11") + str(row["bundle"])[2:]
        if idx < len(book) - 1:
            # Changing any old entry breaks the `previous` link of the next entry!
            with pytest.raises(RecordBookMismatch):
                verify_record_book(tampered)
        else:
            # Changing the last entry changes the head digest!
            assert verify_record_book(tampered) != head

    # Dropping or reordering any entry also fails!
    with pytest.raises(RecordBookMismatch):
        verify_record_book(book[1:])
    with pytest.raises(RecordBookMismatch):
        verify_record_book([book[1], book[0], *book[2:]])


def test_verify_round_dir_checks_hashes_signature_and_tampering(tmp_path: Path, monkeypatch):
    net = _network(first_cutoff=2000)
    p = load("localnet")
    chain = RecordedChain(net, start_block=cutoff_block(0, 2000, p))
    eng, st, _ = _build_engine(tmp_path, chain, network=net)
    assert _drive_round(eng, chain, 0, p)[-1] == "published"
    rdir = _rdir(st, 0)

    info = verify_round_dir(rdir, validator_hotkey=VAL1_KP.ss58_address)
    assert info["round"]["round"] == 0

    # Wrong validator hotkey fails signature check.
    with pytest.raises(ReceiptMismatch, match="signature"):
        verify_round_dir(rdir, validator_hotkey=OWNER)

    # Tampering any signed file fails hash check.
    orig = (rdir / "results.json").read_bytes()
    (rdir / "results.json").write_bytes(b"[]")
    with pytest.raises(ReceiptMismatch, match="hash mismatch"):
        verify_round_dir(rdir, validator_hotkey=VAL1_KP.ss58_address)
    (rdir / "results.json").write_bytes(orig)

    # A complete signature or a matching digest cannot excuse a missing file or broken record head.
    summary = rdir / "round.json"
    pristine = summary.read_bytes()
    incomplete = json.loads(pristine)
    del incomplete["files"]["weights.json"]
    summary.write_bytes(dump("round", incomplete))
    with pytest.raises(ReceiptMismatch, match="files"):
        verify_round_dir(rdir)
    summary.write_bytes(pristine)
    records = rdir / "records.json"
    original = records.read_bytes()
    book = json.loads(original)
    book[-1]["bundle"] = "0" * 64
    records.write_bytes(dump("records", book))
    changed = json.loads(pristine)
    changed["files"]["records.json"] = digest("records", records.read_bytes())
    summary.write_bytes(dump("round", changed))
    with pytest.raises(RecordBookMismatch, match="head"):
        verify_round_dir(rdir)
    records.write_bytes(original)
    summary.write_bytes(pristine)

    # Building receipts from the round dir and rebuilding a receipt works.
    receipts = build_receipts(rdir, fuel_hash="ff" * 32, start_bundles=eng.cfg.start_bundles)
    assert len(receipts) == 24
    one = receipts[0]
    task = one["task"]
    monkeypatch.setattr("nomon.score.run_task", _fake_job_runner())
    monkeypatch.setattr("nomon.score.check_codec", _fake_codec_checker(compressed=10_000))

    def rebuild(receipt, rival_cost=None, p=p):
        return verify_receipt(
            receipt,
            eng.cfg.start_bundles[one["result"]["domain"]]["dir"],
            st.blob_path(task["old_tree_sha256"]),
            st.blob_path(task["new_tree_sha256"]),
            eng.runner,
            p,
            rival_cost=rival_cost,
            without_jail=True,
        )

    assert rebuild(one)["cost"] == one["result"]["cost"]
    bad = copy.deepcopy(one)
    bad["result"]["cost"] += 1
    with pytest.raises(ReceiptMismatch, match="rebuilt score differs"):
        rebuild(bad)
    for field in ("spec", "rules", "entry_rules"):
        with pytest.raises(ReceiptMismatch, match="rules|spec"):
            rebuild(one | {field: "00" * 32})
    # An entry of before a new version still pays for its unpacker by the old one.
    first = eng.cfg.versions[0]
    second = replace(first, rules="bb" * 32, p=p | {"unpacker_share_ppm": 2 * p["unpacker_share_ppm"]})
    with monkeypatch.context() as patch:
        patch.setattr("nomon.receipts.versions", lambda _: (first, second))
        assert rebuild(one | {"rules": second.rules}, p=second.p)["cost"] == one["result"]["cost"]
        with pytest.raises(ReceiptMismatch, match="charged_bytes"):
            rebuild(one | {"rules": second.rules, "entry_rules": second.rules}, p=second.p)
    with pytest.raises(ReceiptMismatch, match="task"):
        rebuild(one | {"task": task | {"index": 17}})
    with pytest.raises(ReceiptMismatch, match="tree tool"):
        rebuild(one | {"task": task | {"tree_tool": "00" * 32}})

    # A job that this computer cannot run says nothing about the validator.
    with monkeypatch.context() as patch:
        patch.setattr("nomon.score.check_codec", lambda *_, **__: {"code": "I_TIMEOUT"})
        with pytest.raises(CannotStart, match="I_TIMEOUT"):
            rebuild(one)

    # Only a challenger has a saving, and that number must match its rival's cost.
    challenged = one["result"] | {"role": "challenger", "entry": f"{OWNER}:1", "saving_ppm": 0}
    assert rebuild(one | {"result": challenged}, challenged["cost"])["saving_ppm"] == 0
    with pytest.raises(ReceiptMismatch, match="saving_ppm"):
        rebuild(one | {"result": challenged})


@pytest.mark.skipif(
    not test_score.RUNNER_DIR.is_dir() and not test_score.WEIGHTS.is_dir(),
    reason="runner/ and codecs/start/weights are not in the public repository yet",
)
def test_sco06_real_wasm_runner_rebuilds_receipt_byte_for_byte(tmp_path: Path, monkeypatch, weights_parts):
    """Rebuild the recorded cost, patch, output and fuel using the same Wasm as nomon score."""
    if "NOMON_RUNNER" not in os.environ and test_score.PROGRAM.is_file():
        monkeypatch.setenv("NOMON_RUNNER", str(test_score.PROGRAM))
    runner, p = find_runner(), load("testnet")
    bdir = test_score.bundle_of(tmp_path / "weights_bundle", "w", weights_parts)
    raw = (bdir / "manifest.json").read_bytes()
    mhash = digest("manifest", raw)
    files = json.loads(raw)["files"]
    mods = {name: File(bdir / name, **files[name]) for name in ("pack.wasm", "unpack.wasm")}
    checked = check_codec(runner, mods, tmp_path / "check", p, without_jail=True)
    assert checked["code"] == "ok"
    charged = unpacker_share(checked["compressed"], p)
    old_bytes = tree({"bf16": bytes(4096)})
    new_bytes = tree({"bf16": bytes(4080) + b"0123456789abcdef"})
    old_job_f = test_score.file(tmp_path / "old.tree", old_bytes)
    new_job_f = test_score.file(tmp_path / "new.tree", new_bytes)
    pack_res, unpack_res = run_task(runner, mods, old_job_f, new_job_f, tmp_path / "run", p, without_jail=True)

    job_desc = {"domain": "weights", "entry": "start:weights", "index": 0, "role": "start", "round": 0}
    res_row = result_row(job_desc, new_job_f.sha256, charged, pack_res, unpack_res, p)
    assert res_row["code"] == "ok"

    task_row = {
        "domain": "weights",
        "first_seen": 1_800_000_060,
        "index": 0,
        "licence": "Apache-2.0",
        "links_left_out": 0,
        "new_files": [
            [
                "https://huggingface.co/example/m/resolve/main/model.safetensors",
                len(new_bytes),
                new_job_f.sha256,
                "stated",
            ]
        ],
        "new_tree_bytes": len(new_bytes),
        "new_tree_sha256": new_job_f.sha256,
        "old_files": [
            [
                "https://huggingface.co/example/m/resolve/main/base.safetensors",
                len(old_bytes),
                old_job_f.sha256,
                "stated",
            ]
        ],
        "old_tree_bytes": len(old_bytes),
        "old_tree_sha256": old_job_f.sha256,
        "platform": "weights-bf16",
        "position": 0,
        "project": "huggingface:example",
        "published": 1_800_000_030,
        "published_from": "hf:commit",
        "sample_offset": 0,
        "source": "huggingface",
        "tree_tool": hashlib.sha256(Path(tree_tool.__file__).read_bytes()).hexdigest(),
        "version_new": "2",
        "version_old": "1",
    }
    round_doc = {
        "netuid": 772,
        "network": "testnet",
        "rules": rules_hash(),
        "runner": None,
        "spec": spec_hash(),
        "wasmtime": runner.wasmtime,
    }
    receipt = make_receipt(
        round_doc, res_row, task_row, {"manifest": mhash, "charged_bytes": charged, "terms": 1}, fuel_hash=runner.fuel
    )
    old_f, new_f = old_job_f.path, new_job_f.path
    rebuilt = verify_receipt(receipt, bdir, old_f, new_f, runner, p, without_jail=True)
    assert rebuilt == res_row

    test_score.flip(new_f, -1)
    with pytest.raises(ReceiptMismatch, match="new tree"):
        verify_receipt(receipt, bdir, old_f, new_f, runner, p, without_jail=True)


LIMIT = load("testnet")["max_round_file_bytes"]


def _filled(value: str) -> bytes:
    return f"[{','.join([value] * ((LIMIT - 2) // (len(value.encode()) + 1)))}]".encode()


@pytest.mark.parametrize("value", ["{}", "[]", "1", '""', '{"a":"bbbbbbb"}'])
def test_a_foreign_file_with_too_many_values_is_refused_before_it_is_parsed(monkeypatch, value):
    monkeypatch.setattr("nomon.receipts.load", lambda *_: pytest.fail("parsed"))
    with pytest.raises(ValueError, match="values in"):
        load_foreign("results", _filled(value), LIMIT)


def test_a_large_file_of_ours_is_no_foreign_form(monkeypatch):
    """The two kinds with the shortest rows, at the size at which the values count."""
    monkeypatch.setattr("nomon.receipts.load", lambda name, *_: name)
    measured: dict[str, object] = {
        "domain": "native",
        "entry": "start:native",
        "fuel_pack": "2209718",
        "fuel_unpack": "2550",
    }
    measured |= {"index": 7, "machine": "aarch64-unknown-linux-gnu", "pack_ms": 5, "pack_peak_bytes": 1_114_112}
    measured |= {"round": 3, "unpack_ms": 5, "unpack_peak_bytes": 1_114_112, "v": 1}
    for row in (measured, [OWNER, 1_000, "outside"]):
        assert load_foreign("rows", _filled(encode(row).decode()), LIMIT) == "rows"


@pytest.mark.parametrize("value", ['"aaaaaaaaaaaaaa"', '{"abcdefghijklmnopqrstuvwx":123}'])
def test_a_foreign_file_of_the_largest_size_takes_less_than_500_mib(value):
    """One letter outside of ASCII makes Python keep the whole text with four bytes for each letter."""
    code = """if True:
        import resource, sys
        from nomon.receipts import load_foreign
        try:
            load_foreign("results", sys.stdin.buffer.read(), 1 << 24)
        except ValueError as error:
            assert "right form" in str(error), error
        print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    """
    data = '["\N{GRINNING FACE}",'.encode() + _filled(value)[32:].partition(b",")[2]
    done = subprocess.run([sys.executable, "-c", code], input=data, capture_output=True, check=True)
    peak = int(done.stdout) // (1 << 20 if sys.platform == "darwin" else 1 << 10)
    print(value, peak, "MiB")
    assert 100 < peak < 500
