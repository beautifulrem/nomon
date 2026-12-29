"""The domain study from one command.

    uv run --locked --group study python research/domain-study/run.py --cache DIR [stage ...]

Stages, in this order when none is named: fetch, tools, measure, analyse, weights. The last two need no cache.
"""

import argparse
import importlib
import os
import sys
from pathlib import Path

STAGES = ("fetch", "tools", "measure", "analyse", "weights")
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]


def load_pairs(path: Path, roots: list[Path]) -> set[tuple[str, str]]:
    """Read and validate a --pairs file confined to the repository or cache."""
    resolved = path.resolve()
    if not any(resolved.is_relative_to(root) for root in roots):
        raise ValueError(f"--pairs path must lie inside the repository or cache: {path}")
    if not resolved.is_file():
        raise ValueError(f"--pairs file not found: {path}")
    wanted: set[tuple[str, str]] = set()
    for raw in resolved.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        kind, sep, family = line.partition("/")
        if not sep or not kind or not family:
            raise ValueError(f"bad pair entry in {path}: {line}")
        wanted.add((kind, family))
    if not wanted:
        raise ValueError(f"--pairs file is empty: {path}")
    fetch = importlib.import_module("fetch")
    known = {(p["domain"], p["family"]) for p in fetch.lines(fetch.PAIRS)}
    if unknown := sorted(f"{k}/{f}" for k, f in wanted - known):
        raise ValueError("unknown pairs: " + ", ".join(unknown))
    return wanted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("stages", nargs="*", metavar="stage", help="some of: " + " ".join(STAGES))
    parser.add_argument(
        "--cache",
        type=Path,
        default=os.environ.get("NOMON_STUDY_CACHE"),
        help="folder for downloads and tools; or the variable NOMON_STUDY_CACHE",
    )
    parser.add_argument("--pairs", type=Path, help="a file with one kind/family a line: fetch and measure only these")
    parser.add_argument(
        "--check", action="store_true", help="fetch nothing: only say which files of the cache are the pinned ones"
    )
    parser.add_argument("--jobs", type=int, default=2, help="pairs that are measured at the same time")
    parser.add_argument(
        "--seed", type=int, default=1, help="of the random draws of the weights; the tables are of seed 1"
    )
    parser.add_argument(
        "--each-pair", action="store_true", help="also give the weights without each single pair; takes two minutes"
    )
    parser.add_argument(
        "--cross-platform",
        action="store_true",
        help="allow non-reference compilers by writing measured results to --out (default DIR/cross-platform) instead of results/",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="folder inside the repository or cache for measured sizes.jsonl and dex.jsonl (never overwrites results/)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        help="explicit read-only authorized data root (default DIR/data); symlinks outside it are refused",
    )
    args = parser.parse_args(argv)
    stages = args.stages or STAGES
    if unknown := set(stages) - set(STAGES):
        parser.error(f"no such stage: {' '.join(sorted(unknown))}")
    if args.jobs < 1:
        parser.error("--jobs must be at least 1")
    if args.cache is None and set(stages) & {"fetch", "tools", "measure"}:
        parser.error("fetch, tools and measure need --cache or NOMON_STUDY_CACHE")
    cache = args.cache and Path(args.cache).resolve()
    roots = [REPO, *([cache] if cache is not None else [])]
    out_dir = None
    if args.out is not None:
        out_dir = args.out.resolve()
        if not any(out_dir.is_relative_to(root) for root in roots):
            parser.error(f"--out path must lie inside the repository or cache: {args.out}")
        if out_dir == (HERE / "results").resolve():
            parser.error("--out may not point to committed results/")
    elif args.cross_platform and cache is not None:
        out_dir = cache / "cross-platform"
    data_dir = args.data_dir and args.data_dir.resolve()
    try:
        wanted = load_pairs(args.pairs, roots) if args.pairs is not None else None
    except ValueError as err:
        parser.error(str(err))
    arguments = {
        "fetch": ((cache, wanted, args.check), {"data_dir": data_dir}),
        "tools": ((cache,), {}),
        "measure": (
            (cache, wanted, args.jobs),
            {"cross_platform": args.cross_platform, "out_dir": out_dir, "data_dir": data_dir},
        ),
        "analyse": ((), {"results_dir": out_dir}),
        "weights": ((args.seed, args.each_pair), {"results_dir": out_dir}),
    }
    for stage in STAGES:  # a module is loaded only for its stage: the last two run without numpy
        if stage in stages:
            pos, kw = arguments[stage]
            if not importlib.import_module(stage).run(*pos, **kw):
                print(f"run: the stage {stage} failed", file=sys.stderr)
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
