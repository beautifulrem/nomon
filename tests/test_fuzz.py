"""Coverage-guided fuzzing harnesses, corpus persistence, planted crashes, and nightly schedule checks."""

import ast
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from spec import entries
from spec.codes import CODES, Refused

ROOT = Path(__file__).resolve().parent.parent
RESEARCH_FUZZ = ROOT / "research/fuzzing"
VECTORS_DIR = ROOT / "vectors"
WORKFLOW_PATH = ROOT / ".github/workflows/fuzz.yml"
PHASE_A_TARGETS = ("commitment", "manifest", "bundle", "wasm")


@pytest.fixture(scope="session", autouse=True)
def _shared_wasm_target(tmp_path_factory: pytest.TempPathFactory) -> None:
    if "NOMON_FUZZ_CARGO_TARGET" not in os.environ and "NOMON_FUZZ_WASM_BIN" not in os.environ:
        os.environ["NOMON_FUZZ_CARGO_TARGET"] = str(tmp_path_factory.mktemp("wasm-cargo-target"))


def _run_cli(*args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "NOMON_FUZZ_PLANT"}
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "tests.fuzz.run", *args],
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )


def test_every_commitment_reason_code_has_a_vector():
    commitment_codes = sorted(code for code in CODES if code.startswith("C_"))
    assert commitment_codes == [
        "C_EARLY",
        "C_FORMAT",
        "C_LATE",
        "C_MISMATCH",
        "C_SECOND",
        "C_UNREGISTERED",
        "C_VERSION",
    ]
    errors = {
        row["error"]
        for path in sorted(VECTORS_DIR.glob("*.jsonl"))
        for line in path.read_text().splitlines()
        if "error" in (row := json.loads(line))
    }
    assert set(commitment_codes) <= errors


def test_target_registry_covers_all_four_parsers_and_is_extensible(tmp_path):
    from tests.fuzz.engine import fuzz_target
    from tests.fuzz.targets import SIGNATURE, TARGETS, Target, load_seeds

    assert tuple(TARGETS) == PHASE_A_TARGETS
    assert TARGETS["commitment"].nightly_cpu_hours == 24
    for name in PHASE_A_TARGETS:
        target = TARGETS[name]
        assert target.nightly_cpu_hours >= 2
        seeds = load_seeds(target)
        assert len(seeds) >= 8
        assert all(isinstance(seed, bytes) for seed in seeds)

    # The signature that the fuzzer puts into its inputs is one that opens a seal.
    assert any(seed[1:49] == SIGNATURE for seed in load_seeds(TARGETS["commitment"]))
    assert SIGNATURE in TARGETS["commitment"].dictionary

    seed_file = tmp_path / "extra.jsonl"
    seed_file.write_text('{"hex":"00","note":"empty"}\n')
    seen: list[bytes] = []
    extra = Target(
        name="extra_parser",
        kind="python",
        nightly_cpu_hours=1,
        seeds_file=seed_file,
        dictionary=(b"nomon",),
        harness=lambda data: (seen.append(data), ("ok", len(data)))[1],
    )
    summary = fuzz_target(extra, workdir=tmp_path / "work", max_runs=25, seed=7)
    assert summary["crashes"] == 0 and summary["execs"] == 25 and len(seen) >= 25


@pytest.mark.parametrize("target", PHASE_A_TARGETS)
def test_seed_corpus_passes_and_does_not_pre_trigger_planted_crash(target: str, tmp_path: Path):
    clean_json = tmp_path / "clean.json"
    done = _run_cli("--target", target, "--seeds-only", "--workdir", str(tmp_path / "clean"), "--json", str(clean_json))
    assert done.returncode == 0, done.stdout + done.stderr
    clean = json.loads(clean_json.read_text())
    assert clean["crashes"] == 0
    assert clean["execs"] >= 8
    assert clean["edges"] > 0

    plant_json = tmp_path / "plant_seeds.json"
    planted = _run_cli(
        "--target",
        target,
        "--seeds-only",
        "--workdir",
        str(tmp_path / "plant_seeds"),
        "--json",
        str(plant_json),
        env_extra={"NOMON_FUZZ_PLANT": target},
    )
    assert planted.returncode == 0, planted.stdout + planted.stderr
    assert json.loads(plant_json.read_text())["crashes"] == 0


@pytest.mark.parametrize("target", PHASE_A_TARGETS)
def test_every_seed_gives_the_code_on_its_line(target: str, tmp_path: Path):
    """A seed that is called valid and is not hides everything behind the check that refuses it."""
    from tests.fuzz.engine import fuzz_target
    from tests.fuzz.targets import TARGETS, run_wasm_fuzzer

    run = run_wasm_fuzzer if target == "wasm" else fuzz_target
    rows = [json.loads(line) for line in TARGETS[target].seeds_file.read_text().splitlines()]
    codes = []
    for row in rows:
        file = tmp_path / "seed"
        file.write_bytes(bytes.fromhex(row["hex"]))
        codes += run(TARGETS[target], tmp_path / "work", replay=file)["reason_codes_seen"]
    assert codes == [row["code"] for row in rows]


def test_seeds_open_seals_and_read_pax_records_and_layers(monkeypatch, tmp_path: Path):
    from nomon import chain, tree
    from tests.fuzz.engine import fuzz_target
    from tests.fuzz.targets import TARGETS

    opened, records, layers = [], [], []

    def spy(module, name: str, seen: list) -> None:
        real = getattr(module, name)
        monkeypatch.setattr(module, name, lambda *args: (seen.append(real(*args)), seen[-1])[1])

    spy(chain.drand, "decrypt_with_signature", opened)
    spy(chain.drand, "inner_ciphertext", opened)  # only the form of the SDK needs it
    spy(tree, "_pax", records)
    spy(tree, "_layer_name", layers)
    for name in ("commitment", "bundle"):
        assert fuzz_target(TARGETS[name], tmp_path, seeds_only=True)["crashes"] == 0
    assert len(opened) == 3
    assert {b"path", b"comment"} <= {key for record in records for key in record}
    assert layers


@pytest.mark.parametrize("target", PHASE_A_TARGETS)
def test_fuzzer_grows_persisted_corpus_outside_tracked_files(target: str, tmp_path: Path):
    workdir = tmp_path / "work"
    first_json = tmp_path / "first.json"
    second_json = tmp_path / "second.json"

    first_run = _run_cli(
        "--target", target, "--runs", "300", "--seed", "11", "--workdir", str(workdir), "--json", str(first_json)
    )
    assert first_run.returncode == 0, first_run.stdout + first_run.stderr
    first = json.loads(first_json.read_text())
    assert first["crashes"] == 0
    assert first["corpus_inputs"] > first["seed_inputs"]

    second_run = _run_cli(
        "--target", target, "--runs", "100", "--seed", "12", "--workdir", str(workdir), "--json", str(second_json)
    )
    assert second_run.returncode == 0, second_run.stdout + second_run.stderr
    second = json.loads(second_json.read_text())
    assert second["crashes"] == 0
    assert second["loaded_inputs"] >= first["corpus_inputs"]


def _planted(target: str, workdir: Path, *args: str, how: str = "raise") -> subprocess.CompletedProcess[str]:
    env = {"NOMON_FUZZ_PLANT": target, "NOMON_FUZZ_PLANT_AS": how}
    return _run_cli("--target", target, "--workdir", str(workdir), *args, env_extra=env)


@pytest.mark.parametrize("target", PHASE_A_TARGETS)
def test_fuzzer_discovers_planted_crash_and_production_mode_ignores_it(target: str, tmp_path: Path):
    """The log of the night is public: it names the input and does not show it. Its seed finds the input again."""
    limits = ("--workers", "2", "--runs", "160000", "--seconds", "300")
    found = _planted(target, tmp_path / "night", *limits, "--json", str(tmp_path / "report.json"))
    assert found.returncode == 1, found.stdout + found.stderr
    assert json.loads((tmp_path / "report.json").read_text())["crashes"] == len(found.stdout.splitlines())
    crashes = {path.name.removeprefix("crash-"): path for path in (tmp_path / "night/crashes" / target).iterdir()}
    lines = [json.loads(line) for line in found.stdout.splitlines()]
    assert lines and all(set(line) == {"target", "sha256", "seed"} for line in lines)
    assert {line["sha256"] for line in lines} == set(crashes)
    assert found.stderr == ""

    again = _planted(target, tmp_path / "home", "--seed", str(lines[0]["seed"]), "--seconds", "300")
    line = json.loads(again.stdout)
    if target != "wasm":  # its hash tables get other seeds in each process, so it finds the fault with another input
        assert line == lines[0]
    crash = tmp_path / "home/crashes" / target / f"crash-{line['sha256']}"
    assert hashlib.sha256(crash.read_bytes()).hexdigest() == line["sha256"]

    assert _planted(target, tmp_path / "replay", "--replay", str(crash)).returncode == 1
    clean = _run_cli("--target", target, "--replay", str(crash), "--workdir", str(tmp_path / "clean"))
    assert clean.returncode == 0, clean.stdout + clean.stderr


@pytest.mark.parametrize("how", ["abort", "hang"])
@pytest.mark.parametrize("target", PHASE_A_TARGETS)
def test_an_input_that_ends_or_stops_the_process_is_kept(target: str, how: str, tmp_path: Path):
    limits = ("--seconds", "300", "--input-seconds", "5")
    found = _planted(target, tmp_path / "work", *limits, how=how)
    assert found.returncode == 1, found.stdout + found.stderr
    line = json.loads(found.stdout)
    crash = tmp_path / "work/crashes" / target / f"crash-{line['sha256']}"
    assert _planted(target, tmp_path / "replay", "--replay", str(crash)).returncode == 1


def test_an_input_that_ends_the_process_without_an_error_is_kept(tmp_path: Path):
    """An exit with code 0 and nothing on stderr has no signal to name."""
    report = tmp_path / "report.json"
    limits = ("--seconds", "300", "--json", str(report))
    found = _planted("commitment", tmp_path / "work", *limits, how="exit")
    assert found.returncode == 1, found.stdout + found.stderr
    line = json.loads(found.stdout)
    assert (tmp_path / "work/crashes/commitment" / f"crash-{line['sha256']}").is_file()
    assert json.loads(report.read_text())["worker_summaries"][0]["crash_trace"] == "the process ended with code 0"


def _wait(done) -> bool:
    deadline = time.monotonic() + 120  # a busy machine needs long to start a process
    while not (ready := done()) and time.monotonic() < deadline:
        time.sleep(0.2)
    return bool(ready)


def _campaign(target: str, workdir: Path, *limits: str) -> subprocess.Popen:
    """A campaign in a process group of its own."""
    if target == "wasm":
        assert _run_cli("--target", "wasm", "--seeds-only", "--workdir", str(workdir)).returncode == 0  # builds it
    command = [sys.executable, "-m", "tests.fuzz.run", "--target", target, "--workers", "2", "--workdir", str(workdir)]
    return subprocess.Popen([*command, *limits], cwd=ROOT, stdout=subprocess.DEVNULL, start_new_session=True)


def _at_inputs(workdir: Path) -> bool:
    return len(list(workdir.glob(".worker-*/.running-*"))) == 2


@pytest.mark.parametrize("moment", ["the workers start", "they are at their inputs"])
@pytest.mark.parametrize("target", ["commitment", "wasm"])
def test_the_end_of_a_campaign_ends_its_workers(target: str, moment: str, tmp_path: Path):
    def ours() -> list[str]:
        listed = subprocess.check_output(["ps", "-Ao", "pid=,command="], text=True).splitlines()
        return [line for line in listed if str(tmp_path / ".worker-") in line]

    campaign = _campaign(target, tmp_path, "--seconds", "60")
    assert _wait(lambda: len(ours()) >= 2 and (moment == "the workers start" or _at_inputs(tmp_path)))
    campaign.kill()
    campaign.wait()
    assert _wait(lambda: not ours()), ours()


@pytest.mark.parametrize("target", ["commitment", "wasm"])
def test_a_pause_is_no_cpu_time(target: str, tmp_path: Path):
    """The hours of a campaign are those that the system counts for its processes, also when all of them stood still."""
    report = tmp_path / "report.json"
    campaign = _campaign(target, tmp_path, "--cpu-seconds", "3", "--json", str(report))
    assert _wait(lambda: _at_inputs(tmp_path))
    os.killpg(campaign.pid, signal.SIGSTOP)
    time.sleep(8)
    os.killpg(campaign.pid, signal.SIGCONT)
    _, status, used = os.wait4(campaign.pid, 0)
    campaign.returncode = os.waitstatus_to_exitcode(status)
    assert campaign.returncode == 0
    assert 3 <= json.loads(report.read_text())["cpu_seconds"] <= used.ru_utime + used.ru_stime


def test_a_crash_without_a_file_fails_the_run_too(tmp_path: Path, monkeypatch, capsys):
    from tests.fuzz import run

    summary = {"target": "wasm", "seed": 9974, "crashes": 1, "crash_file": None}  # the seed of the second worker
    monkeypatch.setattr(run, "supervise", lambda *args, **more: summary | {"worker_summaries": [summary]})
    assert run.main(["--target", "wasm", "--workdir", str(tmp_path)]) == 1
    assert json.loads(capsys.readouterr().out) == {"target": "wasm", "sha256": None, "seed": 9974}


def test_each_worker_has_a_seed_of_its_own_and_reports_it(tmp_path: Path, monkeypatch):
    """With one seed for all they would do the work of one, and their hours would count too often."""
    from tests.fuzz import run
    from tests.fuzz.targets import TARGETS

    given, start = [], run._start
    monkeypatch.setattr(run, "_start", lambda *args: (given.append(args[2]["seed"]), start(*args))[1])
    report = run.supervise(TARGETS["manifest"], tmp_path, workers=3, runs=30, seed=5)
    assert len(set(given)) == 3 and given == [summary["seed"] for summary in report["worker_summaries"]]


def test_the_cpu_limit_counts_no_waiting(tmp_path: Path):
    from dataclasses import replace

    from tests.fuzz.engine import fuzz_target
    from tests.fuzz.targets import TARGETS

    def waits(data: bytes) -> tuple[str, int]:
        time.sleep(0.002)
        return "ok", 0

    summary = fuzz_target(replace(TARGETS["manifest"], harness=waits), tmp_path, cpu_seconds=0.1)
    assert summary["cpu_seconds"] >= 0.1


def _seed(target: str, code: str) -> bytes:
    from tests.fuzz.targets import TARGETS

    rows = map(json.loads, TARGETS[target].seeds_file.read_text().splitlines())
    return next(bytes.fromhex(row["hex"]) for row in rows if row["code"] == code)


@pytest.mark.parametrize(
    "error", [UnicodeDecodeError("utf-8", b"\xff", 0, 1, "x"), FileNotFoundError(), Refused("R_LEFT")]
)
@pytest.mark.parametrize(
    ("target", "parser", "data"),
    [
        ("commitment", "spec.formats.read_text", b"\x00n1c|"),
        ("commitment", "spec.entries._parse_claim", b"\x01\xff"),
        ("commitment", "spec.entries._parse_claim", b"\x15\xff"),
        ("commitment", "spec.entries._parse_claim", b"\x03\xff"),
        ("commitment", "nomon.chain.open_seal", b"\x03\xff"),
        ("commitment", "spec.entries.is_reveal", b"\x15\xff"),
        ("commitment", "spec.entries.is_reveal", b"\x02\xff"),
        ("commitment", "spec.entries.is_entry", b"\x02\xff"),
        ("commitment", "spec.entries.enter", b"\x02\xff"),
        ("manifest", "spec.formats.load", None),
        ("manifest", "nomon.fetch._manifest", None),
        ("bundle", "nomon.fetch._read_bundle", None),
        ("bundle", "nomon.fetch.local", None),
        ("bundle", "nomon.tree.unpack", b"\x05\x40a\nb"),
    ],
)
def test_an_error_that_a_parser_does_not_state_is_a_crash(target, parser, data, error, tmp_path: Path, monkeypatch):
    """No handler of a harness may take the fault of a parser for a refusal."""
    from tests.fuzz import targets
    from tests.fuzz.engine import _call_harness

    def broken(*args, **more):
        raise error

    harness, data = getattr(targets, f"_fuzz_{target}"), data or _seed(target, "ok")
    targets.set_scratch_workdir(tmp_path)
    try:
        assert _call_harness(harness, data)[1] is None
        monkeypatch.setattr(parser, broken)
        assert _call_harness(harness, data)[1]
    finally:
        targets.set_scratch_workdir(None)


@pytest.mark.parametrize("parser", ["nomon.chain.open_seal", "spec.entries.is_entry", "spec.entries.is_reveal"])
def test_a_refusal_by_a_function_that_only_answers_is_a_crash(parser, monkeypatch):
    from tests.fuzz import targets
    from tests.fuzz.engine import _call_harness

    def broken(*args, **more):
        raise Refused("C_FORMAT")

    monkeypatch.setattr(parser, broken)
    assert _call_harness(targets._fuzz_commitment, b"\x03x" if "seal" in parser else b"\x02x")[1]


def test_commitment_harness_exercises_both_timelocked_and_hash_first_regimes(tmp_path: Path, monkeypatch):
    from tests.fuzz.engine import fuzz_target
    from tests.fuzz.targets import TARGETS

    reveal_outcomes: set[bool] = set()
    enter_outcomes: dict[int, set[str]] = {0: set(), 1: set()}
    open_outcomes: dict[int, set[str]] = {0: set(), 1: set()}

    orig_is_reveal = entries.is_reveal
    orig_enter = entries.enter
    orig_open_claim = entries.open_claim

    def spy_is_reveal(fields: list, claim_hash: str) -> bool:
        ans = orig_is_reveal(fields, claim_hash)
        reveal_outcomes.add(ans)
        return ans

    def spy_enter(
        fields: list, registered: bool, entered: bool, cutoff_time: int, block_seconds: int, p: dict[str, int]
    ) -> None:
        regime = int(bool(p["time_lock"]))
        try:
            orig_enter(fields, registered, entered, cutoff_time, block_seconds, p)
        except Refused as err:
            enter_outcomes[regime].add(err.code)
            raise
        enter_outcomes[regime].add("ok")

    def spy_open_claim(
        content: bytes | None,
        drand_round: int,
        last_moment: int,
        hotkey: str,
        p: dict[str, int] | None = None,
        **kwargs,
    ) -> tuple:
        regime = 1 if (p is None or p["time_lock"]) else 0
        try:
            ans = orig_open_claim(content, drand_round, last_moment, hotkey, p, **kwargs)
        except Refused as err:
            open_outcomes[regime].add(err.code)
            raise
        open_outcomes[regime].add("ok")
        return ans

    monkeypatch.setattr(entries, "is_reveal", spy_is_reveal)
    monkeypatch.setattr(entries, "enter", spy_enter)
    monkeypatch.setattr(entries, "open_claim", spy_open_claim)

    summary = fuzz_target(TARGETS["commitment"], workdir=tmp_path / "commit_work", max_runs=400, seed=5)
    assert summary["crashes"] == 0
    assert reveal_outcomes == {False, True}
    assert {"ok", "C_EARLY", "C_SECOND", "C_UNREGISTERED"} <= enter_outcomes[1]
    assert {"ok", "C_EARLY", "C_FORMAT"} <= enter_outcomes[0]
    assert {"ok", "C_LATE", "C_MISMATCH"} <= open_outcomes[1]
    assert {"ok", "C_EARLY", "C_LATE", "C_MISMATCH"} <= open_outcomes[0]


def test_scratch_stays_inside_workdir_and_wasm_covers_b_size_and_cli_arg_guard(tmp_path: Path, monkeypatch):
    from tests.fuzz import targets
    from tests.fuzz.engine import fuzz_target

    seen_scratch: list[Path] = []
    orig_scratch_root = targets._scratch_root

    def spy_scratch() -> Path:
        root = orig_scratch_root()
        seen_scratch.append(root)
        return root

    monkeypatch.setattr(targets, "_scratch_root", spy_scratch)
    work = tmp_path / "bundle_work"
    summary = fuzz_target(targets.TARGETS["bundle"], workdir=work, seeds_only=True)
    assert summary["crashes"] == 0
    assert seen_scratch, "expected _scratch_root() to be used during bundle seeds"
    assert all(p.is_relative_to(work) for p in seen_scratch), seen_scratch
    assert targets._cargo_target_dir(work, env={}) == work / ".cargo-target"

    wasm_json = tmp_path / "wasm_seeds.json"
    done = _run_cli("--target", "wasm", "--seeds-only", "--workdir", str(tmp_path / "wasm_w"), "--json", str(wasm_json))
    assert done.returncode == 0, done.stdout + done.stderr
    wasm_summary = json.loads(wasm_json.read_text())
    assert {"B_SIZE", "B_MODULE", "B_COMPILE", "ok"} <= set(wasm_summary["reason_codes_seen"])

    binary = targets.ensure_wasm_fuzzer(tmp_path / "wasm_w")
    bad_cli = subprocess.run([str(binary), "--runs"], check=False, capture_output=True, text=True)
    assert bad_cli.returncode == 2
    assert "missing value for argument: --runs" in bad_cli.stderr
    assert "panicked at" not in bad_cli.stderr


def test_fuzz_engine_functions_stay_concise():
    engine_path = ROOT / "tests/fuzz/engine.py"
    module = ast.parse(engine_path.read_text())
    too_long = [
        f"{node.name}:{node.end_lineno - node.lineno + 1}"
        for node in ast.walk(module)
        if isinstance(node, ast.FunctionDef)
        and node.end_lineno is not None
        and (node.end_lineno - node.lineno + 1) > 80
    ]
    assert too_long == []


def test_nightly_workflow_gives_each_target_its_hours_and_shows_no_crash():
    from tests.fuzz.targets import TARGETS

    text = WORKFLOW_PATH.read_text()
    assert "schedule:" in text and "cron:" in text and "workflow_dispatch:" in text
    assert "actions/cache@" in text
    assert "--verify-planted" in text
    assert "\npermissions: {}\n" in text and ": write" not in text
    row = r"target: (\w+), workers: (\d+), cpu_seconds: (\d+), seed: \d+, timeout: (\d+) }"
    hours = dict.fromkeys(TARGETS, 0.0)
    for name, workers, cpu_seconds, minutes in re.findall(row, text):
        hours[name] += int(cpu_seconds) / 3600
        assert int(cpu_seconds) / int(workers) / 60 < int(minutes) - 30, f"{name} does not end before its limit"
    assert hours == {name: target.nightly_cpu_hours for name, target in TARGETS.items()}
    assert "exit 0" not in text and "continue-on-error" not in text, "a target that did not run passes"
    # The log, the artifacts and the cache are public, and a crash is no news for strangers before it is repaired.
    assert "/crashes" not in text and "failure()" not in text and "always()" not in text
    assert set(re.findall(r"path: (.+)", text)) == {"${{ runner.temp }}/nomon-fuzz-work/corpus"}


@pytest.mark.skipif(not RESEARCH_FUZZ.is_dir(), reason="research/ is not in the public repository yet")
def test_recorded_campaigns_prove_twenty_four_cpu_hours_and_zero_crashes():
    summary_path = RESEARCH_FUZZ / "results/campaigns.json"
    assert summary_path.is_file()
    data = json.loads(summary_path.read_text())
    targets = data["targets"]
    assert set(PHASE_A_TARGETS) <= set(targets)
    current_rules = data["current_rules_sha256_16"]
    assert len(current_rules) == 16

    for name in PHASE_A_TARGETS:
        row = targets[name]
        runs = row["runs"]
        assert runs, f"expected recorded runs for {name}"
        assert abs(sum(r["cpu_seconds"] for r in runs) - row["cpu_seconds"]) < 0.01
        assert sum(r["crashes"] for r in runs) == 0 and row["crashes"] == 0
        assert sum(r["execs"] for r in runs) == row["execs"]
        assert max(r["corpus_inputs"] for r in runs) == row["corpus_inputs"]
        assert max(r["edges"] for r in runs) == row["edges"]
        assert any(r["rules_sha256_16"] == current_rules for r in runs)
        # Older runs are of parsers that have changed since. Only these say something about the parsers as they are now.
        now = [r["cpu_seconds"] for r in runs if r["fuzzer_commit"] in data["current_fuzzer_commits"]]
        assert abs(sum(now) - row["current"]["cpu_seconds"]) < 0.01
        for run in runs:
            assert len(run["worker_cpu_seconds"]) == run["workers"]
            assert abs(sum(run["worker_cpu_seconds"]) - run["cpu_seconds"]) < 0.05

    commitment = targets["commitment"]
    assert commitment["cpu_seconds"] >= 86_400
    assert commitment["execs"] > 0
    assert set(commitment["reason_codes_seen"]) >= {
        "C_EARLY",
        "C_FORMAT",
        "C_LATE",
        "C_MISMATCH",
        "C_SECOND",
        "C_UNREGISTERED",
        "C_VERSION",
    }

    for name in ("manifest", "bundle", "wasm"):
        row = targets[name]
        assert row["cpu_seconds"] >= 7_200
        assert row["execs"] > 0
        assert row["corpus_inputs"] > row["seed_inputs"]
