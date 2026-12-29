"""Write into the pages what they take from networks.toml, state.toml and claims.toml (DOC-08, DOC-11, DOC-14).

    uv run deploy/pages.py           writes every generated part; tests/test_pages.py fails when one is out of date
    uv run deploy/pages.py --site    prints what website/build.mjs needs for the pages of the rounds, as one JSON object
                                     (--rounds FOLDER takes the round folders from there)

A generated part stands between two comments, `begin` and `end` with its name. Nobody types inside one, and
tests/test_pages.py refuses a NetUID, a state or a count that stands outside, on every page that is published.
"""

import argparse
import json
import re
import subprocess
import sys
import tomllib
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from deploy import reference, round_page, rounds, wiki
from deploy.reference import table
from deploy.state import SET_ONCE

PART = re.compile(r"(<!-- begin ([\w-]+) -->)(.*?)(<!-- end \2 -->)", re.DOTALL)
SAID_IN = {"README.md": "README", "docs/judges.md": "judging guide", "website/src/index.html": "home page"}
REQUIRED_PARTS = {
    "README.md": ["status"],
    "docs/judges.md": ["status", "counts", "steps", "criteria", "numbers", "ours"],
    "docs/open.md": ["status", "counts", "open", "limits"],
    "website/src/index.html": ["state", "state"],
    "docs/index.md": ["status", "waiting"],
    "docs/status.md": ["status", "counts", "features"],
    "docs/networks.md": ["status", "networks"],
    "docs/concepts/round.md": ["timeline"],
    "docs/concepts/scoring.md": ["scoring-params", "provable-gain"],
    "docs/concepts/emission.md": ["emission-status", "epoch", "small-pool"],
    "docs/governance.md": ["special-rights-holders"],
    "docs/monitoring.md": ["metrics"],
    "docs/live.md": ["status", "live"],
    "docs/rounds.md": ["rounds", "trial"],
    "docs/questions.md": ["questions"],
    "docs/concepts/domains.md": ["domains"],
    "docs/concepts/steering.md": ["steering-curve", "rules-steering"],
    "website/src/calculate.html": ["calculator"],
    "website/src/check-round.html": ["rounds-address"],
    "docs/wiki/index.md": ["wiki-map"],
    "docs/wiki/native.md": ["update-examples"],
    "docs/wiki/android.md": ["dex"],
    "docs/wiki/attacks.md": ["defences"],
    "docs/wiki/record-rule.md": ["provable-gain"],
    "docs/wiki/studies.md": ["studies", "failures"],
    "docs/mine/index.md": ["miner-income"],
    "docs/mine/submit.md": ["rules-submission"],
    "docs/validate/recompute.md": ["trial"],
    "docs/validate/index.md": ["stake-income"],
    "docs/steer/index.md": ["stake-income"],
    "docs/spec/index.md": ["vectors"],
    "docs/spec/submission.md": ["rules-submission", "rules-bundle"],
    "docs/spec/question-selection.md": ["rules-selection"],
    "docs/spec/sandbox.md": ["rules-sandbox", "rules-module"],
    "docs/spec/verification.md": ["rules-cost"],
    "docs/spec/scoring.md": ["rules-records", "rules-rewards", "false-records"],
    "docs/spec/steering.md": ["rules-steering"],
    "docs/reference/parameters.md": ["parameters", "chain-values", "lists"],
    "docs/reference/cli.md": ["commands"],
    "docs/reference/errors.md": ["codes"],
    "docs/reference/schemas.md": ["types", "schemas"],
    "docs/reference/baselines.md": ["baselines"],
    "docs/reference/rules-versions.md": ["versions"],
}
DAY = timedelta(days=1)


def load(name: str) -> dict:
    return tomllib.loads((ROOT / name).read_text())


def last_success(network: dict, state: dict) -> datetime | None:
    """When weights were last set, by the clock of the chain. Weights are the one feature that state.toml follows."""
    if not any(state["weights"]):
        return None
    if isinstance(state.get("weights_time"), datetime):
        return state["weights_time"]
    return state["time"] - timedelta(seconds=(state["block"] - state["weights_block"]) * network["block_seconds"])


def overdue(networks: dict, states: dict, now: datetime) -> list[str]:
    """Networks whose weights the pages call running although the last success is more than 24 hours old."""
    late = []
    for name, state in states.items():
        if "failed" in state:
            continue  # the pages call it unknown
        success = last_success(networks[name], state)
        if success and state["weights_block"] not in SET_ONCE and state["time"] - success <= DAY < now - success:
            hours = (now - success) // timedelta(hours=1)
            late.append(f"{name}: called running, but the last success was {hours} hours ago. Read the chain again")
    return late


def sentences(name: str, network: dict, state: dict) -> list[str]:
    """What state.toml says about one network: where and when, registration, emission, weights, rounds, keys."""
    where = f"{name.capitalize()}, subnet {network['netuid']}"
    rounds = (
        f"Rounds: {state['rounds']:,}. Records: {state['records']:,}." if state["rounds"] else "No round is published."
    )
    if "failed" in state:
        return [
            f"{where}: unknown.",
            f"The reading of the chain failed on {reference.moment(state['failed'])}.",
            reference.last_good(state),
            rounds,
            "Registered keys: unknown.",
        ]
    read = f"block {state['block']:,} on {reference.moment(state['time'])}"
    if not state["registered"]:
        return [f"{where}: there was no such subnet at {read}."]
    weights, success = ["No weights are on chain."], last_success(network, state)
    if success:
        by = " and ".join(f"{count} for mechanism {number}" for number, count in enumerate(state["weights"]))
        # Only what succeeded in the 24 hours before the reading is called running.
        verb = "are running" if state["time"] - success <= DAY else "have stopped"
        told, burn = (
            f"Weights {verb}: the newest of each mechanism are from block {state['weights_block']:,} or later",
            ". All of them burn",
        )
        if state["weights_block"] in SET_ONCE:
            told, burn = f"Weights were set once, from block {state['weights_block']:,}", ", and burn"
        burn = f"{burn} everything." if state["burning"] == state["weights"] else "."
        weights = [told + burn, f"Validators that set them: {by}."]
    # The chain pays nothing before the first emission.
    quiet = "Emission has not started, so nobody has been paid."
    return [
        f"{where}, read at {read}.",
        f"Registered at block {state['registered']:,}.",
        f"Emission started at block {state['emission']:,}." if state["emission"] else quiet,
        *weights,
        rounds,
        f"Registered keys: {state['uids']}. With a validator permit: {state['validators']}.",
    ]


def whose(network: dict, state: dict) -> str:
    """How many keys on the subnet have a coldkey that networks.toml lists as ours (docs/formats.md, section 9)."""
    if "failed" in state:
        return "How many of them are ours: unknown."
    ours = {network["owner"], *(coldkey["address"] for coldkey in network.get("coldkeys", []))}
    listed = sum(coldkey in ours for coldkey in state["coldkeys"])
    return (
        f"With a coldkey that `networks.toml` lists as ours: {listed}. "
        f"With another coldkey: {len(state['coldkeys']) - listed}."
    )


def _home(network: dict, state: dict, played: list[rounds.Round]) -> list[str]:
    """What the state line of the home page says beyond `sentences`: the last round, whose keys, and until when."""
    return [
        *filter(None, [rounds.newest(played, state)]),
        whose(network, state).replace("`", ""),
        rounds.until(network, state, played),
    ]


def site(base: Path) -> dict:
    """The pages that change with the rounds, one page for each round, and when the first are old."""
    networks, states, new = load("networks.toml"), load("state.toml"), parts(base)
    played = rounds.played(base, networks)
    every = [r for found in played.values() for r in found]
    read = [int(state["time"].timestamp()) for state in states.values() if "time" in state]
    old = min(rounds.due(networks[name], state, rounds.standing(played[name])) for name, state in states.items())
    return {
        "due": int(old.timestamp()),
        "index": rounds.listed(every),
        "pages": [
            {"file": r.address, "label": r.label.capitalize(), "text": round_page.page(r, played[r.head["network"]])}
            for r in every
        ],
        "read": min(read) if len(read) == len(states) else None,
        "texts": {
            name: filled((ROOT / name).read_text(), new)
            for name in ("docs/live.md", "docs/rounds.md", "website/src/index.html")
        },
    }


def cell(value: str | date) -> str:
    """A cell that waits for its content says so, with the day."""
    return f"not yet, {value}" if isinstance(value, date) else value


def proof(claim: dict) -> tuple[str, str]:
    """The cells "evidence" and "link" of a claim, for a page in docs/."""
    if "not_yet" in claim:
        return cell(claim["not_yet"]), cell(claim["not_yet"])
    link = claim.get("link") or claim.get("receipt") or claim["url"]
    target = link if link.startswith("https://") else f"../{link}"
    evidence = f"`{claim['command']}`" if "command" in claim else "the file" if "receipt" in claim else "the page"
    return evidence, f"[{link.removeprefix('https://')}]({target})"


def kept(claim: dict) -> str:
    """The cell of a step that links to what its command printed for us."""
    return cell(claim["not_yet"]) if "not_yet" in claim else f"[{claim['recorded']}](../{claim['recorded']})"


def made_in(claim: dict) -> str:
    """The pages that make a claim. The table of the judging guide makes every claim that has a criterion."""
    pages = {*claim.get("quotes", {}), *(["docs/judges.md"] if "criterion" in claim else [])}
    return ", ".join(said for page, said in SAID_IN.items() if page in pages)


def _load_json(name: str) -> dict:
    return json.loads((ROOT / name).read_text())


def _rule_value(rules: dict, key: str, network: str = "value") -> int:
    entry = rules["param"][key]
    return entry.get(network, entry["value"])


def _hours(blocks: int, block_seconds: int) -> str:
    minutes = blocks * block_seconds // 60
    if minutes % 60 == 0:
        return f"{minutes // 60} h"
    return f"{minutes / 60:.1f} h"


def _timeline_part(rules: dict, networks: dict) -> str:
    bs = networks["testnet"]["block_seconds"]
    rows = [
        ("0", "0 h", "Cutoff: commitments in blocks before this one belong to this round"),
        (
            f"0 to {_rule_value(rules, 'open_blocks'):,}",
            f"0 to {_hours(_rule_value(rules, 'open_blocks'), bs)}",
            "Entries committed three rounds earlier open; bundles are fetched privately",
        ),
        (
            f"0 to {_rule_value(rules, 'list_block'):,}",
            f"0 to {_hours(_rule_value(rules, 'list_block'), bs)}",
            "Collection: upstream releases arrive and recorders note first-seen times",
        ),
        (
            f"{_rule_value(rules, 'list_block'):,}",
            _hours(_rule_value(rules, "list_block"), bs),
            "Candidate and bundle lists close",
        ),
        (
            f"{_rule_value(rules, 'list_deadline_block'):,}",
            _hours(_rule_value(rules, "list_deadline_block"), bs),
            "Latest block for list hashes on chain; later voids the round",
        ),
        (
            f"{_rule_value(rules, 'round_blocks'):,}",
            _hours(_rule_value(rules, "round_blocks"), bs),
            "Finalized block hash orders the candidate list",
        ),
        (
            f"{_rule_value(rules, 'start_block'):,}",
            _hours(_rule_value(rules, "start_block"), bs),
            "Task selection is fixed and scoring runs start",
        ),
        (
            f"{_rule_value(rules, 'plan_block'):,}",
            _hours(_rule_value(rules, "plan_block"), bs),
            "Registered hotkeys read for the weight plan; target for publication",
        ),
        (
            f"{_rule_value(rules, 'publish_block'):,}",
            _hours(_rule_value(rules, "publish_block"), bs),
            "Latest block to exchange results, update evidence and publish the round",
        ),
    ]
    spans = (
        f"Duration parameters from `rules.toml` (at {bs} s/block): "
        f"`sealed_rounds` = {_rule_value(rules, 'sealed_rounds')}, "
        f"`season_rounds` = {_rule_value(rules, 'season_rounds', 'testnet')} on testnet "
        f"({_rule_value(rules, 'season_rounds')} default), "
        f"`term_rounds` = {_rule_value(rules, 'term_rounds')}, "
        f"`growth_rounds` = {_rule_value(rules, 'growth_rounds')}, "
        f"`wait_rounds` = {_rule_value(rules, 'wait_rounds')}, "
        f"`reveal_reserve_blocks` = {_rule_value(rules, 'reveal_reserve_blocks'):,}."
    )
    return table("| Offset (blocks) | Time | Event |", [f"| {b} | {t} | {e} |" for b, t, e in rows]) + "\n\n" + spans


def _networks_part(networks: dict) -> str:
    blocks = []
    for name, net in networks.items():
        netuid = net["netuid"]
        rows = [
            ("Genesis hash", f"`{net['genesis']}`", f"`uv run --locked deploy/state.py {name}`"),
            ("NetUID", str(netuid), f"`uv run --locked btcli subnets show {netuid} --network test --json`"),
            ("First cutoff block", f"{net['first_cutoff']:,}", "`networks.toml` (`first_cutoff`)"),
            ("Block time", f"{net['block_seconds']} s", "`networks.toml` (`block_seconds`)"),
            ("Endpoints", ", ".join(f"`{e}`" for e in net["endpoints"]), "`networks.toml` (`endpoints`)"),
            (
                "Owner coldkey",
                f"`{net['owner']}`",
                f"`uv run --locked btcli subnets show {netuid} --network test --json` (`owner_coldkey`)",
            ),
            (
                "Team coldkeys",
                ", ".join(f"`{c['address']}` ({c['role']})" for c in net.get("coldkeys", [])),
                f"`uv run --locked btcli subnets metagraph {netuid} --network test --json`",
            ),
            (
                "Listed validators",
                ", ".join(f"`{v['hotkey']}`" for v in net.get("validators", [])) or "none",
                f"`uv run --locked btcli subnets metagraph {netuid} --network test --json` (`validator_permit`)",
            ),
            (
                "Listed miners",
                ", ".join(f"`{m['hotkey']}` ({m['kind']})" for m in net.get("miners", [])) or "none",
                f"`uv run --locked btcli subnets metagraph {netuid} --network test --json`",
            ),
        ]
        blocks.append(
            f"## {name.capitalize()}\n\n"
            + table("| Field | Value | Verification query |", [f"| {f} | {v} | {q} |" for f, v, q in rows])
        )
    return "\n\n".join(blocks)


def _features_part(claims: list[dict]) -> str:
    rows = []
    for claim in claims:
        if "not_yet" in claim:
            state, ev = "planned", cell(claim["not_yet"])
        elif claim["id"] in {"state", "ci", "ci-proofs"}:
            state, ev = "testnet only", proof(claim)[0]
        else:
            state, ev = "running", proof(claim)[0]
        link_txt = proof(claim)[1]
        rows.append(f"| {claim['claim']} | *{state}* | {ev} | {link_txt} |")
    return table("| Feature | State | Proof | Link |", rows)


def _scoring_params_part(rules: dict) -> str:
    rows = [
        ("`margin_ppm`", f"{_rule_value(rules, 'margin_ppm'):,}", "ppm (1.00%)"),
        ("`ladder_step_ppm`", f"{_rule_value(rules, 'ladder_step_ppm'):,}", "ppm (0.50%)"),
        ("`cap_ppm`", f"{_rule_value(rules, 'cap_ppm'):,}", "ppm (25.00%)"),
        ("`start_cap_ppm`", f"{_rule_value(rules, 'start_cap_ppm'):,}", "ppm"),
        ("`bets`", str(rules["param"]["bets"]["value"]), "multipliers"),
        ("`max_entries`", str(_rule_value(rules, "max_entries")), "entries per season and domain"),
        ("`season_error_ppm`", f"{_rule_value(rules, 'season_error_ppm'):,}", "ppm (5.00%)"),
        ("`unpacker_share_ppm`", f"{_rule_value(rules, 'unpacker_share_ppm'):,}", "ppm (1.00%)"),
        ("`full_gain_ppm`", f"{_rule_value(rules, 'full_gain_ppm'):,}", "ppm (10.00%)"),
        ("`standing_ppm`", f"{_rule_value(rules, 'standing_ppm'):,}", "ppm (2.00% of full gain)"),
        ("`decay_ppb`", f"{_rule_value(rules, 'decay_ppb'):,}", "ppb per round (30-round half-life)"),
        ("`dry_rounds`", str(_rule_value(rules, "dry_rounds")), "calendar rounds"),
        ("`dry_share_ppm`", f"{_rule_value(rules, 'dry_share_ppm'):,}", "ppm (50.00%)"),
    ]
    return table("| Parameter | Value | Unit |", [f"| {k} | {v} | {u} |" for k, v, u in rows])


def _provable_gain_part(power: dict) -> str:
    cells = [c for c in power["cells"] if c["shared"] == 0.0 and c["entries"] == 1 and c["gain"] in (0.02, 0.05)]
    rows = []
    for c in cells:
        med = "none" if c["median_round_if_pass"] is None else f"{int(c['median_round_if_pass'])}"
        rows.append(
            f"| {c['domain']} | {c['gain'] * 100:.0f}% | {c['passes']:,} / {power['seasons']:,} "
            f"| {c['rate'] * 100:.2f}% | {med} |"
        )
    return table(
        "| Domain | Gain over holder | Passes (0% shared noise, 1 entry) | Pass rate | Median round if pass |",
        rows,
    )


def _emission_status_part(networks: dict, states: dict) -> str:
    parts_out = []
    for name, state in states.items():
        if state["rounds"]:
            parts_out.append(
                f"{name.capitalize()}, subnet {networks[name]['netuid']}: "
                f"rounds {state['rounds']:,}, records {state['records']:,}."
            )
        else:
            read = f" at block {state['block']:,}" if "block" in state else ""
            parts_out.append(
                f"{name.capitalize()}, subnet {networks[name]['netuid']}: "
                f"no record has run yet{read}; no round credit or burned round share exists yet."
            )
    return " ".join(parts_out)


def _epoch_part(epoch_file: dict) -> str:
    ep = epoch_file["epochs"][0]
    pend = ep["inputs"]["pending"]
    pred = ep["predicted"]
    credits_by_kind: dict[str, int] = {}
    for item in pred["credits"]:
        credits_by_kind[item["kind"]] = credits_by_kind.get(item["kind"], 0) + item["alpha"]
    owner_paid = credits_by_kind.get("owner", 0)
    miners_paid = credits_by_kind.get("incentive", 0)
    val_take = credits_by_kind.get("dividend take", 0)
    stakers_paid = credits_by_kind.get("dividend", 0)
    burned = pred["burned"]
    recycled = pred["recycled"]
    total_out = owner_paid + miners_paid + val_take + stakers_paid + burned + recycled
    rows = [
        ("Owner cut, staked", f"{owner_paid:,}"),
        ("Miners (mechanism 0 + mechanism 1)", f"{miners_paid:,}"),
        ("Validators (takes)", f"{val_take:,}"),
        ("Stakers behind validators", f"{stakers_paid:,}"),
        ("Burned", f"{burned:,}"),
        ("Recycled (root pot, no paid validator UID on root)", f"{recycled:,}"),
        ("**Total**", f"**{total_out:,}**"),
    ]
    head = (
        f"Testnet subnet {epoch_file['netuid']}, block {ep['block']:,}, "
        f"runtime spec {epoch_file['spec_version']} (formula spec {epoch_file['formula_spec']}). "
        f"Differences between formula and chain across all {len(epoch_file['epochs'])} recorded epochs: "
        f"{sum(len(e['differences']) for e in epoch_file['epochs'])}. "
        f"Pots before the block: owner {pend['owner']:,}, miners {pend['miner']:,}, "
        f"validators {pend['validator']:,}, root {pend['root']:,} rao."
    )
    return head + "\n\n" + table("| Destination | Rao of alpha |", [f"| {k} | {v} |" for k, v in rows])


def _special_rights_holders_part(networks: dict) -> str:
    rows = []
    for name, net in networks.items():
        vals = net.get("validators", [])
        miners = net.get("miners", [])
        rows.append(
            f"| {name.capitalize()} | `{net['owner']}` | {len(vals)} "
            f"({', '.join(f'`{v["hotkey"]}`' for v in vals) or 'none'}) | {len(miners)} | 0 (none configured) |"
        )
    return table(
        "| Network | Chain owner coldkey | Listed validator hotkeys | Listed miner hotkeys | Configured proxies |",
        rows,
    )


def parts(base: Path = ROOT / "rounds") -> dict[str, str]:
    """Every generated part by its name. `base` holds the round folders of each network."""
    networks, states, file = load("networks.toml"), load("state.toml"), load("claims.toml")
    rules = load("rules.toml")
    power = _load_json("research/record-rule/power.json")
    epoch_file = _load_json("research/money/epochs-611.json")
    told = {name: sentences(name, networks[name], state) for name, state in states.items()}
    played = rounds.played(base, networks)
    claims = sorted(file["claim"], key=lambda claim: str(claim.get("not_yet", "")))
    waiting = [claim for claim in claims if "not_yet" in claim]
    proven = [claim for claim in claims if "not_yet" not in claim]
    criteria = {key: entry for key, entry in file["criteria"].items() if isinstance(entry, dict)}
    return {
        "status": "\n\n".join(f"> **{first}** {' '.join(rest)}" for first, *rest in told.values()),
        "state": " ".join(
            " ".join([*all_, *_home(networks[name], states[name], rounds.standing(played[name]))])
            for name, all_ in told.items()
        ),
        # The form takes 300 characters, so it leaves out what only the pages need.
        "form": "\n\n".join(
            " ".join(one for one in all_ if not one.startswith(("Registered at", "Validators that")))
            for all_ in told.values()
        ),
        "ours": "\n\n".join(
            f"{name.capitalize()}: the coldkey that owns the subnet is `{networks[name]['owner']}`. {all_[-1]} "
            f"{whose(networks[name], states[name])}"
            for name, all_ in told.items()
        ),
        "steps": table(
            "| Do this | See that | What it printed for us |",
            [f"| {' | '.join([proof(claim)[0], claim['see'], kept(claim)])} |" for claim in claims if "see" in claim],
        ),
        "criteria": table(
            "| Criterion, points | Our claim | Evidence | Link | What this does not show |",
            [
                f"| {entry['name']}, {entry['points']} | {claim['claim']} | {' | '.join(proof(claim))} | {claim['gap']} |"
                for key, entry in criteria.items()
                for claim in claims
                if claim.get("criterion") == key
            ],
        ),
        "numbers": table(
            "| Number | We said beforehand | Measured again in public | Recomputed by somebody outside |",
            [
                f"| {row['what']} | {row['claimed']} | {cell(row['measured'])} | {cell(row['recomputed'])} |"
                for row in file["number"]
            ],
        ),
        "counts": f"{len(proven)} of {len(claims)} claims have a proof that is run or opened. "
        f'{len(waiting)} say "not yet".',
        "open": table(
            "| Due | Claim | What is missing | Made in | Package |",
            [
                f"| {claim['not_yet']} | {claim['claim']} | {claim['gap']} | {made_in(claim)} | {claim['package']} |"
                for claim in waiting
            ],
        ),
        "limits": table(
            "| Claim | Proof | What the proof does not show |",
            [f"| {claim['claim']} | {' in '.join(proof(claim))} | {claim['gap']} |" for claim in proven],
        ),
        "timeline": _timeline_part(rules, networks),
        "networks": _networks_part(networks),
        "features": _features_part(claims),
        "scoring-params": _scoring_params_part(rules),
        "provable-gain": _provable_gain_part(power),
        "emission-status": _emission_status_part(networks, states),
        "epoch": _epoch_part(epoch_file),
        "special-rights-holders": _special_rights_holders_part(networks),
        **reference.parts(rules, networks, states),
        **rounds.parts(rules, networks, states, played),
        **wiki.parts(),
    }


def filled(text: str, new: dict[str, str]) -> str:
    """A page with its generated parts written again. A part keeps its own lines if it had them."""

    def part(found: re.Match) -> str:
        begin, name, old, end = found.groups()
        if name not in new:
            sys.exit(f"No generated part is called {name}. There are: {', '.join(new)}")
        gap = "\n" if "\n" in old else ""
        return f"{begin}{gap}{new[name]}{gap}{end}"

    return PART.sub(part, text)


def pages(root: Path = ROOT) -> list[Path]:
    """The pages of the repository, also new ones that Git does not track yet."""
    if not (root / ".git").exists():
        return sorted({*root.rglob("*.md"), *root.rglob("*.html")})
    listed = ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard", "*.md", "*.html"]
    names = subprocess.run(listed, check=True, capture_output=True, text=True).stdout.split("\0")
    return [root / name for name in sorted(set(names)) if name and (root / name).exists()]


def missing_markers(root: Path = ROOT) -> list[str]:
    """Required generated markers that are missing, out of order or unclosed."""
    wrong = []
    for rel, wanted in REQUIRED_PARTS.items():
        if not (root / rel).is_file():
            wrong.append(f"{rel}: missing")
            continue
        have = [found[2] for found in PART.finditer((root / rel).read_text())]
        if have != wanted:
            wrong.append(f"{rel}: has {have}, needs {wanted}")
    for page in pages(root):
        rest = PART.sub("", page.read_text())
        if "<!-- begin " in rest or "<!-- end " in rest:
            wrong.append(f"{page.relative_to(root).as_posix()}: unclosed generated marker")
    return wrong


def compare_form(draft: str, form: str) -> list[str]:
    """Reversible equality check for an external submission draft against the generated form text."""
    return [] if form in draft else ["draft does not hold the current generated form text"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--compare", type=Path, help="check that a submission draft holds the generated form text")
    parser.add_argument("--site", action="store_true", help="print the pages that change with the rounds")
    parser.add_argument("--rounds", type=Path, default=ROOT / "rounds", help="folder with <network>/<round>")
    args = parser.parse_args()
    if args.site:
        print(json.dumps(site(args.rounds)))
        return
    if args.compare is not None:
        if not args.compare.is_file():
            sys.exit(f"{args.compare}: missing")
        problems = compare_form(args.compare.read_text(), parts()["form"])
        if problems:
            sys.exit(f"{args.compare}: {'; '.join(problems)}")
        print(f"ok {args.compare}")
        return
    if problems := missing_markers(ROOT):
        sys.exit("\n".join(problems))
    new, said = parts(), overdue(load("networks.toml"), load("state.toml"), datetime.now(UTC))
    for page in pages():
        old = page.read_text()
        if (text := filled(old, new)) != old:
            page.write_text(text)
            said.append(f"{page.relative_to(ROOT)}: written")
    print("\n".join(said) if said else "every page is up to date")


if __name__ == "__main__":
    main()
