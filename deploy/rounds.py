"""The pages that are made from round files: the live page, the list of rounds and the state line (WEB-02, DSH-02).

deploy/pages.py takes the text from here, and that of one round from deploy/round_page.py. Nothing is typed, and nothing is taken from a folder that does not hold what
its signature covers. Each table and each section names the round and the hash that its numbers come from, and `unproven`
finds a number without them (DSH-01).

A round of a chain that networks.toml does not list is never shown as one of the subnet: `label` says so in every
receipt, and the live page leaves it out.
"""

import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from deploy.reference import last_good, moment, row, shown, table
from deploy.state import corrected, folders
from nomon.receipts import verify_round_dir
from nomon.versions import at, versions
from spec.entries import cutoff_block, season
from spec.formats import digest
from spec.formats import load as read_file
from spec.params import load as parameters

ROOT = Path(__file__).resolve().parent.parent
TEMPO = 360  # blocks; the value of the chain for a new subnet, which we do not change (docs/launch.md)
RECENT = 7  # rounds whose refused entries the live page lists
BESIDE = {"materials", "source-cache"}  # stand beside the networks for `nomon verify`
SHORT = 16  # characters of a hash in a table; the page of the round has all of them
RECEIPT = re.compile(rf"\[(?:local )?round [\w-]+, `([0-9a-f]{{{SHORT}}})`\]\(([^)]+)\)")
# The kinds of attack that networks.toml may name beside a hostile miner of ours, and the code that has to end each.
ATTACKS = {
    "copy": ("copy of an earlier entry", "B_KNOWN"),
    "bit": ("one bit turned", "X_HASH"),
    "output": ("too much output", "X_OUTPUT"),
    "early": ("claim that opens too early", "C_EARLY"),
}
SOURCE = re.compile(r"^Source: .*`[0-9a-f]{64}`", re.MULTILINE)


LOCAL_NOTE = (
    "> **Recorded on a local chain, not on the subnet.** The chain was made for a trial. Its blocks and accounts are in "
    "no public chain, and nobody was paid."
)


@dataclass(frozen=True)
class Round:
    folder: Path
    hash: str
    head: dict
    files: dict
    chain: list[dict]  # what the chain returned; empty until the weights were read back
    chain_hash: str | None
    signer: str
    network: dict | None  # the entry of networks.toml; None for a local chain

    @property
    def label(self) -> str:
        return ("" if self.network else "local ") + f"round {self.folder.name}"

    @property
    def address(self) -> str:
        return f"rounds/{self.head['network']}/{self.folder.name}/"

    @property
    def p(self) -> dict:
        return at(versions(self.head["network"]), self.head["round"]).p

    def receipt(self, up: str = "../") -> str:
        return f"[{self.label}, `{self.hash[:SHORT]}`]({up}{self.address})"


# --- Reading ---


def _context(base: Path, name: str, networks: dict) -> str:
    """The hotkey that signs the rounds in a folder. A chain that calls itself by the name of a public one is refused."""
    context, network = json.loads((base / "context.json").read_text()), networks.get(name)
    signer = context["validators"][0]
    if network is None:
        if context["genesis"] in [entry["genesis"] for entry in networks.values()]:
            raise ValueError(f"{base}: {name} has the genesis hash of a public chain")
    elif context["genesis"] != network["genesis"]:
        raise ValueError(f"{base}: this is not the chain that networks.toml calls {name}")
    elif signer != network["validators"][0]["hotkey"]:
        raise ValueError(f"{base}: networks.toml does not name the validator {signer}")
    return signer


def _in_place(r: Round) -> None:
    """A round of a public network has the blocks that the schedule gives it."""
    cut = cutoff_block(r.head["round"], r.network["first_cutoff"], r.p) if r.network else r.head["cutoff_block"]
    if (r.head["cutoff_block"], r.head["netuid"]) != (cut, r.network["netuid"] if r.network else r.head["netuid"]):
        raise ValueError(f"{r.folder}: block or subnet is not that of round {r.head['round']}")
    if not re.fullmatch(rf"{r.head['round']}(-[a-z0-9]+)*", r.folder.name):
        raise ValueError(f"{r.folder}: the folder of round {r.head['round']} has another name")


def _linked(rounds: list[Round]) -> None:
    """Every round names one before it, and the reading of the weights that it knew."""
    known: dict[str, Round] = {}
    for r in rounds:
        before = known.get(r.head["previous"])
        if (r.head["previous"] is not None or known) and before is None and r.head["corrects"] is None:
            raise ValueError(f"{r.folder}: the round before it is missing")
        if before and r.head["previous_chain"] not in (None, before.chain_hash):
            raise ValueError(f"{before.folder}/chain.json: not the reading that round {r.head['round']} names")
        known[r.hash] = r


def read(base: Path, name: str, networks: dict) -> list[Round]:
    """All rounds of one network, oldest first, with the corrected ones. What does not check stops the pages."""
    base = base / name
    if not base.is_dir() or not (folders(base) or (base / "context.json").exists()):
        return []  # at most a log of steps from before the first round
    signer, found = _context(base, name, networks), []
    limit = parameters(name)["max_round_file_bytes"]
    for folder in folders(base):
        try:
            checked = verify_round_dir(folder, validator_hotkey=signer, max_bytes=limit)
        except ValueError as error:
            raise ValueError(f"{folder}: {error}") from error
        if checked["round"]["network"] != name:
            raise ValueError(f"{folder}: a round of {checked['round']['network']}")
        raw = path.read_bytes() if (path := folder / "chain.json").exists() else None
        chain = (read_file("chain", raw, limit), digest("chain", raw)) if raw else ([], None)
        head, files = checked["round"], checked["files"]
        r = Round(folder, checked["round_hash"], head, files, *chain, signer, networks.get(name))
        _in_place(r)
        found.append(r)
    found.sort(key=lambda r: (r.head["round"], r.head["corrects"] is not None))
    _linked(found)
    return found


def standing(rounds: list[Round]) -> list[Round]:
    """The rounds without those that a later folder corrects."""
    over = corrected({r.hash: (r.head, str(r.folder)) for r in rounds})
    return [r for r in rounds if r.hash not in over]


# --- Words ---


def safe(text: str) -> str:
    """A text of somebody else, such as the name of a project, as plain words in Markdown and in HTML. A dot, a colon
    or an @ would make a link of `www.x.example`, of an address or of a mail address."""
    return re.sub(r"[^\w /+=,-]", lambda found: f"&#{ord(found[0])};", text).replace("_", "&#95;")


def link(url: str, words: str) -> str:
    """An address of somebody else. It keeps its own percent signs."""
    return f"[{safe(words)}]({quote(url, safe=':/?=&%+,;@~-._')})"


def percent(ppm: int) -> str:
    return f"{ppm / 10_000:g}%"


def who(entry: str) -> str:
    return "start line" if entry.startswith("start:") else f"`{entry}`"


def proven_table(head: str, rows: list[tuple], r: Round | None = None) -> str:
    """A table with a receipt in each row: that of `r`, or the last cell of the row."""
    return table(f"{head} Receipt |", [row(*cells, *([r.receipt()] if r else [])) for cells in rows])


def unproven(text: str) -> list[str]:
    """Lines with a number that names neither a round and its hash nor stands under a source with its hash."""
    wrong = []
    for section in re.split(r"^(?=## )", re.sub(r"```.*?```", "", text, flags=re.DOTALL), flags=re.MULTILINE):
        if SOURCE.search(section):
            continue
        for line in section.splitlines():
            words = re.sub(r"\]\([^)]*\)|&#\d+;", "", line)
            if re.search(r"\d", words) and not RECEIPT.search(line):
                wrong.append(line)
    return wrong


def receipts_of(rounds: list[Round]) -> str:
    """Each round once, for a number that is a sum over them."""
    return ", ".join(dict.fromkeys(r.receipt() for r in rounds))


def read_back(r: Round, rounds: list[Round]) -> str:
    """What stands behind a number of chain.json. The file came after the signature of its own round, so only a later
    round can sign for it."""
    named = {(other.head["previous"], other.head["previous_chain"]) for other in rounds}
    return "" if (r.hash, r.chain_hash) in named else ", not signed by a later round yet"


# --- The live page ---


def _holders(rounds: list[Round], shares: dict[str, int]) -> str:
    """Who holds the record of each domain, from the newest round that was scored."""
    now, rows = rounds[-1], []
    book = [(r, entry) for r in rounds for entry in r.files["records"]]
    for domain, base in shares.items():
        line = now.files["state"]["domains"].get(domain, {}).get("line", [])
        # A holder who left the subnet is still the one to beat, but has no gains that are paid.
        if not line or line[-1]["entry"].startswith("start:") or not line[-1]["gains"]:
            rows.append((domain, "vacant, so its share is burned", "none", "none", "none", percent(base)))
            continue
        entry = line[-1]["entry"]
        own = [(r, e) for r, e in reversed(book) if e["entry"] == entry and e["domain"] == domain]
        since = next(r for r, e in own if e["kind"] == "record")
        proven, gain = next((r, e["gain_ppm"]) for r, e in own if e["gain_ppm"] is not None)
        age = f"{now.head['round'] - since.head['round']} rounds ago, {since.receipt()}"
        gained = f"{percent(gain)}, {proven.receipt()}"
        rows.append((domain, who(entry), gained, against_start(now, entry, domain), age, percent(base)))
    head = "| Domain | Holder of the record | Proven gain | Cost against the start line | Record since | Base weight |"
    return proven_table(head, rows, now)


def against_start(r: Round, entry: str, domain: str) -> str:
    """The cost of a codec in parts of that of the start line, over the tasks that both finished."""
    cost = {(e["entry"], e["round"], e["index"]): e["cost"] for e in r.files["results"] if e["domain"] == domain}
    pairs = [
        (mine, cost[start, n, i])
        for (name, n, i), mine in cost.items()
        if name == entry and mine and cost.get((start := f"start:{domain}", n, i))
    ]
    if not pairs:
        return "not measured in this round"
    return f"{100 * sum(a for a, _ in pairs) / sum(b for _, b in pairs):.2f}%, over {len(pairs)} tasks"


def _testing(now: Round) -> str:
    rows = [
        (
            who(e["entry"]),
            e["domain"],
            e["tasks"],
            percent(e["proven_ppm"]),
            f"{e['rounds']} of {now.p['term_rounds']}",
        )
        for e in now.files["evidence"]
        if e["state"] == "testing"
    ]
    if not rows:
        return "No entry is in test."
    return proven_table("| Entry | Domain | Tasks seen | Gain proven until now | Rounds of its term |", rows, now)


def _ended(rounds: list[Round]) -> list[tuple[Round, str, str]]:
    """(round, entry, code) of each entry that was refused or ended, once."""
    seen: dict[str, tuple[Round, str, str]] = {}
    for r in rounds:
        entries = [e for domain in r.files["state"]["domains"].values() for e in domain["entries"]]
        for e in [*r.files["bundles"], *entries]:
            if e["reason"]:
                seen.setdefault(e["entry"], (r, e["entry"], e["reason"]))
    return list(seen.values())


def _refused(rounds: list[Round]) -> str:
    since = rounds[-1].head["round"] - RECENT
    rows = [(who(entry), f"`{code}`", r.receipt()) for r, entry, code in _ended(rounds) if r.head["round"] > since]
    return proven_table("| Entry | Code |", rows) if rows else "No entry was refused or ended in the last rounds."


def _sealed(now: Round) -> str:
    rows = [
        (who(e["entry"]), f"round {e['cutoff_round'] + now.p['sealed_rounds']}")
        for e in now.files["bundles"]
        if e["state"] == "committed"
    ]
    return proven_table("| Entry | Opens in |", rows, now) if rows else "No entry is sealed."


def _cheats(rounds: list[Round]) -> str:
    """What our own hostile miners tried, by kind of attack: how often, how it ended, and what their keys were paid."""
    now, ended = rounds[-1], _ended(rounds)
    kinds: dict[str, set[str]] = {}
    for miner in (now.network or {}).get("miners", []):
        if miner["kind"] == "hostile":
            kinds.setdefault(miner.get("attack", ""), set()).add(miner["hotkey"])
    if not kinds:
        return "No miner is labelled as hostile."
    rows = []
    for kind, keys in kinds.items():
        what, expected = ATTACKS.get(kind, ("not named", None))
        tries = [(r, code) for r, entry, code in ended if entry.split(":")[0] in keys]
        codes = Counter(code for _, code in tries)
        paid = [(r, ppm) for r in rounds for plan in r.files["weights"] for key, ppm, _ in plan["rows"] if key in keys]
        seen = {r.folder for r, _ in tries + paid}
        rows.append(
            (
                what,
                f"`{expected}`" if expected else "none",
                len(tries),
                ", ".join(f"`{code}` {count}" for code, count in sorted(codes.items())) or "none",
                percent(sum(ppm for _, ppm in paid)),
                receipts_of([r for r in rounds if r.folder in seen] or [now]),
            )
        )
    head = "| Attack | Expected end | Tries that ended | Ended with | Weight planned |"
    return (
        proven_table(head, rows)
        + "\n\nThe weight planned for their keys adds both mechanisms over all scored rounds, "
        + f"from {rounds[0].receipt()} to {now.receipt()}."
    )


def _split(r: Round, every: list[Round]) -> list[tuple]:
    """(mechanism, outside, team, burned, block on chain) as planned in one round."""
    rows = []
    for plan in r.files["weights"]:
        parts = Counter()
        for _, ppm, kind in plan["rows"]:
            parts[kind] += ppm
        blocks = {e["block"] for e in r.chain if e["mechanism"] == plan["mechanism"]}
        back = f"block {max(blocks):,}{read_back(r, every)}" if blocks else "not read back"
        rows.append((plan["mechanism"], *(percent(parts[k]) for k in ("outside", "team", "burned")), back))
    return rows


def _steering(rounds: list[Round], every: list[Round]) -> str:
    """Each change of the claims of the stakers, from the snapshots to the block of the weights."""
    rows, before = [], {}
    for r in rounds:
        if "stakes" not in r.files:
            continue
        stakes = r.files["stakes"]
        claims = ", ".join(f"{d} {percent(before.get(d, 0))} to {percent(v)}" for d, v in stakes["claims"].items())
        blocks = ", ".join(f"{block:,}" for block, _ in stakes["blocks"])
        rows.append(
            (stakes["season"], claims, blocks, f"{r.head['plan_block']:,}", _split(r, every)[1][-1], r.receipt())
        )
        before = stakes["claims"]
    head = "| Season | Claim of each domain | Stake counted at blocks | Weights planned at block | Steered weights on chain |"
    return proven_table(head, rows)


def next_change(r: Round) -> str:
    """When the stakers can move the claims again."""
    first = (season(r.head["round"], r.p) + 1) * r.p["season_rounds"]
    block = r.head["cutoff_block"] + (first - r.head["round"]) * r.p["round_blocks"]
    return f"The claims can change next in round {first}, with the cutoff at block {block:,} ({r.receipt()})."


def live(rounds: list[Round], shares: dict[str, int]) -> str:
    """What the live page says from the rounds of one public network."""
    scored = [r for r in rounds if r.head["state"] == "published"]
    if not scored:
        return ""
    now = scored[-1]
    parts = {
        "Entries in test": _testing(now),
        "Entries that were refused or ended": _refused(scored),
        "Sealed entries": _sealed(now),
        "Attempts to cheat": _cheats(scored),
        "Who is paid": proven_table("| Mechanism | Outside | Team | Burned | On chain |", _split(now, rounds), now),
        "Steering by the stakers": f"{_steering(scored, rounds)}\n\n{next_change(now)}",
    }
    text = _holders(scored, shares) + "".join(f"\n\n## {name}\n\n{part}" for name, part in parts.items())
    return refuse_unproven(text)


def refuse_unproven(text: str) -> str:
    if wrong := unproven(text):
        raise ValueError("a number without a round and a hash: " + wrong[0])
    return text


# --- The list ---


def index(rounds: list[Round]) -> str:
    """Every folder of one network, newest first."""
    rows = []
    for r in reversed(rounds):
        head, new = r.head, len(r.files.get("records", []))
        why = head["reason"] or next(
            (f"corrects `{head['corrects'][:SHORT]}`" for _ in [0] if head["corrects"]), "none"
        )
        blocks = (shown(head["cutoff_block"]), shown(head["selection_block"] or "none"))
        rows.append((head["round"], head["state"], *blocks, why, new, r.receipt()))
    head = "| Round | State | Cutoff block | Selection block | Reason | New rows in the record book |"
    return refuse_unproven(proven_table(head, rows))


# --- When the pages are old ---


def newest(rounds: list[Round], state: dict) -> str:
    """One sentence for the state line."""
    if not rounds:
        return ""
    r = rounds[-1]
    # A round may be newer than the last good answer of the chain, so a failed reading tells no age.
    began = "Its"
    if "failed" not in state:
        began = f"It began {shown(state['block'] - r.head['cutoff_block'])} blocks before this reading, and its"
    to = r.head["plan_block"] or r.head["cutoff_block"] + r.p["publish_block"]
    return (
        f"The newest is round {r.head['round']}, {r.head['state']}, from block {r.head['cutoff_block']:,} to block {to:,}. "
        f"{began} hash begins with {r.hash[:SHORT]}."
    )


def _ends(network: dict, state: dict, rounds: list[Round]) -> dict[str, datetime]:
    """Up to when each thing on a page made from this reading counts. Two tempos after the reading; two tempos after the
    weights, if there are any, because the validator sets them in every tempo; and when the next round had to be
    published. A reading that failed is old at once."""
    if "failed" in state:
        return {"failed": state["failed"]}

    def at(block: int) -> datetime:
        return state["time"] + timedelta(seconds=(block - state["block"]) * network["block_seconds"])

    ends = {"reading": at(state["block"] + 2 * TEMPO)}
    if state["weights_block"]:
        ends["weights"] = at(state["weights_block"] + 2 * TEMPO)
    if rounds:
        last = rounds[-1]
        ends["round"] = at(last.head["cutoff_block"] + last.p["round_blocks"] + last.p["publish_block"])
    return ends


def due(network: dict, state: dict, rounds: list[Round]) -> datetime:
    """When a page made from this reading is old."""
    return min(_ends(network, state, rounds).values())


def until(network: dict, state: dict, rounds: list[Round]) -> str:
    """The same in words, for a reader without JavaScript. An end before the reading itself needs its reason."""
    ends = _ends(network, state, rounds)
    why = min(ends, key=lambda name: ends[name])
    old = moment(ends[why])
    if why == "failed":
        return "This is old already, because the last reading of the chain failed."
    if ends[why] >= state["time"]:
        return f"This is old after {old}."
    if why == "weights":
        return f"The weights were already old at this reading: they counted as fresh until {old}."
    return f"A round was already overdue at this reading: it was to be published by {old}."


def listed(rounds: list[Round]) -> list[dict]:
    """The rounds for a program: one static file beside the folders, which can be read without it (API-01)."""
    return [
        {key: r.head[key] for key in ("corrects", "network", "round", "state")}
        | {"folder": r.address, "hash": r.hash, "public": r.network is not None}
        for r in rounds
    ]


# --- The generated parts ---


def played(base: Path, networks: dict) -> dict[str, list[Round]]:
    """{network: its rounds}, those of networks.toml first and then every local chain that has a folder."""
    local = {folder.name for folder in base.iterdir() if folder.is_dir()} - BESIDE if base.is_dir() else set()
    return {name: read(base, name, networks) for name in [*networks, *sorted(local - networks.keys())]}


def _on_chain(name: str, state: dict) -> str:
    """What the last reading of the chain says about the weights, with its block and its query."""
    failed, query = "failed" in state, f"The query: `uv run --locked deploy/state.py {name}`, "
    if "block" not in state:
        return f"## Weights on chain\n\nUnknown. {query}which failed on {moment(state['failed'])}. {last_good(state)}"
    rows = [row(number, "unknown" if failed else count or "none") for number, count in enumerate(state["weights"])]
    empty = [str(number) for number, count in enumerate(state["weights"]) if not count]
    age = state["block"] - state["weights_block"]
    said = (
        f"The newest weights of each mechanism{' that has any' if empty else ''} are from block "
        f"{state['weights_block']:,} or later, {age:,} blocks before the reading. "
        + (f"Without weights: mechanism {', '.join(empty)}. " if empty else "")
        if state["weights_block"] and not failed
        else ""
    )
    answer = f"at block {state['block']:,}, `{state['hash']}`."
    if failed:
        answer = f"which failed on {moment(state['failed'])}. {last_good(state)}"
    return (
        "## Weights on chain\n\n"
        + table("| Mechanism | Validators with weights on chain |", rows)
        + f"\n\n{said}{query}{answer}"
    )


def parts(rules: dict, networks: dict, states: dict, rounds: dict[str, list[Round]]) -> dict[str, str]:
    shares, lives, lists = {name: entry["weight_ppm"] for name, entry in rules["domain"].items()}, [], []
    for name, state in states.items():
        head = "| Domain | Holder of the record | Proven gain | Record since | Base weight |"
        empty = table(
            head, [row(domain, "vacant", *["not yet"] * 2, percent(share)) for domain, share in shares.items()]
        )
        lives += [
            f"## {name.capitalize()}\n\n{until(networks[name], state, rounds[name])}",
            live(standing(rounds[name]), shares) or f"{empty}\n\nThe share of a vacant domain is burned.",
            _on_chain(name, state),
        ]
    for name, found in rounds.items():
        if name in networks:
            said = f"\n\n{index(found)}" if found else " not yet. No round is published."
            lists.append(f"{name.capitalize()}:{said}")
        else:
            lists.append(f"## Rounds of a local chain, {name}\n\n{LOCAL_NOTE}\n\n{index(found)}")
    return {"live": "\n\n".join(lives), "rounds": "\n\n".join(lists)}
