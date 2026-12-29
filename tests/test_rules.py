"""Parameters that depend on each other (SPEC-07), and what a new version of the rules may change.

Every entry of DEPENDS is a relation and a change that has to break it, so a relation that is always true is found too.
All of them run on every frozen version and for every network.
"""

import json
import tomllib

import pytest

from rules.changes import NETWORKS, RUN, built_in, problems
from rules.freeze import check_frozen, freeze
from spec import formats
from spec.cost import unpacker_share
from spec.limits import job_limits
from spec.params import PPM, RULES, load, meta, sources, version_path
from tests.test_spec import _v1_fixture
from vectors.cases import example

ROOT = RULES.parent
MIB = 1 << 20
DAY = 86_400
BLOCK_SECONDS = 12
EPOCH = 360  # blocks between two times that the chain pays out (research/reports/05-chain.md)
SLOWEST_MIB = 8.0  # seconds of one core for a MiB, the dearest domain on our slower machine (research/wasm-cost)
OWNER = {name: tomllib.loads((ROOT / f"deploy/settings/{name}.toml").read_text()) for name in ("mainnet", "testnet")}
POWER = json.loads((ROOT / "research/record-rule/power.json").read_bytes())["cells"]


def rounds_to_prove(domain, gain):
    """The median, with the noise that the study found and 3% of it in common."""
    keys = {"domain": domain, "entries": 1, "gain": gain, "shared": 0.03}
    return next(cell["median_round_if_pass"] for cell in POWER if keys.items() <= cell.items())


def protected(p, rounds):
    """Blocks from an entry just before its cutoff until the chain has paid for a record proven in so many rounds."""
    return (rounds - 1) * p["round_blocks"] + p["publish_block"] + 2 * EPOCH


def longest_job(p):
    return sum(job_limits(kind, 0, p["max_task_bytes"], p)["wall_ms"] / 1_000 for kind in ("pack", "unpack"))


def after_a_month(p):
    return (p["decay_ppb"] / 1e9) ** (30 * DAY / (p["round_blocks"] * BLOCK_SECONDS))


def result_bytes(p):
    row = len(formats.encode(example(formats.FILES["results"][0])))
    return p["max_entries"] * 4 * p["tasks_per_round"] * row


ALL, REAL = NETWORKS, ("mainnet", "testnet")
# name: (networks, relation, a change that breaks it)
DEPENDS = {
    "the blocks of a round follow each other": (
        ALL,
        lambda p, _: (
            0
            < p["open_blocks"]
            <= p["list_block"]
            < p["list_deadline_block"]
            < p["round_blocks"]
            < p["start_block"]
            < p["plan_block"]
            < p["publish_block"]
            < 2 * p["round_blocks"]
        ),
        {"start_block": 1},
    ),
    "a wrong guess of the opening time stays inside the opening window": (
        ALL,
        lambda p, _: p["reveal_reserve_blocks"] < p["open_blocks"],
        {"reveal_reserve_blocks": 10**4},
    ),
    "the three looks at the stake are equally far apart": (
        ALL,
        lambda p, _: p["season_rounds"] % 3 == 0,
        {"season_rounds": 31},
    ),
    "immunity lasts until a 5% gain is proven and paid": (
        REAL,
        lambda p, owner: all(
            protected(p, rounds_to_prove(domain, 0.05)) <= owner["hyperparameters"]["immunity_period"]
            for domain in sources()
        ),
        {"round_blocks": 7_400},
    ),
    "a term is long enough for a 3% gain": (
        ALL,
        lambda p, _: all(rounds_to_prove(domain, 0.03) < p["term_rounds"] for domain in sources()),
        {"term_rounds": 10},
    ),
    "an entry that starts after a record can end before the domain runs dry": (
        ALL,
        lambda p, _: p["sealed_rounds"] + p["term_rounds"] + p["wait_rounds"] < p["dry_rounds"],
        {"dry_rounds": 20},
    ),
    "a drought lasts two seasons": (
        ALL,
        lambda p, _: p["dry_rounds"] >= 2 * p["season_rounds"],
        {"season_rounds": 45},
    ),
    "a gain fades by half in 30 days": (
        REAL,
        lambda p, _: abs(after_a_month(p) - 0.5) < 1e-4,
        {"round_blocks": 3_600},
    ),
    "every hotkey of a full subnet may enter": (
        REAL,
        lambda p, owner: p["max_entries"] >= owner["hyperparameters"]["max_allowed_uids"],
        {"max_entries": 64},
    ),
    "the second mechanism pays the steered part": (
        REAL,
        lambda p, owner: abs(owner["mechanisms"]["split"][1] * PPM / 65_535 - p["steer_pool_ppm"]) < 50,
        {"steer_pool_ppm": 200_000},
    ),
    "a season can move a domain, and no further than its cap": (
        ALL,
        lambda p, _: 0 < p["season_step_ppm"] <= p["domain_cap_ppm"] <= p["steer_pool_ppm"] < PPM,
        {"season_step_ppm": 250_000},
    ),
    "the ladder has steps between margin and cap": (
        ALL,
        lambda p, _: 0 < p["ladder_step_ppm"] <= p["margin_ppm"] < p["cap_ppm"] < p["start_cap_ppm"],
        {"margin_ppm": 300_000},
    ),
    "no bet can lose more than its wealth": (
        ALL,
        lambda p, _: max(p["bets"]) * 2 * p["cap_ppm"] <= PPM,
        {"cap_ppm": 600_000},
    ),
    "screening is shorter than a round": (
        ALL,
        lambda p, _: 0 < p["screen_tasks"] < p["tasks_per_round"],
        {"screen_tasks": 24},
    ),
    "a domain fills its round when one of its sources is quiet": (
        ALL,
        lambda p, _: all(
            len(names) < p["source_max_from"] or (len(names) - 1) * p["source_max"] >= p["tasks_per_round"]
            for names in sources().values()
        ),
        {"source_max": 7},
    ),
    "old projects can fill a round": (
        ALL,
        lambda p, _: p["project_min_days"] < p["young_project_days"] and p["young_projects_max"] < p["tasks_per_round"],
        {"project_min_days": 400},
    ),
    "a large task is smaller than the largest": (
        ALL,
        lambda p, _: 2 * p["sample_bytes"] <= p["large_task_bytes"] < p["max_task_bytes"],
        {"large_task_bytes": 1 << 31},
    ),
    "a run has room for a holder and a challenger on the largest task and on every other": (
        ALL,
        lambda p, _: 2 * (p["tasks_per_round"] * 2 * p["sample_bytes"] + p["max_task_bytes"]) <= p["max_run_bytes"],
        {"max_run_bytes": 1 << 31},
    ),
    "a run on two cores ends before the results are due": (
        REAL,
        lambda p, _: (
            p["max_run_bytes"] / MIB * SLOWEST_MIB / 2 <= (p["publish_block"] - p["start_block"]) * BLOCK_SECONDS
        ),
        {"max_run_bytes": 1 << 36},
    ),
    "the largest job can run three times before the plan": (
        REAL,
        lambda p, _: 3 * longest_job(p) < (p["plan_block"] - p["start_block"]) * BLOCK_SECONDS,
        {"min_fuel_per_second": 10**8},
    ),
    "a bundle is tried again while its window is open": (
        REAL,
        lambda p, _: (
            p["max_first_byte_seconds"] < p["max_bundle_seconds"]
            and 2 * p["max_bundle_seconds"] + 3_600 < p["open_blocks"] * BLOCK_SECONDS
        ),
        {"max_bundle_seconds": 10_000},
    ),
    "a file of a round holds the results of all entries": (
        ALL,
        lambda p, _: result_bytes(p) < p["max_round_file_bytes"],
        {"max_round_file_bytes": 1 << 20},
    ),
    "the largest unpacker fits into a job and costs its miner something": (
        ALL,
        lambda p, _: p["max_unpacker_bytes"] < p["guest_memory_bytes"] and unpacker_share(p["max_unpacker_bytes"], p),
        {"unpacker_share_ppm": 0},
    ),
    "a recorder warns before it stops": (
        ALL,
        lambda p, _: (
            p["record_warn_ppm"] < p["record_stop_ppm"] < PPM
            and p["record_quiet_warn_seconds"] < p["record_quiet_alarm_seconds"]
        ),
        {"record_warn_ppm": 950_000},
    ),
}
VERSIONS = range(1, meta()["version"] + 1)


@pytest.mark.parametrize("name", DEPENDS)
def test_parameters_that_depend_on_each_other(name):
    networks, holds, breaking = DEPENDS[name]
    for network in networks:
        for version in VERSIONS:
            p = load(network, version_path(version))
            assert breaking.keys() <= p.keys()
            assert holds(p, OWNER.get(network)), (network, version)
        assert not holds(p | breaking, OWNER.get(network)), f"{breaking} passes on {network}"


# --- A new version ---


def _second(box, change, **numbers):
    """Version 2 in rules.toml: a changed value and other numbers in [meta]."""
    old = box / "rules/1.toml"
    text = old.read_text()
    wanted = {"version": 2, "from_round": 30, "scoring": 1} | numbers
    edits = [(f"\n{name} = {first} ", f"\n{name} = {wanted[name]} ") for name, first in meta(old).items()]
    for before, after in [*edits, change]:
        assert before in text
        text = text.replace(before, after, 1)
    (box / "rules.toml").write_text(text)


def _value(name, before, after):
    return f"[param.{name}]\nvalue = {before}", f"[param.{name}]\nvalue = {after}"


STEP, FUEL = _value("season_step_ppm", 50, 60), _value("fuel_pack_fixed", "", "1")


@pytest.mark.parametrize(
    ("change", "numbers", "says"),
    [
        (_value("margin_ppm", "10_000", "12_000"), {}, None),
        (_value("round_blocks", "", "1"), {}, "round_blocks cannot differ"),
        (_value("max_functions", "", "1"), {}, "max_functions cannot differ"),
        (_value("max_manifest_bytes", "", "1 # "), {}, "published already"),
        (STEP, {}, None),
        (STEP, {"from_round": 33}, "mainnet: steering changes only with a season"),
        (FUEL, {}, "scoring has to rise"),
        (FUEL, {"scoring": 2}, None),
        (('"BSD-3-Clause"', '"BSD-4-Clause"'), {}, "from the newest file only"),
    ],
)
def test_a_new_version_changes_only_what_two_versions_side_by_side_can_bear(tmp_path, change, numbers, says):
    box = _v1_fixture(ROOT, tmp_path / "box")
    _second(box, change, **numbers)
    if says is None:
        freeze(box)
        check_frozen(box)
    else:
        with pytest.raises(ValueError, match=says):
            freeze(box)


def test_the_check_knows_every_parameter_that_a_job_reads():
    class Reads(dict):
        def __getitem__(self, name):
            read.add(name)
            return super().__getitem__(name)

    read = set()
    for kind in ("check", "pack", "unpack"):
        job_limits(kind, 1, 1, Reads(load("testnet")))
    assert read == set(RUN)
    assert {"max_functions", "max_stack_bytes"} <= set(built_in())


def test_another_fuel_table_needs_another_scoring():
    same = {"from_round": 0, "fuel": "aa" * 32, "scoring": 1}
    assert problems(RULES, RULES, same, same) == []
    assert problems(RULES, RULES, same, same | {"fuel": "bb" * 32}) == [
        "a run comes out differently, so [meta] scoring has to rise"
    ]
    assert problems(RULES, RULES, same, same | {"fuel": "bb" * 32, "scoring": 2}) == []
