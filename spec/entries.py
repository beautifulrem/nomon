"""From a commitment on chain to a place in a run. docs/engine.md, section 5, and docs/formats.md, section 2, have the
reasons.

A field of a commitment is [kind, bytes in hex, drand round]. The kind is "raw", "sealed" or "other", and only a sealed
one has a round.
"""

import hashlib

from .codes import Refused
from .formats import read_text, tagged
from .params import names

# The drand network "quicknet" published its first round at this moment, and one more every three seconds since.
DRAND_START, DRAND_SECONDS = 1_692_803_367, 3
LICENCES = names("licences")


# --- Clock ---


def cutoff_block(round_: int, first: int, p: dict[str, int]) -> int:
    return first + p["round_blocks"] * round_


def round_of(block: int, first: int, p: dict[str, int]) -> int:
    """The round that a commitment in this block belongs to: the first whose cutoff comes after it."""
    return max(0, (block - first) // p["round_blocks"] + 1)


def season(round_: int, p: dict[str, int]) -> int:
    return round_ // p["season_rounds"]


def drand_time(drand_round: int) -> int:
    return DRAND_START + DRAND_SECONDS * (drand_round - 1)


def drand_round_at(moment: int) -> int:
    """The first drand round that is published at a moment or after it."""
    return -(-(moment - DRAND_START) // DRAND_SECONDS) + 1


# --- Commitment and claim ---


def is_entry(fields: list) -> bool:
    """Everything is an entry but the texts about lists, tasks and results, which validators commit."""
    try:
        letters = {read_text(bytes.fromhex(data).decode())[0] if kind == "raw" else kind for kind, data, _ in fields}
    except ValueError:  # not UTF-8, or no text of ours
        return True
    return not letters or not letters <= {"l", "t", "s"}


def is_reveal(fields: list, claim_hash: str) -> bool:
    """Whether a raw commitment in hash-first mode is the reveal of `claim_hash` rather than a new entry."""
    if len(fields) != 1 or fields[0][0] != "raw":
        return False
    try:
        raw = bytes.fromhex(fields[0][1])
        return hashlib.sha256(raw).hexdigest() == claim_hash and read_text(raw.decode())[0] == "r"
    except ValueError:
        return False


def enter(
    fields: list, registered: bool, entered: bool, cutoff_time: int, block_seconds: int, p: dict[str, int]
) -> None:
    """Refuse what stood on chain at a cutoff and cannot be an entry. `entered`: the hotkey has one in this season."""
    if not registered:
        raise Refused("C_UNREGISTERED")
    if entered:
        raise Refused("C_SECOND")
    if p["time_lock"]:
        if len(fields) != 1 or fields[0][0] != "sealed":
            raise Refused("C_FORMAT", "not one time-locked field")
        if drand_time(fields[0][2]) < cutoff_time + p["sealed_rounds"] * p["round_blocks"] * block_seconds:
            raise Refused("C_EARLY")
        return
    if len(fields) != 1 or fields[0][0] != "raw":
        raise Refused("C_FORMAT", "not one raw field")
    try:
        kind = read_text(bytes.fromhex(fields[0][1]).decode())[0]
    except UnicodeDecodeError:
        raise Refused("C_FORMAT", "not a text") from None
    if kind == "r":
        raise Refused("C_EARLY", "claim is not sealed")
    if kind != "c":
        raise Refused("C_FORMAT", "not a claim hash")


def _parse_claim(content: bytes | None, hotkey: str, claim_hash: str | None = None) -> tuple:
    if content is None:
        raise Refused("C_FORMAT", "not a text")
    try:
        text = content.decode()
    except UnicodeDecodeError:
        raise Refused("C_FORMAT", "not a text") from None
    claim = read_text(text)
    if claim[0] != "r":
        raise Refused("C_FORMAT", "not a claim")
    if claim_hash is not None and hashlib.sha256(content).hexdigest() != claim_hash:
        raise Refused("C_MISMATCH", "claim does not match the hash")
    if claim[3] != hotkey:
        raise Refused("C_MISMATCH", "names another hotkey")
    return claim


def open_claim(
    content: bytes | None,
    drand_round: int,
    last_moment: int,
    hotkey: str,
    p: dict[str, int] | None = None,
    *,
    claim_hash: str | None = None,
    reveal_block: int | None = None,
    opening_cutoff: int = 0,
) -> tuple:
    """Fields of an opened claim, whether time-locked or hash-first.

    `content` is None if the round's signature does not open a seal or no reveal arrived. `last_moment` is the time of
    the block `open_blocks` after the cutoff of the opening round.
    """
    if p is None or p["time_lock"]:
        if drand_time(drand_round) > last_moment:
            raise Refused("C_LATE")
        return _parse_claim(content, hotkey)
    if claim_hash is None:
        raise ValueError("hash-first opening needs claim_hash")
    if reveal_block is not None and reveal_block < opening_cutoff:
        raise Refused("C_EARLY")
    if reveal_block is None or reveal_block > opening_cutoff + p["open_blocks"]:
        raise Refused("C_LATE")
    return _parse_claim(content, hotkey, claim_hash)


# --- Bundle ---


def licensed(licence: str, text_bytes: int | None) -> None:
    """Refuse a bundle whose licence is not on the list, or that comes without its text.

    `text_bytes` is the size of the file LICENSE, as the manifest states it or as it lies on a disk; None if there is no
    such file. The winner is mirrored, used and shipped by others, so a name alone is not enough.
    """
    if licence not in LICENCES or not text_bytes:
        raise Refused("B_LICENCE", licence)


# --- Order and queue ---


def place(row: dict, cutoff_hash: str, team: list[str]) -> list:
    """Sorts rows of bundles.json in the order of their commitments. Our own come last, as networks.toml lists them."""
    hotkey = row["hotkey"]
    return [team.index(hotkey) + 1 if hotkey in team else 0, row["block"], tagged("tie", cutoff_hash, hotkey)]


def starts(
    queue: list[tuple[str, str]],
    running: list[tuple[str, str]],
    codecs: dict[str, int],
    round_bytes: dict[str, int],
    sealed_bytes: dict[tuple[str, str], int],
    p: dict[str, int],
) -> list[tuple[str, str]]:
    """Which waiting entries, each as (entry, domain), begin in this run. `queue` is in the order of `place`.

    `codecs` counts those that run in a domain beside the entries: the start line, the holder, and sometimes the one
    before it. `round_bytes` are old and new trees of this round's tasks, `sealed_bytes` those of the rounds that an
    entry was sealed in. A domain without tasks starts nobody.
    """
    load = sum(size * codecs[domain] for domain, size in round_bytes.items())
    load += sum(round_bytes[domain] for _, domain in running)
    started, first = [], None
    closed = {domain for domain, size in round_bytes.items() if not size}
    for entry, domain in queue:
        if domain in closed:
            continue
        first = first or (entry, domain)
        more = round_bytes[domain] + sealed_bytes[entry, domain]
        if load + more > p["max_run_bytes"]:
            closed.add(domain)
            continue
        load += more
        started.append((entry, domain))
    return started if started or running or not first else [first]
