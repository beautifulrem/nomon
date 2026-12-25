"""Real packages give the tree that other readers give, on every machine.

    uv run pytest -m network tests/test_packages.py

Each line of tests/packages.jsonl pins one public package by address, size and SHA-256, and records what nomon/tree.py
made of it on a Mac with an ARM processor. The test downloads the packages once, 188 MiB, into the cache folder of
pytest, and builds each tree again. It must be the recorded one, and the one that readers without a line of our code
give: dpkg-deb, or bsdtar where there is none, and the modules tarfile and zipfile of Python. So a run on any machine
compares that machine with the first one.

A plain `pytest` leaves the test of the packages out, because it must pass without a network.

Nobody picked the packages one by one. In the order of the SHA-256 of their names: the first 24 apps of F-Droid under
12 MiB, and 12 packages under 8 MiB from each of the lists for arm64 and amd64 of Debian unstable of 2026-12-20. In the
order of downloads: wheels under 24 MiB of the first 8 projects of PyPI that build for Linux on both processors, and of
the first 6 that are pure Python. Chosen for a reason are six .deb with hard links, many links or many files, one .deb
and two wheels of before 2017, and six release archives, so that gz, xz, zst and bz2 all occur.
"""

import hashlib
import http.client
import io
import json
import re
import shutil
import subprocess
import tarfile
import urllib.request
import zipfile
from pathlib import Path

import pytest

from nomon import tree
from spec.params import load

RULES = load("testnet")
ROWS = [json.loads(line) for line in Path(__file__).with_name("packages.jsonl").read_text().splitlines()]
MIRRORS = ("//deb.debian.org/debian/", "//archive.debian.org/debian/")


def pinned(row: dict, file: Path) -> bool:
    with file.open("rb") as data:
        return (file.stat().st_size, hashlib.file_digest(data, "sha256").hexdigest()) == (row["size"], row["sha256"])


def fetched(row: dict, cache: Path) -> Path:
    """The package of a line. What is in the cache is checked again, so a damaged file there cannot pass."""
    package = cache / row["sha256"]
    if not package.exists():
        download(row, package.with_suffix(".part")).rename(package)
    assert pinned(row, package), f"{package} is not the file of {row['url']}"
    return package


def download(row: dict, target: Path) -> Path:
    """Takes the file from the first place that has the pinned bytes. A connection that ends early gives a short
    file and no error, so only a file that is right gets the name under which the cache keeps it."""
    url = row["url"]
    # The same bytes may stand elsewhere. F-Droid moves a version that is no longer among the newest to its archive.
    # The snapshot of Debian turns some networks away, and a mirror has a file as long as a release has it.
    places = [url, url.replace("//f-droid.org/repo/", "//f-droid.org/archive/")]
    places += [re.sub(r"//snapshot\.debian\.org/archive/debian/\w+/", mirror, url) for mirror in MIRRORS]
    failures = []
    for place in [*dict.fromkeys(places)] * 3:  # three times, because connections drop
        try:
            request = urllib.request.Request(place, headers={"User-Agent": "package-tree-test/1"})
            with urllib.request.urlopen(request, timeout=120) as reply, target.open("wb") as out:
                shutil.copyfileobj(reply, out)
            if pinned(row, target):
                return target
            failures.append(f"other bytes at {place}")
        except (OSError, http.client.HTTPException) as failure:
            failures.append(failure)
    pytest.fail(f"no download of {url}: {failures}")


def by_others(kind: str, package: Path) -> dict:
    """What tree.unpack answers, from the rule of docs/formats.md, section 4, and readers that are not ours."""
    files, links = zipped(package) if kind in ("wheel", "apk") else tarred(kind, package)
    count, digest = 0, hashlib.sha256()
    for path, content in sorted(files.items()):
        for piece in (path, b"\0%d\n" % len(content), content):
            digest.update(piece)
            count += len(piece)
    return {"bytes": count, "code": "ok", "links_left_out": links, "sha256": digest.hexdigest()}


def zipped(package: Path) -> tuple[dict[bytes, bytes], int]:
    with zipfile.ZipFile(package) as archive:
        entries = [info for info in archive.infolist() if not info.orig_filename.endswith("/")]
        # zipfile takes a name without the flag for UTF-8 as one of MS-DOS. This gives back the bytes of the archive.
        files = {
            info.orig_filename.encode("utf-8" if info.flag_bits & 0x800 else "cp437"): archive.read(info)
            for info in entries
        }
    assert len(files) == len(entries)
    return files, 0


def tarred(kind: str, package: Path) -> tuple[dict[bytes, bytes], int]:
    files, links, regular = {}, 0, 0
    with tar_of(kind, package) as archive:
        for member in archive:
            links += member.issym() or member.islnk() or member.isdev()
            if member.isreg():
                regular += 1
                content = archive.extractfile(member)
                assert content is not None
                files[member.name.encode("utf-8", "surrogateescape").removeprefix(b"./")] = content.read()
    assert len(files) == regular
    return files, links


def tar_of(kind: str, package: Path) -> tarfile.TarFile:
    """A release, or the files of a .deb as the tool of Debian hands them out. A Mac has bsdtar in its place."""
    if kind == "tar":
        return tarfile.open(package)
    theirs = (
        ["dpkg-deb", "--fsys-tarfile", package]
        if shutil.which("dpkg-deb")
        else ["bsdtar", "-xOf", package, "data.tar*"]
    )
    return tarfile.open(fileobj=io.BytesIO(subprocess.run(theirs, check=True, capture_output=True).stdout))


def test_a_download_that_ends_early_never_gets_into_the_cache(tmp_path, monkeypatch):
    content = b"a package"
    row = {"sha256": hashlib.sha256(content).hexdigest(), "size": len(content), "url": "https://example.org/package"}
    replies = iter([io.BytesIO(content[:4]), io.BytesIO(content)])
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_, **__: next(replies))
    assert fetched(row, tmp_path).read_bytes() == content
    assert [path.name for path in tmp_path.iterdir()] == [row["sha256"]]


@pytest.mark.network
@pytest.mark.parametrize("row", ROWS, ids=lambda row: row["url"].rsplit("/", 1)[1])
def test_a_real_package_gives_the_tree_that_other_readers_give(row, pytestconfig, tmp_path):
    package = fetched(row, pytestconfig.cache.mkdir("packages"))
    ours = tree.unpack(row["kind"], package, tmp_path / "tree", RULES["max_task_bytes"], RULES)
    assert ours == by_others(row["kind"], package) == row["tree"]
