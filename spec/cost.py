"""Cost of one task and its line in results.json.

A codec pays for the bytes of its patch, any framing around it, and its stated share of the
compressed unpacker, rounded up (docs/engine.md, section 6). A decoded output whose SHA-256 is
not that of the new tree is `X_HASH`. Every failed job clears its numbers, gives a challenger
minus `cap_ppm` on that task, and ends the entry or the holder's record in `spec/records.py`
(docs/decisions.md, D25). Domains never add raw bytes: each task is compared only against its
rival on that task.
"""

from .codes import CODES
from .formats import RESULT_NUMBERS, fits
from .params import PPM
from .records import saving

RUNNER_CODES = {"ok", *(c for c in CODES if c.startswith(("X_", "I_")))}


def unpacker_share(unpacker_bytes: int, p: dict[str, int]) -> int:
    """Bytes of the compressed unpacker charged to every task (`charged_bytes` in bundles.json), rounded up."""
    share_ppm = p["unpacker_share_ppm"]
    if type(unpacker_bytes) is not int or type(share_ppm) is not int:
        raise ValueError("unpacker bytes and share must be integers")
    if unpacker_bytes < 0 or share_ppm < 0:
        raise ValueError("unpacker bytes and share must not be negative")
    return -(-unpacker_bytes * share_ppm // PPM)


def charged_cost(patch_bytes: int, charged_bytes: int, framing_bytes: int = 0) -> int:
    """Total cost in bytes of one decoded task when `charged_bytes` is already known."""
    if any(type(v) is not int for v in (patch_bytes, charged_bytes, framing_bytes)):
        raise ValueError("byte counts must be integers")
    if min(patch_bytes, charged_bytes, framing_bytes) < 0:
        raise ValueError("byte counts must not be negative")
    total = patch_bytes + framing_bytes + charged_bytes
    if total <= 0:
        raise ValueError("cost must be positive")
    return total


def cost(patch_bytes: int, unpacker_bytes: int, p: dict[str, int], framing_bytes: int = 0) -> int:
    """Total cost in bytes of one decoded task from patch bytes, framing and compressed unpacker size."""
    return charged_cost(patch_bytes, unpacker_share(unpacker_bytes, p), framing_bytes)


def _verdict(pack: dict, unpack: dict | None, expected_sha256: str) -> str:
    if pack["code"] not in RUNNER_CODES:
        raise ValueError(f"unknown pack runner code {pack['code']!r}")
    if pack["code"] != "ok":
        return pack["code"]
    if unpack is None:
        raise ValueError("unpack report is missing after ok pack")
    if unpack["code"] not in RUNNER_CODES:
        raise ValueError(f"unknown unpack runner code {unpack['code']!r}")
    if unpack["code"] != "ok":
        return unpack["code"]
    if unpack["output"] is None or pack["output"] is None or pack["fuel"] is None or unpack["fuel"] is None:
        raise ValueError("ok report lacks output or fuel")
    if not (fits("hash", pack["output"]["sha256"]) and fits("hash", unpack["output"]["sha256"])):
        raise ValueError("runner output sha256 is not a valid digest")
    return "X_HASH" if unpack["output"]["sha256"] != expected_sha256 else "ok"


def result_row(
    job: dict,
    expected_sha256: str,
    charged_bytes: int,
    pack: dict,
    unpack: dict | None,
    p: dict[str, int],
    rival_cost: int | None = None,
    framing_bytes: int = 0,
) -> dict:
    """One row of `results.json` from a job of `spec.records.needed` and the runner's `pack` and `unpack` reports."""
    if not fits("hash", expected_sha256):
        raise ValueError("expected_sha256 must be a lower-case SHA-256 hex digest")
    if rival_cost is not None and (type(rival_cost) is not int or rival_cost <= 0):
        raise ValueError("rival_cost must be a positive integer")
    code = _verdict(pack, unpack, expected_sha256)

    if code == "ok" and unpack is not None:
        patch_bytes = pack["output"]["size"]
        task_cost: int | None = charged_cost(patch_bytes, charged_bytes, framing_bytes)
        numbers = {
            "cost": task_cost,
            "fuel_pack": pack["fuel"],
            "fuel_unpack": unpack["fuel"],
            "output_sha256": unpack["output"]["sha256"],
            "patch_bytes": patch_bytes,
            "patch_sha256": pack["output"]["sha256"],
        }
    else:
        task_cost = None
        numbers = dict.fromkeys(RESULT_NUMBERS)

    saving_ppm = saving(task_cost, rival_cost, p["cap_ppm"]) if job["role"] == "challenger" else None
    head = {k: job[k] for k in ("domain", "entry", "index", "role", "round")}
    return head | numbers | {"code": code, "saving_ppm": saving_ppm, "v": 1}
