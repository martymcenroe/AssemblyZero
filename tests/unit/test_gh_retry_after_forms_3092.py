"""see #3092: the retry helper reads both forms of Retry-After and caps its sleeps.

RFC 9110 10.2.3 lets `Retry-After` be delta-seconds or an HTTP-date. The
helper reads both; a value that is neither (a negative number included) is
refused as `requests.HTTPError`, inside the module's `RequestException`
promise, never as a `ValueError` out of `time.sleep`. Every sleep, the 429
wait and the 403 reset wait alike, is capped at `_MAX_SLEEP_S`.

A real HTTP server on 127.0.0.1 answers a scripted list of responses; only
the module's `time` is replaced, by a recorder whose `sleep` refuses a
negative length as the real one does.
"""
from __future__ import annotations

import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import requests

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import _gh_retry  # noqa: E402


class _ScriptedGitHub(ThreadingHTTPServer):
    """Answers each request with the next (status, headers) and counts them."""

    def __init__(self, script: list[tuple[int, dict[str, str]]]) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.script = list(script)
        self.requests = 0
        self.lock = threading.Lock()

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}/repos/owner/repo"


class _Handler(BaseHTTPRequestHandler):
    server: _ScriptedGitHub

    def do_GET(self) -> None:
        with self.server.lock:
            self.server.requests += 1
            status, headers = self.server.script.pop(0)
        payload = b"{}"
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        return


class _Clock:
    """The module's `time`: real `time()`, a `sleep` that records instead of waiting."""

    def __init__(self) -> None:
        self.sleeps: list[float] = []

    def time(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("sleep length must be non-negative")
        self.sleeps.append(seconds)


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    recorder = _Clock()
    monkeypatch.setattr(_gh_retry, "time", recorder)
    return recorder


@pytest.fixture
def serve(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    started: list[tuple[_ScriptedGitHub, threading.Thread]] = []

    def start(*script: tuple[int, dict[str, str]]) -> _ScriptedGitHub:
        server = _ScriptedGitHub(list(script))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        started.append((server, thread))
        return server

    try:
        yield start
    finally:
        for server, thread in started:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


def _http_date(offset_s: int) -> str:
    return format_datetime(datetime.now(timezone.utc) + timedelta(seconds=offset_s), usegmt=True)


def test_http_date_retry_after_is_honoured(serve, clock, operator_alerts):
    server = serve((429, {"Retry-After": _http_date(120)}), (200, {}))
    r = _gh_retry.request_with_retry("GET", server.url, "pat")
    assert r.status_code == 200
    assert server.requests == 2
    assert len(clock.sleeps) == 1
    assert 118 <= clock.sleeps[0] <= 120
    assert operator_alerts == []


def test_http_date_in_the_past_sleeps_zero(serve, clock, operator_alerts):
    server = serve((429, {"Retry-After": _http_date(-3600)}), (200, {}))
    r = _gh_retry.request_with_retry("GET", server.url, "pat")
    assert r.status_code == 200
    assert server.requests == 2
    assert clock.sleeps == [0]
    assert operator_alerts == []


def test_negative_retry_after_is_refused_as_http_error(serve, clock, operator_alerts, capsys):
    server = serve((429, {"Retry-After": "-5"}))
    with pytest.raises(requests.HTTPError, match="-5"):
        _gh_retry.request_with_retry("GET", server.url, "pat")
    assert server.requests == 1
    assert clock.sleeps == []
    assert "ERROR" in capsys.readouterr().err
    assert len(operator_alerts) == 1
    assert "-5" in operator_alerts[0]["cause"]


def test_huge_retry_after_is_capped(serve, clock, operator_alerts):
    server = serve((429, {"Retry-After": "999999"}), (200, {}))
    r = _gh_retry.request_with_retry("GET", server.url, "pat")
    assert r.status_code == 200
    assert server.requests == 2
    assert clock.sleeps == [3600]
    assert operator_alerts == []


def test_far_rate_limit_reset_is_capped(serve, clock, operator_alerts):
    reset = str(int(time.time()) + 10 * 86400)
    server = serve((403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset}), (200, {}))
    r = _gh_retry.request_with_retry("GET", server.url, "pat")
    assert r.status_code == 200
    assert server.requests == 2
    assert clock.sleeps == [3600]
    assert operator_alerts == []


def test_delta_seconds_retry_after_still_honoured(serve, clock, operator_alerts):
    server = serve((429, {"Retry-After": "5"}), (200, {}))
    r = _gh_retry.request_with_retry("GET", server.url, "pat")
    assert r.status_code == 200
    assert server.requests == 2
    assert clock.sleeps == [5]
    assert operator_alerts == []
