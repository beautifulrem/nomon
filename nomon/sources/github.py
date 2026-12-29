"""GitHub: the releases of a fixed list of projects. The terms file names for each the one file that stands for it."""

import re as _re
from collections.abc import Callable as _Callable
from collections.abc import Iterable as _Iterable
from collections.abc import Iterator as _Iterator
from pathlib import Path as _Path

from nomon.fetch import download as _download
from spec.codes import Refused as _Refused

from .memory import File as _File
from .memory import Memory as _Memory
from .memory import P as _P
from .memory import Version as _Version
from .memory import number as _number
from .memory import one_before as _one_before
from .memory import seconds as _seconds
from .package import fetch_pair as _fetch_pair
from .package import github_kind as _github_kind
from .package import normalise_file as _normalise_file
from .package import verify_pair as _verify_pair

__all__ = ["fetch", "list", "normalise", "verify"]

API = "https://api.github.com/repos"
DIGEST_FROM = "2025-07-01T00:00:00Z"
PROOF = "release-asset:digest:sha256"
NO_OLD_DIGEST = "none: old asset carries no upstream GitHub digest (added June 2025); size checked and SHA-256 computed"


def _versions(releases: _Iterable[dict], pattern: str) -> dict[str, dict]:
    """By tag the finished releases that have the file, each with the file."""
    versions = {}
    for release in releases:
        files = [file for file in release["assets"] if _re.fullmatch(pattern, file["name"])]
        early = release["draft"] or release["prerelease"] or not _number(release["tag_name"])
        if not early and files and files[0]["state"] == "uploaded":
            versions[release["tag_name"]] = {**release, "file": files[0]}
    return versions


def _verifiable_old(version: dict) -> bool:
    file = version["file"]
    return bool(file.get("digest")) or _seconds(file["created_at"]) < _seconds(DIGEST_FROM)


def _published(version: dict) -> tuple[int, str]:
    """When the file was public. Many projects add their files after the release."""
    release, file = _seconds(version["published_at"]), _seconds(version["file"]["created_at"])
    return (file, "asset:created_at") if file > release else (release, "release:published_at")


def _file(version: dict) -> _File:
    file = version["file"]
    digest = (file["digest"] or "").removeprefix("sha256:")
    return file["browser_download_url"], file["size"], digest or None, "stated"


def _project(since: _Memory, name: str) -> _Iterator[_Version]:
    page, before = since.look(f"{API}/{name}/releases?per_page=15")
    if page is None:
        return
    ours, known = since.terms["projects"][name], since.recall(f"tags {name}")
    versions = _versions(page.json(), ours["file"])
    since.remember(f"tags {name}", sorted({*versions, *(known or [])}))
    new = [] if known is None else sorted(versions.keys() - known)
    if not new:
        return
    raw, repository = since.keep(page), since.ask(f"{API}/{name}").json()
    times = {tag: _published(version)[0] for tag, version in versions.items()}
    for tag in new:
        version, old = versions[tag], _one_before(tag, times)
        published, published_from = _published(version)
        yield _Version(
            name=name,
            addresses=[f"https://github.com/{name}"],
            platform="linux-arm64",
            licence=ours.get("licence") or (repository["license"] or {}).get("spdx_id"),
            version_new=tag,
            version_old=old,
            new_files=[_file(version)],
            old_files=[_file(versions[old])] if old and _verifiable_old(versions[old]) else [],
            published=published,
            published_from=published_from,
            first_seen=page.at,
            absent=before,
            raw=raw,
            project_since=_seconds(repository["created_at"]),
            trace=min(_seconds(version["created_at"]), published),
            trace_from="release:created_at",  # the date of the tagged commit
        )


def list(since: _Memory) -> _Iterator[_Version]:
    for name in since.terms["projects"]:
        since.queue(name, None)
    yield from since.work(lambda name, _: _project(since, name))


def fetch(candidate: dict, folder: _Path, *, p: dict[str, int] = _P, get: _Callable = _download) -> dict:
    return _fetch_pair("github", candidate, folder, p=p, get=get)


def verify(files: dict) -> dict:
    old_entries = files.get("old_files") or []
    old_when = files.get("old_published")
    if (
        len(old_entries) == 1
        and old_entries[0][2] is None
        and type(old_when) is int
        and old_when >= _seconds(DIGEST_FROM)
    ):
        raise _Refused("T_FORMAT", f"{old_entries[0][0]}: missing upstream sha256 on post-June-2025 GitHub asset")
    return _verify_pair("github", files, stated_proof=PROOF, allow_unhashed_old=NO_OLD_DIGEST)


def normalise(
    file: _Path,
    output: _Path | None = None,
    *,
    limit: int | None = None,
    p: dict[str, int] = _P,
) -> dict:
    kind, path = _github_kind(file)
    return _normalise_file("github", kind, file, output, limit=limit, p=p, path=path)
