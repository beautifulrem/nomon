"""Canonical bytes and hashes of everything that miners, stakers and validators exchange.

docs/formats.md explains each format. The tables below are the exact keys and types, as data.
"""

import hashlib
import json
import re
from itertools import combinations, pairwise
from pathlib import Path
from typing import Any

from .codes import CODES, Refused
from .params import PPM, RULES, SPEC_DIR, domains

DOMAINS = list(domains())
MAX_INTEGER = 2**53 - 1  # the largest that every JSON reader keeps exactly

# --- Types -----------------------------------------------------------------------------------------------------------

RANGES = {
    "one": (1, 1),
    "flag": (0, 1),
    "ppm": (0, PPM),
    "int": (0, MAX_INTEGER),
    "signed": (-MAX_INTEGER, MAX_INTEGER),
}
INT, HASH, ACCOUNT = "0|[1-9][0-9]{0,15}", "[0-9a-f]{64}", "5[1-9A-HJ-NP-Za-km-z]{47}"
PATTERNS = {
    "hash": HASH,
    "commit": "[0-9a-f]{40}|[0-9a-f]{64}",
    "signature": "[0-9a-f]{128}",
    "image": f"[a-z0-9./:_-]+@sha256:{HASH}",
    "account": ACCOUNT,
    "entry": f"{ACCOUNT}:({INT})|start:({'|'.join(DOMAINS)})",
    "big": "0|[1-9][0-9]{0,999}",
    "text": "[ -~]{1,1000}",
    "signed text": "[\n -~]+",
    "link": "https://[!-~]{1,2000}",
    "domain": "|".join(DOMAINS),
    # One letter for each domain, in alphabetical order.
    "letters": "|".join(
        "".join(c) for n in range(1, len(DOMAINS) + 1) for c in combinations(sorted(d[0] for d in DOMAINS), n)
    ),
    "code": "|".join(["ok", *CODES]),
    "file": "[a-z_.]{1,64}",
    "operator": "[A-Za-z0-9]{1,64}",
    "state": "committed|readable|fetched|admitted|waiting|testing|record|expired|refused",
    "round state": "published|missed|void",
    "role": "challenger|holder|previous|start",
    "event": "start|record|gain|end",
    "job": "pack|unpack|check",
    "receiver": "outside|team|burned",
    "origin": "log|remark",
    "source of hash": "computed|stated",
}

# A name of a type; "x?" may be null. [x] is a list of x, [x, y] a list of exactly these two. {"<x>": y} is a map from x
# to y, {"?": x} may be null, and any other {...} an object with exactly these keys.
PART = {"sha256": "hash", "size": "int"}
VERSIONS = {"version_new": "text", "version_old": "text"}
STATED = ["link", "int?", "hash?", "source of hash"]
KNOWN = ["link", "int", "hash", "source of hash"]
TASK_ROW = {
    "domain": "domain",
    "first_seen": "int",
    "index": "int",
    "licence": "text",
    "links_left_out": "int",
    "new_files": [KNOWN],
    "new_tree_bytes": "int",
    "new_tree_sha256": "hash",
    "old_files": [KNOWN],
    "old_tree_bytes": "int",
    "old_tree_sha256": "hash",
    "platform": "text",
    "position": "int",
    "project": "text",
    "published": "int",
    "published_from": "text",
    "sample_offset": "int?",
    "source": "text",
    "tree_tool": "hash",
    **VERSIONS,
}
RESULT_ROW = {
    "code": "code",
    "cost": "int?",
    "domain": "domain",
    "entry": "entry",
    "fuel_pack": "big?",
    "fuel_unpack": "big?",
    "index": "int",
    "output_sha256": "hash?",
    "patch_bytes": "int?",
    "patch_sha256": "hash?",
    "role": "role",
    "round": "int",
    "saving_ppm": "signed?",
    "v": "one",
}
FILES: dict[str, Any] = {
    "manifest": {
        "build": {"command": "text", "image": "image"},
        "domains": "letters",
        "files": {"LICENSE": PART, "pack.wasm": PART, "unpack.wasm": PART},
        "hotkey": "account",
        "licence": "text",
        "name": "text",
        "source": {"commit": "commit", "url": "link"},
        "terms": "int",
        "v": "one",
    },
    "round": {
        "corrects": "hash?",
        "cutoff_block": "int",
        "cutoff_hash": "hash",
        "files": {"<file>": "hash"},
        "netuid": "int",
        "network": "text",
        "own": "hash?",
        "plan_block": "int?",
        "previous": "hash?",
        "previous_chain": "hash?",
        "reason": "code?",
        "round": "int",
        "rules": "hash",
        "runner": "hash?",
        "selection_block": "int?",
        "selection_hash": "hash?",
        "spec": "hash",
        "state": "round state",
        "v": "one",
        "wasmtime": "text?",
    },
    "tasks": {
        "passed": [
            {
                "code": "code",
                "domain": "domain",
                "found_sha256": "hash?",
                "new_files": [STATED],
                "old_files": [STATED],
                "position": "int",
                "project": "text",
                "source": "text",
                **VERSIONS,
            }
        ],
        "tasks": [TASK_ROW],
        "v": "one",
    },
    "results": [RESULT_ROW],
    "receipt": {
        "bundle": "hash",
        "charged_bytes": "int",
        "entry_rules": "hash",
        "fuel": "hash",
        "netuid": "int",
        "network": "text",
        "result": {k: v for k, v in RESULT_ROW.items() if k != "v"},
        "rules": "hash",
        "runner": "hash?",
        "spec": "hash",
        "task": TASK_ROW,
        "terms": "int?",
        "v": "one",
        "wasmtime": "text",
    },
    "measured": [
        {
            "domain": "domain",
            "entry": "entry",
            "fuel_pack": "big?",
            "fuel_unpack": "big?",
            "index": "int",
            "machine": "text",
            "pack_ms": "int?",
            "pack_peak_bytes": "int?",
            "round": "int",
            "unpack_ms": "int?",
            "unpack_peak_bytes": "int?",
            "v": "one",
        }
    ],
    "evidence": [
        {
            "domain": "domain",
            "entry": "entry",
            "proven_ppm": "ppm",
            "rival": "entry",
            "rounds": "int",
            "start_ppm": "int",
            "start_wealth": {"<big>": {"<big>": "big"}},
            "start_wealth_peak": {"<big>": "big"},
            "state": "state",
            "tasks": "int",
            "test": "int",
            "v": "one",
            "wealth": {"<big>": {"<big>": "big"}},
            "wealth_peak": {"<big>": "big"},
        }
    ],
    "records": [
        {
            "bundle": "hash?",
            "credit_ppm": "int?",
            "decay_ppb": "int?",
            "domain": "domain",
            "entry": "entry",
            "gain_ppm": "ppm?",
            "hotkey": "account?",
            "kind": "event",
            "previous": "hash?",
            "reason": "code?",
            "round": "int",
            "sequence": "int",
            "v": "one",
        }
    ],
    "state": {
        "domains": {
            "<domain>": {
                "charged": {"<big>": "int"},
                "entries": [
                    {
                        "bundle": "hash",
                        "cutoff_round": "int",
                        "entry": "entry",
                        "grows": "int",
                        "hotkey": "account",
                        "place": ["int", "int", "hash"],
                        "reason": "code?",
                        "rules": "hash",
                        "season": "int",
                        "sealed": [["int", "int", "int"]],
                        "state": "state",
                        "waited": "int",
                    }
                ],
                "line": [
                    {
                        "bundle": "hash",
                        "entry": "entry",
                        "gains": [["int", "int", "int"]],
                        "hotkey": "account?",
                        "proven_ppm": "int",
                        "spent_ppm": "int",
                    }
                ],
                "recent": [["int", "int", "int"]],
                "waited": "int?",
            }
        },
        "previous": "hash?",
        "round": "int?",
        "sequence": "int",
        "v": "one",
    },
    "candidates": [
        {
            "domain": "domain",
            "first_seen": "int",
            "licence": "text",
            "new_files": [STATED],
            "old_files": [STATED],
            "platform": "text",
            "project": "text",
            "project_since": "int",
            "published": "int",
            "published_from": "text",
            "source": "text",
            "v": "one",
            **VERSIONS,
        }
    ],
    "bundles": [
        {
            "block": "int",
            "block_hash": "hash",
            "charged_bytes": "int?",
            "cutoff_round": "int",
            "domains": "letters?",
            "entry": "entry",
            "hotkey": "account",
            "manifest": "hash?",
            "mirror": "link?",
            "reason": "code?",
            "rules": "hash",
            "state": "state",
            "team": "flag",
            "v": "one",
        }
    ],
    "signed": {"coldkey": "account", "signature": "signature", "text": "signed text", "v": "one"},
    "preferences": [
        {
            "block": "int",
            "coldkey": "account",
            "origin": "origin",
            "previous": "hash?",
            "sequence": "int",
            "signature": "signature?",
            "text": "signed text",
            "v": "one",
        }
    ],
    "stakes": {
        "blocks": [["int", "hash"]] * 3,
        "claims": {"<domain>": "ppm"},
        "excluded": ["account"],
        "rows": [{"alpha": "big", "coldkey": "account", "mines": ["domain"], "sequence": "int?"}],
        "season": "int",
        "support": {"<domain>": "big"},
        "total": "big",
        "v": "one",
    },
    "weights": [
        {
            "block": "int",
            "mechanism": "int",
            "round": "int",
            "rows": [["account", "ppm", "receiver"]],
            "v": "one",
            "version_key": "int",
        }
    ]
    * 2,
    "chain": [
        {
            "block": "int",
            "hotkey": "account",
            "mechanism": "int",
            "planned": "int",
            "returned": "int",
            "uid": "int",
            "v": "one",
        }
    ],
    "job": {
        "expect": "hash?",
        "inputs": [{"file": "file", "sha256": "hash"}],
        "kind": "job",
        "limits": {"compile_ms": "int", "fuel": "big", "memory": "int", "output": "int", "wall_ms": "int"},
        "module": {"file": "file", "sha256": "hash"},
        "rules": "hash",
        "v": "one",
    },
    "result": {
        "code": "code",
        "compile_ms": "int?",
        "compressed": "int?",
        "fuel": "big?",
        "machine": "text",
        "memory": "int?",
        "output": {"?": PART},
        "run_ms": "int?",
        "v": "one",
        "wasmtime": "text",
    },
    "score": {
        "bundle": "hash?",
        "charged_bytes": "int?",
        "code": "code",
        "cost": "int?",
        "domain": "domain?",
        "fuel": "hash",
        "fuel_pack": "big?",
        "fuel_unpack": "big?",
        "jail": "flag",
        "machine": "text",
        "new_tree_bytes": "int?",
        "new_tree_sha256": "hash?",
        "old_tree_bytes": "int?",
        "old_tree_sha256": "hash?",
        "output_sha256": "hash?",
        "pack_ms": "int?",
        "pack_peak_bytes": "int?",
        "patch_bytes": "int?",
        "patch_sha256": "hash?",
        "rules": "hash",
        "spec": "hash",
        "tree_tool": "hash",
        "unpack_ms": "int?",
        "unpack_peak_bytes": "int?",
        "v": "one",
        "wasmtime": "text",
    },
    "fuel": {
        "host": {"byte": "int", "call": "int"},
        "memory_grow_page": "int",
        "ops": {"<operator>": "int"},
        "v": "one",
    },
}
RESULT_NUMBERS = ("cost", "fuel_pack", "fuel_unpack", "output_sha256", "patch_bytes", "patch_sha256")
# What the rows of a list are sorted by, without two that are equal.
ORDER = {
    "results": ("round", "domain", "index", "entry"),
    "measured": ("round", "domain", "index", "entry"),
    "evidence": ("domain", "entry", "rival"),
    "records": ("sequence",),
    "candidates": ("domain", "source", "project", "version_new"),
    "bundles": ("block", "hotkey"),
    "preferences": ("sequence",),
    "weights": ("mechanism",),
    "chain": ("mechanism", "uid"),
    "tasks.tasks": ("domain", "index"),
    "tasks.passed": ("domain", "position"),
    "stakes.rows": ("coldkey",),
    "weights.rows": (0,),
}


# Files that come from a miner or a staker, and why a wrong one is refused.
HANDED_IN = {"manifest": "B_MANIFEST", "signed": "P_FORMAT"}


def fits(kind: str, value) -> bool:
    """Whether a value is of a type that has a name."""
    if kind.endswith("?"):
        return value is None or fits(kind[:-1], value)
    if kind in RANGES:
        low, high = RANGES[kind]
        return type(value) is int and low <= value <= high
    return isinstance(value, str) and re.fullmatch(PATTERNS[kind], value) is not None


def check(kind, value, where: str = "value") -> None:
    """Raise ValueError with the place of the first value that does not have its type."""
    if isinstance(kind, str):
        good, inner = fits(kind, value), []
    elif "?" in kind:
        good, inner = True, [] if value is None else [(kind["?"], value, where)]
    elif isinstance(kind, list):
        good = isinstance(value, list) and len(kind) in (1, len(value))
        inner = [(kind[i % len(kind)], v, f"{where}[{i}]") for i, v in enumerate(value)] if good else []
    elif (key := next(iter(kind))).startswith("<"):
        good = isinstance(value, dict) and all(fits(key[1:-1], k) for k in value)
        inner = [(kind[key], v, f"{where}.{k}") for k, v in value.items()] if good else []
    else:
        good = isinstance(value, dict) and value.keys() == kind.keys()
        inner = [(kind[k], v, f"{where}.{k}") for k, v in value.items()] if good else []
    if not good:
        raise ValueError(f"{where} is not {kind if isinstance(kind, str) else 'of the right form'}")
    for part in inner:
        check(*part)


def _check_order(name: str, value) -> None:
    lists = [(name, value)]
    if isinstance(value, dict):
        lists = [(f"{name}.{key}", inner) for key, inner in value.items()]
    elif name == "weights":
        lists += [("weights.rows", plan["rows"]) for plan in value]
    for place, rows in lists:
        if place in ORDER:
            keys = [tuple(row[k] for k in ORDER[place]) for row in rows]
            if any(a >= b for a, b in pairwise(keys)):
                raise ValueError(f"{place} is not sorted, or has a row twice")


def _check_meaning(name: str, value) -> None:
    """What one key demands of another."""
    if name == "job":
        needs = {"pack": (2, False), "unpack": (2, True), "check": (0, False)}[value["kind"]]
        if (len(value["inputs"]), value["expect"] is not None) != needs:
            raise ValueError("job does not have what its kind needs")
    elif name == "result":
        if value["code"] != "ok" and any(value[key] is not None for key in ("compressed", "fuel", "output")):
            raise ValueError("result of a failed job has numbers")
    elif name in ("results", "receipt", "score"):
        rows = value if name == "results" else [value if name == "score" else value["result"]]
        for row in rows:
            if {row[key] is None for key in RESULT_NUMBERS} != {row["code"] != "ok"}:
                raise ValueError(f"{name}: a failed job has no numbers, every other one has all")
    elif name == "preferences":
        for row in value:
            if (row["signature"] is None) != (row["origin"] == "remark"):
                raise ValueError("preferences: what the chain has signed has no signature here, all else has one")
    if name in ("candidates", "tasks", "receipt"):
        rows = (
            value
            if name == "candidates"
            else [*value["tasks"], *value["passed"]]
            if name == "tasks"
            else [value["task"]]
        )
        if any(not (row["new_files"] and row["old_files"]) for row in rows):
            raise ValueError(f"{name}: every task and candidate needs old and new files")
    if name == "tasks":
        projects = [(row["domain"], row["project"]) for row in value["tasks"]]
        if len(projects) != len(set(projects)):
            raise ValueError("tasks: two tasks from one project in one evaluation")


def _check_file(name: str, value) -> None:
    check(FILES[name], value)
    _check_order(name, value)
    _check_meaning(name, value)


# --- Bytes and hashes ------------------------------------------------------------------------------------------------


def _check_plain(value) -> None:
    if isinstance(value, dict):
        if not all(isinstance(key, str) and key.isascii() for key in value):
            raise ValueError("a key is not ASCII")
        for v in value.values():
            _check_plain(v)
    elif isinstance(value, list):
        for v in value:
            _check_plain(v)
    elif value is not None and not isinstance(value, str) and not (type(value) is int and abs(value) <= MAX_INTEGER):
        raise ValueError(f"{type(value).__name__} is not allowed, or an integer is too large")


def encode(value) -> bytes:
    """The only allowed JSON form. For these values it is the same as RFC 8785."""
    _check_plain(value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def decode(data: bytes, limit: int):
    """Read JSON and refuse every form but the canonical one, by writing it again."""
    if len(data) > limit:
        raise ValueError(f"{len(data)} bytes, the limit is {limit}")
    try:
        value = json.loads(data.decode())
        same = encode(value) == data
    except RecursionError:
        raise ValueError("nested too deeply") from None
    if not same:
        raise ValueError("not in canonical form")
    return value


def dump(name: str, value) -> bytes:
    """Bytes of the file `name`.json."""
    _check_file(name, value)
    return encode(value)


def load(name: str, data: bytes, limit: int):
    """Read the file `name`.json. What others hand in is refused for a listed reason, our own files are just wrong."""
    try:
        value = decode(data, limit)
        _check_file(name, value)
    except ValueError as e:
        if name in HANDED_IN:
            raise Refused(HANDED_IN[name], str(e)) from e
        raise
    return value


def tagged(kind: str, *parts: str) -> str:
    """SHA-256 of several texts under a prefix, so that one kind of hash is never accepted as another."""
    return hashlib.sha256("\n".join((f"nomon:{kind}:1", *parts)).encode()).hexdigest()


def digest(name: str, data: bytes) -> str:
    """Hash of the file `name`, over exactly its bytes."""
    return hashlib.sha256(f"nomon:{name}:1\n".encode() + data).hexdigest()


def rules_hash(path: Path = RULES) -> str:
    """Hash of a `rules.toml` file (`rules` and `entry_rules` in round records, bundles and receipts)."""
    return digest("rules", path.read_bytes())


def spec_hash(folder: Path = SPEC_DIR) -> str:
    """Hash of the executable specification directory (`spec` in round records and receipts)."""
    files = {
        p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*.py") if "__pycache__" not in p.parts
    }
    return digest("spec", tree(files))


# --- Texts on chain --------------------------------------------------------------------------------------------------

ADDRESS_BYTES = 300
ADDRESS = re.compile(r"https://([a-z0-9]([a-z0-9.-]*[a-z0-9])?)(?::[0-9]{1,5})?((?:/[A-Za-z0-9._~%+=,@:-]+)*)")
# Hosts where a name such as "main" can point to something else tomorrow.
MOVING = ("huggingface.co", "github.com", "githubusercontent.com")

# {letter: types of the fields}. A text is "n1", the letter, and the fields, joined by "|".
TEXTS = {
    "r": ("letters", "hash", "account", "address"),  # claim: domains, manifest, hotkey, base address
    "c": ("hash",),  # hash of a claim that follows later
    "l": ("integer", "hash", "hash"),  # lists of a round: candidates, bundles
    "t": ("integer", "hash"),  # tasks of a round
    "s": ("integer", "hash"),  # what a validator found, before it sees what others found
}


def is_base_address(text: str) -> bool:
    match = ADDRESS.fullmatch(text)
    if match is None or len(text) > ADDRESS_BYTES:
        return False
    host, segments = match[1], match[3].split("/")
    if "." in segments or ".." in segments:
        return False
    moving = any(host == name or host.endswith(f".{name}") for name in MOVING)
    return not moving or any(re.fullmatch("[0-9a-f]{40}", s) for s in segments)


def read_text(text: str) -> tuple:
    """("t", 17, "ab…") from "n1t|17|ab…"."""
    head, *fields = text.split("|")
    if re.fullmatch("n[0-9]{1,9}[a-z]", head) and fields and (head[:2] != "n1" or head[2:] not in TEXTS):
        raise Refused("C_VERSION", head)
    kinds = TEXTS.get(head[2:], ()) if head[:2] == "n1" else ()
    if not kinds or len(fields) != len(kinds):
        raise Refused("C_FORMAT", "not one of our texts")
    out: list = [head[2:]]
    for kind, field in zip(kinds, fields, strict=True):
        if kind == "integer":
            good = re.fullmatch(INT, field) is not None and int(field) <= MAX_INTEGER
        elif kind == "address":
            good = is_base_address(field)
        else:
            good = re.fullmatch(PATTERNS[kind], field) is not None
        if not good:
            raise Refused("C_FORMAT", f"wrong {kind}")
        out.append(int(field) if kind == "integer" else field)
    return tuple(out)


def write_text(letter: str, *fields) -> str:
    text = "|".join((f"n1{letter}", *map(str, fields)))
    read_text(text)
    return text


# --- Preference of a staker ------------------------------------------------------------------------------------------

PREFERENCE = re.compile(
    "\n".join(
        [
            "nomon preference 1",
            f"network (?P<network>{HASH})",
            *(f"{name} (?P<{name}>{INT})" for name in ("netuid", "nonce", "until")),
        ]
    )
    + f"(?P<shares>(?:\n[a-z]+ (?:{INT}))*)"
)


def read_preference(text: str) -> dict:
    match = PREFERENCE.fullmatch(text)
    if match is None:
        raise Refused("P_FORMAT", "not the text of a preference")
    numbers = {name: int(match[name]) for name in ("netuid", "nonce", "until")}
    if max(numbers.values()) > MAX_INTEGER:
        raise Refused("P_FORMAT", "a number is too large")
    shares = [line.split() for line in match["shares"].splitlines() if line]
    names = [name for name, _ in shares]
    if unknown := set(names) - set(DOMAINS):
        raise Refused("P_DOMAIN", ", ".join(sorted(unknown)))
    if names != DOMAINS:
        raise Refused("P_FORMAT", f"the domains have to be {', '.join(DOMAINS)}, each once and in this order")
    domains = {name: int(ppm) for name, ppm in shares}
    if sum(domains.values()) > PPM:
        raise Refused("P_SHARES", f"{sum(domains.values())} ppm")
    return {"network": match["network"], **numbers, "domains": domains}


def write_preference(network: str, netuid: int, nonce: int, until: int, domains: dict[str, int]) -> str:
    head = {"network": network, "netuid": netuid, "nonce": nonce, "until": until}
    text = "\n".join(["nomon preference 1", *(f"{name} {value}" for name, value in (head | domains).items())])
    read_preference(text)
    return text


# --- Tree of files ---------------------------------------------------------------------------------------------------

PATH_BYTES = 1_024


def tree_head(path: str, size: int) -> bytes:
    """What stands before the content of one file in a tree stream."""
    try:
        name = path.encode()
    except UnicodeEncodeError:
        raise Refused("T_FORMAT", "a path is not UTF-8") from None
    if len(name) > PATH_BYTES or b"\0" in name or {"", ".", ".."} & set(path.split("/")):
        raise Refused("T_FORMAT", f"path {name[:80]!r}")
    return name + b"\0" + str(size).encode() + b"\n"


def tree(files: dict[str, bytes]) -> bytes:
    """A small folder as one sequence of bytes. nomon/tree.py does the same for large ones, from file to file."""
    heads = {path: tree_head(path, len(content)) for path, content in files.items()}
    return b"".join(heads[path] + files[path] for path in sorted(files, key=str.encode))
