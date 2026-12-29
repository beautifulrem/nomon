"""Downloads from hosts that strangers choose: a miner's bundle, the same from a mirror, the files of a task.

A refusal has one of the codes in spec/codes.py. Only F_UNREACHABLE is worth another try, every other code is final.
An error of our own, such as a full disk, is not a refusal and stays an OSError.
"""

import concurrent.futures
import errno
import hashlib
import http.client
import ipaddress
import os
import queue
import re
import shutil
import socket
import sqlite3
import ssl
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Generator, Sequence
from contextlib import closing
from pathlib import Path
from typing import NamedTuple, Self
from urllib.parse import urljoin, urlsplit

from spec.codes import Refused
from spec.entries import licensed
from spec.formats import digest, encode, fits, is_base_address, load

CHUNK = 65_536
MOVED = {301, 302, 303, 307, 308}
# The only headers that go along to another host. Any other could hold a token.
FOR_EVERY_HOST = {"accept", "range", "user-agent"}
INTERNET_6, IPV4_IN_6 = ipaddress.ip_network("2000::/3"), ipaddress.ip_network("64:ff9b::/96")
NUMERIC_LABEL = re.compile(r"(?:0[xX][0-9a-fA-F]+|[0-9]+)")
# {file of a bundle: (its limit, the code above it)}, in the order in which they are fetched after the manifest.
PARTS = {
    "LICENSE": ("max_manifest_bytes", "F_SIZE"),
    "pack.wasm": ("max_packer_bytes", "B_SIZE"),
    "unpack.wasm": ("max_unpacker_bytes", "B_SIZE"),
}
BUNDLE_FILES = frozenset(("manifest.json", *PARTS))
DEFAULT_CANARIES = (
    "https://deb.debian.org/debian/dists/sid/InRelease",
    "https://f-droid.org/repo/entry.json",
)
RETRY_SECONDS = 3_600
TERMS = 1  # the newest version of docs/terms.md; an entry may name any version up to it
FETCH_TABLE = """
CREATE TABLE IF NOT EXISTS fetch_state (
    entry TEXT PRIMARY KEY,
    domains TEXT NOT NULL,
    manifest TEXT NOT NULL,
    hotkey TEXT NOT NULL,
    base TEXT NOT NULL,
    deadline_block INTEGER NOT NULL,
    state TEXT NOT NULL,
    reason TEXT,
    attempts INTEGER NOT NULL,
    last_try REAL,
    next_try REAL NOT NULL,
    last_code TEXT,
    detail TEXT,
    last_block INTEGER
) STRICT
"""
STATE_COLS = "entry, state, reason, attempts, last_try, next_try, last_code, detail"


# --- Connection ---


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if getattr(ip, "scope_id", None) is not None:
        return False
    if ip in IPV4_IN_6:  # how a network that has only IPv6 reaches an IPv4 address
        ip = ipaddress.IPv4Address(ip.packed[-4:])
    # is_global alone lets multicast pass, and old forms such as ::127.0.0.1.
    return ip.is_global and not ip.is_multicast and (ip.version == 4 or ip in INTERNET_6)


def _is_noncanonical_ip(host: str) -> bool:
    """True for octal, hex, decimal or short IPv4 literals whose parsing differs across systems."""
    labels = host.split(".")
    if not all(NUMERIC_LABEL.fullmatch(label) for label in labels):
        return False
    try:
        ipaddress.IPv4Address(host)
    except ValueError:
        return True
    return False


def _left(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("too slow")
    return seconds


def _look_up(host: str, port: int, deadline: float) -> list[str]:
    """The addresses of a name. The system's resolver takes no time limit, so it is left behind when ours is over."""
    answer: queue.SimpleQueue = queue.SimpleQueue()

    def ask() -> None:
        try:
            answer.put(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except (OSError, UnicodeError) as error:
            answer.put(error)

    threading.Thread(target=ask, daemon=True).start()  # a pool would wait for it when the program ends
    try:
        found = answer.get(timeout=_left(deadline))
    except queue.Empty:
        raise TimeoutError(f"{host}: no answer from the resolver") from None
    if isinstance(found, Exception):
        raise found
    return [str(place[0]) for *_, place in found]


class _Connection(http.client.HTTPConnection):
    """HTTPS to an address that was checked, until a moment of time.monotonic()."""

    default_port = http.client.HTTPS_PORT

    def __init__(self, host: str, port: int, deadline: float):
        super().__init__(host, port)
        self.deadline = deadline

    def connect(self) -> None:
        # The only time that the name is looked up, so no second answer can lead elsewhere.
        found = _look_up(self.host, self.port, self.deadline)
        if not found:
            raise Refused("F_UNREACHABLE", f"{self.host}: no address"[:200])
        if not all(map(_is_public, found)):
            raise Refused("F_ADDRESS", f"{self.host} leads to {found}"[:200])
        connection = self

        class Socket(ssl.SSLSocket):
            def recv_into(self, buffer, nbytes=None, flags=0):
                # With the same limit for each read, a host could send one byte at a time for ever.
                self.settimeout(_left(connection.deadline))
                return super().recv_into(buffer, nbytes, flags)

        context = ssl.create_default_context()
        context.sslsocket_class = Socket
        plain = self._reach(found)
        plain.settimeout(_left(self.deadline))
        # A host that vanishes must not look like the end of a file whose length it did not state.
        self.sock = context.wrap_socket(plain, server_hostname=self.host, suppress_ragged_eofs=False)

    def _reach(self, found: list[str]) -> socket.socket:
        """The first address that answers. Each gets an equal share of the time that is left."""
        for tries in range(len(found), 1, -1):
            try:
                return socket.create_connection((found[-tries], self.port), _left(self.deadline) / tries)
            except OSError:
                pass
        return socket.create_connection((found[-1], self.port), _left(self.deadline))


# --- One file ---


class Reply(NamedTuple):
    address: str  # after all redirects. It may hold a signature that opens the file to everybody: do not publish it
    etag: str | None  # this and the next are any text that the host likes
    modified: str | None
    size: int
    sha256: str


def _place(address: str, base: str = "") -> tuple[str, str, int, str]:
    """Address, host, port and path. A redirect may be written relative to the address that it came from."""
    try:
        address = urljoin(base, address)
        parts = urlsplit(address)
        host, port = parts.hostname, 443 if parts.port is None else parts.port
    except ValueError as e:
        raise Refused("F_ADDRESS", str(e)[:200]) from e
    if (
        not host
        or port == 0
        or parts.username is not None
        or parts.password is not None
        or "%" in host
        or _is_noncanonical_ip(host)
        or not re.fullmatch("https://[!-~]+", address)
    ):
        raise Refused("F_ADDRESS", f"not https: {address!r}"[:200])
    return address, host, port, (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def _check_head(reply: http.client.HTTPResponse, part: str | None) -> None:
    """Accept the whole file or, if a part of it was asked for, exactly this part."""
    if part:
        right = reply.status == 206 and reply.getheader("Content-Range", "").startswith(part.replace("=", " ") + "/")
    else:
        right = reply.status == 200
    if not right:
        raise Refused("F_UNREACHABLE", f"status {reply.status}, {reply.getheader('Content-Range')!r}"[:200])
    if reply.getheader("Content-Encoding"):
        raise Refused("F_ADDRESS", "compressed, although we asked for the file as it is")


def _stream(
    address: str, headers: dict[str, str], deadline: float, p: dict[str, int]
) -> Generator[tuple[http.client.HTTPResponse, bytes]]:
    """The reply behind all redirects with each piece of its body, the last one empty.

    What goes wrong here is the host's fault. What goes wrong in the loop of the caller does not pass through here.
    """
    address, host, port, path = _place(address)
    try:
        for _ in range(1 + p["max_redirects"]):
            first = min(deadline, time.monotonic() + p["max_first_byte_seconds"])
            with closing(_Connection(host, port, first)) as connection:
                connection.request("GET", path, headers=headers)
                with connection.getresponse() as reply:
                    locations = (reply.headers.get_all("Location") or []) if reply.status in MOVED else []
                    if len(locations) > 1:
                        raise Refused("F_ADDRESS", "multiple Location headers")
                    to = locations[0] if locations else None
                    if not to:
                        _check_head(reply, headers.get("range"))
                        connection.deadline, reply.url = deadline, address
                        # read1 and not read, which believes a chunk of negative size and fills the memory.
                        while piece := reply.read1(CHUNK):
                            yield reply, piece
                        if reply.length:
                            raise http.client.IncompleteRead(b"", reply.length)
                        yield reply, b""
                        return
            before = host, port
            address, host, port, path = _place(to.strip(), address)
            if (host, port) != before:
                headers = {name: value for name, value in headers.items() if name in FOR_EVERY_HOST}
        raise Refused("F_ADDRESS", f"more than {p['max_redirects']} redirects")
    except (OSError, http.client.HTTPException, UnicodeError) as e:
        raise Refused("F_UNREACHABLE", repr(e)[:200]) from e


def _compare(total: int, found: str, size: int, sha256: str | None) -> None:
    """Refuse a file with more bytes or another hash than stated."""
    if total > size:
        raise Refused("F_SIZE", f"more than {size} bytes")
    if sha256 not in (None, found):
        raise Refused("F_HASH", found)


def _sync(folder: Path) -> None:
    """Make the names in a folder survive a power cut."""
    handle = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def download(
    address: str,
    path: Path,
    size: int,
    deadline: float,
    p: dict[str, int],
    sha256: str | None = None,
    headers: dict[str, str] | None = None,
) -> Reply:
    """Fetch one https address into a file, which appears only when all of it is there and right.

    `size` is exact if a hash or a range is given, otherwise the most that is allowed. `deadline` is a moment of
    time.monotonic(). A token in `headers` stays with the first host. A range names both ends: "bytes=0-99".
    """
    headers = {name.lower(): value for name, value in (headers or {}).items()}
    part, total, found = path.with_name(f".{path.name}"), 0, hashlib.sha256()
    try:
        with closing(_stream(address, headers, deadline, p)) as stream, part.open("wb") as file:
            for reply, piece in stream:
                total += len(piece)
                if total > size:
                    break
                found.update(piece)
                file.write(piece)
            if total < size and (sha256 or "range" in headers):
                raise Refused("F_UNREACHABLE", f"{total} of {size} bytes")
            _compare(total, found.hexdigest(), size, sha256)
            file.flush()
            os.fsync(file.fileno())
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)
    _sync(path.parent)
    return Reply(reply.url, reply.getheader("ETag"), reply.getheader("Last-Modified"), total, found.hexdigest())


def download_name(address: str, headers: dict[str, str] | None = None) -> str:
    """The name under which a finished download is kept (docs/formats.md, section 5). A range is a file of its own."""
    return hashlib.sha256(encode([address, [list(item) for item in sorted((headers or {}).items())]])).hexdigest()


# --- The bundle of a claim ---


def _manifest(data: bytes, domains: str, manifest: str, hotkey: str, p: dict[str, int]) -> dict:
    """The manifest that a claim names. Nothing reads it before its hash is right."""
    if digest("manifest", data) != manifest:
        raise Refused("F_HASH", "manifest.json")
    found = load("manifest", data, p["max_manifest_bytes"])
    if (found["domains"], found["hotkey"]) != (domains, hotkey):
        raise Refused("B_MANIFEST", "other domains or another hotkey than the claim")
    licensed(found["licence"], found["files"]["LICENSE"]["size"])
    if not 1 <= found["terms"] <= TERMS:
        raise Refused("B_MANIFEST", f"there is no version {found['terms']} of the terms")
    for name, (limit, code) in PARTS.items():
        if found["files"][name]["size"] > p[limit]:
            raise Refused(code, name)
    return found


def _read_regular(path: Path, limit: int, size_code: str) -> bytes:
    """Read at most `limit` bytes from a regular file without following symbolic links."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise
    except OSError as err:
        raise Refused("B_MANIFEST", f"{path.name}: not a regular file") from err
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused("B_MANIFEST", f"{path.name}: not a regular file")
        chunks, total = [], 0
        while piece := os.read(fd, min(CHUNK, limit + 1 - total)):
            chunks.append(piece)
            total += len(piece)
            if total > limit:
                raise Refused(size_code, f"more than {limit} bytes")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _check_folder(folder: Path, *, missing_as_oserror: bool = False) -> None:
    if folder.is_symlink():
        raise Refused("B_MANIFEST", "bundle folder is a symbolic link")
    if not folder.exists():
        if missing_as_oserror:
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(folder))
        raise Refused("B_MANIFEST", "bundle folder is missing")
    if not folder.is_dir():
        raise Refused("B_MANIFEST", "bundle folder is not a regular directory")


def _read_bundle(
    folder: Path, domains: str, manifest: str, hotkey: str, p: dict[str, int], *, missing_as_oserror: bool = False
) -> tuple[dict, dict[str, bytes]]:
    """Verify and read all four regular files of a bundle folder without following symbolic links."""
    _check_folder(folder, missing_as_oserror=missing_as_oserror)
    try:
        data = _read_regular(folder / "manifest.json", p["max_manifest_bytes"], "F_SIZE")
    except FileNotFoundError:
        if missing_as_oserror:
            raise
        raise Refused("B_MANIFEST", "missing manifest.json") from None
    found = _manifest(data, domains, manifest, hotkey, p)
    extra = sorted(entry.name for entry in folder.iterdir() if entry.name not in BUNDLE_FILES)
    if extra:
        raise Refused("B_MANIFEST", f"extra entries: {', '.join(extra)}"[:200])
    contents: dict[str, bytes] = {"manifest.json": data}
    for name in PARTS:
        stated = found["files"][name]
        try:
            content = _read_regular(folder / name, stated["size"], "F_SIZE")
        except FileNotFoundError:
            if name == "LICENSE":
                licensed(found["licence"], None)
            if missing_as_oserror:
                raise
            raise Refused("B_MANIFEST", f"missing {name}") from None
        if name == "LICENSE":
            licensed(found["licence"], len(content))
        _compare(len(content), hashlib.sha256(content).hexdigest(), **stated)
        contents[name] = content
    return found, contents


def bundle(domains: str, manifest: str, hotkey: str, base: str, folder: Path, p: dict[str, int]) -> dict:
    """Fetch the four files of a claim into `folder`/<hash of the manifest>, and return the manifest.

    That folder appears only when all is right. `base` is the address in the claim, or that of the same folder on a
    mirror. A name that begins with a dot is unfinished work of a process that was killed.
    """
    if not fits("hash", manifest) or not fits("account", hotkey):
        raise Refused("B_MANIFEST", "invalid manifest hash or hotkey")
    whole, part = folder / manifest, folder / f".{manifest}.{hotkey}"
    if whole.exists():
        return _read_bundle(whole, domains, manifest, hotkey, p)[0]
    deadline = time.monotonic() + p["max_bundle_seconds"]
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(parents=True)
    try:
        download(f"{base}/manifest.json", part / "manifest.json", p["max_manifest_bytes"], deadline, p)
        found = _manifest((part / "manifest.json").read_bytes(), domains, manifest, hotkey, p)
        for name in PARTS:
            stated = found["files"][name]
            download(f"{base}/{name}", part / name, stated["size"], deadline, p, stated["sha256"])
        try:
            part.rename(whole)
        except OSError:
            if whole.exists():
                return _read_bundle(whole, domains, manifest, hotkey, p)[0]
            raise
    finally:
        shutil.rmtree(part, ignore_errors=True)
    _sync(folder)
    return found


def local(folder: Path, hotkey: str | None, p: dict[str, int]) -> tuple[str, str]:
    """Check the four files of a bundle in a folder and return its domains and the hash of its manifest.

    Without a hotkey it may belong to anybody.

    These two make the claim that fits the folder, so all rules are those for a bundle that was fetched. A file with
    fewer bytes than stated is F_HASH here, because no host can still send the rest. A LICENSE that is missing or empty
    is B_LICENCE. An extra file or a symbolic link is B_MANIFEST.
    """
    _check_folder(folder, missing_as_oserror=True)
    data = _read_regular(folder / "manifest.json", p["max_manifest_bytes"], "F_SIZE")
    said = load("manifest", data, p["max_manifest_bytes"])
    domains, manifest = said["domains"], digest("manifest", data)
    _read_bundle(folder, domains, manifest, hotkey or said["hotkey"], p, missing_as_oserror=True)
    return domains, manifest


# --- Mirror ---


def mirror_url(network: dict, manifest: str) -> str:
    """Public address of a mirrored bundle from `networks.toml`, without a trailing slash."""
    if not fits("hash", manifest):
        raise Refused("B_MANIFEST", f"not a manifest hash: {manifest!r}"[:200])
    base = network["mirror"].rstrip("/")
    if not is_base_address(base):
        raise Refused("F_ADDRESS", f"invalid mirror address: {base!r}"[:200])
    return f"{base}/bundles/{manifest}"


def mirror(private: Path, public: Path, manifest: str, domains: str, hotkey: str, p: dict[str, int]) -> Path:
    """Publish an admitted bundle from `private/<manifest>` into `public/bundles/<manifest>` for static serving.

    Re-verifies every file before publishing, writes atomically with fsync, and never overwrites an existing mirror.
    """
    if not fits("hash", manifest):
        raise Refused("B_MANIFEST", f"not a manifest hash: {manifest!r}"[:200])
    _, contents = _read_bundle(private / manifest, domains, manifest, hotkey, p)
    root = public / "bundles"
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(public, 0o755)
    os.chmod(root, 0o755)
    dest = root / manifest
    if dest.exists():
        _read_bundle(dest, domains, manifest, hotkey, p)
        return dest
    part = Path(tempfile.mkdtemp(prefix=f".{manifest}.", dir=root))
    os.chmod(part, 0o755)
    try:
        for name, data in contents.items():
            target = part / name
            with target.open("wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            os.chmod(target, 0o644)
        _sync(part)
        try:
            part.rename(dest)
        except OSError:
            if dest.exists():
                _read_bundle(dest, domains, manifest, hotkey, p)
                return dest
            raise
    finally:
        shutil.rmtree(part, ignore_errors=True)
    _sync(root)
    return dest


# --- Network self-check ---


def network_ok(canaries: Sequence[str], p: dict[str, int], get: Callable = download) -> bool:
    """True if at least one file of a task source can be fetched with the same checks as a bundle.

    Before an entry ends with F_ADDRESS or F_UNREACHABLE, this tells our own network's fault (a broken resolver, no
    route or a wrong clock) from the miner's (docs/engine.md, section 9).
    """
    if not canaries:
        raise ValueError("at least one task-source address is required")
    with tempfile.TemporaryDirectory(prefix="nomon-canary-") as scratch:
        target = Path(scratch) / "canary"
        for address in canaries:
            deadline = time.monotonic() + p["max_first_byte_seconds"]
            try:
                reply = get(address, target, p["max_round_file_bytes"], deadline, p)
            except Refused:
                continue
            if reply.size > 0:
                return True
    return False


# --- Hourly concurrent retries with persistent state ---


class Claim(NamedTuple):
    entry: str
    domains: str
    manifest: str
    hotkey: str
    base: str
    deadline_block: int


class FetchState(NamedTuple):
    entry: str
    state: str  # pending, fetched, unreachable, invalid
    reason: str | None
    attempts: int
    last_try: float | None
    next_try: float
    last_code: str | None
    detail: str | None


class StepResult(NamedTuple):
    states: dict[str, FetchState]
    tried: list[str]
    network_fault: bool


class FetchQueue:
    """Hourly concurrent bundle fetcher whose state survives restarts (docs/engine.md, sections 4 and 9)."""

    def __init__(
        self,
        db_path: Path,
        private: Path,
        p: dict[str, int],
        canaries: Sequence[str] = DEFAULT_CANARIES,
        retry_seconds: float = RETRY_SECONDS,
        max_workers: int = 128,
    ):
        if retry_seconds <= 0 or max_workers < 1:
            raise ValueError("retry_seconds and max_workers must be positive")
        self.private, self.p, self.canaries = private, p, tuple(canaries)
        self.retry_seconds, self.max_workers = retry_seconds, max_workers
        self.private.mkdir(parents=True, exist_ok=True)
        os.chmod(self.private, 0o700)
        self.db = sqlite3.connect(db_path, autocommit=True)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = FULL")
        self.db.execute(FETCH_TABLE)
        cols = {row[1] for row in self.db.execute("PRAGMA table_info(fetch_state)").fetchall()}
        if "last_block" not in cols:
            self.db.execute("ALTER TABLE fetch_state ADD COLUMN last_block INTEGER")

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def close(self) -> None:
        self.db.close()

    def add(self, claim: Claim) -> FetchState:
        """Register an opened claim for fetching. Idempotent for the same claim; refuses conflicting fields."""
        existing = self.db.execute(
            "SELECT domains, manifest, hotkey, base, deadline_block FROM fetch_state WHERE entry = ?",
            (claim.entry,),
        ).fetchone()
        if existing is not None:
            if existing != claim[1:]:
                raise ValueError(f"claim for {claim.entry} conflicts with stored state")
            return FetchState(
                *self.db.execute(f"SELECT {STATE_COLS} FROM fetch_state WHERE entry = ?", (claim.entry,)).fetchone()
            )
        self.db.execute(
            "INSERT INTO fetch_state "
            "(entry, domains, manifest, hotkey, base, deadline_block, state, attempts, next_try) "
            "VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, 0.0)",
            claim,
        )
        return FetchState(claim.entry, "pending", None, 0, None, 0.0, None, None)

    def state(self, entry: str) -> FetchState | None:
        row = self.db.execute(f"SELECT {STATE_COLS} FROM fetch_state WHERE entry = ?", (entry,)).fetchone()
        return None if row is None else FetchState(*row)

    def states(self) -> dict[str, FetchState]:
        rows = self.db.execute(f"SELECT {STATE_COLS} FROM fetch_state ORDER BY entry").fetchall()
        return {row[0]: FetchState(*row) for row in rows}

    def _fetch_one(self, claim: Claim) -> tuple[str | None, str | None]:
        """Return (refusal_code, detail); (None, None) means fetched."""
        try:
            bundle(claim.domains, claim.manifest, claim.hotkey, claim.base, self.private, self.p)
        except Refused as err:
            return err.code, str(err)[:200]
        return None, None

    def _fetch_group(self, claims: list[Claim]) -> list[tuple[str, tuple[str | None, str | None]]]:
        return [(claim.entry, self._fetch_one(claim)) for claim in claims]

    def _fetch_all(self, due: list[Claim]) -> dict[str, tuple[str | None, str | None]]:
        if not due:
            return {}
        groups: dict[tuple[str, str], list[Claim]] = {}
        for claim in due:
            groups.setdefault((claim.manifest, claim.hotkey), []).append(claim)
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(self.max_workers, len(groups))) as pool:
            futures = [pool.submit(self._fetch_group, group) for group in groups.values()]
            return {entry: outcome for future in futures for entry, outcome in future.result()}

    def _save(self, s: FetchState, last_block: int) -> None:
        self.db.execute(
            "UPDATE fetch_state SET state = ?, reason = ?, attempts = ?, last_try = ?, next_try = ?, "
            "last_code = ?, detail = ?, last_block = ? WHERE entry = ?",
            (*s[1:], last_block, s.entry),
        )

    @staticmethod
    def _is_due(
        block: int,
        now: float,
        deadline_block: int,
        attempts: int,
        last_try: float | None,
        next_try: float,
        last_block: int | None,
    ) -> bool:
        clock_back = last_try is not None and now < last_try
        if block < deadline_block:
            return attempts == 0 or now >= next_try or clock_back
        return last_block is None or last_block < deadline_block or now >= next_try or clock_back

    @staticmethod
    def _needs_canary(err: str | None, block: int, deadline_block: int) -> bool:
        return err == "F_ADDRESS" or (err == "F_UNREACHABLE" and block >= deadline_block)

    def _next_state(
        self,
        claim: Claim,
        attempts: int,
        err: str | None,
        detail: str | None,
        block: int,
        now: float,
        healthy: bool | None,
    ) -> tuple[FetchState, bool]:
        n, next_try = attempts + 1, now + self.retry_seconds
        if err is None:
            return FetchState(claim.entry, "fetched", None, n, now, next_try, None, None), False
        if err == "F_UNREACHABLE" and block < claim.deadline_block:
            return FetchState(claim.entry, "pending", None, n, now, next_try, err, detail), False
        if err in ("F_ADDRESS", "F_UNREACHABLE"):
            if not healthy:
                return FetchState(claim.entry, "pending", None, n, now, next_try, err, detail), True
            state = "invalid" if err == "F_ADDRESS" else "unreachable"
            return FetchState(claim.entry, state, err, n, now, next_try, err, detail), False
        return FetchState(claim.entry, "invalid", err, n, now, next_try, err, detail), False

    def step(self, block: int, now: float | None = None) -> StepResult:
        """Run one pass at finalized `block`: fetch all due hosts concurrently and close expired ones."""
        now = time.time() if now is None else float(now)
        rows = self.db.execute(
            "SELECT entry, domains, manifest, hotkey, base, deadline_block, attempts, last_try, next_try, "
            "last_code, detail, last_block FROM fetch_state WHERE state = 'pending' ORDER BY entry"
        ).fetchall()
        due = [Claim(*r[:6]) for r in rows if self._is_due(block, now, r[5], r[6], r[7], r[8], r[11])]
        outcomes = self._fetch_all(due)
        candidates = [c for c in due if self._needs_canary(outcomes[c.entry][0], block, c.deadline_block)]
        healthy: bool | None = None
        if candidates:
            healthy = network_ok(self.canaries, self.p)
            if healthy:
                outcomes |= self._fetch_all(candidates)
                if any(self._needs_canary(outcomes[c.entry][0], block, c.deadline_block) for c in candidates):
                    healthy = network_ok(self.canaries, self.p)
        network_fault = False
        for r in rows:
            claim = Claim(*r[:6])
            if claim.entry in outcomes:
                updated, fault = self._next_state(claim, r[6], *outcomes[claim.entry], block, now, healthy)
                self._save(updated, block)
                network_fault |= fault
            elif block >= claim.deadline_block:
                network_fault = True
        return StepResult(self.states(), [claim.entry for claim in due], network_fault)
