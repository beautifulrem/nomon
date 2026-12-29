"""Check a season file against its log and compare base weights without applying a change.

uv run --locked python -m nomon.season STAKES INPUT OUTPUT_PREFIX
"""

import argparse
import json
import re
import tomllib
from fractions import Fraction
from pathlib import Path

from nomon.preferences import Log, owners_then, season_file
from spec.formats import DOMAINS, check, digest, dump, encode
from spec.params import PPM, RULES, domains, load
from spec.rewards import UNIT, shares
from spec.steering import mechanism_vectors, snapshot_blocks
from spec.weights import hotkey_weights

NETWORKS = RULES.with_name("networks.toml")
VECTOR = dict.fromkeys(DOMAINS, "ppm")
STUDY = {key: {"headroom_ppm": "ppm", "value_ppm": "ppm", "supply": "int"} for key in DOMAINS}
CODEC = {"hotkey": "account?", "gains": [["int", "int", "int"]]}


def _read_stakes(source, network):
    file = source.get("stakes", source)
    raw = dump("stakes", file)
    if "stakes" in source:
        reads = source["reads"]
        if (
            source["netuid"] != network["netuid"]
            or len(reads) != len(network["endpoints"])
            or {r["endpoint"] for r in reads} != set(network["endpoints"])
            or any(r["stakes_sha256"] != digest("stakes", raw) for r in reads)
        ):
            raise ValueError("season reads disagree")
    return file


def _check_log(file, log, previous):
    """Only the minima survive in stakes.json. Check everything downstream of those minima."""
    held = {r["coldkey"]: r["alpha"] for r in file["rows"]}
    miners = {r["coldkey"]: set(r["mines"]) for r in file["rows"]}
    minima = [{"block": b, "stakes": held} for b in file["blocks"]]
    if season_file(log, file["season"], minima, miners, previous, owners_then(log.network, file)) != file:
        raise ValueError("stakes disagree with the log, owners or previous claims")


def _sample(row, tasks):
    check({"status": "text", "tasks": "int", "headroom_ppm": "ppm?"}, row)
    if row["status"] == "insufficient":
        if row["tasks"] or row["headroom_ppm"] is not None:
            raise ValueError("insufficient domain with tasks")
        return 0
    if row["status"] not in ("active", "dry") or row["tasks"] != tasks or row["headroom_ppm"] is None:
        raise ValueError("incomplete domain summary")
    return tasks * row["headroom_ppm"]


def _inputs(d, rounds, old, tasks, value):
    rows = [r["domains"][d] for r in rounds]
    total = sum(_sample(r, tasks) for r in rows)
    supply = sum(r["tasks"] for r in rows)
    return {
        "headroom_ppm": total // supply if supply else old["headroom_ppm"],
        "value_ppm": value,
        "supply": supply,
        "dry": sum(r["status"] == "dry" for r in rows),
        "insufficient": sum(r["status"] == "insufficient" for r in rows),
    }


def _estimate(study, inputs):
    """Revalue the study's robust allocation by remaining patch size. Apportion the last ppm by remainder."""
    if min(row["headroom_ppm"] for row in study.values()) == 0:
        raise ValueError("study headroom must be positive")
    mass = {d: Fraction(row["value_ppm"] * row["headroom_ppm"], study[d]["headroom_ppm"]) for d, row in inputs.items()}
    total = sum(mass.values())
    if not total:
        raise ValueError("no measured headroom")
    exact = {d: x * PPM / total for d, x in mass.items()}
    out = {d: int(x) for d, x in exact.items()}
    for d in sorted(DOMAINS, key=lambda d: out[d] - exact[d])[: PPM - sum(out.values())]:
        out[d] += 1
    return out


def _plans(base, previous, p, paid, r):
    plans = []
    for vector in mechanism_vectors(base, previous, p):
        payouts = hotkey_weights(paid, vector, r["registered"], r["owner"])
        burned = payouts.pop(r["owner"], 0)
        plans.append({"domains": vector, "payouts": payouts, "burned": burned})
    return plans


def _payouts(r, p):
    if "owner" in r and r["owner"] is None:
        raise ValueError(f"round {r['round']} burned nothing, and no context.json beside the rounds names its owner")
    check("account", r.get("owner"), "replay owner")
    check(["account"], r.get("registered"), "replay registered")
    check({key: [CODEC] for key in DOMAINS}, r.get("lines"), "replay lines")
    paid = {}
    for d, line in r["lines"].items():
        for codec in line:
            for since, _, decay in codec["gains"]:
                if r["domains"][d]["status"] == "dry":
                    raise ValueError("dry domain with live gains")
                if codec["hotkey"] is None or since > r["round"] or decay > UNIT:
                    raise ValueError("impossible gain in replay")
        paid[d] = shares(line, r["round"], p)[0]
    return paid


def _replay(rounds, base, proposed, previous, p):
    if not rounds:
        raise ValueError("a change over five points needs replay data")
    replay = []
    for r in rounds:
        if "stays" in r:  # a void round, with the round whose weights stay
            if any(row["tasks"] for row in r["domains"].values()):
                raise ValueError("void round with tasks")
            replay.append({"round": r["round"], "stays": r["stays"]})
            continue
        paid = _payouts(r, p)
        replay.append(
            {
                "round": r["round"],
                "old": _plans(base, previous, p, paid, r),
                "new": _plans(proposed, previous, p, paid, r),
            }
        )
    return replay


def _targets(data, estimate, version):
    targets = {"estimate": estimate}
    if "proposal" in data:
        proposal = data["proposal"]
        check({"nmip": "text", "version": "int", "base": VECTOR}, proposal)
        if not re.fullmatch(r"NMIP-[1-9][0-9]*", proposal["nmip"]) or proposal["version"] <= version:
            raise ValueError("expected a versioned NMIP")
        if sum(proposal["base"].values()) != PPM:
            raise ValueError("proposed weights must sum to one")
        targets["proposal"] = proposal["base"]
    return targets


def _previous(previous, season, log):
    if previous is None or previous["season"] + 1 != season:
        raise ValueError("missing or wrong previous season")
    dump("stakes", previous)
    claims = previous["claims"]
    check(VECTOR, claims)
    if max(claims.values()) > log.p["domain_cap_ppm"] or sum(claims.values()) > log.p["steer_pool_ppm"]:
        raise ValueError("invalid prior claims")
    blocks = snapshot_blocks(season - 1, log.network["first_cutoff"], log.p)
    if [n for n, _ in previous["blocks"]] != blocks:
        raise ValueError("prior claims are from a different schedule")
    return claims


def _summarize(season, rounds, old, study, p):
    count = p["season_rounds"]
    for r in rounds:
        check("int", r["round"])
    if [r["round"] for r in rounds] != list(range((season - 1) * count, season * count)):
        raise ValueError("expected every round of the previous season in order")
    if any(set(r["domains"]) != set(DOMAINS) for r in rounds):
        raise ValueError("missing or unknown domain")
    schema = STUDY if season == 1 else {d: row | {"dry": "int", "insufficient": "int"} for d, row in STUDY.items()}
    check(schema, old["inputs"])
    return {d: _inputs(d, rounds, old["inputs"][d], p["tasks_per_round"], study[d]["value_ppm"]) for d in DOMAINS}


def report(source: dict, data: dict, networks: Path = NETWORKS) -> dict:
    """Season N uses the finalized stakes for N and the completed rounds and claims of N-1."""
    name, rounds, study = data["network"], data["rounds"], data["study"]
    network = tomllib.loads(networks.read_text())[name]
    p, base = load(name), domains()
    version = tomllib.loads(RULES.read_text())["meta"]["version"]
    check(STUDY, study)
    if sum(r["value_ppm"] for r in study.values()) != PPM:
        raise ValueError("invalid study allocation")
    file = _read_stakes(source, network)
    season = file["season"]
    log = Log(network, p, data["preferences"])
    if season:
        old = data["old"]
        claims = _previous(old["stakes"], season, log)
        inputs = _summarize(season, rounds, old, study, p)
    else:
        if rounds or "old" in data:
            raise ValueError("season zero has no prior season")
        claims, inputs = {}, study
        old = {"inputs": study, "stakes": None}
    _check_log(file, log, claims)
    estimate = _estimate(study, inputs)
    replay = {}
    for label, target in _targets(data, estimate, version).items():
        if any(abs(base[d] - target[d]) > p["season_step_ppm"] for d in DOMAINS):
            replay[label] = _replay(rounds, base, target, claims, p)
    return {
        "network": name,
        "netuid": network["netuid"],
        "season": season,
        "rules_version": version,
        "study": study,
        "old": old,
        "new": {"inputs": inputs, "stakes": file},
        "base": base,
        "estimate": estimate,
        "proposal": data.get("proposal"),
        "replay": replay,
    } | ({"unchecked": data["unchecked"]} if "unchecked" in data else {})


def _table(side, snapshot):
    stakes = snapshot["stakes"]
    lines = [
        "",
        f"## {side.title()} inputs",
        "",
        "| Domain | Headroom | Value | Supply | Dry | Insufficient | Support (rao) | Claim ppm |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for d in DOMAINS:
        x = snapshot["inputs"][d]
        lines.append(
            f"| {d} | {x['headroom_ppm']} | {x['value_ppm']} | {x['supply']} | {x.get('dry', '–')} "
            f"| {x.get('insufficient', '–')} | {stakes['support'][d] if stakes else '–'} "
            f"| {stakes['claims'][d] if stakes else '–'} |"
        )
    if stakes:
        marks = [r["coldkey"] + " " + ", ".join(r["mines"]) for r in stakes["rows"] if r["mines"]]
        lines.extend(
            [
                "",
                "Final blocks " + ", ".join(str(b[0]) for b in stakes["blocks"]),
                "",
                f"Eligible alpha in rao {stakes['total']}",
                "",
                "Excluded owners " + ", ".join(stakes["excluded"]),
                "",
                "Also mining " + (" · ".join(marks) or "none"),
            ]
        )
    return lines


def markdown(result: dict) -> str:
    n = result["season"]
    lines = [
        f"# Season {n} · {result['network']}",
        "",
        "Study baseline before the first round (index 0). Supply counts measured pairs."
        if not n
        else f"Completed rounds of season {n - 1}. Supply counts tasks.",
        "",
        f"The rules.toml of this checkout has version {result['rules_version']}. Estimates and proposals change no weights.",
        "Headroom is patch bytes per million shipped. Value is the study allocation in ppm.",
        "",
        "| Domain | Base ppm | Estimate ppm |",
        "|---|---:|---:|",
    ]
    for d in DOMAINS:
        lines.append(f"| {d} | {result['base'][d]} | {result['estimate'][d]} |")
    if unchecked := result.get("unchecked"):
        lines.extend(["", "Not checked for this report:", "", *(f"- {line}" for line in unchecked)])
    for side in ("old", "new"):
        lines.extend(_table(side, result[side]))
    if result["proposal"]:
        lines.extend(["", "## Proposal", "", json.dumps(result["proposal"], sort_keys=True)])
    for name, replay in result["replay"].items():
        lines.extend(
            [
                "",
                f"## Replay of {name} (ppm)",
                "",
                "| Round | Mechanism | Case | Domains | Hotkeys | Burned |",
                "|---|---|---|---|---|---:|",
            ]
        )
        for r in replay:
            if "stays" in r:
                kept = "no round before it" if r["stays"] is None else f"the weights of round {r['stays']} stay"
                lines.append(f"| {r['round']} | – | void | {kept} |  |  |")
                continue
            for side in ("old", "new"):
                for i, plan in enumerate(r[side]):
                    lines.append(
                        f"| {r['round']} | {i} | {side} | {json.dumps(plan['domains'], sort_keys=True)} "
                        f"| {json.dumps(plan['payouts'], sort_keys=True)} | {plan['burned']} |"
                    )
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("stakes", "inputs", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--networks", type=Path, default=NETWORKS, help="another networks.toml, for a local chain")
    args = parser.parse_args(argv)
    result = report(json.loads(args.stakes.read_bytes()), json.loads(args.inputs.read_bytes()), args.networks)
    outputs = {".json": encode(result), ".md": markdown(result).encode()}
    for suffix in outputs:
        path = args.output.with_suffix(suffix)
        if path.exists() and path.samefile(RULES):
            raise ValueError("cannot overwrite rules.toml")
    for suffix, content in outputs.items():
        args.output.with_suffix(suffix).write_bytes(content)


if __name__ == "__main__":
    main()
