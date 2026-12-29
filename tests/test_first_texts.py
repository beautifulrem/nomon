"""Acceptance tests for the first ten documentation pages and SEC-10 special-rights table (WP-28)."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

import pytest

from nomon.bundle import bundle
from nomon.job import File, find_runner, run_job, run_task
from spec.cost import charged_cost, result_row, unpacker_share
from spec.formats import tree
from spec.limits import job_limits
from spec.params import load as load_params
from spec.records import ONE, Evidence, capped_saving, goal, threshold
from spec.rewards import credit, shares
from tests.test_bundle import HOTKEY

ROOT = Path(__file__).resolve().parent.parent
RUNNER_BIN = ROOT / "runner/target/release/nomon-runner"
WEIGHTS_PACK = ROOT / "codecs/target/wasm32-unknown-unknown/release/weights-pack.wasm"
WEIGHTS_UNPACK = ROOT / "codecs/target/wasm32-unknown-unknown/release/weights-unpack.wasm"

TEN_PAGES = [
    "docs/index.md",
    "docs/status.md",
    "docs/quickstart.md",
    "docs/concepts/round.md",
    "docs/concepts/scoring.md",
    "docs/concepts/emission.md",
    "website/src/try.html",
    "docs/concepts/roles.md",
    "docs/networks.md",
    "docs/governance.md",
]

SEC10_RIGHTS = ("chain owner", "proxy", "merge", "release", "domain", "data host")


def _markdown_table(text: str, heading: str) -> list[dict[str, str]]:
    section = text.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]
    lines = [line for line in section.splitlines() if line.startswith("|")]
    head, _, *rows = ([cell.strip() for cell in line.strip("|").split("|")] for line in lines)
    return [dict(zip(head, row, strict=True)) for row in rows]


def test_special_rights_table_lists_all_sec10_rights():
    gov = (ROOT / "docs/governance.md").read_text()
    assert gov.splitlines()[4].startswith("During the public trial phase, the maintainers decide")
    rows = _markdown_table(gov, "Special rights")
    assert len(rows) >= 9
    required_cols = {"Right", "Holder", "Holders", "Scope and limit", "When it ends", "How its use becomes visible"}
    assert required_cols <= rows[0].keys()

    names = [r["Right"].lower() for r in rows]
    for needed in SEC10_RIGHTS:
        assert any(needed in name for name in names), f"missing SEC-10 right: {needed}"

    for row in rows:
        assert all(row[col].strip() for col in required_cols), f"empty cell in {row}"
        assert re.fullmatch(r"\d+", row["Holders"]), f"non-numeric holder count in {row}"

    networks = tomllib.loads((ROOT / "networks.toml").read_text())
    owner_row = next(r for r in rows if "chain owner" in r["Right"].lower())
    assert owner_row["Holders"] == "1"
    assert networks["testnet"]["owner"] in gov
    assert networks["testnet"]["validators"][0]["hotkey"] in gov

    proxy_row = next(r for r in rows if r["Right"].lower() == "proxy")
    assert proxy_row["Holders"] == "0"

    # Cross-check against internal launch runbook when present in the private repository.
    launch = ROOT / "docs/launch.md"
    if launch.is_file():
        launch_rows = _markdown_table(launch.read_text(), "Special rights")
        for lrow in launch_rows:
            title = lrow["Right"].split(":")[0].strip().lower()
            if title == "owner key":
                title = "chain owner key"
            elif title == "release signing":
                title = "release"
            assert any(title in name for name in names), f"docs/launch.md right missing in H1: {lrow['Right']}"

    public_toml = ROOT / "deploy" / "public.toml"
    if public_toml.is_file():
        exported = tomllib.loads(public_toml.read_text())["files"]
        assert "docs/governance.md" in exported


def test_all_ten_pages_exist_and_are_exported():
    for rel in TEN_PAGES:
        path = ROOT / rel
        assert path.is_file(), f"missing page: {rel}"
        assert path.stat().st_size > 100, f"empty page: {rel}"

    public_toml = ROOT / "deploy" / "public.toml"
    if public_toml.is_file():
        exported = set(tomllib.loads(public_toml.read_text())["files"])
        for rel in (*TEN_PAGES, "docs/comprehension-check.md", "tests/test_first_texts.py"):
            folder_match = any(e.endswith("/") and rel.startswith(e) for e in exported)
            assert rel in exported or folder_match, f"not exported in the public manifest: {rel}"


def test_c4_hand_computed_example_matches_spec():
    text = (ROOT / "docs/concepts/scoring.md").read_text()
    p = load_params("testnet")

    share = unpacker_share(3_822, p)
    assert share == 39
    c1 = charged_cost(94_961, share)
    c2 = charged_cost(69_961, share)
    assert (c1, c2) == (95_000, 70_000)
    s1 = capped_saving(100_000, c1, p["cap_ppm"])
    s2 = capped_saving(100_000, c2, p["cap_ppm"])
    assert (s1, s2) == (50_000, 250_000)

    ev = Evidence.new(p)
    ev.add(s1)
    w1_b1, w1_b2, w1_mean = ev.wealth[(10_000, 1)], ev.wealth[(10_000, 2)], ev.present(10_000)
    ev.add(s2)
    w2_b1, w2_b2, w2_mean = ev.wealth[(10_000, 1)], ev.wealth[(10_000, 2)], ev.present(10_000)

    for value in (ONE, w1_b1, w1_b2, w1_mean, w2_b1, w2_b2, w2_mean):
        assert f"`{value:,}`" in text, f"missing exact integer {value:,} in C4"

    assert threshold(p) == 2_560
    assert goal(p, 1) == 5_120
    assert "threshold(p) = 2,560" in text
    assert "5,120 * 2^64" in text

    gain_credit = credit(50_000)
    assert gain_credit == 51_293
    line = [{"hotkey": "a", "gains": [[0, gain_credit, p["decay_ppb"]]]}]
    sh0, vac0 = shares(line, 0, p)
    sh30, vac30 = shares(line, 30, p)
    assert (sh0["a"], vac0) == (532_930, 467_070)
    assert (sh30["a"], vac30) == (276_464, 723_536)
    sh0_ns, _ = shares(line, 0, {**p, "standing_ppm": 0})
    sh30_ns, _ = shares(line, 30, {**p, "standing_ppm": 0})
    assert (sh0_ns["a"], sh30_ns["a"]) == (512_930, 256_464)
    for num in (51_293, 532_930, 467_070, 276_464, 723_536, 512_930, 256_464):
        assert f"{num:,}" in text, f"missing reward figure {num:,} in C4"


def test_c8_emission_header_and_epoch_match_x14():
    text = (ROOT / "docs/concepts/emission.md").read_text()
    disclaimer = text.splitlines()[4]
    assert "no promise of income" in disclaimer.lower()
    assert "runtime version 602" in disclaimer.lower()
    assert "360,000,000,000" in text
    assert "25,191,983,267" in text
    assert "132,841,867,759" in text or "147,600,824,040" in text


def test_c9_role_table_is_4x7():
    text = (ROOT / "docs/concepts/roles.md").read_text()
    rows = _markdown_table(text, "Roles")
    assert len(rows) == 7
    assert list(rows[0].keys()) == ["Dimension", "Miner", "Validator", "Staker", "Owner"]
    dims = [r["Dimension"].strip("*").lower() for r in rows]
    assert dims == ["purpose", "duties", "keys", "limits", "money and losses", "how to check", "how to leave"]
    for row in rows:
        assert all(v.strip() for v in row.values()), f"empty cell in C9: {row}"


def test_comprehension_check_sheet_is_ready():
    text = (ROOT / "docs/comprehension-check.md").read_text()
    assert "1. What does a participant submit to Nomon?" in text
    assert "2. How is a submission judged?" in text
    assert "3. What is proven today, and what is not?" in text
    assert "Scoring rubric" not in text
    rows = _markdown_table(text, "Recording template")
    assert len(rows) == 5
    # The reader gets the questions after reading, so the home page does not lead to them.
    assert "comprehension-check" not in (ROOT / "docs/index.md").read_text()


def test_the_questioner_has_a_row_for_every_jury_question():
    text = (ROOT / "docs/comprehension-check.md").read_text()
    asked = [row["Question"] for row in _markdown_table(text, "Check 2: one questioner, about an hour")]
    assert asked == re.findall(r"^## (Q\d+) ", (ROOT / "docs/jury.md").read_text(), re.MULTILINE)


def test_the_debian_packages_match_their_recorded_hashes():
    records = ROOT / "tests/recorded"
    rows = _markdown_table((records / "README.md").read_text(), "Debian updates for the quickstart")
    assert len(rows) == 6
    for row in rows:
        path = records / "debian" / Path(row["Path"].strip("`")).name
        assert path.stat().st_size == int(row["Bytes"].replace(",", ""))
        assert hashlib.sha256(path.read_bytes()).hexdigest() == row["SHA-256"].strip("`")


def _sample_scores(checkout, commands):
    result = subprocess.run(
        ["bash", "-ec", commands],
        cwd=checkout,
        env=os.environ | {"UV_OFFLINE": "1"},
        check=True,
        capture_output=True,
        text=True,
        timeout=180,
    )
    output = result.stdout[result.stdout.index("cost    ") :]
    assert output.count("cost    ") == 3
    if sys.platform == "linux":
        assert output.count("jail    bubblewrap under systemd, probe refused every attempt") == 3
    else:
        assert output.count("jail    none: only the runner keeps the codec from files, network and clock") == 3
    return output


@pytest.mark.skipif(
    not (RUNNER_BIN.is_file() and WEIGHTS_PACK.is_file() and WEIGHTS_UNPACK.is_file()),
    reason="not checked: release runner or weights Wasm modules not built",
)
def test_s3_quickstart_commands_run(monkeypatch):
    monkeypatch.setenv("NOMON_RUNNER", str(RUNNER_BIN))
    pack_bytes = WEIGHTS_PACK.read_bytes()
    unpack_bytes = WEIGHTS_UNPACK.read_bytes()
    sha_file = ROOT / "codecs/start/weights/MODULES.sha256"
    expected_hashes = {name: h for h, name in (line.split() for line in sha_file.read_text().splitlines())}
    assert hashlib.sha256(pack_bytes).hexdigest() == expected_hashes["pack.wasm"]
    assert hashlib.sha256(unpack_bytes).hexdigest() == expected_hashes["unpack.wasm"]

    old_deb = ROOT / "tests/recorded/debian/sniproxy_0.7.0-2_arm64.deb"
    new_deb = ROOT / "tests/recorded/debian/sniproxy_0.7.0-4_arm64.deb"
    with tempfile.TemporaryDirectory() as td:
        checkout = Path(td) / "sample"
        subprocess.run(["git", "clone", "--quiet", "--shared", ROOT, checkout], check=True)
        guide = (ROOT / "docs/quickstart.md").read_text().split("## 3. ", 1)[1]
        commands = guide.split("```sh\n", 1)[1].split("```", 1)[0]
        expected = guide.split("```text\n", 1)[1].split("```", 1)[0]
        actual = _sample_scores(checkout, commands)

        def stable(text):
            return re.sub(r"\d+\.\d+ s,|^jail .*$", "", text, flags=re.MULTILINE)

        assert stable(actual) == stable(expected)
        source = checkout / "codecs/template/src/lib.rs"
        before = source.read_text()
        after = before.replace("const BLOCK: usize = 16;", "const BLOCK: usize = 32;")
        assert after != before
        source.write_text(after)
        changed = _sample_scores(checkout, commands)
        assert stable(changed) != stable(actual)
        assert re.findall(r"^result .*$", changed, re.MULTILINE) == re.findall(r"^result .*$", actual, re.MULTILINE)

        weights = bundle(checkout / "codecs/start/weights", "w", HOTKEY, dirty=True)
        res = subprocess.run(
            ["uv", "run", "--locked", "nomon", "score", str(weights), str(old_deb), str(new_deb)],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        assert "cost    152,661 bytes: 152,622 of the patch, 39 for the unpacker" in res.stdout
        assert "19c717dc766119a2f5b1e035aefa807674340721d4431b17639a22ac560d86a3" in res.stdout

        # Confirm flipping one byte of a coded patch yields X_HASH and cost=None.
        t = Path(td) / "flip"
        t.mkdir()
        p = load_params("testnet")

        def mk(path: Path, data: bytes) -> File:
            path.write_bytes(data)
            return File(path, len(data), hashlib.sha256(data).hexdigest())

        old_f = mk(t / "old", tree({"bf16": bytes(4000)}))
        new_f = mk(t / "new", tree({"bf16": bytes(3990) + b"0123456789"}))
        modules = {
            "pack.wasm": mk(t / "pack.wasm", pack_bytes),
            "unpack.wasm": mk(t / "unpack.wasm", unpack_bytes),
        }
        runner = find_runner()
        first, _ = run_task(runner, modules, old_f, new_f, t / "work", p, without_jail=True)
        patch = bytearray((t / "work/pack/out/out").read_bytes())
        patch[-1] ^= 1
        pf = mk(t / "bad.patch", bytes(patch))
        bad = run_job(
            runner,
            "unpack",
            {"unpack.wasm": modules["unpack.wasm"], "old": old_f, "patch": pf},
            job_limits("unpack", old_f.size, new_f.size, p),
            t / "bad",
            expect=new_f.sha256,
            without_jail=True,
        )
        place = {"domain": "weights", "entry": "", "index": 0, "role": "start", "round": 0}
        judged = result_row(place, new_f.sha256, unpacker_share(3_822, p), first, bad, p)
        assert judged["code"] == "X_HASH" and judged["cost"] is None


@pytest.mark.skipif(shutil.which("node") is None, reason="not checked: node not installed")
def test_p4_try_page_wasm_and_flip_rejection():
    wasm_path = ROOT / "website/src/weights-unpack.wasm"
    data_path = ROOT / "website/src/try-data.json"
    html_src = (ROOT / "website/src/try.html").read_text()
    data = json.loads(data_path.read_text())

    wasm_sha = hashlib.sha256(wasm_path.read_bytes()).hexdigest()
    assert wasm_sha == data["unpack_wasm_sha256"]
    sha_file = ROOT / "codecs/start/weights/MODULES.sha256"
    expected = {name: h for h, name in (line.split() for line in sha_file.read_text().splitlines())}
    assert wasm_sha == expected["unpack.wasm"]

    assert "not" in html_src and "validator's sandbox" in html_src
    assert "document.cookie" not in (ROOT / "website/src/try.js").read_text()
    assert "http://" not in html_src and "https://" not in html_src
    assert 'type="number"' in html_src and "<button" in html_src
    assert 'value="324"' in html_src

    dist_try = ROOT / "website/dist/try.html"
    if dist_try.is_file():
        assert dist_try.stat().st_size <= 300_000
        dist_text = dist_try.read_text()
        assert "https://" not in dist_text and "http://" not in dist_text
        assert "document.cookie" not in dist_text
        assert all(marker not in dist_text for marker in ("/*css*/", "/*js*/", "/*data*/"))
        assert data["patch_b64"] in dist_text
        assert data["old_tree_b64"] in dist_text

    script = (
        'import fs from "node:fs";'
        'import { runUnpack, fromBase64, flipPatchByte, sha256Hex } from "./website/src/try.js";'
        'const data = JSON.parse(fs.readFileSync("website/src/try-data.json", "utf8"));'
        'const wasm = fs.readFileSync("website/src/weights-unpack.wasm");'
        "const oldB = fromBase64(data.old_tree_b64);"
        "const patch = fromBase64(data.patch_b64);"
        "if (sha256Hex(oldB) !== data.old_tree_sha256 || sha256Hex(patch) !== data.patch_sha256) process.exit(9);"
        "const ok = await runUnpack(wasm, oldB, patch);"
        "if (!ok.ok || ok.sha256 !== data.new_tree_sha256) process.exit(10);"
        "const badHash = await runUnpack(wasm, oldB, flipPatchByte(patch, 324));"
        "if (!badHash.ok || badHash.sha256 === data.new_tree_sha256) process.exit(11);"
        "const badTrap = await runUnpack(wasm, oldB, flipPatchByte(patch, 10));"
        "if (badTrap.ok) process.exit(12);"
        "const badHead = await runUnpack(wasm, oldB, flipPatchByte(patch, 0));"
        "if (!badHead.ok || badHead.sha256 === data.new_tree_sha256) process.exit(13);"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script], check=False, cwd=ROOT, capture_output=True, text=True
    )
    assert proc.returncode == 0, f"node rc={proc.returncode}: {proc.stderr}"
