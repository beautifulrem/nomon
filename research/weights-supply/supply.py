"""Usable tasks of AI weights for each recorded term, and the records that invented projects would win.

    uv run --locked python -m research.weights-supply.supply > research/weights-supply/supply.json

Reads outcomes.jsonl. Honest projects get the outcome that the fetch gave, the draw is that of rules version 1, and the
attack is that of X13 (research/invented-projects/x13.py) with 1,000 terms.
"""

import json
from importlib import import_module
from pathlib import Path
from statistics import mean

x13 = import_module("research.invented-projects.x13")
P = x13.P
ATTACKS = ((5, 90), (20, 90), (2, 365), (3, 365), (5, 365))
LONG = ("2026-12-24T00:00:00Z/2026-12-27", "2026-12-25T00:00:00Z/2026-12-28")  # the terms that fill a draw at one place


def read():
    terms = {}
    for line in (Path(__file__).parent / "outcomes.jsonl").read_text().splitlines():
        row = json.loads(line)
        terms.setdefault(row["term"], {}).setdefault(row["seed"], []).append(row)
    return terms


def draw(rows, places, need=P["tasks_per_round"]):
    """Tasks and requests of one draw that stops at `need` tasks, as spec.tasks.fix does."""
    tasks = young = requests = 0
    for row in rows:
        if tasks == need:
            break
        if row["young"] and young == P["young_projects_max"]:
            continue
        usable = "ok" in row["places"][:places]
        requests += sum(row["requests"][:places])
        tasks += usable
        young += usable and row["young"]
    return tasks, requests


def honest(rows, places):
    """The rows of a draw in the form that X13 reads."""
    return [
        {
            "domain": "weights",
            "source": "huggingface",
            "project": f"huggingface:{row['project']}",
            "project_since": -89 * 86_400 if row["young"] else -365 * 86_400,
            "first_seen": 1,
            "published": 1,
            "version_new": "1",
            "count": 0,
            "outcome": ("ok" if "ok" in row["places"][:places] else row["places"][:places][-1], 1),
            "invented": False,
        }
        for row in rows
    ]


def attack(rows, count, age):
    masks, missing = x13.draws("weights", rows + x13.invent("huggingface", count, age), P, 2000)
    won = x13.simulate("weights", masks, 1000)
    return {"accounts": count, "days": age, "tasks": round(mean(map(sum, masks)), 1), "missing": missing, "won": won}


def main():
    out = []
    for term, seeds in read().items():
        for places in (1, 2, 4):
            draws = [draw(rows, places) for rows in seeds.values()]
            row = {"term": term, "places": places, "projects": len(seeds[1])}
            row["usable"] = [draw(rows, places, need=None)[0] for rows in seeds.values()]
            row |= {"tasks": [d[0] for d in draws], "requests": [d[1] for d in draws]}
            if term.startswith(LONG) and places != 2:
                row["attacks"] = [attack(honest(seeds[1], places), *one) for one in ATTACKS]
            out.append(row)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
