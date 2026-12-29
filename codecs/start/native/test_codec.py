"""Small made-up trees go through the codec. The pairs of the domain study are too large for the repository;
research/wasm-cost/native runs those.

    uv run pytest codecs/start/native                     builds the programs, the modules and the runner, and tries them
    NOMON_RUNNER=path uv run pytest codecs/start/native   the same with another build of the runner

No test is skipped: without a runner the modules would go untried, so the tests build the one of this repository.
"""

import hashlib
import io
import json
import lzma
import os
import struct
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path

import pytest

from spec import formats

HERE = Path(__file__).resolve().parent
MANIFEST = HERE.parents[2] / "runner/Cargo.toml"
RUNNER = os.environ.get("NOMON_RUNNER") or str(MANIFEST.parent / "target/debug/nomon-runner")


def noise(name, size):
    """Bytes that look random and are the same everywhere."""
    return hashlib.shake_256(name.encode()).digest(size)


# --- An ARM64 library as compiler and linker write it ----------------------------------------------------------------

COUNT = 600  # functions, and as many pieces of data that they use
BSS = 1 << 16  # memory without bytes in the file
BASE = 0x10000  # address minus place in the file
CODE, READ, WRITE, DEBUG = 6, 2, 3, 0  # flags of sections
PLAIN = (0xD2800000, 0x8B010000, 0xAA0003E0, 0xF9400FE0, 0xB9401BE8, 0xA9BF7BFD, 0xF100001F, 0x1E604008)
NOP = 0xD503201F
WITH_ADDRESS = (("bl",), ("adrp", "add"), ("adrp", "ldr"), ("adr",), ("cbz",), ("tbz",))
SECTIONS = [
    ".rodata",
    ".gcc_except_table",
    ".text",
    ".eh_frame",
    ".eh_frame_hdr",
    ".rela.dyn",
    ".relr.dyn",
    ".data",
    ".data.rel.ro",
    ".bss",
    ".comment",
    ".symtab",
    ".strtab",
    ".shstrtab",
]


def body(name):
    """The code of a function. An instruction is a number, or its form, a register and the name that it points to."""
    code = [0xA9BF7BFD]
    for i, b in enumerate(noise(name, 20 + noise(name, 1)[0] // 4)):
        register, target = b % 8, (b * 131 + i * 17) % COUNT
        if b % 4:
            code.append(PLAIN[register] | b % 29)
        else:
            for form in WITH_ADDRESS[b // 4 % 6]:
                code.append((form, register, f"{'f' if form == 'bl' else 'd'}{target:03}"))
    return [*code, 0xD65F03C0]


def assemble(code, at, address):
    words = []
    for i, word in enumerate(code):
        if not isinstance(word, int):
            form, register, target = word
            pc, to = at + 4 * i, address[target]
            way = to - pc if form == "adr" else (to >> 12) - (pc >> 12)
            split = (way & 3) << 29 | (way >> 2 & 0x7FFFF) << 5 | register
            word = {
                "bl": 0x94000000 | (to - pc) // 4 & 0x3FFFFFF,
                "adr": 0x10000000 | split,
                "adrp": 0x90000000 | split,
                "add": 0x91000000 | (to & 0xFFF) << 10 | register << 5 | register,
                "ldr": 0xF9400000 | (to & 0xFFF) >> 3 << 10 | register << 5 | register,
                "cbz": 0xB4000060 | register,
                "tbz": 0x36000060 | register,
            }[form]
        words.append(word)
    return struct.pack(f"<{len(words)}I", *words)


def padded(code):
    return code + struct.pack("<I", NOP) * (-len(code) % 16 // 4)


def frames(functions, address):
    """.eh_frame: one common record, then for each function its address, its size and its exception table."""
    out = struct.pack("<II", 24, 0) + b"\1zPLR\0\4\x78\x1e\7\x9b" + bytes(4) + b"\x1b\x1b\0\0\0"
    for i, (name, code) in enumerate(functions.items()):
        here = address[".eh_frame"] + len(out)
        out += struct.pack("<IIiIB", 20, len(out) + 4, address[name] - here - 8, 4 * len(code), 4)
        out += struct.pack("<i3x", address[".gcc_except_table"] + 4 * i - here - 17)
    return out


def frame_index(functions, address):
    here, records = address[".eh_frame_hdr"], address[".eh_frame"]
    rows = sorted((address[name] - here, records + 28 + 24 * i - here) for i, name in enumerate(functions))
    head = struct.pack("<4BiI", 1, 0x1B, 3, 0x3B, records - here - 4, len(rows))
    return head + b"".join(struct.pack("<ii", *row) for row in rows)


def contents(functions, data, symbols, address):
    """{section: (type, flags, bytes)}. `symbols` has the name of each function in the symbol table."""
    pointers = [address[name] for name in functions][::3] + [address[".bss"] + BSS // 2]
    strings, table = b"\0", bytes(24)
    for name, code in functions.items():
        place = SECTIONS.index(".text") + 1
        table += struct.pack("<IBBHQQ", len(strings), 0x12, 0, place, address[name], 4 * len(code))
        strings += symbols[name].encode() + b"\0"
    relative = [(address[".data"] + 8 * i, 1027, to) for i, to in enumerate(pointers)]
    bits = [(1 << min(63, left)) - 1 << 1 | 1 for left in range(len(pointers) - 1, 0, -63)]
    parts = [
        (1, READ, b"".join(data.values())),
        (1, READ, noise("exceptions", 4 * len(functions))),
        (1, CODE, b"".join(padded(assemble(code, address[name], address)) for name, code in functions.items())),
        (1, READ, frames(functions, address)),
        (1, READ, frame_index(functions, address)),
        (4, READ, b"".join(struct.pack("<QQQ", *row) for row in relative)),
        (19, READ, struct.pack(f"<{1 + len(bits)}Q", address[".data.rel.ro"], *bits)),
        (1, WRITE, struct.pack(f"<{len(pointers)}Q", *pointers)),
        (1, WRITE, struct.pack(f"<{len(pointers)}Q", *reversed(pointers))),
        (8, WRITE, b""),
        (1, DEBUG, b"made up for a test"),
        (2, DEBUG, table),
        (3, DEBUG, strings),
        (3, DEBUG, b"\0" + "\0".join(SECTIONS).encode() + b"\0"),
    ]
    return dict(zip(SECTIONS, parts, strict=True))


def library(functions, data, symbols):
    address = dict.fromkeys([*functions, *data, *SECTIONS], BASE)
    for _ in range(2):  # the first round only finds out how long everything is
        parts, end = contents(functions, data, symbols, address), 64
        for name, (_, _, part) in parts.items():
            address[name] = BASE + end
            end += len(part) + 15 & -16
        for section, pieces in ((".text", {f: 4 * len(code) + 15 & -16 for f, code in functions.items()}),
                                (".rodata", {d: len(piece) for d, piece in data.items()})):  # fmt: skip
            at = address[section]
            for name, size in pieces.items():
                address[name], at = at, at + size

    ident = b"\x7fELF\2\1\1".ljust(16, b"\0")
    out = ident + struct.pack("<HHIQQQIHHHHHH", 3, 183, 1, 0, 0, end, 0, 64, 56, 0, 64, len(parts) + 1, len(parts))
    table, names = bytes(64), parts[".shstrtab"][2]
    for name, (kind, flags, part) in parts.items():
        at, size = address[name] - BASE, BSS if name == ".bss" else len(part)
        out = out.ljust(at, b"\0") + part
        named = names.index(b"\0" + name.encode() + b"\0") + 1
        table += struct.pack("<IIQQQQIIQQ", named, kind, flags, BASE + at if flags else 0, at, size, 0, 0, 8, 0)
    return out.ljust(end, b"\0") + table


def symbol_names(functions, build):
    """Names as Rust writes them. Every build has other hashes. A few functions share a name, as in C."""
    crate, module = noise(build, 5).hex(), int.from_bytes(noise(build, 7))
    path = "6engine7section9relocated" * 4
    names = {
        f: f"_ZN4core{path}4{f}17h{noise(build + f, 8).hex()}E"
        if i % 2
        else f"_RNvNtCs{crate}_{path}4{f}.llvm.{module}"
        for i, f in enumerate(functions)
    }
    return names | dict.fromkeys(("f400", "f401", "f402"), "local_function")


def libraries():
    """Two versions of a library. The new one has other functions and data here and there, so that the rest moves."""
    functions = {f"f{i:03}": body(f"f{i:03}") for i in range(COUNT)}
    data = {f"d{i:03}": noise(f"d{i:03}", 8 * (1 + i % 5)) for i in range(COUNT)}
    old = library(functions, data, symbol_names(functions, "old"))

    called = {word[2] for code in functions.values() for word in code if not isinstance(word, int)}
    del functions[next(name for name in functions if name not in called)]
    for name in sorted(functions, key=lambda f: len(functions[f]))[-9::4]:
        functions[name][30:30] = body("inlined")[:20]
    for name in ("f200", "f210", "f220"):
        code = functions[name]
        code[5], code[6], code[12] = code[6], code[5], 0xCB0A0000
        for i in range(8, len(code), 9):
            code[i] = code[i] ^ 0x030A00 if isinstance(code[i], int) else code[i]
    functions["f300"] = body("written anew")
    functions["f123 new"] = body("new")
    data["d050"] += noise("longer", 24)
    functions = dict(sorted(functions.items()))
    return old, library(functions, data, symbol_names(functions, "new"))


def archive(entries):
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w") as z:
        for name, content in entries.items():
            z.writestr(zipfile.ZipInfo(name), content)
    return file.getvalue()


def update():
    """Old and new tree with every kind of file and of change."""
    old_library, new_library = libraries()
    text = "".join(f"{i}: {noise(str(i), 9).hex()}\n" for i in range(3000)).encode()
    changed = text.replace(b"7: ", b"seven: ")[500:]
    old = {
        "app.apk": archive({"same": text, "changed": text[:9000], "gone": b"x", "lib.so": old_library}),
        "bin/broken": old_library[:9000],
        "bin/library.so": old_library,
        "empty": b"",
        "gone": b"gone",
        "same": noise("same", 5000),
        "text, \u00dcbung.txt": text,
    }
    new = old | {
        "app.apk": archive({"new": b"y" * 99, "changed": changed[:9000], "same": text, "lib.so": new_library}),
        "bin/broken": new_library[:9000],
        "bin/library.so": new_library,
        "new": noise("new", 300),
        "table": struct.pack("<4000I", *(i * i for i in range(4000))),
        "text, \u00dcbung.txt": changed,
    }
    del new["gone"]
    return old, new


def under(folder, tree):
    return {f"{folder}/{path}": content for path, content in tree.items()}


def a_path_that_stays():
    """The new file is its old one with every twelfth byte raised, which leaves no sample of it. Another old file has
    a fifth of the new one byte for byte, and so every sample that the two share."""
    was = noise("stays", 60_000)
    now = bytes((b + (i % 12 == 0)) % 256 for i, b in enumerate(was))
    return {"a": was, "b": now[:12_000] + noise("other", 48_000)}, {"a": now}


UPDATE = update()
CASES = {
    "nothing": ({}, {}),
    "from nothing": ({}, {"a": b"content"}),
    "to nothing": ({"a": b"content"}, {}),
    "no change": ({"a": b"content"}, {"a": b"content"}),
    "a file grows out of nothing": ({"a": b""}, {"a": b"content"}),
    "nothing to gain": ({"a": noise("old", 3000)}, {"a": noise("new", 3000), "b": noise("b", 200)}),
    "the longest path": (
        {"a" * formats.PATH_BYTES: b"old"},
        {"a" * formats.PATH_BYTES: b"new", "b/" * 511 + "bb": b""},
    ),
    "update": UPDATE,
    "a version in every path": (under("tool-1.9", UPDATE[0]), under("tool-1.10", UPDATE[1])),
    "a long stream": ({}, {"long": noise("long", 1_200_000).hex().encode()}),  # above 2 MiB one coder is chosen
    "a path that stays": a_path_that_stays(),
}
LIMITS = {"compile_ms": 120_000, "fuel": str(10**12), "memory": 1 << 30, "wall_ms": 600_000}
SMALL = LIMITS | {"fuel": str(10**10), "memory": 1 << 26}  # enough for the trees of `update`
ENDS = {"ok", "X_FUEL", "X_MEMORY", "X_OUTPUT", "X_TRAP", "X_HASH"}  # how a job may end; the rest blames the host


@pytest.fixture(scope="module", autouse=True)
def built():
    subprocess.run(["make", "native", "modules"], cwd=HERE, check=True, capture_output=True)
    if not os.environ.get("NOMON_RUNNER"):  # cargo knows whether the runner is up to date
        subprocess.run(["cargo", "build", "--locked", "--manifest-path", MANIFEST], check=True, capture_output=True)


def native(kind, first, second, folder):
    for name, content in (("first", first), ("second", second)):
        (folder / name).write_bytes(content)
    subprocess.run([HERE / "build" / kind, folder / "first", folder / "second", folder / "out"], check=True)
    return (folder / "out").read_bytes()


def module(kind, first, second, new, folder, limits=LIMITS):
    """The same with the Wasm module, under the limits of a task: a patch may be as large as the new tree, the tree
    that comes back must have its size. Returns the result of the runner and what the module wrote."""
    folder.mkdir()
    files = {"old": first, "second": second, "module.wasm": (HERE / f"build/{kind}.wasm").read_bytes()}
    for name, content in files.items():
        (folder / name).write_bytes(content)
    entry = {name: {"file": name, "sha256": hashlib.sha256(content).hexdigest()} for name, content in files.items()}
    job = {
        "expect": hashlib.sha256(new).hexdigest() if kind == "unpack" else None,
        "inputs": [entry["old"], entry["second"]],
        "kind": kind,
        "limits": limits | {"output": len(new)},
        "module": entry["module.wasm"],
        "rules": json.loads(subprocess.run([RUNNER, "version"], check=True, capture_output=True).stdout)["fuel"],
        "v": 1,
    }
    (folder / "job.json").write_bytes(formats.dump("job", job))
    (folder / "out").mkdir()
    subprocess.run([RUNNER, "run", folder, folder / "out"], check=False, capture_output=True, timeout=600)
    result = formats.load("result", (folder / "out/result.json").read_bytes(), 100_000)
    return result, (folder / "out/out").read_bytes() if result["code"] == "ok" else None


@pytest.mark.parametrize("case", CASES)
def test_every_file_comes_back(case, tmp_path):
    old, new = map(formats.tree, CASES[case])
    patch = native("pack", old, new, tmp_path)
    assert native("unpack", old, patch, tmp_path) == new


@pytest.mark.parametrize("case", CASES)
def test_a_patch_is_never_larger_than_the_new_tree(case, tmp_path):
    """The runner refuses a longer one (docs/engine.md, section 4), so then the tree itself is the patch."""
    old, new = map(formats.tree, CASES[case])
    assert len(native("pack", old, new, tmp_path)) <= len(new)


@pytest.mark.parametrize("case", CASES)
def test_modules_write_the_same_bytes(case, tmp_path):
    old, new = map(formats.tree, CASES[case])
    patch = native("pack", old, new, tmp_path)
    assert module("pack", old, new, new, tmp_path / "pack")[1] == patch
    assert module("unpack", old, patch, new, tmp_path / "unpack")[1] == new


def test_a_file_under_another_path_is_found_by_its_content(tmp_path):
    """Real trees carry their version in their paths (docs/formats.md, section 4). That may cost the paths and little
    more."""
    cases = ("update", "a version in every path")
    plain, moved = (len(native("pack", *map(formats.tree, CASES[case]), tmp_path)) for case in cases)
    assert moved < plain + 200


def test_the_file_of_the_same_path_is_the_origin_even_if_another_is_more_alike(tmp_path):
    """Likeness is a guess from samples, and a path that stays is none. Paired with the other file, four fifths of the
    new one would be new bytes: 48,000 of them."""
    assert len(native("pack", *map(formats.tree, CASES["a path that stays"]), tmp_path)) < 2000


def test_a_patch_has_the_same_bytes_on_every_system(tmp_path):
    """No compiler, library or processor may change what the packer chooses."""
    patch = native("pack", *map(formats.tree, CASES["update"]), tmp_path)
    assert len(patch) == 29853
    assert hashlib.sha256(patch).hexdigest() == "b649d5199b6149643d0454293b63124a9a026a919d8636770871bca0d291efc5"


# --- Patches that the packer did not write ----------------------------------------------------------------------------

STREAMS, META, DATA_ADD, ZIP_BYTES = 26, 0, 14, 24  # src/streams.h
ZIP_NEW = 2  # src/unpack.cpp
OP_SAME, OP_NEW, OP_PLAIN, OP_ZIP = 0, 1, 2, 3
STORED, LZMA, MIXED = 0, 1, 3


def number(value):
    out = b""
    while value >= 128:
        out, value = out + bytes([value & 127 | 128]), value >> 7
    return out + bytes([value])


def counted(value):
    return number(len(value)) + value


def crafted(streams):
    """A patch with these streams, {number: bytes, or (size that it claims, method, bytes)}."""
    out = b"\0"
    for i in range(STREAMS):
        claimed, method, data = stream if isinstance(stream := streams.get(i, b""), tuple) else (len(stream), 0, stream)
        out += number(claimed) + (bytes([method]) + counted(data) if claimed else b"")
    return out


def zeros(size):
    """Few bytes that LZMA turns into many."""
    return size, LZMA, lzma.compress(bytes(size), check=lzma.CHECK_NONE, preset=0)


def large_dictionary():
    """A stream of one byte whose head asks for a dictionary of 3 GiB. The head of the block is 12 bytes behind that
    of the stream: its fifth byte is the size of the dictionary, and its last four are the check of the others."""
    stream = bytearray(lzma.compress(b"\0", check=lzma.CHECK_NONE, preset=0))
    stream[16] = 39
    stream[20:24] = struct.pack("<I", zlib.crc32(stream[12:20]))
    return 1, LZMA, bytes(stream)


def damaged():
    """{what is wrong: (patch, how the unpacker may end)}. The old tree is that of `update`."""
    old, new = map(formats.tree, CASES["update"])
    same = counted(b"same") + bytes([OP_SAME]) + counted(b"same")
    plain = counted(b"x") + bytes([OP_PLAIN]) + counted(b"same")
    archive = counted(b"x") + bytes([OP_ZIP]) + counted(b"app.apk")
    return {
        "a stream claims 2 GiB": (crafted({META: (2**31 - 1, STORED, b"x")}), {"X_MEMORY", "X_TRAP"}),
        "a stream unfolds to 1 GiB": (crafted({META: zeros(1 << 30)}), {"X_MEMORY"}),
        "a long stream for the slowest coder": (crafted({META: (1 << 22, MIXED, b"x")}), {"X_FUEL"}),
        "more files than the patch has": (crafted({META: number(2**31 - 1)}), {"X_TRAP"}),
        "a file as large as the memory": (
            crafted({META: number(1) + counted(b"x") + bytes([OP_NEW]) + number(2**31 - 1)}),
            {"X_OUTPUT", "X_TRAP"},
        ),
        "one old file again and again": (crafted({META: number(10**6) + same * 10**5}), {"X_OUTPUT"}),
        "a plan of empty steps": (
            crafted(
                {META: number(1) + plain + number(1), **dict.fromkeys(range(DATA_ADD, DATA_ADD + 3), zeros(1 << 26))}
            ),
            {"X_FUEL", "X_MEMORY"},
        ),
        "a ZIP directory outside the archive": (
            crafted({META: number(1) + archive + number(0) * 3 + number(2**31 - 1)}),
            {"X_TRAP"},
        ),
        "an entry of a ZIP directory at a place that 64 bits cannot hold": (
            crafted(
                {
                    META: number(1)
                    + archive
                    + number(100)
                    + number(30)  # 30 bytes beside the entries, of two entries
                    + number(2)
                    + number(0)
                    + number(0) * 2
                    + bytes([ZIP_NEW])
                    + number(0)
                    + number(0)
                    + number(2**64 - 2),  # the second entry, and the largest signed number
                    DATA_ADD: number(0),
                    DATA_ADD + 1: number(30),
                    DATA_ADD + 2: number(0),
                    ZIP_BYTES: bytes(30),
                }
            ),
            {"X_TRAP"},
        ),
        "a dictionary larger than the memory of a job": (crafted({META: large_dictionary()}), {"X_TRAP"}),
        "a number of ten bytes that 64 bits cannot hold": (crafted({META: b"\x80" * 9 + b"\2"}), {"X_TRAP"}),
        "steps that no place in the old file can stand for": (
            crafted(
                {
                    META: number(1) + plain + number(1),
                    DATA_ADD: number(0) * 3,
                    DATA_ADD + 1: number(0) * 2 + number(1),
                    DATA_ADD + 2: number(2**64 - 2) * 2 + number(0),  # twice as far forward as a number can say
                    DATA_ADD + 4: b"y",
                }
            ),
            {"X_TRAP"},
        ),
        "a tree with a size that 64 bits cannot hold": (b"a\0" + b"%d\ny" % (2**64 + 1), {"X_TRAP"}),
        "a tree that is not the new one": (old, {"X_HASH"}),
        "a tree with one byte too many": (b"\1" + new, {"X_OUTPUT"}),
        "neither patch nor tree": (b"no zero byte in it", {"X_TRAP"}),
    }


DAMAGED = damaged()


@pytest.mark.parametrize("what", DAMAGED)
def test_a_patch_from_a_stranger_ends_with_a_code(what, tmp_path):
    """Whatever stands in a patch, the unpacker ends within its limits and never returns a wrong tree."""
    patch, ends = DAMAGED[what]
    old, new = map(formats.tree, CASES["update"])
    result, _ = module("unpack", old, patch, new, tmp_path / "unpack", SMALL)
    assert result["code"] in ends
    assert result["memory"] is None or result["memory"] <= SMALL["memory"]


def test_a_damaged_patch_never_gives_the_new_tree(tmp_path):
    """Cut off or with one byte changed anywhere, a patch gives a code and nothing else. A change may hit a byte that
    nothing reads; then the tree is right, and that is no failure."""
    old, new = map(formats.tree, CASES["update"])
    patch = native("pack", old, new, tmp_path)
    cuts = [patch[:size] for size in (0, 1, 3, len(patch) // 2, len(patch) - 1)]
    flips = [patch[:at] + bytes([patch[at] ^ 1 << at % 8]) + patch[at + 1 :] for at in range(0, len(patch), 997)]
    for i, bad in enumerate(cuts + flips):
        result, _ = module("unpack", old, bad, new, tmp_path / str(i), SMALL)
        assert result["code"] in ENDS, i
        assert result["code"] != "ok" or i >= len(cuts), i
        assert result["memory"] is None or result["memory"] <= SMALL["memory"]


def test_the_packer_ends_with_a_code_when_a_file_is_too_large_for_it(tmp_path):
    """The engine holds both versions of a file in memory. Where they do not fit, the job ends, and nothing hangs."""
    old, new = (formats.tree({"a": noise(name, 40 << 20)}) for name in ("old", "new"))
    result, _ = module("pack", old, new, new, tmp_path / "pack", SMALL)
    assert result["code"] == "X_MEMORY"


def test_a_block_that_the_old_file_holds_twice_costs_its_length_once(tmp_path):
    """The old file holds a block twice, the first time with one other byte. Every step of the search then meets two
    long matches. Comparing them anew at each step took the square of the block: 1 MiB did not end within the 796
    billion fuel that rules.toml gives this task. Here it has an eightieth of that."""
    block = noise("block", 1 << 20)
    almost = block[: 1 << 19] + bytes([block[1 << 19] ^ 1]) + block[(1 << 19) + 1 :]
    old, new = formats.tree({"a": almost + block}), formats.tree({"a": block})
    result, patch = module("pack", old, new, new, tmp_path / "pack", SMALL)
    assert result["code"] == "ok"
    assert len(patch) < 100


@pytest.mark.parametrize("what", [what for what, (_, ends) in DAMAGED.items() if ends == {"X_TRAP"}])
def test_the_native_unpacker_stops_itself_too(what, tmp_path):
    """No sandbox stands between a wrong number and the memory of a native program: where the module stops itself, the
    program must end by itself too, with its own exit code and not with a signal of the system."""
    old = formats.tree(CASES["update"][0])
    with pytest.raises(subprocess.CalledProcessError) as ended:
        native("unpack", old, DAMAGED[what][0], tmp_path)
    assert ended.value.returncode == 1


def test_the_unpacker_adds_no_numbers_of_a_patch_beyond_what_they_hold(tmp_path):
    """The compiler may do anything with a signed sum that does not fit. The sanitizer ends the program at one."""
    flags = "-fsanitize=signed-integer-overflow -fno-sanitize-recover=all"
    command = ["make", f"OUT={tmp_path}/build", f"CXX=c++ {flags}", f"CC=cc {flags}", f"{tmp_path}/build/unpack"]
    subprocess.run(command, cwd=HERE, check=True, capture_output=True)
    (tmp_path / "old").write_bytes(formats.tree(CASES["update"][0]))
    for what, (patch, ends) in DAMAGED.items():
        if ends != {"X_TRAP"}:
            continue
        (tmp_path / "patch").write_bytes(patch)
        run = [tmp_path / "build/unpack", tmp_path / "old", tmp_path / "patch", tmp_path / "out"]
        done = subprocess.run(run, check=False, capture_output=True, text=True)
        assert (done.returncode, done.stderr[:7]) == (1, "error: "), f"{what}: {done.stderr}"


def test_a_native_program_leaves_its_inputs_alone(tmp_path):
    """Opening the output empties it. Named as an input too, it would be read as an empty tree."""
    old, new = map(formats.tree, CASES["update"])
    for name, content in (("first", old), ("second", new)):
        (tmp_path / name).write_bytes(content)
    for out in ("first", "second"):
        command = [HERE / "build/pack", tmp_path / "first", tmp_path / "second", tmp_path / out]
        assert subprocess.run(command, check=False, capture_output=True).returncode == 1
    assert ((tmp_path / "first").read_bytes(), (tmp_path / "second").read_bytes()) == (old, new)


def test_a_damaged_patch_is_refused(tmp_path):
    """The native program has no runner that compares hashes. A tree in place of a patch gives that tree, because a
    tree is a patch too; any other damage must end with an error."""
    old, new = map(formats.tree, CASES["update"])
    patch = native("pack", old, new, tmp_path)
    for damaged in (patch[:3], patch[:-1], patch[: len(patch) // 2], b"X" + patch[1:]):
        with pytest.raises(subprocess.CalledProcessError):
            native("unpack", old, damaged, tmp_path)
    for tree in (b"", old):
        assert native("unpack", old, tree, tmp_path) == tree


def test_brotli_is_built_again_when_its_logarithm_changes():
    """Every file of Brotli is compiled with src/log2.h in front of it."""
    command = ["make", "--dry-run", "--assume-new=src/log2.h", "native", "build/pack.wasm", "build/unpack.wasm"]
    planned = subprocess.run(command, cwd=HERE, check=True, capture_output=True).stdout.decode()
    for program in ("wasm-pack", "wasm-unpack", "native-pack", "native-unpack"):
        assert f"-o build/{program}/brotli/common/constants.o" in planned


@pytest.mark.parametrize("source, name", [("nomon", "clock"), ("wasi_snapshot_preview1", "read")])
def test_a_module_that_imports_anything_else_is_refused(source, name, tmp_path):
    names = b"".join(bytes([len(text)]) + text.encode() for text in (source, name))
    imports = b"\1" + names + b"\0\0"  # one function of type 0
    (tmp_path / "bad.wasm").write_bytes(b"\0asm\1\0\0\0\2" + bytes([len(imports)]) + imports)
    command = [sys.executable, HERE / "check_modules.py", tmp_path / "bad.wasm"]
    checked = subprocess.run(command, check=False, capture_output=True)
    assert checked.returncode == 1 and f"imports {source}.{name}".encode() in checked.stderr
