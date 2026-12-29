"""The generated parts of the documentation that come from code and data files, not from the chain or the claims.

deploy/pages.py writes them into the pages (DOC-02, DOC-12). tests/test_reference.py compares both sides: nothing that
the code has may be missing, and nothing may stand there that the code does not have.
"""

import argparse
import json
import re
from collections import Counter
from datetime import datetime
from fractions import Fraction
from pathlib import Path

from nomon.cli import parser_of
from nomon.metrics import METRICS
from spec.codes import CODES
from spec.formats import FILES, ORDER, PATTERNS, RANGES
from spec.params import PPM
from spec.rewards import credit, shares
from spec.steering import steer

ROOT = Path(__file__).resolve().parent.parent

# Parts of the emission of a day, with the settings that a new subnet has. The first is the chain's own split; the second
# is what stake in alpha gets when stake on root is as large as on recent subnets (docs/launch.md).
MINERS, ALPHA_STAKE = 0.41, 0.02
SMALL_POOL = 200  # TAO. The four newest subnets of mainnet had 117 to 187 at block 9,818,790, before their start

# The metrics that nomon/sources/watch.py writes, beside those of nomon/metrics.py.
RECORDERS = {
    "nomon_source_last_ok_seconds": "Seconds since the last good run of the recorder of each source",
    "nomon_records_bytes": "Size of all that the recorders keep",
    "nomon_watch_time_seconds": "When the watch over the recorders last ran",
}

# What to do about each reason code. A code without a line here fails the tests.
FIXES = {
    "C_FORMAT": "Send the commitment with `nomon submit`. It writes the only accepted form.",
    "C_VERSION": "Update your checkout, then enter again next season.",
    "C_LATE": "Submit again next season. `nomon submit` prints the time at which the seal opens.",
    "C_EARLY": "Submit again next season, and do not set the opening time by hand.",
    "C_MISMATCH": "Sign with the hotkey that the bundle names, and do not change the bundle after you submit.",
    "C_SECOND": "Wait for the next season, or enter with another registered hotkey.",
    "C_UNREGISTERED": "Register the hotkey before the cutoff. Check it with `btcli subnets metagraph N`, where N is the number of the subnet.",
    "F_UNREACHABLE": "Open the four addresses from another network. Keep the files there for the whole opening window.",
    "F_ADDRESS": "Serve the files over HTTPS from a public host, with no more redirects than the rules allow.",
    "F_SIZE": "Upload the files again. Each needs the size that `manifest.json` states.",
    "F_HASH": "Upload the exact files of the bundle. Turn off anything on the host that rewrites them.",
    "B_MANIFEST": "Build the bundle again with `python -m nomon.bundle` and upload all four files.",
    "B_SIZE": "Make the module smaller. The limits are `max_packer_bytes` and `max_unpacker_bytes`.",
    "B_MODULE": "Build for `wasm32-unknown-unknown` and import only the five functions of the module `nomon`.",
    "B_COMPILE": "Split large functions, and look at the weight limits of functions and modules.",
    "B_LICENCE": "Choose a licence from `list.licences`, and put its full text into `LICENSE`.",
    "B_KNOWN": "Enter your own work. A copy never starts.",
    "X_FUEL": "Do less work per byte. `nomon score` shows the fuel of both jobs.",
    "X_MEMORY": "Read the input in parts. `nomon score` shows the peak.",
    "X_OUTPUT": "Check the end condition of your loop. The limit of an unpacker is the size of the new tree.",
    "X_BAD_CALL": "Check the offset and the length of every host call against `memory`.",
    "X_TRAP": "Run the same update with `nomon score` and handle the case that stopped it.",
    "X_HASH": "Compare the restored tree with the new one on your computer, and look at the first byte that differs.",
    "X_UNSTABLE": "Remove what may differ between machines, such as the bits of a NaN.",
    "T_SIZE": "Nothing. The next candidate takes its place.",
    "T_EARLY": "Nothing. The update cannot be a task.",
    "T_PROJECT": "Nothing. The next candidate takes its place.",
    "T_TERMS": "Nothing. To propose a source, open the issue *Change of a rule*.",
    "T_GONE": "Nothing. The next candidate takes its place.",
    "T_FORMAT": "Nothing. The next candidate takes its place.",
    "T_SAME": "Nothing. The next candidate takes its place.",
    "T_FEW": "Nothing. The domain waits for the next round, and evidence stays as it was.",
    "R_BEATEN": "Enter an improvement next season. Credit that you have earned goes on fading as before.",
    "R_FAILED": "Repeat the failed task with `nomon score`, repair the codec, and enter it again next season.",
    "R_LEFT": "Nothing brings the credit back. Register again to enter something new.",
    "R_BROKEN_TERMS": "Read the named term. You can object as the page on rules and terms says.",
    "R_NOT_REBUILT": "Publish the source and the build image that give the same two modules before the grace period ends.",
    "W_KEY": "Validator: update to the release that the chain asks for.",
    "W_CHECK": "Validator: keep the last good vector, and report the check that failed.",
    "W_UNCONFIRMED": "Validator: read the chain again. The publisher sends the same vector once more.",
    "P_FORMAT": "Write the text with `nomon prefer`.",
    "P_DOMAIN": "Use the names of the domains in `rules.toml`.",
    "P_SHARES": "Lower the shares until their sum is at most 1,000,000 ppm.",
    "P_FOREIGN": "Sign for the network and the subnet where you hold the stake.",
    "P_SEASON": "Sign again, with an `until` in the current season.",
    "P_EXPIRED": "Sign a new preference with a later `until`.",
    "P_REPLAY": "Sign again. `nomon prefer` takes the number of the newest final block as the nonce.",
    "P_SIGNATURE": "Sign with the coldkey that holds the stake.",
    "P_HOTKEY": "Sign with the coldkey, not with the hotkey.",
    "P_LOG": "Do not use this log. Ask for the one whose hash stands in the signed `round.json`.",
    "I_TIMEOUT": "The host runs the job again. If it repeats, make the codec faster.",
    "I_STACK": "The host runs the job again. If it repeats, use less recursion.",
    "I_HOST": "The host runs the job again. Validator: check disk, memory and the log of the machine.",
    "I_DISAGREE": "Validator: keep both results, and report the difference.",
    "I_LIST": "Nothing. A void round changes no record.",
    "I_CHAIN": "Wait and try again. If it stays, compare two endpoints.",
}
# Parameters that a page repeats, by the name of the part: <!-- begin rules-<name> -->.
GROUPS = {
    "submission": "sealed_rounds open_blocks reveal_reserve_blocks time_lock max_entries season_rounds",
    "bundle": "max_packer_bytes max_unpacker_bytes max_manifest_bytes max_redirects max_first_byte_seconds max_bundle_seconds",
    "module": "max_functions max_locals max_table_entries max_items max_function_weight max_module_weight",
    "sandbox": "guest_memory_bytes max_stack_bytes fuel_pack_fixed fuel_pack_per_mib fuel_unpack_fixed fuel_unpack_per_mib "
    "min_fuel_per_second max_compile_seconds",
    "selection": "tasks_per_round project_min_days young_project_days young_projects_max source_max source_max_from "
    "max_task_bytes large_task_bytes sample_bytes",
    "cost": "unpacker_share_ppm cap_ppm",
    "records": "margin_ppm ladder_step_ppm cap_ppm bets season_error_ppm max_entries term_rounds growth_rounds wait_rounds "
    "screen_tasks screen_wealth_ppm",
    "rewards": "full_gain_ppm standing_ppm decay_ppb dry_rounds dry_share_ppm start_cap_ppm",
    "steering": "steer_pool_ppm domain_cap_ppm season_step_ppm half_support_ppm season_rounds max_preference_bytes",
}


def table(head: str, rows: list[str]) -> str:
    return "\n".join([head, re.sub(r"[^|]+", "---", head), *rows])


def row(*cells) -> str:
    return "| " + " | ".join(str(cell).replace("|", "\\|") for cell in cells) + " |"


def shown(value) -> str:
    return f"{value:,}" if isinstance(value, int) else str(value)


def by_network(entry: dict) -> str:
    """The value of a parameter, and beside it that of a network which has its own."""
    own = [f"{shown(entry[name])} on {name}" for name in ("testnet", "localnet") if name in entry]
    return f"{shown(entry['value'])}" + (f" ({', '.join(own)})" if own else "")


def parameters(rules: dict) -> str:
    rows = [
        row(f"`{name}`", by_network(entry), entry["unit"], entry["status"], entry["note"])
        for name, entry in rules["param"].items()
    ]
    return table("| Parameter | Value | Unit | Status | Reason |", rows)


def group(rules: dict, names: str) -> str:
    rows = [row(f"`{name}`", by_network(rules["param"][name]), rules["param"][name]["unit"]) for name in names.split()]
    return table("| Parameter | Value | Unit |", rows)


def lists(rules: dict) -> str:
    rows = [
        row(f"`{name}`", ", ".join(f"`{word}`" for word in entry["value"]), entry["note"])
        for name, entry in rules["list"].items()
    ]
    return table("| List | Names | What it is for |", rows)


def domains(rules: dict) -> str:
    total = sum(entry["weight_ppm"] for entry in rules["domain"].values())
    rows = [
        row(
            name,
            f"{entry['weight_ppm'] / 10_000:g}%",
            "in the repository" if (ROOT / "codecs/start" / name / "MODULES.sha256").is_file() else "planned",
            ", ".join(entry["sources"]),
            entry["about"],
        )
        for name, entry in rules["domain"].items()
    ]
    return table(
        "| Domain | Base weight | Start line | Sources | What it holds |",
        [*rows, row("**Sum**", f"**{total / 10_000:g}%**", "", "", "")],
    )


def _sentence(words: str) -> str:
    return f"{words[0].upper()}{words[1:].rstrip('.')}."


def steering(rules: dict) -> str:
    """What a domain gets for a share of the stake, from the function that a round uses."""
    p = {name: entry["value"] for name, entry in rules["param"].items()}
    rows = []
    for percent in (1, 5, 10, 25, 50, 100):
        backing = {"native": Fraction(percent, 100)}
        first = claim = steer(backing, {}, p)["native"]
        seasons = 1
        while (after := steer(backing, {"native": claim}, p)["native"]) != claim:
            claim, seasons = after, seasons + 1
        rows.append(row(f"{percent}%", f"{first / 10_000:.2f}", f"{claim / 10_000:.2f}", seasons))
    head = (
        "| Share of the stake behind one domain | Points in the first season | Points in the end | Seasons until then |"
    )
    return table(head, rows)


def _ranks() -> tuple[dict, list[float]]:
    """The reading of research/money/ranks.py, and the price of one alpha in TAO at rank 48 and at rank 80."""
    read = json.loads((ROOT / "research/money/ranks.json").read_text())
    return read, [read["subnets"][rank - 1]["price_rao"] / 1e9 for rank in (48, 80)]


def _small_pools(read: dict) -> str:
    """What the chain gives to subnets whose pool is as small as that of a new one."""
    small = [
        row["tao_in_rao_per_day"] / 1e9
        for row in read["subnets"]
        if row["pool_rao"] < SMALL_POOL * 10**9 and row["alpha_out_rao_per_day"]
    ]
    pools = [read["subnets"][rank - 1]["pool_rao"] / 1e9 for rank in (48, 80)]
    return (
        f"The pools of rank 48 and rank 80 held {pools[0]:,.0f} and {pools[1]:,.0f} TAO. A new subnet begins with less than "
        f"{SMALL_POOL}, and the chain gives almost no TAO to so small a pool: the {len(small)} started subnets below "
        f"{SMALL_POOL} got {sum(small):.3f} TAO a day together, at the rate of that block"
    )


def miner_income(rules: dict) -> str:
    """What the only record of a domain is paid in a day, from the functions that a round uses."""
    p = {name: entry["value"] for name, entry in rules["param"].items()}
    read, prices = _ranks()
    pool = read["subnets"][47]["alpha_out_rao_per_day"] / 1e9 * MINERS
    shallow = sum(row["pool_rao"] < 1_000 * 10**9 for row in read["subnets"][:80])
    inflow = [read["subnets"][rank - 1]["tao_in_rao_per_day"] / 1e9 for rank in (48, 80)]
    rows = []
    for name, entry in rules["domain"].items():
        for gain in (30_000, 50_000, 100_000, 250_000):
            line = [{"hotkey": "you", "gains": [(0, credit(gain), p["decay_ppb"])]}]
            days = [pool * entry["weight_ppm"] / PPM * shares(line, day, p)[0]["you"] / PPM for day in range(30)]
            worth = [f"{sum(days) * price:,.1f}" for price in prices]
            rows.append(row(name, f"{gain / 10_000:g}%", f"{days[0]:,.0f}", f"{sum(days):,.0f}", *worth))
    head = (
        "| Domain | Proven gain | Alpha on the first day | Alpha in 30 days | in TAO at rank 48 | in TAO at rank 80 |"
    )
    return (
        f"Prices of block {read['block']:,} on mainnet, {read['time']} UTC: one alpha was worth {prices[0]:.4f} TAO at rank "
        f"48 and {prices[1]:.4f} at rank 80. Miners share {MINERS:.0%} of the {pool / MINERS:,.0f} alpha of a day. "
        f"At the rate of that block {inflow[0]:.1f} and {inflow[1]:.1f} TAO a day entered the two pools, so nobody could have sold more than that for long "
        "without a lower price. Read the TAO columns as an upper limit.\n\n"
        f"**On a new subnet they are far too high.** {_small_pools(read)}. The chain multiplies the price of a subnet by "
        f"`pool / (pool + {read['pool_depth_rao'] / 1e9:,.0f} TAO)` before it shares out new TAO. So hardly anything stands "
        "behind the alpha of a record there except what other people pay for it. A rank by price says nothing about the size "
        f"of the pool: {shallow} of the first 80 subnets had less than 1,000 TAO in theirs."
        "\n\n" + table(head, rows)
    )


def small_pool() -> str:
    """What research/money/ranks.py computed for a subnet that is added to those of mainnet."""
    read, _ = _ranks()
    price = read["newcomer"]["price"]
    rows = [
        row(f"{size['pool']:,}", *(f"{tao:,.2f}" for tao in size["tao_per_day"]), *(f"{p:.4f}" for p in size["price"]))
        for size in read["newcomer"]["pools"]
    ]
    head = (
        "| TAO in the pool | TAO a day without the discount | TAO a day with it | Price for 10 TAO a day without it | "
        "Price for 10 TAO a day with it |"
    )
    return (
        f"Read on mainnet at final block {read['block']:,}, {read['time']} UTC, with `K` at "
        f"{read['pool_depth_rao'] / 1e9:,.0f} TAO. What would one more subnet get after 60 days at the smoothed price of "
        f"rank 48, {price:.4f} TAO, if nothing else changed? The amounts are at the "
        f"rate of that block.\n\n{table(head, rows)}\n\n{_small_pools(read)}. Testnet has "
        "`K = 0`, so nothing there shows this. A plan for mainnet must not count on new TAO from the chain."
    )


def calculator(rules: dict) -> str:
    """The numbers of the calculators that are no rule: how much there is to share, and what alpha was worth."""
    read, prices = _ranks()
    day = read["subnets"][47]["alpha_out_rao_per_day"] / 1e9
    numbers = {
        "miners": day * MINERS,
        "network": "testnet",
        "prices": prices,
        "stakers": day * ALPHA_STAKE,
        "weights": {name: entry["weight_ppm"] for name, entry in rules["domain"].items()},
    }
    said = (
        f"<p>On mainnet at block {read['block']:,}, {read['time']} UTC, one alpha was worth {prices[0]:.4f} TAO at price "
        f"rank 48 and {prices[1]:.4f} at rank 80. The fields begin with the second. The page counts {day:,.0f} new alpha "
        f"a day, {MINERS:.0%} of it for miners and {ALPHA_STAKE:.0%} for stake in alpha.</p>\n"
        f"<p>{_small_pools(read)}. There the price of these ranks would not last.</p>"
    )
    data = json.dumps(numbers).replace("<", "\\u003c")  # as inScript in website/document.mjs
    return f'{said}\n<script type="application/json" id="numbers">{data}</script>'


def rounds_address(networks: dict) -> str:
    """Where the files of the rounds are, from networks.toml."""
    known = [f'<a href="{net["rounds"]}">{name}</a>' for name, net in networks.items() if "rounds" in net]
    if known:
        return f"<p>Published rounds: {', '.join(known)}. Download the folders first.</p>"
    return "<p><strong>Not yet:</strong> no address of published rounds is known. The page works with a folder of your own.</p>"


def stake_income() -> str:
    """What stake earns when it holds a part of all alpha stake of a subnet, with the default split."""
    read, prices = _ranks()
    pool = read["subnets"][47]["alpha_out_rao_per_day"] / 1e9 * ALPHA_STAKE
    rows = [
        row(
            f"{percent}%",
            f"{30 * pool * percent / 100:,.0f}",
            *(f"{30 * pool * percent / 100 * price:,.1f}" for price in prices),
        )
        for percent in (1, 5, 20, 50)
    ]
    head = "| Part of all alpha stake | Alpha in 30 days | in TAO at rank 48 | in TAO at rank 80 |"
    return (
        f"Prices of block {read['block']:,} on mainnet, {read['time']} UTC. {_small_pools(read)}. There the price of these ranks "
        "would not last.\n\n" + table(head, rows)
    )


def false_records() -> str:
    """How often an entry without any gain took a record in the simulation."""
    grid = json.loads((ROOT / "research/record-rule/power.json").read_text())
    rows = [
        row(
            cell["domain"],
            f"{cell['shared']:.0%}",
            cell["entries"],
            f"{cell['passes']:,} of {grid['seasons']:,}",
            f"{cell['upper95']:.2%}",
        )
        for cell in grid["cells"]
        if cell["gain"] == 0 and cell["entries"] in (1, 128)
    ]
    head = "| Domain | Shared noise | Entries in the season | Seasons with a false record | Upper limit, 95% |"
    return table(head, rows)


def _options(parser: argparse.ArgumentParser) -> list[str]:
    rows = []
    for action in parser._actions:
        if isinstance(action, argparse._HelpAction | argparse._SubParsersAction):
            continue
        name = ", ".join(action.option_strings) or str(action.metavar or action.dest)
        words = [_sentence(action.help)] if action.help else []
        if action.choices:
            words.append(f"One of: {', '.join(map(str, action.choices))}.")
        if action.default not in (None, False, argparse.SUPPRESS):
            words.append(f"Without it: `{action.default}`.")
        rows.append(row(f"`{name}`", "yes" if action.required else "no", " ".join(words)))
    return rows


def commands(networks: dict) -> str:
    parser = parser_of(networks)
    (chosen,) = [action for action in parser._actions if isinstance(action, argparse._SubParsersAction)]
    said = {action.dest: action.help or "" for action in chosen._choices_actions}
    return "\n\n".join(
        f"## nomon {name}\n\n{_sentence(said[name])}\n\n" + table("| Argument | Required | Meaning |", _options(sub))
        for name, sub in chosen.choices.items()
    )


def codes() -> str:
    rows = [row(f"`{code}`", meaning, who, FIXES[code]) for code, (meaning, who) in CODES.items()]
    return table("| Code | Meaning | Who carries it | What to do |", rows)


def metrics() -> str:
    return table("| Metric | What it says |", [row(f"`{name}`", says) for name, says in (METRICS | RECORDERS).items()])


def _typed(kind) -> str:
    """A type of spec/formats.py in one line."""
    if isinstance(kind, str):
        return kind
    if isinstance(kind, list):
        inner = ", ".join(_typed(part) for part in kind)
        return f"list of {inner}" if len(kind) == 1 else f"[{inner}]"
    if set(kind) == {"?"}:
        return f"{_typed(kind['?'])} or null"
    return "{" + ", ".join(f"{key}: {_typed(part)}" for key, part in kind.items()) + "}"


def schemas() -> str:
    parts = []
    for name, kind in FILES.items():
        many = isinstance(kind, list) and len(kind) == 1
        inner = kind[0] if many else kind
        form = "A list of objects" if many else "One object"
        order = f", sorted by {', '.join(map(str, ORDER[name]))}" if name in ORDER else ""
        if isinstance(inner, dict):
            fields = table("| Key | Type |", [row(f"`{key}`", f"`{_typed(part)}`") for key, part in inner.items()])
        else:
            fields = f"`{_typed(inner)}`"
        parts.append(f"## {name}\n\n{form}{order}.\n\n{fields}")
    return "\n\n".join(parts)


def types() -> str:
    numbers = [row(f"`{name}`", f"whole number from {low:,} to {high:,}") for name, (low, high) in RANGES.items()]
    texts = [
        row(f"`{name}`", f"text that matches `{pattern}`".replace("\n", "\\n")) for name, pattern in PATTERNS.items()
    ]
    return table("| Type | What fits |", numbers + texts)


def baselines() -> str:
    rows = []
    for file in sorted((ROOT / "codecs/start").glob("*/MODULES.sha256")):
        for line in file.read_text().splitlines():
            digest, module = line.split()
            rows.append(row(file.parent.name, module, f"`{digest}`", f"`codecs/start/{file.parent.name}/`"))
    return table("| Domain | Module | SHA-256 | Source |", rows)


def versions() -> str:
    frozen = json.loads((ROOT / "rules/frozen.json").read_text())
    rows = [
        row(name, entry["from_round"], entry["scoring"], f"`{entry['rules']}`", f"`{entry['spec']}`")
        for name, entry in frozen["versions"].items()
    ]
    return table("| Version | First round | Scoring | SHA-256 of `rules.toml` | SHA-256 of `spec/` |", rows)


def vectors() -> str:
    rows = []
    for file in sorted((ROOT / "vectors").glob("*.jsonl")):
        cases = [json.loads(line) for line in file.read_text().splitlines()]
        refused = Counter("error" in case for case in cases)[True]
        rows.append(row(f"`{file.stem}`", len(cases), refused, f"`vectors/{file.name}`"))
    return table("| Rule | Cases | Of them refused | File |", rows)


def questions() -> str:
    """The questions that the pages name in their second line, each with the page that answers it."""
    parts = []
    for section in json.loads((ROOT / "website/pages.json").read_text()):
        rows = []
        for page in section["pages"]:
            path = ROOT / page["file"]
            if not path.is_file() or page["id"] == "S5":
                continue
            asked = re.search(r"\*\*Questions:\*\* (.+?)\?", page.get("about") or path.read_text())
            words = r"what|how|which|who|when|where|why|can|do|does|is|are|may|must|by when|will"
            for question in re.split(rf",? and (?=(?:{words})\b)|, (?=(?:{words})\b)", asked[1]) if asked else []:
                target = (
                    page["file"].removeprefix("docs/") if page["file"].startswith("docs/") else f"../{page['file']}"
                )
                rows.append(f"- {question[0].upper()}{question[1:]}? [{page['label']}]({target})")
        if rows:
            parts.append(f"## {section['name']}\n\n" + "\n".join(rows))
    return "\n\n".join(parts)


def trial() -> str:
    """The one update that went the whole way before the rounds of every day, from its signed files."""
    folder = ROOT / "research/thin-line/round-1"
    summary, tasks, results, chain, weights = (
        json.loads((folder / f"{name}.json").read_text()) for name in ("round", "tasks", "results", "chain", "weights")
    )
    (task,), (result,) = tasks["tasks"], results
    labels = {label for plan in weights for _, _, label in plan["rows"]}
    if labels != {"burned"} or result["role"] != "start" or any(row["planned"] != row["returned"] for row in chain):
        raise ValueError(f"{folder}: the pages say that our own codec ran and that all weight was burned")
    return (
        f"Round {summary['round']} on {summary['network']} had one task: {task['project'].partition(':')[2]} from "
        f"{task['version_old']} to {task['version_new']}, a package of {task['source'].capitalize()}. Our own codec needed "
        f"{result['cost']:,} bytes for it. All weight was burned, as the chain says in blocks "
        f"{' and '.join(shown(row['block']) for row in chain)}."
    )


def moment(time: datetime) -> str:
    return f"{time:%Y-%m-%d} at {time:%H:%M} UTC"


def last_good(state: dict) -> str:
    """What is left to say of the chain after a reading that failed."""
    if "block" not in state:
        return "There is no good answer yet."
    return f"The last good answer is from block {state['block']:,} on {moment(state['time'])}."


def on_chain(networks: dict, states: dict) -> str:
    """The settings of the subnet as the chain had them, each at the block of the reading."""
    parts = []
    for name, state in states.items():
        if "block" not in state:
            parts.append(f"{name.capitalize()}: unknown. {last_good(state)}")
            continue
        shares = ", ".join(f"mechanism {n}: {100 * part / 65_535:.1f}%" for n, part in enumerate(state["split"]))
        facts = {
            "Subnet": networks[name]["netuid"],
            "Registered at block": shown(state["registered"]),
            "Emission since block": shown(state["emission"]) if state["emission"] else "not yet",
            "Split of the emission": shares or "one mechanism",
            "Keys": state["uids"],
        }
        parts.append(
            f"{name.capitalize()}, read at block {state['block']:,}, `{state['hash']}`, with "
            f"`uv run --locked deploy/state.py {name}`.\n\n"
            + table("| Value | On chain |", [row(*fact) for fact in facts.items()])
        )
    return "\n\n".join(parts)


def parts(rules: dict, networks: dict, states: dict) -> dict[str, str]:
    return {
        "trial": trial(),
        "questions": questions(),
        "domains": domains(rules),
        "steering-curve": steering(rules),
        "false-records": false_records(),
        "miner-income": miner_income(rules),
        "small-pool": small_pool(),
        "stake-income": stake_income(),
        "calculator": calculator(rules),
        "rounds-address": rounds_address(networks),
        "vectors": vectors(),
        "parameters": parameters(rules),
        "chain-values": on_chain(networks, states),
        "lists": lists(rules),
        "commands": commands(networks),
        "codes": codes(),
        "metrics": metrics(),
        "types": types(),
        "schemas": schemas(),
        "baselines": baselines(),
        "versions": versions(),
        **{f"rules-{name}": group(rules, names) for name, names in GROUPS.items()},
    }
