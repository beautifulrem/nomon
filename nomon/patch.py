"""Whole-model delta patches (`NOMONPT1`, `docs/formats.md`, section 10; CLI-08).

    nomon-patch pack   OLD NEW PATCH [--old PATH ...]
    nomon-patch unpack OLD PATCH NEW [--old PATH ...]

Cuts files and `.safetensors` models into independent pieces of at most `sample_bytes` (8 MiB),
matches tensors across shards by name and shape, runs a release Wasm codec through `nomon-runner batch`,
and renames restored files only after every SHA-256 matches the patch header.

A clean exit from `unpack` proves that the patch is undamaged and consistent with its own header,
not that the model is authentic: the caller must still compare the output with its own expected hash.
"""

from __future__ import annotations

import argparse
import array
import concurrent.futures as cf
import hashlib
import json
import math
import os
import queue
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, BinaryIO, Self

from nomon.foreign import loads
from spec.codes import Refused
from spec.formats import MAX_INTEGER, decode, dump, encode, fits, tree_head
from spec.params import load as load_params

MAGIC = b"NOMONPT1"
MAX_HEADER_BYTES = 16 << 20
# The safetensors library stops at 100 MB, for which Python needs gigabytes. Models of 1.7 GB have 60 KB. With 8 MiB
# of the smallest tensors `pack` stays under 200 MiB. A larger header is packed as plain bytes.
MAX_SAFETENSORS_HEADER = 8 << 20
MAX_OLD_ROOTS = 6
DEFAULT_MAX_OUTPUT_BYTES = 64 << 30
PIECE_TYPES = ("bf16", "f16", "f32", "raw")
PIECE_KINDS = ("codec", "copy", "stored")
DTYPE_MAP = {"BF16": ("bf16", 2), "F16": ("f16", 2), "F32": ("f32", 4)}
ROOT = Path(__file__).resolve().parent.parent
CHUNK_BYTES = 1 << 20
DEFAULT_WALL_MS = 600_000


class PatchError(ValueError):
    """Raised when a patch, parent, codec, limit, or output check fails."""


class PayloadError(PatchError):
    """A deterministic codec refusal or decoded data that differs from the declared output."""


@cache
def _rules() -> dict[str, int]:
    return load_params("mainnet")


def _fuel_hash(runner: Path, deadline: float | None) -> str:
    remaining = None if deadline is None else deadline - time.monotonic()
    try:
        done = subprocess.run([runner, "version"], capture_output=True, text=True, check=False, timeout=remaining)
    except subprocess.TimeoutExpired as error:
        raise PatchError("time limit exceeded") from error
    if done.returncode != 0:
        raise PatchError(f"nomon-runner version failed: {done.stderr.strip()}")
    fuel = json.loads(done.stdout).get("fuel")
    if not isinstance(fuel, str) or not fits("hash", fuel):
        raise PatchError("nomon-runner version did not report a valid fuel table hash")
    return fuel


def find_runner(runner: Path | str | None = None) -> Path:
    """Locate `nomon-runner` from an explicit path, `NOMON_RUNNER`, `PATH`, or the repo build."""
    env, found = os.environ.get("NOMON_RUNNER"), shutil.which("nomon-runner")
    candidates = (
        [Path(runner)]
        if runner is not None
        else [
            *([] if not env else [Path(env)]),
            *([] if not found else [Path(found)]),
            ROOT / "runner/target/release/nomon-runner",
            ROOT / "runner/target/debug/nomon-runner",
        ]
    )
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path.resolve()
    raise PatchError("nomon-runner not found; pass --runner or set NOMON_RUNNER")


def find_codec(codec: Path | str | None, name: str) -> Path:
    """Locate `pack.wasm` or `unpack.wasm` from a bundle dir, file path, `NOMON_CODEC`, or the start line."""
    raw = codec if codec is not None else os.environ.get("NOMON_CODEC")
    names = (name, f"weights-{name}")
    if raw is not None:
        path = Path(raw)
        candidates = [path / n for n in names] if path.is_dir() else [path]
    else:
        base = ROOT / "codecs/target/wasm32-unknown-unknown/release"
        candidates = [base / n for n in names] + [ROOT / "target/bundle/weights" / name]
    for path in candidates:
        if path.is_file() and not path.is_symlink():
            return path.resolve()
    raise PatchError(f"{name} not found; pass --codec or set NOMON_CODEC")


def _validate_rel_path(path: Any) -> str:
    if not isinstance(path, str):
        raise PatchError("path must be a string")
    try:
        tree_head(path, 0)
    except Refused as err:
        raise PatchError(f"invalid path {path!r}: {err}") from err
    return path


def _check_no_collisions(paths: Sequence[str], label: str) -> None:
    seen: set[str] = set()
    dirs: set[str] = set()
    for path in paths:
        if path in seen:
            raise PatchError(f"duplicate {label} path: {path!r}")
        seen.add(path)
        parts = path.split("/")
        dirs.update("/".join(parts[:i]) for i in range(1, len(parts)))
    if overlap := seen & dirs:
        raise PatchError(f"{label} path cannot be both file and folder: {next(iter(overlap))!r}")


def _open_regular(path: Path) -> int:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as err:
        raise PatchError(f"cannot open regular file {path}: {err}") from err
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise PatchError(f"not a regular file: {path}")
    return fd


def _resolve_workers(workers: int | None) -> int:
    if workers is None:
        return min(4, os.cpu_count() or 1)
    if type(workers) is not int or workers < 1:
        raise PatchError(f"workers must be an integer >= 1, got {workers!r}")
    return workers


def _deadline_from(timeout_seconds: float | None) -> float | None:
    if timeout_seconds is None:
        return None
    if type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds):
        raise PatchError(f"timeout_seconds must be a number, got {timeout_seconds!r}")
    return time.monotonic() + float(timeout_seconds)


class _GuardStop(Exception):
    """Carry a caller's OSError through the codec's filesystem error handler."""


def _check_deadline(deadline: float | None, guard: Callable[[], None] | None = None) -> None:
    if guard is not None:
        try:
            guard()
        except OSError as error:
            raise _GuardStop(error) from error
    if deadline is not None and time.monotonic() >= deadline:
        raise PatchError("time limit exceeded")


def _sha256_file(path: Path, deadline: float | None = None) -> tuple[int, str]:
    _check_deadline(deadline)
    fd = _open_regular(path)
    h, total = hashlib.sha256(), 0
    try:
        while chunk := os.read(fd, CHUNK_BYTES):
            _check_deadline(deadline)
            h.update(chunk)
            total += len(chunk)
    finally:
        os.close(fd)
    return total, h.hexdigest()


def _read_range(path: Path, offset: int, length: int) -> bytes:
    if length == 0:
        return b""
    fd = _open_regular(path)
    try:
        os.lseek(fd, offset, os.SEEK_SET)
        chunks: list[bytes] = []
        left = length
        while left > 0:
            part = os.read(fd, min(left, CHUNK_BYTES))
            if not part:
                raise PatchError(f"unexpected end of file in {path}")
            chunks.append(part)
            left -= len(part)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _raise_walk_error(err: OSError) -> None:
    raise PatchError(f"cannot read directory {err.filename}: {err}") from err


def _scan_root(root: Path) -> list[tuple[str, Path, int]]:
    if root.is_symlink() or not root.exists():
        raise PatchError(f"input path does not exist or is a symlink: {root}")
    if root.is_file():
        st = root.lstat()
        if not stat.S_ISREG(st.st_mode):
            raise PatchError(f"not a regular file: {root}")
        return [(_validate_rel_path(root.name), root, st.st_size)]
    if not root.is_dir():
        raise PatchError(f"input path is neither file nor directory: {root}")
    found: list[tuple[str, Path, int]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=_raise_walk_error):
        dirnames.sort()
        base = Path(dirpath)
        if any((base / d).is_symlink() for d in dirnames):
            raise PatchError(f"symlink directory refused under {base}")
        for name in sorted(filenames):
            full = base / name
            st = full.lstat()
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise PatchError(f"non-regular file refused: {full}")
            found.append((_validate_rel_path(full.relative_to(root).as_posix()), full, st.st_size))
    if not found:
        raise PatchError(f"input directory has no files: {root}")
    return sorted(found, key=lambda item: item[0].encode())


def _resolve_old_path(root: Path, rel_path: str, single_file_allowed: bool) -> Path:
    if root.is_symlink() or not root.exists():
        raise PatchError(f"old path missing or symlink: {root}")
    if root.is_file():
        if not single_file_allowed:
            raise PatchError(f"expected directory for old root, got file: {root}")
        return root
    if not root.is_dir():
        raise PatchError(f"old path is neither file nor directory: {root}")
    cur = root
    for part in rel_path.split("/"):
        cur = cur / part
        if cur.is_symlink():
            raise PatchError(f"symlink inside old root refused: {cur}")
    if not cur.exists():
        raise PatchError(f"missing old file: {cur}")
    return cur


def _check_free_space(target: Path, needed: int) -> None:
    anchor = target.resolve() if target.exists() else target.parent.resolve()
    while not anchor.exists() and anchor != anchor.parent:
        anchor = anchor.parent
    try:
        st = os.statvfs(anchor)
    except OSError as err:
        raise PatchError(f"cannot check disk free space at {anchor}: {err}") from err
    if st.f_bavail * st.f_frsize < needed:
        raise PatchError(f"not enough free disk space: need {needed} bytes, {st.f_bavail * st.f_frsize} available")


# --- Safetensors parsing and old-root indexing ----------------------------------------------------------------------


@dataclass
class _Span:
    offset: int
    length: int
    ptype: str
    tensor_key: tuple[str, tuple[int, ...], str] | None = None


def _parse_tensor_entry(name: Any, info: Any, data_start: int, data_size: int) -> _Span | None:
    if not isinstance(name, str) or not isinstance(info, dict):
        raise TypeError("bad tensor entry")
    dtype, shape, offs = info.get("dtype"), info.get("shape"), info.get("data_offsets")
    if (
        not isinstance(dtype, str)
        or not isinstance(shape, list)
        or not all(type(s) is int and s >= 0 for s in shape)
        or not isinstance(offs, list)
        or len(offs) != 2
        or not all(type(x) is int for x in offs)
    ):
        raise ValueError("bad tensor fields")
    a, b = offs
    if not (0 <= a <= b <= data_size):
        raise ValueError("tensor offsets out of range")
    if a == b:
        return None
    mapped = DTYPE_MAP.get(dtype)
    ptype = mapped[0] if mapped and (b - a) % mapped[1] == 0 else "raw"
    return _Span(data_start + a, b - a, ptype, (name, tuple(shape), dtype))


def _parse_safetensors(path: Path, file_size: int) -> list[_Span]:
    if file_size == 0:
        return []
    fallback = [_Span(0, file_size, "raw")]
    if not path.name.endswith(".safetensors") or file_size < 10:
        return fallback
    hlen = struct.unpack("<Q", _read_range(path, 0, 8))[0]
    if not (1 <= hlen <= MAX_SAFETENSORS_HEADER) or 8 + hlen > file_size:
        return fallback
    try:
        hdr = loads(_read_range(path, 8, hlen))
        if not isinstance(hdr, dict):
            return fallback
        data_start, data_size = 8 + hlen, file_size - (8 + hlen)
        tensors = [
            sp
            for k, v in hdr.items()
            if k != "__metadata__" and (sp := _parse_tensor_entry(k, v, data_start, data_size)) is not None
        ]
    except TypeError, ValueError:
        return fallback
    tensors.sort(key=lambda sp: sp.offset)
    spans, cursor = [], 0
    for sp in tensors:
        if sp.offset < cursor:
            return fallback
        if sp.offset > cursor:
            spans.append(_Span(cursor, sp.offset - cursor, "raw"))
        spans.append(sp)
        cursor = sp.offset + sp.length
    if cursor < file_size:
        spans.append(_Span(cursor, file_size - cursor, "raw"))
    return spans


@dataclass
class _OldEntry:
    root: int
    rel_path: str
    abs_path: Path
    size: int


class _OldIndex:
    def __init__(self, roots: Sequence[Path]) -> None:
        self.files: list[_OldEntry] = []
        self.exact: dict[tuple[str, tuple[int, ...], str], dict[int, tuple[int, int, int]]] = {}
        self.norm: dict[tuple[str, tuple[int, ...], str], dict[int, tuple[int, int, int]]] = {}
        self.by_path: dict[str, list[tuple[int, int]]] = {}
        for root_idx, root in enumerate(roots):
            for rel, full, size in _scan_root(root):
                fi = len(self.files)
                self.files.append(_OldEntry(root_idx, rel, full, size))
                self.by_path.setdefault(rel, []).append((root_idx, fi))
                if rel.endswith(".safetensors"):
                    for sp in _parse_safetensors(full, size):
                        if sp.tensor_key is not None:
                            name, shape, dtype = sp.tensor_key
                            self.exact.setdefault((name, shape, dtype), {}).setdefault(
                                root_idx, (fi, sp.offset, sp.length)
                            )
                            self.norm.setdefault((name.removeprefix("model."), shape, dtype), {}).setdefault(
                                root_idx, (fi, sp.offset, sp.length)
                            )

    def match_tensor(self, key: tuple[str, tuple[int, ...], str]) -> dict[int, tuple[int, int, int]]:
        name, shape, dtype = key
        merged = dict(self.norm.get((name.removeprefix("model."), shape, dtype), {}))
        merged.update(self.exact.get((name, shape, dtype), {}))
        return merged


# --- Runner batch worker pool ---------------------------------------------------------------------------------------


def _fuel_for(kind: str, old_tree_bytes: int, new_tree_bytes: int) -> int:
    rules = _rules()
    mib = (old_tree_bytes + new_tree_bytes + (1 << 20) - 1) >> 20
    return rules[f"fuel_{kind}_fixed"] + rules[f"fuel_{kind}_per_mib"] * mib


class _BatchPool:
    """Pool of persistent `nomon-runner batch` processes, each compiling the Wasm module once."""

    def __init__(
        self, runner: Path, module: Path, module_sha256: str, workers: int, deadline: float | None, stage: str
    ) -> None:
        self.runner, self.fuel_hash = runner, _fuel_hash(runner, deadline)
        self.stage = stage
        self.module, self.module_sha256 = module, module_sha256
        self.module_name = module.name if module.name in ("pack.wasm", "unpack.wasm") else "module.wasm"
        self.workers, self.deadline = max(1, workers), deadline
        self._tmp: tempfile.TemporaryDirectory[str] | None = None
        self._all: list[tuple[subprocess.Popen[str], Path, Path]] = []
        self._idle: queue.Queue[tuple[subprocess.Popen[str], Path, Path]] = queue.Queue()
        self._timer = None

    def __enter__(self) -> Self:
        self._tmp = tempfile.TemporaryDirectory(prefix="nomon-batch-", dir=self.stage)
        root = Path(self._tmp.name)
        try:
            for i in range(self.workers):
                _check_deadline(self.deadline)
                job_dir, out_dir = root / f"w{i}/job", root / f"w{i}/out"
                job_dir.mkdir(parents=True)
                out_dir.mkdir(parents=True)
                shutil.copyfile(self.module, job_dir / self.module_name)
                proc = subprocess.Popen(
                    [str(self.runner), "batch"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                )
                slot = (proc, job_dir, out_dir)
                self._all.append(slot)
                self._idle.put(slot)
            if self.deadline is not None:
                self._timer = threading.Timer(self.deadline - time.monotonic(), self._expire)
                self._timer.start()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def _expire(self):
        # A stopped runner can leave a partial line in the pipe. Unblock workers before the executor joins them.
        for proc, _, _ in self._all:
            proc.kill()

    def __exit__(self, *exc) -> None:
        if self._timer is not None:
            self._timer.cancel()
        for proc, _, _ in self._all:
            if proc.stdin:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        if self._tmp is not None:
            self._tmp.cleanup()

    def run(self, old_tree: bytes, second: bytes, fuel: int, output_limit: int) -> bytes:
        wall_ms = DEFAULT_WALL_MS
        if self.deadline is not None:
            rem = int((self.deadline - time.monotonic()) * 1000)
            if rem <= 0:
                raise PatchError("time limit exceeded")
            wall_ms = max(1, min(wall_ms, rem))
        proc, job_dir, out_dir = self._idle.get()
        try:
            (job_dir / "old").write_bytes(old_tree)
            (job_dir / "second").write_bytes(second)
            # NOMONPT1 hashes whole files rather than pieces, so piece-unpack uses `kind: "pack"` (`expect: null`);
            # `unpack()` enforces `max_unpacker_bytes`, exact piece tree head/size, and whole-file SHA-256.
            job = {
                "expect": None,
                "inputs": [
                    {"file": "old", "sha256": hashlib.sha256(old_tree).hexdigest()},
                    {"file": "second", "sha256": hashlib.sha256(second).hexdigest()},
                ],
                "kind": "pack",
                "limits": {
                    "compile_ms": _rules()["max_compile_seconds"] * 1000,
                    "fuel": str(fuel),
                    "memory": _rules()["guest_memory_bytes"],
                    "output": output_limit,
                    "wall_ms": wall_ms,
                },
                "module": {"file": self.module_name, "sha256": self.module_sha256},
                "rules": self.fuel_hash,
                "v": 1,
            }
            (job_dir / "job.json").write_bytes(dump("job", job))
            assert proc.stdin is not None and proc.stdout is not None
            try:
                proc.stdin.write(f"{job_dir}\t{out_dir}\n")
                proc.stdin.flush()
                code = proc.stdout.readline().strip()
            except OSError as err:
                _check_deadline(self.deadline)
                raise PatchError(f"nomon-runner batch failed: {err}") from err
            _check_deadline(self.deadline)
            if code in {"X_BAD_CALL", "X_FUEL", "X_HASH", "X_MEMORY", "X_OUTPUT", "X_TRAP"}:
                raise PayloadError(f"codec run failed with {code}")
            if code != "ok":
                raise PatchError(f"codec run failed with {code or 'EOF'}")
            return (out_dir / "out").read_bytes()
        finally:
            self._idle.put((proc, job_dir, out_dir))


# --- Packing --------------------------------------------------------------------------------------------------------


@dataclass
class _PlannedPiece:
    new_path: Path
    new_offset: int
    size: int
    ptype: str
    candidates: dict[int, list[tuple[int, int, int]]]


def _plan_file_pieces(
    new_rel: str, new_path: Path, new_size: int, old_idx: _OldIndex, max_piece: int
) -> list[_PlannedPiece]:
    if new_size == 0:
        return []
    if not new_rel.endswith(".safetensors"):
        for _, fi in old_idx.by_path.get(new_rel, ()):
            entry = old_idx.files[fi]
            if entry.size == new_size and _sha256_file(entry.abs_path) == _sha256_file(new_path):
                return [
                    _PlannedPiece(
                        new_path,
                        off,
                        min(max_piece, new_size - off),
                        "raw",
                        {entry.root: [(fi, off, min(max_piece, new_size - off))]},
                    )
                    for off in range(0, new_size, max_piece)
                ]
        return [
            _PlannedPiece(new_path, off, min(max_piece, new_size - off), "raw", {})
            for off in range(0, new_size, max_piece)
        ]
    planned: list[_PlannedPiece] = []
    for sp in _parse_safetensors(new_path, new_size):
        matched = old_idx.match_tensor(sp.tensor_key) if sp.tensor_key is not None else {}
        for rel_off in range(0, sp.length, max_piece):
            chunk_len = min(max_piece, sp.length - rel_off)
            cands = {r: [(fi, o + rel_off, chunk_len)] for r, (fi, o, _) in matched.items()}
            if (
                planned
                and sp.ptype != "raw"
                and planned[-1].ptype == sp.ptype
                and planned[-1].new_offset + planned[-1].size == sp.offset + rel_off
                and planned[-1].size + chunk_len <= max_piece
                and len(cands) == 1
                and planned[-1].candidates.keys() == cands.keys()
            ):
                planned[-1].size += chunk_len
                for r, segs in cands.items():
                    planned[-1].candidates[r].extend(segs)
            else:
                planned.append(_PlannedPiece(new_path, sp.offset + rel_off, chunk_len, sp.ptype, cands))
    return planned


def _step_score(old_bytes: bytes, new_bytes: bytes, ptype: str) -> int:
    width = 2 if ptype in ("bf16", "f16") else 4
    a, b = array.array("H" if width == 2 else "I"), array.array("H" if width == 2 else "I")
    a.frombytes(old_bytes)
    b.frombytes(new_bytes)
    if sys.byteorder != "little":
        a.byteswap()
        b.byteswap()
    stride, sign = max(1, len(a) // 2048), 1 << (8 * width - 1)
    mask = sign - 1
    return sum(
        1 + abs((x & mask) - (y & mask)).bit_length() + (2 if (x ^ y) & sign else 0)
        for x, y in zip(a[::stride], b[::stride], strict=True)
        if x != y
    )


def _pack_one_piece(piece: _PlannedPiece, old_idx: _OldIndex, pool: _BatchPool) -> tuple[dict[str, Any], bytes]:
    new_bytes = _read_range(piece.new_path, piece.new_offset, piece.size)
    if not piece.candidates:
        return {"from": [], "kind": "stored", "len": piece.size, "size": piece.size, "type": piece.ptype}, new_bytes
    loaded: dict[int, bytes] = {}
    for root in sorted(piece.candidates):
        old_bytes = b"".join(
            _read_range(old_idx.files[fi].abs_path, off, length) for fi, off, length in piece.candidates[root]
        )
        if old_bytes == new_bytes:
            return {
                "from": [list(s) for s in piece.candidates[root]],
                "kind": "copy",
                "len": 0,
                "size": piece.size,
                "type": piece.ptype,
            }, b""
        loaded[root] = old_bytes
    if piece.ptype == "raw":
        return {"from": [], "kind": "stored", "len": piece.size, "size": piece.size, "type": "raw"}, new_bytes
    best_root = (
        next(iter(loaded))
        if len(loaded) == 1
        else min(loaded, key=lambda r: (_step_score(loaded[r], new_bytes, piece.ptype), r))
    )
    head = tree_head(piece.ptype, piece.size)
    old_tree, new_tree = head + loaded[best_root], head + new_bytes
    patch_out = pool.run(old_tree, new_tree, _fuel_for("pack", len(old_tree), len(new_tree)), len(new_tree))
    if 0 < len(patch_out) < piece.size:
        return {
            "from": [list(s) for s in piece.candidates[best_root]],
            "kind": "codec",
            "len": len(patch_out),
            "size": piece.size,
            "type": piece.ptype,
        }, patch_out
    return {"from": [], "kind": "stored", "len": piece.size, "size": piece.size, "type": piece.ptype}, new_bytes


def _write_stream_bytes(fh: BinaryIO, data: bytes) -> None:
    fh.write(data)


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _run_ordered[T, R](
    items: Sequence[T],
    workers: int,
    fn: Callable[[T], R],
    consume: Callable[[R], Any],
    deadline: float | None,
    guard: Callable[[], None] | None,
) -> None:
    _check_deadline(deadline)
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        in_flight: dict[int, cf.Future[R]] = {}
        # A guarded single worker must observe a stop between pieces, before another can start.
        next_sub, next_out, limit = 0, 0, workers if guard is not None else 2 * workers
        while next_out < len(items):
            while next_sub < len(items) and len(in_flight) < limit:
                _check_deadline(deadline)
                in_flight[next_sub] = ex.submit(fn, items[next_sub])
                next_sub += 1
            _check_deadline(deadline)
            consume(in_flight.pop(next_out).result())
            _check_deadline(deadline, guard)
            next_out += 1


def _finalize_patch(
    part_tmp: str,
    payload_tmp: str,
    unpack_sha: str,
    new_entries: list[dict[str, Any]],
    old_index: _OldIndex,
    piece_meta: list[dict[str, Any]],
    deadline: float | None,
    guard: Callable[[], None] | None,
) -> None:
    used = sorted({seg[0] for p in piece_meta for seg in p["from"]})
    remap = {old_i: new_i for new_i, old_i in enumerate(used)}
    for p in piece_meta:
        p["from"] = [[remap[seg[0]], seg[1], seg[2]] for seg in p["from"]]
    old_entries = [
        {
            "path": old_index.files[fi].rel_path,
            "root": old_index.files[fi].root,
            "sha256": _sha256_file(old_index.files[fi].abs_path, deadline)[1],
            "size": old_index.files[fi].size,
        }
        for fi in used
    ]
    _check_deadline(deadline)
    header_bytes = encode({"codec": unpack_sha, "new": new_entries, "old": old_entries, "pieces": piece_meta, "v": 1})
    if len(header_bytes) > MAX_HEADER_BYTES:
        raise PatchError(f"patch header exceeds {MAX_HEADER_BYTES} bytes")
    with (
        open(part_tmp, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as out_fh,
        open(payload_tmp, "rb") as pay_fh,
    ):
        _write_stream_bytes(out_fh, MAGIC + struct.pack("<I", len(header_bytes)) + header_bytes)
        while chunk := pay_fh.read(CHUNK_BYTES):
            _check_deadline(deadline)
            _write_stream_bytes(out_fh, chunk)
        out_fh.flush()
        os.fsync(out_fh.fileno())
    _check_deadline(deadline, guard)


def _old_roots(old: Path | str, extra_old: Sequence[Path | str]) -> list[Path]:
    roots = [Path(old), *(Path(p) for p in extra_old)]
    if len(roots) > MAX_OLD_ROOTS:
        raise PatchError(f"at most {MAX_OLD_ROOTS - 1} extra old versions are allowed")
    return roots


@contextmanager
def _write_errors(target):
    try:
        yield
    except _GuardStop as stop:
        raise stop.args[0] from None
    except OSError as err:
        raise PatchError(f"failed to write {target}: {err}") from err


@_write_errors("patch")
def pack(
    old: Path | str,
    new: Path | str,
    patch: Path | str,
    *,
    extra_old: Sequence[Path | str] = (),
    codec: Path | str | None = None,
    runner: Path | str | None = None,
    workers: int | None = None,
    timeout_seconds: float | None = None,
    guard: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Create a `NOMONPT1` patch file from `old` (+ up to 5 `extra_old`) to `new`."""
    n_workers, deadline = _resolve_workers(workers), _deadline_from(timeout_seconds)
    _check_deadline(deadline)
    old_roots, new_path, patch_path = _old_roots(old, extra_old), Path(new), Path(patch)
    if patch_path.is_symlink() or patch_path.exists():
        raise PatchError(f"patch destination already exists: {patch_path}")
    rules = _rules()
    runner_bin = find_runner(runner)
    if rules["sample_bytes"] < DTYPE_MAP["F32"][1]:
        raise PatchError("piece_bytes must fit one F32 element")
    pack_wasm, unpack_wasm = find_codec(codec, "pack.wasm"), find_codec(codec, "unpack.wasm")
    (pack_size, pack_sha), (unpack_size, unpack_sha) = (
        _sha256_file(pack_wasm, deadline),
        _sha256_file(unpack_wasm, deadline),
    )
    if pack_size > rules["max_packer_bytes"] or unpack_size > rules["max_unpacker_bytes"]:
        raise PatchError("codec module exceeds size limit")

    old_index, new_files = _OldIndex(old_roots), _scan_root(new_path)
    _check_no_collisions([rel for rel, _, _ in new_files], "new")
    planned, new_entries = [], []
    for rel, full, size in new_files:
        new_entries.append({"path": rel, "sha256": _sha256_file(full, deadline)[1], "size": size})
        planned.extend(_plan_file_pieces(rel, full, size, old_index, rules["sample_bytes"]))

    patch_path.parent.mkdir(parents=True, exist_ok=True)
    piece_meta: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix=".nomon-patch-", dir=patch_path.parent) as stage:
        payload_tmp, part_tmp = os.path.join(stage, "payload"), os.path.join(stage, "patch")
        with (
            open(payload_tmp, "wb") as payload_fh,
            _BatchPool(runner_bin, pack_wasm, pack_sha, n_workers, deadline, stage) as pool,
        ):
            _run_ordered(
                planned,
                n_workers,
                lambda p: _pack_one_piece(p, old_index, pool),
                lambda res: (piece_meta.append(res[0]), _write_stream_bytes(payload_fh, res[1]) if res[1] else None),
                deadline,
                guard,
            )
            payload_fh.flush()
            _finalize_patch(part_tmp, payload_tmp, unpack_sha, new_entries, old_index, piece_meta, deadline, guard)
        # Publish without replacing a destination created while the codec was running.
        _check_deadline(deadline)
        os.link(part_tmp, patch_path)
        _fsync_dir(patch_path.parent)
    return {
        "codec": unpack_sha,
        "files": new_entries,
        "new_bytes": sum(e["size"] for e in new_entries),
        "patch_bytes": patch_path.stat().st_size,
        "pieces": len(piece_meta),
    }


# --- Hostile header validation and unpacking ------------------------------------------------------------------------


def _require_int(value: Any, low: int, high: int, label: str) -> int:
    if type(value) is not int or not (low <= value <= high):
        raise PatchError(f"{label} out of range: {value!r}")
    return value


def _validate_file_entries(entries: Any, *, with_root: bool, max_roots: int) -> list[dict[str, Any]]:
    if not isinstance(entries, list):
        raise PatchError("file list must be a list")
    expected = {"path", "root", "sha256", "size"} if with_root else {"path", "sha256", "size"}
    per_root: dict[int, list[str]] = {}
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict) or entry.keys() != expected:
            raise PatchError(f"file entry {idx} has invalid keys")
        path = _validate_rel_path(entry["path"])
        _require_int(entry["size"], 0, MAX_INTEGER, f"file[{idx}].size")
        if not fits("hash", entry["sha256"]):
            raise PatchError(f"file[{idx}].sha256 is not a valid SHA-256")
        root = _require_int(entry["root"], 0, MAX_OLD_ROOTS - 1, f"old[{idx}].root") if with_root else 0
        if with_root and root >= max_roots:
            raise PatchError(f"patch references old root {root}, but only {max_roots} provided")
        per_root.setdefault(root, []).append(path)
    for root, paths in per_root.items():
        _check_no_collisions(paths, f"old(root={root})" if with_root else "new")
    return entries


def _validate_from_refs(refs: Any, old_entries: list[dict[str, Any]], max_from: int, idx: int) -> int:
    if not isinstance(refs, list):
        raise PatchError(f"piece[{idx}].from must be a list")
    from_sum = 0
    for r_idx, seg in enumerate(refs):
        if not isinstance(seg, list) or len(seg) != 3:
            raise PatchError(f"piece[{idx}].from[{r_idx}] must be [old_idx, offset, length]")
        oi = _require_int(seg[0], 0, len(old_entries) - 1, f"piece[{idx}].from[{r_idx}][0]")
        off = _require_int(seg[1], 0, MAX_INTEGER, f"piece[{idx}].from[{r_idx}][1]")
        seg_len = _require_int(seg[2], 1, max_from, f"piece[{idx}].from[{r_idx}][2]")
        if off + seg_len > old_entries[oi]["size"]:
            raise PatchError(f"piece[{idx}].from[{r_idx}] exceeds old file {oi}")
        from_sum += seg_len
        if from_sum > max_from:
            raise PatchError(f"piece[{idx}].from exceeds {max_from} bytes")
    return from_sum


def _validate_piece(idx: int, piece: Any, old_entries: list[dict[str, Any]], max_piece: int) -> tuple[int, int]:
    if not isinstance(piece, dict) or piece.keys() != {"from", "kind", "len", "size", "type"}:
        raise PatchError(f"piece[{idx}] has invalid keys")
    kind, ptype = piece["kind"], piece["type"]
    if kind not in PIECE_KINDS or ptype not in PIECE_TYPES:
        raise PatchError(f"piece[{idx}] invalid kind/type: {kind!r}/{ptype!r}")
    psize = _require_int(piece["size"], 1, max_piece, f"piece[{idx}].size")
    plen = _require_int(piece["len"], 0, MAX_INTEGER, f"piece[{idx}].len")
    from_sum = _validate_from_refs(piece["from"], old_entries, 2 * max_piece, idx)
    if kind == "copy" and (plen != 0 or from_sum != psize):
        raise PatchError(f"piece[{idx}] copy length mismatch")
    if kind == "stored" and plen != psize:
        raise PatchError(f"piece[{idx}] stored length mismatch")
    if kind == "codec" and not (1 <= plen <= psize):
        raise PatchError(f"piece[{idx}] codec length out of bounds: {plen}/{psize}")
    return psize, plen


def _validate_pieces(
    pieces: Any, old_entries: list[dict[str, Any]], new_total: int, payload_bytes: int
) -> list[dict[str, Any]]:
    if not isinstance(pieces, list):
        raise PatchError("pieces must be a list")
    max_piece, size_sum, len_sum = _rules()["sample_bytes"], 0, 0
    for idx, piece in enumerate(pieces):
        psize, plen = _validate_piece(idx, piece, old_entries, max_piece)
        size_sum += psize
        len_sum += plen
    if size_sum != new_total or len_sum != payload_bytes:
        raise PatchError(f"piece sums mismatch: sizes {size_sum}/{new_total}, payload {len_sum}/{payload_bytes}")
    return pieces


def _read_header_bytes(patch_path: Path) -> tuple[bytes, int, int]:
    fd = _open_regular(patch_path)
    try:
        file_size = os.fstat(fd).st_size
        prefix = os.read(fd, 12) if file_size >= 12 else b""
        if len(prefix) < 12 or prefix[:8] != MAGIC:
            raise PatchError("not a NOMONPT1 patch file")
        hlen = struct.unpack("<I", prefix[8:12])[0]
        if not (1 <= hlen <= MAX_HEADER_BYTES) or 12 + hlen > file_size:
            raise PatchError(f"invalid patch header length: {hlen}")
        raw = bytearray()
        while len(raw) < hlen:
            part = os.read(fd, min(hlen - len(raw), CHUNK_BYTES))
            if not part:
                raise PatchError("truncated patch header")
            raw.extend(part)
        return bytes(raw), 12 + hlen, file_size - (12 + hlen)
    finally:
        os.close(fd)


def _load_and_verify_patch(
    patch_path: Path,
    old_roots: list[Path],
    unpack_sha: str,
    max_output_bytes: int,
    deadline: float | None = None,
) -> tuple[dict[str, Any], int, list[Path]]:
    _check_deadline(deadline)
    header_raw, payload_start, payload_bytes = _read_header_bytes(patch_path)
    try:
        header = decode(header_raw, MAX_HEADER_BYTES)
    except (UnicodeDecodeError, ValueError) as err:
        raise PatchError(f"invalid canonical header: {err}") from err
    if not isinstance(header, dict) or header.keys() != {"codec", "new", "old", "pieces", "v"}:
        raise PatchError("patch header has invalid top-level keys")
    _require_int(header["v"], 1, 1, "v")
    if not fits("hash", header["codec"]) or header["codec"] != unpack_sha:
        raise PatchError(f"patch codec mismatch: header={header.get('codec')!r}, unpack.wasm={unpack_sha}")
    old_entries = _validate_file_entries(header["old"], with_root=True, max_roots=len(old_roots))
    new_entries = _validate_file_entries(header["new"], with_root=False, max_roots=1)
    if not new_entries:
        raise PatchError("patch defines no output files")
    new_total = sum(e["size"] for e in new_entries)
    if new_total > max_output_bytes:
        raise PatchError(f"total output {new_total} exceeds caller limit {max_output_bytes}")
    _validate_pieces(header["pieces"], old_entries, new_total, payload_bytes)
    counts: dict[int, int] = {}
    for entry in old_entries:
        counts[entry["root"]] = counts.get(entry["root"], 0) + 1
    old_paths: list[Path] = []
    for entry in old_entries:
        resolved = _resolve_old_path(old_roots[entry["root"]], entry["path"], counts[entry["root"]] == 1)
        size, sha = _sha256_file(resolved, deadline)
        if size != entry["size"] or sha != entry["sha256"]:
            raise PatchError(f"parent mismatch for {entry['path']}: expected {entry['sha256']}, got {sha}")
        old_paths.append(resolved)
    return header, payload_start, old_paths


def _decode_one_piece(
    piece: dict[str, Any], payload_offset: int, patch_path: Path, old_paths: list[Path], pool: _BatchPool | None
) -> bytes:
    kind, ptype, psize, plen = piece["kind"], piece["type"], piece["size"], piece["len"]
    if kind == "stored":
        return _read_range(patch_path, payload_offset, plen)
    old_bytes = b"".join(_read_range(old_paths[oi], off, length) for oi, off, length in piece["from"])
    if kind == "copy":
        return old_bytes
    assert pool is not None
    old_tree, expected_head = tree_head(ptype, len(old_bytes)) + old_bytes, tree_head(ptype, psize)
    out_limit = len(expected_head) + psize
    out = pool.run(
        old_tree,
        _read_range(patch_path, payload_offset, plen),
        _fuel_for("unpack", len(old_tree), out_limit),
        out_limit,
    )
    if not out.startswith(expected_head) or len(out) != out_limit:
        raise PayloadError("decoded piece did not match declared type or size")
    return out[len(expected_head) :]


def _is_single_file_target(new_raw: Path | str, new_entries: list[dict[str, Any]], old_is_file: bool) -> bool:
    target = Path(new_raw)
    if target.is_symlink():
        raise PatchError(f"output path is a symlink: {target}")
    if len(new_entries) != 1:
        if target.exists() and not target.is_dir():
            raise PatchError(f"output path exists and is not a directory: {target}")
        return False
    if target.exists():
        if target.is_dir():
            return False
        raise PatchError(f"output path already exists: {target}")
    rel = new_entries[0]["path"]
    if "/" in rel or str(new_raw).endswith(("/", os.sep)):
        return False
    return old_is_file or (bool(Path(rel).suffix) and target.suffix == Path(rel).suffix)


class _StagedWriter:
    def __init__(
        self,
        new_entries: list[dict[str, Any]],
        stage_root: Path,
        single_file: bool,
        deadline: float | None = None,
    ) -> None:
        self.entries, self.stage_root, self.single_file, self.deadline = new_entries, stage_root, single_file, deadline
        self.idx, self.written, self.fh, self.hasher, self.paths = 0, 0, None, hashlib.sha256(), []

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        if self.fh is not None:
            self.fh.close()
            self.fh = None

    def _open(self) -> None:
        dest = self.stage_root / "single.part" if self.single_file else self.stage_root / self.entries[self.idx]["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(dest, "xb")  # noqa: SIM115 — closed in _close() and __exit__()
        self.paths.append(dest)
        self.hasher, self.written = hashlib.sha256(), 0

    def _close(self) -> None:
        assert self.fh is not None
        entry = self.entries[self.idx]
        self.fh.flush()
        os.fsync(self.fh.fileno())
        self.fh.close()
        self.fh = None
        if self.written != entry["size"] or self.hasher.hexdigest() != entry["sha256"]:
            raise PayloadError(f"SHA-256 mismatch on restored file {entry['path']}")
        self.idx += 1

    def feed(self, data: bytes) -> None:
        _check_deadline(self.deadline)
        pos = 0
        while pos < len(data):
            _check_deadline(self.deadline)
            while self.idx < len(self.entries) and self.entries[self.idx]["size"] == 0 and self.fh is None:
                self._open()
                self._close()
            if self.fh is None:
                self._open()
            assert self.fh is not None
            chunk = data[pos : pos + self.entries[self.idx]["size"] - self.written]
            _write_stream_bytes(self.fh, chunk)
            self.hasher.update(chunk)
            self.written += len(chunk)
            pos += len(chunk)
            if self.written == self.entries[self.idx]["size"]:
                self._close()

    def finish(self) -> list[Path]:
        while self.idx < len(self.entries):
            if self.entries[self.idx]["size"] != 0:
                raise PatchError("patch ended before all output files were written")
            self._open()
            self._close()
        return self.paths


@_write_errors("output")
def unpack(
    old: Path | str,
    patch: Path | str,
    new: Path | str,
    *,
    extra_old: Sequence[Path | str] = (),
    codec: Path | str | None = None,
    runner: Path | str | None = None,
    workers: int | None = None,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    timeout_seconds: float | None = None,
    guard: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Restore `new` from `old` (+ optional `extra_old`) and `patch`, renaming only after every SHA-256 matches."""
    n_workers, deadline = _resolve_workers(workers), _deadline_from(timeout_seconds)
    if type(max_output_bytes) is not int or max_output_bytes < 0:
        raise PatchError("max_output_bytes must be a non-negative integer")
    _check_deadline(deadline)
    old_roots, patch_path, new_path = _old_roots(old, extra_old), Path(patch), Path(new)
    unpack_wasm = find_codec(codec, "unpack.wasm")
    unpack_size, unpack_sha = _sha256_file(unpack_wasm, deadline)
    if unpack_size > _rules()["max_unpacker_bytes"]:
        raise PatchError("unpack.wasm exceeds max_unpacker_bytes")

    header, payload_start, old_paths = _load_and_verify_patch(
        patch_path, old_roots, unpack_sha, max_output_bytes, deadline
    )
    new_entries, pieces = header["new"], header["pieces"]
    total_new = sum(e["size"] for e in new_entries)
    single_file = _is_single_file_target(new, new_entries, old_roots[0].is_file())
    if not single_file and new_path.exists() and any(new_path.iterdir()):
        raise PatchError(f"output directory is not empty: {new_path}")
    _check_free_space(new_path, total_new)

    items, cur = [], payload_start
    for p in pieces:
        items.append((p, cur))
        cur += p["len"]

    new_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".nomon-unpack-", dir=new_path.parent) as stage:
        stage_root = Path(stage)
        batch = (
            _BatchPool(find_runner(runner), unpack_wasm, unpack_sha, n_workers, deadline, stage)
            if any(p["kind"] == "codec" for p in pieces)
            else nullcontext()
        )
        with _StagedWriter(new_entries, stage_root, single_file, deadline) as writer, batch as pool:
            _run_ordered(
                items,
                n_workers,
                lambda it: _decode_one_piece(it[0], it[1], patch_path, old_paths, pool),
                writer.feed,
                deadline,
                guard,
            )
            staged = writer.finish()
        _check_deadline(deadline, guard)
        if single_file:
            os.link(staged[0], new_path)
        else:
            os.replace(stage_root, new_path)
        _fsync_dir(new_path.parent)
    return {"codec": unpack_sha, "files": new_entries, "new_bytes": total_new, "pieces": len(pieces)}


# --- Command line ---------------------------------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nomon-patch", description="Pack and unpack whole-model delta patches.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, third, fourth, help_text in (
        ("pack", "new", "patch", "Create a NOMONPT1 patch from OLD to NEW"),
        ("unpack", "patch", "new", "Restore NEW from OLD and PATCH"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("old")
        p.add_argument(third)
        p.add_argument(fourth)
        p.add_argument("--old", action="append", default=[], dest="extra_old", help="Up to five extra old paths")
        p.add_argument("--codec", default=None, help="Path to codec bundle folder or wasm file")
        p.add_argument("--runner", default=None, help="Path to nomon-runner binary")
        p.add_argument("--workers", type=int, default=None, help="Number of nomon-runner batch processes")
        p.add_argument("--timeout", type=float, default=None, help="Wall-clock limit in seconds")
        if name == "unpack":
            p.add_argument("--max-output", type=int, default=DEFAULT_MAX_OUTPUT_BYTES, help="Max total output bytes")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    common = {
        "extra_old": args.extra_old,
        "codec": args.codec,
        "runner": args.runner,
        "workers": args.workers,
        "timeout_seconds": args.timeout,
    }
    try:
        if args.command == "pack":
            info = pack(args.old, args.new, args.patch, **common)
            ratio = (100.0 * info["patch_bytes"] / info["new_bytes"]) if info["new_bytes"] else 0.0
            print(f"packed {info['new_bytes']:,} bytes into {info['patch_bytes']:,} bytes ({ratio:.1f}%)")
        else:
            info = unpack(args.old, args.patch, args.new, max_output_bytes=args.max_output, **common)
            print(f"unpacked {info['new_bytes']:,} bytes across {len(info['files'])} file(s)")
        return 0
    except PatchError as err:
        print(f"nomon-patch: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
