"""Downloads from a host that a stranger chose.

No test leaves this machine. Names are looked up in a table of the test, and every connection, whatever its address,
ends at one TLS server of ours, which sends what the test tells it.
"""

import concurrent.futures
import contextlib
import errno
import gzip
import hashlib
import json
import multiprocessing
import os
import re
import socket
import socketserver
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from nomon import fetch
from nomon.fetch import TERMS, Claim, FetchQueue, Reply, bundle, download, local, mirror, mirror_url, network_ok
from spec.codes import Refused
from spec.formats import digest, encode, read_text, write_text
from spec.params import load
from tests.test_links import ROOT

P = load("testnet")
MINER, CDN, MIRROR = "https://miner.example", "https://cdn.example", "https://mirror.example"
FILE = f"{MINER}/f"
# Well-known addresses and no computers of ours. Nothing is sent there.
PUBLIC, PUBLIC_6, PRIVATE = "8.8.8.8", "2606:4700:4700::1111", "10.0.0.7"  # gitleaks:allow
BODY = b"\0asm" + bytes(range(256)) * 600  # more than one piece
SIZE, SHA = len(BODY), hashlib.sha256(BODY).hexdigest()
look_up_numbers = socket.getaddrinfo


# --- A network of one computer ---


class Web(socketserver.ThreadingTCPServer):
    """`pages` says what an address sends: the bytes of a whole reply, or a function that writes to the connection."""

    daemon_threads = True

    def __init__(self, certificate: Path):
        super().__init__(("127.0.0.1", 0), socketserver.BaseRequestHandler)
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(certificate)
        self.pages, self.asked = {}, []

    def finish_request(self, request, client_address):
        request.settimeout(20)
        with contextlib.suppress(OSError), self.tls.wrap_socket(request, server_side=True) as sock:
            if head := sock.recv(65_536).decode():
                first, *lines = head.strip().split("\r\n")
                headers = {name.lower(): value for name, value in (line.split(": ", 1) for line in lines)}
                address = "https://" + headers["host"] + first.split(" ")[1]
                self.asked.append((address, headers))
                answer = self.pages.get(address, page(status="404 Not Found"))
                answer(sock) if callable(answer) else sock.sendall(answer)


class Net:
    """Names lead to the addresses of a table, and connections to our own server. Both are written down."""

    def __init__(self, place: tuple, patch: pytest.MonkeyPatch):
        self.place, self.dead, self.connected, self.sockets = place, set(), [], []
        self.names: dict = {address.removeprefix("https://"): [PUBLIC] for address in (MINER, CDN, MIRROR)}
        patch.setattr(socket, "getaddrinfo", self.look_up)
        patch.setattr(socket, "create_connection", self.connect)

    def look_up(self, host, port, **options):
        if host not in self.names:
            return look_up_numbers(host, port, flags=socket.AI_NUMERICHOST, **options)
        found = self.names[host]
        return [(0, 0, 0, "", (address, port)) for address in (found() if callable(found) else found)]

    def connect(self, place, timeout):
        self.connected.append(place)
        if place[0] in self.dead:
            raise ConnectionRefusedError
        sock = socket.socket()
        sock.settimeout(timeout)
        sock.connect(self.place)
        self.sockets.append(sock)
        return sock


@pytest.fixture(scope="session")
def certificate(tmp_path_factory):
    path = tmp_path_factory.mktemp("tls") / "both.pem"
    hosts = "miner.example cdn.example mirror.example validator.example huggingface.co deb.debian.org files.pythonhosted.org"
    names = "subjectAltName=" + ",".join(f"DNS:{host}" for host in hosts.split())
    make = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=test", "-addext"]
    subprocess.run([*make, names, "-keyout", path, "-out", path], check=True, capture_output=True)
    return path


@pytest.fixture
def web(certificate, monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", str(certificate))
    with Web(certificate) as server:
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture(autouse=True)
def net(web, monkeypatch):
    return Net(web.server_address, monkeypatch)


# --- What a host may send ---


def page(body: bytes = b"", *lines: str, status: str = "200 OK") -> bytes:
    return "\r\n".join((f"HTTP/1.1 {status}", f"Content-Length: {len(body)}", *lines, "", "")).encode() + body


LONG_HEAD = page(BODY, "x: " + "y" * 400)[:400]


def moved(to: str) -> bytes:
    return page(b"", f"Location: {to}", status="302 Found")


def endless(sock) -> None:
    sock.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
    while True:
        sock.sendall(bytes(65_536))


def endless_chunks(sock) -> None:
    sock.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
    while True:
        sock.sendall(b"400\r\n" + bytes(1_024) + b"\r\n")


def silent(sock) -> None:
    while sock.recv(1_024):  # until the other side hangs up
        pass


def slowly(data: bytes):
    def send(sock):
        for byte in data:
            sock.sendall(bytes([byte]))
            time.sleep(0.05)

    return send


def and_the_end(data: bytes):
    """A page that is over as TLS wants it. All others just hang up, like a host that dies."""
    return lambda sock: (sock.sendall(data), sock.unwrap())


# --- One file ---


def get(address: str, folder: Path, size=SIZE, sha256: str | None = SHA, seconds=60.0, p=P, headers=None) -> Reply:
    return download(address, folder / "file", size, time.monotonic() + seconds, p, sha256, headers)


def code(call, *args, **options) -> str:
    with pytest.raises(Refused) as e:
        call(*args, **options)
    return e.value.code


def test_a_file_arrives_with_what_the_reply_said(web, tmp_path):
    address, day = f"{MINER}/a%20b/f?x=1", "Thu, 24 Dec 2026 10:00:00 GMT"
    web.pages[address] = page(BODY, 'ETag: "7"', f"Last-Modified: {day}")
    assert get(address, tmp_path) == Reply(address, '"7"', day, SIZE, SHA)
    assert [(path.name, path.read_bytes()) for path in tmp_path.iterdir()] == [("file", BODY)]
    assert web.asked[0][1]["accept-encoding"] == "identity"


def test_without_a_hash_the_size_is_only_a_limit(web, tmp_path):
    web.pages = {FILE: page(BODY), f"{MINER}/g": and_the_end(b"HTTP/1.1 200 OK\r\n\r\n" + BODY)}
    for address in web.pages:
        assert get(address, tmp_path, 10**6, None) == Reply(address, None, None, SIZE, SHA)
    assert code(get, FILE, tmp_path, SIZE - 1, None) == "F_SIZE"


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        pytest.param(page(BODY, status="404 Not Found"), "F_UNREACHABLE", id="status 404"),
        pytest.param(page(BODY, status="503 Busy"), "F_UNREACHABLE", id="status 503"),
        pytest.param(page(BODY, status="206 Partial Content"), "F_UNREACHABLE", id="a part that nobody asked for"),
        pytest.param(page(status="302 Found"), "F_UNREACHABLE", id="moved, but not where"),
        pytest.param(b"", "F_UNREACHABLE", id="hangs up"),
        pytest.param(b"SSH-2.0-OpenSSH_9.9\r\n", "F_UNREACHABLE", id="not HTTP"),
        pytest.param(page(BODY)[:-1], "F_UNREACHABLE", id="cut off"),
        pytest.param(page(BODY[:-1]), "F_UNREACHABLE", id="one byte less"),
        pytest.param(page(BODY + b"x"), "F_SIZE", id="one byte more"),
        pytest.param(endless, "F_SIZE", id="endless"),
        pytest.param(endless_chunks, "F_SIZE", id="endless chunks"),
        pytest.param(page(bytes([BODY[0] ^ 1]) + BODY[1:]), "F_HASH", id="one changed bit"),
        pytest.param(page(gzip.compress(bytes(10**7)), "Content-Encoding: gzip"), "F_ADDRESS", id="compression bomb"),
    ],
)
def test_what_a_host_does_wrong_has_one_code_and_leaves_no_file(web, tmp_path, reply, expected):
    web.pages[FILE] = reply
    assert code(get, FILE, tmp_path) == expected
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(page(BODY)[:-1], id="length stated"),
        pytest.param(and_the_end(page(BODY)[:-1]), id="length stated, but the host says that this is all"),
        pytest.param(b"HTTP/1.1 200 OK\r\n\r\n" + BODY, id="no length"),
        pytest.param(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n", id="chunks"),
    ],
)
def test_a_file_that_was_cut_off_is_noticed_without_a_hash(web, tmp_path, reply):
    web.pages[FILE] = reply
    assert code(get, FILE, tmp_path, 10**6, None) == "F_UNREACHABLE"


def test_a_chunk_of_negative_size_does_not_fill_the_memory(web, tmp_path):
    """CVE-2026-103995: http.client then reads until the host stops, however little it was asked for."""

    def lie(sock):
        sock.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n-1\r\n")
        for _ in range(1_000):
            sock.sendall(bytes(65_536))
            sent.append(1)

    sent = []
    web.pages[FILE] = lie
    assert code(get, FILE, tmp_path) in ("F_SIZE", "F_UNREACHABLE")  # the second where Python refuses such a chunk
    assert len(sent) < 200


@pytest.mark.parametrize(
    ("reply", "first", "whole"),
    [
        pytest.param(silent, 0.5, 60, id="no first byte"),
        pytest.param(slowly(LONG_HEAD), 0.5, 60, id="trickle in the head"),
        pytest.param(slowly(LONG_HEAD), 60, 0.5, id="trickle in the head until the end"),
        pytest.param(
            lambda sock: (sock.sendall(page(BODY)[:200]), slowly(BODY[:400])(sock)), 60, 1, id="trickle in the body"
        ),
    ],
)
def test_a_slow_host_is_given_up_in_time(web, tmp_path, reply, first, whole):
    web.pages[FILE] = reply
    began = time.monotonic()
    assert code(get, FILE, tmp_path, seconds=whole, p=P | {"max_first_byte_seconds": first}) == "F_UNREACHABLE"
    assert time.monotonic() - began < 10


def test_a_body_may_take_longer_than_the_first_byte(web, tmp_path):
    head = f"HTTP/1.1 200 OK\r\nContent-Length: {SIZE}\r\n\r\n".encode()
    web.pages[FILE] = lambda sock: (sock.sendall(head), time.sleep(2), sock.sendall(BODY))
    assert get(FILE, tmp_path, p=P | {"max_first_byte_seconds": 1.5}).size == SIZE


def test_a_host_that_never_begins_with_tls_is_given_up_in_time(web, tmp_path, monkeypatch):
    monkeypatch.setattr(web, "finish_request", lambda request, _: (request.settimeout(20), silent(request)))
    began = time.monotonic()
    assert code(get, FILE, tmp_path, p=P | {"max_first_byte_seconds": 0.5}) == "F_UNREACHABLE"
    assert time.monotonic() - began < 10


def test_a_name_that_nobody_answers_is_given_up_in_time(net, tmp_path):
    """The resolver of the system knows no limit of ours, and a deadline that starts after it would not hold."""
    hung = threading.Event()
    net.names["miner.example"] = lambda: (hung.wait(20), [PUBLIC])[1]
    began = time.monotonic()
    try:
        assert code(get, FILE, tmp_path, p=P | {"max_first_byte_seconds": 0.5}) == "F_UNREACHABLE"
    finally:
        hung.set()
    assert time.monotonic() - began < 10
    assert list(tmp_path.iterdir()) == []


def test_a_full_disk_is_not_the_fault_of_the_host(web, tmp_path, monkeypatch):
    def full(_):
        raise OSError(errno.ENOSPC, "No space left on device")

    web.pages[FILE] = page(BODY)
    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError, match="No space"):
        get(FILE, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_a_name_appears_when_its_content_is_on_the_disk(web, tmp_path, monkeypatch):
    """So a power cut leaves nothing or everything."""
    synced = []

    def sync(handle):
        is_folder = os.fstat(handle).st_ino == tmp_path.stat().st_ino
        synced.append((is_folder, [name for name in ("file", claim[1]) if (tmp_path / name).exists()]))

    claim = publish(web)
    web.pages[FILE] = page(BODY)
    monkeypatch.setattr(os, "fsync", sync)
    get(FILE, tmp_path)
    assert synced == [(False, []), (True, ["file"])]
    bundle(*claim, tmp_path, P)
    assert synced[2:] == [(False, ["file"])] * 8 + [(True, ["file", claim[1]])]


def test_a_failed_download_leaves_the_file_that_was_there(web, tmp_path):
    (tmp_path / "file").write_bytes(b"old")
    web.pages[FILE] = page(BODY[:-1])
    assert code(get, FILE, tmp_path) == "F_UNREACHABLE"
    assert (tmp_path / "file").read_bytes() == b"old"
    web.pages[FILE] = page(BODY)
    get(FILE, tmp_path)
    assert (tmp_path / "file").read_bytes() == BODY


# --- Where a connection may go ---


NOT_PUBLIC = """
    0.0.0.0 10.0.0.1 127.0.0.1 169.254.169.254 172.16.0.1 192.0.2.1 192.168.1.1 255.255.255.255
    :: ::1 100::1 2001:db8::1 4000::1 5f00::1 fc00::1 fd00:ec2::254 fe80::1 fec0::1 ff02::1 ff0e::1
    ::127.0.0.1 ::ffff:127.0.0.1 ::ffff:169.254.169.254 ::ffff:0:127.0.0.1
    64:ff9b::7f00:1 64:ff9b::a9fe:a9fe 64:ff9b::e000:1 64:ff9b:1::a00:1
    fe80::1%lo0
"""
RESERVED = ["100.64.0.1", "192.0.0.192", "198.18.0.1", "224.0.0.1", "240.0.0.1", "2002:7f00:1::1"]  # gitleaks:allow


@pytest.mark.parametrize("address", [*NOT_PUBLIC.split(), *RESERVED, f"{PUBLIC_6}%lo0"])
def test_a_private_address_is_refused_also_beside_a_public_one(net, tmp_path, address):
    for found in [address], [PUBLIC, address], [address, PUBLIC]:
        net.names["miner.example"] = found
        assert code(get, FILE, tmp_path) == "F_ADDRESS"
    assert net.connected == []


@pytest.mark.parametrize("address", [PUBLIC, PUBLIC_6, "64:ff9b::808:808"])
def test_a_public_address_is_connected_to_as_it_was_found(net, web, tmp_path, address):
    net.names["miner.example"] = [address]
    web.pages[FILE] = page(BODY)
    get(FILE, tmp_path)
    assert net.connected == [(address, 443)]


@pytest.mark.parametrize(
    "to",
    [
        "http://cdn.example/f",
        "file:///etc/hosts",
        "https://[",
        "https://:443/f",
        "https://cdn.example:0/f",
        "https://cdn.example:99999/f",
        "https://cdn.example/a b",
        "https://user:pass@cdn.example/f",
        "https://miner.example@169.254.169.254/f",
        "https://169.254.169.254/latest/meta-data/",
        "https://127.1/f",
        "https://0/f",
        "https://2130706433/f",
        "https://2852039166/f",
        "https://0x7f000001/f",
        "https://0177.0.0.1/f",
        "https://[::ffff:7f00:1]/f",
        "https://[::ffff:169.254.169.254]/f",
        "https://[64:ff9b::a9fe:a9fe]/f",
        f"https://[{PUBLIC_6}%25lo0]/f",
        "https://inside.example/f",
        "//inside.example/f",
    ],
)
def test_a_wrong_address_is_refused_also_in_a_redirect(net, web, tmp_path, to):
    net.names["inside.example"] = [PRIVATE]
    assert code(get, to, tmp_path) == "F_ADDRESS"
    assert net.connected == []
    web.pages[FILE] = moved(to)
    assert code(get, FILE, tmp_path) == "F_ADDRESS"
    assert net.connected == [(PUBLIC, 443)]


def test_a_second_answer_for_a_name_cannot_lead_elsewhere(net, web, tmp_path):
    """DNS rebinding: public when it is checked, private when it is used."""
    answers = iter([[PUBLIC], [PRIVATE]])
    net.names["miner.example"] = lambda: next(answers)
    web.pages[FILE] = page(BODY)
    get(FILE, tmp_path)
    assert code(get, FILE, tmp_path) == "F_ADDRESS"
    assert net.connected == [(PUBLIC, 443)]


def test_dns_rebinding_across_a_redirect_is_refused(net, web, tmp_path):
    answers = iter([[PUBLIC], [PRIVATE]])
    net.names["miner.example"] = lambda: next(answers)
    web.pages[FILE] = moved("/next")
    web.pages[f"{MINER}/next"] = page(BODY)
    assert code(get, FILE, tmp_path) == "F_ADDRESS"
    assert net.connected == [(PUBLIC, 443)]


def test_multiple_location_headers_are_refused(web, tmp_path):
    web.pages[FILE] = page(b"", f"Location: {CDN}/a", f"Location: {CDN}/b", status="302 Found")
    assert code(get, FILE, tmp_path) == "F_ADDRESS"


def test_every_address_of_a_host_gets_a_try(net, web, tmp_path):
    net.names["miner.example"], net.dead = [PUBLIC_6, PUBLIC], {PUBLIC_6}
    web.pages[FILE] = page(BODY)
    get(FILE, tmp_path)
    assert net.connected == [(PUBLIC_6, 443), (PUBLIC, 443)]
    net.dead.add(PUBLIC)
    assert code(get, FILE, tmp_path) == "F_UNREACHABLE"
    net.dead.clear()
    get(FILE, tmp_path)
    assert net.sockets[-1].gettimeout() > 31  # half of the minute was for this address, but TLS gets all that is left


@pytest.mark.parametrize("host", ["gone.example", "a..b", "a" * 64 + ".example"])
def test_a_name_that_is_not_found_is_tried_again(net, tmp_path, host):
    assert code(get, f"https://{host}/f", tmp_path) == "F_UNREACHABLE"


def test_no_proxy_of_the_environment_is_used(net, web, tmp_path, monkeypatch):
    for name in "http_proxy", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY":
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    web.pages[FILE] = page(BODY)
    get(FILE, tmp_path)
    assert net.connected == [(PUBLIC, 443)]


def test_nothing_is_asked_before_the_certificate_is_right(net, web, tmp_path, monkeypatch):
    net.names["other.example"] = [PUBLIC]
    assert code(get, "https://other.example/f", tmp_path) == "F_UNREACHABLE"  # a certificate, but for other names
    monkeypatch.delenv("SSL_CERT_FILE")
    assert code(get, FILE, tmp_path) == "F_UNREACHABLE"  # nobody whom this computer trusts has signed it
    assert web.asked == []


# --- Redirects, tokens, ranges ---


def test_three_redirects_are_followed_and_a_fourth_is_not(web, tmp_path):
    web.pages |= {f"{MINER}/{n}": moved(f"/{n + 1}") for n in range(4)} | {f"{MINER}/4": page(BODY)}
    assert get(f"{MINER}/1", tmp_path).address == f"{MINER}/4"
    assert code(get, f"{MINER}/0", tmp_path) == "F_ADDRESS"
    assert web.asked[-1][0] == f"{MINER}/3"


@pytest.mark.parametrize("elsewhere", [CDN, f"{MINER}:8443"])
def test_a_token_stays_with_its_host_and_a_range_goes_along(web, tmp_path, elsewhere):
    part = page(BODY[10:20], f"Content-Range: bytes 10-19/{SIZE}", status="206 Partial Content")
    web.pages = {FILE: moved("/g"), f"{MINER}/g": moved(f"{elsewhere}/h"), f"{elsewhere}/h": moved(f"{MINER}/i")}
    web.pages[f"{MINER}/i"] = part
    headers = {"Authorization": "Bearer secret", "private-token": "secret", "RANGE": "bytes=10-19"}
    get(FILE, tmp_path, 10, None, headers=headers)
    assert (tmp_path / "file").read_bytes() == BODY[10:20]
    assert ["secret" in str(sent) for _, sent in web.asked] == [True, True, False, False]
    assert {sent["range"] for _, sent in web.asked} == {"bytes=10-19"}


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(page(BODY[:10]), id="status 200"),
        pytest.param(page(BODY[:10], "Content-Range: bytes 10-19/99", status="503 Busy"), id="status 503"),
        pytest.param(page(BODY[:10], status="206 Partial Content"), id="does not say which part"),
        pytest.param(page(BODY[:10], "Content-Range: bytes 0-9/99", status="206 Partial Content"), id="another part"),
        pytest.param(page(BODY[:9], "Content-Range: bytes 10-19/99", status="206 Partial Content"), id="too short"),
    ],
)
def test_a_range_is_exactly_the_one_that_was_asked_for(web, tmp_path, reply):
    web.pages[FILE] = reply
    assert code(get, FILE, tmp_path, 10, None, headers={"Range": "bytes=10-19"}) == "F_UNREACHABLE"


# --- The bundle of a claim ---

HOTKEY = "5FEcjV2ajPK2aeBy6xmQAWqViMX3sD7xixqS46yP8c7L8pHZ"
OTHER_HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
FILES = {"LICENSE": b"Do what you like.\n", "pack.wasm": BODY, "unpack.wasm": BODY[:70_000]}
PARTS = {name: {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)} for name, data in FILES.items()}
MANIFEST = {
    "build": {"command": "make", "image": "docker.io/library/rust@sha256:" + "ab" * 32},
    "domains": "nw",
    "files": PARTS,
    "hotkey": HOTKEY,
    "licence": "Apache-2.0",
    "name": "example codec",
    "source": {"commit": "cd" * 20, "url": "https://example.org/codec"},
    "terms": 1,
    "v": 1,
}


BASE = f"{MINER}/codec/7"


def manifest(**changes) -> bytes:
    return encode(MANIFEST | changes)


def stating(name: str, size: int) -> bytes:
    return manifest(files=PARTS | {name: PARTS[name] | {"size": size}})


def publish(web: Web, data: bytes = manifest()) -> list:
    """Put a bundle on the web and return its claim, as it was read from the chain."""
    web.pages |= {f"{BASE}/{name}": page(content) for name, content in {"manifest.json": data, **FILES}.items()}
    return list(read_text(write_text("r", "nw", digest("manifest", data), HOTKEY, BASE))[1:])


def content(folder: Path) -> dict:
    return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def test_a_bundle_is_the_four_files_under_the_hash_of_its_manifest(web, tmp_path):
    claim = publish(web)
    assert bundle(*claim, tmp_path / "bundles", P) == MANIFEST
    whole = {f"{claim[1]}/{name}": data for name, data in {"manifest.json": manifest(), **FILES}.items()}
    assert content(tmp_path / "bundles") == whole
    order = ["manifest.json", "LICENSE", "pack.wasm", "unpack.wasm"]
    assert [address.rpartition("/")[2] for address, _ in web.asked] == order


def test_a_bundle_that_is_there_already_is_not_fetched_again(web, tmp_path):
    claim = publish(web)
    bundle(*claim, tmp_path, P)
    web.asked.clear()
    assert bundle(*claim, tmp_path, P) == MANIFEST
    claim[2] = OTHER_HOTKEY  # somebody else puts the same hash on chain
    assert code(bundle, *claim, tmp_path, P) == "B_MANIFEST"
    assert web.asked == []


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param(manifest(files=PARTS | {"evil.sh": PARTS["LICENSE"]}), "B_MANIFEST", id="extra file"),
        pytest.param(manifest(files=PARTS | {"../x": PARTS["LICENSE"]}), "B_MANIFEST", id="path"),
        pytest.param(manifest(files={"LICENSE": PARTS["LICENSE"]}), "B_MANIFEST", id="missing file"),
        pytest.param(manifest().replace(b'{"LICENSE":', b'{"LICENSE":1,"LICENSE":'), "B_MANIFEST", id="file twice"),
        pytest.param(manifest(hotkey=OTHER_HOTKEY), "B_MANIFEST", id="another hotkey than the claim"),
        pytest.param(
            manifest(source={"commit": "cd" * 20, "url": "http://example.org/codec"}),
            "B_MANIFEST",
            id="non-https source",
        ),
        pytest.param(encode({k: v for k, v in MANIFEST.items() if k != "source"}), "B_MANIFEST", id="missing source"),
        pytest.param(b"[" * 65_536, "B_MANIFEST", id="65,536 bytes of brackets"),
        pytest.param(b"[" * 65_537, "F_SIZE", id="65,537 bytes"),
        pytest.param(manifest(terms=TERMS + 1), "B_MANIFEST", id="terms that nobody has published"),
        pytest.param(manifest(terms=0), "B_MANIFEST", id="terms without a version"),
        pytest.param(manifest(licence="GPL-3.0"), "B_LICENCE", id="licence not on the list"),
        pytest.param(stating("LICENSE", 0), "B_LICENCE", id="no text of a licence"),
        pytest.param(stating("LICENSE", P["max_manifest_bytes"] + 1), "F_SIZE", id="large licence"),
        pytest.param(stating("pack.wasm", P["max_packer_bytes"] + 1), "B_SIZE", id="large packer"),
        pytest.param(stating("unpack.wasm", P["max_unpacker_bytes"] + 1), "B_SIZE", id="large unpacker"),
    ],
)
def test_a_wrong_manifest_is_refused_before_anything_else_is_fetched(web, tmp_path, data, expected):
    assert code(bundle, *publish(web, data), tmp_path, P) == expected
    assert [address for address, _ in web.asked] == [f"{BASE}/manifest.json"]
    assert content(tmp_path) == {}
    (tmp_path / "manifest.json").write_bytes(data)
    assert code(local, tmp_path, HOTKEY, P) == expected  # the miner can know it before a validator says it


def test_a_manifest_names_the_domains_of_its_claim(web, tmp_path):
    assert code(bundle, *publish(web, manifest(domains="w")), tmp_path, P) == "B_MANIFEST"


def test_files_on_disk_are_judged_like_fetched_ones(web, tmp_path):
    claim = publish(web)
    bundle(*claim, tmp_path, P)
    folder = tmp_path / claim[1]
    assert local(folder, HOTKEY, P) == (claim[0], claim[1])
    for name, good in FILES.items():
        changed = bytes([good[0] ^ 1]) + good[1:]
        for data, expected in (good + b"x", "F_SIZE"), (changed, "F_HASH"), (good[:-1], "F_HASH"):
            (folder / name).write_bytes(data)
            assert code(local, folder, HOTKEY, P) == expected
        (folder / name).unlink()
        if name == "LICENSE":
            assert code(local, folder, HOTKEY, P) == "B_LICENCE"
        else:
            with pytest.raises(FileNotFoundError):
                local(folder, HOTKEY, P)
        (folder / name).write_bytes(good)
    (folder / "LICENSE").write_bytes(b"")
    assert code(local, folder, HOTKEY, P) == "B_LICENCE"


@pytest.mark.parametrize("name", ["manifest.json", *FILES])
def test_one_changed_bit_is_refused(web, tmp_path, name):
    claim = publish(web)
    good = {"manifest.json": manifest(), **FILES}[name]
    web.pages[f"{BASE}/{name}"] = page(good[:-1] + bytes([good[-1] ^ 1]))
    assert code(bundle, *claim, tmp_path, P) == "F_HASH"
    assert list(tmp_path.iterdir()) == []


def test_nothing_reads_a_manifest_before_its_hash_is_right(web, tmp_path, monkeypatch):
    claim = publish(web)
    web.pages[f"{BASE}/manifest.json"] = page(manifest(name="another codec"))
    monkeypatch.setattr(fetch, "load", lambda *_: pytest.fail("it was read"))
    assert code(bundle, *claim, tmp_path, P) == "F_HASH"


@pytest.mark.parametrize("payload", [b"[" * 65_536, b"\xff\xfe{", b'{"a":' * 10_000])
def test_a_parser_crashing_payload_is_refused_before_parsing(web, tmp_path, monkeypatch, payload):
    claim = publish(web)
    web.pages[f"{BASE}/manifest.json"] = page(payload)
    monkeypatch.setattr(fetch, "load", lambda *_: pytest.fail("manifest parser called before hash check"))
    monkeypatch.setattr(json, "loads", lambda *_, **__: pytest.fail("json.loads called before hash check"))
    assert code(bundle, *claim, tmp_path, P) == "F_HASH"
    assert list(tmp_path.iterdir()) == []


def test_local_bundle_refuses_extra_entries_symlinks_and_special_files(web, tmp_path):
    claim = publish(web)
    bundle(*claim, tmp_path, P)
    folder = tmp_path / claim[1]

    extra = folder / "extra.txt"
    extra.write_bytes(b"extra")
    assert code(local, folder, HOTKEY, P) == "B_MANIFEST"
    extra.unlink()

    subdir = folder / "subdir"
    subdir.mkdir()
    assert code(local, folder, HOTKEY, P) == "B_MANIFEST"
    subdir.rmdir()

    link_dir = tmp_path / "linked-bundle"
    link_dir.symlink_to(folder)
    assert code(local, link_dir, HOTKEY, P) == "B_MANIFEST"
    link_dir.unlink()

    for name in ("manifest.json", *FILES):
        target = folder / name
        saved = target.read_bytes()
        outside = tmp_path / f"outside-{name}"
        outside.write_bytes(saved)
        target.unlink()
        target.symlink_to(outside)
        assert code(local, folder, HOTKEY, P) == "B_MANIFEST"
        target.unlink()
        os.mkfifo(target)
        assert code(local, folder, HOTKEY, P) == "B_MANIFEST"
        target.unlink()
        target.write_bytes(saved)

    assert local(folder, HOTKEY, P) == (claim[0], claim[1])


def test_network_canary_tells_our_network_from_the_miners(net, web, tmp_path):
    source_a, source_b = f"{CDN}/InRelease", f"{MIRROR}/entry.json"
    web.pages[source_a] = page(b"signed release index")
    web.pages[source_b] = page(b'{"timestamp":1}')
    assert network_ok([source_a], P) is True

    # First source down, second healthy -> our network is still fine.
    web.pages[source_a] = page(status="503 Busy")
    assert network_ok([source_a, source_b], P) is True

    # Broken local DNS resolver giving private IPs for public names -> our network is at fault.
    net.names["cdn.example"] = [PRIVATE]
    net.names["mirror.example"] = [PRIVATE]
    assert network_ok([source_a, source_b], P) is False

    # No route to any source -> our network is at fault.
    net.names["cdn.example"] = [PUBLIC]
    net.names["mirror.example"] = [PUBLIC]
    net.dead.add(PUBLIC)
    assert network_ok([source_a, source_b], P) is False

    with pytest.raises(ValueError):
        network_ok([], P)


def test_a_host_that_dies_in_the_middle_can_come_back(web, tmp_path):
    claim = publish(web)
    whole = web.pages[f"{BASE}/pack.wasm"]
    web.pages[f"{BASE}/pack.wasm"] = whole[:-1_000]
    assert code(bundle, *claim, tmp_path, P) == "F_UNREACHABLE"
    assert list(tmp_path.iterdir()) == []
    web.pages[f"{BASE}/pack.wasm"] = whole
    assert bundle(*claim, tmp_path, P) == MANIFEST


def test_a_host_that_comes_back_with_another_file_is_refused(web, tmp_path):
    claim = publish(web)
    web.pages[f"{BASE}/unpack.wasm"] = b""
    assert code(bundle, *claim, tmp_path, P) == "F_UNREACHABLE"
    web.pages[f"{BASE}/unpack.wasm"] = page(FILES["unpack.wasm"][::-1])
    assert code(bundle, *claim, tmp_path, P) == "F_HASH"
    assert list(tmp_path.iterdir()) == []


def test_all_four_files_share_one_deadline(web, tmp_path):
    claim = publish(web)

    def late(data: bytes):
        return lambda sock: (time.sleep(0.4), sock.sendall(data))

    web.pages = {address: late(data) for address, data in web.pages.items()}
    assert code(bundle, *claim, tmp_path, P | {"max_bundle_seconds": 1}) == "F_UNREACHABLE"
    assert list(tmp_path.iterdir()) == []


def fetch_in_another_process(place: tuple, claim: list, folder: Path) -> None:
    Net(place, pytest.MonkeyPatch())
    bundle(*claim, folder, P)


def test_a_process_that_is_killed_leaves_no_half_bundle(web, net, tmp_path):
    claim, half = publish(web), threading.Event()
    whole = web.pages[f"{BASE}/unpack.wasm"]
    web.pages[f"{BASE}/unpack.wasm"] = lambda sock: (sock.sendall(whole[:-1]), half.set(), silent(sock))
    process = multiprocessing.get_context("spawn").Process(
        target=fetch_in_another_process, args=(net.place, claim, tmp_path)
    )
    process.start()
    assert half.wait(60)
    process.kill()
    process.join()
    assert [path.name for path in tmp_path.iterdir()] == [f".{claim[1]}.{HOTKEY}"]  # nobody takes this for a bundle
    web.pages[f"{BASE}/unpack.wasm"] = whole
    assert bundle(*claim, tmp_path, P) == MANIFEST
    assert [path.name for path in tmp_path.iterdir()] == [claim[1]]


def test_a_mirror_gives_the_same_bundle_after_the_host_is_gone(web, net, tmp_path):
    claim = publish(web)
    bundle(*claim, tmp_path / "ours", P)
    web.pages = {f"{MIRROR}/bundles/{name}": page(data) for name, data in content(tmp_path / "ours").items()}
    del net.names["miner.example"]
    assert code(bundle, *claim, tmp_path / "theirs", P) == "F_UNREACHABLE"
    claim[3] = f"{MIRROR}/bundles/{claim[1]}"
    assert bundle(*claim, tmp_path / "theirs", P) == MANIFEST
    assert content(tmp_path / "theirs") == content(tmp_path / "ours")


class StaticWeb(Web):
    """Real local TLS static server serving a directory tree directly from disk."""

    def __init__(self, certificate: Path, root: Path):
        super().__init__(certificate)
        self.root = root.resolve()
        self.slow: dict[str, int] = {}  # folder -> seconds before each answer

    def finish_request(self, request, client_address):
        request.settimeout(20)
        with contextlib.suppress(OSError), self.tls.wrap_socket(request, server_side=True) as sock:
            if head := sock.recv(65_536).decode():
                first, *_ = head.strip().split("\r\n")
                rel = first.split(" ")[1].lstrip("/")
                time.sleep(self.slow.get(rel.partition("/")[0], 0))
                target = (self.root / rel).resolve()
                part = re.search(r"\r\nrange: bytes=(\d+)-(\d+)\r\n", head, re.IGNORECASE)
                if target.is_relative_to(self.root) and target.is_file() and part:
                    first, last, whole = int(part[1]), int(part[2]), target.read_bytes()
                    said = f"Content-Range: bytes {first}-{last}/{len(whole)}"
                    sock.sendall(page(whole[first : last + 1], said, status="206 Partial Content"))
                elif target.is_relative_to(self.root) and target.is_file():
                    sock.sendall(page(target.read_bytes()))
                else:
                    sock.sendall(page(status="404 Not Found"))


def test_mirror_stays_private_until_published_and_replays_after_host_stops(certificate, monkeypatch, tmp_path):
    monkeypatch.setenv("SSL_CERT_FILE", str(certificate))
    private, public = tmp_path / "private", tmp_path / "public"
    public.mkdir()
    miner_ip, mirror_ip = "8.8.8.8", "1.1.1.1"  # gitleaks:allow

    miner_server = Web(certificate)
    mirror_server = StaticWeb(certificate, public)
    miner_thread = threading.Thread(target=miner_server.serve_forever, args=(0.01,), daemon=True)
    mirror_thread = threading.Thread(target=mirror_server.serve_forever, args=(0.01,), daemon=True)
    miner_thread.start()
    mirror_thread.start()
    try:
        routes = {miner_ip: miner_server.server_address, mirror_ip: mirror_server.server_address}
        names = {"miner.example": [miner_ip], "mirror.example": [mirror_ip]}

        def look_up(host, port, **options):
            if host not in names:
                return look_up_numbers(host, port, flags=socket.AI_NUMERICHOST, **options)
            return [(0, 0, 0, "", (address, port)) for address in names[host]]

        def connect(place, timeout):
            sock = socket.socket()
            sock.settimeout(timeout)
            sock.connect(routes[place[0]])
            return sock

        monkeypatch.setattr(socket, "getaddrinfo", look_up)
        monkeypatch.setattr(socket, "create_connection", connect)

        claim = publish(miner_server)
        domains, manifest_hash, hotkey, _ = claim
        network = {"mirror": MIRROR}
        mirrored_base = mirror_url(network, manifest_hash)
        assert mirrored_base == f"{MIRROR}/bundles/{manifest_hash}"

        # 1. Fetch from the miner into private storage; nothing is public before the list is fixed.
        assert bundle(*claim, private, P) == MANIFEST
        assert list(public.iterdir()) == []
        assert code(bundle, domains, manifest_hash, hotkey, mirrored_base, tmp_path / "early", P) == "F_UNREACHABLE"

        # 2. List is fixed -> mirror in public as a static directory tree.
        published = mirror(private, public, manifest_hash, domains, hotkey, P)
        assert published == public / "bundles" / manifest_hash
        assert sorted(p.name for p in published.iterdir()) == ["LICENSE", "manifest.json", "pack.wasm", "unpack.wasm"]
        assert mirror(private, public, manifest_hash, domains, hotkey, P) == published

        # 3. Stop the miner's host completely.
        miner_server.shutdown()
        miner_server.server_close()
        assert code(bundle, *claim, tmp_path / "dead", P) == "F_UNREACHABLE"

        # 4. Replay by hash from the static mirror server: identical bytes.
        replay = tmp_path / "replay"
        assert bundle(domains, manifest_hash, hotkey, mirrored_base, replay, P) == MANIFEST
        assert content(replay) == content(private)

        # 5. A mirror that changes even one bit is refused.
        pack = published / "pack.wasm"
        raw = pack.read_bytes()
        pack.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
        assert code(bundle, domains, manifest_hash, hotkey, mirrored_base, tmp_path / "tampered", P) == "F_HASH"
        assert code(mirror, private, public, manifest_hash, domains, hotkey, P) == "F_HASH"
    finally:
        with contextlib.suppress(OSError):
            miner_server.shutdown()
            miner_server.server_close()
        mirror_server.shutdown()
        mirror_server.server_close()


def test_mirror_url_reads_networks_config_and_refuses_missing_or_invalid():
    h = "ab" * 32
    assert mirror_url({"mirror": f"{MIRROR}/"}, h) == f"{MIRROR}/bundles/{h}"
    with pytest.raises(KeyError):
        mirror_url({}, h)
    assert code(mirror_url, {"mirror": MIRROR}, "../bad") == "B_MANIFEST"
    assert code(mirror_url, {"mirror": "http://mirror.example"}, h) == "F_ADDRESS"
    assert code(mirror_url, {"mirror": "https://mirror.example/a/../b"}, h) == "F_ADDRESS"


# --- Hourly retries, concurrency, persistence, and network fault checks ---


def make_claim(web: Web, entry: str, slug: str, hotkey: str = HOTKEY, deadline: int = 1_800, **changes) -> Claim:
    base = f"{MINER}/{slug}"
    data = manifest(hotkey=hotkey, **changes)
    domains = str(changes.get("domains", MANIFEST["domains"]))
    web.pages |= {f"{base}/{name}": page(content) for name, content in {"manifest.json": data, **FILES}.items()}
    return Claim(entry, domains, digest("manifest", data), hotkey, base, deadline)


def test_fetch_queue_retries_hourly_until_deadline_and_persists_across_restarts(web, tmp_path):
    canary = f"{CDN}/InRelease"
    web.pages[canary] = page(b"signed release")
    db, private = tmp_path / "fetch.sqlite", tmp_path / "private"

    ok = make_claim(web, f"{HOTKEY}:10", "ok", HOTKEY, deadline=1_800)
    dead = make_claim(web, f"{OTHER_HOTKEY}:11", "dead", OTHER_HOTKEY, deadline=1_800, name="dead codec")
    bad = make_claim(web, f"{OTHER_HOTKEY}:12", "bad", OTHER_HOTKEY, deadline=1_800, name="bad codec")

    saved_ok = dict(web.pages)
    # ok and dead are unreachable at first; bad has a one-bit change in pack.wasm.
    for slug in ("ok", "dead"):
        web.pages[f"{MINER}/{slug}/manifest.json"] = page(status="503 Busy")
    raw_pack = FILES["pack.wasm"]
    web.pages[f"{MINER}/bad/pack.wasm"] = page(bytes([raw_pack[0] ^ 1]) + raw_pack[1:])

    with FetchQueue(db, private, P, canaries=[canary], retry_seconds=3_600) as queue:
        for claim in (ok, dead, bad):
            queue.add(claim)
        r1 = queue.step(block=0, now=1_000)
        assert set(r1.tried) == {ok.entry, dead.entry, bad.entry}
        assert not r1.network_fault
        assert r1.states[bad.entry].state == "invalid"
        assert r1.states[bad.entry].reason == "F_HASH"
        assert r1.states[ok.entry].state == "pending"
        assert r1.states[ok.entry].last_code == "F_UNREACHABLE"
        assert r1.states[ok.entry].next_try == 4_600
        assert r1.states[dead.entry].state == "pending"
        assert (private.stat().st_mode & 0o777) == 0o700

        # Before an hour passes, nothing is retried.
        assert queue.step(block=100, now=2_000).tried == []

    # Restart from SQLite: next_try and invalid state survive.
    with FetchQueue(db, private, P, canaries=[canary], retry_seconds=3_600) as queue:
        assert queue.add(ok).attempts == 1
        with pytest.raises(ValueError):
            queue.add(ok._replace(base=f"{MINER}/other"))
        assert queue.step(block=200, now=3_000).tried == []

        # ok comes back online before block 1,800.
        web.pages[f"{MINER}/ok/manifest.json"] = saved_ok[f"{MINER}/ok/manifest.json"]
        r4 = queue.step(block=300, now=4_600)
        assert set(r4.tried) == {ok.entry, dead.entry}
        assert r4.states[ok.entry].state == "fetched"
        assert r4.states[ok.entry].reason is None
        assert (private / ok.manifest / "manifest.json").is_file()
        assert r4.states[dead.entry].state == "pending"
        assert r4.states[dead.entry].attempts == 2

    # Second restart: at block 1,800, dead ends as unreachable (distinct from invalid).
    with FetchQueue(db, private, P, canaries=[canary], retry_seconds=3_600) as queue:
        r5 = queue.step(block=1_800, now=21_600)
        assert r5.tried == [dead.entry]
        assert not r5.network_fault
        assert r5.states[dead.entry].state == "unreachable"
        assert r5.states[dead.entry].reason == "F_UNREACHABLE"
        assert r5.states[dead.entry].state != r5.states[bad.entry].state

        # Coming back after block 1,800 does not revive an ended entry.
        web.pages[f"{MINER}/dead/manifest.json"] = saved_ok[f"{MINER}/dead/manifest.json"]
        assert queue.step(block=1_801, now=30_000).tried == []
        assert queue.state(dead.entry) == r5.states[dead.entry]


def test_fetch_queue_fetches_all_hosts_concurrently(web, tmp_path):
    barrier = threading.Barrier(3, timeout=5)
    db, private = tmp_path / "fetch.sqlite", tmp_path / "private"
    claims = [make_claim(web, f"{HOTKEY}:{i}", f"c{i}", name=f"codec {i}") for i in range(3)]
    for claim in claims:
        url = f"{claim.base}/manifest.json"
        reply = web.pages[url]

        def synced(sock, data=reply):
            barrier.wait()
            sock.sendall(data)

        web.pages[url] = synced

    with FetchQueue(db, private, P, canaries=[f"{CDN}/InRelease"]) as queue:
        for claim in claims:
            queue.add(claim)
        result = queue.step(block=0, now=1_000)
        assert len(result.tried) == 3
        assert {result.states[c.entry].state for c in claims} == {"fetched"}


@pytest.mark.parametrize("where", ["name", "file"])
def test_a_hung_download_recovers_and_no_other_entry_waits_for_it(net, web, tmp_path, where):
    """OBS-05: the pass ends within its limits, the queue keeps its state, and the next hour gets the bundle."""
    hung = threading.Event()
    stuck = make_claim(web, f"{HOTKEY}:1", "stuck")
    fine = make_claim(web, f"{OTHER_HOTKEY}:2", "fine", OTHER_HOTKEY, name="fine codec")
    fine = fine._replace(base=f"{MIRROR}/fine")
    web.pages |= {url.replace(MINER, MIRROR): reply for url, reply in web.pages.items()}
    last = f"{stuck.base}/unpack.wasm"
    whole = web.pages[last]
    if where == "name":
        net.names["miner.example"] = lambda: (hung.wait(20), [PUBLIC])[1]
    else:
        web.pages[last] = lambda sock: (sock.sendall(whole[:-1]), hung.wait(20))
    short = P | {"max_first_byte_seconds": 2, "max_bundle_seconds": 3}
    began = time.monotonic()
    try:
        with FetchQueue(tmp_path / "db", tmp_path / "private", short) as queue:
            queue.add(stuck), queue.add(fine)
            states = queue.step(block=0, now=1_000).states
    finally:
        hung.set()
    assert time.monotonic() - began < 10
    assert {entry: (s.state, s.last_code) for entry, s in states.items()} == {
        stuck.entry: ("pending", "F_UNREACHABLE"),
        fine.entry: ("fetched", None),
    }
    net.names["miner.example"], web.pages[last] = [PUBLIC], whole
    with FetchQueue(tmp_path / "db", tmp_path / "private", P) as queue:  # as after a restart
        again = queue.step(block=300, now=4_600)
        assert again.tried == [stuck.entry] and again.states[stuck.entry].state == "fetched"
    assert sorted(path.name for path in (tmp_path / "private").iterdir()) == sorted([stuck.manifest, fine.manifest])


def test_fetch_queue_checks_task_source_before_ending_with_f_address_or_f_unreachable(net, web, tmp_path):
    canary = f"{CDN}/InRelease"
    web.pages[canary] = page(b"signed release")
    db, private = tmp_path / "fetch.sqlite", tmp_path / "private"

    # A. Broken local DNS resolver returning PRIVATE for public names: entry must NOT end with F_ADDRESS.
    honest = make_claim(web, f"{HOTKEY}:1", "honest", deadline=1_800)
    net.names["miner.example"] = [PRIVATE]
    net.names["cdn.example"] = [PRIVATE]
    with FetchQueue(db, private, P, canaries=[canary], retry_seconds=3_600) as queue:
        queue.add(honest)
        r = queue.step(block=10, now=1_000)
        assert r.network_fault is True
        assert r.states[honest.entry].state == "pending"
        assert r.states[honest.entry].reason is None

        # Fix our resolver: the honest miner is fetched on the next try.
        net.names["miner.example"] = [PUBLIC]
        net.names["cdn.example"] = [PUBLIC]
        r2 = queue.step(block=310, now=4_600)
        assert r2.network_fault is False
        assert r2.states[honest.entry].state == "fetched"

        # B. Healthy local network, miner redirects to 169.254.169.254 -> ends immediately as invalid (F_ADDRESS).
        ssrf = make_claim(web, f"{OTHER_HOTKEY}:2", "ssrf", OTHER_HOTKEY, deadline=1_800, name="ssrf")
        web.pages[f"{MINER}/ssrf/manifest.json"] = moved("https://169.254.169.254/latest/meta-data/")
        queue.add(ssrf)
        r3 = queue.step(block=320, now=4_700)
        assert r3.network_fault is False
        assert r3.states[ssrf.entry].state == "invalid"
        assert r3.states[ssrf.entry].reason == "F_ADDRESS"

        # C. Our own host loses its route at block 1,800: entry must NOT end with F_UNREACHABLE.
        down = make_claim(web, f"{OTHER_HOTKEY}:3", "down", OTHER_HOTKEY, deadline=1_800, name="down")
        web.pages[f"{MINER}/down/manifest.json"] = page(status="503 Busy")
        queue.add(down)
        net.dead.add(PUBLIC)
        r4 = queue.step(block=1_800, now=21_600)
        assert r4.network_fault is True
        assert r4.states[down.entry].state == "pending"
        assert r4.states[down.entry].reason is None

        # Restore our route while the miner stays dead -> now ends as unreachable (F_UNREACHABLE).
        net.dead.clear()
        r5 = queue.step(block=1_801, now=25_200)
        assert r5.network_fault is False
        assert r5.states[down.entry].state == "unreachable"
        assert r5.states[down.entry].reason == "F_UNREACHABLE"


def test_fetch_queue_recovers_online_miner_after_outage_past_deadline(net, web, tmp_path):
    canary = f"{CDN}/InRelease"
    web.pages[canary] = page(b"signed release")
    db, private = tmp_path / "fetch.sqlite", tmp_path / "private"

    honest = make_claim(web, f"{HOTKEY}:1", "honest", deadline=1_800)
    dead = make_claim(web, f"{OTHER_HOTKEY}:2", "dead", OTHER_HOTKEY, deadline=1_800, name="dead")
    web.pages[f"{MINER}/dead/manifest.json"] = page(status="503 Busy")

    with FetchQueue(db, private, P, canaries=[canary], retry_seconds=3_600) as queue:
        queue.add(honest)
        queue.add(dead)
        net.dead.add(PUBLIC)
        r1 = queue.step(block=1_800, now=21_600)
        assert r1.network_fault is True
        assert r1.states[honest.entry].state == "pending"
        assert r1.states[dead.entry].state == "pending"

        # Route recovers before next_try: neither entry is ended without a healthy fetch attempt.
        net.dead.clear()
        r2 = queue.step(block=1_801, now=21_612)
        assert r2.network_fault is True
        assert r2.tried == []
        assert r2.states[honest.entry].state == "pending"
        assert r2.states[dead.entry].state == "pending"

        # Once next_try arrives, both are tried under the healthy network: honest succeeds, dead ends unreachable.
        r3 = queue.step(block=1_801, now=25_200)
        assert r3.network_fault is False
        assert set(r3.tried) == {honest.entry, dead.entry}
        assert r3.states[honest.entry].state == "fetched"
        assert (private / honest.manifest / "manifest.json").is_file()
        assert r3.states[dead.entry].state == "unreachable"
        assert r3.states[dead.entry].reason == "F_UNREACHABLE"


def test_fetch_queue_final_try_at_deadline_and_backward_clock_step(web, tmp_path):
    canary = f"{CDN}/InRelease"
    web.pages[canary] = page(b"signed release")
    db, private = tmp_path / "fetch.sqlite", tmp_path / "private"

    # A. Unaligned retries set next_try past block 1,800; miner comes online at block 1,600.
    late_ok = make_claim(web, f"{HOTKEY}:1", "late", deadline=1_800)
    saved_manifest = web.pages[f"{MINER}/late/manifest.json"]
    web.pages[f"{MINER}/late/manifest.json"] = page(status="503 Busy")

    with FetchQueue(db, private, P, canaries=[canary], retry_seconds=3_600) as queue:
        queue.add(late_ok)
        for block, now in ((610, 7_320), (910, 10_920), (1_210, 14_520), (1_510, 18_120)):
            r = queue.step(block=block, now=now)
            assert r.states[late_ok.entry].state == "pending"
        st = queue.state(late_ok.entry)
        assert st is not None and st.next_try == 21_720

        web.pages[f"{MINER}/late/manifest.json"] = saved_manifest
        r_end = queue.step(block=1_800, now=21_600)
        assert r_end.tried == [late_ok.entry]
        assert r_end.states[late_ok.entry].state == "fetched"

        # B. Fast local clock corrected backward by NTP does not freeze retries until deadline.
        skew = make_claim(web, f"{OTHER_HOTKEY}:2", "skew", OTHER_HOTKEY, deadline=1_800, name="skew")
        saved_skew = web.pages[f"{MINER}/skew/manifest.json"]
        web.pages[f"{MINER}/skew/manifest.json"] = page(status="503 Busy")
        queue.add(skew)
        assert queue.step(block=0, now=50_000).states[skew.entry].state == "pending"
        web.pages[f"{MINER}/skew/manifest.json"] = saved_skew
        r_ntp = queue.step(block=100, now=1_000)
        assert r_ntp.tried == [skew.entry]
        assert r_ntp.states[skew.entry].state == "fetched"


def test_fetch_queue_rechecks_f_address_when_local_dns_recovers_mid_batch(net, web, tmp_path):
    canary = f"{CDN}/InRelease"
    web.pages[canary] = page(b"signed release")
    db, private = tmp_path / "fetch.sqlite", tmp_path / "private"

    honest = make_claim(web, f"{HOTKEY}:1", "honest", deadline=1_800)
    # Second claim lives on mirror.example so its slow transfer outlasts a transient DNS fault on miner/cdn.
    slow_data = manifest(hotkey=OTHER_HOTKEY, name="slow")
    slow_base = f"{MIRROR}/slow"
    web.pages |= {f"{slow_base}/{name}": page(data) for name, data in {"manifest.json": slow_data, **FILES}.items()}
    slow = Claim(f"{OTHER_HOTKEY}:2", "nw", digest("manifest", slow_data), OTHER_HOTKEY, slow_base, 1_800)

    honest_failed = threading.Event()
    original_lookup = net.names["miner.example"]
    net.names["cdn.example"] = [PRIVATE]

    def flappy_miner():
        if not honest_failed.is_set():
            honest_failed.set()
            return [PRIVATE]
        return original_lookup

    net.names["miner.example"] = flappy_miner
    slow_manifest_reply = web.pages[f"{slow_base}/manifest.json"]

    def slow_then_recover(sock):
        assert honest_failed.wait(5)
        net.names["cdn.example"] = [PUBLIC]
        sock.sendall(slow_manifest_reply)

    web.pages[f"{slow_base}/manifest.json"] = slow_then_recover

    with FetchQueue(db, private, P, canaries=[canary], retry_seconds=3_600) as queue:
        queue.add(honest)
        queue.add(slow)
        r = queue.step(block=10, now=1_000)
        assert r.network_fault is False
        assert r.states[slow.entry].state == "fetched"
        assert r.states[honest.entry].state == "fetched"


def test_bundle_validates_manifest_and_hotkey_before_io(web, tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep").write_bytes(b"safe")
    store = tmp_path / "bundles"
    store.mkdir()

    assert code(bundle, "nw", "../victim", HOTKEY, BASE, store, P) == "B_MANIFEST"
    assert code(bundle, "nw", "AB" * 32, HOTKEY, BASE, store, P) == "B_MANIFEST"
    assert code(bundle, "nw", "ab" * 32, "../bad", BASE, store, P) == "B_MANIFEST"
    assert web.asked == []
    assert (victim / "keep").read_bytes() == b"safe"

    # Empty cached folder without manifest.json is B_MANIFEST in bundle() and FileNotFoundError in local().
    empty = store / ("ab" * 32)
    empty.mkdir()
    assert code(bundle, "nw", "ab" * 32, HOTKEY, BASE, store, P) == "B_MANIFEST"
    with pytest.raises(FileNotFoundError):
        local(empty, HOTKEY, P)


def test_a_bundle_in_this_repository_is_the_one_that_its_folder_names():
    """The entries of our own miners lead to `bundles/`, at the commit that published it."""
    for folder in (ROOT / "bundles").glob("*"):
        assert local(folder, None, P)[1] == folder.name


def test_mirror_and_fetch_queue_handle_same_target_concurrently(web, tmp_path):
    claim = publish(web)
    domains, manifest_hash, hotkey, base = claim
    private, public = tmp_path / "private", tmp_path / "public"
    bundle(*claim, private, P)

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: mirror(private, public, manifest_hash, domains, hotkey, P), range(4)))
    assert set(results) == {public / "bundles" / manifest_hash}
    assert [p.name for p in (public / "bundles").iterdir()] == [manifest_hash]

    # Two queue entries sharing (manifest, hotkey) do not collide on staging dir .<manifest>.<hotkey>.
    db, qprivate = tmp_path / "dup.sqlite", tmp_path / "qprivate"
    c1 = Claim(f"{hotkey}:1", domains, manifest_hash, hotkey, base, 1_800)
    c2 = Claim(f"{hotkey}:2", domains, manifest_hash, hotkey, base, 1_800)
    with FetchQueue(db, qprivate, P, canaries=[f"{CDN}/InRelease"]) as queue:
        queue.add(c1)
        queue.add(c2)
        r = queue.step(block=0, now=1_000)
        assert {r.states[c1.entry].state, r.states[c2.entry].state} == {"fetched"}


# --- A draw of an engine through the real download ---


def test_a_draw_of_weights_fetches_ranges_and_reads_the_kept_ones_again(net, web, tmp_path):
    from nomon.sources import weights
    from tests.test_round import RecordedChain, _build_engine, _network
    from tests.test_weights_sources import _st_blob

    total, cutoff = P["sample_bytes"] + 16, 1_798_200_000
    net.names["huggingface.co"] = [PUBLIC]
    sides = {}
    for side, letter in (("old", b"a"), ("new", b"b")):
        blob = _st_blob({"w": ("BF16", [total // 2], letter * total)})
        address = f"https://huggingface.co/{side}/m/resolve/{letter.hex() * 20}/model.safetensors"
        sides[side] = address, blob, [[address, len(blob), hashlib.sha256(blob).hexdigest(), "stated"]]
    row = {
        "domain": "weights",
        "first_seen": cutoff + 200,
        "licence": "Apache-2.0",
        "new_files": sides["new"][2],
        "old_files": sides["old"][2],
        "platform": "any",
        "project": "huggingface:new",
        "project_since": cutoff - 200 * 86_400,
        "published": cutoff + 100,
        "published_from": "lastCommit:date",
        "source": "huggingface",
        "v": 1,
        "version_new": "62" * 20,
        "version_old": "61" * 20,
    }

    def part(blob):
        def send(sock):
            first, last = map(int, web.asked[-1][1]["range"].removeprefix("bytes=").split("-"))
            said = f"Content-Range: bytes {first}-{last}/{len(blob)}"
            sock.sendall(page(blob[first : last + 1], said, status="206 Partial Content"))

        return send

    engine = _build_engine(tmp_path, RecordedChain(_network()))[0]
    p = P | {"tasks_per_round": 1}

    def draw(name):
        return engine._default_selector([row], "ab" * 32, cutoff, tmp_path / name, p)["tasks"]

    web.pages |= {address: page(blob) for address, blob, _ in sides.values()}  # The whole file is a wrong answer.
    web.pages[weights.FILES["canaries"][0]] = page(b"here")
    assert [passed["code"] for passed in draw("whole")["passed"]] == ["T_GONE"]
    assert not engine.downloads.exists()

    web.pages |= {address: part(blob) for address, blob, _ in sides.values()}
    (task,) = draw("first")["tasks"]
    asked = [(address, headers["range"]) for address, headers in web.asked if headers.get("range")][1:]
    web.pages.clear()
    assert draw("second")["tasks"] == [task] and len(asked) >= 4
    assert asked == [(address, headers["range"]) for address, headers in web.asked if headers.get("range")][1:]
    # Whoever reads the published archive finds a range by this name (docs/formats.md, section 5).
    names = {hashlib.sha256(encode([address, [["Range", span]]])).hexdigest() for address, span in asked}
    assert {file.name for file in engine.downloads.iterdir() if file.suffix != ".json"} == names


def test_a_resolver_that_never_answers_does_not_hold_the_program():
    """getaddrinfo takes no time limit. The thread that waits for it must not keep a finished program alive."""
    program = """
import socket, time
from nomon import fetch
socket.getaddrinfo = lambda *_, **__: time.sleep(600)
try:
    fetch._look_up("host.example", 443, time.monotonic() + 0.1)
except TimeoutError as error:
    print(error)
"""
    done = subprocess.run(
        [sys.executable, "-c", program], check=False, cwd=ROOT, capture_output=True, text=True, timeout=30
    )
    assert done.stdout == "host.example: no answer from the resolver\n", done.stderr
