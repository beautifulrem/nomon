import base64
import json
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest

from nomon.sources.fdroid import REPO
from nomon.sources.record import terms_of
from nomon.sources.tasks import candidates_of

LAST_UPDATE = 1798043881378  # `added` of everything that came with the recorded index


@pytest.fixture
def fdroid(site):
    site = site("fdroid")
    site.index = json.loads((site.recorded / "index-v2.json").read_text())

    def publish(index: dict, timestamp: int, *before: tuple[dict, int]) -> None:
        """An index, and a difference file for each older index that is named with its time."""
        body = json.dumps(index).encode()
        entry = {"timestamp": timestamp, "index": {"name": "/index-v2.json", "sha256": sha256(body).hexdigest()}}
        diffs = {}
        for old, then in before:
            diff = json.dumps(_dict_diff(old, index)).encode()
            diffs[str(then)] = {"name": f"/diff/{then}.json", "sha256": sha256(diff).hexdigest(), "size": len(diff)}
            site.pages[f"{REPO}/diff/{then}.json"] = diff
        entry_bytes = json.dumps(entry | ({"diffs": diffs} if diffs else {})).encode()
        digest_b64 = base64.b64encode(sha256(entry_bytes).digest()).decode()
        manifest = f"Manifest-Version: 1.0\r\n\r\nName: entry.json\r\nSHA-256-Digest: {digest_b64}\r\n\r\n"
        jar = BytesIO()
        with ZipFile(jar, "w") as file:
            file.writestr("META-INF/MANIFEST.MF", manifest)
            file.writestr("entry.json", entry_bytes)
        site.pages |= {f"{REPO}/entry.jar": jar.getvalue(), f"{REPO}/index-v2.json": body}

    site.publish = publish
    before = deepcopy(site.index)
    for app in before["packages"].values():
        app["versions"] = {k: v for k, v in app["versions"].items() if v["added"] != LAST_UPDATE}
    publish(before, 1797797630992)
    site.before = before
    return site


def test_new_versions_come_with_a_new_index(fdroid):
    assert fdroid.run() == []
    before = fdroid.now
    assert fdroid.run(30) == []
    assert fdroid.asked == [f"{REPO}/entry.jar"]
    fdroid.publish(fdroid.index, 1798048593533)
    found = {row["name"]: row for row in fdroid.run(30)}
    assert sorted(found) == ["app.fayaz.otgmaster", "app.fedilab.nitterizeme", "app.fluffy"]
    row = found["app.fluffy"]  # one file for each type of processor
    assert row["new_files"][0][:2] == ["https://f-droid.org/repo/app.fluffy_1050.apk", 9464343]
    assert row["old_files"][0][:2] == ["https://f-droid.org/repo/app.fluffy_1040.apk", 9463842]
    assert (row["version_old"], row["version_new"]) == ("4.7.3 (1040)", "4.7.4 (1050)")
    assert (row["platform"], row["licence"]) == ("android-arm64-v8a", "GPL-3.0-or-later")
    assert row["addresses"][0] == "https://github.com/mlm-games/fluffy"
    assert (row["published"], row["project_since"]) == (1798048593, 1758365510)
    assert (row["first_seen"], row["absent"]) == (fdroid.now, before + 30 * 60)
    assert found["app.fedilab.nitterizeme"]["platform"] == "android"
    assert found["app.fayaz.otgmaster"]["platform"] == "android-arm64-v8a+armeabi-v7a+x86+x86_64"


def test_a_beta_and_another_key_are_not_what_users_get(fdroid):
    fdroid.publish(fdroid.index, 1)
    fdroid.run()
    index = deepcopy(fdroid.index)
    aurora, fluffy = index["packages"]["com.aurora.store"]["versions"], index["packages"]["app.fluffy"]["versions"]
    for versions, change in ((aurora, {"releaseChannels": ["Beta"]}), (fluffy, {})):
        newest = deepcopy(max(versions.values(), key=lambda v: v["manifest"]["versionCode"]))
        newest["manifest"]["versionCode"] += 1000
        newest["manifest"]["signer"] = {"sha256": ["other key"]} if not change else newest["manifest"]["signer"]
        versions["new"] = {**newest, **change}
    fdroid.publish(index, 2)
    assert fdroid.run(30) == []


def test_other_processors_on_both_sides_are_no_pair(fdroid):
    fdroid.publish(fdroid.index, 1)
    fdroid.run()
    index = deepcopy(fdroid.index)
    versions = index["packages"]["app.fayaz.otgmaster"]["versions"]
    newest = deepcopy(max(versions.values(), key=lambda v: v["manifest"]["versionCode"]))
    newest["manifest"] |= {"versionCode": 99, "nativecode": ["arm64-v8a"]}
    newest["file"]["sha256"] = "f" * 64
    versions["new"] = newest
    fdroid.publish(index, 2)
    assert [(row["version_old"], row["old_files"]) for row in fdroid.run(30)] == [(None, [])]


def test_an_index_that_the_signed_entry_does_not_name_is_refused(fdroid):
    """The signature is on the entry alone. Only the hash ties a whole and valid index to it."""
    fdroid.run()
    fdroid.publish(fdroid.index, 1798048593533)
    good = dict(fdroid.pages)
    fdroid.pages[f"{REPO}/index-v2.json"] = json.dumps(fdroid.index).replace("4.7.4", "9.9.9").encode()
    assert fdroid.run(30) == []
    assert (fdroid.last["outcome"], "other bytes than the signed entry says" in fdroid.last["error"]) == (
        "failed",
        True,
    )
    fdroid.pages = good
    assert len(fdroid.run(5)) == 3


def test_an_entry_larger_than_the_terms_allow_is_not_read(fdroid, limit):
    fdroid.run()
    fdroid.publish(fdroid.index, 1798048593533)
    limit("fdroid", most_entry_bytes=100)
    assert (fdroid.run(30), fdroid.last["outcome"]) == ([], "failed")
    fdroid.publish(fdroid.index, 1798048593533, (fdroid.before, 1797797630992))
    limit("fdroid", most_entry_bytes=200)  # enough for the list of hashes, not for the entry
    assert (fdroid.run(5), "entry.json exceeds" in fdroid.last["error"]) == ([], True)
    limit("fdroid", most_entry_bytes=1000)
    assert len(fdroid.run(5)) == 3


def broken_index(pages):
    pages[f"{REPO}/index-v2.json"] = pages[f"{REPO}/index-v2.json"][:-100]


@pytest.mark.parametrize(
    "break_it",
    [
        broken_index,
        lambda pages: pages.update({f"{REPO}/entry.jar": b"PK broken"}),
        lambda pages: pages.update({f"{REPO}/entry.jar": 502}),
        lambda pages: pages.update({f"{REPO}/index-v2.json": 503}),
    ],
)
def test_a_broken_reply_changes_nothing_and_the_next_run_finds_everything(fdroid, break_it):
    fdroid.run()
    fdroid.publish(fdroid.index, 1798048593533)
    good = dict(fdroid.pages)
    break_it(fdroid.pages)
    assert fdroid.run(30) == []
    assert fdroid.last["outcome"] == "failed"
    fdroid.pages = good
    assert len(fdroid.run(5)) == 3


def test_a_changed_shape_is_a_failed_run(fdroid):
    fdroid.run()
    index = deepcopy(fdroid.index)
    for app in index["packages"].values():
        app["releases"] = app.pop("versions")
    fdroid.publish(index, 2)
    assert fdroid.run(30) == []
    assert "KeyError: 'versions' (fdroid.py:" in fdroid.last["error"]


def _dict_diff(old: dict, new: dict) -> dict:
    """RFC 7396 JSON Merge Patch from `old` to `new`, as fdroidserver writes `/diff/<timestamp>.json`."""
    patch = {}
    for key in old.keys() - new.keys():
        patch[key] = None
    for key, value in new.items():
        if key not in old:
            patch[key] = value
        elif isinstance(value, dict) and isinstance(old[key], dict):
            sub = _dict_diff(old[key], value)
            if sub:
                patch[key] = sub
        elif value != old[key]:
            patch[key] = value
    return patch


def test_difference_files_give_the_same_candidates_without_fetching_the_full_index(fdroid):
    import base64

    assert fdroid.run() == []
    before_index = json.loads(fdroid.pages[f"{REPO}/index-v2.json"])
    diff_doc = _dict_diff(before_index, fdroid.index)
    # Also exercise deleting a package in the diff (`null` in RFC 7396).
    diff_doc.setdefault("packages", {})["com.aurora.store"] = None
    diff_bytes = json.dumps(diff_doc).encode()
    full_bytes = json.dumps(fdroid.index).encode()

    entry = {
        "timestamp": 1798048593533,
        "index": {"name": "/index-v2.json", "sha256": sha256(full_bytes).hexdigest()},
        "diffs": {
            "1797797630992": {
                "name": "/diff/1797797630992.json",
                "sha256": sha256(diff_bytes).hexdigest(),
                "size": len(diff_bytes),
            }
        },
    }
    entry_bytes = json.dumps(entry).encode()
    digest_b64 = base64.b64encode(sha256(entry_bytes).digest()).decode()
    manifest = f"Manifest-Version: 1.0\r\n\r\nName: entry.json\r\nSHA-256-Digest: {digest_b64}\r\n\r\n"
    jar = BytesIO()
    with ZipFile(jar, "w") as zf:
        zf.writestr("META-INF/MANIFEST.MF", manifest)
        zf.writestr("entry.json", entry_bytes)
    fdroid.pages = {
        f"{REPO}/entry.jar": jar.getvalue(),
        f"{REPO}/diff/1797797630992.json": diff_bytes,
    }

    # Tampered difference file is refused and leaves state clean.
    fdroid.pages[f"{REPO}/diff/1797797630992.json"] = diff_bytes.replace(b"4.7.4", b"9.9.9")
    assert fdroid.run(30) == []
    assert fdroid.last["outcome"] == "failed"
    assert "other bytes than the signed entry says" in fdroid.last["error"]

    # Valid difference file yields the exact same three candidates without asking `/index-v2.json`.
    fdroid.pages[f"{REPO}/diff/1797797630992.json"] = diff_bytes
    found = {row["name"]: row for row in fdroid.run(5)}
    assert sorted(found) == ["app.fayaz.otgmaster", "app.fedilab.nitterizeme", "app.fluffy"]
    assert f"{REPO}/index-v2.json" not in fdroid.asked
    assert f"{REPO}/diff/1797797630992.json" in fdroid.asked


def newer(index: dict, app: str, code: int, **facts) -> dict:
    """The index with one more version of an app."""
    index = deepcopy(index)
    versions = index["packages"][app]["versions"]
    version = deepcopy(max(versions.values(), key=lambda v: v["manifest"]["versionCode"]))
    digest = sha256(f"{app} {code}".encode()).hexdigest()
    version["file"] |= {"name": f"/{app}_{code}.apk", "sha256": digest}
    version["manifest"] |= {"versionCode": code, "versionName": str(code)}
    versions[digest] = version | facts
    return index


def test_one_difference_file_after_another_and_a_deletion_leave_what_the_full_index_has(fdroid):
    """The second one changes what the first one left. An app that is taken away and comes back starts anew."""
    fdroid.run()
    second = newer(fdroid.index, "app.fluffy", 1060)
    gone = second["packages"].pop("app.fedilab.nitterizeme")
    third = newer(second, "app.fluffy", 1070)
    third["packages"] |= newer({"packages": {"app.fedilab.nitterizeme": gone}}, "app.fedilab.nitterizeme", 99)[
        "packages"
    ]
    fdroid.publish(second, 2, (fdroid.before, 1797797630992))
    first = {row["name"]: (row["version_old"], row["version_new"]) for row in fdroid.run(30)}
    assert first["app.fluffy"] == ("4.7.3 (1040)", "1060 (1060)")
    fdroid.publish(third, 3, (second, 2))
    found = [(row["name"], row["version_old"], row["version_new"]) for row in fdroid.run(30)]
    assert found == [("app.fluffy", "1060 (1060)", "1070 (1070)"), ("app.fedilab.nitterizeme", None, "99 (99)")]
    assert fdroid.asked == [f"{REPO}/entry.jar", f"{REPO}/diff/2.json"]


@pytest.mark.parametrize("lost", [404, 503])
def test_without_the_difference_file_the_full_index_is_read(fdroid, lost):
    fdroid.run()
    fdroid.publish(fdroid.index, 2, (fdroid.before, 1797797630992))
    fdroid.pages[f"{REPO}/diff/1797797630992.json"] = lost
    assert len(fdroid.run(30)) == 3
    assert fdroid.asked == [f"{REPO}/{name}" for name in ("entry.jar", "diff/1797797630992.json", "index-v2.json")]


def test_an_app_without_arm64_is_no_task(fdroid):
    fdroid.run()
    other = newer(fdroid.before, "app.fayaz.otgmaster", 99)
    versions = other["packages"]["app.fayaz.otgmaster"]["versions"].values()
    max(versions, key=lambda v: v["manifest"]["versionCode"])["manifest"]["nativecode"] = ["armeabi-v7a", "x86_64"]
    fdroid.publish(other, 2)
    assert (fdroid.run(30), fdroid.last["outcome"]) == ([], "ok")


@pytest.mark.parametrize("side", ["new", "old"])
def test_a_version_with_closed_parts_is_refused_and_the_other_marks_are_not(fdroid, side):
    """`NonFreeAssets` says that the app holds material that is not free. `NonFreeNet` and others say nothing of what
    is in it. The mark can be on one version alone, and it comes with a difference file like everything else."""
    marked, other = {"antiFeatures": {"NonFreeAssets": {"en-US": "icons"}}}, {"antiFeatures": {"NonFreeNet": {}}}
    first = newer(fdroid.before, "app.fluffy", 2000, **(marked if side == "old" else other))
    first = newer(first, "app.fedilab.nitterizeme", 2000, **other)
    fdroid.publish(first, 1798048593532)
    fdroid.run()
    second = newer(first, "app.fluffy", 2001, **(marked if side == "new" else {"antiFeatures": {}}))
    second = newer(second, "app.fedilab.nitterizeme", 2001)
    fdroid.publish(second, 1798048593533, (first, 1798048593532))
    rows = {row["name"]: row for row in fdroid.run(30)}
    assert rows["app.fluffy"]["licence"] == "(GPL-3.0-or-later) AND LicenseRef-NonFreeAssets"
    taken = candidates_of([*rows.values()], 1798048000)
    assert [row["project"] for row in taken] == ["codeberg.org/tom79/untrackme"]


def test_the_limits_of_a_run_are_those_of_three_files(fdroid):
    """The entry, a difference file, and the full index if that is lost. One more for a redirect of the source."""
    assert terms_of("fdroid")["ask"]["most_requests"] == 4


def test_an_entry_jar_whose_manifest_digest_disagrees_is_refused(fdroid):
    fdroid.run()
    body = json.dumps(fdroid.index).encode()
    entry_bytes = json.dumps(
        {"timestamp": 1798048593533, "index": {"name": "/index-v2.json", "sha256": sha256(body).hexdigest()}}
    ).encode()
    bad_manifest = "Manifest-Version: 1.0\r\n\r\nName: entry.json\r\nSHA-256-Digest: wrongdigest=\r\n\r\n"
    jar = BytesIO()
    with ZipFile(jar, "w") as zf:
        zf.writestr("META-INF/MANIFEST.MF", bad_manifest)
        zf.writestr("entry.json", entry_bytes)
    fdroid.pages |= {f"{REPO}/entry.jar": jar.getvalue(), f"{REPO}/index-v2.json": body}
    assert fdroid.run(30) == []
    assert fdroid.last["outcome"] == "failed"


def test_an_entry_jar_missing_or_oversized_manifest_is_refused(fdroid, limit):
    fdroid.run()
    body = json.dumps(fdroid.index).encode()
    entry_bytes = json.dumps(
        {"timestamp": 1798048593533, "index": {"name": "/index-v2.json", "sha256": sha256(body).hexdigest()}}
    ).encode()

    no_manifest = BytesIO()
    with ZipFile(no_manifest, "w") as zf:
        zf.writestr("entry.json", entry_bytes)
    fdroid.pages |= {f"{REPO}/entry.jar": no_manifest.getvalue(), f"{REPO}/index-v2.json": body}
    assert fdroid.run(30) == []
    assert fdroid.last["outcome"] == "failed"
    assert "MANIFEST.MF" in fdroid.last["error"]

    digest_b64 = base64.b64encode(sha256(entry_bytes).digest()).decode()
    padded_manifest = (
        f"Manifest-Version: 1.0\r\nCreated-By: {'x' * 500}\r\n\r\n"
        f"Name: entry.json\r\nSHA-256-Digest: {digest_b64}\r\n\r\n"
    )
    huge_manifest = BytesIO()
    with ZipFile(huge_manifest, "w") as zf:
        zf.writestr("META-INF/MANIFEST.MF", padded_manifest)
        zf.writestr("entry.json", entry_bytes)
    limit("fdroid", most_entry_bytes=300)
    fdroid.pages[f"{REPO}/entry.jar"] = huge_manifest.getvalue()
    assert fdroid.run(5) == []
    assert fdroid.last["outcome"] == "failed"
    assert "MANIFEST.MF" in fdroid.last["error"]


def test_fdroid_apk_bundled_dependency_licences_do_not_override_index_licence_and_closed_words_fail(tmp_path):
    from nomon.sources import tasks
    from nomon.sources.memory import P
    from spec import formats
    from spec.codes import Refused
    from tests.test_tree import item, zipped

    mit = b"MIT License\nPermission is hereby granted, free of charge, to any person obtaining a copy"
    epl1 = b"JUnit\nEclipse Public License - v 1.0\nTHE ACCOMPANYING PROGRAM IS PROVIDED UNDER THE TERMS"
    old_apk = zipped(item(b"classes.dex", b"dex\n039\0old", method=0), item(b"META-INF/LICENSE.md", mit, method=0))
    new_apk = zipped(item(b"classes.dex", b"dex\n039\0new", method=0), item(b"LICENSE-junit.txt", epl1, method=0))
    blobs = {
        "https://f-droid.org/repo/app.fluffy_1040.apk": old_apk,
        "https://f-droid.org/repo/app.fluffy_1050.apk": new_apk,
    }

    def get(url, dest, limit, deadline, p, sha256_expected=None, headers=None):
        from nomon.fetch import Reply

        body = blobs[url]
        dest.write_bytes(body)
        return Reply(url, None, None, len(body), sha256(body).hexdigest())

    cand = {
        "domain": "android",
        "first_seen": 1798050000,
        "licence": "GPL-3.0-or-later",
        "new_files": [
            ["https://f-droid.org/repo/app.fluffy_1050.apk", len(new_apk), sha256(new_apk).hexdigest(), "stated"]
        ],
        "old_files": [
            ["https://f-droid.org/repo/app.fluffy_1040.apk", len(old_apk), sha256(old_apk).hexdigest(), "stated"]
        ],
        "platform": "android-arm64-v8a",
        "project": "github.com/mlm-games/fluffy",
        "project_since": 1758365510,
        "published": 1798048593,
        "published_from": "entry:timestamp",
        "source": "fdroid",
        "v": 1,
        "version_new": "4.7.4 (1050)",
        "version_old": "4.7.3 (1040)",
    }
    # Neither an open licence nor a text that nobody knows, as the app's own file, changes what the index says.
    for body in (mit, b"All rights reserved."):
        apk = zipped(item(b"classes.dex", b"dex\n039\0new", method=0), item(b"LICENSE", body, method=0))
        blobs[cand["new_files"][0][0]] = apk
        facts = [cand["new_files"][0][0], len(apk), sha256(apk).hexdigest(), "stated"]
        prepared = tasks._prepare_candidate(cand | {"new_files": [facts]}, tmp_path / "own", P, get, keep_trees=False)
        assert prepared["licence"] == "GPL-3.0-or-later"
    blobs[cand["new_files"][0][0]] = new_apk
    prepared = tasks._prepare_candidate(cand, tmp_path / "ok", P, get, keep_trees=False)
    assert prepared["licence"] == "GPL-3.0-or-later"
    assert (
        prepared["new_tree_sha256"]
        == sha256(formats.tree({"LICENSE-junit.txt": epl1, "classes.dex": b"dex\n039\0new"})).hexdigest()
    )

    closed_apk = zipped(
        item(b"classes.dex", b"dex\n039\0closed", method=0),
        item(b"META-INF/LICENSE.txt", b"Proprietary license: commercial use requires permission", method=0),
    )
    blobs["https://f-droid.org/repo/app.fluffy_1050.apk"] = closed_apk
    cand["new_files"] = [
        ["https://f-droid.org/repo/app.fluffy_1050.apk", len(closed_apk), sha256(closed_apk).hexdigest(), "stated"]
    ]
    with pytest.raises(Refused) as exc:
        tasks._prepare_candidate(cand, tmp_path / "closed", P, get, keep_trees=False)
    assert exc.value.code == "T_TERMS"
