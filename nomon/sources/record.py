"""Record one source: `python -m nomon.sources.record <source> <folder>`.

A timer starts it every few minutes for each source; `every_minutes` in the terms file says how often it really asks.
"""

import re
import sys
import time
import tomllib
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import UTC, date, datetime
from functools import cache
from importlib import import_module
from pathlib import Path
from shutil import disk_usage
from stat import S_ISREG
from typing import Any

from spec.params import PPM, sources

from . import web
from .memory import EARLY, Memory, P, Wait, why

SOURCES = Path(__file__).resolve().parents[2] / "sources"
LIMITS = "every_minutes", "pause_ms", "most_requests", "most_bytes", "most_seconds"
_listed = cache(sources)  # one release has one rules.toml, and every candidate asks for it
PLACEHOLDER = re.compile(r"TO CHECK|TODO|TBD|FIXME|XXX|\?\?\?|^\s*$")  # what stands where nobody has read yet


def _texts(value: Any) -> Iterator[str]:
    """Every text of a terms file, wherever it stands."""
    if isinstance(value, str):
        yield value
    for part in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        yield from _texts(part)


def _allowed(source: str, domain: str, planned: bool) -> bool:
    listed = _listed()
    if source in listed.get(domain, ()):
        return True
    return planned and domain in listed and not any(source in names for names in listed.values())


def gaps(source: str, terms: dict, *, planned: bool = False) -> list[str]:
    """What a terms file lacks: the terms, our limits, the day of reading, what we may store and pass on (LAW-01)."""
    ask, files, read_on = terms.get("ask", {}), terms.get("files", {}), terms.get("read_on")
    origins, said = ask.get("origins") or [""], terms.get("terms") or [{}]
    there = {
        "a domain whose list in rules.toml names the source": _allowed(
            source, terms.get("domain", ""), planned and terms.get("planned") is True
        ),
        "read_on, a day that has come": type(read_on) is date and read_on <= datetime.now(UTC).date(),
        "ask.origins, each with https": all(origin.startswith("https://") for origin in origins),
        **{f"ask.{name}, a number": type(ask.get(name)) is int and ask[name] >= 0 for name in LIMITS},
        "terms, each with address and says": all(
            type(entry.get(key)) is str for entry in said for key in ("address", "says")
        ),
        "files.store": type(files.get("store")) in (str, bool),
        "files.pass_on": type(files.get("pass_on")) in (str, bool),
        "words in the place of a placeholder": not any(PLACEHOLDER.search(text) for text in _texts(terms)),
    }
    return [name for name, found in there.items() if not found]


class NoTerms(ValueError):
    """Our own terms file is not complete. That is no fault of the source, so nobody may take it for one."""


def terms_of(source: str, *, planned: bool = False) -> dict:
    """The terms file of a source. Nobody asks a source before its terms are read and written down (LAW-01)."""
    if not source.isalnum():
        raise ValueError(f"{source!r} is not the name of a source")
    terms = tomllib.loads((SOURCES / f"{source}.toml").read_text())
    if missing := gaps(source, terms, planned=planned):
        raise NoTerms(f"sources/{source}.toml lacks {'; '.join(missing)}. Until then {source} is not asked (LAW-01)")
    return terms


@cache
def canaries() -> frozenset[str]:
    """The addresses that are only asked to learn whether a host is up now, of all sources."""
    listed = {source for names in sources().values() for source in names}
    return frozenset(one for source in listed for one in terms_of(source)["files"].get("canaries", ()))


def size_of(folder: Path) -> int:
    """Bytes on disk of all files below. The other recorders write there meanwhile, so a file may be gone again."""
    size = 0
    for path in folder.rglob("*"):
        try:
            found = path.lstat()
        except FileNotFoundError:
            continue
        if S_ISREG(found.st_mode):
            size += found.st_blocks * 512
    return size


def _full(source: str, folder: Path) -> bool:
    """Whether the disk or our budget is used up. Says so from `record_warn_ppm` on, and stops at `record_stop_ppm`."""
    disk = disk_usage(folder)
    used = max(PPM * disk.used // disk.total, PPM * size_of(folder) // P["max_record_bytes"])
    if used >= P["record_warn_ppm"]:
        what = "<3>stopped" if used >= P["record_stop_ppm"] else "<4>soon full"
        print(f"{what}: {source}: {used * 100 // PPM}% of the disk or of our budget is used")
    return used >= P["record_stop_ppm"]


def run(source: str, folder: Path, fetch: Callable = web.get, clock: Callable = time.time) -> int:
    """One run, if it is time for one. Returns the exit code."""
    terms = terms_of(source)
    adapter = import_module(f"nomon.sources.{source}")
    with closing(Memory(folder, source, terms, fetch, clock)) as memory:
        started = memory.now()
        if started < memory.recall("next", 0):
            return 0
        if _full(source, folder):
            return 1
        outcome, error = "ok", None
        try:
            for version in adapter.list(memory):
                memory.add(version)
            memory.remember("next", started + terms["ask"]["every_minutes"] * 60 - EARLY)
        except Wait as wait:
            memory.db.rollback()
            outcome, error = "wait", str(wait)
            memory.remember("next", wait.until)
        except Exception as odd:  # noqa: BLE001 - a reply of another shape than expected can raise anything
            memory.db.rollback()
            outcome, error = "failed", why(odd)
        row = memory.end(started, outcome, error)
        numbers = {name: len(value) if isinstance(value, dict) else value for name, value in row.items()}
        warn = "<4>" if error or row["items_given_up"] else ""  # the journal shows these as warnings
        print(f"{warn}{source}: {' '.join(f'{name}={value!r}' for name, value in numbers.items())}")
        return int(outcome == "failed")


if __name__ == "__main__":
    sys.exit(run(sys.argv[1], Path(sys.argv[2])))
