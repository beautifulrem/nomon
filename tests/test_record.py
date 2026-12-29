"""What a source remembers between two runs, and the program that runs it."""

import json
import os
import sqlite3
from compression import zstd
from contextlib import closing
from dataclasses import asdict, replace
from hashlib import sha256
from types import SimpleNamespace

import pytest

from nomon.sources import record
from nomon.sources.memory import Gone, Later, Memory, Version, Wait
from nomon.sources.web import Failed, Reply

NOON = 1_798_200_000  # 2026-12-25 12:00 UTC
LIMIT = record.P["max_record_item_seconds"]

ASK = {"origins": ["https://x.example"], "every_minutes": 30, "pause_ms": 0, "most_requests": 5}
TERMS = {"domain": "native", "ask": {**ASK, "most_bytes": 1000, "most_seconds": 5}}
NEW = Version(
    name="tool",
    addresses=[],
    platform="linux-arm64",
    licence="MIT",
    version_new="2",
    version_old="1",
    new_files=[],
    old_files=[],
    published=NOON,
    published_from="test",
    first_seen=NOON,
    absent=None,
    raw="",
)
ROW = {**asdict(NEW), "domain": "native", "source": "x", "v": 1}


class Web:
    """Replies by address, in the order of the questions. The last one is repeated."""

    def __init__(self, **replies):
        self.replies, self.asked, self.now = replies, [], NOON

    def __call__(self, url, *, origins, most_bytes, seconds, redirects, headers, data=None):
        self.asked.append((url, headers))
        waiting = self.replies[url.rpartition("/")[2]]
        reply = waiting.pop(0) if len(waiting) > 1 else waiting[0]
        if isinstance(reply, Exception):
            raise reply
        status, names, body = reply
        return Reply(url, status, names, body, self.now)


@pytest.fixture
def remember(tmp_path):
    """Open the memory of the source `x`, as a new run would."""
    opened = []

    def open_(web=None):
        for memory in opened:
            memory.close()
        opened.append(Memory(tmp_path, "x", TERMS, fetch=web or Web(), clock=lambda: web.now if web else NOON))
        return opened[-1]

    yield open_
    opened[-1].close()


def lines(folder, kind, day="2026-12-25", source="x"):
    return [json.loads(line) for line in (folder / "days" / day / f"{source}.{kind}.jsonl").read_text().splitlines()]


def test_an_unchanged_index_is_not_read_again(remember):
    web = Web(index=[(200, {"etag": '"1"'}, b"one"), (304, {}, b""), (200, {"etag": '"2"'}, b"two")])
    memory = remember(web)
    reply, before = memory.look("https://x.example/index")
    assert (reply.body, before) == (b"one", None)
    memory.commit()
    web.now += 60
    assert remember(web).look("https://x.example/index") == (None, NOON)
    assert web.asked[-1][1] == {"If-None-Match": '"1"'}
    web.now += 60  # the look at NOON + 60 was not committed
    reply, before = remember(web).look("https://x.example/index")
    assert (reply.body, before) == (b"two", NOON)


def test_a_source_without_etag_is_compared_by_content(remember):
    web = Web(index=[(200, {}, b"same")])
    memory = remember(web)
    assert memory.look("https://x.example/index")[0].body == b"same"
    assert memory.look("https://x.example/index")[0] is None


def test_what_was_absent_is_counted_from_the_age_of_the_reply(remember):
    web = Web(index=[(200, {"age": "500"}, b"one"), (200, {}, b"two")])
    memory = remember(web)
    memory.look("https://x.example/index")
    assert memory.look("https://x.example/index")[1] == NOON - 500


@pytest.mark.parametrize(
    ("status", "headers", "until"),
    [
        (429, {"retry-after": "90"}, NOON + 90),
        (503, {"retry-after": "Fri, 25 Dec 2026 12:10:00 GMT"}, NOON + 600),
        (429, {"ratelimit": '"api";r=0;t=55'}, NOON + 55),
        (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOON + 1800)}, NOON + 1800),
        (429, {}, NOON + 1800),
        (429, {"retry-after": "soon"}, NOON + 1800),
        (429, {"retry-after": "9" * 30}, NOON + 86_400),
        (429, {"retry-after": "-5"}, NOON),
    ],
)
def test_we_wait_as_long_as_the_source_asks_but_at_most_a_day(remember, status, headers, until):
    with pytest.raises(Wait) as wait:
        remember(Web(index=[(status, headers, b"")])).ask("https://x.example/index")
    assert wait.value.until == until


def test_errors_of_the_source(remember):
    broken, later, no = [(502, {}, b"")], [(503, {}, b"")], [(403, {}, b"")]
    memory = remember(Web(gone=[(404, {}, b"")], private=[(401, {}, b"")], broken=broken, later=later, no=no))
    for name in ("gone", "private"):
        with pytest.raises(Gone):
            memory.ask(f"https://x.example/{name}")
    for name in ("broken", "later", "no"):
        with pytest.raises(Failed, match="status"):
            memory.ask(f"https://x.example/{name}")
    memory.requests = 5
    with pytest.raises(Wait, match="requests"):
        memory.ask("https://x.example/gone")


def test_a_raw_reply_is_kept_once_and_can_be_checked(remember, tmp_path):
    memory = remember()
    reply = Reply("https://x.example/index", 200, {"etag": '"1"', "date": "D", "set-cookie": "s"}, b"proof", NOON)
    place = memory.keep(reply)
    assert place == memory.keep(reply) == f"2026-12-25/x/{sha256(b'proof').hexdigest()}.zst"
    assert zstd.decompress((tmp_path / "days" / place).read_bytes()) == memory.reread(place) == b"proof"


def run(tmp_path, monkeypatch, web, work, now=NOON):
    """One run of the source `x`, whose adapter is the function `work`."""
    web.now = now
    monkeypatch.setattr(record, "terms_of", lambda source: TERMS)
    monkeypatch.setattr(record, "import_module", lambda name: SimpleNamespace(list=work))
    return record.run("x", tmp_path, fetch=web, clock=lambda: web.now)


def test_no_test_reads_how_full_this_machine_is(tmp_path):
    assert record.disk_usage(tmp_path).used == 0


def test_a_run_writes_its_daily_files_and_doubles_nothing(tmp_path, monkeypatch):
    web = Web(index=[(200, {"etag": '"1"'}, b"one")])

    def work(since):
        reply, _ = since.look("https://x.example/index")
        since.keep(reply)
        yield NEW

    assert run(tmp_path, monkeypatch, web, work) == 0
    assert run(tmp_path, monkeypatch, web, lambda since: iter([NEW]), NOON + 1800) == 0
    assert run(tmp_path, monkeypatch, web, lambda since: iter([replace(NEW, version_new="3")]), NOON + 86_400) == 0
    assert lines(tmp_path, "candidates") == [ROW]
    assert [row["version_new"] for row in lines(tmp_path, "candidates", "2026-12-26")] == ["3"]
    assert [(r["url"], r["headers"], r["bytes"]) for r in lines(tmp_path, "replies")] == [
        ("https://x.example/index", {"etag": '"1"'}, 3)
    ]
    assert [(r["outcome"], r["new"], r["requests"]) for r in lines(tmp_path, "runs")] == [("ok", 1, 1), ("ok", 0, 0)]


def test_a_day_without_news_still_has_its_files(tmp_path, monkeypatch):
    run(tmp_path, monkeypatch, Web(), lambda since: iter([]))
    run(tmp_path, monkeypatch, Web(), lambda since: iter([]), NOON + 3 * 86_400)
    assert lines(tmp_path, "candidates") == lines(tmp_path, "runs", "2026-12-27") == []


def test_it_waits_for_the_interval_and_for_the_source(tmp_path, monkeypatch):
    calls = []

    def work(since):
        calls.append(since.now())
        if len(calls) == 2:
            raise Wait(NOON + 7200, "slow down")
        yield from ()

    for minutes in (0, 5, 25, 30, 60, 115, 120):
        run(tmp_path, monkeypatch, Web(), work, NOON + minutes * 60)
    assert [(at - NOON) // 60 for at in calls] == [0, 30, 120]
    assert [r["outcome"] for r in lines(tmp_path, "runs")] == ["ok", "wait", "ok"]


@pytest.mark.parametrize("error", [Failed("down"), KeyError("new name"), TypeError("odd"), RecursionError()])
def test_a_failed_run_keeps_nothing_and_is_tried_again(tmp_path, monkeypatch, capsys, error):
    def work(since):
        since.remember("place", 1)
        yield NEW
        raise error

    def after(since):
        assert since.recall("place") is None
        yield NEW

    assert run(tmp_path, monkeypatch, Web(), work) == 1
    assert capsys.readouterr().out.startswith("<4>x: ")  # a warning in the journal
    assert (lines(tmp_path, "candidates"), lines(tmp_path, "runs")[0]["new"]) == ([], 0)
    assert run(tmp_path, monkeypatch, Web(), after, NOON + 300) == 0
    assert lines(tmp_path, "candidates") == [ROW]
    assert [r["outcome"] for r in lines(tmp_path, "runs")] == ["failed", "ok"]


def test_one_bad_item_does_not_stop_the_others_and_is_not_lost(tmp_path, monkeypatch):
    broken = True

    def one(name, value):
        yield replace(NEW, name=name)
        if name == "bad" and broken:
            raise ValueError("odd")
        if name == "gone":
            raise Gone("no such project")

    def work(since):
        since.queue("a", 1)
        since.queue("bad", 2)
        since.queue("gone", 3)
        since.queue("z", 4)
        yield from since.work(one)

    assert run(tmp_path, monkeypatch, Web(), work) == 0
    assert [row["name"] for row in lines(tmp_path, "candidates")] == ["a", "z"]
    last = lines(tmp_path, "runs")[0]
    assert (last["waiting"], last["items_gone"]) == (1, {"gone": "no such project"})
    assert last["items_failed"]["bad"].startswith("ValueError: odd (test_record.py:")
    broken = False
    run(tmp_path, monkeypatch, Web(), lambda since: since.work(one), NOON + 1800)
    assert [row["name"] for row in lines(tmp_path, "candidates")] == ["a", "z", "bad"]
    assert lines(tmp_path, "runs")[1]["waiting"] == 0


def last(folder) -> dict:
    """The line of the last run, whatever its day."""
    return json.loads(max(folder.glob("days/*/x.runs.jsonl")).read_text().splitlines()[-1])


def one(name, value):
    """An item whose value says whether it can be read."""
    if value != "good":
        raise ValueError("odd")
    yield replace(NEW, name=name)


def named(**items):
    """An adapter whose source names these items in this run, and that works its queue."""

    def work(since):
        for name, value in items.items():
            since.queue(name, value)
        yield from since.work(one)

    return work


def test_an_item_that_never_works_is_given_up_after_a_time_and_named(tmp_path, monkeypatch, capsys):
    run(tmp_path, monkeypatch, Web(), named(item="bad"))
    run(tmp_path, monkeypatch, Web(), named(), NOON + LIMIT - 1800)
    row = last(tmp_path)
    assert (row["waiting"], list(row["items_failed"]), row["items_given_up"]) == (1, ["item"], {})
    assert "<" not in capsys.readouterr().out  # an item that waits is nothing to warn about
    assert run(tmp_path, monkeypatch, Web(), named(), NOON + LIMIT) == 0
    row = last(tmp_path)
    assert (row["waiting"], row["items_failed"]) == (0, {})
    assert row["items_given_up"]["item"].startswith("ValueError: odd (test_record.py:")
    assert capsys.readouterr().out.startswith("<4>x: ")  # but one that is lost is
    run(tmp_path, monkeypatch, Web(), named(), NOON + LIMIT + 1800)
    assert last(tmp_path)["items_given_up"] == {}  # it is not asked for any more
    # When the source names it again, that is news. What happened before does not count against it.
    run(tmp_path, monkeypatch, Web(), named(item="good"), NOON + LIMIT + 3600)
    assert [row["name"] for row in lines(tmp_path, "candidates", "2026-12-27")] == ["item"]


def test_the_time_of_an_item_starts_again_when_the_source_names_it_again(tmp_path, monkeypatch):
    """As with a new number in the index of PyPI, and with a fixed list, whose projects are named in every run."""
    run(tmp_path, monkeypatch, Web(), named(item="bad"))
    run(tmp_path, monkeypatch, Web(), named(item="still bad"), NOON + LIMIT - 1800)
    run(tmp_path, monkeypatch, Web(), named(), NOON + LIMIT)
    row = last(tmp_path)
    assert (row["waiting"], list(row["items_failed"]), row["items_given_up"]) == (1, ["item"], {})
    run(tmp_path, monkeypatch, Web(), named(), NOON + 2 * LIMIT - 1800)
    assert list(last(tmp_path)["items_given_up"]) == ["item"]


def test_old_failures_end_no_run_while_the_source_answers(tmp_path, monkeypatch):
    """Ten failures in a row mean a broken source. Items that failed before gather at the end and mean nothing new."""
    old = {f"bad {number}": "bad" for number in range(12)}
    mixed = dict([*list(old.items())[:6], ("a", "good"), *list(old.items())[6:]])
    assert run(tmp_path, monkeypatch, Web(), named(**mixed)) == 0
    assert run(tmp_path, monkeypatch, Web(), named(b="good"), NOON + 1800) == 0
    row = last(tmp_path)
    assert (sorted(row["items_failed"]), row["waiting"], row["new"]) == (sorted(old), 12, 1)
    # Without another answer nobody knows whether it is the items or the source.
    assert run(tmp_path, monkeypatch, Web(), named(), NOON + 3600) == 1
    assert len(last(tmp_path)["items_failed"]) == 10


def test_what_a_source_shows_late_is_kept_and_asked_for_again(tmp_path, monkeypatch):
    shown = ["1"]

    def late(name, value):
        for version in shown:
            yield replace(NEW, name=name, version_new=version)
        if len(shown) < 2:
            raise Later("a copy from before the change")

    def work(since):
        for number in range(12):
            since.queue(str(number), None)
        yield from since.work(late)

    assert run(tmp_path, monkeypatch, Web(), work) == 0  # twelve in a row, and none of them is a failure
    row = last(tmp_path)
    assert (row["new"], row["waiting"], row["items_failed"]["0"]) == (12, 12, "a copy from before the change")
    shown.append("2")
    assert run(tmp_path, monkeypatch, Web(), lambda since: since.work(late), NOON + 1800) == 0
    row = last(tmp_path)
    assert (row["new"], row["waiting"], row["items_failed"]) == (12, 0, {})


def test_a_memory_from_before_items_had_a_time_is_read(tmp_path, monkeypatch):
    (tmp_path / "state").mkdir()
    with closing(sqlite3.connect(tmp_path / "state" / "x.sqlite3")) as before:
        before.execute("CREATE TABLE queue (name TEXT PRIMARY KEY, value TEXT, tries INT, error TEXT)")
        before.execute("""INSERT INTO queue VALUES ('item', '"bad"', 8, 'Failed: down')""")
        before.commit()
    run(tmp_path, monkeypatch, Web(), named())
    assert (last(tmp_path)["waiting"], list(last(tmp_path)["items_failed"])) == (1, ["item"])
    run(tmp_path, monkeypatch, Web(), named(), NOON + LIMIT - 1800)
    assert last(tmp_path)["items_given_up"] == {}  # its time began when the memory was opened anew
    run(tmp_path, monkeypatch, Web(), named(), NOON + LIMIT)
    assert list(last(tmp_path)["items_given_up"]) == ["item"]


def test_a_memory_that_later_code_added_to_is_still_written(tmp_path, monkeypatch):
    """The commit before stays on the server as the way back. It must still queue what its source names."""
    run(tmp_path, monkeypatch, Web(), named())
    with closing(sqlite3.connect(tmp_path / "state" / "x.sqlite3")) as later:
        later.execute("ALTER TABLE queue ADD COLUMN more TEXT")
        later.commit()
    run(tmp_path, monkeypatch, Web(), named(item="bad"), NOON + 3600)
    assert (last(tmp_path)["outcome"], list(last(tmp_path)["items_failed"])) == ("ok", ["item"])


def test_a_run_stops_when_everything_fails(tmp_path, monkeypatch):
    asked = []

    def one(name, value):
        asked.append(name)
        if name != "3":
            raise Failed("down")
        yield NEW

    def work(since):
        for number in range(30):
            since.queue(str(number), None)
        yield from since.work(one)

    assert run(tmp_path, monkeypatch, Web(), work) == 1
    assert asked == [str(number) for number in range(14)]  # the fourth one worked, then ten in a row failed
    assert lines(tmp_path, "runs")[0]["waiting"] == 29


@pytest.mark.parametrize("error", [Failed("down"), KeyError("new name")])
def test_one_broken_feed_does_not_stop_the_others_but_the_run_has_failed(tmp_path, monkeypatch, error):
    def broken(since):
        since.remember("place", 1)
        yield NEW
        raise error

    def good(since):
        assert since.recall("place") is None
        since.remember("other place", 2)
        yield replace(NEW, name="good")

    def after(since):
        assert since.recall("other place") == 2
        yield from ()

    assert run(tmp_path, monkeypatch, Web(), lambda since: since.each(broken, good)) == 1
    assert [row["name"] for row in lines(tmp_path, "candidates")] == ["good"]
    assert run(tmp_path, monkeypatch, Web(), after, NOON + 300) == 0


def test_a_wait_in_the_queue_keeps_what_is_done(tmp_path, monkeypatch):
    def one(name, value):
        if name == "b":
            raise Wait(NOON + 3600, "slow down")
        yield replace(NEW, name=name)

    def work(since):
        for name in "abc":
            since.queue(name, None)
        yield from since.work(one)

    assert run(tmp_path, monkeypatch, Web(), work) == 0
    assert [row["name"] for row in lines(tmp_path, "candidates")] == ["a"]
    assert lines(tmp_path, "runs")[0]["waiting"] == 2


def test_a_run_that_was_killed_loses_and_doubles_nothing(tmp_path, monkeypatch):
    class Killed(BaseException):
        pass

    def one(name, value):
        yield replace(NEW, name=name)
        if name == "b":
            raise Killed

    def work(since):
        for name in "abc":
            since.queue(name, None)
        since.commit()
        yield from since.work(one)

    with pytest.raises(Killed):
        run(tmp_path, monkeypatch, Web(), work)
    run(
        tmp_path,
        monkeypatch,
        Web(),
        lambda since: since.work(lambda name, value: [replace(NEW, name=name)]),
        NOON + 300,
    )
    assert [row["name"] for row in lines(tmp_path, "candidates")] == ["a", "b", "c"]


def test_two_runs_of_one_source_at_once_are_refused(remember, tmp_path):
    remember()
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        Memory(tmp_path, "x", TERMS, fetch=Web(), clock=lambda: NOON)


@pytest.mark.parametrize(
    ("used", "own", "said"),
    [
        (79, 0, "x: "),
        (80, 0, "<4>soon full: x: 80%"),
        (90, 0, "<3>stopped: x: 90%"),
        (10, record.P["max_record_bytes"] * 9 // 10, "<3>stopped: x: 90%"),
    ],
)
def test_a_disk_that_fills_is_said_and_a_full_one_stops_the_recorder(tmp_path, monkeypatch, capsys, used, own, said):
    monkeypatch.setattr(record, "disk_usage", lambda path: SimpleNamespace(total=100, used=used))
    monkeypatch.setattr(record, "size_of", lambda path: own)
    code = run(tmp_path, monkeypatch, Web(), lambda since: iter([]))
    assert capsys.readouterr().out.startswith(said)
    assert code == ("stopped" in said)
    assert (tmp_path / "days").exists() == ("stopped" not in said)


@pytest.mark.parametrize("gone", ["before we look at it", "after our first look"])
def test_the_records_are_counted_while_other_recorders_write(tmp_path, monkeypatch, gone):
    """All recorders share one folder. A file that another one renames or removes meanwhile is no error."""
    (tmp_path / "kept").write_bytes(b"x" * 5000)
    passing = tmp_path / "index.part"
    passing.write_bytes(b"x" * 5000)
    kept = (tmp_path / "kept").stat().st_blocks * 512  # what the file that stays takes on this disk

    def look(real):
        def fake(path, *args, **kwargs):
            if os.fspath(path) != str(passing):
                return real(path, *args, **kwargs)
            if gone == "before we look at it":
                passing.unlink(missing_ok=True)
            try:
                return real(path, *args, **kwargs)
            finally:
                passing.unlink(missing_ok=True)

        return fake

    monkeypatch.setattr(os, "stat", look(os.stat))
    monkeypatch.setattr(os, "lstat", look(os.lstat))
    assert 0 < kept <= record.size_of(tmp_path) <= 2 * kept
