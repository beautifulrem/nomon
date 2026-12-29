"""The recorded outcomes of AI weights: the study's draw is the draw of the rules, and its table comes from its data."""

import json
from collections import Counter
from importlib import import_module
from pathlib import Path

from spec.tasks import fix

supply = import_module("research.weights-supply.supply")
TABLE = Path(__file__).parents[1] / "research/weights-supply/supply.json"


def test_the_draw_of_the_study_is_the_draw_of_the_rules():
    for seeds in supply.read().values():
        for rows in seeds.values():
            for places in (1, 4):
                drawn = supply.honest(rows, places)
                outcomes = {("weights", i): row["outcome"] for i, row in enumerate(drawn)}
                fixed = fix({"weights": drawn}, outcomes, 0, supply.P)
                got, _ = supply.draw(rows, places)
                assert (got < supply.P["tasks_per_round"]) == bool(fixed["few"])


def test_the_table_comes_from_the_recorded_outcomes():
    terms, attacked = supply.read(), []
    for row in json.loads(TABLE.read_text()):
        seeds, places = terms[row["term"]], row["places"]
        draws = [supply.draw(rows, places) for rows in seeds.values()]
        assert (row["tasks"], row["requests"]) == ([d[0] for d in draws], [d[1] for d in draws])
        assert row["projects"] == len(seeds[1])
        for rows, usable in zip(seeds.values(), row["usable"], strict=True):
            good = Counter(one["young"] for one in rows if "ok" in one["places"][:places])
            assert usable == good[False] + min(good[True], supply.P["young_projects_max"])
        attacked += [(row, one) for one in row.get("attacks", ())]
    # One cell of the attack, drawn and simulated again. All of them take a minute and a half.
    row, cell = next(pair for pair in attacked if pair[0]["places"] == 4 and pair[1]["accounts"] == 3)
    assert supply.attack(supply.honest(terms[row["term"]][1], 4), 3, 365) == cell
