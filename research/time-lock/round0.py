"""The entries of round 0 on testnet: stored at their cutoff, and opened when their seals are due. Nothing is signed.

    uv run research/time-lock/round0.py store research/time-lock/round0.json
    uv run research/time-lock/round0.py open research/time-lock/round0.json

`store` needs the block of cutoff 0 (`first_cutoff` in networks.toml) to be final. It reads the list as a validator
reads it and writes it down with the number and the hash of that block. `open` reads the list once more at the stored
hash, as a second validator would, and prints one line for each sealed field: what it opens to, or why not yet. It
ends with 1 when that second reading did not happen; the lines are printed all the same.

The chain opens a seal itself and then takes the field out of the commitment. Who stores the list only after that needs
an endpoint that still has the state of the block before the cutoff.
"""

import json
import sys
import tomllib
from dataclasses import asdict
from pathlib import Path

from nomon.chain import Chain, open_seal
from spec.codes import Refused
from spec.entries import drand_time, open_claim
from spec.params import load

ROOT = Path(__file__).resolve().parents[2]
NETWORK, P = tomllib.loads((ROOT / "networks.toml").read_text())["testnet"], load("testnet")


def store(chain: Chain, out: Path) -> None:
    cutoff = chain.block(NETWORK["first_cutoff"])
    entries = chain.entries(cutoff, P)
    seen = {"genesis": NETWORK["genesis"], "netuid": NETWORK["netuid"], "cutoff": asdict(cutoff), "entries": entries}
    out.write_text(json.dumps(seen, indent=1) + "\n")
    print(f"{len(entries)} commitments stood before block {cutoff.number} ({cutoff.hash}).")


def opened(chain: Chain, stored: dict) -> None:
    cutoff = stored["cutoff"]
    try:
        again = chain.entries(chain.block(cutoff["number"], cutoff["hash"]), P)
    except Refused as error:
        again = None
        print(f"Not read again: {error}", file=sys.stderr)
    else:
        if again != stored["entries"]:
            sys.exit("I_CHAIN: the chain has another list at the stored hash")
        print(f"Read again at block {cutoff['number']}: the same list.", file=sys.stderr)
    # The last moment that a claim may name is that of the block `open_blocks` after the cutoff of the round in which
    # it opens. That block is still to come, so here it is the clock of the cutoff plus 12 seconds for each block.
    last = cutoff["time"] + (P["sealed_rounds"] * P["round_blocks"] + P["open_blocks"]) * NETWORK["block_seconds"]
    for row in stored["entries"]:
        for kind, sealed, opens in row["fields"]:
            if kind == "sealed":
                line = {"hotkey": row["hotkey"], "block": row["block"], "drand_round": opens}
                print(json.dumps(line | {"moment": drand_time(opens)} | content(chain, sealed, opens, last, row)))
    if again is None:
        sys.exit(1)  # the lines stand, from the stored bytes alone. The second reading is still owed


def content(chain: Chain, sealed: str, opens: int, last: int, row: dict) -> dict:
    signature = chain.signature(opens)
    if signature is None:
        return {"signature": None}
    try:
        return {
            "signature": signature,
            "claim": open_claim(open_seal(sealed, opens, signature), opens, last, row["hotkey"]),
        }
    except Refused as error:
        return {"signature": signature, "refused": str(error)}


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("store", "open"):
        sys.exit(__doc__)
    try:
        if sys.argv[1] == "store":
            store(Chain(NETWORK), Path(sys.argv[2]))
        else:
            opened(Chain(NETWORK), json.loads(Path(sys.argv[2]).read_text()))
    except Refused as error:
        sys.exit(str(error))
