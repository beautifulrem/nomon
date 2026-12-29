"""What one source remembers between two runs, and the daily files that are written from it.

The database is the truth. It is committed after each finished item, so a run that dies is continued and not repeated.
The daily files are written from it, each as a whole. A line belongs to the day on which it was written, so the files
of a past day do not change any more.
"""

import json
import os
import re
import sqlite3
import time
import traceback
from collections.abc import Callable, Iterable, Iterator, Sequence
from compression import zstd
from dataclasses import asdict, dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from spec.params import load

from . import web

DAY = 86_400
EARLY = 30  # seconds that a turn may come before its time, because the timer that starts it is not exact
KINDS = "candidates", "replies", "runs"
PROOF = "age", "date", "etag", "last-modified", "x-pypi-last-serial"  # headers that say of when a reply is
P = load("mainnet")  # the outside world is the same for every network: the values that no network has for itself

type File = tuple[str, int | None, str | None, str]  # address, bytes, SHA-256, "stated" by the source or "computed"


@dataclass(frozen=True, kw_only=True)
class Version:
    """A new version of a project at one source: a line of `<source>.candidates.jsonl`, with `domain`, `source` and `v`.

    It holds only what the source says and when we saw it. Whoever reads the daily files applies the rules.
    """

    name: str  # what the source calls the project
    addresses: list[str]  # of the project, in the order in which the package gives them
    platform: str
    licence: str | None
    version_new: str
    version_old: str | None  # the version before it on the same platform
    new_files: Sequence[File]
    old_files: Sequence[File]
    published: int
    published_from: str
    first_seen: int
    absent: int | None  # our last look without it. Without one, `published` and `first_seen` may be too late
    raw: str  # the stored reply that showed it first
    project_since: int | None = None
    trace: int | None = None  # when its content could be known first, if that is earlier: a public source or tag
    trace_from: str | None = None


class Gone(web.Failed):
    """The source says that this is not public, or not any more."""


class Later(Exception):
    """The source does not show yet what it announced. What it does show counts, and the next run asks again."""


class Wait(Exception):
    """The source, or our own limit, wants a pause."""

    def __init__(self, until: int, why: str):
        super().__init__(why)
        self.until = until


def why(error: Exception) -> str:
    """What went wrong, and where, in one line."""
    return f"{type(error).__name__}: {error} ({place(error)})"[-300:]


def place(error: Exception) -> str:
    """The file and line that raised it."""
    last = traceback.extract_tb(error.__traceback__)[-1]
    return f"{Path(last.filename).name}:{last.lineno}"


def text(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def seconds(date: str) -> int:
    return int(datetime.fromisoformat(date).timestamp())


def number(version: str) -> tuple[int, ...]:
    """`v3.17.0` as (3, 17, 0), to compare versions. Empty for a name that moves, such as `stable`."""
    return tuple(int(digits) for digits in re.findall(r"\d+", version))


def one_before(version: str, times: dict[str, int]) -> str | None:
    """The next lower number that was there before. The one before in time can be of another line of versions."""
    lower = [old for old, at in times.items() if number(old) < number(version) and at < times[version]]
    return max(lower, key=number, default=None)


def day_of(at: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(at))


def write(path: Path, data: bytes) -> None:
    """The whole file or none, also when the power fails."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    with part.open("wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    part.replace(path)
    folder = os.open(path.parent, os.O_RDONLY)
    os.fsync(folder)
    os.close(folder)


class Memory:
    def __init__(self, folder: Path, source: str, terms: dict, fetch: Callable = web.get, clock: Callable = time.time):
        self.days, self.source, self.domain = folder / "days", source, terms["domain"]
        self.terms, self.limits, self.fetch, self.clock = terms, terms["ask"], fetch, clock
        self.requests = self.received = 0
        self.failed, self.given_up, self.gone = {}, {}, {}  # item: reason
        self.last_request = 0.0
        state = folder / "state" / f"{source}.sqlite3"
        state.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(state, timeout=0, autocommit=False)
        self.db.execute("PRAGMA locking_mode=EXCLUSIVE")
        self.db.execute("CREATE TABLE IF NOT EXISTS state (name TEXT PRIMARY KEY, value TEXT)")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS queue (name TEXT PRIMARY KEY, value TEXT, tries INT, error TEXT, since INT)"
        )
        if "since" not in {column[1] for column in self.db.execute("PRAGMA table_info(queue)")}:
            # A memory from before 2026-12-25 counted the tries of an item and not its time, which starts now.
            self.db.execute("ALTER TABLE queue ADD COLUMN since INT")
            self.db.execute("UPDATE queue SET since = ?", (self.now(),))
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS line (kind TEXT, name TEXT, day TEXT, text TEXT, UNIQUE (kind, name))"
        )
        self.known = self.db.execute("SELECT max(rowid) FROM line").fetchone()[0] or 0
        self.remember("opened", self.now())
        self.commit()  # from here on no second run can open the file

    def close(self) -> None:
        self.db.close()

    def commit(self) -> None:
        self.db.commit()

    def now(self) -> int:
        return int(self.clock())

    # --- Requests ----------------------------------------------------------------------------------------------------

    def ask(
        self, url: str, headers: dict[str, str] | None = None, data: bytes | None = None, *, head: bool = False
    ) -> web.Reply:
        """One request within the limits of the terms file."""
        if self.requests >= self.limits["most_requests"]:
            raise Wait(self.now(), "requests of this run are used up")
        time.sleep(max(0.0, self.last_request + self.limits["pause_ms"] / 1000 - time.monotonic()))
        self.requests += 1
        try:
            reply = self.fetch(
                url,
                origins=self.limits["origins"],
                most_bytes=self.limits["most_bytes"],
                seconds=self.limits["most_seconds"],
                redirects=P["max_redirects"],
                headers=headers or {},
                data=data,
                **({"method": "HEAD"} if head else {}),
            )
        finally:
            self.last_request = time.monotonic()
        self.received += len(reply.body)
        if reply.status in (200, 304):
            return reply
        if reply.status in (401, 404, 410):  # we never log in, so 401 means that it is not public
            raise Gone(f"{url}: status {reply.status}")
        until = self._until(reply)
        if reply.status == 429 or until:
            raise Wait(until or self.now() + self.limits["every_minutes"] * 60, f"{url}: status {reply.status}")
        raise web.Failed(f"{url}: status {reply.status}")

    def _until(self, reply: web.Reply) -> int | None:
        """When we may ask again, if the source says so. At most `max_record_wait_seconds`, whatever it says."""
        after, now = reply.headers.get("retry-after", ""), self.now()
        window = re.search(r"\bt=(\d+)", reply.headers.get("ratelimit", ""))
        reset = reply.headers.get("x-ratelimit-reset", "")
        if re.fullmatch(r"-?\d+", after):
            until = now + int(after)
        elif window and reply.status == 429:
            until = now + int(window[1])
        elif reply.headers.get("x-ratelimit-remaining") == "0" and reset.isdecimal():
            until = int(reset)
        else:
            try:
                until = int(parsedate_to_datetime(after).timestamp())
            except ValueError:
                return None
        return min(max(until, now), now + P["max_record_wait_seconds"])

    def look(self, url: str, headers: dict[str, str] | None = None) -> tuple[web.Reply | None, int | None]:
        """A new state of an address, or None if it is unchanged; and the time of our look before this one."""
        name = f"look {url}"
        before = self.recall(name, {})
        known = {"If-None-Match": before["etag"]} if before.get("etag") else {}
        reply = self.ask(url, {**(headers or {}), **known})
        digest = before.get("sha256") if reply.status == 304 else sha256(reply.body).hexdigest()
        # A reply from a cache shows the state of some time ago.
        age = reply.headers.get("age", "")
        at = reply.at - (int(age) if age.isdecimal() else 0)
        self.remember(name, {"at": at, "etag": reply.headers.get("etag") or before.get("etag"), "sha256": digest})
        if digest == before.get("sha256"):
            self.note(reply)
            return None, before.get("at")
        return reply, before.get("at")

    def keep(self, reply: web.Reply) -> str:
        """Store what the source said, so that others can check a first-seen time. Return its place under `days`."""
        place = f"{day_of(reply.at)}/{self.source}/{sha256(reply.body).hexdigest()}.zst"
        if not (self.days / place).exists():
            write(self.days / place, zstd.compress(reply.body, level=9))
        self.note(reply, place)
        return place

    def reread(self, place: str) -> bytes:
        return zstd.decompress((self.days / place).read_bytes())

    def note(self, reply: web.Reply, place: str | None = None) -> None:
        """That we looked, and what the source said about the age of its reply."""
        headers = {name: reply.headers[name] for name in PROOF if name in reply.headers}
        row = {"at": reply.at, "bytes": len(reply.body), "headers": headers, "raw": place}
        self._line(
            "replies", f"{reply.at} {self.requests} {reply.url}", {**row, "status": reply.status, "url": reply.url}
        )

    # --- Knowledge ---------------------------------------------------------------------------------------------------

    def recall(self, name: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT value FROM state WHERE name = ?", (name,)).fetchone()
        return json.loads(row[0]) if row else default

    def remember(self, name: str, value: Any) -> None:
        self.db.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (name, text(value)))

    def forget(self, name: str) -> None:
        self.db.execute("DELETE FROM state WHERE name = ?", (name,))

    def _drop(self, name: str) -> None:
        self.db.execute("DELETE FROM queue WHERE name = ?", (name,))
        self.forget(f"seen {name}")

    def queue(self, name: str, value: Any) -> None:
        """Something that the source names in this run: it is new, also if it failed before.

        It stays until `work` has finished it or given it up.
        """
        # The columns are named: this code must still write a memory to which a later commit has added one.
        new = "INSERT OR REPLACE INTO queue (name, value, tries, error, since) VALUES (?, ?, 0, NULL, ?)"
        self.db.execute(new, (name, text(value), self.now()))

    def waiting(self, name: str) -> Any:
        """What is queued under this name since an earlier look, or None."""
        row = self.db.execute("SELECT value FROM queue WHERE name = ?", (name,)).fetchone()
        return json.loads(row[0]) if row else None

    def work(self, handle: Callable[[str, Any], Iterable[Version]]) -> Iterator[Version]:
        """Rows of everything in the queue. One bad item neither stops the others nor gets lost."""
        self.commit()
        in_a_row, answered = 0, False
        items = "SELECT name, value, tries, since FROM queue ORDER BY tries, rowid"
        for name, value, tries, since in self.db.execute(items).fetchall():
            try:
                yield from handle(name, json.loads(value))
            except Wait:
                self.db.rollback()
                raise
            except Gone as gone:
                self.db.rollback()
                self.gone[name] = str(gone)
            except Later as later:
                self._again(name, since, str(later))
                in_a_row, answered = 0, True
                continue
            except Exception as error:  # noqa: BLE001 - a reply of another shape than expected can raise anything
                self.db.rollback()
                self._again(name, since, why(error))
                # Items that failed in an earlier run come last. While the source answers for others, the fault is theirs.
                in_a_row += not (tries and answered)
                if in_a_row == P["max_record_failures"]:
                    raise web.Failed(f"{in_a_row} items in a row, the last one: {why(error)}") from None
                continue
            in_a_row, answered = 0, True
            self._drop(name)
            self.commit()

    def _again(self, name: str, since: int, reason: str) -> None:
        """Keep an item for the next run, with what was found. After `max_record_item_seconds` it is given up instead."""
        if self.now() - since < P["max_record_item_seconds"]:
            self.failed[name] = reason
            self.db.execute("UPDATE queue SET tries = tries + 1, error = ? WHERE name = ?", (reason, name))
        else:
            self.given_up[name] = reason
            self._drop(name)
        self.commit()

    def each(self, *feeds: Callable[[Memory], Iterator[Version]]) -> Iterator[Version]:
        """Several feeds of one source. A broken one does not stop the others, but the run has failed."""
        broken = None
        for feed in feeds:
            try:
                yield from feed(self)
            except Wait:
                raise
            except Exception as error:  # noqa: BLE001 - a reply of another shape than expected can raise anything
                self.db.rollback()
                broken = error
            self.commit()
        if broken:
            raise broken

    # --- Daily files -------------------------------------------------------------------------------------------------

    def _line(self, kind: str, name: str, row: dict) -> None:
        values = kind, name, day_of(self.now()), text({**row, "v": 1})
        self.db.execute("INSERT OR IGNORE INTO line VALUES (?, ?, ?, ?)", values)

    def add(self, version: Version) -> None:
        """Note a new version. If it is already known, the first sight counts."""
        row = {**asdict(version), "domain": self.domain, "source": self.source}
        self._line("candidates", f"{version.name} {version.version_new} {version.platform}", row)

    def end(self, started: int, outcome: str, error: str | None) -> dict:
        """Note the run and write the files of all days since the last one."""
        waiting = self.db.execute("SELECT count(*) FROM queue").fetchone()[0]
        new = "SELECT count(*) FROM line WHERE kind = 'candidates' AND rowid > ?"
        row: dict[str, Any] = {"at": started, "ended": self.now(), "error": error}
        row |= {"items_failed": self.failed, "items_given_up": self.given_up, "items_gone": self.gone}
        row["new"] = self.db.execute(new, (self.known,)).fetchone()[0]
        row |= {"outcome": outcome, "received": self.received, "requests": self.requests, "waiting": waiting}
        self._line("runs", str(started), row)
        self.commit()
        today = self.now() // DAY
        for nth in range(self.recall("written", today), today + 1):
            day = day_of(nth * DAY)
            for kind in KINDS:
                rows = self.db.execute("SELECT text FROM line WHERE kind = ? AND day = ? ORDER BY rowid", (kind, day))
                write(self.days / day / f"{self.source}.{kind}.jsonl", "".join(f"{row[0]}\n" for row in rows).encode())
        self.remember("written", today)
        self.commit()
        return row
