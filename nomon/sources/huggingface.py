"""Hugging Face: AI models that say which base they were tuned from, against that base.

The list by last change moves with every edit of a page, so the time of publication is that of the last commit that
touched a weight file.
"""

import re as _re
from collections.abc import Callable as _Callable
from collections.abc import Iterator as _Iterator
from collections.abc import Sequence as _Sequence
from pathlib import Path as _Path
from urllib.parse import urlencode as _urlencode

from nomon.fetch import download as _download

from .memory import Gone as _Gone
from .memory import Memory as _Memory
from .memory import P as _P
from .memory import Version as _Version
from .memory import seconds as _seconds
from .weights import (
    FIELDS,
    HUB,
    OPEN,
    REPOSITORY,
    _pages,
)
from .weights import WEIGHTS as WEIGHTS  # noqa: PLC0414 - re-exported for callers/tests
from .weights import fetch_sample as _fetch_sample
from .weights import licence_of as _licence_of
from .weights import normalise_sample as _normalise_sample
from .weights import page_of as _page_of
from .weights import verify_sample as _verify_sample
from .weights import weights_of as _weights_of

__all__ = ["fetch", "list", "normalise", "verify"]

QUERY = {"filter": "safetensors", "sort": "lastModified", "direction": -1, "limit": 1000, "expand": FIELDS}


def _tuned(model: dict) -> dict | None:
    """What we need of a model that anybody may use and that names the one model it was tuned from.

    Adapters, quantised copies and mergers name their base with another word.
    """
    tags = [tag for tag in (model.get("tags") or ()) if isinstance(tag, str)]
    bases = [tag.removeprefix("base_model:finetune:") for tag in tags if tag.startswith("base_model:finetune:")]
    licence = _licence_of(model)
    if model["gated"] or licence not in OPEN or len(bases) != 1 or not _re.fullmatch(REPOSITORY, bases[0]):
        return None
    allowed_base_tags = {f"base_model:{bases[0]}", f"base_model:finetune:{bases[0]}"}
    if any(tag.startswith("base_model:") and tag not in allowed_base_tags for tag in tags):
        return None
    return {"base": bases[0], "licence": licence, "sha": model["sha"]}


def _looks_of(found: dict) -> _Sequence[dict]:
    """The waiting revisions of a model in the order of their first sight, also from an older queue entry."""
    if "looks" in found:
        return found["looks"]
    earlier = found.get("earlier")
    first = [{"sha": earlier["sha"], "seen": earlier["seen"]}] if earlier else []
    return [*first, {"sha": found["sha"], "seen": found["seen"]}]


def _first_look(since: _Memory, name: str, found: dict, commit: str) -> dict:
    """The look that showed these weights first. A model that changes before we read it is listed again.

    The date of a commit does not say it: it can be older than the push. The first sight of each waiting revision is
    kept, and they are checked from the oldest on. If an earlier revision was removed, a time can be late, never too
    early.
    """
    looks = _looks_of(found)
    for look in looks:
        try:
            if look["sha"] == found["sha"] or _weights_of(since, name, look["sha"])[1] == commit:
                return look["seen"]
        except _Gone:  # that revision had no weights yet, or its history was removed
            pass
    return looks[-1]["seen"]


def _model(since: _Memory, name: str, found: dict) -> _Iterator[_Version]:
    files, commit, published = _weights_of(since, name, found["sha"])
    if since.recall(f"weights {name}") == commit:
        return  # only the page was edited
    since.remember(f"weights {name}", commit)
    base = _page_of(since, found["base"])
    old_licence = _licence_of(base)
    if base["gated"] or old_licence not in OPEN:
        return
    old_files, old_commit, old_published = _weights_of(since, base["id"], base["sha"])
    if old_published > published:
        return  # the base changed later, so this is not what the model was tuned from
    account = f"account {name.split('/')[0]}"
    if since.recall(account) is None:
        oldest = {"author": name.split("/")[0], "sort": "createdAt", "direction": 1, "limit": 1}
        models = since.ask(f"{HUB}/api/models?{_urlencode(oldest)}").json()
        since.remember(account, _seconds(models[0]["createdAt"]))
    yield _Version(
        name=name,
        addresses=[],
        platform="any",
        licence=" AND ".join(sorted({found["licence"], old_licence})),
        version_new=commit,
        version_old=old_commit,
        new_files=files,
        old_files=old_files,
        published=published,
        published_from="lastCommit:date",
        project_since=since.recall(account),
        **_first_look(since, name, found, commit),
    )


def _changed(since: _Memory) -> _Iterator[_Version]:
    """Queue the models that changed since the newest change of the last look."""
    newest, before = since.recall("newest", ["", None])
    first = None
    for page in _pages(since, f"{HUB}/api/models?{_urlencode(QUERY, doseq=True)}"):
        models = page.json()
        first = first or [models[0]["lastModified"], page.at]
        seen = {"first_seen": page.at, "absent": before, "raw": since.keep(page)}
        for model in models if newest else ():
            tuned = _tuned(model)
            if tuned and model["lastModified"] >= newest:
                waiting = since.waiting(model["id"])
                looks = _looks_of(waiting) if waiting else []
                if not any(look["sha"] == tuned["sha"] for look in looks):
                    looks = [*looks, {"sha": tuned["sha"], "seen": seen}][-since.limits["most_looks"] :]
                since.queue(model["id"], {**tuned, "looks": looks})
        if not newest or models[-1]["lastModified"] < newest:
            break
    since.remember("newest", first)
    yield from ()


def list(since: _Memory) -> _Iterator[_Version]:
    yield from since.each(_changed, lambda since: since.work(lambda *item: _model(since, *item)))


def fetch(candidate: dict, folder: _Path, *, p: dict[str, int] = _P, get: _Callable = _download) -> dict:
    return _fetch_sample("huggingface", candidate, folder, p=p, get=get)


def verify(files: dict, *, p: dict[str, int] = _P) -> dict:
    return _verify_sample("huggingface", files, p=p)


def normalise(
    file: _Path,
    output: _Path | None = None,
    *,
    limit: int | None = None,
    p: dict[str, int] = _P,
) -> dict:
    return _normalise_sample(file, output, limit=limit, p=p)
