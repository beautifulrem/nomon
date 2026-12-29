"""What the hotkey is asked to do, written down before it is done.

docs/engine.md, section 7. The publisher is the only process with the hotkey, and this is its memory: a database of
its own. A state is on disk before the call that it describes leaves. A process that dies at any moment therefore
finds out from the chain what became of the call, and signs nothing a second time before it knows.

A text uses five of the states of section 7: `planned`, `sending`, `unknown`, `confirmed` and `failed`. We look at
finalized blocks only, where `included`, `final` and `confirmed` are one observation. The weight plans of WP-19 fit
the same table, with a kind of their own, round and mechanism as key, and the vector as payload.
"""

import json
import sqlite3
from pathlib import Path
from typing import Any

from bittensor.sp_core import Keypair

from spec.codes import Refused
from spec.formats import digest, load, read_text

from .fetch import _read_regular
from .versions import corrected_name

TABLE = """
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,   -- commit, sign or weight
    key TEXT NOT NULL,    -- the text, or the hash that was signed: the same request has the same key
    deadline INTEGER,     -- the last block that counts
    state TEXT NOT NULL,
    payload TEXT,         -- what the hotkey signed for: the fields of the commitment; or the signature itself
    expires INTEGER,      -- the last block that can hold what was sent
    block INTEGER,        -- where it stands on chain
    reason TEXT,          -- why it is not on chain
    UNIQUE (kind, key)
) STRICT
"""
OWNER = "CREATE TABLE IF NOT EXISTS owner (genesis TEXT NOT NULL, netuid INTEGER NOT NULL, hotkey TEXT NOT NULL) STRICT"
LETTERS = "lts"  # the texts of a validator, in the order of their fields
SIGNED_KINDS = ("round", "receipt", "run")


class Pending(Exception):
    """The engine has saved the request. Let its next step look for the reply again."""


class Replies:
    """Read only the files returned by the signer. No access to its SQLite file or wallet."""

    def __init__(self, folder, cfg):
        self.folder = folder
        self.limit = cfg.p["max_round_file_bytes"]
        self.key = Keypair(ss58_address=cfg.validator_hotkey)

    def _read(self, number, name):
        try:
            return _read_regular(self.folder / str(number) / name, self.limit, "F_SIZE")
        except FileNotFoundError:
            raise Pending from None

    def commit(self, text, deadline):
        letter, number, *_ = read_text(text)
        row = json.loads(self._read(number, letter + ".json"))
        if (row["text"], row["deadline"]) != (text, deadline):
            raise Refused("I_CHAIN", "publisher confirmed a different request")
        block = row["block"]
        if block is not None and (type(block) is not int or not 0 < block <= deadline):
            raise Refused("I_CHAIN", "publisher returned a late or invalid commitment")
        return block

    def sign(self, data):
        summary = load("round", data, self.limit)
        signature = self._read(corrected_name(summary["round"], summary["corrects"]), "round.sig").decode("ascii")
        if not self.key.verify(bytes.fromhex(digest("round", data)), bytes.fromhex(signature)):
            raise Refused("C_MISMATCH", "publisher signed a different round")
        return signature


class Outbox:
    def __init__(self, path: Path, chain: Any, wallet: Any):
        """`chain` is a `nomon.chain.Chain`, `wallet` has the hotkey. One process at a time writes the file."""
        self.chain, self.wallet = chain, wallet
        self.db = sqlite3.connect(path, autocommit=True)  # every statement is on disk when it returns
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = FULL")
        self.db.execute(TABLE)
        self.db.execute(OWNER)
        # What stands here would pay or bind another validator, or this one on another chain.
        mine = (chain.network["genesis"], chain.network["netuid"], wallet.hotkey.ss58_address)
        empty = "INSERT INTO owner SELECT ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM owner UNION ALL SELECT 1 FROM outbox)"
        self.db.execute(empty, mine)
        if self.db.execute("SELECT * FROM owner").fetchall() != [mine]:
            raise Refused("W_KEY", f"the outbox {path} belongs to another network, subnet or hotkey, or names none")

    def commit(self, text: str, deadline: int) -> int | None:
        """Put a text of a validator on chain by the block `deadline`, with its other texts beside it.

        Returns the block in which it stands, once that block is final. None: it is not on chain and never will be,
        because its deadline has passed. Refused with `I_CHAIN`: not yet, call again. The same text gets the same
        answer in every call, the deadline of the first call counts, and one call signs at most once. A round has one
        text of each letter: another one is refused with `I_LIST`, because the first may be on chain.

        A call can take about 7 minutes. A signature that an earlier life left open has to be on chain or void first,
        and then its own: each is good for 16 blocks, and only a finalized block ends the wait.
        """
        if read_text(text)[0] not in LETTERS:
            raise Refused("C_FORMAT", "not a text of a validator")
        name, round_, _ = text.split("|", 2)
        other = "SELECT 1 FROM outbox WHERE kind = 'commit' AND key GLOB ? AND key != ?"
        if self.db.execute(other, (f"{name}|{round_}|*", text)).fetchone():
            raise Refused("I_LIST", f"another {name} of round {round_} was asked for before")
        new = "INSERT OR IGNORE INTO outbox (kind, key, deadline, state) VALUES ('commit', ?, ?, 'planned')"
        self.db.execute(new, (text, deadline))
        # What an earlier life or call may have sent is settled first: the chain has to show it or rule it out.
        open_ = "SELECT id, payload, expires FROM outbox WHERE kind = 'commit' AND state IN ('sending', 'unknown')"
        for row, payload, expires in self.db.execute(open_).fetchall():
            self._set(row, "unknown")
            self._read_back(row, json.loads(payload), expires)

        mine = "SELECT id, deadline, state, block, reason FROM outbox WHERE kind = 'commit' AND key = ?"
        row, deadline, state, block, reason = self.db.execute(mine, (text,)).fetchone()
        if state == "planned":
            self._try(row, text, deadline)
            _, _, state, block, reason = self.db.execute(mine, (text,)).fetchone()
        if state == "planned":
            raise Refused("I_CHAIN", f"not on chain yet: {reason}")
        return block

    def sign(self, data: bytes, kind: str = "round") -> str:
        """Sign a domain-separated round, receipt or single-sample read-back (docs/formats.md, section 5).

        The hash is made here and not by the caller. A long call of the hotkey is signed through its 32-byte hash as
        well, so a signer that takes 32 bytes from outside signs a call that somebody else chose.
        """
        if kind not in SIGNED_KINDS:
            raise ValueError(f"cannot sign {kind!r}")
        key = digest(kind, data)
        known = self.db.execute("SELECT payload FROM outbox WHERE kind = 'sign' AND key = ?", (key,)).fetchone()
        if known:
            return known[0]
        signature = self.wallet.hotkey.sign(bytes.fromhex(key)).hex()
        new = "INSERT INTO outbox (kind, key, state, payload) VALUES ('sign', ?, 'confirmed', ?)"
        self.db.execute(new, (key, signature))
        return signature

    def _set(self, row: int, state: str, payload=None, expires=None, block=None, reason=None) -> None:
        """Every change of a state goes through here."""
        kept = "payload = coalesce(?, payload), expires = coalesce(?, expires)"
        change = f"UPDATE outbox SET state = ?, {kept}, block = ?, reason = ? WHERE id = ?"
        self.db.execute(change, (state, payload, expires, block, reason, row))

    def _try(self, row: int, text: str, deadline: int) -> None:
        """Sign and send a planned text once, if that can still be in time."""
        hotkey = self.wallet.hotkey.ss58_address
        stands = self._stands(hotkey)
        fields = fields_with(text, stands["fields"])
        if stands["fields"] == fields and stands["block"] <= deadline:
            return self._set(row, "confirmed", block=stands["block"])
        prepared = self.chain.prepare(hotkey, fields, deadline + 1)
        if prepared is None:
            return self._set(row, "failed", reason="its deadline has passed")
        self._set(row, "sending", payload=json.dumps(fields), expires=prepared.last)
        try:
            answered = self.chain.send(prepared, self.wallet.hotkey.sign(prepared.unsigned.payload))
        except Refused as error:
            self._set(row, "planned", reason=str(error))
            raise
        if not answered:
            self._set(row, "unknown")
        self._read_back(row, fields, prepared.last)

    def _fresh_head(self):
        """Never act on a finalized head behind what this outbox has already seen."""
        head = self.chain.head()
        newest = self.db.execute("SELECT max(block) FROM outbox").fetchone()[0] or 0
        if head.number < newest:  # they would show the commitment without our last text
            raise Refused("I_CHAIN", f"the endpoints are at block {head.number}, behind our own block {newest}")
        return head

    def _stands(self, hotkey: str) -> dict:
        mine = (one for one in self.chain.commitments(self._fresh_head()) if one["hotkey"] == hotkey)
        return next(mine, {"block": 0, "fields": []})

    def _read_back(self, row: int, fields: list[list], expires: int) -> None:
        block = self.chain.landed(self.wallet.hotkey.ss58_address, fields, expires)
        if block is None:
            self._set(row, "planned", reason=f"block {expires} is final without it")
        else:
            self._set(row, "confirmed", block=block)


def fields_with(text: str, stands: list[list]) -> list[list]:
    """The commitment of a validator with one text renewed. The chain keeps one commitment per hotkey, so the texts
    that are not written again would be gone. Anything else in it is not ours to keep."""
    texts = {}
    for kind, data, _ in stands:
        try:
            old = bytes.fromhex(data).decode()
            letter = read_text(old)[0]
        except ValueError:  # not UTF-8, or no text of ours
            continue
        if kind == "raw" and letter in LETTERS:
            texts[letter] = old
    texts[read_text(text)[0]] = text
    return [["raw", texts[letter].encode().hex(), None] for letter in LETTERS if letter in texts]
