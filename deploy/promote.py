"""Say whether a signed release may go to the next network (REL-04). It takes a digest and cannot build.

    promote.py RELEASE --signers FILE --digest DIGEST --to testnet|mainnet
        --looks FILE --owner NAME [--exception TEXT]

RELEASE is the folder with the files. FILE is GitHub's timeline of a public issue, one event in each line. There NAME
posted what post_release.py said on the network before: localnet for testnet, testnet for mainnet. The newest look has
to be quiet, of this digest and network, and not older than six hours. Before mainnet the digest has to run for seven
quiet days that touch two seasons. A security fix does not have to wait for them: TEXT says why, and it is printed.
"""

import argparse
import json
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from deploy.install import verify
from deploy.post_release import GAP, previous, quiet_time
from spec.formats import check
from spec.params import load

WAIT = timedelta(days=7)
BEFORE = {"testnet": "localnet", "mainnet": "testnet"}
LOOK = {
    "block": "int",
    "network": "operator",
    "previous": "hash?",
    "programs": [{"runner": "hash", "spec": "hash"}],
    "release": "hash",
    "results": ["hash"],
    "round": "int",
    "time": "text",
    "troubles": ["text"],
    "weights": ["int"],
}


def observation(event: dict) -> dict:
    """Read a complete look and check that its comment came within six hours."""
    if event["updated_at"] != event["created_at"]:
        raise ValueError("a comment was changed")
    line = json.loads(event["body"])
    check(LOOK, line, "look")
    seen = datetime.fromisoformat(line["time"])
    posted = datetime.fromisoformat(event["created_at"])
    if {seen.utcoffset(), posted.utcoffset()} != {timedelta(0)}:
        raise ValueError("a look and its comment need UTC times")
    if not timedelta(0) <= posted - seen.replace(microsecond=0) <= GAP:
        raise ValueError("a look is too far from its comment")
    results, weights = line["results"], line["weights"]
    if len(results) < 2 or len(results) != len(line["programs"]):
        raise ValueError("a look needs a program and a result from each of at least two validators")
    if not line["troubles"] and (len(set(results)) != 1 or len(weights) < 2 or not all(weights)):
        raise ValueError("a quiet look needs equal results and weights on both mechanisms")
    return line


def noted(events: list[dict], owner: str) -> list[dict]:
    """Check the owner's looks in issue order. Only the time of observation counts towards quiet time."""
    lines = []
    last = None
    for event in events:
        if event["event"] != "commented" or event["user"]["login"] != owner:
            continue
        line = observation(event)
        if line["previous"] != previous(lines):
            raise ValueError("the previous look is missing or differs")
        seen = datetime.fromisoformat(line["time"])
        if last and seen < last:
            raise ValueError("a look is out of order")
        lines.append(line)
        last = seen
    return lines


def missing(digest: str, target: str, lines: list[dict], now: datetime, exception: str) -> str | None:
    """What the release lacks for the network, or None."""
    # A look at another release or network starts the clock again, as a trouble does. So does one that names neither.
    wanted = {"network": BEFORE[target], "release": digest}
    lines = [line if wanted.items() <= line.items() else line | {"troubles": ["another look"]} for line in lines]
    newest = lines[-1] if lines else None
    if newest is None or newest["troubles"] or not timedelta(0) <= now - datetime.fromisoformat(newest["time"]) <= GAP:
        return f"the newest look has to be of this release on {BEFORE[target]}, quiet and at most {GAP} old"
    if target == "testnet" or exception.strip():
        return None
    if (quiet := quiet_time(lines, now)) < WAIT:
        return f"it was quiet on {BEFORE[target]} for {quiet}, and it takes {WAIT}"
    began = datetime.fromisoformat(newest["time"]) - quiet
    rounds = [line["round"] for line in lines if datetime.fromisoformat(line["time"]) >= began]
    if len({number // load("testnet")["season_rounds"] for number in rounds}) < 2:
        return "all quiet looks are from one season, and it takes a change of season"
    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("release", type=Path)
    parser.add_argument("--signers", type=Path, required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--to", choices=("testnet", "mainnet"), required=True)
    parser.add_argument("--looks", type=Path, required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--exception", default="")
    args = parser.parse_args()
    try:
        if not re.fullmatch(r"[0-9a-f]{64}", args.digest):
            raise ValueError("a digest has 64 hex digits, and a branch or a version is none")
        said = verify(args.release, args.signers, args.digest)
        lines = noted([json.loads(line) for line in args.looks.read_text().splitlines()], args.owner)
        if why := missing(args.digest, args.to, lines, datetime.now(UTC), args.exception):
            raise ValueError(why)
    except (OSError, ValueError) as error:
        sys.exit(f"refused: {error}")
    print(f"{args.digest} ({said['version']}) may go to {args.to}")
    if args.exception.strip():
        print(f"written exception: {args.exception}")


if __name__ == "__main__":
    main()
