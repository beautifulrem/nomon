"""Links from one page of this repository to another must lead somewhere."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP = {".venv", "node_modules", "target"}


def dead_links(root: Path) -> list[str]:
    """Every relative link in a Markdown file under `root` whose target does not exist."""
    dead = []
    for page in sorted(p.relative_to(root) for p in root.rglob("*.md")):
        if not SKIP & set(page.parts):
            for target in re.findall(r"\]\(([^)#\s]+)(?:#[^)\s]*)?\)", (root / page).read_text()):
                if not target.startswith(("http", "mailto:")) and not (root / page.parent / target).exists():
                    dead.append(f"{page}: the link to {target} leads nowhere")
    return dead


def test_links_lead_somewhere():
    assert dead_links(ROOT) == []


def test_a_dead_link_is_found(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("[b](b.md#top) [self](a.md) [web](https://example.org/x.md) [up](../c.md)")
    assert dead_links(tmp_path) == [
        "docs/a.md: the link to b.md leads nowhere",
        "docs/a.md: the link to ../c.md leads nowhere",
    ]
