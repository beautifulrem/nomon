"""Write the test vectors: what each rule answers to fixed inputs.

    uv run vectors/make.py    writes vectors/<function>.jsonl

A line is one case: {"fn", "id", "in", "v"} and either "out" or "error". An error is a reason code, or "invalid" where no
code exists. The parameters are those of rules.toml for testnet. tests/test_vectors.py fails when a rule answers
differently from the files, so a changed rule shows up as a changed line.
"""

import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from spec import entries, formats, steering, tasks
from spec.codes import Refused
from spec.params import load, sources

P = load("testnet")
DAY = 86_400
CUTOFF = 1_798_300_000
BLOCK, HASH, COMMIT = "cd" * 32, "ab" * 32, "0123456789abcdef0123456789abcdef01234567"
HOTKEY = "5FEcjV2ajPK2aeBy6xmQAWqViMX3sD7xixqS46yP8c7L8pHZ"


def raw(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def draw(i):
    drawn = tasks.order(i["candidates"], i["block_hash"])
    return {domain: [[r["project"], r["source"], r["version_new"]] for r in rows] for domain, rows in drawn.items()}


def fix(i):
    outcomes = {(domain, position): (code, size) for domain, position, code, size in i["outcomes"]}
    state = tasks.fix(tasks.order(i["candidates"], i["block_hash"]), outcomes, i["cutoff_time"], P)
    passed = {domain: [[k, v] for k, v in codes.items()] for domain, codes in state["passed"].items()}
    return state | {"passed": passed, "needed": list(state["needed"]) if state["needed"] else None}


def starts(i):
    past = {(entry, domain): size for entry, domain, size in i["queue"]}
    running = [tuple(pair) for pair in i["running"]]
    got = entries.starts(list(past), running, set(i["holders"]), i["round_bytes"], past, i["tests_left"], P)
    return [list(pair) for pair in got]


def manifest(i):
    data = i["text"].encode()
    formats.load("manifest", data, P["max_manifest_bytes"])
    return formats.digest("manifest", data)


FUNCTIONS = {
    "decode": lambda i: formats.decode(bytes.fromhex(i["hex"]), 1_000),
    "digest": lambda i: formats.digest(i["name"], bytes.fromhex(i["hex"])),
    "tagged": lambda i: formats.tagged(i["kind"], *i["parts"]),
    "read_text": lambda i: list(formats.read_text(i["text"])),
    "manifest": manifest,
    "read_preference": lambda i: formats.read_preference(i["text"]),
    "season_at": lambda i: steering.season_at(i["block"], i["first"], P),
    "snapshot_blocks": lambda i: steering.snapshot_blocks(i["season"], i["first"], P),
    "tree": lambda i: formats.tree({path: bytes.fromhex(content) for path, content in i["files"]}).hex(),
    "project": lambda i: tasks.project(i["source"], i["name"], i["addresses"]),
    "eligible": lambda i: tasks.eligible(i["candidate"], i["cutoff_time"], P),
    "order": draw,
    "fix": fix,
    "is_entry": lambda i: int(entries.is_entry(i["fields"])),
    "enter": lambda i: entries.enter(
        i["fields"], i["registered"] == 1, i["entered"] == 1, i["cutoff_time"], i["block_seconds"], P
    ),
    "licensed": lambda i: entries.licensed(i["licence"], i["text_bytes"]),
    "open_claim": lambda i: list(
        entries.open_claim(bytes.fromhex(i["content"]), i["drand_round"], i["last_moment"], i["hotkey"])
    ),
    "order_entries": lambda i: [
        row["hotkey"] for row in entries.order(i["rows"], dict(enumerate(i["cutoff_hashes"])), i["team"])
    ],
    "starts": starts,
    "sample_offset": lambda i: tasks.sample_offset(i["block_hash"], i["project"], i["revision"], i["length"], P),
}


def answer(fn: str, given) -> dict:
    try:
        return {"out": FUNCTIONS[fn](given)}
    except Refused as e:
        return {"error": e.code}
    except ValueError:
        return {"error": "invalid"}


# --- Cases -----------------------------------------------------------------------------------------------------------

JSON = [
    '{"a":{"e":"ü\\n\\"\\\\\\u0001/"},"b":[1,-2,null],"v":1}',
    '{"v":9007199254740991}',
    '{"v":-9007199254740991}',
    '{"v":9007199254740992}',
    "[]",
    '""',
    "null",
    '{"v":1}\n',
    ' {"v":1}',
    '{"v": 1}',
    '{"v":1.0}',
    '{"v":1e0}',
    '{"v":-0}',
    '{"v":01}',
    '{"v":NaN}',
    '{"v":true}',
    '{"v":1,"a":2}',
    '{"v":1,"v":1}',
    '{"a":"\\u0061"}',
    '{"a":"\\/"}',
    '{"a":"\\ud800"}',
    '{"a":"\\u000A"}',
    '{"é":1}',
    '\ufeff{"v":1}',
    "",
    "[" * 900,
    '"' + "a" * 998 + '"',
    '"' + "a" * 999 + '"',
]

ADDRESSES = [
    "https://example.org",
    "https://example.org:8443/a/b-c_d~e.f%20",
    f"https://huggingface.co/someone/codec/resolve/{COMMIT}",
    f"https://raw.githubusercontent.com/someone/codec/{COMMIT}/bundle",
    "https://" + "a" * 292,
    "https://" + "a" * 293,
    "https://notgithub.com/someone/codec",
    "https://huggingface.co/someone/codec/resolve/main",
    "https://github.com/someone/codec/raw/main/bundle",
    "https://api.github.com/x",
    "http://example.org",
    "https://user@example.org",
    "https://example.org/",
    "https://example.org/a//b",
    "https://example.org/a/../b",
    "https://example.org/.",
    "https://example.org/a?b=c",
    "https://example.org/a#b",
    "https://example.org/a b",
    "https://example.org/ü",
    "https://EXAMPLE.org/a",
    "https://-example.org/a",
    "https://example-/a",
    "https://[::1]/a",
    "https://example.org\\@evil.org/a",
    "https://",
]

TEXTS = [
    *(f"n1r|{letters}|{HASH}|{HOTKEY}|https://example.org" for letters in ("a", "n", "w", "an", "aw", "nw", "anw")),
    *(f"n1r|{letters}|{HASH}|{HOTKEY}|https://example.org" for letters in ("", "wn", "nn", "x", "N")),
    *(f"n1r|n|{HASH}|{HOTKEY}|{address}" for address in ADDRESSES),
    f"n1r|n|{HASH.upper()}|{HOTKEY}|https://example.org",
    f"n1r|n|{HASH[1:]}|{HOTKEY}|https://example.org",
    f"n1r|n|{HASH}|{HOTKEY[:-1]}|https://example.org",
    f"n1r|n|{HASH}|{HOTKEY[:-1]}0|https://example.org",
    f"n1r|n|{HASH}|{HOTKEY}|https://example.org|x",
    f"n1r|n|{HASH}|{HOTKEY}|https://example.org\n",
    f"n1r|n|{HASH}|{HOTKEY}",
    f"n1c|{HASH}",
    f"n1c|{HASH}|",
    f"n1l|17|{HASH}|{BLOCK}",
    f"n1l|17|{HASH}",
    f"n1t|0|{HASH}",
    f"n1t|9007199254740991|{HASH}",
    f"n1t|9007199254740992|{HASH}",
    f"n1t|01|{HASH}",
    f"n1t|-1|{HASH}",
    f"n1t|+1|{HASH}",
    f"n1t|١|{HASH}",
    f"n1s|17|{HASH}",
    f"n2r|n|{HASH}|{HOTKEY}|https://example.org",
    f"n10r|n|{HASH}",
    "n1x|1",
    "n1r",
    "N1r|n",
    "",
    "hello|world",
]

MANIFEST = {
    "build": {"command": "make", "image": f"docker.io/library/rust@sha256:{HASH}"},
    "domains": "nw",
    "files": {name: {"sha256": HASH, "size": 1000} for name in ("LICENSE", "pack.wasm", "unpack.wasm")},
    "hotkey": HOTKEY,
    "licence": "Apache-2.0",
    "name": "example codec",
    "source": {"commit": COMMIT, "url": "https://github.com/someone/codec"},
    "terms": 1,
    "v": 1,
}
MANIFESTS = [
    raw(MANIFEST),
    raw(MANIFEST) + "\n",
    json.dumps(MANIFEST),
    raw(MANIFEST | {"name": "a" * 1_000}),
    raw(MANIFEST | {"name": "a" * 1_001}),
    raw(MANIFEST | {"name": "a" * 70_000}),
    *(raw({k: v for k, v in MANIFEST.items() if k != key}) for key in MANIFEST),
    *(
        raw(MANIFEST | change)
        for change in (
            {"extra": 1},
            {"v": 2},
            {"v": "1"},
            {"terms": -1},
            {"terms": True},
            {"terms": 1.5},
            {"domains": "wn"},
            {"domains": None},
            {"name": ""},
            {"name": "a\nb"},
            {"name": "ü"},
            {"hotkey": "4" + HOTKEY[1:]},
            {"files": MANIFEST["files"] | {"README": {"sha256": HASH, "size": 1}}},
            {"files": MANIFEST["files"] | {"LICENSE": {"sha256": HASH, "size": -1}}},
            {"files": MANIFEST["files"] | {"LICENSE": {"sha256": HASH}}},
            {"files": {"pack.wasm": MANIFEST["files"]["pack.wasm"]}},
            {"source": {"commit": "main", "url": "https://github.com/someone/codec"}},
            {"source": {"commit": COMMIT, "url": "git://github.com/someone/codec"}},
            {"build": {"command": "make", "image": "rust:latest"}},
        )
    ),
]

PREFERENCE = (
    f"nomon preference 1\nnetwork {HASH}\nnetuid 7\nnonce 3\nuntil 8800000\nnative 200000\nandroid 0\nweights 800000"
)
PREFERENCES = [
    PREFERENCE,
    PREFERENCE.replace("200000", "0").replace("800000", "0"),
    PREFERENCE.replace("native 200000", "native 200001"),
    PREFERENCE.replace("nonce 3", "nonce 9007199254740991"),
    PREFERENCE.replace("nonce 3", "nonce 9007199254740992"),
    PREFERENCE.replace("nonce 3", "nonce 9007199254740992").replace("weights", "firmware"),
    PREFERENCE.replace("nonce 3", "nonce 03"),
    PREFERENCE.replace("android 0", "android -1"),
    PREFERENCE.replace("android 0\n", ""),
    PREFERENCE.replace("native 200000\nandroid 0", "android 0\nnative 200000"),
    PREFERENCE.replace("weights", "firmware"),
    PREFERENCE + "\nnative 0",
    PREFERENCE.replace("preference 1", "preference 2"),
    PREFERENCE.replace(HASH, "0x" + HASH),
    PREFERENCE + "\n",
    PREFERENCE.replace("\n", "\r\n"),
    f"<Bytes>{PREFERENCE}</Bytes>",
    "",
]

PATHS = [
    "a",
    "a/b",
    "é",
    "a" * 1024,
    "a" * 1025,
    "",
    "/a",
    "a/",
    "a//b",
    ".",
    "./a",
    "a/..",
    "..a",
    "a\0b",
    "a\nb",
    " ",
]
TREES = [
    [],
    [["b", "32"], ["a/c", "0a31"], ["a.c", ""], ["é", "ff"], ["z", "00"]],
    *([[path, "00"]] for path in PATHS),
]

PROJECTS = [
    ("debian", "ripgrep", ["https://github.com/BurntSushi/ripgrep"]),
    ("debian", "x", ["https://example.org", "https://github.com/A/B.git"]),
    ("pypi", "x", ["git@gitlab.com:A/B.git"]),
    ("pypi", "x", ["git+https://codeberg.org/A/B"]),
    ("pypi", "x", ["https://www.github.com/A/B/tree/main/sub#readme"]),
    ("pypi", "x", ["https://github.com/sponsors/A", "https://github.com/A/B"]),
    ("pypi", "x", ["https://github.com/A"]),
    ("debian", "X", []),
    ("debian", "x", ["https://notgithub.com/A/B"]),
    ("debian", "x", ["https://github.com.evil.org/A/B"]),
    ("debian", "x", ["https://evil.org/github.com/A/B"]),
    ("huggingface", "Some-Org/Model-1", []),
    ("huggingface", "Some-Org/Model-2", ["https://github.com/A/B"]),
    ("sn127", "Some-Org/Model-1", []),
]


def candidate(name, source, domain, **change) -> dict:
    row = {
        "domain": domain,
        "first_seen": CUTOFF + 15,
        "licence": "MIT",
        "new_files": [["https://example.org/new", 10, HASH, "computed"]],
        "old_files": [["https://example.org/old", 10, BLOCK, "computed"]],
        "platform": "linux-arm64",
        "project": name,
        "project_since": CUTOFF - 1_000 * DAY,
        "published": CUTOFF + 10,
        "published_from": "test",
        "source": source,
        "v": 1,
        "version_new": "2",
        "version_old": "1",
    }
    return row | change


FLOOR, YOUNG = P["project_min_days"] * DAY, P["young_project_days"] * DAY
ELIGIBLE = [
    candidate("a", source, domain, **change)
    for source, domain, change in (
        ("debian", "native", {}),
        ("debian", "native", {"published": CUTOFF + 1}),
        ("debian", "native", {"published": CUTOFF}),
        ("debian", "native", {"first_seen": CUTOFF + 1}),
        ("debian", "native", {"first_seen": CUTOFF}),
        ("debian", "native", {"project_since": CUTOFF - FLOOR}),
        ("debian", "native", {"project_since": CUTOFF - FLOOR + 1}),
        ("debian", "android", {}),
        ("somewhere", "native", {}),
        ("sn127", "weights", {}),
    )
]


USED = ("domain", "project", "project_since", "published", "source", "version_new")  # all that a selection looks at


def supply(rng: random.Random) -> list[dict]:
    """A mixed day: some projects twice, some young, one subnet with many models."""
    rows = []
    for domain, names in sources().items():
        for source in names:
            for i in range(rng.randrange(18, 34)):
                project = source if source == "sn127" else f"{domain}:{rng.randrange(60)}"
                since = CUTOFF - rng.choice([FLOOR, YOUNG - 1, YOUNG, 1_000 * DAY])
                when = CUTOFF + rng.randrange(1, 1_000)
                change = {"published": when, "project_since": since, "version_new": f"{i}.{rng.randrange(9)}"}
                row = candidate(project, source, domain, **change)
                rows.append({key: row[key] for key in USED})
    return rows


def rounds() -> list[dict]:
    """Whole selections: every outcome that `fix` can ask for is given, and one case each stops half way."""
    cases = []
    for seed in range(12):
        rng = random.Random(seed)
        given = {"candidates": supply(rng), "block_hash": f"{rng.getrandbits(256):064x}", "cutoff_time": CUTOFF}
        outcomes = []
        for domain, rows in tasks.order(given["candidates"], given["block_hash"]).items():
            for position in range(len(rows)):
                size = rng.choice([1_000, P["large_task_bytes"], P["large_task_bytes"] + 1, P["max_task_bytes"] + 1])
                code = rng.choice(["ok"] * (12 if seed % 3 else 3) + ["T_GONE", "T_FORMAT", "T_SAME", "T_SIZE"])
                outcomes.append([domain, position, code, size if code == "ok" else None])
        cases.append(given | {"outcomes": outcomes})
        cases.append(given | {"outcomes": outcomes[: rng.randrange(20)]})
    return cases


CLAIM = formats.write_text("r", "nw", HASH, HOTKEY, "https://example.org/codec/7")
DRAND = 35_165_546  # published at CUTOFF + 2
SEALED = DRAND + P["sealed_rounds"] * P["round_blocks"] * 12 // entries.DRAND_SECONDS
TEXTS_OF_A_VALIDATOR = [
    formats.write_text("l", 17, HASH, HASH),
    formats.write_text("t", 17, HASH),
    formats.write_text("s", 17, HASH),
]


def raw_field(text: str) -> list:
    return ["raw", text.encode().hex(), None]


ENTER = [
    {"fields": fields, "registered": registered, "entered": entered, "cutoff_time": CUTOFF + 2, "block_seconds": 12}
    for fields, registered, entered in (
        ([["sealed", "00", SEALED]], 1, 0),
        ([["sealed", "00", SEALED - 1]], 1, 0),
        ([["sealed", "00", SEALED - 1]], 1, 1),
        ([["sealed", "00", SEALED]], 1, 1),
        ([["sealed", "00", SEALED]], 0, 0),
        ([], 0, 1),
        ([], 1, 0),
        ([["sealed", "00", SEALED]] * 2, 1, 0),
        ([raw_field(CLAIM)], 1, 0),
        ([["other", "", None]], 1, 0),
    )
]
OPENED = [
    {"content": content.hex(), "drand_round": drand, "last_moment": CUTOFF + 2, "hotkey": HOTKEY}
    for content, drand in (
        (CLAIM.encode(), DRAND),
        (CLAIM.encode(), DRAND + 1),
        (b"", DRAND + 1),
        (b"", DRAND),
        (b"\xff", DRAND),
        (CLAIM.encode() + b"\n", DRAND),
        (b"n2" + CLAIM.encode()[2:], DRAND),
        (b"n2t|17|" + HASH.encode(), DRAND),
        (CLAIM.replace(HOTKEY, "5HVzgSQboUhPe2ZceVRg3PkaNhFGG1j6KdXfBvGewxWu6jHp").encode(), DRAND),
        (TEXTS_OF_A_VALIDATOR[1].encode(), DRAND),
    )
]

LICENSED = [
    *((licence, 11_357) for licence in entries.LICENCES),
    ("MIT", 1),
    ("MIT", P["max_manifest_bytes"]),
    ("MIT", 0),
    ("MIT", None),
    ("GPL-3.0-only", 35_149),
    ("AGPL-3.0-only", 34_523),
    ("CC-BY-NC-4.0", 19_000),
    ("Proprietary", 1_000),
    ("mit", 1_000),
    ("MIT ", 1_000),
    ("MIT OR Apache-2.0", 11_357),
    ("Apache-2.0 WITH LLVM-exception", 11_357),
    ("", 1_000),
]


def queues() -> list[dict]:
    """Runs with little room, with one test left, with a quiet domain, and with nothing else in them."""
    cases = []
    for seed in range(20):
        rng = random.Random(seed)
        size = {domain: rng.choice([0, 1, 2, 3, 4]) * 10**9 // 2 for domain in formats.DOMAINS}
        queue = [[str(n), rng.choice(formats.DOMAINS), rng.randrange(6) * 10**9] for n in range(rng.randrange(1, 9))]
        cases.append(
            {
                "queue": queue,
                "running": [[f"r{n}", rng.choice(formats.DOMAINS)] for n in range(rng.choice([0, 0, 1, 4, 12]))],
                "holders": [domain for domain in formats.DOMAINS if rng.random() < 0.5],
                "round_bytes": size,
                "tests_left": {domain: rng.choice([0, 1, 100]) for domain in formats.DOMAINS},
            }
        )
    return cases


N = P["sample_bytes"]
CASES = {
    "decode": [{"hex": text.encode().hex()} for text in JSON] + [{"hex": b'{"a":"'.hex() + "ff" + b'"}'.hex()}],
    "digest": [{"name": name, "hex": raw({"v": 1}).encode().hex()} for name in formats.FILES]
    + [{"name": "rules", "hex": ""}],
    "tagged": [
        {"kind": "seen", "parts": [HOTKEY, HASH]},
        {"kind": "tie", "parts": [BLOCK, HOTKEY]},
        {"kind": "select", "parts": [BLOCK, "native", "debian", "github.com/burntsushi/ripgrep"]},
        {"kind": "sample", "parts": [BLOCK, "huggingface:some-org", COMMIT]},
    ],
    "read_text": [{"text": text} for text in TEXTS],
    "manifest": [{"text": text} for text in MANIFESTS],
    "read_preference": [{"text": text} for text in PREFERENCES],
    "season_at": [{"block": block, "first": 8_734_300} for block in (8_734_299, 8_734_300, 8_755_899, 8_755_900)],
    "snapshot_blocks": [{"season": season, "first": 8_734_300} for season in range(3)],
    "tree": [{"files": files} for files in TREES],
    "project": [{"source": s, "name": n, "addresses": a} for s, n, a in PROJECTS],
    "eligible": [{"candidate": row, "cutoff_time": CUTOFF} for row in ELIGIBLE],
    "order": [{"candidates": supply(random.Random(seed)), "block_hash": f"{seed:064x}"} for seed in range(4)]
    + [{"candidates": [], "block_hash": BLOCK}, {"candidates": [], "block_hash": "0x" + BLOCK}],
    "fix": rounds(),
    "is_entry": [
        {"fields": fields}
        for fields in (
            [raw_field(text) for text in TEXTS_OF_A_VALIDATOR],
            [raw_field(TEXTS_OF_A_VALIDATOR[0])],
            [raw_field(TEXTS_OF_A_VALIDATOR[0]), raw_field("hello")],
            [raw_field(CLAIM)],
            [["raw", "ff", None]],
            [["sealed", "00", DRAND]],
            [["other", "", None]],
            [],
        )
    ],
    "enter": ENTER,
    "licensed": [{"licence": licence, "text_bytes": size} for licence, size in LICENSED],
    "open_claim": OPENED,
    "order_entries": [
        {
            "rows": [
                {"hotkey": hotkey, "block": block, "cutoff_round": n}
                for hotkey, block, n in (
                    ("c", 10, 0),
                    ("a", 10, 0),
                    ("b", 9, 0),
                    ("t2", 1, 0),
                    ("t1", 2, 0),
                    ("d", 11, 1),
                )
            ],
            "cutoff_hashes": hashes,
            "team": ["t1", "t2"],
        }
        for hashes in ([HASH, BLOCK], [BLOCK, HASH])
    ],
    "starts": queues(),
    "sample_offset": [
        {"block_hash": BLOCK, "project": "huggingface:some-org", "revision": COMMIT, "length": length}
        for length in (N - 1, N, N + 3, N + 4, 10 * N, 10**12)
    ],
}


def lines(fn: str) -> list[bytes]:
    return [
        formats.encode({"fn": fn, "id": f"{fn}-{n}", "in": given, "v": 1, **answer(fn, given)})
        for n, given in enumerate(CASES[fn])
    ]


if __name__ == "__main__":
    for fn in CASES:
        (HERE / f"{fn}.jsonl").write_bytes(b"\n".join(lines(fn)) + b"\n")
    print(sum(map(len, CASES.values())), "vectors")
