"""X13. Run with uv run --locked python research/invented-projects/x13.py."""

import csv
import json
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal
from functools import cache
from hashlib import sha256
from itertools import product
from math import ceil, floor, sqrt
from pathlib import Path
from random import Random

from spec import records, tasks
from spec.codes import Refused
from spec.params import PPM, load, meta

HERE = Path(__file__).resolve().parent
P = load("testnet")
SEED, DRAWS, RUNS = 20261226, 1024, 1000
AGES, CAPS, COUNTS = (0, 90, 365), (4, 2, 0), (1, 5, 20)
FLOORS = {
    "none": {},
    "low": {"debian": 10, "pypi": 5, "huggingface": 1, "github": 10},
    "high": {"debian": 100, "pypi": 10, "huggingface": 10, "github": 100},
}
SOURCES = {"native": ("pypi", "debian"), "weights": ("huggingface",), "android": ("fdroid",)}
NOISE = json.loads((HERE.parent / "record-rule/noise.json").read_text(), parse_float=Decimal)


@cache
def candidates():
    days = {}
    with (HERE / "candidates.csv").open() as file:
        for row in csv.DictReader(file):
            day = days.setdefault(row["date"], {"full": bool(int(row["full"])), **{d: [] for d in SOURCES}})
            source = row["source"]
            if not source:
                continue
            domain = next(d for d, sources in tasks.SOURCES.items() if source in sources)
            day[domain].append(
                {
                    "domain": domain,
                    "source": source,
                    "project": row["project"],
                    "project_since": int(row["since"]),
                    "first_seen": int(row["seen"]),
                    "published": int(row["published"]),
                    "version_new": row["version"],
                    "count": int(row["count"]) if row["count"] else None,
                    "measured": bool(row["code"]),
                    "outcome": (row["code"], int(row["size"])) if row["code"] else ("ok", 1),
                    "invented": False,
                }
            )
    return days


def invent(source, count, age, use="none"):
    domain = next(d for d, sources in SOURCES.items() if source in sources)
    return [
        {
            "domain": domain,
            "source": source,
            "project": tasks.project(source, f"invented-{i}", []),
            "project_since": -age * tasks.DAY,
            "first_seen": 1,
            "published": 1,
            "version_new": "1",
            "count": FLOORS[use].get(source, 0),
            "outcome": ("ok", 1),
            "invented": True,
        }
        for i in range(count)
    ]


def admitted(rows, p, use):
    for row in rows:
        if (row["count"] or 0) < FLOORS[use].get(row["source"], 0):
            continue
        try:
            tasks.eligible(row, 0, p)
        except Refused:
            continue
        yield row


def draws(domain, rows, p, attempts):
    """Positions matter for screening. An insufficient domain contributes no evidence."""
    rng = Random(SEED)
    masks = []
    missing = 0
    for _ in range(attempts):
        ordered = tasks.order(rows, f"{rng.getrandbits(256):064x}")[domain]
        outcomes = {(domain, i): row["outcome"] for i, row in enumerate(ordered)}
        fixed = tasks.fix({domain: ordered}, outcomes, 0, p)
        if fixed["few"]:
            # fix clears short lists after exhausting the order. Every rejection remains in passed.
            missing = max(missing, p["tasks_per_round"] - len(ordered) + len(fixed["passed"][domain]))
        else:
            masks.append(bytes(ordered[i]["invented"] for i in fixed["tasks"][domain]))
    return masks, missing


class Trial(records._Round):
    """One entrant against the start line. Feed measured savings straight to the contest."""

    def savings(self, name, entry, number, batch, p):
        # The start-line credit bound cannot affect a first record against the start itself.
        return self.values[number][batch.start : batch.stop], []


def contest(domain, values):
    # Only the first rung decides whether there is a record. Keep both bets, their peaks and screening.
    p = P | {"ladder_step_ppm": P["cap_ppm"]}
    facts = {"round": 0, "rules": "r", "tasks": [], "results": []}
    trial = Trial(records.new(), facts, {"r": p})
    trial.values = values
    trial.count[domain] = p["tasks_per_round"]
    sealed = [[r, p["tasks_per_round"], 0] for r in range(p["sealed_rounds"])]
    entry = {"entry": "a", "hotkey": "b", "bundle": "c", "rules": "r", "sealed": sealed}
    dom = trial.domains[domain] = {"entries": [entry], "line": [], "waited": None}
    trial.write(domain, "start", {"entry": f"start:{domain}", "hotkey": None, "bundle": "start"})
    trial.fresh(domain, entry, 1)
    for number in range(p["sealed_rounds"], p["term_rounds"]):
        trial.round = number
        trial.test(domain, entry)
        trial.crown(domain, dom)
        if entry["state"] == "record":
            return number, entry["row"]["tasks"]
    return None, entry["row"]["tasks"]


def rate(wins, runs):
    """Wilson 95% interval, rounded outwards in ppm. No rounded number decides the choice."""
    z = 1.96
    middle = wins + z**2 / 2
    width = z * sqrt(wins * (1 - wins / runs) + z**2 / 4)
    scale = PPM / (runs + z**2)
    return {
        "wins": wins,
        "ppm": wins * PPM // runs,
        "ci95_ppm": [max(0, floor((middle - width) * scale)), min(PPM, ceil((middle + width) * scale))],
    }


def simulate(domain, masks, runs):
    if not masks:
        return None
    # Random sign keeps the mean exactly zero, even at the cap.
    noise = [sign * int(s * PPM) for s in NOISE[domain]["saving"] for sign in (-1, 1)]
    rng = Random(SEED)
    wins = 0
    for _ in range(runs):
        values = [
            [P["cap_ppm"] if planted else rng.choice(noise) for planted in rng.choice(masks)]
            for _ in range(P["term_rounds"])
        ]
        wins += contest(domain, values)[0] is not None
    return rate(wins, runs)


@cache
def background(domain, runs):
    return simulate(domain, [bytes(P["tasks_per_round"])], runs)


def probability(domain, banks, full):
    masks = [
        mask for day, bank in zip(candidates().values(), banks, strict=True) if day["full"] == full for mask in bank
    ]
    if masks and not any(map(any, masks)):
        return background(domain, RUNS)
    return simulate(domain, masks, RUNS)


def attack(domain, honest, source, count, cohort, p, use, baseline):
    year = p["young_project_days"]
    days = year if cohort == "year" else min(year - 1, p["project_min_days"])
    planted = list(admitted(invent(source, count, days, use), p, use))
    banks = baseline
    if planted:
        banks = [draws(domain, rows + planted, p, DRAWS)[0] for rows in honest]
    return {
        "projects": count,
        "cohort": cohort,
        "days": days,
        "months": ceil(days * 12 / year),
        "accounts": count if domain == "weights" else 1,
        "per_project": FLOORS[use].get(source, 0),
        "draws": list(map(len, banks)),
        "selected": [sum(map(sum, bank)) for bank in banks],
        "record": probability(domain, banks, True),
        "partial_record": probability(domain, banks, False),
    }


def supply_on(day, domain, p, use):
    pool = candidates()[day][domain]
    rows = list(admitted(pool, p, use))
    bank, missing = draws(domain, rows, p, DRAWS)
    eligible = len({r["project"] for r in rows})
    lost = len({r["project"] for r in pool}) - eligible
    # Retain the first candidate per project even if nobody fetched it. A later one cannot replace it.
    strict = [r if r["measured"] else r | {"outcome": ("unobserved", None)} for r in rows]
    verified = 0
    if sum(r["measured"] for r in rows) >= p["tasks_per_round"]:
        verified = len(draws(domain, strict, p, DRAWS)[0])
    stats = {
        "date": day,
        "eligible": eligible,
        "lost": lost,
        "draws": len(bank),
        "shortfall": missing,
        "measured_draws": verified,
    }
    return stats, rows, bank


def policy(job):
    domain, use, age, cap = job
    p = P | {"project_min_days": age, "young_projects_max": cap}
    supply, honest, baseline = zip(*(supply_on(day, domain, p, use) for day in candidates()), strict=True)
    full = [s for s in supply if candidates()[s["date"]]["full"]][-10:]
    sufficient = sum(s["draws"] == DRAWS for s in full)
    results = []
    for source in SOURCES[domain]:
        attacks = {
            (n, cohort): attack(domain, honest, source, n, cohort, p, use, baseline)
            for n, cohort in product(COUNTS, ("young", "year"))
        }
        five = attacks[5, "young"]["record"]
        results.append(
            {
                "domain": domain,
                "source": source,
                "use": use,
                "age": age,
                "cap": cap,
                "supply": supply,
                "full_days": len(full),
                "sufficient": sufficient,
                "young_wins": None if five is None else five["wins"],
                "attacks": list(attacks.values()),
            }
        )
    return results


def choose(rows):
    """X8 needs ten days. Android is decided per index and has no recorded index here."""
    passing = {}
    for r in rows:
        if (
            r["sufficient"] >= 9
            and r["full_days"] == 10
            and r["young_wins"] is not None
            and r["young_wins"] * 20 < RUNS
        ):
            passing.setdefault((r["use"], r["age"], r["cap"]), set()).add(r["source"])
    required = set(SOURCES["native"] + SOURCES["weights"])
    for use, age, cap in product(FLOORS, AGES, CAPS):
        if required <= passing.get((use, age, cap), set()):
            return [age, cap, use]
    return None


def main():
    version = meta()["version"]
    print(f"rules.toml version {version}", flush=True)
    jobs = product(SOURCES, FLOORS, AGES, CAPS)
    with ProcessPoolExecutor(max_workers=3) as pool:
        rows = [row for group in pool.map(policy, jobs) for row in group]
    inputs = [HERE / "candidates.csv", HERE.parent / "record-rule/noise.json"]
    header = {
        "version": version,
        "seed": SEED,
        "draws_per_day": DRAWS,
        "runs": RUNS,
        "sha256": {file.name: sha256(file.read_bytes()).hexdigest() for file in inputs},
        "full_days": [day for day, group in candidates().items() if group["full"]],
        "floors": FLOORS,
        "choice": choose(rows),
        "parameters": {
            k: P[k]
            for k in (
                "project_min_days",
                "young_project_days",
                "young_projects_max",
                "source_max",
                "source_max_from",
                "tasks_per_round",
                "cap_ppm",
                "bets",
                "margin_ppm",
                "max_entries",
                "season_error_ppm",
                "term_rounds",
                "growth_rounds",
                "sealed_rounds",
                "screen_tasks",
                "screen_wealth_ppm",
            )
        },
    }
    lines = [json.dumps(row, separators=(",", ":")) for row in rows]
    text = json.dumps(header, indent=2)[:-2] + ',\n  "rows": [\n    ' + ",\n    ".join(lines) + "\n  ]\n}\n"
    (HERE / "x13.json").write_text(text)
    print(f"{len(rows)} policies by source, {sum(len(r['attacks']) for r in rows)} attacks, choice {header['choice']}")


if __name__ == "__main__":
    main()
