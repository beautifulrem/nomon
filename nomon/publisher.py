"""The weight publisher: plans per mechanism in the durable outbox, finalized UID resolution and read-back.

docs/engine.md, sections 7 and 8, and docs/formats.md, sections 5 and 7. One plan row per `(round, mechanism)` lives
in the same SQLite `outbox` table as validator commitments and signatures (`kind = 'weight'`, `key = '<round>:<mech>'`).
`sending` is written to disk before any call leaves; an interrupted or unanswered call becomes `unknown` and is
reconciled at finalized blocks before anything can be signed again. UIDs are looked up at a finalized block before
every send, `version_key` is checked and passed on every call, and the integer rounding and fixed-point upscale of
`spec/weights.py` are compared with what the chain stores in `Weights`.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import bittensor as bt
import bittensor_core

from spec.codes import Refused
from spec.formats import FILES, check, dump
from spec.params import PPM
from spec.weights import U16_MAX, chain_upscale_u16, to_u16

from .chain import SIGNED_BLOCKS, SUBTENSOR, Block, Chain, _bytes, _held
from .outbox import Outbox
from .store import transaction

COMMIT_REVEAL_VERSION = 4
_core: Any = bittensor_core

READING_TABLE = """
CREATE TABLE IF NOT EXISTS reading (
    round INTEGER NOT NULL,
    mechanism INTEGER NOT NULL,
    uid INTEGER NOT NULL,
    hotkey TEXT NOT NULL,
    planned INTEGER NOT NULL,
    returned INTEGER NOT NULL,
    block INTEGER NOT NULL,
    PRIMARY KEY (round, mechanism, uid)
) STRICT
"""


def encrypt_commit(**kwargs: Any) -> tuple[bytes, int]:
    """Timelock-encrypt a weight row for commit-reveal v4 using the pinned SDK extension."""
    ciphertext, reveal_round = _core.get_encrypted_commit_v2(**kwargs)
    return bytes(ciphertext), int(reveal_round)


def _mechanism_index(netuid: int, mechanism: int) -> int:
    return mechanism * bt.settings.GLOBAL_MAX_SUBNET_COUNT + netuid


def _vector_from_plan(plan: dict, owner: str) -> dict[str, int]:
    """Validate a `weights.json` element and return its `{hotkey: ppm}` mapping."""
    try:
        check(FILES["weights"][0], plan, "plan")
    except ValueError as err:
        raise Refused("W_CHECK", str(err)) from err
    rows = plan["rows"]
    if plan["mechanism"] not in (0, 1):
        raise Refused("W_CHECK", "no such mechanism")
    if not rows:
        raise Refused("W_CHECK", "weight plan has no rows")
    vector: dict[str, int] = {}
    for hotkey, ppm, kind in rows:
        if hotkey in vector or ppm <= 0:
            raise Refused("W_CHECK", f"invalid or duplicate weight row for {hotkey}")
        if (hotkey == owner) != (kind == "burned"):
            raise Refused("W_CHECK", f"burned label disagrees with owner for {hotkey}")
        vector[hotkey] = ppm
    if sum(vector.values()) != PPM:
        raise Refused("W_CHECK", f"weight plan sums to {sum(vector.values())}, not {PPM}")
    return vector


def _subnet_view(
    link: Any,
    netuid: int,
    mechanism: int,
    hotkeys: list[str],
    at: Block,
    validator_hotkey: str,
) -> dict[str, Any]:
    """Read finalized weight state for one mechanism on one endpoint."""
    b = _held(link, at)
    index = _mechanism_index(netuid, mechanism)

    def read(item, *ids):
        value = link.query((SUBTENSOR, item), list(ids), block=b)
        if value is None:
            raise Refused("I_CHAIN", f"missing {item} at {b}")
        return value

    last_updates = read("LastUpdate", index)
    uid = hotkeys.index(validator_hotkey) if validator_hotkey in hotkeys else -1
    if uid >= len(last_updates) or any(updated > b for updated in last_updates):
        raise Refused("I_CHAIN", "incomplete or future LastUpdate")
    raw_weights = read("Weights", index, uid) if uid >= 0 else []
    commits = sorted(
        (int(epoch), str(hk), int(cblock), _bytes(ct).hex(), int(rround))
        for epoch, entries in link.query_map((SUBTENSOR, "TimelockedWeightCommits"), [index], block=b)
        for hk, cblock, ct, rround in entries
    )
    cr = read("CommitRevealWeightsEnabled", netuid)
    schedule = {
        "epoch_index": read("SubnetEpochIndex", netuid),
        "last_epoch_block": read("LastEpochBlock", netuid),
        "tempo": read("Tempo", netuid),
    }
    if cr:
        schedule |= {
            "version": read("CommitRevealWeightsVersion"),
            "reveal_period": read("RevealPeriodEpochs", netuid),
            "pending_epoch_at": read("PendingEpochAt", netuid),
            "since_step": read("BlocksSinceLastStep", netuid),
        }
    return {
        "owner": read("SubnetOwnerHotkey", netuid),
        "version_key": read("WeightsVersionKey", netuid),
        "rate_limit": read("WeightsSetRateLimit", netuid),
        "activity_cutoff": read("ActivityCutoff", netuid),
        "commit_reveal": cr,
        "min_allowed": read("MinAllowedWeights", netuid),
        "max_limit": read("MaxWeightsLimit", netuid),
        "permits": read("ValidatorPermit", netuid),
        "last_updates": last_updates,
        "validator_uid": uid,
        "weights": dict(raw_weights),
        "commits": commits,
        "schedule": schedule,
    }


def _check_submission(
    plan: dict,
    vector: dict[str, int],
    owner: str,
    hotkeys: list[str],
    view: dict[str, Any],
    validator_hotkey: str,
) -> list[dict[str, Any]]:
    """Validate version key, permissions, UID resolution and limits before signing (`WGT-04`, `WGT-05`)."""
    if view["owner"] != owner:
        raise Refused("W_CHECK", f"owner hotkey {owner} does not match chain owner {view['owner']}")
    if plan["version_key"] < view["version_key"]:
        raise Refused("W_KEY", f"version key {plan['version_key']} is below chain {view['version_key']}")
    if view["commit_reveal"] and view["schedule"]["version"] != COMMIT_REVEAL_VERSION:
        raise Refused("W_KEY", "unsupported CommitRevealWeightsVersion")
    uid = view["validator_uid"]
    if uid < 0:
        raise Refused("W_CHECK", f"validator hotkey {validator_hotkey} is not registered")
    planned_map = to_u16(vector, hotkeys, owner)
    uids = sorted(planned_map)
    vals = [planned_map[u] for u in uids]
    upscaled = chain_upscale_u16(vals)
    if uids != [uid]:
        if validator_hotkey != owner and not (uid < len(view["permits"]) and view["permits"][uid]):
            raise Refused("W_CHECK", f"validator UID {uid} has no permit to set weights")
        if len(uids) < view["min_allowed"]:
            raise Refused("W_CHECK", f"{len(uids)} weights is below min_allowed_weights {view['min_allowed']}")
        if max(upscaled) * U16_MAX > view["max_limit"] * sum(upscaled):
            raise Refused("W_CHECK", "weights exceed max_weight_limit")
    return [
        {"uid": u, "hotkey": hotkeys[u], "planned": p_val, "expected": e_val}
        for u, p_val, e_val in zip(uids, vals, upscaled, strict=True)
    ]


class Later(Refused):
    """Nothing is wrong, and the next pass tries again: the rate limit, or a seal of ours that is not open yet."""


class Publisher(Outbox):
    """Durable outbox for validator texts, signatures and per-mechanism weight plans."""

    def __init__(self, path: Path, chain: Chain, wallet: Any):
        super().__init__(path, chain, wallet)
        self.db.execute(READING_TABLE)
        self.ended: Callable[[int], str] = lambda block: ""  # why no vector may leave any more at a block (REL-08)

    def _agreed_view(self, mechanism: int, at: Block) -> tuple[list[str], dict[str, Any]]:
        hotkeys = self.chain.hotkeys(at)
        netuid = self.chain.network["netuid"]
        val_hk = self.wallet.hotkey.ss58_address
        view = self.chain.agreed(lambda link: _subnet_view(link, netuid, mechanism, hotkeys, at, val_hk))
        return hotkeys, view

    def _present_view(self, mechanism: int, head: Block) -> tuple[list[str], dict[str, Any]]:
        """Nothing lowers LastUpdate. One from before our own newest call would let the same vector out twice."""
        hotkeys, view = self._agreed_view(mechanism, head)
        ours = (
            "SELECT max(block) FROM outbox WHERE kind='weight' AND key LIKE ? "
            "AND json_extract(payload, '$.attempt.validator_uid') = ?"
        )
        uid = view["validator_uid"]
        block = self.db.execute(ours, (f"%:{mechanism}", uid)).fetchone()[0] or 0
        if uid >= 0 and view["last_updates"][uid] < block:
            raise Refused("I_CHAIN", f"LastUpdate {view['last_updates'][uid]} is older than our call in {block}")
        return hotkeys, view

    def dry_run(self, plan: dict, owner: str) -> list[dict[str, Any]]:
        """Validate a weight plan at the current finalized block and return planned/expected u16 rows without sending."""
        vector = _vector_from_plan(plan, owner)
        head = self._fresh_head()
        hotkeys, view = self._agreed_view(plan["mechanism"], head)
        return _check_submission(plan, vector, owner, hotkeys, view, self.wallet.hotkey.ss58_address)

    def plan_weights(self, plan: dict, owner: str, *, epoch=None) -> int:
        """Store a validated weight plan in `outbox` idempotently and return its row ID."""
        _vector_from_plan(plan, owner)
        key = f"{plan['round']}:{plan['mechanism']}"
        if epoch is not None:
            key = f"repeat:{epoch}:{plan['version_key']}:{key}"
        self.db.execute(
            "INSERT OR IGNORE INTO outbox (kind, key, state, payload) VALUES ('weight', ?, 'planned', ?)",
            (key, json.dumps({"owner": owner, "plan": plan}, sort_keys=True)),
        )
        row_id, stored = self.db.execute(
            "SELECT id, payload FROM outbox WHERE kind = 'weight' AND key = ?", (key,)
        ).fetchone()
        saved = json.loads(stored)
        if (saved.get("plan"), saved.get("owner")) != (plan, owner):
            raise Refused("W_CHECK", f"another weight plan is stored for {key}")
        return int(row_id)

    def chain_rows(self, round_: int, mechanism: int | None = None) -> list[dict[str, Any]]:
        """Rows of `chain.json` read back for `round_`, sorted by `(mechanism, uid)`."""
        clause = "AND mechanism = ?" if mechanism is not None else ""
        args: tuple[Any, ...] = (round_, mechanism) if mechanism is not None else (round_,)
        rows = self.db.execute(
            f"SELECT block, hotkey, mechanism, planned, returned, uid FROM reading "
            f"WHERE round = ? {clause} ORDER BY mechanism, uid",
            args,
        ).fetchall()
        return [
            {"block": b, "hotkey": hk, "mechanism": m, "planned": pl, "returned": ret, "uid": u, "v": 1}
            for b, hk, m, pl, ret, u in rows
        ]

    def metadata(self, round_: int, mechanism: int) -> dict[str, Any]:
        """Stored execution metadata (commit block, reveal block, extrinsic details) for `(round_, mechanism)`."""
        row = self.db.execute(
            "SELECT state, block, reason, payload FROM outbox WHERE kind = 'weight' AND key = ?",
            (f"{round_}:{mechanism}",),
        ).fetchone()
        if row is None:
            return {}
        state, block, reason, payload = row
        return {"state": state, "block": block, "reason": reason, **json.loads(payload)}

    def publish(self, plans: list[dict], owner: str, *, wait_reveal=True) -> bool:
        """Submit both mechanisms before waiting for reveals. A refusal leaves its peer independent."""
        dump("weights", plans)
        if [p["mechanism"] for p in plans] != [0, 1] or plans[0]["round"] != plans[1]["round"]:
            raise Refused("W_CHECK", "expected two mechanisms of one round")
        rows = [self.plan_weights(plan, owner) for plan in plans]
        if self.read_back(plans[0]["round"]):
            return True
        errors = {}
        for wait in (False, True) if wait_reveal else (False,):
            for row in rows:
                if row in errors:
                    continue
                try:
                    self._deliver(row, wait_rate_limit=False, wait_reveal=wait)
                except Refused as error:
                    errors[row] = error
        if errors:
            raise min(errors.values(), key=lambda error: isinstance(error, Later))  # what is wrong comes first
        return self.read_back(plans[0]["round"])

    def read_back(self, round_: int) -> bool:
        """Whether the chain has shown this round's vector in both mechanisms."""
        return {row["mechanism"] for row in self.chain_rows(round_)} == {0, 1}

    def send_weights(
        self,
        plan: dict,
        owner: str,
        *,
        wait_rate_limit: bool = True,
        wait_reveal: bool = True,
    ) -> list[dict[str, Any]]:
        """Plan, send and confirm one mechanism's weights at finalized blocks, returning its `chain.json` rows."""
        return self._deliver(self.plan_weights(plan, owner), wait_rate_limit=wait_rate_limit, wait_reveal=wait_reveal)

    def _deliver(self, row_id, *, wait_rate_limit, wait_reveal):
        while True:
            state, reason, payload_raw = self.db.execute(
                "SELECT state, reason, payload FROM outbox WHERE id = ?", (row_id,)
            ).fetchone()
            saved = json.loads(payload_raw)
            plan = saved["plan"]
            if state == "confirmed":
                return self.chain_rows(plan["round"], plan["mechanism"])
            if state == "planned" and (newest := self._newest_round(plan["mechanism"])) > plan["round"]:
                self._set(row_id, "superseded", reason=f"round {newest} was sent already")
                continue
            if state in ("failed", "superseded"):
                raise Refused("W_UNCONFIRMED", reason)
            if state == "committed":
                if not self._read_reveal(row_id, saved):
                    if not wait_reveal:
                        return []
                    self.chain.sleep(self.chain.network["block_seconds"])
                continue
            if not self._settle_open_weights(row_id, plan["mechanism"]):
                raise Later("W_UNCONFIRMED", f"mechanism {plan['mechanism']} has a pending reveal")
            if state == "planned":
                sent = self._try_weight(row_id, saved, wait_rate_limit=wait_rate_limit)
                if not sent:
                    reason = self.db.execute("SELECT reason FROM outbox WHERE id = ?", (row_id,)).fetchone()[0]
                    raise Refused("I_CHAIN", f"not on chain yet: {reason}")

    def _newest_round(self, mechanism: int) -> int:
        """The newest round whose vector was sent. One that only waits does not keep the last good one from going out."""
        newest = (
            "SELECT max(json_extract(payload, '$.plan.round')) FROM outbox "
            "WHERE kind='weight' AND key LIKE ? AND state NOT IN ('planned', 'superseded')"
        )
        return self.db.execute(newest, (f"%:{mechanism}",)).fetchone()[0] or 0

    def _settle_open_weights(self, row_id: int | None, mechanism: int) -> bool:
        # LastUpdate can prove just one submission. A new plan may not erase the previous one's evidence.
        rows = self.db.execute(
            "SELECT id, state, payload, expires FROM outbox WHERE kind='weight' AND key LIKE ? "
            "AND state IN ('sending', 'unknown', 'committed') ORDER BY id",
            (f"%:{mechanism}",),
        ).fetchall()
        for other, state, payload, expires in rows:
            if state != "committed":
                self._set(other, "unknown")
                self._reconcile_unknown(other, json.loads(payload), expires)
            if other == row_id:
                continue
            state, payload = self.db.execute("SELECT state, payload FROM outbox WHERE id=?", (other,)).fetchone()
            if state == "committed" and not self._read_reveal(other, json.loads(payload)):
                return False
        return True

    def drain(self):
        """Settle both queues before the owner raises the chain's version key."""
        ready = [self._settle_open_weights(None, m) for m in (0, 1)]
        head = self._fresh_head()
        for m, empty in enumerate(ready):
            _, view = self._agreed_view(m, head)
            if not empty or any(c[1] == self.wallet.hotkey.ss58_address for c in view["commits"]):
                raise Refused("W_UNCONFIRMED", f"mechanism {m} has a pending reveal")

    def refresh(self, version_key: int, *, repeat: bool = True) -> list[dict[str, Any]]:
        """Send the newest vector again once in every tempo, under the key of the release that runs now. Returns what
        somebody has to hear of: weights that grow old (WGT-08) and why a mechanism could not be sent."""
        head = self._fresh_head()
        notes: list[dict[str, Any]] = []
        for m in (0, 1):
            try:
                notes += self._age(m, head)
                if self._settle_open_weights(None, m) and repeat:
                    self._repeat(m, version_key)
            except Refused as error:
                notes.append({"mechanism": m, "level": "alert", "code": error.code, "detail": str(error)})
        return notes

    def _last_plan(self, m: int) -> dict | None:
        """The newest vector that was sent, also if it never opened: an older one would pay for an older round."""
        row = self.db.execute(
            "SELECT payload FROM outbox WHERE kind='weight' AND key LIKE ? AND state IN ('committed', 'confirmed', "
            "'failed') ORDER BY json_extract(payload, '$.plan.round') DESC, id DESC LIMIT 1",
            (f"%:{m}",),
        ).fetchone()
        return None if row is None else json.loads(row[0])

    def _age(self, m: int, head: Block) -> list[dict[str, Any]]:
        if self._last_plan(m) is None:
            return []
        _, view = self._agreed_view(m, head)
        if view["validator_uid"] < 0:
            return [{"mechanism": m, "level": "page", "code": "W_CHECK", "detail": "validator is not registered"}]
        age, tempo = head.number - view["last_updates"][view["validator_uid"]], view["schedule"]["tempo"]
        if age < 2 * tempo:
            return []
        return [{"mechanism": m, "age": age, "level": "page" if age >= 4 * tempo else "alert"}]

    def _repeat(self, m: int, version_key: int) -> None:
        saved = self._last_plan(m)
        if saved is None:
            return
        head = self._fresh_head()
        _, view = self._present_view(m, head)
        if view["validator_uid"] < 0:
            return
        clock, last = view["schedule"], view["last_updates"][view["validator_uid"]]
        age = head.number - last
        sent_this_tempo = last >= clock["last_epoch_block"] and age + SIGNED_BLOCKS < view["activity_cutoff"]
        if sent_this_tempo or age + 1 < view["rate_limit"]:
            return
        # What kept a newer round waiting in `publish` may have ended since. It then takes this tempo. One that is wrong
        # and can never be sent must not let the last good vector grow old.
        waiting = self.db.execute(
            "SELECT id FROM outbox WHERE kind='weight' AND key LIKE ? AND state='planned' "
            "AND json_extract(payload, '$.plan.round') > ? ORDER BY json_extract(payload, '$.plan.round') DESC LIMIT 1",
            (f"%:{m}", saved["plan"]["round"]),
        ).fetchone()
        if waiting:
            try:
                self._deliver(waiting[0], wait_rate_limit=False, wait_reveal=False)
                return
            except Later:
                return
            except Refused as error:  # `publish` has reported a wrong plan. After a lost answer nothing else may go out
                if error.code not in ("W_CHECK", "W_KEY"):
                    raise
        plan = saved["plan"] | {"version_key": version_key}
        row = self.plan_weights(plan, saved["owner"], epoch=clock["epoch_index"])
        self._deliver(row, wait_rate_limit=False, wait_reveal=False)

    def _build_call(
        self,
        plan: dict,
        rows: list[dict[str, Any]],
        at: Block,
        view: dict[str, Any],
        hotkey: str,
    ) -> tuple[Any, dict[str, Any]]:
        netuid, mechid, vkey = self.chain.network["netuid"], plan["mechanism"], plan["version_key"]
        uids = [r["uid"] for r in rows]
        vals = [r["planned"] for r in rows]
        if not view["commit_reveal"]:
            call = bt.calls.SubtensorModule.set_mechanism_weights(
                netuid=netuid, mecid=mechid, dests=uids, weights=vals, version_key=vkey
            )
            return call, {"commit_reveal": 0, "commit_hex": None, "reveal_round": None, "commit_epoch": None}
        sched = view["schedule"]
        pub_bytes = bytes(bt.sp_core.ss58_decode(hotkey))
        commit_bytes, reveal_round = encrypt_commit(
            uids=uids,
            weights=vals,
            version_key=vkey,
            last_epoch_block=sched["last_epoch_block"],
            pending_epoch_at=sched["pending_epoch_at"],
            subnet_epoch_index=sched["epoch_index"],
            tempo=sched["tempo"],
            blocks_since_last_step=sched["since_step"],
            current_block=at.number,
            subnet_reveal_period_epochs=sched["reveal_period"],
            block_time=float(self.chain.network["block_seconds"]),
            hotkey=pub_bytes,
        )
        call = bt.calls.SubtensorModule.commit_timelocked_mechanism_weights(
            netuid=netuid,
            mecid=mechid,
            commit=commit_bytes,
            reveal_round=reveal_round,
            commit_reveal_version=COMMIT_REVEAL_VERSION,
        )
        meta = {
            "commit_reveal": 1,
            "commit_hex": commit_bytes.hex(),
            "reveal_round": reveal_round,
            "commit_epoch": sched["epoch_index"],
            "reveal_period": sched["reveal_period"],
        }
        return call, meta

    def _try_weight(
        self,
        row_id: int,
        saved: dict[str, Any],
        *,
        wait_rate_limit: bool,
    ) -> bool:
        plan, owner = saved["plan"], saved["owner"]
        vector = _vector_from_plan(plan, owner)
        hotkey = self.wallet.hotkey.ss58_address
        while True:
            head = self._fresh_head()
            hotkeys, view = self._present_view(plan["mechanism"], head)
            rows = _check_submission(plan, vector, owner, hotkeys, view, hotkey)
            uid = view["validator_uid"]
            last_up = view["last_updates"][uid]
            wait_blocks = view["rate_limit"] - ((head.number + 1) - last_up) if last_up > 0 else 0
            if wait_blocks <= 0:
                break
            if not wait_rate_limit:
                raise Later("I_CHAIN", f"rate limit on mechanism {plan['mechanism']}: {wait_blocks} blocks left")
            self.chain.sleep(self.chain.network["block_seconds"])

        call, cr_meta = self._build_call(plan, rows, head, view, hotkey)
        prepared = self.chain.prepare_call(hotkey, call)
        if prepared is None:
            raise Refused("I_CHAIN", "no endpoint prepared the weight call")
        if why := self.ended(prepared.last + 1 - SIGNED_BLOCKS):  # at the head that the signature starts from
            raise Refused("W_CHECK", why)
        attempt = {
            "started": head.number,
            "started_hash": head.hash,
            "registered": hotkeys,
            "expires": prepared.last,
            "last_update_before": last_up,
            "validator_uid": uid,
            "rows": rows,
            **cr_meta,
        }
        updated = {**saved, "attempt": attempt}
        self._set(row_id, "sending", payload=json.dumps(updated, sort_keys=True), expires=prepared.last)
        try:
            receipt = self.chain.send(prepared, self.wallet.hotkey.sign(prepared.unsigned.payload))
        except Refused as err:
            cleaned = {k: v for k, v in saved.items() if k != "attempt"}
            self._set(row_id, "planned", payload=json.dumps(cleaned, sort_keys=True), reason=str(err))
            raise
        if receipt is not None:
            updated["extrinsic"] = {"block_hash": receipt.block_hash, "extrinsic_id": receipt.extrinsic_id}
        self._set(row_id, "unknown", payload=json.dumps(updated, sort_keys=True))
        return self._reconcile_unknown(row_id, updated, prepared.last)

    def _record_confirmed(
        self,
        row_id: int,
        saved: dict[str, Any],
        rows: list[dict[str, Any]],
        returned: dict[int, int],
        confirm_block: int,
        *,
        commit_block: int | None = None,
    ) -> None:
        plan = saved["plan"]
        meta = saved | {"confirmed_block": confirm_block, "confirmed_hash": self.chain.block(confirm_block).hash}
        if commit_block is not None:
            meta |= {"commit_block": commit_block, "commit_block_hash": self.chain.block(commit_block).hash}
        first = not self.chain_rows(plan["round"], plan["mechanism"])
        with transaction(self.db):  # after a kill between two recipients the reading would never become whole
            if first:  # The first confirmation is the one of the round's chain.json. A later tempo does not change it.
                self.db.executemany(
                    "INSERT INTO reading (round, mechanism, uid, hotkey, planned, returned, block) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            plan["round"],
                            plan["mechanism"],
                            r["uid"],
                            r["hotkey"],
                            r["planned"],
                            returned[r["uid"]],
                            confirm_block,
                        )
                        for r in rows
                    ],
                )
            self._set(
                row_id, "confirmed", payload=json.dumps(meta, sort_keys=True), block=commit_block or confirm_block
            )

    def _observation(self, saved: dict, *, expiry: int | None = None) -> tuple[Block, dict, int, tuple | None]:
        """Link one attempt to the same validator, recipients and ciphertext at a final block."""
        plan, attempt = saved["plan"], saved["attempt"]
        head = self._fresh_head()
        if expiry is not None and head.number > expiry:
            head = self.chain.block(expiry)
        keys, view = self._agreed_view(plan["mechanism"], head)
        uid = attempt["validator_uid"]
        if view["owner"] != saved["owner"]:
            raise Refused("W_UNCONFIRMED", "owner changed during publication")
        identity = self.wallet.hotkey.ss58_address, attempt["commit_hex"], attempt["reveal_round"]
        pending = next(((epoch, b) for epoch, hk, b, ct, rr in view["commits"] if (hk, ct, rr) == identity), None)
        if view["validator_uid"] != uid:
            if head.number != expiry or pending is not None or self._could_have_landed(saved):
                raise Refused("W_UNCONFIRMED", "validator changed during publication")
            return head, view, attempt["last_update_before"], None
        last, before = view["last_updates"][uid], attempt["last_update_before"]
        if expiry is not None and last < before:  # Nothing lowers it. Only the events can still rule the call out.
            if head.number != expiry or self._could_have_landed(saved):
                raise Refused("I_CHAIN", f"LastUpdate went back from {before} to {last}")
            return head, view, before, pending
        if last != attempt["last_update_before"] and not self._same_recipients(keys, attempt):
            raise Refused("W_UNCONFIRMED", "recipient changed during publication")
        return head, view, last, pending

    @staticmethod
    def _same_recipients(keys: list[str], attempt: dict) -> bool:
        return all(r["uid"] < len(keys) and keys[r["uid"]] == r["hotkey"] for r in attempt["rows"])

    def _events(self, at: int) -> list[dict]:
        block = self.chain.block(at)
        return self.chain.agreed(lambda link: link.query(("System", "Events"), block=_held(link, block)))

    def _could_have_landed(self, saved: dict) -> bool:
        """A reused validator UID loses its LastUpdate. Check the entire expired signature window."""
        attempt = saved["attempt"]
        index = _mechanism_index(self.chain.network["netuid"], saved["plan"]["mechanism"])
        for at in range(attempt["started"] + 1, attempt["expires"] + 1):
            for event in self._events(at):
                if event["module_id"] != SUBTENSOR:
                    continue
                fields = event["attributes"]
                if event["event_id"] == "TimelockedWeightsCommitted" and tuple(fields[:2]) == (
                    self.wallet.hotkey.ss58_address,
                    index,
                ):
                    return True
                if event["event_id"] == "WeightsSet" and fields[0] == index:
                    return True
        return False

    def _contradicted(self, row_id: int, saved: dict, error: Refused) -> None:
        """The chain shows something else than this attempt. That ends it, but only once neither its signature nor its
        seal can act any more. Until then nothing new is sent, and after that the queue is free for the next plan."""
        if error.code != "W_UNCONFIRMED":
            raise error
        head = self._fresh_head()
        _, view = self._agreed_view(saved["plan"]["mechanism"], head)
        sealed = any(ct == saved["attempt"]["commit_hex"] for _, _, _, ct, _ in view["commits"])
        if sealed or head.number < saved["attempt"]["expires"]:
            raise error
        self._set(row_id, "failed", block=saved.get("commit_block"), reason=str(error))

    def _reconcile_unknown(self, row_id: int, saved: dict[str, Any], expires: int) -> bool:
        """Whether the chain took the call, or it ended otherwise. False: its time is over and it never arrived."""
        try:
            return self._reconcile(row_id, saved, expires)
        except Refused as error:
            self._contradicted(row_id, saved, error)
            return True

    def _reconcile(self, row_id: int, saved: dict[str, Any], expires: int) -> bool:
        attempt = saved["attempt"]
        while True:
            head, view, last, pending = self._observation(saved, expiry=expires)
            if attempt["last_update_before"] < last <= expires:
                if attempt["commit_reveal"]:
                    self._committed(row_id, saved, last, pending)
                else:
                    self._finish(row_id, saved, view, last)
                return True
            if pending is not None or last > expires:
                raise Refused("W_UNCONFIRMED", "another update or wrong LastUpdate")
            if head.number >= expires:
                cleaned = {k: v for k, v in saved.items() if k != "attempt"}
                self._set(
                    row_id,
                    "planned",
                    payload=json.dumps(cleaned, sort_keys=True),
                    reason=f"block {expires} is final without it",
                )
                return False
            self.chain.sleep(self.chain.network["block_seconds"])

    def _committed(self, row_id: int, saved: dict, last: int, pending: tuple | None) -> None:
        block = self.chain.block(last)
        if pending is None:
            # A crash can last beyond the reveal. Authenticate the actual commitment at its original height.
            _, old = self._agreed_view(saved["plan"]["mechanism"], block)
            attempt = saved["attempt"]
            for ep, hk, number, ct, rr in old["commits"]:
                if (hk, number, ct, rr) == (
                    self.wallet.hotkey.ss58_address,
                    last,
                    attempt["commit_hex"],
                    attempt["reveal_round"],
                ):
                    pending = ep, number
                    break
        if pending is None or pending[1] != last:
            raise Refused("W_UNCONFIRMED", "no matching commitment at LastUpdate")
        saved["attempt"]["commit_epoch"] = pending[0]
        meta = saved | {"commit_block": last, "commit_block_hash": block.hash}
        self._set(row_id, "committed", payload=json.dumps(meta, sort_keys=True), block=last)

    def _revealed(self, saved: dict, at: int) -> bool:
        index = _mechanism_index(self.chain.network["netuid"], saved["plan"]["mechanism"])
        expected = (index, self.wallet.hotkey.ss58_address)
        return any(
            tuple(event["attributes"]) == expected
            for event in self._events(at)
            if (event["module_id"], event["event_id"]) == (SUBTENSOR, "TimelockedWeightsRevealed")
        )

    def _reveal_block(self, saved: dict, head: Block, view: dict) -> int | None:
        # Old weights may equal this plan even if the chain dropped the seal. Require the runtime's success event.
        first, last = saved["commit_block"], head.number
        epoch = view["schedule"].get("last_epoch_block", 0)
        if first < epoch <= last and self._revealed(saved, epoch):
            return epoch
        # A late pulse or a restart can put the reveal outside the latest epoch boundary.
        attempt = saved["attempt"]
        while last - first > 1:
            mid = (first + last) // 2
            _, observed = self._agreed_view(saved["plan"]["mechanism"], self.chain.block(mid))
            if any(ct == attempt["commit_hex"] for _, _, _, ct, _ in observed["commits"]):
                first = mid
            else:
                last = mid
        return last if self._revealed(saved, last) else None

    def _finish(self, row_id: int, saved: dict, view: dict, number: int) -> None:
        rows = saved["attempt"]["rows"]
        expected = {r["uid"]: r["expected"] for r in rows}
        if view["weights"] != expected:
            self._set(
                row_id, "failed", block=saved.get("commit_block", number), reason="weights differ from expected upscale"
            )
            return
        self._record_confirmed(row_id, saved, rows, view["weights"], number, commit_block=saved.get("commit_block"))

    def _read_reveal(self, row_id: int, saved: dict[str, Any]) -> bool:
        """One observation. The service must still commit new lists while waiting for an earlier reveal."""
        try:
            return self._look_for_reveal(row_id, saved)
        except Refused as error:
            self._contradicted(row_id, saved, error)
            return True

    def _look_for_reveal(self, row_id: int, saved: dict[str, Any]) -> bool:
        head, view, last, pending = self._observation(saved)
        if last != saved["commit_block"]:
            raise Refused("W_UNCONFIRMED", "LastUpdate changed before reveal")
        if pending is not None:
            return False
        block = self._reveal_block(saved, head, view)
        if block is None:
            self._set(row_id, "failed", block=last, reason="missing successful reveal")
        else:
            self._finish(row_id, saved | {"reveal_block": block}, view, head.number)
        return True
