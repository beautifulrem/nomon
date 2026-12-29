"""Stage 1, fetch: both files of every pair, from the addresses of sources.jsonl, into the cache.

A file of a pair is a stream: every file inside a download, in the order of its path, as <path>\\0<size>\\n<bytes>.
results/pairs.jsonl has had the size and the SHA-256 of both streams since 2026-12-23. This is the form of the
study, older than the tree of spec/formats.py, and it stays, because the pins are over it.

A download is hostile data. Its size and hash are compared before a parser sees it, it is read in memory or in a new
empty folder and never run, and a stream reaches the cache only with the pinned hash.
"""

import bz2
import compression.zstd
import hashlib
import http.client
import io
import json
import lzma
import shutil
import struct
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
PAIRS = HERE / "results/pairs.jsonl"
SOURCES = HERE / "sources.jsonl"
SIDES = ("old", "new")
CHUNK = 1 << 20
SECONDS = 120  # without a byte from the host
BACKOFF = (2, 5, 10, 20, 40, None)  # bounded retry pauses (s) for transient 429/5xx/connection errors
MAX_RETRY_AFTER = 60
NO_FRAGMENT = 0xFFFFFFFF
STORED = 1 << 24  # in the size of a SquashFS block: it is not compressed
SQUASHFS_META_BLOCK = 8192


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def fingerprint(path: Path) -> tuple[int, str]:
    """Size and SHA-256 of a file."""
    found = hashlib.sha256()
    with path.open("rb") as file:
        while piece := file.read(CHUNK):
            found.update(piece)
    return path.stat().st_size, found.hexdigest()


def confined_file(path: Path, root: Path) -> bool:
    """True iff `path` is a regular file strictly inside `root` with no symlink component below `root`."""
    try:
        resolved_root = root.resolve()
        if not resolved_root.is_dir():
            return False
        cur = path
        while True:
            if cur.is_symlink():
                return False
            if cur == root or cur.resolve() == resolved_root:
                break
            parent = cur.parent
            if parent == cur:
                return False
            cur = parent
        return path.is_file() and path.resolve().is_relative_to(resolved_root)
    except OSError:
        return False


# --- From a download to its files ---


class _LimitedStream:
    """File-like wrapper that refuses to read past `budget` total bytes."""

    def __init__(self, inner: io.BytesIO, budget: int):
        self._inner, self._left = inner, budget

    def read(self, size: int = -1) -> bytes:
        want = self._left + 1 if size is None or size < 0 else min(size, self._left + 1)
        piece = self._inner.read(want)
        if len(piece) > self._left:
            raise ValueError("decoded output exceeds pinned limit")
        self._left -= len(piece)
        return piece


def _read_bounded(handle, limit: int) -> bytes:
    """Read at most `limit` bytes from a binary stream, raising before allocating past the budget."""
    out = bytearray()
    while len(out) <= limit:
        piece = handle.read(min(CHUNK, limit - len(out) + 1))
        if not piece:
            return bytes(out)
        out += piece
    raise ValueError("decoded output exceeds pinned limit")


def _decompress_zlib(data: bytes, limit: int, wbits: int = zlib.MAX_WBITS) -> bytes:
    dec = zlib.decompressobj(wbits)
    out = dec.decompress(data, limit + 1)
    if len(out) > limit or dec.unconsumed_tail:
        raise ValueError("decoded output exceeds pinned limit")
    tail = dec.flush(limit - len(out) + 1)
    if len(out) + len(tail) > limit:
        raise ValueError("decoded output exceeds pinned limit")
    return out + tail


def _decompress_lzma(data: bytes, limit: int) -> bytes:
    dec = lzma.LZMADecompressor()
    out = dec.decompress(data, max_length=limit + 1)
    if len(out) > limit or not dec.eof:
        raise ValueError("decoded output exceeds pinned limit")
    return out


def _decompress_bz2(data: bytes, limit: int) -> bytes:
    dec = bz2.BZ2Decompressor()
    out = dec.decompress(data, max_length=limit + 1)
    if len(out) > limit or not dec.eof:
        raise ValueError("decoded output exceeds pinned limit")
    return out


def _decompress_zstd(data: bytes, limit: int) -> bytes:
    dec = compression.zstd.ZstdDecompressor()
    out = dec.decompress(data, max_length=limit + 1)
    if len(out) > limit or not dec.eof:
        raise ValueError("decoded output exceeds pinned limit")
    return out


def _decompress_tar_bytes(data: bytes, raw_budget: int) -> bytes:
    """Bound raw uncompressed tar bytes (including PAX/long-name headers) before tarfile parses them."""
    if data[:2] == b"\x1f\x8b":
        return _decompress_zlib(data, raw_budget, 31)
    if data[:3] == b"BZh":
        return _decompress_bz2(data, raw_budget)
    if data[:6] == b"\xfd7zXZ\x00":
        return _decompress_lzma(data, raw_budget)
    if data[:4] == b"\x28\xb5\x2f\xfd":
        return _decompress_zstd(data, raw_budget)
    if len(data) > raw_budget:
        raise ValueError("decoded output exceeds pinned limit")
    return data


def untar(data: bytes, limit: int) -> dict[str, bytes]:
    # Worst-case real tar overhead across the 199-pair corpus is 2.80x; 4x + 64 KiB bounds PAX/header bombs up front.
    raw_budget = limit * 4 + 65_536
    raw = _decompress_tar_bytes(data, raw_budget)
    out, total = {}, 0
    with tarfile.open(fileobj=_LimitedStream(io.BytesIO(raw), raw_budget), mode="r|") as archive:
        for m in archive:
            if not m.isfile():
                continue
            if m.size < 0 or m.size > limit - total:
                raise ValueError("decoded output exceeds pinned limit")
            handle = archive.extractfile(m)
            if handle is None:
                continue
            body = _read_bounded(handle, limit - total)
            total += len(body)
            # lstrip takes dots too: the study did so in 2026, and the pins are over these names.
            out[m.name.lstrip("./")] = body
    return out


def unzip(data: bytes, limit: int) -> dict[str, bytes]:
    out, total = {}, 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for i in archive.infolist():
            if i.is_dir():
                continue
            if i.file_size < 0 or i.file_size > limit - total:
                raise ValueError("decoded output exceeds pinned limit")
            with archive.open(i) as handle:
                body = _read_bounded(handle, limit - total)
            total += len(body)
            out[i.filename] = body
    return out


def undeb(data: bytes, limit: int) -> dict[str, bytes]:
    """The files of data.tar in a Debian package, which is an `ar` archive."""
    at, parts = 8, {}
    while at + 60 <= len(data):
        name = data[at : at + 16].decode().strip().rstrip("/")
        size = int(data[at + 48 : at + 58])
        if size < 0 or at + 60 + size > len(data):
            raise ValueError("truncated ar member in deb")
        parts[name] = data[at + 60 : at + 60 + size]
        at += 60 + size + (size & 1)
    return untar(next(part for name, part in parts.items() if name.startswith("data.tar")), limit)


class _Blocks:
    """A table of SquashFS metadata blocks, read as one run of bytes from one block on."""

    def __init__(self, image: bytes, unpack: Callable[[bytes, int], bytes], at: int, skip: int = 0):
        self.image, self.unpack, self.at, self.rest = image, unpack, at, b""
        self.read(skip)

    def read(self, count: int) -> bytes:
        while len(self.rest) < count:
            (head,) = struct.unpack_from("<H", self.image, self.at)
            piece = self.image[self.at + 2 : self.at + 2 + (head & 0x7FFF)]
            self.rest += piece if head & 0x8000 else self.unpack(piece, SQUASHFS_META_BLOCK)
            self.at += 2 + len(piece)
        out, self.rest = self.rest[:count], self.rest[count:]
        return out

    def numbers(self, form: str) -> tuple[int, ...]:
        return struct.unpack(form, self.read(struct.calcsize(form)))


def squashfs(image: bytes, limit: int) -> dict[str, bytes]:
    """The regular files of a SquashFS 4 image by path. It reads what OpenWrt writes, and refuses the rest."""
    head = struct.unpack_from("<5I6H8Q", image)
    (magic, _, _, block, _, packer, _, _, _, major, _, root, _, _, _, inodes, folders, fragment_table, _) = head
    if magic != 0x73717368 or major != 4 or packer not in (1, 4) or not (4096 <= block <= (1 << 20)):
        raise ValueError("not a SquashFS 4 image with zlib or xz")
    unpack = _decompress_zlib if packer == 1 else _decompress_lzma
    tails, files, total = {}, {}, 0

    def tail(number: int) -> bytes:
        """A block that holds the ends of several files."""
        if number not in tails:
            (table,) = struct.unpack_from("<Q", image, fragment_table + 8 * (number // 512))
            at, size, _ = _Blocks(image, unpack, table, 16 * (number % 512)).numbers("<QII")
            piece = image[at : at + (size & (STORED - 1))]
            tails[number] = piece if size & STORED else unpack(piece, block)
        return tails[number]

    def body(table: _Blocks, kind: int, remaining: int) -> bytes:
        if kind == 2:
            at, fragment, offset, size = table.numbers("<4I")
        else:
            at, size, _, _, fragment, offset, _ = table.numbers("<3Q4I")
        if size > remaining:
            raise ValueError("decoded output exceeds pinned limit")
        whole = size // block if fragment != NO_FRAGMENT else -(-size // block)
        out = bytearray()
        for packed in table.numbers(f"<{whole}I"):
            piece = image[at : at + (packed & (STORED - 1))]
            at += len(piece)
            want = min(block, size - len(out))
            # A block of size nothing is a hole: zeros.
            out += unpack(piece, want) if piece and not packed & STORED else piece or bytes(want)
        if fragment != NO_FRAGMENT:
            out += tail(fragment)[offset : offset + size - len(out)]
        if len(out) != size:
            raise ValueError("a file of the image has another size than its entry")
        return bytes(out)

    def walk(path: str, place: int) -> None:
        nonlocal total
        table = _Blocks(image, unpack, inodes + (place >> 16), place & 0xFFFF)
        kind = table.numbers("<4H2I")[0]
        if kind in (2, 9):
            data = body(table, kind, limit - total)
            total += len(data)
            files[path] = data
        if kind not in (1, 8):
            return
        if kind == 1:
            at, _, size, offset, _ = table.numbers("<2I2HI")
        else:
            _, size, at, _, _, offset, _ = table.numbers("<4I2HI")
        names, left = _Blocks(image, unpack, folders + at, offset), size - 3
        while left > 0:
            count, start, _ = names.numbers("<3I")
            left -= 12
            for _ in range(count + 1):
                offset, _, kind, length = names.numbers("<HhHH")
                name = names.read(length + 1).decode()
                left -= 9 + length
                if kind in (1, 2):  # a folder or a regular file; links and devices are not part of a stream
                    walk(f"{path}/{name}", start << 16 | offset)

    walk("", root)
    return files


def firmware(data: bytes, limit: int) -> dict[str, bytes]:
    """An OpenWrt image: the files of its root file system, and all that stands before it as one more file."""
    if data[:2] == b"\x1f\x8b":
        # OpenWrt images can include trailing zero padding beyond the rootfs; bound decoded image at 4x stream limit.
        data = _decompress_zlib(data, limit * 4, 31)
    at = -1
    while (at := data.find(b"hsqs", at + 1)) >= 0:
        if at > limit:
            raise ValueError("decoded output exceeds pinned limit")
        try:
            return squashfs(data[at:], limit - at) | {"__kernel_and_header__": data[:at]}
        except ValueError, IndexError, struct.error, lzma.LZMAError, zlib.error:
            continue  # these four letters also occur inside a kernel
    raise ValueError("no SquashFS in the image")


def netcdf(data: bytes, limit: int) -> dict[str, bytes]:
    """Every array of a NetCDF file as the bytes that are stored, before scale and mask."""
    import netCDF4  # only this kind of data needs the two, and the tests run without them
    import numpy

    with netCDF4.Dataset("memory", memory=data) as file:
        file.set_auto_maskandscale(False)
        arrays = {name: v for name, v in file.variables.items() if v.size > 1 and v.dtype is not str}
        total = 0
        for v in arrays.values():
            need = int(v.size) * int(v.dtype.itemsize)
            if need < 0 or need > limit - total:
                raise ValueError("decoded output exceeds pinned limit")
            total += need
        return {name: numpy.ascontiguousarray(v[:]).tobytes() for name, v in arrays.items()}


def together(parts: list[bytes], limit: int) -> dict[str, bytes]:
    """The layers of a container image, each over the one before."""
    files, budget = {}, limit * 4
    for part in parts:
        layer = untar(part, min(limit, budget))
        budget -= sum(len(body) for body in layer.values())
        files |= layer
    if sum(len(body) for body in files.values()) > limit:
        raise ValueError("decoded output exceeds pinned limit")
    return files


FORMS: dict[str, Callable[[list[bytes], int], dict[str, bytes]]] = {
    "deb": lambda parts, limit: undeb(parts[0], limit),
    "zip": lambda parts, limit: unzip(parts[0], limit),
    "tar": lambda parts, limit: untar(parts[0], limit),
    "tree": lambda parts, limit: {name.split("/", 1)[-1]: body for name, body in untar(parts[0], limit).items()},
    "gzip": lambda parts, limit: {"bin": _decompress_zlib(parts[0], limit, 31)},
    "bzip2": lambda parts, limit: {"bin": _decompress_bz2(parts[0], limit)},
    "file": lambda parts, limit: {"bin": parts[0]} if len(parts[0]) <= limit else _too_big(),
    "layers": together,
    "firmware": lambda parts, limit: firmware(parts[0], limit),
    "netcdf": lambda parts, limit: netcdf(parts[0], limit),
}


def _too_big() -> dict[str, bytes]:
    raise ValueError("decoded output exceeds pinned limit")


def stream(side: dict, parts: list[bytes], limit: int) -> Iterator[bytes]:
    """The pieces of one file of a pair. `raw` is the download itself; every other form is taken apart."""
    if side["form"] == "raw":
        if sum(len(p) for p in parts) > limit:
            raise ValueError("decoded output exceeds pinned limit")
        yield from parts
        return
    files = {}
    for name, body in FORMS[side["form"]](parts, limit).items():
        for version in side.get("strip", []):  # so that paths of both sides line up
            name = name.replace(version, "VER")
        files[name] = body
    for name in sorted(files):
        yield name.encode("utf-8", "replace") + b"\0" + str(len(files[name])).encode() + b"\n"
        yield files[name]


def files(stream: bytes) -> Iterator[tuple[str, bytes]]:
    """Name and bytes of every file in a stream."""
    at = 0
    while at < len(stream):
        zero = stream.index(b"\0", at)
        end = stream.index(b"\n", zero)
        size = int(stream[zero + 1 : end])
        yield stream[at:zero].decode("utf-8", "replace"), stream[end + 1 : end + 1 + size]
        at = end + 1 + size


def tree(stream: bytes, folder: Path) -> None:
    """Write the files of a stream as a folder tree, which is what our engines read.

    Every name is made harmless first. Names that differ only in the case of letters fall together: the volume of
    2026-12-23 took no notice of case, and the sizes are of what it then held. Here the rule is in the code, so a
    volume that does notice case holds the same tree: the name that came first, with the bytes that came last.
    """
    first = {}
    for name, body in files(stream):
        parts = [
            "".join(c if c.isalnum() or c in "._-+" else "_" for c in part) or "_"
            for part in name.split("/")
            if part not in ("", ".", "..")
        ]
        path = ""
        for part in parts or ["_"]:
            path = first.setdefault(f"{path}/{part}".casefold(), f"{path}/{part}")
        target = folder / path[1:]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)


# --- From an address to a download ---


class _SameHost(urllib.request.HTTPRedirectHandler):
    """A token stays with the host that it was made for: storage behind a redirect refuses a request that has one."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new and urlsplit(newurl).hostname != urlsplit(req.full_url).hostname:
            new.headers.pop("Authorization", None)
        return new


OPENER = urllib.request.build_opener(_SameHost)


def _retry_delay(err: urllib.error.HTTPError, default: int) -> int:
    if err.headers and (raw := err.headers.get("Retry-After")):
        try:
            return max(1, min(int(raw.strip()), MAX_RETRY_AFTER))
        except ValueError:
            pass
    return default


def ask(url: str, headers: dict[str, str], most: int) -> tuple[int, bytes]:
    """Status and at most `most` bytes of a reply. Transient 429/5xx/connection errors retry with bounded backoff."""
    for pause in BACKOFF:
        try:
            with OPENER.open(urllib.request.Request(url, headers=headers), timeout=SECONDS) as reply:
                return reply.status, reply.read(most)
        except urllib.error.HTTPError as e:
            if (e.code != 429 and e.code < 500) or pause is None:
                raise
            delay = _retry_delay(e, pause)
        except OSError, http.client.HTTPException:  # also a reply that breaks off in the middle
            if pause is None:
                raise
            delay = pause
        time.sleep(delay)
    raise AssertionError("not reached")


def download(part: dict, token: str | None) -> bytes:
    """One part of a file, refused unless it has the pinned size and, where one is pinned, the pinned hash."""
    headers = {"User-Agent": "nomon-domain-study"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if "first" in part:
        headers["Range"] = f"bytes={part['first']}-{part['first'] + part['bytes'] - 1}"
    status, data = ask(part["url"], headers, part["bytes"] + 1)
    if status != (206 if "first" in part else 200):
        raise ValueError(f"status {status}")
    if len(data) != part["bytes"] or part.get("sha256", "") not in ("", hashlib.sha256(data).hexdigest()):
        raise ValueError(f"{len(data)} bytes with SHA-256 {hashlib.sha256(data).hexdigest()}")
    return data


def fetch(side: dict, target: Path, size: int, sha256: str) -> None:
    """Write one file of a pair, or raise ValueError or OSError and leave nothing."""
    token = None
    if "token" in side:  # a registry of containers gives everybody a token for an hour
        token = json.loads(ask(side["token"], {}, 1 << 16)[1])["token"]
    found = hashlib.sha256()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        fresh = Path(folder, target.name)
        written = 0
        with fresh.open("wb") as file:
            for piece in stream(side, [download(part, token) for part in side["parts"]], size):
                written += len(piece)
                if written > size:
                    raise ValueError("decoded output exceeds pinned limit")
                found.update(piece)
                file.write(piece)
        if (fresh.stat().st_size, found.hexdigest()) != (size, sha256):
            raise ValueError(f"the stream has {fresh.stat().st_size} bytes with SHA-256 {found.hexdigest()}")
        shutil.move(fresh, target)


def bring(target: Path, source: dict, name: str, pin: tuple[int, str], check: bool, data_root: Path) -> tuple[str, str]:
    """One file of the cache: `right`, `fetched`, or `missing` with the reason."""
    if target.exists() or target.is_symlink():
        if not confined_file(target, data_root):
            return "missing", "cached file is a symlink or outside the authorized data root"
        if fingerprint(target) == pin:
            return "right", ""
    if check:
        return "missing", "not in the cache with this hash"
    if name not in source:
        return "missing", "no address: " + source.get("gone", "none is pinned")
    try:
        fetch(source[name], target, *pin)
    except (ValueError, KeyError, OSError, http.client.HTTPException, tarfile.TarError, zipfile.BadZipFile) as e:
        return "missing", f"{source[name]['parts'][0]['url']}: {e}"[:300]
    return "fetched", ""


def run(cache: Path, wanted: set[tuple[str, str]] | None, check: bool, *, data_dir: Path | None = None) -> bool:
    """Bring the cache to the pins and say what is missing. With `check` nothing is fetched."""
    all_pairs = lines(PAIRS)
    if wanted is not None:
        if not wanted:
            print("fetch: empty pair selection", file=sys.stderr)
            return False
        known = {(p["domain"], p["family"]) for p in all_pairs}
        if unknown := sorted(f"{k}/{f}" for k, f in wanted - known):
            print("fetch: unknown pairs: " + ", ".join(unknown), file=sys.stderr)
            return False
    data_root = data_dir.resolve() if data_dir is not None else cache / "data"
    if not check and data_dir is not None and data_root != (cache / "data").resolve():
        print("fetch: --data-dir is read-only; pass --check or omit --data-dir to fetch into cache", file=sys.stderr)
        return False
    sources = {(s["kind"], s["family"]): s for s in lines(SOURCES)}
    counts = dict.fromkeys(("right", "fetched", "missing"), 0)
    for pair in all_pairs:
        key = pair["domain"], pair["family"]
        if wanted is not None and key not in wanted:
            continue
        for name in SIDES:
            target = data_root / key[0] / f"{key[1]}.{name}"
            pin = pair[f"{name}_bytes"], pair[f"{name}_sha256"]
            state, reason = bring(target, sources.get(key, {}), name, pin, check, data_root)
            counts[state] += 1
            print(f"{state:8} {key[0]}/{key[1]}.{name}" + (f" sha256={pin[1]} {reason}" if reason else ""), flush=True)
    print("fetch:", ", ".join(f"{n} {state}" for state, n in counts.items()))
    return not counts["missing"]
