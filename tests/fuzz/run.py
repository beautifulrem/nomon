"""Command-line runner for single-worker, multi-worker, nightly, and planted-crash fuzzing.

Each worker is a process of its own. It may end or hang with an input, and the input is still kept."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .engine import INPUT_SECONDS, TargetSpec, fuzz_target, left_running, running_file, save_crash
from .targets import TARGETS, ensure_wasm_fuzzer, run_wasm_fuzzer


def _start(target: TargetSpec, own: Path, options: dict, env: dict[str, str]) -> subprocess.Popen[str]:
    cmd = [sys.executable, "-m", "tests.fuzz.run", "--worker", str(os.getpid()), "--target", target.name]
    cmd += ["--workdir", str(own), "--json", str(own / "report.json")]
    for name, value in options.items():
        if value:
            cmd += [f"--{name}"] if value is True else [f"--{name}", str(value)]
    return subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)


def _collect(target: TargetSpec, own: Path, code: int, err: str) -> dict:
    """The report of a worker that has ended, also if an input ended it."""
    report = own / "report.json"
    if report.is_file():
        return json.loads(report.read_text())
    payload = left_running(running_file(own, target.name))
    if payload is None:
        raise RuntimeError(f"a worker for {target.name} ended without a report: {err}")
    return {
        "target": target.name,
        **dict.fromkeys(("cpu_seconds", "execs", "seed_inputs", "loaded_inputs", "edges"), 0),
        "crashes": 1,
        "crash_file": str(save_crash(own / "crashes" / target.name, payload)),
        "crash_trace": err or f"the process ended with {signal.Signals(-code).name if code < 0 else f'code {code}'}",
        "reason_codes_seen": [],
    }


def supervise(
    target: TargetSpec,
    workdir: Path,
    *,
    workers: int = 1,
    runs: int = 0,
    seconds: float = 0.0,
    cpu_seconds: float = 0.0,
    seed: int = 1,
    seeds_only: bool = False,
    replay: Path | None = None,
    input_seconds: int = INPUT_SECONDS,
    env: dict[str, str] | None = None,
) -> dict:
    """Run the workers and put together what they found.

    Each one begins with a copy of the corpus and does not see what the others find, so that its seed repeats its run."""
    if seeds_only or replay is not None:
        workers = 1
    env = os.environ | (env or {})
    if target.kind == "rust":
        env["NOMON_FUZZ_WASM_BIN"] = str(ensure_wasm_fuzzer(workdir))
    wall_start = time.monotonic()
    corpus = workdir / "corpus" / target.name
    corpus.mkdir(parents=True, exist_ok=True)
    started = []
    for idx in range(workers):
        own = workdir / f".worker-{target.name}-{idx}"
        shutil.rmtree(own, ignore_errors=True)
        shutil.copytree(corpus, own / "corpus" / target.name, copy_function=os.link)
        options = {
            "seed": seed + idx * 9973,
            "runs": -(-runs // workers),
            "seconds": seconds,
            "cpu-seconds": cpu_seconds / workers,
            "input-seconds": input_seconds,
            "seeds-only": seeds_only,
            "replay": replay,
        }
        started.append((own, options["seed"], _start(target, own, options, env)))
    errors = [proc.communicate()[1] for _, _, proc in started]

    summaries: list[dict[str, Any]] = []
    for (own, own_seed, proc), err in zip(started, errors, strict=True):
        summary: dict[str, Any] = _collect(target, own, proc.returncode, err) | {"seed": own_seed}
        for kind in ("corpus", "crashes"):
            for file in (own / kind / target.name).glob("[!.]*"):
                (workdir / kind / target.name).mkdir(parents=True, exist_ok=True)
                file.replace(workdir / kind / target.name / file.name)
        if summary["crash_file"]:
            summary["crash_file"] = str(workdir / "crashes" / target.name / Path(summary["crash_file"]).name)
        summaries.append(summary)
        shutil.rmtree(own)
    return {
        "target": target.name,
        "workers": workers,
        "cpu_seconds": sum(s["cpu_seconds"] for s in summaries),
        "wall_seconds": time.monotonic() - wall_start,
        "execs": sum(s["execs"] for s in summaries),
        "seed_inputs": max(s["seed_inputs"] for s in summaries),
        "loaded_inputs": max(s["loaded_inputs"] for s in summaries),
        "corpus_inputs": sum(1 for _ in corpus.glob("[!.]*")),
        "edges": max(s["edges"] for s in summaries),
        "crashes": sum(s["crashes"] for s in summaries),
        "crash_file": next((s["crash_file"] for s in summaries if s["crash_file"]), None),
        "reason_codes_seen": sorted({code for s in summaries for code in s["reason_codes_seen"]}),
        "worker_summaries": summaries,
    }


def verify_planted(names: list[str], workdir: Path, runs: int, seconds: float, seed: int) -> dict:
    results = {}
    for name in names:
        target, env = TARGETS[name], {"NOMON_FUZZ_PLANT": name}
        if supervise(target, workdir / name / "seeds", seeds_only=True, env=env)["crashes"]:
            raise RuntimeError(f"a seed of {name} crashes")
        found = supervise(
            target, workdir / name / "fuzz", runs=runs or 80_000, seconds=seconds or 300.0, seed=seed, env=env
        )
        if not found["crashes"]:
            raise RuntimeError(f"the planted crash of {name} was not found in {found['execs']} runs")
        results[name] = found
    return {"verified": list(results), "targets": results}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", default="all", choices=["all", *TARGETS], help="target name or 'all'")
    parser.add_argument("--workdir", type=Path, required=True, help="untracked directory for corpus and crash files")
    parser.add_argument("--runs", type=int, default=0, help="maximum executions (0 = until time limit)")
    parser.add_argument("--seconds", type=float, default=0.0, help="wall-clock limit in seconds")
    parser.add_argument("--cpu-seconds", type=float, default=0.0, help="CPU-time limit in seconds across workers")
    parser.add_argument("--input-seconds", type=int, default=INPUT_SECONDS, help="limit of one input, in whole seconds")
    parser.add_argument("--workers", type=int, default=1, help="parallel worker processes")
    parser.add_argument("--seed", type=int, default=1, help="PRNG seed")
    parser.add_argument("--seeds-only", action="store_true", help="run committed and cached corpus once")
    parser.add_argument("--replay", type=Path, default=None, help="replay one input file")
    parser.add_argument("--verify-planted", action="store_true", help="assert planted crash discovery")
    parser.add_argument("--json", dest="json_out", type=Path, default=None, help="write JSON report to path")
    parser.add_argument("--worker", type=int, help=argparse.SUPPRESS)  # the process that starts it
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    names = list(TARGETS) if args.target == "all" else [args.target]
    limits = {name: getattr(args, name) for name in ("seconds", "cpu_seconds", "seed", "seeds_only", "replay")}
    limits["input_seconds"] = args.input_seconds
    if args.worker:
        target = TARGETS[args.target]
        run = run_wasm_fuzzer if target.kind == "rust" else fuzz_target
        report = run(target, args.workdir, max_runs=args.runs, starter=args.worker, **limits)
    elif args.verify_planted:
        report = verify_planted(names, args.workdir, args.runs, args.seconds, args.seed)
    else:
        reports = {
            name: supervise(TARGETS[name], args.workdir, workers=args.workers, runs=args.runs, **limits)
            for name in names
        }
        report = reports[names[0]] if len(names) == 1 else {"targets": reports}
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    if args.worker:
        return 0
    if args.verify_planted:
        print(json.dumps({"verified": report["verified"]}))
        return 0
    # The log of the nightly job is public: it names a crash, and the report and the crash file show it.
    crashes = [s for r in reports.values() for s in r["worker_summaries"] if s["crashes"]]
    for crash in crashes:
        digest = Path(crash["crash_file"]).name.removeprefix("crash-") if crash["crash_file"] else None
        print(json.dumps({"target": crash["target"], "sha256": digest, "seed": crash["seed"]}))
    if not crashes:
        print(json.dumps(report, sort_keys=True))
    return 1 if crashes else 0


if __name__ == "__main__":
    raise SystemExit(main())
