"""Watch named things after a release, and close it after 48 quiet hours (REL-09).

    uv run deploy/post_release.py look --log FILE --network testnet --digest DIGEST ROUND ROUND...
        [--incident TEXT] [--networks FILE]
    uv run deploy/post_release.py close --log FILE

`look` adds one line to the log. DIGEST is the release that these validators run. The line is also
printed, for the public issue that deploy/promote.py reads. A local chain has no
entry in networks.toml: FILE has the one that tests/localnet/localnet.py prints, with its `netuid`. Each
ROUND is the folder of the same round from another validator; with them it says which program each one ran and whether
the results are equal. It asks the chain whether validators have weights on every mechanism and how old the newest are.
A look is quiet if all of that is well and no incident was named. `close` needs quiet looks over 48 hours without a gap
of more than 6, and the last one from now.
"""

import argparse
import json
import sys
import tomllib
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from deploy.upgrade import MOST, differences
from spec.formats import digest, encode, load

QUIET = timedelta(hours=48)
GAP = timedelta(hours=6)
WEIGHTS_AGE = timedelta(hours=26)  # a round a day, and two hours for a late one


def previous(lines: list[dict]) -> str | None:
    return sha256(encode(lines[-1])).hexdigest() if lines else None


def look(chain: dict, folders: list[Path], incidents: list[str], now: datetime) -> dict:
    """One line of the log. `chain` is what deploy/state.py reads."""
    if len({folder.resolve() for folder in folders}) < 2:
        raise ValueError("equal results need the round of two validators")
    summaries = [load("round", (folder / "round.json").read_bytes(), MOST) for folder in folders]
    troubles = [f"incident: {text}" for text in incidents]
    for folder in folders[1:]:
        _, wrong = differences(folders[0], folder)
        troubles += [f"{folder} differs from {folders[0]} in {name}" for name in wrong]
    if len(chain["weights"]) < 2 or not all(chain["weights"]):
        troubles.append(f"validators with weights, for each mechanism: {chain['weights']}")
    if not chain["weights_time"] or now - chain["weights_time"] > WEIGHTS_AGE:
        troubles.append(f"the newest weights are from {chain['weights_time'] or 'never'}")
    return {
        "block": chain["block"],
        "programs": [{"runner": s["runner"], "spec": s["spec"]} for s in summaries],
        "results": [digest("results", (folder / "results.json").read_bytes()) for folder in folders],
        "round": summaries[0]["round"],
        "time": now.isoformat(),
        "troubles": troubles,
        "weights": chain["weights"],
    }


def quiet_time(lines: list[dict], now: datetime) -> timedelta:
    """How long it has been quiet. A trouble or a gap in the looks starts the clock again."""
    since = last = None
    for line in lines:
        time = datetime.fromisoformat(line["time"])
        if line["troubles"] or time > now:
            since = None
        elif since is None or last is None or time - last > GAP:
            since = time
        last = time
    if since is None or last is None or now - last > GAP:
        return timedelta(0)
    return last - since


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    looking, closing = commands.add_parser("look"), commands.add_parser("close")
    for command in (looking, closing):
        command.add_argument("--log", type=Path, required=True)
    looking.add_argument("--network", required=True)
    looking.add_argument("--digest", required=True)
    looking.add_argument("--incident", action="append", default=[])
    looking.add_argument("--networks", type=Path, default=ROOT / "networks.toml")
    looking.add_argument("rounds", type=Path, nargs="+")
    args = parser.parse_args()
    now = datetime.now(UTC)
    lines = [json.loads(line) for line in args.log.read_text().splitlines()] if args.log.exists() else []
    if args.command == "look":
        from deploy.state import read

        try:
            networks = tomllib.loads(args.networks.read_text())
            if args.network not in networks:
                raise ValueError(f"{args.networks} has no network {args.network}")
            chain = read(args.network, networks[args.network])
            line = look(chain, args.rounds, args.incident, now) | {"network": args.network, "release": args.digest}
            line["previous"] = previous(lines)
        except (OSError, ValueError) as error:
            sys.exit(f"refused: {error}")
        with args.log.open("a") as log:
            log.write(json.dumps(line, sort_keys=True) + "\n")
        print(json.dumps(line, sort_keys=True))
        sys.exit(1 if line["troubles"] else 0)
    quiet = quiet_time(lines, now)
    if quiet < QUIET:
        sys.exit(f"not closed: quiet for {quiet}, and it takes {QUIET}")
    print(f"closed: quiet for {quiet}, {len(lines)} looks")


if __name__ == "__main__":
    main()
