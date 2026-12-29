"""uv run -m vectors.export DIRECTORY writes a standalone copy of one rules version."""

import hashlib
import re
import sys
import tomllib
from pathlib import Path

from spec import formats, params, records
from vectors.cases import cases, coverage
from vectors.make import HERE, P, raw


def parameters(p):
    lines = ["# Parameters for the examples", "", "| Parameter | Value |", "|---|---:|"]
    for key, value in p.items():
        shown = f"{value:,}" if isinstance(value, int) else raw(value)
        lines.append(f"| `{key}` | {shown} |")
    return "\n".join(lines) + "\n\n"


def prose():
    docs = HERE.parent / "docs"
    engine = parameters(P)
    # Only the full checkout includes the background chapters. The guide specifies every operation in both.
    if (docs / "engine.md").is_file():
        text = (docs / "engine.md").read_text()
        engine += text[text.index("## 2. Codec interface") : text.index("## 8. Data")]
    return {
        "README.md": (HERE / "guide.md").read_text(),
        "formats.md": (docs / "formats.md").read_text(),
        "engine.md": engine,
    }


def rule_numbers(data):
    rules = tomllib.loads(data.decode())
    return raw(
        {
            "meta": {k: v for k, v in rules["meta"].items() if isinstance(v, int)},
            "params": {
                k: {n: v for n, v in row.items() if n in ("value", "testnet", "localnet")}
                for k, row in rules["param"].items()
            },
            "weights": {k: row["weight_ppm"] for k, row in rules["domain"].items()},
            "since": {k: row["since"] for k, row in rules["subnet"].items()},
        }
    )


def check_numbers(pages, p, rules=None):
    table = parameters(p)
    if not pages["engine.md"].startswith(table):
        raise ValueError("parameter table disagrees with the rules")
    pages = pages | {"engine.md": pages["engine.md"].removeprefix(table)}
    if pages["engine.md"] or (HERE.parent / "docs/engine.md").exists():
        check_chapters(pages, p)
    else:
        del pages["engine.md"]
    check_reviewed_numbers(pages, p, rules if rules is not None else params.RULES.read_bytes())


def check_chapters(pages, p):
    # Bind quoted limits, including their units. Other numbers include examples, measurements,
    # structural constants and dates. A new numeral anywhere must be reviewed before export.
    bounds = {
        "round_blocks": "a round is {:,} blocks",
        "open_blocks": "within {:,} blocks after the opening",
        "list_block": "after block {:,} (`list_block`)",
        "list_deadline_block": "on chain by {:,}",
        "start_block": "{:,}                    the ",
        "plan_block": "{:,}                   registered hotkeys",
        "publish_block": "{:,} at the latest",
        "max_entries": "beyond the {}th",
        "season_rounds": "on testnet {}.",
        "sealed_rounds": "`sealed_rounds` = {} rounds",
        "growth_rounds": "`growth_rounds` = {} more rounds",
        "wait_rounds": "`wait_rounds` = {} rounds",
        "tasks_per_round": "Fewer than {} at the end",
        "start_cap_ppm": "start_cap_ppm = {:,}",
        "project_min_days": "at least {} days old",
        "young_projects_max": "already {} of those",
        "source_max": "a source that already has {}.",
    }
    all_text = "\n".join(pages.values())
    for key, phrase in bounds.items():
        if phrase.format(p[key]) not in all_text:
            raise ValueError(f"prose disagrees with {key}")
    for n in (1, 2):
        if f"{records.goal(p, n):,}" not in all_text:
            raise ValueError("wrong wealth goal")


def check_reviewed_numbers(pages, p, rules):
    # Keep the literal examples separate from executable constants. This also catches a stale
    # conversion to days, percent or MiB when only the TOML value changes.
    reviewed = {
        "rules.toml": "3651faecba6b3c509a02634b8da7a4c5e40661ebf14af4bd57f93f9c6885edcb",
        "README.md": "67fd98e3dc1800814d3f35515adf939ec0407d0d403d055b338b97a164f68491",
        "formats.md": "fa5422c84d0225059307e34b79bdfb5c535e5cd51ff28c68ed2fba44796683cc",
        "engine.md": "1af9bd1046456b46028f6e4bbb942eeb5c527f8d33e646580c494a6d1aa27d2a",
        "parameters": "e526ee352af81177d45e9d1f9f35335315d566211bd8af7d00c549b1896aa3cd",
    }
    if hashlib.sha256(rule_numbers(rules).encode()).hexdigest() != reviewed["rules.toml"]:
        raise ValueError("review numbers in rules.toml")
    for name, text in (pages | {"parameters": raw(p)}).items():
        numbers = re.findall(r"[0-9]+(?:[.,_][0-9]+)*", text)
        found = hashlib.sha256(raw(numbers).encode()).hexdigest()
        if reviewed.get(name) != found:
            raise ValueError(f"review numbers in {name}: {found}")


def schema():
    return {
        "files": formats.FILES,
        "ranges": formats.RANGES,
        "patterns": formats.PATTERNS,
        "order": formats.ORDER,
        "texts": formats.TEXTS,
        "address": formats.ADDRESS.pattern,
        "moving": formats.MOVING,
        "domains": formats.DOMAINS,
        "handed_in": formats.HANDED_IN,
    }


def vector_bytes(fn, value):
    # Budget splits use arbitrary precision, outside the archive's integer range.
    return raw(value).encode() if fn == "split_mechanisms" else formats.encode(value)


def export(folder):
    pages = prose()
    rules = params.RULES.read_bytes()
    check_numbers(pages, P, rules)
    rows = list(cases())
    index = coverage(rows)
    files = {name: text.encode() for name, text in pages.items()}
    files["rules.toml"] = rules
    files["schema.json"] = raw(schema()).encode()
    files["coverage.json"] = raw(index).encode()
    files["vectors.jsonl"] = b"".join(vector_bytes(row["fn"], row) + b"\n" for row in rows)
    manifest = {
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        "rules_version": params.meta()["version"],
        "vectors": len(rows),
    }
    folder.mkdir()
    for name, data in files.items():
        (folder / name).write_bytes(data)
    (folder / "manifest.json").write_bytes(formats.encode(manifest))
    print(len(rows), "vectors,", len(index["rules"]), "boundary groups,", len(index["codes"]), "codes")


if __name__ == "__main__":
    export(Path(sys.argv[1]))
