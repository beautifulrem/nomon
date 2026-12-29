"""What the recorder never asks: snapshot.debian.org. A second computer of ours runs it, as seldom as said here:

    python -m nomon.sources.snapshot since                                              # once per season
    python -m nomon.sources.snapshot file <address> <version> <size> <sha256> <folder>  # a package that is gone

`since` writes sources/debian.since.txt, from which the recorder takes the age of a project: the date of the older of
two indexes that name its source package, those of `young_project_days` and of `project_min_days` ago. `file` takes
address, version, size and hash from a candidate and puts the package into the folder, if it is the stated one.
"""

import sys
import time
from collections.abc import Callable
from email.utils import parsedate_to_datetime
from hashlib import sha256
from pathlib import Path

from nomon.foreign import loads

from . import debian, web
from .memory import DAY, P, write
from .record import terms_of

SNAPSHOT = "https://snapshot.debian.org"


def _ask(url: str, limits: dict, fetch: Callable, most_bytes: int | None = None, seconds: int | None = None) -> bytes:
    """A reply with status 200. A connection to the archive breaks often, so a broken one is asked again."""
    for left in range(limits["most_tries"] - 1, -1, -1):
        time.sleep(limits["pause_ms"] / 1000)
        try:
            reply = fetch(
                url,
                origins=limits["origins"],
                most_bytes=limits["most_bytes"] if most_bytes is None else most_bytes,
                seconds=seconds or limits["most_seconds"],
                redirects=P["max_redirects"],
                headers={},
            )
        except web.Failed:
            if not left:
                raise
            continue
        if reply.status != 200:
            raise web.Failed(f"{url}: status {reply.status}")
        return reply.body
    raise web.Failed(f"{url}: the terms allow no try")


def _limits() -> dict:
    terms = terms_of("debian")
    return {**terms["ask"], **terms["snapshot"]}


def _index(at: int, limits: dict, fetch: Callable) -> tuple[int, set[str]]:
    """The date of the index that the archive had at a moment, and the source packages with a package for arm64."""
    suite = f"{SNAPSHOT}/archive/debian/{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(at))}/dists/sid"
    head, _, sums = _ask(f"{suite}/InRelease", limits, fetch).decode().partition("\nSHA256:\n")
    digest = debian._find(rf"^ ([0-9a-f]{{64}}) +\d+ {debian.PACKAGES}$", sums)
    packed = _ask(f"{suite}/{debian.PACKAGES.rpartition('/')[0]}/by-hash/SHA256/{digest}", limits, fetch)
    if sha256(packed).hexdigest() != digest:
        raise web.Failed(f"{suite}: other bytes than the signed list names")
    date = parsedate_to_datetime(debian._find(r"^Date: (.+)$", head))
    return int(date.timestamp()), set(debian._by_source(packed, limits["most_index_bytes"]))


def since(now: int, fetch: Callable = web.get) -> dict[int, list[str]]:
    """{date of an index: the source packages that it names and the older index does not}, the older index first."""
    limits, found, known = _limits(), {}, set()
    for days in (P["young_project_days"], P["project_min_days"]):
        date, names = _index(now - days * DAY, limits, fetch)
        found[date] = sorted(names - known)
        known |= names
    return found


def old(address: str, version: str, size: int, digest: str, fetch: Callable = web.get) -> bytes:
    """A package of this size and SHA-256 that the archive had at `address`. `version` is the whole one, with epoch."""
    limits = _limits()
    package, _, architecture = address.rpartition("/")[2].removesuffix(".deb").split("_")
    listed = loads(_ask(f"{SNAPSHOT}/mr/binary/{package}/{version}/binfiles", limits, fetch))["result"]
    names = [file["hash"] for file in listed if file["architecture"] == architecture]
    if not names:
        raise web.Failed(f"{address}: snapshot has no file for {architecture}")
    deb = _ask(f"{SNAPSHOT}/file/{names[0]}", limits, fetch, size, limits["most_file_seconds"])
    if (len(deb), sha256(deb).hexdigest()) != (size, digest):
        raise web.Failed(f"{address}: snapshot has other bytes than our index stated")
    return deb


def main(job: str, *words: str, fetch: Callable = web.get, clock: Callable = time.time) -> None:
    if job == "since":
        lines = [line for date, names in since(int(clock()), fetch).items() for line in (f"# {date}", *names)]
        write(debian.SINCE, "".join(f"{line}\n" for line in lines).encode())
    else:
        address, version, size, digest, folder = words
        write(Path(folder) / address.rpartition("/")[2], old(address, version, int(size), digest, fetch))


if __name__ == "__main__":
    main(*sys.argv[1:])
