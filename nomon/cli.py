"""The commands of `nomon`. Each prints what it did and ends with 0.

It ends with 1 when it was refused: the line that it then prints begins with a reason code of docs/formats.md, section
11. It ends with 2 when it could not start, because the command, the folder or the wallet is not right.

Until there is a release (WP-57), the commands run from a checkout of the repository, as `uv run nomon`: rules.toml and
networks.toml are read from there, and a built package does not carry them.
"""

import argparse
import sys
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import bittensor as bt

from spec.codes import Refused
from spec.entries import cutoff_block, drand_round_at, drand_time, enter, is_entry, round_of, season
from spec.formats import write_text
from spec.params import load

from .chain import SIGNED_BLOCKS, Chain, seal
from .fetch import local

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


def _utc(moment: int) -> str:
    return datetime.fromtimestamp(moment, UTC).strftime("%Y-%m-%d %H:%M UTC")


def main() -> int:
    networks = tomllib.loads(NETWORKS.read_text())
    parser = argparse.ArgumentParser(prog="nomon", description="Commands of the subnet Nomon.")
    commands = parser.add_subparsers(dest="command", required=True)

    one = commands.add_parser("submit", help="enter a codec, sealed until the tasks of its first rounds are known")
    one.add_argument("folder", type=Path, help="folder with manifest.json, LICENSE, pack.wasm and unpack.wasm")
    one.add_argument("address", help="https address where the same four files will be when the entry opens")
    one.add_argument("--network", required=True, choices=networks, help="a network of networks.toml")
    one.add_argument("--wallet", required=True, help="name of the wallet; only its hotkey signs")
    one.add_argument("--wallet-hotkey", default="default")
    one.add_argument("--wallet-path", default="~/.bittensor/wallets")
    args = parser.parse_args()

    wallet = bt.Wallet(name=args.wallet, hotkey=args.wallet_hotkey, path=args.wallet_path)
    try:
        submit(Chain(networks[args.network]), load(args.network), args.folder, args.address, wallet)
    except (Refused, bt.BittensorError) as error:
        # What the SDK could not do and the chain reader did not name is still the chain that could not be asked.
        print(error if isinstance(error, Refused) else Refused("I_CHAIN", str(error)), file=sys.stderr)
        return 1
    except OSError as error:  # the chain reader turns those of an endpoint into I_CHAIN. These are files of our own
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
