"""WP-53 controls and counterfactuals. Print Markdown on stdout.

    uv run --locked --with numpy python research/record-rule/attacks.py > research/record-rule/tables.md

Every draw has a fixed seed, so the table comes out the same.
"""

import json
import sys
from collections import Counter
from math import isqrt
from pathlib import Path
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from year import BASE, BURN, HERE, PPM, SEED, YEAR, P, Year, key, sample, years

from spec import records, tasks
from spec.codes import Refused
from spec.cost import cost, unpacker_share
from spec.entries import place
from spec.formats import digest, encode
from spec.rewards import domain_shares

SEAL, SEASON = P["sealed_rounds"], P["season_rounds"]
N = P["tasks_per_round"]


def candidates(count, age, copies=1, honest=48):
    """Synthetic candidate banks. An upstream may publish many versions of the same project."""
    bank = []
    for i in range(honest + count):
        ours = i >= honest
        for version in range(copies if ours else 1):
            bank.append(
                {
                    "source": "pypi" if ours else ("debian", "github", "pypi")[i % 3],
                    "domain": "native",
                    "project": f"{'own' if ours else 'public'}{i}",
                    "published": 1 + version,
                    "first_seen": 1 + version,
                    "project_since": -(age if ours else 800) * tasks.DAY,
                    "version_new": str(version),
                }
            )
    return bank


def select(bank, day, off="none"):
    p = P | ({"project_min_days": 0} if off == "age" else {})
    good = []
    for row in bank:
        try:
            tasks.eligible(row, 0, p)
        except Refused:
            continue
        if off == "one project":
            row = row | {"project": row["project"] + "-" + row["version_new"]}
        good.append(row)
    drawn = tasks.order(good, f"{SEED + day:064x}")
    outcomes = {("native", i): ("ok", 1000) for i in range(len(good))}
    fixed = tasks.fix(drawn, outcomes, 0, p)
    return [drawn["native"][i] for i in fixed["tasks"]["native"]]


def insider(bank, off="none", seed=0):
    draws = [select(bank, seed + day, off) for day in range(SEASON)]
    hits = [[item["project"].startswith("own") for item in daily] for daily in draws]
    return (lambda d, day, i: 750_000 if hits[day][i] else PPM), sum(map(sum, hits))


def contest(off):
    """E14. Each replay changes one protection. The order control uses only the usual within-block draw."""
    change = {"seal": {"sealed_rounds": 0}, "margin": {"margin_ppm": 1}}
    w = Year(**change.get(off, {}))
    bank = candidates(1, 500, copies=80) + candidates(5, 1, honest=0)
    feed, _ = insider(bank, off)
    w.send("inventor", feed)
    w.send("author", 900_000, "w")
    w.send("split1", 950_000, "a")
    order = (lambda row, h, team: place(row | {"block": 0}, h, team)) if off == "order" else place
    with patch.object(records, "place", order):
        w.until(w.p["sealed_rounds"] + 1)
        w.send("copy", 900_000, "w")
        w.send("follower", 890_000, "w")
        w.until(SEASON // 2)
        w.send("split2", 900_000, "a")
        w.until(SEASON)
    if off == "burn":
        # Pay all unearned emission to the current recipients pro rata, if any.
        w.paid.clear()
        for daily in w.history:
            got = w.money(daily)
            mass = got.total() - got[BURN]
            if mass:
                got = Counter({k: v * PPM // mass for k, v in got.items() if k != BURN})
                got[BURN] = PPM - got.total()
            w.paid.update(got)
    return w


def ablations():
    rows = []
    baseline = contest("none")
    for off in ("none", "seal", "order", "margin", "one project", "burn", "age"):
        w = baseline if off == "none" else contest(off)
        rows.append([off, w.recipients(), str(w.paid[BURN]), "same" if w.paid == baseline.paid else "changed"])
    table("## E14, one season", ["Off", "Gross", "Burn", "Against all on"], rows)


def copy_case(delay, extra, queued=False):
    w = Year()
    leader = sample(4000, 50_000)
    entry = w.send("author", leader, "naw", 50_000, state="fetched" if queued else "admitted")
    if delay is not None:
        w.until(delay)
        if extra is not None:
            w.send("copy", lambda d, r, i: leader(d, r, i) - extra * 10_000, "naw", 50_000 + extra * 10_000)
        if queued:
            w.until(delay + SEAL)
            w.change(entry, state="admitted")
    w.until(90)
    return w


def copies():
    rows = []
    alone = copy_case(None, 0)
    waiting = copy_case(SEAL + 1, None, True)
    for label, delay in [("leak", 0), ("leak", 1), ("public", SEAL + 1), ("public", SEAL + 2), ("queue", SEAL + 1)]:
        control = waiting if label == "queue" else alone
        for extra in (0, 1, 2):
            w = copy_case(delay, extra, label == "queue")
            lead, got = w.paid["author"], w.paid["copy"]
            diverted = sum(
                sum(day[d].get(key("author"), 0) for day in control.history)
                > sum(day[d].get(key("author"), 0) for day in w.history)
                for d in BASE
            )
            rows.append(
                [
                    label,
                    str(delay),
                    str(extra),
                    str(lead),
                    str(got),
                    f"{got / (lead + got):.3%}",
                    str(diverted),
                    str(w.false.total()),
                ]
            )
    table(
        f"## Copies, author alone {alone.paid['author']}, queued alone {waiting.paid['author']}",
        ["Access", "Day", "Extra", "Author", "Copy", "Copy share", "Domains diverted", "False"],
        rows,
    )


def annual(w):
    w.until(YEAR)
    return w.paid.total() - w.paid[BURN]


def slices():
    rows = []
    for percent in (5, 10, 20):
        for count, gap in [(1, 0), (2, 30), (2, P["dry_rounds"] - 1), (4, 30), (4, P["dry_rounds"] - 1)]:
            w = Year("n")
            for i in range(count):
                w.until(i * gap)
                w.send(f"k{i}", PPM - percent * 10_000 * (i + 1) // count)
            pay = annual(w)
            if count == 1:
                whole = pay
            rows.append([str(percent), str(count), str(gap), str(pay), f"{pay / whole:.4f}", w.recipients()])
    table("## Releasing a gain in steps", ["Gain %", "Keys", "Gap", "Gross", "Ratio", "Recipients"], rows)


def timing():
    rows = []
    immediate = 0
    for wait in (0, 30, 60, 90, None):
        w = Year("n")
        w.send("prior", 900_000)
        if wait is None:
            wait = SEAL + P["dry_rounds"] - 1 - immediate
        w.until(SEAL + 1 + wait)
        w.send("new", 855_000)
        annual(w)
        # X4(e), as a counterfactual on the same book. Square root in millionths.
        line = w.state["domains"]["native"]["line"]
        at = line[-1]["gains"][0][0]
        if not wait:
            immediate = at
        factor = PPM + min(PPM, isqrt((at - line[1]["gains"][0][0]) * PPM**2 // 60))
        line[-1]["gains"] = [[r, c * factor // PPM, decay] for r, c, decay in line[-1]["gains"]]
        bonus = 0
        for day in range(at, YEAR):
            active = [c | {"gains": [g for g in c["gains"] if g[0] <= day]} for c in line]
            paid, _ = domain_shares(active, w.book, "native", day, True, P | {"standing_ppm": 0})
            bonus += w.money({"native": paid})["new"]
        if wait == 0:
            now, grown = w.paid["new"], bonus
        rows.append(
            [str(wait), str(at), str(w.paid["new"]), f"{w.paid['new'] / now:.4f}", str(bonus), f"{bonus / grown:.4f}"]
        )
    table("## Hold a 5% gain", ["Delay", "Record day", "Gross", "Ratio", "X4(e) gross", "X4(e) ratio"], rows)
    same_holder(immediate - (SEAL + 1))


def same_holder(proof_delay):

    # A holder controls both hotkeys. Start after growth so delaying a challenge
    # cannot add an extra growth round to the first gain.
    rows = []
    ready = SEAL + P["growth_rounds"] + 2
    for share in (P["dry_share_ppm"], PPM):
        for day in (ready, SEAL + P["dry_rounds"] - 1 - proof_delay):
            w = Year("n", dry_share_ppm=share)
            w.send("prior", 900_000)
            w.until(day)
            w.send("new", 855_000)
            total = annual(w)
            if day == ready:
                baseline = total
            rows.append(
                [
                    str(share),
                    str(day),
                    str(w.first["new", "native"] - 1),
                    str(w.paid["prior"]),
                    str(w.paid["new"]),
                    str(total),
                    f"{total / baseline:.4f}",
                ]
            )
    table(
        "## Same holder after growth", ["Dry ppm", "Commit day", "Record day", "Prior", "New", "Total", "Ratio"], rows
    )


def drought():
    w = Year("n")
    w.send("holder", 900_000)
    w.until(SEAL + P["dry_rounds"] - 1)
    w.send("return", 810_000)
    rows = []
    for day in range(w.round, w.round + SEAL + 1):
        w.until(day + 1)
        line = w.state["domains"]["native"]["line"]
        full, _ = domain_shares(line, w.book, "native", day, True, P | {"dry_share_ppm": PPM})
        actual = w.history[day]["native"]
        rows.append(
            [
                str(day),
                str(sum(full.values())),
                str(sum(actual.values())),
                str(sum(full.values()) - sum(actual.values())),
                str(actual.get(key("return"), 0)),
            ]
        )
    table("## D18, native domain ppm", ["Day", "No cut", "Actual", "Extra burn", "Returning gain"], rows)


def repeat(w, way):
    from twice import Miner

    miner = Miner(way, [[900_000] * N] * YEAR, [[950_000] * N] * YEAR, 30)
    miner.w = w
    for day in range(YEAR):
        miner.move()
        for row in w.bundles:
            w.names[row["hotkey"]] = row["hotkey"][1]
            w.truth[row["entry"]] = 100_000
        w.until(day + 1)


def histories():
    from twice import WAYS

    rows = []
    for way in (*WAYS, "predecessor", "keys"):
        w = Year("n")
        if way in WAYS:
            repeat(w, way)
        elif way == "predecessor":
            old = w.send("old", 950_000)
            w.until(10)
            new = w.send("new", 900_000)
            w.until(21)
            w.change(old, state="refused", reason="R_NOT_REBUILT")
            w.until(22)
            w.cost[new] = lambda *_: "X_HASH"
            w.until(23)
            assert w.line() == ["start:native"]
            w.send("retry", 900_000)
        else:
            for i in range(16):
                w.send(f"k{i}", 900_000)
        got = annual(w)
        if way == "keep":
            control = got
        rows.append(
            [way, str(sum(r["kind"] == "record" for r in w.book)), str(got), f"{got / control:.4f}", w.recipients()]
        )
    table("## One author with a 10% gain", ["Strategy", "Records", "Gross", "Ratio", "Recipients"], rows)


def climb(w, ring):
    """Advance only after a win. The first steps of the 10% ramp need more than five days."""
    from itertools import chain, cycle

    for j, v in enumerate(chain(ring, cycle(ring[-6:]))):
        if w.round == YEAR:
            return j
        entry = w.send(f"k{j % 8}", lambda d, r, t, v=v: v[(5 * r + t) % len(v)])
        w.until(min(w.round + SEAL + 1, YEAR))
        while w.round < YEAR and w.line()[-1] != entry and w.entry(entry):
            w.until(w.round + 1)
        if w.line()[-1] != entry:
            return j


def cycles():
    from anchor import condorcet_sequence

    rows = []
    for pct in (10, 20):
        honest = Year("n")
        honest.send("honest", PPM - pct * 10_000)
        control = annual(honest)
        ring = condorcet_sequence(pct / 100)
        for off in (False, True):
            w = Year("n")
            bound = (lambda line: -records.ONE) if off else records.domain_credit
            with patch.object(records, "domain_credit", bound):
                j = climb(w, ring)
                got = annual(w)
            rows.append(
                [
                    str(pct),
                    "off" if off else "on",
                    str(control),
                    str(got),
                    f"{got / control:.4f}",
                    str(j),
                    w.recipients(),
                ]
            )
    table("## Condorcet cycle", ["Gain %", "Start bound", "Honest", "Gross", "Ratio", "Records", "Recipients"], rows)


def refusals():
    from spec.entries import drand_round_at, enter, round_of

    w = Year("n")
    for reason in ("C_LATE", "C_MISMATCH", "F_UNREACHABLE"):
        w.send(reason, 800_000, state="refused", reason=reason)
    try:
        enter([["sealed", "", drand_round_at(2_000_000_000)]], True, False, 2_000_000_000, 12, P)
    except Refused as exc:
        assert exc.code == "C_EARLY"
        w.send(exc.code, 800_000, state="refused", reason=exc.code)
    # A neutral codec saves the cap on even tasks and loses it on odd tasks.
    for code in ("I_TIMEOUT", "I_STACK", "I_HOST", "X_HASH", "X_OUTPUT", "X_UNSTABLE"):
        w.send(code, lambda d, r, i, code=code: code if i % 2 else 750_000)
    # Moving bytes into the unpacker only helps if the scorer fails to charge them.
    charge = unpacker_share(P["max_unpacker_bytes"], P)
    w.send("stuff", cost(PPM - charge, P["max_unpacker_bytes"], P))
    w.send("framing", cost(PPM - charge, 0, P, framing_bytes=charge))
    w.until(SEASON)
    charged = w.state["domains"]["native"]["charged"]["0"]
    assert charged == len(w.bundles)
    assert round_of(1000, 1000, P) == 1
    assert not any(w.paid[n] for n in w.names.values())
    rows = [[n, str(w.paid[n])] for n in w.names.values()]
    table(
        f"## Refusals and stuffing, {charged} places charged, {charge} decoder bytes, cutoff block enters next round",
        ["Case", "Gross"],
        rows,
    )

    w = Year("n")
    entry = w.send("old", 900_000)
    w.until(SEASON)
    w.change(entry, state="refused", reason="F_UNREACHABLE")
    try:
        w.until(SEASON + 1)
    except ValueError as exc:
        assert "does not end the record" in str(exc)
        w.change(entry, state="admitted", reason=None)
    else:
        raise AssertionError("host loss used to end a record")
    w.gone.add(key("old"))
    before = w.paid["old"]
    w.send("replacement", 900_000)
    w.until(SEASON * 2)
    assert w.line()[-1] == entry
    table(
        "## Unreachable host refused as an end, then holder leaves",
        ["Before", "After", "Replacement", "Still holder"],
        [[str(before), str(w.paid["old"] - before), str(w.paid["replacement"]), "old"]],
    )


def upstream():
    rows = []
    for age in (1, 90, 365):
        for count in (1, 5, 20):
            attempts = 20 if (age, count) == (90, 5) else 1
            records_won = hits = pay = 0
            for i in range(attempts):
                w = Year("n")
                feed, selected = insider(candidates(count, age), seed=i * SEASON)
                w.send("upstream", feed)
                w.until(SEASON)
                hits += selected
                records_won += len(w.line()) - 1
                pay += w.paid["upstream"]
            rows.append([str(age), str(count), str(attempts), str(hits), str(records_won), str(pay)])
    table("## Self-publishing", ["Age", "Accounts", "Seasons", "Tasks", "Records", "Gross"], rows)
    bank = candidates(5, 500)
    clipped = [row for row in bank if row["project"].startswith("own") or int(row["project"][6:]) < N - 5]
    lists = {"full": bank, "omit": clipped, "forge": bank + candidates(30, 500, honest=0), "offline": []}
    rows = []
    for label, offered in lists.items():
        w = Year("n")
        if offered:
            feed, hits = insider(offered)
            w.send("insider", feed)
            w.until(SEASON)
        else:
            hits = 0
        changed = digest("candidates", encode(bank)) != digest("candidates", encode(offered))
        rows.append([label, str(len(offered)), str(changed), str(hits), str(w.paid["insider"])])
    table("## One list maker", ["List", "Candidates", "Digest differs", "Insider tasks", "Insider gross"], rows)


def prediction():
    bank = candidates(0, 500)
    guessed = {row["project"] for row in select(bank, -1)}
    draws = [select(bank, day) for day in range(SEASON)]
    w = Year("n")
    w.send("forecast", lambda d, r, i: 950_000 if draws[r][i]["project"] in guessed else 1_050_000)
    w.send("specialist", lambda d, r, i: 800_000 if draws[r][i]["source"] == "pypi" else PPM)
    w.until(SEASON)
    other = Year("n")
    other.send("specialist", PPM)
    other.until(SEASON)
    overlap = sum(row["project"] in guessed for day in draws for row in day)
    early = select([row | {"published": 0} for row in bank], 0)
    flooded = select(bank + candidates(200, 600), 1)
    partners = [
        row | {"project": tasks.project("sn127", "pool", []), "domain": "weights", "source": "sn127"}
        for row in candidates(1, 500, copies=100, honest=0)
    ]
    count = len(tasks.order(partners, f"{SEED:064x}")["weights"])
    table(
        "## Forecast, early updates and floods",
        ["Hits", "Tasks", "Forecast gross", "Specialist gross", "Elsewhere", "Early", "PyPI flood", "Partner projects"],
        [
            [
                str(overlap),
                str(N * SEASON),
                str(w.paid["forecast"]),
                str(w.paid["specialist"]),
                str(other.paid["specialist"]),
                str(len(early)),
                str(sum(x["source"] == "pypi" for x in flooded)),
                str(count),
            ]
        ],
    )


def flash():
    from nomon.preferences import Log, season_file, write
    from spec.steering import snapshot_blocks

    network = {"owner": "owner", "first_cutoff": 1_000_000, "coldkeys": [], "genesis": "0x" + "ab" * 32, "netuid": 1}
    log = Log(network, P)
    log.entries = [
        {"coldkey": k, "block": 1_000_000, "sequence": i, "text": write(network, P, 1_000_000, {"native": PPM})}
        for i, k in enumerate(["owner", "flash"])
    ]
    snapshots = [
        {"block": [block, ""], "stakes": {"owner": 500, "other": 1, "flash": 500 if i == 0 else 0}}
        for i, block in enumerate(snapshot_blocks(1, network["first_cutoff"], P))
    ]
    result = season_file(log, 1, snapshots, {}, {})
    assert result["total"] == "1" and not any(result["claims"].values())


def steering():
    from spec.steering import steer, support

    flash()
    w = Year("n")
    w.send("miner", 900_000)
    annual(w)
    rows = []
    stats = json.loads((HERE.parent / "steering/hotkeys.json").read_text())["subnets"]
    for rank in range(3):
        outcomes = []
        for subnet in stats.values():
            stake = round(subnet["top"][rank] * PPM)
            backing = support({"a": stake, "x": PPM - stake}, {"a": {"native": PPM}}, list(BASE))
            split = {"a": stake // 2, "b": stake - stake // 2, "x": PPM - stake}
            assert backing == support(split, {k: {"native": PPM} for k in "ab"}, list(BASE))
            claims, gross, biggest = {}, 0, 0
            for day, daily in enumerate(w.history):
                if day % SEASON == 0:
                    old = claims.get("native", 0)
                    claims = steer(backing, claims, P)
                    biggest = max(biggest, abs(claims["native"] - old))
                gross += w.money(daily, claims)["miner"]
            assert biggest <= P["season_step_ppm"] and claims["native"] <= P["domain_cap_ppm"]
            outcomes.append((gross - w.paid["miner"], stake, claims["native"], biggest))
        for label, pos in [("median", len(outcomes) // 2), ("max", -1)]:
            extra, stake, claim, step = sorted(outcomes)[pos]
            capital = YEAR * stake
            rows.append(
                [
                    str(rank + 1),
                    label,
                    str(stake),
                    str(claim),
                    str(step),
                    str(extra),
                    str(capital),
                    f"{capital / extra:.2f}" if extra else "never",
                ]
            )
    table(
        f"## E12, {len(stats)} subnets, owner and flash claim zero, split unchanged",
        ["Rank", "Extra", "Stake ppm", "Final claim", "Step", "Extra gross", "Capital", "Years"],
        rows,
    )


def audit():
    rows = []
    for case in ("honest", "blocker", "drop commitment", "false score"):
        w = Year("n")
        if case == "blocker":
            w.send("blocker", PPM)
        if case != "drop commitment":
            w.send("leader", 950_000 if case != "false score" else PPM)
        w.send("other", 960_000)
        w.until(SEASON)
        if case == "honest":
            honest = w
        plans = [w.money(row) for row in w.history]
        same = sum(a == b for a, b in zip(plans[1:], plans[:-1], strict=True))
        rows.append(
            [
                case,
                w.recipients(),
                str(w.first.get(("leader", "native"), "unpaid")),
                str(honest.bundles != w.bundles),
                str(honest.book != w.book),
                str(same),
            ]
        )
    table(
        "## Independent replay",
        ["Case", "Gross", "Leader day", "List differs", "Book differs", "Stale vector matches out of 29"],
        rows,
    )


if __name__ == "__main__":
    from bets import table

    print("# WP-53 replay\n\nGross and burn in millionths of one day. Unlisted miners got zero.")
    for part in (
        ablations,
        refusals,
        audit,
        prediction,
        upstream,
        steering,
        drought,
        timing,
        slices,
        histories,
        cycles,
        copies,
        years,
    ):
        print(part.__name__, file=sys.stderr, flush=True)
        part()
