"""The generated parts of the wiki: its map, the index of studies, and tables from recorded results (docs/wiki/)."""

import json
import re
import tomllib
from pathlib import Path
from statistics import geometric_mean

from .reference import row, table

ROOT = Path(__file__).resolve().parent.parent
GENERAL = ("zstd_patch", "xdelta3", "bsdiff", "hdiff")
ENGINES = ("g1", "g2", "g3")
RERUN = {
    "tested": "yes, a test repeats a part of it",
    "script": "yes, with one command",
    "machines": "only on such machines, or with that chain",
    "stopped": "no: it was not finished",
}
# One pair for each form of package, chosen by name so that a reader finds the project again.
EXAMPLES = {"deb": "yaha", "wheelnat": "psycopg-binary", "container": "alpine", "native": "golangci_golangci-lint"}
FORMS = {"deb": "Debian package", "wheelnat": "Python wheel", "container": "container layer", "native": "program"}


def title(page: str) -> str:
    return (ROOT / page).read_text().splitlines()[0].removeprefix("# ")


def map_of_topics() -> str:
    sections = json.loads((ROOT / "website/pages.json").read_text())
    rows = []
    for page in next(section["pages"] for section in sections if section["pages"][0]["file"] == "docs/wiki/index.md")[
        1:
    ]:
        file = ROOT / page["file"]
        if file.is_file():
            asked = re.search(r"\*\*Questions:\*\* (.+?\?)", file.read_text())
            rows.append(row(f"[{title(page['file'])}]({file.name})", asked[1] if asked else ""))
    return table("| Page | Answers |", rows)


def waiting() -> str:
    """The pages of the plan that are not published yet."""
    sections = json.loads((ROOT / "website/pages.json").read_text())
    missing = [p["label"] for section in sections for p in section["pages"] if "waits" in p]
    return f"Not published yet: {', '.join(missing)}." if missing else "Every page of the plan is published."


def studies(kept: dict) -> str:
    rows = [
        row(
            f"`research/{name}/`",
            s["question"],
            s["method"],
            s["result"],
            s["day"],
            RERUN[s["rerun"]],
            f"[{title(s['page'])}](../{s['page'].removeprefix('docs/')})",
        )
        for name, s in kept["study"].items()
    ]
    return table("| Study | Question | Data and method | Result | Day | Can it be repeated? | Used in |", rows)


def failures(kept: dict) -> str:
    rows = [row(f["idea"], f["what"], f["instead"], f"`research/{f['study']}/`") for f in kept["failure"]]
    return table("| Idea | What happened | What we do instead | Study |", rows)


def update_examples() -> str:
    lines = (ROOT / "research/domain-study/results/sizes.jsonl").read_text().splitlines()
    pairs = {(pair["kind"], pair["family"]): pair for pair in map(json.loads, lines)}
    rows = []
    for kind, family in EXAMPLES.items():
        size, shipped = pairs[kind, family]["size"], pairs[kind, family]["shipped"]
        best = [min(size[name] for name in names if name in size) for names in (GENERAL, ENGINES)]
        rows.append(row(FORMS[kind], f"`{family}`", f"{shipped:,}", *(f"{bytes_:,}" for bytes_ in best)))
    return table("| Form | Project | Download, bytes | Best general patch | Best patch of our engines |", rows)


def dex() -> str:
    """What the renumbering of Android bytecode saves, from the smallest app to the largest."""
    lines = (ROOT / "research/domain-study/results/dex.jsonl").read_text().splitlines()
    apps = sorted(map(json.loads, lines), key=lambda app: app["dex_bytes"])
    left = [app["dex_aware"] / app["raw"] for app in apps]
    rows = [
        row(f"`{a['family']}`", f"{a['dex_bytes']:,}", f"{a['raw']:,}", f"{a['dex_aware']:,}", f"{1 - part:.0%}")
        for a, part in zip(apps, left, strict=True)
    ]
    smaller = sum(part < 1 for part in left)
    return (
        table("| App | Bytecode, bytes | Patch before | Patch after | Saved |", rows)
        + f"\n\nSmaller in {smaller} of {len(apps)} apps, by {1 - geometric_mean(left):.0%} in the geometric mean."
    )


def defences() -> str:
    """The season of E14: who is paid when one defence is off, in percent of what the honest author gets with all on."""
    paid = json.loads((ROOT / "research/record-rule/defences.json").read_text())
    base = paid["none"]["author"]
    rows = [
        row(off, *(f"{line.get(who, 0) / base:.1%}" for who in ("author", "follower", "inventor")))
        for off, line in paid.items()
    ]
    return table("| Switched off | Honest author | Follower who copies | Inventor of projects |", rows)


def parts() -> dict[str, str]:
    kept = tomllib.loads((ROOT / "research/studies.toml").read_text())
    return {
        "wiki-map": map_of_topics(),
        "waiting": waiting(),
        "studies": studies(kept),
        "failures": failures(kept),
        "update-examples": update_examples(),
        "defences": defences(),
        "dex": dex(),
    }
