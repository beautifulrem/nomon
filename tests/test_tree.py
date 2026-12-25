"""nomon/tree.py: one package in, one tree stream or one reason code out. The archives are built here, byte by byte."""

import ast
import bz2
import gzip
import io
import json
import lzma
import struct
import subprocess
import sys
import zipfile
import zlib
from compression import zstd
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from nomon import tree
from spec import formats
from spec.codes import Refused
from spec.params import load

MIB = 1 << 20
RULES = load("testnet")
ROOT = Path(__file__).parents[1]


class Unpacker:
    """Unpacks bytes in a folder of its own, and looks at what is left there."""

    def __init__(self, folder: Path):
        self.folder = folder

    def __call__(
        self, kind: str, package: bytes, limit: int = 64 * MIB, p: dict = RULES, **options
    ) -> tuple[bytes, int]:
        """The stream and the number of links left out."""
        (self.folder / "package").write_bytes(package)
        answer = tree.unpack(kind, self.folder / "package", self.folder / "out", limit, p, **options)
        assert sorted(path.name for path in self.folder.iterdir()) == ["out", "package"]
        stream = (self.folder / "out").read_bytes()
        assert (answer["bytes"], answer["sha256"]) == (len(stream), sha256(stream).hexdigest())
        return stream, answer["links_left_out"]

    def refused(self, code: str, kind: str, package: bytes, why: str = "", **options) -> None:
        with pytest.raises(Refused) as caught:
            self(kind, package, **options)
        assert caught.value.code == code and why in str(caught.value), caught.value
        assert [path.name for path in self.folder.iterdir()] == ["package"], "a refusal leaves no output"


@pytest.fixture
def unpack(tmp_path) -> Unpacker:
    return Unpacker(tmp_path)


# --- Building archives -----------------------------------------------------------------------------------------------

POSIX, GNU, V7 = b"ustar\x0000", b"ustar  \0", bytes(8)


def entry(
    name: bytes,
    content: bytes = b"",
    kind: bytes = b"0",
    magic: bytes = GNU,
    *,
    size: bytes = b"",
    checksum: bytes = b"",
    prefix: bytes = b"",
    tail: bytes = b"",
    pad: bytes = b"",
    more: tuple[tuple[int, bytes], ...] = (),
) -> bytes:
    """One header with its content. The named fields build what no tool would write, and `more` puts bytes anywhere."""
    size = size or b"%011o\0" % len(content)
    block = bytearray(512)
    for at, value in [(0, name), (100, b"0000644\0"), (124, size), (156, kind), (257, magic), (345, prefix), *more]:
        block[at : at + len(value)] = value
    block[512 - len(tail) :] = tail
    block[148:156] = b" " * 8
    block[148:156] = checksum or b"%06o\0 " % sum(block)
    return bytes(block) + content + (pad or bytes(-len(content) % 512))


def checksum(block: bytes) -> int:
    return sum(block[:148]) + sum(block[156:512]) + 8 * 32


def pax(*records: tuple[bytes, bytes], kind: bytes = b"x") -> bytes:
    text = b""
    for key, value in records:
        size = len(key) + len(value) + 3
        size += len(str(size + len(str(size))))
        text += b"%d %s=%s\n" % (size, key, value)
    return entry(b"PaxHeader", text, kind, POSIX)


END = bytes(1024)
FILES = {"usr/a-1/x": b"one", "usr/a/x": b"", "usr/a/é": b"\0\n" * 300, "usr/b": b"b" * 512}
USUAL = b"".join(
    [
        entry(b"./", kind=b"5"),
        entry(b"./usr/", kind=b"5"),
        entry(b"./usr/b", FILES["usr/b"]),
        entry("./usr/a/é".encode(), FILES["usr/a/é"]),
        entry(b"./usr/a/x"),
        entry(b"./usr/a-1/x", b"one"),
        entry(b"./usr/link", kind=b"2"),
        entry(b"./usr/hard", kind=b"1"),
        END,
    ]
)


def ar(*members: tuple[bytes, bytes]) -> bytes:
    out = b"!<arch>\n"
    for name, content in members:
        out += b"%-16s%-12d%-6d%-6d%-8o%-10d`\n" % (name, 0, 0, 0, 0o100644, len(content))
        out += content + b"\n" * (len(content) % 2)
    return out


FIRST = [(b"debian-binary", b"2.0\n"), (b"control.tar.xz", b"never read")]


def deb(name: bytes, content: bytes) -> bytes:
    return ar(*FIRST, (name, content))


# --- Debian packages -------------------------------------------------------------------------------------------------

PACK = {
    b"": bytes,
    b".gz": gzip.compress,
    b".xz": lzma.compress,
    b".bz2": bz2.compress,
    b".zst": zstd.compress,
}


@pytest.mark.parametrize("ending", PACK)
def test_a_deb_gives_the_tree_of_its_data_member(unpack, ending):
    assert unpack("deb", deb(b"data.tar" + ending, PACK[ending](USUAL))) == (formats.tree(FILES), 2)


@pytest.mark.parametrize(
    "members",
    [
        [(b"debian-binary/", b"2.0\n"), (b"control.tar/", b"c"), (b"data.tar/", USUAL)],
        [(b"debian-binary", b"2.1\nnew line\n"), (b"_x", b"odd"), FIRST[1], (b"_y", b""), (b"data.tar", USUAL)],
        [(b"debian-binary", b"2.123456789\n"), FIRST[1], (b"data.tar", USUAL)],
        [(b"debian-binary", b"2.0\nmore\n"), FIRST[1], (b"data.tar", USUAL)],
        [*FIRST, (b"data.tar", USUAL), (b"_gpgorigin", b"signature"), (b"debian-binary-2", b"ignored by dpkg")],
    ],
    ids=["slash after the name", "newer minor version", "longest minor version", "more lines", "members at the end"],
)
def test_forms_of_a_deb_that_dpkg_reads(unpack, members):
    assert unpack("deb", ar(*members)) == (formats.tree(FILES), 2)


def test_of_the_control_member_and_of_the_padding_only_the_place_is_read(unpack):
    """dpkg asks more of the control member: a packing that it knows, and at least one byte."""
    for control in [(b"control.tar.foo", b"no tar"), (b"control.tarball", b"c"), (b"control.tar", b"")]:
        assert unpack("deb", ar(FIRST[0], control, (b"data.tar", USUAL))) == (formats.tree(FILES), 2)
    odd = ar(*FIRST, (b"data.tar", USUAL), (b"_x", b"odd"))
    for package in (odd[:-1] + b"Q", odd[:-1]):  # another byte than a line break, and none at the end of the file
        assert unpack("deb", package) == (formats.tree(FILES), 2)


def test_the_size_of_a_member_may_fill_its_field(unpack):
    package = ar(*FIRST, DATA).replace(b"4         `", b"0000000004`")
    assert package != ar(*FIRST, DATA)
    assert unpack("deb", package) == (formats.tree(FILES), 2)


def reserved_check(content: bytes) -> bytes:
    """An .xz with a kind of checksum that the format reserves for later."""
    data = bytearray(lzma.compress(content, check=lzma.CHECK_CRC32))
    data[7] = data[-3] = 2
    data[8:12] = zlib.crc32(data[6:8]).to_bytes(4, "little")
    data[-12:-8] = zlib.crc32(data[-8:-2]).to_bytes(4, "little")
    return bytes(data)


DATA = (b"data.tar", USUAL)
LENGTH = b"%-10d" % len(USUAL)
ORDER = "in another order"
BAD_DEBS = {
    "not an ar": ("no ar", b"!<arch>\r" + ar(*FIRST, DATA)[8:]),
    "empty": ("too early", b""),
    "no version": (ORDER, ar(FIRST[1], DATA)),
    "version under a longer name": (ORDER, ar((b"debian-binary-2", b"2.0\n"), FIRST[1], DATA)),
    "member to skip before the version": (ORDER, ar((b"_x", b""), *FIRST, DATA)),
    "another major version": ("version", ar((b"debian-binary", b"3.0\n"), FIRST[1], DATA)),
    "nothing in the version": ("version", ar((b"debian-binary", b""), FIRST[1], DATA)),
    "version without a line break": ("version", ar((b"debian-binary", b"2.0"), FIRST[1], DATA)),
    "version without a minor number": ("version", ar((b"debian-binary", b"2.\n"), FIRST[1], DATA)),
    "version with something behind its number": ("version", ar((b"debian-binary", b"2.junk\n"), FIRST[1], DATA)),
    "minor version of ten digits": ("version", ar((b"debian-binary", b"2.1234567890\n"), FIRST[1], DATA)),
    "major version with a zero before it": ("version", ar((b"debian-binary", b"02.0\n"), FIRST[1], DATA)),
    "no control member": (ORDER, ar(FIRST[0], DATA)),
    "control member that is no tar": (ORDER, ar(FIRST[0], (b"control", b""), DATA)),
    "no data member": (ORDER, ar(*FIRST)),
    "data before control": (ORDER, ar(FIRST[0], DATA, FIRST[1])),
    "unknown member before data": (ORDER, ar(*FIRST, (b"other", b""), DATA)),
    "two data members": (ORDER, ar(*FIRST, DATA, (b"data.tar.xz", lzma.compress(END)))),
    "two control members": (ORDER, ar(*FIRST, FIRST[1], DATA)),
    "second version behind the data": (ORDER, ar(*FIRST, DATA, FIRST[0])),
    "second control member behind the data": (ORDER, ar(*FIRST, DATA, FIRST[1])),
    "long name of BSD": (ORDER, ar(*FIRST, (b"#1/8", b"data.tar" + USUAL))),
    "long name of GNU": (ORDER, ar(*FIRST, (b"//", b"data.tar/\n"), (b"/0", USUAL))),
    "member longer than the file": ("damaged", deb(b"data.tar", USUAL).replace(LENGTH, b"%-10d" % (len(USUAL) + 9))),
    "size that is no number": ("no number", deb(b"data.tar", USUAL).replace(LENGTH, b"%-10s" % b"+99")),
    "size with spaces before it": ("no number", deb(b"data.tar", USUAL).replace(LENGTH, b"%10d" % len(USUAL))),
    "wrong end of a member header": ("damaged", ar(*FIRST, DATA).replace(b"`\n", b"`\r")),
    "cut in a member header": ("too early", ar(*FIRST, DATA) + b"_x"),
    "nothing in the data member": ("zero bytes", deb(b"data.tar", b"")),
    "nothing in the packed data member": ("other data", deb(b"data.tar.xz", b"")),
    "slash in the last byte of the name, behind spaces": (
        "unknown packing",
        deb(b"data.tar.gz    /", gzip.compress(USUAL)),
    ),
    "unknown packing": ("unknown packing", deb(b"data.tar.lzma", lzma.compress(USUAL, lzma.FORMAT_ALONE))),
    "other packing than the name says": ("other data than", deb(b"data.tar.gz", lzma.compress(USUAL))),
    "second stream, which dpkg does not read": (
        "follows the compressed",
        deb(b"data.tar.xz", lzma.compress(USUAL) + lzma.compress(END)),
    ),
    "bytes after the stream": ("follows the compressed", deb(b"data.tar.xz", lzma.compress(USUAL) + b"\0")),
    "stream cut off": ("data end too early", deb(b"data.tar.xz", lzma.compress(USUAL)[:-1])),
    "wrong checksum": ("incorrect data check", deb(b"data.tar.gz", gzip.compress(USUAL)[:-8] + bytes(8))),
    "kind of checksum that some decoders skip silently": (
        "kind of checksum",
        deb(b"data.tar.xz", reserved_check(USUAL)),
    ),
    "zstd of before 2016": ("other data than", deb(b"data.tar.zst", b"\x27\xb5\x2f\xfd" + zstd.compress(USUAL)[4:])),
}


@pytest.mark.parametrize("case", BAD_DEBS)
def test_debs_that_are_refused(unpack, case):
    unpack.refused("T_FORMAT", "deb", BAD_DEBS[case][1], why=BAD_DEBS[case][0])


# --- The tar inside, and release archives ----------------------------------------------------------------------------

LONG = b"a" * 60 + b"/" + b"b" * 120
A = entry(b"a", b"A")
P = entry(b"a", b"A", magic=POSIX)

GOOD_TARS = {
    "nothing in it": (END, {}),
    "one zero block at the end": (A + bytes(512), {"a": b"A"}),
    "no end marker": (A, {"a": b"A"}),
    "many zeros at the end": (A + bytes(3 * MIB), {"a": b"A"}),
    "a name that fills its field": (entry(b"n" * 100, b"A") + END, {"n" * 100: b"A"}),
    "a long name in two fields": (entry(LONG[61:161], magic=POSIX, prefix=LONG[:60]) + END, {LONG[:161].decode(): b""}),
    "a long name in two fields, with zero bytes instead of the version": (
        entry(LONG[61:161], magic=b"ustar\0\0\0", prefix=LONG[:60]) + P + END,
        {LONG[:161].decode(): b"", "a": b"A"},
    ),
    "a prefix that fills its field": (
        entry(b"x", b"A", magic=POSIX, prefix=b"p" * 155) + END,
        {"p" * 155 + "/x": b"A"},
    ),
    "something behind the prefix, which is not read": (
        entry(b"a", b"A", magic=POSIX, more=((500, b"\1" * 8),)) + END,
        {"a": b"A"},
    ),
    "a long name of GNU tar": (entry(b"L", LONG + b"\0", b"L") + entry(LONG[:100], b"A") + END, {LONG.decode(): b"A"}),
    "a long name without its zero byte": (entry(b"L", LONG, b"L") + entry(b"x", b"A") + END, {LONG.decode(): b"A"}),
    "a long name with zero bytes behind it": (
        entry(b"L", LONG + bytes(3), b"L") + entry(b"x", b"A") + END,
        {LONG.decode(): b"A"},
    ),
    "a long link and a long name": (
        entry(b"K", LONG + b"\0", b"K") + entry(b"L", LONG + b"\0", b"L") + entry(b"x", kind=b"2") + END,
        {},
    ),
    "a long link that no path could be": (entry(b"K", b"/../" + LONG + b"\0", b"K") + A + END, {"a": b"A"}),
    "a long name and then a long link": (
        entry(b"L", LONG + b"\0", b"L") + entry(b"K", b"/../x\0", b"K") + entry(b"x", b"A") + END,
        {LONG.decode(): b"A"},
    ),
    "a long name holds for one entry": (
        entry(b"L", LONG + b"\0", b"L") + entry(b"x", b"A") + entry(b"b", b"B") + END,
        {LONG.decode(): b"A", "b": b"B"},
    ),
    "a long link as large as the limit": (
        entry(b"K", b"t" * RULES["max_tar_extension_bytes"], b"K") + A + END,
        {"a": b"A"},
    ),
    "a name in a pax header": (
        pax((b"path", LONG), (b"mtime", b"1.5")) + P + END,
        {LONG.decode(): b"A"},
    ),
    "a line break in a pax value": (
        pax((b"SCHILY.xattr.user.x", b"\n9 path=b\n\xff\0")) + P + END,
        {"a": b"A"},
    ),
    "a name in a pax header holds for one entry": (
        pax((b"path", b"p")) + P + entry(b"b", b"B", magic=POSIX) + END,
        {"p": b"A", "b": b"B"},
    ),
    "a space in a pax value": (pax((b"a", b" ")) + P + END, {"a": b"A"}),
    "an equals sign in a pax value": (pax((b"path", b"b=c")) + P + END, {"b=c": b"A"}),
    "a size in a pax header that says the same": (pax((b"size", b"1")) + P + END, {"a": b"A"}),
    "a pax size of twenty digits": (pax((b"size", b"0" * 19 + b"1")) + P + END, {"a": b"A"}),
    "a pax length of seven digits": (entry(b"x", b"0000015 path=b\n", b"x", POSIX) + P + END, {"b": b"A"}),
    "the global header of git": (pax((b"comment", b"c" * 40), kind=b"g") + P + END, {"a": b"A"}),
    "a header of before 1988": (entry(b"a", b"A", b"\0", V7) + entry(b"d", kind=b"5", magic=V7) + END, {"a": b"A"}),
    "zero bytes instead of the version": (entry(b"a", b"A", magic=b"ustar\0\0\0") + END, {"a": b"A"}),
    "numbers with spaces": (entry(b"a", b"A", size=b"          1 ") + END, {"a": b"A"}),
    "a size at the start of its field": (entry(b"a", b"A", size=b"1".ljust(12)) + END, {"a": b"A"}),
    "a checksum that fills its field": (entry(b"a", b"A", checksum=b"%08o" % checksum(A)) + END, {"a": b"A"}),
    "mode, owner and time that are no octal numbers": (
        entry(b"a", b"A", more=((100, b"rubbish!"), (108, b"\x80" + bytes(6) + b"\5"), (136, b"\xff" * 12))) + END,
        {"a": b"A"},
    ),
    "something in the padding of a file": (entry(b"a", b"A", pad=b"x" * 511) + END, {"a": b"A"}),
    "zeros at the end that fill no block": (A + bytes(512 + 7), {"a": b"A"}),
    "folder without a slash, twice, after its content": (
        entry(b"d/a", b"A") + entry(b"d", kind=b"5") + entry(b"d/", kind=b"5") + entry(b".", kind=b"5") + END,
        {"d/a": b"A"},
    ),
    "names that differ only in case or in Unicode form": (
        entry(b"A", b"1") + entry(b"a", b"2") + entry("é".encode(), b"3") + entry("e\u0301".encode(), b"4") + END,
        {"A": b"1", "a": b"2", "é": b"3", "e\u0301": b"4"},
    ),
    # A frame of zstd to skip begins with one of sixteen bytes. These two names begin with the bytes on either side.
    "a first name that begins nearly like a frame to skip": (entry(b"\x4f\x2a\x4d\x18", b"A") + END, {"O*M\x18": b"A"}),
    "a first name that begins nearly like one, at the other end": (
        entry(b"\x60\x2a\x4d\x18", b"A") + END,
        {"`*M\x18": b"A"},
    ),
    "a backslash, a line break and a colon in a name": (entry(b"C:\\a\nb", b"A") + END, {"C:\\a\nb": b"A"}),
}


@pytest.mark.parametrize("case", GOOD_TARS)
def test_tars_that_all_tools_read_alike(unpack, case):
    package, files = GOOD_TARS[case]
    assert unpack("tar", package)[0] == formats.tree(files)


@pytest.mark.parametrize("ending", PACK)
def test_a_release_archive_is_recognised_by_its_first_bytes(unpack, ending):
    assert unpack("tar", PACK[ending](USUAL)) == (formats.tree(FILES), 2)


def test_a_gz_may_look_back_over_its_whole_window(unpack):
    assert len(gzip.compress(FAR)) < len(FAR) * 2 // 3
    assert unpack("tar", gzip.compress(entry(b"a", FAR) + END))[0] == formats.tree({"a": FAR})


@pytest.mark.parametrize("ending", [e for e in PACK if e])
def test_parallel_packers_write_several_streams(unpack, ending):
    parts = [USUAL[at : at + 700] for at in range(0, len(USUAL), 700)]
    package = b"".join(PACK[ending](part) for part in parts)
    assert unpack("tar", package) == (formats.tree(FILES), 2)
    unpack.refused("T_FORMAT", "tar", package + b"\0")


def skip(size: int) -> bytes:
    """A frame of zstd that readers pass over."""
    return b"\x50\x2a\x4d\x18" + struct.pack("<L", size) + bytes(size)


def test_a_frame_of_zstd_to_skip_is_a_stream_of_its_own(unpack):
    short, packed = b"\x5a\x2a\x4d\x18" + struct.pack("<L", 3) + b"abc", zstd.compress(USUAL)
    for package in (short + packed, packed + short):
        assert unpack("tar", package) == (formats.tree(FILES), 2)
        unpack.refused("T_FORMAT", "deb", deb(b"data.tar.zst", package), why="follows the compressed")
    assert unpack("tar", b"\x5f" + short[1:] + packed) == (formats.tree(FILES), 2)  # the last of the sixteen
    # It has no window. Its length is no header of a frame, where the bytes of 0xFF00 would ask for 3.75 TiB.
    assert unpack("tar", skip(0xFF00) + packed) == (formats.tree(FILES), 2)


@pytest.mark.parametrize("check", [lzma.CHECK_NONE, lzma.CHECK_CRC32, lzma.CHECK_CRC64, lzma.CHECK_SHA256])
def test_the_four_checksums_that_xz_defines_are_read(unpack, check):
    assert unpack("tar", lzma.compress(USUAL, check=check)) == (formats.tree(FILES), 2)


def test_links_devices_and_pipes_are_counted(unpack):
    package = b"".join(entry(b"n%d" % n, kind=b"%d" % n) for n in (1, 2, 3, 4, 6)) + A + END
    assert unpack("tar", package) == (formats.tree({"a": b"A"}), 5)


EXTENSION = {
    ord("L"): entry(b"L", b"b\0", b"L", POSIX),
    ord("K"): entry(b"K", b"t\0", b"K", POSIX),
    ord("x"): pax((b"mtime", b"1")),
}
BAD_TARS = {
    "empty": ("zero bytes", b""),
    "text": ("wrong checksum", b"1" * 9_999),
    "cut in a header": ("too early", A + A[:100]),
    "cut in the content": ("too early", A[:512]),
    "cut in the last padding": ("too early", A[:513]),
    "bytes after the end": ("follows the end", A + END + b"x"),
    "another archive after the end": ("follows the end", A + END + entry(b"b", b"B") + END),
    "less than one block of zeros": ("too early", bytes(511)),
    "first name that begins like bz2": ("compressed data:", entry(b"BZhello") + END),
    "another packing behind the first": ("other data than", gzip.compress(USUAL) + lzma.compress(END)),
    "wrong checksum": ("wrong checksum", entry(b"a", checksum=b"%06o\0 " % (checksum(entry(b"a")) + 1))),
    "checksum of bytes with a sign, as old tools counted": (
        "wrong checksum",
        entry("é".encode(), checksum=b"%06o\0 " % (checksum(entry("é".encode())) - 2 * 256)),
    ),
    "checksum with something behind it": ("no number", entry(b"a", checksum=b"%06o\0x" % checksum(entry(b"a")))),
    "unknown magic": ("unknown kind of header", entry(b"a", magic=b"ustar\x0099")),
    "two kinds of header": ("two kinds", entry(b"a", magic=V7) + entry(b"b", magic=GNU)),
    "prefix in a header of GNU": ("a prefix", entry(b"a", prefix=b"p")),
    "header of star": ("a prefix", entry(b"a", magic=POSIX, prefix=b"p", tail=b"tar\0")),
    "size in binary": ("no number", entry(b"a", b"A", size=b"\x80" + bytes(10) + b"\1")),
    "no size": ("no number", entry(b"a", size=bytes(12))),
    "zero byte before the size": ("no number", entry(b"a", b"A", size=b"\0%010o\0" % 1)),
    "size without an end": ("without an end", entry(b"a", b"A", size=b"000000000001")),
    "minus": ("no number", entry(b"a", b"A", size=b"-0000000001\0")),
    "not octal": ("no number", entry(b"a", b"A", size=b"00000000009\0")),
    "two numbers in one field": ("no number", entry(b"a", b"A", size=b"0000001 001\0")),
    "zero byte inside a name": ("path b'a\\x00b'", entry(b"a\0b", b"A")),
    "file that old tools meant as a folder": ("path b'd/'", entry(b"d/", kind=b"\0", magic=V7)),
    "size of a link": ("without content", entry(b"a", b"A", b"1")),
    "size of a folder": ("without content", entry(b"a", b"A", b"5")),
    "sparse file of GNU": ("type b'S'", entry(b"a", kind=b"S")),
    "sparse file of pax": ("GNU.sparse", pax((b"GNU.sparse.major", b"1")) + P),
    "sparse file of star": ("SCHILY.realsize", pax((b"SCHILY.realsize", b"1")) + P),
    "contiguous file": ("type b'7'", entry(b"a", kind=b"7")),
    "volume label": ("type b'V'", entry(b"a", kind=b"V")),
    "unknown type": ("type b'Z'", entry(b"a", kind=b"Z")),
    "pax size that says something else": ("two sizes", pax((b"size", b"512")) + P),
    "pax size of many digits": ("no number", pax((b"size", b"1" * 9_999)) + P),
    "pax size of twenty-one digits": ("no number", pax((b"size", b"0" * 20 + b"1")) + P),
    "pax size for all": ("global header", pax((b"size", b"1"), kind=b"g") + P),
    "pax name for all": ("global header", pax((b"path", b"b"), kind=b"g") + P),
    "pax link name for all": ("global header", pax((b"linkpath", b"b"), kind=b"g") + P),
    "pax name for all, behind a comment": ("global header", pax((b"comment", b"c"), (b"path", b"b"), kind=b"g") + P),
    "empty pax name": ("path b''", pax((b"path", b"")) + P),
    "pax key twice": ("the key b'path'", pax((b"path", b"b"), (b"path", b"c")) + P),
    "pax record without a key": ("cannot be read", pax((b"", b"b")) + P),
    "pax record with a zero byte in its key": ("cannot be read", pax((b"a\0b", b"c")) + P),
    "pax record without an equals sign": ("cannot be read", entry(b"x", b"5 ab\n", b"x", POSIX) + P),
    "pax record that is too long": ("cannot be read", entry(b"x", b"99 path=b\n", b"x", POSIX) + P),
    "pax record that is too short": ("cannot be read", entry(b"x", b"8 path=b\n", b"x", POSIX) + P),
    "pax record without its line break": ("cannot be read", entry(b"x", b"9 path=bX", b"x", POSIX) + P),
    "pax record of length zero": ("cannot be read", entry(b"x", b"0 path=b\n", b"x", POSIX) + P),
    "pax length of eight digits": ("no number", entry(b"x", b"00000016 path=b\n", b"x", POSIX) + P),
    "pax record with a plus": ("no number", entry(b"x", b"+10 path=b\n", b"x", POSIX) + P),
    "bytes after a long name": ("the padding", entry(b"L", b"b", b"L", pad=b"c" + bytes(510)) + A),
    "two long names": ("do not go together", entry(b"L", b"b\0", b"L") * 2 + A),
    "two pax headers": ("do not go together", pax((b"mtime", b"1")) * 2 + P),
    "long name and pax header": ("do not go together", pax((b"mtime", b"1")) + entry(b"L", b"b", b"L", POSIX) + P),
    "pax header and long name": ("do not go together", entry(b"L", b"b", b"L", POSIX) + pax((b"mtime", b"1")) + P),
    # Every other row of two, and every row of three.
    **{
        f"extension headers {row.decode()}": ("do not go together", b"".join(EXTENSION[kind] for kind in row) + P)
        for row in (b"KK", b"Kx", b"xK", b"LKL", b"LKK", b"LKx", b"KLL", b"KLK", b"KLx")
    },
    "global header before the entry": (
        "global header",
        pax((b"mtime", b"1")) + pax((b"comment", b"c"), kind=b"g") + P,
    ),
    "extension header without an entry": ("without an entry", entry(b"L", b"b\0", b"L") + END),
    "extension header above the limit": (
        "an extension header over",
        entry(b"L", b"b" * RULES["max_tar_extension_bytes"] + b"\0", b"L") + A,
    ),
}


@pytest.mark.parametrize("case", BAD_TARS)
def test_tars_that_are_refused(unpack, case):
    unpack.refused("T_FORMAT", "tar", BAD_TARS[case][1], why=BAD_TARS[case][0])


# --- Wheels and apps -------------------------------------------------------------------------------------------------


def deflated(content: bytes) -> bytes:
    pack = zlib.compressobj(wbits=-15)
    return pack.compress(content) + pack.flush()


def item(
    name: bytes, content: bytes = b"", local: dict | None = None, extra: bytes = b"", behind: bytes = b"", **listed
):
    """One entry of a ZIP: its part of the body, and its line of the directory as a function of where that part stands.

    `listed` replaces fields of the directory, and also of the local header unless `local` gives them another value.
    `extra` is the extra field of the directory. The one of the local header is five zeros, as zipalign leaves them.
    """
    method = listed.get("method", 8)
    packed = listed.pop("data", deflated(content) if method == 8 else content)
    usual: dict[str, Any] = {
        "magic": b"PK\3\4",
        "flags": 0,
        "method": method,
        "crc": zlib.crc32(content),
        "packed": len(packed),
    }
    usual |= {"size": len(content), "name": name, "extra": bytes(5)}
    here = usual | listed | (local or {})
    there: dict[str, Any] = usual | {"magic": b"PK\1\2", "extra": extra, "note": b"", "disk": 0, "attributes": 0}
    there |= listed

    def numbers(fields: dict) -> bytes:
        head = struct.pack("<2H4x3L", *(fields[key] for key in ("flags", "method", "crc", "packed", "size")))
        return head + struct.pack("<2H", len(fields["name"]), len(fields["extra"]))

    body = here["magic"] + b"\x14\0" + numbers(here) + here["name"] + here["extra"] + packed + behind

    def line(at: int) -> bytes:
        places = len(there["note"]), there["disk"], there["attributes"], there.get("offset", at)
        head = there["magic"] + b"\x14\3\x14\0" + numbers(there) + struct.pack("<2H2x2L", *places)
        return head + there["name"] + there["extra"] + there["note"]

    return body, line


def zipped(*items, before: bytes = b"", gap: bytes = b"", after: bytes = b"", **end) -> bytes:
    """A ZIP of these items. Bytes among them stand in no directory. `gap` stands before the directory, and `end`
    replaces fields of the end record."""
    body, lines = before, []
    for one in items:
        part, line = one if isinstance(one, tuple) else (one, None)
        if line:
            lines.append(line(len(body)))
        body += part
    body += gap
    directory = b"".join(lines)
    fields = {
        "disk": 0,
        "first": 0,
        "here": len(lines),
        "count": len(lines),
        "length": len(directory),
        "start": len(body),
    }
    values = (fields | {"comment": 0} | end).values()
    return body + directory + b"PK\5\6" + struct.pack("<4H2LH", *values) + after


ONE = item(b"a", b"A" * 99)
# Twice 25,000 bytes that repeat nowhere, so the second half is packed as a look back farther than 16 KiB.
FAR = b"".join(sha256(b"%d" % number).digest() for number in range(782))[:25_000] * 2
ONLY = {"a": b"A" * 99}
NUMBERS = struct.pack("<4L", 0x08074B50, zlib.crc32(b"A" * 99), len(deflated(b"A" * 99)), 99)
ZERO = {"crc": 0, "packed": 0, "size": 0}
SIZES = b"\1\0\x10\0" + struct.pack("<2Q", 99, len(deflated(b"A" * 99)))  # the extra field of ZIP64
# What zipflinger writes into space that became free: a local header without a name, which no directory lists.
FILLED = b"PK\3\4" + bytes(22) + struct.pack("<2H", 0, 7) + bytes(7)
FILE_MODE, FOLDER_MODE, FOLDER_OF_DOS = 0o100644 << 16, 0o040755 << 16, 0x10
GOOD_ZIPS = {
    "nothing in it": (zipped(), {}),
    "stored": (zipped(item(b"a", b"A" * 99, method=0)), ONLY),
    "numbers only behind the content": (zipped(item(b"a", b"A" * 99, ZERO, behind=NUMBERS, flags=8)), ONLY),
    "numbers behind the content too": (zipped(item(b"a", b"A" * 99, behind=NUMBERS, flags=0x80E)), ONLY),
    "numbers behind the content without their signature": (
        zipped(item(b"a", b"A" * 99, ZERO, behind=NUMBERS[4:], flags=8), item(b"b")),
        ONLY | {"b": b""},
    ),
    "signing block of an app": (zipped(ONE, gap=b"x" * 99 + b"APK Sig Block 42"), ONLY),
    "free space that a tool filled with a header": (zipped(ONE, FILLED, item(b"b", b"B")), ONLY | {"b": b"B"}),
    "free space before the first entry": (zipped(ONE, before=FILLED), ONLY),
    "free space and nothing else": (zipped(before=FILLED), {}),
    "time and padding in the extra field": (zipped(item(b"a", b"A" * 99, extra=b"UT\5\0\1abcd\0\0\0")), ONLY),
    "block for alignment in the local header": (
        zipped(item(b"a", b"A" * 99, {"extra": b"\x35\xd9\2\0\4\0\0"}, method=0)),
        ONLY,
    ),
    "sizes once more in the local header, as for ZIP64": (zipped(item(b"a", b"A" * 99, {"extra": SIZES})), ONLY),
    "sizes once more in the local header, and a field behind them": (
        zipped(item(b"a", b"A" * 99, {"extra": SIZES + b"UT\1\0\1"})),
        ONLY,
    ),
    "comment on an entry": (zipped(item(b"a", b"A" * 99, note=b"PK\1\2 is no entry here")), ONLY),
    "folders": (zipped(item(b"d/"), item(b"d/a", b"A"), item(b"d/", method=0), item(b"./")), {"d/a": b"A"}),
    "modes of a file and of a folder": (
        zipped(item(b"d/", attributes=FOLDER_MODE | FOLDER_OF_DOS), item(b"d/a", b"A", attributes=FILE_MODE | 0x20)),
        {"d/a": b"A"},
    ),
    "names that differ only in case": (
        zipped(item(b"res/-A", b"1"), item(b"res/-a", b"2")),
        {"res/-A": b"1", "res/-a": b"2"},
    ),
    "name above ASCII that is marked as UTF-8": (zipped(item("é".encode(), b"E", flags=0x800)), {"é": b"E"}),
    "name above ASCII that is not marked, as Godot writes it": (zipped(item("é".encode(), b"E")), {"é": b"E"}),
    "levels of compression in the flags, and no numbers behind the content": (
        zipped(item(b"a", b"A" * 99, flags=6), item(b"b", b"B")),
        ONLY | {"b": b"B"},
    ),
    "every attribute of MS-DOS on a file but that of a folder": (
        zipped(item(b"a", b"A" * 99, attributes=FILE_MODE | 0xFFFF ^ FOLDER_OF_DOS)),
        ONLY,
    ),
    "deflate that looks back over more than half of its window": (zipped(item(b"a", FAR)), {"a": FAR}),
    "an archive inside stays closed": (zipped(item(b"b.zip", zipped(ONE), method=0)), {"b.zip": zipped(ONE)}),
}


@pytest.mark.parametrize("kind", ["wheel", "apk"])
@pytest.mark.parametrize("case", GOOD_ZIPS)
def test_zips_that_all_tools_read_alike(unpack, case, kind):
    package, files = GOOD_ZIPS[case]
    assert unpack(kind, package) == (formats.tree(files), 0)


def test_a_wheel_written_by_python(unpack):
    package = io.BytesIO()
    with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as wheel:
        for name, content in FILES.items():
            wheel.writestr(name, content)
        wheel.mkdir("folder")
    assert unpack("wheel", package.getvalue()) == (formats.tree(FILES), 0)


def test_the_directory_may_have_another_order_than_the_contents(unpack):
    first, second = item(b"a", b"1"), item(b"b", b"2")
    package = first[0] + second[0]
    directory = second[1](len(first[0])) + first[1](0)
    package += directory + b"PK\5\6" + struct.pack("<4H2LH", 0, 0, 2, 2, len(directory), len(package), 0)
    assert unpack("apk", package)[0] == formats.tree({"a": b"1", "b": b"2"})


# Eight bytes whose checksum reads as the signature of a local header, in a deflate stream of 20 bytes: a stored
# block, an empty one and an empty last one. So the local header behind this content, with its version 20, no flags
# and method 8, is also the checksum and the two sizes of this entry, written without their signature.
FORGED = b"abcda\x9d\xb8\xe9"
AS_HEADER = item(b"a", FORGED, data=b"\0\x08\0\xf7\xff" + FORGED + b"\0\0\0\xff\xff\3\0", flags=8)
# A local header that is the end of the stored content of another entry, 36 bytes for that one's header and one more
# behind the start of the file. Its own content follows there.
INSIDE = item(b"b", b"B", method=0, offset=36 + 1)
# A stored content whose last byte is the first of the next local header.
SHARED = item(b"a", b"xP", method=0)
# An entry that stands whole in the comment on another: behind that one's line of 46 bytes and its name.
NOTED = item(b"a", b"A" * 99, note=item(b"b", b"B")[0])
END_RECORD, OVERLAP, LOCAL, CONTENT = "no end record", "overlap", "local header", "other content"
SPECIAL, EXTRA, BEHIND = "not a file or a folder for every reader", "an extra field", "behind the content"
BAD_ZIPS = {
    "empty": (END_RECORD, b""),
    "text": (END_RECORD, b"no zip at all" * 9),
    "one byte less than an end record": (END_RECORD, zipped()[1:]),
    "comment": (END_RECORD, zipped(ONE, comment=1, after=b"c")),
    "bytes behind the end": (END_RECORD, zipped(ONE, after=b"c")),
    "comment longer than the file": (END_RECORD, zipped(ONE, comment=1)),
    "second end record": (END_RECORD, zipped(ONE, comment=22, after=zipped())),
    "another signature of the end record": (END_RECORD, zipped(ONE)[:-22] + b"PK\5\7" + zipped(ONE)[-18:]),
    "several disks": (END_RECORD, zipped(ONE, disk=1, first=1)),
    "end record on another disk": (END_RECORD, zipped(ONE, disk=1)),
    "directory that begins on another disk": (END_RECORD, zipped(ONE, first=1)),
    "two counts": (END_RECORD, zipped(ONE, here=0)),
    "zip64": (END_RECORD, zipped(ONE, here=0xFFFF, count=0xFFFF, length=0xFFFFFFFF, start=0xFFFFFFFF)),
    "end record of zip64 in between": (
        END_RECORD,
        zipped(ONE)[:-22] + b"PK\6\6" + bytes(52) + b"PK\6\7" + bytes(16) + zipped(ONE)[-22:],
    ),
    "count too small, as modulo 65,536": ("longer than its entries", zipped(ONE, item(b"b"), here=1, count=1)),
    "count too large": ("too early", zipped(ONE, here=2, count=2)),
    "bytes before the first entry, offsets not moved": (END_RECORD, b"dex\n035\0" + zipped(ONE)),
    "two lines for one content": (OVERLAP, zipped(ONE, item(b"a", b"A" * 99, offset=0))),
    "content inside another": (OVERLAP, zipped(item(b"b", ONE[0], method=0), item(b"a", b"A" * 99, offset=31 + 5))),
    "content that runs into the directory": (OVERLAP, zipped(item(b"a", b"A", method=0, data=b"", packed=30, size=30))),
    "numbers behind a content that are the next local header": (OVERLAP, zipped(AS_HEADER, item(b"b", b"B"))),
    "local header inside another content, its own content behind": (
        OVERLAP,
        zipped(item(b"a", b"x" + INSIDE[0][:-1], method=0), (b"B", INSIDE[1])),
    ),
    "local header that begins in the last byte of another content": (
        OVERLAP,
        zipped((SHARED[0][:-1], SHARED[1]), item(b"b", b"B", offset=len(SHARED[0]) - 1)),
    ),
    "entry inside the directory, in the comment on another": (
        OVERLAP,
        zipped(NOTED, (b"", item(b"b", b"B", offset=len(NOTED[0]) + 46 + 1)[1])),
    ),
    "local header behind the end": ("too early", zipped(ONE, item(b"b", offset=9_999))),
    "no line of a directory": ("cannot be read", zipped(item(b"a", local={"magic": b"PK\3\4"}, magic=b"PK\1\1"))),
    "no local header": (LOCAL, zipped(item(b"a", local={"magic": b"PK\3\3"}))),
    "encrypted": ("cannot be read", zipped(item(b"a", b"A", flags=1))),
    "masked local headers": ("cannot be read", zipped(item(b"a", b"A", flags=0x2000))),
    # Each of the other flags alone: strong encryption, patched data, and the bits that are reserved or unused.
    **{
        f"flag bit {bit}": ("cannot be read", zipped(item(b"a", b"A", flags=1 << bit)))
        for bit in (4, 5, 6, 7, 8, 9, 10, 12, 14, 15)
    },
    "encrypted only in the local header": (LOCAL, zipped(item(b"a", b"A", {"flags": 1}))),
    "deflate64": ("cannot be read", zipped(item(b"a", b"A", method=9))),
    "another disk": ("cannot be read", zipped(item(b"a", b"A", disk=1))),
    "two names": (LOCAL, zipped(item(b"a", b"A", {"name": b"b"}))),
    "two methods": (LOCAL, zipped(item(b"a", b"A", {"method": 0}))),
    "two sizes": (LOCAL, zipped(item(b"a", b"A", {"size": 2}))),
    "two checksums": (LOCAL, zipped(item(b"a", b"A", {"crc": 1}))),
    "two packed sizes": (LOCAL, zipped(item(b"a", b"A", {"packed": 9}))),
    "no numbers, without the flag for it": (LOCAL, zipped(item(b"a", b"A", ZERO))),
    "only the checksum left to the numbers behind the content": (
        LOCAL,
        zipped(item(b"a", b"A" * 99, {"crc": 0}, behind=NUMBERS, flags=8)),
    ),
    "only the sizes left to the numbers behind the content": (
        LOCAL,
        zipped(item(b"a", b"A" * 99, {"packed": 0, "size": 0}, behind=NUMBERS, flags=8)),
    ),
    "other numbers, with the flag": (LOCAL, zipped(item(b"a", b"A", {"size": 2}, flags=8))),
    "numbers of zip64 in an extra field": (EXTRA, zipped(item(b"a", b"A", extra=b"UT\0\0\1\0\x08\0" + bytes(8)))),
    "another name of no bytes, at the end of an extra field": (EXTRA, zipped(item(b"a", b"A", extra=b"up\0\0"))),
    "another name in an extra field": (EXTRA, zipped(item(b"a", b"A", extra=b"up\6\0\1abcdb"))),
    "wrong checksum": (CONTENT, zipped(item(b"a", b"A", crc=1))),
    "less than stated": (CONTENT, zipped(item(b"a", b"A", size=2))),
    "more than stated": (CONTENT, zipped(item(b"a", b"A" * 9, size=8))),
    "stored with two sizes": (CONTENT, zipped(item(b"a", b"A", method=0, size=2))),
    "no compressed data": ("end too early", zipped(item(b"a", data=b""))),
    "compressed data cut off": ("end too early", zipped(item(b"a", b"A" * 99, data=deflated(b"A" * 99)[:-1]))),
    "bytes behind the compressed data": (
        "follows the compressed",
        zipped(item(b"a", b"A", data=deflated(b"A") + b"x")),
    ),
    "damaged compressed data": ("compressed data:", zipped(item(b"a", b"A", data=b"\7\7\7"))),
    "folder with content": ("a folder with content", zipped(item(b"a/", b"A"))),
    "name twice": ("two entries", zipped(ONE, ONE)),
    "a file under a file": ("two entries", zipped(ONE, item(b"a/b"))),
    "a file and a folder": ("two entries", zipped(ONE, item(b"a/"))),
    "path that leaves the folder": ("path b'../a'", zipped(item(b"../a"))),
    "path from the root": ("path b'/a'", zipped(item(b"/a"))),
    "folder that leaves the folder": ("path b'../d'", zipped(item(b"../d/"), ONE)),
    "name that is marked as UTF-8 and is not": ("not UTF-8", zipped(item(b"\x81", flags=0x800))),
    "name in an old character set": ("not UTF-8", zipped(item(b"\x81"))),
    "symbolic link": (SPECIAL, zipped(item(b"a", b"target", attributes=0o120777 << 16))),
    "pipe": (SPECIAL, zipped(item(b"a", attributes=0o010644 << 16))),
    "device": (SPECIAL, zipped(item(b"a", attributes=0o060644 << 16))),
    "socket": (SPECIAL, zipped(item(b"a", attributes=0o140644 << 16))),
    "folder by its mode only": (SPECIAL, zipped(item(b"d", attributes=FOLDER_MODE))),
    "folder by its attribute of MS-DOS only": (SPECIAL, zipped(item(b"d", attributes=FOLDER_OF_DOS))),
    "folder by its name, file by its mode": (SPECIAL, zipped(item(b"d/", attributes=FILE_MODE))),
    "another name in the extra field of the local header": (
        EXTRA,
        zipped(item(b"a", b"A", {"extra": b"up\6\0\1abcdb"})),
    ),
    "other sizes of ZIP64 in the local header": (EXTRA, zipped(item(b"a", b"A" * 99, {"extra": SIZES[:-1] + b"\1"}))),
    "only one size of ZIP64 in the local header": (
        EXTRA,
        zipped(item(b"a", b"A" * 99, {"extra": b"\1\0\x08\0" + SIZES[4:12]})),
    ),
    "sizes of ZIP64 in the directory, though the same": (EXTRA, zipped(item(b"a", b"A" * 99, extra=SIZES))),
    "extra field that is cut off": (EXTRA, zipped(item(b"a", b"A", extra=b"UT\x09\0\1abcd"))),
    "extra field of the local header that is cut off": (
        EXTRA,
        zipped(item(b"a", b"A", {"extra": b"UT\x09\0\1abcd"})),
    ),
    "other numbers behind the content": (
        BEHIND,
        zipped(item(b"a", b"A" * 99, ZERO, behind=NUMBERS[:-1] + b"\1", flags=8)),
    ),
    "no numbers behind the content": (BEHIND, zipped(item(b"a", b"A" * 99, ZERO, flags=8))),
    "numbers of zip64 behind the content": (
        BEHIND,
        zipped(item(b"a", b"A" * 99, ZERO, behind=NUMBERS[:12] + bytes(4) + NUMBERS[12:] + bytes(4), flags=8)),
    ),
}


@pytest.mark.parametrize("case", BAD_ZIPS)
def test_zips_that_are_refused(unpack, case):
    unpack.refused("T_FORMAT", "apk", BAD_ZIPS[case][1], why=BAD_ZIPS[case][0])


# --- Paths -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        b"",
        b"/a",
        b"../a",
        b"a/../b",
        b"a/./b",
        b"a//b",
        b"././a",
        b".",
        b"..",
        b"a/",
        b"a\0b",
        b"\xff",
        b"\xed\xa0\x80",
        b"\xc0\xaf",
    ],
)
@pytest.mark.parametrize("kind", [b"0", b"2", b"5"])
def test_a_path_that_breaks_the_rules_is_refused_also_for_a_link_and_a_folder(unpack, path, kind):
    package = entry(b"L", path, b"L") + entry(b"x", kind=kind) + END
    if kind == b"5" and path in (b".", b"a/"):  # the root, and the one slash that the name of a folder may end in
        assert unpack("tar", package) == (b"", 0)
    else:
        unpack.refused("T_FORMAT", "tar", package)


def test_the_longest_path(unpack):
    longest = "/".join(["é" * 100] * 5) + "/" + "x" * 19
    assert len(longest.encode()) == formats.PATH_BYTES
    assert unpack("tar", entry(b"L", longest.encode(), b"L") + entry(b"x") + END)[0] == formats.tree({longest: b""})
    unpack.refused("T_FORMAT", "tar", entry(b"L", longest.encode() + b"x", b"L") + entry(b"x") + END)


FILE, LINK, FOLDER = b"0", b"2", b"5"


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ((b"a", FILE), (b"a", FILE)),
        ((b"a", FILE), (b"./a", FILE)),
        ((b"a", FILE), (b"a", LINK)),
        ((b"a", LINK), (b"a", LINK)),
        ((b"a", FILE), (b"a", FOLDER)),
        ((b"a", LINK), (b"a", FOLDER)),
        ((b"a", FILE), (b"a/b", FILE)),
        ((b"a", LINK), (b"a/b", FILE)),
        ((b"a", FILE), (b"a/b/c", FOLDER)),
        ((b"a", FILE), (b"a/b", LINK)),
    ],
)
def test_one_path_cannot_be_two_things(unpack, first, second):
    between = entry(b"a!", kind=FOLDER) + entry(b"a-b/c", b"C")  # sorts between "a" and "a/b"
    for one, two in [(first, second), (second, first)]:
        package = entry(one[0], kind=one[1]) + between + entry(two[0], kind=two[1]) + END
        unpack.refused("T_FORMAT", "tar", package)


# --- Bounds ----------------------------------------------------------------------------------------------------------


def test_the_limit_counts_every_byte_of_the_stream(unpack):
    size = len(formats.tree(FILES))
    assert len(unpack("tar", USUAL, limit=size)[0]) == size
    unpack.refused("T_SIZE", "tar", USUAL, limit=size - 1)
    assert unpack("tar", END, limit=0) == (b"", 0)


def test_the_stated_size_decides_before_anything_is_written(unpack):
    lie = entry(b"a", b"A", size=b"77777777777\0")
    unpack.refused("T_SIZE", "tar", lie)
    unpack.refused("T_SIZE", "deb", deb(b"data.tar.xz", lzma.compress(A + lie)))
    unpack.refused("T_SIZE", "wheel", zipped(ONE, item(b"b", b"B", size=0xFFFFFFFF)))


def test_the_stated_size_decides_before_the_rest_of_the_file_is_read(unpack, monkeypatch):
    taken, part = [], tree.part

    def counted(*arguments):
        for piece in part(*arguments):
            taken.append(len(piece))
            yield piece

    monkeypatch.setattr(tree, "part", counted)
    monkeypatch.setattr(tree, "CHUNK", 512)
    package = gzip.compress(entry(b"a", FAR, size=b"77777777777\0"))
    assert len(package) > 40 * 512
    unpack.refused("T_SIZE", "tar", package)
    assert taken == [512], "one piece gave the header, and no other was asked for"


def test_a_bomb_in_a_zip_goes_off_nowhere(unpack):
    zeros = bytes(8 * MIB)
    bomb = item(b"a", zeros)
    assert len(bomb[0]) < 9_000
    assert unpack("apk", zipped(bomb), limit=9 * MIB)[0] == formats.tree({"a": zeros})
    unpack.refused("T_SIZE", "apk", zipped(bomb), limit=MIB)
    unpack.refused("T_FORMAT", "apk", zipped(item(b"a", zeros, size=1)), why="other content", limit=MIB)
    # An entry that states less than it holds is decoded no further than one piece beyond what it states. Here the
    # stream is damaged behind 200,000 zeros, and the answer shows that nobody decoded that far.
    pack = zlib.compressobj(wbits=-15)
    lie = pack.compress(bytes(200_000)) + pack.flush(zlib.Z_FULL_FLUSH) + b"\xff" * 8
    unpack.refused("T_FORMAT", "apk", zipped(item(b"a", b"\0", data=lie, size=1)), why="other content", limit=MIB)
    # One byte more than stated, at the end of the first piece, is more: the damage in the next piece is not met.
    pack = zlib.compressobj(wbits=-15)
    lie = pack.compress(bytes(tree.CHUNK + 1)) + pack.flush(zlib.Z_FULL_FLUSH) + b"\xff" * 8
    over = zipped(item(b"a", b"\0", data=lie, size=tree.CHUNK - 1))
    unpack.refused("T_FORMAT", "apk", over, why="other content", limit=MIB)


@pytest.mark.parametrize(
    "package",
    [
        A + END + bytes(MIB),
        A + entry(b"d", kind=b"5") * 2_048,
        A + entry(b"e") * 2_048,
        pax((b"comment", b"c"), kind=b"g") * 1_024 + P,
        gzip.compress(A + END) + gzip.compress(b"") * 2_048,
        ar(*FIRST, *[(b"_", b"")] * 2_048, (b"data.tar", USUAL)),
        zipped(*[item(b"%d" % n, method=0) for n in range(12_000)]),
        zipped(*[item(b"%d" % n, local={"extra": bytes(60_000)}, method=0) for n in range(18)]),
        zipped(*[item(b"%d" % n, note=bytes(60_000), method=0) for n in range(18)]),
    ],
    ids=["zeros", "folders", "empty files", "global headers", "streams", "members", "entries", "padding", "comments"],
)
def test_no_archive_can_keep_us_busy_with_nothing(unpack, package):
    kind = "deb" if package.startswith(b"!") else "apk" if package.startswith(b"PK") else "tar"
    unpack.refused("T_FORMAT", kind, package, why="besides the content", p=RULES | {"max_package_overhead_bytes": MIB})


HEADS = len(USUAL) - sum(map(len, FILES.values()))  # all of this tar that is not the content of a file
BESIDE = {
    "tar": ("tar", USUAL, HEADS),
    "two streams": ("tar", gzip.compress(USUAL[:700]) + gzip.compress(USUAL[700:]), HEADS + 2 * 512),
    "frame to skip": ("tar", skip(2 * MIB) + zstd.compress(USUAL), HEADS + 2 * 512),
    "five members, one of them a stream": (
        "deb",
        ar(
            FIRST[0],
            (b"_x", bytes(2 * MIB)),
            (b"control.tar", bytes(2 * MIB)),
            (b"data.tar.xz", lzma.compress(USUAL)),
            (b"later", bytes(2 * MIB)),
        ),
        HEADS + 5 * 512 + 512,
    ),
    # Four lines of the directory and four local headers with five bytes of extra field, for names of five bytes in
    # all. Then the numbers behind one content, and two deflated files; the folder is deflated too and is not read.
    "zip": (
        "apk",
        zipped(
            ONE,
            item(b"b", b"B", method=0),
            item(b"c", b"A" * 99, ZERO, behind=NUMBERS, flags=8),
            item(b"d/"),
            gap=bytes(2 * MIB),
        ),
        (4 * 46 + 5) + (4 * (30 + 5) + 5) + 16 + 2 * 512,
    ),
}


@pytest.mark.parametrize("case", BESIDE)
def test_what_counts_beside_the_content_is_fixed_to_the_byte(unpack, case):
    kind, package, count = BESIDE[case]
    unpack(kind, package, p=RULES | {"max_package_overhead_bytes": count})
    less = RULES | {"max_package_overhead_bytes": count - 1}
    unpack.refused("T_FORMAT", kind, package, why="besides the content", p=less)


def test_a_decoder_gets_no_more_than_the_window_of_the_rules(unpack):
    def xz(size: int) -> bytes:
        return lzma.compress(USUAL, filters=[{"id": lzma.FILTER_LZMA2, "preset": 0, "dict_size": size}])

    def zst(log: int) -> bytes:
        pack = zstd.ZstdCompressor(options={zstd.CompressionParameter.window_log: log})
        return pack.compress(USUAL, pack.FLUSH_BLOCK) + pack.flush()  # without the size, which would shrink the window

    assert RULES["max_window_log"] == 27
    assert unpack("tar", xz(128 * MIB)) == unpack("tar", zst(27)) == (formats.tree(FILES), 2)
    unpack.refused("T_FORMAT", "tar", xz(192 * MIB), why="Memory usage limit")
    unpack.refused("T_FORMAT", "tar", zst(28), why="a window of")
    smaller = RULES | {"max_window_log": 20}
    assert unpack("tar", xz(MIB), p=smaller) == unpack("tar", zst(20), p=smaller) == (formats.tree(FILES), 2)
    for size in (MIB + MIB // 2, 2 * MIB):  # the two next sizes that xz can state
        unpack.refused("T_FORMAT", "tar", xz(size), why="Memory usage limit", p=smaller)
    unpack.refused("T_FORMAT", "tar", zst(21), why="a window of", p=smaller)
    # The bound is the one of the rules, also above the 2**27 bytes at which libzstd stops when nobody tells it more.
    assert unpack("tar", zst(28), p=RULES | {"max_window_log": 28}) == (formats.tree(FILES), 2)


def sized(window: int) -> bytes:
    """A frame of zstd that states the size of its content, and beside it a window by the byte `window`."""
    frame = zstd.compress(USUAL)
    assert frame[4] == 0x60, "one segment, whose size stands in two bytes"
    return frame[:4] + bytes([0x80, window]) + struct.pack("<L", len(USUAL)) + frame[7:]


def test_the_window_of_zstd_is_read_from_the_frame_and_not_left_to_the_decoder(unpack):
    """libzstd decodes a frame at once if it has the whole of it and room for the stated content, and then never asks
    how large the window is. So the answer would depend on how the bytes of the file arrive."""
    most, over = sized(17 << 3), sized(17 << 3 | 1)  # 2**27 bytes, and an eighth more
    assert unpack("tar", most) == unpack("deb", deb(b"data.tar.zst", most)) == (formats.tree(FILES), 2)
    for package in (over, sized(18 << 3), sized(21 << 3)):
        unpack.refused("T_FORMAT", "tar", package, why="a window of")
        unpack.refused("T_FORMAT", "deb", deb(b"data.tar.zst", package), why="a window of")
    for before in (0, 3, 6, 10, 100, len(over)):  # so many bytes of the frame come with the first piece of the file
        unpack.refused("T_FORMAT", "tar", skip(MIB - 8 - before) + over, why="a window of")
    # In a frame of one segment the size of the content is the window, wherever a number of a dictionary leaves it.
    one = zstd.compress(USUAL)
    assert 1 << 12 < len(USUAL) <= 1 << 13
    assert unpack("tar", one, p=RULES | {"max_window_log": 13}) == (formats.tree(FILES), 2)
    unpack.refused("T_FORMAT", "tar", one, why="a window of", p=RULES | {"max_window_log": 12})
    # A size in two bytes stands there less 256: one byte above the bound reads as 3,841 until they are added.
    fits, above = (zstd.compress((A + END).ljust(size, b"\0")) for size in (1 << 12, (1 << 12) + 1))
    assert above[4:7] == b"\x60" + struct.pack("<H", 4097 - 256)
    assert unpack("tar", fits, p=RULES | {"max_window_log": 12})[0] == formats.tree({"a": b"A"})
    unpack.refused("T_FORMAT", "tar", above, why="a window of 4097", p=RULES | {"max_window_log": 12})
    assert unpack("tar", one[:4] + b"\x62\0\0" + one[5:]) == (formats.tree(FILES), 2)  # the number 0 names none
    named = one[:4] + b"\x62\7\0" + one[5:]
    unpack.refused("T_FORMAT", "tar", named, why="a window of", p=RULES | {"max_window_log": 12})
    unpack.refused("T_FORMAT", "tar", named, why="compressed data:")  # nobody has that dictionary


def frame(descriptor: int, content: bytes = USUAL, window: int = 0x18, stated: int | None = None) -> bytes:
    """A frame of zstd under this descriptor, with all that it announces: the byte of a window unless the frame has one
    segment, the number 0 of no dictionary in as many bytes as it says, the size of the content and a checksum."""
    pack = zstd.ZstdCompressor(options={zstd.CompressionParameter.checksum_flag: 1})
    usual = pack.compress(content, pack.FLUSH_BLOCK) + pack.flush()
    assert usual[4] == 4, "a window byte, no size, and a checksum"
    single, wide = descriptor & 0x20, descriptor >> 6
    size = len(content) if stated is None else stated
    number = (size - 256 * (wide == 1)).to_bytes((1, 2, 4, 8)[wide], "little") if single or wide else b""
    head = bytes([descriptor]) + (b"" if single else bytes([window])) + bytes((0, 1, 2, 4)[descriptor & 3]) + number
    return usual[:4] + head + usual[6 : len(usual) - (0 if descriptor & 4 else 4)]


def test_a_frame_of_zstd_is_read_under_every_descriptor(unpack):
    """Its eight bits say where the size of the window stands. The fourth is reserved, and the decoder refuses it."""
    fits, tight, least = (RULES | {"max_window_log": log} for log in (13, 12, 10))
    assert 1 << 12 < len(USUAL) <= 1 << 13
    for descriptor in (bits for bits in range(256) if not bits & 0x08):
        if descriptor & 0xE0 == 0x20:  # one segment whose size has one byte: a second stream, the last 200 zeros
            package = frame(0, A[:-200], window=0) + frame(descriptor, A[-200:])
            assert unpack("tar", package, p=least)[0] == formats.tree({"a": b"A"})
            continue
        size = len(USUAL) if descriptor & 0x20 else 1 << 13  # of the content, or by the window byte 0x18
        assert unpack("tar", frame(descriptor), p=fits) == (formats.tree(FILES), 2)
        unpack.refused("T_FORMAT", "tar", frame(descriptor), why=f"a window of {size} bytes", p=tight)
    for descriptor in (0x08, 0x68):
        unpack.refused("T_FORMAT", "tar", frame(descriptor), why="compressed data:")


def test_the_window_byte_of_zstd_is_worked_out_as_the_rfc_says(unpack):
    least = RULES | {"max_window_log": 10}
    assert unpack("tar", frame(0, A, window=0), p=least)[0] == formats.tree({"a": b"A"})
    for byte in range(1, 256):
        base = 1 << 10 + (byte >> 3)
        size = base + base // 8 * (byte & 7)
        unpack.refused("T_FORMAT", "tar", frame(0, window=byte), why=f"a window of {size} bytes", p=least)


def test_the_size_of_one_segment_is_read_in_all_its_bytes(unpack):
    """The frames state more than they hold, which the decoder would find at their end. The window comes first."""
    for descriptor, size, log in ((0x60, 0xFFFE + 256, 16), (0xA0, 0x04030201, 26), (0xE0, 0x0807060504030201, 27)):
        package, bound = frame(descriptor, stated=size), RULES | {"max_window_log": log}
        unpack.refused("T_FORMAT", "tar", package, why=f"a window of {size} bytes", p=bound)


def test_the_longest_header_of_zstd_is_there_before_its_window_is_judged(unpack, monkeypatch):
    monkeypatch.setattr(tree, "CHUNK", 16)  # the last of its 17 bytes comes with the second piece of the file
    size = 0x0807060504030201
    unpack.refused("T_FORMAT", "tar", frame(0xE3, stated=size), why=f"a window of {size} bytes")


@pytest.mark.parametrize("size", [3, 513])
def test_no_answer_depends_on_how_a_file_is_cut_into_pieces(unpack, monkeypatch, size):
    """A decoder may answer by what it has at hand, as the one of zstd did for a window. So every case above is read
    once more in pieces that cut each field and each block somewhere else."""
    monkeypatch.setattr(tree, "CHUNK", size)
    for kind, bad in (("deb", BAD_DEBS), ("tar", BAD_TARS), ("apk", BAD_ZIPS)):
        for why, package in bad.values():
            unpack.refused("T_FORMAT", kind, package, why=why)
    for kind, good in (("tar", GOOD_TARS), ("apk", GOOD_ZIPS)):
        for package, files in good.values():
            assert unpack(kind, package)[0] == formats.tree(files)
    for ending, pack in PACK.items():
        assert unpack("deb", deb(b"data.tar" + ending, pack(USUAL))) == (formats.tree(FILES), 2)


# --- The program -----------------------------------------------------------------------------------------------------


def test_one_file_is_a_tree_with_one_entry(unpack):
    assert unpack("file", b"weights", path="bf16") == (formats.tree({"bf16": b"weights"}), 0)
    assert unpack("file", b"", path="empty") == (b"empty\x000\n", 0)
    unpack.refused("T_SIZE", "file", b"weights", path="bf16", limit=len(b"bf16\x007\nweight"))
    unpack.refused("T_FORMAT", "file", b"weights", path="../bf16")
    unpack.refused("T_FORMAT", "file", b"weights", why="path b''")  # no path is given
    half = json.loads('"\\ud800"')  # half a character, which JSON can carry and UTF-8 cannot
    unpack.refused("T_FORMAT", "file", b"weights", path=half, why="not UTF-8")


def test_the_program_prints_one_line(tmp_path):
    said = []

    def run(*arguments) -> tuple[int, str]:
        command = [sys.executable, "-m", "nomon.tree", "testnet", *map(str, arguments)]
        done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
        said.append(done.stderr)
        return done.returncode, done.stdout

    package, out = tmp_path / "package", tmp_path / "out"
    package.write_bytes(deb(b"data.tar.xz", lzma.compress(USUAL)))
    status, line = run("deb", package, out, MIB)
    stream = formats.tree(FILES)
    assert (status, out.read_bytes()) == (0, stream)
    assert json.loads(line) == {
        "bytes": len(stream),
        "code": "ok",
        "links_left_out": 2,
        "sha256": sha256(stream).hexdigest(),
    }
    nothing = {"bytes": None, "links_left_out": None, "sha256": None}
    status, line = run("deb", package, out, 9)
    assert (status, json.loads(line), out.exists()) == (0, nothing | {"code": "T_SIZE"}, False)
    assert said == ["", "T_SIZE: the tree is over the limit\n"], "the reason is for the log, and the line for the task"
    status, line = run("tar", package, out, MIB)
    assert (status, json.loads(line)) == (0, nothing | {"code": "T_FORMAT"})
    status, line = run("file", package, out, MIB)  # a single file, and no path for it
    assert (status, json.loads(line), out.exists()) == (0, nothing | {"code": "T_FORMAT"}, False)
    status, line = run("deb", package, tmp_path / "no folder" / "out", MIB)
    assert (status, line) == (1, ""), "a failure of the host is no answer about the package"
    link = tmp_path / "another name"
    link.symlink_to(package)
    status, line = run("deb", package, link, MIB)
    assert (status, line, package.stat().st_size > 0) == (1, "", True), "the package is never its own output"


def test_only_the_decoders_decide_beside_our_own_code():
    """The hash of tree.py stands in every task, and those of spec/ and rules.toml in every round. Another module that
    decides a byte would be covered by none of them."""
    code = ast.parse(Path(tree.__file__).read_text())
    names = {node.module or "" for node in ast.walk(code) if isinstance(node, ast.ImportFrom)}
    ours = {name for name in names if name.startswith(("nomon", "spec"))}
    assert ours == {"spec.codes", "spec.formats", "spec.params"}
    assert not {"tarfile", "zipfile", "gzip", "shutil"} & set(vars(tree))
