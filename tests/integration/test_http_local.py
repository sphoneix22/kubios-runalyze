"""Integration tests for the real urllib transport against 127.0.0.1."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Mapping

import pytest

from kubios_runalyze.models import CSV_COLUMNS, Measurement
from kubios_runalyze.runalyze import RunalyzeClient


@dataclass(frozen=True)
class Received:
    method: str
    path: str
    headers: Mapping[str, str]
    body: bytes

    @property
    def json(self) -> object:
        return json.loads(self.body.decode("utf-8"))


@dataclass
class _Script:
    responses: list[tuple[int, Mapping[str, str], bytes]] = field(default_factory=list)
    received: list[Received] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 - stdlib naming
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        script: _Script = self.server.script  # type: ignore[attr-defined]
        with script.lock:
            script.received.append(
                Received(
                    method=self.command,
                    path=self.path,
                    headers={key: value for key, value in self.headers.items()},
                    body=body,
                )
            )
            status, headers, response_body = script.responses.pop(0)
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(response_body)))
        self.end_headers()
        self.wfile.write(response_body)

    def do_GET(self) -> None:  # noqa: N802
        self.send_error(405)

    def log_message(self, format: str, *args: object) -> None:
        pass


class _Server(ThreadingHTTPServer):
    script: _Script

    def __init__(self, script: _Script) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.script = script


@pytest.fixture
def server():
    script = _Script()
    httpd = _Server(script)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = httpd.server_address[:2]
        yield script, f"http://{host}:{port}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


class Sleeps(list[float]):
    def __call__(self, seconds: float) -> None:
        self.append(seconds)


def make_measurement(**overrides: str) -> Measurement:
    values = {name: "" for name in CSV_COLUMNS[:-1]}
    values.update(
        {
            "measured_at": "2026-12-01T06:55:00+01:00",
            "readiness_percent": "61",
            "readiness_category": "Normal readiness",
            "heart_rate_bpm": "74",
            "rmssd_ms": "44",
        }
    )
    values.update(overrides)
    return Measurement(values=values)


def make_client(base_url: str, sleeps: Sleeps | None = None) -> RunalyzeClient:
    return RunalyzeClient(
        "secret-token",
        base_url=base_url,
        sleep=sleeps if sleeps is not None else Sleeps(),
        jitter=lambda: 0.0,
    )


def test_real_post_carries_headers_and_json_body(server) -> None:
    script, base_url = server
    script.responses.append((201, {"Content-Type": "application/json"}, b'{"id": 1}'))

    outcome = make_client(base_url).send_hrv(make_measurement())

    assert outcome.status == "sent"
    assert outcome.http_status == 201
    assert len(script.received) == 1
    request = script.received[0]
    assert request.method == "POST"
    assert request.path == "/api/v1/metrics/hrv"
    lowered = {key.lower(): value for key, value in request.headers.items()}
    assert lowered["token"] == "secret-token"
    assert lowered["content-type"] == "application/json"
    assert lowered["accept"] == "application/json"
    assert lowered["user-agent"].startswith("kubios-runalyze/")
    assert "authorization" not in lowered
    assert request.json == {
        "date_time": "2026-12-01T05:55:00Z",
        "rmssd": 44,
        "measurement_type": "awake",
        "source": "api",
    }


def test_real_post_hr_uses_carrier_and_heart_rate(server) -> None:
    script, base_url = server
    script.responses.append((201, {}, b"{}"))

    outcome = make_client(base_url).send_hr(make_measurement())

    assert outcome.status == "sent"
    request = script.received[0]
    assert request.path == "/api/v1/metrics/heartRateRest"
    assert request.json == {
        "date_time": "2026-12-01T06:55:00Z",
        "heart_rate": 74,
        "source": "api",
    }


def test_real_redirect_is_not_followed(server) -> None:
    script, base_url = server
    script.responses.append((302, {"Location": "/elsewhere"}, b""))
    script.responses.append((201, {}, b"{}"))

    outcome = make_client(base_url).send_hrv(make_measurement())

    assert (outcome.status, outcome.reason) == ("blocked", "redirect")
    assert outcome.http_status == 302
    assert len(script.received) == 1
    assert script.received[0].path == "/api/v1/metrics/hrv"


def test_real_422_duplicate_is_already_present(server) -> None:
    script, base_url = server
    script.responses.append(
        (422, {"Content-Type": "application/json"}, b'{"detail": "Duplicate"}')
    )

    outcome = make_client(base_url).send_hr(make_measurement())

    assert (outcome.status, outcome.reason) == ("already_present", "duplicate")


def test_real_422_validation_is_rejected(server) -> None:
    script, base_url = server
    script.responses.append(
        (422, {"Content-Type": "application/json"}, b'{"detail": "rmssd invalid"}')
    )

    outcome = make_client(base_url).send_hrv(make_measurement())

    assert (outcome.status, outcome.reason) == ("rejected", "validation")


def test_real_5xx_is_retried_then_succeeds(server) -> None:
    script, base_url = server
    script.responses.append((503, {}, b'{"detail": "unavailable"}'))
    script.responses.append((201, {}, b"{}"))
    sleeps = Sleeps()

    outcome = make_client(base_url, sleeps).send_hrv(make_measurement())

    assert outcome.status == "sent"
    assert len(script.received) == 2
    assert sleeps == [1.0]


def test_real_401_blocks_without_retry(server) -> None:
    script, base_url = server
    script.responses.append((401, {}, b'{"detail": "invalid token"}'))
    script.responses.append((201, {}, b"{}"))
    sleeps = Sleeps()

    outcome = make_client(base_url, sleeps).send_hrv(make_measurement())

    assert (outcome.status, outcome.reason) == ("blocked", "auth")
    assert len(script.received) == 1
    assert sleeps == []
