"""The whitepaper in paper/: its numbers, its criteria, its references and its file."""

import ast
import csv
import json
import math
import re
import shutil
import subprocess
import sys
import tomllib

import pytest
from pypdf import PdfReader

from paper import build
from research.paper_numbers import analyse, weights
from spec.params import RULES
from tests.test_claims import NUMBERS, typed
from tests.test_english import content, problems
from tests.test_links import ROOT

SOURCES = sorted((ROOT / "paper").glob("text/*.typ"))
TEXT = {path.name: path.read_text() for path in SOURCES}
ALL = "\n".join(TEXT.values())
REFERENCES = json.loads((ROOT / "paper/references.json").read_text())
CRITERIA = tomllib.loads((ROOT / "paper/criteria.toml").read_text())["criterion"]


def printed() -> str:
    """What a reader sees, without line breaks and page numbers."""
    pages = [page.extract_text() for page in PdfReader(build.PDF).pages]
    return " ".join(" ".join(re.sub(rf"\n{number}\s*$", "", page) for number, page in enumerate(pages, 1)).split())


def test_numbers_come_from_the_files_they_name():
    assert build.NUMBERS.read_text() == build.written(build.numbers()), "run paper/build.py and read what changed"


def test_no_number_is_typed():
    assert {name: found for name, text in TEXT.items() if (found := typed(text))} == {}
    assert typed('#n("p.cap_ppm") of 24 tasks, $2 x + 31$, SHA-256, in E4') == ["24", "31"]


def test_every_number_is_used_and_exists():
    used = set(re.findall(r'\bn\("([^"]+)"\)', ALL + build.SOURCE.read_text()))
    assert used <= NUMBERS["values"].keys()
    left = {key for key in NUMBERS["values"].keys() - used if not key.startswith(("p.", "due."))}
    assert left == set(), "remove them from paper/build.py"


def test_appendix_a_has_every_constant():
    rules = tomllib.loads(RULES.read_text())["param"]
    printed = {name: (value, testnet, status) for name, value, testnet, status in NUMBERS["tables"]["constants"]}
    assert printed.keys() == rules.keys()
    for name, entry in rules.items():
        value = entry.get("mainnet", entry.get("value"))
        assert printed[name] == (json.dumps(value), json.dumps(entry.get("testnet", value)), entry["status"])


def test_the_criteria_are_complete():
    assert [row["number"] for row in CRITERIA] == list(range(1, 16))
    for row in CRITERIA:
        assert row["state"] in ("met", "waits", "open")
        assert row["proof"]
        assert ("who" in row) == (row["state"] != "met")
        if row["state"] == "open":
            assert "after" in row, "the team's own work has a day"


def test_a_claim_without_proof_is_never_called_proven():
    waiting = {c["id"] for c in tomllib.loads((ROOT / "claims.toml").read_text())["claim"] if "not_yet" in c}
    for _, state, gap, name in NUMBERS["tables"]["progress"]:
        assert state.startswith("not proven") == (name in waiting)
        assert bool(gap) == (state == "proven"), "a proof is printed with its limit"


def test_the_bound_on_false_records_names_the_noise_that_breaks_it():
    for name in ("abstract.typ", "introduction.typ", "record.typ", "limits.typ"):
        assert '#n("stress")' in TEXT[name], name


def test_references_are_cited_and_exist():
    labels = set(re.findall(r"<([\w-]+)>", ALL))
    cited = set(re.findall(r"@([\w-]+)", ALL))
    assert cited - labels == REFERENCES.keys()
    assert 30 <= len(REFERENCES) <= 50
    assert labels - cited == {"prop-slicing", "prop-wallets", "prop-steering", "thm-false", "tab-contributions"} | {
        label for label in labels - cited if label.startswith(("sec-", "tab-", "fig-", "alg-"))
    }
    for name, entry in REFERENCES.items():
        assert entry["title"], name
        assert entry["author"], name
        url = entry.get("url", "")
        address = url["value"] if isinstance(url, dict) else url  # with the day on which a lost page was read
        assert address.startswith("https://") or entry["serial-number"]["doi"], name


def test_every_file_and_test_that_is_named_exists():
    names = set(re.findall(r"`([^`\s]+)`", ALL)) | {row[2] for row in NUMBERS["tables"]["artifacts"]}
    paths = {name for name in names if "/" in name or name.endswith((".toml", ".py", ".md"))}
    commands = (ROOT / "docs/validate/recompute.md").read_text()
    paths |= set(re.findall(r"[\w/-]+\.py", commands))
    assert {path for path in paths if not (ROOT / path).exists()} == set()
    code = [ast.parse(path.read_text()) for path in (ROOT / "tests").glob("test_*.py")]
    tests = {node.name for tree in code for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
    named = {name for name in names if name.startswith("test_")}
    assert named
    assert named <= tests
    for _, command, _, _ in NUMBERS["tables"]["artifacts"]:
        assert (ROOT / command.split()[1]).exists()


def test_the_pdf_is_english_and_finished():
    assert problems(ROOT, build.PDF) == []
    text = " ".join(content(build.PDF).split())
    assert NUMBERS["values"]["award"].split(". ")[1] in text
    body = text.split("We set these criteria")[0]  # the list itself quotes one of the words
    assert body != text
    for word in ("to follow", "TODO", "TBD", "lorem"):
        assert word not in body
    limits = text.split("Not proven yet")[1].split("Contests on Bittensor")[0]
    assert len(limits.split()) >= 600  # criterion 14: a page of this layout holds about 550 words


def raw(name: str):
    """A file of research/, read without paper/build.py and research/paper_numbers.py."""
    text = (ROOT / "research" / name).read_text()
    return [json.loads(line) for line in text.splitlines()] if name.endswith("l") else json.loads(text)


def at_most(passes: int, runs: int) -> float:
    """The rate at which so few passes, or fewer, have a chance of 5%: the upper end of the one-sided interval."""
    low, high = 0.0, 1.0
    for _ in range(50):
        rate = (low + high) / 2
        chance = sum(math.comb(runs, k) * rate**k * (1 - rate) ** (runs - k) for k in range(passes + 1))
        low, high = (rate, high) if chance > 0.05 else (low, rate)
    return high


def test_the_printed_table_of_sizes_is_what_the_raw_sizes_say():
    """Wins, totals and gains per kind, against the row that a reader sees under its heading."""
    general, ours = (
        {"zstd_patch", "xdelta3", "bsdiff", "hdiff"},
        {
            "Debian packages": ("deb", {"g1", "g2", "g3"}, 27, 8),
            "Browsers and native apps": ("native", {"g1", "g2", "g3"}, 39, 11),
            "Python wheels with native code": ("wheelnat", {"g1", "g2", "g3"}, 43, 12),
            "Container layers": ("container", {"g1", "g2", "g3"}, 31, 5),
            "Android apps": ("apk", {"dex_aware"}, 32, 11),
            "Fine-tuned AI models": ("ai_finetune", {"xor2", "ulp2", "xor4", "ulp4"}, 28, 13),
            "Steps of a training run": ("ai_step", {"xor2", "ulp2", "xor4", "ulp4"}, 15, 14),
            "Scientific arrays of numbers": ("scifloat", {"xor2", "ulp2", "xor4", "ulp4"}, 4, 6),
        },
    )
    text, rows = printed(), raw("domain-study/results/sizes.jsonl")
    assert "Kind Shipped Best patch Part of shipped Gain Our method won" in text
    for name, (kind, methods, gain, won) in ours.items():
        pairs = [row for row in rows if row["kind"] == kind]
        parts = [
            min((row["size"][m] for m in methods & row["size"].keys()), default=math.inf)
            / min(row["size"][m] for m in general & row["size"].keys())
            for row in pairs
        ]
        assert sum(part < 1 for part in parts) == won
        assert round(100 * (1 - math.prod(min(1, part) for part in parts) ** (1 / len(parts)))) == gain
        shipped = sum(row["shipped"] for row in pairs)
        assert re.search(rf"{name} {shipped:,} [\d,]+ [\d.]+% {gain}% {won} of {len(pairs)}\b", text), name


def test_one_program_has_the_gain_that_the_raw_sizes_say():
    text = printed()
    sizes = {row["family"]: row for row in raw("domain-study/results/sizes.jsonl")}
    tools = {"zstd_patch", "xdelta3", "bsdiff", "hdiff"}
    best = {name: min(row["size"][tool] for tool in tools & row["size"].keys()) for name, row in sizes.items()}

    def gain(patches: dict[str, int]) -> str:
        parts = [math.log(size / best[name]) for name, size in patches.items()]
        return f"{100 * abs(1 - math.exp(sum(parts) / len(parts))):.1f}%"

    kinds = {name: row["kind"] for name, row in sizes.items()}
    native = {row["family"]: row["pack"]["output"]["size"] for row in raw("wasm-cost/native/server.jsonl")}
    native = {
        name: size for name, size in native.items() if kinds.get(name) in ("deb", "native", "wheelnat", "container")
    }
    unpacker = raw("wasm-cost/native/server.jsonl")[0]["module_sizes"]["unpack"]["zstd19"]
    cost = {name: size + math.ceil(unpacker / 100) for name, size in native.items()}
    deb = [{name: size for name, size in part.items() if kinds[name] == "deb"} for part in (native, cost)]
    said = f"needed {gain(native)} less than the best general tool of each pair"
    assert f"On {len(native)} recorded pairs of native software, all for arm64, our start line {said}" in text
    assert f"or {gain(cost)} less with its unpacker counted" in text
    assert f"For the Debian packages among them it is {gain(deb[0])} and {gain(deb[1])}." in text
    rows = {row["pair"]: row["patch"] for row in raw("wasm-cost/weights/weights.json")["pairs"]}
    tuned, steps = [
        gain({name: size for name, size in rows.items() if kinds.get(name) == kind})
        for kind in ("ai_finetune", "ai_step")
    ]
    assert f"needed {tuned} less on fine-tuned models and {steps} less on steps of a training run" in text
    g2 = {name: row["size"]["g2"] for name, row in sizes.items() if name in native and "g2" in row["size"]}
    lost = gain({name: size for name, size in g2.items() if kinds[name] == "deb"})
    assert f"needed {gain(g2)} less on {len(g2)} of the {len(native)} pairs" in text
    assert f"for Debian packages it needed {lost} more" in text
    apps = [row for row in raw("wasm-cost/android/mac.jsonl") if row["family"] in kinds]
    charge = math.ceil(apps[0]["module_sizes"]["unpack"]["zstd19"] / 100)
    patches = {row["family"]: row["pack"]["output"]["size"] for row in apps}
    charged = gain({name: size + charge for name, size in patches.items()})
    said = f"needed {gain(patches)} less on the {len(apps)} pairs of apps, or {charged} less with its unpacker counted"
    assert said in text
    fresh = [row for row in raw("wasm-cost/android/baselines.jsonl") if row["kind"] == "fresh"]
    best = {
        row["family"]: min(row["patch_bytes"][tool] for tool in ("zstd_patch", "bsdiff", "hdiffz")) for row in fresh
    }
    patches = {row["family"]: row["patch_bytes"]["android_start"] for row in fresh}
    charged = {name: size + charge for name, size in patches.items()}
    lost = sum(charged[name] >= best[name] for name in best)
    assert f"on {len(fresh)} of them it needed {gain(patches)} less than the best of Zstandard, bsdiff" in text
    assert f"or {gain(charged)} less with its unpacker, and it lost {lost}." in text
    assert "had no decoder in the study, so its figure in the table is an estimate of size" in text


def test_the_headline_figures_are_what_the_raw_files_say():
    """Each figure is worked out here from the raw file and looked up in the sentence that names it."""
    text, cells = printed(), raw("record-rule/power.json")
    jail = raw("round/jail.json")
    assert f" at all {jail['probe_reports']} starts of one replay" in text
    assert f"{jail['jailed_scores']} scores with codecs that the team had reviewed" in text
    chance = [cell for cell in cells["cells"] if cell["gain"] == 0]
    upper = max(at_most(cell["passes"], cells["seasons"]) for cell in chance if cell["shared"] <= 0.03)
    assert f"The largest upper bound is {upper:.2%}." in text
    one = next(c for c in chance if (c["domain"], c["shared"], c["entries"]) == ("native", 0.3, 1))
    assert f"even one entry gets one in {one['passes'] / cells['seasons']:.1%}." in text

    want = {"kind": "follower", "option": "g", "domain": "native", "shared": 0.03}
    follow = [cell for cell in raw("reward-rules/x2.json")["cells"] if want.items() <= cell.items()]
    share = {(c["extra"], c["when"], c["gain"]): c["follower"] / (c["follower"] + c["leader"]) for c in follow}
    assert f"who commits in the same round takes {share['1%', 'same round', 0.05]:.0%} of the pay" in text
    behind = [
        cell["follower"] / (cell["follower"] + cell["leader"])
        for cell in raw("reward-rules/x2.json")["cells"]
        if (want | {"domain": cell["domain"], "extra": "2%", "when": "+1", "gain": 0.05}).items() <= cell.items()
    ]
    said = f"two percent more behind a leader with five: {min(behind):.0%} to {max(behind):.0%};"
    assert len(behind) == 3 and said in text
    for extra in ("1%", "2%"):
        row = " ".join(f"{share[extra, '+1', gain]:.1%}" for gain in (0.03, 0.05, 0.08, 0.15))
        assert f"Native software {extra} 3% {row}".replace(".0%", "%") in text

    again = [
        row["ratio"] for row in raw("record-rule/anchor_gate.json")["pipelined_exact"] if row["option"] == "b-gate"
    ]
    assert f"the exact case pays {min(again):.2f} to {max(again):.2f} times" in text

    decodes = {}
    for file in (ROOT / "research/runner/results/fuel").glob("*/*.csv"):
        if file.name.startswith(("48", "codecs-")):
            lines = (line for line in file.read_text().splitlines() if not line.startswith("#"))
            done = sum(job["code"] == "ok" and job["job"].endswith("_unpack") for job in csv.DictReader(lines))
            decodes[file.parent.name] = decodes.get(file.parent.name, 0) + done
    assert len(decodes) == 3
    assert f"The smallest target has {min(decodes.values())} so far, so this bar is not met." in text

    _, _, _, scenarios, _ = weights.choose(analyse.read(), analyse.market(), 1)
    assert "Domain Base weight Low tenth Median High tenth Spread of a task" in text
    for domain, name in (
        ("native", "Native software 35%"),
        ("android", "Android apps 40%"),
        ("weights", "AI weights 25%"),
    ):
        ranks = sorted(scenarios["as stated"][domain])
        low, median, high = (ranks[round(part * (len(ranks) - 1))] for part in (0.1, 0.5, 0.9))
        assert f"{name} {low:.0%} {median:.0%} {high:.0%} " in text


def test_what_speaks_against_us_stands_in_the_pdf():
    text = printed()
    for words in (
        "There are four exceptions, and each has a size.",
        "It is not a saving of total bytes",
        "We have none for Android apps and AI weights",
        "for Debian packages a method of ours won only half of the pairs",
        "The gap to them is unknown, and it may be smaller than the table suggests.",
        "No option of experiment X2 passed the criterion that we had written before the run.",
        "no outsider has attacked it",
        "The proofs in Appendix C were written and tested by the team. Nobody else has checked them.",
    ):
        assert words in text, words
    met = [row["number"] for row in CRITERIA if row["state"] == "met"]
    assert met == [1, 3, 5, 14, 15], "read the proof of a criterion before you call it met here"


@pytest.mark.skipif(shutil.which("typst") is None, reason="not checked: Typst comes with `mise exec --`")
def test_the_pdf_is_what_the_sources_build(tmp_path):
    version = subprocess.check_output(["typst", "--version"], text=True).split()[1]
    pinned = tomllib.loads((ROOT / "mise.toml").read_text())["tools"]["typst"]
    if version != pinned:
        pytest.skip(f"not checked: this Typst is {version} and mise.toml has {pinned}")
    build.typeset(tmp_path / "again.pdf")
    assert (tmp_path / "again.pdf").read_bytes() == build.PDF.read_bytes(), "run paper/build.py"


def test_the_command_writes_the_numbers(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "NUMBERS", tmp_path / "numbers.json")
    monkeypatch.setattr(sys, "argv", ["build.py", "--numbers"])
    build.main()
    assert build.NUMBERS.read_text() == (ROOT / "paper/numbers.json").read_text()
