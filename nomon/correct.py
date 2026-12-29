"""Rounds that we published wrongly, worked out again on a second line (INC-08, docs/mine/rules.md).

`corrections` in networks.toml names each case: the first wrong round, the one that builds on the second line, and the
entries that were refused or judged wrongly. Only their jobs run again. Without entries the first round becomes void.
The old folders stay, and so does everything that was paid.
"""

import argparse
import json
import sys
import tempfile
from contextlib import nullcontext
from operator import itemgetter
from pathlib import Path
from typing import Any

from spec.codes import Refused
from spec.formats import ORDER, digest, dump, encode

from .engine import _build, reviewed
from .fetch import bundle as fetch_bundle
from .jail import JailRefused
from .job import CannotStart
from .round import JOB_KEY, RoundEngine
from .store import Store, alone
from .versions import corrections

KEPT = ("at_plan", "candidates", "chain", "holders", "owners", "tasks", "texts")  # what our mistake did not touch
SHOWN = ("bundles", "results", "evidence", "records", "weights")
OVER = ("missed", "published", "void", "weighed")
TABLES = ("commitment", "bundle", "task", "job", "evidence", "record", "season", "round", "plan", "event")


def correct(engine: RoundEngine, fix: dict, *, trial: bool = False) -> dict[int, dict[str, list[tuple[str, dict]]]]:
    """Work out the rounds of `fix` again in the database of `engine`. They wait there for their signature, and the
    engine publishes them. Returns the rows that differ, by round and file, each with `-` or `+`. A `trial` may come
    early: it takes the rounds that are over by then."""
    store, first, after = engine.store, fix["round"], fix["from_round"]
    wrong = {row["number"]: row for row in store.rounds_all() if first <= row["number"] < after}
    if trial:
        wrong = {number: row for number, row in wrong.items() if row["state"] in OVER}
    else:
        _refuse_too_early_or_late(engine, fix, wrong)
    old = {number: _docs(engine, number) for number in wrong}
    _forget(store, fix, old)
    entered = _admit(engine, fix)
    told, listed = {}, []
    for number, row in wrong.items():
        if row["state"] == "missed":
            continue
        docs, judged = old[number], {}
        void = row["reason"] if row["state"] == "void" else None
        if number == first and not fix["entries"]:
            void = "I_LIST"
        _begin_again(engine, row, docs, void)
        if void:
            listed = docs.get("bundles", listed)
        else:
            listed = _list_again(engine, number, [*listed, *docs["bundles"]], entered)
            judged = _judge_again(engine, row, docs, fix["entries"]) | {"bundles": listed}
        told[number] = _differences(docs, judged)
    return told


def _begin_again(engine: RoundEngine, row: dict, docs: dict, void: str | None) -> None:
    """Take the round back to the point where its tasks stood. A void one only waits for its signature."""
    store, number = engine.store, row["number"]
    replaced = [*docs.get("corrects", []), row["round_hash"]]
    kept = {name: blob for name, blob in engine._manifest(number).items() if name in KEPT and not void}
    blob = store.put_blob(encode(kept | {"corrects": store.put_blob(encode(replaced))}))
    with store.tx():
        store.save_round(number, "scored", state_blob=blob, round_hash=None, round_dir=None, reason=void)


def _list_again(engine: RoundEngine, number: int, known: list[dict], entered: set[str]) -> list[dict]:
    """The entries that take part on this line. Each keeps its last known row, unless it was refused wrongly."""
    for c in engine.store.all_commitments():
        if c["state"] == "fetched" and f"{c['hotkey']}:{c['block']}" in entered:
            _let_in(engine, number, c)
    rows = {row["entry"]: row for row in known}
    rows |= {row["entry"]: row for row in engine._build_bundles_list(number) if row["entry"] in entered}
    listed = sorted((rows[entry] for entry in engine._listed_entries(number)), key=itemgetter(*ORDER["bundles"]))
    raw = dump("bundles", listed)
    engine._freeze(number, "scored", {"bundles": raw})
    with engine.store.tx():
        engine.store.save_round(number, "scored", bundles_hash=digest("bundles", raw))
    return listed


def _judge_again(engine: RoundEngine, row: dict, docs: dict, entries: list[str]) -> dict:
    number = row["number"]
    kept = {JOB_KEY(line): line for line in docs["results"] if line["entry"] not in entries}
    done = engine._run_jobs(number, {}, kept)
    if done is None:
        raise Refused("F_UNREACHABLE", f"the files of a task of round {number} are missing")
    results, measured = done
    judged = engine._judge(engine._facts(number, results, engine._at_plan(number)["hotkeys"]), row["plan_block"])
    if "measured" in docs:
        rows = {JOB_KEY(line): line for line in [*docs["measured"], *measured]}
        judged["measured"] = [rows[JOB_KEY(line)] for line in results]
    engine._store_judgement(number, row["plan_block"], judged)
    return judged


def _refuse_too_early_or_late(engine: RoundEngine, fix: dict, wrong: dict[int, dict]) -> None:
    first, after = fix["round"], fix["from_round"]
    settled = {"missed", "void", "weighed"}
    for number in reversed(range(first, after)):
        state = wrong[number]["state"] if number in wrong else None
        if state not in settled:
            raise Refused("I_CHAIN", f"round {number} is {state or 'not open'}, so its correction has to wait")
        if state == "weighed":  # The publisher sends the newest plan. Those before it can go out no more.
            settled.add("published")
    if "bundles" in engine._manifest(after):
        raise Refused("I_LIST", f"too late: round {after} has its lists and builds on the old line")
    if engine.cfg.is_list_maker and wrong[first]["round_hash"] != fix["corrects"]:
        raise Refused("F_HASH", f"networks.toml corrects another round {first} than ours")


def _docs(engine: RoundEngine, number: int) -> dict[str, Any]:
    return {name: json.loads(engine.store.get_blob(blob)) for name, blob in engine._manifest(number).items()}


def _forget(store: Store, fix: dict, old: dict[int, dict]) -> None:
    """Take back what the wrong rounds left in the tables. The files of each stay in `old`."""
    first, entries = fix["round"], fix["entries"]
    with store.tx():
        for table in ("evidence", "record", "plan"):
            store.db.execute(f"DELETE FROM {table} WHERE round >= ?", (first,))
        for docs in old.values():
            if "stakes" in docs:
                store.db.execute("DELETE FROM season WHERE number = ?", (docs["stakes"]["season"],))
        for entry in entries:
            store.db.execute("DELETE FROM job WHERE round >= ? AND entry = ?", (first, entry))
        if not entries:
            store.db.execute("DELETE FROM task WHERE round = ?", (first,))


def _admit(engine: RoundEngine, fix: dict) -> set[str]:
    """Let the entries in that we refused wrongly. An entry keeps the block of its seal, so it stands before the same
    codec that its miner entered again."""
    first, after, entered = fix["round"], fix["from_round"], set()
    entries = {f"{c['hotkey']}:{c['block']}": c for c in engine.store.all_commitments()}
    for entry in fix["entries"]:
        c = entries.get(entry)
        if c is None:
            raise Refused("C_MISMATCH", f"no entry {entry}")
        if c["state"] != "refused":
            continue
        claim = None
        if engine._opens(c) <= first and not _refused_before(engine, c, first, entry):
            claim = engine._claim(c, engine.chain.head().number)
        if claim is None:
            raise Refused("C_MISMATCH", f"{entry} was not refused in round {first}, or its claim is not open")
        domains, manifest, base, _ = claim
        p = engine.cfg.rules_by_hash[c["rules"]]
        fetch_bundle(domains, manifest, c["hotkey"], base, engine.cfg.private_bundles, p)
        c.update(domains=domains, manifest=manifest, reason=None)
        _let_in(engine, first, c)
        entered.add(entry)
    for c in engine.store.all_commitments():
        entry = f"{c['hotkey']}:{c['block']}"
        if c["state"] == "refused" and entries[entry]["state"] != "refused" and engine._opens(c) < after:
            raise Refused("B_KNOWN", f"{entry} is the same codec and has run already: this needs a person")
    return entered


def _refused_before(engine: RoundEngine, c: dict, first: int, entry: str) -> bool:
    """Whether a list before round `first` has the entry as refused. After a pause it is judged later than it opens."""
    lists = [_docs(engine, number).get("bundles", []) for number in range(engine._opens(c), first)]
    return any((row["entry"], row["state"]) == (entry, "refused") for rows in lists for row in rows)


def _let_in(engine: RoundEngine, number: int, c: dict) -> None:
    """Judge an entry with the lists of a round. It waits once more if a pause held it up then."""
    engine._admit_fetched(number, c)
    if c["state"] == "refused" or c["manifest"] not in engine.cfg.reviewed:
        raise Refused(c["reason"] or "I_LIST", f"{c['hotkey']}:{c['block']} is {c['state']} again")


def _differences(old: dict, new: dict) -> dict[str, list[tuple[str, dict]]]:
    out = {}
    for name in SHOWN:
        before, now = old.get(name, []), new.get(name, [])
        rows = [("-", line) for line in before if line not in now] + [("+", line) for line in now if line not in before]
        if rows:
            out[name] = rows
    return out


def copy_of(store: Store, path: Path) -> Store:
    """A second database beside the same files, in which a correction can be tried."""
    path.unlink(missing_ok=True)
    store.db.execute("VACUUM INTO ?", (str(path),))
    return Store(path, blobs_dir=store.blobs)


def take_over(store: Store, path: Path) -> None:
    """Put the rounds of the tried correction into the database, all at once or not at all."""
    store.db.execute("ATTACH ? AS tried", (str(path),))
    with store.tx():
        for table in reversed(TABLES):
            store.db.execute(f"DELETE FROM {table}")
        for table in TABLES:
            store.db.execute(f"INSERT INTO {table} SELECT * FROM tried.{table}")
    store.db.execute("DETACH tried")


def _waiting(engine: RoundEngine) -> dict | None:
    """The first correction of networks.toml that this validator has not worked out yet."""
    network, waiting = engine.cfg.network, []
    for row in engine.store.rounds_all():
        if row["state"] in OVER and row["state"] != "missed":
            named = corrections(network, row["number"], sys.maxsize)
            waiting += named[len(engine._replaced(row["number"])) :]
    return min(waiting, key=network.get("corrections", []).index, default=None)


def _show(told: dict[int, dict[str, list[tuple[str, dict]]]]) -> None:
    for number, files in told.items():
        for name, rows in files.items():
            print(f"Round {number}, {name}.json:")
            for sign, row in rows:
                print(sign, json.dumps(row, sort_keys=True))
        if not files:
            print(f"Round {number}: nothing differs.")


def run_cli(args: argparse.Namespace, networks: dict) -> int:
    """Work in a copy, show what differs, and only then write. Nothing is sent: the engine and the publisher take the
    rounds up from the database. A trial leaves the database alone, so the engine may run beside it."""
    database = args.home / "engine.db"
    try:
        with (
            nullcontext() if args.dry_run else alone(database),
            Store(database, read_only=args.dry_run) as store,
            tempfile.TemporaryDirectory(prefix="correct-", dir=args.home) as folder,
        ):
            path = Path(folder) / "tried.db"
            with copy_of(store, path) as copy:
                engine = _build(args, networks[args.network], copy)
                engine.cfg.reviewed = reviewed(args.home / "reviewed.txt")
                fix = _waiting(engine)
                if fix is None:
                    print("No correction waits.")
                    return 0
                _show(correct(engine, fix, trial=args.dry_run))
            if args.dry_run:
                print("Nothing was written.")
                return 0
            take_over(store, path)
            print("Written. Start the engine: it publishes these rounds once the publisher has signed them.")
    except (Refused, JailRefused, CannotStart) as error:
        print(error, file=sys.stderr)
        return 1
    except OSError as error:
        print(error, file=sys.stderr)
        return 2
    return 0
