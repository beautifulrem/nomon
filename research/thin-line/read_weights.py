"""The two weight vectors of round 1, read from testnet again. Read only, without a wallet.

    uv run --locked research/thin-line/read_weights.py

Asks each endpoint of networks.toml alone, at the two blocks of round-1/chain.json, so it needs endpoints that keep old
states. One endpoint that answers is enough, and one that does not is named.
Exit code: 0 the blocks have the hashes of round-1/run.json and hold exactly the stored rows, 1 an endpoint says
something else, 75 no endpoint answered.
"""

import json
import sys
import tomllib
from pathlib import Path

import bittensor as bt

from deploy.state import NOT_CHECKED, PALLET, NotChecked, open_links
from nomon.chain import MECHANISM_STEP

HERE = Path(__file__).resolve().parent
NETWORK = tomllib.loads((HERE.parents[1] / "networks.toml").read_text())["testnet"]


def differs(url: str, run: dict, rows: list[dict]) -> bool:
    """Whether one endpoint says something else than the stored files."""
    (link,), _ = open_links(NETWORK | {"endpoints": [url]})
    wrong = False
    for row in rows:
        sent, block = run["mechanisms"][str(row["mechanism"])], row["block"]
        block_hash = link.query(("System", "ParentHash"), block=block + 1)
        index = NETWORK["netuid"] + row["mechanism"] * MECHANISM_STEP
        weights = link.query((PALLET, "Weights"), [index, sent["attempt"]["validator_uid"]], block=block)
        holder = link.query((PALLET, "Keys"), [NETWORK["netuid"], row["uid"]], block=block)
        equal = (block_hash, [list(pair) for pair in weights], holder) == (
            "0x" + sent["confirmed_hash"],
            [[row["uid"], row["returned"]]],
            row["hotkey"],
        )
        wrong |= not equal
        print(f"{url} mechanism {row['mechanism']}, block {block}: {weights} to {holder}, equal: {equal}")
    return wrong


def main() -> int:
    run, rows = (json.loads((HERE / "round-1" / f"{name}.json").read_bytes()) for name in ("run", "chain"))
    said = []
    for url in NETWORK["endpoints"]:
        try:
            said.append(differs(url, run, rows))
        except (NotChecked, bt.BittensorError, OSError) as error:  # also an endpoint that stops half way
            print(f"not checked: {url}: {error}")
    return int(any(said)) if said else NOT_CHECKED


if __name__ == "__main__":
    sys.exit(main())
