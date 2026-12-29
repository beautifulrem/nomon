"""Stage 4, analyse: which kinds of data are one domain, and which domains pass the gates.

Reads results/sizes.jsonl, results/dex.jsonl, market.csv and one number of rules.toml, and nothing else. All that it
prints stands in README.md or REPRODUCE.md, and the study tests check both.

The rule. A kind of data has a skill when one family of special methods makes its patches at least a tenth smaller
than general tools do. Kinds with the same skill are one domain. The domain is paid if its data may be used and its
kinds together have enough publishers.
"""

import csv
import json
import statistics
import tomllib
from math import exp, log
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "study.toml"
SKILLS = {
    "general": ("zstd_patch", "xdelta3", "bsdiff", "hdiff"),
    "native": ("g1", "g2", "g3"),
    "android": ("dex_aware",),
    "numeric": ("xor2", "ulp2", "xor4", "ulp4"),
}
DOMAIN = {"native": "native", "android": "android", "numeric": "weights"}  # a special skill, and its name as a domain
# Each kind of data and its row of market.csv. The tables have this order.
MARKET = {
    "deb": "linux_distro_packages",
    "native": "browsers_native_apps",
    "wheelnat": "pypi_wheels",
    "container": "container_oci_bootc",
    "apk": "mobile_apps",
    "ai_finetune": "ai_full_finetunes",
    "ai_step": "ai_rl_weight_sync",
    "scifloat": "scientific_geo_genomics",
    "firmware": "firmware_embedded_automotive_ota",
    "npm": "npm_packages",
    "wheel": "pypi_wheels",
    "source": "source_trees_git",
    "table": "datasets_tables",
}

Pair = tuple[dict[str, int], int]  # the smallest patch of each family of methods, and the size of the download


def study_config() -> dict:
    """Decision parameters and sourced splits of the domain study (study.toml)."""
    return tomllib.loads(CONFIG.read_text())


def headroom_gate() -> float:
    """The gain over general tools that defines a distinct special skill."""
    return study_config()["gates"]["headroom_ppm"] / 1_000_000


def read(results_dir: Path | None = None) -> dict[str, list[Pair]]:
    base = results_dir or (HERE / "results")
    kinds = {kind: [] for kind in MARKET}
    for line in (base / "sizes.jsonl").read_text().splitlines():
        row = json.loads(line)
        if None in row["size"].values():
            raise SystemExit(f"analyse: {row['kind']}/{row['family']} has a cell that measure could not fill")
        sizes = {
            skill: min(row["size"][m] for m in methods if m in row["size"])
            for skill, methods in SKILLS.items()
            if any(m in row["size"] for m in methods)
        }
        kinds[row["kind"]].append((sizes, row["shipped"]))
    return kinds


def market() -> dict[str, dict[str, str]]:
    with (HERE / "market.csv").open(newline="") as file:
        return {row["domain"]: row for row in csv.DictReader(file)}


def supply_gate() -> int:
    """A round needs this many tasks of a domain, each from another project: so many publishers must exist."""
    rules = tomllib.loads((HERE.parents[1] / "rules.toml").read_text())
    return rules["param"]["tasks_per_round"]["value"]


def mean_log(ratios: list[float]) -> float:
    return exp(statistics.fmean(map(log, ratios)))


def best_skill(pairs: list[Pair]) -> tuple[str | None, float]:
    """The special skill that gains most over general tools on these pairs, and its gain.

    The gain is one minus the geometric mean of (best of general tools and the skill) / (best of general tools).
    """
    gains = {
        skill: 1
        - mean_log([min(sizes.get(skill, sizes["general"]), sizes["general"]) / sizes["general"] for sizes, _ in pairs])
        for skill in DOMAIN
    }
    skill = max(gains, key=gains.get)
    return (skill if gains[skill] > 0 else None), gains[skill]


def publishers(kinds: list[str], rows: dict) -> int:
    """Independent publishers in ten days. Two kinds of one market are counted once."""
    return sum(int(rows[name]["independent_publishers_per_10d"]) for name in dict.fromkeys(MARKET[k] for k in kinds))


def group(kinds: dict[str, list[Pair]], rows: dict, need: int, headroom: float | None = None) -> dict[str, list[str]]:
    """{domain: its kinds}, for the domains that pass every gate this study can test."""
    gate = headroom_gate() if headroom is None else headroom
    found = {}
    for kind, pairs in kinds.items():
        skill, gain = best_skill(pairs)
        if skill and gain >= gate and rows[MARKET[kind]]["licence_ok"] != "no":
            found.setdefault(DOMAIN[skill], []).append(kind)
    return {domain: members for domain, members in found.items() if publishers(members, rows) >= need}


def table(head: list[str], rows: list[list[str]], words: tuple[int, ...] = (0,)) -> list[str]:
    """A Markdown table. The columns `words` hold words, the others numbers."""
    rule = "|" + "".join("---|" if i in words else "---:|" for i in range(len(head)))
    return ["| " + " | ".join(head) + " |", rule, *("| " + " | ".join(row) + " |" for row in rows), ""]


def kinds_table(kinds: dict[str, list[Pair]], rows: dict, found: dict[str, list[str]]) -> list[str]:
    head = ["Kind", "Pairs", "Best patch / shipped, total", "median", *SKILLS]
    head += ["Best special skill", "Its gain over general tools", "Publishers in 10 days", "Domain"]
    out = []
    for kind, pairs in kinds.items():
        best = [min(sizes.values()) for sizes, _ in pairs]
        shipped = [size for _, size in pairs]
        skill, gain = best_skill(pairs)
        cells = []
        for name in SKILLS:
            ratios = [sizes[name] / b for (sizes, _), b in zip(pairs, best, strict=True) if name in sizes]
            cells.append(f"{mean_log(ratios):.2f}" if ratios else "")
        median = statistics.median(b / s for b, s in zip(best, shipped, strict=True))
        domain = next((d for d, members in found.items() if kind in members), "")
        out.append([kind, str(len(pairs)), f"{sum(best) / sum(shipped):.1%}", f"{median:.1%}", *cells])
        out[-1] += [skill or "", f"{gain:.0%}", f"{publishers([kind], rows):,}", domain]
    return table(head, out, (0, 8, 11))


def domains_table(kinds: dict[str, list[Pair]], rows: dict, found: dict[str, list[str]]) -> list[str]:
    head = ["Domain", "Kinds", "Pairs", "Smallest gain of a kind", "Publishers in 10 days", "Licence"]
    out = []
    for domain, members in found.items():
        licence = ", ".join(sorted({rows[MARKET[k]]["licence_ok"] for k in members}))
        gain = min(best_skill(kinds[k])[1] for k in members)
        pairs = sum(len(kinds[k]) for k in members)
        out.append([domain, ", ".join(members), str(pairs), f"{gain:.0%}", f"{publishers(members, rows):,}", licence])
    return table(head, out, (0, 1, 5))


def without_kind(kinds: dict[str, list[Pair]], rows: dict, need: int, found: dict[str, list[str]]) -> list[str]:
    head = ["Kind left out", "Domains", "Domains that go", "Other kinds that lose their domain"]
    out = []
    for kind in kinds:
        rest = group({k: v for k, v in kinds.items() if k != kind}, rows, need)
        gone = [d for d in found if d not in rest]
        moved = [k for d, members in found.items() for k in members if k != kind and k not in rest.get(d, [])]
        out.append([kind, str(len(rest)), ", ".join(gone), ", ".join(moved)])
    return table(head, out, (0, 2, 3))


def without_pair(kinds: dict[str, list[Pair]]) -> list[str]:
    """Every pair is left out once. A kind changes when its skill does, or its side of the headroom gate."""
    head = ["Kind", "Pairs", "Gain", "Lowest gain, one pair left out", "Highest", "Pairs that change the grouping"]
    out, total, gate = [], 0, headroom_gate()

    def verdict(pairs: list[Pair]) -> tuple[str | None, float]:
        skill, gain = best_skill(pairs)
        return (skill if gain >= gate else None), gain

    for kind, pairs in kinds.items():
        whole = verdict(pairs)
        left = [verdict(pairs[:i] + pairs[i + 1 :]) for i in range(len(pairs))]
        changed = sum(skill != whole[0] for skill, _ in left)
        total += changed
        gains = [gain for _, gain in left]
        out.append([kind, str(len(pairs)), f"{whole[1]:.1%}", f"{min(gains):.1%}", f"{max(gains):.1%}", str(changed)])
    count = sum(len(pairs) for pairs in kinds.values())
    return [*table(head, out), f"Of {count} pairs, {total} change the grouping when they are left out.", ""]


def facts(kinds: dict[str, list[Pair]], results_dir: Path | None = None) -> list[str]:
    """Two sentences of README.md that are numbers: on Android bytecode, and on Debian packages."""
    base = results_dir or (HERE / "results")
    code = [json.loads(line) for line in (base / "dex.jsonl").read_text().splitlines()]
    if any(None in row.values() for row in code):
        raise SystemExit("analyse: results/dex.jsonl has a cell that measure could not fill")
    ratios = [row["dex_aware"] / row["raw"] for row in code]
    smaller = sum(ratio < 1 for ratio in ratios)
    saved = [sizes["general"] - min(sizes["native"], sizes["general"]) for sizes, _ in kinds["deb"]]
    general = sum(sizes["general"] for sizes, _ in kinds["deb"])
    bytecode = (
        "Undoing the renumbering of string, type, field and method indices made the bytecode patch smaller in "
        f"{smaller} of {len(code)} apps, by {1 - mean_log(ratios):.0%} in the geometric mean and by up to "
        f"{1 - min(ratios):.0%}."
    )
    debian = (
        f"by total bytes the native engines save {sum(saved) / general:.0%}, "
        f"{max(saved) / sum(saved):.0%} of it on one large package"
    )
    return [bytecode, "", debian, ""]


def report(results_dir: Path | None = None) -> list[str]:
    kinds, rows, need, gate = read(results_dir), market(), supply_gate(), headroom_gate()
    found = group(kinds, rows, need, gate)
    gains = {kind: best_skill(pairs)[1] for kind, pairs in kinds.items()}
    below = max((k for k in kinds if gains[k] < gate), key=gains.get)
    above = min((k for k in kinds if gains[k] >= gate), key=gains.get)
    nearest = (
        f"The nearest kinds are {below} with a gain of {gains[below]:.1%} and {above} with {gains[above]:.1%}: "
        "a headroom gate anywhere between the two gives the same grouping."
    )
    return [
        *kinds_table(kinds, rows, found),
        f"Domains: {len(found)}. Gates: a gain of {gate:.0%}, {need} publishers in ten days, a licence that is not `no`.",
        "",
        *domains_table(kinds, rows, found),
        nearest,
        "",
        *facts(kinds, results_dir),
        *without_kind(kinds, rows, need, found),
        *without_pair(kinds),
    ]


def run(results_dir: Path | None = None) -> bool:
    print("\n".join(report(results_dir)))
    return True
