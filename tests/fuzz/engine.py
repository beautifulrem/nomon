"""Coverage-guided mutational fuzzing engine using Python 3.14 sys.monitoring branch events."""

from __future__ import annotations

import hashlib
import mmap
import os
import random
import signal
import sys
import time
import traceback
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import CodeType
from typing import Self

ROOT = Path(__file__).resolve().parent.parent.parent
WATCHED_PREFIXES = (
    str((ROOT / "spec").resolve()),
    str((ROOT / "nomon").resolve()),
    str((ROOT / "tests/fuzz/targets.py").resolve()),
)
INTERESTING_BYTES = (0, 1, 2, 16, 32, 64, 127, 128, 255)
INTERESTING_INTS = (0, 1, 255, 256, 511, 512, 1024, 4096, 65535, 65536, (1 << 27) + 1, (1 << 31) - 1)
DELIMITERS = (b"|", b'"', b":", b",", b"/", b"\n", b"\x00")
INPUT_SECONDS = 60  # an input that takes longer hangs

Outcome = tuple[tuple[str, int] | None, str | None]  # what the harness returned, or the trace of what it raised


@dataclass(frozen=True)
class TargetSpec:
    name: str
    kind: str
    nightly_cpu_hours: int
    seeds_file: Path
    dictionary: tuple[bytes, ...]
    harness: Callable[[bytes], tuple[str, int]] | None = None
    max_len: int = 131_072


class BranchMonitor:
    """Zero-overhead frontier branch and line tracker backed by Python 3.14 sys.monitoring."""

    def __init__(self) -> None:
        self.edges: set[tuple[str, str, int, int, int]] = set()
        self.features: set[tuple[str, int]] = set()
        self.hit_new = False
        self._tool_id: int | None = None
        self._watched_cache: dict[str, bool] = {}

    def _is_watched(self, filename: str) -> bool:
        cached = self._watched_cache.get(filename)
        if cached is None:
            resolved = os.path.abspath(filename)
            cached = resolved.startswith(WATCHED_PREFIXES)
            self._watched_cache[filename] = cached
        return cached

    def _on_line(self, code: CodeType, line: int) -> object:
        mon = sys.monitoring
        fname = code.co_filename
        if self._is_watched(fname):
            edge = ("L", fname, code.co_firstlineno, line, 0)
            if edge not in self.edges:
                self.edges.add(edge)
                self.hit_new = True
        return mon.DISABLE

    def _on_branch_left(self, code: CodeType, offset: int, dest: int) -> object:
        mon = sys.monitoring
        fname = code.co_filename
        if self._is_watched(fname):
            edge = ("BL", fname, code.co_firstlineno, offset, dest)
            if edge not in self.edges:
                self.edges.add(edge)
                self.hit_new = True
        return mon.DISABLE

    def _on_branch_right(self, code: CodeType, offset: int, dest: int) -> object:
        mon = sys.monitoring
        fname = code.co_filename
        if self._is_watched(fname):
            edge = ("BR", fname, code.co_firstlineno, offset, dest)
            if edge not in self.edges:
                self.edges.add(edge)
                self.hit_new = True
        return mon.DISABLE

    def __enter__(self) -> Self:
        mon = sys.monitoring
        for candidate in (mon.COVERAGE_ID, 3, 4):
            if mon.get_tool(candidate) is None:
                mon.use_tool_id(candidate, f"nomon-fuzz-{candidate}")
                self._tool_id = candidate
                break
        if self._tool_id is not None:
            tid = self._tool_id
            mon.register_callback(tid, mon.events.LINE, self._on_line)
            mon.register_callback(tid, mon.events.BRANCH_LEFT, self._on_branch_left)
            mon.register_callback(tid, mon.events.BRANCH_RIGHT, self._on_branch_right)
            mon.set_events(tid, mon.events.LINE | mon.events.BRANCH_LEFT | mon.events.BRANCH_RIGHT)
            mon.restart_events()
        return self

    def __exit__(self, *_: object) -> None:
        if self._tool_id is not None:
            mon = sys.monitoring
            tid = self._tool_id
            mon.set_events(tid, mon.events.NO_EVENTS)
            mon.register_callback(tid, mon.events.LINE, None)
            mon.register_callback(tid, mon.events.BRANCH_LEFT, None)
            mon.register_callback(tid, mon.events.BRANCH_RIGHT, None)
            mon.free_tool_id(tid)
            self._tool_id = None

    def begin_exec(self) -> None:
        self.hit_new = False

    def finish_exec(self, code: str, feature: int) -> bool:
        pair = (code, feature)
        if pair not in self.features:
            self.features.add(pair)
            self.hit_new = True
        return self.hit_new


def _mutate_digits(buf: bytearray, rng: random.Random) -> bool:
    spans = []
    i = 0
    while i < len(buf):
        if 48 <= buf[i] <= 57:
            start = i
            while i < len(buf) and 48 <= buf[i] <= 57:
                i += 1
            spans.append((start, i))
        else:
            i += 1
    if not spans:
        return False
    start, end = spans[rng.randrange(len(spans))]
    raw = str(rng.choice((0, 1, 2, 3, 7, 8, 65536, 9007199254740991, 9007199254740992))).encode()
    width = end - start
    if rng.randrange(2) == 0 and len(raw) <= width:
        raw = raw.rjust(width, b"0")
    buf[start:end] = raw
    return True


def _apply_one_mutation(
    buf: bytearray, corpus: list[bytes], dictionary: tuple[bytes, ...], rng: random.Random, max_len: int
) -> None:
    op = rng.randrange(9)
    if op == 0 and buf:
        pos = rng.randrange(len(buf))
        buf[pos] ^= 1 << rng.randrange(8)
    elif op == 1 and buf:
        pos = rng.randrange(len(buf))
        delta = rng.randint(1, 35)
        buf[pos] = (buf[pos] + (delta if rng.randrange(2) else -delta)) & 0xFF
    elif op == 2 and buf:
        val = rng.choice(INTERESTING_INTS)
        width = rng.choice((1, 2, 4))
        packed = (val & ((1 << (8 * width)) - 1)).to_bytes(width, rng.choice(("little", "big")))
        if len(buf) >= width:
            pos = rng.randrange(len(buf) - width + 1)
            buf[pos : pos + width] = packed
    elif op == 3 and _mutate_digits(buf, rng):
        return
    elif op == 4 and dictionary:
        present = [old for old in dictionary if old in buf]
        if present and rng.randrange(2) == 0:
            old = present[rng.randrange(len(present))]
            peers = [t for t in dictionary if t != old and len(t) == len(old)]
            if not peers or rng.randrange(3) == 0:
                peers = [t for t in dictionary if t != old and len(buf) - len(old) + len(t) <= max_len]
            if peers:
                tok = peers[rng.randrange(len(peers))]
                idx = buf.find(old)
                if idx >= 0:
                    buf[idx : idx + len(old)] = tok
                    return
        tok = dictionary[rng.randrange(len(dictionary))]
        if len(buf) >= len(tok):
            pos = rng.randrange(len(buf) - len(tok) + 1)
            buf[pos : pos + len(tok)] = tok
        elif len(buf) + len(tok) <= max_len:
            buf.extend(tok)
    elif op == 5 and dictionary and len(buf) < max_len:
        tok = dictionary[rng.randrange(len(dictionary))]
        if rng.randrange(3) == 0:
            pos = len(buf)
        else:
            delim = rng.choice(DELIMITERS)
            idx = buf.find(delim, rng.randrange(max(1, len(buf))))
            pos = idx + 1 if idx >= 0 else rng.randrange(len(buf) + 1)
        if len(buf) + len(tok) <= max_len:
            buf[pos:pos] = tok
    elif op == 6 and len(buf) > 2:
        span = rng.randint(1, min(32, len(buf) - 1))
        pos = rng.randrange(len(buf) - span + 1)
        del buf[pos : pos + span]
    elif op == 7 and buf and len(buf) < max_len:
        span = rng.randint(1, min(32, len(buf), max_len - len(buf)))
        src = rng.randrange(len(buf) - span + 1)
        dst = rng.randrange(len(buf) + 1)
        buf[dst:dst] = buf[src : src + span]
    elif len(corpus) > 1:
        other = corpus[rng.randrange(len(corpus))]
        if buf and other:
            mode = rng.randrange(3)
            if mode == 0:
                cut = rng.randrange(min(len(buf), len(other)))
                merged = bytes(buf[:cut]) + other[cut:]
            elif mode == 1 and len(buf) >= 4 and len(other) >= 4:
                span = rng.randint(1, min(32, len(buf), len(other)))
                dst = rng.randrange(len(buf) - span + 1)
                src = rng.randrange(len(other) - span + 1)
                buf[dst : dst + span] = other[src : src + span]
                return
            else:
                cut_a = rng.randrange(len(buf) + 1)
                cut_b = rng.randrange(len(other))
                merged = bytes(buf[:cut_a]) + other[cut_b:]
            buf[:] = merged[:max_len]
    else:
        buf.append(rng.choice(INTERESTING_BYTES))


def mutate(base: bytes, corpus: list[bytes], dictionary: tuple[bytes, ...], rng: random.Random, max_len: int) -> bytes:
    buf = bytearray(base)
    steps = 1 if rng.randrange(2) == 0 else rng.randint(2, 4)
    for _ in range(steps):
        _apply_one_mutation(buf, corpus, dictionary, rng, max_len)
    if len(buf) > max_len:
        del buf[max_len:]
    return bytes(buf)


def _save_atomic(folder: Path, name: str, data: bytes) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / name
    if not dest.exists():
        tmp = folder / f".{name}.{os.getpid()}"
        tmp.write_bytes(data)
        tmp.replace(dest)
    return dest


def _load_initial(seeds: list[bytes], corpus_dir: Path) -> tuple[list[bytes], set[str]]:
    seen: set[str] = set()
    items: list[bytes] = []
    for data in seeds:
        digest = hashlib.sha256(data).hexdigest()
        if digest not in seen:
            seen.add(digest)
            items.append(data)
    if corpus_dir.is_dir():
        for entry in sorted(corpus_dir.iterdir()):
            if entry.is_file() and not entry.name.startswith("."):
                data = entry.read_bytes()
                digest = hashlib.sha256(data).hexdigest()
                if digest not in seen:
                    seen.add(digest)
                    items.append(data)
    return items, seen


def _call_harness(harness: Callable[[bytes], tuple[str, int]], payload: bytes) -> Outcome:
    try:
        return harness(payload), None
    except BaseException as err:
        if isinstance(err, KeyboardInterrupt | SystemExit):
            raise
        return None, traceback.format_exc(limit=8)


def running_file(workdir: Path, name: str) -> Path:
    """The input that runs now: 8 bytes with its length plus one, or zero between two inputs, and then the input."""
    return workdir / f".running-{name}"


def left_running(file: Path) -> bytes | None:
    """The input during which a process ended, if there is one."""
    data = file.read_bytes() if file.is_file() else b""
    size = int.from_bytes(data[:8], "little")
    return data[8 : 7 + size] if size else None


@contextmanager
def _recorded(
    harness: Callable[[bytes], tuple[str, int]], file: Path, size: int, seconds: int
) -> Generator[Callable[[bytes], Outcome]]:
    """Calls the harness so that no input is lost: the file outlives a process that ends, and the alarm ends one that
    hangs, also in compiled code. Both cost about a microsecond for each input."""
    file.write_bytes(bytes(8 + size))
    with file.open("r+b") as handle, mmap.mmap(handle.fileno(), 0) as kept:

        def call(payload: bytes) -> Outcome:
            kept[8 : 8 + len(payload)] = payload
            kept[:8] = (len(payload) + 1).to_bytes(8, "little")
            signal.alarm(seconds)
            outcome = _call_harness(harness, payload)
            kept[:8] = bytes(8)
            return outcome

        try:
            yield call
        finally:
            signal.alarm(0)
    file.unlink()


def save_crash(crash_dir: Path, payload: bytes) -> Path:
    return _save_atomic(crash_dir, f"crash-{hashlib.sha256(payload).hexdigest()}", payload)


def _count_persisted(corpus_dir: Path) -> int:
    if not corpus_dir.is_dir():
        return 0
    return sum(1 for p in corpus_dir.iterdir() if p.is_file() and not p.name.startswith("."))


def _replay_one(
    target: TargetSpec, replay: Path, corpus_dir: Path, crash_dir: Path, running: Path, input_seconds: int
) -> dict:
    assert target.harness is not None
    codes_seen: set[str] = set()
    wall_start, cpu_start = time.monotonic(), time.process_time()
    payload = replay.read_bytes()
    crash_path = None
    with BranchMonitor() as mon, _recorded(target.harness, running, len(payload), input_seconds) as call:
        mon.begin_exec()
        outcome, crash_trace = call(payload)
        if outcome is None:
            crash_path = save_crash(crash_dir, payload)
        else:
            code, feat = outcome
            codes_seen.add(code)
            mon.finish_exec(code, feat)
    return {
        "target": target.name,
        "cpu_seconds": time.process_time() - cpu_start,
        "wall_seconds": time.monotonic() - wall_start,
        "execs": 1,
        "seed_inputs": 0,
        "loaded_inputs": 1,
        "corpus_inputs": _count_persisted(corpus_dir),
        "edges": len(mon.edges),
        "crashes": int(crash_path is not None),
        "crash_file": str(crash_path) if crash_path else None,
        "crash_trace": crash_trace,
        "reason_codes_seen": sorted(codes_seen),
    }


_SYNTAX_REJECTS = frozenset(("B_MANIFEST", "C_FORMAT", "T_FORMAT"))


def _run_initial_inputs(
    call: Callable[[bytes], Outcome],
    initial: list[bytes],
    mon: BranchMonitor,
    corpus_dir: Path,
    crash_dir: Path,
    codes_seen: set[str],
) -> tuple[list[bytes], list[bytes], int, Path | None, str | None]:
    corpus: list[bytes] = []
    deep_corpus: list[bytes] = []
    execs = 0
    for item in initial:
        execs += 1
        mon.begin_exec()
        outcome, crash_trace = call(item)
        if outcome is None:
            return corpus, deep_corpus, execs, save_crash(crash_dir, item), crash_trace
        code, feat = outcome
        codes_seen.add(code)
        mon.finish_exec(code, feat)
        _save_atomic(corpus_dir, hashlib.sha256(item).hexdigest(), item)
        corpus.append(item)
        if code not in _SYNTAX_REJECTS:
            deep_corpus.append(item)
    return corpus, deep_corpus, execs, None, None


def _run_mutation_loop(
    target: TargetSpec,
    call: Callable[[bytes], Outcome],
    mon: BranchMonitor,
    corpus: list[bytes],
    deep_corpus: list[bytes],
    seen_hashes: set[str],
    corpus_dir: Path,
    crash_dir: Path,
    codes_seen: set[str],
    rng: random.Random,
    limits: tuple[int, float, float, float, float, int],
    execs: int,
) -> tuple[int, Path | None, str | None]:
    max_runs, seconds, cpu_seconds, wall_start, cpu_start, starter = limits
    if not corpus:
        corpus.append(b"")
    while True:
        if (starter and os.getppid() != starter) or (max_runs > 0 and execs >= max_runs):
            return execs, None, None
        if seconds > 0.0 and (time.monotonic() - wall_start) >= seconds:
            return execs, None, None
        if cpu_seconds > 0.0 and (time.process_time() - cpu_start) >= cpu_seconds:
            return execs, None, None
        pool = deep_corpus if (deep_corpus and rng.randrange(2) == 0) else corpus
        parent = (
            pool[-1 - rng.randrange(min(6, len(pool)))]
            if (len(pool) > 1 and rng.randrange(2) == 0)
            else pool[rng.randrange(len(pool))]
        )
        candidate = mutate(parent, pool, target.dictionary, rng, target.max_len)
        execs += 1
        mon.begin_exec()
        outcome, crash_trace = call(candidate)
        if outcome is None:
            return execs, save_crash(crash_dir, candidate), crash_trace
        code, feat = outcome
        codes_seen.add(code)
        if mon.finish_exec(code, feat):
            digest = hashlib.sha256(candidate).hexdigest()
            if digest not in seen_hashes:
                seen_hashes.add(digest)
                _save_atomic(corpus_dir, digest, candidate)
                corpus.append(candidate)
                if code not in _SYNTAX_REJECTS:
                    deep_corpus.append(candidate)


def fuzz_target(
    target: TargetSpec,
    workdir: Path,
    *,
    seeds: list[bytes] | None = None,
    max_runs: int = 0,
    seconds: float = 0.0,
    cpu_seconds: float = 0.0,
    seed: int = 1,
    seeds_only: bool = False,
    replay: Path | None = None,
    input_seconds: int = INPUT_SECONDS,
    starter: int = 0,
) -> dict:
    """Run in-process coverage-guided fuzzing for one Python target and return run statistics.

    It ends when `starter`, the process that reads them, is not its parent any more."""
    if target.harness is None:
        raise ValueError(f"target {target.name} has no Python harness")
    from .targets import load_seeds, set_scratch_workdir

    corpus_dir = workdir / "corpus" / target.name
    crash_dir = workdir / "crashes" / target.name
    running = running_file(workdir, target.name)
    corpus_dir.mkdir(parents=True, exist_ok=True)
    set_scratch_workdir(workdir)
    try:
        if replay is not None:
            return _replay_one(target, replay, corpus_dir, crash_dir, running, input_seconds)
        codes_seen: set[str] = set()
        wall_start, cpu_start = time.monotonic(), time.process_time()
        seed_list = load_seeds(target) if seeds is None else seeds
        initial, seen_hashes = _load_initial(seed_list, corpus_dir)
        rng = random.Random(seed)
        longest = max((target.max_len, *map(len, initial)))
        with BranchMonitor() as mon, _recorded(target.harness, running, longest, input_seconds) as call:
            corpus, deep, execs, crash_path, crash_trace = _run_initial_inputs(
                call, initial, mon, corpus_dir, crash_dir, codes_seen
            )
            if crash_path is None and not seeds_only:
                limits = (max_runs, seconds, cpu_seconds, wall_start, cpu_start, starter)
                execs, crash_path, crash_trace = _run_mutation_loop(
                    target, call, mon, corpus, deep, seen_hashes, corpus_dir, crash_dir, codes_seen, rng, limits, execs
                )
        return {
            "target": target.name,
            "cpu_seconds": time.process_time() - cpu_start,
            "wall_seconds": time.monotonic() - wall_start,
            "execs": execs,
            "seed_inputs": len(seed_list),
            "loaded_inputs": len(initial),
            "corpus_inputs": _count_persisted(corpus_dir),
            "edges": len(mon.edges),
            "crashes": int(crash_path is not None),
            "crash_file": str(crash_path) if crash_path else None,
            "crash_trace": crash_trace,
            "reason_codes_seen": sorted(codes_seen),
        }
    finally:
        set_scratch_workdir(None)
