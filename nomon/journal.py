"""Rebuild payment plans from the engine's saved records without trusting its vectors."""

import json
import sqlite3
import sys
from dataclasses import dataclass
from operator import itemgetter
from pathlib import Path
from typing import Any

from spec.codes import Refused
from spec.entries import cutoff_block, season
from spec.formats import ORDER, digest, dump, load, tagged, write_text
from spec.records import enter
from spec.rewards import domain_shares
from spec.weights import plans, weights

from .fetch import _read_regular
from .receipts import verify_record_book, verify_round_dir
from .store import Store
from .versions import OldRelease, Version, at, corrections, seasons_left


@dataclass(kw_only=True)
class ValidatorConfig:
    """What the engine and the publisher both have to know, each from its own copy of the release."""

    network_name: str
    network: dict[str, Any]
    versions: tuple[Version, ...]
    validator_hotkey: str
    rounds_dir: Path
    version_key: int = 1
    list_maker: bool | None = None

    @property
    def p(self) -> dict[str, int]:
        """For the clock, which is the same in every version, and for limits, which never shrink (rules/changes.py)."""
        return self.versions[-1].p

    @property
    def is_list_maker(self) -> bool:
        if self.list_maker is not None:
            return self.list_maker
        validators = self.network.get("validators") or []
        return bool(validators and validators[0]["hotkey"] == self.validator_hotkey)

    @property
    def list_maker_hotkey(self) -> str:
        validators = self.network.get("validators") or []
        return validators[0]["hotkey"] if validators else self.validator_hotkey

    @property
    def team_hotkeys(self) -> list[str]:
        return [m["hotkey"] for m in self.network.get("miners") or []]


def rebuild(book, claims, ran, p, base):
    """Apply the record book up to this round, including forfeitures, departures and dry domains."""
    lines = {domain: [] for domain in base}
    for row in book["records"]:
        enter(lines[row["domain"]], row)
    paid = {d: domain_shares(line, book["records"], d, book["round"], d in ran, p)[0] for d, line in lines.items()}
    vectors = weights(paid, base, claims, book["registered"], book["owner"], p)
    return plans(vectors, book["owner"], book["team"], book["round"], book["plan_block"], book["version_key"])


def _ledger(store, number, files, cfg):
    history = [r for r in store.records_all() if r["round"] <= number]
    head = verify_record_book(history)
    if (head, len(history)) != (files["state"]["previous"], files["state"]["sequence"]):
        raise ValueError("record book differs from the round")
    if store.records_for_round(number) != files["records"]:
        raise ValueError("record book differs from the published changes")
    votes = store.get_season(season(number, cfg.p))
    if not votes or votes["claims"] != votes["stakes"]["claims"]:
        raise ValueError("missing or inconsistent season")
    stakes_hash = digest("stakes", dump("stakes", votes["stakes"]))
    if votes["stakes_hash"] != stakes_hash or files.get("stakes", votes["stakes"]) != votes["stakes"]:
        raise ValueError("different stake snapshot")
    return history, votes["claims"]


def _check_jobs(store, row, files):
    number = row["number"]
    if files["tasks"]["tasks"] != store.tasks_for_round(number):
        raise ValueError("task list differs from the journal")
    if not row["own_judged"]:  # Caught up from others: no job ran here, and `_published` never pays for it.
        return
    finished = {
        (job["task_round"], job["domain"], job["task_index"], job["entry"])
        for job in store.jobs_for_round(number)
        if job["state"] == "done" and job["result"] is not None
    }
    key = itemgetter(*ORDER["results"])
    for result, measured in zip(files["results"], files["measured"], strict=True):
        if key(result) != key(measured) or key(result) not in finished:
            raise ValueError("incomplete job or measurement")


def _check_header(cfg, row, summary):
    number, rules = row["number"], at(cfg.versions, row["number"])
    cut = cutoff_block(number, cfg.network["first_cutoff"], rules.p)
    expected = {
        "round": number,
        "network": cfg.network_name,
        "netuid": cfg.network["netuid"],
        "cutoff_block": cut,
        "cutoff_hash": row["cutoff_hash"],
        "rules": rules.rules,
        "spec": rules.spec,
    }
    if not expected.items() <= summary.items():
        raise ValueError("wrong round, network or rule version")
    if summary["corrects"] and not corrections(cfg.network, number, sys.maxsize):
        raise ValueError(f"networks.toml names no correction of round {number}")
    if summary["state"] == "void":
        return
    if (summary["selection_block"], summary["selection_hash"], summary["plan_block"]) != (
        cut + rules.p["round_blocks"],
        row["selection_hash"],
        cut + rules.p["plan_block"],
    ):
        raise ValueError("wrong draw or plan block")
    if row["plan_block"] != summary["plan_block"] or row["results_hash"] != summary["files"]["results.json"]:
        raise ValueError("result or plan checkpoint changed")


def _verify_plans(store, cfg, chain, row, checked):
    number = row["number"]
    summary, files = checked["round"], checked["files"]
    _check_header(cfg, row, summary)
    _check_jobs(store, row, files)
    history, claims = _ledger(store, number, files, cfg)
    rules, block = at(cfg.versions, number), chain.block(row["plan_block"])
    owner = chain.owner_hotkey(block)
    book = {
        "records": history,
        "owner": owner,
        "registered": chain.hotkeys(block),
        "team": cfg.team_hotkeys,
        "round": number,
        "plan_block": block.number,
        "version_key": cfg.version_key,
    }
    wanted = rebuild(book, claims, {r["domain"] for r in files["tasks"]["tasks"]}, rules.p, rules.base)
    stored = store.plans_for_round(number)
    if files["weights"] != wanted or [r["vector"] for r in stored] != wanted:
        raise ValueError("weight plans differ from the record book")
    for r in stored:
        if (r["block"], r["version_key"], r["hash"]) != (
            block.number,
            cfg.version_key,
            summary["files"]["weights.json"],
        ):
            raise ValueError("wrong plan block, version or hash")
    return wanted, owner


def _published(store, cfg, chain, row, docs):
    if not row["own_judged"] or not row["archive_checked"]:
        raise ValueError("no complete round judged by this validator")
    folder = cfg.rounds_dir / cfg.network_name / str(row["number"])
    docs["round.sig"] = _read_regular(folder / "round.sig", 129, "F_SIZE")
    checked = verify_round_dir(docs, validator_hotkey=cfg.validator_hotkey, max_bytes=cfg.p["max_round_file_bytes"])
    if row["round_hash"] != checked["round_hash"]:
        raise ValueError("signed round digest differs from the journal")
    return _verify_plans(store, cfg, chain, row, checked)


def _text(store, cfg, row, blobs):
    number = row["number"]
    cut = cutoff_block(number, cfg.network["first_cutoff"], cfg.p)
    stage = row["state"]
    if stage == "running":
        names, letter, deadline = ("results",), "s", "publish_block"
    elif stage == "collecting" and cfg.is_list_maker:
        names, letter, deadline = ("candidates", "bundles"), "l", "list_deadline_block"
    elif stage == "listed" and cfg.is_list_maker:
        names, letter, deadline = ("tasks",), "t", "start_block"
    else:
        return None
    if names[0] not in blobs:
        return None
    hashes = []
    for name in names:
        raw = store.get_blob(blobs[name])
        load(name, raw, cfg.p["max_round_file_bytes"])
        hashes.append(digest(name, raw))
    if letter == "s":
        hashes[0] = tagged("seen", cfg.validator_hotkey, hashes[0])
    return "commit", (write_text(letter, number, *hashes), cut + at(cfg.versions, number).p[deadline])


def _request(store, cfg, chain, number):
    row = store.get_round(number)
    if not row or not row["state_blob"] or row["state"] in ("missed", "void"):
        return None
    blobs = json.loads(store.get_blob(row["state_blob"]))
    if "round" not in blobs:
        return _text(store, cfg, row, blobs)
    docs = {name + ".json": store.get_blob(sha) for name, sha in blobs.items()}
    if row["state"] in ("published", "weighed"):
        if json.loads(docs["round.json"])["corrects"]:  # What was paid stays paid (INC-08).
            return None
        return "weight", _published(store, cfg, chain, row, docs)
    raw = docs["round.json"]
    summary = load("round", raw, cfg.p["max_round_file_bytes"])
    if summary["state"] == "void":
        verify_round_dir({"round.json": raw, "records.json": dump("records", [])})
        _check_header(cfg, row, summary)
    else:
        if row["state"] != "scored":
            raise ValueError("round has not been scored")
        _verify_plans(store, cfg, chain, row, verify_round_dir(docs))
    return "sign", raw


def request(database, cfg, chain, number):
    """Take one read-only snapshot. Only an engine transition can request an action."""
    try:
        seasons_left(cfg.network, number, cfg.p)
        with Store(database, read_only=True) as store:
            store.db.execute("BEGIN")
            return _request(store, cfg, chain, number)
    except Refused:
        raise
    except (OldRelease, ValueError, KeyError, OSError, sqlite3.Error, IndexError, StopIteration, TypeError) as error:
        raise Refused("W_CHECK", str(error)) from error
