"""History, alerts and the status page P6 (OBS-04, WEB-03), with faults that we plant in what the monitor saw."""

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from itertools import pairwise
from textwrap import dedent

import pytest

from deploy import status
from tests import test_monitor as chain
from tests.test_links import ROOT

MINUTES = 15  # from one look to the next, as .github/workflows/monitor.yml works
OLD = ([4_700], [4_700])


class GitHub:
    """The issues of a repository, as far as `gh api` is asked for them."""

    def __init__(self):
        self.issues, self.calls, self.now = [], [], 0

    def __call__(self, place, *arguments):
        self.calls.append((place, *arguments))
        fields = [value for flag, value in pairwise(arguments) if flag == "-f"]
        given = dict(field.split("=", 1) for field in fields)
        if "?" in place:
            state = "closed" if "state=closed" in place else "open"
            assert place == f"repos/owner/nomon/issues?labels=monitor&state={state}&per_page=100"
            return json.dumps([issue for issue in self.issues[::-1] if issue["state"] == state])
        if place.endswith("/issues"):
            assert given["labels[]"] == "monitor" and given["assignees[]"] == "owner"
            number = len(self.issues) + 1
            made = {"number": number, "state": "open", "created_at": f"{datetime.fromtimestamp(self.now, UTC):%FT%TZ}"}
            self.issues.append(made | {"title": given["title"], "body": given["body"]})
        elif place.endswith("/comments"):
            self.issues[int(place.split("/")[-2]) - 1]["comment"] = given["body"]
        else:
            self.issues[int(place.split("/")[-1]) - 1]["state"] = given["state"]
        return "{}"

    def open(self):
        return [issue["title"] for issue in self.issues if issue["state"] == "open"]


class Looks:
    """One look after the other, with the page and the issues that they leave."""

    def __init__(self, folder):
        self.folder, self.github = folder, GitHub()

    def __call__(self, one, two, **more):
        look = chain.look(one, two, **more)
        self.github.now = max(self.github.now, look["time"] + 40)  # the issue comes a little after the look
        done = status.record(self.folder, look, clock=lambda: self.github.now)
        if done is not None:
            status.alert(*done, "owner/nomon", self.github)
        return self.github.open()


@pytest.fixture
def seen(tmp_path):
    return Looks(tmp_path)


def end(head, sent=OLD, **more):
    return chain.Endpoint(head, sent, **more)


def test_a_stopped_validator_is_raised_within_two_tempos_and_only_once(seen):
    """The validator stops right after a sending, and the looks come in the worst step to it."""
    step, stopped, raised = MINUTES * 60 // chain.STEP, 4_700, []
    for head in range(stopped + 1, stopped + 1_500, step):
        if seen(end(head), end(head + 2)):
            raised.append(head)
    assert raised[0] - stopped <= 2 * chain.TEMPO - 2 * step  # and two looks could have been missed
    assert len(seen.github.issues) == 1  # not one for each look
    (issue,) = seen.github.issues
    assert issue["title"] == "Monitor: weights" and "4,700" in issue["body"] and chain.VALIDATOR in issue["body"]
    assert seen(end(6_401, ([4_700, 6_390], [4_700, 6_390])), end(6_401, ([4_700, 6_390], [4_700, 6_390]))) == []
    assert seen.github.issues[0]["comment"].startswith("All clear")


def test_a_job_that_is_hours_late_says_what_one_in_time_says(seen):
    fresh = ([4_700, 7_600], [4_700, 7_600])
    assert seen(end(4_800), end(4_800)) == []
    assert seen(end(7_701, fresh), end(7_701, fresh)) == []  # ten hours nobody looked, and the weights are fresh
    assert 'class="partly"' in (seen.folder / "index.html").read_text()  # the hole itself is told
    late = end(12_000, fresh)
    assert seen(late, late) == ["Monitor: weights"]


def test_a_run_that_is_repeated_raises_nothing_twice(seen):
    late = end(5_301)
    assert seen(late, late) == ["Monitor: weights"]
    history = (seen.folder / "history.jsonl").read_text()
    assert seen(late, late) == ["Monitor: weights"]
    assert (seen.folder / "history.jsonl").read_text() == history and len(seen.github.issues) == 1
    # A run died after it had raised the issue and before it kept its history.
    for path in seen.folder.iterdir():
        path.unlink()
    assert seen(late, late) == ["Monitor: weights"] and len(seen.github.issues) == 1
    assert seen(end(4_800), end(4_800)) == ["Monitor: weights"]  # an older look arrives late: it closes nothing


def test_an_issue_that_the_owner_closed_stays_closed_until_the_fault_is_over(seen):
    dead = OSError("no route")
    assert seen(end(5_301), end(5_301)) == ["Monitor: weights"]
    seen.github.issues[0]["state"] = "closed"
    assert seen(end(5_376), end(5_376)) == []
    assert seen(dead, dead, now=5_451) == []  # nobody could see whether it was over
    assert seen(end(5_526), end(5_526)) == [] and len(seen.github.issues) == 1
    fresh = ([4_700, 5_590], [4_700, 5_590])
    assert seen(end(5_601, fresh), end(5_601, fresh)) == []
    assert seen(end(6_101, fresh), end(6_101, fresh)) == ["Monitor: weights"]  # late again, and that is a new fault
    assert len(seen.github.issues) == 2


def test_endpoints_that_fail_raise_nothing_about_the_validator(seen):
    dead = OSError("no route")
    assert seen(dead, end(4_800)) == []
    assert seen(end(4_701), end(4_900)) == []  # one stands still
    assert seen(dead, dead, now=5_400) == []  # it may be our own way to them, so the second look decides
    assert seen(dead, dead, now=5_490) == ["Monitor: chain"]
    assert "cannot see the validator" in seen.github.issues[0]["body"]
    assert seen(end(5_580, ([5_570], [5_570])), dead) == []


def test_one_dead_endpoint_is_told_at_once_and_raised_after_an_hour(seen):
    dead, hour = OSError("no route"), 3_600 // chain.STEP
    assert seen(end(4_700), end(4_700)) == []
    for head in 4_710, 4_800, 4_710 + hour - 1:
        assert seen(dead, end(head)) == []  # the other one still shows us everything
    text = (seen.folder / "index.html").read_text()
    assert "Something does not answer" in text and "Everything that we look at" not in text
    assert seen(dead, end(4_710 + hour)) == [f"Monitor: endpoint {chain.ONE}"]
    assert seen(end(5_100), end(5_100)) == []
    assert "Everything that we look at" in (seen.folder / "index.html").read_text()


def test_an_open_alert_stays_open_while_nobody_can_see(seen):
    assert seen(end(5_301), end(5_301)) == ["Monitor: weights"]
    dead = OSError("no route")
    assert seen(dead, dead, now=5_400) == ["Monitor: weights"]
    assert seen(end(5_501, fork="ff"), end(5_501)) == ["Monitor: weights", "Monitor: chain"]


def test_two_endpoints_that_disagree_are_raised_at_once(seen):
    assert seen(end(4_801), end(4_803, fork="ff")) == ["Monitor: chain"]


def test_no_weights_are_a_fault_only_after_the_first(seen):
    none = ((), ())
    assert seen(end(4_600, none), end(4_600, none)) == []
    assert "No weights yet" in (seen.folder / "index.html").read_text()
    assert seen(end(4_800), end(4_800)) == []
    assert seen(end(4_900, none), end(4_900, none)) == ["Monitor: weights"]
    gone = end(4_950, keys=("hot-0",))
    assert seen(gone, gone) == ["Monitor: weights"]


def test_a_mechanism_that_gets_its_first_weights_later_has_lost_none(seen):
    first = ([4_700], ())
    assert seen(end(4_710, first), end(4_710, first)) == []
    assert seen(end(4_785, first), end(4_785, first)) == []
    assert seen(end(4_790, ([4_700], [4_788])), end(4_790, ([4_700], [4_788]))) == []
    for head in (4_800, 4_810):  # the second look has to remember it as well as the first
        assert seen(end(head, first), end(head, first)) == ["Monitor: weights"]
    (issue,) = seen.github.issues
    assert "mechanism 1: there were weights in block 4,788, and now there are none" in issue["body"]


def test_a_dead_page_has_to_be_dead_twice(seen, monkeypatch):
    pages = {"site": "https://a.example/"}
    for head, there, wanted in (4_710, True, []), (4_720, False, []), (4_730, False, ["Monitor: page site"]):
        monkeypatch.setattr(chain.monitor, "download", chain.web({pages["site"]: b"x"} if there else {}))
        assert seen(end(head), end(head), pages=pages) == wanted
    history = [json.loads(line) for line in (seen.folder / "history.jsonl").read_text().splitlines()]
    kinds = [status.days(history[:looks], history[looks - 1]["time"])[-1][1] for looks in (1, 2)]
    assert kinds[0] != "fault" and kinds[1] == "fault", "a fault of ours makes the day red at the first look"
    text = (seen.folder / "index.html").read_text()
    assert "Something does not answer" in text
    assert status.when(chain.T0 + chain.STEP * 4_710) in text  # when it answered last


@pytest.fixture
def rounds(seen, monkeypatch, tmp_path_factory):
    """Look at a block, with fresh weights, while the host of the round files has these files."""

    def at(head, files):
        monkeypatch.setattr(chain.monitor, "download", chain.web(files))
        fresh = end(head, ([head - 50], [head - 50]))
        return seen(fresh, fresh, rounds=chain.ROUNDS)

    return at


def test_a_dead_test_file_of_a_source_is_told_at_once_and_raised_after_an_hour(seen, monkeypatch):
    urls = [f"https://a.example/{name}" for name in ("good", "dead")]
    fresh, table = ([4_700, 5_060], [4_700, 5_060]), {urls[0]: b"hello"}
    monkeypatch.setattr(chain.monitor, "download", chain.web(table))
    for minutes, raised in ((0, False), (15, False), (60, True)):
        head = end(5_100 + minutes * 60 // chain.STEP, fresh)
        assert seen(head, head, canaries=urls) == ([f"Monitor: canary {urls[1]}"] if raised else [])
        page = (seen.folder / "index.html").read_text()
        assert "does not come: F_UNREACHABLE: status 404" in page
        assert page.count('<td class="good state">comes</td>') == 1
    assert "a.example" in seen.github.issues[0]["body"] and "status 404" in seen.github.issues[0]["body"]
    table[urls[1]] = b"back"
    head = end(5_500, fresh)
    assert seen(head, head, canaries=urls) == []


def test_a_late_round_is_raised_at_once_and_closed_when_it_is_there(seen, rounds, tmp_path):
    four, five = (chain.published(number, tmp_path / "rounds") for number in (4, 5))
    assert rounds(chain.due_at(5), four) == []
    assert rounds(chain.due_at(5) + 1, four) == ["Monitor: round"]
    assert "Round 5 is due and not published. The newest is round 4." in seen.github.issues[0]["body"]
    assert rounds(chain.due_at(5) + 80, four | five) == []


@pytest.mark.parametrize("spoil", ["missing", "differ"])
def test_wrong_files_of_a_round_are_raised_at_the_second_look(seen, rounds, tmp_path, spoil):
    files = chain.published(4, tmp_path / "rounds")
    records = f"{chain.ROUNDS}/4/records.json"
    wrong = files | {records: files[records] + b" "}
    if spoil == "missing":
        del wrong[records]
    head = chain.due_at(4) + 1
    assert rounds(head, wrong) == []
    assert f"its records are {spoil}" in (seen.folder / "index.html").read_text()
    assert rounds(head + 75, wrong) == ["Monitor: files"]
    assert "`records.json` of round 4" in seen.github.issues[0]["body"]
    assert rounds(head + 150, files) == []


def test_a_dead_host_of_the_round_files_is_raised_once_it_had_shown_a_round(seen, rounds, tmp_path):
    files, head = chain.published(4, tmp_path / "rounds"), chain.due_at(4) + 1
    assert rounds(head, {}) == rounds(head + 10, {}) == []  # no round was there yet
    assert "none published so far" in (seen.folder / "index.html").read_text()
    assert rounds(head + 20, files) == []
    assert rounds(head + 75, {}) == []  # the way to it can fail as well, so the second look decides
    for more in (150, 225):
        assert rounds(head + more, {}) == ["Monitor: round files"]
    assert "The newest that we saw was round 4" in seen.github.issues[0]["body"]
    text = (seen.folder / "index.html").read_text()
    assert "none published so far" not in text and "cannot be read; round 4 was the last" in text
    assert rounds(head + 300, files) == []


def test_the_alerts_of_the_programs_reach_a_person_and_end(seen, monkeypatch):
    head, issue = iter(range(4_800, 4_900, 10)), "Monitor: alert engine entry_unread"

    def after(pages):
        block = next(head)
        monkeypatch.setattr(chain.monitor, "download", chain.web(pages))
        return seen(end(block), end(block), rounds=chain.ROUNDS)

    now = chain.look(end(4_800), end(4_800))["time"]
    assert after({}) == []  # before the first round there is no file
    assert after(chain.alerts(now, "entry_unread")) == [issue]  # at the first look
    assert "reports entry_unread" in (seen.folder / "index.html").read_text()
    assert json.loads((seen.folder / "history.jsonl").read_text().splitlines()[-1])["short"] == [issue[9:]]
    assert after(chain.alerts(now, "entry_unread", "round_differs")) == [issue, "Monitor: alert engine round_differs"]
    assert after(chain.alerts(now)) == []
    old = chain.alerts(now - 5 * 3600)
    assert after(old) == [] and after(old) == ["Monitor: program engine"]
    assert after({}) == ["Monitor: program engine"]
    assert after({}) == ["Monitor: program engine", "Monitor: programs"]
    assert after(chain.alerts(now)) == []


def test_a_wrong_pause_file_is_told_and_raised(seen, monkeypatch):
    def wrong():
        raise ValueError("pauses.toml, pause 1: a pause has a reason")

    monkeypatch.setattr(chain.monitor, "load_pauses", wrong)
    assert seen(end(4_800), end(4_800)) == []
    assert "Nobody can say which domains are paused" in (seen.folder / "index.html").read_text()
    assert seen(end(4_810), end(4_810)) == ["Monitor: pauses"]
    monkeypatch.undo()
    assert seen(end(4_820), end(4_820)) == []


def test_an_unknown_program_of_the_chain_is_raised_at_once_and_closed_when_we_have_checked_it(seen, monkeypatch):
    new = max(chain.CHECKED_RUNTIMES) + 1
    assert seen(end(4_800, runtime=new), end(4_800, runtime=new)) == ["Monitor: runtime"]
    assert f"spec_version {new}" in seen.github.issues[0]["body"]
    text = (seen.folder / "index.html").read_text()
    assert "The chain runs a new program" in text and "does not answer" not in text.split("<table>")[0]
    dead = OSError("no route")
    assert seen(dead, dead, now=4_810) == ["Monitor: runtime"], "a look that saw no chain closes nothing"
    monkeypatch.setattr(chain.monitor, "CHECKED_RUNTIMES", (new,))
    assert seen(end(4_820, runtime=new), end(4_820, runtime=new)) == []


def test_without_the_switch_nothing_is_sent():
    said = status.alert({"weights": "late", "chain": None}, {"weights"}, {}, "owner/nomon")
    assert said == ["raise weights: late"]


def test_a_look_that_is_still_to_come_is_refused(seen):
    fresh = ([4_700, 4_790], [4_700, 4_790])
    seen(end(4_800, fresh), end(4_800, fresh))
    before = {path.name: path.read_text() for path in seen.folder.iterdir()}
    early = chain.look(end(4_900, fresh), end(4_900, fresh))
    with pytest.raises(SystemExit, match="still to come"):
        status.record(seen.folder, early, clock=lambda: early["time"] - 1_200)
    assert {path.name: path.read_text() for path in seen.folder.iterdir()} == before


def test_what_a_wrong_clock_left_behind_does_not_stop_the_next_look(seen):
    """Such a look is newer than every true one, so its good news would stay on the page."""
    fresh = ([4_700, 5_890], [4_700, 5_890])
    seen(end(4_700), end(4_700))
    seen(end(5_900, fresh), end(5_900, fresh))
    assert "Weights are fresh" in (seen.folder / "index.html").read_text()
    look = chain.look(end(5_200), end(5_200))
    done = status.record(seen.folder, look, clock=lambda: look["time"])
    assert done and "weights" in done[1], "a true look counts, and it says that the weights are late"
    assert "Weights are late" in (seen.folder / "index.html").read_text()
    times = [json.loads(line)["time"] for line in (seen.folder / "history.jsonl").read_text().splitlines()]
    assert times == [chain.T0 + chain.STEP * 4_700, look["time"]]


@pytest.mark.parametrize(
    "left", ["", "{", "[]", "null", "{}", "\xff", '{"look": {"time": 1}, "good": null, "seen": [], "had": []}']
)
def test_a_state_that_cannot_be_read_is_made_anew(seen, left):
    """An empty file stopped the program, and the old page stayed. And what it forgets must not silence a new fault."""
    assert seen(end(5_301), end(5_301)) == ["Monitor: weights"]
    fresh = ([4_700, 5_390], [4_700, 5_390])
    assert seen(end(5_400, fresh), end(5_400, fresh)) == []
    (seen.folder / "state.json").write_bytes(left.encode("latin-1"))  # "\xff" is no UTF-8
    assert seen(end(6_000, fresh), end(6_000, fresh)) == ["Monitor: weights"], "the closed issue is from an older fault"
    assert "Weights are late" in (seen.folder / "index.html").read_text()
    assert json.loads((seen.folder / "state.json").read_text())["good"]["block"] == 5_999


def test_a_good_look_of_an_older_program_goes_and_the_rest_stays(seen):
    """It may lack what the page reads today, and a page without an answer of the chain is made from it."""
    fresh = ([4_700, 4_790], [4_700, 4_790])
    seen(end(4_800, fresh), end(4_800, fresh))
    path = seen.folder / "state.json"
    state = json.loads(path.read_text())
    del state["good"]["round"]
    path.write_text(json.dumps(state))
    dead = OSError("no route")
    seen(dead, dead, now=4_810)
    after = json.loads(path.read_text())
    assert after["good"] is None
    assert after["had"] == state["had"] and after["seen"].keys() >= state["seen"].keys(), "or a fault stays silent"


def test_a_line_of_the_history_that_cannot_be_read_is_left_out(seen, capsys):
    seen(end(4_800), end(4_800))
    seen(end(4_900), end(4_900))
    path = seen.folder / "history.jsonl"
    first, second = path.read_bytes().splitlines()
    row = json.loads(second)
    lacking = [json.dumps({name: row[name] for name in row if name != key}).encode() for key in row if key != "short"]
    wrong = [json.dumps(row | {key: value}).encode() for key, value in [("faults", 5), ("age", "1"), ("time", "1")]]
    broken = [second[:40], b"[]", b"5", b"\xff\xfe", b'{"time": 1}', *lacking, *wrong]
    path.write_bytes(b"\n".join([first, *broken, b""]))
    seen(end(5_000), end(5_000))
    assert [json.loads(line)["block"] for line in path.read_text().splitlines()] == [4_799, 4_999]
    assert capsys.readouterr().out.count("left out") == len(broken), "it is said, because a look is lost"


# --- The page ---


def test_the_page_needs_nobody_and_says_its_age(seen):
    seen(end(4_800), end(4_800), pages={})
    text = (seen.folder / "index.html").read_text()
    moment = chain.T0 + chain.STEP * 4_800
    assert f'data-checked="{moment}"' in text
    # Without JavaScript nothing changes the headline, so it says itself up to when it counts.
    looked, until = status.when(moment), status.when(moment + 3_600)
    assert f"<h1>Weights are fresh <small>looked at {looked}, stale after {until}</small></h1>" in text
    assert f'<th scope="col">State at {looked}</th>' in text
    assert "fresh: 99 blocks old, from block 4,700" in text
    assert "have no public address yet" in text and "none published so far" in text
    assert not re.findall(r'(?:src|srcset|action)=|@import|url\(|<link(?! rel="icon" href="data:,")', text)  # WEB-06


def test_nothing_from_outside_becomes_part_of_the_page(seen, monkeypatch):
    monkeypatch.setattr(chain.monitor, "download", chain.web({}))
    seen(end(4_800), end(4_800), pages={"<b>x": 'https://a.example/"><script>'})
    text = (seen.folder / "index.html").read_text()
    assert "<b>x" not in text and text.count("<script>") == 1


def test_a_look_that_sees_nothing_keeps_the_last_good_one_with_its_time(seen):
    seen(end(4_800), end(4_800))
    dead = OSError("no route")
    seen(dead, dead, now=4_900)
    text = (seen.folder / "index.html").read_text()
    assert "We cannot see the chain" in text and "from block 4,700" in text
    assert status.when(chain.T0 + chain.STEP * 4_800) in text


@pytest.mark.parametrize("why", ["unseen", "differ"])
def test_what_the_chain_does_not_tell_now_is_unknown(seen, rounds, tmp_path_factory, why):
    """DSH-03, DOC-09: neither the weights nor the round of the last good look stand there as if they were new."""
    due = chain.due_at(4) + 1
    rounds(due, chain.published(4, tmp_path_factory.mktemp("rounds")))
    assert (seen.folder / "index.html").read_text().count('class="good state">fresh') == 2
    dead = OSError("no route")
    ends = (dead, dead) if why == "unseen" else (end(due + 10), end(due + 10, fork="f"))
    seen(*ends, now=due + 10, rounds=chain.ROUNDS)
    text = (seen.folder / "index.html").read_text()
    then = f"unknown. At {status.when(chain.T0 + chain.STEP * due)}: "
    assert text.count(f'<td class="dim state">{then}fresh: ') == 2
    assert f'<td class="dim state">{then}round 4 is published' in text
    assert 'good state">fresh' not in text and 'good state">round' not in text
    assert "Last read at final block" in text


@pytest.mark.skipif(shutil.which("node") is None, reason="node runs the script of the page")
@pytest.mark.parametrize(
    ("minutes", "stale"), [(0, False), (5, False), (60, False), (62, True), (600, True), (-30, True)]
)
def test_the_page_turns_stale_by_itself(minutes, stale):
    program = f"""
    const made = {{}}, make = () => ({{hidden: true, textContent: "", classes: [],
      dataset: {{checked: "1000"}}, classList: {{add(name) {{ made.body.classes.push(name); }}}}}});
    for (const name of ["body", "h1", "age", "stale"]) made[name] = make();
    made.words = {{hidden: false}};
    globalThis.document = {{body: made.body, querySelector: () => made.h1, getElementById: (id) => made[id]}};
    Date.now = () => (1000 + {minutes} * 60) * 1000;
    globalThis.setInterval = () => 0;
    {status.SCRIPT}
    console.log(JSON.stringify([made.body.classes, made.h1.textContent, made.stale.hidden, made.words.hidden, made.age.textContent]));
    """
    said = json.loads(subprocess.check_output(["node", "-e", program], text=True, timeout=30))
    age = f", {minutes} minutes ago" if minutes < 120 else f", {minutes // 60} hours ago"
    age = age if minutes >= 0 else ", and your clock is behind that"
    assert said == ([["stale"], "This page is stale", False, True, age] if stale else [[], "", True, False, age])


def test_a_day_without_a_look_is_not_a_good_day():
    day = 86_400
    row = {"block": 1, "chain": "ok", "age": 5, "faults": [], "short": []}
    looks = [row | {"time": 10 * day + at * 1_080} for at in range(80)]  # a whole day, one look every 18 minutes
    looks += [row | {"time": 12 * day + at * 1_080} for at in range(20)]  # then 18 hours of nothing
    looks += [row | {"time": 13 * day + at * 1_080, "faults": ["weights"] if at == 3 else []} for at in range(80)]
    told = {name: kind for name, kind, _ in status.days(looks, 14 * day - 1)}
    assert list(told.values())[-5:] == ["unwatched", "ok", "unwatched", "partly", "fault"]
    assert len(told) == 90


def test_the_calendar_says_the_same_in_words():
    """Colour alone tells nothing to somebody who does not see it, and the grid is not read aloud."""
    kinds = ["unwatched"] * 3 + ["ok", "fault", "unwatched", "partly", "ok"]
    notes = status._notes([(f"2026-12-0{n}", kind, f"said {n}") for n, kind in enumerate(kinds, 1)])
    assert "2 had no fault, 1 had a fault, 1 had a hole, and on 4 nobody looked." in notes
    assert re.findall(r"<li>(.*?)</li>", notes) == [
        "2026-12-01 to 2026-12-03: nobody looked",
        "2026-12-04: no fault",
        "2026-12-05: said 5",
        "2026-12-06: nobody looked",
        "2026-12-07: said 7",
        "2026-12-08: no fault",
    ]
    assert all(status.SIGNS.values()) and len(set(status.SIGNS.values())) == len(status.SIGNS), "each kind has its sign"


def test_looks_that_saw_nothing_do_not_say_that_there_are_no_weights(seen):
    seen(OSError("no route"), OSError("no route"), now=4_800)
    page = (seen.folder / "index.html").read_text()
    assert "The chain could not be read yet." in page
    assert "No look could judge weights so far." in page and "there are none" not in page


def test_the_page_fits_a_phone_and_leaves_a_reader_in_peace(seen):
    """The names of faults hold long addresses. Without a break one of them makes the whole page wider than a phone.
    And a page that loads itself again takes the place away from somebody who listens to it."""
    seen(end(4_800), end(4_800))
    page = (seen.folder / "index.html").read_text()
    assert re.search(r"^body \{[^}]*overflow-wrap: anywhere", page, re.MULTILINE)
    assert '<div class="wide" role="group" tabindex="0" aria-label="What we see from outside">' in page
    assert "repeat(30, minmax(0, 1fr))" in page and "repeat(15, minmax(0, 1fr))" in page, "a sign may not widen a day"
    assert 'http-equiv="refresh"' not in page and '<a href="index.html">Load the page again</a>' in page


def test_a_look_that_was_cut_off_still_counts_with_its_first_part(runner, tmp_path):
    program = step("look", "Read the chain, the round files and the pages")
    output = tmp_path / "output"
    for body, code, said in (
        ("""echo '{"a":1}'; echo '{"a":2}'""", 0, '{"a":2}'),
        ("""echo '{"a":1}'; exit 124""", 0, '{"a":1}'),
        ("exit 1", 4, None),
    ):
        output.write_text("")
        done, calls = runner(program, {"timeout": body}, GITHUB_OUTPUT=str(output))
        assert (done, output.read_text()) == (code, f"look={said}\n" if said else "")
        assert "nomon.monitor testnet" in calls[0]


def test_a_history_from_before_the_short_faults_can_be_read():
    row = {"time": 86_400 * 10, "block": 1, "chain": "ok", "age": 5, "faults": ["canary x"]}
    assert status.days([row], 86_400 * 10 + 60)[-1][1] == "fault"


def test_a_short_failure_of_one_endpoint_makes_no_day_red(seen):
    """The other one shows us everything in that time, and the page says the rule."""
    dead, hour = OSError("no route"), 3_600 // chain.STEP

    def today():
        page = (seen.folder / "index.html").read_text()
        assert "One endpoint or one test file that fails for less than 60 minutes makes no day red" in page
        history = [json.loads(line) for line in (seen.folder / "history.jsonl").read_text().splitlines()]
        return status.days(history, history[-1]["time"])[-1][1:]

    seen(end(4_700), end(4_700))
    seen(dead, end(4_710))
    kind, words = today()
    assert kind != "fault" and f"faults: endpoint {chain.ONE}" in words  # it is told all the same
    seen(end(4_720), end(4_720))
    seen(dead, end(4_730))
    seen(dead, end(4_730 + hour - 1))
    assert today()[0] != "fault"
    seen(dead, end(4_730 + hour))
    assert today()[0] == "fault"


def test_the_history_ends_after_ninety_days(tmp_path, seen):
    old = {"time": chain.T0 - 100 * 86_400, "block": 1, "chain": "ok", "age": 5, "faults": [], "short": []}
    (tmp_path / "history.jsonl").write_text(json.dumps(old) + "\n")
    seen(end(4_800), end(4_800))
    assert len((tmp_path / "history.jsonl").read_text().splitlines()) == 1


def test_the_writer_runs_on_the_python_of_a_runner():
    """The job with the token that can write installs nothing: ubuntu-24.04 has Python 3.12."""
    tree = ast.parse((ROOT / "deploy" / "status.py").read_text(), feature_version=(3, 12))
    used = {name.name for node in ast.walk(tree) if isinstance(node, ast.Import) for name in node.names}
    used |= {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert {name.split(".")[0] for name in used} <= sys.stdlib_module_names


def jobs(name: str) -> dict[str, str]:
    """{job: its text} of a workflow."""
    text = (ROOT / ".github" / "workflows" / name).read_text().split("\njobs:\n")[1]
    parts = re.split(r"^  (\w+):\n", text, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def test_nothing_is_written_until_the_owner_switches_it_on():
    """A push of the workflow alone opens no issue, writes no page and starts no chain of runs."""
    made = jobs("monitor.yml")
    writers = {name for name, text in made.items() if ": write" in text}
    assert writers == {"record", "page", "next"} == set(made) - {"look"}
    switched = {
        name for name in writers if re.search(r"^    if: .*vars\.NOMON_MONITOR == 'on'", made[name], re.MULTILINE)
    }
    assert writers - switched == {"page"} and "    needs: record\n" in made["page"]  # skipped with what it needs
    assert "vars.NOMON_ALERTS == 'on' && '--alert' || ''" in made["record"]
    # What runs packages of others holds no token that can write, and what holds one installs nothing.
    assert "uv run" in made["look"] and not [name for name in writers if "uv " in made[name] or "mise" in made[name]]


def step(job: str, name: str, workflow: str = "monitor.yml") -> str:
    """The shell program of a step of a workflow."""
    text = jobs(workflow)[job].split(f"- name: {name}\n")[1]
    program = re.search(r"        run: \|[^\n]*\n((?: {10}.*\n|\n)+)", text)
    assert program
    return dedent(program[1])


@pytest.fixture
def runner(tmp_path):
    """Run a step as GitHub does, with programs that we pretend. Returns its exit code and the calls of them."""
    (tmp_path / "bin").mkdir()

    def run(program: str, pretended: dict[str, str], **variables):
        calls = tmp_path / "calls"
        calls.write_text("")
        for name, body in ({"sleep": ""} | pretended).items():
            tool = tmp_path / "bin" / name
            tool.write_text(f'#!/usr/bin/env bash\necho "{name} $*" >> "{calls}"\n{body}\n')
            tool.chmod(0o755)
        path = f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}"
        known = {"PATH": path, "GITHUB_REPOSITORY": "owner/nomon", "RUNNER_TEMP": f"{tmp_path}"} | variables
        shell = ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", program]
        done = subprocess.run(shell, check=False, env=known, cwd=tmp_path, capture_output=True, text=True, timeout=30)
        return done.returncode, calls.read_text().splitlines()

    return run


# gh run list and gh workflow run. $1 of the first is a list of runs, and jq answers as gh does with --jq.
GH = """
case "$1 $2" in
"run list") echo '%s' | jq -r "${@: -1}" ;;
"workflow run") exit 0 ;;
esac
"""


@pytest.mark.parametrize(
    ("ago", "runs", "code", "starts"),
    [
        pytest.param(700, [(9, "completed"), (10, "in_progress")], 0, True, id="alone"),
        pytest.param(700, [(10, "in_progress"), (11, "queued")], 0, False, id="a newer run waits"),
        pytest.param(700, [(10, "in_progress"), (11, "completed")], 0, True, id="the newer run is over"),
        pytest.param(5, [(10, "in_progress")], 1, False, id="no timer"),
    ],
)
def test_a_chain_of_runs_never_becomes_two(runner, ago, runs, code, starts):
    listed = json.dumps([{"databaseId": number, "status": state} for number, state in runs])
    variables = {"BEGAN": f"{int(time.time()) - ago}", "GITHUB_RUN_ID": "10", "GITHUB_REF_NAME": "main"}
    said, calls = runner(step("next", "Start the next look"), {"gh": GH % listed}, **variables)
    start = "gh workflow run monitor.yml --repo owner/nomon --ref main"
    assert (said, calls.count(start)) == (code, int(starts))


# The releases v2 and v1. The list of the files of each holds its tag, and a download writes it into the folder.
RELEASES = """
folder=$(sed -n 's/.*--dir \\([^ ]*\\).*/\\1/p' <<<"$*")
case "$1 $2" in
"release list") echo v2; echo v1 ;;
"issue list") echo 5 ;;
"api --paginate") [[ "$3" != */issues/$ISSUE/timeline* ]] || echo the looks ;;
"release download") mkdir -p "$folder"; echo "$3" >"$folder/SHA256SUMS" ;;
esac
"""


@pytest.mark.parametrize(("network", "before"), [("testnet", "localnet"), ("mainnet", "testnet")])
def test_a_promotion_asks_for_the_release_with_the_digest(runner, tmp_path, network, before):
    """REL-04: with the looks of the network before. What promote.py refuses, or a digest that no release has, fails."""
    program = step("promote", "Find the release with this digest and check it", "promote.yml")
    asked = {"NETWORK": network, "EXCEPTION": "", "GITHUB_STEP_SUMMARY": str(tmp_path / "summary")}
    asked |= {"GITHUB_REPOSITORY_OWNER": "owner", "GH_REPO": "owner/nomon"}
    right, wrong = hashlib.sha256(b"v1\n").hexdigest(), "0" * 64
    pins = tmp_path / "deploy/looks.toml"
    pins.parent.mkdir()
    number = {"localnet": 101, "testnet": 202}[before]
    for digest, answer, issue, code in (
        (right, 0, number, 0),
        (right, 1, number, 1),
        (wrong, 0, number, 1),
        (right, 0, 0, 1),  # no number yet
    ):
        pins.write_text("localnet = 101\ntestnet = 202\n" if issue else "localnet = 0\ntestnet = 0\n")
        (tmp_path / "looks.jsonl").unlink(missing_ok=True)
        said, calls = runner(
            program, {"gh": RELEASES, "uv": f"exit {answer}"}, DIGEST=digest, ISSUE=str(issue), **asked
        )
        assert not any(call.startswith("gh issue list") for call in calls)
        checks = [call for call in calls if call.startswith("uv ")]
        assert (said, len(checks)) == (code, int(digest == right and bool(issue))), digest
        for call in checks:
            assert f"deploy/promote.py {tmp_path}/v1 " in call and f"--digest {right} --to {network} " in call
            assert f"--looks {tmp_path}/looks.jsonl --owner owner " in call
            assert (tmp_path / "looks.jsonl").read_text() == "the looks\n"


@pytest.mark.parametrize("command", ["run", "workflow"])
@pytest.mark.parametrize(("failures", "code"), [(2, 0), (3, 1)])
def test_a_call_of_github_that_fails_is_tried_three_times(runner, tmp_path, command, failures, code):
    fail = f'if [ "$1" = {command} ] && [ "$(grep -c "^gh {command}" "{tmp_path}/calls")" -le {failures} ]; then exit 1; fi'
    variables = {"BEGAN": "", "GITHUB_RUN_ID": "10", "GITHUB_REF_NAME": "main"}
    said, calls = runner(step("next", "Start the next look"), {"gh": f"{fail}\n{GH % '[]'}"}, **variables)
    assert said == code
    assert len([call for call in calls if call.startswith(f"gh {command} ")]) == 3
    assert [call for call in calls if call.startswith("gh workflow")] or (command, code) == ("run", 1)


def test_the_chain_of_runs_goes_on_after_a_run_that_failed():
    text = (ROOT / ".github" / "workflows" / "monitor.yml").read_text()
    assert re.search(r"^concurrency:.*\n  group: monitor\n  cancel-in-progress: false\n", text, re.MULTILINE)
    last = jobs("monitor.yml")["next"]
    assert "    if: ${{ !cancelled() && vars.NOMON_MONITOR == 'on' }}" in last
    assert "    environment: monitor-wait\n" in last


@pytest.mark.parametrize(
    ("answer", "code", "then"),
    [(0, 0, "git clone"), (2, 0, "git init"), (128, 128, None)],
    ids=["there is a history", "there is none yet", "no answer"],
)
def test_a_repository_that_does_not_answer_is_no_empty_history(runner, answer, code, then):
    """Going on without the history would push an empty one over 90 days."""
    git = f'if [ "$1" = ls-remote ]; then exit {answer}; fi'
    said, calls = runner(
        step("record", "Get the history"), {"gh": "", "git": git}, GITHUB_SERVER_URL="https://github.example"
    )
    assert said == code
    made = [call for call in calls if call.startswith(("git clone", "git init"))]
    assert [call.startswith(then) for call in made] == ([True] if then else [])
