"""Invented projects must pass the real draw and the screened first test."""

import json
from hashlib import sha256
from importlib import import_module
from itertools import product

from spec.params import PPM
from tests.world import World

x13 = import_module("research.invented-projects.x13")
P = x13.P


def test_five_always_drawn_take_the_record_and_screening_matches_the_contest():
    for planted in (0, 5):
        values = [[P["cap_ppm"]] * planted + [0] * (P["tasks_per_round"] - planted) for _ in range(P["term_rounds"])]
        if not planted:
            values[0][: P["screen_tasks"]] = [-P["cap_ppm"]] * P["screen_tasks"]
        world = World(tasks=P["tasks_per_round"], **P)
        entry = world.commit("a", lambda _, r, i, costs=values: PPM - costs[r][i])
        for _ in range(P["term_rounds"]):
            world.play()
            if entry in world.line():
                break
        records = [row for row in world.book if row["kind"] == "record"]
        assert bool(records) == bool(planted)
        if records:
            assert world.entry(entry)["state"] == "record"
        else:
            assert world.row(entry)["tasks"] < P["term_rounds"] * P["tasks_per_round"]
        assert x13.contest("native", values) == (records[0]["round"] if records else None, world.row(entry)["tasks"])


def test_zero_cap_blocks_young_but_not_year_old_projects():
    p = P | {"young_projects_max": 0}
    year = P["young_project_days"]
    honest = x13.invent("huggingface", P["tasks_per_round"], year)
    for row in honest:
        row["project"] += "-honest"
        row["invented"] = False
    for age in (year - 1, year):
        rows = honest + x13.invent("huggingface", 20, age)
        draws, missing = x13.draws("weights", rows, p, 32)
        assert missing == 0
        assert len(draws) == 32
        assert any(any(draw) for draw in draws) == (age == year)


def test_seed_replays_draws_and_screened_runs():
    rows = x13.invent("huggingface", 30, P["young_project_days"])
    for row in rows[2:]:
        row["invented"] = False
    draws, missing = x13.draws("weights", rows, P, 32)
    assert (draws, missing) == x13.draws("weights", rows, P, 32)
    assert len(set(draws)) > 1
    assert x13.simulate("weights", draws, 16) == x13.simulate("weights", draws, 16)
    assert x13.simulate("weights", [], 16) is None


def test_partial_days_cannot_rescue_a_full_day(monkeypatch):
    year = P["young_project_days"]
    honest = x13.invent("huggingface", P["tasks_per_round"], year)
    for row in honest:
        row.update(project=row["project"] + "-honest", invented=False, measured=False)
    days = {"first": {"weights": [], "full": True}, "last": {"weights": honest, "full": False}}
    monkeypatch.setattr(x13, "candidates", lambda: days)
    monkeypatch.setattr(x13, "DRAWS", 8)
    monkeypatch.setattr(x13, "RUNS", 8)
    (row,) = x13.policy(("weights", "none", 0, 4))
    assert row["supply"][1]["draws"] == 8
    assert row["supply"][1]["measured_draws"] == 0
    assert row["young_wins"] is None
    assert all(a["record"] is None and a["partial_record"] is not None for a in row["attacks"])


def test_year_floor_and_use_apply_before_drawing():
    young = x13.invent("pypi", 5, P["young_project_days"] - 1)
    assert not list(x13.admitted(young, P | {"project_min_days": P["young_project_days"]}, "none"))
    for count in (x13.FLOORS["low"]["pypi"] - 1, None):
        for row in young:
            row["count"] = count
        assert not list(x13.admitted(young, P, "low"))
        assert list(x13.admitted(young, P, "none")) == young


def test_choice_refuses_five_percent_and_needs_supply():
    row = {
        "age": 0,
        "cap": 4,
        "use": "none",
        "source": "pypi",
        "domain": "native",
        "full_days": 10,
        "sufficient": 9,
        "young_wins": 50,
    }
    others = [
        row | {"domain": "weights", "source": "huggingface", "young_wins": 0},
        row | {"source": "debian", "young_wins": 0},
    ]
    assert x13.choose([row, *others]) is None
    row["young_wins"] = 49
    assert x13.choose([row]) is None
    assert x13.choose([row, *others]) == [0, 4, "none"]
    assert x13.choose([row | {"sufficient": 8}, *others]) is None
    assert x13.choose([row | {"sufficient": 1, "full_days": 1}, *others]) is None
    for days in (9, 11):
        assert x13.choose([row | {"full_days": days}, *others]) is None


def test_recorded_windows_keep_the_complete_day_but_pass_over_short_days():
    supply = []
    for groups in x13.candidates().values():
        counts = []
        for domain in x13.SOURCES:
            rows = list(x13.admitted(groups[domain], P, "none"))
            masks, missing = x13.draws(domain, rows, P, 8)
            assert bool(missing) == (len(masks) < 8)
            assert all(len(mask) == P["tasks_per_round"] and not any(mask) for mask in masks)
            counts.append(len(masks))
        supply.append((groups["full"], *counts))
    assert supply == [(False, 0, 0, 0), (True, 8, 8, 0), (False, 0, 0, 0)]


def test_sweep_covers_every_policy_and_records_the_inputs():
    result = json.loads((x13.HERE / "x13.json").read_text())
    assert result["choice"] == x13.choose(result["rows"])
    assert result["seed"] == x13.SEED and result["runs"] == x13.RUNS
    assert result["floors"] == x13.FLOORS and result["draws_per_day"] == x13.DRAWS
    assert result["parameters"] == {k: P[k] for k in result["parameters"]}
    for path in (x13.HERE / "candidates.csv", x13.HERE.parent / "record-rule/noise.json"):
        assert sha256(path.read_bytes()).hexdigest() == result["sha256"][path.name]
    sources = [s for group in x13.SOURCES.values() for s in group]
    rows = result["rows"]
    keys = [(r["source"], r["use"], r["age"], r["cap"]) for r in rows]
    assert sorted(keys) == sorted(product(sources, x13.FLOORS, x13.AGES, x13.CAPS))
    for row in rows:
        assert [(a["projects"], a["cohort"]) for a in row["attacks"]] == list(product(x13.COUNTS, ("young", "year")))
        assert [s["date"] for s in row["supply"]] == list(x13.candidates())
        for a in row["attacks"]:
            if (a["projects"], a["cohort"]) == (5, "young"):
                assert row["young_wins"] == (a["record"] and a["record"]["wins"])
            check_attack(row, a)


def check_attack(row, a):
    if a["cohort"] == "young" and (row["cap"] == 0 or row["age"] == P["young_project_days"]):
        assert not any(a["selected"])
    assert a["per_project"] == x13.FLOORS[row["use"]].get(row["source"], 0)
    assert a["accounts"] == (a["projects"] if row["domain"] == "weights" else 1)
    for full, key in ((True, "record"), (False, "partial_record")):
        draws = zip(x13.candidates().values(), a["draws"], strict=True)
        if any(n for day, n in draws if day["full"] == full):
            assert a[key] == x13.rate(a[key]["wins"], x13.RUNS)
        else:
            assert a[key] is None


def test_report_tables_match_the_record():
    result = json.loads((x13.HERE / "x13.json").read_text())
    text = (x13.HERE / "README.md").read_text()
    tables = [line for line in text.splitlines() if line.startswith("|") and any(c.isdigit() for c in line)]
    p, floors = result["parameters"], result["floors"]
    assert f"out of {result['draws_per_day']} for each day" in text
    assert f"in a draw of {p['tasks_per_round']}" in text
    assert f"up to {p['term_rounds']} scored rounds, including {p['sealed_rounds']} sealed rounds" in text
    assert f"Screening starts with {p['screen_tasks']} tasks" in text
    assert f"cap of {p['cap_ppm']} ppm" in text
    settings = p["project_min_days"], p["young_projects_max"]
    attacks, supply = [], []
    for row in result["rows"]:
        if (row["age"], row["cap"]) != settings:
            continue
        if row["use"] == "none" and row["source"] != "fdroid":
            for a in row["attacks"]:
                lo, hi = a["record"]["ci95_ppm"]
                attacks.append(
                    f"| {row['source']} | {a['projects']} | {a['days']} | {a['months']} | {a['accounts']} | "
                    f"{a['record']['wins']}/{result['runs']} | {lo}–{hi} |"
                )
        if row["source"] in ("pypi", "huggingface"):
            for day in row["supply"]:
                supply.append(
                    f"| {row['domain']} | {row['use']} | {day['date']} | {day['eligible']} | {day['lost']} | "
                    f"{day['draws']} | {day['shortfall']} | {day['measured_draws']} |"
                )
    expected = attacks + supply
    for source in floors["low"]:
        expected.append(f"| {source} | {floors['low'][source]} | {floors['high'][source]} |")
    assert tables == expected


def test_report_headline_is_the_measured_comparison():
    data = json.loads((x13.HERE / "x13.json").read_text())
    p = data["parameters"]
    young, runs = p["young_project_days"], data["runs"]
    relevant = [r for r in data["rows"] if r["domain"] != "android" and r["use"] == "none"]
    assert all(r["sufficient"] == len(data["full_days"]) == 1 for r in relevant)
    assert all(r["young_wins"] == 0 for r in relevant)
    current = next(
        r
        for r in relevant
        if r["source"] == "huggingface" and (r["age"], r["cap"]) == (p["project_min_days"], p["young_projects_max"])
    )
    older = next(a for a in current["attacks"] if (a["cohort"], a["projects"]) == ("year", 5))
    message = (
        f"On {data['full_days'][0]}, five young projects won 0/{runs} terms per source without a use floor "
        f"at every tested age and cap, including {p['project_min_days']} days and {p['young_projects_max']} places. "
        f"At that setting, five Hub publishers aged {young} days won {older['record']['wins']}/{runs} terms."
    )
    assert message == (x13.HERE / "README.md").read_text().splitlines()[2]
