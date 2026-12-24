"""Downloads from hosts that strangers choose: a miner's bundle, the same from a mirror, the files of a task.

A refusal has one of the codes in spec/codes.py. Only F_UNREACHABLE is worth another try, every other code is final.
An error of our own, such as a full disk, is not a refusal and stays an OSError.
"""

import hashlib
import http.client
import ipaddress
import os
import re
import shutil
import socket
import ssl
import time
from collections.abc import Generator
from contextlib import closing
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urljoin, urlsplit

from spec.codes import Refused
from spec.entries import licensed
from spec.formats import digest, load

CHUNK = 65_536
MOVED = {301, 302, 303, 307, 308}
# The only headers that go along to another host. Any other could hold a token.
FOR_EVERY_HOST = {"accept", "range", "user-agent"}
INTERNET_6, IPV4_IN_6 = ipaddress.ip_network("2000::/3"), ipaddress.ip_network("64:ff9b::/96")
# {file of a bundle: (its limit, the code above it)}, in the order in which they are fetched after the manifest.
PARTS = {
    "LICENSE": ("max_manifest_bytes", "F_SIZE"),
    "pack.wasm": ("max_packer_bytes", "B_SIZE"),
    "unpack.wasm": ("max_unpacker_bytes", "B_SIZE"),
}


# --- Connection ---


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if ip in IPV4_IN_6:  # how a network that has only IPv6 reaches an IPv4 address
        ip = ipaddress.IPv4Address(ip.packed[-4:])
    # is_global alone lets multicast pass, and old forms such as ::127.0.0.1.
    return ip.is_global and not ip.is_multicast and (ip.version == 4 or ip in INTERNET_6)


def _left(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("too slow")
    return seconds


class _Connection(http.client.HTTPConnection):
    """HTTPS to an address that was checked, until a moment of time.monotonic()."""

    default_port = http.client.HTTPS_PORT

    def __init__(self, host: str, port: int, deadline: float):
        super().__init__(host, port)
        self.deadline = deadline

    def connect(self) -> None:
        # The only time that the name is looked up, so no second answer can lead elsewhere.
        found = [str(place[0]) for *_, place in socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)]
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
    if not host or not re.fullmatch("https://[!-~]+", address):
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
                    to = reply.getheader("Location") if reply.status in MOVED else None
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


# --- The bundle of a claim ---


def _manifest(data: bytes, domains: str, manifest: str, hotkey: str, p: dict[str, int]) -> dict:
    """The manifest that a claim names. Nothing reads it before its hash is right."""
    if digest("manifest", data) != manifest:
        raise Refused("F_HASH", "manifest.json")
    found = load("manifest", data, p["max_manifest_bytes"])
    if (found["domains"], found["hotkey"]) != (domains, hotkey):
        raise Refused("B_MANIFEST", "other domains or another hotkey than the claim")
    licensed(found["licence"], found["files"]["LICENSE"]["size"])
    for name, (limit, code) in PARTS.items():
        if found["files"][name]["size"] > p[limit]:
            raise Refused(code, name)
    return found


def bundle(domains: str, manifest: str, hotkey: str, base: str, folder: Path, p: dict[str, int]) -> dict:
    """Fetch the four files of a claim into `folder`/<hash of the manifest>, and return the manifest.

    That folder appears only when all is right. `base` is the address in the claim, or that of the same folder on a
    mirror. A name that begins with a dot is unfinished work of a process that was killed.
    """
    whole, part = folder / manifest, folder / f".{manifest}.{hotkey}"
    if whole.exists():
        return _manifest((whole / "manifest.json").read_bytes(), domains, manifest, hotkey, p)
    deadline = time.monotonic() + p["max_bundle_seconds"]
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(parents=True)
    try:
        download(f"{base}/manifest.json", part / "manifest.json", p["max_manifest_bytes"], deadline, p)
        found = _manifest((part / "manifest.json").read_bytes(), domains, manifest, hotkey, p)
        for name in PARTS:
            stated = found["files"][name]
            download(f"{base}/{name}", part / name, stated["size"], deadline, p, stated["sha256"])
        part.rename(whole)
    finally:
        shutil.rmtree(part, ignore_errors=True)
    _sync(folder)
    return found


def local(folder: Path, hotkey: str, p: dict[str, int]) -> tuple[str, str]:
    """Check the four files of a bundle in a folder and return its domains and the hash of its manifest.

    These two make the claim that fits the folder, so all rules are those for a bundle that was fetched. A file with
    fewer bytes than stated is F_HASH here, because no host can still send the rest. A LICENSE that is missing or empty
    is B_LICENCE.
    """
    data = (folder / "manifest.json").read_bytes()
    _compare(len(data), "", p["max_manifest_bytes"], None)
    domains, manifest = load("manifest", data, p["max_manifest_bytes"])["domains"], digest("manifest", data)
    found = _manifest(data, domains, manifest, hotkey, p)
    text = folder / "LICENSE"
    licensed(found["licence"], text.stat().st_size if text.is_file() else None)
    for name in PARTS:
        content = (folder / name).read_bytes()
        _compare(len(content), hashlib.sha256(content).hexdigest(), **found["files"][name])
    return domains, manifest
