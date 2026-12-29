"""Shared safetensors range sampling, verification and normalisation for AI weights adapters.

Follows docs/engine.md, section 6: match tensors agreeing in name (one leading `model.` removed), shape and type
(`BF16`, `F16`, `F32`); keep the type with the most bytes; sort by UTF-8 name; cut `sample_bytes` at `sample_offset`
via exact HTTP Range requests; emit a tree stream with one file named `bf16`, `f16` or `f32`.
"""

import hashlib
import os
import re
import shutil
import stat
import struct
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from nomon.fetch import download
from nomon.foreign import loads
from spec import formats
from spec.codes import Refused
from spec.formats import HASH
from spec.params import names
from spec.tasks import project, sample_offset

from . import record
from .memory import File, Gone, Memory, P, seconds
from .package import GoneFile, fetch_directory, fetch_file, in_origins, may_store

HUB = "https://huggingface.co"
FIELDS = "sha", "tags", "gated", "createdAt", "lastModified", "downloads", "likes"
OPEN = names("weights_licences")
ADAPTER_TAGS = frozenset({"adapter", "adapter-transformers", "adapters", "lora", "peft", "qlora"})
REPOSITORY = r"(?:[\w.-]+/)?[\w.-]+"
# What the usual library loads: one file or numbered parts, whose names have two forms. Other copies in a repository,
# such as older checkpoints, are not the model.
WEIGHTS = r"model(-\d{5}-of-\d{5}|\.safetensors-\d{5}-of-\d{5})?\.safetensors"
RESOLVE_PATH = re.compile(rf"^/({REPOSITORY})/resolve/([0-9a-f]{{40}})/({WEIGHTS})$")
SUPPORTED_DTYPES = ("BF16", "F16", "F32")
TREE_NAMES = frozenset(name.lower() for name in SUPPORTED_DTYPES)
HEADER_LEN_BYTES = 8
F64_BYTES = 8
ALIGN_BYTES = 4
F32_BYTES = 4
HALF_BYTES = 2
DTYPE_BYTES = {
    "BOOL": 1,
    "U8": 1,
    "I8": 1,
    "F8_E4M3": 1,
    "F8_E5M2": 1,
    "I16": HALF_BYTES,
    "U16": HALF_BYTES,
    "F16": HALF_BYTES,
    "BF16": HALF_BYTES,
    "I32": F32_BYTES,
    "U32": F32_BYTES,
    "F32": F32_BYTES,
    "F64": F64_BYTES,
    "I64": F64_BYTES,
    "U64": F64_BYTES,
}
FILES = record.terms_of("huggingface")["files"]  # the files of both sources of weights lie there
MOST_REQUESTS, MOST_HEADER_BYTES = FILES["most_requests"], FILES["most_header_bytes"]
STATED_PROOF = "whole-file SHA-256 stated by source (lfs.oid); sample bytes verified locally"

type TensorInfo = tuple[str, int, int, str, list[int]]  # (url, data_start, byte_len, dtype, shape)


def _pages(since: Memory, url: str):
    """All replies of a list that is cut into pages."""
    while url:
        reply = since.ask(url)
        yield reply
        further = re.search(r'<([^>]+)>; rel="next"', reply.headers.get("link", ""))
        url = further[1] if further else ""


def page_of(since: Memory, repository: str, revision: str | None = None) -> dict:
    target = f"{repository}/revision/{revision}" if revision else repository
    return since.ask(f"{HUB}/api/models/{target}?{urlencode({'expand': FIELDS}, doseq=True)}").json()


def files_from_tree_items(repository: str, items: Sequence[dict]) -> tuple[list[File], str, int]:
    """Extract top-level safetensors weight files, their latest weight-touch commit and its timestamp."""
    files = {
        item["path"]: item for item in items if isinstance(item, dict) and re.fullmatch(WEIGHTS, item.get("path", ""))
    }
    if not files:
        raise Gone(f"{repository} has no weight files at its top")
    if "model.safetensors" in files:
        files = {"model.safetensors": files["model.safetensors"]}
    date, commit = max((file["lastCommit"]["date"], file["lastCommit"]["id"]) for file in files.values())
    place = f"{HUB}/{repository}/resolve/{commit}"
    stated: list[File] = [
        (f"{place}/{path}", file["size"], file.get("lfs", {}).get("oid"), "stated")
        for path, file in sorted(files.items())
    ]
    return stated, commit, seconds(date)


def weights_of(since: Memory, repository: str, revision: str, *, keep: bool = False) -> tuple[Sequence[File], str, int]:
    """The weight files at a revision, and the last commit that touched one of them, with its time."""
    items: list[dict] = []
    for page in _pages(since, f"{HUB}/api/models/{repository}/tree/{revision}?recursive=true&expand=true"):
        if keep:
            since.keep(page)
        items.extend(page.json())
    return files_from_tree_items(repository, items)


def is_adapter_model(model: dict) -> bool:
    tags = [tag.lower() for tag in (model.get("tags") or ()) if isinstance(tag, str)]
    return any(tag in ADAPTER_TAGS or tag.startswith("base_model:adapter:") for tag in tags)


def licence_of(model: dict) -> str | None:
    """Single unambiguous open weights licence of a non-adapter model page, or None."""
    if is_adapter_model(model):
        return None
    tags = [tag for tag in (model.get("tags") or ()) if isinstance(tag, str)]
    licences = {tag.removeprefix("license:").strip().lower() for tag in tags if tag.startswith("license:")}
    if len(licences) != 1:
        return None
    only = next(iter(licences))
    return only if only in OPEN else None


def files_signature(entries: Sequence) -> tuple[tuple[str, int, str], ...] | None:
    """Canonical `((filename, size, sha256), ...)` fingerprint of a weight file list, or None if malformed."""
    if not entries:
        return None
    items: list[tuple[str, int, str]] = []
    seen_names: set[str] = set()
    for entry in entries:
        if not isinstance(entry, list | tuple) or len(entry) != F32_BYTES:
            return None
        url, size, sha, how = entry
        if not isinstance(url, str) or type(size) is not int or size <= 0:
            return None
        if not isinstance(sha, str) or not re.fullmatch(HASH, sha) or how != "stated":
            return None
        match = RESOLVE_PATH.fullmatch(urlsplit(url).path)
        if match is None or match[3] in seen_names:
            return None
        seen_names.add(match[3])
        items.append((match[3], size, sha))
    return tuple(sorted(items))


def parse_resolve_side(entries: Sequence, origins: Sequence[str]) -> tuple[str, str, tuple[tuple[str, int, str], ...]]:
    """Validate weight file URLs on one side and return `(repo_lower, resolve_commit_lower, files_signature)`."""
    if not entries:
        raise Refused("T_FORMAT", "weight file list is empty")
    repos: set[str] = set()
    commits: set[str] = set()
    for entry in entries:
        if not isinstance(entry, list | tuple) or len(entry) != F32_BYTES:
            raise Refused("T_FORMAT", "weight file entry must have 4 fields")
        url = entry[0]
        if not in_origins(url, origins):
            raise Refused("T_TERMS", f"{url}: outside official origins")
        parts = urlsplit(url)
        match = None if parts.query else RESOLVE_PATH.fullmatch(parts.path)
        if match is None:
            raise Refused("T_FORMAT", f"{url}: not a canonical weight resolve path")
        repos.add(match[1].lower())
        commits.add(match[2].lower())
    sig = files_signature(entries)
    if sig is None or len(repos) != 1 or len(commits) != 1:
        raise Refused("T_FORMAT", "inconsistent or invalid weight shard entries")
    return next(iter(repos)), next(iter(commits)), sig


def _origins_of(source: str) -> tuple[str, ...]:
    terms = record.terms_of(source)
    if not may_store(terms):
        raise Refused("T_TERMS", f"{source}: storing files is not allowed")
    return tuple(terms["files"].get("origins") or terms["ask"]["origins"])


def _check_entries(source: str, candidate: dict, origins: tuple[str, ...]) -> None:
    for side in ("old_files", "new_files"):
        entries = candidate.get(side) or []
        if not entries:
            raise Refused("T_FORMAT", f"{source}: {side} must name at least one weight file")
        for entry in entries:
            url = entry[0]
            if not in_origins(url, origins):
                raise Refused("T_TERMS", f"{url}: outside allowed origins of {source}")


def _check_block_hash(block_hash: str | None) -> str:
    if not isinstance(block_hash, str) or not re.fullmatch(HASH, block_hash):
        raise ValueError("no block hash, no draw")
    return block_hash


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict:
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def _no_constant(name: str):
    raise ValueError(f"{name} is not a number in JSON")


class _Ranges:
    """Reads the ranges of one candidate, within one deadline, one number of requests and one sum of header bytes."""

    def __init__(self, scratch: Path, p: dict[str, int], get: Callable):
        self.tmp, self.p, self.get = scratch / "range.bin", p, get
        self.deadline = time.monotonic() + p["max_bundle_seconds"]
        self.requests, self.header_bytes = MOST_REQUESTS, MOST_HEADER_BYTES

    def take(self, requests: int) -> None:
        """Count requests before the first of them is sent."""
        self.requests -= requests
        if self.requests < 0:
            raise Refused("T_FORMAT", f"the sample of this model takes more than {MOST_REQUESTS} requests")

    def read(self, url: str, start: int, end: int) -> bytes:
        if not (0 <= start < end):
            raise Refused("T_FORMAT", f"{url}: invalid range {start}..{end}")
        part = {"Range": f"bytes={start}-{end - 1}"}
        try:
            fetch_file(self.get, FILES, url, self.tmp, end - start, self.deadline, self.p, headers=part)
            data = self.tmp.read_bytes()
        except Refused as refused:
            if refused.code == "F_SIZE":
                raise GoneFile(f"{url}: {refused}") from None
            raise
        finally:
            self.tmp.unlink(missing_ok=True)
        if len(data) != end - start:
            raise GoneFile(f"{url}: got {len(data)} of {end - start} bytes")
        return data

    def header(self, url: str, stated_size: int | None) -> bytes:
        """The header of one file. One limit is for this file, one for the headers of both sides, in memory together."""
        size = struct.unpack("<Q", self.read(url, 0, HEADER_LEN_BYTES))[0]
        cap = min(self.header_bytes, self.p["max_round_file_bytes"])
        if stated_size is not None:
            cap = min(cap, stated_size - HEADER_LEN_BYTES)
        if size == 0 or size > cap:
            raise Refused("T_FORMAT", f"{url}: header length {size} out of bounds (cap {cap})")
        self.header_bytes -= size
        return self.read(url, HEADER_LEN_BYTES, HEADER_LEN_BYTES + size)


def _valid_utf8(text: object) -> bool:
    if not isinstance(text, str):
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _expected_span_bytes(dtype: str, shape: list[int], span_bytes: int) -> bool:
    width = DTYPE_BYTES.get(dtype)
    if width is None:
        return False
    if 0 in shape:
        return span_bytes == 0
    total = width
    for dim in shape:
        total *= dim
        if total > span_bytes:
            return False
    return total == span_bytes


def _check_header_metadata(meta_block: object, url: str) -> None:
    if not isinstance(meta_block, dict) or not all(_valid_utf8(k) and _valid_utf8(v) for k, v in meta_block.items()):
        raise Refused("T_FORMAT", f"{url}: invalid safetensors __metadata__")


def _parse_tensor_entry(
    raw_name: object, info: object, url: str, data_base: int, stated_size: int | None
) -> tuple[str, TensorInfo, tuple[int, int]]:
    if not _valid_utf8(raw_name) or not raw_name or not isinstance(info, dict):
        raise Refused("T_FORMAT", f"{url}: invalid tensor name or metadata")
    assert isinstance(raw_name, str)
    offsets, dtype, shape = info.get("data_offsets"), info.get("dtype"), info.get("shape")
    if (
        info.keys() != {"data_offsets", "dtype", "shape"}
        or not isinstance(offsets, list)
        or len(offsets) != HALF_BYTES
        or not all(type(v) is int for v in offsets)
        or not (0 <= offsets[0] <= offsets[1])
        or not isinstance(dtype, str)
        or not isinstance(shape, list)
        or not all(type(dim) is int and dim >= 0 for dim in shape)
    ):
        raise Refused("T_FORMAT", f"{url}: invalid metadata for tensor {raw_name!r}")
    span_len = offsets[1] - offsets[0]
    if not _expected_span_bytes(dtype, shape, span_len):
        raise Refused("T_FORMAT", f"{url}: tensor {raw_name!r} shape/dtype disagrees with data_offsets")
    if stated_size is not None and data_base + offsets[1] > stated_size:
        raise Refused("T_FORMAT", f"{url}: tensor {raw_name!r} exceeds stated shard size")
    name = raw_name.removeprefix("model.")
    if not name:
        raise Refused("T_FORMAT", f"{url}: empty tensor name {raw_name!r}")
    return name, (url, data_base + offsets[0], span_len, dtype, shape), (offsets[0], offsets[1])


def _parse_header(raw: bytes, url: str, stated_size: int | None) -> dict[str, TensorInfo]:
    try:
        meta = loads(raw, object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
    except ValueError as err:
        raise Refused("T_FORMAT", f"{url}: bad safetensors header: {err}") from None
    if not isinstance(meta, dict):
        raise Refused("T_FORMAT", f"{url}: safetensors header is not an object")
    data_base = HEADER_LEN_BYTES + len(raw)
    out: dict[str, TensorInfo] = {}
    spans: list[tuple[int, int]] = []
    for raw_name, info in meta.items():
        if raw_name == "__metadata__":
            _check_header_metadata(info, url)
            continue
        name, entry, span = _parse_tensor_entry(raw_name, info, url, data_base, stated_size)
        if name in out:
            raise Refused("T_FORMAT", f"{url}: duplicate tensor {name!r}")
        out[name] = entry
        if span[0] < span[1]:
            spans.append(span)
    spans.sort()
    for idx in range(1, len(spans)):
        if spans[idx - 1][1] > spans[idx][0]:
            raise Refused("T_FORMAT", f"{url}: overlapping tensor data_offsets")
    return out


def _read_side_tensors(entries: Sequence, ranges: _Ranges) -> dict[str, TensorInfo]:
    tensors: dict[str, TensorInfo] = {}
    for entry in sorted(entries, key=lambda item: item[0]):
        url, stated_size = entry[0], entry[1]
        if stated_size is not None and (type(stated_size) is not int or stated_size <= HEADER_LEN_BYTES):
            raise Refused("T_FORMAT", f"{url}: invalid shard size {stated_size!r}")
        shard = _parse_header(ranges.header(url, stated_size), url, stated_size)
        for name, info in shard.items():
            if name in tensors:
                raise Refused("T_FORMAT", f"{url}: duplicate tensor {name!r} across shards")
            tensors[name] = info
    return tensors


def select_window(
    old_tensors: dict[str, TensorInfo],
    new_tensors: dict[str, TensorInfo],
    block_hash: str,
    proj: str,
    version_new: str,
    p: dict[str, int],
) -> tuple[str, int, int, list[tuple[str, int, int]]]:
    """Return `(dtype_lower, offset, total_bytes, [(tensor_name, tensor_offset, length), ...])`."""
    same = {
        name: info
        for name, info in new_tensors.items()
        if name in old_tensors and old_tensors[name][2:] == info[2:] and info[3] in SUPPORTED_DTYPES
    }
    if not same:
        raise Refused("T_SIZE", f"{proj}: no matching BF16/F16/F32 tensors")
    totals: dict[str, int] = {}
    for info in same.values():
        totals[info[3]] = totals.get(info[3], 0) + info[2]
    dtype = max(totals, key=lambda kind: (totals[kind], kind))
    total = totals[dtype]
    offset = sample_offset(block_hash, proj, version_new, total, p)
    sample_len = p["sample_bytes"]
    places: list[tuple[str, int, int]] = []
    passed = 0
    for name in sorted((k for k, info in same.items() if info[3] == dtype), key=str.encode):
        size = same[name][2]
        start, end = max(offset, passed), min(offset + sample_len, passed + size)
        if start < end:
            places.append((name, start - passed, end - start))
        passed += size
    return dtype.lower(), offset, total, places


def _spans(tensors: dict[str, TensorInfo], places: list[tuple[str, int, int]]) -> list[tuple[str, int, int]]:
    """Where the places lie, as (url, start, end). Neighbours in one file become one range."""
    spans: list[tuple[str, int, int]] = []
    for name, rel_start, length in places:
        url, data_start = tensors[name][:2]
        start = data_start + rel_start
        end = start + length
        if spans:
            before, first, last = spans[-1]
            if (before, last) == (url, start):
                start = first
                spans.pop()
        spans.append((url, start, end))
    return spans


def _cut_side(spans: list[tuple[str, int, int]], dest: Path, expected_len: int, ranges: _Ranges) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(f".{dest.name}.part")
    digest = hashlib.sha256()
    written = 0
    try:
        with part.open("wb") as handle:
            for span in spans:
                chunk = ranges.read(*span)
                handle.write(chunk)
                digest.update(chunk)
                written += len(chunk)
            if written != expected_len:
                raise Refused("T_SIZE", f"cut {written} of {expected_len} sample bytes")
            handle.flush()
            os.fsync(handle.fileno())
        part.replace(dest)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return digest.hexdigest()


def fetch_sample(
    source: str,
    candidate: dict,
    folder: Path,
    *,
    p: dict[str, int] = P,
    get: Callable = download,
) -> dict:
    """Read safetensors headers and cut the deterministic 8 MiB sample of both sides via HTTP Range requests."""
    origins = _origins_of(source)
    _check_entries(source, candidate, origins)
    block_hash = _check_block_hash(candidate.get("block_hash"))
    proj = candidate.get("project") or project(source, candidate["name"], candidate.get("addresses") or [])
    version_new = candidate["version_new"]

    folder = fetch_directory(folder)
    scratch = folder / ".scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    ranges = _Ranges(scratch, p, get)
    try:
        ranges.take(2 * (len(candidate["old_files"]) + len(candidate["new_files"])))
        old_tensors = _read_side_tensors(candidate["old_files"], ranges)
        new_tensors = _read_side_tensors(candidate["new_files"], ranges)
        dtype, offset, total, places = select_window(old_tensors, new_tensors, block_hash, proj, version_new, p)
        sample_len = p["sample_bytes"]
        old_path, new_path = folder / "old" / dtype, folder / "new" / dtype
        old_spans, new_spans = _spans(old_tensors, places), _spans(new_tensors, places)
        ranges.take(len(old_spans) + len(new_spans))
        old_sha = _cut_side(old_spans, old_path, sample_len, ranges)
        new_sha = _cut_side(new_spans, new_path, sample_len, ranges)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    return {
        "source": source,
        "old": old_path,
        "new": new_path,
        "old_files": [list(entry) for entry in sorted(candidate["old_files"], key=lambda item: item[0])],
        "new_files": [list(entry) for entry in sorted(candidate["new_files"], key=lambda item: item[0])],
        "sample": {
            "block_hash": block_hash,
            "bytes": sample_len,
            "dtype": dtype,
            "length": total,
            "new_sha256": new_sha,
            "offset": offset,
            "old_sha256": old_sha,
            "project": proj,
            "slices": [[name, rel, length] for name, rel, length in places],
            "version_new": version_new,
        },
    }


def _digest_regular(path: Path) -> tuple[int, str]:
    try:
        mode = path.lstat().st_mode
    except OSError:
        raise GoneFile(f"{path}: file missing") from None
    if not stat.S_ISREG(mode):
        raise Refused("T_FORMAT", f"{path}: not a regular file")
    with path.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
        size = handle.seek(0, os.SEEK_END)
    return size, digest


def verify_sample(source: str, files: dict, *, p: dict[str, int] = P) -> dict:
    """Verify stated whole-file hashes (lfs.oid) and local sample SHA-256s for both sides."""
    if files.get("source") != source:
        raise Refused("T_FORMAT", f"{source}: mismatched source {files.get('source')!r}")
    origins = _origins_of(source)
    _check_entries(source, files, origins)
    for side in ("old_files", "new_files"):
        for entry in files[side]:
            if len(entry) != 4:
                raise Refused("T_FORMAT", f"{source}: {side} entry must have 4 fields")
            url, size, stated_sha, how = entry
            if type(size) is not int or size <= 0:
                raise Refused("T_FORMAT", f"{url}: invalid whole-file size {size!r}")
            if not isinstance(stated_sha, str) or not re.fullmatch(HASH, stated_sha):
                raise Refused("T_FORMAT", f"{url}: missing or invalid stated whole-file SHA-256")
            if how != "stated":
                raise Refused("T_FORMAT", f"{url}: whole-file hash must be marked 'stated'")

    sample = files.get("sample")
    if not isinstance(sample, dict):
        raise Refused("T_FORMAT", f"{source}: missing sample metadata")
    dtype = sample.get("dtype")
    if dtype not in TREE_NAMES:
        raise Refused("T_FORMAT", f"{source}: invalid sample dtype {dtype!r}")
    expected_offset = sample_offset(sample["block_hash"], sample["project"], sample["version_new"], sample["length"], p)
    if sample.get("offset") != expected_offset or expected_offset % ALIGN_BYTES != 0:
        raise Refused("T_FORMAT", f"{source}: sample offset mismatch")
    if sample.get("bytes") != p["sample_bytes"]:
        raise Refused("T_SIZE", f"{source}: sample byte count mismatch")

    for side in ("old", "new"):
        path = Path(files[side])
        if path.name != dtype:
            raise Refused("T_FORMAT", f"{path}: expected sample file named {dtype!r}")
        size, actual = _digest_regular(path)
        if size != sample["bytes"]:
            raise GoneFile(f"{side}: got {size} of {sample['bytes']} bytes", found_sha256=actual)
        if actual != sample[f"{side}_sha256"]:
            raise GoneFile(f"{side}: sample SHA-256 mismatch", found_sha256=actual)

    return {
        "source": source,
        "dtype": dtype,
        "sample_offset": expected_offset,
        "old": STATED_PROOF,
        "new": STATED_PROOF,
        "old_files": [list(entry) for entry in files["old_files"]],
        "new_files": [list(entry) for entry in files["new_files"]],
    }


def normalise_sample(
    file: Path,
    output: Path | None = None,
    *,
    limit: int | None = None,
    p: dict[str, int] = P,
) -> dict:
    """Wrap one cut sample file (`bf16`, `f16` or `f32`) into a canonical tree stream offline."""
    try:
        info = file.lstat()
    except OSError:
        raise Refused("T_FORMAT", f"{file}: file missing") from None
    if not stat.S_ISREG(info.st_mode):
        raise Refused("T_FORMAT", f"{file}: not a regular file")
    dtype = file.name
    if dtype not in TREE_NAMES:
        raise Refused("T_FORMAT", f"{file}: weight sample file must be named bf16, f16 or f32")
    cap = p["max_task_bytes"] if limit is None else limit
    if info.st_size == 0 or info.st_size > cap:
        raise Refused("T_SIZE", f"{file}: size {info.st_size} exceeds limit {cap}")
    align = F32_BYTES if dtype == "f32" else HALF_BYTES
    if info.st_size % align != 0:
        raise Refused("T_FORMAT", f"{file}: size {info.st_size} is not a multiple of {align}")
    data = file.read_bytes()
    stream = formats.tree({dtype: data})
    if len(stream) > cap:
        raise Refused("T_SIZE", f"{file}: tree stream {len(stream)} exceeds limit {cap}")
    out = output if output is not None else file.with_suffix(".tree")
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(f".{out.name}.part")
    try:
        with part.open("wb") as handle:
            handle.write(stream)
            handle.flush()
            os.fsync(handle.fileno())
        part.replace(out)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return {
        "path": out,
        "bytes": len(stream),
        "sha256": hashlib.sha256(stream).hexdigest(),
        "links_left_out": 0,
        "licence": None,
    }
