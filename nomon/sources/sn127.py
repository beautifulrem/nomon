"""Subnet 127 (ZILS): models that its validators accepted, against the parent that the subnet fixes.

A miner commits the hash of a model, its repository and its revision on chain (read only; mainnet is never signed).
The chain keeps only the newest commitment of each miner, so they are read every ten minutes. The list of accepted
hashes comes from one validator's server and is read once an hour.
"""

import json as _json
import re as _re
from collections.abc import Callable as _Callable
from collections.abc import Iterator as _Iterator
from collections.abc import Sequence as _Sequence
from pathlib import Path as _Path
from typing import Any as _Any

from nomon.fetch import download as _download
from spec.params import subnet as _subnet

from .memory import EARLY as _EARLY
from .memory import Later as _Later
from .memory import Memory as _Memory
from .memory import P as _P
from .memory import Version as _Version
from .web import Failed as _Failed
from .web import Reply as _Reply
from .weights import REPOSITORY as _REPOSITORY
from .weights import fetch_sample as _fetch_sample
from .weights import licence_of as _licence_of
from .weights import normalise_sample as _normalise_sample
from .weights import page_of as _page_of
from .weights import verify_sample as _verify_sample
from .weights import weights_of as _weights_of

__all__ = ["fetch", "list", "normalise", "verify"]

CHAIN, ACCEPTED = "https://entrypoint-finney.opentensor.ai/", "https://training.zils.ai/v1/network/soup"
# Storage keys: for the names of a pallet and of its item two 64-bit xxHashes each. The first ends with the subnet, 127.
COMMITMENTS = "0xca407206ec1ab726b2636c4b145ac287419a60ae8b01e6dcaebd7317e43c69bf7f00"  # Commitments.CommitmentOf
TIME = "0xf0c365c3cf59d671eb72da0e7a4113c49f1f0515f462cdcf84e0f1d6045dfcbb"  # Timestamp.Now, in milliseconds
NUMBER = "0x26aa394eea5630e07c48ae0c9558cef702a5c1b19ab7a04f536c519aca4983ac"  # System.Number
SLOT = 12  # seconds between two blocks, or more
COMMITMENT = rf"zilsb(?:2|3:[\w-]+):([0-9a-f]{{64}}):([0-9a-f]{{40}}):({_REPOSITORY})"
FIXED = _subnet("sn127")  # the age of the subnet, and the parent of each of its pools


def _call(since: _Memory, method: str, *parameters) -> tuple[_Reply, _Any]:
    question = _json.dumps({"id": 1, "jsonrpc": "2.0", "method": method, "params": parameters}).encode()
    reply = since.ask(CHAIN, {"Content-Type": "application/json"}, question)
    answer = reply.json()
    if "error" in answer:
        raise _Failed(f"{method}: {answer['error']}")
    return reply, answer["result"]


def _read(stored: str) -> tuple[int, str]:
    """Block and text of a commitment: 8 bytes deposit, 4 bytes block, the number of fields, then the fields."""
    value, text, at = bytes.fromhex(stored[2:]), b"", 13
    for _ in range(value[12] >> 2):
        if not 1 <= value[at] <= 129:  # not plain text but a hash or a time lock
            break
        text += value[at + 1 : at + value[at]]
        at += value[at]
    return int.from_bytes(value[8:12], "little"), text.decode("ascii", "replace")


def _time_of(block: int, head: _Sequence[int], before: _Sequence[int] | None) -> int:
    """When a block was made. Counted from an earlier block, the time is right or too early, but never too late."""
    number, time = before if before and block > before[0] else head
    return time + SLOT * (block - number)


def _commitments(since: _Memory) -> _Iterator[_Version]:
    """Remember each commitment at its first sight. We read only the newest values; older ones need an archive."""
    _, keys = _call(since, "state_getKeysPaged", COMMITMENTS, since.limits["most_keys"])
    reply, result = _call(since, "state_queryStorageAt", [TIME, NUMBER, *keys])
    values = {key: value for key, value in result[0]["changes"] if value}
    number, time = (int.from_bytes(bytes.fromhex(values[key][2:]), "little") for key in (NUMBER, TIME))
    head, before = [number, time // 1000], since.recall("head")
    raw = None
    for block, text in sorted(_read(values[key]) for key in keys if key in values):
        found = _re.fullmatch(COMMITMENT, text)
        if not found or since.recall(f"commitment {found[1]}"):
            continue
        raw = raw or since.keep(reply)
        seen = {"first_seen": reply.at, "absent": before and before[1], "raw": raw}
        seen["published"] = _time_of(block, head, before)
        since.remember(f"commitment {found[1]}", {"name": found[3], "revision": found[2], "seen": seen})
    since.remember("head", head)
    yield from ()


def _accepted(since: _Memory) -> _Iterator[_Version]:
    """Queue every hash that the list of accepted models did not have before."""
    if since.now() < since.recall("next list", 0):
        return
    reply, _ = since.look(ACCEPTED)
    since.remember("next list", since.now() + since.limits["list_every_minutes"] * 60 - _EARLY)
    if reply:
        since.keep(reply)
        for tier in reply.json()["tiers"]:
            pool, hashes = f"accepted {tier['pool']}", {*tier["intake"]["graded"]}
            known = since.recall(pool)
            for digest in () if known is None else sorted(hashes.difference(known)):
                since.queue(digest, tier["pool"])
            since.remember(pool, sorted(hashes.union(known or ())))
    yield from ()


def _model(since: _Memory, digest: str, pool: str) -> _Iterator[_Version]:
    commitment = since.recall(f"commitment {digest}")
    if not commitment:
        raise _Later("accepted, but its commitment was not on chain when we looked")
    name, revision, (parent, old_revision) = commitment["name"], commitment["revision"], FIXED["parents"][pool]
    new_page = _page_of(since, name, revision)
    new_licence = _licence_of(new_page)
    if new_page.get("gated") or new_licence is None:
        return
    cached_parent = since.recall(f"parent {pool}")
    if isinstance(cached_parent, dict):
        old_licence: str = cached_parent["licence"]
        parent_files = cached_parent["files"]
    else:
        old_page = _page_of(since, parent, old_revision)
        checked_old = _licence_of(old_page)
        if old_page.get("gated") or checked_old is None:
            return
        old_licence = checked_old
        parent_files = _weights_of(since, parent, old_revision, keep=True)[0]
        since.remember(f"parent {pool}", {"files": parent_files, "licence": old_licence})
    files, _, uploaded = _weights_of(since, name, revision, keep=True)
    yield _Version(
        name=name,
        addresses=[],
        platform="any",
        licence=" AND ".join(sorted({new_licence, old_licence})),
        version_new=revision,
        version_old=old_revision,
        new_files=files,
        old_files=parent_files,
        published_from="block of the commitment",
        project_since=FIXED["since"],
        trace=uploaded,
        trace_from="huggingface:lastCommit:date",
        **commitment["seen"],
    )


def list(since: _Memory) -> _Iterator[_Version]:
    yield from since.each(_commitments, _accepted, lambda since: since.work(lambda *item: _model(since, *item)))


def fetch(candidate: dict, folder: _Path, *, p: dict[str, int] = _P, get: _Callable = _download) -> dict:
    return _fetch_sample("sn127", candidate, folder, p=p, get=get)


def verify(files: dict, *, p: dict[str, int] = _P) -> dict:
    return _verify_sample("sn127", files, p=p)


def normalise(
    file: _Path,
    output: _Path | None = None,
    *,
    limit: int | None = None,
    p: dict[str, int] = _P,
) -> dict:
    return _normalise_sample(file, output, limit=limit, p=p)
