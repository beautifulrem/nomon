"""Read the published rounds of one season and write what `nomon.season` takes for its report (DOM-03).

    uv run --locked python -m nomon.season_input ROUNDS SEASON OUT [--previous REPORT.json]
    uv run --locked python -m nomon.season OUT.json OUT-input.json OUT-report

ROUNDS is the folder of a network with one folder for each round. SEASON is the one that is over. The report has the
number of the next one, whose claims are in the first scored round after it, so that round has to be there too.
REPORT.json is the report before this one. Without it the old inputs are those of the study, with no tasks.

The headroom of a domain is what the best patch of each task costs, in all, per million bytes of the files that were
shipped, as in the study. For a sample of a model the sample counts, and a task without a patch counts whole. Every
file that `round.json` signs is held against its hash. Signatures and scores are checked by `nomon verify`, not here.
"""

import argparse
import hashlib
import json
import tomllib
from pathlib import Path

from nomon.receipts import verify_round_dir
from nomon.season import NETWORKS
from nomon.versions import finished
from spec.formats import DOMAINS, dump, encode
from spec.params import PPM, load

BASELINE = Path(__file__).resolve().parents[1] / "research/steering/season0-input.json"


def _rounds(folder: Path, end: int, network: dict) -> dict[int, tuple[dict, dict]]:
    """Summary and files of every round there is, as its last correction left it, up to the one with the first claims
    from round `end` on."""
    rounds, before = {}, None
    for number in sorted(int(path.name) for path in folder.iterdir() if path.name.isdecimal()):
        place, _ = finished(folder, network, number)[-1]
        one = verify_round_dir(place, previous_round_hash=before if number - 1 in rounds else None)
        if one["round"]["round"] != number:
            raise ValueError(f"folder {number} holds another round")
        if (said := (one["round"]["netuid"], one["round"]["network"])) != (network["netuid"], folder.resolve().name):
            wanted = f"{network['netuid']} of {folder.resolve().name}"
            raise ValueError(f"round {number} is from subnet {said[0]} of {said[1]}, and not from {wanted}")
        rounds[number], before = (one["round"], one["files"]), one["round_hash"]
        if number >= end and "stakes" in one["files"]:
            return rounds
    raise ValueError(f"no claims from round {end} on")


def _claims(rounds: dict, season: int) -> dict:
    """The season file, which is in the first scored round of a season."""
    for _, files in rounds.values():
        if files.get("stakes", {}).get("season") == season:
            return files["stakes"]
    raise ValueError(f"no round has the claims of season {season}")


def _shipped(task: dict) -> int:
    if task["sample_offset"] is not None:
        return task["new_tree_bytes"]
    return sum(size for _, size, *_ in task["new_files"])


def _best(results: list[dict]) -> dict[tuple, int]:
    """The smallest patch of each task that has one."""
    best: dict[tuple, int] = {}
    for row in results:
        if row["patch_bytes"] is not None:
            task = row["round"], row["domain"], row["index"]
            best[task] = min(row["patch_bytes"], best.get(task, row["patch_bytes"]))
    return best


def _summary(number: int, domain: str, files: dict, best: dict[tuple, int]) -> dict:
    """Tasks and headroom of one domain in one round."""
    tasks = [task for task in files.get("tasks", {}).get("tasks", []) if task["domain"] == domain]
    if not tasks:
        return {"status": "insufficient", "tasks": 0, "headroom_ppm": None}
    shipped = [_shipped(task) for task in tasks]
    left = sum(best.get((number, domain, task["index"]), size) for task, size in zip(tasks, shipped, strict=True))
    return {"status": "active", "tasks": len(tasks), "headroom_ppm": min(PPM, left * PPM // sum(shipped))}


def _facts(rounds: dict, number: int, notes: list[dict]) -> dict:
    """What a replay of this round needs. A void round plans nothing: the weights of the last scored round stay."""
    files = rounds[number][1]
    if not files:
        return {"stays": max((n for n, (_, scored) in rounds.items() if n < number and scored), default=None)}
    domains = files["state"]["domains"]
    lines = {d: [{key: codec[key] for key in ("hotkey", "gains")} for codec in domains[d]["line"]] for d in DOMAINS}
    # A gain ends when its hotkey leaves, so whoever has one was registered when the round was planned.
    paid = {codec["hotkey"] for line in lines.values() for codec in line if codec["gains"]}
    # A plan names the owner only if it burns something. Else it stands in context.json, which nobody signed.
    owner = {row[0] for plan in files["weights"] for row in plan["rows"] if row[2] == "burned"}
    if noted := not owner and number < len(notes):
        owner = {notes[number]["owner"]}
    facts = {"lines": lines, "owner": min(owner, default=None), "registered": sorted(paid | owner)}
    return facts | ({"noted": True} if noted else {})


def gather(folder: Path, season: int, networks: Path, previous: bytes | None = None) -> tuple[dict, dict]:
    """The two inputs of `nomon.season.report` for the season after `season`."""
    network = folder.resolve().name
    net, before = tomllib.loads(networks.read_text())[network], json.loads(previous) if previous else None
    p, study = load(network), json.loads(BASELINE.read_bytes())["study"]
    length = p["season_rounds"]
    over = range(season * length, (season + 1) * length)
    if over.stop > p["dry_rounds"]:
        raise ValueError("the report does not know the cut of D140 yet, which can begin in this season")
    rounds = _rounds(folder, over.stop, net)
    if missing := [number for number in over if number not in rounds]:
        raise ValueError(f"missing rounds {missing}")

    stakes = _claims(rounds, season)
    if before and (before["network"], before["season"], before["new"]["stakes"]) != (network, season, stakes):
        raise ValueError("not the report before this one")

    # An entry that was sealed runs the tasks of a round in a later one. What comes after the round with the claims
    # does not count, or the report would depend on the day on which it is made.
    best = _best([row for _, files in rounds.values() for row in files.get("results", [])])
    context = folder / "context.json"
    context = json.loads(context.read_bytes()) if context.is_file() else {"genesis": net["genesis"], "rounds": []}
    if context["genesis"] != net["genesis"]:
        raise ValueError(f"context.json is from another chain than {network} in {networks.name}")
    out = [
        {"round": number, "domains": {d: _summary(number, d, rounds[number][1], best) for d in DOMAINS}}
        | _facts(rounds, number, context["rounds"])
        for number in over
    ]
    unchecked = ["The signatures and scores of the rounds. `nomon verify` checks them."]
    if noted := [str(row["round"]) for row in out if row.pop("noted", False)]:
        unchecked.append(f"The owner in round {', '.join(noted)}. It is from context.json, which nobody signed.")
    if previous:
        unchecked.append(
            "The old inputs. They are from the report before this one, with the SHA-256 hash "
            f"{hashlib.sha256(previous).hexdigest()}. Its network, season and stakes fit these rounds, but its "
            "headroom, supply and other inputs were not worked out again."
        )

    inputs = before["new"]["inputs"] if before else study
    if not before and season:
        inputs = {d: row | {"supply": 0, "dry": 0, "insufficient": length} for d, row in study.items()}
    data = {
        "network": network,
        "study": study,
        "old": {"inputs": inputs, "stakes": stakes},
        "preferences": [row for _, files in rounds.values() for row in files.get("preferences", [])],
        "rounds": out,
        "unchecked": unchecked,
    }
    return _claims(rounds, season + 1), data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("rounds", type=Path)
    parser.add_argument("season", type=int)
    parser.add_argument("out", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--networks", type=Path, default=NETWORKS, help="another networks.toml, for a local chain")
    args = parser.parse_args(argv)
    previous = args.previous.read_bytes() if args.previous else None
    stakes, data = gather(args.rounds, args.season, args.networks, previous)
    args.out.with_suffix(".json").write_bytes(dump("stakes", stakes))
    args.out.with_name(f"{args.out.name}-input.json").write_bytes(encode(data))


if __name__ == "__main__":
    main()
