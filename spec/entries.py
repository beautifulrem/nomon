"""From a commitment on chain to a place in a run. docs/engine.md, section 5, and docs/formats.md, section 2, have the
reasons.

A field of a commitment is [kind, bytes in hex, drand round]. The kind is "raw", "sealed" or "other", and only a sealed
one has a round.
"""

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


def enter(
    fields: list, registered: bool, entered: bool, cutoff_time: int, block_seconds: int, p: dict[str, int]
) -> None:
    """Refuse what stood on chain at a cutoff and cannot be an entry. `entered`: the hotkey has one in this season."""
    if not registered:
        raise Refused("C_UNREGISTERED")
    if entered:
        raise Refused("C_SECOND")
    if len(fields) != 1 or fields[0][0] != "sealed":
        raise Refused("C_FORMAT", "not one time-locked field")
    if drand_time(fields[0][2]) < cutoff_time + p["sealed_rounds"] * p["round_blocks"] * block_seconds:
        raise Refused("C_EARLY")


def open_claim(content: bytes | None, drand_round: int, last_moment: int, hotkey: str) -> tuple:
    """Fields of the claim in a seal, or a refusal. `content` is None if the round's signature does not open it.

    `last_moment` is the time of the block `open_blocks` after the cutoff of the opening round.
    """
    if drand_time(drand_round) > last_moment:
        raise Refused("C_LATE")
    try:
        text = (content or b"").decode()
    except UnicodeDecodeError:
        raise Refused("C_FORMAT", "not a text") from None
    claim = read_text(text)
    if claim[0] != "r":
        raise Refused("C_FORMAT", "not a claim")
    if claim[3] != hotkey:
        raise Refused("C_MISMATCH", "names another hotkey")
    return claim


# --- Bundle ---


def licensed(licence: str, text_bytes: int | None) -> None:
    """Refuse a bundle whose licence is not on the list, or that comes without its text.

    `text_bytes` is the size of the file LICENSE, as the manifest states it or as it lies on a disk; None if there is no
    such file. The winner is mirrored, used and shipped by others, so a name alone is not enough.
    """
    if licence not in LICENCES or not text_bytes:
        raise Refused("B_LICENCE", licence)


# --- Order and queue ---


def order(rows: list[dict], cutoff_hashes: dict[int, str], team: list[str]) -> list[dict]:
    """Rows of bundles.json in the order of their commitments. Our own come last, as networks.toml lists them."""

    def key(row: dict) -> tuple:
        hotkey = row["hotkey"]
        ours = team.index(hotkey) + 1 if hotkey in team else 0
        return ours, row["block"], tagged("tie", cutoff_hashes[row["cutoff_round"]], hotkey)

    return sorted(rows, key=key)


def starts(
    queue: list[tuple[str, str]],
    running: list[tuple[str, str]],
    holders: set[str],
    round_bytes: dict[str, int],
    sealed_bytes: dict[tuple[str, str], int],
    tests_left: dict[str, int],
    p: dict[str, int],
) -> list[tuple[str, str]]:
    """Which waiting entries, each as (entry, domain), begin in this run. `queue` is in the order of `order`.

    `holders` are the domains with a record holder beside the start line. `round_bytes` are old and new trees of this
    round's tasks, `sealed_bytes` those of the rounds that an entry was sealed in. A domain without tasks starts nobody.
    """
    left = dict(tests_left)
    load = sum(size * (1 + (domain in holders)) for domain, size in round_bytes.items())
    load += sum(round_bytes[domain] for _, domain in running)
    started, first = [], None
    closed = {domain for domain, size in round_bytes.items() if not size}
    for entry, domain in queue:
        if domain in closed or not left[domain]:
            continue
        first = first or (entry, domain)
        more = round_bytes[domain] + sealed_bytes[entry, domain]
        if load + more > p["max_run_bytes"]:
            closed.add(domain)
            continue
        load += more
        left[domain] -= 1
        started.append((entry, domain))
    return started if started or running or not first else [first]
