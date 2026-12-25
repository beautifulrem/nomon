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
from bittensor.keyfiles import KeyfileError

from spec.codes import Refused
from spec.entries import cutoff_block, drand_round_at, drand_time, enter, is_entry, round_of, season
from spec.formats import dump, read_preference, write_text
from spec.params import load
from spec.steering import season_at

from .chain import SIGNED_BLOCKS, Chain, seal
from .fetch import local
from .preferences import Log, write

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


def prefer(chain: Chain, p: dict[str, int], shares: dict[str, int], out: Path | None, wallet: bt.Wallet) -> None:
    """Show the preference that a staker would sign now. With `out`, sign it with the coldkey and write the signed file
    there. Nothing is sent, and the checks are those of the validators."""
    if out is not None and out.exists():
        raise FileExistsError(f"{out} exists already")
    coldkey, head = wallet.coldkeypub.ss58_address, chain.head()
    text = write(chain.network, p, head.number, shares)
    until = read_preference(text)["until"]
    when = _utc(head.time + (until - head.number) * chain.network["block_seconds"])
    print(f"{text}\n")
    print(f"Coldkey {coldkey}. It has to be in the log by block {until}, about {when}.")
    print(f"It then counts from season {season_at(until, chain.network['first_cutoff'], p) + 1} on, until a newer one.")
    if out is None:
        print("Nothing was signed. To sign, add --out and the name of a new file.")
        return
    signature = wallet.coldkey.sign(text.encode()).hex()
    signed = {"coldkey": coldkey, "signature": signature, "text": text, "v": 1}
    now = chain.head()
    at = head if head.number >= now.number else now
    Log(chain.network, p).take(chain, at, signed)
    with out.open("xb") as file:
        file.write(dump("signed", signed))
    print(f"Signed: {out}. Nothing was sent.")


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

    two = commands.add_parser("prefer", help="state which domains your stake should back; signs a file, sends nothing")
    two.add_argument("shares", type=_share, nargs="+", metavar="domain=ppm", help="native=600000; all others get 0")
    two.add_argument("--network", required=True, choices=networks, help="a network of networks.toml")
    two.add_argument("--wallet", required=True, help="name of the wallet whose coldkey holds the stake")
    two.add_argument("--wallet-path", default="~/.bittensor/wallets")
    two.add_argument("--out", type=Path, help="new file for the signed preference; without it nothing is signed")
    args = parser.parse_args()

    try:
        chain, p = Chain(networks[args.network]), load(args.network)
        if args.command == "prefer":
            prefer(chain, p, _shares(args.shares), args.out, bt.Wallet(name=args.wallet, path=args.wallet_path))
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
