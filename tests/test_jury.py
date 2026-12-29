"""The jury can reproduce the bill without a wallet, a network or the study machines."""

import json
import re
import subprocess
import sys
import tomllib

import pytest

from deploy import costs
from spec.params import PPM, domains, load, names
from tests.test_links import ROOT

P = load("testnet")
CLAIMS = {row["id"]: row for row in tomllib.loads((ROOT / "claims.toml").read_text())["claim"]}
COSTS = ROOT / "deploy/costs.py"


def run(*args):
    return subprocess.run([sys.executable, COSTS, *args], capture_output=True, check=True, text=True, timeout=15).stdout


def test_the_two_price_views_agree():
    bill = json.loads(run("--json"))
    assert bill == costs.calculate()
    table = run()
    assert "USD/round" in table and "USD/month" in table
    assert f"{bill['search_over_evaluation_fuel']:.2f}x fuel" in table
    assert f"{bill['search_over_evaluation']:.2f}x busy M4 wall time" in table
    for name, row in bill["usd"].items():
        line = next(line for line in table.splitlines() if line.startswith(name + " "))
        assert line.split()[-2:] == [f"{row[key]:.8f}" for key in ("round", "month")]
        assert row["month"] == pytest.approx(row["round"] * bill["rounds_per_month"])


def test_questions_can_be_asked_aloud():
    page = (ROOT / "docs/jury.md").read_text()
    sections = re.split(r"^## Q(\d+) ", page, flags=re.MULTILINE)
    assert sections[1::2] == [str(i) for i in range(1, 11)]
    topics = [
        "stopped paying",
        "Who pays",
        "normal server",
        "spend",
        "Condorcet",
        "arm64",
        "escape",
        "flash stake",
        "Diffgolf",
        "not work",
    ]
    for topic, section in zip(topics, sections[2::2], strict=True):
        assert re.findall(r"\*\*(Answer|Evidence|Unknowns)\.\*\*", section) == ["Answer", "Evidence", "Unknowns"]
        question, answer, evidence, unknowns = re.split(r"\*\*(?:Answer|Evidence|Unknowns)\.\*\*", section)
        assert topic in question and question.strip().endswith("?")
        assert all(len(part.split()) >= 6 for part in (answer, evidence, unknowns))
        assert "`" in evidence
    assert not re.search(
        r"\b(will|soon|surely|guaranteed|inevitable|eventually|trust us|we expect|we promise|going to|expected to|should pay)\b|'ll\b",
        page,
        re.IGNORECASE,
    )
    assert CLAIMS["cost"]["command"] == "uv run --locked pytest -q tests/test_jury.py"
    assert CLAIMS["cost"]["link"] == "docs/jury.md"
    assert "https://aws.amazon.com/ecs/pricing/" in page and "https://aws.amazon.com/ecs/pricing/" in COSTS.read_text()
    assert "busy M4" in page and "below the validator" in page
    examples = re.findall(r"`([^`]+)`", page)
    assert [e for e in examples if e.startswith("uv ")] == [
        "uv run --locked deploy/costs.py",
        "uv run --locked deploy/costs.py --json",
    ]
    for path in examples:
        if path.startswith("uv "):
            continue
        if path.startswith("research/") and not (ROOT / "research/reports").exists():
            assert path in INTERNAL or (ROOT / path).is_file()
        else:
            assert (ROOT / path).is_file()


def test_measured_inputs_and_architecture_agreement():
    data = costs.profiles(P)
    paired = []
    for arch, file in (("x86", "server"), ("arm", "mac")):
        rows = [json.loads(line) for line in (costs.STUDY / f"native/{file}.jsonl").read_text().splitlines()]
        assert len(rows) == 78
        paired.append(
            {
                (r["kind"], r["family"], job): (r[job]["fuel"], r[job]["memory"], r[job]["output"])
                for r in rows
                for job in ("pack", "unpack")
            }
        )
        for row in rows:
            assert row["unpack"]["output"]["sha256"] == row["new_sha256"]
            assert row["pack"]["output"]["sha256"] == row["native_pack"]["sha256"]
        for domain, n in (("native", 62), ("android", 16)):
            group = [r for r in rows if (r["kind"] == "apk") == (domain == "android")]
            lengths = [(r["old_bytes"] + r["new_bytes"] + 2**20 - 1) // 2**20 for r in group]
            assert len(group) == n
            check_profile(data[f"{arch} {domain}"], group, lengths, "cpu_ms")
    assert paired[0] == paired[1] and len(paired[0]) == 156
    pairs = []
    for codec in ("weights", "template"):
        study = json.loads((costs.STUDY / f"weights/{codec}.json").read_text())
        assert study["runner"]["target"] == "aarch64-apple-darwin"
        group = [r for r in study["pairs"] if r["bytes"] == P["sample_bytes"]]
        pairs.append({r["pair"] for r in group})
        check_profile(data[codec], group, [16] * 48, "ms")
        assert data[codec]["module_bytes"] == sum(m["bytes"] for m in study["modules"].values())
    assert pairs[0] == pairs[1] and len(pairs[0]) == 48


def check_profile(data, group, lengths, clock):
    assert data["mib"] == sum(lengths)
    assert data["pairs"] == len(group) == len(lengths)
    assert data["clock"] == clock
    for job in ("pack", "unpack"):
        times, fuel, memory = zip(*[(r[job][clock], int(r[job]["fuel"]), r[job]["memory"]) for r in group], strict=True)
        assert data[job] == pytest.approx(
            {
                "seconds": sum(times) / 1000,
                "seconds_per_mib": sum(times) / (1000 * sum(lengths)),
                "fuel_per_mib": sum(fuel) / sum(lengths),
                "peak_bytes": max(memory),
                "peak_bytes_per_mib": max(b / m for b, m in zip(memory, lengths, strict=True)),
            }
        )
        assert max(memory) <= P["guest_memory_bytes"]
    assert data["pack"]["seconds"] > data["unpack"]["seconds"]


def test_fleet_uses_only_matched_shipped_apks():
    bill = costs.calculate()
    for arch in ("x86", "arm"):
        apps = bill["profiles"][f"{arch} android"]
        assert apps["tree_bytes_saved"] == 268740474 - 23815072
        assert apps["transfer_bytes_saved"] == 80754077 - 13254080
    assert bill["android_transfer_per_update"] == pytest.approx((80754077 - 13254080) / 13 / 2**30 * 0.09)
    assert len(costs.SHIPPED) == 13 and sum(costs.SHIPPED.values()) == 80754077
    if (ROOT / "research/reports").is_dir():
        source = ROOT / "research/domain-study/results/sizes.jsonl"
        rows = map(json.loads, source.read_text().splitlines())
        assert costs.SHIPPED == {r["family"]: r["shipped"] for r in rows if r["kind"] == "apk"}


def test_search_fuel_independent_of_wall_time():
    bill = costs.calculate()
    start, template = 798539645375, 756277129516
    assert bill["profiles"]["weights"]["fuel"] == start
    assert bill["profiles"]["template"]["fuel"] == template
    ratio = (start + template) / (start * P["tasks_per_round"] / 48)
    assert bill["search_over_evaluation_fuel"] == pytest.approx(ratio)
    assert 3 < ratio < bill["search_over_evaluation"]


def test_tariffs_round_load_and_separate_workloads():
    bill = costs.calculate()
    rows = bill["profiles"]
    usd = {name: row["round"] for name, row in bill["usd"].items()}
    tasks = P["tasks_per_round"]
    block = tomllib.loads((ROOT / "networks.toml").read_text())["testnet"]["block_seconds"]
    assert bill["rounds_per_month"] == 30 * 86400 / block / P["round_blocks"]
    assert bill["tasks"] == tasks and bill["screen"] == P["screen_tasks"]
    assert bill["evaluation_mib"] == pytest.approx(tasks * (6800 / 62 + 517 / 16 + 16))
    assert 2 * bill["evaluation_mib"] < bill["run_mib"] == P["max_run_bytes"] / 2**20
    for arch, rate in (("x86", 0.000013714), ("arm", 0.0000109722)):
        jail = bill["jail"][arch]
        assert bill["usd_per_second"][arch] == pytest.approx(rate)
        assert usd[f"{arch} two slots always allocated"] == pytest.approx(2 * rate * block * P["round_blocks"])
        assert usd[f"{arch} check weights modules"] == pytest.approx(jail["check"] * rate / 1000)
        charged = {}
        for job in ("pack", "unpack"):
            seconds = rows[f"{arch} native"][job]["seconds"] / 62 + rows[f"{arch} android"][job]["seconds"] / 16
            seconds += (2 * (jail["bwrap"] - jail["plain"]) + jail[job] / 3) / 1000
            charged[job] = seconds * rate * tasks
        assert usd[f"{arch} unpack all domains"] == pytest.approx(charged["unpack"])
        assert usd[f"{arch} evaluate all domains"] == pytest.approx(sum(charged.values()))
        assert usd[f"{arch} validator start + challenger"] == pytest.approx(2 * sum(charged.values()))
        assert charged["unpack"] < charged["pack"]
    arm = bill["usd_per_second"]["arm"]
    full = (46.870 + 20.249) * tasks / 48 * arm
    single = (46.870 + 20.249 + 56.725 + 38.479) * arm
    assert usd["weights unpack"] == pytest.approx(20.249 * tasks / 48 * arm)
    assert usd["weights evaluate"] == pytest.approx(full)
    assert usd["weights screen"] == pytest.approx(full * P["screen_tasks"] / tasks)
    assert usd["weights first run incl sealed"] == pytest.approx(full * (1 + P["sealed_rounds"]))
    assert usd["weights validator start + challenger"] == pytest.approx(2 * full)
    assert usd["weights search single pass"] == pytest.approx(single)
    assert usd["weights repeated search"] == pytest.approx(3 * single)
    assert bill["search_over_evaluation"] == pytest.approx(single / full)
    assert single > 4 * full and full > 3 * usd["weights unpack"]
    bundle = 13487 + 12412 + 2 * P["max_manifest_bytes"]
    assert bill["bundle_bytes_bound"] == bundle
    for network in ("testnet", "mainnet"):
        season = load(network)["season_rounds"]
        hosting = (bundle / 2**30 * 0.09 + 4 * 0.0054 / 1000) / season + bundle / 2**30 * 0.023 / 30
        assert usd[f"{network} weights hosting allowance"] == pytest.approx(hosting)
        assert usd[f"{network} weights miner amortized"] == pytest.approx(3 * single / season + hosting)
    validator = usd["weights validator start + challenger"]
    assert usd["testnet weights miner amortized"] > validator > usd["mainnet weights miner amortized"]
    assert usd["SN127 pack"] == pytest.approx(4 * 15.4 * arm)
    assert usd["SN127 unpack"] == pytest.approx(4 * 13.0 * arm)
    saved = 1705971840 - 553286540
    assert bill["sn127"] == pytest.approx(
        {
            "both_bytes": 3411943680,
            "saved_bytes": saved,
            "storage_month": saved / 2**30 * 0.023,
            "transfer": saved / 2**30 * 0.09,
        }
    )


def test_study_extracts():
    # The public export includes the X11 rows and compact extracts for the other studies.
    assert costs.REPEATS == 3
    assert costs.JAIL["x86"]["peak"] == 1307525120
    assert costs.JAIL["arm"]["peak"] == 1187024896
    if (ROOT / "research/reports").is_dir():
        study = ROOT / "research"
        assert "REPEATS = 3" in (costs.STUDY / "weights/measure.py").read_text()
        assert "2128594128430936333" in (study / "reports/10-contests.md").read_text()
        body = (study / "weight-steps/body.txt").read_text()
        assert f"submission {costs.BODY:,} bytes, patch {costs.PATCH:,} bytes" in body
        assert f"packed in {costs.PACK_S} s, unpacked in {costs.UNPACK_S} s with {costs.PROCESSES} processes" in body
        for arch, target in (("x86", "x86_64"), ("arm", "aarch64")):
            report = json.loads((study / f"jail/results/{target}-unknown-linux-gnu.json").read_text())
            probes = report["probes"]["bwrap"]
            assert len(probes) == 11 and set(probes.values()) == {"refused"}
            jobs = report["jobs"]["bwrap"]
            jail = costs.JAIL[arch]
            assert jail["peak"] == max(j["cgroup_peak_bytes"] for j in jobs.values())
            assert jail["non_guest"] == max(
                j["runner_rss_bytes"] - j["guest_memory"] for j in jobs.values() if j["guest_memory"]
            )
            for mode in ("plain", "bwrap"):
                assert jail[mode] == report["start_overhead"][mode]["median_ms"]
            for job in ("pack", "unpack"):
                times = [
                    v["wall_ms"] for k, v in jobs.items() if k.startswith("study_weights_") and k.endswith("_" + job)
                ]
                assert len(times) == 3 and jail[job] == pytest.approx(sum(times))
            assert jail["check"] == pytest.approx(
                sum(v["wall_ms"] for k, v in jobs.items() if k.startswith("codec_weights_check_"))
            )


INTERNAL = {
    "research/" + p
    for p in (
        "reports/08-subnets.md",
        "reports/10-contests.md",
        "reports/11-subnets-as-users.md",
        "weight-steps/README.md",
        "record-rule/README.md",
        "jail/README.md",
        "wasm-cost/weights/README.md",
        "domain-study/results/sizes.jsonl",
    )
}


def test_all_numbers_spoken_are_the_numbers_in_the_evidence():
    bill = costs.calculate()
    usd, rows = bill["usd"], bill["profiles"]
    validator = usd["weights validator start + challenger"]
    miner = usd["testnet weights miner amortized"]
    mainnet = usd["mainnet weights miner amortized"]
    page = (ROOT / "docs/jury.md").read_text()
    mender = [s for s in CLAIMS["mender"]["contains"] if s.isdecimal()]
    devices = int(mender[-1])
    steer = P["steer_pool_ppm"] // 10_000
    assert CLAIMS["mender"]["url"] in page
    assert "nobody has paid or agreed" in CLAIMS["payer"]["gap"]
    assert "third prize" in CLAIMS["prototype"]["claim"]
    assert "2026-12-23" in CLAIMS["new-work"]["claim"]
    assert all(licence in page and licence in names("licences") for licence in ("Apache-2.0", "MIT"))
    assert P["screen_wealth_ppm"] == 500_000
    spoken = re.sub(r"`[^`]+`|Apache-2.0", "", page)
    claim = CLAIMS["study"]["claim"]
    ((patch, cost),) = re.findall(r"patches ([\d.]+)% smaller .*? or ([\d.]+)% with its unpacker counted", claim)
    (native,), (pairs,) = (re.findall(rf"{words} (\d+) pairs", claim) for words in ("mean over", "chosen on"))
    assert re.findall(r"(?<![\w.-])\d+(?:[.,/-]\d+)*", spoken) == [
        patch,
        cost,
        native,
        "64",
        "2128594128430936333",
        pairs,
        *mender,
        str(len(costs.SHIPPED)),
        str(devices),
        f"{devices * bill['android_transfer_per_update']:.2f}",
        f"{costs.BODY:,}",
        f"{costs.PATCH:,}",
        f"{bill['sn127']['storage_month']:.3f}",
        f"{bill['sn127']['transfer']:.3f}",
        f"{100 - steer}/{steer}",
        str(rows["weights"]["pairs"]),
        f"{bill['search_over_evaluation_fuel']:.2f}",
        f"{bill['search_over_evaluation']:.2f}",
        str(P["tasks_per_round"]),
        f"{usd['weights unpack']['round']:.8f}",
        f"{usd['weights evaluate']['round']:.8f}",
        f"{validator['round']:.8f}",
        f"{validator['month']:.8f}",
        str(P["season_rounds"]),
        f"{miner['round']:.8f}",
        f"{miner['month']:.8f}",
        str(load("mainnet")["season_rounds"]),
        f"{mainnet['round']:.8f}",
        f"{mainnet['month']:.8f}",
        str(P["tasks_per_round"]),
        str(P["screen_tasks"]),
        str(P["sealed_rounds"]),
        f"{bill['run_mib']:,.0f}",
        str(rows["x86 native"]["pairs"]),
        str(rows["x86 android"]["pairs"]),
        "8255",
        *(f"{j['non_guest'] / 2**20:.1f}" for j in bill["jail"].values()),
        f"{usd['x86 validator start + challenger']['month']:.8f}",
        f"{usd['x86 two slots always allocated']['month']:.2f}",
        str(rows["weights"]["pairs"]),
        str(costs.MONTH // 86400),
        "78",
        "11",
        str(P["domain_cap_ppm"] // 10_000),
        str(P["season_step_ppm"] // 10_000),
        str(P["season_step_ppm"] * max(domains().values()) // PPM // 10_000),
        "2026-12-23",
        str(CLAIMS["rounds"]["not_yet"]),
    ]
