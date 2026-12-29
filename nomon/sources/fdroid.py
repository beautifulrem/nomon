"""F-Droid: the newest stable version of each app that runs on arm64.

`entry.jar` names `index-v2.json` and the RFC 7396 difference files (`diff/<timestamp>.json`) with their hashes and time.
It comes over HTTPS; its signature is not checked (D131). A new index comes every few days.
"""

import base64 as _base64
import re as _re
from collections.abc import Callable as _Callable
from collections.abc import Iterator as _Iterator
from collections.abc import Sequence as _Sequence
from hashlib import sha256 as _sha256
from io import BytesIO as _BytesIO
from pathlib import Path as _Path
from typing import Any as _Any
from zipfile import ZipFile as _ZipFile

from nomon.fetch import download as _download
from nomon.foreign import loads as _loads

from .memory import File as _File
from .memory import Memory as _Memory
from .memory import P as _P
from .memory import Version as _Version
from .package import fetch_pair as _fetch_pair
from .package import normalise_file as _normalise_file
from .package import verify_pair as _verify_pair
from .web import Failed as _Failed

__all__ = ["fetch", "list", "normalise", "verify"]

REPO = "https://f-droid.org/repo"
PROOF = "entry.jar -> index-v2.json:file.sha256"
# Texts in many languages, media and lists for the shop. Dropped while reading, because the full index has 80 MB.
LONG = {"authorEmail", "authorName", "authorWebSite", "bitcoin", "categories", "changelog"}
LONG |= {"description", "donate", "featureGraphic", "features", "icon", "ipfsCIDv1", "liberapay", "litecoin"}
LONG |= {"localized", "openCollective", "promoGraphic", "screenshots", "src", "summary", "translation", "tvBanner"}
LONG |= {"usesPermission", "usesPermissionSdk23", "usesSdk", "video", "whatsNew"}
CLOSED_PARTS = "NonFreeAssets"  # the one mark of F-Droid for material in the app that is not free (D131)
MANIFEST = "META-INF/MANIFEST.MF"
ENTRY_DIGEST = _re.compile(r"Name:\s*entry\.json\r?\nSHA-256-Digest:\s*(\S+)")


def _prune(pairs: _Sequence[tuple[str, _Any]]) -> dict[str, _Any]:
    return {key: value for key, value in pairs if key not in LONG}


def _merge(target: _Any, patch: _Any) -> _Any:
    """RFC 7396 JSON Merge Patch for F-Droid `index-v2` difference files."""
    if not isinstance(patch, dict):
        return patch
    out = dict(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = _merge(out.get(key), value)
    return out


def _read_entry(body: bytes, most_bytes: int) -> dict:
    with _ZipFile(_BytesIO(body)) as jar:
        if MANIFEST not in jar.namelist():
            raise _Failed("entry.jar lacks META-INF/MANIFEST.MF")
        with jar.open(MANIFEST) as file:
            raw_manifest = file.read(most_bytes + 1)
        if len(raw_manifest) > most_bytes:
            raise _Failed("META-INF/MANIFEST.MF exceeds most_entry_bytes")
        with jar.open("entry.json") as file:
            raw_entry = file.read(most_bytes + 1)
        if len(raw_entry) > most_bytes:
            raise _Failed("entry.json exceeds most_entry_bytes")
        manifest = raw_manifest.decode("utf-8", "replace")
        found = ENTRY_DIGEST.search(manifest)
        expected = _base64.b64encode(_sha256(raw_entry).digest()).decode()
        if not found or found[1] != expected:
            raise _Failed("entry.jar manifest digest does not match entry.json")
    return _loads(raw_entry)


def _apps(packages: dict) -> dict[str, dict]:
    """Of each app what we need: its stable versions for arm64 with the key that new users get, by version code."""
    apps = {}
    for name, app in packages.items():
        facts, versions, closed = app["metadata"], [], []
        preferred = facts.get("preferredSigner")
        for version in app["versions"].values():
            manifest, file = version["manifest"], version["file"]
            native = sorted(manifest.get("nativecode", []))
            ours = manifest["signer"]["sha256"] == [preferred] and "releaseChannels" not in version
            if ours and (not native or "arm64-v8a" in native):
                label = f"{manifest['versionName']} ({manifest['versionCode']})"
                versions.append([manifest["versionCode"], label, native, file["name"], file["size"], file["sha256"]])
                if CLOSED_PARTS in version.get("antiFeatures", {}):
                    closed.append(file["sha256"])
        addresses = [facts[key] for key in ("sourceCode", "issueTracker", "webSite") if key in facts]
        since, licence = facts["added"] // 1000, facts.get("license")
        apps[name] = {"addresses": addresses, "closed": closed, "licence": licence, "since": since}
        apps[name]["versions"] = sorted(versions)
    return apps


def _file(version: _Sequence) -> _File:
    _, _, _, name, size, digest = version
    return REPO + name, size, digest, "stated"


def list(since: _Memory) -> _Iterator[_Version]:
    signed, before = since.look(f"{REPO}/entry.jar")
    if signed is None:
        return
    since.keep(signed)
    entry = _read_entry(signed.body, since.limits["most_entry_bytes"])
    last_ts, stored_packages = since.recall("timestamp"), since.recall("packages")
    diffs = entry.get("diffs") or {}
    use_diff = last_ts is not None and stored_packages is not None and str(last_ts) in diffs
    target = diffs[str(last_ts)] if use_diff else entry["index"]
    try:
        reply = since.ask(REPO + target["name"])
    except _Failed:
        if not use_diff:
            raise
        use_diff, target = False, entry["index"]
        reply = since.ask(REPO + target["name"])
    if _sha256(reply.body).hexdigest() != target["sha256"]:
        raise _Failed(f"{reply.url}: other bytes than the signed entry says")
    raw = since.keep(reply)
    parsed = reply.json(_prune)
    packages = _merge(stored_packages, parsed.get("packages", {})) if use_diff else parsed["packages"]
    apps = _apps(packages)
    known = since.recall("apps")
    since.remember("timestamp", entry["timestamp"])
    since.remember("packages", packages)
    since.remember("apps", apps)
    for name, app in apps.items() if known else ():
        older = known.get(name, {"versions": []})["versions"]
        if not app["versions"] or app["versions"][-1] in older:
            continue
        new = app["versions"][-1]
        old = next((version for version in reversed(older) if version[2] == new[2]), None)
        licence, closed = app["licence"], {*app["closed"], *known.get(name, {}).get("closed", [])}
        if closed & {version[5] for version in (new, old) if version}:
            licence = f"({licence}) AND LicenseRef-{CLOSED_PARTS}" if licence else f"LicenseRef-{CLOSED_PARTS}"
        yield _Version(
            name=name,
            addresses=app["addresses"],
            platform="-".join(["android", *(["+".join(new[2])] if new[2] else [])]),
            licence=licence,
            version_new=new[1],
            version_old=old[1] if old else None,
            new_files=[_file(new)],
            old_files=[_file(old)] if old else [],
            published=entry["timestamp"] // 1000,
            published_from="entry:timestamp",
            first_seen=reply.at,
            absent=before,
            raw=raw,
            project_since=app["since"],
        )


def fetch(candidate: dict, folder: _Path, *, p: dict[str, int] = _P, get: _Callable = _download) -> dict:
    return _fetch_pair("fdroid", candidate, folder, p=p, get=get)


def verify(files: dict) -> dict:
    return _verify_pair("fdroid", files, stated_proof=PROOF)


def normalise(
    file: _Path,
    output: _Path | None = None,
    *,
    limit: int | None = None,
    p: dict[str, int] = _P,
) -> dict:
    return _normalise_file("fdroid", "apk", file, output, limit=limit, p=p)
