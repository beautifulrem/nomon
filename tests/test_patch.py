"""Tests for `nomon/patch.py` and the `nomon-patch` CLI (`docs/formats.md`, section 10; CLI-08)."""

import errno
import hashlib
import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

from nomon import patch as nomon_patch
from nomon.patch import MAGIC, PatchError, pack, unpack
from spec.formats import decode, encode

ROOT = Path(__file__).resolve().parent.parent
RUNNER = ROOT / "runner/target/debug/nomon-runner"
RELEASE_RUNNER = ROOT / "runner/target/release/nomon-runner"
WEIGHTS_WASM = ROOT / "codecs/target/wasm32-unknown-unknown/release"
HAVE_TOOLS = (RELEASE_RUNNER.exists() or RUNNER.exists()) and (WEIGHTS_WASM / "weights-pack.wasm").exists()
NEEDS_TOOLS = pytest.mark.skipif(
    not HAVE_TOOLS and "NOMON_PINNED" not in os.environ,
    reason="build runner and codecs/start/weights Wasm first",
)


@NEEDS_TOOLS
def test_x16_uses_exact_medians_and_never_recycles_a_report(monkeypatch, tmp_path):
    from importlib import import_module

    root = ROOT / "research/nomon-patch"
    monkeypatch.syspath_prepend(str(root))
    trial = import_module("x16")
    saved = json.loads((root / "x16.json").read_bytes())
    report = tmp_path / "result.json"
    modules = [WEIGHTS_WASM / f"weights-{kind}.wasm" for kind in ("pack", "unpack")]
    rows = saved["submissions"]
    trial._write_summary(report, saved["rules_version"], saved["parent"]["bytes"], *modules, rows)
    assert json.loads(report.read_bytes()) == saved
    # A 9.5-byte median against 10 saves 5%. Truncating to 9 would cross the 10% threshold.
    for i, row in enumerate(rows[:2]):
        row["option_a"]["patch_bytes"] = 10
        row["option_b"]["patch_bytes"] = 9 + i
    trial._write_summary(report, 1, 1, *modules, rows[:2])
    assert json.loads(report.read_bytes())["chosen"] == "a"
    monkeypatch.setattr(trial, "_prepare_parent", lambda *_: pytest.fail("existing report reached the network"))
    monkeypatch.setattr(sys, "argv", ["x16.py", "--work", str(tmp_path), "--out", str(report)])
    with pytest.raises(SystemExit) as err:
        trial.main()
    assert err.value.code == 2


@NEEDS_TOOLS
def test_x16_counts_pieces_on_the_first_model(monkeypatch, tmp_path):
    from importlib import import_module

    monkeypatch.syspath_prepend(str(ROOT / "research/nomon-patch"))
    trial = import_module("x16")
    report = tmp_path / "result.json"
    source = tmp_path / "input"
    _make_safetensors(source / "model.safetensors", {"language_model.w": ("BF16", [64], b"aa" * 64)})
    body = _sn127_body_hash(source)

    def download(repo, rev, dest):
        assert report.is_file()
        dest.mkdir()
        file = dest / "model.safetensors"
        raw = (source / file.name).read_bytes()
        file.write_bytes(raw)
        return {file.name: {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}}

    monkeypatch.setattr(trial, "_download_hf_repo", download)
    monkeypatch.setattr(trial, "SUBMISSIONS", [(0, "sample/model", "1" * 40, body)])
    monkeypatch.setattr(sys, "argv", ["x16.py", "--work", str(tmp_path), "--workers", "1", "--out", str(report)])
    assert trial.main() == 0
    row = json.loads(report.read_bytes())["submissions"][0]
    assert row["option_b"]["reused_a"]
    assert row["option_b"]["patch_sha256"] == row["option_a"]["patch_sha256"]
    # Only the tensor matches a parent range. The header travels verbatim.
    assert row["option_b"]["pieces_by_kind"] == {"copy": 1, "stored": 1}
    assert row["option_b"]["pieces_by_root"] == {"0": 1, "none": 1}


def _make_safetensors(
    path: Path, tensors: dict[str, tuple[str, list[int], bytes]], metadata: dict | None = None
) -> None:
    """Write a valid `.safetensors` file with exact byte offsets."""
    header: dict = {}
    if metadata:
        header["__metadata__"] = metadata
    body = bytearray()
    for name, (dtype, shape, raw) in tensors.items():
        start = len(body)
        body.extend(raw)
        header[name] = {"dtype": dtype, "shape": shape, "data_offsets": [start, len(body)]}
    head_bytes = json.dumps(header, separators=(",", ":")).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(struct.pack("<Q", len(head_bytes)) + head_bytes + bytes(body))


def _bf16_bytes(seed: bytes, count: int) -> bytes:
    return hashlib.shake_256(seed).digest(2 * count)


def _nudge_bf16(data: bytes, every: int = 8, delta: int = 1) -> bytes:
    out = bytearray(data)
    for i in range(0, len(out), 2 * every):
        val = int.from_bytes(out[i : i + 2], "little")
        out[i : i + 2] = ((val + delta) & 0xFFFF).to_bytes(2, "little")
    return bytes(out)


def _read_header(patch_path: Path) -> tuple[dict, bytes]:
    raw = patch_path.read_bytes()
    assert raw[:8] == MAGIC
    hlen = struct.unpack("<I", raw[8:12])[0]
    header = decode(raw[12 : 12 + hlen], 16 << 20)
    return header, raw[12 + hlen :]


def _write_patch(path: Path, header: dict, payload: bytes) -> Path:
    head = encode(header)
    path.write_bytes(MAGIC + struct.pack("<I", len(head)) + head + payload)
    return path


def _sn127_body_hash(model_dir: Path) -> str:
    """SN127 body hash over language_model.* and visual.* tensors, ordered by normalized name (F32 rounded to BF16)."""
    tensors: dict[str, tuple[list[int], bytes]] = {}
    for st_file in sorted(model_dir.glob("*.safetensors")):
        raw = st_file.read_bytes()
        hlen = struct.unpack("<Q", raw[:8])[0]
        hdr = json.loads(raw[8 : 8 + hlen])
        base = 8 + hlen
        for key, info in hdr.items():
            if key == "__metadata__":
                continue
            name = key.removeprefix("model.")
            if name.startswith(("language_model.", "visual.")):
                a, b = info["data_offsets"]
                chunk = raw[base + a : base + b]
                if info["dtype"] == "F32":
                    out = bytearray(len(chunk) // 2)
                    for i in range(0, len(chunk), 4):
                        u = int.from_bytes(chunk[i : i + 4], "little")
                        out[i // 2 : i // 2 + 2] = (((u + 0x7FFF + ((u >> 16) & 1)) >> 16) & 0xFFFF).to_bytes(
                            2, "little"
                        )
                    chunk = bytes(out)
                tensors[name] = (info["shape"], chunk)
    h = hashlib.sha256()
    for name in sorted(tensors):
        shape, data = tensors[name]
        h.update(f"{name}\0{','.join(map(str, shape))}\0".encode())
        h.update(data)
    return h.hexdigest()


@NEEDS_TOOLS
def test_single_file_pack_and_unpack_python_and_cli(tmp_path):
    old_w = _bf16_bytes(b"old-w", 32_768)
    new_w = _nudge_bf16(old_w, every=10, delta=1)
    old_f, new_f = tmp_path / "old.safetensors", tmp_path / "new.safetensors"
    _make_safetensors(old_f, {"model.language_model.w": ("BF16", [128, 256], old_w)})
    _make_safetensors(new_f, {"model.language_model.w": ("BF16", [128, 256], new_w)})

    patch_f = tmp_path / "update.npt"
    info = pack(old_f, new_f, patch_f, workers=2)
    assert info["patch_bytes"] < new_f.stat().st_size
    header, _ = _read_header(patch_f)
    assert set(header.keys()) == {"codec", "new", "old", "pieces", "v"}
    assert header["v"] == 1
    assert any(p["kind"] == "codec" for p in header["pieces"])

    # Python unpack, including with a differently named parent copy.
    renamed_old = tmp_path / "renamed_parent.safetensors"
    renamed_old.write_bytes(old_f.read_bytes())
    out_py = tmp_path / "restored_py.safetensors"
    unpack(renamed_old, patch_f, out_py, workers=2)
    assert out_py.read_bytes() == new_f.read_bytes()

    # CLI pack and unpack.
    patch_cli = tmp_path / "cli.npt"
    out_cli = tmp_path / "restored_cli.safetensors"
    r1 = subprocess.run(
        [sys.executable, "-m", "nomon.patch", "pack", str(old_f), str(new_f), str(patch_cli), "--workers", "2"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r1.returncode == 0, r1.stderr
    assert patch_cli.read_bytes() == patch_f.read_bytes()
    for path in (patch_f, patch_cli):
        assert path.stat().st_mode & 0o077 == 0

    r2 = subprocess.run(
        [sys.executable, "-m", "nomon.patch", "unpack", str(old_f), str(patch_cli), str(out_cli), "--workers", "2"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r2.returncode == 0, r2.stderr
    assert out_cli.read_bytes() == new_f.read_bytes()


@NEEDS_TOOLS
@pytest.mark.parametrize(
    "header", [b'{"a":' + b"[" * 200_000 + b"]" * 200_000 + b"}", b"{" + b" " * (8 << 20) + b"}"], ids=["deep", "large"]
)
def test_a_header_that_we_do_not_read_is_packed_as_plain_bytes(tmp_path, monkeypatch, header):
    """A nested or a huge header of a model neither ends the packer nor fills the memory. The file comes back whole."""
    old, new = tmp_path / "old", tmp_path / "new"
    for folder in (old, new):
        folder.mkdir()
    (old / "m.safetensors").write_bytes(len(header).to_bytes(8, "little") + header + b"\0" * 64)
    (new / "m.safetensors").write_bytes(len(header).to_bytes(8, "little") + header + b"\1" * 64)
    if len(header) > 8 << 20:
        monkeypatch.setattr(nomon_patch.json, "loads", lambda *_: pytest.fail("parsed a header above the limit"))
    monkeypatch.setattr(nomon_patch, "_fuel_hash", lambda *_: "a" * 64)
    pack(old, new, tmp_path / "p", workers=1)
    monkeypatch.undo()
    unpack(old, tmp_path / "p", tmp_path / "out", workers=1)
    assert (tmp_path / "out/m.safetensors").read_bytes() == (new / "m.safetensors").read_bytes()


@NEEDS_TOOLS
def test_sharded_model_reordered_across_shards_and_prefix_is_restored(tmp_path):
    """CLI-08: a model of two shards in another order/assignment (plus prefix changes) is restored byte-for-byte."""
    t_a = _bf16_bytes(b"tensor-a", 16_384)
    t_b = _bf16_bytes(b"tensor-b", 16_384)
    t_c = _bf16_bytes(b"tensor-c", 8_192)
    t_d = hashlib.shake_256(b"tensor-d").digest(4 * 4_096)  # F32

    old_dir, new_dir = tmp_path / "old_model", tmp_path / "new_model"
    _make_safetensors(
        old_dir / "shard-a.safetensors",
        {"model.language_model.a": ("BF16", [128, 128], t_a), "model.visual.c": ("BF16", [64, 128], t_c)},
    )
    _make_safetensors(
        old_dir / "shard-b.safetensors",
        {"model.language_model.b": ("BF16", [128, 128], t_b), "visual.norm": ("F32", [4096], t_d)},
    )
    (old_dir / "config.json").write_text('{"hidden_size":128}\n')
    (old_dir / "empty.txt").write_bytes(b"")

    # Reassign tensors across differently named shards, reorder within shards, flip `model.` prefix.
    _make_safetensors(
        new_dir / "part-1.safetensors",
        {
            "language_model.b": ("BF16", [128, 128], _nudge_bf16(t_b, every=6)),
            "model.visual.norm": ("F32", [4096], t_d),  # unchanged -> copy
        },
    )
    _make_safetensors(
        new_dir / "part-2.safetensors",
        {
            "visual.c": ("BF16", [64, 128], _nudge_bf16(t_c, every=8)),
            "language_model.a": ("BF16", [128, 128], _nudge_bf16(t_a, every=5)),
        },
    )
    (new_dir / "config.json").write_text('{"hidden_size":128}\n')
    (new_dir / "tokenizer.json").write_text('{"vocab":42}\n')
    (new_dir / "empty.txt").write_bytes(b"")

    patch_f = tmp_path / "sharded.npt"
    pack(old_dir, new_dir, patch_f, workers=2)
    header, _ = _read_header(patch_f)
    kinds = {p["kind"] for p in header["pieces"]}
    assert {"codec", "copy", "stored"} <= kinds
    assert patch_f.stat().st_size < sum(p.stat().st_size for p in new_dir.rglob("*") if p.is_file()) // 2

    out_dir = tmp_path / "restored"
    unpack(old_dir, patch_f, out_dir, workers=2)
    expected = sorted(p.relative_to(new_dir) for p in new_dir.rglob("*") if p.is_file())
    actual = sorted(p.relative_to(out_dir) for p in out_dir.rglob("*") if p.is_file())
    assert actual == expected
    for rel in expected:
        assert (out_dir / rel).read_bytes() == (new_dir / rel).read_bytes()


@NEEDS_TOOLS
def test_multi_old_roots_shrink_patch_and_unpack(tmp_path):
    """Up to 5 extra `--old` versions (`root` 0..5) can be used per piece."""
    base_a, base_b = _bf16_bytes(b"base-a", 16_384), _bf16_bytes(b"base-b", 16_384)
    mid_a = _nudge_bf16(base_a, every=2, delta=5)
    new_a = _nudge_bf16(mid_a, every=64, delta=1)  # very close to extra old #1
    new_b = _nudge_bf16(base_b, every=64, delta=1)  # very close to parent (root 0)

    parent, extra1, target = tmp_path / "p0", tmp_path / "p1", tmp_path / "target"
    _make_safetensors(parent / "m.safetensors", {"a": ("BF16", [128, 128], base_a), "b": ("BF16", [128, 128], base_b)})
    _make_safetensors(
        extra1 / "m.safetensors",
        {"a": ("BF16", [128, 128], mid_a), "b": ("BF16", [128, 128], _bf16_bytes(b"far", 16_384))},
    )
    _make_safetensors(target / "m.safetensors", {"a": ("BF16", [128, 128], new_a), "b": ("BF16", [128, 128], new_b)})

    p_single, p_multi = tmp_path / "single.npt", tmp_path / "multi.npt"
    pack(parent, target, p_single, workers=2)
    pack(parent, target, p_multi, extra_old=[extra1], workers=2)
    assert p_multi.stat().st_size < p_single.stat().st_size

    header, _ = _read_header(p_multi)
    assert {entry["root"] for entry in header["old"]} == {0, 1}

    # Missing extra old root must fail and leave no output.
    out_missing = tmp_path / "out_missing"
    with pytest.raises(PatchError):
        unpack(parent, p_multi, out_missing, workers=2)
    assert not out_missing.exists()

    out_ok = tmp_path / "out_ok"
    unpack(parent, p_multi, out_ok, extra_old=[extra1], workers=2)
    assert (out_ok / "m.safetensors").read_bytes() == (target / "m.safetensors").read_bytes()


@NEEDS_TOOLS
def test_piece_larger_than_8_mib_is_split_and_restored(tmp_path):
    """A tensor larger than `sample_bytes` (8 MiB) is split into <= 8 MiB pieces."""
    big_old = _bf16_bytes(b"big-9mib", 4_718_592)  # 9 MiB
    big_new = _nudge_bf16(big_old, every=32, delta=1)
    old_f, new_f = tmp_path / "old.safetensors", tmp_path / "new.safetensors"
    _make_safetensors(old_f, {"big": ("BF16", [4_718_592], big_old)})
    _make_safetensors(new_f, {"big": ("BF16", [4_718_592], big_new)})

    patch_f = tmp_path / "big.npt"
    pack(old_f, new_f, patch_f, workers=2)
    header, _ = _read_header(patch_f)
    assert all(p["size"] <= 8_388_608 for p in header["pieces"])
    assert sum(1 for p in header["pieces"] if p["kind"] == "codec") >= 2

    out_f = tmp_path / "restored.safetensors"
    unpack(old_f, patch_f, out_f, workers=2)
    assert out_f.read_bytes() == new_f.read_bytes()


@pytest.fixture
def changed_tensor(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    for folder, value in ((old, b"a"), (new, b"b")):
        _make_safetensors(folder / "m.safetensors", {"x": ("BF16", [64], value * 128)})
    return old, new


@NEEDS_TOOLS
@pytest.mark.parametrize("stall", ["version", "batch"])
def test_deadline_stops_a_silent_runner_and_a_partial_reply(tmp_path, stall, changed_tensor):
    runner = tmp_path / "runner"
    runner.write_text(
        f'#!/bin/sh\nif [ "$1" = "{stall}" ]; then printf o; exec sleep 8; fi\necho \'{{"fuel":"' + "0" * 64 + "\"}'\n"
    )
    runner.chmod(0o700)
    start = time.monotonic()
    with pytest.raises(PatchError, match="time limit"):
        pack(*changed_tensor, tmp_path / "result", workers=1, runner=runner, timeout_seconds=1)
    assert time.monotonic() - start < 7
    assert not (tmp_path / "result").exists() and not list(tmp_path.glob(".nomon-*"))


@NEEDS_TOOLS
@pytest.mark.parametrize("fail_at", [1, 3])
@pytest.mark.parametrize("error", [RuntimeError, TimeoutError])
def test_interrupted_piece_processing_never_publishes_partial_files(tmp_path, changed_tensor, fail_at, error):
    old, new = changed_tensor
    patch, out = tmp_path / "sample.npt", tmp_path / "out"
    stop_reason = error("stop requested")
    calls = 0

    def stop():
        nonlocal calls
        calls += 1
        if calls == fail_at:
            raise stop_reason

    with pytest.raises(error) as caught:
        pack(old, new, patch, workers=1, guard=stop)
    assert caught.value is stop_reason
    assert not patch.exists() and not list(tmp_path.glob(".nomon-*"))
    pack(old, new, patch, workers=1)
    calls = 0
    with pytest.raises(error) as caught:
        unpack(old, patch, out, workers=1, guard=stop)
    assert caught.value is stop_reason
    assert not out.exists() and not list(tmp_path.glob(".nomon-*"))


@NEEDS_TOOLS
def test_empty_codec_output_uses_the_stored_piece(tmp_path, monkeypatch, changed_tensor):
    old, new = changed_tensor
    patch, out = tmp_path / "patch", tmp_path / "out"
    monkeypatch.setattr(nomon_patch._BatchPool, "run", lambda *_: b"")
    pack(old, new, patch, workers=1)
    unpack(old, patch, out, workers=1)
    assert (out / "m.safetensors").read_bytes() == (new / "m.safetensors").read_bytes()
    data = patch.read_bytes()
    patch.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    with pytest.raises(nomon_patch.PayloadError, match="SHA-256 mismatch"):
        unpack(old, patch, tmp_path / "damaged", workers=1)
    assert not (tmp_path / "damaged").exists()


@NEEDS_TOOLS
def test_wrong_parent_damaged_patch_and_full_disk_leave_no_output(tmp_path, monkeypatch):
    """CLI-08: wrong parent, damaged patch (header, payload, truncated, trailing), and full disk exit non-zero and leave no output."""
    old_w = _bf16_bytes(b"parent-w", 16_384)
    new_w = _nudge_bf16(old_w, every=8, delta=1)
    old_dir, new_dir = tmp_path / "old", tmp_path / "new"
    _make_safetensors(old_dir / "m.safetensors", {"w": ("BF16", [128, 128], old_w)}, metadata={"tag": "aaaa"})
    _make_safetensors(new_dir / "m.safetensors", {"w": ("BF16", [128, 128], new_w)}, metadata={"tag": "aaaa"})
    (new_dir / "note.txt").write_bytes(b"hello world")

    patch_f = tmp_path / "good.npt"
    pack(old_dir, new_dir, patch_f, workers=2)
    good_bytes = patch_f.read_bytes()
    hlen = struct.unpack("<I", good_bytes[8:12])[0]

    def _assert_fails_cleanly(parent_path: Path, p_path: Path, label: str) -> None:
        sandbox = tmp_path / f"sandbox_{label}"
        sandbox.mkdir()
        target = sandbox / "out"
        res = subprocess.run(
            [sys.executable, "-m", "nomon.patch", "unpack", str(parent_path), str(p_path), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode != 0, f"{label} unexpectedly succeeded"
        assert list(sandbox.iterdir()) == [], f"{label} left files behind: {list(sandbox.iterdir())}"

    # 1. Wrong parent: both a flipped tensor byte and a flipped unreferenced header byte must fail BEFORE running Wasm.
    wrong_old = tmp_path / "wrong_old"
    wrong_old.mkdir()
    raw_old = bytearray((old_dir / "m.safetensors").read_bytes())
    raw_old[-1] ^= 1
    (wrong_old / "m.safetensors").write_bytes(bytes(raw_old))
    _assert_fails_cleanly(wrong_old, patch_f, "wrong_parent")

    wrong_meta_old = tmp_path / "wrong_meta_old"
    _make_safetensors(wrong_meta_old / "m.safetensors", {"w": ("BF16", [128, 128], old_w)}, metadata={"tag": "aaab"})
    sb_meta = tmp_path / "sb_wrong_meta"
    sb_meta.mkdir()
    with pytest.raises(PatchError, match="parent mismatch"):
        unpack(wrong_meta_old, patch_f, sb_meta / "out", runner="/nonexistent/nomon-runner", workers=1)
    assert list(sb_meta.iterdir()) == []

    # 2. Flipped bit in magic, header, codec payload, stored payload, truncated, trailing bytes.
    damages = {
        "bad_magic": b"NOMONPT2" + good_bytes[8:],
        "flipped_header": good_bytes[:15] + bytes([good_bytes[15] ^ 1]) + good_bytes[16:],
        "flipped_codec_payload": good_bytes[: 12 + hlen + 20]
        + bytes([good_bytes[12 + hlen + 20] ^ 1])
        + good_bytes[12 + hlen + 21 :],
        "flipped_stored_payload": good_bytes[:-2] + bytes([good_bytes[-2] ^ 1]) + good_bytes[-1:],
        "truncated_header": good_bytes[: 12 + hlen // 2],
        "truncated_payload": good_bytes[:-1],
        "trailing_bytes": good_bytes + b"\x00",
    }
    for name, mutated in damages.items():
        bad_p = tmp_path / f"{name}.npt"
        bad_p.write_bytes(mutated)
        _assert_fails_cleanly(old_dir, bad_p, name)

    # 3a. Full disk detected by statvfs pre-check.
    sandbox_statvfs = tmp_path / "sandbox_statvfs"
    sandbox_statvfs.mkdir()
    real_statvfs = os.statvfs

    class _FullStat:
        def __init__(self, inner):
            self.f_frsize = inner.f_frsize
            self.f_bavail = 0

    monkeypatch.setattr(os, "statvfs", lambda p: _FullStat(real_statvfs(p)))
    with pytest.raises(PatchError, match="disk"):
        unpack(old_dir, patch_f, sandbox_statvfs / "out", workers=1)
    assert list(sandbox_statvfs.iterdir()) == []
    monkeypatch.setattr(os, "statvfs", real_statvfs)

    # 3b. Real ENOSPC mid-write leaves no output or staging leftovers.
    sandbox_enospc = tmp_path / "sandbox_enospc"
    sandbox_enospc.mkdir()
    real_write = nomon_patch._write_stream_bytes

    def _boom(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(nomon_patch, "_write_stream_bytes", _boom)
    with pytest.raises(PatchError, match="No space left on device|disk|write"):
        unpack(old_dir, patch_f, sandbox_enospc / "out", workers=1)
    assert list(sandbox_enospc.iterdir()) == []
    monkeypatch.setattr(nomon_patch, "_write_stream_bytes", real_write)

    # Exhaustion can also happen while creating the destination or the first temporary file.
    with monkeypatch.context() as failure:
        failure.setattr(Path, "mkdir", _boom)
        with pytest.raises(PatchError, match="No space left"):
            pack(old_dir, new_dir, sandbox_enospc / "patch", workers=1)
        with pytest.raises(PatchError, match="No space left"):
            unpack(old_dir, patch_f, sandbox_enospc / "out", workers=1)
    assert list(sandbox_enospc.iterdir()) == []


@NEEDS_TOOLS
def test_every_hostile_header_is_refused_without_output(tmp_path):
    """CLI-08 / docs/formats.md section 10: every hostile header case fails cleanly with no output."""
    old_dir = tmp_path / "old"
    old_dir.mkdir()
    old_bytes = b"0123456789abcdef" * 4
    (old_dir / "a.bin").write_bytes(old_bytes)
    old_hash = hashlib.sha256(old_bytes).hexdigest()
    unpack_wasm = WEIGHTS_WASM / "weights-unpack.wasm"
    codec_hash = hashlib.sha256(unpack_wasm.read_bytes()).hexdigest()

    def base_header() -> dict:
        return {
            "codec": codec_hash,
            "new": [{"path": "out.bin", "sha256": old_hash, "size": len(old_bytes)}],
            "old": [{"path": "a.bin", "root": 0, "sha256": old_hash, "size": len(old_bytes)}],
            "pieces": [
                {"from": [[0, 0, len(old_bytes)]], "kind": "copy", "len": 0, "size": len(old_bytes), "type": "raw"}
            ],
            "v": 1,
        }

    # Verify the baseline itself works.
    good_p = _write_patch(tmp_path / "good_base.npt", base_header(), b"")
    ok_out = tmp_path / "ok_out"
    unpack(old_dir, good_p, ok_out, workers=1)
    assert (ok_out / "out.bin").read_bytes() == old_bytes

    bad_cases: list[tuple[str, bytes]] = []

    def add(name: str, mutator, payload: bytes = b"") -> None:
        h = base_header()
        mutator(h)
        bad_cases.append((name, MAGIC + struct.pack("<I", len(encode(h))) + encode(h) + payload))

    # Raw header framing / JSON errors.
    bad_cases.append(("header_len_zero", MAGIC + struct.pack("<I", 0)))
    bad_cases.append(("header_len_over_16mib", MAGIC + struct.pack("<I", (16 << 20) + 1) + b"{}"))
    non_canon = json.dumps(base_header(), indent=2).encode()
    bad_cases.append(("non_canonical_json", MAGIC + struct.pack("<I", len(non_canon)) + non_canon))
    dup_key = (
        b'{"codec":"'
        + codec_hash.encode()
        + b'","codec":"'
        + codec_hash.encode()
        + b'","new":[],"old":[],"pieces":[],"v":1}'
    )
    bad_cases.append(("duplicate_json_key", MAGIC + struct.pack("<I", len(dup_key)) + dup_key))

    # Schema and semantic violations.
    add("wrong_version", lambda h: h.__setitem__("v", 2))
    add("extra_top_key", lambda h: h.__setitem__("extra", 1))
    add("mismatched_codec_hash", lambda h: h.__setitem__("codec", "0" * 64))
    for label, bad_path in (
        ("traversal_dotdot", "../escape.bin"),
        ("nested_dotdot", "sub/../../escape.bin"),
        ("absolute_path", "/etc/passwd"),
        ("leading_dot", "./out.bin"),
        ("double_slash", "a//b.bin"),
        ("trailing_slash", "a/"),
        ("empty_path", ""),
        ("nul_path", "a\x00b"),
        ("overlong_path", "a" * 1025),
    ):
        add(f"new_{label}", lambda h, p=bad_path: h["new"][0].__setitem__("path", p))
        add(f"old_{label}", lambda h, p=bad_path: h["old"][0].__setitem__("path", p))

    add(
        "duplicate_new_path",
        lambda h: (
            h["new"].append({"path": "out.bin", "sha256": old_hash, "size": len(old_bytes)}),
            h["pieces"].append(
                {"from": [[0, 0, len(old_bytes)]], "kind": "copy", "len": 0, "size": len(old_bytes), "type": "raw"}
            ),
        ),
    )
    add(
        "file_under_file_new",
        lambda h: (
            h["new"].__setitem__(0, {"path": "a", "sha256": old_hash, "size": len(old_bytes)}),
            h["new"].append({"path": "a/b", "sha256": old_hash, "size": len(old_bytes)}),
            h["pieces"].append(
                {"from": [[0, 0, len(old_bytes)]], "kind": "copy", "len": 0, "size": len(old_bytes), "type": "raw"}
            ),
        ),
    )
    add(
        "duplicate_old_same_root",
        lambda h: h["old"].append({"path": "a.bin", "root": 0, "sha256": old_hash, "size": len(old_bytes)}),
    )
    add("root_negative", lambda h: h["old"][0].__setitem__("root", -1))
    add("root_above_5", lambda h: h["old"][0].__setitem__("root", 6))
    add("root_not_supplied", lambda h: h["old"][0].__setitem__("root", 1))
    add("from_old_idx_oob", lambda h: h["pieces"][0].__setitem__("from", [[1, 0, len(old_bytes)]]))
    add("from_offset_oob", lambda h: h["pieces"][0].__setitem__("from", [[0, 1, len(old_bytes)]]))
    add("from_negative_offset", lambda h: h["pieces"][0].__setitem__("from", [[0, -1, len(old_bytes)]]))
    add("from_zero_length", lambda h: h["pieces"][0].__setitem__("from", [[0, 0, 0]]))
    add(
        "from_sum_over_16mib",
        lambda h: (
            h["pieces"][0].__setitem__("kind", "codec"),
            h["pieces"][0].__setitem__("from", [[0, 0, 64]] * (262_145)),  # > 16 MiB
            h["pieces"][0].__setitem__("len", 0),
        ),
    )
    add("piece_size_zero", lambda h: (h["new"][0].__setitem__("size", 0), h["pieces"][0].__setitem__("size", 0)))
    add(
        "piece_size_over_8mib",
        lambda h: (h["new"][0].__setitem__("size", 8_388_609), h["pieces"][0].__setitem__("size", 8_388_609)),
    )
    add("copy_nonzero_len", lambda h: h["pieces"][0].__setitem__("len", 1), payload=b"x")
    add("copy_from_size_mismatch", lambda h: h["pieces"][0].__setitem__("from", [[0, 0, len(old_bytes) - 1]]))
    add(
        "stored_len_mismatch",
        lambda h: h["pieces"][0].update({"from": [], "kind": "stored", "len": len(old_bytes) - 1}),
        payload=old_bytes[:-1],
    )
    add(
        "codec_len_zero",
        lambda h: h["pieces"][0].update({"kind": "codec", "len": 0}),
    )
    add(
        "codec_len_exceeds_size",
        lambda h: h["pieces"][0].update({"kind": "codec", "len": len(old_bytes) + 1}),
        payload=b"x" * (len(old_bytes) + 1),
    )
    add("piece_size_sum_mismatch", lambda h: h["new"][0].__setitem__("size", len(old_bytes) + 1))
    add("payload_len_sum_mismatch", lambda h: None, payload=b"extra")

    expected_msg = {
        "header_len_zero": "header length",
        "header_len_over_16mib": "header length",
        "from_sum_over_16mib": "from exceeds",
        "stored_len_mismatch": "stored length mismatch",
        "codec_len_zero": "codec length",
        "codec_len_exceeds_size": "codec length",
    }
    for name, raw in bad_cases:
        p = tmp_path / f"hostile_{name}.npt"
        p.write_bytes(raw)
        sandbox = tmp_path / f"sb_{name}"
        sandbox.mkdir()
        # Passing a nonexistent runner proves every hostile header is refused before any Wasm subprocess starts.
        with pytest.raises(PatchError) as exc_info:
            unpack(old_dir, p, sandbox / "out", runner="/nonexistent/nomon-runner", workers=1)
        assert "nomon-runner not found" not in str(exc_info.value), f"{name} bypassed header validation into runner!"
        if name in expected_msg:
            assert expected_msg[name] in str(exc_info.value), f"{name}: unexpected error {exc_info.value!r}"
        if name.startswith(("old_", "new_")):
            assert "invalid path" in str(exc_info.value)
        assert list(sandbox.iterdir()) == [], f"{name} left files behind"

    # Output above caller's max_output_bytes limit.
    sandbox_lim = tmp_path / "sb_limit"
    sandbox_lim.mkdir()
    with pytest.raises(PatchError, match="limit"):
        unpack(old_dir, good_p, sandbox_lim / "out", workers=1, max_output_bytes=len(old_bytes) - 1)
    assert list(sandbox_lim.iterdir()) == []


@NEEDS_TOOLS
def test_forged_patch_passes_unpack_and_is_caught_by_caller_hash(tmp_path):
    """CLI-08: a forged patch with matching header hashes passes `unpack`, and the caller catches it with its own hash."""
    old_w = _bf16_bytes(b"parent-forge", 8_192)
    honest_w = _nudge_bf16(old_w, every=8, delta=1)
    forged_w = _nudge_bf16(old_w, every=4, delta=3)

    parent, honest, forged = tmp_path / "parent", tmp_path / "honest", tmp_path / "forged"
    _make_safetensors(parent / "model.safetensors", {"language_model.w": ("BF16", [64, 128], old_w)})
    _make_safetensors(honest / "model.safetensors", {"language_model.w": ("BF16", [64, 128], honest_w)})
    _make_safetensors(forged / "model.safetensors", {"language_model.w": ("BF16", [64, 128], forged_w)})
    expected_chain_hash = _sn127_body_hash(honest)

    forged_patch = tmp_path / "forged.npt"
    pack(parent, forged, forged_patch, workers=1)

    restored = tmp_path / "restored"
    unpack(parent, forged_patch, restored, workers=1)  # consistent header -> succeeds by design
    assert (restored / "model.safetensors").read_bytes() == (forged / "model.safetensors").read_bytes()
    assert _sn127_body_hash(restored) != expected_chain_hash


@NEEDS_TOOLS
def test_stranger_program_under_20_lines_from_u1_restores_and_verifies(tmp_path):
    """CLI-08 / WP-39: a standalone Python program (<20 lines) written from page U1 restores a mixed-dtype model and checks its chain hash (including under python -O)."""
    old_w = _bf16_bytes(b"u1-parent", 8_192)
    sub_w = _nudge_bf16(old_w, every=8, delta=1)
    old_f32 = hashlib.shake_256(b"u1-f32-old").digest(4 * 256)
    sub_f32 = hashlib.shake_256(b"u1-f32-new").digest(4 * 256)
    parent, sub = tmp_path / "parent", tmp_path / "submission"
    _make_safetensors(
        parent / "model.safetensors",
        {"model.language_model.w": ("BF16", [64, 128], old_w), "model.language_model.a_log": ("F32", [256], old_f32)},
    )
    _make_safetensors(
        sub / "model.safetensors",
        {"model.language_model.w": ("BF16", [64, 128], sub_w), "model.language_model.a_log": ("F32", [256], sub_f32)},
    )
    expected_hash = _sn127_body_hash(sub)
    patch_f = tmp_path / "sub.npt"
    pack(parent, sub, patch_f, workers=1)

    # Extract the exact standalone caller program (<20 lines) directly from page U1 (`docs/use-codec.md`).
    import re

    u1_blocks = re.findall(r"```python\n(.*?)```", (ROOT / "docs/use-codec.md").read_text(), re.DOTALL)
    matching = [block for block in u1_blocks if "expected" in block and "unpack(" in block]
    assert len(matching) == 1, "expected one standalone verification program in docs/use-codec.md"
    code = matching[0]
    non_empty_lines = [line for line in code.splitlines() if line.strip()]
    assert len(non_empty_lines) < 20
    program = tmp_path / "restore_sn127.py"
    program.write_text(code)

    out_dir = tmp_path / "out_model"
    res = subprocess.run(
        [sys.executable, str(program), str(parent), str(patch_f), str(out_dir), expected_hash],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert (out_dir / "model.safetensors").read_bytes() == (sub / "model.safetensors").read_bytes()

    # Same program must catch a forged patch under BOTH normal `python` and `python -O`!
    forged_dir = tmp_path / "forged_sub"
    _make_safetensors(
        forged_dir / "model.safetensors",
        {
            "model.language_model.w": ("BF16", [64, 128], _nudge_bf16(old_w, every=4, delta=3)),
            "model.language_model.a_log": ("F32", [256], sub_f32),
        },
    )
    forged_patch = tmp_path / "forged_sub.npt"
    pack(parent, forged_dir, forged_patch, workers=1)
    for flags, label in (([], "normal"), (["-O"], "optimized")):
        bad_res = subprocess.run(
            [
                sys.executable,
                *flags,
                str(program),
                str(parent),
                str(forged_patch),
                str(tmp_path / f"out_forged_{label}"),
                expected_hash,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert bad_res.returncode != 0, f"forged patch passed under {label} python!"


@NEEDS_TOOLS
def test_patch_commands_never_replace_an_existing_file(tmp_path, monkeypatch):
    old, new, patch = (tmp_path / name for name in ("old", "new", "patch"))
    old.write_bytes(b"before")
    new.write_bytes(b"after")
    for dest in (old, new):
        with pytest.raises(PatchError, match="exists"):
            pack(old, new, dest, workers=1)
    assert old.read_bytes() == b"before" and new.read_bytes() == b"after"

    # Another writer may finish between checking the destination and publishing the patch.
    safe, restored = tmp_path / "safe.npt", tmp_path / "restored"
    pack(old, new, safe, workers=1)
    finalize = nomon_patch._finalize_patch

    def other_writer(*args):
        patch.write_bytes(b"first")
        finalize(*args)

    monkeypatch.setattr(nomon_patch, "_finalize_patch", other_writer)
    with pytest.raises(PatchError, match="failed to write"):
        pack(old, new, patch, workers=1)
    assert patch.read_bytes() == b"first" and not list(tmp_path.glob(".nomon-*"))

    finish = nomon_patch._StagedWriter.finish

    def first_output(writer):
        restored.write_bytes(b"keep")
        return finish(writer)

    monkeypatch.setattr(nomon_patch._StagedWriter, "finish", first_output)
    with pytest.raises(PatchError, match="failed to write"):
        unpack(old, safe, restored, workers=1)
    assert restored.read_bytes() == b"keep" and not list(tmp_path.glob(".nomon-*"))


@NEEDS_TOOLS
def test_edge_cases_never_worse_symlinks_existing_dirs_limits_and_entrypoint(tmp_path):
    """Verify never-worse fallback, symlink refusal, empty/non-empty dir handling, >5 --old, timeout, and CLI entrypoint."""
    old_w = _bf16_bytes(b"edge-old", 8_192)
    rand_w = _bf16_bytes(b"completely-unrelated-random-tensor", 8_192)
    old_dir, new_dir = tmp_path / "old", tmp_path / "new"
    _make_safetensors(old_dir / "m.safetensors", {"w": ("BF16", [64, 128], old_w)})
    _make_safetensors(new_dir / "m.safetensors", {"w": ("BF16", [64, 128], rand_w)})

    patch_f = tmp_path / "rand.npt"
    pack(old_dir, new_dir, patch_f, workers=1)
    header, _ = _read_header(patch_f)
    # Never worse: an uncompressible tensor piece is stored raw rather than emitting a larger patch.
    assert all(p["len"] <= p["size"] for p in header["pieces"])

    # Pre-existing empty output dir succeeds; non-empty dir is refused untouched.
    empty_dir = tmp_path / "empty_out"
    empty_dir.mkdir()
    unpack(old_dir, patch_f, empty_dir, workers=1)
    assert (empty_dir / "m.safetensors").read_bytes() == (new_dir / "m.safetensors").read_bytes()

    non_empty = tmp_path / "non_empty"
    non_empty.mkdir()
    (non_empty / "keep.txt").write_text("keep")
    with pytest.raises(PatchError, match="not empty"):
        unpack(old_dir, patch_f, non_empty, workers=1)
    assert [p.name for p in non_empty.iterdir()] == ["keep.txt"]

    # Symlink in old dir or at output path is refused.
    nudge_dir = tmp_path / "nudge"
    _make_safetensors(nudge_dir / "m.safetensors", {"w": ("BF16", [64, 128], _nudge_bf16(old_w))})
    nudge_p = tmp_path / "nudge.npt"
    pack(old_dir, nudge_dir, nudge_p, workers=1)

    sym_old = tmp_path / "sym_old"
    sym_old.mkdir()
    (sym_old / "m.safetensors").symlink_to(old_dir / "m.safetensors")
    with pytest.raises(PatchError, match="symlink|regular"):
        pack(sym_old, new_dir, tmp_path / "sym.npt", workers=1)
    with pytest.raises(PatchError, match="symlink"):
        unpack(sym_old, nudge_p, tmp_path / "sym_out", workers=1)

    sym_out = tmp_path / "sym_target"
    sym_out.symlink_to(tmp_path / "nowhere")
    with pytest.raises(PatchError, match="symlink"):
        unpack(old_dir, nudge_p, sym_out, workers=1)

    # More than 5 extra old versions refused.
    with pytest.raises(PatchError, match="extra old"):
        pack(old_dir, new_dir, tmp_path / "too_many.npt", extra_old=[old_dir] * 6, workers=1)

    # Expired timeout leaves no output behind.
    sb_timeout = tmp_path / "sb_timeout"
    sb_timeout.mkdir()
    with pytest.raises(PatchError, match="time limit"):
        unpack(old_dir, nudge_p, sb_timeout / "out", workers=1, timeout_seconds=0.0)
    assert list(sb_timeout.iterdir()) == []

    # Installed console script `nomon-patch` works directly.
    cli_bin = Path(sys.executable).parent / "nomon-patch"
    out_ep = tmp_path / "out_entrypoint"
    res = subprocess.run(
        [str(cli_bin), "unpack", str(old_dir), str(nudge_p), str(out_ep)], capture_output=True, text=True, check=False
    )
    assert res.returncode == 0, res.stderr
    assert (out_ep / "m.safetensors").read_bytes() == (nudge_dir / "m.safetensors").read_bytes()


@NEEDS_TOOLS
def test_unreadable_subdir_path_aliasing_workers_timeout_and_pool_cleanup(tmp_path, monkeypatch):
    """Regression tests for Blocker 2 (os.walk onerror, exclusive 'xb' staging) and Minors (workers, stored/copy timeout, pool cleanup)."""
    old_dir, new_dir = tmp_path / "old", tmp_path / "new"
    old_dir.mkdir()
    new_dir.mkdir()
    (old_dir / "config.json").write_text("{}\n")
    (new_dir / "config.json").write_text("{}\n")

    # 1. Unreadable subdirectory in NEW must fail closed instead of being silently omitted.
    if os.geteuid() != 0:
        locked = new_dir / "weights"
        locked.mkdir()
        (locked / "shard.bin").write_bytes(b"secret")
        locked.chmod(0o000)
        try:
            out_patch = tmp_path / "unreadable.npt"
            with pytest.raises(PatchError, match="unreadable|cannot read|permission|walk|directory"):
                pack(old_dir, new_dir, out_patch, workers=1)
            assert not out_patch.exists()
        finally:
            locked.chmod(0o700)

    # 2. Exclusive 'xb' creation in _StagedWriter prevents silent overwrite on case-aliased/colliding paths.
    unpack_wasm = WEIGHTS_WASM / "weights-unpack.wasm"
    codec_hash = hashlib.sha256(unpack_wasm.read_bytes()).hexdigest()
    p_upper, p_lower = b"UPPER", b"lower"
    alias_header = {
        "codec": codec_hash,
        "new": [
            {"path": "A.bin", "sha256": hashlib.sha256(p_upper).hexdigest(), "size": len(p_upper)},
            {"path": "a.bin", "sha256": hashlib.sha256(p_lower).hexdigest(), "size": len(p_lower)},
        ],
        "old": [],
        "pieces": [
            {"from": [], "kind": "stored", "len": len(p_upper), "size": len(p_upper), "type": "raw"},
            {"from": [], "kind": "stored", "len": len(p_lower), "size": len(p_lower), "type": "raw"},
        ],
        "v": 1,
    }
    alias_patch = _write_patch(tmp_path / "alias.npt", alias_header, p_upper + p_lower)
    # Direct exclusive-create check works on both case-sensitive and case-insensitive filesystems.
    stage_probe = tmp_path / "stage_probe"
    stage_probe.mkdir()
    (stage_probe / "A.bin").write_bytes(b"existing")
    with (
        pytest.raises(FileExistsError),
        nomon_patch._StagedWriter(alias_header["new"], stage_probe, single_file=False) as w,
    ):
        w.feed(p_upper)
    # On case-insensitive filesystems (e.g. default macOS APFS), full unpack of A.bin + a.bin must fail and leave no output.
    probe_ci = tmp_path / "ci_probe"
    probe_ci.mkdir()
    (probe_ci / "A").write_bytes(b"1")
    if (probe_ci / "a").exists():
        sb_alias = tmp_path / "sb_alias"
        sb_alias.mkdir()
        with pytest.raises(PatchError):
            unpack(old_dir, alias_patch, sb_alias / "out", workers=1)
        assert list(sb_alias.iterdir()) == []

    # 3. workers < 1 raises PatchError (not uncaught ValueError) in Python and exits 1 on CLI.
    for bad_w in (0, -1):
        with pytest.raises(PatchError, match="workers"):
            pack(old_dir, new_dir, tmp_path / "badw.npt", workers=bad_w)
        with pytest.raises(PatchError, match="workers"):
            unpack(old_dir, alias_patch, tmp_path / "badw_out", workers=bad_w)
    cli_badw = subprocess.run(
        [
            sys.executable,
            "-m",
            "nomon.patch",
            "pack",
            str(old_dir),
            str(new_dir),
            str(tmp_path / "cli_badw.npt"),
            "--workers",
            "0",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli_badw.returncode == 1 and "workers" in cli_badw.stderr

    # 4. timeout_seconds=0.0 is enforced even on stored-only and copy-only patches (no codec pieces) and leaves no output.
    stored_header = {
        "codec": codec_hash,
        "new": [{"path": "only.bin", "sha256": hashlib.sha256(p_upper).hexdigest(), "size": len(p_upper)}],
        "old": [],
        "pieces": [{"from": [], "kind": "stored", "len": len(p_upper), "size": len(p_upper), "type": "raw"}],
        "v": 1,
    }
    stored_patch = _write_patch(tmp_path / "stored_only.npt", stored_header, p_upper)
    sb_st = tmp_path / "sb_stored_timeout"
    sb_st.mkdir()
    with pytest.raises(PatchError, match="time limit"):
        unpack(old_dir, stored_patch, sb_st / "out", workers=1, timeout_seconds=0.0)
    assert list(sb_st.iterdir()) == []

    # 5. _BatchPool.__enter__ cleans up already-started workers and temp dir if a later worker fails to spawn.
    real_popen = subprocess.Popen
    spawned: list[subprocess.Popen] = []

    def _fail_second(*args, **kwargs):
        if len(spawned) >= 1:
            raise OSError("simulated spawn failure")
        proc = real_popen(*args, **kwargs)
        spawned.append(proc)
        return proc

    pool = nomon_patch._BatchPool(
        nomon_patch.find_runner(None), unpack_wasm, codec_hash, workers=2, deadline=None, stage=str(tmp_path)
    )
    monkeypatch.setattr(subprocess, "Popen", _fail_second)
    with pytest.raises(OSError, match="simulated spawn failure"):
        pool.__enter__()
    assert len(spawned) == 1
    assert spawned[0].poll() is not None, "first worker process leaked after __enter__ failure"
    assert pool._tmp is not None and not Path(pool._tmp.name).exists(), "batch temp dir leaked"
