import hashlib
import json
import re
from pathlib import Path

import pytest

from spec import formats
from spec.codes import CODES, Refused
from spec.formats import FILES, decode, digest, dump, encode, load, read_text, rules_hash, spec_hash, write_text

DOC = (Path(__file__).resolve().parent.parent / "docs" / "formats.md").read_text()
HASH = "ab" * 32
HOTKEY = "5FEcjV2ajPK2aeBy6xmQAWqViMX3sD7xixqS46yP8c7L8pHZ"
CLAIM = ("r", "nw", HASH, HOTKEY, "https://example.org/codec/7")


def refused(code, call, *args):
    with pytest.raises(Refused) as e:
        call(*args)
    assert e.value.code == code
    return True


def test_canonical_json_has_exactly_one_form():
    value = {"b": [1, -2, None], "a": {"é": 'ü\n"\\\x01/'}, "v": 1}
    with pytest.raises(ValueError, match="ASCII"):
        encode(value)
    value["a"] = {"e": 'ü\n"\\\x01/'}
    data = encode(value)
    assert data == '{"a":{"e":"ü\\n\\"\\\\\\u0001/"},"b":[1,-2,null],"v":1}'.encode()
    assert decode(data, 1000) == value


@pytest.mark.parametrize(
    "data",
    [
        b'{"v":1}\n',
        b' {"v":1}',
        b'{"v": 1}',
        b'{"v":1.0}',
        b'{"v":1e0}',
        b'{"v":-0}',
        b'{"v":01}',
        b'{"v":NaN}',
        b'{"v":true}',
        b'{"v":9007199254740992}',
        b'{"v":1,"a":2}',
        b'{"v":1,"v":1}',
        b'{"a":"\\u0061"}',
        b'{"a":"\\/"}',
        b'{"a":"\\ud800"}',
        b'{"a":"\\u000A"}',
        b'\xef\xbb\xbf{"v":1}',
        b'{"a":"\xff"}',
        b"",
        b"[" * 200_000,
        b'{"a":' * 100_000 + b"1" + b"}" * 100_000,
        b"1" * 10_000,
    ],
)
def test_every_other_form_is_an_error(data):
    with pytest.raises(ValueError):
        decode(data, 10_000_000)


def test_size_is_checked_before_parsing(monkeypatch):
    monkeypatch.setattr(json, "loads", lambda *_: pytest.fail("parsed"))
    with pytest.raises(ValueError):
        decode(b'{"v":1}', 6)


def test_a_hash_belongs_to_one_type_of_object():
    data = encode({"v": 1})
    assert digest("manifest", data) == hashlib.sha256(b"nomon:manifest:1\n" + data).hexdigest()
    assert digest("tasks", data) != digest("round", data)


def test_texts_on_chain_come_back_unchanged():
    for letter, *fields in (CLAIM, ("c", HASH), ("l", 17, HASH, HASH), ("t", 0, HASH), ("s", 17, HASH)):
        assert read_text(write_text(str(letter), *fields)) == (letter, *fields)


def test_a_claim_fits_on_chain():
    from nomon.chain import _chain_field, seal

    shortest = write_text("r", "n", HASH, HOTKEY, "https://a")
    assert read_text(shortest) == ("r", "n", HASH, HOTKEY, "https://a")
    assert 128 < len(shortest.encode()) <= 512
    assert list(_chain_field("raw", shortest.encode().hex(), None)) == ["BigRaw"]

    longest = "https://" + "a" * 292
    text = write_text("r", "anw", HASH, HOTKEY, longest)
    assert read_text(text) == ("r", "anw", HASH, HOTKEY, longest)
    assert len(text.encode()) == 422
    assert 128 < len(text.encode()) <= 512
    assert list(_chain_field("raw", text.encode().hex(), None)) == ["BigRaw"]

    sealed_bytes = bytes.fromhex(seal(text.encode(), 35_165_546))
    assert len(sealed_bytes) <= 1_024

    for short in (write_text("c", hashlib.sha256(text.encode()).hexdigest()), write_text("t", 17, HASH)):
        assert len(short.encode()) <= 128
        assert list(_chain_field("raw", short.encode().hex(), None)) == [f"Raw{len(short)}"]
    refused("C_FORMAT", write_text, "r", "anw", HASH, HOTKEY, longest + "a")


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("", "C_FORMAT"),
        ("hello", "C_FORMAT"),
        ("n1r", "C_FORMAT"),
        ("n2r|nw|x", "C_VERSION"),
        ("n1x|1", "C_VERSION"),
        (f"n1r|wn|{HASH}|{HOTKEY}|https://example.org", "C_FORMAT"),
        (f"n1r||{HASH}|{HOTKEY}|https://example.org", "C_FORMAT"),
        (f"n1r|nn|{HASH}|{HOTKEY}|https://example.org", "C_FORMAT"),
        (f"n1r|n|{HASH.upper()}|{HOTKEY}|https://example.org", "C_FORMAT"),
        (f"n1r|n|{HASH}|{HOTKEY[:-1]}|https://example.org", "C_FORMAT"),
        (f"n1r|n|{HASH}|{HOTKEY}|https://example.org|x", "C_FORMAT"),
        (f"n1r|n|{HASH}|{HOTKEY}|https://example.org\n", "C_FORMAT"),
        (f"n1t|01|{HASH}", "C_FORMAT"),
        (f"n1t|-1|{HASH}", "C_FORMAT"),
        (f"n1t|9007199254740992|{HASH}", "C_FORMAT"),
        (f"n1t|١|{HASH}", "C_FORMAT"),
    ],
)
def test_bad_texts_have_a_code(text, code):
    refused(code, read_text, text)


COMMIT = "0123456789abcdef0123456789abcdef01234567"


@pytest.mark.parametrize(
    ("address", "good"),
    [
        ("https://example.org", True),
        ("https://example.org:8443/a/b-c_d~e.f%20", True),
        (f"https://huggingface.co/someone/codec/resolve/{COMMIT}", True),
        (f"https://raw.githubusercontent.com/someone/codec/{COMMIT}/bundle", True),
        ("https://huggingface.co/someone/codec/resolve/main", False),
        ("https://github.com/someone/codec/raw/main/bundle", False),
        ("https://notgithub.com/someone/codec", True),
        ("http://example.org", False),
        ("https://user@example.org", False),
        ("https://user:pass@example.org/x", False),
        ("https://example.org/", False),
        ("https://example.org/a//b", False),
        ("https://example.org/a/../b", False),
        ("https://example.org/./b", False),
        ("https://example.org/a?b=c", False),
        ("https://example.org/a#b", False),
        ("https://example.org/a b", False),
        ("https://example.org/a|b", False),
        ("https://example.org/ü", False),
        ("https://EXAMPLE.org/a", False),
        ("https://-example.org/a", False),
        ("https://[::1]/a", False),
        ("https://example.org\\@evil.org/a", False),
        ("https://", False),
    ],
)
def test_base_addresses(address, good):
    text = f"n1r|n|{HASH}|{HOTKEY}|{address}"
    assert read_text(text)[4] == address if good else refused("C_FORMAT", read_text, text)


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


def test_manifest():
    assert load("manifest", dump("manifest", MANIFEST), 65_536) == MANIFEST


@pytest.mark.parametrize(
    "change",
    [
        {"extra": 1},
        {"v": 2},
        {"terms": "1"},
        {"terms": True},
        {"domains": "wn"},
        {"name": ""},
        {"name": "a\nb"},
        {"files": {**MANIFEST["files"], "../../etc/passwd": {"sha256": HASH, "size": 1}}},
        {"files": {"pack.wasm": MANIFEST["files"]["pack.wasm"]}},
        {"source": {"commit": "main", "url": "https://github.com/someone/codec"}},
    ],
)
def test_a_wrong_manifest_is_refused(change):
    data = json.dumps(MANIFEST | change, sort_keys=True, separators=(",", ":")).encode()
    refused("B_MANIFEST", load, "manifest", data, 65_536)


@pytest.mark.parametrize("key", MANIFEST)
def test_a_manifest_without_one_key_is_refused(key):
    refused("B_MANIFEST", load, "manifest", encode({k: v for k, v in MANIFEST.items() if k != key}), 65_536)


def test_every_file_of_a_round_has_the_keys_of_the_documentation():
    table = DOC.split("**Exact keys.**")[1].split("\n\n- `old_files`")[0]
    documented = {}
    for name, keys in re.findall(r"^\| `([a-z]+)\.json` \| [^|]* \| (.*) \|$", table, re.MULTILINE):
        plain = re.sub(r"\([^()]*(\([^()]*\)[^()]*)*\)", "", keys)  # explanations stand in brackets
        documented[name] = set(re.findall(r"`([a-z_0-9]+)`", plain)) - (
            {"tasks", "passed"} if name == "tasks" else set()
        )
    for name, keys in documented.items():
        form = FILES[name]
        if name == "tasks":
            have = set(form["tasks"][0]) | set(form["passed"][0])
        else:
            have = set(form[0] if isinstance(form, list) else form) - {"v"}
        assert have == keys, name
    assert set(documented) == set(FILES) - {"manifest", "signed", "job", "result", "score", "fuel", "receipt"}


def test_a_score_has_the_keys_of_the_documentation():
    table = DOC.split("**What `nomon score --json` prints.**")[1].split("A value that was not reached")[0]
    first = "".join(re.findall(r"^\| (`[^|]*) \|", table, re.MULTILINE))
    assert set(re.findall(r"`([a-z_0-9]+)`", first)) == set(FILES["score"]) - {"v"}


def test_round_record_and_receipt_carry_hashes_of_rules_and_spec(tmp_path):
    r_hash, s_hash = rules_hash(), spec_hash()
    assert len(r_hash) == len(s_hash) == 64 and r_hash != s_hash

    # Changing one byte of rules.toml or spec/ changes its hash, under domain-separated prefixes and relative paths.
    fake_rules = tmp_path / "rules.toml"
    fake_rules.write_bytes(b"[meta]\nversion = 1\n")
    assert rules_hash(fake_rules) == digest("rules", fake_rules.read_bytes()) != r_hash
    assert rules_hash(fake_rules) != hashlib.sha256(fake_rules.read_bytes()).hexdigest()
    fake_spec = tmp_path / "spec"
    (fake_spec / "sub").mkdir(parents=True)
    (fake_spec / "__pycache__").mkdir()
    (fake_spec / "a.py").write_bytes(b"X = 1\n")
    (fake_spec / "sub" / "a.py").write_bytes(b"Y = 3\n")
    (fake_spec / "__pycache__" / "a.py").write_bytes(b"IGNORED = 1\n")
    first_spec = spec_hash(fake_spec)
    assert first_spec == digest("spec", formats.tree({"a.py": b"X = 1\n", "sub/a.py": b"Y = 3\n"}))
    (fake_spec / "a.py").write_bytes(b"X = 2\n")
    assert spec_hash(fake_spec) != first_spec
    assert spec_hash(fake_spec) == digest("spec", formats.tree({"a.py": b"X = 2\n", "sub/a.py": b"Y = 3\n"}))

    round_doc = {
        "corrects": None,
        "cutoff_block": 8_734_300,
        "cutoff_hash": HASH,
        "files": {"results.json": HASH, "tasks.json": HASH},
        "netuid": 772,
        "network": "testnet",
        "own": HASH,
        "plan_block": 8_745_100,
        "previous": None,
        "previous_chain": None,
        "reason": None,
        "round": 0,
        "rules": r_hash,
        "runner": HASH,
        "selection_block": 8_741_500,
        "selection_hash": HASH,
        "spec": s_hash,
        "state": "published",
        "v": 1,
        "wasmtime": "48.0.12",
    }
    assert load("round", dump("round", round_doc), 65_536)["rules"] == r_hash
    assert load("round", dump("round", round_doc), 65_536)["spec"] == s_hash

    task_row = {
        "domain": "native",
        "first_seen": 1_798_300_000,
        "index": 0,
        "licence": "MIT",
        "links_left_out": 0,
        "new_files": [["https://example.org/new", 100, HASH, "computed"]],
        "new_tree_bytes": 100,
        "new_tree_sha256": HASH,
        "old_files": [["https://example.org/old", 90, HASH, "computed"]],
        "old_tree_bytes": 90,
        "old_tree_sha256": HASH,
        "platform": "linux-arm64",
        "position": 0,
        "project": "github.com/example/tool",
        "published": 1_798_290_000,
        "published_from": "snapshot",
        "sample_offset": None,
        "source": "debian",
        "tree_tool": HASH,
        "version_new": "1.1",
        "version_old": "1.0",
    }
    receipt = {
        "bundle": HASH,
        "charged_bytes": 4_857,
        "entry_rules": r_hash,
        "fuel": HASH,
        "netuid": 772,
        "network": "testnet",
        "result": {k: v for k, v in RESULT.items() if k != "v"},
        "rules": r_hash,
        "runner": HASH,
        "spec": s_hash,
        "task": task_row,
        "terms": 1,
        "v": 1,
        "wasmtime": "48.0.12",
    }
    loaded = load("receipt", dump("receipt", receipt), 65_536)
    assert (loaded["rules"], loaded["entry_rules"], loaded["spec"]) == (r_hash, r_hash, s_hash)

    broken_result = receipt | {"result": receipt["result"] | {"code": "X_HASH"}}
    with pytest.raises(ValueError, match="receipt"):
        dump("receipt", broken_result)


RESULT = {
    "code": "ok",
    "cost": 104857,
    "domain": "native",
    "entry": f"{HOTKEY}:8730011",
    "fuel_pack": "91827364554",
    "fuel_unpack": "1827364",
    "index": 0,
    "output_sha256": HASH,
    "patch_bytes": 100000,
    "patch_sha256": HASH,
    "role": "challenger",
    "round": 17,
    "saving_ppm": -41200,
    "v": 1,
}


def test_lists_are_sorted_and_have_no_line_twice():
    second = RESULT | {"index": 1}
    third = RESULT | {"index": 10}
    assert load("results", dump("results", [RESULT, second, third]), 10_000)
    for wrong in ([second, RESULT], [RESULT, RESULT], [RESULT, third, second]):
        with pytest.raises(ValueError, match="sorted"):
            dump("results", wrong)


@pytest.mark.parametrize(
    "change",
    [
        {"code": "X_UNHEARD_OF"},
        {"cost": -1},
        {"domain": "firmware"},
        {"entry": f"{HOTKEY}"},
        {"entry": "start:firmware"},
        {"fuel_pack": 91827364554},
        {"fuel_pack": "01"},
        {"role": "winner"},
        {"output_sha256": HASH[:-1]},
    ],
)
def test_a_wrong_result_is_refused(change):
    with pytest.raises(ValueError, match="results|value"):
        dump("results", [RESULT | change])


def test_a_failed_job_has_no_numbers():
    nothing = dict.fromkeys(("cost", "fuel_pack", "fuel_unpack", "output_sha256", "patch_bytes", "patch_sha256"))
    failed = RESULT | nothing | {"code": "X_FUEL", "saving_ppm": -250_000}
    assert dump("results", [failed])
    for key in nothing:
        with pytest.raises(ValueError, match="results"):
            dump("results", [failed | {key: RESULT[key]}])
        with pytest.raises(ValueError, match="results"):
            dump("results", [RESULT | {key: None}])
    refused("B_MANIFEST", load, "manifest", encode(MANIFEST | {"domains": None}), 65_536)


OLD, PATCH = {"file": "old", "sha256": HASH}, {"file": "patch", "sha256": HASH}
JOB = {
    "expect": HASH,
    "inputs": [OLD, PATCH],
    "kind": "unpack",
    "limits": {"compile_ms": 1, "fuel": "1", "memory": 1, "output": 1, "wall_ms": 1},
    "module": {"file": "unpack.wasm", "sha256": HASH},
    "rules": HASH,
    "v": 1,
}


def test_a_job_has_what_its_kind_needs():
    for good in (JOB, JOB | {"kind": "pack", "expect": None}, JOB | {"kind": "check", "expect": None, "inputs": []}):
        assert load("job", dump("job", good), 10_000) == good
    for wrong in (
        JOB | {"expect": None},
        JOB | {"kind": "pack"},
        JOB | {"kind": "check", "inputs": []},
        JOB | {"kind": "check", "expect": None},
        JOB | {"inputs": [OLD]},
    ):
        with pytest.raises(ValueError, match="job"):
            dump("job", wrong)
        with pytest.raises(ValueError, match="job"):
            load("job", encode(wrong), 10_000)


def test_a_failed_run_reports_no_output():
    ran = {
        "code": "ok",
        "compile_ms": 1,
        "compressed": None,
        "fuel": "1",
        "machine": "m",
        "memory": 1,
        "output": {"sha256": HASH, "size": 1},
        "run_ms": 1,
        "v": 1,
        "wasmtime": "48.0.12",
    }
    assert load("result", dump("result", ran), 10_000) == ran
    failed = ran | {"code": "X_TRAP", "fuel": None, "output": None}
    assert dump("result", failed)
    for change in ({"fuel": "1"}, {"output": ran["output"]}, {"compressed": 1}):
        with pytest.raises(ValueError, match="result"):
            dump("result", failed | change)


def test_a_season_has_three_snapshots_and_a_round_two_plans():
    stakes = {"claims": {}, "excluded": [], "rows": [], "season": 0, "support": {}, "total": "0", "v": 1}
    assert dump("stakes", stakes | {"blocks": [[1, HASH]] * 3})
    plans = [{"block": 1, "mechanism": m, "round": 1, "rows": [], "v": 1, "version_key": 1} for m in range(2)]
    assert dump("weights", plans)
    for name, wrong in (
        *(("stakes", stakes | {"blocks": [[1, HASH]] * n}) for n in (0, 1, 2, 4)),
        *(("weights", plans[:n]) for n in (0, 1)),
        ("weights", [*plans, plans[1] | {"mechanism": 2}]),
    ):
        with pytest.raises(ValueError, match="right form"):
            dump(name, wrong)


def test_codes_are_those_of_the_documentation():
    rows = re.findall(r"^\| `([CFBXTRWPI]_[A-Z_]+)` \| (.*?) \| (.*?) \|$", DOC, re.MULTILINE)
    assert {code: (meaning, who) for code, meaning, who in rows} == CODES


PREFERENCE = (
    f"nomon preference 1\nnetwork {HASH}\nnetuid 7\nnonce 3\nuntil 8800000\nnative 200000\nandroid 0\nweights 800000"
)


def test_preference():
    fields = {"network": HASH, "netuid": 7, "nonce": 3, "until": 8_800_000}
    fields["domains"] = {"native": 200_000, "android": 0, "weights": 800_000}
    assert formats.read_preference(PREFERENCE) == fields
    assert formats.write_preference(**fields) == PREFERENCE


@pytest.mark.parametrize(
    ("code", "text"),
    [
        ("P_FORMAT", PREFERENCE + "\n"),
        ("P_FORMAT", " " + PREFERENCE),
        ("P_FORMAT", PREFERENCE.replace("\n", "\r\n")),
        ("P_FORMAT", PREFERENCE.replace("preference 1", "preference 2")),
        ("P_FORMAT", PREFERENCE.replace("android 0", "android -1")),
        ("P_FORMAT", PREFERENCE.replace("android 0", "android 0.5")),
        ("P_FORMAT", PREFERENCE.replace("android 0", "Android 0")),
        ("P_FORMAT", PREFERENCE.replace("android 0\n", "")),
        ("P_FORMAT", PREFERENCE + "\nnative 0"),
        ("P_FORMAT", PREFERENCE.replace("native 200000\nandroid 0", "android 0\nnative 200000")),
        ("P_FORMAT", PREFERENCE.replace("nonce 3", "nonce 03")),
        ("P_FORMAT", PREFERENCE.replace("nonce 3", "nonce 9007199254740992")),
        ("P_FORMAT", PREFERENCE.replace("nonce 3", "nonce 9007199254740992").replace("weights", "firmware")),
        ("P_FORMAT", PREFERENCE.replace(HASH, "0x" + HASH)),
        ("P_FORMAT", ""),
        ("P_DOMAIN", PREFERENCE.replace("weights", "firmware")),
        ("P_DOMAIN", PREFERENCE + "\nfirmware 0"),
        ("P_SHARES", PREFERENCE.replace("native 200000", "native 200001")),
    ],
)
def test_a_wrong_preference_is_refused(code, text):
    refused(code, formats.read_preference, text)


def test_a_signed_preference_is_one_file():
    signed = {"coldkey": HOTKEY, "signature": "ab" * 64, "text": PREFERENCE, "v": 1}
    assert load("signed", dump("signed", signed), 4_096) == signed
    refused("P_FORMAT", load, "signed", dump("signed", signed)[:-1], 4_096)
    refused("P_FORMAT", load, "signed", formats.encode(signed | {"signature": None}), 4_096)


def test_only_a_remark_has_no_signature_in_the_log():
    """The chain has checked who sent a remark. Everything else is only as good as the signature beside it."""
    row = {"block": 5, "coldkey": HOTKEY, "previous": None, "sequence": 0, "text": PREFERENCE, "v": 1}
    assert dump("preferences", [row | {"origin": "log", "signature": "ab" * 64}])
    assert dump("preferences", [row | {"origin": "remark", "signature": None}])
    for origin, signature in (("log", None), ("remark", "ab" * 64)):
        with pytest.raises(ValueError, match="preferences"):
            dump("preferences", [row | {"origin": origin, "signature": signature}])


def test_a_tree_has_one_form():
    assert formats.tree({"b": b"2", "a/c": b"\n1"}) == b"a/c\x002\n\n1b\x001\n2"
    assert formats.tree({}) == b""
    assert formats.tree({"é": b"", "z": b""}) == b"z\x000\n" + "é".encode() + b"\x000\n"


@pytest.mark.parametrize("path", ["", "/a", "a/", "a//b", ".", "./a", "a/..", "../a", "a\0b", "\ud800", "a" * 1025])
def test_a_wrong_path_is_refused(path):
    refused("T_FORMAT", formats.tree, {path: b""})


TASK = {
    "domain": "native",
    "first_seen": 1_798_300_000,
    "index": 0,
    "licence": "MIT",
    "links_left_out": 0,
    "new_files": [["https://example.org/new", 100, HASH, "stated"]],
    "new_tree_bytes": 100,
    "new_tree_sha256": HASH,
    "old_files": [["https://example.org/old", 90, HASH, "stated"]],
    "old_tree_bytes": 90,
    "old_tree_sha256": HASH,
    "platform": "linux-arm64",
    "position": 0,
    "project": "github.com/example/tool",
    "published": 1_798_290_000,
    "published_from": "upload-time",
    "sample_offset": None,
    "source": "pypi",
    "tree_tool": HASH,
    "version_new": "1.1.0",
    "version_old": "1.0.0",
}


@pytest.mark.parametrize("field", sorted(TASK))
def test_a_task_without_any_field_is_refused(field):
    assert load("tasks", dump("tasks", {"passed": [], "tasks": [TASK], "v": 1}), 10_000)
    without = {k: v for k, v in TASK.items() if k != field}
    with pytest.raises(ValueError):
        dump("tasks", {"passed": [], "tasks": [without], "v": 1})
    if field != "sample_offset":
        with pytest.raises(ValueError):
            dump("tasks", {"passed": [], "tasks": [TASK | {field: None}], "v": 1})
    if isinstance(TASK[field], str):
        with pytest.raises(ValueError):
            dump("tasks", {"passed": [], "tasks": [TASK | {field: ""}], "v": 1})
    files = TASK[field]
    if isinstance(files, list):
        with pytest.raises(ValueError):
            dump("tasks", {"passed": [], "tasks": [TASK | {field: []}], "v": 1})
        entry: list[object] = list(files[0])
        for slot in range(4):
            broken = [*entry[:slot], None, *entry[slot + 1 :]]
            with pytest.raises(ValueError):
                dump("tasks", {"passed": [], "tasks": [TASK | {field: [broken]}], "v": 1})


def test_two_tasks_from_one_project_in_one_evaluation_are_refused():
    other_project = TASK | {"index": 1, "position": 1, "project": "github.com/example/other"}
    other_domain = TASK | {"domain": "android", "source": "fdroid"}
    assert dump("tasks", {"passed": [], "tasks": [other_domain, TASK, other_project], "v": 1})
    duplicate = TASK | {"index": 1, "position": 1, "source": "debian", "version_new": "1.1.0-1"}
    with pytest.raises(ValueError, match="one project"):
        dump("tasks", {"passed": [], "tasks": [TASK, duplicate], "v": 1})
