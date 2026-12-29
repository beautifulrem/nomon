"""Turns one downloaded package into its tree stream. docs/formats.md, section 4, has every rule that is applied here.

    python -m nomon.tree <network> <deb|wheel|apk|tar|file> <package> <output> <limit> [<path of the single file>]

prints one line of JSON: the code, bytes and hash of the stream, and the number of links left out. The exit status is 0
for a stream and for a refusal. Anything else is a failure of the host, and then there is no such line.

The package is hostile. No name in it becomes a name on our disk, and every loop uses up either input or one of the
bounds: the limit of the caller, or a constant of rules.toml for the network. The hash of this file stands in every
task, so what decides a byte is here or in spec/. That is why the archives are read by our own code: what the readers
of the standard library forgive changes from one patch release to the next. Only the four decoders come from there, and
their output for valid data is fixed by the formats.
"""

import bz2
import hashlib
import lzma
import os
import struct
import sys
import tempfile
import zlib
from collections.abc import Callable, Iterator
from compression import zstd
from functools import partial
from itertools import chain, pairwise
from operator import itemgetter
from pathlib import Path
from typing import BinaryIO

from spec.codes import Refused
from spec.formats import encode, tree_head
from spec.params import load

# Bytes read or decoded at once. A decoder copies what is left of its piece when a stream ends, so with a small piece a
# file of many tiny streams costs little.
CHUNK = 1 << 16
BLOCK = 512  # of a tar. Also what each member of a .deb and each compressed stream counts


def bad(why: str) -> Refused:
    return Refused("T_FORMAT", why)


# --- What is found in a package --------------------------------------------------------------------------------------


class Tree:
    """The files of one package, and what the bounds still allow."""

    def __init__(self, limit: int, p: dict[str, int], spool: BinaryIO):
        self.room, self.overhead, self.p, self.spool = limit, p["max_package_overhead_bytes"], p, spool
        self.files: list[tuple[bytes, int, Callable[[], Iterator[bytes]]]] = []
        self.others: list[tuple[bytes, bool]] = []  # folders and links, with "is a link"

    def spend(self, count: int) -> None:
        """Counts bytes that are not content, so that no archive can keep us busy with nothing."""
        self.overhead -= count
        if self.overhead < 0:
            raise bad("too much besides the content")

    def file(self, name: bytes, size: int, content: Callable[[], Iterator[bytes]]) -> None:
        path, head = _path(name, size)
        self.room -= len(head) + size
        if self.room < 0:
            raise Refused("T_SIZE", "the tree is over the limit")
        self.files.append((path, size, content))

    def link(self, name: bytes) -> None:
        self.others.append((_path(name)[0], True))

    def folder(self, name: bytes) -> None:
        name = name.removesuffix(b"/")
        if name != b".":  # the root
            self.others.append((_path(name)[0], False))

    def write(self, output: Path) -> dict:
        self._check()
        count, digest = 0, hashlib.sha256()
        with output.open("wb") as out:
            for path, size, content in sorted(self.files, key=itemgetter(0)):
                for piece in chain([tree_head(path.decode(), size)], content()):
                    out.write(piece)
                    digest.update(piece)
                    count += len(piece)
        links = sum(link for _, link in self.others)
        return {"bytes": count, "code": "ok", "links_left_out": links, "sha256": digest.hexdigest()}

    def _check(self) -> None:
        """No path stands for two things, and nothing lies under a file or a link. Only a folder may be named again."""
        # With a slash behind each path, everything under a path follows directly after it.
        entries = sorted(
            [(path + b"/", True) for path, *_ in self.files] + [(p + b"/", link) for p, link in self.others]
        )
        for (one, solid), (two, also) in pairwise(entries):
            if two.startswith(one) and (solid or (also and one == two)):
                raise bad(f"two entries for {one[:80]!r}")


def _path(name: bytes, size: int = 0) -> tuple[bytes, bytes]:
    """The path of an entry as the stream has it, and what stands before its content there."""
    path = name.removeprefix(b"./")
    try:
        return path, tree_head(path.decode(), size)
    except UnicodeDecodeError:
        raise bad("a path is not UTF-8") from None


# --- Reading ---------------------------------------------------------------------------------------------------------


def part(file: BinaryIO, start: int, size: int) -> Iterator[bytes]:
    """`size` bytes of a file from `start` on. It seeks before each piece, so several parts can be read in turns."""
    while size:
        file.seek(start)
        piece = file.read(min(size, CHUNK))
        if not piece:
            raise bad("the file ends too early")
        start += len(piece)
        size -= len(piece)
        yield piece


def whole(file: BinaryIO, start: int, size: int) -> bytes:
    return b"".join(part(file, start, size))


class Inflate:
    """zlib behind the interface that the other three decoders share."""

    def __init__(self, wbits: int):
        self._zlib = zlib.decompressobj(wbits)
        self.eof, self.needs_input, self.unused_data = False, True, b""

    def decompress(self, data: bytes, most: int) -> bytes:
        out = self._zlib.decompress(self._zlib.unconsumed_tail + data, most)
        self.eof, self.needs_input, self.unused_data = self._zlib.eof, len(out) < most, self._zlib.unused_data
        return out


# How a stream begins, and its decoder for a largest window of 2**log bytes, given the first bytes of the stream. gz and
# bz2 have small ones by their formats. zstd has frames to skip, and some builds also read its formats of before 2016.
GZ, XZ, BZ2 = b"\x1f\x8b", b"\xfd7zXZ\0", b"BZh"
ZST = (b"\x28\xb5\x2f\xfd", *(bytes([first]) + b"\x2a\x4d\x18" for first in range(0x50, 0x60)))
HEAD = 17  # the longest beginning that is read here: of a frame of zstd, up to the size of its content


def window(frame: bytes) -> int:
    """The window that a frame of zstd asks for, as RFC 8878 works it out under Window_Descriptor. A header that is
    cut off counts as filled up with zeros, and the decoder then finds the end."""
    descriptor = int.from_bytes(frame[4:5])
    if not descriptor & 0x20:  # several segments: a byte says 2**(10 + e) * (1 + m / 8)
        byte = int.from_bytes(frame[5:6])
        return (8 + (byte & 7)) << (7 + (byte >> 3))
    # One segment: the content, whose size stands behind the number of a dictionary.
    at, wide = 5 + (0, 1, 2, 4)[descriptor & 3], descriptor >> 6
    return int.from_bytes(frame[at : at + (1, 2, 4, 8)[wide]], "little") + 256 * (wide == 1)


def zstd_decoder(log: int, head: bytes) -> zstd.ZstdDecompressor:
    """libzstd compares the window with its bound only when it decodes in steps. A frame that states the size of its
    content is decoded at once if all of it and room for the content are there, so the answer would depend on how
    the file is cut into pieces. The window is therefore read here. A frame to skip has none."""
    if head.startswith(ZST[0]) and window(head) > 1 << log:
        raise bad(f"a window of {window(head)} bytes")
    # The bound of the decoder stays, so that no reading of ours decides how much memory it takes.
    return zstd.ZstdDecompressor(options={zstd.DecompressionParameter.window_log_max: log})


DECODERS: dict[bytes, tuple[bytes | tuple[bytes, ...], Callable]] = {
    b".gz": (GZ, lambda log, head: Inflate(31)),
    # A dictionary has 2**n or 3 * 2**(n - 1) bytes, and the tables of the decoder come on top of it. So 2**log is
    # the largest one under this bound, as long as the tables stay under half of it.
    b".xz": (XZ, lambda log, head: lzma.LZMADecompressor(lzma.FORMAT_XZ, 3 << log - 1)),
    b".bz2": (BZ2, lambda log, head: bz2.BZ2Decompressor()),
    b".zst": (ZST, zstd_decoder),
}
# An .xz may name a kind of checksum that is not defined yet. Python's decoder skips it silently.
XZ_CHECKS = (lzma.CHECK_NONE, lzma.CHECK_CRC32, lzma.CHECK_CRC64, lzma.CHECK_SHA256)


def unpacked(
    chunks: Iterator[bytes], start: bytes | tuple[bytes, ...], new: Callable, tree: Tree, *, single: bool
) -> Iterator[bytes]:
    """The content of compressed data. Streams in a row count as one, as all tools read them, unless `single` is set."""
    data = _at_least(HEAD, b"", chunks)
    while True:
        if not data.startswith(start):
            raise bad("other data than this packing has")
        tree.spend(BLOCK)
        decoder = new(tree.p["max_window_log"], data)
        yield from _decoded(decoder, data, chunks)
        if getattr(decoder, "check", lzma.CHECK_NONE) not in XZ_CHECKS:
            raise bad("an unknown kind of checksum")
        data = _at_least(HEAD, decoder.unused_data, chunks)
        if not data:
            return
        if single:
            raise bad("something follows the compressed data")


def _at_least(size: int, data: bytes, chunks: Iterator[bytes]) -> bytes:
    while len(data) < size and (more := next(chunks, b"")):
        data += more
    return data


def _decoded(decoder, data: bytes, chunks: Iterator[bytes]) -> Iterator[bytes]:
    """The content of one stream that begins with `data`."""
    while not decoder.eof:
        if decoder.needs_input and not (data := data or next(chunks, b"")):
            raise bad("compressed data end too early")
        try:
            piece, data = decoder.decompress(data, CHUNK), b""
        except (zlib.error, lzma.LZMAError, zstd.ZstdError, OSError) as error:  # bz2 has no error of its own
            raise bad(f"compressed data: {error}") from None
        if piece:
            yield piece


class Stream:
    """Takes chunks in the steps of an archive."""

    def __init__(self, chunks: Iterator[bytes], tree: Tree):
        self._chunks, self.tree = chunks, tree
        self._chunk, self._at = b"", 0

    def ended(self) -> bool:
        if self._at == len(self._chunk):
            self._chunk, self._at = next(self._chunks, b""), 0
        return not self._chunk

    def content(self, size: int) -> Iterator[bytes]:
        while size:
            if self.ended():
                raise bad("the archive ends too early")
            piece = self._chunk[self._at : self._at + size]
            self._at += len(piece)
            size -= len(piece)
            yield piece

    def read(self, size: int) -> bytes:
        """Bytes that are not content."""
        self.tree.spend(size)
        return b"".join(self.content(size))

    def zeros(self) -> None:
        while not self.ended():
            if self.read(min(CHUNK, len(self._chunk) - self._at)).strip(b"\0"):
                raise bad("something follows the end of the archive")


def number(text: bytes, base: int = 10) -> int:
    if not 0 < len(text) <= 20 or text.strip(b"0123456789"[:base]):
        raise bad(f"no number: {text[:20]!r}")
    return int(text, base)


# --- tar -------------------------------------------------------------------------------------------------------------

POSIX, GNU, V7 = "POSIX", "GNU", "V7"
KINDS = {b"ustar\x0000": POSIX, b"ustar\0\0\0": POSIX, b"ustar  \0": GNU, bytes(8): V7}
# Which extension headers may stand before one entry, in this order: long name, long link, pax.
BEFORE = (b"L", b"K", b"LK", b"KL", b"x")
SPARSE = (b"GNU.sparse.", b"SCHILY.realsize")


def _layer_name(name: bytes) -> None:
    if any(component.startswith(b".wh.") for component in name.split(b"/")):
        raise bad("an OCI layer contains a whiteout")


def tar(chunks: Iterator[bytes], tree: Tree, *, layer: bool = False) -> None:
    """Every form that readers of tar understand differently is refused. The content of each file goes to the spool."""
    stream = Stream(chunks, tree)
    if stream.ended():
        raise bad("an archive of zero bytes")
    for name, kind, size in _entries(stream):
        if layer:
            _layer_name(name)
        if kind in b"0\0":
            tree.file(name, size, partial(part, tree.spool, tree.spool.tell(), size))
            for piece in stream.content(size):
                tree.spool.write(piece)
            stream.read(-size % BLOCK)
        elif size:
            raise bad("a size without content")
        elif kind == b"5":
            tree.folder(name)
        elif kind in b"12346":  # links, devices, pipes
            tree.link(name)
        else:
            raise bad(f"an entry of type {kind!r}")
    stream.zeros()


def _entries(stream: Stream) -> Iterator[tuple[bytes, bytes, int]]:
    """Name, type and size of each entry, after what the extension headers before it say."""
    seen, said, family = b"", {}, None
    while not stream.ended() and any(block := stream.read(BLOCK)):
        name, kind, size, magic = _header(block)
        if magic != (family := family or magic):
            raise bad("headers of two kinds")
        if kind in b"LKxg":
            seen, said = _extend(kind, _extension(stream, size), seen, said)
            continue
        if number(said.get(b"size", b"%d" % size)) != size:
            raise bad("two sizes for one entry")
        yield said.get(b"path", name), kind, size
        seen, said = b"", {}
    if seen:
        raise bad("an extension header without an entry")


def _header(block: bytes) -> tuple[bytes, bytes, int, str]:
    """Name, type, size and kind of a header."""
    checksum = block[148:156]
    if _octal(checksum) != sum(block) - sum(checksum) + len(checksum) * ord(" "):
        raise bad("a header with a wrong checksum")
    if block[257:265] not in KINDS:
        raise bad("an unknown kind of header")
    kind = KINDS[block[257:265]]
    size = _octal(block[124:136])
    if block[135] not in b" \0":
        raise bad("a size without an end, of which some read only 11 digits")
    # Zero bytes only fill up. One in the middle stays, and the path is refused.
    name, prefix = block[:100].rstrip(b"\0"), block[345:500].rstrip(b"\0")
    if prefix:
        # Others keep times here: GNU tar in incremental archives, star behind a shorter prefix.
        if kind != POSIX or block[508:] == b"tar\0":
            raise bad("a prefix that is not one for every reader")
        name = prefix + b"/" + name
    return name, block[156:157], size, kind


def _octal(field: bytes) -> int:
    return number(field.lstrip(b" ").rstrip(b" \0"), 8)


def _extension(stream: Stream, size: int) -> bytes:
    if size > stream.tree.p["max_tar_extension_bytes"]:
        raise bad(f"an extension header over {stream.tree.p['max_tar_extension_bytes']} bytes")
    data = stream.read(size)
    if stream.read(-size % BLOCK).strip(b"\0"):
        raise bad("something in the padding of an extension header")
    return data


def _extend(kind: bytes, data: bytes, seen: bytes, said: dict[bytes, bytes]) -> tuple[bytes, dict[bytes, bytes]]:
    """What the extension headers so far say about the entry after them."""
    if kind == b"g":
        if seen or any(key in (b"path", b"linkpath", b"size") for key in _pax(data)):
            raise bad("a global header that changes entries")
        return seen, said
    seen += kind
    if seen not in BEFORE:
        raise bad("extension headers that do not go together")
    if kind == b"x":
        return seen, _pax(data)
    if kind == b"L":
        return seen, said | {b"path": data.rstrip(b"\0")}
    return seen, said


def _pax(data: bytes) -> dict[bytes, bytes]:
    """Records of the form "<length> <key>=<value>\\n", where the length counts the whole record."""
    records, at = {}, 0
    while at < len(data):
        space = data.find(b" ", at, at + 8)
        end = at + number(data[at : max(at, space)])
        key, equals, value = data[space + 1 : end - 1].partition(b"=")
        if not (space < end <= len(data) and data[end - 1 : end] == b"\n" and equals and key) or b"\0" in key:
            raise bad("a pax record that cannot be read")
        if key in records or key.startswith(SPARSE):
            raise bad(f"a pax record with the key {key[:40]!r}")
        records[key] = value
        at = end
    return records


# --- Kinds of packages -----------------------------------------------------------------------------------------------

MEMBERS = [b"debian-binary", b"control.tar", b"data.tar"]
VERSION = len(b"2.123456789\n")  # the longest first line of debian-binary that is read


def release(file: BinaryIO, size: int, tree: Tree, *, layer: bool = False) -> None:
    """A tar, compressed or not. The first bytes say which."""
    file.seek(0)
    first = file.read(len(XZ))
    packing = next((packing for packing, (start, _) in DECODERS.items() if first.startswith(start)), b"")
    if layer and first.startswith((XZ, BZ2)):
        raise bad("an OCI layer uses unsupported compression")
    chunks = part(file, 0, size)
    tar(unpacked(chunks, *DECODERS[packing], tree, single=False) if packing else chunks, tree, layer=layer)


def deb(file: BinaryIO, size: int, tree: Tree) -> None:
    """The member data.tar of a Debian package. deb(5) fixes the first three, and names that begin with _ do not count
    behind the first."""
    members = [m for at, m in enumerate(_members(file, size, tree)) if not (at and m[0].startswith(b"_"))]
    known = [_known(name) for name, *_ in members]
    if known[:3] != MEMBERS or set(MEMBERS) & set(known[3:]):
        raise bad("members in another order than deb(5) says")
    # dpkg wants a line break behind the number. It stops at a minor version above 2**31, so nine digits are read.
    version, line, _ = whole(file, members[0][1], min(members[0][2], VERSION)).partition(b"\n")
    if not (line and version[:2] == b"2." and version[2:].isdigit()):
        raise bad("an unknown version of the format")
    name, start, length = members[2]
    packing, chunks = name.removeprefix(MEMBERS[2]), part(file, start, length)
    if packing and packing not in DECODERS:
        raise bad("an unknown packing")
    tar(unpacked(chunks, *DECODERS[packing], tree, single=True) if packing else chunks, tree)


def _known(name: bytes) -> bytes:
    """Which of the three members a name stands for. The first name is whole. The other two go on with how the member
    is packed."""
    return name if name == MEMBERS[0] else next((stem for stem in MEMBERS[1:] if name.startswith(stem)), b"")


def _members(file: BinaryIO, size: int, tree: Tree) -> Iterator[tuple[bytes, int, int]]:
    """Name, start and length of each member of an ar archive."""
    if whole(file, 0, 8) != b"!<arch>\n":
        raise bad("no ar archive")
    at = 8
    while at < size:
        tree.spend(BLOCK)
        header = whole(file, at, 60)
        start, length = at + 60, number(header[48:58].rstrip(b" "))
        if header[58:] != b"`\n" or start + length > size:
            raise bad("a damaged member")
        yield header[:16].rstrip(b" ").removesuffix(b"/"), start, length
        at = start + length + length % 2


# --- ZIP -------------------------------------------------------------------------------------------------------------

# The fields of a ZIP that decide something; x skips versions, times and the attributes of the content.
END = struct.Struct("<4s4H2LH")
LISTED = struct.Struct("<4s4x2H4x3L4H2x2L")
LOCAL = struct.Struct("<4s2x2H4x3L2H")
# Flags that do not change how an entry is read: level of compression, numbers behind the content, name in UTF-8.
# A name is taken as UTF-8 with or without that last flag, as Android does: some tools for apps never set it.
HARMLESS, BEHIND = 0x80E, 0x8
# Extra fields that some readers follow and others do not: the sizes of ZIP64, and another name.
ZIP64, UP = b"\1\0", b"up"
# What an entry is: in the mode of Unix, whose four highest bits are those of the attributes, and for MS-DOS.
FILE, FOLDER, FOLDER_OF_DOS = 0o10, 0o04, 0x10


def archive(file: BinaryIO, size: int, tree: Tree) -> None:
    """The entries in the directory of a ZIP. They must not overlap. Bytes that belong to none are not read."""
    at = size - END.size
    if at < 0:
        raise bad("no end record: the file is too short")
    magic, disk, first, here, count, length, start, comment = END.unpack(whole(file, at, END.size))
    if magic != b"PK\5\6" or disk or first or here != count or comment or start + length != at:
        raise bad("no end record that follows directly on the directory and ends the file")
    stream = Stream(part(file, start, length), tree)
    places = [_listed(file, stream, tree) for _ in range(count)]
    if not stream.ended():
        raise bad("a directory longer than its entries")
    if any(one[1] > two[0] for one, two in pairwise(sorted([*places, (start, size)]))):
        raise bad("entries that overlap")


def _listed(file: BinaryIO, stream: Stream, tree: Tree) -> tuple[int, int]:
    """Takes one entry of the directory. Returns where its local header begins and where the entry ends."""
    fields = LISTED.unpack(stream.read(LISTED.size))
    magic, flags, method, crc, packed, size, names, extras, notes, disk, attributes, offset = fields
    name, extra, _ = stream.read(names), stream.read(extras), stream.read(notes)
    if magic != b"PK\1\2" or flags & ~HARMLESS or method not in (0, 8) or disk:
        raise bad(f"an entry that cannot be read: {name[:80]!r}, flags {flags}, method {method}")
    folder = _is_folder(name, attributes)
    _extras(extra)
    start = _content_start(file, offset, [flags, method, crc, packed, size], name, tree)
    end = start + packed + (_behind(file, start + packed, fields[3:6], tree) if flags & BEHIND else 0)
    if not folder:
        tree.file(name, size, partial(_content, file, start, packed, bool(method), size, crc, tree))
    elif size:
        raise bad("a folder with content")
    else:
        tree.folder(name)
    return offset, end


def _is_folder(name: bytes, attributes: int) -> bool:
    """A name with a slash at its end is a folder. Some readers ask the attributes instead, so these must agree."""
    folder = name.endswith(b"/")
    if attributes >> 28 not in (0, FOLDER if folder else FILE) or (attributes & FOLDER_OF_DOS and not folder):
        raise bad(f"an entry that is not a file or a folder for every reader: {name[:80]!r}")
    return folder


def _extras(extra: bytes, sizes: bytes | None = None) -> None:
    """Fields of two bytes for the kind, two for the length, and the data. Up to three bytes may be left over.

    Some tools write the sizes of ZIP64 into every local header. There they may only say again what `sizes` holds.
    """
    at = 0
    while at + 4 <= len(extra):
        kind, length = struct.unpack_from("<2sH", extra, at)
        at += 4 + length
        if at > len(extra) or kind == UP or (kind == ZIP64 and extra[at - length : at] != sizes):
            raise bad("an extra field with a second name or size, or one that is cut off")


def _content_start(file: BinaryIO, offset: int, listed: list[int], name: bytes, tree: Tree) -> int:
    """The local header must say the same as the directory, because some readers believe the one and some the other."""
    magic, *local, names, extras = LOCAL.unpack(whole(file, offset, LOCAL.size))
    if local[0] & BEHIND and not any(local[2:]):  # the numbers stand only behind the content
        local[2:] = listed[2:]
    start = offset + LOCAL.size
    tree.spend(LOCAL.size + len(name) + extras)
    if magic != b"PK\3\4" or local != listed or names != len(name) or whole(file, start, names) != name:
        raise bad(f"a local header that says something else than the directory about {name[:80]!r}")
    _extras(whole(file, start + names, extras), struct.pack("<2Q", listed[4], listed[3]))
    return start + names + extras


def _behind(file: BinaryIO, at: int, numbers: tuple[int, ...], tree: Tree) -> int:
    """How many bytes the checksum and the sizes take behind the content. A signature may stand before them."""
    stated = struct.pack("<3L", *numbers)
    tree.spend(4 + len(stated))
    found = whole(file, at, 4 + len(stated))
    for form in (b"PK\7\x08" + stated, stated):
        if found.startswith(form):
            return len(form)
    raise bad("numbers behind the content that are not those of the directory")


def _content(
    file: BinaryIO, start: int, packed: int, deflated: bool, size: int, crc: int, tree: Tree
) -> Iterator[bytes]:
    chunks, left, check = part(file, start, packed), size, 0
    if deflated:
        chunks = unpacked(chunks, b"", lambda log, head: Inflate(-15), tree, single=True)
    for piece in chunks:
        left, check = left - len(piece), zlib.crc32(piece, check)
        if left < 0:
            break
        yield piece
    if left or check != crc:
        raise bad("other content than the directory states")


# --- The program -----------------------------------------------------------------------------------------------------


def unpack(kind: str, package: Path, output: Path, limit: int, p: dict[str, int], path: str = "") -> dict:
    """Writes the stream and returns what the task record needs. Raises Refused, and then leaves no output.

    `limit` is the most bytes that the stream may have, and `p` the constants of rules.toml for the network.
    """
    readers = {"deb": deb, "wheel": archive, "apk": archive, "tar": release, "layer": partial(release, layer=True)}
    if output.exists() and output.samefile(package):
        raise ValueError("the stream would be written over the package")
    try:
        with package.open("rb") as file, tempfile.TemporaryFile(dir=output.parent) as spool:
            tree, size = Tree(limit, p, spool), file.seek(0, os.SEEK_END)
            if kind == "file":
                # Half a character, as JSON can carry one, stays in the bytes, so that the path is refused as one.
                tree.file(path.encode(errors="surrogatepass"), size, partial(part, file, 0, size))
            else:
                readers[kind](file, size, tree)
            return tree.write(output)
    except BaseException:
        output.unlink(missing_ok=True)
        raise


def main(network: str, kind: str, package: str, output: str, limit: str, path: str = "") -> None:
    try:
        answer = unpack(kind, Path(package), Path(output), int(limit), load(network), path)
    except Refused as refused:
        print(refused, file=sys.stderr)
        answer = {"bytes": None, "code": refused.code, "links_left_out": None, "sha256": None}
    print(encode(answer).decode())


if __name__ == "__main__":
    main(*sys.argv[1:])
