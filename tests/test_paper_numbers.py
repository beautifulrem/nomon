"""Reproduce the paper in an ordinary checkout, offline."""

import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "research"
TABLES = ("E1", "E2", "E4", "E7", "E9", "X14", "bars")
OPEN = {
    "E1": ("Patch bytes",),
    "E2": ("False passes",),
    "E4": ("Two changes",),
    "E7": ("Published validator", "Matching hashes"),
    "E9": ("Five entries", "Twenty entries", "128 entries", "Validator and"),
    "X14": ("Ten consecutive",),
    "bars": (),
}


def run(name, *args):
    return subprocess.check_output([sys.executable, HERE / "paper_numbers.py", name, *args], text=True, cwd=ROOT)


@pytest.mark.parametrize("name", (*TABLES, "all"))
def test_command(name):
    raw = run(name, "--json")
    data = json.loads(raw)
    assert raw == json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    assert set(data["tables"]) == (set(TABLES) if name == "all" else {name})
    md = run(name)
    for key, sections in data["tables"].items():
        assert f"## {key}\n" in md
        pending = [r["cell"] for r in data["open"] if r["table"] == key]
        assert len(pending) == len(OPEN[key])
        assert all(any(cell.startswith(prefix) for cell in pending) for prefix in OPEN[key])
        for title, rows in sections.items():
            assert rows and f"### {title}\n" in md
            assert all(row.keys() == rows[0].keys() for row in rows)
    for cell in data["open"]:
        assert cell["table"] in data["tables"]
        assert cell["command"].startswith("uv run --locked ") and cell["command"] in md


def test_measurements():
    bars = json.loads((HERE / "domain-study/bars.json").read_text())
    assert [round(n / 1e6, 1) for n in bars["bytes"].values()] == [269.1, 210.4, 153.1, 140.7]
    assert set(bars["restored"].values()) == {bars["inputs"][1]["sha256"]}
    grid = json.loads((HERE / "record-rule/power.json").read_text())
    assert grid["seasons"] == 2000
    assert {(r["entries"], r["gain"]) for r in grid["cells"]} == {
        (n, g) for n in (1, 10, 100, 128) for g in (0, 0.02, 0.03, 0.05, 0.1)
    }
    for cell in grid["cells"]:
        assert cell["rate"] == cell["passes"] / grid["seasons"]
        assert cell["rate"] <= cell["upper95"] <= 1
        assert (cell["median_round_if_pass"] is None) == (cell["passes"] == 0)


def test_public_numbers():
    from research import paper_numbers as paper

    study = paper.study()
    summary = study["Best family against the best general tool per pair"]
    assert sum(r["pairs"] for r in summary) == len(study["E1 bytes per pair"]) == 173
    gains = {r["kind"]: r["gain_pct"] for r in summary}
    assert [gains[k] for k in ("deb", "wheelnat", "apk", "ai_finetune", "ai_step", "source", "firmware", "npm")] == [
        27,
        43,
        32,
        28,
        15,
        0,
        0,
        0,
    ]
    # Today's start lines lead every text, because one program is what a user or a miner meets.
    fixed = {(r["program"], r["kinds"]): r for r in study["One fixed program against the best general tool per pair"]}
    everything = "deb native wheelnat container"
    assert {(key, r["gain_pct"], r["ran"], r["pairs"]) for key, r in fixed.items() if key[0] != "g1"} >= {
        (("g2", everything), 20.8, 47, 48),
        (("g2", "deb"), -22.1, 16, 16),
        (("start line", everything), 31.7, 48, 48),
        (("start line and unpacker", everything), 27.2, 48, 48),
        (("start line", "deb"), 17.5, 16, 16),
        (("start line and unpacker", "deb"), 7.9, 16, 16),
        (("dex_aware", "apk"), 32.1, 13, 13),
        (("start line", "apk"), 50.4, 13, 13),
        (("start line and unpacker", "apk"), 50.1, 13, 13),
        (("start line", "ai_finetune"), 45.1, 14, 14),
        (("start line", "ai_step"), 26.1, 15, 15),
    }
    one = {key: f"{r['gain_pct']}%" for key, r in fixed.items() if key[0].startswith("start line")}
    lead = f"{one['start line', everything]} smaller than", f"or {one['start line and unpacker', everything]} with its"
    weights = (
        f"{one['start line', 'ai_finetune']} smaller on 14 fine-tuned models and {one['start line', 'ai_step']} on 15"
    )
    android = f"{one['start line', 'apk']} smaller on 13 pairs of apps"
    fresh, charged = study["Android start line on fresh updates"]
    assert (fresh["pairs"], fresh["wins"], charged["wins"]) == (20, 18, 18)
    unused = f"On 20 app updates that we had not used before, the one for Android makes patches {fresh['gain_pct']}%"
    readme, claims = ((ROOT / name).read_text() for name in ("README.md", "claims.toml"))
    (claim,) = [row["claim"] for row in tomllib.loads(claims)["claim"] if row["id"] == "study"]
    assert all(part in page for page in (readme, claim) for part in (*lead, weights, android, unused))
    assert f"or {one['start line and unpacker', 'apk']} with its unpacker counted" in readme
    assert f"or {charged['gain_pct']}% with its unpacker. xdelta3 has not run on these 20." in readme
    assert f"it is {one['start line', 'deb']} and {one['start line and unpacker', 'deb']}." in readme
    # They were measured with the modules that lie in codecs/start.
    measured = {digest for r in paper.lines("wasm-cost/native/server.jsonl") for digest in r["modules"].values()}
    measured |= {digest for r in paper.lines("wasm-cost/android/mac.jsonl") for digest in r["modules"].values()}
    measured |= {m["sha256"] for m in paper.read("wasm-cost/weights/weights.json")["modules"].values()}
    stated = [
        (ROOT / f"codecs/start/{domain}/MODULES.sha256").read_text() for domain in ("android", "native", "weights")
    ]
    assert measured == {line.split()[0] for text in stated for line in text.splitlines()}
    assert sorted(r["weight_ppm"] for r in study["Launch allocation and task noise"]) == [250000, 350000, 400000]
    steering = paper.steering()
    holder = steering["Holder sample"][0]
    assert (holder["subnets"], holder["half_support_ppm"]) == (139, 100000)
    assert [r["claim_ppm"] for r in steering["One-unit flash stake and sustained control"]] == [0] * 7 + [50000]
    assert any(
        row["first"]
        for key, rows in paper.simulations().items()
        if key.startswith("X2 follower")
        for row in rows
        if row["option"] == "b" and row["when"] == "+1" and row["extra"] == "2%"
    )


@pytest.mark.parametrize(
    ("file", "label", "samples"),
    [
        ("x2", "X2", {"follower": 2000, "blocker": 2000, "honest": 500, "halves": 2000}),
        ("x2-20261231", "X2 confirmation", {"follower": 2000, "blocker": 2000, "honest": 2000, "halves": 2000}),
        ("x3", "X3", {"pay": 2000, "replace": 500, "twice": 200, "beside": 2000}),
        ("x4", "X4", {"year": 200, "holding": 5000, "nothing": 1000, "slicing": 1000}),
    ],
)
def test_simulation_headings(file, label, samples):
    from research import paper_numbers as paper

    tables = paper.simulations()
    cells = paper.read(f"reward-rules/{file}.json")["cells"]
    assert samples.keys() == {r["kind"] for r in cells}
    for kind, n in samples.items():
        unit = "years" if kind == "year" else "trials"
        assert tables[f"{label} {kind} ({n} {unit})"] == [r for r in cells if r["kind"] == kind]


def test_short_hotkey_lists(monkeypatch):
    from research import paper_numbers as paper

    read = paper.read
    hot = read("steering/hotkeys.json")
    for row in hot["subnets"].values():
        row["top"] = [1]
    monkeypatch.setattr(paper, "read", lambda path: hot if path == "steering/hotkeys.json" else read(path))
    ranks = paper.steering()["Receiving hotkey share including delegations"]
    assert [r["p100"] for r in ranks] == [1, 0, 0, 0, 0]


def test_evidence_matches_the_artifacts():
    from research import paper_numbers as paper

    tables = paper.report("all")["tables"]
    for x in ("x1", "x2", "x3", "x4", "bets"):
        directory = "record-rule" if x == "bets" else "reward-rules"
        prefix = "X15 results" if x == "bets" else x.upper() + " "
        rows = [row for label, section in tables["E2"].items() if label.startswith(prefix) for row in section]
        expected = paper.read(f"{directory}/{x}.json")["cells"]
        if x == "x2":
            expected.extend(paper.read("reward-rules/x2-20261231.json")["cells"])
        assert sorted(map(paper.canonical, rows)) == sorted(map(paper.canonical, expected))
    x5 = tables["E7"]["X5 across machines, fuel compared within each table"][0]
    assert (x5["runs"], x5["fuel_differences"], x5["output_differences"]) == (2808, 0, 0)
    assert sum(row["runs"] for row in tables["E7"]["X7 Linux runs including plain controls"]) == 354
    assert sum(row["cases"] for row in tables["E7"]["Rule cases, separate from decodes"]) >= 417
    native = [r for r in paper.lines("wasm-cost/native/server.jsonl") if r["kind"] != "apk"]
    pack = tables["E9"]["X11 measured, cpu_ms is CPU and ms is guest time"][0]
    assert pack["fuel"] == sum(int(r["pack"]["fuel"]) for r in native)
    assert pack["seconds"] == sum(r["pack"]["cpu_ms"] for r in native) / 1000
    epochs = tables["X14"]["Epoch amounts in rao"]
    assert [row["block"] for row in epochs if row["netuid"] == 611] == list(range(8733264, 8736505, 360))
    assert not any(row["differences"] for row in epochs)


@pytest.mark.parametrize("name", TABLES)
def test_one_changed_figure_is_refused(monkeypatch, name):
    from research import paper_numbers as paper

    rows = paper.BUILD[name]()
    first = next(iter(rows.values()))[0]
    key = next(key for key, value in first.items() if type(value) in (int, float))
    first[key] += 1
    monkeypatch.setitem(paper.BUILD, name, lambda: rows)
    with pytest.raises(ValueError, match="figures differ"):
        paper.report(name)


def test_round_files(tmp_path, monkeypatch):
    from research import paper_numbers as paper
    from spec import formats

    result = paper.lines(ROOT / "vectors/result_row.jsonl")[0]["out"]
    folder = tmp_path / "rounds/testnet/3"
    folder.mkdir(parents=True)
    (tmp_path / "networks.toml").write_bytes((ROOT / "networks.toml").read_bytes())
    monkeypatch.setattr(paper, "ROOT", tmp_path)
    row = {k: result[k] for k in ("round", "domain", "entry", "index", "fuel_pack", "fuel_unpack", "v")}
    row.update(machine="test", pack_ms=5, unpack_ms=2, pack_peak_bytes=10, unpack_peak_bytes=None)
    results = formats.dump("results", [result])
    measured = formats.dump("measured", [row])
    h = "ab" * 32
    meta = {
        "corrects": None,
        "cutoff_block": 1,
        "cutoff_hash": h,
        "files": {"results.json": formats.digest("results", results)},
        "netuid": 772,
        "network": "testnet",
        "own": formats.digest("measured", measured),
        "plan_block": 3,
        "previous": None,
        "previous_chain": None,
        "reason": None,
        "round": 3,
        "rules": h,
        "runner": h,
        "selection_block": 2,
        "selection_hash": h,
        "spec": h,
        "state": "published",
        "v": 1,
        "wasmtime": "48.0.12",
    }
    (folder / "round.json").write_bytes(formats.dump("round", meta))
    (folder / "results.json").write_bytes(results)
    (folder / "measured.json").write_bytes(measured)
    bill = {
        "role": "miner",
        "entries": 5,
        "domain": "native",
        "cpu_ms": 6,
        "download_bytes": 7,
        "disk_bytes": 8,
        "usd": 0.5,
    }
    (folder / "accounting.json").write_text(json.dumps([bill]))
    tables = {"E1": {}, "E7": {}, "E9": {}}
    paper.live(tables)
    assert tables["E1"]["Published results 3"] == [result]
    assert tables["E7"]["Published rounds"][0]["results"] == meta["files"]["results.json"]
    stats = tables["E9"]["Published measurements"][0]
    assert stats["fuel_pack"] == int(result["fuel_pack"]) and stats["unpack_peak_bytes"] is None
    assert tables["E9"]["Operator reports, unaudited"] == [dict(round=3, **bill)]
    later = folder.with_name("10")
    later.mkdir()
    (later / "round.json").write_bytes(formats.dump("round", meta | {"round": 10}))
    for name in ("results.json", "measured.json", "accounting.json"):
        (later / name).write_bytes((folder / name).read_bytes())
    tables = {"E1": {}, "E7": {}, "E9": {}}
    paper.live(tables)
    assert list(tables["E1"]) == ["Published results 3", "Published results 10"]
    for section in [*tables["E7"].values(), *tables["E9"].values()]:
        assert [r["round"] for r in section] == [3, 10]
    (folder / "measured.json").write_bytes(measured + b" ")
    with pytest.raises(ValueError, match="hash mismatch"):
        paper.live(tables)
