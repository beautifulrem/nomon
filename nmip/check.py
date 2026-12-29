"""Check the proposals in this folder, and that no version of the rules exists without one (docs/governance.md).

uv run --locked python -m nmip.check
"""

import hashlib
import json
import re
import subprocess
import sys
import tomllib
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

from spec.entries import cutoff_block, season
from spec.params import load, meta, version_path

ROOT = Path(__file__).resolve().parent.parent
STATES = ("draft", "review", "accepted", "active", "rejected", "withdrawn")
DECIDED = ("accepted", "active")
SECTIONS = ("Motivation", "Exact change", "Replay", "Security", "Reference code", "Interests of the author")
KEYS = {"authors", "blocks", "ends", "number", "reason", "replay", "rules", "state", "title", "updated"}
WEEK, IDLE_DAYS = 7 * 86_400, 90


def proposals(folder: Path) -> list[Path]:
    return sorted(folder.glob("[0-9][0-9][0-9][0-9]-*.md"))


def read(path: Path) -> tuple[dict, str]:
    """The head of a proposal, which is TOML between two lines of `+++`, and its text."""
    parts = path.read_text().split("+++\n", 2)
    if len(parts) != 3 or parts[0]:
        raise ValueError("it does not begin with its head between two lines of +++")
    return tomllib.loads(parts[1]), parts[2]


def known() -> dict:
    """The table of rules/frozen.json, with the start that a version has in its own file for single networks."""
    table = json.loads((ROOT / "rules/frozen.json").read_bytes())["versions"]
    return {number: entry | meta(version_path(int(number))) for number, entry in table.items()}


def _start(version: dict, network: str) -> int | None:
    """The first round of a version on this network, or None if it does not start there."""
    return version.get(f"from_round_{network}", version["from_round"])


def complete(folder: Path, head: dict, text: str) -> list[str]:
    """What is missing before anybody is asked to read it."""
    found = [
        f"nothing under {name!r}" for name in SECTIONS if not re.search(rf"^## {name}\n+[^#\s]", text, re.MULTILINE)
    ]
    if "rules" in head:
        data = (folder / head["replay"]["file"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != head["replay"]["sha256"]:
            found.append("the replay has another hash")
        report = json.loads(data)
        if report["rules"] != head["rules"]["rules"]:
            found.append("the replay ran with other rules")
        if not report["rounds"]:
            found.append("the replay judged no round")
    return found


def _waited(head: dict, versions: dict, networks: dict) -> list[str]:
    """A week of review, then a week of notice, on every network that has begun."""
    version = versions[str(head["rules"]["version"])]
    if (version["rules"], version["spec"]) != (head["rules"]["rules"], head["rules"]["spec"]):
        return ["rules/frozen.json has other hashes for this version"]
    found = []
    for name, network in networks.items():
        if (start := _start(version, name)) is None:
            continue
        week, first, p = WEEK // network["block_seconds"], network["first_cutoff"], load(name)
        review, accepted = head["blocks"][name]["review"], head["blocks"][name]["accepted"]
        active = cutoff_block(start, first, p)
        if accepted - review < week:
            found.append(f"{name}: {accepted - review} blocks of review, and {week} are needed")
        if active - accepted < week:
            found.append(f"{name}: it is active in block {active}, less than {week} blocks after its acceptance")
    return found


def _sudden(head: dict, networks: dict) -> list[str]:
    """The formats that end earlier than one whole season after the acceptance."""
    found = []
    for name, network in networks.items():
        for end in head.get("ends", []):
            p, accepted = load(name), head["blocks"][name]["accepted"]
            now = season(max(0, (accepted - network["first_cutoff"]) // p["round_blocks"]), p)
            if end["last_season"][name] <= now:
                found.append(f"{name}: {end['format']} ends without a season of notice")
    return found


def _wrong(folder: Path, number: int, head: dict, text: str, versions: dict, networks: dict) -> list[str]:
    state = head["state"]
    rules = {
        f"unknown keys {sorted(head.keys() - KEYS)}": head.keys() <= KEYS,
        f"its number is not {number}": head["number"] == number,
        "title or authors are missing": bool(head["title"] and head["authors"]),
        f"unknown state {state!r}": state in STATES,
        "the reason is missing": state not in ("rejected", "withdrawn") or bool(head.get("reason")),
    }
    found = [what for what, right in rules.items() if not right]
    if state in ("review", *DECIDED):
        found += complete(folder, head, text)
    if state in DECIDED:
        found += _sudden(head, networks)
        if "rules" in head:
            found += _waited(head, versions, networks)
    return found


def releases(file: Path = ROOT / "nmip/releases.toml") -> list[dict]:
    return tomllib.loads(file.read_text()).get("release", [])


def misstated(published: list[dict], root: Path = ROOT) -> list[str]:
    """The releases that nmip/releases.toml leaves out or gets wrong. The commit with the tag knows its own numbers."""
    found = []
    listed = {release["version"]: release for release in published}
    for tag in _git(root, "tag", "--list", "v[0-9]*").split():
        networks = tomllib.loads(_git(root, "show", f"{tag}:networks.toml"))
        rules = tomllib.loads(_git(root, "show", f"{tag}:rules.toml"))["meta"]["version"]
        ends = {name: network["last_season"] for name, network in networks.items()}
        release = listed.get(tag.removeprefix("v"), {"rules": None, "last_season": {}})
        if release["rules"] != rules or not ends.items() <= release["last_season"].items():
            found.append(f"nmip/releases.toml: {tag} has rules {rules} and ends with {ends}")
    return found


def _git(root: Path, *command: str) -> str:
    return subprocess.run(["git", "-C", root, *command], check=True, capture_output=True, text=True).stdout


def _overtaken(versions: dict, published: list[dict]) -> list[str]:
    """A release pays by the rules it knows until its last season is over, and nothing can tell it of newer ones."""
    return [
        f"version {number} of the rules starts on {name} in season {start}, "
        f"and release {release['version']} pays by older rules until season {end} ends"
        for number, version in versions.items()
        for release in published
        if release["rules"] < int(number)
        for name, end in release["last_season"].items()
        if (first := _start(version, name)) is not None and (start := season(first, load(name))) <= end
    ]


def problems(folder: Path, versions: dict, networks: dict, published: list[dict]) -> list[str]:
    """`versions` is the table of `known`, `networks` the content of networks.toml, `published` the releases."""
    found, accepted = [], Counter()
    for number, path in enumerate(proposals(folder), 1):
        try:
            head, text = read(path)
            wrong = _wrong(folder, number, head, text, versions, networks)
            if head["state"] in DECIDED and "rules" in head:
                accepted[str(head["rules"]["version"])] += 1
        except (OSError, ValueError, KeyError, TypeError) as error:
            wrong = [f"missing or not readable: {error}"]
        found += [f"{path.name}: {what}" for what in wrong]
    # The first version held before there was anybody to ask, and a local chain asks nobody.
    found += [
        f"version {number} of the rules has {accepted[number]} accepted proposals, not one"
        for number, version in versions.items()
        if number != "1"
        and accepted[number] != 1
        and (accepted[number] or any(_start(version, name) is not None for name in networks))
    ]
    found += [
        f"nmip/releases.toml: {release['version']} does not say when it ends on {name}"
        for release in published
        for name in networks
        if name not in release["last_season"]
    ]
    return found + _overtaken(versions, published)


def idle(folder: Path, today: date) -> list[str]:
    """Open proposals that nobody has touched for a long time. They get a warning, and then they are closed."""
    heads = {path.name: read(path)[0] for path in proposals(folder)}
    return [
        name
        for name, head in heads.items()
        if head["state"] in ("draft", "review") and (today - head["updated"]).days >= IDLE_DAYS
    ]


if __name__ == "__main__":
    wrong = problems(ROOT / "nmip", known(), tomllib.loads((ROOT / "networks.toml").read_text()), releases())
    wrong += misstated(releases())
    for name in idle(ROOT / "nmip", datetime.now(UTC).date()):
        print(f"warning: {name} has been idle for {IDLE_DAYS} days", file=sys.stderr)
    print("\n".join(wrong) or "all proposals are in order")
    sys.exit(1 if wrong else 0)
