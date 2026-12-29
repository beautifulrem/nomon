"""A pause of new code (SEC-05): one domain, without a key, public, and over by itself."""

import json
import tomllib
from collections import Counter

import pytest

from nomon import pause
from nomon.receipts import verify_round_dir
from spec.codes import Refused
from spec.entries import cutoff_block, drand_round_at
from spec.formats import DOMAINS, write_text
from spec.params import load
from tests import test_round
from tests.test_links import ROOT
from tests.test_round import MINER1_KP, TO_PUBLISHED, _run_at

NETWORKS = {"testnet": {"block_seconds": 12, "first_cutoff": 1_000}, "local": {"block_seconds": 1}}
LONGEST = 72 * 3_600 // 12
ROW = {"network": "testnet", "domains": ["weights"], "from_block": 1_000, "until_block": 2_000, "reason": "a hole"}


def file(tmp_path, *rows):
    path = tmp_path / "pauses.toml"
    path.write_text("# a comment\n" + "".join(pause.text(row) for row in rows))
    return path


def test_the_pauses_of_the_repository_are_valid():
    pause.load()


def test_a_pause_holds_for_its_blocks_only_and_leaves_the_other_domains_alone(tmp_path):
    rows = pause.load(file(tmp_path, ROW), NETWORKS)
    held = {block: sorted(pause.paused(rows, "testnet", block)) for block in (999, 1_000, 1_999, 2_000, 10**9)}
    assert held == {999: [], 1_000: ["weights"], 1_999: ["weights"], 2_000: [], 10**9: []}
    assert pause.paused(rows, "local", 1_500) == {}
    assert pause.paused(rows, "testnet", 1_500)["weights"]["reason"] == "a hole"


def test_all_outside_code_can_be_paused(tmp_path):
    rows = pause.load(file(tmp_path, ROW | {"domains": sorted(DOMAINS)}), NETWORKS)
    assert set(pause.paused(rows, "testnet", 1_000)) == set(DOMAINS)


def test_a_second_pause_of_a_domain_needs_an_incident(tmp_path):
    again = ROW | {"from_block": 2_000, "until_block": 3_000}
    with pytest.raises(ValueError, match="incident"):
        pause.load(file(tmp_path, ROW, again), NETWORKS)
    shown = again | {"incident": "https://github.com/beautifulrem/nomon/issues/1"}
    rows = pause.load(file(tmp_path, ROW, shown), NETWORKS)
    assert list(pause.paused(rows, "testnet", 2_500)) == ["weights"]
    pause.load(file(tmp_path, ROW, again | {"domains": ["native"]}), NETWORKS)  # another domain, a first pause


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"until_block": 1_000 + LONGEST + 1}, "72 hours"),
        ({"until_block": 1_000}, "ends after it begins"),
        ({"until_block": 1_500.5}, "until_block"),
        ({"from_block": True}, "from_block"),
        ({"domains": []}, "domains"),
        ({"domains": ["weights", "weights"]}, "domains"),
        ({"domains": ["firefox"]}, "domains"),
        ({"network": "mainnet"}, "network"),
        ({"reason": " "}, "reason"),
        ({"incident": "see chat"}, "incident"),
        ({"for_ever": True}, "right form"),
    ],
)
def test_a_wrong_row_is_refused(tmp_path, change, said):
    with pytest.raises(ValueError, match=said):
        pause.load(file(tmp_path, ROW | change), NETWORKS)
    pause.load(file(tmp_path, ROW | {"until_block": 1_000 + LONGEST}), NETWORKS)


def test_the_command_writes_a_row_that_ends_by_itself(tmp_path, capsys):
    path = file(tmp_path)
    now = 5_000
    assert pause.add(path, NETWORKS, "testnet", ["weights"], 24, 'a "hole" in \\ the runner', None, now) == 0
    (row,) = tomllib.loads(path.read_text())["pause"]
    assert (row["from_block"], row["until_block"]) == (5_000, 5_000 + 7_200)
    assert row["reason"] == 'a "hole" in \\ the runner'
    assert path.read_text().startswith("# a comment\n")
    before = path.read_text()
    assert pause.add(path, NETWORKS, "testnet", ["weights"], 24, "again", None, now) == 1
    assert path.read_text() == before  # a refused row leaves the file as it was
    assert "incident" in capsys.readouterr().out
    assert not (ROOT / "pauses.toml").read_text().count("again")


def test_the_command_refuses_a_pause_in_which_no_list_closes(tmp_path, capsys):
    """A pause is asked for once a day, in the block in which the lists close. Between two of them it stops nothing."""
    path = file(tmp_path)
    closes = 1_000 + load("testnet")["list_block"]

    def add(hours, head):
        return pause.add(path, NETWORKS, "testnet", ["weights"], hours, "a hole", None, head)

    before = path.read_text()
    assert add(1, closes - 300) == 1  # it would end in the block in which they close, and that one is not in it
    assert f"No list closes before block {closes:,}. Take --hours 2" in capsys.readouterr().out
    assert add(1, closes + 1) == 1  # the next one is a day away
    assert "Take --hours 24" in capsys.readouterr().out
    assert path.read_text() == before
    assert add(2, closes - 300) == 0
    assert list(pause.paused(pause.load(path, NETWORKS), "testnet", closes)) == ["weights"]


# --- In the engine ---

OPENS = load("localnet")["sealed_rounds"]  # the round with which an entry of round 0 opens


def two_validators(tmp_path, monkeypatch, pauses):
    """Both know the same pauses, and one miner has entered in `native`. `run` holds what went to the runner."""
    chain, _, maker, other = test_round._two_validators(tmp_path)
    chain.keeps = test_round.ARCHIVE  # The rounds go by in jumps.
    first, p = chain.network["first_cutoff"], maker.cfg.p
    folder, url, hotkey = tmp_path / "miner", "https://m1.example.org/b", MINER1_KP.ss58_address
    manifest, _ = test_round._make_miner_bundle(folder, hotkey)
    pulse = drand_round_at(chain._time(cutoff_block(OPENS, first, p)) + 3)
    claim = write_text("r", "n", manifest, hotkey, url)
    chain.set_commitment(first - 1, hotkey, test_round._seal_and_open(chain, claim, pulse, monkeypatch))
    run = []

    def feed(cutoff, *_):
        return [row for name in ("android", "native") for row in test_round._make_candidates(cutoff, domain=name)]

    def check(*args, **kwargs):
        run.append("check")
        return test_round._fake_codec_checker()(*args, **kwargs)

    for engine in (maker, other):
        engine.source_feed, engine.codec_checker = feed, check
        engine.fetch_queue = test_round.FakeFetchQueue(engine.cfg.private_bundles, {url: folder})
        engine.cfg.reviewed.add(manifest)
        engine.cfg.pauses = lambda: pauses
    return chain, maker, other, run


def closing(number, domains):
    """A pause that holds in one block only: the one in which the lists of a round close."""
    p = load("localnet")
    closes = cutoff_block(number, 2000, p) + p["list_block"]
    row = {"network": "localnet", "domains": domains, "from_block": closes, "until_block": closes + 1}
    return [row | {"reason": "a hole"}]


def files_of(engine, number):
    folder = test_round._rdir(engine.store, number)
    verify_round_dir(folder, max_bytes=engine.cfg.p["max_round_file_bytes"])
    return {path.name: path.read_bytes() for path in folder.glob("*.json") if path.stem not in ("round", "measured")}


def test_a_paused_domain_runs_no_code_from_outside_and_the_others_go_on(tmp_path, monkeypatch):
    seen = {}
    for name, pauses in (("paused", closing(OPENS, ["native"])), ("open", [])):
        chain, maker, other, run = two_validators(tmp_path / name, monkeypatch, pauses)
        for number in range(OPENS + 2):
            for block in TO_PUBLISHED:
                for engine in (maker, other):
                    _run_at(engine, chain, number, block)
            files = files_of(maker, number)
            assert files == files_of(other, number), "two validators that see the same pause sign the same bytes"
            seen[name, number] = files | {"checks": len(run)}

    def rows(world, number, file, domain):
        found = json.loads(seen[world, number][file])
        return [row for row in (found["tasks"] if file == "tasks.json" else found) if row["domain"] == domain]

    during, after = OPENS, OPENS + 1
    assert rows("open", during, "tasks.json", "native") and seen["open", during]["checks"]
    assert not rows("paused", during, "tasks.json", "native") and not rows("paused", during, "results.json", "native")
    assert seen["paused", during]["checks"] == 0
    for file in ("tasks.json", "results.json"):
        assert rows("paused", during, file, "android") == rows("open", during, file, "android") != []
    [entry] = json.loads(seen["paused", during]["bundles.json"])
    assert (entry["state"], entry["reason"]) == ("fetched", None), "the entry waits, and nobody blames it"
    # It is over by itself: the entry comes in with the next lists, and its code runs on the tasks.
    [entry] = json.loads(seen["paused", after]["bundles.json"])
    assert entry["state"] == "admitted" and rows("paused", after, "tasks.json", "native")
    assert Counter(row["role"] for row in rows("paused", after, "results.json", "native"))["challenger"]


def test_a_round_in_which_all_is_paused_is_judged_and_published(tmp_path, monkeypatch):
    chain, maker, _, run = two_validators(tmp_path, monkeypatch, closing(0, sorted(DOMAINS)))
    monkeypatch.setattr(maker, "job_runner", lambda *_a, **_k: pytest.fail("no job in a round without tasks"))
    maker.cfg.network["validators"].pop()
    assert _run_at(maker, chain, 0, *TO_PUBLISHED) == "published"
    files = files_of(maker, 0)
    assert json.loads(files["tasks.json"])["tasks"] == json.loads(files["results.json"]) == run == []
    [event] = [e for e in maker.store.reconstruct_round(0)["events"] if e["code"] == "paused"]
    assert set(event["detail"]) == set(DOMAINS)


def test_a_validator_takes_no_lists_that_pass_over_a_pause(tmp_path, monkeypatch):
    chain, maker, other, _ = two_validators(tmp_path, monkeypatch, [])
    other.cfg.pauses = lambda: closing(0, ["native"])
    _run_at(maker, chain, 0, 0, "list_block")
    with pytest.raises(Refused, match="native is paused"):
        _run_at(other, chain, 0, 0, "list_block", "list_deadline_block")
