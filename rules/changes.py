"""What a new version of the rules may change, and what needs new code first (SPEC-07, GOV-05).

Finished rounds and running entries keep their version, so two versions are in force at the same time. The engine
handles that for every parameter except the ones below. `rules/freeze.py` and the test suite refuse a version that
changes one of them.
"""

import re
import tomllib
from pathlib import Path

from spec.params import load

ROOT = Path(__file__).resolve().parent.parent
NETWORKS = ("mainnet", "testnet", "localnet")
# A round and every entry in it count blocks, openings and seasons together (docs/decisions.md, D24).
SHARED = ("max_entries", "open_blocks", "round_blocks", "season_error_ppm", "season_rounds")
# The same program reads files of every version, with the limits of the newest.
GROWING = ("max_manifest_bytes", "max_preference_bytes", "max_round_file_bytes")
# The claims of a season hold until it ends.
SEASONAL = ("domain_cap_ppm", "half_support_ppm", "season_step_ppm", "steer_pool_ppm")
# What a report of the runner depends on, beside the program itself (spec/limits.py).
RUN = (
    "fuel_pack_fixed",
    "fuel_pack_per_mib",
    "fuel_unpack_fixed",
    "fuel_unpack_per_mib",
    "guest_memory_bytes",
    "max_compile_seconds",
    "min_fuel_per_second",
)
# `spec/` and the recorders read these once, from the newest file.
TABLES = ("alias", "list", "subnet")


def built_in(root: Path = ROOT) -> tuple[str, ...]:
    """The parameters that the runner is compiled with. One program has one value of each."""
    source = (root / "runner/build.rs").read_text()
    table = re.search(r"const RULES: \[&str; (\d+)\] = \[(.*?)\];", source, re.DOTALL)
    names = re.findall(r'"(\w+)"', table[2]) if table else []
    if not table or len(names) != int(table[1]):
        raise ValueError("runner/build.rs does not list its rules")
    return tuple(names)


def problems(old: Path, new: Path, before: dict, after: dict) -> list[str]:
    """Why `new` cannot follow `old`. The dicts are the entries of the two versions in rules/frozen.json."""
    found = []
    a, b = (tomllib.loads(path.read_text()) for path in (old, new))
    if any(a.get(name) != b.get(name) for name in TABLES) or _sources(a) != _sources(b):
        found.append("lists, aliases, subnets and sources are read from the newest file only")
    redo = before["fuel"] != after["fuel"]
    for network in NETWORKS:
        p, q = load(network, old), load(network, new)
        changed = {name for name in p.keys() | q.keys() if p.get(name) != q.get(name)}
        if fixed := sorted(changed & {*SHARED, *built_in()}):
            found.append(f"{network}: {', '.join(fixed)} cannot differ between versions that run side by side")
        if less := [name for name in GROWING if q.get(name, 0) < p[name]]:
            found.append(f"{network}: {', '.join(less)} would refuse files that are published already")
        if changed & set(SEASONAL) and after["from_round"] % q["season_rounds"]:
            found.append(f"{network}: steering changes only with a season, not in round {after['from_round']}")
        redo |= bool(changed & set(RUN))
    if redo and after["scoring"] == before["scoring"]:
        found.append("a run comes out differently, so [meta] scoring has to rise")
    return found


def _sources(rules: dict) -> dict:
    return {name: domain["sources"] for name, domain in rules["domain"].items()}
