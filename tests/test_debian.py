import lzma
import sqlite3
import time
from email.utils import parsedate_to_datetime
from hashlib import sha256

import pytest

from nomon.sources import debian as adapter
from nomon.sources import snapshot
from nomon.sources.debian import INCOMING, SID
from nomon.sources.memory import DAY
from nomon.sources.web import Failed
from tests.conftest import NOON

OLD = "0.3+git20240507+ds-3+b1"  # of rtl-ais
SNAPSHOT = "https://snapshot.debian.org"
XZOOM = "https://deb.debian.org/debian/pool/main/x/xzoom/xzoom_0.3-29_arm64.deb"  # left the archive in December 2026
LISTED, FILE = (
    f"{SNAPSHOT}/mr/binary/xzoom/0.3-29/binfiles",
    f"{SNAPSHOT}/file/c66f8a9b08dd49e647803c9c4f022d92f54d3e90",
)
# What snapshot.debian.org said of it on 2026-12-24: two of the 18 lines.
FILES = {
    "_comment": "foo",
    "binary": "xzoom",
    "binary_version": "0.3-29",
    "result": [
        {"architecture": "amd64", "hash": "6aa4b27af1e6d2d6f578fb1b3b013f845388d5ec"},
        {"architecture": "arm64", "hash": "c66f8a9b08dd49e647803c9c4f022d92f54d3e90"},
    ],
}


@pytest.fixture
def debian(site, tmp_path, monkeypatch):
    """The archive and incoming, as they were at 08:15 and 10:50 UTC on 2026-12-24. No project has a known age."""
    site = site("debian")
    site.dates = {}
    monkeypatch.setattr(adapter, "SINCE", tmp_path / "debian.since.txt")
    adapter.SINCE.write_text("")

    def publish(suite: str, cut: int | None = None, **indexes: str) -> None:
        """Serve a suite with these indexes, under the recorded head of its InRelease."""
        name = "archive" if suite == SID else "incoming"
        release = (site.recorded / f"{name}.InRelease.txt").read_text()
        if suite in site.dates:
            release = release.replace(" 08:15:53 ", site.dates[suite]).replace(" 10:50:40 ", site.dates[suite])
        for path, text in (("main/binary-arm64/Packages.xz", "Packages"), ("main/source/Sources.xz", "Sources")):
            packed = lzma.compress(indexes.get(text, "").encode())[:cut]
            digest = sha256(packed).hexdigest()
            head, _, sums = release.partition("SHA256:\n")
            lines = [f" {digest} {len(packed)} {path}" if line.endswith(path) else line for line in sums.split("\n")]
            release = f"{head}SHA256:\n" + "\n".join(lines)
            site.pages[f"{suite}/{path.rpartition('/')[0]}/by-hash/SHA256/{digest}"] = packed
        site.pages[f"{suite}/InRelease"] = release.encode()

    site.publish = publish
    site.archive, site.incoming, site.uploads = (
        (site.recorded / f"{name}.txt").read_text()
        for name in ("archive.Packages", "incoming.Packages", "incoming.Sources")
    )
    publish(SID, Packages=site.archive)
    publish(INCOMING)
    return site


def next_archive(debian) -> str:
    """What the next run of the archive makes: the packages of incoming in place of the older ones."""

    def by_name(index):
        return {p.split("\n")[0]: p for p in index.strip().split("\n\n") if "-dbgsym" not in p}

    return "\n\n".join((by_name(debian.archive) | by_name(debian.incoming)).values()) + "\n"


def test_the_first_look_is_only_the_beginning(debian):
    assert debian.run() == []
    assert len(debian.asked) == 5
    assert debian.run(15) == []
    assert debian.asked == [f"{INCOMING}/InRelease", f"{SID}/InRelease"]


def test_an_update_is_published_when_incoming_first_names_it(debian):
    debian.run()
    debian.publish(INCOMING, Packages=debian.incoming, Sources=debian.uploads)
    assert debian.run(15) == []
    seen = debian.now
    debian.dates[INCOMING] = " 11:05:00 "  # a later index that still names it
    debian.publish(INCOMING, Packages=debian.incoming + "\n", Sources=debian.uploads + "\n")
    assert debian.run(15) == []
    debian.dates[SID] = " 14:15:00 "
    debian.publish(SID, Packages=next_archive(debian))
    found = {row["name"]: row for row in debian.run(180)}
    assert sorted(found) == ["ants", "eccodes", "python-unicodedata2", "rtl-ais", "xmorph"]
    row = found["rtl-ais"]
    assert (row["version_old"], row["version_new"]) == (OLD, "0.4-1")
    assert row["addresses"] == ["https://github.com/dgiardini/rtl-ais"]
    assert row["new_files"] == [
        [
            "https://deb.debian.org/debian/pool/main/r/rtl-ais/rtl-ais_0.4-1_arm64.deb",
            19352,
            row["new_files"][0][2],
            "stated",
        ]
    ]
    assert (row["published"], row["published_from"]) == (1_798_109_440, "incoming:InRelease:Date")
    assert (row["first_seen"], row["absent"]) == (seen, seen - 15 * 60)
    assert (row["trace"], row["trace_from"]) == (1_798_109_440, "incoming:Sources")


def test_the_largest_package_that_had_a_version_before_stands_for_its_source(debian):
    debian.run()
    debian.publish(SID, Packages=next_archive(debian))
    found = {row["name"]: row for row in debian.run(15)}
    assert "/libeccodes-dev_2.51.0-1_arm64.deb" in found["eccodes"]["new_files"][0][0]
    assert "/libeccodes-dev_2.50.2-5_arm64.deb" in found["eccodes"]["old_files"][0][0]
    assert "/libmorph_20150712-8_arm64.deb" in found["xmorph"]["new_files"][0][0]
    assert (found["ants"]["version_old"], found["ants"]["old_files"]) == (None, [])
    assert found["eccodes"]["published_from"] == "archive:InRelease:Date"
    assert found["eccodes"]["trace"] is None


def test_a_new_package_of_the_source_is_no_pair_even_if_it_is_larger(debian):
    debian.run()
    index = next_archive(debian)
    new = (
        index.split("\n\n")[1]
        .replace("Package: libeccodes-dev", "Package: libeccodes-new")
        .replace("Size: ", "Size: 9")
    )
    debian.publish(SID, Packages=f"{index}\n{new}\n")
    row = next(row for row in debian.run(15) if row["name"] == "eccodes")
    assert (row["version_old"], row["new_files"][0][1]) == ("2.50.2-5", 938044)


def test_an_index_that_the_source_itself_cut_off_is_not_believed(debian):
    debian.run()
    debian.publish(SID, Packages=next_archive(debian), cut=-20)
    assert debian.run(15) == []
    assert "cut off" in debian.last["error"]


def test_of_a_name_that_is_listed_twice_the_newest_counts(debian):
    debian.publish(SID, Packages=debian.incoming)
    debian.run()
    newer = debian.incoming.replace("2.51.0-1", "2.52.0-1").replace("SHA256: ", "SHA256: 0")
    debian.publish(SID, Packages=newer)
    row = next(row for row in debian.run(15) if row["name"] == "eccodes")
    assert (row["version_old"], row["version_new"]) == ("2.51.0-1", "2.52.0-1")


@pytest.mark.parametrize(
    "break_it",
    [
        lambda pages, index: pages.update({index: pages[index][:-20]}),
        lambda pages, index: pages.update({index: 502}),
        lambda pages, index: pages.pop(index),
        lambda pages, index: pages.update({f"{SID}/InRelease": b"<html>maintenance</html>"}),
        lambda pages, index: pages.update({f"{SID}/InRelease": pages[f"{SID}/InRelease"].replace(b"Date:", b"When:")}),
    ],
)
def test_a_broken_reply_changes_nothing_and_the_next_run_finds_everything(debian, break_it):
    debian.run()
    debian.publish(SID, Packages=next_archive(debian))
    good = dict(debian.pages)
    index = next(
        url for url in debian.pages if "binary-arm64" in url and url.startswith(SID) and url not in debian.asked
    )
    break_it(debian.pages, index)
    assert debian.run(15) == []
    assert debian.last["outcome"] == "failed"
    debian.pages = good
    assert len(debian.run(5)) == 5


def test_an_index_that_the_signed_list_does_not_name_is_refused(debian):
    """The signature is on the list alone. Only the hash ties a whole and valid index to it."""
    debian.run()
    debian.publish(SID, Packages=next_archive(debian))
    good = dict(debian.pages)
    index = next(url for url in good if url.startswith(f"{SID}/main/binary-arm64") and url not in debian.asked)
    debian.pages[index] = lzma.compress(next_archive(debian).replace("0.4-1", "9.9-9").encode())
    assert debian.run(15) == []
    assert (debian.last["outcome"], "other bytes than its name says" in debian.last["error"]) == ("failed", True)
    debian.pages = good
    assert "0.4-1" in [row["version_new"] for row in debian.run(5)]


def test_an_index_that_unpacks_to_more_than_the_terms_allow_is_refused(debian, limit):
    debian.run()
    debian.publish(SID, Packages=next_archive(debian))
    limit("debian", most_index_bytes=len(next_archive(debian)) - 1)
    assert debian.run(15) == []
    assert "too large" in debian.last["error"]
    limit("debian", most_index_bytes=len(next_archive(debian)))
    assert len(debian.run(5)) == 5


def test_a_list_from_before_the_last_one_is_no_news(debian):
    """Not every machine of a content network has the newest list. What an older one lacks was not taken back."""
    debian.run()
    first = dict(debian.pages)
    debian.dates[SID] = " 14:15:00 "
    debian.publish(SID, Packages=next_archive(debian))
    assert len(debian.run(360)) == 5
    second, debian.pages = debian.pages, first
    assert debian.run(15) == []
    assert debian.last["outcome"] == "wait"
    assert "from before the one that we read last" in debian.last["error"]
    debian.pages = second
    assert (debian.run(5), debian.last["outcome"]) == ([], "ok")
    seen = debian.now
    debian.pages = first
    assert debian.run(15) == []
    debian.dates[SID] = " 20:15:00 "
    debian.publish(SID, Packages=next_archive(debian).replace("0.4-1", "0.4-2").replace("SHA256: ", "SHA256: 0"))
    row = next(row for row in debian.run(5) if row["name"] == "rtl-ais")
    assert (row["version_old"], row["version_new"], row["absent"]) == ("0.4-1", "0.4-2", seen)


def test_an_older_list_is_no_news_after_an_upgrade_and_an_unchanged_look(debian):
    """A memory from before dates were stored still has the last list on disk, also when the first look says 304."""
    older = debian.pages[f"{SID}/InRelease"]
    assert debian.run() == []
    debian.dates[SID] = " 14:15:00 "
    debian.publish(SID, Packages=next_archive(debian))
    assert len(debian.run(15)) == 5
    with sqlite3.connect(debian.folder / "state/debian.sqlite3") as state:
        assert state.execute("DELETE FROM state WHERE name LIKE 'date %'").rowcount == 2
    assert debian.run(15) == []
    debian.pages[f"{SID}/InRelease"] = older
    assert debian.run(15) == []
    assert debian.last["outcome"] == "wait"
    assert "from before the one that we read last" in debian.last["error"]


def test_a_missing_stored_list_starts_the_baseline_again_without_going_back(debian):
    older = debian.pages[f"{SID}/InRelease"]
    assert debian.run() == []
    debian.dates[SID] = " 14:15:00 "
    newer = debian.pages[f"{SID}/InRelease"]
    debian.publish(SID, Packages=next_archive(debian))
    newest = debian.pages[f"{SID}/InRelease"]
    assert len(debian.run(15)) == 5
    with sqlite3.connect(debian.folder / "state/debian.sqlite3") as state:
        assert state.execute("DELETE FROM state WHERE name LIKE 'date %'").rowcount == 2
    for release in (older, newer, newest):
        for path in debian.folder.glob(f"days/*/debian/{sha256(release).hexdigest()}.zst"):
            path.unlink()
    assert debian.run(15) == []
    debian.pages[f"{SID}/InRelease"] = older
    assert (debian.run(15), debian.last["outcome"]) == ([], "ok")
    debian.dates[SID] = " 07:15:00 "
    debian.publish(SID, Packages=debian.archive)
    assert (debian.run(15), debian.last["outcome"]) == ([], "wait")


def test_a_rebuilt_package_is_an_update_with_an_older_source(debian):
    debian.publish(INCOMING, Packages=debian.incoming, Sources=debian.uploads)
    debian.publish(SID, Packages=next_archive(debian))
    debian.run()
    rebuilt = next_archive(debian).replace(
        "Package: rtl-ais\nVersion: 0.4-1\n", "Package: rtl-ais\nSource: rtl-ais (0.4-1)\nVersion: 0.4-1+b1\n"
    )
    debian.publish(SID, Packages=rebuilt.replace("SHA256: ", "SHA256: 1", 99))
    row = next(row for row in debian.run(15) if row["name"] == "rtl-ais")
    assert (row["version_old"], row["version_new"], row["trace"]) == ("0.4-1", "0.4-1+b1", 1_798_109_440)


# --- What the recorder never asks (nomon/sources/snapshot.py) ---


def old_index(site, days: int, date: str, index: str) -> int:
    """Invented: the signed list and the index that snapshot holds for the moment `days` before now. Returns its time."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(NOON - days * DAY))
    suite, packed = f"{SNAPSHOT}/archive/debian/{stamp}/dists/sid", lzma.compress(index.encode())
    digest = sha256(packed).hexdigest()
    release = f"Origin: Debian\nDate: {date}\nSHA256:\n {digest} {len(packed)} main/binary-arm64/Packages.xz\n"
    site.pages[f"{suite}/InRelease"] = release.encode()
    site.pages[f"{suite}/main/binary-arm64/by-hash/SHA256/{digest}"] = packed
    return int(parsedate_to_datetime(date).timestamp())


@pytest.fixture
def ages(debian):
    """A year ago the archive had only eccodes, a quarter ago all that it has in the recorded index."""
    year_ago = "\n\n".join(p for p in debian.archive.split("\n\n") if "eccodes" in p or "gtfparse" in p)
    debian.year = old_index(debian, 365, "Thu, 25 Dec 2025 08:15:53 UTC", year_ago)
    debian.quarter = old_index(debian, 90, "Sat, 26 Sep 2026 02:08:55 UTC", debian.archive)
    return debian


def test_the_age_of_a_project_is_the_date_of_the_oldest_index_that_names_it(ages):
    found = snapshot.since(NOON, fetch=ages)
    assert found == {ages.year: ["eccodes"], ages.quarter: ["python-unicodedata2", "rtl-ais", "xmorph"]}
    assert list(found) == [ages.year, ages.quarter]
    assert len(ages.asked) == 4
    assert all(url.startswith(f"{SNAPSHOT}/archive/debian/") for url in ages.asked)


def test_an_old_index_with_other_bytes_than_its_signed_list_names_is_refused(ages):
    index = next(url for url in ages.pages if "by-hash" in url and SNAPSHOT in url)
    ages.pages[index] = ages.pages[index][:-1] + b"0"
    with pytest.raises(Failed, match="other bytes"):
        snapshot.since(NOON, fetch=ages)


def test_the_job_writes_the_ages_and_the_recorder_takes_them_from_there(ages):
    snapshot.main("since", fetch=ages, clock=lambda: NOON)
    written = f"# {ages.year}\neccodes\n# {ages.quarter}\npython-unicodedata2\nrtl-ais\nxmorph\n"
    assert adapter.SINCE.read_text() == written
    ages.run()
    ages.publish(SID, Packages=next_archive(ages))
    found = {row["name"]: row["project_since"] for row in ages.run(15)}
    assert found == {
        "ants": None,  # in neither index: too young, whatever its real age
        "eccodes": ages.year,
        "python-unicodedata2": ages.quarter,
        "rtl-ais": ages.quarter,
        "xmorph": ages.quarter,
    }


def test_the_ages_in_the_repository_are_what_the_job_writes():
    year, *indexes = adapter.SINCE.read_text().split("# ")[1:]
    assert len(indexes) == 1
    (year, *old), (quarter, *young) = year.splitlines(), indexes[0].splitlines()
    assert int(year) < int(quarter) < time.time() and (int(quarter) - int(year)) // DAY in range(270, 280)
    assert (old, young) == (sorted(old), sorted(young))
    assert len(adapter._ages()) == len(old) + len(young) > 10_000


def test_a_package_that_left_the_archive_comes_from_snapshot_and_is_checked(debian, tmp_path):
    deb = b"invented: the bytes of a package"
    size, digest = len(deb), sha256(deb).hexdigest()
    debian.pages |= {LISTED: FILES, FILE: deb}
    assert snapshot.old(XZOOM, "0.3-29", size, digest, fetch=debian) == deb
    assert debian.asked == [LISTED, FILE]
    snapshot.main("file", XZOOM, "0.3-29", str(size), digest, str(tmp_path / "old"), fetch=debian)
    assert (tmp_path / "old/xzoom_0.3-29_arm64.deb").read_bytes() == deb
    for other in ((size + 1, digest), (size, sha256(b"another package").hexdigest())):
        with pytest.raises(Failed, match="other bytes"):
            snapshot.main("file", XZOOM, "0.3-29", str(other[0]), other[1], str(tmp_path / "bad"), fetch=debian)
    assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize(
    ("address", "version", "why"),
    [
        (XZOOM, "0.3-28", "status 404"),  # a version that snapshot does not know
        (XZOOM.replace("arm64", "armel"), "0.3-29", "no file for armel"),
    ],
)
def test_what_snapshot_does_not_have_is_said_and_not_guessed(debian, address, version, why):
    debian.pages[LISTED] = FILES
    with pytest.raises(Failed, match=why):
        snapshot.old(address, version, 1, "0" * 64, fetch=debian)


def test_a_line_that_breaks_is_tried_again_as_often_as_the_terms_say(debian):
    tries = []

    def broken(times: int):
        def page(headers, data):
            tries.append(times)
            if len(tries) <= times:
                raise Failed("EOF occurred in violation of protocol")
            return FILES

        return page

    debian.pages |= {LISTED: broken(2), FILE: b""}
    assert snapshot.old(XZOOM, "0.3-29", 0, sha256(b"").hexdigest(), fetch=debian) == b""
    tries.clear()
    debian.pages[LISTED] = broken(3)
    with pytest.raises(Failed, match="violation of protocol"):
        snapshot.old(XZOOM, "0.3-29", 0, sha256(b"").hexdigest(), fetch=debian)
    assert len(tries) == 3
