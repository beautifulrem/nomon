"""Debian `sid`, section `main`, Linux on arm64.

A package is public in `incoming`, the service for Debian's own build machines, up to six hours before the archive lists
it. Both have signed indexes with a date. The first index that names a file says when it was published, and the first
that names its source package says when its content could be known.
"""

import lzma as _lzma
import re as _re
from collections.abc import Callable as _Callable
from collections.abc import Iterator as _Iterator
from compression import zstd as _zstd
from email.utils import parsedate_to_datetime as _parsedate_to_datetime
from hashlib import sha256 as _sha256
from pathlib import Path as _Path

from nomon.fetch import download as _download

from .memory import File as _File
from .memory import Memory as _Memory
from .memory import P as _P
from .memory import Version as _Version
from .memory import Wait as _Wait
from .package import fetch_pair as _fetch_pair
from .package import normalise_file as _normalise_file
from .package import verify_pair as _verify_pair
from .web import Failed as _Failed

__all__ = ["fetch", "list", "normalise", "verify"]

ARCHIVE = "https://deb.debian.org/debian"
SID, INCOMING = f"{ARCHIVE}/dists/sid", "https://incoming.debian.org/debian-buildd/dists/buildd-unstable"
PACKAGES, SOURCES = "main/binary-arm64/Packages.xz", "main/source/Sources.xz"
# The source packages that two old indexes name, each index under a line with its date. The recorder
# never asks for them: snapshot.py does.
SINCE = _Path(__file__).resolve().parents[2] / "sources/debian.since.txt"
PROOF = "InRelease -> Packages:SHA256 (.deb in Debian main carries no embedded signature)"


def _find(pattern: str, index: str) -> str:
    found = _re.search(pattern, index, _re.MULTILINE)
    if not found:
        raise _Failed(f"nothing like {pattern} in the index")
    return found[1]


def _date_of(release: bytes) -> int:
    head, _, _ = release.decode().partition("\nSHA256:\n")
    return int(_parsedate_to_datetime(_find(r"^Date: (.+)$", head)).timestamp())


def _baseline(since: _Memory, suite: str) -> int | None:
    """The Date of the last accepted list of this suite, also from a memory made before dates were stored."""
    if (known := since.recall(f"date {suite}")) is not None:
        return known
    sha = since.recall(f"look {suite}/InRelease", {}).get("sha256")
    for path in since.days.glob(f"*/{since.source}/{sha}.zst") if sha else ():
        try:
            date = _date_of(since.reread(f"{path.parent.parent.name}/{since.source}/{path.name}"))
        except _Failed, OSError, TypeError, UnicodeDecodeError, ValueError, _zstd.ZstdError:
            pass
        else:
            since.remember(f"date {suite}", date)
            return date
    return None


def _new_index(since: _Memory, suite: str, *names: str) -> _Iterator[tuple[str, str, dict, bool]]:
    """Of the named indexes those that changed: name, stored reply, when what is new was seen, and whether a list was known before."""
    last = _baseline(since, suite)
    reply, before = since.look(f"{suite}/InRelease")
    if reply is None:
        return
    since.keep(reply)
    date = _date_of(reply.body)
    if last is not None and date < last:
        # The archive never goes back, but a machine of its content network can still have the list before the last one.
        raise _Wait(since.now(), f"{reply.url}: from before the one that we read last")
    since.remember(f"date {suite}", date)
    _, _, sums = reply.body.decode().partition("\nSHA256:\n")
    for name in names:
        digest = _find(rf"^ ([0-9a-f]{{64}}) +\d+ {name}$", sums)
        if digest == since.recall(f"digest {suite} {name}"):
            continue
        index = since.ask(f"{suite}/{name.rpartition('/')[0]}/by-hash/SHA256/{digest}")
        if _sha256(index.body).hexdigest() != digest:
            raise _Failed(f"{index.url}: other bytes than its name says")
        since.remember(f"digest {suite} {name}", digest)
        raw = since.keep(index)
        yield name, raw, {"published": date, "first_seen": index.at, "absent": before, "raw": raw}, last is not None


def _paragraphs(packed: bytes, most: int) -> _Iterator[dict[str, str]]:
    unpacker = _lzma.LZMADecompressor()
    index = unpacker.decompress(packed, most)
    if not unpacker.eof:
        raise _Failed("an index is cut off or too large")
    for paragraph in index.split(b"\n\n"):
        lines = [line for line in paragraph.decode().split("\n") if line and line[0] not in " \t"]
        if lines:
            yield dict(line.partition(": ")[::2] for line in lines)


def _by_source(packed: bytes, most: int) -> dict[str, dict[str, dict]]:
    """The packages of each source package by name. Of a name that is listed twice, the last one is the newest."""
    sources: dict[str, dict[str, dict]] = {}
    for deb in _paragraphs(packed, most):
        if deb["Architecture"] != "arm64":  # packages for all processors hold no native code
            continue
        source, _, version = deb.get("Source", deb["Package"]).partition(" (")
        deb["source version"] = f"{source} {version.rstrip(')') or deb['Version']}"
        sources.setdefault(source, {})[deb["Package"]] = deb
    return sources


def _ages() -> dict[str, int]:
    """Since when each source package is known to be in the archive: the date of the older index that names it."""
    known, date = {}, 0
    for line in SINCE.read_text().splitlines():
        if line.startswith("# "):
            date = int(line.removeprefix("# "))
        else:
            known[line] = date
    return known


def _file(deb: dict[str, str]) -> _File:
    return f"{ARCHIVE}/{deb['Filename']}", int(deb["Size"]), deb["SHA256"], "stated"


def _changes(since: _Memory, old: dict, new: dict, seen: dict) -> _Iterator[_Version]:
    """For each changed source package its largest package, if possible one that had a version before."""
    known = _ages()
    for source, debs in new.items():
        before = old.get(source, {})
        changed = [d for name, d in debs.items() if name not in before or before[name]["SHA256"] != d["SHA256"]]
        if not changed:
            continue
        deb = max(changed, key=lambda d: (d["Package"] in before, int(d["Size"]), d["Package"]))
        last = before.get(deb["Package"])
        trace = since.recall(f"source {deb['source version']}")
        yield _Version(
            name=source,
            addresses=[deb["Homepage"]] if "Homepage" in deb else [],
            platform="linux-arm64",
            licence="DFSG-free (Debian main)",
            version_new=deb["Version"],
            version_old=last["Version"] if last else None,
            new_files=[_file(deb)],
            old_files=[_file(last)] if last else [],
            project_since=known.get(source),
            trace=trace,
            trace_from="incoming:Sources" if trace else None,
            **since.recall(f"deb {deb['SHA256']}", {**seen, "published_from": "archive:InRelease:Date"}),
        )


def list(since: _Memory) -> _Iterator[_Version]:
    most = since.limits["most_index_bytes"]
    for name, raw, seen, _ in _new_index(since, INCOMING, PACKAGES, SOURCES):
        for item in _paragraphs(since.reread(raw), most):
            if name == SOURCES:
                key, value = f"source {item['Package']} {item['Version']}", seen["published"]
            elif item["Architecture"] == "arm64":
                key, value = f"deb {item['SHA256']}", {**seen, "published_from": "incoming:InRelease:Date"}
            else:
                continue
            if since.recall(key) is None:
                since.remember(key, value)
    for _, raw, seen, seeded in _new_index(since, SID, PACKAGES):
        before = since.recall("archive") if seeded else None
        if before:
            old, new = _by_source(since.reread(before), most), _by_source(since.reread(raw), most)
            yield from _changes(since, old, new, seen)
        since.remember("archive", raw)


def fetch(candidate: dict, folder: _Path, *, p: dict[str, int] = _P, get: _Callable = _download) -> dict:
    return _fetch_pair("debian", candidate, folder, p=p, get=get)


def verify(files: dict) -> dict:
    return _verify_pair("debian", files, stated_proof=PROOF)


def normalise(
    file: _Path,
    output: _Path | None = None,
    *,
    limit: int | None = None,
    p: dict[str, int] = _P,
) -> dict:
    return _normalise_file("debian", "deb", file, output, limit=limit, p=p)
