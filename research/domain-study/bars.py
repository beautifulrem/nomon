"""Repeat the home page on whole SmolLM2 files with zstd 1.6.0.

uv run --locked --group study python research/domain-study/bars.py CACHE
"""

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from fetch import fetch, fingerprint
from measure import HERE, ordered, transform

PAIR = [
    (
        "SmolLM2-135M",
        "93efa2f097d58c2a74874c7e644dbc9b0cee75a2",
        "80521b40281d6ce74e35c9282c22539e75aa0ac8578892b2a59955ef78d55da1",
    ),
    (
        "SmolLM2-135M-Instruct",
        "12fd25f77366fa6b3b4b768ec3050bf629380bac",
        "5af571cbf074e6d21a03528d2330792e532ca608f24ac70a143f6b369968ab8c",
    ),
]
SIZE = 269060552


def pieces(data):
    start = 8 + int.from_bytes(data[:8], "little")
    header = json.loads(data[8:start])
    for name, tensor in header.items():
        if name != "__metadata__":
            a, b = tensor["data_offsets"]
            yield name, (start + a, start + b)


def change(old, data, kind, decode):
    """Keep the new header. Transpose each tensor separately, as in the original trial."""
    if kind == "zstd":
        return data
    spans = dict(pieces(old))
    out = bytearray(data)
    for name, (a, b) in pieces(data):
        i, j = spans[name]
        base, part = old[i:j], data[a:b]
        if not decode:
            out[a:b] = transform(kind, base, part)
            continue
        v = np.frombuffer(part, "u1").reshape(2, -1).T.copy().view("<u2").ravel()
        u = np.frombuffer(base, "<u2")
        if kind == "xor2":
            restored = u ^ v
        else:
            delta = (v >> 1) ^ (-(v & 1))
            value = ordered(u, 16) + delta
            restored = np.where(value & 0x8000, value ^ 0x8000, ~value)
        out[a:b] = restored.tobytes()
    return out


def measure(cache):
    version = subprocess.check_output(["zstd", "--version"], text=True)
    if "v1.6.0," not in version:
        raise ValueError("use zstd 1.6.0")
    inputs, paths = [], []
    for name, revision, digest in PAIR:
        url = f"https://huggingface.co/HuggingFaceTB/{name}/resolve/{revision}/model.safetensors"
        part = {"url": url, "sha256": digest, "bytes": SIZE}
        path = cache / name
        if not path.exists():
            fetch({"form": "raw", "parts": [part]}, path, SIZE, digest)
        if fingerprint(path) != (SIZE, digest):
            raise ValueError(name)
        inputs.append(part)
        paths.append(path)
    old, new = (p.read_bytes() for p in paths)
    sizes, restored = {"new": len(new)}, {}
    with tempfile.TemporaryDirectory(dir=cache) as work:
        raw, patch = Path(work, "raw"), Path(work, "patch")
        for label, kind in (("zstd", "zstd"), ("BitX", "xor2"), ("ordered", "ulp2")):
            raw.write_bytes(change(old, new, kind, False))
            subprocess.run(["zstd", "-q", "-f", "-T1", "-3", raw, "-o", patch], check=True, timeout=300)
            subprocess.run(["zstd", "-q", "-f", "-d", patch, "-o", raw], check=True, timeout=300)
            result = change(old, raw.read_bytes(), kind, True)
            if result != new:
                raise ValueError(f"{label} failed to round trip")
            restored[label] = hashlib.sha256(result).hexdigest()
            sizes[label] = patch.stat().st_size
            del result
    return {"inputs": inputs, "codec": "zstd 1.6.0 -T1 -3", "bytes": sizes, "restored": restored}


if __name__ == "__main__":
    (HERE / "bars.json").write_text(json.dumps(measure(Path(sys.argv[1])), indent=2) + "\n")
