"""Run the commands that the pages show, and write down when they last worked (DOC-03, DOC-09).

    uv run deploy/commands.py             every command that needs no network
    uv run deploy/commands.py --network   the others and the named tests too; then website/checked.json gets the day, the
                                          versions and the blocks that worked

The line above each block of commands (```sh) says who runs it:

    <!-- run -->                 this program, in the root of the repository
    <!-- run: network -->        this program, with --network
    <!-- test: path::name -->    a test that does the same steps, with --network also this program
    <!-- not run: reason -->     nobody, because it cannot be undone or needs what no machine of ours has

A block of text right behind a block that runs is its output. `…` stands for what differs from run to run. The blocks of
one page run in order, and TMPDIR is a new folder for them. Exit code: 0 all worked, 1 at least one did not. Where
pytest skips a test, the line says "not checked: " and the page gets no day.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BOUND_SECONDS = 900
CHECKED = ROOT / "website/checked.json"
SKIPPED = re.compile(r"^(?:.*, )?\d+ skipped\b.* in [\d.]+s", re.MULTILINE)  # the last line of pytest
BLOCK = re.compile(
    r"(?:^<!-- ([^\n]*?) -->\n)?^```sh\n(.*?)^```$(?:\n\n^```text\n(.*?)^```$)?", re.MULTILINE | re.DOTALL
)


class Block(NamedTuple):
    how: str  # what the line above it says; empty if there is none
    commands: str
    output: str


def blocks(text: str) -> list[Block]:
    return [Block(how, commands, output) for how, commands, output in BLOCK.findall(text)]


def pages() -> dict[str, str]:
    """{file: text} of the documents on the site that are published already."""
    listed = json.loads((ROOT / "website/pages.json").read_text())
    names = [page["file"] for section in listed for page in section["pages"] if "waits" not in page]
    return {name: (ROOT / name).read_text() for name in names}


def differs(expected: str, printed: str) -> str:
    """The first expected line that the output does not have at its place, or nothing."""
    lines = iter(printed.splitlines())
    for line in expected.splitlines():
        pattern = re.escape(line.rstrip()).replace("…", ".*")
        if line.strip() != "…" and not any(re.fullmatch(pattern, found.rstrip()) for found in lines):
            return line
    return ""


def tested(block: Block) -> Block:
    """A block that a test covers, as the command for that test."""
    name = block.how.removeprefix("test: ")
    return Block("run", f"uv run --locked pytest -q {name}\n", "") if name.startswith("tests/") else block


def run(page: str, shown: list[Block], unchecked: set[str]) -> list[str]:
    """What went wrong when the blocks of one page ran. A page with a skipped test joins `unchecked`."""
    wrong = []
    with tempfile.TemporaryDirectory() as folder:
        for block in map(tested, shown):
            done = subprocess.run(
                ["bash", "-euo", "pipefail", "-c", block.commands],
                check=False,
                cwd=ROOT,
                env=os.environ | {"TMPDIR": folder, "COLUMNS": "100", "NO_COLOR": "1"},
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=BOUND_SECONDS,
            )
            first = block.commands.splitlines()[0]
            if done.returncode:
                wrong.append(f"{page}: `{first}` ended with {done.returncode}\n{done.stdout[-2000:]}")
            elif line := differs(block.output, done.stdout):
                wrong.append(f"{page}: `{first}` did not print {line!r}\n{done.stdout[-2000:]}")
            if skipped := SKIPPED.search(done.stdout):
                unchecked.add(page)
            verdict = "BROKEN" if done.returncode else "not checked:" if skipped else "ran"
            print(f"{verdict:<8} {page}: {first}", flush=True)
    return wrong


def versions() -> dict:
    """The day, the rules and the runtime of the chain, as every endpoint names it."""
    from nomon.chain import Chain

    chain = Chain(tomllib.loads((ROOT / "networks.toml").read_text())["testnet"])
    runtime = chain.agreed(lambda link: link.query(("System", "LastRuntimeUpgrade"))["spec_version"])
    rules = tomllib.loads((ROOT / "rules.toml").read_text())["meta"]["version"]
    return {"day": f"{datetime.now(UTC):%Y-%m-%d}", "rules": rules, "runtime": runtime}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--network", action="store_true", help="also what needs a network; then write checked.json")
    parser.add_argument("pages", nargs="*", help="files of these pages only; nothing is written then")
    args = parser.parse_args()
    wanted = ("run", "run: network", "test: tests/") if args.network else ("run",)
    chosen = {
        page: shown
        for page, text in pages().items()
        if (not args.pages or page in args.pages)
        and (shown := [b for b in blocks(text) if b.how == "run" or b.how.startswith(wanted[1:])])
    }
    unchecked: set[str] = set()
    wrong = [problem for page, shown in chosen.items() for problem in run(page, shown, unchecked)]
    print(*wrong, sep="\n")
    if args.network and not wrong and not args.pages:
        seen = versions()
        worked = {p: seen | {"worked": [b.commands for b in s]} for p, s in chosen.items() if p not in unchecked}
        CHECKED.write_text(json.dumps(worked, indent=1) + "\n")
        print(f"{CHECKED.relative_to(ROOT)}: written")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
