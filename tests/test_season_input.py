"""The season report from the files of the rounds, as an engine published them (DOM-03)."""

import copy
import hashlib
import json
import shutil
import tomllib

import pytest

from nomon import season, season_input
from nomon.receipts import ReceiptMismatch
from spec.formats import DOMAINS, encode
from spec.params import PPM
from spec.steering import snapshot_blocks
from tests import old_database as old
from tests.test_round import MINER3_KP, OWNER


@pytest.fixture(scope="module")
def played(tmp_path_factory):
    """Two seasons and the first round of the third. Two miners earn, and a staker has a balance."""
    with pytest.MonkeyPatch.context() as patch:
        engine, _, chain, _ = old.engine(tmp_path_factory.mktemp("engine"), patch)
        for number in (1, 2):
            chain.stakes_by_block |= {
                at: {MINER3_KP.ss58_address: 10**9} for at in snapshot_blocks(number, old.FIRST, old.P)
            }
        old.play(engine, chain, range(7))
    folder = engine.cfg.rounds_dir / "localnet"
    networks = folder.parent / "networks.toml"
    net = chain.network
    networks.write_text(
        f'[localnet]\nnetuid = {net["netuid"]}\ngenesis = "{net["genesis"]}"\n'
        f'first_cutoff = {net["first_cutoff"]}\nowner = "{net["owner"]}"\n'
        "coldkeys = []\n"
    )
    return folder, networks


@pytest.fixture(autouse=True)
def rules(monkeypatch):
    for module in (season, season_input):
        monkeypatch.setattr(module, "load", lambda _: old.P)


def _file(folder, number, name):
    return json.loads((folder / str(number) / f"{name}.json").read_bytes())


def test_the_report_of_a_season_pays_what_its_rounds_paid(played, tmp_path):
    folder, networks = played
    out = tmp_path / "season2"
    season_input.main([str(folder), "1", str(out), "--networks", str(networks)])
    season.main([f"{out}.json", f"{out}-input.json", f"{out}-report", "--networks", str(networks)])
    report = json.loads((tmp_path / "season2-report.json").read_bytes())
    assert (report["season"], report["new"]["stakes"]) == (2, _file(folder, 6, "stakes"))
    assert report["old"]["stakes"] == _file(folder, 3, "stakes")
    assert {d: row["supply"] for d, row in report["old"]["inputs"].items()} == dict.fromkeys(DOMAINS, 0)

    replay = report["replay"]["estimate"]
    assert [row["round"] for row in replay] == [3, 4, 5]
    earned = 0
    for row in replay:
        for plan, weights in zip(row["old"], _file(folder, row["round"], "weights"), strict=True):
            published = {hotkey: ppm for hotkey, ppm, kind in weights["rows"] if kind != "burned"}
            assert plan["payouts"] == published
            assert plan["burned"] == PPM - sum(published.values())
            earned += len(published)
    assert earned, "somebody was paid, or the comparison says nothing"


def test_the_headroom_is_the_best_patch_of_each_task_over_what_was_shipped(played):
    folder, networks = played
    _, data = season_input.gather(folder, 1, networks)
    for one in data["rounds"]:
        tasks = _file(folder, one["round"], "tasks")["tasks"]
        rows = [row for n in (3, 4, 5) for row in _file(folder, n, "results") if row["round"] == one["round"]]
        for domain in DOMAINS:
            shipped = {t["index"]: sum(f[1] for f in t["new_files"]) for t in tasks if t["domain"] == domain}
            if not shipped:
                assert one["domains"][domain] == {"status": "insufficient", "tasks": 0, "headroom_ppm": None}
                continue
            best = sum(min(r["patch_bytes"] for r in rows if (r["domain"], r["index"]) == (domain, i)) for i in shipped)
            assert one["domains"][domain]["tasks"] == len(shipped)
            assert one["domains"][domain]["headroom_ppm"] == min(PPM, best * PPM // sum(shipped.values()))


def test_a_sample_counts_as_a_sample_and_a_task_without_a_patch_counts_whole():
    file = ["https://example.org/a", 1_000, "00", "stated"]
    whole = {"domain": "weights", "index": 0, "new_files": [file, file], "new_tree_bytes": 9, "sample_offset": None}
    sample = whole | {"index": 1, "new_tree_bytes": 500, "sample_offset": 0}
    files = {"tasks": {"tasks": [whole, sample]}}
    summary = season_input._summary(7, "weights", files, {(7, "weights", 1): 250})
    assert summary == {"status": "active", "tasks": 2, "headroom_ppm": (2_000 + 250) * PPM // 2_500}


def test_a_changed_file_a_missing_round_or_missing_claims_make_no_report(played, tmp_path):
    folder, networks = played
    other = tmp_path / "localnet"
    shutil.copytree(folder, other)
    (other / "4/results.json").write_bytes(b"[]")
    with pytest.raises(ReceiptMismatch, match="results.json"):
        season_input.gather(other, 1, networks)
    shutil.rmtree(other / "4")
    with pytest.raises(ValueError, match=r"missing rounds \[4\]"):
        season_input.gather(other, 1, networks)
    with pytest.raises(ValueError, match="no claims from round 9 on"):
        season_input.gather(folder, 2, networks)


def _changed(monkeypatch, change):
    """The rounds as they were read, with one thing changed."""
    read = season_input._rounds

    def changed(*args):
        rounds = copy.deepcopy(read(*args))
        change(rounds)
        return rounds

    monkeypatch.setattr(season_input, "_rounds", changed)


def test_the_last_good_weights_stay_in_a_void_round(played, monkeypatch):
    folder, networks = played
    _changed(monkeypatch, lambda rounds: rounds.update({4: (rounds[4][0], {})}))
    stakes, data = season_input.gather(folder, 1, networks)
    assert {row["status"] for row in data["rounds"][1]["domains"].values()} == {"insufficient"}
    result = season.report(stakes, data, networks)
    before, void, after = result["replay"]["estimate"]
    assert void == {"round": 4, "stays": 3}
    assert (before["round"], after["round"]) == (3, 5)
    assert "| 4 | – | void | the weights of round 3 stay |  |  |" in season.markdown(result)
    data["rounds"][1]["domains"] = data["rounds"][0]["domains"]
    with pytest.raises(ValueError, match="void round with tasks"):
        season.report(stakes, data, networks)


def test_only_the_report_before_this_one_is_taken(played):
    folder, networks = played
    first = season.report(*season_input.gather(folder, 0, networks), networks)
    _, data = season_input.gather(folder, 1, networks, encode(first))
    assert data["old"] == first["new"]
    stakes = first["new"]["stakes"]
    for wrong in (
        {"season": 900},
        {"network": "testnet"},
        {"new": first["new"] | {"stakes": stakes | {"total": "7"}}},
    ):
        with pytest.raises(ValueError, match="not the report before this one"):
            season_input.gather(folder, 1, networks, encode(first | wrong))


def test_a_result_of_the_round_with_the_claims_counts_for_its_task(played, monkeypatch):
    folder, networks = played
    _, data = season_input.gather(folder, 1, networks)
    (row, *_) = [row for row in _file(folder, 5, "results") if row["patch_bytes"] is not None]
    late = row | {"patch_bytes": 0}
    _changed(monkeypatch, lambda rounds: rounds[6][1]["results"].append(late))
    _, with_late = season_input.gather(folder, 1, networks)
    place = data["rounds"].index(next(one for one in data["rounds"] if one["round"] == row["round"]))
    old, new = (one["rounds"][place]["domains"][row["domain"]]["headroom_ppm"] for one in (data, with_late))
    assert new < old


def test_each_round_has_the_owner_that_its_own_plan_names(played, monkeypatch):
    folder, networks = played
    other = MINER3_KP.ss58_address

    def change(rounds):
        for plan in rounds[4][1]["weights"]:
            plan["rows"] = [[other if kind == "burned" else key, ppm, kind] for key, ppm, kind in plan["rows"]]
        for plan in rounds[5][1]["weights"]:
            plan["rows"] = [row for row in plan["rows"] if row[2] != "burned"]

    _changed(monkeypatch, change)
    stakes, data = season_input.gather(folder, 1, networks)
    first, second, third = data["rounds"]
    assert first["owner"] == OWNER != second["owner"] == other
    assert other in second["registered"] and OWNER not in second["registered"]
    assert third["owner"] is None, "nothing was burned, so the files do not say who the owner is"
    with pytest.raises(
        ValueError, match="round 5 burned nothing, and no context.json beside the rounds names its owner"
    ):
        season.report(stakes, data, networks)


def test_what_nobody_signed_gives_the_missing_owner_and_is_named(played, monkeypatch, tmp_path):
    folder, networks = played
    here = tmp_path / "localnet"
    shutil.copytree(folder, here)
    genesis = tomllib.loads(networks.read_text())["localnet"]["genesis"]

    def note(rounds: int, genesis: str = genesis) -> None:
        notes = {"genesis": genesis, "rounds": [{"owner": OWNER}] * rounds}
        (here / "context.json").write_text(json.dumps(notes))

    note(7)
    stakes, whole = season_input.gather(here, 1, networks)
    assert not any("context.json" in line for line in whole["unchecked"]), "the signed plans name the owner"

    def change(rounds):
        for plan in rounds[5][1]["weights"]:
            plan["rows"] = [row for row in plan["rows"] if row[2] != "burned"]

    _changed(monkeypatch, change)
    stakes, data = season_input.gather(here, 1, networks)
    assert [row["owner"] for row in data["rounds"]] == [OWNER] * 3
    result = season.report(stakes, data, networks)
    assert result["replay"] == season.report(stakes, whole, networks)["replay"]
    (line,) = [line for line in result["unchecked"] if "context.json" in line]
    assert "round 5" in line and f"- {line}" in season.markdown(result)
    note(5)
    with pytest.raises(ValueError, match="round 5 burned nothing, and no context.json beside the rounds names"):
        season.report(*season_input.gather(here, 1, networks), networks)
    note(7, "0x" + "0" * 64)
    with pytest.raises(ValueError, match="context.json is from another chain"):
        season_input.gather(here, 1, networks)


def test_a_report_says_that_the_one_before_it_was_taken_on_trust(played):
    folder, networks = played
    first = season.report(*season_input.gather(folder, 0, networks), networks)
    forged = json.loads(json.dumps(first))
    forged["new"]["inputs"]["native"]["supply"] += 1
    for previous in (first, forged):
        result = season.report(*season_input.gather(folder, 1, networks, encode(previous)), networks)
        (line,) = [line for line in result["unchecked"] if "report before" in line]
        assert hashlib.sha256(encode(previous)).hexdigest() in line
        assert "not worked out again" in line and line in season.markdown(result)
    spaced = json.dumps(first, indent=1).encode() + b"\n"
    result = season.report(*season_input.gather(folder, 1, networks, spaced), networks)
    assert any(hashlib.sha256(spaced).hexdigest() in line for line in result["unchecked"]), "the hash of the file"
    alone = season.report(*season_input.gather(folder, 1, networks), networks)
    assert not any("report before" in line for line in alone["unchecked"])
    assert any("nomon verify" in line for line in alone["unchecked"])


def test_the_rounds_of_another_network_make_no_report(played, tmp_path):
    folder, networks = played
    other = tmp_path / "networks.toml"
    netuid = _file(folder, 0, "round")["netuid"]
    other.write_text(networks.read_text().replace(f"netuid = {netuid}", "netuid = 999"))
    with pytest.raises(ValueError, match=f"round 0 is from subnet {netuid} of localnet, and not from 999 of localnet"):
        season_input.gather(folder, 1, other)
    renamed = tmp_path / "testnet"
    shutil.copytree(folder, renamed)
    other.write_text(networks.read_text().replace("[localnet]", "[testnet]"))
    with pytest.raises(ValueError, match=f"round 0 is from subnet {netuid} of localnet, and not from"):
        season_input.gather(renamed, 1, other)


def test_a_report_says_whose_version_it_names(played):
    folder, networks = played
    text = season.markdown(season.report(*season_input.gather(folder, 1, networks), networks))
    assert "The rules.toml of this checkout has version" in text and "stays in force" not in text
