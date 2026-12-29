"""The database of each version of the schema, as the engine of its time left it in the middle of a round (STO-02).

    uv run python -m tests.old_database    writes tests/recorded/databases/<version>.json for the version of this checkout

Write the file before a validator runs that version, and never again: later code cannot. tests/test_migrations.py opens
each file with the engine of today, finishes the round, and compares with an engine that ran all of it. Both use the
miners, tasks and chain that this module and tests/test_round.py invent, so those have to stay as they are.
"""

import base64
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

from nomon import store
from spec.entries import cutoff_block, drand_round_at
from spec.formats import tree, write_text
from spec.params import load
from tests import test_round as rounds

FOLDER = Path(__file__).parent / "recorded/databases"
PLACE = "@folder@"  # stands for the folder of the engine in the recorded rows
STOP = 4  # the round in which the program is replaced
P = load("localnet") | {"tasks_per_round": 6, "screen_tasks": 2}
FIRST = 2000
SEALED = P["sealed_rounds"]
# Who sealed what, its cost in percent of the start line, the cutoff, and the rounds until it opens.
MINERS = ((rounds.MINER1_KP, b"better", 50, 0, SEALED), (rounds.MINER2_KP, b"close", 90, 0, SEALED))


class Stopped(Exception):
    """The program ends here."""


def _trees(row: dict, _: str) -> tuple[bytes, bytes]:
    """The files of a task as they were invented when the databases were recorded: the same in every draw."""
    old, new = (
        tree({"bin": f"{side}:{row['project']}:{row[f'version_{side}']}".encode() * 4}) for side in ("old", "new")
    )
    return old, new


def engine(folder: Path, patch, stop_after: int | None = None, miners=MINERS):
    """An engine, its chain, on which the miners have sealed their entries, and a list of its runs: codec, task, rules.
    After so many runs in round STOP the runner ends the program."""
    patch.setattr(rounds, "_fake_trees", _trees)
    chain = rounds.RecordedChain(rounds._network(FIRST), start_block=FIRST)
    names = [kp.ss58_address for kp, *_ in miners]
    chain.default_hotkeys = [rounds.OWNER, rounds.VAL1_KP.ss58_address, *names]
    chain.owners_map = {name: name for name in names}
    sources, scales, reviewed = {}, {}, []
    for place, (kp, tag, percent, cutoff, sealed) in enumerate(miners):
        block = cutoff_block(cutoff, FIRST, P)
        opens = drand_round_at(chain._time(block + sealed * P["round_blocks"] + 60))
        bundle, url = folder / tag.decode(), f"https://{tag.decode()}.example.org/b"
        manifest, doc = rounds._make_miner_bundle(bundle, kp.ss58_address, "n", tag)
        text = write_text("r", "n", manifest, kp.ss58_address, url)
        chain.set_commitment(block - 4 + place, kp.ss58_address, rounds._seal_and_open(chain, text, opens, patch))
        sources[url], scales[doc["files"]["pack.wasm"]["sha256"]] = bundle, percent
        reviewed.append(manifest)
    run, ran = rounds._fake_job_runner(scales), []

    def runner(*args, **more):
        if stop_after is not None and chain.finalized >= cutoff_block(STOP + 1, FIRST, P):
            if ran.count("stop") == stop_after:
                raise Stopped
            ran.append("stop")
        ran.append((args[1]["pack.wasm"].sha256, args[3].sha256, args[5]))
        return run(*args, **more)

    made, db, _ = rounds._build_engine(
        folder, chain, cands_fn=lambda cutoff, *_: rounds._make_candidates(cutoff, 6), job_runner=runner
    )
    rounds._use_rules(made, P)
    made.cfg.reviewed.update(reviewed)
    made.fetch_queue = rounds.FakeFetchQueue(made.cfg.private_bundles, sources)
    made.codec_checker = rounds._fake_codec_checker()
    return made, db, chain, ran


def play(made, chain, numbers) -> None:
    for number in numbers:
        assert rounds._drive_round(made, chain, number, P)[-1] == "published"


def stopped(folder: Path, patch):
    """The engine after the program ended in the middle of round STOP, with some of its jobs done."""
    made, db, chain, ran = engine(folder, patch, stop_after=5)
    play(made, chain, range(STOP))
    try:
        play(made, chain, [STOP])
    except Stopped:
        ran.append("stop")
        return made, db, chain, ran
    raise AssertionError("the round ended before the program did")


def record(folder: Path, patch) -> dict:
    made, db, _, _ = stopped(folder, patch)
    blobs = {path.name: base64.b64encode(path.read_bytes()).decode() for path in sorted(made.store.blobs.iterdir())}
    return {"blobs": blobs, "sql": [line.replace(str(folder), PLACE) for line in db.db.iterdump()]}


def restore(version: int, folder: Path, path: Path) -> None:
    """Write the old database to `path` with its blobs beside it, for an engine that works in `folder`."""
    old = json.loads((FOLDER / f"{version}.json").read_bytes())
    (path.parent / "blobs").mkdir(parents=True)
    for name, data in old["blobs"].items():
        (path.parent / "blobs" / name).write_bytes(base64.b64decode(data))
    db = sqlite3.connect(path)
    db.executescript("\n".join(old["sql"]).replace(PLACE, str(folder)))
    db.execute(f"PRAGMA user_version = {version}")
    db.close()


if __name__ == "__main__":
    import pytest

    target = FOLDER / f"{store.SCHEMA_VERSION}.json"
    if target.exists():
        sys.exit(f"{target} is recorded already")
    with pytest.MonkeyPatch.context() as patch, tempfile.TemporaryDirectory() as work:
        target.write_text(json.dumps(record(Path(work), patch), indent=0, sort_keys=True) + "\n")
    print(target)
