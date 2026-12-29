"""Links from one page of this repository to another must lead somewhere."""

import re
import tomllib
from datetime import UTC, date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP = {".venv", "dist", "node_modules", "target"}  # what a build or a download makes; website/check.mjs reads dist


def today() -> date:
    """The day in UTC, as CI has it. By the clock of a machine east of it a day would pass some hours earlier."""
    return datetime.now(UTC).date()


def headings(page: Path) -> set[str]:
    """The names by which a link reaches the parts of a page: lower case, no punctuation, a hyphen for each space.
    A comment in a block of code begins like a heading and is none. A block ends with as many backticks as it began
    with, or more, so that it can hold a shorter one."""
    prose = re.sub(r"^(`{3,}).*?^\1`*[ \t]*$", "", page.read_text(), flags=re.MULTILINE | re.DOTALL)
    found = re.findall(r"^#+ (.+)$", prose, re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in found}


def dead_links(root: Path) -> list[str]:
    """Every relative link in a Markdown file under `root` whose file, or whose heading in that file, does not exist."""
    dead = []
    for page in sorted(p.relative_to(root) for p in root.rglob("*.md")):
        if not SKIP & set(page.parts):
            for link, file, heading in re.findall(r"\]\((([^)#\s]*)(?:#([^)\s]*))?)\)", (root / page).read_text()):
                target = root / page.parent / file if file else root / page
                if link.startswith(("http", "mailto:")):
                    continue
                if not target.exists():
                    dead.append(f"{page}: the link to {file} leads nowhere")
                elif heading and target.suffix == ".md" and heading not in headings(target):
                    dead.append(f"{page}: the link to {link} leads to no heading")
    return dead


def test_links_lead_somewhere():
    assert dead_links(ROOT) == []


def test_a_dead_link_is_found(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text(
        "## A part, named\n[b](b.md#top) [self](a.md) [web](https://example.org/x.md#y) [up](../c.md)"
        " [part](a.md#a-part-named) [here](#a-part-named) [none](a.md#another) [gone](#top)"
        " [comment](#install-it)\n```sh\n# Install it\n```\n"
        "````md\n```sh\n# Not this\n```\n````\n## After code\n[after](#after-code) [inner](#not-this)\n"
    )
    assert dead_links(tmp_path) == [
        "docs/a.md: the link to b.md leads nowhere",
        "docs/a.md: the link to ../c.md leads nowhere",
        "docs/a.md: the link to a.md#another leads to no heading",
        "docs/a.md: the link to #top leads to no heading",
        "docs/a.md: the link to #install-it leads to no heading",
        "docs/a.md: the link to #not-this leads to no heading",
    ]


def test_a_dead_address_is_kept_only_until_its_day():
    """What lychee.toml keeps out of `deploy/check.sh links` has the day and the reason in the line above it."""
    lines = (ROOT / "lychee.toml").read_text().splitlines()
    kept = [number for number, line in enumerate(lines) if line.lstrip().startswith(("'", '"'))]
    assert len(kept) == len(tomllib.loads("\n".join(lines))["exclude"]), "one address on each line"
    for number in kept:
        day = re.fullmatch(r"\s*# until (\d{4}-\d\d-\d\d): \S.*", lines[number - 1])
        assert day and date.fromisoformat(day[1]) >= today(), f"{lines[number]}: open it again, or give it a day"
