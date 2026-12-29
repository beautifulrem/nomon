"""Requests to hostile servers. Each server here is a real one on this machine."""

import gzip
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from nomon.sources import web


@contextmanager
def server(answer):
    """Run `answer(handler)` for each request; give the address of the server."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            answer(self)

        do_POST = do_GET
        do_HEAD = do_GET

        def log_message(self, format, *args):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    http.daemon_threads = True
    threading.Thread(target=http.serve_forever, args=(0.01,), daemon=True).start()
    try:
        yield f"http://127.0.0.1:{http.server_port}"
    finally:
        http.shutdown()
        http.server_close()


def send(body: bytes, status: int = 200, length: int | None = None, **headers: str):
    def answer(handler):
        handler.send_response(status)
        for name, value in headers.items():
            handler.send_header(name.replace("_", "-"), value)
        handler.send_header("Content-Length", str(len(body) if length is None else length))
        handler.end_headers()
        handler.wfile.write(body)

    return answer


def get(origin: str, path: str = "/", most_bytes=1000, seconds=5.0, headers=None, data=None, redirects=3, method=None):
    limits = {"origins": [origin], "most_bytes": most_bytes, "seconds": seconds, "redirects": redirects}
    return web.get(origin + path, **limits, headers=headers or {}, data=data, method=method)


def test_a_reply_has_body_headers_and_our_time():
    with server(send(b'{"a":1}', ETag='"x"')) as origin:
        reply = get(origin)
    assert (reply.status, reply.json(), reply.headers["etag"]) == (200, {"a": 1}, '"x"')
    assert abs(reply.at - time.time()) < 5


def test_the_request_names_the_project_and_nobody():
    seen = {}

    def answer(handler):
        seen.update(handler.headers.items(), body=handler.rfile.read(int(handler.headers.get("Content-Length", 0))))
        send(b"")(handler)

    with server(answer) as origin:
        get(origin, headers={"Accept": "text/x"}, data=b"question")
    # A source must be able to reach us. The address is the public repository, where anybody can open an issue.
    assert seen["User-Agent"] == "nomon-recorder/0.1 (+https://github.com/beautifulrem/nomon)"
    assert (seen["Accept"], seen["body"]) == ("text/x", b"question")


@pytest.mark.parametrize("status", [304, 404, 429, 500, 503])
def test_other_states_are_replies_too(status):
    with server(send(b"", status, Retry_After="7")) as origin:
        reply = get(origin)
    assert (reply.status, reply.headers["retry-after"]) == (status, "7")


def test_packed_replies_are_unpacked_within_the_limit():
    with server(send(gzip.compress(b"x" * 1000), Content_Encoding="gzip")) as origin:
        assert get(origin).body == b"x" * 1000
        with pytest.raises(web.Failed, match="more than 999 bytes"):
            get(origin, most_bytes=999)
    with server(send(gzip.compress(b"x" * 1000)[:-9], Content_Encoding="gzip")) as origin, pytest.raises(web.Failed):
        get(origin)
    with server(send(b"not packed", Content_Encoding="gzip")) as origin, pytest.raises(web.Failed):
        get(origin)


def test_a_reply_that_is_too_large_is_refused():
    with server(send(b"x" * 1001)) as origin, pytest.raises(web.Failed, match="more than 1000 bytes"):
        get(origin)


def test_a_reply_that_stops_early_is_refused():
    with server(send(b'{"a":1', length=900)) as origin, pytest.raises(web.Failed, match="cut off"):
        get(origin)


def slow_body(handler):
    handler.send_response(200)
    handler.send_header("Content-Length", "1000")
    handler.end_headers()
    while True:
        handler.wfile.write(b"x")
        time.sleep(0.05)


def slow_headers(handler):
    while True:
        handler.wfile.write(b"x")
        time.sleep(0.05)


@pytest.mark.parametrize("answer", [slow_body, slow_headers, lambda handler: time.sleep(5)])
def test_a_slow_server_cannot_hold_us(answer):
    with server(answer) as origin:
        start = time.monotonic()
        with pytest.raises(web.Failed):
            get(origin, seconds=0.4)
        assert time.monotonic() - start < 2


def test_redirects_stay_inside_the_named_origins_and_end():
    def answer(handler):
        step = int(handler.path[1:])
        send(b"end")(handler) if step == 0 else send(b"", 302, Location=f"/{step - 1}")(handler)

    with server(answer) as origin:
        assert get(origin, "/3").body == b"end"
        assert get(origin, "/4").status == 302
        assert get(origin, "/1", redirects=1).body == b"end"
        assert get(origin, "/1", redirects=0).status == 302
        with server(send(b"", 302, Location=f"{origin}/0")) as other, pytest.raises(web.Failed, match="not an address"):
            get(other)
    with server(send(b"", 302, Location="/")) as origin:
        assert get(origin).status == 302


def test_head_redirect_does_not_download_a_body_or_forward_a_token():
    seen = []

    def answer(handler):
        seen.append((handler.command, handler.headers.get("Authorization"), handler.headers.get("Accept-Encoding")))
        if handler.path == "/archive":
            send(b"", 302, Location="/file")(handler)
        else:
            send(b"", length=83_012_676)(handler)

    with server(answer) as origin:
        reply = get(origin, "/archive", method="HEAD", headers={"Authorization": "Bearer fixture"})
    assert reply.body == b"" and int(reply.headers["content-length"]) == 83_012_676
    assert seen == [("HEAD", "Bearer fixture", "identity"), ("HEAD", None, "identity")]


@pytest.mark.parametrize("url", ["http://127.0.0.1:1@evil.example/", "https://evil.example/", "file:///etc/passwd"])
def test_an_address_outside_the_named_origins_is_not_asked(url):
    with pytest.raises(web.Failed, match="not an address"):
        web.get(url, origins=["http://127.0.0.1:1"], most_bytes=1, seconds=1, redirects=0, headers={})


@pytest.mark.parametrize("body", [b'{"a":', b"<html>", b"\xff\xfe", b"[NaN]", b"[" * 100_000, b"9" * 5000])
def test_what_is_not_json_is_no_reply(body):
    with pytest.raises(web.Failed, match="not JSON"):
        web.Reply("https://x", 200, {}, body, 0).json()
