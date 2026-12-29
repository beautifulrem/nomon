"""The public tree of the rounds, made from the four recorded ones and a chain that holds their texts."""

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from deploy import rounds as pages
from deploy import state
from nomon import audit, public
from nomon.fetch import Reply, download_name, local
from nomon.sources import record
from nomon.sources.tasks import candidates_of, select_tasks
from nomon.versions import versions
from spec.codes import Refused
from spec.formats import DOMAINS, digest, encode
from spec.params import load
from spec.tasks import order
from tests import old_database, test_round, test_versions
from tests.test_native_tasks import _raw
from tests.test_round import ARCHIVE, VAL1_KP, VAL2_KP, RecordedChain
from tests.test_score import PARTS, bundle_of
from tests.test_sources_contract import _wheel_package
from tests.test_weights_sources import _st_blob

ROUNDS = Path(__file__).parent / "rounds"
CONTEXT = json.loads((ROUNDS / "localnet/context.json").read_bytes())
HEADS = [json.loads((ROUNDS / f"localnet/{n}/round.json").read_bytes()) for n in range(4)]
P, KNOWN = load("localnet"), versions("localnet")
NETWORK = {
    "genesis": CONTEXT["genesis"],
    "netuid": HEADS[0]["netuid"],
    "first_cutoff": HEADS[0]["cutoff_block"],
    "block_seconds": 12,
    "validators": [{"hotkey": CONTEXT["validators"][0]}],
    "miners": [{"hotkey": hotkey, "kind": "reference"} for hotkey in CONTEXT["team"]],
}


@pytest.fixture
def chain(monkeypatch):
    """The texts of the recorded validator, each beside those that it had put there before."""
    chain = RecordedChain(NETWORK, start_block=10_000)
    monkeypatch.setattr(chain, "owner_hotkey", lambda _: CONTEXT["rounds"][0]["owner"])
    texts = {}
    for seen in CONTEXT["rounds"]:
        for row in sorted(seen["commits"][0].values(), key=lambda row: row["block"]):
            texts[row["text"][2]] = ["raw", row["text"].encode().hex(), None]
            chain.set_commitment(row["block"], CONTEXT["validators"][0], list(texts.values()))
    return chain


@pytest.fixture
def publish(tmp_path, chain, monkeypatch):
    """The bundles of the recorded rounds are not in the repository; `test_bundles_...` has some of its own."""
    monkeypatch.setattr(public, "_bundles", lambda *_: CONTEXT["start"])
    source = tmp_path / "engine"
    shutil.copytree(ROUNDS / "localnet", source / "localnet")

    def run(downloads=None):
        return public.publish(
            "localnet", NETWORK, source, tmp_path / "own", tmp_path / "rounds", {}, tmp_path, chain, KNOWN, downloads
        )

    return run


def test_the_tree_has_all_that_the_readers_need(publish, tmp_path):
    assert publish() == [0, 1, 2, 3]
    base = tmp_path / "rounds/localnet"
    context = json.loads((base / "context.json").read_bytes())
    assert {key: context[key] for key in ("genesis", "team", "start")} == {
        key: CONTEXT[key] for key in ("genesis", "team", "start")
    }
    for head, made, seen in zip(HEADS, context["rounds"], CONTEXT["rounds"], strict=True):
        assert {name: row["text"] for name, row in made["commits"][0].items()} == {
            name: row["text"] for name, row in seen["commits"][0].items()
        }
        assert made["commits"][0]["result_committed"]["block"] <= head["cutoff_block"] + P["publish_block"]
        assert made["owner"] == seen["owner"]
    found = pages.played(tmp_path / "rounds", {})  # `materials` beside the network is no network
    assert {name: [r.head["round"] for r in played] for name, played in found.items()} == {"localnet": [0, 1, 2, 3]}
    assert audit.audit(base, 3, {})["shares"] == "ok"
    assert publish() == []


def test_before_the_first_round_the_pages_find_no_round(publish, tmp_path):
    shutil.rmtree(tmp_path / "engine/localnet")
    assert publish() == []
    assert pages.played(tmp_path / "rounds", {"localnet": NETWORK}) == {"localnet": []}


def test_a_round_that_is_out_only_gains_its_reading(publish, tmp_path):
    publish()
    source, target = tmp_path / "engine/localnet/3", tmp_path / "rounds/localnet/3"
    (source / "chain.json").write_text("[]")
    assert publish() == [3]
    assert (target / "chain.json").read_text() == "[]"
    (source / "chain.json").write_text("[1]")
    with pytest.raises(Refused, match="is published and would change"):
        publish()


def test_a_validator_that_does_not_count_yet_stops_nothing(publish, monkeypatch, tmp_path):
    first, second = ({"hotkey": hotkey} for hotkey in CONTEXT["validators"])
    monkeypatch.setitem(NETWORK, "validators", [first, second | {"from_round": 2}])
    with pytest.raises(Refused, match="round 2: the folders of the other validators"):
        publish()
    assert sorted(path.name for path in (tmp_path / "rounds/localnet").glob("[0-9]")) == ["0", "1"]
    assert len(json.loads((tmp_path / "rounds/localnet/context.json").read_bytes())["validators"]) == 1


def test_the_list_maker_signs_also_the_rounds_in_which_nobody_counts(publish, monkeypatch, tmp_path):
    first = CONTEXT["validators"][0]
    monkeypatch.setitem(NETWORK, "validators", [{"hotkey": first, "from_round": 9}])
    publish()
    assert json.loads((tmp_path / "rounds/localnet/context.json").read_bytes())["validators"] == [first]


def test_everybody_may_read_what_the_engine_wrote_for_itself(publish, tmp_path):
    """The engine runs with umask 0027, and the site is built by another user."""
    for path in (tmp_path / "engine").rglob("*"):
        path.chmod(0o750 if path.is_dir() else 0o640)
    publish()
    made = list((tmp_path / "rounds").rglob("*"))
    assert made and all(path.stat().st_mode & 0o007 == (5 if path.is_dir() else 4) for path in made)


def test_a_start_line_can_change_until_a_round_was_scored(publish, tmp_path, monkeypatch):
    empty = dict.fromkeys(("own", "plan_block", "runner", "selection_block", "selection_hash", "wasmtime"))
    void = encode(
        HEADS[0] | empty | {"files": {"records.json": digest("records", b"[]")}, "reason": "I_LIST", "state": "void"}
    )
    shutil.rmtree(tmp_path / "engine/localnet")
    folder = tmp_path / "engine/localnet/0"
    folder.mkdir(parents=True)
    (folder / "round.json").write_bytes(void)
    (folder / "round.sig").write_text(VAL1_KP.sign(bytes.fromhex(digest("round", void))).hex())
    (folder / "records.json").write_text("[]")
    monkeypatch.setitem(NETWORK, "validators", [{"hotkey": VAL1_KP.ss58_address}])
    assert publish() == [0]
    other = CONTEXT["start"] | {"native": "ab" * 32}
    monkeypatch.setattr(public, "_bundles", lambda *_: other)
    assert publish() == []
    assert json.loads((tmp_path / "rounds/localnet/context.json").read_bytes())["start"] == other


def test_a_start_line_stays_after_a_scored_round(publish, monkeypatch):
    publish()
    monkeypatch.setattr(public, "_bundles", lambda *_: CONTEXT["start"] | {"native": "ab" * 32})
    with pytest.raises(Refused, match="start lines are not those"):
        publish()


def test_a_missed_round_has_no_folder_and_an_empty_place(publish, tmp_path):
    shutil.rmtree(tmp_path / "engine/localnet/1")
    assert publish() == [0, 2, 3]
    rounds = json.loads((tmp_path / "rounds/localnet/context.json").read_bytes())["rounds"]
    assert [row is None for row in rounds] == [False, True, False, False]


def test_files_without_their_text_on_chain_stay_inside(publish, chain, tmp_path):
    chain.commit_history = chain.commit_history[:6]  # nothing from round 2 on
    with pytest.raises(Refused, match="round 2: the chain does not hold n1l"):
        publish()
    assert not (tmp_path / "rounds/localnet/2").exists()


def test_files_beside_another_text_on_chain_stay_inside(publish, chain, tmp_path):
    """The chain has a text of this kind for the round, but it names other files."""
    row = CONTEXT["rounds"][3]["commits"][0]["tasks_selected"]
    other = row["text"][:-64] + "ab" * 32
    chain.set_commitment(row["block"], CONTEXT["validators"][0], [["raw", other.encode().hex(), None]])
    with pytest.raises(Refused, match="round 3: the chain does not hold n1t"):
        publish()
    assert not (tmp_path / "rounds/localnet/3").exists()


def test_a_corrected_round_brings_the_results_that_were_on_chain(tmp_path):
    """Two validators disagree in one job, which the first one had got wrong, and both sign the corrected results."""
    net = test_round._network()
    first, second = ({"hotkey": key.ss58_address} for key in (VAL1_KP, VAL2_KP))
    chain: Any = RecordedChain(net | {"validators": [first, second]}, net["first_cutoff"])
    peers = test_round.MemoryPeers()
    chain.keeps = ARCHIVE
    maker = test_round._build_engine(tmp_path, chain, peers=peers)[0]
    other = test_round._build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="other")[0]
    normal = maker.job_runner

    def wrong_once(*args, **kwargs):
        maker.job_runner = normal
        pack, unpack = normal(*args, **kwargs)
        pack["output"]["size"] //= 2
        return pack, unpack

    maker.job_runner = wrong_once
    for block in ("list_block", "round_blocks", "start_block", "publish_block"):
        for _ in range(4):
            ends = maker.step(0), other.step(0)
        chain.advance_to(net["first_cutoff"] + P[block])
    for _ in range(4):
        ends = maker.step(0), other.step(0)
    assert ends == ("published", "published")
    engine, out = tmp_path / "v1", tmp_path / "rounds"
    starts = {row["dir"].name: row["dir"] for row in maker.cfg.start_bundles.values()}

    def publish():
        own = net | {"validators": [first]}
        return public.publish(
            "localnet", own, engine / "rounds", engine / "results", out, starts, tmp_path, chain, KNOWN
        )

    [kept] = (engine / "results/0").iterdir()
    raw = kept.read_bytes()
    kept.write_bytes(raw + b" ")
    with pytest.raises(Refused, match="is not what its name says"):
        publish()
    kept.unlink()
    with pytest.raises(Refused, match="round 0: the results behind the text on chain are missing"):
        publish()
    assert not (out / "localnet/0").exists()

    kept.write_bytes(raw)
    assert publish() == [0]
    base = out / "localnet"
    assert [file.name for file in (base / "results/0").iterdir()] == [f"{digest('results', raw)}.json"]
    signed = (base / "0/results.json").read_bytes()
    assert (base / f"results/0/{kept.name}").read_bytes() == raw != signed
    said = json.loads((base / "context.json").read_bytes())["rounds"][0]["commits"][0]["result_committed"]
    assert said["text"] == public.write_text("s", 0, public.tagged("seen", VAL1_KP.ss58_address, kept.stem))
    assert [r.head["round"] for r in pages.played(out, {})["localnet"]] == [0]
    assert publish() == []


def test_each_round_is_published_under_its_own_version_of_the_rules(tmp_path, monkeypatch):
    """The engine changes the rules between two rounds. A release that knows one version only publishes neither side of
    the change as if it were the other."""
    engine, _, chain, _ = old_database.engine(tmp_path, monkeypatch)
    pair, change = test_versions._both(engine.cfg.versions[0]), test_versions.STARTS
    engine = test_versions._restart(engine, pair)
    old_database.play(engine, chain, range(change + 1))
    chain.keeps = ARCHIVE
    net, cfg, out = engine.cfg.network, engine.cfg, tmp_path / "public"
    net = net | {"validators": [{"hotkey": cfg.validator_hotkey}]}
    monkeypatch.setattr(public, "_bundles", lambda *_: {})

    def publish(known):
        return public.publish("localnet", net, cfg.rounds_dir, cfg.results_dir, out, {}, tmp_path, chain, known)

    with pytest.raises(Refused, match=f"{change} has other rules than this release"):
        publish(pair[:1])
    assert publish(pair) == [change]
    said = [json.loads((out / f"localnet/{n}/round.json").read_bytes())["rules"] for n in (change - 1, change)]
    assert said == [version.rules for version in pair]


def test_a_changed_file_stays_inside(publish, tmp_path):
    (tmp_path / "engine/localnet/0/weights.json").write_text("[]")
    with pytest.raises(ValueError):
        publish()
    assert not (tmp_path / "rounds/localnet/0").exists()


def test_a_second_validator_is_not_left_out_silently(tmp_path, chain):
    two = NETWORK | {"validators": [{"hotkey": hotkey} for hotkey in CONTEXT["validators"]]}
    with pytest.raises(Refused, match="other validators"):
        public.publish("localnet", two, ROUNDS, tmp_path, tmp_path, {}, tmp_path, chain, KNOWN)


def test_bundles_and_start_lines_stand_among_the_materials(tmp_path):
    start = bundle_of(tmp_path / "start", "n", dict.fromkeys(PARTS, b"start"))
    entry = bundle_of(tmp_path / "entry", "n", dict.fromkeys(PARTS, b"entry"))
    first, second = (local(folder, None, P)[1] for folder in (start, entry))
    entry.rename(tmp_path / second)
    rows = [
        {"manifest": second, "mirror": None, "state": "admitted"},  # no network names a mirror at first
        {"manifest": "ab" * 32, "mirror": None, "state": "refused"},
    ]
    materials = tmp_path / "materials"
    materials.mkdir()
    found = public._bundles({"files": {"bundles": rows}}, {DOMAINS[1]: start}, tmp_path, materials, P)
    assert found == {DOMAINS[1]: first}
    assert {folder.name for folder in materials.iterdir()} == {first, second}


def test_only_files_that_may_be_passed_on_join_the_archive(tmp_path, monkeypatch):
    """Two tasks are drawn and two candidates passed over. A draw from the archive alone gives the same two tasks."""
    cutoff, half = 1_798_200_000, P["sample_bytes"] // 2 + 8
    web, rows = {}, []
    for name, licence, body in (
        ("free", "MIT", b"new"),
        ("closed", "LicenseRef-Closed", b"new"),
        ("same", "MIT", b"old"),
    ):
        old, new = (_wheel_package(name, "1.0.0", data, f"License-Expression: {licence}")[0] for data in (b"old", body))
        times: dict[str, Any] = {
            "published": cutoff + 1,
            "first_seen": cutoff + 2,
            "project_since": cutoff - 400 * 86_400,
        }
        row, blobs = _raw("pypi", name, old_blob=old, new_blob=new, **times)
        rows.append(row)
        web |= blobs
    rows = candidates_of(rows, cutoff, p=P)
    model = rows[0] | {"domain": "weights", "licence": "Apache-2.0", "platform": "any", "project": "huggingface:new"}
    model |= {"source": "huggingface", "version_new": "62" * 20, "version_old": "61" * 20}
    for side, letter in (("old", b"a"), ("new", b"b")):
        blob = _st_blob({"w": ("BF16", [half], letter * 2 * half)})
        address = f"https://huggingface.co/{side}/m/resolve/{letter.hex() * 20}/model.safetensors"
        web[address] = blob
        model[f"{side}_files"] = [[address, len(blob), hashlib.sha256(blob).hexdigest(), "stated"]]
    rows.append(model)
    kept, archive, folder = tmp_path / "kept", tmp_path / "source-cache", tmp_path / "round"
    for new in (kept, archive, folder):
        new.mkdir()

    def reply(data, path):
        path.write_bytes(data)
        return Reply(
            "https://cdn.example.org/?signature=secret", None, None, len(data), hashlib.sha256(data).hexdigest()
        )

    def download(address, path, *_, headers=None):
        first, last = (
            map(int, headers["Range"].removeprefix("bytes=").split("-")) if headers else (0, len(web[address]))
        )
        found, name = reply(web[address][first : last + 1], path), download_name(address, headers)
        shutil.copyfile(path, kept / name)
        (kept / f"{name}.json").write_bytes(encode(list(found)))
        return found

    def from_archive(address, path, *_, headers=None):
        name = download_name(address, headers) if headers else hashlib.sha256(web[address]).hexdigest()
        return reply((archive / name).read_bytes(), path)

    p = P | {"tasks_per_round": 1}
    hashes = (f"{number:064x}" for number in range(99))
    chosen = next(one for one in hashes if "free" in order(rows, one)["native"][-1]["project"])
    drawn = select_tasks(rows, chosen, cutoff, tmp_path / "draw", p=p, get=download)["tasks"]
    projects = {task["source"]: task["project"] for task in drawn["tasks"]}
    assert set(projects) == {"huggingface", "pypi"} and {row["code"] for row in drawn["passed"]} == {
        "T_SAME",
        "T_TERMS",
    }

    def archived(tasks):
        shutil.rmtree(archive)
        archive.mkdir()
        for name, value in (("tasks", {"tasks": tasks}), ("candidates", rows), ("round", {"selection_hash": chosen})):
            (folder / f"{name}.json").write_text(json.dumps(value))
        return public._sources(folder, kept, archive, p), {file.name for file in archive.iterdir()}

    left_out, names = archived(drawn["tasks"])
    assert left_out == [] and names
    assert not any(b"signature" in file.read_bytes() for file in archive.iterdir())
    assert not names & {sha for row in drawn["passed"] for _, _, sha, _ in row["old_files"] + row["new_files"]}
    mine = [row for row in rows if row["project"] in projects.values()]
    again = select_tasks(mine, chosen, cutoff, tmp_path / "again", p=p, get=from_archive)["tasks"]["tasks"]
    assert [task["new_tree_sha256"] for task in again] == [task["new_tree_sha256"] for task in drawn["tasks"]]

    # A closed licence or the terms of the source stop a drawn file too.
    everyone = [task["project"] for task in drawn["tasks"]]
    assert archived([task | {"licence": "LicenseRef-Closed"} for task in drawn["tasks"]]) == (everyone, set())
    terms = {name: record.terms_of(name) for name in projects}
    for one in terms.values():
        one["files"]["pass_on"] = False
    with monkeypatch.context() as patch:
        patch.setattr(record, "terms_of", terms.get)
        assert archived(drawn["tasks"]) == (everyone, set())

    # A file that the engine has lost or changed keeps its task out whole.
    address = next(row for row in mine if row["source"] == "pypi")["new_files"][0][0]
    (kept / download_name(address)).write_bytes(b"other")
    assert archived(drawn["tasks"])[0] == [projects["pypi"]]
    shutil.rmtree(kept)
    assert archived(drawn["tasks"]) == (everyone, set())


def test_the_original_files_stay_inside_unless_somebody_asks(publish, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(public, "_sources", lambda folder, kept, *_: asked.append(kept) or ["pypi:demo"])
    assert publish() == [0, 1, 2, 3]
    assert not asked and not (tmp_path / "rounds/source-cache").exists()
    shutil.rmtree(tmp_path / "rounds")
    assert publish(tmp_path / "downloads") == [0, 1, 2, 3] == publish(tmp_path / "downloads") + [0, 1, 2, 3]
    assert asked == [tmp_path / "downloads" / str(number) for number in range(4)]  # and none a second time


def test_what_the_programs_want_somebody_to_see_goes_out_without_details(tmp_path, monkeypatch, capsys):
    """Also when no round can go out: the file is how anybody hears of that."""
    engine, out = tmp_path / "engine.json", tmp_path / "rounds"
    note = {"code": "entry_unread", "detail": "@somebody /var/lib/secret", "level": "alert"}
    engine.write_text(json.dumps({"alerts": [note, note, note | {"code": "I_CHAIN", "round": 3}], "at": 7}))
    folders = [f"--{name}={tmp_path}" for name in ("rounds", "results", "bundles", "start")]
    files = [f"--engine={engine}", f"--publisher={tmp_path / 'none.json'}"]
    monkeypatch.setattr("sys.argv", ["public", "testnet", *folders, f"--out={out}", *files])
    monkeypatch.setattr(public, "Chain", lambda _: None)

    def refuses(*_):
        raise Refused("C_MISMATCH", "@somebody")

    monkeypatch.setattr(public, "publish", refuses)
    assert public.main() == 1 and not out.exists()  # there is no folder before the first round
    (out / "testnet").mkdir(parents=True)
    assert public.main() == 1
    raw = (out / "testnet/alerts.json").read_text()
    said = json.loads(raw)["programs"]
    assert "somebody" not in raw and "secret" not in raw
    assert said["engine"] == {
        "alerts": [{"code": "I_CHAIN", "round": 3}, {"code": "entry_unread", "round": None}],
        "at": 7,
    }
    assert said["publisher"] == {"alerts": [], "at": 0} and said["public"]["alerts"][0]["code"] == "C_MISMATCH"
    assert state.folders(out / "testnet") == []
