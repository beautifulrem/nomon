"""What a validator says about itself (OBS-02): `python -m nomon.metrics testnet ENGINE.DB NOMON.PROM`, once a minute.

It writes a text file that Prometheus reads through its node exporter; deploy/monitoring/ has the alert rules, the
dashboard and an example set-up. The chain is asked again and not the engine's memory of it, because an engine that
stands still remembers that all is well. What cannot be seen is left out or infinite, and never a good number.
"""

import re
import shutil
import sqlite3
import sys
import time
import tomllib
from collections.abc import Callable, Iterator
from pathlib import Path
from platform import release
from typing import Any

from spec.codes import CODES
from spec.entries import cutoff_block
from spec.params import load

from .chain import connect
from .monitor import ROOT, chain_view

METRICS = {
    "nomon_metrics_time_seconds": "When this file was written. An old one says that nobody looks",
    "nomon_chain_head_age_seconds": "Age of the newest final block that an endpoint shows",
    "nomon_endpoints_ok": "Endpoints of networks.toml that answer and move on",
    "nomon_endpoints_agree": "1 if they tell the same at one final block, 0 if not",
    "nomon_weight_age_blocks": "Blocks since the validator set weights, for each mechanism",
    "nomon_round_number": "The newest round that the engine knows",
    "nomon_round_open_age_blocks": "Blocks since the cutoff of the oldest round that is not finished or not even opened",
    "nomon_rounds": "Rounds in each state",
    "nomon_round_lost_host": "Number of the newest lost round, if this host ended its draw. Status none: no answer at all",
    "nomon_jobs_total": "Runs of miner code by result. I_: our machine failed. X_: the sandbox stopped the code",
    "nomon_not_understood_total": "Places in our code that stumbled over a source in a round: once or twice, often, always",
    "nomon_disk_free_ratio": "Free part of the disk that holds the engine's database",
    "nomon_kernel_current": "1 if the newest installed kernel runs, 0 if a restart is due",
}
STUMBLES = ("strange", "not_understood", "nothing_understood")  # events of `RoundEngine._note_stumbles`
FINISHED = ("published", "weighed", "missed", "void")
MODULES = Path("/lib/modules")
# The last try of the draw of the newest lost round. A draw that came through is no reason for the loss.
LOST = """
SELECT round, json_extract(detail, '$.why') FROM event AS try
WHERE round = (SELECT MAX(number) FROM round WHERE state IN ('void', 'missed'))
  AND process = 'engine' AND code = 'F_UNREACHABLE' AND json_extract(detail, '$.state') = 'listed'
  AND NOT EXISTS (SELECT 1 FROM event WHERE round = try.round AND code IN ('tasks_selected', 'tasks_verified'))
ORDER BY id DESC LIMIT 1
"""

Row = tuple[str, dict[str, Any], Any]


def _chain(network: dict, connect: Callable[[str], Any], clock: Callable[[], float]) -> tuple[list[Row], int | None]:
    """What the chain says of us, and the final block at which it said so."""
    seen = chain_view(network, connect, clock)
    good = [end for end in seen["endpoints"] if end["state"] == "ok"]
    ages = [end["age_seconds"] for end in seen["endpoints"] if end["age_seconds"] is not None]
    rows: list[Row] = [
        ("nomon_chain_head_age_seconds", {}, min(ages, default="+Inf")),
        ("nomon_endpoints_ok", {}, len(good)),
    ]
    if seen["chain"] != "unseen":
        rows.append(("nomon_endpoints_agree", {}, int(seen["chain"] == "ok")))
    for validator in seen["validators"]:
        # Without a UID it has no weights at all, and a series that is missing would raise nothing.
        for weights in validator["weights"] or [{"mechanism": 0, "age": None}]:
            labels = {"hotkey": validator["hotkey"], "mechanism": weights["mechanism"]}
            age = "+Inf" if weights["age"] is None else weights["age"]
            rows.append(("nomon_weight_age_blocks", labels, age))
    return rows, seen["block"]


def _engine(path: Path, block: int | None, network: dict, p: dict[str, int]) -> Iterator[Row]:
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, autocommit=True)
    try:
        # Without any round the newest is the one before the first, and round 0 is the next to be opened.
        ((newest,),) = db.execute("SELECT COALESCE(MAX(number), -1) FROM round").fetchall()
        if newest >= 0:
            yield "nomon_round_number", {}, newest
        if block is not None:
            marks = ", ".join("?" * len(FINISHED))
            query = f"SELECT MIN(cutoff_block) FROM round WHERE state NOT IN ({marks}) AND cutoff_block <= ?"
            ((oldest,),) = db.execute(query, (*FINISHED, block)).fetchall()
            if oldest is None:  # all are finished, so the next one is open or missing from its cutoff on
                oldest = cutoff_block(newest + 1, network["first_cutoff"], p)
            yield "nomon_round_open_age_blocks", {}, max(0, block - oldest)
        # A series that begins with its first fault shows no rise, so those that alerts look at begin with 0.
        rounds = dict.fromkeys(FINISHED, 0) | dict(db.execute("SELECT state, COUNT(*) FROM round GROUP BY state"))
        yield from (("nomon_rounds", {"state": state}, count) for state, count in rounds.items())
        for number, why in db.execute(LOST):
            if host := re.match(r"F_UNREACHABLE: ([\w.-]+): ", why):
                status = re.search(r"status (\d+)", why)
                yield "nomon_round_lost_host", {"host": host[1], "status": status[1] if status else "none"}, number
        jobs = dict.fromkeys((code for code in CODES if code.startswith(("I_", "X_"))), 0)
        jobs |= dict(db.execute("SELECT code, COUNT(*) FROM event WHERE process = 'runner' GROUP BY code"))
        yield from (("nomon_jobs_total", {"code": code}, count) for code, count in jobs.items())
        odd = dict.fromkeys(STUMBLES, 0)
        odd |= dict(db.execute("SELECT code, COUNT(*) FROM event WHERE process = 'sources' GROUP BY code"))
        yield from (("nomon_not_understood_total", {"code": code}, count) for code, count in odd.items())
    finally:
        db.close()


def kernel(modules: Path, running: str) -> int | None:
    """Whether the newest installed kernel runs. None in a container, which has no list of them."""
    installed = [entry.name for entry in modules.iterdir()] if modules.is_dir() else []
    return (
        int(running == max(installed, key=lambda name: [int(part) for part in re.findall(r"\d+", name)]))
        if installed
        else None
    )


def run(
    network: dict, p: dict[str, int], db: Path, out: Path, connect=connect, clock: Callable[[], float] = time.time
) -> None:
    rows, block = _chain(network, connect, clock)
    rows += _engine(db, block, network, p)
    disk = shutil.disk_usage(db.parent)
    rows.append(("nomon_disk_free_ratio", {}, round(disk.free / disk.total, 4)))
    if (current := kernel(MODULES, release())) is not None:
        rows.append(("nomon_kernel_current", {}, current))
    rows.append(("nomon_metrics_time_seconds", {}, int(clock())))
    lines = []
    for name, what in METRICS.items():
        lines += [f"# HELP {name} {what}", f"# TYPE {name} {'counter' if name.endswith('_total') else 'gauge'}"]
        for _, labels, value in (row for row in rows if row[0] == name):
            inside = ",".join(f'{key}="{text}"' for key, text in labels.items())
            lines.append(f"{name}{f'{{{inside}}}' if inside else ''} {value}")
    part = out.with_name(out.name + ".part")  # the node exporter must never read half a file
    part.write_text("".join(f"{line}\n" for line in lines))
    part.replace(out)


if __name__ == "__main__":
    which, database, target = sys.argv[1:]
    run(tomllib.loads((ROOT / "networks.toml").read_text())[which], load(which), Path(database), Path(target))
