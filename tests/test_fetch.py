"""Downloads from a host that a stranger chose.

No test leaves this machine. Names are looked up in a table of the test, and every connection, whatever its address,
ends at one TLS server of ours, which sends what the test tells it.
"""

import contextlib
import errno
import gzip
import hashlib
import multiprocessing
import os
import socket
import socketserver
import ssl
import subprocess
import threading
import time
from pathlib import Path

import pytest

from nomon import fetch
from nomon.fetch import Reply, bundle, download, local
from spec.codes import Refused
from spec.formats import digest, encode, read_text, write_text
from spec.params import load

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
    names = "subjectAltName=DNS:miner.example,DNS:cdn.example,DNS:mirror.example"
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
"""
RESERVED = ["100.64.0.1", "192.0.0.192", "198.18.0.1", "224.0.0.1", "240.0.0.1", "2002:7f00:1::1"]  # gitleaks:allow


@pytest.mark.parametrize("address", NOT_PUBLIC.split() + RESERVED)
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
        "https://cdn.example:99999/f",
        "https://cdn.example/a b",
        "https://169.254.169.254/latest/meta-data/",
        "https://127.1/f",
        "https://2130706433/f",
        "https://[::ffff:7f00:1]/f",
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
        pytest.param(b"[" * 65_536, "B_MANIFEST", id="65,536 bytes of brackets"),
        pytest.param(b"[" * 65_537, "F_SIZE", id="65,537 bytes"),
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
