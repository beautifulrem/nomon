import json
from copy import deepcopy
from urllib.parse import urlencode

import pytest

from nomon.sources import sn127
from nomon.sources.huggingface import FIELDS, HUB
from nomon.sources.memory import seconds

LITE = "1bf1c7da6ffddaa03ba8600d9aca38c4bf63039d2bce7e5eaf811bcf61537e4d"
MINI = "576563a0f249e8ee1f19056aa53b3ff78530fe6092e3737994cf086548288d58"
BLOCK, TIME = 9_792_178, 1_798_110_588  # of the recorded reply


def stored(block: int, *fields: bytes) -> str:
    """A commitment as the chain stores it, with plain text in its fields."""
    parts = b"".join(bytes([len(field) + 1]) + field for field in fields)
    return "0x" + (bytes(8) + block.to_bytes(4, "little") + bytes([len(fields) << 2]) + parts).hex()


@pytest.fixture
def subnet(site):
    """Two real commitments and the list of accepted models, which has neither of them yet."""
    site = site("sn127")
    site.replies = json.loads((site.recorded / "replies.json").read_text())
    site.values = dict(site.replies["changes"])

    def chain(headers, data):
        question = json.loads(data)
        if question["method"] == "state_getKeysPaged":
            result = [key for key in site.values if key.startswith(sn127.COMMITMENTS)]
        else:
            assert question["method"] == "state_queryStorageAt" and len(question["params"]) == 1  # the head
            result = [{"block": "0x0", "changes": [[key, site.values.get(key)] for key in question["params"][0]]}]
        return {"jsonrpc": "2.0", "id": 1, "result": result}

    def accept(**pools) -> None:
        site.count = getattr(site, "count", 0) + 1
        tiers = [{"pool": pool, "intake": {"graded": hashes}} for pool, hashes in pools.items()]
        site.pages[sn127.ACCEPTED] = {"as_of": site.count, "tiers": tiers}

    def pass_time(blocks: int, seconds: int) -> None:
        site.block, site.time = site.block + blocks, site.time + seconds
        site.values |= {sn127.NUMBER: "0x" + site.block.to_bytes(4, "little").hex()}
        site.values |= {sn127.TIME: "0x" + (site.time * 1000).to_bytes(8, "little").hex()}

    site.block, site.time, site.accept, site.pass_time = BLOCK, TIME, accept, pass_time
    site.pages[sn127.CHAIN] = chain
    for key, reply in site.replies.items():
        kind, _, name = key.partition(" ")
        if kind == "tree":
            revision = dict(sn127.FIXED["parents"].values()).get(name) or site.replies[f"model {name}"]["sha"]
            site.pages[f"{HUB}/api/models/{name}/tree/{revision}?recursive=true&expand=true"] = reply
        if kind == "model":
            revision = dict(sn127.FIXED["parents"].values()).get(name) or reply["sha"]
            site.pages[f"{HUB}/api/models/{name}?{urlencode({'expand': FIELDS}, doseq=True)}"] = reply
            site.pages[f"{HUB}/api/models/{name}/revision/{revision}?{urlencode({'expand': FIELDS}, doseq=True)}"] = (
                reply
            )
    accept(**{"d3-lite": ["0" * 64], "d3-mini": ["1" * 64]})
    return site


def test_an_accepted_model_is_paired_with_the_parent_of_its_pool(subnet):
    assert subnet.run() == []
    subnet.accept(**{"d3-lite": ["0" * 64, LITE], "d3-mini": ["1" * 64, MINI]})
    assert subnet.run(10) == []  # the list is read once an hour
    lite, mini = subnet.run(50)
    assert (lite["name"], lite["version_new"][:8], lite["licence"]) == (
        "example/zils-lite-r8",
        "438135f7",
        "apache-2.0",
    )
    assert lite["old_files"][0][0].startswith(f"{HUB}/Qwen/Qwen3.5-0.8B/resolve/")
    assert "/model.safetensors-00001-of-00001.safetensors" in lite["old_files"][0][0]
    assert (lite["new_files"][0][1], lite["old_files"][0][1]) == (1706027688, 1746942600)
    assert mini["old_files"][0][0].startswith(f"{HUB}/Qwen/Qwen3.5-4B/resolve/")
    assert lite["published"] == TIME - 12 * (BLOCK - 9_789_696)
    assert ["Qwen/Qwen3.5-0.8B", lite["version_old"]] == sn127.FIXED["parents"]["d3-lite"]
    assert lite["project_since"] == sn127.FIXED["since"]  # all its models are one project, as old as the subnet
    assert (lite["trace"], lite["trace_from"]) == (seconds("2026-12-24T02:50:51Z"), "huggingface:lastCommit:date")


def test_a_list_that_was_shorter_for_an_hour_does_not_make_old_models_new(subnet):
    subnet.accept(**{"d3-lite": [LITE]})
    subnet.run()
    for hashes in ([], [LITE]):
        subnet.accept(**{"d3-lite": hashes})
        assert subnet.run(60) == []


def test_a_pool_that_began_empty_has_a_first_model(subnet):
    subnet.accept(**{"d3-lite": []})
    subnet.run()
    subnet.accept(**{"d3-lite": [LITE], "d3-mini": [MINI]})  # the second pool is new: only a beginning
    assert [row["name"] for row in subnet.run(60)] == ["example/zils-lite-r8"]


def test_the_time_of_a_block_is_never_too_late(subnet):
    subnet.run()
    text = f"zilsb3:d3-lite:{'a' * 64}:{'b' * 40}:some/model".encode()
    subnet.pass_time(blocks=40, seconds=600)  # ten blocks were left out somewhere
    subnet.values[f"{sn127.COMMITMENTS}aa"] = stored(BLOCK + 10, text[:128], text[128:])
    subnet.run(10)
    seen = subnet.known("a" * 64)
    assert seen["published"] == TIME + 120
    assert (seen["first_seen"], seen["absent"]) == (subnet.now, TIME)


@pytest.fixture(autouse=True)
def look_inside(subnet, tmp_path):
    """What the source remembers of a commitment."""
    import sqlite3

    def known(digest):
        with sqlite3.connect(tmp_path / "state" / "sn127.sqlite3") as db:
            row = db.execute("SELECT value FROM state WHERE name = ?", (f"commitment {digest}",)).fetchone()
        return row and json.loads(row[0])["seen"]

    subnet.known = known


def test_the_first_sight_of_a_commitment_counts_also_after_it_was_overwritten(subnet):
    subnet.run()
    first = subnet.known(LITE)
    subnet.pass_time(50, 600)
    subnet.run(10)
    key = next(key for key in subnet.values if key.startswith(sn127.COMMITMENTS))
    subnet.values[key] = stored(BLOCK + 60, b"something else")
    subnet.pass_time(50, 600)
    subnet.run(10)
    assert subnet.known(LITE) == first
    subnet.accept(**{"d3-lite": [LITE], "d3-mini": []})
    assert len(subnet.run(60)) == 1


@pytest.mark.parametrize(
    "value",
    [
        stored(1, b"not ours"),
        stored(1, b"zilsb3:d3-lite:" + b"a" * 64 + b":" + b"b" * 40 + b":../../etc/passwd"),
        stored(1, b"\xff" * 128),
        stored(1),
        "0x" + (bytes(12) + bytes([8, 134]) + bytes(40) + b"\x02x").hex(),  # a time lock, then text
        "0x" + (bytes(12) + bytes([4, 131]) + bytes(32)).hex(),  # a hash
    ],
)
def test_a_strange_commitment_does_not_hide_the_others(subnet, value):
    subnet.values[f"{sn127.COMMITMENTS}00"] = value
    subnet.run()
    assert subnet.last["outcome"] == "ok"
    assert subnet.known(LITE)
    assert subnet.known("a" * 64) is None


def test_models_whose_commitments_we_never_saw_are_named_and_fail_no_run(subnet):
    """The list has answered. Ten things in a row that fail would mean that the subnet's servers are broken."""
    subnet.run()
    unseen = [f"{number:064x}" for number in range(1, 12)]
    subnet.accept(**{"d3-lite": ["0" * 64, *unseen], "d3-mini": []})
    assert subnet.run(60) == []
    assert (subnet.last["outcome"], sorted(subnet.last["items_failed"])) == ("ok", unseen)
    assert {*subnet.last["items_failed"].values()} == {"accepted, but its commitment was not on chain when we looked"}


@pytest.mark.parametrize("down", [sn127.CHAIN, sn127.ACCEPTED])
def test_one_server_that_is_down_does_not_stop_the_other(subnet, down):
    subnet.run()
    good = subnet.pages[down]
    subnet.accept(**{"d3-lite": ["0" * 64, LITE], "d3-mini": []})
    if down == sn127.ACCEPTED:
        good = deepcopy(subnet.pages[down])
    subnet.pages[down] = 502
    new = subnet.run(60)
    assert subnet.last["outcome"] == "failed"
    assert len(new) == (down == sn127.CHAIN)
    subnet.pages[down] = good
    assert len(subnet.run(5)) == (down == sn127.ACCEPTED)


def test_an_error_of_the_chain_is_a_failed_run(subnet):
    subnet.pages[sn127.CHAIN] = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32004, "message": "too much"}}
    subnet.run()
    assert "too much" in subnet.last["error"]


@pytest.mark.parametrize("which", ["example/zils-lite-r8", "Qwen/Qwen3.5-0.8B"])
@pytest.mark.parametrize(
    "change",
    [
        {"gated": True},
        {"gated": "auto"},
        {"tags": []},
        {"tags": ["license:other"]},
        {"tags": ["license:mit", "license:other"]},
        {"tags": ["license:mit", "peft"]},
        {"tags": ["license:mit", "lora"]},
        {"tags": ["license:mit", "base_model:adapter:Qwen/Qwen3.5-0.8B"]},
    ],
)
def test_gated_adapter_or_unopen_model_or_parent_is_skipped_in_sn127(subnet, which, change):
    assert subnet.run() == []
    reply = deepcopy(subnet.replies[f"model {which}"]) | change
    revision = dict(sn127.FIXED["parents"].values()).get(which) or subnet.replies[f"model {which}"]["sha"]
    subnet.pages[f"{HUB}/api/models/{which}?{urlencode({'expand': FIELDS}, doseq=True)}"] = reply
    subnet.pages[f"{HUB}/api/models/{which}/revision/{revision}?{urlencode({'expand': FIELDS}, doseq=True)}"] = reply
    subnet.accept(**{"d3-lite": ["0" * 64, LITE], "d3-mini": ["1" * 64]})
    assert subnet.run(60) == []


def test_sn127_records_both_model_and_parent_licences(subnet):
    assert subnet.run() == []
    model_name = "example/zils-lite-r8"
    reply = deepcopy(subnet.replies[f"model {model_name}"]) | {"tags": ["safetensors", "license:mit"]}
    revision = reply["sha"]
    subnet.pages[f"{HUB}/api/models/{model_name}?{urlencode({'expand': FIELDS}, doseq=True)}"] = reply
    subnet.pages[f"{HUB}/api/models/{model_name}/revision/{revision}?{urlencode({'expand': FIELDS}, doseq=True)}"] = (
        reply
    )
    subnet.accept(**{"d3-lite": ["0" * 64, LITE], "d3-mini": ["1" * 64]})
    (lite,) = subnet.run(60)
    assert lite["licence"] == "apache-2.0 AND mit"
