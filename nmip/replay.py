"""Judge the stored rounds again: with the rules that held, and with proposed ones (INC-05, TST-06).

    uv run --locked python -m nmip.replay ROUNDS [RULES.toml] > nmip/<number>-replay.json

ROUNDS holds `<network>/<round>/` with the published files, and `inputs.json` (vectors/compare.py). Every round is
judged again by its own rules first, and the program ends with 1 if a file comes out differently.

With RULES.toml the same rounds are judged a second time as if that file had held from the first one on, for rounds
and entries alike. The answer names every hotkey that would have been paid something else. Runs are taken from the
stored results. Where the proposed rules ask for a run that nobody made, the replay ends, and says so: from there on
nobody knows who would have been paid. The claims of steering stay as they were, so a change of steering has to show
its effect in its own reference code, as nmip_0001.py does.
"""

import sys
from collections import Counter
from itertools import chain
from pathlib import Path

from spec.formats import ORDER, rules_hash
from spec.params import domains, load
from spec.records import needed, saving, step
from vectors.cases import payment
from vectors.compare import stored
from vectors.make import raw

KEY = ("domain", "entry", "round", "index")


class NotRun(ValueError):
    """The proposed rules ask for runs that are not among the stored results."""


def _judge(state: dict, facts: dict, given: dict, runs: dict, rules: dict, base: dict[str, int]) -> dict:
    (digest,) = rules
    p, results = rules[digest], []
    bundles = [row | {"rules": digest} for row in facts["bundles"]]
    facts = facts | {"rules": digest, "bundles": bundles, "results": results}
    while jobs := needed(state, facts, rules):
        jobs = {tuple(job[key] for key in KEY): job for job in jobs}
        if missing := jobs.keys() - runs.keys():
            raise NotRun(f"{len(missing)} runs were never made")
        for key, job in jobs.items():
            rival = runs[*key[:1], job["rival"], *key[2:]]["cost"] if job["rival"] else None
            capped = saving(runs[key]["cost"], rival, p["cap_ppm"]) if job["role"] == "challenger" else None
            results.append(runs[key] | job | {"saving_ppm": capped})
    results.sort(key=lambda row: tuple(row[key] for key in ORDER["results"]))
    state, rows = step(state, facts, rules)
    where = (given["owner"], facts["round"], given["block"], given["version_key"])
    paid = payment(state, rows, given["claims"], facts["registered"], facts["team"], *where, p, base)
    return {"state": state, "weights": paid["weights"]}


def _label(row: dict) -> str:
    """`<network>/<round>`. A vector puts the name of its function before it."""
    return row["id"].removeprefix("round-")


def _moved(row: dict, judged: dict) -> list[list]:
    """[mechanism, hotkey, ppm as it was paid, ppm with the proposed rules] of everybody for whom the two differ."""
    before, after = (
        Counter({(plan["mechanism"], line[0]): line[1] for plan in plans for line in plan["rows"]})
        for plans in (row["out"]["weights"], judged["weights"])
    )
    return [[*key, before[key], after[key]] for key in sorted(before | after) if before[key] != after[key]]


def compare(network: str, rows: list[dict], candidate: Path) -> dict:
    """Who would have been paid differently in the rounds of one network, which `stored` gave in their order."""
    rules, base = {rules_hash(candidate): load(network, candidate)}, domains(candidate)
    state, runs, changed, unknown = rows[0]["in"]["before"], {}, {}, None
    for row in rows:
        facts = row["in"]["facts"]
        runs |= {tuple(result[key] for key in KEY): result for result in facts["results"]}
        if facts["void"]:
            continue
        try:
            judged = _judge(state, facts, row["in"], runs, rules, base)
        except ValueError as error:
            unknown = {"from_round": facts["round"], "because": str(error)}
            break
        state = judged["state"]
        if moved := _moved(row, judged):
            changed[_label(row)] = moved
    total: dict[str, Counter] = {}
    for _, hotkey, before, after in chain.from_iterable(changed.values()):
        total.setdefault(hotkey, Counter()).update(before_ppm=before, after_ppm=after)
    return {"network": network, "paid_differently": total, "rounds": changed, "unknown": unknown}


def replay(root: Path, candidate: Path | None) -> tuple[dict, bool]:
    """The report, and whether every stored round came out as it was published."""
    networks: dict[str, list[dict]] = {}
    problems = []
    for row in stored(root):
        if "problem" in row:
            problems.append(row)
        else:
            networks.setdefault(_label(row).split("/")[0], []).append(row)
    report = {"differences": problems, "rounds": sum(map(len, networks.values())), "v": 1}
    if candidate is not None and not problems:
        replays = [compare(network, rows, candidate) for network, rows in networks.items()]
        report |= {"rules": rules_hash(candidate), "replays": replays}
    return report, bool(networks) and not problems


if __name__ == "__main__":
    done, same = replay(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) > 2 else None)
    print(raw(done))
    if not done["rounds"]:
        print("no stored rounds", file=sys.stderr)
    sys.exit(0 if same else 1)
