"""Reproduce 8 MiB Hugging Face and SN127 safetensors sampling, verification and normalisation on one machine.

    uv run python -B research/weights-sources/reproduce.py \
        --work /path/to/scratch \
        --out research/weights-sources/results
"""

import argparse
import hashlib
import http.client
import json
import os
import platform
import sys
import time
import urllib.error
import urllib.request
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nomon.fetch import CHUNK, Reply, download
from nomon.sources.record import terms_of
from spec.codes import Refused
from spec.params import load

SELECTION_BLOCK = 8_738_237
SELECTION_HASH = "116975db5fd0d3685bdf7d929e72cb764d43e3696e4bb1280644d88019f357ba"

PAIRS = [
    {
        "domain": "weights",
        "licence": "Apache-2.0",
        "name": "abliterant/Qwen3.5-4B-RANA-abliterated",
        "new_files": [
            [
                "https://huggingface.co/abliterant/Qwen3.5-4B-RANA-abliterated/resolve/6778159d319090616325255d6f89e47e0566ad2f/model.safetensors-00001-of-00002.safetensors",
                5329398688,
                "966c4d7496449c806ecce2701c1134db028bf5924518c614e2219917ccc64371",
                "stated",
            ],
            [
                "https://huggingface.co/abliterant/Qwen3.5-4B-RANA-abliterated/resolve/6778159d319090616325255d6f89e47e0566ad2f/model.safetensors-00002-of-00002.safetensors",
                3990429408,
                "e181d84166e4380fa5e526efbbf4ad5f99b657115d12ea7d80add4f775abb81b",
                "stated",
            ],
        ],
        "old_files": [
            [
                "https://huggingface.co/Qwen/Qwen3.5-4B/resolve/1eef1f4e0bc57dec8f814d1e4c714c8e0065d261/model.safetensors-00001-of-00002.safetensors",
                5329398688,
                "26a93f066e1916adb13453dae5a0c707c0fbc71299ed98779571a907b8e74c61",
                "stated",
            ],
            [
                "https://huggingface.co/Qwen/Qwen3.5-4B/resolve/1eef1f4e0bc57dec8f814d1e4c714c8e0065d261/model.safetensors-00002-of-00002.safetensors",
                3990429408,
                "cb544bd9bfae93dc59b0f22b292f5933573854a7f9b97835c67060d7d910e188",
                "stated",
            ],
        ],
        "project": "huggingface:abliterant",
        "source": "huggingface",
        "version_new": "6778159d319090616325255d6f89e47e0566ad2f",
        "version_old": "1eef1f4e0bc57dec8f814d1e4c714c8e0065d261",
    },
    {
        "domain": "weights",
        "licence": "Apache-2.0",
        "name": "AImused/r-e40031085a2111fc2a32",
        "new_files": [
            [
                "https://huggingface.co/AImused/r-e40031085a2111fc2a32/resolve/51dc9fa997e4f6dc5622629e76aea03316859384/model-00001-of-00002.safetensors",
                4973332144,
                "ba0df02d7795b1c6536741b00a0637c3e23a7e15075ce8a14d2924c456c5d73a",
                "stated",
            ],
            [
                "https://huggingface.co/AImused/r-e40031085a2111fc2a32/resolve/51dc9fa997e4f6dc5622629e76aea03316859384/model-00002-of-00002.safetensors",
                4105283936,
                "b74cdbeddb87c5ec87c41f02f422d7ffcb72af0cba935304f2f7dcc828fd268e",
                "stated",
            ],
        ],
        "old_files": [
            [
                "https://huggingface.co/Qwen/Qwen3.5-4B/resolve/1eef1f4e0bc57dec8f814d1e4c714c8e0065d261/model.safetensors-00001-of-00002.safetensors",
                5329398688,
                "26a93f066e1916adb13453dae5a0c707c0fbc71299ed98779571a907b8e74c61",
                "stated",
            ],
            [
                "https://huggingface.co/Qwen/Qwen3.5-4B/resolve/1eef1f4e0bc57dec8f814d1e4c714c8e0065d261/model.safetensors-00002-of-00002.safetensors",
                3990429408,
                "cb544bd9bfae93dc59b0f22b292f5933573854a7f9b97835c67060d7d910e188",
                "stated",
            ],
        ],
        "project": "sn127",
        "source": "sn127",
        "version_new": "51dc9fa997e4f6dc5622629e76aea03316859384",
        "version_old": "851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a",
    },
]


class RangeDownloader:
    """Polite single-request downloader recording exact Range headers and falling back to HTTPS_PROXY on TUN DNS."""

    def __init__(self, pause_s: float):
        self.pause_s = pause_s
        self.last_at = 0.0
        self.ranges: list[dict] = []

    def __call__(
        self,
        address: str,
        path: Path,
        size: int,
        deadline: float,
        p: dict[str, int],
        sha256: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> Reply:
        req_headers = dict(headers or {})
        reply: Reply | None = None
        for attempt in range(3):
            wait = self.last_at + self.pause_s - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                reply = self._fetch_once(address, path, size, deadline, p, sha256, req_headers)
                break
            except Refused as refused:
                transient = refused.code == "F_UNREACHABLE" and "status 4" not in str(refused)
                if attempt < 2 and transient and time.monotonic() + 2.0 < deadline:
                    continue
                raise
            finally:
                self.last_at = time.monotonic()
        assert reply is not None
        self.ranges.append(
            {"bytes": reply.size, "range": req_headers.get("Range"), "sha256": reply.sha256, "url": address}
        )
        return reply

    def _fetch_once(
        self,
        address: str,
        path: Path,
        size: int,
        deadline: float,
        p: dict[str, int],
        sha256: str | None,
        headers: dict[str, str],
    ) -> Reply:
        try:
            return download(address, path, size, deadline, p, sha256, headers)
        except Refused as refused:
            proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
            if refused.code == "F_ADDRESS" and proxy and "198.18." in str(refused):
                return self._via_proxy(address, path, size, deadline, sha256, headers)
            raise

    @staticmethod
    def _via_proxy(
        address: str,
        path: Path,
        size: int,
        deadline: float,
        sha256: str | None,
        headers: dict[str, str],
    ) -> Reply:
        part = path.with_name(f".{path.name}")
        total, found = 0, hashlib.sha256()
        wanted_status = 206 if any(k.lower() == "range" for k in headers) else 200
        request = urllib.request.Request(address, headers={"User-Agent": "nomon-range-check/1.0", **headers})
        timeout = max(1.0, deadline - time.monotonic())
        try:
            with urllib.request.urlopen(request, timeout=timeout) as resp, part.open("wb") as handle:
                if resp.status != wanted_status:
                    raise Refused("F_UNREACHABLE", f"status {resp.status} != {wanted_status}")
                if resp.headers.get("Content-Encoding"):
                    raise Refused("F_ADDRESS", "unexpected Content-Encoding")
                while piece := resp.read(CHUNK):
                    if time.monotonic() > deadline:
                        raise Refused("F_UNREACHABLE", "deadline exceeded")
                    total += len(piece)
                    if total > size:
                        raise Refused("F_SIZE", f"more than {size} bytes")
                    found.update(piece)
                    handle.write(piece)
                if total != size:
                    raise Refused("F_UNREACHABLE", f"incomplete read {total} of {size}")
                if sha256 not in (None, found.hexdigest()):
                    raise Refused("F_HASH", found.hexdigest())
                handle.flush()
                os.fsync(handle.fileno())
            part.replace(path)
            return Reply(
                resp.url, resp.headers.get("ETag"), resp.headers.get("Last-Modified"), total, found.hexdigest()
            )
        except Refused:
            raise
        except (OSError, http.client.HTTPException, urllib.error.URLError) as err:
            raise Refused("F_UNREACHABLE", repr(err)[:200]) from err
        finally:
            part.unlink(missing_ok=True)


def _machine_tag() -> str:
    sys_name = platform.system().lower()
    arch = platform.machine().lower()
    if arch == "amd64":
        arch = "x86_64"
    return f"{sys_name}-{arch}"


def run_one(candidate: dict, work: Path, p: dict[str, int]) -> dict:
    source = candidate["source"]
    adapter = import_module(f"nomon.sources.{source}")
    pause_s = terms_of(source)["ask"]["pause_ms"] / 1000.0
    getter = RangeDownloader(pause_s)
    with TemporaryDirectory(dir=work) as scratch:
        slot = Path(scratch)
        fetched = adapter.fetch(candidate | {"block_hash": SELECTION_HASH}, slot / "pkg", p=p, get=getter)
        verified = adapter.verify(fetched)
        old_tree = adapter.normalise(fetched["old"], slot / "old.tree", limit=p["max_task_bytes"], p=p)
        new_tree = adapter.normalise(fetched["new"], slot / "new.tree", limit=p["max_task_bytes"], p=p)
        return {
            "dtype": verified["dtype"],
            "licence": candidate["licence"],
            "name": candidate["name"],
            "new_files": verified["new_files"],
            "new_sample_sha256": fetched["sample"]["new_sha256"],
            "new_tree_bytes": new_tree["bytes"],
            "new_tree_sha256": new_tree["sha256"],
            "old_files": verified["old_files"],
            "old_sample_sha256": fetched["sample"]["old_sha256"],
            "old_tree_bytes": old_tree["bytes"],
            "old_tree_sha256": old_tree["sha256"],
            "project": candidate["project"],
            "ranges": getter.ranges,
            "sample_bytes": fetched["sample"]["bytes"],
            "sample_offset": verified["sample_offset"],
            "slices": fetched["sample"]["slices"],
            "source": source,
            "stream_bytes": fetched["sample"]["length"],
            "version_new": candidate["version_new"],
            "version_old": candidate["version_old"],
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    p = load("mainnet")
    args.work.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(parents=True, exist_ok=True)
    tag = _machine_tag()
    results = [run_one(pair, args.work, p) for pair in PAIRS]
    doc = {
        "machine": tag,
        "python": platform.python_version(),
        "results": results,
        "selection_block": SELECTION_BLOCK,
        "selection_hash": SELECTION_HASH,
    }
    target = args.out / f"samples.{tag}.json"
    target.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    for item in results:
        print(
            item["source"],
            item["name"],
            item["dtype"],
            f"offset={item['sample_offset']}",
            f"old_tree={item['old_tree_sha256']}",
            f"new_tree={item['new_tree_sha256']}",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
