"""Refuse modules that import or export anything but what docs/engine.md, section 2, allows. Print what the others need of
the limits in rules.toml, one line of JSON for each.

    python3 check_modules.py MODULE.wasm...
"""

import json
import sys
from compression import zstd
from pathlib import Path

HOST = {"input_len", "read", "write", "output_len", "read_output"}
IMPORT, FUNCTION, TABLE, GLOBAL, EXPORT, CODE = 2, 3, 4, 6, 7, 10


class Reader:
    def __init__(self, data):
        self.data, self.at = data, 0

    def bytes(self, count):
        self.at += count
        return self.data[self.at - count : self.at]

    def number(self):
        value = shift = 0
        while True:
            byte = self.bytes(1)[0]
            value |= (byte & 127) << shift
            shift += 7
            if byte < 128:
                return value

    def name(self):
        return self.bytes(self.number()).decode()


def sections(module):
    if module[:8] != b"\0asm\1\0\0\0":
        sys.exit("not a WebAssembly module")
    reader = Reader(module[8:])
    while reader.at < len(reader.data):
        kind = reader.number()
        yield kind, Reader(reader.bytes(reader.number()))


def imports(section):
    for _ in range(section.number()):
        yield section.name(), section.name(), section.bytes(1)[0]
        section.number()


def exports(section):
    for _ in range(section.number()):
        yield section.name()
        section.bytes(1)
        section.number()


def most_locals(section):
    most = 0
    for _ in range(section.number()):
        body = Reader(section.bytes(section.number()))
        count = 0
        for _ in range(body.number()):
            count += body.number()
            body.bytes(1)
        most = max(most, count)
    return most


def needs(path):
    module = path.read_bytes()
    parts = {kind: section for kind, section in sections(module) if kind != 0}
    for source, name, kind in imports(parts[IMPORT]):
        if (source, kind) != ("nomon", 0) or name not in HOST:
            sys.exit(f"{path}: imports {source}.{name}")
    offers = sorted(exports(parts[EXPORT]))
    if offers != ["memory", "nomon_run"]:
        sys.exit(f"{path}: exports {offers}")
    if parts[TABLE].number() != 1:
        sys.exit(f"{path}: several tables")
    parts[TABLE].bytes(2)
    return {
        "module": path.name,
        "bytes": len(module),
        "zstd19": len(zstd.compress(module, 19)),
        "functions": parts[FUNCTION].number(),
        "locals": most_locals(parts[CODE]),
        "table_entries": parts[TABLE].number(),
        "globals": parts[GLOBAL].number(),
    }


if __name__ == "__main__":
    for argument in sys.argv[1:]:
        print(json.dumps(needs(Path(argument))))
