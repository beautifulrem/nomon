"""PyPI: new versions with a wheel for arm64 Linux.

The index gives every project the number of its last change. Each project that changed since our last look is read
once, and again in later runs while its page, or that of a new version, is from before the change.
"""

import re as _re
from collections.abc import Callable as _Callable
from collections.abc import Iterable as _Iterable
from collections.abc import Iterator as _Iterator
from collections.abc import Sequence as _Sequence
from pathlib import Path as _Path
from typing import Any as _Any

from nomon.fetch import download as _download

from .memory import File as _File
from .memory import Gone as _Gone
from .memory import Later as _Later
from .memory import Memory as _Memory
from .memory import P as _P
from .memory import Version as _Version
from .memory import one_before as _one_before
from .memory import seconds as _seconds
from .package import fetch_pair as _fetch_pair
from .package import normalise_file as _normalise_file
from .package import verify_pair as _verify_pair

__all__ = ["fetch", "list", "normalise", "verify"]

INDEX = "https://pypi.org/simple/"
JSON = {"Accept": "application/vnd.pypi.simple.v1+json"}
# Name, version, sometimes a build number, Python, its interface, platform. Early versions do not match.
WHEEL = r"[^-]+-(?P<version>\d+(\.\d+)*(\.post\d+)?)(-\d[^-]*)?-[^-]+-[^-]+-[^-]*manylinux[^-]*aarch64[^-]*\.whl"
PROOF = "simple-index:hashes.sha256 (wheel carries no mandatory signature)"


def _wheels(files: _Iterable[dict]) -> dict[str, _Sequence[dict]]:
    """By version the wheels for arm64 Linux that were not withdrawn."""
    wheels: dict = {}
    for file in files:
        match = _re.fullmatch(WHEEL, file["filename"])
        if match and not file["yanked"]:
            wheels.setdefault(match["version"], []).append(file)
    return wheels


def _first(files: _Iterable[dict]) -> int:
    return min(_seconds(file["upload-time"]) for file in files)


def _chosen(wheels: _Iterable[dict]) -> dict:
    """The one that stands for its version: the last name in byte order."""
    return max(wheels, key=lambda file: file["filename"].encode())


def _file(wheels: _Iterable[dict]) -> _File:
    file = _chosen(wheels)
    return file["url"], file["size"], file["hashes"]["sha256"], "stated"


def _licence(info: dict) -> str | None:
    """What the package says: an SPDX expression, or some text, or names from the list of PyPI."""
    named = [entry.split(" :: ")[-1] for entry in info["classifiers"] if entry.startswith("License :: ")]
    return (info["license_expression"] or info["license"] or " AND ".join(named))[:200] or None


def _version(since: _Memory, name: str, version: str, old: str | None, wheels: dict, seen: dict[str, _Any]) -> _Version:
    release = since.ask(f"https://pypi.org/pypi/{name}/{version}/json").json()
    info, published = release["info"], _first([_chosen(wheels[version])])
    seen = {**seen, "absent": seen["absent"] if seen["absent"] < published else None}
    return _Version(
        name=name,
        addresses=[url for url in (info["home_page"], *(info["project_urls"] or {}).values()) if url],
        platform="linux-arm64",
        licence=_licence(info),
        version_new=version,
        version_old=old,
        new_files=[_file(wheels[version])],
        old_files=[_file(wheels[old])] if old else [],
        published=published,
        published_from="upload-time",
        trace=min(_seconds(file["upload_time_iso_8601"]) for file in release["urls"]),
        trace_from="first file of the release",
        **seen,
    )


def _seen(since: _Memory, name: str, page: _Any, project: dict, chosen: dict[str, str]) -> dict[str, dict]:
    """For each listed wheel when we first saw it, saved before the pages of the versions are asked."""
    before = since.recall(f"seen {name}", {})
    kept, now = {}, None
    for version, url in chosen.items():
        key = f"{version} {url}"
        seen = before.get(key) or since.recall(f"seen {url}")
        since.forget(f"seen {url}")
        if seen is None:
            now = now or {
                "first_seen": page.at,
                "raw": since.keep(page),
                "project_since": _first(project["files"]),
                "absent": since.recall("absent"),
            }
            seen = now
        kept[key] = seen
    if kept:
        since.remember(f"seen {name}", kept)
    elif before:
        since.forget(f"seen {name}")
    since.commit()
    return kept


def _project(since: _Memory, name: str, serial: int) -> _Iterator[_Version]:
    page = since.ask(f"{INDEX}{name}/", JSON)
    project = page.json()
    wheels, known = _wheels(project["files"]), since.recall(f"versions {name}", [])
    times = {version: _first(files) for version, files in wheels.items()}
    new = [version for version, at in times.items() if at >= since.recall("start") and version not in known]
    chosen = {version: _chosen(wheels[version])["url"] for version in new}
    kept = _seen(since, name, page, project, chosen)
    late = None
    if project["meta"]["_last-serial"] < serial:
        # The cache of PyPI keeps a page for a day and is not always emptied at a change. What the copy shows is
        # there, but the change may be missing, and the index names a change only once.
        late = f"{page.url}: a copy from before change {serial}"
    for version, url in chosen.items():
        key = f"{version} {url}"
        try:
            found = _version(since, name, version, _one_before(version, times), wheels, kept[key])
        except _Gone as gone:  # its files are there, so its own page is only late
            late = str(gone)
            continue
        known.append(version)
        kept.pop(key)
        yield found
    if new:
        since.remember(f"versions {name}", known)
    if kept:
        since.remember(f"seen {name}", kept)
    else:
        since.forget(f"seen {name}")
    if late:
        raise _Later(late)


def _changed(since: _Memory) -> _Iterator[_Version]:
    """Queue every project that changed since the last look."""
    page, before = since.look(INDEX, JSON)
    if page is None:
        return
    since.note(page)
    last = since.recall("serial")

    def changed(pairs):
        """Drops the others of the 800,000 projects while the index is read. The first look only takes the number."""
        entry = dict(pairs)
        return entry if "name" not in entry or (last and entry["_last-serial"] > last) else None

    index = page.json(changed)
    for project in filter(None, index["projects"]):
        since.queue(project["name"], project["_last-serial"])
    since.remember("absent" if last else "start", before if last else page.at)
    since.remember("serial", index["meta"]["_last-serial"])
    yield from ()


def list(since: _Memory) -> _Iterator[_Version]:
    yield from since.each(_changed, lambda since: since.work(lambda *item: _project(since, *item)))


def fetch(candidate: dict, folder: _Path, *, p: dict[str, int] = _P, get: _Callable = _download) -> dict:
    return _fetch_pair("pypi", candidate, folder, p=p, get=get)


def verify(files: dict) -> dict:
    return _verify_pair("pypi", files, stated_proof=PROOF)


def normalise(
    file: _Path,
    output: _Path | None = None,
    *,
    limit: int | None = None,
    p: dict[str, int] = _P,
) -> dict:
    return _normalise_file("pypi", "wheel", file, output, limit=limit, p=p)
