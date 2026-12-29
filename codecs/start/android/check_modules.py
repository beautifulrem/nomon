"""Refuse modules that import or export anything outside docs/engine.md section 2, or use floating point.

    python3 check_modules.py MODULE.wasm...

Prints one line of JSON per module with its raw and zstd-19 byte sizes and structural counts.
"""

import json
import sys
from compression import zstd
from pathlib import Path

HOST = {"input_len", "read", "write", "output_len", "read_output"}
TYPE, IMPORT, FUNCTION, TABLE, MEMORY, GLOBAL, EXPORT, START, ELEMENT, CODE, DATA = range(1, 12)
FLOAT_TYPES = {0x7D, 0x7C}  # f32, f64

# Scalar opcodes that touch floating point: f32/f64 load/store, const, arithmetic, comparisons, conversions.
# Note: 0xAC (i64.extend_i32_s) and 0xAD (i64.extend_i32_u) are pure-integer conversions.
FLOAT_OPS = (
    set(range(0x2A, 0x2C))  # f32.load, f64.load
    | set(range(0x38, 0x3A))  # f32.store, f64.store
    | set(range(0x43, 0x45))  # f32.const, f64.const
    | set(range(0x5B, 0x67))  # f32/f64 comparisons
    | set(range(0x8B, 0xA7))  # f32/f64 unary & binary ops
    | set(range(0xA8, 0xAC))  # i32.trunc_f*
    | set(range(0xAE, 0xB2))  # i64.trunc_f*
    | set(range(0xB2, 0xC0))  # f32/f64.convert_i*, demote, promote, reinterpret
)
# 0xFD SIMD128 sub-opcodes that touch f32x4 or f64x2.
FLOAT_SIMD = (
    {19, 20, 31, 32, 33, 34}  # f32x4/f64x2 splat, extract_lane, replace_lane
    | set(range(65, 77))  # f32x4/f64x2 comparisons
    | {94, 95, 103, 104, 105, 106, 116, 117, 122, 148}  # f32x4/f64x2 demote, promote, ceil, floor, trunc, nearest
    | set(range(224, 256))  # f32x4.*, f64x2.*, trunc_sat_f*, convert_*_f*
)


class Reader:
    def __init__(self, data: bytes):
        self.data, self.at = data, 0

    def take(self, count: int) -> bytes:
        if self.at + count > len(self.data):
            sys.exit("truncated WebAssembly section")
        self.at += count
        return self.data[self.at - count : self.at]

    def u8(self) -> int:
        return self.take(1)[0]

    def number(self) -> int:
        value = shift = 0
        while True:
            byte = self.u8()
            value |= (byte & 127) << shift
            shift += 7
            if byte < 128:
                return value

    def snumber(self) -> int:
        value = shift = 0
        while True:
            byte = self.u8()
            value |= (byte & 127) << shift
            shift += 7
            if byte < 128:
                if byte & 0x40:
                    value -= 1 << shift
                return value

    def name(self) -> str:
        return self.take(self.number()).decode()


def sections(module: bytes):
    if module[:8] != b"\0asm\1\0\0\0":
        sys.exit("not a WebAssembly module")
    reader = Reader(module[8:])
    while reader.at < len(reader.data):
        kind = reader.number()
        yield kind, Reader(reader.take(reader.number()))


def check_types_no_float(section: Reader, path: Path) -> None:
    for _ in range(section.number()):
        if section.u8() != 0x60:
            sys.exit(f"{path}: non-func type")
        for _ in range(section.number()):
            if section.u8() in FLOAT_TYPES:
                sys.exit(f"{path}: floating-point parameter type")
        for _ in range(section.number()):
            if section.u8() in FLOAT_TYPES:
                sys.exit(f"{path}: floating-point result type")


def check_globals_no_float(section: Reader, path: Path) -> int:
    count = section.number()
    for _ in range(count):
        vtype = section.u8()
        if vtype in FLOAT_TYPES:
            sys.exit(f"{path}: floating-point global")
        section.u8()  # mutability
        walk_expr(section, path)
    return count


NO_NUM_OPS = {0x00, 0x01, 0x05, 0x0F, 0x1A, 0x1B, 0xD1, *range(0x45, 0xC5)}
ONE_NUM_OPS = {0x0C, 0x0D, 0x10, 0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x3F, 0x40, 0xD0, 0xD2}
TWO_NUM_OPS = {0x11, *range(0x28, 0x3F)}
MISC_TWO_NUM = {8, 10, 12}
MISC_ONE_NUM = {9, 11, 13, 14, 15, 16, 17}
SIMD_MEM_OPS = {*range(12), 92, 93}
SIMD_LANE_MEM_OPS = set(range(84, 92))
SIMD_LANE_OPS = set(range(21, 35))


def walk_misc(body: Reader, path: Path) -> None:
    sub = body.number()
    if sub < 8:
        sys.exit(f"{path}: floating-point trunc_sat opcode 0xfc {sub}")
    for _ in range(2 if sub in MISC_TWO_NUM else 1 if sub in MISC_ONE_NUM else 0):
        body.number()


def walk_simd(body: Reader, path: Path) -> None:
    sub = body.number()
    if sub in FLOAT_SIMD or sub > 255:  # relaxed SIMD, whose results differ between processors
        sys.exit(f"{path}: floating-point SIMD opcode 0xfd {sub}")
    if sub in SIMD_MEM_OPS:
        body.number()
        body.number()
    elif sub in SIMD_LANE_MEM_OPS:
        body.number()
        body.number()
        body.u8()
    elif sub in (12, 13):
        body.take(16)
    elif sub in SIMD_LANE_OPS:
        body.u8()


def walk_expr(body: Reader, path: Path) -> None:
    depth = 1
    while depth > 0:
        op = body.u8()
        if op in FLOAT_OPS:
            sys.exit(f"{path}: floating-point opcode {op:#x}")
        if op in (0x02, 0x03, 0x04):
            bt = body.snumber()
            if bt in (-3, -4):
                sys.exit(f"{path}: floating-point block type")
            depth += 1
        elif op == 0x0B:
            depth -= 1
        elif op in ONE_NUM_OPS:
            body.number()
        elif op in TWO_NUM_OPS:
            body.number()
            body.number()
        elif op == 0x0E:
            for _ in range(body.number() + 1):
                body.number()
        elif op == 0x1C:
            if any(body.u8() in FLOAT_TYPES for _ in range(body.number())):
                sys.exit(f"{path}: floating-point select")
        elif op in (0x41, 0x42):
            body.snumber()
        elif op == 0xFC:
            walk_misc(body, path)
        elif op == 0xFD:
            walk_simd(body, path)
        elif op not in NO_NUM_OPS:  # without its operands the walk would lose its place
            sys.exit(f"{path}: unknown opcode {op:#x}")


def check_code(section: Reader, path: Path) -> int:
    most = 0
    for _ in range(section.number()):
        body = Reader(section.take(section.number()))
        count = 0
        for _ in range(body.number()):
            n = body.number()
            vtype = body.u8()
            if vtype in FLOAT_TYPES:
                sys.exit(f"{path}: floating-point local")
            count += n
        most = max(most, count)
        walk_expr(body, path)
        if body.at != len(body.data):
            sys.exit(f"{path}: trailing bytes in function body")
    return most


def imports(section: Reader):
    for _ in range(section.number()):
        yield section.name(), section.name(), section.u8()
        section.number()


def exports(section: Reader):
    for _ in range(section.number()):
        yield section.name()
        section.u8()
        section.number()


def needs(path: Path) -> dict:
    module = path.read_bytes()
    parts = {kind: section for kind, section in sections(module) if kind != 0}
    if START in parts:
        sys.exit(f"{path}: start section is forbidden")
    check_types_no_float(parts[TYPE], path)
    if IMPORT in parts:
        for source, name, kind in imports(parts[IMPORT]):
            if (source, kind) != ("nomon", 0) or name not in HOST:
                sys.exit(f"{path}: imports {source}.{name}")
    offers = sorted(exports(parts[EXPORT]))
    if offers != ["memory", "nomon_run"]:
        sys.exit(f"{path}: exports {offers}")
    table_entries = 0
    if TABLE in parts:
        if parts[TABLE].number() != 1:
            sys.exit(f"{path}: several tables")
        parts[TABLE].take(2)
        table_entries = parts[TABLE].number()
    globals_count = check_globals_no_float(parts[GLOBAL], path) if GLOBAL in parts else 0
    locals_most = check_code(parts[CODE], path)
    return {
        "module": path.name,
        "bytes": len(module),
        "zstd19": len(zstd.compress(module, 19)),
        "functions": parts[FUNCTION].number(),
        "locals": locals_most,
        "table_entries": table_entries,
        "globals": globals_count,
        "floats": 0,
    }


if __name__ == "__main__":
    for argument in sys.argv[1:]:
        print(json.dumps(needs(Path(argument))))
