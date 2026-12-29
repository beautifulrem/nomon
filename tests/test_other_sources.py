"""Failure cases for planned native sources."""

import bz2
import gzip
import json
import lzma
from compression import zstd
from contextlib import closing
from hashlib import sha256

import pytest

from nomon.sources import containers, firefox, record
from nomon.sources.memory import Memory, seconds
from nomon.sources.package import GoneFile, may_pass_on, may_store, open_licence
from nomon.sources.tasks import DEFERRED_LICENCE, _resolve_licence
from nomon.sources.web import Failed, Reply
from spec.codes import Refused
from spec.formats import tree
from tests.test_sources_contract import P
from tests.test_tree import END, entry


@pytest.mark.parametrize(("suffix", "pack"), [("xz", lzma.compress), ("bz2", bz2.compress)])
def test_oci_refuses_xz_and_bzip2_layers(suffix, pack, tmp_path):
    package, output = tmp_path / f"layer.tar.{suffix}", tmp_path / "layer.tree"
    package.write_bytes(pack(entry(b"usr/bin/tool", b"content") + END))
    with pytest.raises(Refused) as exc:
        containers.normalise(package, output)
    assert exc.value.code == "T_FORMAT"
    assert not output.exists()


@pytest.mark.parametrize(
    ("old", "new"),
    [("ubuntu", "ubuntu"), ("alpine", "busybox"), (None, "busybox")],
    ids=["unlisted", "cross-repo", "non-string"],
)
def test_oci_fetch_refuses_unapproved_or_invalid_blob_urls_before_download(old, new, tmp_path):
    digest = "a" * 64

    def file(repo):
        url = f"{containers.REGISTRY}/{repo}/blobs/sha256:{digest}" if repo else None
        return [url, 1, digest, "stated"]

    def forbidden(*args):
        pytest.fail("downloader was called")

    folder = tmp_path / "raw"
    with pytest.raises(Refused) as exc:
        containers.fetch({"old_files": [file(old)], "new_files": [file(new)]}, folder, get=forbidden)
    assert exc.value.code == "T_TERMS"
    assert not folder.exists()


@pytest.mark.parametrize(("status", "body"), [(401, b"not JSON"), (200, b"[]"), (200, b"null")])
def test_oci_authorisation_refuses_unusable_token_replies(status, body):
    with pytest.raises(Failed, match="did not issue a public pull token"):
        containers._authorise(Reply(containers.AUTH + "/token", status, {}, body, 0))


def test_firefox_retries_a_new_tag_when_checksums_are_not_yet_served(site, tmp_path, monkeypatch):
    recorded = site("firefox")
    terms = record.terms_of("firefox", planned=True)
    tag, old_tag = "162.0.2", "162.0.1"
    published = seconds("2026-12-21T12:00:00Z")
    built = seconds("2026-12-21T09:00:00Z")
    base = firefox.ARCHIVE + tag + "/"
    name = f"{firefox.VARIANT}/firefox-{tag}.tar.xz"
    old_file = (firefox.ARCHIVE + "old.tar.xz", 1, "b" * 64, "stated")
    monkeypatch.setattr(firefox, "_signed", lambda *_: built)
    monkeypatch.setattr(firefox, "_licence", lambda *_: ("MPL-2.0", built))
    monkeypatch.setattr(firefox, "_old", lambda *_: (old_tag, old_file, "MPL-2.0"))
    with closing(Memory(tmp_path, "firefox", terms, recorded, clock=lambda: recorded.now)) as memory:
        item = {"versions": {tag: "2026-12-21"}, "at": recorded.now, "before": None, "raw": "release-history"}
        memory.queue(tag, item)
        assert list(memory.work(lambda name, value: firefox._candidate(memory, name, value))) == []
        assert memory.waiting(tag) == item
        assert tag in memory.failed and tag not in memory.gone

        recorded.pages[base + "SHA256SUMS"] = f"{'a' * 64}  {name}\n".encode()
        recorded.pages[base + "SHA256SUMS.asc"] = b"signature"
        recorded.pages[base + name] = Reply(
            base + name, 200, {"content-length": "1", "last-modified": "21 Dec 2026 12:00:00 GMT"}, b"", 0
        )
        (candidate,) = memory.work(lambda name, value: firefox._candidate(memory, name, value))
        assert memory.waiting(tag) is None
        assert candidate.version_old == old_tag and candidate.version_new == tag
        assert candidate.first_seen == item["at"]
        assert candidate.published == published


@pytest.mark.parametrize("path", [b".wh..wh..opq", b"usr/.wh.etc", b"usr/.wh.etc/file"])
def test_oci_rejects_whiteouts_without_applying_a_layer(path, tmp_path):
    package, output = tmp_path / "blob", tmp_path / "tree"
    package.write_bytes(gzip.compress(entry(path) + END))
    with pytest.raises(Refused) as exc:
        containers.normalise(package, output)
    assert exc.value.code == "T_FORMAT"
    assert not output.exists()


def test_oci_verify_refuses_a_digest_that_differs_from_the_blob_url(tmp_path):
    blob = tmp_path / "blob"
    blob.write_bytes(b"unexpected bytes")
    digest = sha256(blob.read_bytes()).hexdigest()
    url = "https://registry-1.docker.io/v2/library/busybox/blobs/sha256:" + "a" * 64
    entry_ = [url, blob.stat().st_size, digest, "stated"]
    files = {"source": "containers", "old": blob, "new": blob, "old_files": [entry_], "new_files": [entry_]}
    with pytest.raises(GoneFile) as exc:
        containers.verify(files)
    assert exc.value.found_sha256 == digest


def test_firefox_bzip2_and_declared_licence(tmp_path):
    package, output = tmp_path / "firefox.tar.bz2", tmp_path / "tree"
    data = {b"firefox/LICENSE": b"MPL-2.0", b"firefox/bin": b"new"}
    package.write_bytes(bz2.compress(b"".join(entry(k, v) for k, v in data.items()) + END))
    result = firefox.normalise(package, output)
    assert result["licence"] == "MPL-2.0"
    assert output.read_bytes() == tree({k.decode(): v for k, v in data.items()})

    package.write_bytes(bz2.compress(entry(b"firefox/LICENSE", b"All rights reserved") + END))
    with pytest.raises(Refused) as exc:
        firefox.normalise(package, output)
    assert exc.value.code == "T_TERMS"
    assert not output.exists()


def test_firefox_rejects_a_changed_checksum_list_and_another_pin(tmp_path, monkeypatch):
    from tests.conftest import RECORDED

    fixture = json.loads((RECORDED / "firefox/releases.json").read_text())
    monkeypatch.setattr(firefox, "_SOURCES", tmp_path)
    (tmp_path / "key.txt").write_text(fixture["keyring"])
    terms = record.terms_of("firefox", planned=True) | {
        "signing": {"keyring": "key.txt", "fingerprint": fixture["fingerprint"]},
    }
    signed = fixture["releases"]["162.0.2"]
    sums, signature = signed["sums"].encode(), signed["signature"].encode()
    assert firefox._signed(sums, signature, terms) > 0
    with pytest.raises(Failed, match="pinned subkey"):
        firefox._signed(bytes([sums[0] ^ 1]) + sums[1:], signature, terms)
    terms["signing"]["fingerprint"] = "0" * 40
    with pytest.raises(Failed, match="pinned subkey"):
        firefox._signed(sums, signature, terms)


def test_oci_zstd_layer_licence_from_alpine_packages_is_fail_closed(tmp_path):
    package, output = tmp_path / "blob", tmp_path / "tree"
    good = b"P:busybox\nL:GPL-2.0-only\n\nP:alpine-release\nL:MIT\n"
    embedded = b"lib/apk/db/installed"
    package.write_bytes(zstd.compress(entry(embedded, good) + END))
    result = containers.normalise(package, output)
    assert result["licence"] == "GPL-2.0-only AND MIT"
    assert output.read_bytes() == tree({embedded.decode(): good})
    for bad in (b"P:busybox\n", good + b"\nP:other\nL:Proprietary\n"):
        package.write_bytes(zstd.compress(entry(embedded, bad) + END))
        with pytest.raises(Refused) as exc:
            containers.normalise(package, output)
        assert exc.value.code == "T_TERMS"
        assert not output.exists()


@pytest.mark.parametrize("source", ["firefox", "containers"])
def test_planned_terms_allow_verification_and_forbid_passing_on(source):
    terms = record.terms_of(source, planned=True)
    assert may_store(terms) and not may_pass_on(terms)


def test_container_manifest_hash_is_checked_before_its_layers(site, tmp_path):
    terms = record.terms_of("containers", planned=True)
    recorded = site("containers")
    digest = "sha256:" + "f" * 64
    url = f"{containers.REGISTRY}/busybox/manifests/{digest}"
    recorded.pages[url] = b'{"layers": []}'
    with (
        closing(Memory(tmp_path, "containers", terms, recorded)) as memory,
        pytest.raises(Failed, match="manifest does not match"),
    ):
        containers._layer(memory, "busybox", digest, {})


def test_a_new_container_tag_cannot_reintroduce_an_old_platform_manifest():
    known = {"1.36.0-musl": ("sha256:old", 10, 8), "1.36.1-musl": ("sha256:recent", 18, 15)}
    new = known | {"1.37.0-musl": ("sha256:old", 22, 21), "1.38.0-musl": ("sha256:new", 25, 23)}
    assert list(containers._new_tags(new, known)) == ["1.38.0-musl"]


def _hub_tag(name, date, digest):
    return {
        "name": name,
        "tag_last_pushed": date,
        "images": [
            {"os": "linux", "architecture": "arm64", "last_pushed": date, "digest": "sha256:" + digest * 64},
        ],
    }


@pytest.mark.parametrize("missing", ["images", "tag_last_pushed", "last_pushed"])
def test_docker_hub_skips_tags_with_null_metadata(missing):
    bad = _hub_tag("3.25.0", "2026-12-05T00:00:00Z", "f")
    if missing == "last_pushed":
        bad["images"][0][missing] = None
    else:
        bad[missing] = None
    good = _hub_tag("3.25.1", "2026-12-07T00:00:00Z", "e")
    assert set(containers._versions([bad, good], r"3\.25\.\d+")) == {"3.25.1"}


def test_tag_history_finds_the_nearest_predecessor_on_later_pages(site, tmp_path):
    terms = record.terms_of("containers", planned=True)
    recorded = site("containers")
    base = f"{containers.HUB}/alpine/tags"
    first, next_page = f"{base}?page_size=100", f"{base}?page=2&page_size=100"
    recorded.pages[first] = {"results": [_hub_tag("3.25.0", "2026-12-05T00:00:00Z", "f")]}
    with closing(Memory(tmp_path, "containers", terms, recorded, clock=lambda: recorded.now)) as memory:
        containers._project(memory, "alpine")
        recorded.pages[first] = {"results": [_hub_tag("3.25.2", "2026-12-09T00:00:00Z", "c")], "next": next_page}
        recorded.pages[next_page] = {"results": [_hub_tag("3.25.1", "2026-12-07T00:00:00Z", "e")]}
        containers._project(memory, "alpine")
        assert memory.waiting("alpine 3.25.2")["old"] == ["3.25.1", "sha256:" + "e" * 64]
        assert memory.waiting("alpine 3.25.1") is None


@pytest.mark.parametrize("source", ["containers", "firefox"])
def test_old_package_cannot_inherit_licence_from_new_package(source, tmp_path):
    old, new = tmp_path / "old.tree", tmp_path / "new.tree"
    old.write_bytes(tree({"bin/thing": b"old"}))
    new.write_bytes(tree({"LICENSE": b"MIT"}))
    row = {"source": source, "project": "example", "licence": DEFERRED_LICENCE}
    with pytest.raises(Refused) as exc:
        _resolve_licence(row, old, new, None, "MIT", P)
    assert exc.value.code == "T_TERMS"


def test_firefox_refuses_closed_release_metadata(site, tmp_path):
    terms = record.terms_of("firefox", planned=True)
    recorded = site("firefox")
    url = firefox.ARCHIVE + "test.sbom.json"
    recorded.pages[url] = {
        "metadata": {
            "component": {
                "name": "Firefox",
                "version": "162.0.2",
                "licenses": [{"license": {"id": "Proprietary"}}],
            }
        }
    }
    with (
        closing(Memory(tmp_path, "firefox", terms, recorded)) as memory,
        pytest.raises(Failed, match="missing or non-open"),
    ):
        firefox._licence(memory, url, "162.0.2")


@pytest.mark.network
def test_real_firefox_release_pair(tmp_path):
    terms = record.terms_of("firefox", planned=True)
    with closing(Memory(tmp_path / "record", "firefox", terms)) as memory:
        old = firefox._archive(memory, "162.0.1")
        new = firefox._archive(memory, "162.0.2")
    assert old and new
    files = firefox.fetch({"old_files": [old[0]], "new_files": [new[0]]}, tmp_path / "raw")
    proof = firefox.verify(files)
    assert proof["old_files"][0][2] == "4e94ed4330ff46b6acbcd89454c65483f8403bb48cb0513d68a017ec62f3d970"
    assert proof["new_files"][0][2] == "de62283e2f965c2e25a55d51e65842b96da354445abaa22417a1eceee81d5dac"
    trees = [firefox.normalise(files[side]) for side in ("old", "new")]
    assert trees[0]["sha256"] != trees[1]["sha256"]
    assert all(open_licence(pair[1]) == pair[1] for pair in (old, new))
    print("Firefox 162.0.1 and 162.0.2", [(item["bytes"], item["sha256"]) for item in trees])


@pytest.mark.network
@pytest.mark.parametrize(
    ("repo", "old_digest", "new_digest"),
    [
        (
            "busybox",
            "2f00809d318560dc1f14d7c10fffd18bfd4dd133b56b04f60fda7f45719b3950",
            "81532d323b8f9036ab1c304dbcfb9a1e1e3610115939e84badb1da5260cf428d",
        ),
        (
            "alpine",
            "ca854714302d4ae20c984954864dd1e314230ddbf2164d78300429d975f9c306",
            "b5ac4df5e99669dffdfe70f57cf3002dc86c84de66424814811c8c035428ed4a",
        ),
    ],
)
def test_real_docker_official_image_layers(repo, old_digest, new_digest, tmp_path):
    terms = record.terms_of("containers", planned=True)
    with closing(Memory(tmp_path / "record", "containers", terms)) as memory:
        auth = containers._authorise(memory.ask(containers._auth_url(repo)))
        old = containers._layer(memory, repo, "sha256:" + old_digest, auth)
        new = containers._layer(memory, repo, "sha256:" + new_digest, auth)
    files = containers.fetch({"old_files": [old], "new_files": [new]}, tmp_path / "raw")
    proof = containers.verify(files)
    assert proof["old_files"][0][2] == old[2] and proof["new_files"][0][2] == new[2]
    trees = [containers.normalise(files[side]) for side in ("old", "new")]
    assert trees[0]["sha256"] != trees[1]["sha256"]
    assert all(open_licence(item["licence"] or terms["projects"][repo].get("licence")) for item in trees)
    print(repo, [(item["bytes"], item["sha256"]) for item in trees])
