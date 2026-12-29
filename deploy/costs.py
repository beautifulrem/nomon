"""Reprice the measured work, offline. See docs/jury.md for boundaries and tariff sources."""

import argparse
import json
import tomllib
from pathlib import Path

from spec.params import load

ROOT = Path(__file__).resolve().parents[1]
STUDY = ROOT / "research/wasm-cost"
MIB = 1 << 20
GIB = 1 << 30
MONTH = 30 * 86400
REPEATS = 3  # research/wasm-cost/weights/measure.py, shortest of these retained

# US East (N. Virginia), Linux per second, one vCPU and two GB. Resource equivalents
# in a running pool. Starting a Fargate task for each job would incur a minute minimum.
# https://aws.amazon.com/ecs/pricing/
RATE = {"x86": 0.000011244 + 2 * 0.000001235, "arm": 0.0000089944 + 2 * 0.0000009889}
# S3 Standard, first paid tiers. USD per GiB-month, per GiB out and per request.
STORAGE, OUT, PUT, GET = 0.023, 0.09, 0.005 / 1000, 0.0004 / 1000

# X7 Linux, research/jail/results. Median starts in ms, peak cgroup bytes,
# summed jailed wall ms on three study pairs and the two module checks (older weights codec).
JAIL = {
    "x86": {
        "plain": 33.81,
        "bwrap": 46.90,
        "peak": 1307525120,
        "non_guest": 232939520,
        "pack": 6016.56,
        "unpack": 3773.61,
        "check": 153.25,
    },
    "arm": {
        "plain": 16.75,
        "bwrap": 18.33,
        "peak": 1187024896,
        "non_guest": 116867072,
        "pack": 2047.29,
        "unpack": 1786.18,
        "check": 99.09,
    },
}
# research/weight-steps/body.txt, one full SN127 submission, equal tensor shapes.
BODY, PATCH, PACK_S, UNPACK_S, PROCESSES = 1_705_971_840, 553_286_540, 15.4, 13.0, 4

# Shipped container bytes in research/domain-study/results/sizes.jsonl. X11
# measured three more apps, but only reports tree sizes for them.
SHIPPED = {
    "ar.kevinroberts.nicotind.tv": 2534909,
    "com.atharok.barcodescanner": 6980506,
    "com.berdik.letmedowngrade": 2030967,
    "com.daemon.ssh": 3971062,
    "com.deepanjanxyz.notepad": 3750743,
    "com.javimetallab.morselightcrypt": 2217920,
    "com.monstera.harbor": 2889743,
    "com.secninjaz.octolab": 9758572,
    "com.smartpack.packagemanager": 2956416,
    "fr.neamar.kiss": 2949440,
    "io.github.herrerad85.tallybook": 18121168,
    "io.github.yazanj082.momiji": 14260978,
    "me.timeto.app": 8331653,
}


def profile(rows, size, clock):
    """Time and fuel per input MiB. Memory is a maximum, not an additive charge."""
    mib = sum(map(size, rows))
    result = {"pairs": len(rows), "mib": mib, "clock": clock}
    for job in ("pack", "unpack"):
        ms = sum(r[job][clock] for r in rows)
        result[job] = {
            "seconds": ms / 1000,
            "seconds_per_mib": ms / 1000 / mib,
            "fuel_per_mib": sum(int(r[job]["fuel"]) for r in rows) / mib,
            "peak_bytes": max(r[job]["memory"] for r in rows),
            "peak_bytes_per_mib": max(r[job]["memory"] / size(r) for r in rows),
        }
    return result


def weights_profile(codec, sample):
    study = json.loads((STUDY / f"weights/{codec}.json").read_text())
    rows = [r for r in study["pairs"] if r["bytes"] == sample]
    result = profile(rows, lambda r: 2 * r["bytes"] / MIB, "ms")
    result["module_bytes"] = sum(m["bytes"] for m in study["modules"].values())
    result["fuel"] = sum(r["pack"]["fuel"] + r["unpack"]["fuel"] for r in rows)
    return result


def profiles(p):
    result = {}
    for arch, file in (("x86", "server"), ("arm", "mac")):
        rows = [json.loads(line) for line in (STUDY / f"native/{file}.jsonl").read_text().splitlines()]
        for domain in ("native", "android"):
            group = [r for r in rows if (r["kind"] == "apk") == (domain == "android")]
            measured = profile(group, lambda r: -(-(r["old_bytes"] + r["new_bytes"]) // MIB), "cpu_ms")
            measured["tree_bytes_saved"] = sum(r["new_bytes"] - r["pack"]["output"]["size"] for r in group)
            result[f"{arch} {domain}"] = measured
        patches = {r["family"]: r["pack"]["output"]["size"] for r in rows if r["kind"] == "apk"}
        result[f"{arch} android"]["transfer_bytes_saved"] = sum(n - patches[app] for app, n in SHIPPED.items())
    for codec in ("weights", "template"):
        result[codec] = weights_profile(codec, p["sample_bytes"])
    return result


def validator(arch, data, tasks):
    jail = JAIL[arch]
    extra = (jail["bwrap"] - jail["plain"]) / 1000
    # One entry in each domain, with the start line still holding the record.
    # X7 weights wall times already include the jail. X11 native CPU does not.
    seconds = {}
    for job in ("pack", "unpack"):
        per_task = jail[job] / 1000 / 3
        for domain in ("native", "android"):
            row = data[f"{arch} {domain}"]
            per_task += row[job]["seconds"] / row["pairs"] + extra
        seconds[job] = tasks * per_task
    full = sum(seconds.values()) * RATE[arch]
    return {
        f"{arch} unpack all domains": seconds["unpack"] * RATE[arch],
        f"{arch} evaluate all domains": full,
        f"{arch} validator start + challenger": 2 * full,
        f"{arch} check weights modules": jail["check"] / 1000 * RATE[arch],
    }


def calculate():
    p = load("testnet")
    block = tomllib.loads((ROOT / "networks.toml").read_text())["testnet"]["block_seconds"]
    rounds = MONTH / (p["round_blocks"] * block)
    data = profiles(p)
    tasks = p["tasks_per_round"]
    usd = {}
    for arch in JAIL:
        usd.update(validator(arch, data, tasks))
        usd[f"{arch} two slots always allocated"] = 2 * MONTH * RATE[arch] / rounds

    # Like-for-like X11 guest runtime. The two measurements retain minima, so
    # multiplying by the repeat count gives a floor on time spent in the benchmark.
    weights = data["weights"]
    unit = RATE["arm"] * tasks / weights["pairs"]
    evaluation = unit * (weights["pack"]["seconds"] + weights["unpack"]["seconds"])
    search = RATE["arm"] * sum(data[c][j]["seconds"] for c in ("weights", "template") for j in ("pack", "unpack"))
    # One submission per season. Bound the two text files, keep one bundle
    # online and serve one complete download per submission at paid marginal rates.
    bundle = weights["module_bytes"] + 2 * p["max_manifest_bytes"]
    for network in ("testnet", "mainnet"):
        season = load(network)["season_rounds"]
        hosting = bundle / GIB * STORAGE / rounds + (4 * (PUT + GET) + bundle / GIB * OUT) / season
        usd[f"{network} weights hosting allowance"] = hosting
        usd[f"{network} weights miner amortized"] = REPEATS * search / season + hosting
    usd.update(
        {
            "weights unpack": unit * weights["unpack"]["seconds"],
            "weights evaluate": evaluation,
            "weights screen": evaluation * p["screen_tasks"] / tasks,
            "weights first run incl sealed": evaluation * (1 + p["sealed_rounds"]),
            "weights validator start + challenger": 2 * evaluation,
            "weights search single pass": search,
            "weights repeated search": REPEATS * search,
            "SN127 pack": PROCESSES * PACK_S * RATE["arm"],
            "SN127 unpack": PROCESSES * UNPACK_S * RATE["arm"],
        }
    )
    return {
        "profiles": data,
        "jail": JAIL,
        "usd_per_second": RATE,
        "rounds_per_month": rounds,
        "run_mib": p["max_run_bytes"] / MIB,
        "tasks": tasks,
        "screen": p["screen_tasks"],
        "evaluation_mib": tasks
        * (
            2 * p["sample_bytes"] / MIB
            + sum(data[f"x86 {d}"]["mib"] / data[f"x86 {d}"]["pairs"] for d in ("native", "android"))
        ),
        "android_transfer_per_update": data["x86 android"]["transfer_bytes_saved"] / len(SHIPPED) / GIB * OUT,
        "bundle_bytes_bound": bundle,
        "search_over_evaluation": search / evaluation,
        "search_over_evaluation_fuel": (weights["fuel"] + data["template"]["fuel"])
        / (weights["fuel"] * tasks / weights["pairs"]),
        "sn127": {
            "both_bytes": 2 * BODY,
            "saved_bytes": BODY - PATCH,
            "storage_month": (BODY - PATCH) / GIB * STORAGE,
            "transfer": (BODY - PATCH) / GIB * OUT,
        },
        "usd": {name: {"round": cost, "month": cost * rounds} for name, cost in usd.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    bill = calculate()
    if parser.parse_args().json:
        print(json.dumps(bill, sort_keys=True, indent=2))
        return
    print("Measured work at pooled list rates. Independent scenarios repeated each round unless amortized.")
    print(f"{'Work':40} {'USD/round':>14} {'USD/month':>14}")
    for name, row in bill["usd"].items():
        print(f"{name:40} {row['round']:14.8f} {row['month']:14.8f}")
    print(
        f"Two-codec search / one weights evaluation: {bill['search_over_evaluation_fuel']:.2f}x fuel, "
        f"{bill['search_over_evaluation']:.2f}x busy M4 wall time."
    )
    print("See docs/jury.md for clocks, exclusions and the cost of idle capacity.")


if __name__ == "__main__":
    main()
