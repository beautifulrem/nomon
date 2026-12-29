"""The rule of X12 against the rows of its run, clause by clause. (X12)

    uv run --locked research/time-lock/judge.py research/time-lock/x12.json

Reads seals.jsonl and block_times_testnet.csv, and public data of testnet for what the rows do not show: in which block
the chain had the signature of a seal for the first time, and what the overwritten seal opens to when its bytes come
from the state of its old block. That needs an endpoint that keeps old states. Nothing is signed. Ends with 1 when a
clause does not hold.
"""

import json
import sys
import tomllib
from pathlib import Path

from block_times import DAY, errors, read
from seals import LOG, claim, events

from nomon.chain import connect, open_seal
from spec.params import load

HERE = Path(__file__).resolve().parent
NETWORK, P = tomllib.loads((HERE.parents[1] / "networks.toml").read_text())["testnet"], load("testnet")


def signature(link, seal: dict, block: int) -> str | None:
    pulse = link.query(("Drand", "Pulses"), [seal["drand_round"]], block=block)
    return pulse["signature"][2:] if pulse else None


def judge(link, name: str) -> dict:
    row = events(name)
    seal, first = row["sealed"], row["sealed"]["guessed_block"] - 5
    if signature(link, seal, first):
        sys.exit(f"{name}: block {first} has the signature already, so look at earlier ones")
    while not signature(link, seal, first):
        first += 1
    clock = link.query(("Timestamp", "Now"), [], block=first) / 1_000
    # The hotkey stands in the claim. What the archive holds is opened itself, not only compared with the row.
    text = open_seal(seal["sealed"][2:], seal["drand_round"], signature(link, seal, first)) or b""
    hotkey = text.decode().split("|")[3]
    old = link.query(("Commitments", "CommitmentOf"), [NETWORK["netuid"], hotkey], block=seal["block"])
    archived = old["info"]["fields"][0]["TimelockEncrypted"]["encrypted"][2:]
    chain = row.get("revealed", {})
    return {
        "seal": name,
        "opened_right": row["opened"]["right"],
        "opened_by": row["opened"]["by"],
        "reader_seconds_late": row["opened"]["seconds_late"],
        "chain_opened_in_block": chain.get("block"),
        "chain_seconds_late": chain.get("seconds_late"),
        "guess_seconds_late": row["block came"]["seconds_late"],
        "opened_before_the_moment": [
            event
            for event in ("early", "just before")
            if row.get(event, {}).get("opened") and row[event]["at"] < seal["opens"]
        ],
        "last_block_without_signature": first - 1,
        "first_block_with_signature": first,
        "signature_seconds_after_the_moment": round(clock - seal["opens"], 1),
        "opens_from_the_old_state": open_seal(archived, seal["drand_round"], signature(link, seal, first))
        == claim(name, hotkey),
    }


def main(out: Path) -> None:
    link = connect(NETWORK["endpoints"][0])
    if link.query(("System", "BlockHash"), [0]) != NETWORK["genesis"]:
        sys.exit("this is another chain")
    names = list(
        dict.fromkeys(r["name"] for r in map(json.loads, LOG.read_text().splitlines()) if r["event"] == "sealed")
    )
    seals = [judge(link, name) for name in names]
    slip = max(errors(read("testnet", HERE / "block_times_testnet.csv"), DAY))
    reserve = P["reveal_reserve_blocks"] * NETWORK["block_seconds"]
    clauses = {
        "none_fails": all(s["opened_right"] and s["opens_from_the_old_state"] for s in seals),
        "none_readable_before_its_time": all(
            not s["opened_before_the_moment"] and s["signature_seconds_after_the_moment"] >= 0 for s in seals
        ),
        "reserve_covers_the_largest_slip_one_day_ahead": slip <= reserve,
    }
    result = {"clauses": clauses, "largest_slip_seconds": slip, "reserve_seconds": reserve, "seals": seals}
    out.write_text(json.dumps(result, indent=1) + "\n")
    print(json.dumps(result, indent=1))
    sys.exit(not all(clauses.values()))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
