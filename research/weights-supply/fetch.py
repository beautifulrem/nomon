"""Fetch every model of a term of AI weights as a draw would, for three seeds and up to four places per sample.

    uv run --locked python -m research.weights-supply.fetch RECORDER OPEN CLOSE KEPT >> research/weights-supply/outcomes.jsonl

RECORDER holds the day folders of the recorder. OPEN and CLOSE are UTC times: the first cutoff of the term and the close
of the lists in its last round. KEPT is a folder for the fetched ranges, so that a second run asks only for what is missing.
The output names no project: they are numbered within the term.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
from itertools import repeat
from pathlib import Path

from nomon.fetch import Reply
from nomon.sources import tasks
from nomon.sources.weights import FILES
from spec.codes import Refused
from spec.params import load
from spec.tasks import DAY, SOURCES, order

P = load("testnet")
SEEDS, PLACES, SIDE_BY_SIDE, TRIES = (1, 2, 3), 4, 8, 3
model = threading.local()  # what this thread has asked for the model in hand


def get(kept, url, path, size, deadline, p, sha256_expected=None, headers=None):
    """nomon.fetch with curl, which uses the name server of the machine, and with a copy of each answer in `kept`."""
    key = sha256(json.dumps([url, headers]).encode()).hexdigest()
    model.asked.add(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not (kept / key).exists() or url in FILES["canaries"]:  # an old canary says nothing about the host now
        part, left = kept / f"{key}.{threading.get_ident()}", max(1, deadline - time.monotonic())
        more = [word for name, value in (headers or {}).items() for word in ("-H", f"{name}: {value}")]
        curl = ["curl", "-sSL", "--proto", "=https", "--proto-redir", "=https", "-m", f"{left:.0f}", *more]
        done = subprocess.run(
            [*curl, "-o", part, "-w", "%{http_code}", url], capture_output=True, text=True, check=False
        )
        got = part.stat().st_size if part.exists() else 0
        bad = done.stdout not in ("200", "206") or done.returncode or (headers and got < size)
        if bad or got > size:
            part.unlink(missing_ok=True)
            status = "no answer" if done.stdout == "000" else f"status {done.stdout}, None"
            raise Refused("F_UNREACHABLE" if bad else "F_SIZE", f"{status}, curl {done.returncode}")
        part.replace(kept / key)
    shutil.copyfile(kept / key, path)
    return Reply(url, None, None, path.stat().st_size, "")


def outcome(row, kept, block_hash):
    for left in reversed(range(TRIES)):
        with tempfile.TemporaryDirectory() as work:
            try:
                tasks._prepare_candidate(
                    row, Path(work) / "s", P, lambda *a, **k: get(kept, *a, **k), False, block_hash=block_hash
                )
                return "ok"
            except Refused as refused:
                if refused.code != "F_UNREACHABLE" or not left:
                    return refused.code
        time.sleep(60)


def places(row, seed, kept):
    """The code at each place, up to the first that is not T_SAME, and the requests that each place added."""
    model.asked, codes, requests = set(), [], []
    while len(codes) < PLACES and codes[-1:] in ([], ["T_SAME"]):
        before = len(model.asked)
        other = sha256(f"{seed} {len(codes)}".encode()).hexdigest()
        codes.append(outcome(row, kept, other if codes else f"{seed:064x}"))
        requests.append(len(model.asked) - before)
    return codes, requests


def main(recorder, opens, closes, kept):
    cut, close = (int(datetime.fromisoformat(t).timestamp()) for t in (opens, closes))
    Path(kept).mkdir(parents=True, exist_ok=True)
    days = [d for d in sorted(Path(recorder).iterdir()) if d.name <= closes[:10]]
    accepted = {"sn127": tasks.read_subnet_lists(days, "sn127", cutoff_time=cut, close_time=close)}
    recorded = tasks.read_recorded(days, SOURCES["weights"])
    found = tasks.candidates_of(recorded, cut, close_time=close, accepted_models=accepted, p=P)
    number = {name: i for i, name in enumerate(sorted({row["project"] for row in found}))}
    for seed in SEEDS:
        rows = order(found, f"{seed:064x}")["weights"]
        with ThreadPoolExecutor(SIDE_BY_SIDE) as pool:
            for row, (codes, requests) in zip(
                rows, pool.map(places, rows, repeat(seed), repeat(Path(kept))), strict=True
            ):
                young = cut - row["project_since"] < P["young_project_days"] * DAY
                line = {"term": f"{opens}/{closes}", "seed": seed, "project": number[row["project"]], "young": young}
                print(json.dumps(line | {"places": codes, "requests": requests}), flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:])
