import json
from copy import deepcopy

import pytest

from nomon.sources.github import API
from nomon.sources.memory import seconds
from nomon.sources.record import terms_of

PROJECTS = terms_of("github")["projects"]
PROMETHEUS, JUST, NEOVIM, RIPGREP = "prometheus/prometheus", "casey/just", "neovim/neovim", "BurntSushi/ripgrep"


def releases_of(name: str) -> str:
    return f"{API}/{name}/releases?per_page=15"


@pytest.fixture
def github(site):
    """Every project of the real list, without releases until a test publishes some."""
    site = site("github")
    site.replies = json.loads((site.recorded / "replies.json").read_text())
    for name in PROJECTS:
        site.pages[releases_of(name)] = []
    for name, replies in site.replies.items():
        site.pages[f"{API}/{name}"] = replies["repository"]

    def publish(name: str, *tags: str) -> dict:
        """Only the releases with these tags. Returns them by tag, so that a test can change them."""
        releases = [deepcopy(r) for r in site.replies[name]["releases"] if r["tag_name"] in tags]
        assert len(releases) == len(tags)
        site.pages[releases_of(name)] = releases
        return {release["tag_name"]: release for release in releases}

    site.publish = publish
    return site


def test_the_version_before_is_the_next_lower_number_and_not_the_one_before_in_time(github):
    old = "v3.13.6", "v3.16.0", "v3.16.0-rc.4", "v3.17.0-rc.0"
    github.publish(PROMETHEUS, *old)
    assert github.run() == []
    before = github.now
    github.publish(PROMETHEUS, *old, "v3.13.7", "v3.17.0", "v3.17.0-rc.1")
    found = {row["version_new"]: row for row in github.run(60)}
    assert {new: row["version_old"] for new, row in found.items()} == {"v3.17.0": "v3.16.0", "v3.13.7": "v3.13.6"}
    row = found["v3.17.0"]
    place = "https://github.com/prometheus/prometheus/releases/download"
    ((address, size, digest, kind),) = row["new_files"]
    assert address == f"{place}/v3.17.0/prometheus-3.17.0.linux-arm64.tar.gz"
    assert (size, kind, len(digest)) == (106473632, "stated", 64)
    assert row["old_files"][0][0] == f"{place}/v3.16.0/prometheus-3.16.0.linux-arm64.tar.gz"
    assert (row["name"], row["addresses"]) == (PROMETHEUS, ["https://github.com/prometheus/prometheus"])
    assert (row["platform"], row["licence"]) == ("linux-arm64", "Apache-2.0")
    assert (row["published"], row["published_from"]) == (seconds("2026-12-11T09:08:54Z"), "release:published_at")
    assert row["project_since"] == seconds("2012-11-24T11:14:12Z")
    assert (row["trace"], row["trace_from"]) == (
        seconds(github.replies[PROMETHEUS]["releases"][0]["created_at"]),
        "release:created_at",
    )
    assert (row["first_seen"], row["absent"]) == (github.now, before)
    assert (github.folder / "days" / row["raw"]).exists()


def test_a_release_counts_when_its_file_is_there(github):
    github.publish(JUST, "1.59.0")
    github.run()
    release = github.publish(JUST, "1.59.0", "1.60.0")["1.60.0"]
    file = next(asset for asset in release["assets"] if "aarch64-unknown-linux-musl" in asset["name"])
    release["assets"].remove(file)
    assert github.run(60) == []
    release["assets"].append(file | {"state": "starter", "size": 0, "digest": None})
    assert github.run(60) == []
    release["assets"][-1] = file
    (row,) = github.run(60)
    assert (row["version_old"], row["version_new"]) == ("1.59.0", "1.60.0")
    assert release["published_at"] < file["created_at"]
    assert (row["published"], row["published_from"]) == (seconds(file["created_at"]), "asset:created_at")
    assert github.run(60) == []


def test_moving_tags_drafts_and_early_versions_are_no_versions(github):
    github.publish(NEOVIM, "v0.12.7")
    github.run()
    draft = github.publish(NEOVIM, "v0.12.7", "stable", "nightly", "v0.13.0")["v0.13.0"]
    draft["draft"] = True
    assert github.run(60) == []
    draft["draft"] = False
    draft["prerelease"] = True
    assert github.run(60) == []
    draft["prerelease"] = False
    (row,) = github.run(60)
    assert (row["version_old"], row["version_new"]) == ("v0.12.7", "v0.13.0")
    assert row["licence"] == "Apache-2.0 AND Vim"  # GitHub itself says NOASSERTION


def test_an_old_release_that_comes_back_is_not_new(github):
    github.publish(RIPGREP, "14.1.1", "15.0.0", "15.1.0", "15.2.0")
    github.run()
    github.publish(RIPGREP, "15.0.0", "15.1.0", "15.2.0")
    assert github.run(60) == []
    github.publish(RIPGREP, "14.1.1", "15.0.0", "15.1.0", "15.2.0")
    assert github.run(60) == []


def test_a_file_from_before_github_had_hashes(github):
    github.publish(RIPGREP, "14.1.1")
    github.run()
    github.publish(RIPGREP, "14.1.1", "15.0.0")
    (row,) = github.run(60)
    assert row["old_files"][0][2] is None
    assert row["new_files"][0][2] is None or len(row["new_files"][0][2]) == 64


def test_only_what_was_there_before_can_be_the_version_before(github):
    github.publish(PROMETHEUS, "v3.13.6")
    github.run()
    releases = github.publish(PROMETHEUS, "v3.13.6", "v3.13.7", "v3.16.0")
    releases["v3.16.0"]["published_at"] = "2026-12-23T00:00:00Z"
    releases["v3.13.7"]["published_at"] = "2026-12-24T00:00:00Z"
    found = {row["version_new"]: row["version_old"] for row in github.run(60)}
    assert found == {"v3.16.0": "v3.13.6", "v3.13.7": "v3.13.6"}


def test_one_broken_project_does_not_stop_the_others(github):
    github.publish(JUST, "1.59.0")
    github.publish(PROMETHEUS, "v3.13.6")
    github.run()
    github.publish(JUST, "1.59.0", "1.60.0")
    github.publish(PROMETHEUS, "v3.13.6", "v3.13.7")
    good = dict(github.pages)
    github.pages[releases_of(JUST)] = b'[{"tag_name": "1.60.0", "draft": fal'
    github.pages[releases_of(NEOVIM)] = [{"tag": "v0.13.0"}]
    github.pages[releases_of(RIPGREP)] = 502
    assert [row["name"] for row in github.run(60)] == [PROMETHEUS]
    assert sorted(github.last["items_failed"]) == [RIPGREP, JUST, NEOVIM]
    github.pages = good
    assert [row["name"] for row in github.run(60)] == [JUST]


def test_the_limit_of_github_loses_nothing(github):
    """The limit is met after the news was seen, but before the project itself could be asked about."""
    github.publish(JUST, "1.59.0")
    github.run()
    github.publish(JUST, "1.59.0", "1.60.0")
    github.pages[f"{API}/{JUST}"] = 429
    assert github.run(60) == []
    assert github.last["outcome"] == "wait"
    github.pages[f"{API}/{JUST}"] = github.replies[JUST]["repository"]
    assert [row["version_new"] for row in github.run(60)] == ["1.60.0"]


def test_an_hour_of_looks_stays_below_the_limit(github):
    github.run()
    assert len(github.asked) == len(PROJECTS) <= 40  # of 60 requests an hour; the rest is for what is new


def test_the_first_file_of_a_project_is_new_but_has_nothing_before_it(github):
    github.run()
    github.publish(JUST, "1.60.0")
    assert [(row["version_new"], row["version_old"], row["old_files"]) for row in github.run(60)] == [
        ("1.60.0", None, [])
    ]


def test_an_unverifiable_post_june_2025_predecessor_is_not_skipped(github):
    releases = github.publish(PROMETHEUS, "v3.13.6", "v3.16.0")
    for asset in releases["v3.16.0"]["assets"]:
        asset["digest"] = None
    github.run()
    releases = github.publish(PROMETHEUS, "v3.13.6", "v3.16.0", "v3.17.0")
    for asset in releases["v3.16.0"]["assets"]:
        asset["digest"] = None
    (row,) = github.run(60)
    assert row["version_new"] == "v3.17.0"
    assert row["version_old"] == "v3.16.0"
    assert row["old_files"] == []
