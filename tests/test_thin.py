"""The thin line from a recorded Debian candidate to finalized weights, and a publisher killed at every step."""

from __future__ import annotations

import hashlib
import json
import multiprocessing
import os
import shutil
import signal
import sqlite3
from contextlib import closing
from functools import partial
from importlib import import_module
from itertools import count
from pathlib import Path
from tomllib import loads as parse_toml
from types import SimpleNamespace
from typing import Any

import bittensor as bt
import pytest
from bittensor.sp_core import Keypair

from nomon import cli
from nomon.chain import Chain
from nomon.outbox import Outbox
from nomon.publisher import Publisher, encrypt_commit
from spec.codes import Refused
from spec.formats import digest, dump, load, rules_hash, spec_hash, tagged, write_text
from spec.params import PPM
from spec.params import load as parameters
from spec.rewards import credit
from spec.weights import U16_MAX, chain_upscale_u16, plans, to_u16
from tests.test_chain import GONE, NETWORK, NOW, Link
from tests.test_score import bundle_of
from tests.test_state import Link as ChainTable

ROOT = Path(__file__).resolve().parent.parent
RUNNER_DIR = ROOT / "runner"
RELEASE_RUNNER = RUNNER_DIR / "target/release/nomon-runner"
DEBUG_RUNNER = RUNNER_DIR / "target/debug/nomon-runner"
WEIGHTS_CODEC = ROOT / "codecs/start/weights"
PAIR = [ROOT / f"tests/recorded/debian/librust-getch-dev_0.3.1-{n}_arm64.deb" for n in ("1+b2", "2")]
P = parameters("testnet")

OWNER_KP = Keypair.create_from_uri("//Owner")
VAL_KP = Keypair.create_from_uri("//Validator")
MINER_KP = Keypair.create_from_uri("//Miner")
OTHER_KP = Keypair.create_from_uri("//Other")
OWNER = OWNER_KP.ss58_address
VALIDATOR = VAL_KP.ss58_address
MINER = MINER_KP.ss58_address
OTHER = OTHER_KP.ss58_address

VAL_WALLET = SimpleNamespace(
    hotkey=VAL_KP,
    hotkeypub=Keypair(ss58_address=VALIDATOR),
)
ONE = NETWORK | {
    "endpoints": ["a"],
    "first_cutoff": 900,
    "owner": GONE,
    "coldkeys": [{"address": GONE, "role": "owner"}],
    "validators": [{"hotkey": VALIDATOR}],
    "miners": [{"hotkey": MINER}],
}

needs_runner = pytest.mark.skipif(
    not RUNNER_DIR.is_dir()
    or (not RELEASE_RUNNER.exists() and not DEBUG_RUNNER.exists() and "NOMON_PINNED" not in os.environ),
    reason="runner/ is not built in this checkout",
)


class WeightLink(Link):
    """The same finalized chain with two mechanisms and both forms of weight submission."""

    def __init__(self, *, commit_reveal: bool = False):
        super().__init__()
        self.netuid = ONE["netuid"]
        self.fork = 100_000
        self.keys = [OWNER, VALIDATOR, MINER, OTHER]
        self.owner_hotkey = OWNER
        self.permits = [True, True, False, False]
        self.version_key = 1
        self.rate_limit = 100
        self.min_allowed = 1
        self.max_limit = U16_MAX
        self.commit_reveal = commit_reveal
        self.tempo = 20
        self.reveal_period = 1
        self.rows.clear()
        self.last_update: dict[int, list[int]] = {0: [0, 0, 0, 0], 1: [0, 0, 0, 0]}
        self.former: dict[int, list[int]] = {0: [0] * 4, 1: [0] * 4}  # what stood there before the newest update
        self.weights: dict[int, dict[int, list[tuple[int, int]]]] = {0: {}, 1: {}}
        # {mechid: {epoch: [(hotkey, commit_block, ciphertext_hex, reveal_round, uids, vals, vkey)]}}
        self.timelocked: dict[int, dict[int, list[tuple]]] = {0: {}, 1: {}}
        self.plaintexts: dict[bytes, tuple] = {}
        self.reveals: list[tuple[int, int, str]] = []
        self.calls: list[tuple[str, int, int]] = []  # (call_function, mechid_or_-1, period)
        self.lands_by_mech: dict[int, bool] = {}
        self.answer_by_mech: dict[int, Any] = {}
        self.tamper_return: dict[int, list[tuple[int, int]]] = {}
        self.drop_reveal: set[int] = set()

    def _epoch_of(self, block: int) -> int:
        return block // self.tempo

    def _mech_of(self, storage_index: int) -> int:
        mechid, rem = divmod(storage_index, bt.settings.GLOBAL_MAX_SUBNET_COUNT)
        assert rem == self.netuid
        return mechid

    def advance_to(self, target: int) -> None:
        while self.finalized_block < target:
            prev_epoch = self._epoch_of(self.finalized_block)
            self.finalized_block += 1
            cur_epoch = self._epoch_of(self.finalized_block)
            if cur_epoch > prev_epoch:
                self._reveal_epoch(cur_epoch)

    def _reveal_epoch(self, cur_epoch: int) -> None:
        due = cur_epoch - self.reveal_period
        for mechid in (0, 1):
            for old_ep in [ep for ep in self.timelocked[mechid] if ep < due]:
                del self.timelocked[mechid][old_ep]
            entries = self.timelocked[mechid].pop(due, [])
            if mechid in self.drop_reveal:
                continue
            for hk, _cblock, _ct_hex, _rround, uids, vals, vkey in entries:
                if hk not in self.keys:
                    continue
                uid = self.keys.index(hk)
                if self.version_key and vkey < self.version_key:
                    continue
                if not (self.permits[uid] or hk == self.owner_hotkey or uids == [uid]):
                    continue
                upscaled = chain_upscale_u16(vals)
                row = self.tamper_return.get(mechid, list(zip(uids, upscaled, strict=True)))
                self.weights[mechid][uid] = row
                index = self.netuid + mechid * bt.settings.GLOBAL_MAX_SUBNET_COUNT
                self.reveals.append((self.finalized_block, index, hk))

    def query(self, item, params=None, block=None):
        block = self.block if block is None else block
        if item == ("System", "Events"):
            return [
                {"module_id": "SubtensorModule", "event_id": "TimelockedWeightsRevealed", "attributes": [index, hk]}
                for at, index, hk in self.reveals
                if at == block
            ]
        if item[0] != "SubtensorModule" or item[1] == "SubnetworkN":
            return super().query(item, params, block)
        assert block <= self.block
        if item[1] == "CommitRevealWeightsVersion":
            assert not params
            return 4
        assert params
        if item[1] == "LastUpdate":
            lu, former = (seen[self._mech_of(params[0])] for seen in (self.last_update, self.former))
            shown = [at if at <= block else old for at, old in zip(lu, former, strict=True)]
            return shown + [0] * max(0, len(self.keys) - len(lu))
        if item[1] == "Weights":
            mechid, uid = self._mech_of(params[0]), params[1]
            if uid < len(self.last_update[mechid]) and self.last_update[mechid][uid] > block:
                return []
            return self.weights[mechid].get(uid, [])
        assert params == [self.netuid]
        return {
            "SubnetOwnerHotkey": self.owner_hotkey,
            "WeightsVersionKey": self.version_key,
            "WeightsSetRateLimit": self.rate_limit,
            "ActivityCutoff": 500,
            "CommitRevealWeightsEnabled": self.commit_reveal,
            "MinAllowedWeights": self.min_allowed,
            "MaxWeightsLimit": self.max_limit,
            "ValidatorPermit": self.permits[: len(self.keys)],
            "Tempo": self.tempo,
            "RevealPeriodEpochs": self.reveal_period,
            "LastEpochBlock": self._epoch_of(block) * self.tempo,
            "PendingEpochAt": 0,
            "SubnetEpochIndex": self._epoch_of(block),
            "BlocksSinceLastStep": block % self.tempo,
        }[item[1]]

    def query_map(self, item, params, block):
        if item == ("Commitments", "CommitmentOf"):
            return super().query_map(item, params, block)
        assert item == ("SubtensorModule", "TimelockedWeightCommits")
        return [
            (ep, [(hk, cb, "0x" + ct, rr) for hk, cb, ct, rr, *_ in entries if cb <= block])
            for ep, entries in sorted(self.timelocked[self._mech_of(params[0])].items())
        ]

    def prepare_call(self, call, address, period):
        era = {"period": period, "current": self.finalized_block}
        payload = f"{call.function}:{address}:{self.finalized_block}".encode()
        return SimpleNamespace(call=call, address=address, era=era, payload=payload)

    def submit_signature(self, unsigned, signature):
        kp = Keypair(ss58_address=unsigned.address)
        assert kp.verify(unsigned.payload, signature)
        fn = unsigned.call.function
        mechid = int(unsigned.call.params.get("mecid", -1))
        ans = self.answer_by_mech.get(mechid, self.answer)
        if isinstance(ans, SimpleNamespace) and not ans.success and not ans.data.get("submission_outcome_unknown"):
            self.calls.append((fn, mechid, unsigned.era["period"]))
            return ans
        self.broadcast(unsigned)
        if isinstance(ans, Exception):
            raise ans
        if ans is not None:
            return ans
        self.advance_to(self.finalized_block + 3)
        block_hash = f"0x{self.finalized_block:064x}"
        return SimpleNamespace(
            success=True,
            message="Success",
            block_hash=block_hash,
            extrinsic_id=f"{self.finalized_block}-1",
            data={"extrinsic_hash": "0x" + hashlib.blake2b(bytes(signature), digest_size=32).hexdigest()},
        )

    def broadcast(self, unsigned):
        fn = unsigned.call.function
        params = unsigned.call.params
        mechid = int(params.get("mecid", -1))
        self.calls.append((fn, mechid, unsigned.era["period"]))
        lands = self.lands_by_mech.get(mechid, self.lands)
        if not lands:
            return
        at_block = self.finalized_block + 3
        if fn == "set_commitment":
            super().broadcast(unsigned)
        elif fn == "set_mechanism_weights":
            uid = self.keys.index(unsigned.address)
            uids, vals, vkey = list(params["dests"]), list(params["weights"]), int(params["version_key"])
            assert self.version_key == 0 or vkey >= self.version_key
            upscaled = chain_upscale_u16(vals)
            row = self.tamper_return.get(mechid, list(zip(uids, upscaled, strict=True)))
            self.weights[mechid][uid] = row
            self._ensure_lu(mechid, uid, at_block)
        elif fn == "commit_timelocked_mechanism_weights":
            uid = self.keys.index(unsigned.address)
            commit_bytes = bytes(params["commit"])
            rround = int(params["reveal_round"])
            assert int(params["commit_reveal_version"]) == 4
            uids, vals, vkey = self.plaintexts[commit_bytes]
            ep = self._epoch_of(at_block)
            self.timelocked[mechid].setdefault(ep, []).append(
                (unsigned.address, at_block, commit_bytes.hex(), rround, uids, vals, vkey)
            )
            self._ensure_lu(mechid, uid, at_block)
        else:
            raise AssertionError(f"unknown call {fn}")

    def _ensure_lu(self, mechid: int, uid: int, block: int) -> None:
        while len(self.last_update[mechid]) <= uid:
            self.last_update[mechid].append(0)
        self.former[mechid] = list(self.last_update[mechid])
        self.last_update[mechid][uid] = block

    def encrypt(self, **kwargs: Any) -> tuple[bytes, int]:
        ciphertext, reveal_round = encrypt_commit(**kwargs)
        self.plaintexts[ciphertext] = (kwargs["uids"], kwargs["weights"], kwargs["version_key"])
        return ciphertext, reveal_round


def make_chain(link: WeightLink) -> Chain:
    return Chain(
        ONE,
        lambda _: link,
        lambda: NOW + (link.finalized_block - 1_000) * 12,
        lambda _: link.advance_to(link.finalized_block + 1),
    )


def burn_plans(round_: int = 0, block: int = 1_000, version_key: int = 1) -> list[dict]:
    vec = {OWNER: PPM}
    return plans((vec, vec), OWNER, [], round_=round_, block=block, version_key=version_key)


# --- Outbox receipt signing & coexistence ---


def test_outbox_signs_receipt_digest_and_never_raw_caller_bytes(tmp_path):
    link = WeightLink()
    box = Outbox(tmp_path / "outbox.db", make_chain(link), VAL_WALLET)
    data = b'{"v":1}'
    sig = box.sign(data, "receipt")
    assert len(sig) == 128
    assert VAL_WALLET.hotkeypub.verify(bytes.fromhex(digest("receipt", data)), bytes.fromhex(sig))
    assert not VAL_WALLET.hotkeypub.verify(bytes.fromhex(digest("round", data)), bytes.fromhex(sig))
    assert box.sign(data, "receipt") == sig
    with pytest.raises(ValueError, match="cannot sign"):
        box.sign(data, "extrinsic")


# --- Publisher unit & fault tests ---


@pytest.mark.parametrize("commit_reveal", [False, True])
def test_publisher_sends_and_confirms_both_mechanisms_independently(tmp_path, monkeypatch, commit_reveal):
    link = WeightLink(commit_reveal=commit_reveal)
    if commit_reveal:
        monkeypatch.setattr("nomon.publisher.encrypt_commit", link.encrypt)

    pub = Publisher(tmp_path / "outbox.db", make_chain(link), VAL_WALLET)
    two_plans = plans(
        ({OWNER: 600_000, MINER: 400_000}, {OWNER: 800_000, OTHER: 200_000}),
        OWNER,
        [],
        round_=0,
        block=1_000,
        version_key=1,
    )

    # Mechanism 0 fails on first transport attempt (lands=False, OSError), while mechanism 1 succeeds right away.
    link.lands_by_mech[0] = False
    link.answer_by_mech[0] = OSError("socket closed")
    with pytest.raises(Refused, match="I_CHAIN"):
        pub.send_weights(two_plans[0], OWNER)

    rows_1 = pub.send_weights(two_plans[1], OWNER)
    assert [(r["mechanism"], r["uid"], r["returned"]) for r in rows_1] == [
        (1, 0, U16_MAX),
        (1, 3, to_u16({OWNER: 800_000, OTHER: 200_000}, link.keys, OWNER)[3]),
    ]

    # Now mechanism 0 recovers cleanly on retry without resending mechanism 1.
    link.lands_by_mech.pop(0)
    link.answer_by_mech.pop(0)
    rows_0 = pub.send_weights(two_plans[0], OWNER)
    assert [(r["mechanism"], r["uid"], r["returned"]) for r in rows_0] == [
        (0, 0, U16_MAX),
        (0, 2, to_u16({OWNER: 600_000, MINER: 400_000}, link.keys, OWNER)[2]),
    ]
    all_rows = pub.chain_rows(0)
    assert load("chain", dump("chain", all_rows), 65_536) == rows_0 + rows_1


def test_a_changed_reveal_period_uses_the_new_epoch(tmp_path, monkeypatch):
    link = WeightLink(commit_reveal=True)
    monkeypatch.setattr("nomon.publisher.encrypt_commit", link.encrypt)
    pub = Publisher(tmp_path / "outbox.db", make_chain(link), VAL_WALLET)
    plan = burn_plans()[0]
    link.reveal_period = 3
    assert pub.send_weights(plan, OWNER, wait_reveal=False) == []
    assert pub.metadata(0, 0)["attempt"]["reveal_period"] == 3
    reveal = 1_000 + 3 * link.tempo
    link.advance_to(reveal - 1)
    assert pub.send_weights(plan, OWNER, wait_reveal=False) == []
    assert not link.reveals and not pub.chain_rows(0)
    link.advance_to(reveal)
    rows = pub.send_weights(plan, OWNER, wait_reveal=False)
    assert pub.metadata(0, 0)["reveal_block"] == reveal
    assert [(r["uid"], r["returned"]) for r in rows] == [(0, U16_MAX)]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("WeightsVersionKey", None),
        ("MaxWeightsLimit", None),
        ("CommitRevealWeightsEnabled", None),
        ("CommitRevealWeightsVersion", 5),
        ("WeightsSetRateLimit", None),
        ("RevealPeriodEpochs", None),
    ],
)
def test_an_incomplete_or_unsupported_weight_configuration_stops_before_signing(tmp_path, monkeypatch, key, value):
    link = WeightLink(commit_reveal=True)
    query = link.query
    monkeypatch.setattr(link, "query", lambda item, *a, **kw: value if item[1] == key else query(item, *a, **kw))
    pub = Publisher(tmp_path / "outbox.db", make_chain(link), VAL_WALLET)
    with pytest.raises(Refused, match=key):
        pub.dry_run(burn_plans()[0], OWNER)
    with pytest.raises(Refused, match=key):
        pub.send_weights(burn_plans()[0], OWNER)
    assert not link.calls


@pytest.mark.parametrize("missing", [0, 1])
def test_an_unchanged_old_vector_does_not_prove_a_reveal(tmp_path, monkeypatch, missing):
    link = WeightLink(commit_reveal=True)
    monkeypatch.setattr("nomon.publisher.encrypt_commit", link.encrypt)
    link.weights[missing][1] = [(0, U16_MAX)]
    link.drop_reveal.add(missing)
    pub = Publisher(tmp_path / "outbox.db", make_chain(link), VAL_WALLET)
    for _ in range(2):
        with pytest.raises(Refused, match="W_UNCONFIRMED"):
            pub.publish(burn_plans(), OWNER)
        assert [r["mechanism"] for r in pub.chain_rows(0)] == [1 - missing]
        assert not pub.chain_rows(0, missing)
        failed = pub.metadata(0, missing)
        assert failed["state"] == "failed" and failed["block"] == failed["commit_block"]
        assert len(link.calls) == 2


def test_pending_seal_blocks_a_new_round_only_on_its_own_mechanism(tmp_path, monkeypatch):
    link = WeightLink(commit_reveal=True)
    monkeypatch.setattr("nomon.publisher.encrypt_commit", link.encrypt)
    link.rate_limit = 0
    pub = Publisher(tmp_path / "outbox.db", make_chain(link), VAL_WALLET)
    pub.send_weights(burn_plans()[0], OWNER, wait_reveal=False)
    newer = burn_plans(round_=1)
    with pytest.raises(Refused, match="W_UNCONFIRMED"):
        pub.send_weights(newer[0], OWNER, wait_reveal=False)
    pub.send_weights(newer[1], OWNER)
    assert pub.send_weights(newer[0], OWNER)
    assert pub.metadata(0, 0)["state"] == "confirmed"
    assert [mech for _, mech, _ in link.calls] == [0, 1, 0]
    assert pub.send_weights(burn_plans(round_=2)[0], OWNER, wait_reveal=False) == []
    head = link.finalized_block
    assert pub.send_weights(burn_plans()[0], OWNER) == pub.chain_rows(0, 0)
    assert link.finalized_block == head
    assert pub.metadata(2, 0)["state"] == "committed"


@pytest.mark.parametrize("validator_moves", [False, True])
def test_expired_unsent_plan_can_follow_new_registrations(tmp_path, monkeypatch, validator_moves):
    link = WeightLink()
    pub = Publisher(tmp_path / "outbox.db", make_chain(link), VAL_WALLET)
    value = plans(({OWNER: 700_000, MINER: 300_000}, {OWNER: PPM}), OWNER, [], 0, 1_000, 1)[0]

    def stop(*args):
        raise SystemExit

    with monkeypatch.context() as m:
        m.setattr(link, "submit_signature", stop)
        with pytest.raises(SystemExit):
            pub.send_weights(value, OWNER)
    link.advance_to(1_020)
    link.keys[2] = Keypair.create_from_uri("//Replacement").ss58_address
    if validator_moves:
        link.keys[3], link.keys[1] = link.keys[1], link.keys[3]
        link.permits[3], link.permits[1] = True, False
    rows = pub.send_weights(value, OWNER)
    assert [(r["uid"], r["hotkey"]) for r in rows] == [(0, OWNER)]
    assert pub.metadata(0, 0)["attempt"]["validator_uid"] == (3 if validator_moves else 1)
    assert len(link.calls) == 1


def test_publisher_resolves_uids_at_finalized_block_before_every_send_and_retry(tmp_path):
    """REC-05: UID reuse after plan_block or before a retry moves the missing hotkey's share to the owner, never to the newcomer."""
    link = WeightLink(commit_reveal=False)
    pub = Publisher(tmp_path / "outbox.db", make_chain(link), VAL_WALLET)
    plan_0 = plans(({OWNER: 700_000, MINER: 300_000}, {OWNER: PPM}), OWNER, [], round_=0, block=1_000, version_key=1)[0]

    # First attempt never lands; before retry, MINER at UID 2 is replaced by a stranger hotkey!
    link.lands = False
    link.answer = OSError("lost")
    with pytest.raises(Refused, match="I_CHAIN"):
        pub.send_weights(plan_0, OWNER)

    stranger = Keypair.create_from_uri("//Stranger").ss58_address
    link.keys[2] = stranger
    link.lands, link.answer = True, None
    rows = pub.send_weights(plan_0, OWNER)
    assert rows == [
        {
            "block": rows[0]["block"],
            "hotkey": OWNER,
            "mechanism": 0,
            "planned": U16_MAX,
            "returned": U16_MAX,
            "uid": 0,
            "v": 1,
        }
    ]
    assert link.weights[0][1] == [(0, U16_MAX)]


def test_publisher_checks_version_key_rate_limit_validation_and_readback_mismatch(tmp_path):
    link = WeightLink(commit_reveal=False)
    pub = Publisher(tmp_path / "outbox.db", make_chain(link), VAL_WALLET)

    # 1. Version key below chain's WeightsVersionKey -> W_KEY before signing.
    link.version_key = 5
    low_plan = burn_plans(round_=0, version_key=4)[0]
    with pytest.raises(Refused, match="^W_KEY"):
        pub.send_weights(low_plan, OWNER)
    assert link.calls == []

    # 2. Vector validation failures -> W_CHECK before signing.
    link.version_key = 1
    bad_owner = burn_plans(round_=1, version_key=1)[0]
    with pytest.raises(Refused, match="^W_CHECK"):
        pub.send_weights(bad_owner, OTHER)
    link.permits[1] = False
    with pytest.raises(Refused, match="^W_CHECK"):
        pub.send_weights(burn_plans(round_=2, version_key=1)[0], OWNER)
    link.permits[1] = True
    assert link.calls == []

    # 3. Dry run matches live planned u16 rows without sending anything (WGT-10).
    good_plan = plans(
        ({OWNER: 600_000, MINER: 400_000}, {OWNER: PPM}), OWNER, [], round_=3, block=1_000, version_key=1
    )[0]
    dry = pub.dry_run(good_plan, OWNER)
    assert link.calls == []

    # 4. Rate limit: "too fast" is never success (WGT-03).
    link.last_update[0][1] = 980  # head is 1,000, rate_limit is 100 -> 80 blocks remaining
    with pytest.raises(Refused, match="^I_CHAIN: .*rate limit"):
        pub.send_weights(good_plan, OWNER, wait_rate_limit=False)
    assert link.calls == []

    # 5. Advance past rate limit and confirm dry run equals live planned rows.
    link.advance_to(1_080)
    live = pub.send_weights(good_plan, OWNER)
    assert [(r["uid"], r["planned"], r["returned"]) for r in live] == [
        (r["uid"], r["planned"], r["expected"]) for r in dry
    ]

    # 6. Tampered on-chain weight read-back -> W_UNCONFIRMED.
    link.advance_to(1_200)
    link.tamper_return[1] = [(0, U16_MAX - 1)]
    plan_1 = burn_plans(round_=3, version_key=1)[1]
    with pytest.raises(Refused, match="^W_UNCONFIRMED"):
        pub.send_weights(plan_1, OWNER)


@pytest.mark.parametrize(
    ("rows", "chain", "reason"),
    [
        ([[OWNER, PPM - 1, "burned"]], {}, "sums to 999999"),
        ([[OWNER, PPM, "outside"]], {}, "burned label"),
        ([[OWNER, PPM - 1, "burned"], [MINER, 1, "burned"]], {}, "burned label"),
        ([[OWNER, PPM, "burned"]], {"min_allowed": 2}, "min_allowed_weights"),
        ([[OWNER, PPM, "burned"]], {"max_limit": U16_MAX - 1}, "max_weight_limit"),
    ],
)
def test_a_wrong_plan_is_never_signed(tmp_path, rows, chain, reason):
    link = WeightLink()
    vars(link).update(chain)
    pub = Publisher(tmp_path / "outbox.db", make_chain(link), VAL_WALLET)
    with pytest.raises(Refused, match=f"^W_CHECK.*{reason}"):
        pub.send_weights(burn_plans()[0] | {"rows": rows}, OWNER)
    assert link.calls == []


def test_a_round_keeps_its_first_plan(tmp_path):
    link = WeightLink()
    pub = Publisher(tmp_path / "outbox.db", make_chain(link), VAL_WALLET)
    sent = pub.send_weights(burn_plans()[0], OWNER)
    other = [[OWNER, PPM - 1, "burned"], [MINER, 1, "outside"]]
    with pytest.raises(ValueError, match="another weight plan is stored"):
        pub.send_weights(burn_plans()[0] | {"rows": other}, OWNER)
    assert len(link.calls) == 1 and pub.chain_rows(0) == sent


def test_outbox_commit_ignores_open_weight_rows_in_same_table(tmp_path):
    link = WeightLink(commit_reveal=False)
    pub = Publisher(tmp_path / "outbox.db", make_chain(link), VAL_WALLET)
    link.lands = False
    link.answer = OSError("dropped")
    # Leave a weight row in unknown/planned state, and even simulate an interrupted 'sending' weight row:
    with pytest.raises(Refused, match="I_CHAIN"):
        pub.send_weights(burn_plans(round_=0)[0], OWNER)
    pub.db.execute("UPDATE outbox SET state = 'sending' WHERE kind = 'weight'")

    # Outbox.commit on the same database must only touch kind = 'commit' rows and succeed cleanly.
    link.lands, link.answer = True, None
    txt = write_text("l", 0, "1a" * 32, "2b" * 32)
    assert pub.commit(txt, 2_000) is not None


def test_publisher_reaches_mechanism_one_when_zero_fails(tmp_path):
    link = WeightLink()
    pub = Publisher(tmp_path / "outbox.db", make_chain(link), VAL_WALLET)
    link.lands_by_mech[0] = False
    link.answer_by_mech[0] = OSError("socket closed")
    with pytest.raises(Refused, match="I_CHAIN"):
        pub.publish(burn_plans(), OWNER)
    assert [pub.metadata(0, m)["state"] for m in (0, 1)] == ["planned", "confirmed"]
    link.lands_by_mech.clear()
    link.answer_by_mech.clear()
    pub.publish(burn_plans(), OWNER)
    assert [m for _, m, _ in link.calls] == [0, 1, 0]


# --- Process kill tests at every step (WGT-01) ---


class FileWeightLink(WeightLink):
    """Persistent chain state across SIGKILL child processes, for both plaintext and commit-reveal weights."""

    def __init__(self, path: Path, *, commit_reveal: bool = False):
        super().__init__(commit_reveal=commit_reveal)
        self.path = path
        if path.exists():
            saved = json.loads(path.read_text())
            self.finalized_block = saved["final"]
            self.calls = [tuple(x) for x in saved["sent"]]
            self.reveals = [tuple(x) for x in saved["reveals"]]
            self.rows = [tuple(x) for x in saved["rows"]]
            self.last_update, self.former = (
                {int(k): v for k, v in saved[name].items()} for name in ("last_update", "former")
            )
            self.weights = {
                int(m): {int(u): [tuple(p) for p in pairs] for u, pairs in by_u.items()}
                for m, by_u in saved["weights"].items()
            }
            self.timelocked = {
                int(m): {int(ep): [tuple(e) for e in entries] for ep, entries in by_ep.items()}
                for m, by_ep in saved["timelocked"].items()
            }

    def save(self) -> None:
        saved = {
            "final": self.finalized_block,
            "sent": self.calls,
            "reveals": self.reveals,
            "rows": self.rows,
            "last_update": self.last_update,
            "former": self.former,
            "weights": self.weights,
            "timelocked": self.timelocked,
        }
        tmp = self.path.with_suffix(".new")
        tmp.write_text(json.dumps(saved))
        os.replace(tmp, self.path)

    def advance_to(self, target: int) -> None:
        super().advance_to(target)
        self.save()

    def left(self) -> None:
        """Hook right after the extrinsic hit the wire, before submit_signature returns."""

    def broadcast(self, unsigned) -> None:
        super().broadcast(unsigned)
        self.save()
        self.left()

    def submit_signature(self, unsigned, signature):
        res = super().submit_signature(unsigned, signature)
        self.save()
        return res


def _weight_life(folder: Path, two_plans: list[dict], commit_reveal: bool, kill_at: int | None) -> None:
    link = FileWeightLink(folder / "chain_state.json", commit_reveal=commit_reveal)
    steps = count()

    def step():
        if next(steps) == kill_at:
            os.kill(os.getpid(), signal.SIGKILL)

    def stepping(call):
        def wrapped(*args, **kwargs):
            step()
            result = call(*args, **kwargs)
            step()
            return result

        return wrapped

    if commit_reveal:
        # This process represents a single publisher lifetime, including an abrupt exit.
        pytest.MonkeyPatch().setattr("nomon.publisher.encrypt_commit", link.encrypt)

    pub: Any = Publisher(folder / "outbox.db", make_chain(link), VAL_WALLET)
    link.left = step
    link.submit_signature = stepping(link.submit_signature)
    pub._set = stepping(pub._set)
    send = stepping(pub.send_weights)
    for plan in two_plans:
        while True:
            try:
                send(plan, OWNER)
            except Refused as err:
                if err.code == "I_CHAIN":
                    continue
                raise
            break


def _run_lives(folder: Path, two_plans: list[dict], commit_reveal: bool, kills: tuple[int, ...]) -> bool:
    folder.mkdir()
    for kill_at in (*kills, None):
        proc = multiprocessing.get_context("fork").Process(
            target=_weight_life, args=(folder, two_plans, commit_reveal, kill_at)
        )
        proc.start()
        proc.join(timeout=30)
        if proc.is_alive():
            proc.kill()
            proc.join()
            pytest.fail(f"publisher did not finish after kills {kills}, at step {kill_at}")
        if proc.exitcode == 0 and kill_at is not None:
            return False
        assert proc.exitcode == (0 if kill_at is None else -signal.SIGKILL)
    return True


@pytest.mark.parametrize(("commit_reveal", "mechs", "depth"), [(False, 2, 1), (True, 2, 1), (True, 1, 2)])
def test_publisher_killed_at_any_step_loses_nothing_and_sends_nothing_twice(tmp_path, commit_reveal, mechs, depth):
    two_plans = plans(
        ({OWNER: 700_000, MINER: 300_000}, {OWNER: PPM}),
        OWNER,
        [],
        round_=0,
        block=1_000,
        version_key=1,
    )[:mechs]
    expected_fn = "commit_timelocked_mechanism_weights" if commit_reveal else "set_mechanism_weights"

    def all_lives(kills_so_far: tuple[int, ...], left_depth: int) -> int:
        tried = 0
        for s in count():
            folder = tmp_path / f"cr{int(commit_reveal)}-m{mechs}" / "-".join(map(str, (*kills_so_far, s)))
            folder.parent.mkdir(parents=True, exist_ok=True)
            if not _run_lives(folder, two_plans, commit_reveal, (*kills_so_far, s)):
                return tried
            link = FileWeightLink(folder / "chain_state.json", commit_reveal=commit_reveal)
            assert [(fn, m) for fn, m, _ in link.calls] == [(expected_fn, p["mechanism"]) for p in two_plans], (
                f"duplicate or lost submission after kills {(*kills_so_far, s)}: {link.calls}"
            )
            done = (
                sqlite3.connect(folder / "outbox.db")
                .execute("SELECT kind, key, state FROM outbox ORDER BY id")
                .fetchall()
            )
            assert done == [("weight", f"0:{p['mechanism']}", "confirmed") for p in two_plans]
            tried += 1 + (all_lives((*kills_so_far, s), left_depth - 1) if left_depth > 1 else 0)
        return tried

    assert all_lives((), depth) >= 7 * mechs


# --- End-to-end thin line & second-machine recomputation tests ---


@pytest.fixture(scope="session")
def test_bundle(tmp_path_factory) -> Path:
    """Build a real Wasm bundle (`codecs/start/weights` acting as a valid bundle) for fast unit tests."""
    import nomon.bundle as bundle_mod

    pack, unpack = bundle_mod.build(WEIGHTS_CODEC, bundle_mod.WASM)
    return bundle_of(
        tmp_path_factory.mktemp("bundle") / "native_test",
        "n",
        {
            "LICENSE": (ROOT / "LICENSE").read_bytes(),
            "pack.wasm": pack.read_bytes(),
            "unpack.wasm": unpack.read_bytes(),
        },
    )


def _recorded_debian_jsonl(path: Path) -> tuple[Path, dict[str, Path]]:
    old_deb, new_deb = PAIR
    old_sha = hashlib.sha256(old_deb.read_bytes()).hexdigest()
    new_sha = hashlib.sha256(new_deb.read_bytes()).hexdigest()
    old_url, new_url = (f"https://deb.debian.org/debian/pool/main/r/rust-getch/{f.name}" for f in PAIR)
    row = {
        "addresses": ["https://nest.pijul.com/pmeunier/getch"],
        "domain": "native",
        "first_seen": NOW - 600,
        "licence": "DFSG-free (Debian main)",
        "name": "rust-getch",
        "new_files": [[new_url, new_deb.stat().st_size, new_sha, "stated"]],
        "old_files": [[old_url, old_deb.stat().st_size, old_sha, "stated"]],
        "platform": "linux-arm64",
        "project_since": NOW - 400 * 86_400,
        "published": NOW - 700,
        "published_from": "incoming:InRelease:Date",
        "source": "debian",
        "trace": None,
        "trace_from": None,
        "version_new": "0.3.1-2",
        "version_old": "0.3.1-1+b2",
    }
    jsonl = path / "debian.candidates.jsonl"
    jsonl.write_text(json.dumps(row) + "\n")
    return jsonl, {old_url: old_deb, new_url: new_deb}


@pytest.fixture
def drawn_sample(tmp_path, monkeypatch, test_bundle):
    """A sample whose lists are on chain, at the block that draws its task."""
    from nomon.thin import run_thin

    program = RELEASE_RUNNER if RELEASE_RUNNER.exists() else DEBUG_RUNNER
    monkeypatch.setenv("NOMON_RUNNER", str(program))
    jsonl, served = _recorded_debian_jsonl(tmp_path)

    def fake_get(url: str, dest: Path, limit: int, deadline: float, p: dict[str, int]):
        src = served[url]
        assert src.stat().st_size <= limit
        shutil.copyfile(src, dest)

    def draw(link, out, miner=None):
        p = parameters("localnet")
        first = ONE["first_cutoff"]
        chain = make_chain(link)
        link.advance_to(first + p["list_block"])
        resume = partial(
            run_thin,
            recorded=jsonl.parent,
            out=out,
            chain=chain,
            p=p,
            wallet=VAL_WALLET,
            bundle_folder=test_bundle,
            get=fake_get,
            round_number=0,
            test_miner=miner,
        )
        with pytest.raises(Refused, match="not final"):
            resume()
        assert len(link.calls) == 1 and not (out / "tasks.json").exists()
        link.advance_to(first + p["round_blocks"])
        return resume

    return draw


@pytest.fixture
def stage_sample(drawn_sample):
    def stage(link, out, miner=None):
        resume = drawn_sample(link, out, miner)
        with pytest.raises(Refused, match="not final"):
            resume()
        assert len(link.calls) == 3 and not (out / "weights.json").exists()
        link.advance_to(ONE["first_cutoff"] + parameters("localnet")["plan_block"])
        return resume

    return stage


@needs_runner
def test_a_slow_score_cannot_delay_the_task_commitment(tmp_path, monkeypatch, stage_sample):
    from nomon import thin

    link = WeightLink()
    deadline = ONE["first_cutoff"] + parameters("localnet")["start_block"]
    evaluate = thin.evaluate

    def slow(*args):
        link.advance_to(deadline + 1)
        return evaluate(*args)

    monkeypatch.setattr(thin, "evaluate", slow)
    stage_sample(link, tmp_path / "slow")
    lists, tasks, results = [block for _, block, _ in link.rows]
    assert lists < tasks <= deadline < results


@needs_runner
def test_the_texts_name_the_stored_files_and_end_at_their_own_blocks(tmp_path, stage_sample):
    out, p = tmp_path / "texts", parameters("localnet")
    stage_sample(WeightLink(), out)
    lists, bundles, tasks, results = [
        digest(name, (out / f"{name}.json").read_bytes()) for name in ("candidates", "bundles", "tasks", "results")
    ]
    with closing(sqlite3.connect(out / "outbox.db")) as db:
        sent = db.execute("SELECT key, deadline - ? FROM outbox ORDER BY id", (ONE["first_cutoff"],)).fetchall()
    assert sent == [
        (write_text("l", 0, lists, bundles), p["list_deadline_block"]),
        (write_text("t", 0, tasks), p["start_block"]),
        (write_text("s", 0, tagged("seen", VALIDATOR, results)), p["publish_block"]),
    ]


@needs_runner
def test_a_task_text_that_comes_too_late_costs_no_score(tmp_path, monkeypatch, drawn_sample):
    from nomon import thin

    link, scored = WeightLink(), []
    resume = drawn_sample(link, tmp_path / "late")
    link.advance_to(ONE["first_cutoff"] + parameters("localnet")["start_block"])
    monkeypatch.setattr(thin, "evaluate", lambda *_: scored.append(1))
    for _ in range(2):
        with pytest.raises(Refused, match="missed n1t deadline"):
            resume()
    assert len(link.calls) == 1 and not scored


@needs_runner
@pytest.mark.parametrize("last", ["select_one", "evaluate"])
def test_a_crash_after_the_draw_loses_no_text_and_adds_none(tmp_path, monkeypatch, drawn_sample, last):
    from nomon import thin

    link, step = WeightLink(), getattr(thin, last)
    resume = drawn_sample(link, tmp_path / "crash")

    def crash(*args):
        step(*args)
        raise KeyboardInterrupt

    monkeypatch.setattr(thin, last, crash)
    with pytest.raises(KeyboardInterrupt):
        resume()
    monkeypatch.setattr(thin, last, step)
    with pytest.raises(Refused, match="not final"):
        resume()
    assert len(link.calls) == 3


@needs_runner
@pytest.mark.parametrize("name", ["candidates", "tasks"])
def test_a_second_text_of_one_kind_for_a_round_is_never_signed(tmp_path, monkeypatch, drawn_sample, name):
    from nomon import thin

    link, out = WeightLink(), tmp_path / "changed"
    resume = drawn_sample(link, out)

    def crash(*_):
        raise KeyboardInterrupt

    monkeypatch.setattr(thin, "evaluate", crash)
    with pytest.raises(KeyboardInterrupt):
        resume()
    calls = len(link.calls)
    with closing(sqlite3.connect(out / "outbox.db", isolation_level=None)) as db:
        kind = {"candidates": "n1l", "tasks": "n1t"}[name]
        db.execute(
            "UPDATE outbox SET key = substr(key, 1, 6) || replace(substr(key, 7), 'a', 'b') WHERE key LIKE ?",
            (f"{kind}|%",),
        )
    with pytest.raises(Refused, match=f"another {kind} of round 0"):
        resume()
    assert len(link.calls) == calls


@needs_runner
@pytest.mark.parametrize("lost", ["patch", "archive", "module", "measurement", "fuel", "timing", "task"])
def test_resuming_with_missing_work_never_signs_or_sets_weights(tmp_path, stage_sample, lost):
    link = WeightLink()
    out = tmp_path / "work"
    resume = stage_sample(link, out)
    receipt = json.loads((out / "receipt.json").read_bytes())
    files = {
        "patch": out / "sha256" / receipt["result"]["patch_sha256"],
        "archive": out / "sha256" / receipt["task"]["new_files"][0][2],
        "module": out / "bundles" / receipt["bundle"] / "unpack.wasm",
    }
    if lost in files:
        files[lost].unlink()
    elif lost == "task":  # the receipt is of another task than the one whose text is on chain
        receipt["task"]["position"] += 1
        (out / "receipt.json").write_bytes(dump("receipt", receipt))
    else:
        path = out / "measured.json"
        data = json.loads(path.read_bytes())
        data[0].update({"fuel_pack": "1"} if lost == "fuel" else {"pack_ms": None})
        path.write_bytes(dump("measured", [] if lost == "measurement" else data))
    with pytest.raises((Refused, FileNotFoundError)):
        resume()
    assert len(link.calls) == 3
    assert not (out / "receipt.sig").exists()


def test_a_labelled_record_is_refused_on_both_public_chains(tmp_path):
    import tomllib

    from nomon.thin import run_thin

    testnet = tomllib.loads((ROOT / "networks.toml").read_text())["testnet"]
    for genesis in [testnet["genesis"], bt.settings.FINNEY_GENESIS_HASH]:
        link = WeightLink()
        link.genesis = genesis
        with pytest.raises(Refused, match="W_CHECK"):
            run_thin(
                recorded=tmp_path,
                out=tmp_path,
                chain=Chain(ONE | {"genesis": genesis}, lambda _, item=link: item),
                p=P,
                wallet=VAL_WALLET,
                bundle_folder=tmp_path,
                test_miner=MINER,
                round_number=0,
            )
        assert not link.calls


@needs_runner
def test_thin_line_burn_all_and_offline_recompute(tmp_path, monkeypatch, stage_sample, capsys):
    from nomon.sources.tasks import check_receipt_law
    from nomon.thin import recompute

    link = WeightLink()
    out_burn = tmp_path / "burn"
    resume = stage_sample(link, out_burn)
    summary = resume()
    assert len(link.calls) == 5
    assert resume() == summary and len(link.calls) == 5
    receipt = load("receipt", (out_burn / "receipt.json").read_bytes(), P["max_round_file_bytes"])
    check_receipt_law(receipt)
    assert (receipt["rules"], receipt["spec"]) == (rules_hash(), spec_hash())
    assert receipt["result"]["code"] == "ok" and receipt["result"]["cost"] > 0
    sig = (out_burn / "receipt.sig").read_text().strip()
    assert VAL_WALLET.hotkeypub.verify(
        bytes.fromhex(digest("receipt", (out_burn / "receipt.json").read_bytes())), bytes.fromhex(sig)
    )

    # COM-03: the round record names the block of the lists with its hash, and a second reader is held to that hash.
    record = load("round", (out_burn / "round.json").read_bytes(), P["max_round_file_bytes"])
    at_cutoff = make_chain(link).block(record["cutoff_block"], record["cutoff_hash"])
    assert at_cutoff.hash == record["cutoff_hash"] != record["selection_hash"]
    with pytest.raises(Refused, match="I_CHAIN"):
        make_chain(link).block(record["cutoff_block"], record["selection_hash"])

    # Every file in sha256/ matches its SHA-256 name, and covers both .debs, both trees, patch, and all 4 bundle files.
    objects = {p.name: p for p in (out_burn / "sha256").iterdir()}
    for sha, obj_path in objects.items():
        assert hashlib.sha256(obj_path.read_bytes()).hexdigest() == sha
    expected_hashes = {
        receipt["task"]["old_files"][0][2],
        receipt["task"]["new_files"][0][2],
        receipt["task"]["old_tree_sha256"],
        receipt["task"]["new_tree_sha256"],
        receipt["result"]["patch_sha256"],
        receipt["result"]["output_sha256"],
    }
    assert expected_hashes <= set(objects)

    # Validator's three texts (n1l, n1t, n1s) stand on chain before their deadlines.
    (val_commit,) = [r for r in make_chain(link).commitments(make_chain(link).head()) if r["hotkey"] == VALIDATOR]
    committed_letters = [bytes.fromhex(d).decode()[:3] for _, d, _ in val_commit["fields"]]
    assert committed_letters == ["n1l", "n1t", "n1s"]

    # Both weight plans burn 100% on OWNER and read back {0: 65535} on mechanisms 0 and 1.
    weight_plans = load("weights", (out_burn / "weights.json").read_bytes(), 65_536)
    assert [plan["rows"] for plan in weight_plans] == [[[OWNER, PPM, "burned"]], [[OWNER, PPM, "burned"]]]
    chain_back = load("chain", (out_burn / "chain.json").read_bytes(), 65_536)
    assert [(r["mechanism"], r["uid"], r["hotkey"], r["returned"]) for r in chain_back] == [
        (0, 0, OWNER, U16_MAX),
        (1, 0, OWNER, U16_MAX),
    ]
    assert summary["cost"] == receipt["result"]["cost"]

    # 2. Offline recomputation from receipt + content-addressed files alone gives identical cost and vectors.
    checked = recompute(out_burn)
    assert checked["cost"] == receipt["result"]["cost"]
    assert checked["weights"] == weight_plans
    assert checked["u16"] == [{0: U16_MAX}, {0: U16_MAX}]

    for name in ("receipt.sig", "round.sig", "chain.json", "run.sig"):
        missing = out_burn / name
        data = missing.read_bytes()
        missing.unlink()
        with pytest.raises(FileNotFoundError):
            recompute(out_burn)
        missing.write_bytes(data)
    for key, value in (
        ("planned", U16_MAX - 1),
        ("hotkey", OTHER),
        ("returned", U16_MAX - 1),
        ("block", chain_back[0]["block"] + 1),
    ):
        changed = [chain_back[0] | {key: value}, chain_back[1]]
        (out_burn / "chain.json").write_bytes(dump("chain", changed))
        with pytest.raises(Refused, match="W_UNCONFIRMED"):
            recompute(out_burn)
    (out_burn / "chain.json").write_bytes(dump("chain", chain_back))

    # Tampering with cost in receipt.json fails recomputation closed.
    bad_dir = tmp_path / "tampered"
    shutil.copytree(out_burn, bad_dir)
    tampered = receipt | {"result": receipt["result"] | {"cost": receipt["result"]["cost"] + 1}}
    (bad_dir / "receipt.json").write_bytes(dump("receipt", tampered))
    with pytest.raises(Refused):
        recompute(bad_dir)

    # 5. CLI `nomon thin --recompute` succeeds with exit code 0 and fails closed with 1 on tampered folder.
    monkeypatch.setattr(cli.sys, "argv", ["nomon", "thin", "--recompute", str(out_burn)])
    assert cli.main() == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["cost"] == receipt["result"]["cost"]

    monkeypatch.setattr(cli.sys, "argv", ["nomon", "thin", "--recompute", str(bad_dir)])
    assert cli.main() == 1
    assert "C_MISMATCH" in capsys.readouterr().err


@needs_runner
def test_a_labelled_local_record_gives_the_team_miner_both_weights(tmp_path, stage_sample):
    from nomon.thin import recompute

    link = WeightLink()
    out_test = tmp_path / "test_record"
    resume = stage_sample(link, out_test, MINER)
    summary = resume()
    assert len(link.calls) == 5
    assert resume() == summary and len(link.calls) == 5
    for plan in json.loads((out_test / "weights.json").read_bytes()):
        assert [kind for key, _, kind in plan["rows"] if key == MINER] == ["team"]
    test_receipt = load("receipt", (out_test / "receipt.json").read_bytes(), P["max_round_file_bytes"])
    assert test_receipt["network"] == "localnet-test"
    book_meta = json.loads((out_test / "book.json").read_text())
    assert book_meta["label"] == "test" and book_meta["network"] == "localnet-test"
    records_rows = load("records", (out_test / "records.json").read_bytes(), 65_536)
    assert [r["kind"] for r in records_rows] == ["start", "record"]
    assert records_rows[1]["hotkey"] == MINER and records_rows[1]["credit_ppm"] == credit(50_000)

    test_chain_back = load("chain", (out_test / "chain.json").read_bytes(), 65_536)
    miner_rows = [r for r in test_chain_back if r["hotkey"] == MINER]
    assert len(miner_rows) == 2 and all(r["returned"] > 0 and r["uid"] == 2 for r in miner_rows)
    recomputed_test = recompute(out_test)
    assert recomputed_test["cost"] == test_receipt["result"]["cost"]
    assert [recomputed_test["u16"][m][2] for m in (0, 1)] == [r["returned"] for r in miner_rows]


def test_a_damaged_object_cannot_serve_as_a_new_download(tmp_path):
    from nomon.thin import _store_bytes

    expected = b"checked archive"
    result = _store_bytes(tmp_path, expected)
    result.path.write_bytes(b"corrupt")
    with pytest.raises(Refused, match="F_HASH"):
        _store_bytes(tmp_path, expected)


def test_first_lists_include_earlier_seals_and_exclude_validator_texts():
    from nomon.thin import _unopened

    link = WeightLink()
    p = parameters("localnet")
    link.advance_to(1_700)
    link.rows = [
        (VALIDATOR, 865, [{"Raw1": "0x" + write_text("s", 0, "2a" * 32).encode().hex()}]),
        (MINER, 870, [{"TimelockEncrypted": {"encrypted": "0x1234", "reveal_round": 1}}]),
        (MINER, 930, [{"Raw1": "0x61"}]),
    ]
    rows = _unopened(make_chain(link), 1, p)
    assert [(row["block"], row["hotkey"], row["reason"]) for row in rows] == [
        (870, MINER, "C_EARLY"),
        (930, MINER, "C_SECOND"),
    ]
    with pytest.raises(Refused, match="I_LIST"):
        _unopened(make_chain(link), p["sealed_rounds"], p)


ROUND_1 = ROOT / "research/thin-line/round-1"


def test_the_stored_round_is_signed_and_names_the_first_version_of_the_rules():
    """This holds under every later version of the rules as well."""
    from nomon import thin

    summary, receipt = (json.loads((ROUND_1 / f"{name}.json").read_bytes()) for name in ("round", "receipt"))
    validator = parse_toml((ROOT / "networks.toml").read_text())["testnet"]["validators"][0]["hotkey"]
    for name in ("round", "receipt", "run"):
        thin._check_signature(ROUND_1, name, validator)
    assert summary["files"] == thin._hashes(ROUND_1)
    first = json.loads((ROOT / "rules/frozen.json").read_bytes())["versions"]["1"]
    assert (receipt["rules"], receipt["spec"]) == (first["rules"], first["spec"])
    assert receipt["rules"] == rules_hash(ROOT / "rules/1.toml")


def test_the_stored_round_gives_its_two_burned_vectors_again(tmp_path, monkeypatch):
    """The signed files of round 1 on testnet, without the codec run: `research/thin-line/recompute.py` makes that one,
    because it needs two Debian packages that are not in the repository."""
    from nomon import thin

    named = json.loads((ROUND_1 / "receipt.json").read_bytes())
    if (rules_hash(), spec_hash()) != (named["rules"], named["spec"]):
        pytest.skip("round 1 belongs to version 1 of the rules: research/thin-line/README.md names the commit for it")
    ran, owner = [], json.loads((ROUND_1 / "book.json").read_bytes())["owner"]
    monkeypatch.setattr(thin, "find_runner", lambda: SimpleNamespace(target="none"))
    monkeypatch.setattr(thin, "verify_job", lambda *_: ran.append(1))
    again = thin.recompute(ROUND_1)
    assert ran == [1] and again["cost"] == 45_118 and again["u16"] == [{0: U16_MAX}, {0: U16_MAX}]
    assert [plan["rows"] for plan in again["weights"]] == [[[owner, PPM, "burned"]]] * 2
    assert json.loads((ROUND_1 / "records.json").read_bytes()) == []

    # One changed byte is refused in every file that is read here.
    for file in sorted(ROUND_1.iterdir()):
        folder = tmp_path / file.name
        shutil.copytree(ROUND_1, folder)
        if file.name == "manifest.json":  # it belongs to the bundle, which only recompute.py reads
            continue
        data = file.read_bytes()
        at = next(i for i in reversed(range(len(data))) if chr(data[i]) in "0123456789") if data != b"[]" else None
        changed = b"[ ]" if at is None else data[:at] + (b"1" if data[at : at + 1] == b"0" else b"0") + data[at + 1 :]
        (folder / file.name).write_bytes(changed)
        with pytest.raises((Refused, ValueError)):
            thin.recompute(folder)


@pytest.mark.parametrize(
    ("rows", "code"),
    [
        ([[(0, U16_MAX)]] * 2, 0),
        ([None, [(0, U16_MAX)]], 0),
        ([None, None], 75),
        ([[(0, U16_MAX)], [(2, U16_MAX)]], 1),
        ([None, [(2, U16_MAX)]], 1),
    ],
)
def test_the_reader_of_the_weights_tells_no_answer_from_another_answer(monkeypatch, rows, code):
    """One row per endpoint; None is an endpoint that does not answer."""
    monkeypatch.syspath_prepend(str(ROUND_1.parent))
    reader = import_module("read_weights")
    run, chain = (json.loads((ROUND_1 / f"{name}.json").read_bytes()) for name in ("run", "chain"))

    def connect(url):
        row = rows[reader.NETWORK["endpoints"].index(url)]
        if row is None:
            raise OSError("no route to host")
        told = {("System", "BlockHash", 0): reader.NETWORK["genesis"]}
        for m, sent in run["mechanisms"].items():
            told[sent["confirmed_block"] + 1, "System", "ParentHash"] = "0x" + sent["confirmed_hash"]
            told["SubtensorModule", "Weights", 772 + int(m) * 4_096, 1] = row
        return ChainTable(told | {("SubtensorModule", "Keys", 772, 0): chain[0]["hotkey"]})

    monkeypatch.setattr("deploy.state.connect", connect)
    assert reader.main() == code
