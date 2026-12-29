"""Whitepaper tables, offline. Reproduction commands and outstanding observations are in paper-tables/OPEN.md."""

import argparse
import csv
import hashlib
import json
import math
import statistics
import sys
import tomllib
from collections import defaultdict
from itertools import combinations, product
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PAPER = HERE / "paper-tables"
sys.path[:0] = [str(ROOT), str(HERE / "domain-study")]

import analyse
import weights

from deploy import costs
from spec import formats
from spec.cost import unpacker_share
from spec.params import PPM, domains, load
from spec.records import goal
from spec.steering import mechanism_vectors, snapshot_blocks, steer, support


def read(path):
    return json.loads((HERE / path).read_bytes())


def lines(path):
    return [json.loads(line) for line in (HERE / path).read_bytes().splitlines()]


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def correlation(groups):
    sets = [s for s in groups.values() if len(s) > 1]
    n, k = sum(map(len, sets)), len(sets)
    mean = statistics.fmean(x for s in sets for x in s)
    between = sum(len(s) * (statistics.fmean(s) - mean) ** 2 for s in sets) / (k - 1)
    within = sum(statistics.pvariance(s) * len(s) for s in sets) / (n - k)
    size = (n - sum(len(s) ** 2 for s in sets) / n) / (k - 1)
    icc = (between - within) / (between + (size - 1) * within)
    return n, icc


def shared_noise():
    """One-way intraclass correlation as in shared_noise.py. Exclude singleton groups."""
    cap = load("mainnet")["cap_ppm"] / PPM
    result = []
    for source in lines("paper-tables/noise.jsonl"):
        rows = [dict(zip(source["fields"], r, strict=True)) for r in source["pairs"]]
        for a, b in combinations(source["fields"][2:], 2):
            for field in ("project", "round"):
                groups = defaultdict(list)
                for row in rows:
                    groups[row[field]].append(max(-cap, min(cap, 1 - row[b] / row[a])))
                n, icc = correlation(groups)
                result.append(
                    {
                        "kind": source["kind"],
                        "tools": f"{a}/{b}",
                        "group": field,
                        "pairs": len(rows),
                        "used": n,
                        "correlation": round(icc, 6),
                    }
                )
    return result


def start_sizes():
    """{pair: its patch and its cost} for the start lines of today, on the pairs of the study.

    The cost of a round adds a part of the unpacker. No other program is charged for its unpacker here.
    """
    p, weights, found = load("mainnet"), read("wasm-cost/weights/weights.json"), {}
    for path, kept in (
        ("wasm-cost/native/server.jsonl", lambda kind: kind != "apk"),
        ("wasm-cost/android/mac.jsonl", lambda kind: kind == "study"),
    ):
        rows = lines(path)
        (unpacker,) = {r["module_sizes"]["unpack"]["zstd19"] for r in rows}
        share = unpacker_share(unpacker, p)
        found |= {r["family"]: (r["pack"]["output"]["size"], share) for r in rows if kept(r["kind"])}
    share = unpacker_share(weights["modules"]["weights-unpack.wasm"]["compressed"], p)
    found |= {r["pair"]: (r["patch"], share) for r in weights["pairs"] if r["group"] != "other subnets"}
    return {pair: {"start line": size, "start line and unpacker": size + more} for pair, (size, more) in found.items()}


def fixed_programs(found):
    """Each program alone, with no choice after the fact, against the best general tool of each pair."""
    starts, result = start_sizes(), []
    sizes = [(r["kind"], r["size"] | starts.get(r["family"], {})) for r in lines("domain-study/results/sizes.jsonl")]
    skills = {domain: skill for skill, domain in analyse.DOMAIN.items()}
    for domain, kinds in found.items():
        for program in (*analyse.SKILLS[skills[domain]], "start line", "start line and unpacker"):
            for part in (kinds, *([kind] for kind in kinds if len(kinds) > 1)):
                rows = [size for kind, size in sizes if kind in part]
                ratios = [
                    row[program] / min(row[m] for m in analyse.SKILLS["general"] if m in row)
                    for row in rows
                    if program in row
                ]
                if ratios:
                    result.append(
                        {
                            "domain": domain,
                            "program": program,
                            "kinds": " ".join(part),
                            "pairs": len(rows),
                            "ran": len(ratios),
                            "wins": sum(ratio < 1 for ratio in ratios),
                            "gain_pct": round(100 * (1 - analyse.mean_log(ratios)), 1),
                        }
                    )
    return result


def fresh_android():
    """The start line for Android on updates that nobody had used while it was written. xdelta3 did not run on them."""
    rows = [r for r in lines("wasm-cost/android/baselines.jsonl") if r["kind"] == "fresh"]
    result = []
    for program, sizes in (("start line", "patch_bytes"), ("start line and unpacker", "charged_cost")):
        ratios = [
            r[sizes]["android_start"] / min(r["patch_bytes"][tool] for tool in ("zstd_patch", "bsdiff", "hdiffz"))
            for r in rows
        ]
        gain = round(100 * (1 - analyse.mean_log(ratios)), 1)
        won = sum(ratio < 1 for ratio in ratios)
        result.append({"program": program, "pairs": len(rows), "wins": won, "gain_pct": gain})
    return result


def study():
    kinds = analyse.read()
    summary = []
    for kind, pairs in kinds.items():
        skill, gain = analyse.best_skill(pairs)
        best = sum(min(s.values()) for s, _ in pairs)
        shipped = sum(n for _, n in pairs)
        summary.append(
            {
                "kind": kind,
                "pairs": len(pairs),
                "shipped": shipped,
                "best": best,
                "ratio": round(best / shipped, 6),
                "skill": skill,
                "gain_pct": round(100 * gain),
            }
        )
    choice, _, _, draws, _ = weights.choose(kinds, analyse.market(), 1)
    base = {d: round(w * PPM) for d, w in choice.items()}
    if base != domains() or base != read("steering/season0-report.json")["base"]:
        raise ValueError("study allocation differs from the rules")
    noise = read("record-rule/noise.json")
    return {
        "Study panel": [{"kinds": len(kinds), "pairs": sum(map(len, kinds.values()))}],
        "Best family against the best general tool per pair": summary,
        "One fixed program against the best general tool per pair": fixed_programs(
            analyse.group(kinds, analyse.market(), analyse.supply_gate())
        ),
        "Android start line on fresh updates": fresh_android(),
        "Launch allocation and task noise": [
            {
                "domain": d,
                "weight_ppm": w,
                "pairs": len(noise[d]["saving"]),
                "spread": round(statistics.stdev(noise[d]["saving"]), 6),
            }
            for d, w in base.items()
        ],
        "Market scenarios, share ppm": [
            dict(scenario=s, domain=d, **ranks(round(w * PPM) for w in sample))
            for s, by_domain in draws.items()
            for d, sample in by_domain.items()
        ],
        "Shared noise on earlier pairs": shared_noise(),
        "E1 bytes per pair": [
            {"kind": r["kind"], "family": r["family"], "shipped": r["shipped"], "methods": r["size"]}
            for r in lines("domain-study/results/sizes.jsonl")
        ],
    }


def sample_size(experiment, kind, source):
    runs = source["runs"]
    if experiment == "x2" and kind == "honest" and "seed" not in source:
        # The third run used a fixed draw in honest(), independent of RUNS.
        runs = 500
    elif experiment == "x3":
        runs //= {"replace": 4, "twice": 10}.get(kind, 1)
    elif experiment == "x4":
        if kind == "year":
            return f"{source['years']} years"
        if kind == "holding":
            runs *= 5
    return f"{runs} trials"


def simulations():
    power = read("record-rule/power.json")
    if power["goal"] != goal(load("mainnet"), 1):
        raise ValueError("wrong first test")
    tables = {
        "E4 first test, zero gain means any false pass": [
            dict(seasons=power["seasons"], goal=power["goal"], term=power["term"], **r) for r in power["cells"]
        ]
    }
    for experiment in ("x1", "x2", "x2-20261231", "x3", "x4", "bets"):
        directory = "record-rule" if experiment == "bets" else "reward-rules"
        source = read(f"{directory}/{experiment}.json")
        name = {"bets": "X15", "x2-20261231": "X2 confirmation"}.get(experiment, experiment.upper())
        if "choice" in source:
            tables.setdefault("Recorded choices before fallback", []).append(
                {"experiment": name, "choice": source["choice"]["chosen"]}
            )
        if "budget" in source:
            tables[f"Budget of {name}"] = source["budget"]
            tables[f"New starts of {name}"] = [source["new_starts"]]
        if experiment == "bets":
            tables["Thresholds by bet option"] = source["smallest_gain"]
            tables["Bet sets in tenths"] = [source["bets_in_tenths_at_the_lowest_margin"]]
        for cell in source["cells"]:
            kind = cell.get("kind", "results")
            key = f"{name} {kind} ({sample_size(experiment, kind, source)})"
            tables.setdefault(key, []).append(cell)
    tables["X15 smallest gain for 80 percent power"] = read("record-rule/first_test.json")["smallest_gain"]
    for file in ("anchor", "anchor_gate"):
        for attack, cells in read(f"record-rule/{file}.json").items():
            if isinstance(cells, list):
                tables[f"StartEvidence {file} {attack}"] = cells
    tables["StartEvidence two-step exception, credit ppm"] = [read("record-rule/anchor.json")["p3_exception_2"]]
    return tables | baselines()


def baselines():
    tables = {}
    with (HERE / "domain-study/results/engine_seconds.csv").open() as f:
        tables["E1 archived engine seconds"] = list(csv.DictReader(f))
    tables["E2 public tool bytes on E1 pairs"] = [
        dict(kind=r["kind"], family=r["family"], **{k: r["size"].get(k) for k in analyse.SKILLS["general"]})
        for r in lines("domain-study/results/sizes.jsonl")
    ]
    return tables


def flash():
    from nomon.preferences import Log, season_file

    p = load("testnet")
    network = tomllib.loads((ROOT / "networks.toml").read_text())["testnet"]
    blocks = snapshot_blocks(1, network["first_cutoff"], p)
    log = Log(network, p)
    rows = []
    for mask in product((0, 1), repeat=len(blocks)):
        snapshots = [{"block": [n, ""], "stakes": {"voter": str(present)}} for n, present in zip(blocks, mask)]
        held = int(season_file(log, 1, snapshots, {}, {})["total"])
        vote = support({"voter": held}, {"voter": {"native": PPM}}, formats.DOMAINS)
        rows.append({"snapshots": "".join(map(str, mask)), "eligible": held, "claim_ppm": steer(vote, {}, p)["native"]})
    return rows


def ranks(values):
    values = sorted(values)
    return {f"p{x}": values[max(0, math.ceil(x * len(values) / 100) - 1)] for x in (0, 10, 50, 90, 100)}


def steering():
    p, base = load("mainnet"), domains()
    stake = read("steering/stake.json")
    hot = read("steering/hotkeys.json")
    if stake["subnets"].keys() != hot["subnets"].keys() or stake["block"] != hot["block"]:
        raise ValueError("different holder samples")
    first, sustained, pivot = [], [], []
    for row in stake["subnets"].values():
        total = row["total"] - row["owner"] - row["unassigned"] - row["rounding"]
        stakes = {"voter": row["largest"], "silent": total - row["largest"]}
        direct = support(stakes, {"voter": {"android": PPM}}, formats.DOMAINS)
        claims = steer(direct, {}, p)
        first.append(claims["android"])
        for _ in range(p["domain_cap_ppm"] // p["season_step_ppm"]):
            claims = steer(direct, claims, p)
        sustained.append(claims["android"])
        split = support(stakes, {"voter": {"native": PPM // 2, "weights": PPM // 2}}, formats.DOMAINS)
        before = steer(split, steer(split, {}, p), p)
        old, new = [mechanism_vectors(base, c, p)[1]["android"] for c in (before, steer(direct, before, p))]
        pool = p["steer_pool_ppm"]
        pivot.append(new * pool // PPM - old * pool // PPM)
    return {
        "Holder sample": [
            {
                "block": stake["block"],
                "subnets": len(first),
                "half_support_ppm": p["half_support_ppm"],
                "full_control_ppm": p["domain_cap_ppm"] * PPM // (PPM + p["half_support_ppm"]),
            }
        ],
        "Receiving hotkey share including delegations": [
            dict(rank=i + 1, **ranks((r["top"] + [0] * 5)[i] for r in hot["subnets"].values())) for i in range(5)
        ],
        "Largest non-owner coldkey, nominal ppm": [
            dict(measure=k, **ranks(v))
            for k, v in (
                ("first claim", first),
                ("sustained claim", sustained),
                ("combined Android shift after split", pivot),
            )
        ],
        "One-unit flash stake and sustained control": flash(),
    }


def bars():
    data = read("domain-study/bars.json")
    if set(data["restored"].values()) != {data["inputs"][1]["sha256"]}:
        raise ValueError("round trip")
    return {
        data["codec"]: [
            {"method": k, "bytes": v, "MB": round(v / 1e6, 1), "percent": round(100 * v / data["bytes"]["new"])}
            for k, v in data["bytes"].items()
        ]
    }


def jail_files():
    return {f.name.split("-")[0]: read(f)["jobs"] for f in sorted((HERE / "jail/results").glob("[ax]*-unknown-*.json"))}


def runner(pattern):
    rows, answers, fuel = [], defaultdict(set), defaultdict(set)
    for file in sorted((HERE / "runner/results/fuel").glob(pattern)):
        with file.open() as src:
            jobs = list(csv.DictReader(line for line in src if not line.startswith("#")))
        decodes = 0
        for r in jobs:
            job = r["job"]
            answers[job].add((r["code"], r["sha256"], r["size"], r["memory"]))
            fuel[job, r["table"]].add(r["fuel"])
            decodes += r["code"] == "ok" and job.endswith("_unpack")
        rows.append({"machine": file.parent.name, "build": file.stem, "runs": len(jobs), "decodes": decodes})
    return rows, {
        "runs": sum(r["runs"] for r in rows),
        "jobs": len(answers),
        "output_differences": sum(len(v) > 1 for v in answers.values()),
        "fuel_differences": sum(len(v) > 1 for v in fuel.values()),
    }


def deterministic():
    builds, x5 = runner("*/48*.csv")
    codecs, final = runner("*/codecs-*.csv")
    jail = defaultdict(set)
    modes = []
    for arch, groups in jail_files().items():
        for mode, jobs in groups.items():
            modes.append(
                {
                    "machine": arch,
                    "mode": mode,
                    "runs": len(jobs),
                    "success": sum(r["code"] == "ok" for r in jobs.values()),
                }
            )
            for job, r in jobs.items():
                jail[job].add((r["code"], r["fuel"], r["sha256"], r["size"], r["guest_memory"]))
    cases = [{"file": f.name, "cases": len(lines(f))} for f in sorted((ROOT / "vectors").glob("*.jsonl"))]
    return {
        "X5 across machines, fuel compared within each table": [
            dict(panel=k, **v) for k, v in (("X5", x5), ("start and template", final))
        ],
        "X5 by target": builds + codecs,
        "X7 Linux runs including plain controls": modes,
        "X7 across targets and jails": [
            {
                "jobs": len(jail),
                "runs": sum(m["runs"] for m in modes),
                "differences": sum(len(v) > 1 for v in jail.values()),
            }
        ],
        "X11 start lines": start_lines(),
        "Rule cases, separate from decodes": cases,
        "Total rule cases": [{"cases": sum(r["cases"] for r in cases)}],
    }


def start_lines():
    mac, server = (native_outputs(file) for file in ("mac", "server"))
    if mac.keys() != server.keys():
        raise ValueError("different X11 pairs")
    weights = read("wasm-cost/weights/weights.json")
    return [
        {
            "codec": "native",
            "targets": "macOS arm64 and Debian x86-64",
            "pairs": len(mac) // 2,
            "disagreements": sum(mac[k] != server[k] for k in mac),
        },
        {
            "codec": "weights",
            "targets": weights["runner"]["target"],
            "pairs": len(weights["pairs"]),
            "disagreements": None,
        },
    ]


def native_outputs(file):
    answers = {}
    for r in lines(f"wasm-cost/native/{file}.jsonl"):
        for job in ("pack", "unpack"):
            result = r[job]
            key = r["kind"], r["family"], job
            if (
                key in answers
                or result["output"]["sha256"] != r["native_" + job]["sha256"]
                or r["native_unpack"]["sha256"] != r["new_sha256"]
            ):
                raise ValueError(key)
            answers[key] = result["fuel"], result["memory"], result["output"]
    return answers


def sample_bytes():
    samples = defaultdict(list)
    for r in lines("wasm-cost/native/server.jsonl"):
        samples["android" if r["kind"] == "apk" else "native"].append(
            (r["old_bytes"] + r["new_bytes"], r["pack"]["output"]["size"])
        )
    for r in read("wasm-cost/weights/weights.json")["pairs"]:
        samples["weights"].append((2 * r["bytes"], r["patch"]))
    return [
        {
            "profile": domain,
            "pairs": len(rows),
            "input_bytes": sum(n for n, _ in rows),
            "patch_bytes": sum(n for _, n in rows),
        }
        for domain, rows in samples.items()
    ]


def pricing():
    data = costs.calculate()
    tasks = data["tasks"]
    measured, estimates = [], []
    for label, profile in data["profiles"].items():
        arch = label.split()[0] if " " in label else "arm"
        for job in ("pack", "unpack"):
            row = profile[job]
            count = profile["pairs"]
            seconds = row["seconds"] * tasks / count
            fuel = round(profile["mib"] * row["fuel_per_mib"])
            measured.append(
                {
                    "profile": label,
                    "job": job,
                    "pairs": count,
                    "clock": profile["clock"],
                    "seconds": row["seconds"],
                    "fuel": fuel,
                    "guest_peak_bytes": row["peak_bytes"],
                    "input_MiB_rounded": profile["mib"],
                }
            )
            estimates.append(
                {
                    "profile": label,
                    "job": job,
                    "tasks": tasks,
                    "seconds": round(seconds, 6),
                    "fuel": round(fuel * tasks / count),
                    "usd": round(seconds * costs.RATE[arch], 9),
                }
            )
    return {
        "X11 measured, cpu_ms is CPU and ms is guest time": measured,
        "X7 earlier weights codec, bubblewrap": jail_cost(data),
        "One domain at the sample mean, projection": estimates,
        "USD estimates, per round unless labelled otherwise": [
            {"item": k, "usd": round(v["round"], 10)} for k, v in data["usd"].items()
        ],
        "Measured sample inputs, before transport compression": sample_bytes(),
        "Transfer inputs, estimates": [
            {
                "bundle_download_bound_bytes": data["bundle_bytes_bound"],
                "evaluation_input_MiB": round(data["evaluation_mib"], 5),
                "android_saved_bytes": data["profiles"]["x86 android"]["transfer_bytes_saved"],
            }
        ],
    }


def jail_cost(data):
    jailed = []
    for arch, modes in jail_files().items():
        for job in ("pack", "unpack"):
            runs = [r for k, r in modes["bwrap"].items() if k.startswith("study_weights_") and k.endswith("_" + job)]
            wall = round(sum(r["wall_ms"] for r in runs), 2)
            machine = "x86" if arch == "x86_64" else "arm"
            if wall != data["jail"][machine][job]:
                raise ValueError("X7 clock differs from tariff inputs")
            jailed.append(
                {
                    "machine": arch,
                    "job": job,
                    "jobs": len(runs),
                    "wall_ms": wall,
                    "fuel": sum(int(r["fuel"]) for r in runs),
                    "peak_bytes": max(r["cgroup_peak_bytes"] for r in runs),
                }
            )
    return jailed


def money():
    from research.money import payout
    from research.money import read as reader

    status, epochs = [], []
    for net in (611, 772):
        data = read(f"money/epochs-{net}.json")
        if (
            data["netuid"] != net
            or data["formula_spec"] != reader.FORMULA_SPEC
            or data["spec_version"] not in reader.SAME_PAYOUT
        ):
            raise ValueError("different subnet or runtime")
        status.append(
            {
                "netuid": net,
                "runtime": data["spec_version"],
                "head": data["head"]["number"],
                "epochs": len(data["epochs"]),
                "emission_since": data["emission_since"],
                "reason": data.get("reason"),
            }
        )
        previous = None
        for epoch in data["epochs"]:
            seen = epoch["observed"]
            out = payout.epoch_payout(epoch["inputs"])
            if previous is not None and seen["previous"] != previous:
                raise ValueError("epoch gap")
            previous = epoch["block"]
            if (
                reader.compare(epoch["inputs"], out, seen)
                or epoch["differences"]
                or json.loads(canonical(reader.shown(out))) != epoch["predicted"]
            ):
                raise ValueError(f"payout mismatch at {previous}")
            paid = sum(r["alpha"] for r in out["credits"])
            if paid + out["burned"] + out["recycled"] != sum(out["pending"].values()):
                raise ValueError("unbalanced epoch")
            epochs.append(
                {
                    "netuid": net,
                    "block": previous,
                    "paid": paid,
                    "burned": out["burned"],
                    "recycled": out["recycled"],
                    "hotkeys": len(seen["stake_change"]),
                    "differences": len(epoch["differences"]),
                }
            )
    return {"Runtime replay": status, "Epoch amounts in rao": epochs}


BUILD = {"E1": study, "E2": simulations, "E4": steering, "E7": deterministic, "E9": pricing, "X14": money, "bars": bars}


def observed(folder, name, expected=None):
    data = (folder / f"{name}.json").read_bytes()
    if expected is not None and formats.digest(name, data) != expected:
        raise ValueError(f"{name} hash mismatch in {folder}")
    return formats.load(name, data, len(data))


def live(tables):
    """Read local copies of published rounds. Never infer traffic or CPU from tree size or wall time."""
    network = tomllib.loads((ROOT / "networks.toml").read_text())["testnet"]
    for file in sorted((ROOT / "rounds/testnet").glob("*/round.json"), key=lambda path: int(path.parent.name)):
        folder = file.parent
        meta = observed(folder, "round")
        number = meta["round"]
        if (meta["network"], meta["netuid"], str(number)) != ("testnet", network["netuid"], folder.name):
            raise ValueError(file)
        if "results.json" not in meta["files"]:
            continue
        digest = meta["files"]["results.json"]
        results = observed(folder, "results", digest)
        if "E1" in tables and results:
            tables["E1"][f"Published results {number}"] = results
        if "E7" in tables:
            tables["E7"].setdefault("Published rounds", []).append(
                {"round": number, "jobs": len(results), "results": digest}
            )
        if "E9" in tables:
            add_costs(tables["E9"], folder, meta)


def add_costs(table, folder, meta):
    number = meta["round"]
    if (folder / "accounting.json").exists():
        for bill in read(folder / "accounting.json"):
            fields = ("role", "entries", "domain", "cpu_ms", "download_bytes", "disk_bytes", "usd")
            table.setdefault("Operator reports, unaudited", []).append(
                {"round": number, **{key: bill[key] for key in fields}}
            )
    if meta["own"]:
        rows = observed(folder, "measured", meta["own"])
        if rows:
            table.setdefault("Published measurements", []).extend(measured_cost(number, rows))


def measured_cost(number, rows):
    by_domain = defaultdict(list)
    for row in rows:
        by_domain[row["domain"]].append(row)
    for domain, jobs in by_domain.items():
        metrics = {}
        for job in ("pack", "unpack"):
            for key, op in ((f"{job}_ms", sum), (f"fuel_{job}", sum), (f"{job}_peak_bytes", max)):
                values = [int(r[key]) for r in jobs if r[key] is not None]
                metrics[key] = op(values) if len(values) == len(jobs) else None
        entries = {r["entry"] for r in jobs if not r["entry"].startswith("start:")}
        yield dict(round=number, domain=domain, entries=len(entries), jobs=len(jobs), **metrics)


def report(name):
    names = list(BUILD) if name == "all" else [name]
    pins = read("paper-tables/figures.json")
    tables = {}
    for key in names:
        sections = BUILD[key]()
        if hashlib.sha256(canonical(sections).encode()).hexdigest() != pins[key]:
            raise ValueError(f"{key} figures differ from the reviewed tables")
        tables[key] = sections
    if set(names) & {"E1", "E7", "E9"}:
        live(tables)
    pending = []
    for line in (PAPER / "OPEN.md").read_text().splitlines():
        if line.startswith("| "):
            key, cell, command = (part.strip(" `") for part in line.strip("|").split("|"))
            if key in tables:
                pending.append({"table": key, "cell": cell, "command": command})
    return {"tables": tables, "open": pending}


def markdown(report):
    for key, sections in report["tables"].items():
        print(f"## {key}\n")
        for title, rows in sections.items():
            print(f"### {title}\n")
            columns = list(rows[0])
            print("| " + " | ".join(columns) + " |")
            print("|" + "---|" * len(columns))
            for row in rows:
                cells = [v if isinstance(v, str) else canonical(v) for v in (row[c] for c in columns)]
                print("| " + " | ".join(c.replace("|", r"\|").replace("\n", " ") for c in cells) + " |")
            print()
    for item in report["open"]:
        print(f"- Open {item['table']} {item['cell']} — `{item['command']}`")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("table", choices=[*BUILD, "all"])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = report(args.table)
    if args.json:
        print(canonical(result))
    else:
        markdown(result)
