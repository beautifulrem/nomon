"""Watch the subnet from outside (OBS-04): `python -m nomon.monitor testnet` prints two lines of JSON.

The first has all that is ours. The second is the same with the test files of the sources, whose hosts are not ours. So
a look that is cut off while they are silent still says how the validator is.

It reads only what everybody can read: every endpoint of networks.toml, the published round files and our public pages.
It needs no key and nothing of our hosts. deploy/status.py makes the status page and the alerts from what it prints.

- **Late is counted in blocks**, at one finalized block. A run that starts hours late says the same as one in time.
- **An endpoint is judged before the validator.** One that does not answer, stands still or is another chain is named
  and left out. If none is left, or two differ, the validator is not judged at all: `chain` then says why.
"""

import json
import re
import signal
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable, Generator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from spec.codes import Refused
from spec.entries import cutoff_block
from spec.formats import digest
from spec.formats import load as read_file
from spec.params import load

from .chain import CHECKED_RUNTIMES, MECHANISM_STEP, STALE_SECONDS, SUBTENSOR, Block, _final, _hotkeys, _time, connect
from .fetch import download
from .pause import load as load_pauses
from .pause import paused

ROOT = Path(__file__).resolve().parent.parent
# None of these numbers is a rule, so none stands in rules.toml: another monitor may choose others.
AHEAD_SECONDS = 60  # by which two clocks may differ. A time further ahead is wrong, and nothing is known from it
TRIES = 3
BOUND_SECONDS = 40  # for one step with one endpoint
LATE_PART = 4  # weights are late a tempo and a quarter after the last ones: the validator sends in every tempo
ROUND_GRACE = 600  # blocks after `publish_block`, so 23 hours after the draw. Then the round is late
LOOK_BACK = 5  # how many rounds before the due one are looked for
# A program of ours that did not write for so long stands still. The longest honest silence is a job of 48 minutes, and
# its file goes out once an hour, with the site.
SILENT_SECONDS = 4 * 3600
CODE = re.compile(r"\w{1,40}", re.ASCII)  # of an alert. It ends in a public issue
MOST_PAGE_BYTES = 5_000_000
GET_SECONDS = 30  # for one try to get one file. All that can be asked at the same time is


class Silent(Exception):
    """No answer in time. Not an OSError, which the SDK would take for a lost connection and ask again."""


@contextmanager
def bounded() -> Generator[None]:
    """An endpoint that takes our question and never answers must not hold the monitor."""

    def over(*_):
        raise Silent(f"no answer within {BOUND_SECONDS} seconds")

    before = signal.signal(signal.SIGALRM, over)
    signal.alarm(BOUND_SECONDS)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)


def _ask(url: str, question: Callable[[], Any], tries: int = 1):
    """The answer of an endpoint, or None. Every miss is named."""
    for number in range(1, tries + 1):
        try:
            with bounded():
                return question()
        except Exception as error:  # noqa: BLE001 - an endpoint can answer anything, and the look goes on
            print(f"no answer from {url}, try {number} of {tries}: {error!r}", file=sys.stderr)
    return None


def _open(url: str, network: dict, connect: Callable[[str], Any], clock: Callable[[], float]) -> tuple[dict, Any]:
    """What an endpoint is good for, and the connection if it may be asked about the subnet."""

    def head():
        link = connect(url)
        if link.query(("System", "BlockHash"), [0]) != network["genesis"]:
            return link, None, None
        number = link.finalized_block
        return link, number, int(clock()) - _time(link, number)

    found = _ask(url, head, TRIES)
    if found is None:
        return {"url": url, "state": "unreachable", "block": None, "age_seconds": None}, None
    link, block, age = found
    state = "another chain" if block is None else "frozen" if age > STALE_SECONDS else "ok"
    if state == "ok" and age < -AHEAD_SECONDS:
        state = "ahead of time"
    return {"url": url, "state": state, "block": block, "age_seconds": age}, link if state == "ok" else None


def _facts(link, network: dict, number: int) -> dict:
    """The chain's program, the tempo and our validators with the age of their weights, as one endpoint tells them at one
    finalized block."""
    netuid = network["netuid"]

    def ask(name: str, *ids: int):
        if (value := link.query((SUBTENSOR, name), list(ids), block=number)) is None:
            raise Refused("I_CHAIN", f"no {name} at block {number}")
        return value

    at: Block = _final(link, number)
    keys = _hotkeys(link, netuid, number)
    indexes = [netuid + m * MECHANISM_STEP for m in range(ask("MechanismCountCurrent", netuid))]
    changed = [ask("LastUpdate", index) for index in indexes]
    validators = []
    for hotkey in (validator["hotkey"] for validator in network["validators"]):
        uid = keys.index(hotkey) if hotkey in keys else None
        # A UID without weights has the block of its registration in LastUpdate.
        last = [
            blocks[uid] if ask("Weights", index, uid) else None
            for index, blocks in zip(indexes, changed, strict=True)
            if uid is not None
        ]
        validators.append({"hotkey": hotkey, "uid": uid, "last": last})
    tempo = ask("Tempo", netuid)
    judged = _judged(validators, number, tempo + tempo // LATE_PART)
    runtime = link.query(("System", "LastRuntimeUpgrade"), block=number)["spec_version"]
    known = {"runtime": runtime, "runtime_checked": runtime in CHECKED_RUNTIMES}
    return {"at": at, "tempo": tempo, "epoch": ask("LastEpochBlock", netuid), "validators": judged} | known


def _judged(validators: list[dict], number: int, limit: int) -> list[dict]:
    """The validators with the age of their weights in blocks."""

    def row(mechanism: int, last: int | None) -> dict:
        age = None if last is None else number - last
        if age is not None and age < 0:
            raise Refused("I_CHAIN", f"weights from block {last}, after block {number}")
        state = "none" if age is None else "late" if age > limit else "fresh"
        return {"mechanism": mechanism, "block": last, "age": age, "state": state}

    return [
        {"hotkey": v["hotkey"], "uid": v["uid"], "weights": [row(m, last) for m, last in enumerate(v["last"])]}
        for v in validators
    ]


def chain_view(network: dict, connect: Callable[[str], Any], clock: Callable[[], float]) -> dict:
    opened = [_open(url, network, connect, clock) for url in network["endpoints"]]
    said: dict = {"endpoints": [row for row, _ in opened], "chain": "unseen", "validators": []}
    said |= dict.fromkeys(("block", "hash", "block_time", "runtime", "runtime_checked", "tempo", "epoch"))
    good = [(row, link) for row, link in opened if link]
    if not good:
        return said
    # A block's hash is read from the block after it, so this is one before the last that all of them have as final.
    number = min(row["block"] for row, _ in good) - 1
    answers = []
    for row, link in good:
        facts = _ask(row["url"], lambda link=link: _facts(link, network, number))
        if facts is None:
            row["state"] = "unreachable"
        else:
            answers.append(facts)
    if not answers:
        return said
    if any(facts != answers[0] for facts in answers):
        return said | {"chain": "differ"}
    facts = answers[0]
    at = {"block": number, "hash": f"0x{facts['at'].hash}", "block_time": facts["at"].time}
    told = ("runtime", "runtime_checked", "tempo", "epoch", "validators")
    return said | at | {"chain": "ok", **{k: facts[k] for k in told}}


# --- What we publish ---


type Got = tuple[bytes | None, str | None]


def _get(address: str, limit: int, p: dict[str, int]) -> Got:
    """The file at a public address, or None and why. Asked twice, because one lost connection is no dead host."""
    why = None
    with tempfile.TemporaryDirectory(prefix="nomon-monitor-") as scratch:
        target = Path(scratch) / "file"
        for number in (1, 2):
            try:
                download(address, target, limit, time.monotonic() + GET_SECONDS, p)
                return target.read_bytes(), None
            except Refused as error:
                why = str(error)
                print(f"no answer from {address}, try {number} of 2: {why}", file=sys.stderr)
    return None, why


def _all(addresses: Sequence[str], limit: int, p: dict[str, int]) -> list[Got]:
    """The files at these addresses, asked for side by side, so that silent hosts cost the time of one."""
    with ThreadPoolExecutor(max_workers=len(addresses) or 1) as pool:
        return list(pool.map(lambda address: _get(address, limit, p), addresses))


def _round(network: dict, p: dict[str, int], block: int | None) -> dict | None:
    """The newest published round, against the newest that is due at a block. None: there is no address or no block."""
    if block is None or "rounds" not in network:
        return None
    limit = p["max_round_file_bytes"]
    first = cutoff_block(0, network["first_cutoff"], p) + p["publish_block"] + ROUND_GRACE
    due = (block - first) // p["round_blocks"]
    bases = {number: f"{network['rounds']}/{number}" for number in range(due, max(-1, due - LOOK_BACK), -1)}
    heads = _all([f"{base}/round.json" for base in bases.values()], limit, p)
    for (number, base), (raw, _) in zip(bases.items(), heads, strict=True):
        if raw is None:
            continue
        files = "differ"
        try:
            summary = read_file("round", raw, limit)
            records, _ = _get(f"{base}/records.json", limit, p)
            if records is None:
                files = "missing"
            elif (summary["round"], summary["files"].get("records.json")) == (number, digest("records", records)):
                files = "ok"
        except (Refused, ValueError) as error:
            print(f"{base}/round.json: {error}", file=sys.stderr)
        return {"due": due, "number": number, "state": "fresh" if number == due else "late", "files": files}
    return {"due": due, "number": None, "state": "none", "files": None}


def _programs(network: dict, p: dict[str, int], now: int) -> list[dict] | None:
    """What the programs of our validator want somebody to see. None: no address, or no such file there."""
    if "rounds" not in network:
        return None
    raw, _ = _get(f"{network['rounds']}/alerts.json", p["max_round_file_bytes"], p)
    if raw is None:
        return None
    try:
        rows = []
        for name, said in sorted(json.loads(raw)["programs"].items()):
            alerts = [{"code": str(row["code"]), "round": row["round"]} for row in said["alerts"]]
            if not all(CODE.fullmatch(word) for word in (name, *(row["code"] for row in alerts))):
                raise ValueError("a name or a code with other characters")
            if not all(row["round"] is None or type(row["round"]) is int for row in alerts):
                raise ValueError("a round that is no number")
            if int(said["at"]) > now + AHEAD_SECONDS:
                raise ValueError("a time that is still to come")
            state = "silent" if now - int(said["at"]) > SILENT_SECONDS else "ok"
            rows.append({"name": name, "at": int(said["at"]), "state": state, "alerts": alerts})
        return rows
    except (LookupError, TypeError, ValueError, AttributeError) as error:
        print(f"alerts.json: {error!r}", file=sys.stderr)
        return None


def _pauses(name: str, block: int | None) -> list[str] | None:
    """The domains that are paused at a block. None: pauses.toml is wrong, so nobody can say."""
    if block is None:
        return []
    try:
        return sorted(paused(load_pauses(), name, block))
    except Exception as error:  # noqa: BLE001 - a wrong file can raise anything, and the look goes on
        print(f"pauses.toml: {error!r}", file=sys.stderr)
        return None


def _pages(network: dict, p: dict[str, int]) -> list[dict]:
    pages = network.get("pages", {})
    asked = zip(pages.items(), _all([*pages.values()], MOST_PAGE_BYTES, p), strict=True)
    return [{"name": name, "url": url, "state": "dead" if why else "ok"} for (name, url), (_, why) in asked]


def canaries() -> list[str]:
    """The files by which a draw tells a dead host from a dead package. One that is gone would blame the host."""
    lists = [tomllib.loads(path.read_text())["files"] for path in sorted((ROOT / "sources").glob("*.toml"))]
    return [url for files in lists for url in files.get("canaries", [])]


def _hosts(urls: Sequence[str], p: dict[str, int]) -> list[dict]:
    asked = zip(urls, _all(urls, MOST_PAGE_BYTES, p), strict=True)
    return [
        {"host": urlsplit(url).hostname, "url": url, "state": "dead" if why else "ok", "why": why}
        for url, (_, why) in asked
    ]


def looks(
    name: str,
    network: dict,
    p: dict[str, int],
    canaries: Sequence[str] = (),
    connect: Callable[[str], Any] = connect,
    clock: Callable[[], float] = time.time,
) -> Generator[dict]:
    """What can be seen from outside at one moment: first what is ours, then the same with the foreign hosts."""
    chain = chain_view(network, connect, clock)
    ours = {
        "v": 1,
        "network": name,
        "netuid": network["netuid"],
        "time": int(clock()),
        **chain,
        "round": _round(network, p, chain["block"]),
        "programs": _programs(network, p, int(clock())),
        "pages": _pages(network, p),
        "canaries": [],
        "pauses": _pauses(name, chain["block"]),
    }
    yield ours
    yield ours | {"canaries": _hosts(canaries, p)}


if __name__ == "__main__":
    which = sys.argv[1]
    known = tomllib.loads((ROOT / "networks.toml").read_text())[which]
    for said in looks(which, known, load(which), canaries()):
        print(json.dumps(said), flush=True)
