"""The process with the hotkey (docs/engine.md, section 7).

It opens no port and takes no message. Again and again it reads the engine's database, works out by itself what the
hotkey has to do, does it through the outbox, and leaves the answer as a file that the engine reads. Its own user can
read the engine's files but not write them, and the engine's user can read nothing here but that one folder.
"""

import argparse
import json
import sqlite3
import sys
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import bittensor as bt
from bittensor.keyfiles import KeyfileError
from bittensor.sp_core import Keypair

from spec.codes import Refused
from spec.formats import dump, encode, read_text

from .chain import Chain, First, connect
from .journal import ValidatorConfig, request
from .publisher import Later, Publisher
from .store import ENDED, Store, alone, atomic_write
from .versions import OldRelease, corrected_name, seasons_left, versions


def serve(pub: Publisher, database: Path, cfg: ValidatorConfig, replies: Path, number: int) -> None:
    """Do what one round asks for, and leave the answer once a finalized block shows it."""
    if pub.wallet.hotkey.ss58_address != cfg.validator_hotkey or pub.chain.network != cfg.network:
        raise Refused("W_KEY", "wrong validator or network")
    work = request(database, cfg, pub.chain, number)
    if work is None:
        return
    action, item = work
    dest = replies / str(number)
    if action == "weight":
        if pub.publish(*item, wait_reveal=False):
            atomic_write(dest / "chain.json", dump("chain", pub.chain_rows(number)))
    elif action == "commit":
        text, deadline = item
        answer = {"text": text, "deadline": deadline, "block": pub.commit(text, deadline)}
        atomic_write(dest / (read_text(text)[0] + ".json"), encode(answer))
    else:
        place = corrected_name(number, json.loads(item)["corrects"])
        atomic_write(replies / place / "round.sig", pub.sign(item).encode("ascii"))


def _rounds(database: Path) -> tuple[list[int], list[int]]:
    """The rounds that still move, and those that have a plan."""
    try:
        with Store(database, read_only=True) as store:
            rows = store.rounds_all()
    except (sqlite3.Error, OSError, ValueError) as error:
        raise Refused("W_CHECK", f"the engine's database cannot be read: {error}") from error
    return (
        [row["number"] for row in rows if row["state"] not in ENDED],
        [row["number"] for row in rows if row["state"] in ("published", "weighed")],
    )


def _answer(pub: Publisher, database: Path, cfg: ValidatorConfig, replies: Path, number: int) -> list[dict]:
    try:
        serve(pub, database, cfg, replies, number)
    except Later:
        pass
    except Refused as error:
        return [{"round": number, "level": "alert", "code": error.code, "detail": str(error)}]
    return []


def _ended(cfg: ValidatorConfig, block: int) -> str:
    """Why this release may not send its last vector any more: a newer one has had to plan a round by now (REL-08)."""
    first, p = cfg.network["first_cutoff"], cfg.p
    try:
        seasons_left(cfg.network, (block - first - p["plan_block"]) // p["round_blocks"], p)
    except OldRelease as error:
        return str(error)
    return ""


def tick(pub: Publisher, database: Path, cfg: ValidatorConfig, replies: Path) -> list[dict]:
    """One pass over everything. Returns what somebody has to hear of. No failure hides or stops another."""
    notes = []
    pub.ended = partial(_ended, cfg)
    try:
        moving, planned = _rounds(database)
    except Refused as error:
        moving, planned = [], []
        notes.append({"level": "alert", "code": error.code, "detail": str(error)})
    for number in moving:  # texts and signatures first: they have deadlines
        notes += _answer(pub, database, cfg, replies, number)
    try:
        ended = pub.ended(pub.chain.head().number)
        for number in planned:
            if (replies / str(number) / "chain.json").exists():
                continue
            if pub.read_back(number):  # by an earlier pass, or by a repeat in a later tempo
                atomic_write(replies / str(number) / "chain.json", dump("chain", pub.chain_rows(number)))
            elif number == planned[-1] and not ended:
                notes += _answer(pub, database, cfg, replies, number)
        notes += pub.refresh(cfg.version_key, repeat=not ended)
        if ended:
            notes.append({"level": "page", "code": "W_CHECK", "detail": ended})
    except Refused as error:
        notes.append({"level": "alert", "code": error.code, "detail": str(error)})
    # A monitor sees from the time that this process lives, and from the list what is wrong.
    atomic_write(replies / "publisher.json", encode({"alerts": notes, "at": int(time.time())}))
    return notes


def run(database: Path, cfg: ValidatorConfig, replies: Path, outbox: Path, chain: Chain, wallet) -> None:
    """Pass after pass, until it is stopped. It may be killed at any moment: the next life asks the chain first."""
    with alone(outbox):
        pub, before = Publisher(outbox, chain, wallet), []
        while True:
            notes = tick(pub, database, cfg, replies)
            if notes != before:
                print(
                    json.dumps({"process": "publisher", "alerts": notes}, sort_keys=True), file=sys.stderr, flush=True
                )
            before = notes
            chain.sleep(chain.network["block_seconds"])


def preview(database: Path, cfg: ValidatorConfig, chain: Chain) -> bytes:
    """Every check of the newest plan, without the key, an outbox or a call. The bytes are those of the live plan."""
    _, planned = _rounds(database)
    if not planned:
        raise Refused("W_CHECK", "no round has a plan")
    work = request(database, cfg, chain, planned[-1])
    if work is None:
        raise Refused("W_CHECK", f"round {planned[-1]} was corrected, and its weights are never sent")
    assert work[0] == "weight"
    plans, owner = work[1]
    nobody = SimpleNamespace(hotkey=Keypair(ss58_address=cfg.validator_hotkey))
    pub = Publisher(Path(":memory:"), chain, nobody)
    for plan in plans:
        pub.dry_run(plan, owner)
    return dump("weights", plans)


def add_arguments(parser: argparse.ArgumentParser, networks: dict) -> None:
    parser.add_argument("--network", required=True, choices=networks, help="a network of networks.toml")
    parser.add_argument("--db", type=Path, required=True, help="the engine's database; it is only read")
    parser.add_argument("--rounds", type=Path, required=True, help="the engine's folder of round files; only read")
    parser.add_argument("--outbox", type=Path, required=True, help="this process's own database")
    parser.add_argument("--replies", type=Path, required=True, help="the folder in which the engine finds the answers")
    parser.add_argument("--wallet", required=True, help="name of the wallet; only its hotkey may be on this machine")
    parser.add_argument("--wallet-hotkey", default="default")
    parser.add_argument("--wallet-path", default="~/.bittensor/wallets")
    parser.add_argument("--dry-run", action="store_true", help="check the newest plan, print it and send nothing")


def run_cli(args: argparse.Namespace, networks: dict) -> int:
    network = networks[args.network]
    wallet = bt.Wallet(name=args.wallet, hotkey=args.wallet_hotkey, path=args.wallet_path)
    try:
        hotkey = (wallet.hotkeypub if args.dry_run else wallet.hotkey).ss58_address
        if not args.dry_run and wallet.coldkey_file.exists_on_device():
            print("a coldkey lies beside the hotkey: it never belongs on this machine", file=sys.stderr)
            return 2
        cfg = ValidatorConfig(
            network_name=args.network,
            network=network,
            versions=versions(args.network),
            validator_hotkey=hotkey,
            rounds_dir=args.rounds,
        )
        if args.dry_run:
            print(preview(args.db, cfg, Chain(network)).decode(), end="")
            return 0
        run(args.db, cfg, args.replies, args.outbox, Chain(network, partial(connect, pages=First)), wallet)
    except Refused as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, KeyfileError) as error:
        print(error, file=sys.stderr)
        return 2
    return 0
