"""A source that serves recorded replies, for the tests of the adapters."""

import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from nomon.sources import memory, record
from nomon.sources.record import run
from nomon.sources.web import Reply

RECORDED = Path(__file__).parent / "recorded"
NOON = 1_798_200_000  # 2026-12-25 12:00 UTC


class Site:
    """Pages by address, with an ETag as most sources have. `run` is one run of the real recorder with its real terms."""

    def __init__(self, source: str, folder: Path):
        self.source, self.folder, self.recorded = source, folder, RECORDED / source
        self.pages, self.asked, self.now = {}, [], NOON

    def __call__(self, url, *, origins, most_bytes, seconds, redirects, headers, data=None, method=None):
        assert any(url.startswith(origin + "/") for origin in origins)
        self.asked.append(url)
        page = self.pages.get(url)
        if callable(page):
            page = page(headers, data)
        if isinstance(page, Reply):
            assert method == "HEAD" and page.body == b""
            return replace(page, at=self.now)
        if page is None or isinstance(page, int):
            return Reply(url, page or 404, {}, b"", self.now)
        body = page if isinstance(page, bytes) else json.dumps(page).encode()
        assert len(body) <= most_bytes
        etag = f'"{sha256(body).hexdigest()}"'
        if headers.get("If-None-Match") == etag:
            return Reply(url, 304, {"etag": etag}, b"", self.now)
        return Reply(url, 200, {"etag": etag}, body, self.now)

    def run(self, minutes: int = 0) -> list[dict]:
        """Run after some minutes more. Returns what is new."""
        self.asked, self.now, before = [], self.now + minutes * 60, self.lines("candidates")
        code = run(self.source, self.folder, fetch=self, clock=lambda: self.now)
        self.last = self.lines("runs")[-1]
        assert code == (self.last["outcome"] == "failed")
        return self.lines("candidates")[len(before) :]

    def lines(self, kind: str) -> list[dict]:
        files = sorted(self.folder.glob(f"days/*/{self.source}.{kind}.jsonl"))
        return [json.loads(line) for file in files for line in file.read_text().splitlines()]


@pytest.fixture(autouse=True)
def disk(monkeypatch):
    """An empty disk for every test. How full this machine is must not decide whether a recorder warns or stops."""
    monkeypatch.setattr(record, "disk_usage", lambda folder: SimpleNamespace(total=1, used=0))


@pytest.fixture
def limit(monkeypatch):
    """Set limits in the terms of a source, for one test."""

    def set_(source: str, **limits: int) -> None:
        terms = record.terms_of(source)
        monkeypatch.setattr(record, "terms_of", lambda _: {**terms, "ask": {**terms["ask"], **limits}})

    return set_


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(memory.time, "sleep", lambda seconds: None)
    return lambda source: Site(source, tmp_path)
