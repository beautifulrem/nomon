"""Does a time-locked commitment open when it should, and not before? (X12)

    uv run research/time-lock/seals.py series <wallet> <hotkey>   five seals of 1 to 16 hours, then hash first: 31 hours
    uv run research/time-lock/seals.py long <wallet> <hotkey>     one seal of three days, overwritten after one day

Signs with the hotkey, which must be registered on our testnet subnet; BT_WALLET_PATH names the wallets. Every step is
a line in seals.jsonl. A run that stopped, also because the chain was away for long, goes on after the last line when it
is started again. The file belongs to one run of each kind: move it away before another hotkey or network.
"""

import hashlib
import json
import os
import sys
import time
import tomllib
from pathlib import Path

import bittensor as bt
import bittensor_core
from bittensor import timelock

HERE = Path(__file__).resolve().parent
LOG = HERE / "seals.jsonl"
NETWORK = tomllib.loads((HERE.parent.parent / "networks.toml").read_text())["testnet"]
HOUR = 3_600
BLOCK = NETWORK["block_seconds"]
LONGEST_CLAIM = 422  # formats.md, section 2: three domains and an address of 300 bytes


class Chain:
    """One hotkey on our subnet. A connection that broke is opened again."""

    def __init__(self, wallet: bt.Wallet):
        self.wallet, self.hotkey, self.netuid = wallet, wallet.hotkey.ss58_address, NETWORK["netuid"]
        self.connect()

    def connect(self) -> None:
        self.sub = bt.Subtensor(network=NETWORK["endpoints"][0])
        if self.sub.query(("System", "BlockHash"), [0]) != NETWORK["genesis"]:
            sys.exit("this is another chain")

    def ask(self, question):
        for wait in (1, 5, 20, 60, 180, 600):
            try:
                return question(self.sub)
            except Exception as error:  # noqa: BLE001 - whatever broke, a new connection is the answer
                print("read again:", repr(error)[:160], flush=True)
                time.sleep(wait)
                self.connect()
        sys.exit("the chain does not answer")

    def read(self, pallet: str, item: str, *key, block: int | None = None):
        return self.ask(lambda sub: sub.query((pallet, item), list(key), block=block))

    def final(self) -> int:
        return self.ask(lambda sub: sub.finalized_block)

    def clock(self, block: int | None = None) -> float:
        return self.read("Timestamp", "Now", block=block) / 1_000

    def commit(self, field: dict) -> int:
        call = bt.calls.Commitments.set_commitment(netuid=self.netuid, info={"fields": [field] if field else []})
        result = self.sub.submit_call(call, self.wallet, signer="hotkey")
        if not result.success:
            sys.exit(f"the chain refused: {result.message}")
        return int(str(result.extrinsic_id).split("-")[0])


def events(name: str) -> dict[str, dict]:
    lines = LOG.read_text().splitlines() if LOG.exists() else []
    return {row["event"]: row for row in map(json.loads, lines) if row["name"] == name}


def log(name: str, event: str, **more) -> dict:
    row = {"name": name, "event": event, "at": round(time.time(), 1), **more}
    with LOG.open("a") as f:
        f.write(json.dumps(row) + "\n")
    print(row, flush=True)
    return row


def claim(name: str, hotkey: str) -> bytes:
    text = f"n1r|anw|{hashlib.sha256(name.encode()).hexdigest()}|{hotkey}|https://example.org/"
    return text.ljust(LONGEST_CLAIM, "x").encode()


def open_seal(chain: Chain, sealed: bytes, drand_round: int) -> tuple[bytes | None, str]:
    """What a reader does: the round's signature from the chain, or else from drand, then local arithmetic."""
    pulse = chain.read("Drand", "Pulses", drand_round)
    try:
        signature = pulse["signature"][2:] if pulse else bittensor_core.get_signature_for_round(drand_round)
        envelope = compact(len(sealed)) + sealed + drand_round.to_bytes(8, "little")
        return bytes(bittensor_core.decrypt_with_signature(envelope, signature)), "chain" if pulse else "drand"
    except ValueError as error:
        return None, str(error)[:200]


def compact(n: int) -> bytes:
    """A SCALE length from 64 to 16,383."""
    return (n << 2 | 1).to_bytes(2, "little")


def seal(chain: Chain, name: str, hours: int) -> None:
    """Commit, try to read too early, read as soon as possible, and see when the chain itself opens it."""
    have, text = events(name), claim(name, chain.hotkey)
    if "sealed" not in have:
        block = chain.final()
        now, target = chain.clock(block), block + hours * HOUR // BLOCK
        locked = timelock.encrypt(text, reveal_at=now + hours * HOUR)
        field = {"TimelockEncrypted": {"encrypted": locked.encrypted, "reveal_round": locked.reveal_round}}
        included = chain.commit(field)
        stored = chain.read("Commitments", "CommitmentOf", chain.netuid, chain.hotkey)["info"]["fields"][0]
        sealed = stored["TimelockEncrypted"]["encrypted"]
        have["sealed"] = log(
            name,
            "sealed",
            block=included,
            guessed_block=target,
            guessed_time=now + hours * HOUR,
            drand_round=locked.reveal_round,
            opens=locked.reveal_at.timestamp(),
            claim_bytes=len(text),
            sealed_bytes=len(sealed) // 2 - 1,
            sealed=sealed,
        )
    mine = have["sealed"]
    sealed, number = bytes.fromhex(mine["sealed"][2:]), mine["drand_round"]
    if "early" not in have:
        early, why = open_seal(chain, sealed, number)
        log(name, "early", seconds_before=round(mine["opens"] - time.time()), opened=early is not None, answer=why)


def follow(chain: Chain, name: str) -> None:
    """From just before the time of a seal until our reader and the chain have both opened it."""
    have, text = events(name), claim(name, chain.hotkey)
    mine = have["sealed"]
    sealed, number = bytes.fromhex(mine["sealed"][2:]), mine["drand_round"]
    time.sleep(max(0, mine["opens"] - 15 - time.time()))
    if "just before" not in have and time.time() < mine["opens"]:
        early, why = open_seal(chain, sealed, number)
        log(
            name, "just before", seconds_before=round(mine["opens"] - time.time()), opened=early is not None, answer=why
        )
    while "opened" not in have:
        content, how = open_seal(chain, sealed, number)
        if content is not None:
            late = round(time.time() - mine["opens"], 1)
            have["opened"] = log(name, "opened", seconds_late=late, by=how, right=content == text)
        elif time.time() > mine["opens"] + HOUR:
            have["opened"] = log(name, "opened", seconds_late=None, by=how, right=False)
        time.sleep(1)


def chain_opens(chain: Chain, name: str) -> None:
    """The block in which the chain opened a seal that nobody overwrote."""
    mine, text = events(name)["sealed"], claim(name, chain.hotkey)
    while "revealed" not in events(name):
        rows = chain.read("Commitments", "RevealedCommitments", chain.netuid, chain.hotkey) or []
        for content, block in rows:
            if text in bytes.fromhex(content[2:]) if content.startswith("0x") else text.decode() in content:
                log(name, "revealed", block=block, seconds_late=round(chain.clock(block) - mine["opens"], 1))
                break
        else:
            if time.time() > mine["opens"] + HOUR:
                log(name, "revealed", block=None, seconds_late=None)
            time.sleep(BLOCK)


def slip(chain: Chain, name: str) -> None:
    """How late the guessed block came."""
    mine = events(name)["sealed"]
    while "block came" not in events(name):
        if chain.final() >= mine["guessed_block"]:
            came = chain.clock(mine["guessed_block"])
            log(name, "block came", seconds_late=round(came - mine["guessed_time"], 1))
        else:
            time.sleep(BLOCK)


def series(chain: Chain) -> None:
    for hours in (1, 2, 4, 8, 16):
        name = f"{hours}h"
        if "block came" not in events(name):
            seal(chain, name, hours)
            follow(chain, name)
            chain_opens(chain, name)
            slip(chain, name)
    name, text = "hash first", claim("hash first", chain.hotkey)
    if "hash" not in events(name):
        digest = f"n1c|{hashlib.sha256(text).hexdigest()}".encode()
        log(name, "hash", block=chain.commit({f"Raw{len(digest)}": digest}), bytes=len(digest))
    if "claim" not in events(name):
        block = chain.commit({"BigRaw": text})
        stored = chain.read("Commitments", "CommitmentOf", chain.netuid, chain.hotkey)["info"]["fields"][0]
        log(name, "claim", block=block, bytes=len(text), stored=str(stored)[:60])


def long(chain: Chain) -> None:
    name = "72h"
    seal(chain, name, 72)
    mine = events(name)["sealed"]
    if "overwritten" not in events(name):
        time.sleep(max(0, mine["at"] + 24 * HOUR - time.time()))
        block = chain.commit({"Raw3": b"new"})
        log(
            name,
            "overwritten",
            block=block,
            indexed=(chain.netuid, chain.hotkey) in chain.read("Commitments", "TimelockedIndex"),
        )
    follow(chain, name)
    if "archive" not in events(name):
        old = chain.read("Commitments", "CommitmentOf", chain.netuid, chain.hotkey, block=mine["block"])
        same = old["info"]["fields"][0]["TimelockEncrypted"]["encrypted"] == mine["sealed"]
        log(name, "archive", same=same)
    slip(chain, name)


if __name__ == "__main__":
    kind, wallet, hotkey = sys.argv[1:]
    {"series": series, "long": long}[kind](
        Chain(bt.Wallet(name=wallet, hotkey=hotkey, path=os.environ["BT_WALLET_PATH"]))
    )
