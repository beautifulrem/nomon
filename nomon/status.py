"""Validator status view and single-query round reconstruction (OBS-01; docs/engine.md, section 5).

Reads the engine database read-only and reports current round state, reason, next deadline, weight age, submission
states, and archive-check notices for people and as `--json`.
"""

import json
import time
from pathlib import Path
from typing import Any

from spec.entries import cutoff_block

from .store import ENDED, Store
from .versions import OldRelease, seasons_left


def _next_deadline(
    row: dict[str, Any] | None, network: dict[str, Any], p: dict[str, int], head_block: int | None
) -> dict[str, Any] | None:
    if row is None or row["cutoff_block"] is None:
        return None
    cut = int(row["cutoff_block"])
    state = row["state"]
    targets = {
        "open": ("cutoff", cut),
        "collecting": ("list_deadline", cut + p["list_deadline_block"]),
        "listed": ("selection", cut + p["round_blocks"]),
        "selected": ("start", cut + p["start_block"]),
        "running": ("publish", cut + p["publish_block"]),
        "compared": ("plan", cut + p["plan_block"]),
        "scored": ("publish", cut + p["publish_block"]),
        "published": ("next_cutoff", cutoff_block(int(row["number"]) + 1, network["first_cutoff"], p)),
        "weighed": ("next_cutoff", cutoff_block(int(row["number"]) + 1, network["first_cutoff"], p)),
        "void": ("next_cutoff", cutoff_block(int(row["number"]) + 1, network["first_cutoff"], p)),
        "missed": ("publish", cut + p["publish_block"]),
    }
    name, block = targets.get(state, ("next_cutoff", cutoff_block(int(row["number"]) + 1, network["first_cutoff"], p)))
    left = None if head_block is None else block - head_block
    return {"block": block, "blocks_left": left, "name": name}


def _release(latest: dict[str, Any] | None, network: dict[str, Any], p: dict[str, int]) -> str:
    """`supported`, `one season left`, `last season`, or `ended` when the next round cannot begin with this release."""
    try:
        left = seasons_left(network, 0 if latest is None else latest["number"] + 1, p)
    except OldRelease:
        return "ended"
    return {0: "last season", 1: "one season left"}.get(left, "supported")


def _weights_age(store: Store, network: dict, now: int, head_block: int | None) -> dict:
    # Read the confirmation captured in the transition, even after a file is archived or replaced.
    last = store.db.execute(
        "SELECT round, detail FROM event WHERE process='publisher' AND code='round_weighed' "
        "ORDER BY round DESC, id DESC LIMIT 1"
    ).fetchone()
    if last is None:
        return dict.fromkeys(("age_blocks", "age_seconds", "last_block", "last_round"))
    detail = json.loads(last["detail"])
    last_block = min(row["block"] for row in detail["readings"])
    age_blocks = None if head_block is None else max(0, head_block - last_block)
    age_seconds = (
        max(0, now - detail["confirmed_at"]) if age_blocks is None else int(age_blocks * network["block_seconds"])
    )
    return {
        "age_blocks": age_blocks,
        "age_seconds": age_seconds,
        "last_block": last_block,
        "last_round": last["round"],
    }


def _submissions(store: Store, latest: dict[str, Any] | None) -> list[dict[str, Any]]:
    live_states: dict[str, tuple[str, str | None]] = {}
    if latest is not None and latest["state_blob"]:
        manifest = json.loads(store.get_blob(latest["state_blob"]).decode())
        if "state" in manifest:
            st = json.loads(store.get_blob(manifest["state"]).decode())
            for dom in st.get("domains", {}).values():
                for e in dom.get("entries", ()):
                    live_states[e["entry"]] = (e["state"], e.get("reason"))
    out = []
    for c in store.all_commitments():
        entry_id = f"{c['hotkey']}:{c['block']}"
        st_name, reason = live_states.get(entry_id, (c["state"], c["reason"]))
        out.append(
            {
                "cutoff_round": c["cutoff_round"],
                "domains": c["domains"],
                "entry": entry_id,
                "hotkey": c["hotkey"],
                "reason": reason,
                "state": st_name,
            }
        )
    return out


def _unconfirmed(store: Store, latest: dict[str, Any] | None) -> list[str]:
    """What this validator could not confirm in the newest two rounds, once each."""
    said: dict[str, None] = {}
    for number in range(max(0, latest["number"] - 1), latest["number"] + 1) if latest else ():
        for event in store.reconstruct_round(number)["events"]:
            detail = event["detail"]
            if event["code"] == "unconfirmed":
                said[f"{detail['entry']}: {detail['code']} only by the word of the list maker"] = None
            elif event["code"] == "unclear_results":
                said[f"{detail['validator']}: two result texts in round {number}, counted as late"] = None
            elif event["code"] == "round_differs":
                said[f"{detail['validator']}: round {number} has other {', '.join(detail['differs'])}"] = None
    return list(said)


def read_status(
    db_path: Path,
    network: dict[str, Any],
    p: dict[str, int],
    *,
    now: int | None = None,
    head_block: int | None = None,
) -> dict[str, Any]:
    """Read validator status from `db_path` without writing."""
    moment = int(time.time()) if now is None else now
    with Store(db_path, read_only=True) as store:
        rounds = store.rounds_all()
        # The one that is worked on, or the newest that is over. The next one is open from the draw of this one.
        begun = [r for r in rounds if r["state"] != "open"] or rounds
        latest = next((r for r in begun if r["state"] not in ENDED), begun[-1] if begun else None)
        unverified = [r["number"] for r in rounds if not r["archive_checked"]]
        return {
            "archive_warning": bool(unverified),
            "archive_unchecked_rounds": unverified,
            "next_deadline": _next_deadline(latest, network, p, head_block),
            "release": _release(latest, network, p),
            "reason": None if latest is None else latest["reason"],
            "round": None if latest is None else latest["number"],
            "state": "idle" if latest is None else latest["state"],
            "submissions": _submissions(store, latest),
            "unconfirmed": _unconfirmed(store, latest),
            "weights": _weights_age(store, network, moment, head_block),
        }


def query_round(db_path: Path, round_: int) -> dict[str, Any]:
    """Reconstruct a full round timeline across all processes from one read-only query (OBS-01)."""
    with Store(db_path, read_only=True) as store:
        return store.reconstruct_round(round_)


def format_status(info: dict[str, Any]) -> str:
    """Plain-text status summary for operators."""
    lines = [f"round         {info['round'] if info['round'] is not None else 'none'}"]
    state_line = f"state         {info['state']}"
    if info["reason"]:
        state_line += f" ({info['reason']})"
    lines.append(state_line)
    dl = info["next_deadline"]
    if dl is not None:
        rem = f" ({dl['blocks_left']} blocks left)" if dl["blocks_left"] is not None else ""
        lines.append(f"next deadline {dl['name']} at block {dl['block']}{rem}")
    w = info["weights"]
    if w["last_round"] is None:
        lines.append("weights age   unknown (no confirmed weights yet)")
    else:
        blk_part = f", {w['age_blocks']} blocks" if w["age_blocks"] is not None else ""
        lines.append(
            f"weights age   {w['age_seconds']} s{blk_part} "
            f"(round {w['last_round']}, older confirmation at block {w['last_block']})"
        )
    if info["release"] != "supported":
        lines.append(f"release       {info['release']}: install a newer one, or this validator stops setting weights")
    if info["archive_warning"]:
        lines.append(
            f"archive       rounds {info['archive_unchecked_rounds']} checked by hash chain only (no archive node)"
        )
    lines += [f"look at       {said}" for said in info["unconfirmed"]]
    if info["submissions"]:
        lines.append(f"submissions   {len(info['submissions'])}")
        for sub in info["submissions"]:
            why = f" ({sub['reason']})" if sub["reason"] else ""
            lines.append(f"  {sub['entry']}  {sub['state']}{why}")
    return "\n".join(lines)
