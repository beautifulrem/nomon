"""Write into the pages what they take from networks.toml, state.toml and claims.toml (DOC-08, DOC-11, DOC-14).

    uv run deploy/pages.py    writes every generated part; tests/test_pages.py fails when one is out of date

A generated part stands between two comments, `begin` and `end` with its name. Nobody types inside one, and
tests/test_pages.py refuses a NetUID, a state or a count that stands outside, on every page that is published.
"""

import argparse
import re
import subprocess
import sys
import tomllib
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PART = re.compile(r"(<!-- begin ([\w-]+) -->)(.*?)(<!-- end \2 -->)", re.DOTALL)
SAID_IN = {"README.md": "README", "docs/judges.md": "judging guide", "website/src/index.html": "home page"}
REQUIRED_PARTS = {
    "README.md": ["status"],
    "docs/judges.md": ["status", "counts", "steps", "criteria", "numbers", "ours"],
    "docs/open.md": ["status", "counts", "open", "limits"],
    "website/src/index.html": ["state", "state"],
}
DAY = timedelta(days=1)


def load(name: str) -> dict:
    return tomllib.loads((ROOT / name).read_text())


def last_success(network: dict, state: dict) -> datetime | None:
    """When weights were last set, by the clock of the chain. Weights are the one feature that state.toml follows."""
    if not any(state["weights"]):
        return None
    if isinstance(state.get("weights_time"), datetime):
        return state["weights_time"]
    return state["time"] - timedelta(seconds=(state["block"] - state["weights_block"]) * network["block_seconds"])


def overdue(networks: dict, states: dict, now: datetime) -> list[str]:
    """Networks whose weights the pages call running although the last success is more than 24 hours old."""
    late = []
    for name, state in states.items():
        success = last_success(networks[name], state)
        if success and state["time"] - success <= DAY < now - success:
            hours = (now - success) // timedelta(hours=1)
            late.append(f"{name}: called running, but the last success was {hours} hours ago. Read the chain again")
    return late


def sentences(name: str, network: dict, state: dict) -> list[str]:
    """What state.toml says about one network: where and when, registration, emission, weights, rounds, keys."""
    where = f"{name.capitalize()}, subnet {network['netuid']}"
    read = f"block {state['block']:,} on {state['time']:%Y-%m-%d} at {state['time']:%H:%M} UTC"
    if not state["registered"]:
        return [f"{where}: there was no such subnet at {read}."]
    weights, success = "No weights are on chain.", last_success(network, state)
    if success:
        by = " and ".join(f"{count} for mechanism {number}" for number, count in enumerate(state["weights"]))
        # Only what succeeded in the 24 hours before the reading is called running.
        verb = "are running" if state["time"] - success <= DAY else "have stopped"
        weights = (
            f"Weights {verb}: the newest are from block {state['weights_block']:,}. Validators that set them: {by}."
        )
    return [
        f"{where}, read at {read}.",
        f"Registered at block {state['registered']:,}.",
        f"Emission started at block {state['emission']:,}." if state["emission"] else "Emission has not started.",
        weights,
        f"Rounds: {state['rounds']:,}. Records: {state['records']:,}." if state["rounds"] else "No round has run.",
        f"Registered keys: {state['uids']}. With a validator permit: {state['validators']}.",
    ]


def whose(network: dict, state: dict) -> str:
    """How many keys on the subnet have a coldkey that networks.toml lists as ours (docs/formats.md, section 9)."""
    ours = {network["owner"], *(coldkey["address"] for coldkey in network.get("coldkeys", []))}
    listed = sum(coldkey in ours for coldkey in state["coldkeys"])
    return (
        f"With a coldkey that `networks.toml` lists as ours: {listed}. "
        f"With another coldkey: {len(state['coldkeys']) - listed}."
    )


def cell(value: str | date) -> str:
    """A cell that waits for its content says so, with the day."""
    return f"not yet, {value}" if isinstance(value, date) else value


def proof(claim: dict) -> tuple[str, str]:
    """The cells "evidence" and "link" of a claim, for a page in docs/."""
    if "not_yet" in claim:
        return cell(claim["not_yet"]), cell(claim["not_yet"])
    link = claim.get("link") or claim.get("receipt") or claim["url"]
    target = link if link.startswith("https://") else f"../{link}"
    evidence = f"`{claim['command']}`" if "command" in claim else "the file" if "receipt" in claim else "the page"
    return evidence, f"[{link.removeprefix('https://')}]({target})"


def kept(claim: dict) -> str:
    """The cell of a step that links to what its command printed for us."""
    return cell(claim["not_yet"]) if "not_yet" in claim else f"[{claim['recorded']}](../{claim['recorded']})"


def made_in(claim: dict) -> str:
    """The pages that make a claim. The table of the judging guide makes every claim that has a criterion."""
    pages = {*claim.get("quotes", {}), *(["docs/judges.md"] if "criterion" in claim else [])}
    return ", ".join(said for page, said in SAID_IN.items() if page in pages)


def table(head: str, rows: list[str]) -> str:
    return "\n".join([head, re.sub(r"[^|]+", "---", head), *rows])


def parts() -> dict[str, str]:
    """Every generated part by its name."""
    networks, states, file = load("networks.toml"), load("state.toml"), load("claims.toml")
    told = {name: sentences(name, networks[name], state) for name, state in states.items()}
    claims = sorted(file["claim"], key=lambda claim: str(claim.get("not_yet", "")))
    waiting = [claim for claim in claims if "not_yet" in claim]
    proven = [claim for claim in claims if "not_yet" not in claim]
    criteria = {key: entry for key, entry in file["criteria"].items() if isinstance(entry, dict)}
    return {
        "status": "\n\n".join(f"> **{first}** {' '.join(rest)}" for first, *rest in told.values()),
        "state": " ".join(" ".join(all_) for all_ in told.values()),
        "form": "\n\n".join(" ".join(all_) for all_ in told.values()),
        "ours": "\n\n".join(
            f"{name.capitalize()}: the coldkey that owns the subnet is `{networks[name]['owner']}`. {all_[-1]} "
            f"{whose(networks[name], states[name])}"
            for name, all_ in told.items()
        ),
        "steps": table(
            "| Do this | See that | What it printed for us |",
            [f"| {' | '.join([proof(claim)[0], claim['see'], kept(claim)])} |" for claim in claims if "see" in claim],
        ),
        "criteria": table(
            "| Criterion, points | Our claim | Evidence | Link | What this does not show |",
            [
                f"| {entry['name']}, {entry['points']} | {claim['claim']} | {' | '.join(proof(claim))} | {claim['gap']} |"
                for key, entry in criteria.items()
                for claim in claims
                if claim.get("criterion") == key
            ],
        ),
        "numbers": table(
            "| Number | We said beforehand | Measured again in public | Recomputed by somebody outside |",
            [
                f"| {row['what']} | {row['claimed']} | {cell(row['measured'])} | {cell(row['recomputed'])} |"
                for row in file["number"]
            ],
        ),
        "counts": f"{len(proven)} of {len(claims)} claims have a proof that is run or opened. "
        f'{len(waiting)} say "not yet".',
        "open": table(
            "| Due | Claim | What is missing | Made in | Package |",
            [
                f"| {claim['not_yet']} | {claim['claim']} | {claim['gap']} | {made_in(claim)} | {claim['package']} |"
                for claim in waiting
            ],
        ),
        "limits": table(
            "| Claim | Proof | What the proof does not show |",
            [f"| {claim['claim']} | {' in '.join(proof(claim))} | {claim['gap']} |" for claim in proven],
        ),
    }


def filled(text: str, new: dict[str, str]) -> str:
    """A page with its generated parts written again. A part keeps its own lines if it had them."""

    def part(found: re.Match) -> str:
        begin, name, old, end = found.groups()
        if name not in new:
            sys.exit(f"No generated part is called {name}. There are: {', '.join(new)}")
        gap = "\n" if "\n" in old else ""
        return f"{begin}{gap}{new[name]}{gap}{end}"

    return PART.sub(part, text)


def pages(root: Path = ROOT) -> list[Path]:
    """The pages of the repository, also new ones that Git does not track yet."""
    if not (root / ".git").exists():
        return sorted({*root.rglob("*.md"), *root.rglob("*.html")})
    listed = ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard", "*.md", "*.html"]
    names = subprocess.run(listed, check=True, capture_output=True, text=True).stdout.split("\0")
    return [root / name for name in sorted(set(names)) if name and (root / name).exists()]


def missing_markers(root: Path = ROOT) -> list[str]:
    """Required generated markers that are missing, out of order or unclosed."""
    wrong = []
    for rel, wanted in REQUIRED_PARTS.items():
        if rel.startswith("website/") and not (root / "website").exists():
            continue
        if not (root / rel).is_file():
            wrong.append(f"{rel}: missing")
            continue
        have = [found[2] for found in PART.finditer((root / rel).read_text())]
        if have != wanted:
            wrong.append(f"{rel}: has {have}, needs {wanted}")
    for page in pages(root):
        rest = PART.sub("", page.read_text())
        if "<!-- begin " in rest or "<!-- end " in rest:
            wrong.append(f"{page.relative_to(root).as_posix()}: unclosed generated marker")
    return wrong


def compare_form(draft: str, form: str) -> list[str]:
    """Reversible equality check for an external submission draft against the generated form text."""
    return [] if form in draft else ["draft does not hold the current generated form text"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--compare", type=Path, help="check that a submission draft holds the generated form text")
    args = parser.parse_args()
    if args.compare is not None:
        if not args.compare.is_file():
            sys.exit(f"{args.compare}: missing")
        problems = compare_form(args.compare.read_text(), parts()["form"])
        if problems:
            sys.exit(f"{args.compare}: {'; '.join(problems)}")
        print(f"ok {args.compare}")
        return
    if problems := missing_markers(ROOT):
        sys.exit("\n".join(problems))
    new, said = parts(), overdue(load("networks.toml"), load("state.toml"), datetime.now(UTC))
    for page in pages():
        old = page.read_text()
        if (text := filled(old, new)) != old:
            page.write_text(text)
            said.append(f"{page.relative_to(ROOT)}: written")
    print("\n".join(said) if said else "every page is up to date")


if __name__ == "__main__":
    main()
