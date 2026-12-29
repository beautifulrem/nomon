import json
import sqlite3
from compression import zstd
from copy import deepcopy

import pytest

from nomon.sources.memory import P, seconds
from nomon.sources.pypi import INDEX

ROBOTS, CLOSED, PURE = "motrixsim-core", "steerable-agent-runtime-native", "economyapi"  # the last one is only Python
START = seconds("2026-12-24T10:36:00Z")


@pytest.fixture
def pypi(site):
    """The index as it was twice on 2026-12-24, with 80 minutes between. The memory begins with the first one."""
    site = site("pypi")
    site.now = START
    replies = json.loads((site.recorded / "replies.json").read_text())
    site.index, site.projects = replies["index"], replies["pages"]
    for name, page in site.projects.items():
        site.pages[f"{INDEX}{name}/"] = page
    for release, reply in replies["releases"].items():
        site.pages[f"https://pypi.org/pypi/{release.replace(' ', '/')}/json"] = reply
    site.releases = replies["releases"]
    site.pages[INDEX] = {
        "meta": {"_last-serial": replies["before"], "api-version": "1.4"},
        "projects": [{**project, "_last-serial": 1} for project in site.index["projects"]],
    }
    assert site.run() == []
    assert site.asked == [INDEX]
    site.pages[INDEX] = site.index

    def change(name: str) -> dict:
        """One more change of a project, which the index names. Returns its page."""
        serial = site.index["meta"]["_last-serial"] + 1
        site.index["meta"]["_last-serial"] = site.projects[name]["meta"]["_last-serial"] = serial
        next(project for project in site.index["projects"] if project["name"] == name)["_last-serial"] = serial
        return site.projects[name]

    def upload(name: str, version: str, at: str, **facts) -> None:
        """The newest arm64 wheel again, as another version."""
        file = deepcopy(next(f for f in reversed(change(name)["files"]) if "manylinux_2_17_aarch64" in f["filename"]))
        project, _, tags = file["filename"].split("-", 2)
        file |= {"filename": f"{project}-{version}-{tags}", "upload-time": at, "yanked": False, **facts}
        site.projects[name]["files"].append(file)
        site.pages[f"https://pypi.org/pypi/{name}/{version}/json"] = site.releases[f"{ROBOTS} 1.1.1"]

    site.change, site.upload = change, upload
    return site


def test_a_new_version_is_paired_with_the_one_before(pypi):
    found = {row["name"]: row for row in pypi.run(80)}
    assert sorted(found) == [ROBOTS, CLOSED]
    assert f"{INDEX}{PURE}/" in pypi.asked
    row = found[ROBOTS]
    ((address, size, digest, kind),) = row["new_files"]
    wheel = next(f for f in pypi.projects[ROBOTS]["files"] if f["url"] == address)
    # The last name in byte order, which is neither the first nor the last file of this release that was uploaded.
    assert wheel["filename"] == "motrixsim_core-1.1.1-cp313-cp313-manylinux_2_17_aarch64.manylinux2014_aarch64.whl"
    assert (size, digest, kind) == (wheel["size"], wheel["hashes"]["sha256"], "stated")
    assert "motrixsim_core-1.1.0-cp313-cp313-manylinux_2_17_aarch64" in row["old_files"][0][0]
    assert (row["version_old"], row["version_new"], row["platform"]) == ("1.1.0", "1.1.1", "linux-arm64")
    assert row["licence"] == "Apache-2.0"
    assert row["addresses"] == ["https://motrixsim.readthedocs.io", "https://github.com/Motphys/motrixsim-docs"]
    assert (row["published"], row["published_from"]) == (seconds("2026-12-24T10:54:45Z"), "upload-time")
    assert (row["trace"], row["trace_from"]) == (seconds("2026-12-24T10:45:19Z"), "first file of the release")
    assert row["project_since"] == seconds("2026-05-22T09:31:38Z")
    assert (row["first_seen"], row["absent"]) == (pypi.now, START)
    stored = zstd.decompress((pypi.folder / "days" / row["raw"]).read_bytes())
    assert json.loads(stored) == pypi.projects[ROBOTS]  # the reply that showed it first, for others to check
    assert found[CLOSED]["licence"] == "Other/Proprietary License"
    index = next(line for line in pypi.lines("replies") if line["url"] == INDEX)
    assert index["raw"] is None  # 48 MB each hour would fill the disk, and PyPI states all times itself


def test_a_version_is_noted_once(pypi):
    pypi.run(80)
    assert (pypi.run(60), pypi.asked) == ([], [INDEX])
    pypi.change(ROBOTS)
    assert (pypi.run(60), pypi.asked) == ([], [INDEX, f"{INDEX}{ROBOTS}/"])


def test_early_and_withdrawn_versions_do_not_count(pypi):
    pypi.run(80)
    pypi.upload(ROBOTS, "1.2.0rc1", "2026-12-24T12:00:00Z")
    pypi.upload(ROBOTS, "1.2.0.dev3", "2026-12-24T12:00:00Z")
    pypi.upload(ROBOTS, "1.1.2", "2026-12-24T12:00:00Z", yanked="broken")
    assert pypi.run(60) == []
    pypi.upload(ROBOTS, "1.1.1.post1", "2026-12-24T12:10:00Z")
    pypi.upload(ROBOTS, "1.1.3", "2026-12-24T12:20:00Z")
    assert [(row["version_old"], row["version_new"]) for row in pypi.run(60)] == [
        ("1.1.1", "1.1.1.post1"),
        ("1.1.1.post1", "1.1.3"),
    ]


def test_an_older_line_goes_on(pypi):
    pypi.run(80)
    pypi.upload(ROBOTS, "1.0.1", "2026-12-24T12:00:00Z")
    pypi.upload(ROBOTS, "0.9.0", "2026-12-24T12:00:00Z")
    assert [(row["version_old"], row["version_new"]) for row in pypi.run(60)] == [("1.0.0", "1.0.1"), (None, "0.9.0")]


def test_an_old_copy_of_a_page_is_asked_for_again(pypi):
    """The index names the change only once. A page from a cache that does not show it yet must not end the matter."""
    new = pypi.pages[f"{INDEX}{ROBOTS}/"]
    pypi.pages[f"{INDEX}{ROBOTS}/"] = {**new, "files": new["files"][:-6], "meta": {"_last-serial": 45_640_000}}
    assert [row["name"] for row in pypi.run(80)] == [CLOSED]
    assert list(pypi.last["items_failed"]) == [ROBOTS]
    pypi.pages[f"{INDEX}{ROBOTS}/"] = new
    (row,) = pypi.run(60)
    assert (row["name"], row["version_new"], row["absent"]) == (ROBOTS, "1.1.1", START)


def test_what_an_old_copy_shows_is_noted_at_once(pypi):
    """The copy can be from between two changes. Its versions are there, whatever came after it."""
    new = pypi.pages[f"{INDEX}{ROBOTS}/"]
    pypi.pages[f"{INDEX}{ROBOTS}/"] = {**new, "meta": {"_last-serial": 45_640_000}}
    assert sorted(row["name"] for row in pypi.run(80)) == [ROBOTS, CLOSED]
    assert (pypi.last["outcome"], pypi.last["waiting"]) == ("ok", 1)
    assert pypi.last["items_failed"][ROBOTS].endswith(f"a copy from before change {new['meta']['_last-serial']}")
    pypi.pages[f"{INDEX}{ROBOTS}/"] = new
    pypi.upload(ROBOTS, "1.1.2", "2026-12-24T12:20:00Z")
    assert [(row["version_old"], row["version_new"]) for row in pypi.run(60)] == [("1.1.1", "1.1.2")]
    assert pypi.last["waiting"] == 0


def test_a_version_whose_own_page_is_not_there_yet_waits_for_it(pypi):
    """The file list names it, the page with its licence and addresses comes later. The index says nothing more."""
    pypi.upload(ROBOTS, "1.1.2", "2026-12-24T11:00:00Z")
    page = pypi.pages.pop(f"https://pypi.org/pypi/{ROBOTS}/1.1.1/json")
    found = [(row["name"], row["version_new"]) for row in pypi.run(80)]
    assert sorted(found) == [(ROBOTS, "1.1.2"), (CLOSED, "1.0.20")]
    seen = pypi.now
    assert (pypi.last["outcome"], pypi.last["waiting"], pypi.last["items_gone"]) == ("ok", 1, {})
    assert pypi.last["items_failed"][ROBOTS].endswith("/1.1.1/json: status 404")
    assert pypi.run(60) == []
    pypi.pages[f"https://pypi.org/pypi/{ROBOTS}/1.1.1/json"] = page
    (row,) = pypi.run(60)
    assert (row["version_old"], row["version_new"], pypi.last["waiting"]) == ("1.1.0", "1.1.1", 0)
    assert (row["first_seen"], row["absent"]) == (seen, START)  # of the file list that showed it first
    assert pypi.run(60) == []


def test_a_wheel_that_takes_the_place_of_a_waiting_one_was_seen_later(pypi):
    page = pypi.pages.pop(f"https://pypi.org/pypi/{ROBOTS}/1.1.1/json")
    pypi.run(80)
    later = "motrixsim_core-1.1.1-cp399-cp399-manylinux_2_17_aarch64.whl"
    pypi.upload(ROBOTS, "1.1.1", "2026-12-24T12:00:00Z", filename=later, url=f"https://files.pythonhosted.org/{later}")
    pypi.pages[f"https://pypi.org/pypi/{ROBOTS}/1.1.1/json"] = page
    (row,) = pypi.run(60)
    assert row["new_files"][0][0].endswith(later)
    assert (row["first_seen"], row["absent"]) == (pypi.now, pypi.now - 60 * 60)


def test_a_rate_limit_on_another_release_keeps_the_first_sight_and_cleans_up(pypi):
    """A 404 on one release and a 429 on the next must not roll back when the first wheel was seen."""
    pypi.upload(ROBOTS, "1.1.2", "2026-12-24T11:00:00Z")
    first_page = deepcopy(pypi.projects[ROBOTS])
    missing = f"https://pypi.org/pypi/{ROBOTS}/1.1.1/json"
    limited = f"https://pypi.org/pypi/{ROBOTS}/1.1.2/json"
    pages = {missing: pypi.pages[missing], limited: pypi.pages[limited]}
    pypi.pages[missing] = 404
    pypi.pages[limited] = 429
    assert pypi.run(80) == []
    assert pypi.last["outcome"] == "wait"
    first = pypi.now
    pypi.change(ROBOTS)
    pypi.pages.update(pages)
    found = pypi.run(60)
    row = next(row for row in found if (row["name"], row["version_new"]) == (ROBOTS, "1.1.1"))
    stored = json.loads(zstd.decompress((pypi.folder / "days" / row["raw"]).read_bytes()))
    assert (row["first_seen"], row["absent"], stored) == (first, START, first_page)
    with sqlite3.connect(pypi.folder / "state/pypi.sqlite3") as state:
        assert state.execute("SELECT name FROM state WHERE name LIKE 'seen %'").fetchall() == []


def test_observations_of_a_waiting_release_go_away_when_the_project_leaves_the_queue(pypi):
    pypi.pages[f"https://pypi.org/pypi/{ROBOTS}/1.1.1/json"] = 404
    pypi.run(80)
    with sqlite3.connect(pypi.folder / "state/pypi.sqlite3") as state:
        assert state.execute("SELECT count(*) FROM state WHERE name LIKE 'seen %'").fetchone()[0] == 1
    for _ in range(P["max_record_item_seconds"] // 3600):
        pypi.run(60)
    assert list(pypi.last["items_given_up"]) == [ROBOTS]
    with sqlite3.connect(pypi.folder / "state/pypi.sqlite3") as state:
        assert state.execute("SELECT name FROM state WHERE name LIKE 'seen %'").fetchall() == []
    pypi.change(ROBOTS)
    pypi.run(60)
    pypi.pages[f"{INDEX}{ROBOTS}/"] = 404
    pypi.run(60)
    assert list(pypi.last["items_gone"]) == [ROBOTS]
    with sqlite3.connect(pypi.folder / "state/pypi.sqlite3") as state:
        assert state.execute("SELECT name FROM state WHERE name LIKE 'seen %'").fetchall() == []


def test_a_page_that_stays_behind_the_index_is_asked_for_two_days(pypi):
    """As it was on 2026-12-25: seven hours after the index named a change, the page had the number before it."""
    late = json.loads((pypi.recorded / "late.json").read_text())
    (entry,), name = late["index"]["projects"], late["page"]["name"]
    assert late["page"]["meta"]["_last-serial"] < entry["_last-serial"]
    pypi.index["projects"].append(entry)
    pypi.index["meta"] = late["index"]["meta"]
    pypi.pages[f"{INDEX}{name}/"] = pypi.projects[name] = late["page"]
    assert len(pypi.run(80)) == 2
    hours = P["max_record_item_seconds"] // 3600
    for _ in range(1, hours):
        assert (pypi.run(60), pypi.asked) == ([], [INDEX, f"{INDEX}{name}/"])
        assert (pypi.last["outcome"], pypi.last["waiting"], list(pypi.last["items_failed"])) == ("ok", 1, [name])
    assert (pypi.run(60), pypi.asked) == ([], [INDEX, f"{INDEX}{name}/"])
    assert (pypi.last["waiting"], pypi.last["items_failed"], list(pypi.last["items_given_up"])) == (0, {}, [name])
    assert (pypi.run(60), pypi.asked) == ([], [INDEX])
    pypi.change(name)  # the next change of the project is news again
    assert (pypi.run(60), pypi.asked, pypi.last["waiting"]) == ([], [INDEX, f"{INDEX}{name}/"], 0)


def test_a_time_of_absence_is_never_later_than_the_file(pypi):
    good = pypi.pages[f"{INDEX}{ROBOTS}/"]
    pypi.pages[f"{INDEX}{ROBOTS}/"] = 502
    pypi.run(80)
    pypi.pages[f"{INDEX}{ROBOTS}/"] = good
    pypi.change(PURE)
    (row,) = pypi.run(60)
    assert (row["version_new"], row["absent"]) == ("1.1.1", None)


@pytest.mark.parametrize(
    ("info", "licence"),
    [
        ({"license_expression": "MIT OR Apache-2.0", "license": "see file"}, "MIT OR Apache-2.0"),
        ({"license": "MIT License\n" + "x" * 30_000}, "MIT License\n" + "x" * 188),
        (
            {"license": None, "classifiers": ["License :: OSI Approved :: MIT License", "Topic :: Robots"]},
            "MIT License",
        ),
        ({"license": "", "classifiers": []}, None),
    ],
)
def test_the_licence_is_what_the_package_says(pypi, info, licence):
    pypi.releases[f"{ROBOTS} 1.1.1"]["info"] |= info
    assert {row["name"]: row["licence"] for row in pypi.run(80)}[ROBOTS] == licence


def test_broken_pages_do_not_stop_the_others(pypi):
    good = dict(pypi.pages)
    pypi.pages[f"{INDEX}{ROBOTS}/"] = b'{"name": "motrixsim-core", "files": [{"filen'
    pypi.pages[f"{INDEX}{PURE}/"] = 404
    assert [row["name"] for row in pypi.run(80)] == [CLOSED]
    assert (list(pypi.last["items_failed"]), list(pypi.last["items_gone"])) == ([ROBOTS], [PURE])
    pypi.pages = good
    assert [row["name"] for row in pypi.run(60)] == [ROBOTS]


def test_a_broken_index_loses_nothing(pypi):
    for broken in (json.dumps(pypi.index).encode()[:-40], 503, {"projects": pypi.index["projects"]}):
        pypi.pages[INDEX] = broken
        assert pypi.run(60) == []
        assert pypi.last["outcome"] == "failed"
    pypi.pages[INDEX] = pypi.index
    assert len(pypi.run(60)) == 2
