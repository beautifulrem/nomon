"""Target registry and parser harnesses for hostile input fuzzing."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

from nomon import chain, fetch, tree
from spec import entries, formats
from spec.codes import Refused
from spec.params import load as load_params

from .engine import INPUT_SECONDS, ROOT, TargetSpec

Target = TargetSpec
SEEDS_DIR = Path(__file__).resolve().parent / "seeds"
RUNNER_DIR = ROOT / "runner"
P = load_params("testnet")
P_HASH = P | {"time_lock": 0}
P_SMALL = P | {
    "max_package_overhead_bytes": 32_768,
    "max_tar_extension_bytes": 4_096,
    "max_window_log": 20,
}
CUTOFF = 1_798_300_000
OPENING_CUTOFF = 10_000
DRAND = 35_165_546
# A drand round of the past and its published signature, as in tests/test_chain.py: without a right one no seal opens.
ROUND = 35_102_111
SIGNATURE = bytes.fromhex(
    "aab447b73e027756872c7d074707d3cfeae65749b2fe147f407a27bb7236ef602ae86d483dcf24e6382bfce52dbfa81e"
)
SEALED = DRAND + P["sealed_rounds"] * P["round_blocks"] * 12 // entries.DRAND_SECONDS
HASH_A = "ab" * 32
COMMIT_A = "0123456789abcdef0123456789abcdef01234567"
HOTKEY = "5FEcjV2ajPK2aeBy6xmQAWqViMX3sD7xixqS46yP8c7L8pHZ"
OTHER_HOTKEY = "5HVzgSQboUhPe2ZceVRg3PkaNhFGG1j6KdXfBvGewxWu6jHp"
# What each parser may refuse with, on the inputs that it gets here.
TEXT_CODES = frozenset(("C_FORMAT", "C_VERSION"))
CLAIM_CODES = TEXT_CODES | {"C_LATE", "C_MISMATCH"}
REVEAL_CODES = CLAIM_CODES | {"C_EARLY"}
ENTRY_CODES = TEXT_CODES | {"C_EARLY", "C_SECOND", "C_UNREGISTERED"}
MANIFEST_CODES = frozenset(("B_LICENCE", "B_SIZE", "F_SIZE"))
BUNDLE_CODES = frozenset(("B_LICENCE", "B_MANIFEST", "B_SIZE", "F_HASH", "F_SIZE"))
TREE_CODES = frozenset(("T_FORMAT", "T_SIZE"))
PACKAGES = ("deb", "tar", "wheel", "apk", "file", "layer")
MIN_WASM = bytes.fromhex(
    "0061736d010000000105016000017f030201000503010001071602066d656d6f72790200096e6f6d6f6e5f72756e00000a0601040041000b"
)
_BUNDLE_SCRATCH: tempfile.TemporaryDirectory[str] | None = None
_ACTIVE_SCRATCH: Path | None = None


def set_scratch_workdir(workdir: Path | None) -> None:
    global _ACTIVE_SCRATCH
    if _ACTIVE_SCRATCH is not None and workdir is None:
        shutil.rmtree(_ACTIVE_SCRATCH, ignore_errors=True)
    _ACTIVE_SCRATCH = (workdir / ".scratch" / f"p-{os.getpid()}") if workdir is not None else None


def _scratch_root() -> Path:
    global _BUNDLE_SCRATCH
    if _ACTIVE_SCRATCH is not None:
        _ACTIVE_SCRATCH.mkdir(parents=True, exist_ok=True)
        return _ACTIVE_SCRATCH
    if _BUNDLE_SCRATCH is None:
        _BUNDLE_SCRATCH = tempfile.TemporaryDirectory(prefix="nomon-fuzz-bundle-")
    return Path(_BUNDLE_SCRATCH.name)


def load_seeds(target: TargetSpec) -> list[bytes]:
    rows = [json.loads(line) for line in target.seeds_file.read_text().splitlines() if line.strip()]
    return [bytes.fromhex(row["hex"]) for row in rows]


def _try(codes: Collection[str], parser: Callable, *args, **more) -> tuple[Any, str]:
    """What a parser gives and "ok", or None and the code of its refusal.

    Every harness calls its parsers through this. Only a refusal with one of `codes` is an answer, and any other error
    is a crash."""
    try:
        return parser(*args, **more), "ok"
    except Refused as err:
        if err.code not in codes:
            raise AssertionError(f"{parser} refused with {err.code}") from err
        return None, err.code


def _planted_crash(name: str) -> None:
    """NOMON_FUZZ_PLANT_AS says how a planted crash shows: raise (the default), abort, exit or hang."""
    how = os.environ.get("NOMON_FUZZ_PLANT_AS")
    if how == "exit":
        raise SystemExit(0)
    if how == "abort":
        os.abort()
    while how == "hang":
        pass
    raise RuntimeError(f"planted crash in {name} parser")


def _check_commitment_plant(parsed: tuple) -> None:
    if (
        os.environ.get("NOMON_FUZZ_PLANT") == "commitment"
        and parsed[0] == "r"
        and parsed[1] == "anw"
        and ":844" in parsed[4]
        and "/v2" in parsed[4]
    ):
        _planted_crash("commitment")


def _rpc_fields(flags: int, body: bytes) -> list[list]:
    if not body:
        return []
    count = 1 + ((flags >> 4) & 1)
    step = max(1, len(body) // count)
    out = []
    for idx in range(count):
        piece = body[idx * step : (idx + 1) * step]
        variant = (flags >> (2 + idx)) & 3
        if variant == 0:
            shown = "0x" + piece.hex() if (flags & 64) else piece.decode("utf-8", errors="ignore")
            raw = {f"Raw{min(128, len(piece))}": shown}
        elif variant == 1:
            round_delta = int.from_bytes(piece[:2], "little", signed=True) if len(piece) >= 2 else 0
            raw = {"TimelockEncrypted": {"encrypted": list(piece[2:]), "reveal_round": max(1, SEALED + round_delta)}}
        elif variant == 2:
            raw = {"BigRaw": list(piece)}
        else:
            raw = {"Sha256": list(piece[:32])}
        out.append(chain._field(raw))
    return out


def _fuzz_hash_first_open(flags: int, body: bytes) -> tuple[str, int]:
    hotkey = HOTKEY if (flags & 32) == 0 else OTHER_HOTKEY
    timing = (flags >> 3) & 3
    blocks = (
        None,
        OPENING_CUTOFF - 1,
        OPENING_CUTOFF + (len(body) % (P_HASH["open_blocks"] + 1)),
        OPENING_CUTOFF + P_HASH["open_blocks"] + 1,
    )
    if (flags & 128) == 0:
        claim_bytes = body
        claim_hash = hashlib.sha256(claim_bytes).hexdigest()
    else:
        claim_hash = body[:32].hex().ljust(64, "0")
        claim_bytes = body[32:]
    fields = [["raw", claim_bytes.hex(), None]] if (flags & 64) == 0 else _rpc_fields(flags, claim_bytes)
    revealed = entries.is_reveal(fields, claim_hash)
    if type(revealed) is not bool:
        raise TypeError("is_reveal must return bool")
    content = None if ((flags & 64) != 0 and not claim_bytes) else claim_bytes
    claim, code = _try(
        REVEAL_CODES,
        entries.open_claim,
        content,
        DRAND,
        CUTOFF + 2,
        hotkey,
        P_HASH,
        claim_hash=claim_hash,
        reveal_block=blocks[timing],
        opening_cutoff=OPENING_CUTOFF,
    )
    if claim is None:
        return code, _refusal(1, code)
    if formats.write_text(*claim) != (content or b"").decode():
        raise AssertionError("hash-first open_claim round-trip mismatch")
    if (flags & 64) == 0 and not revealed:
        raise AssertionError("valid raw reveal rejected by is_reveal")
    _check_commitment_plant(claim)
    return "ok", (1 << 8) | 0x40 | len(claim[1])


def _refusal(mode: int, code: str) -> int:
    return (mode << 8) | (hash(code) & 0x7F)


def _fuzz_text(flags: int, body: bytes) -> tuple[str, int]:
    try:
        text = body.decode() if (flags & 4) == 0 else body.decode("utf-8", errors="replace")
    except UnicodeDecodeError:
        return "C_FORMAT", 0x7E
    parsed, code = _try(TEXT_CODES, formats.read_text, text)
    if parsed is None:
        return code, _refusal(0, code)
    if formats.write_text(*parsed) != text:
        raise AssertionError("read_text/write_text round-trip mismatch")
    _check_commitment_plant(parsed)
    return "ok", ord(parsed[0])


def _fuzz_open(flags: int, body: bytes) -> tuple[str, int]:
    drand_round = DRAND + (((flags >> 3) & 3) - 1)
    hotkey = HOTKEY if (flags & 32) == 0 else OTHER_HOTKEY
    content = None if (flags & 64) and not body else body
    claim, code = _try(CLAIM_CODES, entries.open_claim, content, drand_round, CUTOFF + 2, hotkey)
    if claim is None:
        return code, _refusal(1, code)
    if formats.write_text(*claim) != (content or b"").decode():
        raise AssertionError("open_claim round-trip mismatch")
    _check_commitment_plant(claim)
    return "ok", (1 << 8) | len(claim[1])


def _fuzz_enter(flags: int, body: bytes) -> tuple[str, int]:
    fields = _rpc_fields(flags, body)
    is_ent = entries.is_entry(fields)
    if type(is_ent) is not bool:
        raise TypeError("is_entry must return bool")
    rev = entries.is_reveal(fields, hashlib.sha256(body).hexdigest())
    if type(rev) is not bool:
        raise TypeError("is_reveal must return bool")
    variant = (flags >> 2) & 3
    use_timelock = ((flags & 64) == 0) if variant == 1 else ((flags & 64) != 0 and variant != 0)
    params = P if use_timelock else P_HASH
    state = (flags & 32) == 0, (flags & 128) != 0
    _, code = _try(ENTRY_CODES, entries.enter, fields, *state, CUTOFF + 2, 12, params)
    if code != "ok":
        return code, _refusal(2, code)
    return "ok", (2 << 8) | (int(use_timelock) << 2) | (int(rev) << 1) | int(is_ent)


def _fuzz_seal(body: bytes) -> tuple[str, int]:
    sig_bytes = body[:48]
    seal_bytes = body[48:] if len(body) > 48 else body
    opened = chain.open_seal(seal_bytes.hex(), ROUND, sig_bytes.hex())
    content = body if opened is None else opened
    claim, code = _try(CLAIM_CODES, entries.open_claim, content, DRAND, CUTOFF + 2, HOTKEY)
    if claim is None:
        return code, _refusal(3, code)
    _check_commitment_plant(claim)
    return "ok", (3 << 8) | (1 if opened is not None else 2)


def _fuzz_commitment(data: bytes) -> tuple[str, int]:
    flags, body = data[0] if data else 0, data[1:]
    mode = flags & 3
    if mode == 0:
        return _fuzz_text(flags, body)
    if mode == 1:
        return _fuzz_hash_first_open(flags, body) if flags & 4 else _fuzz_open(flags, body)
    return _fuzz_enter(flags, body) if mode == 2 else _fuzz_seal(body)


def _fuzz_manifest(data: bytes) -> tuple[str, int]:
    if len(data) > P["max_manifest_bytes"]:
        scratch = _scratch_root() / "oversized_manifest.json"
        scratch.write_bytes(data)
        if _try(("F_SIZE",), fetch._read_regular, scratch, P["max_manifest_bytes"], "F_SIZE")[1] == "ok":
            raise AssertionError("oversized manifest was not refused by _read_regular")
    found, code = _try(("B_MANIFEST",), formats.load, "manifest", data, P["max_manifest_bytes"])
    if found is None:
        return code, min(len(data) >> 6, 64)

    if formats.dump("manifest", found) != data:
        raise AssertionError("canonical manifest round-trip mismatch")
    if (
        os.environ.get("NOMON_FUZZ_PLANT") == "manifest"
        and found["terms"] == 2
        and found["files"]["LICENSE"]["size"] == 0
    ):
        _planted_crash("manifest")

    manifest_hash = formats.digest("manifest", data)
    if _try(("B_MANIFEST",), fetch._manifest, data, "", manifest_hash, found["hotkey"], P)[1] == "ok":
        raise AssertionError("a claim for other domains was taken")
    known = 1 <= found["terms"] <= fetch.TERMS
    codes = MANIFEST_CODES if known else ("B_LICENCE", "B_MANIFEST")
    _, code = _try(codes, fetch._manifest, data, found["domains"], manifest_hash, found["hotkey"], P)
    if code != "ok":
        return code, 128 | (hash(code) & 0x3F)
    if not known:
        raise AssertionError("terms that do not exist were taken")
    return "ok", 256 | len(found["domains"])


def _repair_tar_checksums(raw: bytes) -> bytes:
    if len(raw) < 512:
        return raw
    buf = bytearray(raw)
    off = 0
    while off + 512 <= len(buf):
        block = buf[off : off + 512]
        if not any(block):
            break
        size_text = bytes(block[124:136]).lstrip(b" ").rstrip(b" \x00")
        size = int(size_text, 8) if size_text and not size_text.strip(b"01234567") else 0
        if block[257:265] in (b"ustar\x0000", b"ustar\x00\x00\x00", b"ustar  \x00", bytes(8)):
            block[148:156] = b"        "
            chk = sum(block) & 0o777777
            block[148:156] = f"{chk:06o}\x00 ".encode()
            buf[off : off + 512] = block
        content_blocks = ((size + 511) & ~511) if block[156:157] in (b"0", b"\x00", b"L", b"x", b"g") else 0
        off += 512 + content_blocks
    return bytes(buf)


def _fuzz_local_bundle(flags: int, body: bytes) -> tuple[str, int]:
    folder = _scratch_root() / "bundle_dir"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    parts = body.split(b"\x00\xff\x00")
    lic_bytes = parts[1] if len(parts) > 1 else b"Apache License 2.0\n"
    pack_bytes = parts[2] if len(parts) > 2 else MIN_WASM
    unpack_bytes = parts[3] if len(parts) > 3 else MIN_WASM
    if flags & 0x40:
        manifest_obj = {
            "build": {"command": "make", "image": f"docker.io/library/rust@sha256:{HASH_A}"},
            "domains": "nw",
            "files": {
                "LICENSE": {"sha256": hashlib.sha256(lic_bytes).hexdigest(), "size": len(lic_bytes)},
                "pack.wasm": {"sha256": hashlib.sha256(pack_bytes).hexdigest(), "size": len(pack_bytes)},
                "unpack.wasm": {"sha256": hashlib.sha256(unpack_bytes).hexdigest(), "size": len(unpack_bytes)},
            },
            "hotkey": HOTKEY if (flags & 0x20) == 0 else OTHER_HOTKEY,
            "licence": "Apache-2.0" if (flags & 0x10) == 0 else "GPL-3.0-only",
            "name": "fuzz codec",
            "source": {"commit": COMMIT_A, "url": "https://github.com/example/codec"},
            "terms": 1,
            "v": 1,
        }
        manifest_bytes = formats.encode(manifest_obj)
    else:
        manifest_bytes = parts[0]

    if (flags & 0x08) == 0:
        (folder / "manifest.json").write_bytes(manifest_bytes)
    if (flags & 0x04) == 0:
        (folder / "LICENSE").write_bytes(lic_bytes)
    (folder / "pack.wasm").write_bytes(pack_bytes)
    if flags & 0x80:
        (folder / "unpack.wasm").symlink_to(folder / "pack.wasm")
    else:
        (folder / "unpack.wasm").write_bytes(unpack_bytes)
    if len(parts) > 4 and parts[4]:
        (folder / "EXTRA").write_bytes(parts[4][:64])

    m_hash = formats.digest("manifest", manifest_bytes)
    _try(BUNDLE_CODES, fetch._read_bundle, folder, "nw", m_hash, HOTKEY, P)
    try:
        found, code = _try(BUNDLE_CODES, fetch.local, folder, HOTKEY, P)
    except FileNotFoundError:
        if (folder / "manifest.json").exists():  # the only file of the four whose absence shows as this error here
            raise
        return "B_MANIFEST", 1
    if found is None:
        return code, 2 | (hash(code) & 0x3F)
    domains, digest_out = found
    if digest_out != m_hash or not domains:
        raise AssertionError("local() returned mismatched digest or empty domains")
    return "ok", 64 | len(domains)


def _fuzz_bundle(data: bytes) -> tuple[str, int]:
    flags = data[0] if data else 0
    limit_sel = data[1] if len(data) > 1 else 64
    payload = data[2:] if len(data) > 2 else b""
    selector = (flags & 7) % (1 + len(PACKAGES))
    if selector == 0:
        return _fuzz_local_bundle(flags, payload)

    kind = PACKAGES[selector - 1]
    if kind in ("tar", "layer") and (flags & 0x80):
        payload = _repair_tar_checksums(payload)
    single_path = ""
    if kind == "file":
        raw_name, sep, rest = payload.partition(b"\n")
        single_path = raw_name.decode("utf-8", errors="surrogateescape") if sep else "weights/bf16"
        payload = rest if sep else payload

    scratch = _scratch_root()
    pkg_path = scratch / f"input.{kind}"
    out_path = scratch / "output.tree"
    out_path.unlink(missing_ok=True)
    pkg_path.write_bytes(payload)
    limit = 64 + (limit_sel * 1_024)
    params = P_SMALL if (flags & 0x40) else P

    ans, code = _try(TREE_CODES, tree.unpack, kind, pkg_path, out_path, limit, params, path=single_path)
    if ans is None:
        if out_path.exists():
            raise AssertionError("tree.unpack left partial output on refusal")
        return code, (selector << 8) | (1 if code == "T_SIZE" else 2)

    if ans["code"] != "ok" or not out_path.is_file():
        raise AssertionError("tree.unpack succeeded without writing output")
    stream_bytes = out_path.read_bytes()
    out_path.unlink(missing_ok=True)
    if len(stream_bytes) != ans["bytes"] or hashlib.sha256(stream_bytes).hexdigest() != ans["sha256"]:
        raise AssertionError("tree.unpack output size or sha256 mismatch")
    if os.environ.get("NOMON_FUZZ_PLANT") == "bundle" and ans["links_left_out"] >= 1 and b"bin/v2\x00" in stream_bytes:
        _planted_crash("bundle")
    size_bucket = (len(stream_bytes) > 0) + (len(stream_bytes) > 512)
    return "ok", (selector << 8) | min(ans["links_left_out"], 7) | (size_bucket << 3)


def _rust_host_triple() -> str:
    out = subprocess.run(["rustc", "-vV"], check=True, capture_output=True, text=True).stdout
    for line in out.splitlines():
        if line.startswith("host: "):
            return line.split(": ", 1)[1].strip()
    raise RuntimeError("cannot determine rustc host triple")


def _cargo_target_dir(workdir: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    cfg = os.environ if env is None else env
    if target_env := cfg.get("NOMON_FUZZ_CARGO_TARGET"):
        return Path(target_env)
    if workdir is not None:
        return workdir / ".cargo-target"
    return Path(tempfile.gettempdir()) / f"nomon-fuzz-cargo-{os.getuid()}"


def ensure_wasm_fuzzer(workdir: Path | None = None) -> Path:
    override = os.environ.get("NOMON_FUZZ_WASM_BIN")
    if override:
        path = Path(override)
        if not path.is_file():
            raise FileNotFoundError(f"NOMON_FUZZ_WASM_BIN not found: {path}")
        return path
    target_root = _cargo_target_dir(workdir)
    target_root.mkdir(parents=True, exist_ok=True)
    host = _rust_host_triple()
    binary = target_root / host / "release" / "examples" / "fuzz_wasm"
    watched = [
        RUNNER_DIR / "Cargo.toml",
        RUNNER_DIR / "Cargo.lock",
        RUNNER_DIR / "build.rs",
        RUNNER_DIR / "fuel.json",
        ROOT / "rules.toml",
        *sorted((RUNNER_DIR / "src").glob("*.rs")),
        RUNNER_DIR / "examples/fuzz_wasm.rs",
    ]
    newest_src = max(p.stat().st_mtime for p in watched if p.exists())
    lock_path = target_root / ".build.lock"
    with lock_path.open("w") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        if binary.is_file() and binary.stat().st_mtime >= newest_src:
            return binary
        env = os.environ.copy()
        sep = "\x1f"
        env["CARGO_ENCODED_RUSTFLAGS"] = sep.join(
            (
                "-Cpasses=sancov-module",
                "-Cllvm-args=-sanitizer-coverage-level=3",
                "-Cllvm-args=-sanitizer-coverage-inline-8bit-counters",
                "-Cllvm-args=-sanitizer-coverage-trace-compares",
            )
        )
        env.setdefault("CARGO_BUILD_JOBS", "3")
        subprocess.run(
            [
                "cargo",
                "build",
                "--release",
                "--locked",
                "--manifest-path",
                str(RUNNER_DIR / "Cargo.toml"),
                "--target",
                host,
                "--target-dir",
                str(target_root),
                "--example",
                "fuzz_wasm",
            ],
            check=True,
            cwd=RUNNER_DIR,
            env=env,
        )
    return binary


def run_wasm_fuzzer(
    target: TargetSpec,
    workdir: Path,
    *,
    max_runs: int = 0,
    seconds: float = 0.0,
    cpu_seconds: float = 0.0,
    seed: int = 1,
    seeds_only: bool = False,
    replay: Path | None = None,
    input_seconds: int = INPUT_SECONDS,
    starter: int = 0,
) -> dict:
    binary = ensure_wasm_fuzzer(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    summary_file = workdir / f".wasm-summary-{os.getpid()}-{seed}.json"
    cmd = [str(binary), "--seeds", str(target.seeds_file), "--workdir", str(workdir), "--json", str(summary_file)]
    cmd += ["--input-seconds", str(input_seconds)]
    if replay is not None:
        cmd += ["--replay", str(replay)]
    else:
        cmd += ["--seed", str(seed)]
        if seeds_only:
            cmd.append("--seeds-only")
        if max_runs > 0:
            cmd += ["--runs", str(max_runs)]
        if seconds > 0.0:
            cmd += ["--seconds", f"{seconds:.3f}"]
        if cpu_seconds > 0.0:
            cmd += ["--cpu-seconds", f"{cpu_seconds:.3f}"]
    done = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        while True:
            try:
                err = done.communicate(timeout=1)[1]
                break
            except subprocess.TimeoutExpired:
                if starter and os.getppid() != starter:  # nobody is left to read the report
                    done.kill()
        if summary_file.is_file():
            data = json.loads(summary_file.read_text())
            if done.returncode != 0 and data.get("crashes", 0) == 0:
                data["crashes"] = 1
            return data
        raise RuntimeError(f"fuzz_wasm exited with {done.returncode}: {err}")
    finally:
        summary_file.unlink(missing_ok=True)


TARGETS: dict[str, TargetSpec] = {
    "commitment": TargetSpec(
        name="commitment",
        kind="python",
        nightly_cpu_hours=24,
        seeds_file=SEEDS_DIR / "commitment.jsonl",
        dictionary=(
            b"n1r|",
            b"n1c|",
            b"n1l|",
            b"n1t|",
            b"n1s|",
            b"n2r|",
            b"anw",
            b"nw",
            b":8443",
            b"/codec",
            b"/v2",
            b"https://example.org",
            b"https://github.com/someone/codec/",
            b"https://huggingface.co/someone/codec/resolve/",
            HOTKEY.encode(),
            HASH_A.encode(),
            SIGNATURE,
        ),
        harness=_fuzz_commitment,
        max_len=20_000,
    ),
    "manifest": TargetSpec(
        name="manifest",
        kind="python",
        nightly_cpu_hours=2,
        seeds_file=SEEDS_DIR / "manifest.jsonl",
        dictionary=(
            b'"v":1',
            b'"v":2',
            b'"terms":1',
            b'"terms":2',
            b'"size":0',
            b'"size":65537',
            b'"domains":"nw"',
            b'"domains":"anw"',
            b'"licence":"Apache-2.0"',
            b'"licence":"MIT"',
            b'"licence":"GPL-3.0-only"',
            b"@sha256:",
            b"LICENSE",
            b"pack.wasm",
            b"unpack.wasm",
        ),
        harness=_fuzz_manifest,
        max_len=70_000,
    ),
    "bundle": TargetSpec(
        name="bundle",
        kind="python",
        nightly_cpu_hours=2,
        seeds_file=SEEDS_DIR / "bundle.jsonl",
        dictionary=(
            b"!<arch>\n",
            b"debian-binary",
            b"2.0\n",
            b"control.tar",
            b"data.tar",
            b"data.tar.gz",
            b"data.tar.xz",
            b"data.tar.zst",
            b"ustar\x0000",
            b"ustar  \x00",
            b"00000000000 ",
            b"PK\x03\x04",
            b"PK\x01\x02",
            b"PK\x05\x06",
            b"PK\x07\x08",
            b"\x28\xb5\x2f\xfd",
            b"\x1f\x8b",
            b"\xfd7zXZ\x00",
            b"BZh",
            b"GNU.sparse.",
            b"path=",
            b"comment=",
            b"14 path=sub/p\n",
            b".wh.",
            b"bin/v1",
            b"bin/v2",
            b"\x00\xff\x00",
        ),
        harness=_fuzz_bundle,
        max_len=131_072,
    ),
    "wasm": TargetSpec(
        name="wasm",
        kind="rust",
        nightly_cpu_hours=2,
        seeds_file=SEEDS_DIR / "wasm.jsonl",
        dictionary=(b"\0asm\x01\0\0\0", b"nomon", b"memory", b"nomon_run", b"trap", b"\x7f"),
        harness=None,
        max_len=65_536,
    ),
}
