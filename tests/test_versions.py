"""Rules that change while rounds and entries run (SPEC-05, SPEC-06, GOV-05, LAW-03, REL-08, API-06)."""

import hashlib
import json
import re
import shutil
import tomllib
from dataclasses import replace
from pathlib import Path

import pytest

from nmip.check import releases
from nomon.fetch import TERMS
from nomon.preferences import write
from nomon.receipts import build_receipts
from nomon.round import RoundConfig, RoundEngine
from nomon.status import format_status, read_status
from nomon.store import SCHEMA_VERSION
from nomon.versions import OldRelease, at, versions
from spec.entries import cutoff_block
from spec.formats import FILES, digest, dump, load, rules_hash, spec_hash
from spec.params import PPM, RULES, domains
from spec.rewards import shares
from spec.steering import snapshot_blocks
from tests import old_database as old
from tests import test_round as rounds

P, STARTS = old.P, 3  # the round from which the second version holds, the first of a season
LATER = P | {"cap_ppm": 200_000, "decay_ppb": P["decay_ppb"] - 10**7, "margin_ppm": 20_000, "sealed_rounds": 2}
BASE = {"android": 700_000, "native": 200_000, "weights": 100_000}
TEXTS = {
    1: "68663ccdca2dbcf057d2992f6bd43924a74c94c1babe129b43d2c0b0a93a5526"
}  # version of the terms: SHA-256 of its page
STARTING = {
    1: {
        "android": "a9092cf4caea54f1ef6147a7401e820282f207fb278a362da36156872fe6570e",
        "native": "1e63c793fe53fa8683ec529a330754e0f453e1f025905f88be36e5e1994a5545",
        "weights": "5689ccc38b1ef2b2966d052ccbf22e8d3746cbf7cfc9aba25e15fc695357f550",
    }
}  # version of the rules: SHA-256 of the MODULES.sha256 of each start line
STAKER = rounds.MINER3_KP.ss58_address
LATE = (rounds.MINER3_KP, b"late", 20, STARTS, LATER["sealed_rounds"])


def _both(first, **changes):
    second = {"number": 2, "from_round": STARTS, "rules": "bb" * 32, "p": LATER, "base": BASE} | changes
    return first, replace(first, **second)


def _restart(engine, known):
    """The program ends, and a release with other rules starts on the same database."""
    made = RoundEngine(
        replace(engine.cfg, versions=known),
        engine.store,
        engine.chain,
        engine.outbox,
        engine.runner,
        source_feed=engine.source_feed,
        task_selector=engine.task_selector,
        peer_reader=engine.peers,
        fetch_queue=engine.fetch_queue,
        job_runner=engine.job_runner,
        codec_checker=engine.codec_checker,
    )
    made.task_restorer = engine.task_restorer  # the real one asks the hosts of the invented files
    return made


def _folder(engine, number):
    folder = engine.cfg.rounds_dir / engine.cfg.network_name / str(number)
    return {path.name: path.read_bytes() for path in folder.iterdir() if path.name != "round.sig"}


def _file(engine, number, name):
    return json.loads(_folder(engine, number)[f"{name}.json"])


def test_the_first_version_is_the_active_one_until_there_is_a_second():
    known = versions("testnet")
    assert (at(known, 0).rules, at(known, 10**6).spec) == (known[0].rules, known[-1].spec)
    assert (known[-1].rules, known[-1].spec, known[-1].base) == (rules_hash(), spec_hash(), domains())
    pair = _both(known[0])
    assert [at(pair, n).number for n in (0, STARTS - 1, STARTS, STARTS + 1)] == [1, 1, 2, 2]


def test_a_version_whose_file_was_edited_is_refused(tmp_path):
    shutil.copytree(RULES.parent / "rules", tmp_path / "rules")
    file = tmp_path / "rules/1.toml"
    file.write_text(
        file.read_text().replace("[param.margin_ppm]\nvalue = 10_000", "[param.margin_ppm]\nvalue = 20_000")
    )
    with pytest.raises(ValueError, match=r"rules/1.toml is not the frozen version 1"):
        versions("testnet", tmp_path / "rules")


@pytest.mark.parametrize(("scoring", "again"), [(1, False), (2, True)])
def test_a_change_of_the_scoring_ends_the_stored_results_and_new_software_does_not(
    scoring, again, tmp_path, monkeypatch
):
    engine, store, chain, _ = old.engine(tmp_path, monkeypatch)
    old.play(engine, chain, range(STARTS - 1))
    # Other code, so another hash of spec/. Only [meta] scoring says whether a run would come out differently.
    engine = _restart(engine, _both(engine.cfg.versions[0], p=P, spec="cc" * 32, scoring=scoring))
    old.play(engine, chain, [STARTS - 1, STARTS])

    def runs(number):
        rows = store.jobs_for_round(number)
        return {(r["domain"], r["task_round"], r["task_index"], r["entry"]): r["attempt"] for r in rows}

    known = set().union(*(runs(n) for n in range(STARTS)))
    stored = {key: attempts for key, attempts in runs(STARTS).items() if key in known}
    assert stored, "the start line was compared on tasks of earlier rounds"
    assert set(stored.values()) == {int(again)}, "0 attempts: the stored result was used"


def _codec(sha256, task):
    """The patch that the invented runner of tests/test_round.py names for a codec and a task."""
    return hashlib.sha256(f"{sha256}:{task['old_tree_sha256']}:{task['new_tree_sha256']}".encode()).hexdigest()


def test_another_start_line_is_not_judged_by_the_reports_of_the_old_one(tmp_path, monkeypatch):
    """Its entry is `start:native` whatever its modules are, so the name alone does not say which codec ran."""
    engine, _, chain, _ = old.engine(tmp_path, monkeypatch)
    old.play(engine, chain, range(STARTS))
    line = engine.cfg.start_bundles["native"]
    folder, better = Path(line["dir"]), b"a better start line"
    doc = json.loads((folder / "manifest.json").read_bytes())
    doc["files"]["pack.wasm"] = {"sha256": hashlib.sha256(better).hexdigest(), "size": len(better)}
    (folder / "pack.wasm").write_bytes(better)
    (folder / "manifest.json").write_bytes(dump("manifest", doc))
    engine.cfg.start_bundles["native"] = line | {"manifest": digest("manifest", dump("manifest", doc))}
    engine = _restart(engine, engine.cfg.versions)
    old.play(engine, chain, [STARTS])
    tasks = engine._task_lookup(STARTS)
    rows = [r for r in _file(engine, STARTS, "results") if r["entry"] == "start:native"]
    assert {r["round"] for r in rows} > {STARTS}, "the start line was compared on tasks of earlier rounds"
    for row in rows:
        task = tasks[row["round"], row["domain"], row["index"]]
        assert row["patch_sha256"] == _codec(doc["files"]["pack.wasm"]["sha256"], task)


def test_a_rule_never_works_backwards(tmp_path, monkeypatch):
    miners = (*old.MINERS, LATE)
    plain, _, chain, _ = old.engine(tmp_path / "plain", monkeypatch, miners=miners)
    old.play(plain, chain, range(STARTS))
    engine, _, chain, ran = old.engine(tmp_path / "changed", monkeypatch, miners=miners)
    first, second = known = _both(engine.cfg.versions[0])
    engine = _restart(engine, known)
    old.play(engine, chain, range(STARTS))
    assert all(_folder(plain, n) == _folder(engine, n) for n in range(STARTS))
    finished = {n: _folder(engine, n) for n in range(STARTS)}
    ran.clear()
    old.play(engine, chain, range(STARTS, STARTS + 5))
    assert {n: _folder(engine, n) for n in range(STARTS)} == finished

    # The round follows its own version.
    assert _file(engine, STARTS, "round")["rules"] == second.rules
    assert ran and all(p is LATER for _, _, p in ran)
    # An entry keeps the version of its cutoff in every list until it ends.
    for n in range(STARTS + 5):
        for row in _file(engine, n, "bundles"):
            assert row["rules"] == (first if row["cutoff_round"] < STARTS else second).rules
    # A task counts for no more than the cap of that version, here for two codecs that save more than either cap.
    results = [r for n in range(STARTS, STARTS + 5) for r in _file(engine, n, "results") if r["role"] == "challenger"]
    for (kp, *_), cap in ((old.MINERS[0], P["cap_ppm"]), (LATE, LATER["cap_ppm"])):
        assert {r["saving_ppm"] for r in results if r["entry"].startswith(kp.ss58_address)} == {cap}
    # It was sealed for as long as that version says, and its gain falls by the decay of that version.
    records = [r for r in engine.store.records_all() if r["kind"] == "record"]
    better, late = (next(r for r in records if r["hotkey"] == kp.ss58_address) for kp in (rounds.MINER1_KP, LATE[0]))
    assert (better["round"], better["decay_ppb"]) == (3, P["decay_ppb"])
    assert late["round"] >= STARTS + LATER["sealed_rounds"] and late["decay_ppb"] == LATER["decay_ppb"]

    # The pool of a domain follows the round: the same record, paid from the pool of the one or the other version.
    old.play(plain, plain.chain, [STARTS])
    pay = [dict(row[:2] for row in _file(e, STARTS, "weights")[1]["rows"])[better["hotkey"]] for e in (plain, engine)]
    assert abs(pay[0] * BASE["native"] - pay[1] * domains()["native"]) <= PPM

    line = _file(engine, STARTS + 4, "state")["domains"]["native"]["line"]
    assert {gain[2] for codec in line for gain in codec.get("gains", ())} == {P["decay_ppb"], LATER["decay_ppb"]}


def test_a_release_that_knows_the_next_version_pays_by_the_present_one(tmp_path, monkeypatch):
    """Two of these rounds pay a miner, and a staker steers them. A version that starts later would pay otherwise."""
    later = LATER | {
        name: P[name] // 2 for name in ("domain_cap_ppm", "full_gain_ppm", "season_step_ppm", "steer_pool_ppm")
    }
    folders = []
    for name in ("plain", "later"):
        engine, _, chain, _ = old.engine(tmp_path / name, monkeypatch)
        block = cutoff_block(STARTS, old.FIRST, P) - 1
        chain.remarks_by_block[block] = [(STAKER, write(engine.cfg.network, P, block, {"native": PPM}))]
        chain.stakes_by_block = {at: {STAKER: 10**9} for at in snapshot_blocks(1, old.FIRST, P)}
        if name == "later":
            engine = _restart(engine, _both(engine.cfg.versions[0], from_round=3 * STARTS, p=later))
        old.play(engine, chain, range(STARTS + 2))
        folders.append([_folder(engine, n) for n in range(STARTS + 2)])
    paid = {row[0] for n in range(STARTS + 2) for row in _file(engine, n, "weights")[0]["rows"]}
    assert rounds.MINER1_KP.ss58_address in paid and engine.store.get_season(1)["claims"]["native"] > 0
    assert folders[0] == folders[1]


def test_an_old_release_warns_for_two_seasons_and_then_stops(tmp_path, monkeypatch):
    engine, store, chain, _ = old.engine(tmp_path, monkeypatch, miners=())
    engine.cfg.network["last_season"] = 2
    chain.keeps = rounds.ARCHIVE

    def status():
        return read_status(store.db_path, engine.cfg.network, P)["release"]

    seasons = P["season_rounds"]
    old.play(engine, chain, range(seasons - 2))  # and the round after it has begun with the last draw
    assert status() == "supported"
    old.play(engine, chain, [seasons - 2])
    assert status() == "one season left"
    end = 3 * seasons
    old.play(engine, chain, range(seasons - 1, end - 2))
    assert status() == "last season"
    old.play(engine, chain, [end - 2, end - 1])
    warned = [r["round"] for r in store.db.execute("SELECT round FROM event WHERE code = 'release_ends' ORDER BY id")]
    assert warned == list(range(seasons, end)), "one warning in every round of the last two seasons"

    chain.advance_to(cutoff_block(end, old.FIRST, P))
    for _ in range(2):
        with pytest.raises(OldRelease, match="ends with season 2. Install a newer one"):
            engine.step(end)
    assert store.get_round(end - 1) and not store.get_round(end) and store.plans_for_round(end) == []
    info = read_status(store.db_path, engine.cfg.network, P)
    assert info["release"] == "ended" and "ended: install a newer one" in format_status(info)
    # With a newer release on the same database the same round begins.
    engine.cfg.network["last_season"] = 3
    old.play(engine, chain, [end])


def test_a_receipt_names_the_terms_that_its_miner_accepted(tmp_path, monkeypatch):
    engine, _, chain, _ = old.engine(tmp_path, monkeypatch)
    old.play(engine, chain, range(STARTS + 1))
    mirror = engine.cfg.public_mirror / "bundles"
    accepted = {
        folder.name: json.loads((folder / "manifest.json").read_bytes())["terms"] for folder in mirror.iterdir()
    }
    receipts = build_receipts(
        engine.cfg.rounds_dir / engine.cfg.network_name / str(STARTS),
        fuel_hash=engine.runner.fuel,
        start_bundles=engine.cfg.start_bundles,
        past_tasks=engine._task_lookup(STARTS),
        terms=accepted,
    )
    miners = [r["terms"] for r in receipts if r["result"]["role"] == "challenger"]
    assert miners and set(miners) == {1}


def test_every_version_of_the_terms_stays_readable():
    """While nobody outside has accepted version 1, its text may still change, and with it the hash here. After that a
    change needs the next number: raise TERMS in nomon/fetch.py and keep the text before it as docs/terms-<number>.md."""
    assert list(TEXTS) == list(range(1, TERMS + 1))
    for number, expected in TEXTS.items():
        page = RULES.parent / "docs" / ("terms.md" if number == TERMS else f"terms-{number}.md")
        assert f"**Version:** {number}.\n" in page.read_text()
        assert hashlib.sha256(page.read_bytes()).hexdigest() == expected, page


def test_shares_take_the_decay_of_each_gain():
    """One record of each version, equally large and equally old. Only the decay tells them apart."""
    slow, fast = P["decay_ppb"], P["decay_ppb"] - 10**8
    codec = {"credit_ppm": 0, "final": False, "gains": [[0, PPM // 2, slow]], "hotkey": "a", "since": 0}
    line = [codec | {"hotkey": None, "gains": []}, codec, codec | {"hotkey": "b", "gains": [[0, PPM // 2, fast]]}]
    first, later = (shares(line, n, P | {"standing_ppm": 0})[0] for n in (0, 90))
    assert first["a"] == first["b"] and later["a"] > later["b"]


@pytest.mark.parametrize("when", ["last block of the season", "first block of the season"])
def test_validators_that_upgrade_at_other_times_set_the_same_weights(when, tmp_path, monkeypatch):
    assert STARTS % P["season_rounds"] == 0
    miners, last = (*old.MINERS, LATE), STARTS + 4
    early, _, chain, _ = old.engine(tmp_path / "early", monkeypatch, miners=miners)
    known = _both(early.cfg.versions[0])
    early = _restart(early, known)
    old.play(early, chain, range(last + 1))

    node, _, chain, _ = old.engine(tmp_path / "other", monkeypatch, miners=miners)
    block = cutoff_block(STARTS, old.FIRST, P) - (when == "last block of the season")
    advance, seen = chain.advance_to, []

    class Validator:
        engine = node

        def __getattr__(self, name):
            return getattr(self.engine, name)

    validator = Validator()

    def reach(target):
        if not seen and target >= block:
            advance(block)
            seen.append((chain.finalized, node.store.rounds_all()[-1]["number"]))
            validator.engine = _restart(node, known)
        advance(target)

    monkeypatch.setattr(chain, "advance_to", reach)
    old.play(validator, chain, range(last + 1))
    assert seen == [(block, STARTS - 1)], "the release changed in the middle of the round before"
    for n in range(last + 1):
        assert _folder(early, n) == _folder(validator.engine, n), n


def test_a_release_that_comes_too_late_does_not_go_on(tmp_path, monkeypatch):
    engine, _, chain, _ = old.engine(tmp_path, monkeypatch)
    old.play(engine, chain, range(STARTS + 1))
    with pytest.raises(ValueError, match=f"round {STARTS} began under other rules.*docs/versions.md"):
        _restart(engine, _both(engine.cfg.versions[0]))


def _play_both(one, two, chain, number):
    """A round of two validators, which exchange their results."""
    cut = cutoff_block(number, old.FIRST, P)
    said = {}
    for step in ("", "list_block", "round_blocks", "start_block", "plan_block", "publish_block"):
        chain.advance_to(cut + (P[step] if step else 0))
        for _ in range(4):
            for engine in (one, two):
                said[engine.cfg.validator_hotkey] = engine.step(number)
    assert set(said.values()) == {"published"}


def test_a_validator_that_upgraded_too_late_begins_with_a_new_database(tmp_path, monkeypatch):
    """What docs/versions.md tells it to do: it takes the rounds from the list maker and judges the next one itself."""
    one, _, chain, _ = old.engine(tmp_path / "one", monkeypatch, miners=())
    chain.keeps = rounds.ARCHIVE
    network = one.cfg.network
    network["validators"] = [{"hotkey": kp.ss58_address} for kp in (rounds.VAL1_KP, rounds.VAL2_KP)]
    chain.default_hotkeys = sorted({*chain.default_hotkeys, rounds.VAL2_KP.ss58_address})

    def second():
        made = rounds._build_engine(
            tmp_path / "two", chain, validator_kp=rounds.VAL2_KP, network=network, peers=one.peers
        )[0]
        rounds._use_rules(made, P)
        made.job_runner, made.codec_checker = one.job_runner, one.codec_checker
        return made

    two, known = second(), _both(one.cfg.versions[0])
    one = _restart(one, known)
    for number in range(STARTS + 1):
        _play_both(one, two, chain, number)
    assert _file(one, STARTS, "round")["rules"] != _file(two, STARTS, "round")["rules"]
    with pytest.raises(ValueError, match="began under other rules"):
        _restart(two, known)

    two.store.close()
    for path in (two.store.db_path, two.store.blobs):
        path.rename(path.with_name(f"{path.name}.late"))
    del one.peers.published[rounds.VAL2_KP.ss58_address, STARTS]  # What it signed under the old rules.
    fresh = _restart(second(), known)
    assert [fresh.catch_up(number) for number in range(STARTS + 1)] == ["published"] * (STARTS + 1)
    _play_both(one, fresh, chain, STARTS + 1)
    for number in (STARTS, STARTS + 1):
        assert _file(one, number, "weights") == _file(fresh, number, "weights")


# --- The page of versions ---

PAGE = (RULES.parent / "docs/versions.md").read_text()
FORMATS = RULES.parent / "tests/recorded/formats"


def _table(title):
    """The rows of the first table under a title, as lists of cells."""
    lines = PAGE.split(f"## {title}\n", 1)[1].split("\n## ")[0].splitlines()
    return [[cell.strip() for cell in line.strip("|").split("|")] for line in lines if line.startswith("|")][2:]


def test_the_page_names_the_numbers_that_the_code_uses():
    meta = tomllib.loads(RULES.read_text())["meta"]
    package = tomllib.loads((RULES.parent / "pyproject.toml").read_text())["project"]["version"]
    assert {row[0]: row[1] for row in _table("The numbers")} == {
        "Format version": "1",
        "Rules version": str(meta["version"]),
        "Scoring version": str(meta["scoring"]),
        "Weights version key": str(RoundConfig.version_key),
        "Database schema": str(SCHEMA_VERSION),
        "Terms version": str(TERMS),
        "Release": package,
    }
    major, minor, patch = map(int, package.split("."))
    assert RoundConfig.version_key <= major * 1_000_000 + minor * 1_000 + patch, (
        "the chain can ask for no more than that"
    )
    networks = tomllib.loads((RULES.parent / "networks.toml").read_text())
    last = {(package, name): str(network["last_season"]) for name, network in networks.items()}
    listed = {(row[0], row[1]): row[2] for row in _table("Supported releases")}
    published = {(r["version"], name): str(end) for r in releases() for name, end in r["last_season"].items()}
    assert listed == published | last
    assert all(last.get(key, end) == end for key, end in published.items()), "a published release ends when it said"
    changes = re.findall(r"^## \[?([^\]\s]+)", (RULES.parent / "CHANGELOG.md").read_text(), re.MULTILINE)
    assert {"Unreleased", *(r["version"] for r in releases())} == set(changes), "a release is missing in one of the two"


def test_a_start_line_changes_only_with_the_rules():
    """The engine takes the start line of its release. Two validators that upgrade on different days would judge one
    round against two of them, so a row above never changes: a new start line waits for the next version."""
    folders = (RULES.parent / "codecs/start").glob("*/MODULES.sha256")
    now = {file.parent.name: hashlib.sha256(file.read_bytes()).hexdigest() for file in folders}
    assert now == STARTING.get(tomllib.loads(RULES.read_text())["meta"]["version"])


def test_every_version_of_a_format_can_still_be_read():
    rows = {row[0].strip("`"): row[1].split(", ") for row in _table("Formats")}
    assert rows.keys() == FILES.keys()
    assert {f"{name}-{n}.json" for name, numbers in rows.items() for n in numbers} == {
        path.name for path in FORMATS.iterdir()
    }
    for path in sorted(FORMATS.iterdir()):
        name, data = path.stem.rsplit("-", 1)[0], path.read_bytes()
        assert dump(name, load(name, data, len(data))) == data, path.name
