"""Stage 5, weights: the base weight of every domain, from traffic, price, measured patch size and reach.

One unit of reward pays for one unit of proven log gain (spec/rewards.py), so the fair weight of a
domain is the money that one percent of patch size is worth there each year. That is the money still
spent on update traffic once everybody uses the best patch known today:

    value = bytes * update_share * price * reach * r / ((1 - deployed) + deployed * r)

bytes counts today's traffic, of which a share `deployed` is already patches; r is the measured best
patch as a share of the shipped file. bytes, update_share, price and reach are low / central / high
triples and are drawn from a log-triangular distribution; r is a bootstrap over the measured pairs.

Nothing is typed here that has a source. The domains and their pairs come from analyse.py; bytes, price and
`deployed` from market.csv, whose last column has the address of every source; update_share from table 2 of
../reports/04-market.md. Only `reach` is ours.
"""

import itertools
import json
import random
import tomllib
from math import exp, log
from pathlib import Path

import analyse

HERE = Path(__file__).resolve().parent


def draws_count() -> int:
    return int(analyse.study_config()["weights"]["draws"])


def grid_step() -> int:
    step_ppm = int(analyse.study_config()["weights"]["grid_step_ppm"])
    if step_ppm <= 0 or step_ppm % 10_000 != 0 or 100 % (step_ppm // 10_000) != 0:
        raise ValueError(f"grid_step_ppm must divide 1,000,000 in whole percent steps: {step_ppm}")
    return step_ppm // 10_000


def reach_table() -> dict[str, tuple[float, ...]]:
    return {name: tuple(float(x) for x in triple) for name, triple in analyse.study_config()["reach"].items()}


def market_parts() -> dict[str, float]:
    out = {}
    for name, entry in analyse.study_config()["market_split"].items():
        out[name] = entry["play_updates_per_month"] * entry["months_per_year"] / entry["all_store_updates_per_year"]
    return out


def scenarios_table() -> dict[str, dict[str, float]]:
    return {
        name: {market: float(factor) for market, factor in factors.items()}
        for name, factors in analyse.study_config()["scenarios"].items()
    }


def update_shares() -> dict[str, tuple[float, ...]]:
    """Table 2 of the market report: the share of the bytes that go to somebody who has an older version."""
    report = HERE.parent / "reports/04-market.md"
    # The public study ships just the seven relevant rows. Check them against the source here.
    public = {k: tuple(v) for k, v in json.loads((HERE / "update-shares.json").read_text()).items()}
    if not report.exists():
        return public
    found, reach = {}, reach_table()
    for line in report.read_text().splitlines():
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) > 4 and cells[1] in reach and all(cell.count(" / ") == 2 for cell in cells[2:5]):
            found[cells[1]] = tuple(float(x) for x in cells[3].split(" / "))
    if found != public:
        raise ValueError("update-shares.json differs from the market report")
    return found


def inputs(found: dict[str, list[str]], rows: dict) -> dict[str, dict[str, tuple]]:
    """{domain: {market: (bytes in EB, update share, price, deployed, reach)}}, the markets in the order of market.csv."""
    shares, parts, reach, out = update_shares(), market_parts(), reach_table(), {}
    for domain, members in found.items():
        wanted = {analyse.MARKET[kind] for kind in members}
        out[domain] = {}
        for name in filter(wanted.__contains__, rows):
            row, part = rows[name], parts.get(name, 1.0)
            traffic = tuple(float(row[c]) / 1e18 * part for c in ("bytes_per_year_low", "bytes_central", "bytes_high"))
            price = tuple(float(row[c]) for c in ("usd_per_gb_low", "usd_per_gb_central", "usd_per_gb_high"))
            out[domain][name] = (traffic, shares[name], price, float(row["delta_already_deployed"]), reach[name])
    return out


def draw(rng: random.Random, triple: tuple[float, ...]) -> float:
    lo, mid, hi = map(log, triple)
    return exp(rng.triangular(lo, hi, mid))


def value(size: float, share: float, price: float, deployed: float, reach: float, r: float) -> float:
    return size * 1e9 * share * price * reach * r / ((1 - deployed) + deployed * r)


def ratio(picks: list[tuple[int, int]]) -> float:
    return sum(best for best, _ in picks) / sum(shipped for _, shipped in picks)


def draws(pairs: dict[str, list], markets: dict[str, dict[str, tuple]], seed: int) -> dict[str, list[dict[str, float]]]:
    """Random values of every market: {domain: [{market: value}, ...]}."""
    rng, n = random.Random(seed), draws_count()
    out = {d: [] for d in markets}
    for _ in range(n):
        for d, rows in markets.items():
            r = ratio([rng.choice(pairs[d]) for _ in pairs[d]])
            out[d].append(
                {
                    m: value(draw(rng, b), draw(rng, u), draw(rng, p), dep, draw(rng, reach), r)
                    for m, (b, u, p, dep, reach) in rows.items()
                }
            )
    return out


def shares(values: dict[str, list[dict[str, float]]], factors: dict[str, float]) -> dict[str, list[float]]:
    """Share of the total for each domain in every draw."""
    v = {d: [sum(x * factors.get(m, 1) for m, x in one.items()) for one in many] for d, many in values.items()}
    total = [sum(t) for t in zip(*v.values(), strict=True)]
    return {d: [x / t for x, t in zip(many, total, strict=True)] for d, many in v.items()}


def loss(mean: dict[str, float], w: dict[str, float]) -> float:
    """How far weights w fall short of the best weights when the true mean shares are `mean`.

    With logarithmic returns to effort, the best weights are the mean shares themselves.
    """
    return sum(m * log(m / w[d]) for d, m in mean.items())


def grid(names: list[str], step: int | None = None):
    """Every way to give each domain a multiple of the configured grid step."""
    step = grid_step() if step is None else step
    for first in itertools.product(range(step, 100, step), repeat=len(names) - 1):
        if sum(first) < 100:
            yield dict(zip(names, (x / 100 for x in (*first, 100 - sum(first))), strict=True))


def inputs_table(markets: dict[str, dict[str, tuple]]) -> list[str]:
    head = ["Domain", "Row of market.csv", "Exabytes a year", "Update share", "Dollars per gigabyte"]
    head += ["Patches already", "Reach"]
    out = []
    for domain, rows in markets.items():
        for name, (traffic, share, price, deployed, reach) in rows.items():
            triples = [" / ".join(f"{x:.3g}" for x in triple) for triple in (traffic, share, price)]
            out.append([domain, name, *triples, f"{deployed:.0%}", " / ".join(f"{x:.3g}" for x in reach)])
    return analyse.table(head, out, (0, 1))


def sources(markets: dict[str, dict[str, tuple]], rows: dict) -> list[str]:
    """Where every number of the inputs comes from."""
    parts = market_parts()
    text = (
        "Each triple is low / central / high. Exabytes, dollars and the share that is already sent as patches are read "
        "from `market.csv`; the next table has its grades and its sources. The update share is read from table 2 of "
        f"`../reports/04-market.md`. Android apps are the {parts['mobile_apps']:.1%} of `mobile_apps` that Google Play "
        "has of all app updates (section 3.7 of that report). Reach has no source: it is our own judgement."
    )
    out = []
    for name in (name for of_domain in markets.values() for name in of_domain):
        grades = dict(grade.split("=") for grade in rows[name]["confidence"].split(";"))
        addresses = rows[name]["sources"].replace(";", ", ")
        out.append([name, grades["bytes"], grades["price"], grades["delta"], addresses])
    head = ["Row of market.csv", "Exabytes", "Dollars", "Patches already", "Sources"]
    return [text, "", *analyse.table(head, out, tuple(range(len(head))))]


def choose(kinds: dict[str, list], rows: dict, seed: int) -> tuple[dict[str, float], dict, dict, dict, dict]:
    """The weights, and what they come from: pairs and markets of each domain, shares and mean shares by scenario."""
    found = analyse.group(kinds, rows, analyse.supply_gate())
    pairs = {
        d: [(min(sizes.values()), shipped) for k in members for sizes, shipped in kinds[k]]
        for d, members in found.items()
    }
    markets = inputs(found, rows)
    values = draws(pairs, markets, seed)
    n = draws_count()
    by_scenario = {name: shares(values, factors) for name, factors in scenarios_table().items()}
    means = {name: {d: sum(v) / n for d, v in s.items()} for name, s in by_scenario.items()}
    pick = min(grid(list(found)), key=lambda w: max(loss(m, w) for m in means.values()))
    return pick, pairs, markets, by_scenario, means


def report(seed: int = 1, results_dir: Path | None = None) -> tuple[list[str], dict[str, float]]:
    """The tables, and the weights."""
    rows, n = analyse.market(), draws_count()
    pick, pairs, markets, by_scenario, means = choose(analyse.read(results_dir), rows, seed)
    chosen = []
    for d, s in by_scenario["as stated"].items():
        q = sorted(s)
        interval = f"{q[n // 20]:.0%} to {q[-n // 20]:.0%}"
        chosen.append([d, str(len(pairs[d])), f"{ratio(pairs[d]):.1%}", f"{means['as stated'][d]:.0%}", interval])
        chosen[-1].append(f"**{pick[d]:.0%}**")
    if_true = [[name, *(f"{x:.0%}" for x in m.values()), f"{loss(m, pick):.1%}"] for name, m in means.items()]
    lines = [
        *inputs_table(markets),
        *sources(markets, rows),
        *analyse.table(["Domain", "Pairs", "Best patch / shipped", "Mean share", "5% to 95%", "Weight"], chosen),
        *analyse.table(["If this is true", *pick, "Loss of the chosen weights"], if_true),
    ]
    return lines, pick


def without_pair(seed: int, pick: dict[str, float], results_dir: Path | None = None) -> str:
    """Every pair of a paid domain is left out once. The pairs that move the weights, and the weights without them."""
    base = results_dir or (HERE / "results")
    kinds, rows = analyse.read(results_dir), analyse.market()
    names = {kind: [] for kind in kinds}  # in the order in which read() has the pairs
    for row in map(json.loads, (base / "sizes.jsonl").read_text().splitlines()):
        names[row["kind"]].append(f"{row['kind']}/{row['family']}")
    count, moved = 0, ""
    for kind in itertools.chain(*analyse.group(kinds, rows, analyse.supply_gate()).values()):
        for i, name in enumerate(names[kind]):
            count += 1
            other = choose({**kinds, kind: kinds[kind][:i] + kinds[kind][i + 1 :]}, rows, seed)[0]
            if other != pick:
                moved += f"; without {name} the weights are " + ", ".join(f"{d} {w:.0%}" for d, w in other.items())
    return f"Each of the {count} pairs was left out once{moved or ', and the weights stayed'}."


def run(seed: int, each_pair: bool, results_dir: Path | None = None) -> bool:
    """Print the report, and say whether rules.toml holds the weights that come out."""
    lines, pick = report(seed, results_dir)
    rules = tomllib.loads((HERE.parents[1] / "rules.toml").read_text())["domain"]
    ours = {d: round(w * 1_000_000) for d, w in pick.items()}
    same = ours == {d: entry["weight_ppm"] for d, entry in rules.items()}
    print("\n".join(lines))
    if each_pair:
        print(without_pair(seed, pick, results_dir) + "\n")
    print("Weights in ppm:", ", ".join(f"{d} {w:,}" for d, w in ours.items()) + ".", end=" ")
    print("rules.toml has the same." if same else "rules.toml has OTHER weights: do not change it, report it.")
    return same
