"""The process that runs the rounds, `nomon engine` (docs/engine.md, section 5).

It holds no key and opens no port. What has to be signed stands in its database, where `nomon publisher` finds it, and
the answers come back as files. It may be killed at any moment: the next life goes on from the last saved state.
"""

import argparse
import hashlib
import json
import os
import signal
import socket
import sys
import tempfile
import time
import traceback
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from spec.codes import Refused
from spec.cost import unpacker_share
from spec.entries import cutoff_block
from spec.formats import DOMAINS, encode

from .chain import Chain
from .fetch import local
from .jail import JailRefused
from .job import CannotStart, File, Runner, check_codec, find_runner
from .outbox import Replies
from .peers import StaticPeers
from .round import RoundConfig, RoundEngine
from .sources.tasks import SUBNETS, Stumbles, candidates_of, read_recorded, read_subnet_lists
from .store import Store, alone, atomic_write
from .versions import OldRelease, versions

ENDED = ("weighed", "missed", "void")
WATCHED = (
    "catch_up_failed",
    "check_differs",
    "not_understood",
    "nothing_understood",
    "peer_unreadable",
    "round_differs",
    "unclear_results",
    "unconfirmed",
)  # events that a person has to look at
RECENT = 3  # rounds for which such an event stays an alert


def recorded(days: Path, p: dict[str, int]) -> Callable[..., list[dict]]:
    """The candidates of a round, from the folders of the recorders. An old row can show that a version is not new."""

    def feed(cutoff: int, close: int, stumbles: Stumbles) -> list[dict]:
        folders = sorted(folder for folder in days.iterdir() if folder.is_dir())
        read = partial(read_subnet_lists, folders, cutoff_time=cutoff, close_time=close, stumbles=stumbles)
        lists = {name: read(name) for name in SUBNETS}
        rows = read_recorded(folders)
        return candidates_of(rows, cutoff, close_time=close, accepted_models=lists, stumbles=stumbles, p=p)

    return feed


def reviewed(file: Path) -> set[str]:
    """The manifest hashes of the bundles whose code a person has read, one in a line. `#` begins a comment."""
    words = (line.partition("#")[0].strip() for line in file.read_text().splitlines())
    return {word for word in words if word}


def start_lines(folders: dict[str, Path], runner: Runner, p: dict[str, int], *, without_jail: bool) -> dict[str, dict]:
    """Our own bundle of each domain, checked by the runner. So a machine without a working jail ends here."""
    out = {}
    for domain, folder in folders.items():
        letters, manifest = local(folder, None, p)
        if domain[0] not in letters:
            raise Refused("B_MANIFEST", f"{folder} does not enter {domain}")
        doc = json.loads((folder / "manifest.json").read_bytes())
        modules = {name: File(folder / name, **doc["files"][name]) for name in ("pack.wasm", "unpack.wasm")}
        with tempfile.TemporaryDirectory(prefix="nomon-check-") as work:
            checked = check_codec(runner, modules, Path(work), p, without_jail=without_jail)
        if checked["code"] != "ok":
            raise Refused(checked["code"], f"the runner refuses the start line in {folder}")
        charged = unpacker_share(checked["compressed"], p)
        out[domain] = {"manifest": manifest, "dir": folder, "charged_bytes": charged, "terms": doc["terms"]}
    return out


def tick(engine: RoundEngine) -> list[dict]:
    """One pass over the next round and all that move. Returns what somebody has to hear of. No failure of one round
    stops another: a release whose rules have ended still finishes the last round that it may judge."""
    rows, first, p = engine.store.rounds_all(), engine.cfg.network["first_cutoff"], engine.cfg.p
    moving = {row["number"]: row["state"] for row in rows if row["state"] not in ENDED}
    notes: list[dict] = []
    next_look, engine.unread = 0.0, (0, 0)

    def go(number: int, may: Callable[[int], bool] = lambda _: True, move: Callable[[int], str] = engine.run) -> None:
        try:
            if may(number):
                move(number)
        except Exception as error:  # noqa: BLE001 - a fault of ours in one round may not cost the others their deadlines
            code = getattr(error, "code", type(error).__name__)
            level = "page" if isinstance(error, OldRelease) else "alert"
            note = {"round": number, "level": level, "code": code, "detail": str(error)[:500]}
            if note not in notes:
                notes.append(note)
                if not isinstance(error, (Refused, JailRefused, CannotStart, OldRelease, OSError)):
                    traceback.print_exc()

    def since_cutoff(number: int) -> int:
        return engine.chain.head().number - cutoff_block(number, first, p)

    def opening(number: int) -> bool:
        """Whether claims of this round can open now, and we are the one who fetches them."""
        return engine.cfg.is_list_maker and 0 <= since_cutoff(number) <= p["open_blocks"]

    def look() -> None:
        """The jobs of a round take hours. Meanwhile the blocks of the next one have to be read, its claims open, and
        hosts have to be asked. That takes some seconds on a public endpoint, and ten minutes if a host is slow. The
        jobs then get as much time, and at least five blocks, before the next look: a miner with many slow hosts takes
        no more than half of it."""
        nonlocal next_look
        if (began := engine.elapsed()) < next_look:
            return
        newest = len(engine.store.rounds_all())
        for number in range(max(0, newest - 1), newest + 1):
            go(number, lambda number: since_cutoff(number) <= p["open_blocks"])
        next_look = engine.elapsed() + max(5 * engine.cfg.network["block_seconds"], engine.elapsed() - began)

    engine.before_job = look
    # A draw has an hour, and begins when the claims of the next round begin to open. So it goes first, and no host of
    # a miner, which may take ten minutes for an answer, is asked before its text is on chain.
    drawing = [number for number, state in moving.items() if state == "listed"]
    for number in drawing:
        go(number)
    waits = any(row["state"] == "listed" for row in engine.store.rounds_all())
    # The cutoff of the next round is the block of that draw and may come at this moment. One step opens no claim.
    go(len(rows), lambda number: not (waits and opening(number)), engine.step if waits else engine.run)
    for number in sorted(moving.keys() - drawing, reverse=True):  # the newest has the nearest deadline
        go(number, lambda number: not (waits and opening(number)))
    for number in range(max(0, len(rows) - RECENT), len(rows)):
        for event in engine.store.reconstruct_round(number)["events"]:
            if event["code"] in WATCHED:
                notes.append({"round": number, "level": "alert", "code": event["code"], "detail": event["detail"]})
    missing, seconds = engine.unread
    if missing:
        detail = f"{missing} blocks are not read yet, which takes about {seconds // 60 + 1} minutes"
        notes.append({"level": "alert", "code": "blocks_missing", "detail": detail})
    for entry in engine.store.all_commitments():
        if entry["state"] == "fetched" and entry["manifest"] not in engine.cfg.reviewed:
            detail = f"{entry['manifest']} of {entry['hotkey']} waits until somebody has read its code"
            notes.append({"level": "alert", "code": "entry_unread", "detail": detail})
    return notes


def beat() -> None:
    """Tell systemd that the loop lives. After WatchdogSec= without a word it ends this process and starts another."""
    if place := os.environ.get("NOTIFY_SOCKET"):
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as line:
            line.sendto(b"WATCHDOG=1", place.replace("@", "\0", 1) if place.startswith("@") else place)


def run(engine: RoundEngine, home: Path) -> None:
    """Pass after pass, until SIGTERM. A job that runs then is finished and saved. No other one begins, nor does another
    look at the chain: the first pass after a cutoff reads some thousand blocks, one by one."""
    asked: list[int] = []
    last = 0.0
    signal.signal(signal.SIGTERM, lambda number, _: asked.append(number))
    before: list[dict] = []

    def alive(notes: list[dict]) -> None:
        # A monitor sees from the time that this process lives, and from the list what is wrong.
        nonlocal last
        last = time.monotonic()
        beat()
        atomic_write(home / "engine.json", encode({"alerts": notes, "at": int(time.time())}))

    def one_step(call: Callable) -> Callable:
        def begin(*args: Any, **kwargs: Any) -> Any:
            if asked:
                raise SystemExit(0)
            if time.monotonic() - last > 10:
                alive(before)
            return call(*args, **kwargs)

        return begin

    engine.job_runner, engine.codec_checker = one_step(engine.job_runner), one_step(engine.codec_checker)
    engine.chain.block = one_step(engine.chain.block)
    engine._download_once = one_step(engine._download_once)
    alive(before)
    while not asked:
        engine.cfg.reviewed = reviewed(home / "reviewed.txt")
        notes = tick(engine)
        alive(notes)
        if notes != before:
            print(json.dumps({"process": "engine", "alerts": notes}, sort_keys=True), file=sys.stderr, flush=True)
        before = notes
        engine.chain.sleep(engine.chain.network["block_seconds"])


def add_arguments(parser: argparse.ArgumentParser, networks: dict) -> None:
    parser.add_argument("--network", required=True, choices=networks, help="a network of networks.toml")
    parser.add_argument("--hotkey", required=True, help="address of this validator, as in networks.toml")
    parser.add_argument(
        "--home",
        type=Path,
        required=True,
        help="folder of this process, with the bundle of each start line in start/<domain> and the list reviewed.txt",
    )
    parser.add_argument("--replies", type=Path, required=True, help="the folder with the publisher's answers")
    parser.add_argument("--recorded", type=Path, required=True, help="the recorders' folder of days; only read")
    parser.add_argument("--without-jail", action="store_true", help="run codecs without the Linux jail: only our own")


def _build(args: argparse.Namespace, network: dict, store: Store) -> RoundEngine:
    if args.hotkey not in [row["hotkey"] for row in network["validators"]]:
        raise Refused("W_KEY", f"{args.hotkey} is no validator of {args.network} in networks.toml")
    home, known = args.home, versions(args.network)
    p = known[-1].p
    peers, runner = StaticPeers(network, args.hotkey, home / "public", p), find_runner()
    starts = {domain: home / "start" / domain for domain in DOMAINS}
    cfg = RoundConfig(
        network_name=args.network,
        network=network,
        versions=known,
        start_bundles=start_lines(starts, runner, p, without_jail=args.without_jail),
        validator_hotkey=args.hotkey,
        rounds_dir=home / "rounds",
        results_dir=home / "results",
        private_bundles=home / "private",
        public_mirror=home / "public",
        without_jail=args.without_jail,
        runner_hash=hashlib.sha256(runner.program.read_bytes()).hexdigest(),
    )
    return RoundEngine(
        cfg,
        store,
        Chain(network),
        Replies(args.replies, cfg),
        runner,
        source_feed=recorded(args.recorded, p),
        peer_reader=peers,
    )


def run_cli(args: argparse.Namespace, networks: dict) -> int:
    database = args.home / "engine.db"
    try:
        with alone(database), Store(database) as store:
            run(_build(args, networks[args.network], store), args.home)
    except (Refused, JailRefused, CannotStart) as error:
        print(error, file=sys.stderr)
        return 1
    except OSError as error:
        print(error, file=sys.stderr)
        return 2
    return 0
