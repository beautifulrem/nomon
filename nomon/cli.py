"""The commands of `nomon`. Each prints what it did and ends with 0.

It ends with 1 when it was refused: the line that it then prints begins with a reason code of docs/formats.md, section
11. It ends with 2 when it could not start, because the command, the folder or the wallet is not right.

Until there is a release (WP-57), the commands run from a checkout of the repository, as `uv run nomon`: rules.toml and
networks.toml are read from there, and a built package does not carry them.
"""

import argparse
import importlib
import json
import sqlite3
import sys
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import bittensor as bt
from bittensor.keyfiles import KeyfileError

from spec.codes import Refused
from spec.entries import cutoff_block, drand_round_at, drand_time, enter, is_entry, round_of, season
from spec.formats import DOMAINS, dump, read_preference, write_text
from spec.params import load
from spec.steering import season_at

from . import bench, correct, engine, signer
from .chain import SIGNED_BLOCKS, Chain, seal
from .fetch import local
from .jail import JailRefused
from .job import CannotStart, find_runner
from .preferences import Log, write
from .score import score, show
from .status import format_status, query_round, read_status
from .versions import at, versions

NETWORKS = Path(__file__).resolve().parent.parent / "networks.toml"


def submit(chain: Chain, p: dict[str, int], folder: Path, address: str, wallet: bt.Wallet) -> int:
    """Seal the claim for the bundle in `folder`, which will be served at `address`, and put it on chain.

    Returns the round that the entry belongs to. The checks are those of the validators, on the miner's side.
    """
    hotkey = wallet.hotkey.ss58_address
    domains, manifest = local(folder, hotkey, p)
    claim = write_text("r", domains, manifest, hotkey, address)

    first, block_seconds = chain.network["first_cutoff"], chain.network["block_seconds"]
    head = chain.head()
    # Asked again after every wait: who wakes up later than planned is in another round, or too close once more.
    while (cutoff := cutoff_block(round_of(head.number, first, p), first, p)) - head.number < 2 * SIGNED_BLOCKS:
        print(f"Cutoff {cutoff} is too close. Waiting for the next round.")
        while head.number < cutoff:
            time.sleep(block_seconds)
            head = chain.head()
    round_ = round_of(head.number, first, p)

    when = head.time + (cutoff - head.number) * block_seconds
    sealed_blocks = p["sealed_rounds"] * p["round_blocks"]
    opens = drand_round_at(when + (sealed_blocks + p["reveal_reserve_blocks"]) * block_seconds)
    fields = [["sealed", seal(claim.encode(), opens), opens]]
    before = [
        round_of(row["block"], first, p)
        for row in chain.commitments(head)
        if row["hotkey"] == hotkey and is_entry(row["fields"])
    ]
    entered = any(earlier < round_ and season(earlier, p) == season(round_, p) for earlier in before)
    enter(fields, hotkey in chain.hotkeys(head), entered, when, block_seconds, p)
    block = chain.commit(wallet, fields, cutoff)

    late = when + (sealed_blocks + p["open_blocks"]) * block_seconds
    print(f"Your entry for round {round_} is on chain since block {block}. Its cutoff is block {cutoff}.")
    print(f"It opens by itself at {_utc(drand_time(opens))}.")
    print(f"From then until {_utc(late)} the four files have to be at {address}/")
    return round_


def prefer(chain: Chain, p: dict[str, int], name: str, shares: dict[str, int], send: bool, wallet: bt.Wallet) -> None:
    """Show the preference that a staker would state now. With `send`, sign it with the coldkey and put it on chain as a
    remark, where every validator reads it. The checks are those of the validators."""
    network, coldkey, head = chain.network, wallet.coldkeypub.ss58_address, chain.head()
    if head.number < (seen := network["first_cutoff"] - p["round_blocks"]):
        raise Refused("I_CHAIN", f"too early: the first round reads what is said from block {seen} on")
    text = write(network, p, head.number, shares)
    until = read_preference(text)["until"]
    when = _utc(head.time + (until - head.number) * network["block_seconds"])
    print(f"{text}\n")
    print(f"Network {name}, genesis {network['genesis']}, subnet {network['netuid']}. Coldkey {coldkey}.")
    print(f"The fee is about {chain.remark_fee(coldkey, text) / 10**9:.9f} TAO.")
    print(f"It has to be on chain by block {until}, about {when}.")
    print(f"It then counts from season {season_at(until, network['first_cutoff'], p) + 1} on, until a newer one.")
    if not send:
        print("Nothing was signed. To state it, add --send, or send the text with this coldkey in another program, as")
        print(f"System.remark_with_event. Its bytes: 0x{text.encode().hex()}")
        return
    if (key := wallet.coldkey).ss58_address != coldkey:
        raise Refused("P_SIGNATURE", f"the coldkey of this wallet is not {coldkey}")
    # Unlocking may have taken a while.
    Log(network, p).take(chain, chain.head(), coldkey, text, None)
    print("Signing and sending once. It takes a few minutes until the result is final.", flush=True)
    block = chain.remark(key, text, until)
    if block is None:
        raise Refused("I_CHAIN", "the remark is not on chain, and its signature is void. Nothing was sent again")
    print(f"Your preference is on chain since block {block}.")


def _share(word: str) -> tuple[str, int]:
    domain, ppm = word.split("=")
    return domain, int(ppm)


def _shares(pairs: list[tuple[str, int]]) -> dict[str, int]:
    shares: dict[str, int] = {}
    for domain, ppm in pairs:
        if domain in shares:
            raise Refused("P_FORMAT", f"{domain} was named twice")
        shares[domain] = ppm
    return shares


def _utc(moment: int) -> str:
    return datetime.fromtimestamp(moment, UTC).strftime("%Y-%m-%d %H:%M UTC")


def try_out(args: argparse.Namespace) -> int:
    """Run one codec on one update and print what it costs."""
    try:
        # The networks differ in blocks and seasons, not in what a job may use.
        row, why = score(
            find_runner(), args.bundle, args.old, args.new, load("testnet"), args.domain, args.without_jail
        )
    except (CannotStart, JailRefused, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    print(dump("score", row).decode() if args.json else show(row))
    if row["code"] == "ok":
        return 0
    print(why, file=sys.stderr)
    return 1


def show_status(args: argparse.Namespace, networks: dict) -> int:
    """Print validator status or one reconstructed round timeline (OBS-01)."""
    try:
        if args.round_ is not None:
            info = query_round(args.db, args.round_)
            if args.json:
                print(json.dumps(info, sort_keys=True, separators=(",", ":")))
            else:
                r = info["round"]
                print(f"round {args.round_}: state={r['state'] if r else 'missing'}, events={len(info['events'])}")
                for ev in info["events"]:
                    print(f"  [{ev['process']}] {ev['code']} {json.dumps(ev['detail'], sort_keys=True)}")
            return 0
        net = networks[args.network]
        info = read_status(args.db, net, load(args.network), head_block=args.head_block)
    except (OSError, ValueError, sqlite3.Error) as error:
        print(error, file=sys.stderr)
        return 2
    print(json.dumps(info, sort_keys=True, separators=(",", ":")) if args.json else format_status(info))
    return 0


def compare(args: argparse.Namespace) -> int:
    """`nomon bench`: 0 when every result is exact, 1 when one is not or a file is refused, 2 when nothing ran."""
    try:
        said = bench.bench(args.old, args.new, load("testnet"), args.domain, args.holder, args.without_jail)
    except Refused as refused:
        print(refused, file=sys.stderr)
        return 1
    except (CannotStart, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    print(json.dumps(said, indent=2, sort_keys=True) if args.json else bench.show(said))
    if wrong := [row["tool"] for row in said["results"] if row["exact"] is False]:
        print(f"not exact: {', '.join(wrong)}", file=sys.stderr)
        return 1
    if not any(row["exact"] for row in said["results"]):
        print("no tool ran", file=sys.stderr)
        return 2
    return 0


def parser_of(networks: dict, thin_mod=None) -> argparse.ArgumentParser:
    """Every command with its options. The page R2 of the site is generated from it."""
    parser = argparse.ArgumentParser(prog="nomon", description="Commands of the subnet Nomon.")
    commands = parser.add_subparsers(dest="command", required=True)

    one = commands.add_parser("submit", help="enter a codec, sealed until the tasks of its first rounds are known")
    one.add_argument("folder", type=Path, help="folder with manifest.json, LICENSE, pack.wasm and unpack.wasm")
    one.add_argument("address", help="https address where the same four files will be when the entry opens")
    one.add_argument("--network", required=True, choices=networks, help="a network of networks.toml")
    one.add_argument("--wallet", required=True, help="name of the wallet; only its hotkey signs")
    one.add_argument("--wallet-hotkey", default="default")
    one.add_argument("--wallet-path", default="~/.bittensor/wallets")
    two = commands.add_parser("prefer", help="state which domains your stake should back; the chain keeps it")
    two.add_argument(
        "shares", type=_share, nargs="+", metavar="domain=ppm", help="such as native=600000; all others get 0"
    )
    two.add_argument("--network", required=True, choices=networks, help="a network of networks.toml")
    two.add_argument("--wallet", required=True, help="name of the wallet whose coldkey holds the stake")
    two.add_argument("--wallet-path", default="~/.bittensor/wallets")
    two.add_argument("--send", action="store_true", help="sign and put it on chain; without it nothing is signed")

    three = commands.add_parser("score", help="run a codec on one update, on this computer, as a round would")
    three.add_argument("bundle", type=Path, help="folder with manifest.json, LICENSE, pack.wasm and unpack.wasm")
    for side in ("old", "new"):
        three.add_argument(side, type=Path, help=f"{side} version: a .deb, a wheel, an app, a tar or any file")
    three.add_argument("--domain", choices=DOMAINS, help="needed if the bundle enters more than one")
    three.add_argument("--json", action="store_true", help="print one object (docs/formats.md, section 8)")
    three.add_argument(
        "--without-jail",
        action="store_true",
        help="run without the Linux OS jail (required outside Linux for strangers' code)",
    )
    five = commands.add_parser("bench", help="compare codecs and public tools on two local files, offline")
    for side in ("old", "new"):
        five.add_argument(side, type=Path, help=f"{side} version: a .snap, .deb, .whl, .apk, tar, or any file")
    five.add_argument("--domain", choices=DOMAINS, help="needed if the names of the files do not say it")
    five.add_argument("--holder", type=Path, help="folder with the bundle of the record holder, to compare it as well")
    five.add_argument("--json", action="store_true", help="print the full JSON report")
    five.add_argument(
        "--without-jail",
        action="store_true",
        help="run the codecs without the Linux OS jail (required outside Linux for --holder)",
    )
    if thin_mod is not None:
        sample = commands.add_parser(
            "thin", help="run one real Debian task to finalized weights, or recompute its receipt"
        )
        thin_mod.add_arguments(sample, networks)
    engine.add_arguments(
        commands.add_parser("engine", help="run the rounds of one validator; it holds no key"), networks
    )
    again = commands.add_parser(
        "correct", help="work out the rounds that networks.toml corrects again; stop the engine first; it sends nothing"
    )
    engine.add_arguments(again, networks)
    again.add_argument("--dry-run", action="store_true", help="only show what differs; the engine may run meanwhile")
    signer.add_arguments(
        commands.add_parser("publisher", help="sign and send for one validator; the only process with its hotkey"),
        networks,
    )
    four = commands.add_parser("status", help="show round state, next deadline, weight age and submissions")
    four.add_argument("--db", type=Path, default=Path("engine.db"), help="path to the engine SQLite database")
    four.add_argument("--network", default="testnet", choices=networks, help="a network of networks.toml")
    four.add_argument("--head-block", type=int, help="current finalized block number for deadline and weight age")
    four.add_argument("--round", dest="round_", type=int, help="reconstruct one round timeline across all processes")
    four.add_argument("--json", action="store_true", help="print structured JSON")
    verify = commands.add_parser("verify", help="recompute a signed round or one of its receipts")
    verify.add_argument("target", type=Path, help="round folder or a receipt in that folder")
    verify.add_argument("--network", choices=[*networks, "localnet"], default="testnet")
    verify.add_argument("--without-jail", action="store_true", help="run only code you have reviewed")
    verify.add_argument("--fetch", type=Path, metavar="FOLDER", help="download missing source files into this folder")
    verify.add_argument("--json", action="store_true", help="print the verdict and each checked result")
    return parser


def main() -> int:
    networks = tomllib.loads(NETWORKS.read_text())
    thin_mod = None
    if (Path(__file__).resolve().parent / "thin.py").is_file():
        thin_mod = importlib.import_module("nomon.thin")
    args = parser_of(networks, thin_mod).parse_args()
    if args.command == "score":
        return try_out(args)
    if args.command == "bench":
        return compare(args)
    if args.command == "thin" and thin_mod is not None:
        return thin_mod.run_cli(args, networks)
    if args.command == "engine":
        return engine.run_cli(args, networks)
    if args.command == "correct":
        return correct.run_cli(args, networks)
    if args.command == "publisher":
        return signer.run_cli(args, networks)
    if args.command == "status":
        return show_status(args, networks)
    if args.command == "verify":
        from .verify import command

        return command(args, networks)

    try:
        chain, known = Chain(networks[args.network]), versions(args.network)
        # A release may already carry the rules of a later round.
        p = at(known, round_of(chain.head().number, chain.network["first_cutoff"], known[-1].p)).p
        if args.command == "prefer":
            wallet = bt.Wallet(name=args.wallet, path=args.wallet_path)
            prefer(chain, p, args.network, _shares(args.shares), args.send, wallet)
        else:
            wallet = bt.Wallet(name=args.wallet, hotkey=args.wallet_hotkey, path=args.wallet_path)
            submit(chain, p, args.folder, args.address, wallet)
    except (Refused, bt.BittensorError) as error:
        # What the SDK could not do and the chain reader did not name is still the chain that could not be asked.
        print(error if isinstance(error, Refused) else Refused("I_CHAIN", str(error)), file=sys.stderr)
        return 1
    # The chain reader turns an OSError of an endpoint into I_CHAIN. These are files of our own.
    except (OSError, KeyfileError) as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
