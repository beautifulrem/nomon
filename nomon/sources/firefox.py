"""Mozilla release archives for en-US Firefox on Linux arm64."""

import re as _re
import subprocess as _subprocess
from base64 import b64decode as _b64decode
from collections.abc import Callable as _Callable
from collections.abc import Iterator as _Iterator
from email.utils import parsedate_to_datetime as _http_date
from pathlib import Path as _Path
from tempfile import TemporaryDirectory as _TemporaryDirectory

from nomon.fetch import download as _download
from spec.formats import HASH as _HASH

from .memory import File as _File
from .memory import Gone as _Gone
from .memory import Later as _Later
from .memory import Memory as _Memory
from .memory import P as _P
from .memory import Version as _Version
from .memory import number as _number
from .memory import seconds as _seconds
from .package import fetch_pair as _fetch_pair
from .package import normalise_file as _normalise_file
from .package import open_licence as _open_licence
from .package import verify_pair as _verify_pair
from .record import SOURCES as _SOURCES
from .web import Failed as _Failed

__all__ = ["fetch", "list", "normalise", "verify"]

HISTORY = "https://product-details.mozilla.org/1.0/firefox_history_"
ARCHIVE = "https://ftp.mozilla.org/pub/firefox/releases/"
VARIANT = "linux-aarch64/en-US"
PROOF = "Mozilla: signed SHA256SUMS"


def _history(since: _Memory) -> _Iterator[tuple[str, dict]]:
    versions: dict[str, str] = {}
    shown = []
    for kind in ("major", "stability"):
        url = f"{HISTORY}{kind}_releases.json"
        page, before = since.look(url)
        state = since.recall(kind, {})
        if page is not None:
            found = {
                tag: date
                for tag, date in page.json().items()
                if _re.fullmatch(r"[1-9]\d*(?:\.\d+)+", tag) and _re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)
            }
            new = found.keys() - state.keys() if state else []
            if new:
                raw = since.keep(page)
                shown.extend((tag, {"before": before, "raw": raw, "at": page.at}) for tag in sorted(new, key=_number))
            state |= found
            since.remember(kind, state)
        versions |= state
    for tag, proof in shown:
        yield tag, proof | {"versions": versions}


def _signed(sums: bytes, signature: bytes, terms: dict) -> int:
    """Only the Mozilla subkey reviewed in the terms may sign this cleartext."""
    with _TemporaryDirectory() as directory:
        root = _Path(directory)
        key, sig = root / "mozilla.gpg", root / "sums.asc"
        key.write_bytes(_b64decode((_SOURCES / terms["signing"]["keyring"]).read_text()))
        sig.write_bytes(signature)
        try:
            result = _subprocess.run(
                ["gpgv", "--homedir", directory, "--keyring", str(key), "--status-fd", "1", str(sig), "-"],
                input=sums,
                capture_output=True,
                timeout=terms["ask"]["most_seconds"],
                check=False,
            )
        except (OSError, _subprocess.TimeoutExpired) as error:
            raise _Failed(f"cannot check Mozilla signature: {error}") from None
    found = _re.findall(rb"^\[GNUPG:\] VALIDSIG ([0-9A-F]+) \S+ (\d+) ", result.stdout, _re.MULTILINE)
    if result.returncode or len(found) != 1 or found[0][0].decode() != terms["signing"]["fingerprint"]:
        raise _Failed("Mozilla SHA256SUMS lacks a valid signature by the pinned subkey")
    _, signed_at = found[0]
    return int(signed_at)


def _licence(since: _Memory, url: str, tag: str) -> tuple[str, int]:
    sbom = since.ask(url)
    data = sbom.json()["metadata"]
    root = data["component"]
    if root["name"] != "Firefox" or root["version"] != tag:
        raise _Failed(f"{url}: SBOM for another product or version")
    ids = [entry.get("license", {}).get("id", "") for entry in root["licenses"]]
    licence = _open_licence(" AND ".join(ids)) if all(ids) else None
    if not licence or since.terms["licence"]["required"] not in ids:
        raise _Failed(f"{url}: missing or non-open Firefox licence")
    since.keep(sbom)
    return licence, _seconds(data["timestamp"])


def _archive(since: _Memory, tag: str) -> tuple[_File, str, int, int] | None:
    base = f"{ARCHIVE}{tag}/"
    sums = since.ask(base + "SHA256SUMS")
    sig = since.ask(base + "SHA256SUMS.asc")
    signed_at = _signed(sums.body, sig.body, since.terms)
    since.keep(sums)
    since.keep(sig)
    name = f"{VARIANT}/firefox-{tag}"
    pattern = rf"^({_HASH})  ({_re.escape(name)}\.tar\.(?:xz|bz2))$"
    matches = _re.findall(pattern, sums.body.decode("ascii"), _re.MULTILINE)
    if not matches:
        return None
    if len(matches) != 1:
        raise _Failed(f"{base}: ambiguous arm64 archive hashes")
    digest, path = matches[0]
    licence, built = _licence(since, base + name + ".sbom.json", tag)
    url = base + path
    headers = since.ask(url, head=True).headers
    size = int(headers["content-length"])
    published = int(_http_date(headers["last-modified"]).timestamp())
    if not 0 < size <= _P["max_task_bytes"] + _P["max_package_overhead_bytes"]:
        raise _Failed(f"{url}: archive lies outside task size bounds")
    return (url, size, digest, "stated"), licence, published, min(signed_at, built)


def _old(since: _Memory, tag: str, versions: dict, published: int) -> tuple[str, _File, str] | None:
    newer = _number(tag)
    lower = (v for v in versions if _number(v)[:1] == newer[:1] and _number(v) < newer)
    for prior in sorted(lower, key=_number, reverse=True):
        try:
            answer = _archive(since, prior)
        except _Gone:
            continue
        if answer is None:
            continue
        file, licence, modified, _ = answer
        if modified <= published:
            return prior, file, licence
    return None


def _candidate(since: _Memory, tag: str, item: dict) -> _Iterator[_Version]:
    versions = item["versions"]
    try:
        current = _archive(since, tag)
    except _Gone as gone:
        raise _Later(str(gone)) from None
    if current is None:
        return
    file, licence, modified, built = current
    date = _seconds(versions[tag] + "T00:00:00Z")
    published = max(date, modified)
    if (previous := _old(since, tag, versions, published)) is None:
        return
    old, old_file, old_licence = previous
    yield _Version(
        name="Firefox",
        addresses=[since.terms["project"]["address"]],
        platform="linux-arm64",
        licence=licence if licence == old_licence else _open_licence(f"({old_licence}) AND ({licence})"),
        version_new=tag,
        version_old=old,
        new_files=[file],
        old_files=[old_file],
        published=published,
        published_from="product-details:release date and archive:Last-Modified",
        first_seen=item["at"],
        absent=item["before"],
        raw=item["raw"],
        project_since=_seconds(since.terms["project"]["since"]),
        trace=built,
        trace_from="SHA256SUMS signature and SBOM build time",
    )


def list(since: _Memory) -> _Iterator[_Version]:
    for tag, info in _history(since):
        since.queue(tag, info)
    yield from since.work(lambda tag, item: _candidate(since, tag, item))


def fetch(candidate: dict, folder: _Path, *, p: dict[str, int] = _P, get: _Callable = _download) -> dict:
    return _fetch_pair("firefox", candidate, folder, p=p, get=get, planned=True)


def verify(files: dict) -> dict:
    return _verify_pair("firefox", files, stated_proof=PROOF)


def normalise(file: _Path, output: _Path | None = None, *, limit: int | None = None, p: dict[str, int] = _P) -> dict:
    return _normalise_file("firefox", "tar", file, output, limit=limit, p=p, reject_closed=True)
