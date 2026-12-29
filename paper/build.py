"""Builds the whitepaper: paper/numbers.json from the files of the repository, then paper/nomon.pdf with Typst.

    uv run --locked python paper/build.py            writes both; run it through `mise exec --` for the pinned Typst
    uv run --locked python paper/build.py --numbers  writes only the numbers

The text names a number by its key, and tests/test_whitepaper.py refuses a digit that somebody typed. The PDF is the
same byte for byte on every run: no clock, no fonts of the machine and no packages from the network go into it.
"""

import argparse
import ast
import hashlib
import inspect
import json
import math
import re
import subprocess
import sys
import textwrap
import tomllib
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from deploy import costs
from deploy.pages import last_success
from research import paper_numbers
from research.paper_numbers import analyse
from spec.params import PPM, domains, load
from spec.records import ONE, Evidence, goal
from spec.rewards import credit
from tests.test_pay import PLAIN, at_once, dry_factor, most

PAPER = ROOT / "paper"
NUMBERS, PDF, SOURCE = PAPER / "numbers.json", PAPER / "nomon.pdf", PAPER / "nomon.typ"
VERSION = "0.9"
SHARED = 0.03  # the part of the noise that a round shares in the simulations, if nothing else is said
STRESS = 0.3  # the part of the noise that a round shares in the runs that break the bound
GAINS, ENTRIES = (0.02, 0.03, 0.05, 0.1), (1, 10, 100, 128)
NAMES = {"native": "Native software", "android": "Android apps", "weights": "AI weights"}
KINDS = {
    "deb": "Debian packages",
    "native": "Browsers and native apps",
    "wheelnat": "Python wheels with native code",
    "container": "Container layers",
    "apk": "Android apps",
    "ai_finetune": "Fine-tuned AI models",
    "ai_step": "Steps of a training run",
    "scifloat": "Scientific arrays of numbers",
    "firmware": "Firmware",
    "npm": "npm packages",
    "wheel": "Python wheels without native code",
    "source": "Source trees",
    "table": "Data tables",
}


def count(value: int) -> str:
    return f"{value:,}"


def percent(share: float, places: int = 1) -> str:
    """12.5% from 0.125, without zeros at the end."""
    text = f"{share * 100:.{places}f}"
    return (text.rstrip("0").rstrip(".") if "." in text else text) + "%"


def times(value: float) -> str:
    return f"{value:.2f}"


def span(values, form=times) -> str:
    return f"{form(min(values))} to {form(max(values))}"


def toml(name: str) -> dict:
    return tomllib.loads((ROOT / name).read_text())


def pick(rows: list[dict], **want) -> list[dict]:
    found = [row for row in rows if all(row[key] == value for key, value in want.items())]
    if not found:
        raise ValueError(f"no row has {want}")
    return found


def rules() -> tuple[dict, dict]:
    """The constants: each by its name, and what follows from several of them."""
    p, test = load("mainnet"), load("testnet")
    values = {}
    for name, entry in toml("rules.toml")["param"].items():
        value = entry.get("mainnet", entry.get("value"))
        if name.endswith("_ppm"):
            values[f"p.{name}"] = percent(value / PPM, 2)
        elif name.endswith("_ppb"):
            values[f"p.{name}"] = percent(value / 10**9, 4)
        else:
            values[f"p.{name}"] = count(value) if isinstance(value, int) else ", ".join(map(str, value))
    hours = p["round_blocks"] * 12 // 3600
    first = goal(p, 1)
    values |= {
        "goal.1": count(first),
        "goal.2": count(goal(p, 2)),
        "entry.error": percent(p["season_error_ppm"] / p["max_entries"] / PPM, 2),
        "season.test": count(test["season_rounds"]),
        "round.hours": str(hours),
        "one.bits": str(ONE.bit_length() - 1),
        "ladder.top": percent((p["cap_ppm"] - p["ladder_step_ppm"]) / PPM),
        "worst.factor": times(p["bets"][-1] * (2 * p["cap_ppm"] - p["ladder_step_ppm"]) / PPM),
        "log.cap": f"{p['start_cap_ppm'] / PPM:.1f}",
        "log.full": f"{p['full_gain_ppm'] / PPM:.1f}",
        "full.saving": percent(next(s for s in range(PPM) if credit(s) >= p["full_gain_ppm"]) / PPM),
        "full.control": percent(p["domain_cap_ppm"] / (p["half_support_ppm"] + PPM)),
        "shift.season": percent(p["season_step_ppm"] * (PPM + max(domains().values())) / PPM / PPM),
        "seasons.to.cap": str(-(-p["domain_cap_ppm"] // p["season_step_ppm"])),
        "cap.loss": percent(p["cap_ppm"] / PPM / p["tasks_per_round"], 2),
        "unpacker.MiB": str(p["max_unpacker_bytes"] >> 20),
        "version": VERSION,
        "rules.version": str(toml("rules.toml")["meta"]["version"]),
        "base.share": percent(1 - p["steer_pool_ppm"] / PPM),
    }
    values |= {f"w.{name}": percent(weight / PPM) for name, weight in domains().items()}
    table = []
    for name, entry in toml("rules.toml")["param"].items():
        own = entry.get("mainnet", entry.get("value"))
        table.append([name, json.dumps(own), json.dumps(entry.get("testnet", own)), entry["status"]])
    return values, {"constants": table}


def smaller(pair: dict, methods: tuple[str, ...]) -> bool:
    """Whether one of these methods made a smaller patch than every general tool."""
    best = [
        min((pair["methods"][m] for m in names if m in pair["methods"]), default=math.inf)
        for names in (methods, analyse.SKILLS["general"])
    ]
    return best[0] < best[1]


def study(e1: dict) -> tuple[dict, dict]:
    panel, rows, wins, pairs = e1["Study panel"][0], [], [], e1["E1 bytes per pair"]
    for row in e1["Best family against the best general tool per pair"]:
        gain = f"{row['gain_pct']}%" if row["gain_pct"] else "none"
        ours = analyse.SKILLS.get(row["skill"], ())
        won = f"{sum(smaller(pair, ours) for pair in pairs if pair['kind'] == row['kind'])} of {row['pairs']}"
        sizes = count(row["shipped"]), count(row["best"]), percent(row["ratio"])
        rows.append([KINDS[row["kind"]], *sizes, gain, won])
        wins.append(row["gain_pct"] == 0)
    noise = {row["domain"]: row for row in e1["Launch allocation and task noise"]}
    shared = {
        group: [row["correlation"] for row in e1["Shared noise on earlier pairs"] if row["group"] == group]
        for group in ("round", "project")
    }
    kinds = {row["kind"]: row["gain_pct"] for row in e1["Best family against the best general tool per pair"]}
    native = [kinds[kind] for kind in ("deb", "native", "wheelnat", "container")]
    every = "deb native wheelnat container"
    fixed = {
        (row["program"], row["kinds"]): row for row in e1["One fixed program against the best general tool per pair"]
    }

    fresh = {row["program"]: row for row in e1["Android start line on fresh updates"]}

    def gain(program: str, part: str) -> str:
        return f"{fixed[program, part]['gain_pct']}%"

    values = {
        "study.pairs": str(panel["pairs"]),
        "study.kinds": str(panel["kinds"]),
        "study.ties": str(sum(wins)),
        "study.native": f"{min(native)}% to {max(native)}%",
        "study.android": f"{kinds['apk']}%",
        "study.finetune": f"{kinds['ai_finetune']}%",
        "study.step": f"{kinds['ai_step']}%",
        "start.pairs": str(fixed["start line", every]["ran"]),
        "start.patch": gain("start line", every),
        "start.cost": gain("start line and unpacker", every),
        "start.deb": gain("start line", "deb"),
        "start.deb.cost": gain("start line and unpacker", "deb"),
        "start.finetune": gain("start line", "ai_finetune"),
        "start.step": gain("start line", "ai_step"),
        "start.android": gain("start line", "apk"),
        "start.android.cost": gain("start line and unpacker", "apk"),
        "start.android.pairs": str(fixed["start line", "apk"]["ran"]),
        "fresh.android": f"{fresh['start line']['gain_pct']}%",
        "fresh.android.cost": f"{fresh['start line and unpacker']['gain_pct']}%",
        "fresh.android.pairs": str(fresh["start line"]["pairs"]),
        "fresh.android.lost": str(fresh["start line"]["pairs"] - fresh["start line"]["wins"]),
        "fixed.native": gain("g2", every),
        "fixed.ran": str(fixed["g2", every]["ran"]),
        "fixed.deb": f"{-fixed['g2', 'deb']['gain_pct']}%",
        "noise.round": percent(max(shared["round"])),
        "noise.project": f"{percent(min(shared['project']), 0)} to {percent(max(shared['project']), 0)}",
        "noise.pairs": count(sum({row["kind"]: row["pairs"] for row in e1["Shared noise on earlier pairs"]}.values())),
    }
    earlier = {row["kind"]: count(row["pairs"]) for row in e1["Shared noise on earlier pairs"]}
    values |= {"noise.deb": earlier["deb"], "noise.wheel": earlier["wheel"]}
    values |= {f"spread.{name}": percent(row["spread"]) for name, row in noise.items()}
    market = [row for row in e1["Market scenarios, share ppm"] if row["scenario"] == "as stated"]
    weights = [
        [
            NAMES[row["domain"]],
            percent(noise[row["domain"]]["weight_ppm"] / PPM),
            *(percent(row[at] / PPM, 0) for at in ("p10", "p50", "p90")),
            percent(noise[row["domain"]]["spread"]),
        ]
        for row in market
    ]
    return values, {"study": rows, "weights": weights}


def record_rule(e2: dict) -> tuple[dict, dict, dict]:
    grid = e2["E4 first test, zero gain means any false pass"]
    false, power, curves = [], [], {}
    for name, label in NAMES.items():
        for shared in (0.0, SHARED, STRESS):
            cells = [pick(grid, domain=name, shared=shared, gain=0, entries=n)[0] for n in ENTRIES]
            shown = [f"{count(cell['passes'])} ({percent(cell['upper95'], 2)})" for cell in cells]
            false.append([label, percent(shared), *shown])
        cells = [pick(grid, domain=name, shared=SHARED, gain=gain, entries=1)[0] for gain in GAINS]
        power.append([label, *(f"{percent(c['rate'])}, {c['median_round_if_pass']:.0f}" for c in cells)])
        curves[name] = [
            [gain * 100, pick(grid, domain=name, shared=SHARED, gain=gain, entries=1)[0]["rate"] * 100]
            for gain in (0, *GAINS)
        ]
    smallest = json.loads((ROOT / "research/record-rule/first_test.json").read_text())["smallest_gain"]
    least = {
        row["law"].split()[0]: row["gain"][str(goal(load("mainnet"), 1))]
        for row in smallest
        if row["law"].endswith(" x1")
    }
    values = {f"least.{name}": percent(gain) for name, gain in least.items()}
    share = {
        (row["extra"], row["domain"], row["gain"], row["shared"]): row["follower"] / (row["follower"] + row["leader"])
        for row in pick(e2["X2 follower (2000 trials)"], option="g", when="+1")
    }
    gains = sorted({gain for _, _, gain, _ in share})
    table = [
        [
            label,
            extra,
            percent(shared),
            *(percent(share[at]) if (at := (extra, name, g, shared)) in share else "not run" for g in gains),
        ]
        for name, label in NAMES.items()
        for extra in ("1%", "2%")
        for shared in (0.0, SHARED, STRESS)
    ]
    same = pick(
        e2["X2 follower (2000 trials)"],
        option="g",
        extra="1%",
        when="same round",
        domain="native",
        shared=SHARED,
        gain=0.05,
    )[0]
    values |= {
        "seasons": count(grid[0]["seasons"]),
        "cells": str(len(grid)),
        "stress": percent(STRESS, 0),
        "shared": percent(SHARED, 0),
        "follow.two.five": span([share["2%", name, GAINS[2], SHARED] for name in NAMES], lambda part: percent(part, 0)),
        "follow.two.three": percent(share["2%", "native", GAINS[1], SHARED], 0),
        "false.stress": percent(max(row["rate"] for row in pick(grid, gain=0, shared=STRESS)), 2),
        "false.one": percent(pick(grid, domain="native", gain=0, shared=STRESS, entries=1)[0]["rate"]),
        "false.normal": percent(max(row["upper95"] for row in grid if row["gain"] == 0 and row["shared"] < STRESS), 2),
        "miss.native": percent(1 - pick(grid, domain="native", shared=SHARED, gain=GAINS[0], entries=1)[0]["rate"], 0),
        "follow.same": percent(same["follower"] / (same["follower"] + same["leader"]), 0),
    }
    tables = {"false": false, "power": power, "follower": table, "follower.head": [percent(g) for g in gains]}
    return values, tables, {"power": curves}


def replayed(table: str, *row: str) -> float:
    """The last ratio of one row in research/record-rule/tables.md, which attacks.py writes."""
    part = (ROOT / "research/record-rule/tables.md").read_text().split(f"## {table}\n")[1].split("\n## ")[0]
    head, _, *lines = ([cell.strip() for cell in line.strip("| ").split("|")] for line in part.strip().splitlines())
    found = [cells for cells in lines if cells[: len(row)] == list(row)]
    assert len(found) == 1, row
    return float(found[0][head.index("Ratio")])


def rewards(e2: dict) -> tuple[dict, dict, dict]:
    waiting = [row["ratio"] for row in pick(e2["X4 holding (5000 trials)"], option="b2")]
    slices = {
        gain: max(row["ratio"] for row in pick(e2["X4 slicing (1000 trials)"], option="b2", gain=gain))
        for gain in (0.05, 0.1, 0.2)
    }
    p, rounds = load("mainnet"), 700  # by then nothing is left of a credit (tests/test_pay.py)
    full, top = p["full_gain_ppm"], credit(p["cap_ppm"] - p["ladder_step_ppm"])
    level = next(s for s in range(PPM) if credit(s) >= full) - 1  # the largest gain below the full level
    cycle, gate = "StartEvidence anchor condorcet_", "StartEvidence anchor_gate degrade_noisy"
    values = {
        "wait.pay": span(waiting),
        "slice.small": times(max(slices[0.05], slices[0.1])),
        "slice.large": times(slices[0.2]),
        "slice.twice": times(most(2 * full, PLAIN, rounds) / at_once(2 * full, PLAIN, rounds)),
        "slice.top": times(most(top, PLAIN, rounds) / at_once(top, PLAIN, rounds)),
        "slice.top.standing": times((most(top, p, rounds) - at_once(top, p, rounds)) / at_once(top, PLAIN, rounds) + 1),
        "top.level": f"{top / full:.1f}",
        "dry.full": times(dry_factor(level, PLAIN, 2 * rounds)),
        "dry.full.standing": times(dry_factor(level, p, rounds)),
        "dry.fifth": times(dry_factor(200_000, PLAIN, 3 * rounds)),
        "dry.rounds": str(rounds),
        "dry.held": times(replayed("Same holder after growth", "500000", "58")),
        "dry.replay": times(replayed("Releasing a gain in steps", "20", "2", "59")),
        "two.steps": times(e2["StartEvidence two-step exception, credit ppm"][0]["base"] / credit(240_000)),
        "cycle.exact": span([row["ratio"] for row in pick(e2[cycle + "exact"], option="b")]),
        "cycle.noisy": span([row["times"][0] for row in pick(e2[cycle + "noisy"], option="b")]),
        "degrade.open": times(
            max(row["ratio"] for row in pick(e2["StartEvidence anchor pipelined_exact"], option="a"))
        ),
        "degrade.exact": span(
            [row["ratio"] for row in pick(e2["StartEvidence anchor_gate pipelined_exact"], option="b-gate")]
        ),
        "degrade.noisy": span([row["times"][0] for row in pick(e2[gate], option="b-gate")]),
        "jail.probes": str((jail := paper_numbers.read("round/jail.json"))["probe_reports"]),
        "jail.scores": str(jail["jailed_scores"]),
        "rounding.ppm": str(paper_numbers.read("reward-rules/split.json")["most"]["2"]["more"]),
    }
    year = pick(e2["X4 year (200 years)"], option="b2")
    rows = [
        [percent(row["yearly"]), str(row["miners"]), f"{row['records']:.1f}", percent(row["burned"], 0)]
        for row in sorted(year, key=lambda row: (row["yearly"], row["miners"]))
    ]
    bars = [[percent(row["yearly"], 0), row["burned"] * 100] for row in pick(year, miners=5)]
    return values, {"year": rows}, {"year": bars}


def steering(e4: dict) -> dict:
    owner = {row["measure"]: row for row in e4["Largest non-owner coldkey, nominal ppm"]}
    flash = e4["One-unit flash stake and sustained control"]
    return {
        "stake.subnets": str(e4["Holder sample"][0]["subnets"]),
        "stake.block": count(e4["Holder sample"][0]["block"]),
        "stake.first": percent(owner["first claim"]["p50"] / PPM),
        "stake.held": percent(owner["sustained claim"]["p50"] / PPM),
        "flash.none": str(sum(row["claim_ppm"] == 0 for row in flash)),
        "flash.all": str(len(flash)),
    }


def machines(e7: dict) -> dict:
    x5, x7 = e7["X5 across machines, fuel compared within each table"], e7["X7 across targets and jails"][0]
    x11 = e7["X11 start lines"][0]
    targets = {row["machine"] for row in e7["X5 by target"]}
    return {
        "x5.runs": count(sum(row["runs"] for row in x5)),
        "x5.jobs": str(sum(row["jobs"] for row in x5)),
        "x5.differences": str(sum(row["output_differences"] + row["fuel_differences"] for row in x5)),
        "x5.targets": str(len(targets)),
        "x5.decodes": str(min(sum(r["decodes"] for r in e7["X5 by target"] if r["machine"] == m) for m in targets)),
        "x7.runs": str(x7["runs"]),
        "x7.differences": str(x7["differences"]),
        "x11.pairs": str(x11["pairs"]),
        "rule.cases": str(e7["Total rule cases"][0]["cases"]),
    }


def bills(tables: dict) -> tuple[dict, dict]:
    usd = {row["item"]: row["usd"] for row in tables["E9"]["USD estimates, per round unless labelled otherwise"]}
    rows = []
    for row in tables["E9"]["X11 measured, cpu_ms is CPU and ms is guest time"]:
        if row["profile"] in ("x86 native", "x86 android", "weights"):
            size, peak = row["input_MiB_rounded"], row["guest_peak_bytes"] / costs.MIB
            rows.append(
                [row["profile"], row["job"], str(row["pairs"])]
                + [f"{value:,.0f}" for value in (size, row["seconds"], peak)]
            )
    epochs, replay = tables["X14"]["Epoch amounts in rao"], tables["X14"]["Runtime replay"]
    bars = {row["method"]: row for row in tables["bars"]["zstd 1.6.0 -T1 -3"]}
    values = {
        "round.usd": f"${usd['x86 validator start + challenger']:.3f}",
        "slots.usd": f"${usd['x86 two slots always allocated']:.2f}",
        "epochs": str(len(epochs)),
        "epochs.differences": str(sum(row["differences"] for row in epochs)),
        "epochs.runtime": str(replay[0]["runtime"]),
        "bar.new": f"{bars['new']['MB']} MB",
        "bar.zstd": f"{bars['zstd']['MB']} MB",
        "bar.bitx": f"{bars['BitX']['MB']} MB",
        "bar.ordered": f"{bars['ordered']['MB']} MB",
        "model.bytes": count(costs.BODY),
        "model.patch": count(costs.PATCH),
        "model.share": percent(costs.PATCH / costs.BODY),
        "model.pack": f"{costs.PACK_S} s",
        "model.unpack": f"{costs.UNPACK_S:.1f} s",
    }
    return values, {"cost": rows}


def invented() -> tuple[dict, dict]:
    """X13 at the ages and places of rules.toml: records of a codec without a gain in 1,000 terms."""
    p, x13 = load("mainnet"), paper_numbers.read("invented-projects/x13.json")
    rows, upper = [], []
    for row in x13["rows"]:
        if (row["use"], row["age"], row["cap"]) == ("none", p["project_min_days"], p["young_projects_max"]):
            for cohort in ("young", "year"):
                records = [a["record"] for a in row["attacks"] if a["cohort"] == cohort and a["record"]]
                wins = [record["wins"] for record in records]
                upper += [record["ci95_ppm"][1] for record in records if cohort == "young"]
                days = p["project_min_days"] if cohort == "young" else p["young_project_days"]
                if wins:  # no injection fills a draw of F-Droid in this sample
                    rows.append([row["source"], str(days), *map(count, wins)])
    values = {"terms": count(x13["runs"]), "day": x13["full_days"][0], "upper": percent(max(upper) / PPM, 1)}
    return {f"x13.{name}": value for name, value in values.items()}, {"invented": rows}


def single_readings() -> dict:
    """Three results that stand in the text only: the supply of AI weights, the trial round and a small pool."""
    days = []
    for row in paper_numbers.read("weights-supply/supply.json"):
        start, end = map(datetime.fromisoformat, row["term"].split("/"))
        if row["places"] == 1 and end - start == timedelta(days=1):
            days.append(row["usable"])
    ranks = paper_numbers.read("money/ranks.json")
    pool = ranks["newcomer"]["pools"][0]
    without, with_discount = pool["tao_per_day"]
    return {
        "supply.days": str(len(days)),
        "supply.tasks": f"{min(map(min, days))} to {max(map(max, days))}",
        "trial.cost": count(paper_numbers.read("thin-line/round-1/run.json")["cost"]),
        "pool.block": count(ranks["block"]),
        "pool.TAO": str(pool["pool"]),
        "pool.with": times(with_discount),
        "pool.without": times(without),
    }


def listing() -> str:
    """The betting test as it stands in spec/records.py, without its docstrings and comments."""
    code = "\n\n".join(textwrap.dedent(inspect.getsource(part)) for part in (goal, Evidence.add, Evidence.proven_ppm))
    return ast.unparse(ast.parse(re.sub(r'""".*?"""', "", code, flags=re.DOTALL)))


def disclosure() -> dict:
    """The words of README.md about the award and what is new."""
    part = (ROOT / "README.md").read_text().split("\n## Earlier work and award\n")[1].split("\n## ")[0]
    first, second, table = part.strip().split("\n\n", 2)
    here = table.replace("the status above says", "the evaluation says")
    rows = [[cell.strip() for cell in row.strip("| ").split("|")] for row in here.splitlines()]
    plain = re.sub(r"\[([^]]+)\]\(([^)]+)\)", r"\1 (\2)", second)
    return {"values": {"award": first, "award.more": plain}, "tables": {"award.head": rows[0], "award": rows[2:]}}


def chain() -> dict:
    state, net = toml("state.toml")["testnet"], toml("networks.toml")["testnet"]
    return {
        "netuid": str(net["netuid"]),
        "read.block": count(state["block"]),
        "read.date": state["time"].strftime("%Y-%m-%d"),
        "read.registered": count(state["registered"]),
        "read.uids": str(state["uids"]),
        "read.rounds": str(state["rounds"]),
        "read.records": str(state["records"]),
        "read.emission": f"since block {count(state['emission'])}" if state["emission"] else "not started",
        "read.weights": ("set, all burned" if state["burning"] == state["weights"] else "set")
        if last_success(net, state)
        else "none on chain",
    }


def progress() -> tuple[dict, dict]:
    """What the claims list calls proven, and the day on which each other claim can be known."""
    rows, values = [], {}
    for claim in toml("claims.toml")["claim"]:
        if due := claim.get("not_yet"):
            values[f"due.{claim['id']}"] = due.isoformat()
        if claim.get("criterion") in ("mechanism", "execution", "bittensor", "scale"):
            state, gap = (f"not proven, {due}", "") if isinstance(due, date) else ("proven", claim["gap"])
            rows.append([claim["claim"], state, gap, claim["id"]])
    return values, {"progress": rows}


def criteria() -> list[list[str]]:
    """paper/criteria.toml with the day on which a criterion can be met, taken from claims.toml."""
    due = {claim["id"]: claim.get("not_yet") for claim in toml("claims.toml")["claim"]}
    rows = []
    for row in toml("paper/criteria.toml")["criterion"]:
        day = due.get(row.get("after"))
        when = (day + timedelta(days=row.get("days", 0))).isoformat() if day else "no day known"
        state = "met" if row["state"] == "met" else f"{row['state']}: {row['who']}, {when}"
        rows.append([str(row["number"]), row["text"], state, row["proof"]])
    return rows


ARTIFACTS = {  # one command for each table, and the files that it reads
    "Constants, limits": ("python paper/build.py", ["rules.toml"]),
    "Compression, noise": (
        "python research/paper_numbers.py E1",
        [
            "research/domain-study/results/sizes.jsonl",
            "research/wasm-cost/native/server.jsonl",
            "research/wasm-cost/weights/weights.json",
            "research/paper-tables/noise.jsonl",
        ],
    ),
    "False records, power": ("python research/paper_numbers.py E2", ["research/record-rule/power.json"]),
    "Smallest gain": ("python research/record-rule/first_test.py", ["research/record-rule/first_test.json"]),
    "Follower": ("python research/paper_numbers.py E2", ["research/reward-rules/x2.json"]),
    "Slices, waiting, year": ("python research/paper_numbers.py E2", ["research/reward-rules/x4.json"]),
    "Slices, dry domain": ("python research/record-rule/attacks.py", ["research/record-rule/tables.md"]),
    "Cycles, falling gains": (
        "python research/paper_numbers.py E2",
        ["research/record-rule/anchor.json", "research/record-rule/anchor_gate.json"],
    ),
    "Steering": ("python research/paper_numbers.py E4", ["research/steering/stake.json"]),
    "Determinism": (
        "python research/paper_numbers.py E7",
        ["research/jail/results/x86_64-unknown-linux-gnu.json", "vectors/step.jsonl"],
    ),
    "Cost of a round": ("python deploy/costs.py", ["research/wasm-cost/native/server.jsonl"]),
    "Epochs": ("python research/paper_numbers.py X14", ["research/money/epochs-611.json"]),
    "Weights bars": ("python research/paper_numbers.py bars", ["research/domain-study/bars.json"]),
    "Invented projects": ("python research/invented-projects/x13.py", ["research/invented-projects/x13.json"]),
    "Supply of AI weights": ("pytest tests/test_weights_supply.py", ["research/weights-supply/supply.json"]),
    "Trial round": ("pytest tests/test_thin.py", ["research/thin-line/round-1/run.json"]),
    "Small pools": ("python research/money/ranks.py", ["research/money/ranks.json"]),
    "State on chain": ("python deploy/state.py testnet", ["state.toml"]),
}


def artifacts() -> list[list[str]]:
    return [
        [name, command, file, hashlib.sha256((ROOT / file).read_bytes()).hexdigest()[:16]]
        for name, (command, files) in ARTIFACTS.items()
        for file in files
    ]


def numbers() -> dict:
    tables = paper_numbers.report("all")["tables"]
    parts = [
        rules(),
        study(tables["E1"]),
        record_rule(tables["E2"]),
        rewards(tables["E2"]),
        (steering(tables["E4"]),),
        (machines(tables["E7"]),),
        bills(tables),
        invented(),
        (single_readings(),),
        (chain(),),
        progress(),
        tuple(disclosure().values()),
        ({"listing": listing()},),
    ]
    result: dict[str, dict] = {"values": {}, "tables": {"artifacts": artifacts(), "criteria": criteria()}, "plots": {}}
    for part in parts:
        for kind, found in zip(result, part, strict=False):
            assert not result[kind].keys() & found.keys()
            result[kind] |= found
    return result


def written(result: dict) -> str:
    return json.dumps(result, indent=1, sort_keys=True) + "\n"


def typeset(target: Path) -> None:
    fixed = ["--root", str(PAPER), "--ignore-system-fonts", "--creation-timestamp", "0"]
    subprocess.run(["typst", "compile", *fixed, str(SOURCE), str(target)], check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--numbers", action="store_true", help="write paper/numbers.json only")
    options = parser.parse_args()
    NUMBERS.write_text(written(numbers()))
    if not options.numbers:
        typeset(PDF)


if __name__ == "__main__":
    main()
