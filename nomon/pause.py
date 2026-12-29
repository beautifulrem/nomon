"""Which domains take no new code from outside (SEC-05): `python -m nomon.pause testnet` says what holds now.

A pause is a row in pauses.toml. It needs no key and ends at its block, whether or not anybody is awake then. Whoever
makes the lists asks `paused` for the block in which they close, so that one block decides for all validators.
"""

import argparse
import json
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

from spec.formats import DOMAINS, check
from spec.params import load as rules

from .chain import Chain

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / "pauses.toml"
MOST_HOURS = (
    72  # docs/governance.md, the table of special rights. It moves no score, so it does not stand in rules.toml
)
ROW = {
    "network": "text",
    "domains": ["domain"],
    "from_block": "int",
    "until_block": "int",
    "reason": "text",
    "incident": "link?",
}


def _networks() -> dict:
    return tomllib.loads((ROOT / "networks.toml").read_text())


def _check(row: dict, earlier: list[dict], networks: dict) -> None:
    row = {"incident": None} | row
    check(ROW, row, "pause")
    network, domains = row["network"], row["domains"]
    if network not in networks:
        raise ValueError(f"no such network: {network}")
    if not domains or len(set(domains)) < len(domains):
        raise ValueError("a pause has one or more domains, each once")
    seconds = (row["until_block"] - row["from_block"]) * networks[network]["block_seconds"]
    if not 0 < seconds <= MOST_HOURS * 3_600:
        raise ValueError(f"a pause ends after it begins, and after {MOST_HOURS} hours at the latest")
    if not row["reason"].strip():
        raise ValueError("a pause has a reason")
    before = {domain for old in earlier if old["network"] == network for domain in old["domains"]}
    if row["incident"] is None and (again := before & set(domains)):
        raise ValueError(f"another pause of {', '.join(sorted(again))} needs an incident")


def load(path: Path = FILE, networks: dict | None = None) -> list[dict]:
    """Every pause there ever was, or a ValueError that names the wrong one."""
    networks, rows = networks or _networks(), tomllib.loads(path.read_text()).get("pause", [])
    for number, row in enumerate(rows):
        try:
            _check(row, rows[:number], networks)
        except ValueError as error:
            raise ValueError(f"{path.name}, pause {number + 1}: {error}") from None
    return rows


def paused(rows: list[dict], network: str, block: int) -> dict[str, dict]:
    """{domain: the pause that holds for it at a block}. A domain that is not in it goes on."""
    return {
        domain: row
        for row in rows
        if row["network"] == network and row["from_block"] <= block < row["until_block"]
        for domain in row["domains"]
    }


def text(row: dict) -> str:
    """A row as it stands in the file. JSON writes texts, numbers and lists of texts as TOML does."""
    return "\n[[pause]]\n" + "".join(f"{key} = {json.dumps(value)}\n" for key, value in row.items())


def add(
    path: Path,
    networks: dict,
    network: str,
    domains: list[str],
    hours: int,
    reason: str,
    incident: str | None,
    head: int,
) -> int:
    """Append a pause that begins at the block `head`. 1: it was refused, and the file is as it was."""
    seconds, p = networks[network]["block_seconds"], rules(network)
    until = head + hours * 3_600 // seconds
    closes = head + (networks[network]["first_cutoff"] + p["list_block"] - head) % p["round_blocks"]
    row = {"network": network, "domains": domains, "from_block": head, "until_block": until, "reason": reason}
    row |= {"incident": incident} if incident else {}
    before = path.read_text()
    path.write_text(before + text(row))
    try:
        load(path, networks)
        if until <= closes:
            enough = (closes - head) * seconds // 3_600 + 1
            raise ValueError(f"it would stop nothing. No list closes before block {closes:,}. Take --hours {enough}")
    except ValueError as error:
        path.write_text(before)
        print(f"refused: {error}")
        return 1
    print(
        f"{network}: {', '.join(domains)} paused from block {head} until block {until}. Commit {path.name} and merge it"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Say which domains are paused, or pause some of them.")
    parser.add_argument("network")
    parser.add_argument("--domains", nargs="+", choices=DOMAINS, default=[], help="pause these from now on")
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument("--reason", default="")
    parser.add_argument("--incident", help="address of the public report")
    args = parser.parse_args(argv)
    networks = _networks()
    head = Chain(networks[args.network]).head().number
    if args.domains:
        return add(FILE, networks, args.network, args.domains, args.hours, args.reason, args.incident, head)
    held = paused(load(), args.network, head)
    for domain, row in held.items():
        left = row["until_block"] - head
        print(f"{domain}: paused until block {row['until_block']}, {left} blocks from now. {row['reason']}")
    print(f"{args.network}, block {head}: {len(held)} of {len(DOMAINS)} domains paused")
    return 0


if __name__ == "__main__":
    sys.exit(main())
