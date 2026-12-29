"""state.toml says what the chain said (DOC-14).

Whether the chain still says so is the proof of the claim `state` in claims.toml, which `deploy/check.sh claims` runs.
"""

import json
import re
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from deploy import state
from spec.formats import digest, dump
from tests.test_links import ROOT

ENDPOINTS = ["wss://one", "wss://two"]
NETWORK = {"genesis": "0xaa", "netuid": 7, "endpoints": ENDPOINTS}
# What a chain answers for subnet 7 with three keys of two coldkeys, two mechanisms and one validator that has set
# weights for the first of them.
CHAIN = {
    ("System", "BlockHash", 0): "0xaa",
    ("System", "ParentHash"): "0x" + "20" * 32,
    (151, "System", "ParentHash"): "0x" + "15" * 32,
    (8_730_599, "System", "ParentHash"): "0x" + "09" * 32,
    ("Timestamp", "Now"): 1_798_127_388_000,
    (190, "Timestamp", "Now"): 1_798_127_268_000,
    (150, "Timestamp", "Now"): 1_798_126_788_000,
    (8_730_598, "Timestamp", "Now"): 1_798_111_404_000,
    ("SubtensorModule", "NetworksAdded", 7): True,
    (8_730_598, "SubtensorModule", "NetworksAdded", 7): False,
    ("SubtensorModule", "NetworkRegisteredAt", 7): 100,
    ("SubtensorModule", "FirstEmissionBlockNumber", 7): 150,
    ("SubtensorModule", "SubnetworkN", 7): 3,
    ("SubtensorModule", "ValidatorPermit", 7): [True, False, False],
    ("SubtensorModule", "MechanismCountCurrent", 7): 2,
    ("SubtensorModule", "MechanismEmissionSplit", 7): [45_875, 19_660],
    ("SubtensorModule", "LastUpdate", 7): [190, 110, 120],
    (150, "SubtensorModule", "LastUpdate", 7): [0, 110, 120],
    ("SubtensorModule", "LastUpdate", 7 + 4_096): [0, 110, 120],
    ("SubtensorModule", "Weights", 7, 0): [(1, 65_535)],
    (150, "SubtensorModule", "Weights", 7, 0): [],
    ("SubtensorModule", "SubnetOwnerHotkey", 7): "hot-0",
    ("SubtensorModule", "Keys", 7, 0): "hot-0",
    ("SubtensorModule", "Keys", 7, 1): "hot-1",
    ("SubtensorModule", "Keys", 7, 2): "hot-2",
    ("SubtensorModule", "Owner", "hot-0"): "cold-a",
    ("SubtensorModule", "Owner", "hot-1"): "cold-b",
    ("SubtensorModule", "Owner", "hot-2"): "cold-b",
}
READ = {
    "block": 200,
    "hash": "0x" + "20" * 32,
    "time": datetime(2026, 12, 24, 15, 49, 48, tzinfo=UTC),
    "registered": 100,
    "emission": 150,
    "uids": 3,
    "validators": 1,
    "miners": 2,
    "coldkeys": ["cold-a", "cold-b", "cold-b"],
    "split": [45_875, 19_660],
    "weights": [1, 0],
    "burning": [0, 0],
    "weights_block": 190,
    "weights_time": datetime(2026, 12, 24, 15, 47, 48, tzinfo=UTC),
    "rounds": 0,
    "records": 0,
}


class Link:
    """An endpoint that answers from a table. A block-specific key overrides the default."""

    def __init__(self, answers: dict, final: int = 201):
        self.answers, self.finalized_block, self.asked_at = answers, final, set()

    def query(self, item, params=(), block=None):
        self.asked_at.add(block)
        if (block, *item, *params) in self.answers:
            return self.answers[(block, *item, *params)]
        return self.answers.get((*item, *params))

    def query_batch(self, item, keys, block=None):
        return [self.query(item, key, block=block) for key in keys]


def links(*tables: dict | None, final: tuple[int, ...] = (201, 201)):
    """connect() for one fake endpoint per table; None is an endpoint that does not answer."""
    made = {
        url: table if table is None else Link(table, block)
        for url, table, block in zip(ENDPOINTS, tables, final, strict=True)
    }

    def connect(url: str) -> Link:
        link = made[url]
        if link is None:
            raise OSError("no route to host")
        return link

    return connect, made


def test_two_endpoints_that_agree_give_the_state(capsys):
    connect, made = links(CHAIN, CHAIN, final=(204, 201))
    assert (state.read("testnet", NETWORK, connect), capsys.readouterr().out) == (READ, "")
    # Both were asked at one before the block that is final for both, and at the next block for ParentHash.
    assert [link.asked_at for link in made.values()] == [{None, 190, 200, 201}] * 2


def test_the_mechanism_that_waited_longest_gives_the_age_of_the_weights():
    """One mechanism that still gets weights does not hide that the other one stands still."""
    both = CHAIN | {("SubtensorModule", "Weights", 7 + 4_096, 1): [(1, 65_535)]}
    both |= {(110, "Timestamp", "Now"): 1_798_126_308_000}
    connect, _ = links(both, None)
    found = state.read("testnet", NETWORK, connect)
    assert (found["weights"], found["weights_block"]) == ([1, 1], 110)
    assert found["time"] - found["weights_time"] == timedelta(seconds=90 * 12)


def test_a_subnet_that_is_not_there_reads_as_zero():
    bare = {key: CHAIN[key] for key in (("System", "BlockHash", 0), ("System", "ParentHash"), ("Timestamp", "Now"))}
    connect, _ = links(bare, None)
    found = state.read("testnet", NETWORK, connect)
    assert (found["registered"], found["emission"], found["uids"], found["weights"]) == (0, 0, 0, [])
    assert found["coldkeys"] == []


@pytest.mark.parametrize(
    ("row", "burning"), [([(0, 65_535)], [1, 0]), ([(0, 65_535), (1, 1)], [0, 0]), ([(1, 65_535)], [0, 0])]
)
def test_weights_burn_when_the_whole_row_goes_to_the_owner_of_the_subnet(row, burning):
    connect, _ = links(CHAIN | {("SubtensorModule", "Weights", 7, 0): row}, None)
    found = state.read("testnet", NETWORK, connect)
    assert (found["weights"], found["burning"]) == ([1, 0], burning)


MISSES = [f"no answer from wss://one, try {number} of 3: no route to host" for number in (1, 2, 3)]


def test_one_endpoint_that_answers_is_enough_and_the_other_is_named(tmp_path, monkeypatch, capsys):
    connect, _ = links(None, CHAIN)
    assert state.read("testnet", NETWORK, connect) == READ
    assert capsys.readouterr().out.splitlines() == MISSES

    monkeypatch.setattr(state, "ROOT", tmp_path)
    monkeypatch.setattr(state, "connect", connect)
    (tmp_path / "networks.toml").write_text(
        '[testnet]\ngenesis = "0xaa"\nnetuid = 7\nendpoints = ["wss://one", "wss://two"]\n'
    )
    (tmp_path / "state.toml").write_text(state.text({"testnet": READ}))
    assert state.run("testnet") == 0
    rows = capsys.readouterr().out.splitlines()[len(MISSES) :]
    assert rows[0][:12] == "ok    block "
    assert rows[-1].startswith("head  block 200 ")
    assert [row.split()[1] for row in rows if " round files " in row] == ["rounds", "records"]
    assert len([row for row in rows if " chain " in row]) == len(rows) - 3


def test_an_endpoint_gets_three_tries_and_no_miss_is_silent(capsys):
    """One handshake that fails must not make the whole check "not checked", and TST-14 allows no silent retry."""
    asked = []

    def connect(url: str) -> Link:
        asked.append(url)
        if url == "wss://one" and asked.count(url) < 3:
            raise OSError("no response during the handshake")
        return Link(CHAIN)

    assert state.read("testnet", NETWORK, connect) == READ
    assert asked == ["wss://one"] * 3 + ["wss://two"]
    assert capsys.readouterr().out.splitlines() == [
        f"no answer from wss://one, try {number} of 3: no response during the handshake" for number in (1, 2)
    ]


def test_no_endpoint_means_not_checked(tmp_path, monkeypatch, capsys):
    connect, _ = links(None, None)
    with pytest.raises(state.NotChecked, match="no endpoint answered"):
        state.read("testnet", NETWORK, connect)
    every = [*MISSES, *(miss.replace("one", "two") for miss in MISSES)]
    assert capsys.readouterr().out.splitlines() == every

    # The command says so and ends with 75, which no caller reads as a pass.
    (tmp_path / "networks.toml").write_text(
        '[testnet]\ngenesis = "0xaa"\nnetuid = 7\nendpoints = ["wss://one", "wss://two"]\n'
    )
    monkeypatch.setattr(state, "ROOT", tmp_path)
    monkeypatch.setattr(state, "connect", connect)
    assert state.run("testnet") == 75
    assert capsys.readouterr().out.splitlines() == [*every, "not checked: no endpoint answered"]


def test_a_reading_that_runs_out_of_time_has_named_its_misses(tmp_path, monkeypatch, capsys):
    """The bound ends the reading wherever it stands. What an endpoint did not answer before is printed by then."""
    asked = []

    def connect(url: str) -> Link:
        asked.append(url)
        if len(asked) == 3:
            state.out_of_time()  # what the alarm does when the time is over
        raise OSError("no route to host")

    (tmp_path / "networks.toml").write_text(
        '[testnet]\ngenesis = "0xaa"\nnetuid = 7\nendpoints = ["wss://one", "wss://two"]\n'
    )
    monkeypatch.setattr(state, "ROOT", tmp_path)
    monkeypatch.setattr(state, "connect", connect)
    assert state.run("testnet") == 75
    assert capsys.readouterr().out.splitlines() == [*MISSES[:2], "not checked: no answer within 180 seconds"]


def test_another_chain_is_refused():
    connect, _ = links(CHAIN, CHAIN | {("System", "BlockHash", 0): "0xbb"})
    with pytest.raises(SystemExit, match="wss://two is another chain"):
        state.read("testnet", NETWORK, connect)


def test_endpoints_that_differ_are_refused():
    connect, _ = links(CHAIN, CHAIN | {("SubtensorModule", "ValidatorPermit", 7): [True, True, False]})
    with pytest.raises(SystemExit, match="the endpoints differ"):
        state.read("testnet", NETWORK, connect)


@pytest.mark.parametrize(
    ("second", "refusal"),
    [
        ({("SubtensorModule", "ValidatorPermit", 7): [True, True, False]}, "the endpoints differ"),
        ({("System", "BlockHash", 0): "0xbb"}, "wss://two is another chain"),
    ],
)
def test_a_refused_answer_is_written_as_a_failed_reading(second, refusal, monkeypatch, tmp_path):
    """The pages must not go on with the last good state as if nothing had happened."""
    (tmp_path / "networks.toml").write_text(
        f'[testnet]\ngenesis = "{NETWORK["genesis"]}"\nnetuid = 7\nendpoints = {json.dumps(NETWORK["endpoints"])}\n'
    )
    (tmp_path / "state.toml").write_text(state.text({"testnet": READ}))
    monkeypatch.setattr(state, "ROOT", tmp_path)
    monkeypatch.setattr(state, "connect", links(CHAIN, CHAIN | second)[0])
    monkeypatch.setattr(state, "rounds", lambda name: {"rounds": 9, "records": 4})
    before = datetime.now(UTC).replace(microsecond=0)
    with pytest.raises(SystemExit, match=refusal):
        state.run("testnet", write=True)
    noted = tomllib.loads((tmp_path / "state.toml").read_text())["testnet"]
    assert before <= noted.pop("failed") <= datetime.now(UTC)
    assert noted == READ | {"rounds": 9, "records": 4}


OTHER = state.text({"mainnet": READ})


@pytest.mark.parametrize(
    ("before", "beside"),
    [
        pytest.param(None, {}, id="no file"),
        pytest.param("", {}, id="empty"),
        pytest.param("[testnet\nblock = ", {}, id="broken"),
        pytest.param(OTHER, {"mainnet": READ}, id="another network"),
        pytest.param(state.text({"testnet": READ}).split("weights =")[0], {}, id="cut off"),
    ],
)
def test_a_first_reading_that_fails_is_written_too(before, beside, monkeypatch, tmp_path):
    (tmp_path / "networks.toml").write_text('[testnet]\ngenesis = "0xaa"\nnetuid = 7\nendpoints = ["wss://one"]\n')
    if before is not None:
        (tmp_path / "state.toml").write_text(before)
    monkeypatch.setattr(state, "ROOT", tmp_path)
    monkeypatch.setattr(state, "connect", links(None, None)[0])
    monkeypatch.setattr(state, "rounds", lambda name: {"rounds": 9, "records": 4})
    assert state.run("testnet", write=True) == state.NOT_CHECKED
    tables = tomllib.loads((tmp_path / "state.toml").read_text())
    noted = tables.pop("testnet")
    assert isinstance(noted.pop("failed"), datetime) and noted == {"rounds": 9, "records": 4}
    assert tables == beside


def test_the_mark_of_a_failed_reading_is_no_fault_of_the_file(monkeypatch, tmp_path, capsys):
    """The chain cannot contradict it, and what stands beside it is compared all the same: 0, and not "not checked"."""
    (tmp_path / "networks.toml").write_text(
        f'[testnet]\ngenesis = "{NETWORK["genesis"]}"\nnetuid = 7\nendpoints = {json.dumps(NETWORK["endpoints"])}\n'
    )
    monkeypatch.setattr(state, "ROOT", tmp_path)
    monkeypatch.setattr(state, "connect", links(CHAIN, CHAIN)[0])
    monkeypatch.setattr(state, "rounds", lambda name: {key: READ[key] for key in state.LOCAL})
    marked = READ | {"failed": datetime(2026, 12, 25, tzinfo=UTC)}
    (tmp_path / "state.toml").write_text(state.text({"testnet": marked}))
    assert state.run("testnet") == 0
    said = capsys.readouterr().out
    assert "DIFF" not in said and "failed" in said
    (tmp_path / "state.toml").write_text(state.text({"testnet": marked | {"uids": 99}}))
    assert state.run("testnet") == 1, "a wrong value beside it is still found"
    assert [line.split()[1] for line in capsys.readouterr().out.splitlines() if line.startswith("DIFF")] == ["uids"]


def test_a_broken_file_is_no_check(monkeypatch, tmp_path, capsys):
    (tmp_path / "networks.toml").write_text('[testnet]\ngenesis = "0xaa"\nnetuid = 7\nendpoints = ["wss://one"]\n')
    (tmp_path / "state.toml").write_text("[testnet")
    monkeypatch.setattr(state, "ROOT", tmp_path)
    assert state.run("testnet") == 1
    assert "state.toml cannot be read" in capsys.readouterr().out
    assert (tmp_path / "state.toml").read_text() == "[testnet"


def test_weights_that_were_set_once_drift_only_when_there_are_newer_ones():
    once = READ | {"weights_block": min(state.SET_ONCE)}
    tomorrow = once | {"block": 9_000_000, "time": datetime(2026, 12, 25, 15, 49, 48, tzinfo=UTC)}
    assert state.differences(once, once, tomorrow) == ([], [])
    newer = tomorrow | {"weights_block": 8_999_999, "weights_time": tomorrow["time"]}
    assert state.differences(once, once, newer) == ([], ["weights_block", "weights_time"])


def test_the_file_holds_what_was_read():
    assert tomllib.loads(state.text({"testnet": READ, "mainnet": READ | {"uids": 9}})) == {
        "testnet": READ,
        "mainnet": READ | {"uids": 9},
    }


@pytest.mark.parametrize(
    ("stated", "then", "now", "wrong", "drifted"),
    [
        (READ, READ, READ, [], []),
        # The chain has gone on since the file was written. What the file says was true at its block.
        (
            READ | {"block": 199, "time": READ["time"].replace(hour=15, minute=49, second=36), "weights_block": 180},
            READ | {"block": 199, "time": READ["time"].replace(hour=15, minute=49, second=36), "weights_block": 180},
            READ,
            [],
            [],
        ),
        (READ | {"block": 201}, None, READ, ["block"], []),
        (READ | {"block": 99}, READ | {"block": 99}, READ, ["block"], []),
        (READ | {"hash": "0x" + "ff" * 32}, READ, READ, ["hash"], []),
        (READ | {"time": READ["time"].replace(hour=3)}, READ, READ, ["time"], []),
        (READ | {"weights_block": 191}, READ, READ, ["weights_block"], []),
        (READ | {"emission": 0}, READ, READ, ["emission"], []),
        (READ | {"uids": 4, "miners": 3}, READ, READ, ["uids", "miners"], []),
        (READ | {"coldkeys": ["cold-a", "cold-b", "cold-c"]}, READ, READ, ["coldkeys"], []),
        (READ | {"weights": [0, 0], "weights_block": 0}, READ, READ, ["weights", "weights_block"], []),
        (READ | {"rounds": 1}, READ, READ, ["rounds"], []),
        (READ, READ, READ | {"uids": 4, "miners": 3}, [], ["uids", "miners"]),
        (
            READ
            | {
                "time": datetime(2026, 12, 23, 16, 0, tzinfo=UTC),
                "weights_time": datetime(2026, 12, 23, 15, 0, tzinfo=UTC),
            },
            READ
            | {
                "time": datetime(2026, 12, 23, 16, 0, tzinfo=UTC),
                "weights_time": datetime(2026, 12, 23, 15, 0, tzinfo=UTC),
            },
            READ | {"weights_time": datetime(2026, 12, 23, 15, 0, tzinfo=UTC)},
            [],
            ["weights_block", "weights_time"],
        ),
        (
            READ | {"weights_time": datetime(2026, 12, 22, 15, 0, tzinfo=UTC)},
            READ | {"weights_time": datetime(2026, 12, 22, 15, 0, tzinfo=UTC)},
            READ | {"weights_time": datetime(2026, 12, 22, 15, 0, tzinfo=UTC)},
            [],
            [],
        ),
    ],
)
def test_a_file_that_the_chain_contradicts_is_found(stated, then, now, wrong, drifted):
    assert state.differences(stated, then, now) == (wrong, drifted)


def test_the_file_is_the_one_that_the_command_writes():
    stated = tomllib.loads((ROOT / "state.toml").read_text())
    assert (ROOT / "state.toml").read_text() == state.text(stated)
    assert stated.keys() <= tomllib.loads((ROOT / "networks.toml").read_text()).keys()
    assert all(list(table) == list(READ) for table in stated.values())


def test_the_round_files_are_counted_where_they_lie():
    """state.rounds() counts folders of this repository. An address in networks.toml means that they lie elsewhere."""
    networks = tomllib.loads((ROOT / "networks.toml").read_text())
    assert [name for name, network in networks.items() if "rounds" in network] == [], "read them from that address"


ACCOUNT_A = "5" + "A" * 47
ACCOUNT_B = "5" + "B" * 47
ZERO_HASH = "0" * 64


def _record_row(seq: int, round_no: int, domain: str, kind: str, entry: str, reason: str | None = None) -> dict:
    is_miner = kind in ("record", "gain")
    return {
        "bundle": ZERO_HASH if is_miner else None,
        "credit_ppm": 40_000 if is_miner else None,
        "decay_ppb": 977_159_968 if is_miner else None,
        "domain": domain,
        "entry": entry,
        "gain_ppm": 40_000 if is_miner else None,
        "hotkey": entry.split(":")[0] if kind != "start" else None,
        "kind": kind,
        "previous": ZERO_HASH if seq else None,
        "reason": reason,
        "round": round_no,
        "sequence": seq,
        "v": 1,
    }


def _write_round(
    folder: Path, round_no: int, rows: list[dict], network: str = "testnet", corrects: str | None = None
) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    raw_records = dump("records", rows)
    (folder / "records.json").write_bytes(raw_records)
    summary = {
        "corrects": corrects,
        "cutoff_block": 100 + round_no * 10,
        "cutoff_hash": ZERO_HASH,
        "files": {"records.json": digest("records", raw_records)},
        "netuid": 7,
        "network": network,
        "own": None,
        "plan_block": 105 + round_no * 10,
        "previous": ZERO_HASH if round_no else None,
        "previous_chain": None,
        "reason": None,
        "round": round_no,
        "rules": ZERO_HASH,
        "runner": None,
        "selection_block": 102 + round_no * 10,
        "selection_hash": ZERO_HASH,
        "spec": ZERO_HASH,
        "state": "published",
        "v": 1,
        "wasmtime": None,
    }
    raw_round = dump("round", summary)
    (folder / "round.json").write_bytes(raw_round)
    return digest("round", raw_round)


def test_rounds_and_standing_records_follow_corrections_and_record_kinds(tmp_path, monkeypatch):
    """start, gain, end and superseded corrections do not inflate distinct rounds or standing records."""
    monkeypatch.setattr(state, "ROOT", tmp_path)
    base = tmp_path / "rounds" / "testnet"
    entry_a, entry_b = f"{ACCOUNT_A}:100", f"{ACCOUNT_B}:200"
    entry_c, entry_d, entry_e = f"{ACCOUNT_A}:300", f"{ACCOUNT_B}:400", f"{ACCOUNT_A}:500"

    # Round 0: 3 start lines + 1 record in native.
    _write_round(
        base / "0",
        0,
        [
            _record_row(0, 0, "android", "start", "start:android"),
            _record_row(1, 0, "native", "start", "start:native"),
            _record_row(2, 0, "weights", "start", "start:weights"),
            _record_row(3, 0, "native", "record", entry_a),
        ],
    )
    # Round 1 original (later corrected): claimed records in both android and weights.
    h1 = _write_round(
        base / "1",
        1,
        [
            _record_row(4, 1, "android", "record", entry_b),
            _record_row(5, 1, "weights", "record", entry_d),
        ],
    )
    assert state.rounds("testnet") == {"rounds": 2, "records": 3}

    # Round 1 correction: supersedes folder "1"; only android got a record, weights did not.
    _write_round(base / "1-fix", 1, [_record_row(4, 1, "android", "record", entry_b)], corrects=h1)
    assert state.rounds("testnet") == {"rounds": 2, "records": 2}

    # Round 2: native holder beaten by entry_c, android holder leaves, weights gets entry_d.
    _write_round(
        base / "2",
        2,
        [
            _record_row(5, 2, "native", "end", entry_a, reason="R_BEATEN"),
            _record_row(6, 2, "native", "record", entry_c),
            _record_row(7, 2, "android", "end", entry_b, reason="R_LEFT"),
            _record_row(8, 2, "weights", "record", entry_d),
        ],
    )
    # Round 3: native holder grows its gain, weights fails re-test, android gets a new record entry_e.
    _write_round(
        base / "3",
        3,
        [
            _record_row(9, 3, "native", "gain", entry_c),
            _record_row(10, 3, "weights", "end", entry_d, reason="R_FAILED"),
            _record_row(11, 3, "android", "record", entry_e),
        ],
    )
    # 5 folders -> 4 distinct rounds; start=3, active-folder record=5, gain=1, end=3 -> standing records=2.
    assert state.rounds("testnet") == {"rounds": 4, "records": 2}


def test_write_refreshes_state_toml_in_a_temporary_repository(tmp_path, monkeypatch, capsys):
    """--write writes both chain values and counted rounds/records into state.toml."""
    connect, _ = links(CHAIN, CHAIN)
    monkeypatch.setattr(state, "ROOT", tmp_path)
    monkeypatch.setattr(state, "connect", connect)
    (tmp_path / "networks.toml").write_text(
        '[testnet]\ngenesis = "0xaa"\nnetuid = 7\nendpoints = ["wss://one", "wss://two"]\n'
    )
    _write_round(
        tmp_path / "rounds" / "testnet" / "0",
        0,
        [
            _record_row(0, 0, "native", "start", "start:native"),
            _record_row(1, 0, "native", "record", f"{ACCOUNT_A}:100"),
        ],
    )
    stale = READ | {"uids": 1, "miners": 0, "coldkeys": ["cold-a"]}
    (tmp_path / "state.toml").write_text(state.text({"testnet": stale}))

    # Without --write, mismatches return 1 and leave state.toml unchanged.
    assert state.run("testnet", write=False) == 1
    assert tomllib.loads((tmp_path / "state.toml").read_text())["testnet"] == stale
    capsys.readouterr()

    # With --write, state.toml is updated on disk and subsequent comparison returns 0.
    assert state.run("testnet", write=True) == 0
    expected = READ | {"rounds": 1, "records": 1}
    assert tomllib.loads((tmp_path / "state.toml").read_text())["testnet"] == expected
    capsys.readouterr()
    assert state.run("testnet", write=False) == 0

    # A reading that fails leaves its time, and only the next answer takes it away. The round files are read all the same.
    rounds = state.rounds
    monkeypatch.setattr(state, "connect", links(None, None)[0])
    monkeypatch.setattr(state, "rounds", lambda name: {"rounds": 9, "records": 4})
    before = datetime.now(UTC).replace(microsecond=0)
    assert state.run("testnet", write=True) == 75
    noted = tomllib.loads((tmp_path / "state.toml").read_text())["testnet"]
    assert before <= noted.pop("failed") <= datetime.now(UTC)
    assert noted == expected | {"rounds": 9, "records": 4}
    monkeypatch.setattr(state, "connect", connect)
    monkeypatch.setattr(state, "rounds", rounds)
    assert state.run("testnet", write=False) == 1
    assert state.run("testnet", write=True) == 0
    assert tomllib.loads((tmp_path / "state.toml").read_text())["testnet"] == expected


def test_malformed_or_incomplete_round_folders_give_a_clear_diagnostic(tmp_path, monkeypatch, capsys):
    connect, _ = links(CHAIN, CHAIN)
    monkeypatch.setattr(state, "ROOT", tmp_path)
    monkeypatch.setattr(state, "connect", connect)
    (tmp_path / "networks.toml").write_text(
        '[testnet]\ngenesis = "0xaa"\nnetuid = 7\nendpoints = ["wss://one", "wss://two"]\n'
    )
    base = tmp_path / "rounds" / "testnet"

    # 1. Incomplete folder missing round.json.
    (base / "0").mkdir(parents=True)
    with pytest.raises(ValueError, match=r"rounds/testnet/0: missing round\.json"):
        state.rounds("testnet")
    assert state.run("testnet") == 1
    assert "rounds/testnet/0: missing round.json" in capsys.readouterr().out

    # 2. Incomplete folder missing records.json.
    _write_round(base / "0", 0, [])
    (base / "0" / "records.json").unlink()
    with pytest.raises(ValueError, match=r"rounds/testnet/0: missing records\.json"):
        state.rounds("testnet")

    # 3. Tampered records.json whose hash contradicts round.json["files"]["records.json"].
    _write_round(base / "0", 0, [])
    (base / "0" / "records.json").write_bytes(dump("records", [_record_row(0, 0, "native", "start", "start:native")]))
    with pytest.raises(ValueError, match=r"rounds/testnet/0/records\.json: hash"):
        state.rounds("testnet")

    # 4. Duplicate publication for round 0 without corrects.
    _write_round(base / "0", 0, [])
    _write_round(base / "0-dup", 0, [_record_row(0, 0, "native", "start", "start:native")])
    with pytest.raises(ValueError, match=r"duplicate publication for round 0"):
        state.rounds("testnet")
    (base / "0-dup").joinpath("round.json").unlink()
    (base / "0-dup").joinpath("records.json").unlink()
    (base / "0-dup").rmdir()

    # 5. Dangling corrects hash.
    _write_round(base / "1", 1, [], corrects="f" * 64)
    with pytest.raises(ValueError, match=r"rounds/testnet/1/round\.json: unknown corrects"):
        state.rounds("testnet")
    (base / "1" / "round.json").unlink()
    (base / "1" / "records.json").unlink()
    (base / "1").rmdir()

    # 6. Invalid record state transition: gain without a standing record.
    _write_round(base / "0", 0, [_record_row(0, 0, "native", "gain", f"{ACCOUNT_A}:100")])
    with pytest.raises(ValueError, match=r"rounds/testnet/0/records\.json: .*native"):
        state.rounds("testnet")


def test_a_snapshot_before_registration_or_with_a_forged_time_fails(tmp_path, monkeypatch, capsys):
    """Regression for Blocker 1: block < registered (8,730,598 < 8,730,599) or a forged timestamp must fail."""
    live = CHAIN | {
        ("SubtensorModule", "NetworkRegisteredAt", 7): 8_730_599,
        ("SubtensorModule", "FirstEmissionBlockNumber", 7): 0,
    }
    connect, _ = links(live, live, final=(8_739_001, 8_739_001))
    monkeypatch.setattr(state, "ROOT", tmp_path)
    monkeypatch.setattr(state, "connect", connect)
    (tmp_path / "networks.toml").write_text(
        '[testnet]\ngenesis = "0xaa"\nnetuid = 7\nendpoints = ["wss://one", "wss://two"]\n'
    )

    # 1. Forged pre-registration block 8,730,598 while claiming registered = 8,730,599.
    forged_pre = READ | {"block": 8_730_598, "registered": 8_730_599, "emission": 0}
    (tmp_path / "state.toml").write_text(state.text({"testnet": forged_pre}))
    assert state.run("testnet") == 1
    out = capsys.readouterr().out
    assert "DIFF  block " in out and "DIFF  registered " in out

    # 2. Forged timestamp at a valid finalized block 8,735,109.
    valid_at_snap = state.read("testnet", NETWORK, connect) | {"block": 8_735_109}
    forged_time = valid_at_snap | {"time": datetime(2026, 12, 25, 23, 59, 59, tzinfo=UTC)}
    (tmp_path / "state.toml").write_text(state.text({"testnet": forged_time}))
    assert state.run("testnet") == 1
    assert "DIFF  time " in capsys.readouterr().out

    # 3. Honest historical snapshot at block 150 where weights started later at block 190 -> reported as DRIFT.
    connect_drift, _ = links(CHAIN, CHAIN, final=(201, 201))
    monkeypatch.setattr(state, "connect", connect_drift)
    at_150 = READ | {
        "block": 150,
        "hash": "0x" + "15" * 32,
        "time": datetime(2026, 12, 24, 15, 39, 48, tzinfo=UTC),
        "weights": [0, 0],
        "weights_block": 0,
        "weights_time": 0,
    }
    (tmp_path / "state.toml").write_text(state.text({"testnet": at_150}))
    assert state.run("testnet") == 0
    drift_out = capsys.readouterr().out
    assert "DIFF " not in drift_out
    assert "DRIFT weights " in drift_out and "entries have moved" in drift_out

    # 4. The file was true, but the weights that it calls fresh have stopped since: no page may say so any longer.
    made = datetime(2026, 12, 24, 15, 0, tzinfo=UTC)
    fresh = READ | {"block": 199, "time": made + timedelta(minutes=1), "weights_time": made}
    stopped = fresh | {"block": 9_000, "time": made + timedelta(days=2)}
    monkeypatch.setattr(state, "compare", lambda *_: (fresh, fresh, stopped))
    assert state.run("testnet") == 1
    assert "DRIFT weights_time " in capsys.readouterr().out


def test_the_kept_output_does_not_contradict_the_file():
    """The judging guide links to what the command printed for us. Every snapshot line matches the file at its block."""
    claims = tomllib.loads((ROOT / "claims.toml").read_text())["claim"]
    kept = (ROOT / next(claim["recorded"] for claim in claims if claim["id"] == "state")).read_text()
    rows = re.findall(r"^ok +(\w+) +file .*? (chain|round files) (.*)$", kept, re.MULTILINE)
    said = {key: value for key, _, value in rows}
    stated = tomllib.loads((ROOT / "state.toml").read_text())["testnet"]
    assert said.keys() == stated.keys(), "uv run deploy/claims.py --record state"
    # What is counted from files of this repository is not said to come from the chain.
    assert {key for key, source, _ in rows if source == "round files"} == set(state.LOCAL)
    assert said == {key: str(value) for key, value in stated.items()}, "uv run deploy/claims.py --record state"
    assert re.search(r"^head +block \d+ at .*: no drift$", kept, re.MULTILINE)


def test_a_void_round_counts_and_brings_no_record(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "ROOT", tmp_path)
    base = tmp_path / "rounds/testnet"
    _write_round(base / "0", 0, [_record_row(0, 0, "native", "record", f"{ACCOUNT_A}:100")])
    head = json.loads((base / "0/round.json").read_bytes()) | {"files": {}, "round": 1, "state": "void"}
    (base / "1").mkdir()
    (base / "1/round.json").write_bytes(dump("round", head | {"reason": "I_LIST"}))
    (base / "steps.jsonl").touch()
    (base / "public.json").touch()  # of deploy/public_tools.py
    assert state.rounds("testnet") == {"rounds": 2, "records": 1}
