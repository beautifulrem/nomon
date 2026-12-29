"""The calculators and the check of a round, as the site runs them: checker/ as WebAssembly, asked by JavaScript.

WEB-07: a round that follows from its results matches, and a changed file, row or weight is found.
USE-07: the calculators give the answers of spec/, and the program in the page gives those of vectors/.
"""

import json
import re
import subprocess

import pytest
from bittensor.sp_core import Keypair

from spec import formats, params, records, rewards, steering, weights
from tests.test_site import NODE, ROOT, SITE
from tests.world import World
from vectors.browser import data
from vectors.cases import replay

RULES, P = formats.rules_hash(), params.load("testnet")
OWNER = "5GpkdRLsRv1EB9MsfJGaRaDDFyHypC3YUNjtmBW7fZsNaAAS"
RECOMPUTED = ["Evidence", "Records", "State of the contest", "Weights, as planned"]
CHAIN = "Weights, on the chain"
pytestmark = NODE

HEAD = """
import fs from "node:fs";
(0, eval)(fs.readFileSync("dist/checker.js", "utf8"));
const { ask, data } = globalThis.NOMON;
const given = JSON.parse(fs.readFileSync(0, "utf8"));
"""


def run(script: str, given):
    done = subprocess.run(
        ["node", "--input-type=module", "-e", HEAD + script],
        check=False,
        cwd=SITE,
        input=json.dumps(given),
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


def test_the_program_in_the_page_gives_the_published_answers():
    files = sorted((ROOT / "vectors").glob("*.jsonl"))
    cases = [json.loads(line) for file in files for line in file.read_text().splitlines()]
    answers = run("console.log(JSON.stringify(await ask(given.map((c) => [c.fn, c.in]))));", cases)
    assert len(answers) > 400
    expected = [{key: case[key] for key in ("out", "error") if key in case} for case in cases]
    assert [case["id"] for case, want, got in zip(cases, expected, answers, strict=True) if want != got] == []


def paid_by_the_rules(domain: str, gain: int, others: int) -> list[int]:
    line = [{"hotkey": None, "gains": []}]
    if others:
        line.append({"hotkey": "others", "gains": [(0, rewards.credit(others), P["decay_ppb"])]})
    line.append({"hotkey": "you", "gains": [(0, rewards.credit(gain), P["decay_ppb"])]})
    book = [{"credit_ppm": rewards.credit(gain), "domain": domain, "kind": "record", "round": 0}]
    return [rewards.domain_shares(line, book, domain, day, True, P)[0]["you"] for day in range(30)]


@pytest.mark.parametrize(("domain", "gain", "others"), [("native", 50_000, 0), ("weights", 250_000, 30_000)])
def test_the_calculator_for_miners_gives_what_the_rules_pay(domain, gain, others):
    paid = run(
        'import { miner } from "./src/calculate.js";'
        "console.log(JSON.stringify(await miner(ask, given.params, given)));",
        {"domain": domain, "gain": gain, "others": others, "params": P, "pool": 1_000_000},
    )
    assert [round(day) for day in paid] == paid_by_the_rules(domain, gain, others)


def claimed(part: int) -> list[dict[str, int]]:
    """Six seasons in which only this part of the stake states a preference, for native software."""
    stakes, preferences = {"you": part, "others": 1_000_000 - part}, {"you": {"native": 1_000_000}}
    support = steering.support(stakes, preferences, list(formats.DOMAINS))
    want, previous = [], {}
    for _ in range(6):
        previous = steering.steer(support, previous, P)
        want.append(previous)
    return want


def test_the_calculator_for_stakers_gives_what_the_rules_claim():
    claims = run(
        'import { staker } from "./src/calculate.js"; console.log(JSON.stringify(await staker(ask, given)));',
        {"domain": "native", "part": 200_000, "seasons": 6},
    )
    assert claims == claimed(200_000)


# A built page as a visitor uses it. checker.js is loaded already, so its script tag only has to say so.
PAGE = """
import { JSDOM } from "jsdom";
const { window } = new JSDOM(fs.readFileSync(`dist/${given.page}`, "utf8"), {
  runScripts: "dangerously", beforeParse: (window) => { window.NOMON = globalThis.NOMON; },
});
const { document } = window, find = (id) => document.querySelector(id);
new window.MutationObserver((changes) => {
  for (const { addedNodes } of changes) for (const node of addedNodes) if (node.src) node.onload();
}).observe(document.head, { childList: true });
const settled = async (said) => {
  while (/^(Fill|No files)|first time/.test(said.textContent)) await new Promise((done) => setTimeout(done, 5));
  return said.textContent;
};
"""


@pytest.mark.parametrize(("domain", "gain", "others"), [("native", 5, 0), ("weights", 12.5, 3)])
def test_the_form_for_miners_shows_what_the_rules_pay(domain, gain, others):
    script = """
const form = find("#miner");
for (const [name, value] of Object.entries(given.fields)) form.elements[name].value = value;
form.querySelector("button").click();
const said = await settled(form.parentElement.querySelector("[role=status]"));
const rows = [...find("#paid").rows].map((row) => [...row.cells].slice(1).map((cell) => cell.textContent.replaceAll(",", "")));
console.log(JSON.stringify([said, rows, JSON.parse(find("#numbers").textContent)]));
process.exit(0);
"""
    fields = {"domain": domain, "gain": gain, "others": others, "price": 0.5, "spent": 10}
    said, rows, numbers = run(PAGE + script, {"fields": fields, "page": "calculate.html"})
    pool = numbers["miners"] * numbers["weights"][domain] / 1e6
    days = [day * pool / 1e6 for day in paid_by_the_rules(domain, int(gain * 10_000), others * 10_000)]
    want = [[sum(days[:n]), sum(days[:n]) * 0.5, sum(days[:n]) * 0.5 - 10] for n in (1, 7, 30)]
    assert [[float(cell) for cell in row] for row in rows] == [pytest.approx(row, abs=0.51) for row in want]
    assert "gained" in said


def test_the_form_for_stakers_shows_what_the_rules_claim():
    script = """
const form = find("#staker");
form.elements.part.value = 20;
form.querySelector("button").click();
await settled(form.parentElement.querySelector("[role=status]"));
console.log(JSON.stringify([...find("#moved").rows].map((row) => row.cells[1].textContent)));
process.exit(0);
"""
    shown = run(PAGE + script, {"page": "calculate.html"})
    assert shown == [f"{claim['native'] / 10_000:.2f}".rstrip("0").rstrip(".") + "%" for claim in claimed(200_000)]


def test_changing_an_input_discards_an_unfinished_calculation():
    script = """
const form = find("#miner"), said = form.parentElement.querySelector("[role=status]");
let finish;
window.NOMON.ask = () => new Promise(resolve => { finish = resolve; });
form.querySelector("button").click();
await new Promise(done => setTimeout(done, 0));
form.elements.gain.value = 7;
form.elements.gain.dispatchEvent(new window.Event("input", { bubbles: true }));
finish([{error: "old"}, {error: "old"}]);
await new Promise(done => setTimeout(done, 0));
console.log(JSON.stringify([said.textContent, find("#paid").rows.length]));
process.exit(0);
"""
    assert run(PAGE + script, {"page": "calculate.html"}) == ["Press Calculate for the new values.", 0]


def test_the_page_names_a_file_that_is_too_large():
    script = """
const file = { name: "results.json", size: 1e9, webkitRelativePath: "7/results.json" };
Object.defineProperty(find("#files"), "files", { value: [file] });
find("#steps").innerHTML = "<tr><th>Records</th><td>match</td><td>of the folder before</td></tr>";
find("#files").dispatchEvent(new window.Event("change"));
const said = await settled(find("#said"));
console.log(JSON.stringify([said, [...find("#steps").rows].map((row) => [...row.cells].map((cell) => cell.textContent))]));
process.exit(0);
"""
    said, rows = run(PAGE + script, {"page": "check-round.html"})
    assert said == "7/results.json is larger than a file of a round may be."
    assert rows == [["All steps", "not checked here", said]], "the steps of the folder before stand there no longer"


def played(rounds: int) -> list[dict[str, bytes]]:
    """The files of a small contest: a codec with a gain, one without, and round 2 is void."""
    w = World("na")
    w.rules, w.version, w.team = {RULES: P}, RULES, data()["networks"]["testnet"]["miners"]
    w.commit("A", 850_000)
    w.commit("B", 1_000_000, domains="na")
    folders, before, previous, claims = [], records.new(), None, {}
    for n in range(rounds):
        void = int(n == 2)
        facts = w.facts(void=void)
        facts["registered"] = [OWNER, *facts["registered"]]
        while not void and (jobs := records.needed(w.state, facts, w.rules)):
            facts["results"] += [w.run(job) for job in jobs]
        w.close(facts)
        files = {"records": []}
        if not void:
            if n % P["season_rounds"] == 0:
                claims = {"android": 0, "native": 10_000 * n, "weights": 0}
                files["stakes"] = {"claims": claims}
            given = {"before": before, "block": 10_000 + n, "claims": claims, "facts": facts, "owner": OWNER}
            out = replay(given | {"rules": w.rules, "version_key": 1})
            files["state"] = {key: value for key, value in w.state.items() if key != "evidence"}
            files |= {"bundles": facts["bundles"], "evidence": w.state["evidence"], "records": out["records"]}
            files |= {"results": facts["results"], "tasks": {"tasks": facts["tasks"]}, "weights": out["weights"]}
            files |= {"candidates": [], "preferences": []}
            before = w.state
        raw = {name: formats.encode(value) for name, value in files.items()}
        head = {
            "corrects": None,
            "cutoff_hash": facts["cutoff_hashes"][str(n)],
            "files": {f"{name}.json": formats.digest(name, text) for name, text in raw.items()},
            "network": "testnet",
            "own": None,
            "plan_block": 10_000 + n,
            "previous": previous,
            "round": n,
            "rules": RULES,
            "state": "void" if void else "published",
        }
        raw["round"] = formats.encode(head)
        previous = formats.digest("round", raw["round"])
        folders.append(raw)
    return folders


def check(folders: list[dict[str, bytes]], known=None) -> dict[str, list[str]]:
    script = """
import { examine, rounds } from "./src/round.js";
const files = given.files.map(([path, text]) => [path, new Blob([text])]);
const all = await rounds(files, 1e9);
const steps = await examine(ask, data, all, all.at(-1), given.known);
console.log(JSON.stringify(Object.fromEntries(steps.map(([what, result, detail]) => [what, [result, detail]]))));
"""
    files = [
        [f"testnet/{n}/{name}.json", raw.decode()] for n, folder in enumerate(folders) for name, raw in folder.items()
    ]
    return run(script, {"files": files, "known": known})


def signed_again(folder: dict[str, bytes], name: str, value) -> dict[str, bytes]:
    """A folder whose maker changed one file and named its new hash."""
    raw = formats.encode(value)
    head = json.loads(folder["round"])
    head["files"][f"{name}.json"] = formats.digest(name, raw)
    return folder | {name: raw, "round": formats.encode(head)}


@pytest.fixture(scope="module")
def contest():
    return played(6)


def test_a_round_that_follows_from_its_results_matches(contest):
    steps = check(contest)
    first = ["Files of the round", "Link to the round before", *RECOMPUTED]
    assert {steps[what][0] for what in first} == {"match"}, steps
    assert steps["Results of the codecs"][0] == "not checked here"
    assert "command line" in steps["Results of the codecs"][1]
    kinds = {row["kind"] for folder in contest for row in json.loads(folder.get("records", b"[]"))}
    assert "record" in kinds, "a contest without a record shows nothing"


def test_a_node_that_does_not_answer_leaves_no_older_answer_behind(contest):
    """DSH-03: the steps from the files stay, and what the chain said to an earlier question goes."""
    script = """
window.WebSocket = class { constructor() { setTimeout(() => this.onerror()); } close() {} };
Object.defineProperty(window, "crypto", { value: crypto }); // jsdom has no hashes
const files = given.files.map(([path, text]) => Object.assign(new Blob([text]), { name: path, webkitRelativePath: path }));
Object.defineProperty(find("#files"), "files", { value: files });
find("#files").dispatchEvent(new window.Event("change"));
await settled(find("#said"));
const step = () => Object.fromEntries([...find("#steps").rows].map((row) => [row.cells[0].textContent, row.cells[1]]));
step()[given.chain].textContent = "match";
find("#chain").click();
await new Promise((done) => setTimeout(done, 10));
const said = await settled(find("#said")), steps = step();
console.log(JSON.stringify([said, steps[given.chain].textContent, steps.Records.textContent]));
process.exit(0);
"""
    told, _ = sent(contest[-1])
    files = [
        [f"testnet/{n}/{name}.json", raw.decode()]
        for n, folder in enumerate([*contest[:-1], told])
        for name, raw in folder.items()
    ]
    said, chain, book = run(PAGE + script, {"page": "check-round.html", "files": files, "chain": CHAIN})
    assert said.startswith("The node of the chain does not answer.") and "matching steps" in said
    assert (chain, book) == ("not checked here", "match")


def test_an_answer_of_the_chain_stays_with_its_round(contest):
    """A visitor may choose another round while the node still thinks."""
    script = """
let answer;
window.WebSocket = class { constructor() { answer = () => this.onerror(); } close() {} };
Object.defineProperty(window, "crypto", { value: crypto }); // jsdom has no hashes
const files = given.files.map(([path, text]) => Object.assign(new Blob([text]), { name: path, webkitRelativePath: path }));
Object.defineProperty(find("#files"), "files", { value: files });
find("#files").dispatchEvent(new window.Event("change"));
await settled(find("#said"));
find("#chain").click();
while (!answer) await new Promise((done) => setTimeout(done, 5));
find("#round").value = "testnet/0";
find("#round").dispatchEvent(new window.Event("change"));
const said = await settled(find("#said"));
answer();
await new Promise((done) => setTimeout(done, 500));
console.log(JSON.stringify([said, find("#said").textContent]));
process.exit(0);
"""
    told, _ = sent(contest[-1])
    files = [
        [f"testnet/{n}/{name}.json", raw.decode()]
        for n, folder in enumerate([*contest[:-1], told])
        for name, raw in folder.items()
    ]
    before, after = run(PAGE + script, {"page": "check-round.html", "files": files})
    assert before.startswith("Round 0:") and after == before


def test_a_folder_that_cannot_be_read_takes_the_old_one_away(contest):
    """Or the button would ask the chain about a round that the visitor has left."""
    script = """
let asked = 0;
window.WebSocket = class { constructor() { asked += 1; } close() {} };
Object.defineProperty(window, "crypto", { value: crypto }); // jsdom has no hashes
let files = given.files.map(([path, text]) => Object.assign(new Blob([text]), { name: path, webkitRelativePath: path }));
Object.defineProperty(find("#files"), "files", { get: () => files });
find("#files").dispatchEvent(new window.Event("change"));
const first = await settled(find("#said"));
files = [Object.assign(new Blob(["no round"]), { name: "round.json", webkitRelativePath: "testnet/0/round.json" })];
find("#files").dispatchEvent(new window.Event("change"));
const during = [find("#round").disabled, find("#chain").disabled, find("#steps").rows.length];
await settled(find("#said"));
find("#chain").click();
await new Promise((done) => setTimeout(done, 200));
console.log(JSON.stringify([first, during, find("#round").disabled, find("#chain").disabled, find("#round").options.length, asked]));
process.exit(0);
"""
    files = [[f"testnet/0/{name}.json", raw.decode()] for name, raw in contest[0].items()]
    first, *after = run(PAGE + script, {"page": "check-round.html", "files": files})
    assert first.startswith("Round 0:")
    assert after == [[True, True, 0], True, True, 0, 0]


def test_a_ripple_travels_outward_and_fades_before_the_field_sleeps():
    script = """
import { createWater } from "./src/hand.js";
import { GRID } from "./src/render.js";
const water = createWater(), mid = GRID / 2, start = mid * GRID + mid;
water.push(mid, mid, 6, -150);
const frames = [];
for (let i = 1; i <= 240 && water.live; i++) {
  water.step(1 / 60);
  const line = water.surface.slice(start, start + mid);
  const peak = Math.max(...line.map(Math.abs));
  frames.push([Math.min(...line), Math.max(...line), line.findIndex(v => Math.abs(v) === peak), peak]);
}
console.log(JSON.stringify([frames, water.live, water.surface.some(Boolean)]));
"""
    frames, live, raised = run(script, None)
    trough, crest, first, _ = frames[11]
    assert trough < 0 < crest
    assert first < frames[23][2] < frames[35][2]
    assert 0 < frames[59][3] < frames[35][3]
    assert max(row[3] for row in frames[-6:]) < 0.03
    assert not live and not raised


def test_canvas_noise_leaves_the_ground_and_each_step_flat():
    script = """
import { GRID } from "./src/render.js";
import { build, MARK, SCENES, STEP, STEPS } from "./src/scenes.js";
globalThis.Path2D = class {};
globalThis.OffscreenCanvas = class {
  getContext() { return this; }
  fill() {}
  setTransform() {}
  getImageData(x, y, w, h) {
    const data = new Uint8ClampedArray(w * h * 4);
    // One empty pixel and one solid pixel, both with noise in the colour.
    data.set([1, 0, 0, 0, 254, 1, 0, 255]);
    return { data };
  }
};
const scenes = build(false), mark = scenes[SCENES.indexOf("mark")], growth = scenes[SCENES.indexOf("growth")];
const word = scenes[SCENES.indexOf("word")];
const letters = word.filter((height, i) => i % 4 === 0 && height);
const bar = ((MARK.z + MARK.size - 1) * GRID + MARK.x) * 4;
const edge = (GRID - STEP * STEPS) / 2;
let uneven = 0;
for (let z = 0; z < STEP * STEPS; z++) for (let x = 0; x < STEP * STEPS; x++) {
  const i = ((GRID - edge - 1 - z) * GRID + edge + x) * 4;
  const step = Math.floor(Math.max(x, z) / STEP);
  if (growth[i] !== 255 || growth[i + 1] !== Math.round(255 * step / STEPS)) uneven++;
}
console.log(JSON.stringify([mark[0], mark[bar], mark[bar + 2], uneven, [...letters]]));
"""
    assert run(script, None) == [0, 5, 255, 0, [255] * 5]


def test_words_on_the_home_page_have_a_ground_that_holds():
    """WCAG 2.2, 1.4.3: 4.5 to 1 at every hour, also where the ink turns from dark to light and a shadow passes."""
    script = """
import { light, paper } from "./src/day.js";
const said = [];
for (const moon of [0, 0.5, 1]) for (let height = -12; height <= 90; height += 0.1) said.push(paper(light(height, moon).ground));
console.log(JSON.stringify(said));
"""
    style = re.sub(r"/\*.*?\*/", "", (SITE / "src/style.css").read_text(), flags=re.DOTALL)
    inks = dict(re.findall(r"--(ink|light): #(\w+);", style))

    def shine(colour) -> float:
        parts = [v / 255 / 12.92 if v / 255 <= 0.04045 else ((v / 255 + 0.055) / 1.055) ** 2.4 for v in colour]
        return 0.05 + sum(share * part for share, part in zip((0.2126, 0.7152, 0.0722), parts, strict=True))

    ink, pale = (shine(bytes.fromhex(inks[name])) for name in ("ink", "light"))
    said = run(script, None)
    worst = min(shine(row["colour"]) / ink if row["day"] else pale / shine(row["colour"]) for row in said)
    assert {row["day"] for row in said} == {True, False} and worst >= 5
    (held,) = re.findall(r"([^{}]*)\{ background: var\(--behind", style)
    assert {part.strip() for part in held.split(",")} == {"header a", ".dial .clock", ".walls li", ".plates li"}
    # The words of a stone fade in and out with it, and nothing else may make them weaker, such as a choice of another stone.
    assert re.findall(r"opacity = (.*);", (SITE / "src/main.js").read_text()) == ["Math.max(0, shown * 4 - 3)"]
    assert not re.search(r"transition:[^;]*(color|background|all)", style), (
        "a fade between ink and ground passes 1 to 1"
    )


def test_data_in_a_script_cannot_end_it():
    script = """
import { JSDOM } from "jsdom";
const { inScript } = await import("./document.mjs");
const { window } = new JSDOM(`<script>window.kept = ${inScript(given)};</script>`, { runScripts: "dangerously" });
console.log(JSON.stringify([window.kept, window.document.querySelectorAll("p, script").length]));
"""
    hostile = {"name": "</script><p>INJECTED</p><!--<script>"}
    assert run(script, hostile) == [hostile, 1]
    build = (ROOT / "website/build.mjs").read_text()
    raw = re.findall(r"window\.__\w+__=\$\{(?!inScript\()", build)
    assert not raw, "build.mjs puts data into a script without inScript"


def test_the_dial_says_what_it_does_and_which_hour_it_shows():
    script = """
import { JSDOM } from "jsdom";
const { document } = new JSDOM(fs.readFileSync("dist/index.html", "utf8")).window;
console.log(JSON.stringify(document.querySelector(".dial").textContent.replace(/\\s+/g, " ").trim()));
"""
    assert run(script, None) == "Back to dawn. Hour on this page: 05:40"


@pytest.mark.parametrize("less", [True, False])
def test_a_wish_for_less_motion_gives_the_still_page(less):
    script = """
import { JSDOM } from "jsdom";
let drawn = 0;
const { window } = new JSDOM(fs.readFileSync("dist/index.html", "utf8"), { pretendToBeVisual: true, runScripts: "dangerously", beforeParse(window) {
  window.matchMedia = (query) => ({
    matches: given && query.includes("reduced-motion"), addListener() {},
    addEventListener(type, fn) { if (query.includes("reduced-motion")) window.change = () => { this.matches = false; fn(); }; }
  });
  window.HTMLCanvasElement.prototype.getContext = () => { drawn += 1; return null; };
} });
const before = drawn > 0;
if (given) window.change?.();
console.log(JSON.stringify([before, drawn > 0, window.document.documentElement.className]));
process.exit(0);
"""
    assert run(script, less) == [not less, True, "still"]


def test_a_changed_file_is_found(contest):
    broken = contest[-1] | {"results": contest[-1]["results"].replace(b"850000", b"840000", 1)}
    assert broken != contest[-1]
    steps = check([*contest[:-1], broken])
    assert steps["Files of the round"][0] == "mismatch"
    assert "results.json" in steps["Files of the round"][1]
    assert steps["Evidence"][0] == "not checked here"


@pytest.mark.parametrize(("name", "at"), [("evidence", 0), ("records", 0), ("weights", 0), ("weights", 1)])
def test_what_does_not_follow_from_the_results_is_found(contest, name, at):
    value = json.loads(contest[-1][name])
    if name == "evidence":
        value[0]["proven_ppm"] += 10_000
    elif name == "records":
        value.append({"kind": "record"})
    else:
        value[at]["rows"][0][1] -= 1
    steps = check([*contest[:-1], signed_again(contest[-1], name, value)])
    what = {"evidence": "Evidence", "records": "Records", "weights": "Weights, as planned"}[name]
    assert steps["Files of the round"][0] == "match"
    assert [key for key in RECOMPUTED if steps[key][0] == "mismatch"] == [what]


def test_a_file_over_the_limit_is_refused_unread():
    """API-04: `x` is no JSON, so a reader that parsed it first would say something else."""
    script = """
import { rounds } from "./src/round.js";
const said = [];
for (const size of given) await rounds([["1/round.json", new Blob(["x".repeat(size)])]], 100).catch((e) => said.push(e.message));
console.log(JSON.stringify(said));
"""
    small, large = run(script, [100, 101])
    assert "larger than a file of a round may be" in large
    assert "larger" not in small


def test_what_is_missing_is_named_and_not_guessed(contest):
    alone = check(contest[-1:])
    assert {alone[what][0] for what in RECOMPUTED} == {"not checked here"}
    void = check(contest[:3])
    assert "void" in void["Evidence"][1]


THIEF = f"5{'C' * 47}"


def sent(folder: dict[str, bytes], *more: str, miners: str = "AB") -> tuple[dict[str, bytes], dict]:
    """The folder once its weights have been read back, and what the chain says then."""
    hotkeys = [OWNER, *(f"5{letter * 47}" for letter in miners), *more]
    rows, vectors = [], {}
    for plan in json.loads(folder["weights"]):
        vector = dict(weights.to_u16({hotkey: ppm for hotkey, ppm, _ in plan["rows"]}, hotkeys, OWNER))
        vectors[str(plan["mechanism"])] = {hotkeys[uid]: value for uid, value in vector.items()}
        rows += [
            {"block": 10_100 + plan["mechanism"], "hotkey": hotkeys[uid], "mechanism": plan["mechanism"]}
            | {"planned": value, "returned": value}
            | {"uid": uid}
            for uid, value in vector.items()
        ]
    known = {"hotkeys": hotkeys, "owner": OWNER, "sent": dict.fromkeys(vectors, hotkeys), "weights": vectors}
    return folder | {"chain": formats.encode(rows)}, known


def test_the_chain_is_compared_with_the_planned_weights(contest):
    told, known = sent(contest[-1], THIEF)
    assert len({row["mechanism"] for row in json.loads(told["chain"])}) == 2
    assert check([*contest[:-1], told])[CHAIN][0] == "not checked here"
    steps = check([*contest[:-1], told], known)
    assert [steps[key][0] for key in [*RECOMPUTED, CHAIN]] == ["match"] * 5, steps
    assert steps[CHAIN][1] == (
        "At block 10100 for mechanism 0 and block 10101 for mechanism 1 the chain held the planned weights and no other."
    )


def test_an_account_that_left_after_the_plan_is_judged_at_the_block_of_the_reading(contest):
    paid = {hotkey for plan in json.loads(contest[-1]["weights"]) for hotkey, _, _ in plan["rows"]}
    assert f"5{'A' * 47}" in paid
    told, known = sent(contest[-1], miners="B")
    steps = check([*contest[:-1], told], known | {"hotkeys": [OWNER, *(f"5{letter * 47}" for letter in "AB")]})
    assert [steps[key][0] for key in [*RECOMPUTED, CHAIN]] == ["match"] * 5, steps


@pytest.mark.parametrize("rules", [RULES, "ab" * 32])
def test_a_mechanism_that_a_file_leaves_out_is_not_compared(contest, rules):
    """Nobody asks the chain for a mechanism that chain.json does not name, so the reader has to hear of it."""
    told, known = sent(contest[-1], THIEF)
    folder = headed(signed_again(contest[-1], "weights", json.loads(contest[-1]["weights"])[:1]), rules=rules)
    rows = json.loads(told["chain"])
    first = [row for row in rows if row["mechanism"] == 0]
    for left_out, held in ((folder, first), (folder, rows), (headed(contest[-1], rules=rules), first)):
        steps = check([*contest[:-1], left_out | {"chain": formats.encode(held)}], known)
        assert steps[CHAIN][0] == "not checked here"
        assert ("both mechanisms" if rules == RULES else "rules version") in steps[CHAIN][1]


def test_the_weights_of_a_round_in_an_unknown_state_are_not_compared(contest):
    told, known = sent(contest[-1], THIEF)
    result, detail = check([*contest[:-1], headed(told, state="other")], known)[CHAIN]
    assert result == "not checked here"
    assert "state of the round" in detail


@pytest.mark.parametrize("paid", [{}, {THIEF: 65_535}])
def test_a_void_round_has_no_weights_to_compare(contest, paid):
    plans = [{"mechanism": 0, "rows": [[THIEF, 1_000_000, "record"]]}] if paid else []
    rows = [{"block": 10_100, "hotkey": THIEF, "mechanism": 0, "planned": 65_535, "returned": 65_535} for _ in paid]
    folder = signed_again(contest[2], "weights", plans) | {"chain": formats.encode(rows)}
    known = {"hotkeys": [OWNER, THIEF], "owner": OWNER, "sent": {"0": [OWNER, THIEF]}, "weights": {"0": paid}}
    result, detail = check([*contest[:2], folder], known)[CHAIN]
    assert result == ("mismatch" if paid else "not checked here")
    assert "void round plans no weights" in detail


@pytest.mark.parametrize("asked", [True, False])
@pytest.mark.parametrize("fault", ["before the plan", "two blocks"])
def test_the_weights_of_a_mechanism_are_read_at_one_block_after_the_plan(contest, fault, asked):
    told, known = sent(contest[-1], THIEF)
    rows = json.loads(told["chain"])
    assert [row["mechanism"] for row in rows].count(0) > 1
    for row in rows if fault == "before the plan" else rows[:1]:
        row["block"] = json.loads(told["round"])["plan_block"] + (-1 if fault == "before the plan" else 7)
    steps = check([*contest[:-1], told | {"chain": formats.encode(rows)}], known if asked else None)
    assert steps[CHAIN][0] == "mismatch"
    assert ("before the plan" if fault == "before the plan" else "one block") in steps[CHAIN][1]


def test_a_full_round_does_not_become_a_trial_by_two_more_files(contest):
    plans = json.loads(contest[-1]["weights"])
    plans[0]["rows"] = [[THIEF, 1_000_000, "record"]]
    folder = contest[-1]
    for name, value in (("weights", plans), ("receipt", {}), ("book", {})):
        folder = signed_again(folder, name, value)
    assert check([*contest[:-1], folder])["Weights, as planned"][0] == "mismatch"


def test_the_plan_block_itself_counts_and_a_missing_one_does_not(contest):
    told, known = sent(contest[-1], THIEF)
    rows = [row | {"block": json.loads(told["round"])["plan_block"]} for row in json.loads(told["chain"])]
    folder = told | {"chain": formats.encode(rows)}
    assert check([*contest[:-1], folder], known)[CHAIN][0] == "match"
    assert check([*contest[:-1], headed(folder, plan_block=None)], known)[CHAIN][0] == "mismatch"


def test_our_trial_with_a_single_task_is_neither_wrong_nor_a_full_round():
    """Its files and its weights are compared. It has no evidence and no state (docs/formats.md, section 5)."""
    trial = {path.stem: path.read_bytes() for path in (ROOT / "research/thin-line/round-1").glob("*.json")}
    rows = json.loads(trial["chain"])
    owner = rows[0]["hotkey"]
    known = {"hotkeys": [owner], "owner": owner, "sent": {"0": [owner], "1": [owner]}}
    known["weights"] = {str(row["mechanism"]): {owner: row["returned"]} for row in rows}
    steps = check([trial], known)
    assert [steps[key][0] for key in ("Files of the round", CHAIN)] == ["match"] * 2, steps
    for what in RECOMPUTED:
        assert steps[what][0] == "not checked here"
        assert "not a full round" in steps[what][1]
    changed = trial | {"book": trial["book"].replace(b"1", b"2", 1)}
    without = {name: raw for name, raw in trial.items() if name != "receipt"}
    for folder in (changed, without, trial | {"state": b"{}"}):
        assert check([folder], known)["Files of the round"][0] == "mismatch"


@pytest.mark.parametrize("mechanism", ["0", "1"])
@pytest.mark.parametrize("fault", ["paid to a thief", "one more key", "more than planned", "nothing sent"])
def test_other_weights_on_the_chain_are_found(contest, fault, mechanism):
    told, known = sent(contest[-1], THIEF)
    vector = known["weights"][mechanism]
    held = {
        "paid to a thief": {THIEF: 65_535},
        "one more key": vector | {THIEF: 1},
        "more than planned": {hotkey: value + 1 for hotkey, value in vector.items()},
        "nothing sent": {},
    }[fault]
    known["weights"][mechanism] = held
    assert check([*contest[:-1], told], known)[CHAIN][0] == "mismatch"


@pytest.mark.parametrize("asked", [True, False])
@pytest.mark.parametrize("fault", ["thief", "left out", "extra mechanism", "returned", "second mechanism"])
def test_a_chain_file_that_does_not_hold_the_planned_weights_is_found(contest, fault, asked):
    told, known = sent(contest[-1], THIEF)
    rows = json.loads(told["chain"])
    if fault == "thief":
        rows[0] |= {"hotkey": THIEF, "uid": 3}
    elif fault == "left out":
        rows.pop(0)
    elif fault == "extra mechanism":
        rows.append(rows[0] | {"mechanism": 2})
    elif fault == "returned":
        rows[0]["returned"] -= 1
    else:
        rows[-1] |= {"planned": 1, "returned": 1}
    # The chain says the same as the file, so only the plan can show the fault.
    known["weights"] = {}
    for row in rows:
        known["weights"].setdefault(str(row["mechanism"]), {})[row["hotkey"]] = row["returned"]
    known["sent"]["2"] = known["hotkeys"]
    steps = check([*contest[:-1], told | {"chain": formats.encode(rows)}], known if asked else None)
    assert steps[CHAIN][0] == "mismatch"


def headed(folder: dict[str, bytes], **more) -> dict[str, bytes]:
    return folder | {"round": formats.encode(json.loads(folder["round"]) | more)}


@pytest.mark.parametrize("there", [True, False])
@pytest.mark.parametrize("left_out", ["all", "weights.json", "candidates.json", "results.json"])
def test_a_file_that_round_json_does_not_name_is_no_match(contest, left_out, there):
    named = json.loads(contest[-1]["round"])["files"]
    kept = {} if left_out == "all" else {name: digest for name, digest in named.items() if name != left_out}
    folder = headed(contest[-1], files=kept)
    if not there:
        folder = {name: raw for name, raw in folder.items() if f"{name}.json" != left_out}
    steps = check([*contest[:-1], folder])
    result, detail = steps["Files of the round"]
    assert result == "mismatch"
    assert ("weights.json" if left_out == "all" else left_out) in detail
    assert {steps[what][0] for what in [*RECOMPUTED, CHAIN]} == {"not checked here"}


def test_a_void_round_names_its_records_and_nothing_else_is_read(contest):
    assert check(contest[:3])["Files of the round"][0] == "match"
    assert check([*contest[:2], headed(contest[2], files={})])["Files of the round"][0] == "mismatch"
    assert check([*contest[:2], contest[2] | {"weights": b"[]"}])["Files of the round"][0] == "mismatch"


def test_the_measurements_are_held_to_their_own_hash(contest):
    raw = formats.encode([])
    folder = headed(contest[-1], own=formats.digest("measured", raw)) | {"measured": raw}
    assert check([*contest[:-1], folder])["Files of the round"][0] == "match"
    assert check([*contest[:-1], folder | {"measured": b"[1]"}])["Files of the round"][0] == "mismatch"


def test_a_changed_file_of_the_round_before_is_found(contest):
    state = json.loads(contest[-2]["state"]) | {"sequence": 99}
    for at in (-2, -3):
        folders = list(contest)
        folders[at] = contest[at] | {"state": formats.encode(state)}
        steps = check(folders)
        assert steps["Link to the round before"][0] == "mismatch"
        assert "state.json" in steps["Link to the round before"][1]
        assert {steps[what][0] for what in RECOMPUTED} == {"not checked here"}


def test_an_unknown_rules_version_is_not_worked_out(contest):
    steps = check([*contest[:-1], headed(contest[-1], rules="ab" * 32)])
    assert {steps[what][0] for what in RECOMPUTED} == {"not checked here"}
    assert "rules version" in steps["Records"][1]


@pytest.mark.parametrize("head", [b"null", b"[]", b"{", b'{"round":1}', b'{"files":{}}', b'{"round":1,"files":null}'])
def test_a_broken_round_file_is_named(head):
    script = """
import { rounds } from "./src/round.js";
console.log(JSON.stringify(await rounds([["7/round.json", new Blob([given])]], 1e9).catch((e) => e.message)));
"""
    assert run(script, head.decode()) == "7/round.json is not a valid round file."


def test_the_chain_is_read_as_it_stores_its_values():
    """Three blocks: the plan, and one for each mechanism. An account came and another moved up in between."""
    script = """
import { ask as chain, publicKey, weightsOf } from "./src/chain.js";
const { blocks, owner, vectors } = given, raw = (address) => `0x${publicKey(address)}`;
const asked = [];
const result = (method, params) => {
  asked.push([method, ...params]);
  if (method === "chain_getBlockHash") return `0x${params[0]}`;
  const block = Number(params.at(-1).slice(2)), key = params[0];
  // Not in the order of the UIDs, as a node may give them.
  if (method === "state_getKeysPaged") return blocks[block].map((_, uid) => `${key}0${uid}00`).reverse();
  if (key.includes("9f99a2ce")) return raw(blocks[block][Number(key.slice(-4, -2))]);
  if (key.includes("68b75534")) return raw(owner);
  return vectors[`${block} ${key.slice(-8)}`] ?? null;
};
class Socket {
  constructor() { setTimeout(() => this.onopen()); }
  close() {}
  send(text) {
    const { id, method, params } = JSON.parse(text);
    setTimeout(() => this.onmessage({ data: JSON.stringify({ id, result: result(method, params) }) }));
  }
}
const network = { ...data.networks.testnet, netuid: 772, validators: [given.validator] };
const rows = [{ block: 8, mechanism: 0 }, { block: 9, mechanism: 1 }];
const said = await chain(network, { plan_block: 5 }, rows, given.names, Socket);
const long = Object.keys(weightsOf(`0x0101${Array.from({ length: 64 }, (_, uid) => `${uid.toString(16).padStart(2, "0")}00ffff`).join("")}`)).length;
console.log(JSON.stringify({ ...said, long, keys: given.names.map(publicKey) }));
process.exit(0);
"""
    a, b, c = (Keypair.create_from_uri(f"//{name}").ss58_address for name in "abc")
    blocks = {"5": [OWNER, a, b], "8": [OWNER, a, b, c], "9": [OWNER, c, a, b]}
    vectors = {
        "8 04030100": "0x080000ffff02000080",  # subnet 772, sent by UID 1: UID 0 has 65,535 and UID 2 has 32,768
        "9 04130200": "0x080100ffff03000100",  # the same subnet with mechanism 1, sent by UID 2
    }
    given = {"blocks": blocks, "names": [OWNER, a, b, c], "owner": OWNER, "validator": a, "vectors": vectors}
    said = run(script, given)
    assert (said["hotkeys"], said["owner"], said["long"]) == (blocks["5"], OWNER, 64)
    assert said["sent"] == {"0": blocks["8"], "1": blocks["9"]}
    assert said["weights"] == {"0": {OWNER: 65_535, b: 32_768}, "1": {c: 65_535, b: 1}}
    assert said["keys"] == [Keypair(ss58_address=address).public_key.hex() for address in given["names"]]
