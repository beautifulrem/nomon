"""The log of every step that a person took for a round (WP-22): `python -m deploy.steps --help`.

    python -m deploy.steps rounds/testnet review-bundle --round 17 --minutes 6 "read the source of one new bundle"
    python -m deploy.steps rounds/testnet

The first form adds a line to `steps.jsonl` beside the rounds, the second prints how often each step was taken. A step
that was taken before is named at once: what a person does twice becomes a task for a program.
The file is public, so a text with an address of a machine or a folder of a person is refused.
"""

import argparse
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

from spec.formats import encode

FILE = "steps.jsonl"
PRIVATE = re.compile(r"(?i)\b\d{1,3}(\.\d{1,3}){3}\b|/(Users|home|Volumes)/|\b[0-9a-f]{1,4}(:[0-9a-f]{0,4}){3,7}\b")


def read(base: Path) -> list[dict]:
    file = base / FILE
    return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []


def add(base: Path, step: str, round_: int, minutes: int, text: str, at: int) -> list[int]:
    """Append one step. Returns the earlier rounds in which it was taken."""
    if not re.fullmatch("[a-z0-9]+(-[a-z0-9]+)*", step):
        raise ValueError(f"{step!r} is no name of a step: small letters, digits and single hyphens")
    if not re.fullmatch("[ -~]{1,1000}", text):
        raise ValueError("the text is one line of 1 to 1,000 printable ASCII characters")
    if PRIVATE.search(text):
        raise ValueError("the text names a machine or a folder of a person, and the log is public")
    if round_ < 0 or minutes < 0:
        raise ValueError("a round and its minutes are not negative")
    before = [row["round"] for row in read(base) if row["step"] == step]
    line = encode({"at": at, "minutes": minutes, "round": round_, "step": step, "text": text, "v": 1})
    with (base / FILE).open("ab") as file:
        file.write(line + b"\n")
    return before


def summary(rows: list[dict]) -> str:
    minutes = Counter()
    for row in rows:
        minutes[row["step"]] += row["minutes"]
    times = Counter(row["step"] for row in rows)
    lines = [f"{step}: {count} times, {minutes[step]} minutes" for step, count in sorted(times.items())]
    return "\n".join(lines or ["no step by hand so far"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path, help="folder rounds/<network>")
    parser.add_argument("step", nargs="?", help="short name, the same each time")
    parser.add_argument("text", nargs="?", help="what was done and why, in one sentence")
    parser.add_argument("--round", type=int)
    parser.add_argument("--minutes", type=int, default=0, help="time of a person")
    args = parser.parse_args()
    if args.step is None:
        print(summary(read(args.folder)))
        return 0
    if args.text is None or args.round is None:
        parser.error("a step needs --round and a text")
    try:
        before = add(args.folder, args.step, args.round, args.minutes, args.text, int(time.time()))
    except (ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    if before:
        print(f"{args.step} was taken before, in round {', '.join(map(str, before))}: make it a task for a program")
    return 0


if __name__ == "__main__":
    sys.exit(main())
