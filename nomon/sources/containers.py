"""Linux arm64 layers of public Docker Official Images pinned in the source terms."""

import re as _re
import time as _time
from collections.abc import Callable as _Callable
from collections.abc import Iterator as _Iterator
from hashlib import sha256 as _sha256
from pathlib import Path as _Path
from urllib.parse import urlencode as _urlencode

from nomon.fetch import download as _download
from spec.codes import Refused as _Refused
from spec.formats import HASH as _HASH

from .memory import File as _File
from .memory import Memory as _Memory
from .memory import P as _P
from .memory import Version as _Version
from .memory import one_before as _one_before
from .memory import seconds as _seconds
from .package import GoneFile as _GoneFile
from .package import fetch_pair as _fetch_pair
from .package import normalise_file as _normalise_file
from .package import verify_pair as _verify_pair
from .record import terms_of as _terms_of
from .web import Failed as _Failed
from .web import get as _web_get

__all__ = ["fetch", "list", "normalise", "verify"]

HUB = "https://hub.docker.com/v2/namespaces/library/repositories"
REGISTRY = "https://registry-1.docker.io/v2/library"
AUTH = "https://auth.docker.io"
MANIFESTS = ("application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json")
LAYERS = {
    "application/vnd.oci.image.layer.v1.tar",
    "application/vnd.oci.image.layer.v1.tar+gzip",
    "application/vnd.oci.image.layer.v1.tar+zstd",
    "application/vnd.docker.image.rootfs.diff.tar",
    "application/vnd.docker.image.rootfs.diff.tar.gzip",
}
PROOF = "OCI manifest: layer descriptor sha256"


def _auth_url(repo: str) -> str:
    return f"{AUTH}/token?" + _urlencode({"service": "registry.docker.io", "scope": f"repository:library/{repo}:pull"})


def _authorise(reply) -> dict[str, str]:
    data = reply.json() if reply.status == 200 else None
    token = data.get("token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not _re.fullmatch(r"[A-Za-z0-9_.-]+", token):
        raise _Failed("Docker Hub did not issue a public pull token")
    return {"Authorization": f"Bearer {token}"}


def _arm64(image: dict) -> bool:
    return (
        image.get("os") == "linux" and image.get("architecture") == "arm64" and image.get("variant") in (None, "", "v8")
    )


def _tag(tag: dict) -> tuple[str, int, int] | None:
    arms = [image for image in tag.get("images") or () if _arm64(image) and image.get("status", "active") == "active"]
    if len(arms) != 1 or not _re.fullmatch(rf"sha256:{_HASH}", arms[0].get("digest") or ""):
        return None
    arm = arms[0]
    image_time, tag_time = arm.get("last_pushed"), tag.get("tag_last_pushed")
    if not image_time or not tag_time:
        return None
    pushed = _seconds(image_time)
    return arm["digest"], max(pushed, _seconds(tag_time)), pushed


def _layer(since: _Memory, repo: str, digest: str, auth: dict) -> _File:
    base = f"{REGISTRY}/{repo}"
    page = since.ask(f"{base}/manifests/{digest}", auth | {"Accept": ", ".join(MANIFESTS)})
    if digest != f"sha256:{_sha256(page.body).hexdigest()}":
        raise _Failed(f"{page.url}: image manifest does not match the recorded digest")
    manifest = page.json()
    layers = manifest["layers"]
    if manifest["schemaVersion"] != 2 or manifest["mediaType"] not in MANIFESTS or len(layers) != 1:
        raise _Failed(f"{page.url}: expected an image manifest with one layer")
    layer = layers[0]
    content, size = layer["digest"], layer["size"]
    if not _re.fullmatch(rf"sha256:{_HASH}", content) or layer["mediaType"] not in LAYERS or layer.get("urls"):
        raise _Failed(f"{page.url}: unsupported layer descriptor")
    if type(size) is not int or not 0 < size <= _P["max_task_bytes"] + _P["max_package_overhead_bytes"]:
        raise _Failed(f"{page.url}: layer lies outside task size bounds")
    since.keep(page)
    return f"{base}/blobs/{content}", size, content.removeprefix("sha256:"), "stated"


def _pair(since: _Memory, key: str, item: dict) -> _Iterator[_Version]:
    repo, tag = key.split()
    old_tag, old_digest = item["old"]
    digest, published, trace = item["new"]
    project = since.terms["projects"][repo]
    auth = _authorise(since.ask(_auth_url(repo)))
    old = _layer(since, repo, old_digest, auth)
    new = _layer(since, repo, digest, auth)
    if old[2] == new[2] or since.recall(f"layer {repo} {new[2]}"):
        return
    since.remember(f"layer {repo} {old[2]}", True)
    since.remember(f"layer {repo} {new[2]}", True)
    yield _Version(
        name=repo,
        addresses=[project["address"]],
        platform="linux-arm64",
        licence=project.get("licence"),
        version_new=tag,
        version_old=old_tag,
        new_files=[new],
        old_files=[old],
        published=published,
        published_from="Docker Hub: tag_last_pushed and arm64 last_pushed",
        first_seen=item["at"],
        absent=item["before"],
        raw=item["raw"],
        project_since=_seconds(project["since"]),
        trace=trace,
        trace_from="Docker Hub: arm64 last_pushed",
    )


def _versions(rows, pattern: str) -> dict[str, tuple[str, int, int]]:
    tags = {}
    for row in rows:
        name = row["name"]
        if _re.fullmatch(pattern, name) and (info := _tag(row)):
            tags[name] = info
    return tags


def _new_tags(tags: dict, old: dict) -> _Iterator[str]:
    if not old:
        return
    seen = {details[0] for details in old.values()}
    for tag in sorted(tags.keys() - old.keys(), key=lambda tag: (tags[tag][1], tag)):
        if tags[tag][0] not in seen:
            seen.add(tags[tag][0])
            yield tag


def _past_tags(since: _Memory, endpoint: str, data: dict, pattern: str) -> dict:
    """Read the rest of this repository's tag list for predecessor selection."""
    tags, visited = {}, set()
    while link := data.get("next"):
        if not link.startswith(endpoint + "?") or link in visited:
            raise _Failed(f"{endpoint}: invalid next tag page")
        visited.add(link)
        page = since.ask(link)
        since.keep(page)
        data = page.json()
        tags = _versions(data["results"], pattern) | tags
    return tags


def _project(since: _Memory, repo: str) -> None:
    project = since.terms["projects"][repo]
    query = _urlencode(
        {"page_size": since.terms["ask"]["tags_per_page"]}
        | ({"name": project["tag_filter"]} if "tag_filter" in project else {})
    )
    endpoint = f"{HUB}/{repo}/tags"
    page, before = since.look(f"{endpoint}?{query}")
    if page is None:
        return
    data = page.json()
    tags = _versions(data["results"], project["tag"])
    if not tags:
        raise _Failed(f"{page.url}: no versioned arm64 image")
    old = since.recall(f"tags {repo}", {})
    fresh = tuple(_new_tags(tags, old))
    past = _past_tags(since, endpoint, data, project["tag"]) if fresh or not old else {}
    known = past | tags | old
    since.remember(f"tags {repo}", known)
    if not fresh:
        return
    proof = {"at": page.at, "before": before, "raw": since.keep(page)}
    times = {tag: details[1] for tag, details in known.items()}
    for tag in _new_tags(tags, past | old):
        if previous := _one_before(tag, times):
            since.queue(f"{repo} {tag}", proof | {"old": [previous, known[previous][0]], "new": known[tag]})


def list(since: _Memory) -> _Iterator[_Version]:
    for repo in since.terms["projects"]:
        _project(since, repo)
    yield from since.work(lambda key, item: _pair(since, key, item))


def _blob(url: object) -> tuple[str, str]:
    pattern = rf"{_re.escape(REGISTRY)}/([a-z0-9_-]+)/blobs/sha256:({_HASH})"
    match = _re.fullmatch(pattern, url) if isinstance(url, str) else None
    if match is None:
        raise _Refused("T_TERMS", f"{url}: expected a registry blob URL")
    repo, digest = match.groups()
    return repo, digest


def _live(terms: dict) -> _Callable:
    tokens: dict[str, dict[str, str]] = {}

    def get(url: str, dest: _Path, limit: int, deadline: float, p: dict[str, int]):
        repo, _ = _blob(url)
        if repo not in terms["projects"]:
            raise _Refused("T_TERMS", f"{repo}: container repository is outside the allowlist")
        if repo not in tokens:
            ask = terms["ask"]
            left = min(ask["most_seconds"], deadline - _time.monotonic())
            if left <= 0:
                raise _Refused("F_UNREACHABLE", "container pull deadline has passed")
            try:
                tokens[repo] = _authorise(
                    _web_get(
                        _auth_url(repo),
                        origins=ask["origins"],
                        most_bytes=ask["most_bytes"],
                        seconds=left,
                        redirects=0,
                        headers={},
                    )
                )
            except _Failed as error:
                raise _Refused("F_UNREACHABLE", str(error)) from None
        return _download(url, dest, limit, deadline, p, headers=tokens[repo])

    return get


def fetch(candidate: dict, folder: _Path, *, p: dict[str, int] = _P, get: _Callable = _download) -> dict:
    terms = _terms_of("containers", planned=True)
    repos = {_blob(entry[0])[0] for side in ("old_files", "new_files") for entry in (candidate.get(side) or [])}
    if len(repos) > 1 or repos - terms["projects"].keys():
        raise _Refused("T_TERMS", "container pair is outside the repository allowlist or crosses repositories")
    if get is _download:
        get = _live(terms)
    return _fetch_pair("containers", candidate, folder, p=p, get=get, planned=True)


def verify(files: dict) -> dict:
    answer = _verify_pair("containers", files, stated_proof=PROOF)
    for side in ("old_files", "new_files"):
        url, _, actual, _ = answer[side][0]
        _, expected = _blob(url)
        if actual != expected:
            raise _GoneFile(f"{url}: sha256 {actual} != {expected}", actual)
    return answer


def normalise(file: _Path, output: _Path | None = None, *, limit: int | None = None, p: dict[str, int] = _P) -> dict:
    return _normalise_file("containers", "layer", file, output, limit=limit, p=p, reject_closed=True)
