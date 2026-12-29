"""INC-06: `nomon/audit.py` against the four recorded rounds, planted faults, a fake chain and recorded epochs."""

import ast
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from bittensor.sp_core import Keypair

from nomon import audit

ROOT = Path(__file__).resolve().parent.parent
ROUNDS = ROOT / "tests/rounds/localnet"
OWNER = json.loads((ROUNDS / "context.json").read_bytes())["rounds"][0]["owner"]
SIGNER = Keypair.create_from_uri("//Bob")
VALIDATOR, TEAM, OUTSIDE, STRANGER, COLD, OTHER = (
    Keypair.create_from_uri(f"//{name}").ss58_address for name in ("Bob", "Dave", "Eve", "Ferdie", "Cold", "Other")
)
ROWS = [[OUTSIDE, 600_000, "outside"], [TEAM, 300_000, "team"], [OWNER, 100_000, "burned"]]
BOOK = [
    {"kind": "record", "domain": "native", "entry": f"{hotkey}:1", "hotkey": hotkey, "reason": None}
    for hotkey in (OUTSIDE, TEAM)
]
NETWORK = {
    "genesis": "0xaa",
    "netuid": 7,
    "endpoints": ["a", "b"],
    "coldkeys": [{"address": COLD, "role": "owner"}],
    "validators": [{"hotkey": VALIDATOR}],
    "miners": [{"hotkey": TEAM, "kind": "reference"}],
}
READ, EPOCH = 5_300, 5_400  # the blocks where the weights were read back, and of the only epoch after it
KEYS = [OWNER, VALIDATOR, TEAM, OUTSIDE, STRANGER]
POTS = [901, 100]


def test_audit_shares_no_code_with_the_publisher():
    used = set()
    for node in ast.walk(ast.parse((ROOT / "nomon/audit.py").read_text())):
        if isinstance(node, ast.ImportFrom):
            used.add(node.module or "")
        elif isinstance(node, ast.Import):
            used.update(alias.name for alias in node.names)
    assert not {name for name in used if name.split(".")[0] in ("nomon", "spec", "deploy", "tests")}
    assert {name for name in used if name.startswith("research")} == {"research.money.fixed", "research.money.payout"}


@pytest.mark.parametrize("number", range(4))
def test_recorded_rounds_are_whole_and_the_gone_chain_is_said(number):
    answer = audit.audit(ROUNDS, number, {})
    assert (answer["shares"], answer["faults"]) == ("ok", [])
    assert answer["open"] == ["weights", "amounts"]
    assert "local chain, which is gone" in audit.show(answer)


def _sign(folder: Path, files: dict, **other) -> str:
    """Put other files into a round and sign it anew, as a publisher with a fault would. Returns its hash."""
    head = json.loads((folder / "round.json").read_bytes()) | other
    for name, value in files.items():
        data = json.dumps(value).encode()
        (folder / f"{name}.json").write_bytes(data)
        head["files"][f"{name}.json"] = audit._hash(name, data)
    raw = json.dumps(head).encode()
    (folder / "round.json").write_bytes(raw)
    (folder / "round.sig").write_text(SIGNER.sign(bytes.fromhex(own := audit._hash("round", raw))).hex())
    return own


@pytest.fixture
def planted(tmp_path):
    """The recorded rounds, the last one with two miners who are paid. The test may put a fault into its files."""

    def make(rows=None, book=BOOK, mechanisms=(0, 1), genesis="0xaa", reading=True):
        base = tmp_path / "localnet"
        shutil.copytree(ROUNDS, base)
        context = json.loads((base / "context.json").read_bytes())
        context |= {"validators": [VALIDATOR], "team": [TEAM], "genesis": genesis}
        (base / "context.json").write_text(json.dumps(context))
        last = None
        for number in range(3):
            last = _sign(base / str(number), {}, previous=last)
        block = json.loads((base / "3/round.json").read_bytes())["plan_block"]
        plans = [{"mechanism": m, "block": block, "round": 3, "rows": rows or ROWS} for m in mechanisms]
        _sign(base / "3", {"weights": plans, "records": book}, previous=last)
        if reading:
            rows = [
                {"block": READ, "mechanism": m, "hotkey": hotkey, "returned": weight, "planned": 0, "uid": 0}
                for m in (0, 1)
                for hotkey, weight in ((OUTSIDE, 65_535), (TEAM, 32_768), (OWNER, 10_923))
            ]
            (base / "3/chain.json").write_text(json.dumps(rows))
        return base

    return make


def test_a_paid_round_passes(planted):
    answer = audit.audit(planted(), 3, {})
    assert (answer["shares"], answer["faults"]) == ("ok", [])


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (
            {"rows": [[OUTSIDE, 500_000, "outside"], [STRANGER, 100_000, "outside"], *ROWS[1:]]},
            "not in the record book",
        ),
        ({"rows": [[OUTSIDE, 599_999, "outside"], *ROWS[1:]]}, "paid plus burned is 999,999 of 1,000,000"),
        ({"rows": [ROWS[0], [TEAM, 300_000, "outside"], ROWS[2]]}, "is labelled outside and is team"),
        ({"rows": [*ROWS[:2], [OWNER, 100_000, "team"]]}, "is labelled team and is burned"),
        ({"rows": [[OUTSIDE, 300_000, "outside"], [OUTSIDE, 300_000, "outside"], *ROWS[1:]]}, "stands there twice"),
        ({"mechanisms": (0,)}, "plans for the mechanisms [0]"),
        (
            {"book": [*BOOK, BOOK[0] | {"kind": "end", "reason": "R_WITHDRAWN"}]},
            f"{OUTSIDE} is paid and not in the record book",
        ),
    ],
    ids=["recipient", "unit", "label", "owner-label", "twice", "mechanism", "ended"],
)
def test_planted_fault_in_the_plans_is_named(planted, change, said):
    answer = audit.audit(planted(**change), 3, {})
    assert answer["shares"] == "wrong"
    assert any(said in fault for fault in answer["faults"]), answer["faults"]


def test_beaten_record_is_still_paid(planted):
    book = [*BOOK, BOOK[0] | {"kind": "end", "reason": "R_BEATEN"}]
    assert audit.audit(planted(book=book), 3, {})["faults"] == []


def test_changed_file_or_signature_is_a_fault(planted):
    base = planted()
    data = (base / "3/weights.json").read_bytes()
    (base / "3/weights.json").write_bytes(data.replace(b"600000", b"600001"))
    with pytest.raises(audit.Fault, match="weights.json is not the file that was signed"):
        audit.audit(base, 3, {})
    (base / "3/weights.json").write_bytes(data)
    (base / "3/round.sig").write_text("00" * 64)
    with pytest.raises(audit.Fault, match="not signed"):
        audit.audit(base, 3, {})


class Chain:
    """One endpoint with the state that the audit asks for. `state` replaces single items."""

    finalized_block = 5_500

    def __init__(self, **state):
        self.state: dict[str, Any] = {
            "BlockHash": "0xaa",
            "FirstEmissionBlockNumber": 100,
            "SubnetOwnerHotkey": OWNER,
            "SubnetOwner": COLD,
            "SubnetworkN": len(KEYS),
            "LastRuntimeUpgrade": {"spec_version": audit.FORMULA},
            "SubnetAlphaIn": 0,
            "SubnetAlphaOut": 0,
            "BalancerAlphaReservoir": 0,
            "SubnetEmissionWeights": [],
            "SubnetGammaEmission": [],
            "PendingServerEmission": 0,
            "MechanismCountCurrent": 2,
            "RecycleOrBurn": "Burn",
            "weights": [[3, 65_535], [2, 32_768], [0, 10_923]],
            "amounts": [[91, 0, 270, 540, 0], [10, 0, 30, 60, 0]],
        } | state

    def query(self, item, params=(), block=0):
        name = item[1]
        if name == "LastEpochBlock":
            return EPOCH if block >= EPOCH else EPOCH - 360
        if name == "MechanismEmissionSplit":
            return [58_982, 6_553]
        if name == "Weights":
            return self.state["weights"]
        if name == "Events":
            return [
                {
                    "module_id": audit.PALLET,
                    "event_id": "IncentiveAlphaEmittedToMiners",
                    "attributes": {"netuid": 7 + audit.STRIDE * m, "emissions": amounts},
                }
                for m, amounts in enumerate(self.state["amounts"])
            ]
        return self.state[name]

    def query_batch(self, item, keys, block=None):
        if item[1] == "Keys":
            return [KEYS[uid] for _, uid in keys]
        return [COLD if hotkey == OWNER else OTHER for [hotkey] in keys]


@pytest.fixture
def asked(planted, monkeypatch):
    """The audit of the paid round against a chain with this state. The pots are fixed: `research/money` has its own
    tests, and `test_pots_match_a_recorded_epoch` runs it on recorded state."""
    monkeypatch.setattr(audit, "split_mechanisms", lambda *_: POTS)

    def ask(plan=None, **state):
        base = planted(**(plan or {}))
        return audit.audit(base, 3, {"localnet": NETWORK}, connect=lambda _: Chain(**state))

    return ask


def test_every_unit_of_an_epoch_is_paid_or_burned(asked):
    answer = asked()
    assert (answer["faults"], answer["open"]) == ([], [])
    assert (answer["shares"], answer["weights"], answer["amounts"]) == ("ok", "ok", "ok, 1 epochs")
    assert answer["epochs"] == [
        {"block": EPOCH, "mechanism": 0, "pot": 901, "outside": 540, "team": 270, "burned": 91},
        {"block": EPOCH, "mechanism": 1, "pot": 100, "outside": 60, "team": 30, "burned": 10},
    ]


@pytest.mark.parametrize(
    ("state", "said"),
    [
        ({"amounts": [[91, 0, 269, 540, 0], [10, 0, 30, 60, 0]]}, "mechanism 0: paid plus burned is 900 of 901"),
        ({"amounts": [[91, 0, 270, 540, 0]]}, "mechanism 1: paid plus burned is 0 of 100"),
        ({"amounts": [[91, 0, 270, 539, 1], [10, 0, 30, 60, 0]]}, f"{STRANGER} got 1 and is not in the record book"),
        ({"RecycleOrBurn": "Recycle"}, "it is not burned"),
        ({"weights": [[3, 65_535], [2, 32_768]]}, f"{OWNER} has 0 on chain and 10,922 in the plan"),
        ({"SubnetOwnerHotkey": OTHER}, "another owner than the chain"),
    ],
    ids=["unit", "mechanism", "recipient", "recycled", "weights", "owner"],
)
def test_planted_fault_on_the_chain_is_named(asked, state, said):
    assert any(said in fault for fault in asked(**state)["faults"])


def test_no_emission_is_said_and_is_no_fault(asked):
    answer = asked(FirstEmissionBlockNumber=None)
    assert (answer["faults"], answer["open"], answer["epochs"]) == ([], [], [])
    assert answer["amounts"] == "no emission: the start call of subnet 7 is not on chain at 5500"


def test_what_could_not_be_checked_is_open(asked):
    answer = asked({"reading": False})
    assert answer["open"] == ["weights", "amounts"]


def test_unknown_runtime_leaves_the_amounts_open(asked):
    answer = asked(LastRuntimeUpgrade={"spec_version": audit.FORMULA + 1})
    assert (answer["weights"], answer["open"]) == ("ok", ["amounts"])


def test_another_chain_is_refused(planted):
    with pytest.raises(audit.Fault, match="context.json names another chain"):
        audit.audit(planted(genesis="0xbb"), 3, {"localnet": NETWORK})


def test_pots_match_a_recorded_epoch():
    """Testnet subnet 611 at block 8,733,264: its state one block before, and the sums that the chain gave out."""
    state = {
        "SubnetAlphaIn": 157_974_472_767,
        "SubnetAlphaOut": 297_398_326_691_115,
        "SubnetEmissionWeights": [
            0,
            0,
            3_320_329_489_486_196_244,
            7_563_207_292_111_677_685,
            7_563_207_292_111_677_686,
        ],
        "PendingServerEmission": 147_190_821_751,
    }
    reader = audit.Reader(NETWORK, connect=lambda _: Chain(**state))
    recorded = json.loads((ROOT / "research/money/epochs-611.json").read_bytes())["epochs"][0]["observed"]["server"]
    assert audit.read_epoch(reader, EPOCH)["pots"] == [sum(amounts) for amounts in recorded]


def test_a_round_is_held_against_the_rounds_that_its_weights_were_made_from(planted):
    """A correction counts for the rounds that build on it. What was paid before it stays judged by the old line."""
    base = planted(book=[])
    old = _sign(base / "2", {"records": BOOK})
    shutil.copytree(base / "2", base / f"2-{old[:8]}")
    new = _sign(base / f"2-{old[:8]}", {"records": []}, corrects=old)
    for previous, said in ((old, "ok"), (new, "wrong")):
        own = _sign(base / "3", {}, previous=previous)
        assert audit.audit(base, 3, {})["shares"] == said
    shutil.copytree(base / "3", base / f"3-{own[:8]}")
    _sign(base / f"3-{own[:8]}", {}, corrects=own, previous=old)
    assert audit.audit(base, 3, {})["hash"] == own, "the corrected plan was never sent"
    shutil.rmtree(base / f"2-{old[:8]}")
    with pytest.raises(audit.Fault, match="round 3 was made from a round that is not here"):
        audit.audit(base, 3, {})


def test_answers_are_kept_and_asked_again_until_the_next_reading(planted, monkeypatch):
    monkeypatch.setattr(audit, "split_mechanisms", lambda *_: POTS)
    base, networks = planted(), {"localnet": NETWORK}
    for number in range(3):
        shutil.rmtree(base / str(number))
    _sign(base / "3", {}, previous=None)

    def ask():
        return [a["round"] for a in audit.write_all(base, networks, connect=lambda _: Chain())]

    assert ask() == [3]
    kept = json.loads((base / "audit/3.json").read_bytes())
    assert (kept["final"], kept["faults"], len(kept["epochs"])) == (0, [], 2)
    assert ask() == [3], "epochs can still follow"
    monkeypatch.setattr(audit, "_next_reading", lambda *_: 5_450)
    assert ask() == [3]
    assert ask() == [], "the next round has its weights on chain, so nothing follows"


def test_without_a_round_nothing_is_checked_and_that_is_no_pass(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["audit", str(tmp_path / "testnet"), "--write"])
    assert audit.main() == audit.NOT_CHECKED
    assert "no round is out, so nothing was checked" in capsys.readouterr().out
