"""One question to a source. Everything that its server could stretch has a limit here, and the caller names each.

Files are fetched with `nomon.fetch.download`. A recorder needs answers that are no file: "unchanged" to a question
with an ETag (status 304), "gone" (404, 410), "wait" (429 with the seconds), the headers that say of when a reply is
and where the next page is, a question in the body for the chain, and packed replies. docs/engine.md, section 6, has
the numbers.
"""

import gzip
import signal
import time
import urllib.error
import urllib.request
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPException
from typing import Any

from nomon.foreign import loads

AGENT = "nomon-recorder/0.1 (+https://github.com/beautifulrem/nomon)"  # who asks, and where to complain


class Failed(Exception):
    """No usable reply. The next run asks again."""


@dataclass(frozen=True)
class Reply:
    url: str
    status: int
    headers: dict[str, str]  # names in lower case
    body: bytes
    at: int  # our clock when the last byte was here

    def json(self, hook=None) -> Any:
        """The body as JSON. `hook` receives the pairs of each object, so that a large index need not fill the memory."""
        try:
            return loads(self.body, object_pairs_hook=hook, parse_constant=_no_number)
        except ValueError as error:
            raise Failed(f"{self.url}: not JSON: {error}") from None


def _no_number(name: str):
    raise ValueError(f"{name} is not a number in JSON")


def _check(url: str, origins: list[str]) -> None:
    if not any(url.startswith(origin + "/") for origin in origins):
        raise Failed(f"{url}: not an address of this source")


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to a named origin, and only `most` times. The one after that is the reply."""

    def __init__(self, origins: list[str], most: int):
        self.origins, self.left = origins, most

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check(newurl, self.origins)
        self.left -= 1
        if self.left < 0:
            return None
        moved = super().redirect_request(req, fp, code, msg, headers, newurl)
        if moved and req.get_method() == "HEAD":
            moved.method = "HEAD"
        return moved


@contextmanager
def _deadline(seconds: float):
    """A limit for everything together. A limit for each read would let a server send one byte at a time for ever."""

    def stop(*_):
        raise TimeoutError(f"not complete after {seconds} s")

    before = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, seconds, 1)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


def _read(answer, most_bytes: int) -> bytes:
    packed = answer.headers.get("Content-Encoding") == "gzip"
    body = (gzip.GzipFile(fileobj=answer) if packed else answer).read(most_bytes + 1)
    if len(body) > most_bytes:
        raise OSError(f"more than {most_bytes} bytes")
    if getattr(answer, "length", None):  # http.client does not complain by itself
        raise EOFError("cut off")
    return body


def get(
    url: str,
    *,
    origins: list[str],
    most_bytes: int,
    seconds: float,
    redirects: int,
    headers: dict[str, str],
    data: bytes | None = None,
    method: str | None = None,
) -> Reply:
    """Ask once. Any status is a reply; what is too large, too slow, cut off or somewhere else is `Failed`."""
    _check(url, origins)
    sent = {"User-Agent": AGENT, "Accept-Encoding": "identity" if method == "HEAD" else "gzip"}
    request = urllib.request.Request(url, data, sent, method=method)
    for name, value in headers.items():
        if name.lower() == "authorization":
            request.add_unredirected_header("Authorization", value)
        else:
            request.add_header(name, value)
    opener = urllib.request.build_opener(_Redirects(origins, redirects))
    try:
        with _deadline(seconds):
            try:
                answer = opener.open(request, timeout=seconds)
            except urllib.error.HTTPError as error:
                answer = error
            with answer:
                body = _read(answer, most_bytes)
                names = {name.lower(): value for name, value in answer.headers.items()}
                return Reply(answer.url, answer.status or 0, names, body, int(time.time()))
    except (OSError, HTTPException, EOFError, zlib.error) as error:
        raise Failed(f"{url}: {type(error).__name__}: {error}") from None
