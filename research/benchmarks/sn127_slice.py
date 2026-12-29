"""Fetches the 8 MiB of the SN127 pair in README.md: uv run --locked python research/benchmarks/sn127_slice.py FOLDER

It writes FOLDER/old/bf16 and FOLDER/new/bf16. Both models are read as one row of the BF16 tensors that they share by
name and shape, in the order of the names, where the old one puts "model." before each name. The slice begins in the middle of that row. Only these bytes are fetched.
"""

import hashlib
import json
import struct
import sys
import urllib.request
from pathlib import Path

HUB = "https://huggingface.co/"
FILE = "-of-00001.safetensors"
SIDES = {
    "old": (
        f"Qwen/Qwen3.5-0.8B/resolve/2fc06364715b967f1860aea9cf38778875588b17/model.safetensors-00001{FILE}",
        "63b1aedf5704c666a65939669794f345f1632f76caeca365b13428b405f22405",
    ),
    "new": (
        f"joamCriff123/zils-lite-l1226a/resolve/f340f0a7c694d7347b9d3586ae2d92280e3a8069/model-00001{FILE}",
        "0c61c9e08324992bc12a132bd431d64ab54ec12b0ee01377431917b22f395230",
    ),
}
LENGTH = 8 << 20


def read(url: str, start: int, size: int) -> bytes:
    request = urllib.request.Request(HUB + url, headers={"Range": f"bytes={start}-{start + size - 1}"})
    with urllib.request.urlopen(request, timeout=120) as reply:
        assert reply.status == 206, reply.status
        data = reply.read(size + 1)
    assert len(data) == size, (len(data), size)
    return data


def tensors(url: str) -> dict[str, tuple[list[int], int, int]]:
    """{name: its shape, and where it begins and ends in the file} of the BF16 tensors."""
    length = struct.unpack("<Q", read(url, 0, 8))[0]
    header = json.loads(read(url, 8, length))
    header.pop("__metadata__", None)
    begin = 8 + length
    return {
        name.removeprefix("model."): (row["shape"], begin + row["data_offsets"][0], begin + row["data_offsets"][1])
        for name, row in header.items()
        if row["dtype"] == "BF16"
    }


def main(folder: Path) -> None:
    found = {side: tensors(url) for side, (url, _) in SIDES.items()}
    shared = [n for n in sorted(found["old"]) if n in found["new"] and found["old"][n][0] == found["new"][n][0]]
    total = sum(found["old"][name][2] - found["old"][name][1] for name in shared)
    first = total // 2
    for side, (url, wanted) in SIDES.items():
        parts, at = [], 0
        for name in shared:
            _, start, end = found[side][name]
            low, high = max(first, at), min(first + LENGTH, at + end - start)
            if low < high:
                parts.append(read(url, start + low - at, high - low))
            at += end - start
        data = b"".join(parts)
        assert hashlib.sha256(data).hexdigest() == wanted, f"{side}: another slice than the one of README.md"
        (folder / side).mkdir(parents=True, exist_ok=True)
        (folder / side / "bf16").write_bytes(data)
    print(f"{len(shared)} tensors, {total:,} bytes, slice at {first:,}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
