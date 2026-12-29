"""A change of the rules: the proposal, its replay, and the link to the frozen versions (INC-05, TST-06)."""

import hashlib
import json
import re
import subprocess
import tomllib
from datetime import date

import pytest

from nmip.check import SECTIONS, idle, known, misstated, problems, read, releases
from nmip.replay import replay
from spec.formats import rules_hash
from spec.params import PPM, RULES, load
from tests.test_checker import archive
from vectors import cases
from vectors.compare import stored
from vectors.make import HOTKEY


def _rules(folder, name, value):
    """rules.toml with one other value."""
    text, count = re.subn(rf"(\[param\.{name}\]\nvalue = )[\d_]+", rf"\g<1>{value}", RULES.read_text())
    assert count == 1
    path = folder / f"{name}-{value}.toml"
    path.write_text(text)
    return path


def test_a_replay_names_everybody_who_would_have_been_paid_differently(tmp_path):
    rounds = tmp_path / "rounds"
    archive(rounds)
    p = load("testnet")
    assert replay(rounds, None) == ({"differences": [], "rounds": 7, "v": 1}, True)

    # The same rules pay the same, also when only a comment changed and with it the hash.
    comment = tmp_path / "comment.toml"
    comment.write_text(RULES.read_text() + "# a comment\n")
    report, same = replay(rounds, comment)
    (only,) = report["replays"]
    assert same and report["rules"] == rules_hash(comment) != rules_hash()
    assert (only["paid_differently"], only["rounds"], only["unknown"]) == ({}, {}, None)

    # The record of the archive is worth the whole pool. When a full gain is four times as large, it is worth less.
    (only,) = replay(rounds, _rules(tmp_path, "full_gain_ppm", 4 * p["full_gain_ppm"]))[0]["replays"]
    loss = only["paid_differently"][HOTKEY]
    assert loss["after_ppm"] < loss["before_ppm"]
    first = min(only["rounds"])
    stored = json.loads((rounds / first / "weights.json").read_bytes())
    paid = {(plan["mechanism"], row[0]): row[1] for plan in stored for row in plan["rows"]}
    for mechanism, hotkey, before, after in only["rounds"][first]:
        assert paid[mechanism, hotkey] == before != after
    assert only["network"] == "testnet" and only["unknown"] is None


def test_a_replay_says_where_nobody_knows(tmp_path):
    """With a shorter seal the entry would have opened in a round whose tasks it never ran."""
    archive(tmp_path / "rounds")
    (only,) = replay(tmp_path / "rounds", _rules(tmp_path, "sealed_rounds", 2))[0]["replays"]
    assert only["unknown"]["from_round"] == 2 and only["unknown"]["because"]


def test_a_stored_round_that_comes_out_differently_fails_the_replay(tmp_path, monkeypatch):
    archive(tmp_path / "rounds")
    monkeypatch.setattr("spec.rewards.shares", lambda line, n, p: ({HOTKEY: PPM // 2}, PPM // 2))
    report, same = replay(tmp_path / "rounds", None)
    assert not same and any("weights differs" in row["problem"] for row in report["differences"])


# --- The proposals ---

NETWORK = {"testnet": {"block_seconds": 12, "first_cutoff": 1_000}}
WEEK = 50_400
OLD = {"from_round": 0, "rules": "aa" * 32, "scoring": 1, "spec": "cc" * 32}
NEW = {"from_round": 30, "rules": "bb" * 32, "scoring": 1, "spec": "cc" * 32}
ACTIVE = 1_000 + 30 * 7_200


def _proposal(folder, **changes):
    """An accepted proposal for version 2, in order unless `changes` says otherwise."""
    file = folder / "0001-replay.json"
    file.write_text(json.dumps({"rounds": changes.pop("rounds", 7), "rules": changes.pop("replayed", NEW["rules"])}))
    head = {
        "number": 1,
        "state": "accepted",
        "review": ACTIVE - 2 * WEEK,
        "accepted": ACTIVE - WEEK,
        "rules": NEW["rules"],
        "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
        "ends": 8,
        "text": "Because.",
        "more": "",
    } | changes
    (folder / "0001-example.md").write_text(
        f"""+++
number = {head["number"]}
title = "Example"
authors = ["somebody"]
state = "{head["state"]}"
updated = 2027-01-01
{head["more"]}
[rules]
version = 2
rules = "{head["rules"]}"
spec = "{NEW["spec"]}"
[replay]
file = "0001-replay.json"
sha256 = "{head["sha256"]}"
[blocks]
testnet = {{ review = {head["review"]}, accepted = {head["accepted"]} }}
[[ends]]
format = "manifest 1"
last_season = {{ testnet = {head["ends"]} }}
+++
"""
        + "".join(f"\n## {name}\n\n{head['text']}\n" for name in SECTIONS)
    )
    return problems(folder, {"1": OLD, "2": NEW}, NETWORK, [])


def test_the_proposals_of_this_repository_are_in_order():
    networks = tomllib.loads((RULES.parent / "networks.toml").read_text())
    assert problems(RULES.parent / "nmip", known(), networks, releases()) == misstated(releases()) == []
    head, text = read(RULES.parent / "nmip/template.md")
    assert head["state"] == "draft" and re.findall(r"^## (.*)$", text, re.MULTILINE) == list(SECTIONS)


def test_no_version_of_the_rules_goes_without_a_proposal(tmp_path):
    missing = ["version 2 of the rules has 0 accepted proposals, not one"]
    assert problems(tmp_path, {"1": OLD}, NETWORK, []) == []
    assert problems(tmp_path, {"1": OLD, "2": NEW}, NETWORK, []) == missing
    assert _proposal(tmp_path) == []
    assert _proposal(tmp_path, state="review") == missing
    assert _proposal(tmp_path) == []
    (tmp_path / "0002-again.md").write_text((tmp_path / "0001-example.md").read_text().replace("= 1\n", "= 2\n", 1))
    assert "version 2 of the rules has 2 accepted proposals, not one" in _proposal(tmp_path)


def test_rules_that_start_on_no_public_network_need_no_proposal(tmp_path):
    """A local chain may try new rules before anybody has agreed to them. Their first round on a public network, for all
    networks or for this one alone, needs the proposal."""
    released = [{"version": "0.0.1", "rules": 1, "last_season": {"testnet": 99}}]
    tried = NEW | {"from_round": None, "from_round_localnet": 0}
    assert problems(tmp_path, {"1": OLD, "2": tried}, NETWORK, released) == []
    for start in {"from_round": 30}, {"from_round_testnet": 30}:
        found = problems(tmp_path, {"1": OLD, "2": tried | start}, NETWORK, released)
        assert found[0] == "version 2 of the rules has 0 accepted proposals, not one"
        assert "starts on testnet in season 10" in found[1]


@pytest.mark.parametrize(
    ("changes", "says"),
    [
        ({"review": ACTIVE - 2 * WEEK + 1}, "50399 blocks of review"),
        ({"review": ACTIVE - 3 * WEEK, "accepted": ACTIVE - WEEK + 1}, "less than 50400 blocks after its acceptance"),
        ({"rules": "dd" * 32}, "other hashes for this version"),
        ({"replayed": "dd" * 32}, "the replay ran with other rules"),
        ({"sha256": "dd" * 32}, "the replay has another hash"),
        ({"rounds": 0}, "the replay judged no round"),
        ({"review": '""'}, "not readable"),
        ({"text": ""}, "nothing under 'Motivation'"),
        ({"ends": 7}, "ends without a season of notice"),
        ({"state": "rejected"}, "the reason is missing"),
        ({"state": "done"}, "unknown state"),
        ({"number": 2}, "its number is not 1"),
        ({"more": 'reasons = ""'}, "unknown keys"),
        ({"more": "="}, "not readable"),
    ],
)
def test_a_proposal_that_is_not_in_order_is_named(tmp_path, changes, says):
    assert any(says in what for what in _proposal(tmp_path, **changes))


def test_a_format_gets_its_season_of_notice_also_without_new_rules(tmp_path):
    def ends(last):
        _proposal(tmp_path, ends=last)
        page = tmp_path / "0001-example.md"
        page.write_text(re.sub(r"\[rules\].*(?=\[blocks\])", "", page.read_text(), flags=re.DOTALL))
        return problems(tmp_path, {"1": OLD}, NETWORK, [])

    assert ends(8) == []
    assert ends(7) == ["0001-example.md: testnet: manifest 1 ends without a season of notice"]


def test_new_rules_wait_until_every_older_release_has_ended(tmp_path):
    """A validator that is never upgraded knows one thing about the future: its own last season. Here a season has 3
    rounds, so the new rules begin with season 10."""
    folder, table = tmp_path, {"1": OLD, "2": NEW}
    assert _proposal(folder) == []

    def said(rules, last):
        return problems(folder, table, NETWORK, [{"version": "0.0.1", "rules": rules, "last_season": last}])

    assert said(1, {"testnet": 9}) == said(2, {"testnet": 10}) == said(1, {"testnet": -1}) == []
    assert said(1, {}) == ["nmip/releases.toml: 0.0.1 does not say when it ends on testnet"]
    assert said(1, {"testnet": 10}) == [
        "version 2 of the rules starts on testnet in season 10, and release 0.0.1 pays by older rules until season 10 ends"
    ]


def test_the_list_of_releases_says_what_the_tags_say(tmp_path):
    def git(*command):
        who = ("-c", "user.name=a", "-c", "user.email=a@example.org", "-c", "commit.gpgsign=false")
        subprocess.run(["git", "-C", tmp_path, *who, *command], check=True, capture_output=True)

    def said(*published):
        return misstated(list(published), tmp_path)

    git("init")
    (tmp_path / "networks.toml").write_text("[testnet]\nlast_season = 6\n")
    (tmp_path / "rules.toml").write_text("[meta]\nversion = 1\n")
    git("add", ".")
    git("commit", "-m", "release")
    release = {"version": "0.0.1", "rules": 1, "last_season": {"testnet": 6}}
    assert said() == said(release) == []
    git("tag", "v0.0.1")
    wrong = ["nmip/releases.toml: v0.0.1 has rules 1 and ends with {'testnet': 6}"]
    assert said(release) == said(release | {"last_season": {"testnet": 6, "mainnet": -1}}) == []
    assert said() == said(release | {"rules": 2}) == said(release | {"last_season": {"testnet": 7}}) == wrong


def test_an_idle_proposal_gets_a_warning(tmp_path):
    _proposal(tmp_path, state="draft")
    assert idle(tmp_path, date(2027, 3, 31)) == []
    assert idle(tmp_path, date(2027, 4, 1)) == ["0001-example.md"]


def test_a_stored_round_is_weighed_by_the_domains_of_its_own_rules(tmp_path, monkeypatch):
    archive(tmp_path)
    *_, last = stored(tmp_path)
    monkeypatch.setitem(cases.WEIGHTS, rules_hash(), {"native": 100_000, "android": 450_000, "weights": 450_000})
    ((_, paid, _),) = [row for row in cases.replay(last["in"])["weights"][0]["rows"] if row[0] == HOTKEY]
    ((_, before, _),) = [row for row in last["out"]["weights"][0]["rows"] if row[0] == HOTKEY]
    assert paid < before
