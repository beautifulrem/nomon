"""Tests for AI weights range sampling and TSK-10 (listed subnet counts as one project)."""

import json
import struct
from collections.abc import Callable
from compression import zstd
from hashlib import sha256
from pathlib import Path

import pytest

from nomon.fetch import Reply as FetchReply
from nomon.sources import huggingface, package, sn127, weights
from nomon.sources.package import in_origins
from nomon.sources.tasks import (
    Stumbles,
    candidates_of,
    check_task,
    judge_candidate,
    may_include_file,
    read_subnet_lists,
    restore_task,
    select_tasks,
)
from spec import formats
from spec.codes import Refused
from spec.params import load, subnet
from spec.tasks import order, sample_offset

ROOT = Path(__file__).resolve().parent.parent
PINNED_PARENTS = json.loads((ROOT / "sources/sn127.parents.json").read_text())
P = load("testnet")
CUTOFF = 1_798_150_000
CLOSE = CUTOFF + 10_000
BLOCK_HASH = "b" * 64
FIXED = subnet("sn127")
PARENT_REPO, PARENT_REV = FIXED["parents"]["d3-lite"]


def _st_blob(tensors: dict[str, tuple[str, list[int], bytes]]) -> bytes:
    header: dict[str, object] = {}
    body = bytearray()
    for name, (dtype, shape, data) in tensors.items():
        start = len(body)
        body.extend(data)
        header[name] = {"dtype": dtype, "shape": shape, "data_offsets": [start, len(body)]}
    raw = json.dumps(header, separators=(",", ":")).encode()
    return struct.pack("<Q", len(raw)) + raw + bytes(body)


def _range_getter(blobs: dict[str, bytes]):
    import re

    def get(url, path, size, deadline, p, sha256_expected=None, headers=None):
        body = blobs[url]
        hdr = (headers or {}).get("Range") or (headers or {}).get("range")
        if hdr:
            m = re.fullmatch(r"bytes=(\d+)-(\d+)", hdr)
            assert m is not None
            body = body[int(m[1]) : int(m[2]) + 1]
        assert len(body) == size
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return FetchReply(url, None, None, len(body), sha256(body).hexdigest())

    return get


def _stored_commitment(block: int, *fields: bytes) -> str:
    parts = b"".join(bytes([len(f) + 1]) + f for f in fields)
    return "0x" + (bytes(8) + block.to_bytes(4, "little") + bytes([len(fields) << 2]) + parts).hex()


def _write_reply(days_root: Path, day: str, source: str, at: int, url: str, payload: bytes) -> str:
    digest = sha256(payload).hexdigest()
    rel = f"{day}/{source}/{digest}.zst"
    target = days_root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(zstd.compress(payload, level=9))
    row = {"at": at, "bytes": len(payload), "headers": {}, "raw": rel, "status": 200, "url": url, "v": 1}
    with (days_root / day / f"{source}.replies.jsonl").open("a") as fh:
        fh.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
    return digest


def _weight_row(
    source: str,
    name: str,
    ver_new: str,
    ver_old: str,
    *,
    old_repo: str = PARENT_REPO,
    old_rev: str | None = None,
    licence: str | None = "apache-2.0",
    published: int = CUTOFF + 100,
    first_seen: int = CUTOFF + 200,
    project_since: int = CUTOFF - 200 * 86_400,
) -> dict:
    eff_old_rev = ver_old if old_rev is None else old_rev
    pinned = PINNED_PARENTS.get(f"{old_repo}@{eff_old_rev}")
    old_url = f"https://huggingface.co/{old_repo}/resolve/{eff_old_rev}/model.safetensors"
    old_files = (
        [list(item) for item in pinned]
        if pinned is not None
        else [[old_url, 100, sha256(old_url.encode()).hexdigest(), "stated"]]
    )
    new_url = f"https://huggingface.co/{name}/resolve/{ver_new}/model.safetensors"
    return {
        "absent": CUTOFF - 100,
        "addresses": [],
        "domain": "weights",
        "first_seen": first_seen,
        "licence": licence,
        "name": name,
        "new_files": [[new_url, 100, sha256(new_url.encode()).hexdigest(), "stated"]],
        "old_files": old_files,
        "platform": "any",
        "project_since": project_since,
        "published": published,
        "published_from": "lastCommit:date" if source == "huggingface" else "block of the commitment",
        "raw": "2026-12-25/sn127/raw.zst",
        "source": source,
        "trace": None,
        "trace_from": None,
        "v": 1,
        "version_new": ver_new,
        "version_old": ver_old,
    }


def _make_subnet_days(
    tmp_path: Path,
    accepted_at_cutoff: list[str],
    accepted_at_close: list[str],
    commitments: dict[str, tuple[str, str]],
) -> tuple[Path, str, str]:
    day = "2026-12-25"
    day_dir = tmp_path / day
    day_dir.mkdir(parents=True, exist_ok=True)
    changes = []
    for idx, (digest, (repo, rev)) in enumerate(commitments.items()):
        text = f"zilsb3:d3-lite:{digest}:{rev}:{repo}".encode()
        chunks = [text[i : i + 128] for i in range(0, len(text), 128)]
        changes.append([f"{sn127.COMMITMENTS}{idx:02x}", _stored_commitment(100 + idx, *chunks)])
    chain_payload = json.dumps({"jsonrpc": "2.0", "id": 1, "result": [{"block": "0x0", "changes": changes}]}).encode()
    _write_reply(tmp_path, day, "sn127", CUTOFF + 50, sn127.CHAIN, chain_payload)
    cutoff_payload = json.dumps(
        {"as_of": 1, "tiers": [{"pool": "d3-lite", "intake": {"graded": accepted_at_cutoff}}]}
    ).encode()
    close_payload = json.dumps(
        {"as_of": 2, "tiers": [{"pool": "d3-lite", "intake": {"graded": accepted_at_close}}]}
    ).encode()
    cutoff_sha = _write_reply(tmp_path, day, "sn127", CUTOFF - 10, sn127.ACCEPTED, cutoff_payload)
    close_sha = _write_reply(tmp_path, day, "sn127", CLOSE - 10, sn127.ACCEPTED, close_payload)
    return day_dir, cutoff_sha, close_sha


# --- Sampling rule tests (docs/engine.md, section 6) ---


def test_sample_cuts_matching_tensors_across_shards_deterministically(tmp_path: Path):
    sample_len = 16
    p = P | {"sample_bytes": sample_len}
    old_s1 = _st_blob({"model.b": ("BF16", [6], b"bbbbbbbbbbbb"), "only_old": ("BF16", [4], b"12345678")})
    old_s2 = _st_blob({"a": ("BF16", [6], b"aaaaaaaaaaaa"), "f16": ("F16", [4], b"XXXXXXXX")})
    new_s1 = _st_blob({"b": ("BF16", [6], b"BBBBBBBBBBBB"), "only_new": ("BF16", [4], b"87654321")})
    new_s2 = _st_blob({"model.a": ("BF16", [6], b"AAAAAAAAAAAA"), "f16": ("F16", [4], b"YYYYYYYY")})

    urls = {
        "o1": "https://huggingface.co/base/m/resolve/1111/model-00001-of-00002.safetensors",
        "o2": "https://huggingface.co/base/m/resolve/1111/model-00002-of-00002.safetensors",
        "n1": "https://huggingface.co/me/m/resolve/2222/model-00001-of-00002.safetensors",
        "n2": "https://huggingface.co/me/m/resolve/2222/model-00002-of-00002.safetensors",
    }
    blobs = {urls["o1"]: old_s1, urls["o2"]: old_s2, urls["n1"]: new_s1, urls["n2"]: new_s2}
    row = {
        "block_hash": BLOCK_HASH,
        "name": "me/m",
        "project": "huggingface:me",
        "version_new": "2" * 40,
        "old_files": [
            [urls["o1"], len(old_s1), sha256(old_s1).hexdigest(), "stated"],
            [urls["o2"], len(old_s2), sha256(old_s2).hexdigest(), "stated"],
        ],
        "new_files": [
            [urls["n1"], len(new_s1), sha256(new_s1).hexdigest(), "stated"],
            [urls["n2"], len(new_s2), sha256(new_s2).hexdigest(), "stated"],
        ],
    }
    offset = sample_offset(BLOCK_HASH, "huggingface:me", "2" * 40, 24, p)
    expected_old = (b"aaaaaaaaaaaa" + b"bbbbbbbbbbbb")[offset : offset + sample_len]
    expected_new = (b"AAAAAAAAAAAA" + b"BBBBBBBBBBBB")[offset : offset + sample_len]

    m1 = huggingface.fetch(row, tmp_path / "m1", p=p, get=_range_getter(blobs))
    m2 = huggingface.fetch(row, tmp_path / "m2", p=p, get=_range_getter(blobs))
    assert m1["old"].read_bytes() == m2["old"].read_bytes() == expected_old
    assert m1["new"].read_bytes() == m2["new"].read_bytes() == expected_new
    assert m1["sample"]["dtype"] == "bf16"
    assert m1["sample"]["offset"] == offset
    t1 = huggingface.normalise(m1["new"], tmp_path / "m1.tree", p=p)
    t2 = huggingface.normalise(m2["new"], tmp_path / "m2.tree", p=p)
    assert t1["sha256"] == t2["sha256"] == sha256(formats.tree({"bf16": expected_new})).hexdigest()


def test_sample_below_sample_bytes_is_refused_with_t_size(tmp_path: Path):
    old_b = _st_blob({"w": ("BF16", [4], b"12345678")})
    new_b = _st_blob({"w": ("BF16", [4], b"87654321")})
    u_old = f"https://huggingface.co/base/m/resolve/{'1' * 40}/model.safetensors"
    u_new = f"https://huggingface.co/me/m/resolve/{'2' * 40}/model.safetensors"
    row = {
        "block_hash": BLOCK_HASH,
        "name": "me/m",
        "project": "huggingface:me",
        "version_new": "2" * 40,
        "old_files": [[u_old, len(old_b), sha256(old_b).hexdigest(), "stated"]],
        "new_files": [[u_new, len(new_b), sha256(new_b).hexdigest(), "stated"]],
    }
    with pytest.raises(Refused) as exc:
        huggingface.fetch(row, tmp_path / "tiny", p=P, get=_range_getter({u_old: old_b, u_new: new_b}))
    assert exc.value.code == "T_SIZE"


def test_sample_rejects_mismatched_tensor_shapes_with_equal_byte_length(tmp_path: Path):
    old_b = _st_blob({"w": ("BF16", [2, 6], b"a" * 24)})
    new_b = _st_blob({"w": ("BF16", [3, 4], b"b" * 24)})
    u_old = f"https://huggingface.co/base/m/resolve/{'1' * 40}/model.safetensors"
    u_new = f"https://huggingface.co/me/m/resolve/{'2' * 40}/model.safetensors"
    row = {
        "block_hash": BLOCK_HASH,
        "name": "me/m",
        "project": "huggingface:me",
        "version_new": "2" * 40,
        "old_files": [[u_old, len(old_b), sha256(old_b).hexdigest(), "stated"]],
        "new_files": [[u_new, len(new_b), sha256(new_b).hexdigest(), "stated"]],
    }
    with pytest.raises(Refused) as exc:
        huggingface.fetch(
            row, tmp_path / "shape", p=P | {"sample_bytes": 16}, get=_range_getter({u_old: old_b, u_new: new_b})
        )
    assert exc.value.code == "T_SIZE"


def test_empty_tensor_may_have_a_zero_in_any_dimension():
    for shape in ([0, 2], [2, 0], [2, 0, 3]):
        raw = json.dumps({"w": {"dtype": "BF16", "shape": shape, "data_offsets": [0, 0]}}).encode()
        assert weights._parse_header(raw, "empty", len(raw) + 8)["w"][2] == 0
        assert not weights._expected_span_bytes("BF16", shape, 2)


def test_safetensors_header_refuses_bad_shape_overlap_and_surrogate_names_and_falls_through(tmp_path: Path):
    for bad_header in (
        json.dumps({"a": {"dtype": "F32", "shape": [1], "data_offsets": [0, 16]}}).encode(),
        json.dumps({"a": {"dtype": "FP99", "shape": [4], "data_offsets": [0, 16]}}).encode(),
        json.dumps(
            {
                "a": {"dtype": "F32", "shape": [2], "data_offsets": [0, 8]},
                "b": {"dtype": "F32", "shape": [2], "data_offsets": [4, 12]},
            }
        ).encode(),
        b'{"\\ud800":{"dtype":"F32","shape":[1],"data_offsets":[0,4]}}',
    ):
        with pytest.raises(Refused) as exc:
            weights._parse_header(
                bad_header,
                "https://huggingface.co/x/y/resolve/" + "1" * 40 + "/model.safetensors",
                len(bad_header) + 64,
            )
        assert exc.value.code == "T_FORMAT"

    # In select_tasks, a malformed/surrogate header is passed over as T_FORMAT and the next candidate runs.
    sample_len = P["sample_bytes"]
    total = sample_len + 16
    surrogate_raw = (
        b'{"\\ud800":{"dtype":"BF16","shape":['
        + str(total // 2).encode()
        + b'],"data_offsets":[0,'
        + str(total).encode()
        + b"]}}"
    )
    bad_blob = struct.pack("<Q", len(surrogate_raw)) + surrogate_raw + b"x" * total
    good_old = _st_blob({"w": ("BF16", [total // 2], b"a" * total)})
    good_new = _st_blob({"w": ("BF16", [total // 2], b"b" * total)})
    u_bad_o = f"https://huggingface.co/base/bad/resolve/{'1' * 40}/model.safetensors"
    u_bad_n = f"https://huggingface.co/badorg/m/resolve/{'2' * 40}/model.safetensors"
    u_ok_o = f"https://huggingface.co/base/ok/resolve/{'3' * 40}/model.safetensors"
    u_ok_n = f"https://huggingface.co/okorg/m/resolve/{'4' * 40}/model.safetensors"
    c_bad = {
        "domain": "weights",
        "first_seen": CUTOFF + 200,
        "licence": "Apache-2.0",
        "new_files": [[u_bad_n, len(bad_blob), sha256(bad_blob).hexdigest(), "stated"]],
        "old_files": [[u_bad_o, len(good_old), sha256(good_old).hexdigest(), "stated"]],
        "platform": "any",
        "project": "huggingface:badorg",
        "project_since": CUTOFF - 200 * 86_400,
        "published": CUTOFF + 100,
        "published_from": "lastCommit:date",
        "source": "huggingface",
        "v": 1,
        "version_new": "2" * 40,
        "version_old": "1" * 40,
    }
    c_ok = c_bad | {
        "new_files": [[u_ok_n, len(good_new), sha256(good_new).hexdigest(), "stated"]],
        "old_files": [[u_ok_o, len(good_old), sha256(good_old).hexdigest(), "stated"]],
        "project": "huggingface:okorg",
        "version_new": "4" * 40,
        "version_old": "3" * 40,
    }
    drawn_proj = order([c_bad, c_ok], BLOCK_HASH)["weights"][0]["project"]
    seed = BLOCK_HASH if drawn_proj == "huggingface:badorg" else "c" * 64
    for trial in range(32):
        s = f"{trial:064x}"
        if order([c_bad, c_ok], s)["weights"][0]["project"] == "huggingface:badorg":
            seed = s
            break
    res = select_tasks(
        [c_bad, c_ok],
        seed,
        CUTOFF,
        tmp_path / "fallthrough",
        domains_only=["weights"],
        p=P | {"tasks_per_round": 1},
        get=_range_getter({u_bad_o: good_old, u_bad_n: bad_blob, u_ok_o: good_old, u_ok_n: good_new}),
    )
    assert [t["project"] for t in res["tasks"]["tasks"]] == ["huggingface:okorg"]
    assert [(p["project"], p["code"]) for p in res["tasks"]["passed"]] == [("huggingface:badorg", "T_FORMAT")]


def _two_sides(
    tmp_path: Path,
    old: list[bytes],
    new: list[bytes],
    p: dict,
    before: Callable | None = None,
    host: str = "status 503",
):
    """Fetch the sample of a model from fake shards. Returns the list of the ranges that were asked for, and a call.

    `host` is what the Hub says when it is asked for another file, or "well" if that file comes.
    """
    blobs, sides = {}, {}
    for side, repository, shards in (("old_files", "base/m", old), ("new_files", "me/m", new)):
        sides[side] = []
        for number, blob in enumerate(shards, 1):
            url = f"https://huggingface.co/{repository}/resolve/{'1' * 40}/model-{number:05d}-of-{len(shards):05d}.safetensors"
            blobs[url] = blob
            sides[side].append([url, len(blob), sha256(blob).hexdigest(), "stated"])
    asked: list[str] = []
    fetch = _range_getter(blobs)

    def get(url, path, size, deadline, p, sha256_expected=None, headers=None):
        if url in weights.FILES["canaries"]:
            if host != "well":
                raise Refused("F_UNREACHABLE", host)
            path.write_bytes(b"here")
            return FetchReply(url, None, None, 4, "")
        assert headers is not None
        asked.append(headers["Range"])
        if before:
            before(len(asked))
        return fetch(url, path, size, deadline, p, sha256_expected, headers)

    row = {"block_hash": BLOCK_HASH, "name": "me/m", "project": "huggingface:me", "version_new": "2" * 40, **sides}
    return asked, lambda: huggingface.fetch(row, tmp_path / "pair", p=p, get=get)


def _numbers(count: int, *, backwards: bool = False, byte: bytes = b"a") -> bytes:
    """A file of `count` tensors of 4 bytes, in the order of their names or the other way round."""
    order_in_file = range(count)[::-1] if backwards else range(count)
    return _st_blob({f"t{number:05d}": ("BF16", [2], byte * 4) for number in order_in_file})


def test_all_headers_of_a_model_share_one_limit(tmp_path: Path, monkeypatch):
    old, new = [_numbers(8)], [_numbers(8)]
    header = struct.unpack("<Q", old[0][:8])[0]
    monkeypatch.setattr(weights, "MOST_HEADER_BYTES", 2 * header)
    small = P | {"sample_bytes": 16, "max_round_file_bytes": header}
    _, fetch = _two_sides(tmp_path, old, new, small)
    assert fetch()["sample"]["bytes"] == 16
    _, fetch = _two_sides(tmp_path, old, new, small | {"max_round_file_bytes": header - 1})
    with pytest.raises(Refused, match="header"):
        fetch()
    # Each header alone is allowed, and one byte is missing for both together.
    monkeypatch.setattr(weights, "MOST_HEADER_BYTES", 2 * header - 1)
    asked, fetch = _two_sides(tmp_path, old, new, small)
    with pytest.raises(Refused, match="header") as exc:
        fetch()
    assert exc.value.code == "T_FORMAT"
    assert asked[-1] == "bytes=0-7"  # the header that is too much was not fetched


def test_a_model_of_too_many_shards_is_refused_before_the_first_request(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(weights, "MOST_REQUESTS", 7)
    asked, fetch = _two_sides(tmp_path, [_numbers(1)] * 2, [_numbers(1)] * 2, P)
    with pytest.raises(Refused, match="requests") as exc:
        fetch()
    assert (exc.value.code, asked) == ("T_FORMAT", [])


def test_neighbours_in_the_file_are_one_request_and_the_number_of_requests_is_bounded(tmp_path: Path, monkeypatch):
    p = P | {"sample_bytes": 400}
    asked, fetch = _two_sides(tmp_path, [_numbers(100)], [_numbers(100, byte=b"b")], p)
    files = fetch()
    assert len(asked) == 6  # length, header and sample of each side
    assert (files["old"].read_bytes(), files["new"].read_bytes()) == (b"a" * 400, b"b" * 400)

    # Tensors that lie the wrong way round cannot be joined: 100 more requests for one side.
    monkeypatch.setattr(weights, "MOST_REQUESTS", 105)
    asked, fetch = _two_sides(tmp_path, [_numbers(100, backwards=True)], [_numbers(100)], p)
    assert fetch()["sample"]["bytes"] == 400 and len(asked) == 105
    monkeypatch.setattr(weights, "MOST_REQUESTS", 104)
    asked, fetch = _two_sides(tmp_path, [_numbers(100, backwards=True)], [_numbers(100)], p)
    with pytest.raises(Refused, match="requests") as exc:
        fetch()
    assert (exc.value.code, len(asked)) == ("T_FORMAT", 4)  # refused before the first piece of the sample


@pytest.mark.parametrize("busy", ["status 429, None", "status 503, None", "TimeoutError()", "3 of 4 bytes"])
def test_a_busy_hub_is_asked_again_and_never_makes_a_model_gone(tmp_path: Path, monkeypatch, busy):
    waited: list[float] = []
    monkeypatch.setattr(package.time, "sleep", waited.append)
    failures = 1

    def before(count: int) -> None:
        if 3 <= count < 3 + failures:
            raise Refused("F_UNREACHABLE", busy)

    p = P | {"sample_bytes": 400}
    asked, fetch = _two_sides(tmp_path, [_numbers(100)], [_numbers(100)], p, before)
    assert fetch()["sample"]["bytes"] == 400
    assert len(asked) == 7 and asked[2] == asked[3] and waited == weights.FILES["waits_seconds"][:1]

    # It stays busy: the tries are bounded, and the code says "not now", so that no other model takes the place.
    failures = 10**6
    waited.clear()
    asked, fetch = _two_sides(tmp_path, [_numbers(100)], [_numbers(100)], p, before)
    with pytest.raises(Refused) as exc:
        fetch()
    assert exc.value.code == "F_UNREACHABLE"
    assert waited == weights.FILES["waits_seconds"] and len(asked) == 3 + len(waited)
    assert sum(waited) > 300  # the limit of the Hub counts 5 minutes


@pytest.mark.parametrize("busy", ["status 429, None", "status 503, None", "TimeoutError()"])
def test_a_file_that_never_comes_from_a_host_that_answers_is_gone(tmp_path: Path, monkeypatch, busy):
    """Otherwise the owner of one model could hold up the draw of everybody."""
    waited: list[float] = []
    monkeypatch.setattr(package.time, "sleep", waited.append)

    def before(count: int) -> None:
        raise Refused("F_UNREACHABLE", busy)

    p = P | {"sample_bytes": 400}
    asked, fetch = _two_sides(tmp_path, [_numbers(100)], [_numbers(100)], p, before, host="well")
    with pytest.raises(Refused) as exc:
        fetch()
    assert exc.value.code == "T_GONE"
    assert waited == weights.FILES["waits_seconds"] and len(asked) == 2 + len(waited)


def test_no_wait_runs_past_the_time_limit_of_a_model(tmp_path: Path, monkeypatch):
    now, waited = [0.0], []

    def sleep(seconds: float) -> None:
        waited.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(package.time, "sleep", sleep)
    monkeypatch.setattr(package.time, "monotonic", lambda: now[0])

    def before(count: int) -> None:
        raise Refused("F_UNREACHABLE", "status 503, None")

    first, second, third, _ = weights.FILES["waits_seconds"]
    p = P | {"sample_bytes": 400, "max_bundle_seconds": first + second + third}
    _, fetch = _two_sides(tmp_path, [_numbers(100)], [_numbers(100)], p, before)
    with pytest.raises(Refused, match="F_UNREACHABLE"):
        fetch()
    assert waited == [first, second]  # the third would end at the limit


@pytest.mark.parametrize("seconds", [6, 10, 30])
def test_a_model_of_many_ranges_has_one_limit_of_time_for_all(tmp_path: Path, monkeypatch, seconds):
    """Each range comes and takes its time. With a limit for each, one model could use up the time of the draw."""
    clock = [0.0]
    monkeypatch.setattr(package.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(package.time, "sleep", lambda wait: clock.__setitem__(0, clock[0] + wait))
    real = package.fetch_file

    def slow(get, *args, **more):
        def late(url, path, size, deadline, *rest, **headers):
            if clock[0] + seconds > deadline:
                clock[0] = max(clock[0], deadline)
                raise Refused("F_UNREACHABLE", "TimeoutError('too slow')")
            clock[0] += seconds
            return get(url, path, size, deadline, *rest, **headers)

        return real(late, *args, **more)

    monkeypatch.setattr(weights, "fetch_file", slow)
    many = [_numbers(100, backwards=True)]  # one request for each tensor
    _, fetch = _two_sides(tmp_path, many, [_numbers(100)], P | {"sample_bytes": 400}, host="well")
    with pytest.raises(package.GoneFile) as exc:
        fetch()
    assert not exc.value.answered  # other lines may be faster
    assert clock[0] <= P["max_bundle_seconds"] + P["max_first_byte_seconds"]  # the last is for the canary


def test_a_range_that_comes_short_is_gone(tmp_path: Path, monkeypatch):
    asked, fetch = _two_sides(tmp_path, [_numbers(100)], [_numbers(100)], P | {"sample_bytes": 400})
    read = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda path: read(path)[: -1 if path.name == "range.bin" else None])
    with pytest.raises(Refused, match="got 7 of 8 bytes") as exc:
        fetch()
    assert (exc.value.code, len(asked)) == ("T_GONE", 1)


def test_a_file_that_is_not_there_is_gone_at_once(tmp_path: Path):
    def before(count: int) -> None:
        raise Refused("F_UNREACHABLE", "status 404, None")

    asked, fetch = _two_sides(tmp_path, [_numbers(100)], [_numbers(100)], P | {"sample_bytes": 400}, before)
    with pytest.raises(Refused) as exc:
        fetch()
    assert (exc.value.code, len(asked)) == ("T_GONE", 1)


def test_exact_https_origin_refuses_lookalike_host_port_userinfo_and_scheme(tmp_path: Path):
    for bad_url in (
        f"https://huggingface.co.example.invalid/org/m/resolve/{'a' * 40}/model.safetensors",
        f"https://huggingface.co:8443/org/m/resolve/{'a' * 40}/model.safetensors",
        f"https://user@huggingface.co/org/m/resolve/{'a' * 40}/model.safetensors",
        f"http://huggingface.co/org/m/resolve/{'a' * 40}/model.safetensors",
    ):
        row = _weight_row("huggingface", "org/m", "a" * 40, "b" * 40)
        row["new_files"][0][0] = bad_url
        with pytest.raises(Refused) as exc:
            judge_candidate(row, CUTOFF, close_time=CLOSE, p=P)
        assert exc.value.code == "T_TERMS"
        assert candidates_of([row], CUTOFF, close_time=CLOSE, p=P) == []
        with pytest.raises(Refused) as exc2:
            huggingface.fetch(row | {"block_hash": BLOCK_HASH}, tmp_path / "f", p=P)
        assert exc2.value.code == "T_TERMS"
        task_row = {
            "domain": "weights",
            "first_seen": CUTOFF + 100,
            "index": 0,
            "licence": "Apache-2.0",
            "links_left_out": 0,
            "new_files": [[bad_url, 10, "1" * 64, "stated"]],
            "new_tree_bytes": 100,
            "new_tree_sha256": "2" * 64,
            "old_files": [
                [f"https://huggingface.co/base/m/resolve/{'b' * 40}/model.safetensors", 10, "3" * 64, "stated"]
            ],
            "old_tree_bytes": 100,
            "old_tree_sha256": "4" * 64,
            "platform": "any",
            "position": 0,
            "project": "huggingface:org",
            "published": CUTOFF + 50,
            "published_from": "lastCommit:date",
            "sample_offset": 0,
            "source": "huggingface",
            "tree_tool": "5" * 64,
            "version_new": "a" * 40,
            "version_old": "b" * 40,
        }
        if bad_url.startswith("https://") and "@" not in bad_url:
            with pytest.raises(Refused) as exc3:
                check_task(task_row)
            assert exc3.value.code == "T_TERMS"


def test_verify_refuses_missing_stated_whole_file_hash(tmp_path: Path):
    sample_len = P["sample_bytes"]
    old_b = _st_blob({"w": ("BF16", [sample_len // 2], b"\x11" * sample_len)})
    new_b = _st_blob({"w": ("BF16", [sample_len // 2], b"\x22" * sample_len)})
    u_old = "https://huggingface.co/base/m/resolve/1111/model.safetensors"
    u_new = "https://huggingface.co/me/m/resolve/2222/model.safetensors"
    row = {
        "block_hash": BLOCK_HASH,
        "name": "me/m",
        "project": "huggingface:me",
        "version_new": "2" * 40,
        "old_files": [[u_old, len(old_b), sha256(old_b).hexdigest(), "stated"]],
        "new_files": [[u_new, len(new_b), sha256(new_b).hexdigest(), "stated"]],
    }
    fetched = huggingface.fetch(row, tmp_path / "ok", p=P, get=_range_getter({u_old: old_b, u_new: new_b}))
    broken = fetched | {"new_files": [[u_new, len(new_b), None, "stated"]]}
    with pytest.raises(Refused) as exc:
        huggingface.verify(broken)
    assert exc.value.code == "T_FORMAT"


def test_weights_defense_in_depth_guards(tmp_path: Path):
    task_row = {
        "domain": "weights",
        "first_seen": CUTOFF + 100,
        "index": 0,
        "licence": "GPL-3.0-only",
        "links_left_out": 0,
        "new_files": [[f"https://huggingface.co/me/m/resolve/{'a' * 40}/model.safetensors", 10, "1" * 64, "stated"]],
        "new_tree_bytes": 100,
        "new_tree_sha256": "2" * 64,
        "old_files": [[f"https://huggingface.co/base/m/resolve/{'b' * 40}/model.safetensors", 10, "3" * 64, "stated"]],
        "old_tree_bytes": 100,
        "old_tree_sha256": "4" * 64,
        "platform": "any",
        "position": 0,
        "project": "huggingface:me",
        "published": CUTOFF + 50,
        "published_from": "lastCommit:date",
        "sample_offset": 0,
        "source": "huggingface",
        "tree_tool": "5" * 64,
        "version_new": "a" * 40,
        "version_old": "b" * 40,
    }
    with pytest.raises(Refused) as exc:
        check_task(task_row)
    assert exc.value.code == "T_TERMS"
    assert not may_include_file("huggingface", "GPL-3.0-only")
    assert may_include_file("huggingface", "Apache-2.0")

    sample_len = P["sample_bytes"]
    old_b = _st_blob({"w": ("BF16", [sample_len // 2], b"\x11" * sample_len)})
    new_b = _st_blob({"w": ("BF16", [sample_len // 2], b"\x22" * sample_len)})
    u_old = "https://huggingface.co/base/m/resolve/1111/model.safetensors"
    u_new = "https://huggingface.co/me/m/resolve/2222/model.safetensors"
    fetched = huggingface.fetch(
        {
            "block_hash": BLOCK_HASH,
            "name": "me/m",
            "project": "huggingface:me",
            "version_new": "2" * 40,
            "old_files": [[u_old, len(old_b), sha256(old_b).hexdigest(), "stated"]],
            "new_files": [[u_new, len(new_b), sha256(new_b).hexdigest(), "stated"]],
        },
        tmp_path / "src_check",
        p=P,
        get=_range_getter({u_old: old_b, u_new: new_b}),
    )
    with pytest.raises(Refused) as exc2:
        sn127.verify(fetched)
    assert exc2.value.code == "T_FORMAT"

    raw = tmp_path / "bf16"
    raw.write_bytes(b"\x00" * 16)
    with pytest.raises(Refused) as exc3:
        weights.normalise_sample(raw, limit=None, p={"max_task_bytes": 16})
    assert exc3.value.code == "T_SIZE"

    assert in_origins("https://example.org/files/pkg.tar.gz", ("https://example.org/files/",))
    assert not in_origins("https://example.org/files/../secret", ("https://example.org/files/",))
    assert not in_origins("https://example.org/files/%2e%2e/secret", ("https://example.org/files/",))


def test_weights_licence_must_be_on_weights_open_list():
    gpl = _weight_row("huggingface", "gplorg/gpl", "a" * 40, "b" * 40, licence="gpl-3.0")
    missing = _weight_row("huggingface", "nolicorg/nolic", "c" * 40, "b" * 40, licence=None)
    other = _weight_row("huggingface", "otherorg/other", "d" * 40, "b" * 40, licence="other")
    mixed = _weight_row("huggingface", "mixorg/mix", "e" * 40, "b" * 40, licence="mit AND gpl-3.0")
    good = _weight_row("huggingface", "okorg/ok", "f" * 40, "b" * 40, licence="apache-2.0")
    for bad in (gpl, missing, other, mixed):
        assert candidates_of([bad], CUTOFF, close_time=CLOSE, p=P) == []
    found = candidates_of([gpl, missing, other, mixed, good], CUTOFF, close_time=CLOSE, p=P)
    assert [c["project"] for c in found] == ["huggingface:okorg"]


# --- TSK-10: one test per sentence ---


def test_tsk10_accepted_model_is_assigned_to_subnet_whichever_account_or_source_found_it(tmp_path: Path):
    h1, h2 = "1" * 64, "2" * 64
    r1, r2 = "a" * 40, "b" * 40
    day_dir, cutoff_sha, close_sha = _make_subnet_days(
        tmp_path, [], [h1, h2], {h1: ("alice/m1", r1), h2: ("bob/m2", r2)}
    )
    lists = read_subnet_lists([day_dir], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)
    assert lists["cutoff_list"]["sha256"] == cutoff_sha
    assert lists["close_list"]["sha256"] == close_sha
    assert lists["has_accepted_list"] is True

    # Hub-only discovery without any sn127.candidates.jsonl seed row still reassigns to sn127 with fixed parent.
    hf_bob = _weight_row("huggingface", "bob/m2", r2, "f" * 40, old_repo="other/base", old_rev="f" * 40)
    hf_alice = _weight_row("huggingface", "alice/m1", r1, "e" * 40, old_repo="other/base", old_rev="e" * 40)
    hub_only = candidates_of([hf_bob], CUTOFF, close_time=CLOSE, accepted_models={"sn127": lists}, p=P)
    assert [(c["source"], c["project"], c["version_new"], c["version_old"]) for c in hub_only] == [
        ("sn127", "sn127", r2, PARENT_REV)
    ]
    assert hub_only[0]["old_files"][0][0].startswith(f"https://huggingface.co/{PARENT_REPO}/resolve/")

    seed = _weight_row("sn127", "alice/m1", r1, PARENT_REV)
    cands = candidates_of([seed, hf_alice, hf_bob], CUTOFF, close_time=CLOSE, accepted_models={"sn127": lists}, p=P)
    assert [(c["source"], c["project"], c["version_new"], c["version_old"]) for c in cands] == [
        ("sn127", "sn127", r1, PARENT_REV),
        ("sn127", "sn127", r2, PARENT_REV),
    ]


def test_tsk10_reconciles_hub_weight_commit_and_subnet_metadata_commit_into_one_project(tmp_path: Path):
    h1 = "1" * 64
    weight_rev, commit_rev = "d" * 40, "b" * 40
    day_dir, _, _ = _make_subnet_days(tmp_path, [], [h1], {h1: ("alice/m1", commit_rev)})
    sn_row = _weight_row("sn127", "alice/m1", commit_rev, PARENT_REV, published=CUTOFF + 55)
    # SN127 commitment is at commit_rev (card/metadata edit), while weight files were last touched at weight_rev.
    shared_url = f"https://huggingface.co/alice/m1/resolve/{weight_rev}/model.safetensors"
    shared_files = [[shared_url, 100, sha256(shared_url.encode()).hexdigest(), "stated"]]
    sn_row["new_files"] = [list(x) for x in shared_files]
    (day_dir / "sn127.candidates.jsonl").write_text(json.dumps(sn_row) + "\n")

    hf_row = _weight_row(
        "huggingface", "alice/m1", weight_rev, "e" * 40, old_repo="other/base", old_rev="e" * 40, published=CUTOFF + 120
    )
    hf_row["new_files"] = [list(x) for x in shared_files]

    lists = read_subnet_lists([day_dir], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)
    cands = candidates_of([sn_row, hf_row], CUTOFF, close_time=CLOSE, accepted_models={"sn127": lists}, p=P)
    assert [(c["source"], c["project"], c["version_new"], c["published"]) for c in cands] == [
        ("sn127", "sn127", commit_rev, CUTOFF + 55)
    ]
    mirror = _weight_row("huggingface", "bob/mirror", "c" * 40, "e" * 40)
    mirror["new_files"][0][2] = shared_files[0][2]
    combined = candidates_of([mirror, sn_row], CUTOFF, close_time=CLOSE, accepted_models={"sn127": lists}, p=P)
    assert combined == cands

    # A stored tree also identifies the mirror if the feed listed only the other publisher.
    lists["models"][("alice/m1", commit_rev)]["files"] = shared_files
    (kept,) = candidates_of([mirror], CUTOFF, close_time=CLOSE, accepted_models={"sn127": lists}, p=P)
    assert kept["project"] == "sn127" and kept["version_new"] == commit_rev
    assert kept["new_files"] == shared_files and kept["old_files"] == sn_row["old_files"]

    mirror["new_files"][0][2] = "0" * 64
    (distinct,) = candidates_of([mirror], CUTOFF, close_time=CLOSE, accepted_models={"sn127": lists}, p=P)
    assert distinct["project"] == "huggingface:bob"


def test_tsk10_two_accepted_models_from_one_subnet_in_one_evaluation_are_rejected():
    row_a = {
        "domain": "weights",
        "first_seen": CUTOFF + 100,
        "index": 0,
        "licence": "Apache-2.0",
        "links_left_out": 0,
        "new_files": [
            ["https://huggingface.co/a/m1/resolve/" + "a" * 40 + "/model.safetensors", 10, "1" * 64, "stated"]
        ],
        "new_tree_bytes": 100,
        "new_tree_sha256": "2" * 64,
        "old_files": [
            [
                "https://huggingface.co/Qwen/Qwen3.5-0.8B/resolve/" + PARENT_REV + "/model.safetensors",
                10,
                "3" * 64,
                "stated",
            ]
        ],
        "old_tree_bytes": 100,
        "old_tree_sha256": "4" * 64,
        "platform": "any",
        "position": 0,
        "project": "sn127",
        "published": CUTOFF + 50,
        "published_from": "block of the commitment",
        "sample_offset": 0,
        "source": "sn127",
        "tree_tool": "5" * 64,
        "version_new": "a" * 40,
        "version_old": PARENT_REV,
    }
    row_b = row_a | {"index": 1, "position": 1, "version_new": "b" * 40}
    with pytest.raises(ValueError, match="project"):
        formats.dump("tasks", {"passed": [], "tasks": [row_a, row_b], "v": 1})


def test_tsk10_committed_but_not_accepted_stays_with_publisher_and_not_from_subnet(tmp_path: Path):
    accepted_h, only_committed_h = "1" * 64, "9" * 64
    r_acc, r_only = "a" * 40, "c" * 40
    day_dir, _, _ = _make_subnet_days(
        tmp_path, [], [accepted_h], {accepted_h: ("alice/ok", r_acc), only_committed_h: ("victim/model", r_only)}
    )
    sn_only = _weight_row("sn127", "victim/model", r_only, PARENT_REV)
    hf_victim = _weight_row("huggingface", "victim/model", r_only, "d" * 40, old_repo="base/v", old_rev="d" * 40)
    lists = read_subnet_lists([day_dir], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)
    cands = candidates_of([sn_only, hf_victim], CUTOFF, close_time=CLOSE, accepted_models={"sn127": lists}, p=P)
    assert [(c["source"], c["project"], c["version_new"]) for c in cands] == [
        ("huggingface", "huggingface:victim", r_only)
    ]


def test_tsk10_task_is_drawn_by_block_hash_among_all_accepted_models():
    cands = [
        _weight_row("sn127", f"user{i}/m{i}", f"{i:040x}", PARENT_REV, published=CUTOFF + 100 + i) for i in range(6)
    ]
    for row in cands:
        row["project"] = "sn127"
    winners = {order(cands, f"{seed:064x}")["weights"][0]["version_new"] for seed in range(20)}
    assert len(winners) > 1


def test_tsk10_old_side_is_the_fixed_parent_of_the_subnet(tmp_path: Path):
    h1, r1 = "1" * 64, "a" * 40
    day_dir, _, _ = _make_subnet_days(tmp_path, [], [h1], {h1: ("alice/m1", r1)})
    lists = read_subnet_lists([day_dir], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)
    wrong_version_old_only = _weight_row("sn127", "alice/m1", r1, "0" * 40, old_rev=PARENT_REV)
    wrong_rev = _weight_row("sn127", "alice/m1", r1, "0" * 40, old_repo="other/base", old_rev="0" * 40)
    wrong_parent_repo = _weight_row("sn127", "alice/m1", r1, PARENT_REV, old_repo="other/base")
    wrong_parent_commit = _weight_row("sn127", "alice/m1", r1, PARENT_REV)
    shard = wrong_parent_commit["old_files"][0]
    prefix, _, name = shard[0].rsplit("/", 2)
    shard[0] = f"{prefix}/{'0' * 40}/{name}"
    tampered_parent_hash = _weight_row("sn127", "alice/m1", r1, PARENT_REV)
    tampered_parent_hash["old_files"][0][2] = "f" * 64
    wrong_new_repo = _weight_row("sn127", "alice/m1", r1, PARENT_REV)
    wrong_new_repo["new_files"][0][0] = f"https://huggingface.co/other/m1/resolve/{r1}/model.safetensors"
    for bad in (
        wrong_version_old_only,
        wrong_rev,
        wrong_parent_repo,
        wrong_parent_commit,
        tampered_parent_hash,
        wrong_new_repo,
    ):
        assert candidates_of([bad], CUTOFF, close_time=CLOSE, accepted_models={"sn127": lists}, p=P) == []
    right_parent = _weight_row("sn127", "alice/m1", r1, PARENT_REV)
    kept = candidates_of([right_parent], CUTOFF, close_time=CLOSE, accepted_models={"sn127": lists}, p=P)
    assert len(kept) == 1 and kept[0]["version_old"] == PARENT_REV


def test_tsk10_reuses_a_verified_unchanged_accepted_list(tmp_path):
    digest, rev = "1" * 64, "a" * 40
    day, _, previous = _make_subnet_days(tmp_path, [], [digest], {digest: ("alice/model", rev)})
    path = day / "sn127.replies.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    last = max((r for r in rows if r["url"] == sn127.ACCEPTED), key=lambda r: r["at"])
    repeat = last | {"raw": None, "at": CLOSE}
    for size in (last["bytes"], last["bytes"] + 1, [], True):
        path.write_text("".join(json.dumps(r) + "\n" for r in [*rows, repeat | {"bytes": size}]))
        state = read_subnet_lists([day], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)
        if size == last["bytes"]:
            assert state["close_list"] == {"sha256": previous, "at": CLOSE, "raw": last["raw"]}
            assert list(state["models"]) == [("alice/model", rev)]
        else:
            assert not state["has_accepted_list"] and not state["models"]


def test_tsk10_invalid_size_on_stored_reply_disables_only_the_subnet(tmp_path):
    day, _, _ = _make_subnet_days(tmp_path, [], [], {})
    path = day / "sn127.replies.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    rows[-1]["bytes"] = []
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    state = read_subnet_lists([day], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)
    assert not state["has_accepted_list"] and not state["models"]


@pytest.mark.parametrize("url", [sn127.ACCEPTED, sn127.CHAIN])
@pytest.mark.parametrize("payload", [b"[" * 100_000, b"{", b"[]", b'{"tiers":[1],"result":[1]}', b'{"error":{}}'])
def test_tsk10_a_strange_reply_disables_only_the_subnet(tmp_path, url, payload):
    """The recorder keeps a reply before it reads it. Nested too deeply, it once ended the draw of every validator."""
    day_dir, _, _ = _make_subnet_days(tmp_path, [], ["1" * 64], {"1" * 64: ("alice/m1", "a" * 40)})
    assert read_subnet_lists([day_dir], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)["has_accepted_list"]
    _write_reply(tmp_path, "2026-12-25", "sn127", CLOSE - 5, url, payload)
    stumbles = Stumbles()
    lists = read_subnet_lists([day_dir], "sn127", cutoff_time=CUTOFF, close_time=CLOSE, stumbles=stumbles)
    assert not lists["has_accepted_list"]
    told = url == sn127.CHAIN and b"error" in payload  # a node may say no. Any other form is news for a person
    assert [(row["source"], row["count"], row["all"]) for row in stumbles.rows()] == [("sn127", 1, True)] * (not told)


FILE = {"path": "model.safetensors", "size": 1, "lastCommit": {"date": "2026-12-25T00:00:00Z", "id": "a" * 40}}


@pytest.mark.parametrize("payload", [b"[" * 100_000, b"{", b"{}", b"[1]", json.dumps([FILE | {"lfs": None}]).encode()])
def test_tsk10_a_strange_list_of_files_is_passed_over(tmp_path, payload):
    day_dir, _, _ = _make_subnet_days(tmp_path, [], ["1" * 64], {"1" * 64: ("alice/m1", "a" * 40)})
    url = f"https://huggingface.co/api/models/alice/m1/tree/{'a' * 40}?recursive=true&expand=true"
    _write_reply(tmp_path, "2026-12-25", "sn127", CLOSE - 5, url, payload)
    assert read_subnet_lists([day_dir], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)["has_accepted_list"]


def test_tsk10_a_stored_reply_of_the_same_length_but_another_hash_is_no_proof(tmp_path):
    digest, rev = "1" * 64, "a" * 40
    day, _, close = _make_subnet_days(tmp_path, [], [digest], {digest: ("alice/model", rev)})
    path = day / "sn127" / f"{close}.zst"
    path.write_bytes(zstd.compress(zstd.decompress(path.read_bytes()).replace(b"1" * 64, b"2" * 64)))
    state = read_subnet_lists([day], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)
    assert not state["has_accepted_list"] and not state["models"]


def test_tsk10_a_model_accepted_before_the_cutoff_stays_old_when_it_comes_back(tmp_path):
    back, new = "1" * 64, "2" * 64
    models = {back: ("alice/model", "a" * 40), new: ("bob/model", "b" * 40)}
    # The lists at the cutoff and at the close do not show that `back` was there an hour before.
    day, _, _ = _make_subnet_days(tmp_path, [], [back, new], models)
    before = json.dumps({"as_of": 0, "tiers": [{"pool": "d3-lite", "intake": {"graded": [back]}}]}).encode()
    _write_reply(tmp_path, day.name, "sn127", CUTOFF - 3600, sn127.ACCEPTED, before)
    state = read_subnet_lists([day], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)
    assert list(state["models"]) == [("bob/model", "b" * 40)]


def test_tsk10_the_new_files_are_those_of_the_committed_revision(tmp_path):
    digest, rev = "1" * 64, "a" * 40
    day, _, _ = _make_subnet_days(tmp_path, [], [digest], {digest: ("alice/model", rev)})
    row = _weight_row("sn127", "alice/model", rev, PARENT_REV)
    ((_, size, oid, _),) = row["new_files"]
    commit = {"id": rev, "date": "2026-12-25T00:00:00.000Z"}
    item = {"path": "model.safetensors", "size": size, "lfs": {"oid": oid}, "lastCommit": commit}
    url = f"https://huggingface.co/api/models/alice/model/tree/{rev}?recursive=true&expand=true"
    _write_reply(tmp_path, day.name, "sn127", CUTOFF + 60, url, json.dumps([item]).encode())
    lists = {"sn127": read_subnet_lists([day], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)}
    assert len(candidates_of([row], CUTOFF, close_time=CLOSE, accepted_models=lists, p=P)) == 1
    row["new_files"][0][2] = "0" * 64
    assert candidates_of([row], CUTOFF, close_time=CLOSE, accepted_models=lists, p=P) == []


def test_tsk10_without_stored_hashed_accepted_list_subnet_supplies_nothing(tmp_path: Path):
    h1, r1 = "1" * 64, "a" * 40
    sn_row = _weight_row("sn127", "alice/m1", r1, PARENT_REV)
    hf_other = _weight_row("huggingface", "indep/model", "e" * 40, "f" * 40, old_repo="base/m", old_rev="f" * 40)
    # 1. No accepted_models provided at all.
    assert candidates_of([sn_row], CUTOFF, close_time=CLOSE, p=P) == []

    # 2. Tamper or delete cutoff_list alone, then close_list alone (even when an earlier valid snapshot exists).
    for which in ("cutoff_list", "close_list"):
        for mode in ("corrupt", "unlink"):
            case_root = tmp_path / f"{which}_{mode}"
            day_dir, _, _ = _make_subnet_days(case_root, [], [h1], {h1: ("alice/m1", r1)})
            # Add an earlier snapshot before cutoff and before close so silent fallback would succeed if buggy.
            _write_reply(
                case_root,
                day_dir.name,
                "sn127",
                (CUTOFF - 50) if which == "cutoff_list" else (CLOSE - 50),
                sn127.ACCEPTED,
                json.dumps(
                    {
                        "as_of": 0,
                        "tiers": [{"pool": "d3-lite", "intake": {"graded": [h1] if which == "close_list" else []}}],
                    }
                ).encode(),
            )
            base = read_subnet_lists([day_dir], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)
            assert base["has_accepted_list"] is True
            target = case_root / base[which]["raw"]
            if mode == "corrupt":
                target.write_bytes(zstd.compress(b'{"tiers":[]}'))
            else:
                target.unlink()
            lists = read_subnet_lists([day_dir], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)
            assert lists["has_accepted_list"] is False
            kept = candidates_of([sn_row, hf_other], CUTOFF, close_time=CLOSE, accepted_models={"sn127": lists}, p=P)
            assert [c["source"] for c in kept] == ["huggingface"]

    # 3. Single observation after cutoff (no baseline at/before cutoff) supplies nothing.
    first_root = tmp_path / "first_only"
    day_first = first_root / "2026-12-25"
    day_first.mkdir(parents=True)
    _write_reply(
        first_root,
        day_first.name,
        "sn127",
        CLOSE - 10,
        sn127.ACCEPTED,
        json.dumps({"as_of": 1, "tiers": [{"pool": "d3-lite", "intake": {"graded": [h1]}}]}).encode(),
    )
    assert read_subnet_lists([day_first], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)["has_accepted_list"] is False

    # 4. Already accepted at cutoff, and A -> B -> A reversion before close, supply nothing.
    old_root = tmp_path / "old_acc"
    day_old, _, _ = _make_subnet_days(old_root, [h1], [h1], {h1: ("alice/m1", r1)})
    old_lists = read_subnet_lists([day_old], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)
    assert old_lists["has_accepted_list"] is True and old_lists["models"] == {}

    rev_root = tmp_path / "aba"
    day_rev, cut_sha, _ = _make_subnet_days(rev_root, [], [h1], {h1: ("alice/m1", r1)})
    cut_raw = zstd.decompress((day_rev / "sn127" / f"{cut_sha}.zst").read_bytes())
    _write_reply(rev_root, day_rev.name, "sn127", CLOSE - 1, sn127.ACCEPTED, cut_raw)
    rev_lists = read_subnet_lists([day_rev], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)
    assert rev_lists["close_list"]["sha256"] == cut_sha and rev_lists["models"] == {}

    # 5. Post-close chain commitment is ignored, and repeated commitments preserve first sight.
    late_root = tmp_path / "late_chain"
    day_late, _, _ = _make_subnet_days(late_root, [], [h1], {h1: ("alice/m1", r1)})
    replies_path = day_late / "sn127.replies.jsonl"
    rows = [json.loads(ln) for ln in replies_path.read_text().splitlines()]
    rows[0]["at"] = CLOSE + 1
    replies_path.write_text("".join(json.dumps(x) + "\n" for x in rows))
    assert read_subnet_lists([day_late], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)["models"] == {}

    rep_root = tmp_path / "repeat_chain"
    day_rep, _, _ = _make_subnet_days(rep_root, [], [h1], {h1: ("alice/m1", r1)})
    second_text = f"zilsb3:d3-lite:{h1}:{'f' * 40}:mallory/overwrite".encode()
    second_chunks = [second_text[i : i + 128] for i in range(0, len(second_text), 128)]
    second_chain = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": [
                {"block": "0x0", "changes": [[f"{sn127.COMMITMENTS}00", _stored_commitment(200, *second_chunks)]]}
            ],
        }
    ).encode()
    _write_reply(rep_root, day_rep.name, "sn127", CUTOFF + 90, sn127.CHAIN, second_chain)
    rep_lists = read_subnet_lists([day_rep], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)
    assert list(rep_lists["models"]) == [("alice/m1", r1)]

    # 6. Malformed payloads and over-limit .zst replies fail closed without raising and disable only sn127.
    for idx, (url, payload) in enumerate(
        (
            (sn127.ACCEPTED, b'{"tiers":[null]}'),
            (sn127.ACCEPTED, b'{"tiers":[{"pool":"d3-lite","intake":{"graded":["not-a-hash"]}}]}'),
            (sn127.CHAIN, b'{"result":[{"changes":[["key"]]}]}'),
            (sn127.ACCEPTED, b'{"tiers":[' + b" " * 20_000_100 + b"]} "),
        )
    ):
        bad_root = tmp_path / f"malformed_{idx}"
        day_bad, _, _ = _make_subnet_days(bad_root, [], [h1], {h1: ("alice/m1", r1)})
        _write_reply(bad_root, day_bad.name, "sn127", CLOSE - 1, url, payload)
        bad_lists = read_subnet_lists([day_bad], "sn127", cutoff_time=CUTOFF, close_time=CLOSE)
        assert bad_lists["has_accepted_list"] is False and bad_lists["models"] == {}
        kept = candidates_of([sn_row, hf_other], CUTOFF, close_time=CLOSE, accepted_models={"sn127": bad_lists}, p=P)
        assert [c["source"] for c in kept] == ["huggingface"]


@pytest.mark.parametrize("sample_len", [P["sample_bytes"], P["sample_bytes"] // 2, P["sample_bytes"] * 2])
def test_select_tasks_runs_weights_end_to_end_with_sample_offset(tmp_path: Path, sample_len):
    """Also in a round whose version of the rules has another sample than the newest."""
    p = P | {"tasks_per_round": 1, "sample_bytes": sample_len}
    total = sample_len + 16
    old_b = _st_blob({"model.w": ("BF16", [total // 2], b"a" * total)})
    new_b = _st_blob({"w": ("BF16", [total // 2], b"b" * total)})
    u_old = f"https://huggingface.co/base/m/resolve/{'1' * 40}/model.safetensors"
    u_new = f"https://huggingface.co/org/m/resolve/{'2' * 40}/model.safetensors"
    row = {
        "domain": "weights",
        "first_seen": CUTOFF + 200,
        "licence": "Apache-2.0",
        "new_files": [[u_new, len(new_b), sha256(new_b).hexdigest(), "stated"]],
        "old_files": [[u_old, len(old_b), sha256(old_b).hexdigest(), "stated"]],
        "platform": "any",
        "project": "huggingface:org",
        "project_since": CUTOFF - 200 * 86_400,
        "published": CUTOFF + 100,
        "published_from": "lastCommit:date",
        "source": "huggingface",
        "v": 1,
        "version_new": "2" * 40,
        "version_old": "1" * 40,
    }
    get = _range_getter({u_old: old_b, u_new: new_b})
    # Force tasks_per_round=1 to test one task end to end without inventing 24 models.
    result = select_tasks(
        [row],
        BLOCK_HASH,
        CUTOFF,
        tmp_path / "work",
        domains_only=["weights"],
        p=p,
        get=get,
    )
    assert result["few"] == []
    (task,) = result["tasks"]["tasks"]
    assert task["sample_offset"] == sample_offset(BLOCK_HASH, "huggingface:org", "2" * 40, total, p)
    assert task["old_tree_sha256"] == sha256(formats.tree({"bf16": b"a" * sample_len})).hexdigest()
    assert task["new_tree_sha256"] == sha256(formats.tree({"bf16": b"b" * sample_len})).hexdigest()
    restore_task([row], BLOCK_HASH, task, tmp_path / "again", p, get)  # The same sample, long after the draw.
    for side, letter in (("old", b"a"), ("new", b"b")):
        tree = tmp_path / "again/weights/0000" / f"{side}.tree"
        assert tree.read_bytes() == formats.tree({"bf16": letter * sample_len})


def test_a_busy_hub_stops_the_draw_and_does_not_pass_the_model_over(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(package.time, "sleep", lambda _: None)
    row = _weight_row("huggingface", "org/m", "2" * 40, "1" * 40, old_repo="base/m")
    cands = candidates_of([row], CUTOFF, p=P)
    # What is said about the files of the model, whether the Hub gives another file, and the code of the model.
    answers = [
        ("status 503, None", False, None),
        ("status 503, None", True, "T_GONE"),
        ("status 404, None", False, "T_GONE"),
    ]
    for number, (said, well, passed_as) in enumerate(answers):

        def get(url, path, *_, said=said, well=well, **__):
            if well and url in weights.FILES["canaries"]:
                path.write_bytes(b"here")
                return FetchReply(url, None, None, 4, "")
            raise Refused("F_UNREACHABLE", said)

        def draw(get=get, name=str(number)):
            return select_tasks(cands, BLOCK_HASH, CUTOFF, tmp_path / name, domains_only=["weights"], p=P, get=get)

        if passed_as:
            drawn = draw()
            assert [line["code"] for line in drawn["tasks"]["passed"]] == [passed_as]
            (gone,) = drawn["gone"]
            assert (gone["domain"], gone["position"], gone["project"]) == ("weights", 0, "huggingface:org")
            assert (
                gone["answered"] == ("404" in said) and "https://huggingface.co/" in gone["why"] and said in gone["why"]
            )
        else:
            with pytest.raises(Refused, match="F_UNREACHABLE"):
                draw()
