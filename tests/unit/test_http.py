"""Unit tests for token resolution, payloads, headers and the HTTP client."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kubios_runalyze.errors import UsageError
from kubios_runalyze.models import CSV_COLUMNS, Measurement
from kubios_runalyze.runalyze import build_headers, hr_payload, hrv_payload
from kubios_runalyze.token import resolve_token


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


def write_token(path: Path, text: str, mode: int = 0o600) -> Path:
    path.write_text(text, encoding="utf-8")
    os.chmod(path, mode)
    return path


def test_token_from_environment_wins_and_is_stripped(tmp_path: Path) -> None:
    token_file = write_token(tmp_path / "token", "file-token\n")
    token = resolve_token(
        env={"RUNALYZE_TOKEN": "  env-token\n", "RUNALYZE_TOKEN_FILE": str(token_file)},
        token_path=tmp_path / "default",
    )
    assert token == "env-token"


def test_empty_environment_token_is_rejected(tmp_path: Path) -> None:
    token_file = write_token(tmp_path / "token", "file-token\n")
    with pytest.raises(UsageError):
        resolve_token(
            env={"RUNALYZE_TOKEN": "  \n", "RUNALYZE_TOKEN_FILE": str(token_file)},
            token_path=tmp_path / "default",
        )


def test_explicit_token_file_beats_default(tmp_path: Path) -> None:
    explicit = write_token(tmp_path / "explicit", "explicit-token\n")
    write_token(tmp_path / "default", "default-token\n")
    token = resolve_token(
        env={"RUNALYZE_TOKEN_FILE": str(explicit)},
        token_path=tmp_path / "default",
    )
    assert token == "explicit-token"


def test_missing_explicit_token_file_does_not_fall_back(tmp_path: Path) -> None:
    write_token(tmp_path / "default", "default-token\n")
    with pytest.raises(UsageError):
        resolve_token(
            env={"RUNALYZE_TOKEN_FILE": str(tmp_path / "missing")},
            token_path=tmp_path / "default",
        )


def test_default_token_file_is_used(tmp_path: Path) -> None:
    default = write_token(tmp_path / "token", " default-token \n")
    token = resolve_token(env={}, token_path=default)
    assert token == "default-token"


def test_missing_default_token_file_is_usage_error(tmp_path: Path) -> None:
    with pytest.raises(UsageError):
        resolve_token(env={}, token_path=tmp_path / "missing")


def test_empty_token_file_is_rejected(tmp_path: Path) -> None:
    default = write_token(tmp_path / "token", " \n\t")
    with pytest.raises(UsageError):
        resolve_token(env={}, token_path=default)


def test_posix_token_file_must_not_be_group_or_world_readable(tmp_path: Path) -> None:
    default = write_token(tmp_path / "token", "secret\n", mode=0o644)
    with pytest.raises(UsageError) as excinfo:
        resolve_token(env={}, token_path=default, platform="linux")
    assert "chmod 600" in str(excinfo.value)
    assert "secret" not in str(excinfo.value)
    assert (default.stat().st_mode & 0o777) == 0o644


def test_posix_owner_only_token_file_is_accepted(tmp_path: Path) -> None:
    default = write_token(tmp_path / "token", "secret\n", mode=0o400)
    assert resolve_token(env={}, token_path=default, platform="linux") == "secret"


def test_windows_skips_posix_permission_check(tmp_path: Path) -> None:
    default = write_token(tmp_path / "token", "secret\n", mode=0o644)
    assert resolve_token(env={}, token_path=default, platform="win32") == "secret"


# -- payloads and headers ---------------------------------------------------


def test_hrv_payload_uses_utc_zulu_and_numeric_rmssd() -> None:
    payload = hrv_payload(make_measurement())
    assert payload == {
        "date_time": "2026-12-01T05:55:00Z",
        "rmssd": 44,
        "measurement_type": "awake",
        "source": "api",
    }
    assert type(payload["rmssd"]) is int


def test_hrv_payload_keeps_real_fraction_as_float() -> None:
    payload = hrv_payload(make_measurement(rmssd_ms="44.5"))
    assert payload["rmssd"] == 44.5
    assert type(payload["rmssd"]) is float


def test_hrv_payload_normalises_zero_fraction_to_int() -> None:
    payload = hrv_payload(make_measurement(rmssd_ms="44.00"))
    assert payload["rmssd"] == 44
    assert type(payload["rmssd"]) is int


@pytest.mark.parametrize("value", ["", "0", "-1", "nan", "inf", "abc"])
def test_hrv_payload_rejects_invalid_rmssd(value: str) -> None:
    with pytest.raises(ValueError):
        hrv_payload(make_measurement(rmssd_ms=value))


def test_hr_payload_uses_local_carrier_with_z_suffix() -> None:
    payload = hr_payload(make_measurement())
    assert payload == {
        "date_time": "2026-12-01T06:55:00Z",
        "heart_rate": 74,
        "source": "api",
    }
    assert "measurement_type" not in payload


def test_hr_payload_normalises_integral_float() -> None:
    payload = hr_payload(make_measurement(heart_rate_bpm="74.0"))
    assert payload["heart_rate"] == 74
    assert type(payload["heart_rate"]) is int


@pytest.mark.parametrize("value", ["74.5", "19", "161", "", "nan", "inf", "abc"])
def test_hr_payload_rejects_invalid_heart_rate(value: str) -> None:
    with pytest.raises(ValueError):
        hr_payload(make_measurement(heart_rate_bpm=value))


def test_build_headers_has_token_and_no_authorization() -> None:
    headers = build_headers("secret-token")
    assert headers["Content-Type"] == "application/json"
    assert headers["Accept"] == "application/json"
    assert headers["User-Agent"] == "kubios-runalyze/0.1.2"
    assert headers["token"] == "secret-token"
    assert "Authorization" not in headers


def test_build_headers_accepts_custom_user_agent() -> None:
    headers = build_headers("secret-token", user_agent="custom/9")
    assert headers["User-Agent"] == "custom/9"


# -- client: transport, retry and outcome matrix ----------------------------

import socket
import urllib.error

from kubios_runalyze.runalyze import Response, RunalyzeClient
from tests.support.fake_http import FakeTransport, json_response


class Sleeps(list[float]):
    def __call__(self, seconds: float) -> None:
        self.append(seconds)


def make_client(
    transport: FakeTransport,
    *,
    sleeps: Sleeps | None = None,
    jitter: float = 0.0,
    **kwargs: object,
) -> RunalyzeClient:
    return RunalyzeClient(
        "secret-token",
        transport=transport,
        sleep=sleeps if sleeps is not None else Sleeps(),
        jitter=lambda: jitter,
        **kwargs,
    )


def test_client_posts_json_to_default_endpoint_with_expected_headers() -> None:
    transport = FakeTransport([json_response(201, {"id": 7})])
    outcome = make_client(transport).send_hrv(make_measurement())

    assert outcome.status == "sent"
    assert outcome.http_status == 201
    request = transport.requests[0]
    assert request.url == "https://runalyze.com/api/v1/metrics/hrv"
    assert request.timeout == 30.0
    assert request.headers["token"] == "secret-token"
    assert request.headers["Content-Type"] == "application/json"
    assert "Authorization" not in request.headers
    assert request.json == {
        "date_time": "2026-12-01T05:55:00Z",
        "rmssd": 44,
        "measurement_type": "awake",
        "source": "api",
    }


def test_client_sends_hr_to_heart_rate_endpoint() -> None:
    transport = FakeTransport([json_response(201)])
    outcome = make_client(transport).send_hr(make_measurement())

    assert outcome.status == "sent"
    request = transport.requests[0]
    assert request.url == "https://runalyze.com/api/v1/metrics/heartRateRest"
    assert request.json == {
        "date_time": "2026-12-01T06:55:00Z",
        "heart_rate": 74,
        "source": "api",
    }


def test_client_strips_trailing_slash_from_base_url() -> None:
    transport = FakeTransport([json_response(200)])
    make_client(transport, base_url="http://127.0.0.1:9999/").send_hrv(
        make_measurement()
    )
    assert transport.requests[0].url == "http://127.0.0.1:9999/api/v1/metrics/hrv"


def test_client_accepts_custom_timeout() -> None:
    transport = FakeTransport([json_response(200)])
    make_client(transport, timeout=2.5).send_hrv(make_measurement())
    assert transport.requests[0].timeout == 2.5


@pytest.mark.parametrize("body", [b"", b"not json", b"<html>oops</html>"])
def test_malformed_success_body_stays_sent(body: bytes) -> None:
    transport = FakeTransport([Response(200, body, {})])
    assert make_client(transport).send_hrv(make_measurement()).status == "sent"


def test_422_with_duplicate_detail_is_already_present() -> None:
    transport = FakeTransport([json_response(422, {"detail": "Duplicate"})])
    outcome = make_client(transport).send_hr(make_measurement())
    assert outcome.status == "already_present"
    assert outcome.reason == "duplicate"
    assert outcome.http_status == 422


def test_422_with_duplicate_violation_is_already_present() -> None:
    transport = FakeTransport(
        [json_response(422, {"violations": [{"message": "Heart rate already exists: duplicate"}]})]
    )
    outcome = make_client(transport).send_hr(make_measurement())
    assert outcome.status == "already_present"


def test_422_without_duplicate_signal_is_validation() -> None:
    transport = FakeTransport([json_response(422, {"detail": "rmssd invalid"})])
    outcome = make_client(transport).send_hrv(make_measurement())
    assert outcome.status == "rejected"
    assert outcome.reason == "validation"


def test_422_duplicate_outside_detail_or_violations_is_validation() -> None:
    transport = FakeTransport(
        [json_response(422, {"detail": "rmssd invalid", "note": "duplicate"})]
    )
    outcome = make_client(transport).send_hrv(make_measurement())
    assert outcome.status == "rejected"
    assert outcome.reason == "validation"


def test_422_plain_text_duplicate_is_validation() -> None:
    transport = FakeTransport([Response(422, b"duplicate", {})])
    outcome = make_client(transport).send_hrv(make_measurement())
    assert outcome.status == "rejected"
    assert outcome.reason == "validation"


@pytest.mark.parametrize(
    ("status", "expected_status", "expected_reason"),
    [
        (400, "rejected", "validation"),
        (409, "rejected", "conflict"),
        (410, "rejected", "validation"),
        (401, "blocked", "auth"),
        (403, "blocked", "forbidden"),
        (404, "blocked", "not_found"),
        (302, "blocked", "redirect"),
        (301, "blocked", "redirect"),
    ],
)
def test_non_retryable_statuses_map_without_sleep(
    status: int,
    expected_status: str,
    expected_reason: str,
) -> None:
    sleeps = Sleeps()
    transport = FakeTransport([json_response(status)])
    outcome = make_client(transport, sleeps=sleeps).send_hrv(make_measurement())
    assert (outcome.status, outcome.reason) == (expected_status, expected_reason)
    assert len(transport.requests) == 1
    assert sleeps == []


def test_transient_status_is_retried_then_succeeds() -> None:
    sleeps = Sleeps()
    transport = FakeTransport(
        [json_response(500), json_response(503), json_response(201)]
    )
    outcome = make_client(transport, sleeps=sleeps).send_hrv(make_measurement())
    assert outcome.status == "sent"
    assert len(transport.requests) == 3
    assert sleeps == [1.0, 4.0]


def test_transient_status_exhausts_three_attempts() -> None:
    sleeps = Sleeps()
    transport = FakeTransport([json_response(500)] * 3)
    outcome = make_client(transport, sleeps=sleeps).send_hrv(make_measurement())
    assert outcome.status == "failed"
    assert outcome.reason == "server_error"
    assert outcome.http_status == 500
    assert len(transport.requests) == 3
    assert sleeps == [1.0, 4.0]


def test_jitter_is_added_to_backoff() -> None:
    sleeps = Sleeps()
    transport = FakeTransport([json_response(500)] * 3)
    make_client(transport, sleeps=sleeps, jitter=0.25).send_hrv(make_measurement())
    assert sleeps == [1.25, 4.25]


def test_request_timeout_status_fails_with_timeout_reason() -> None:
    transport = FakeTransport([json_response(408)] * 3)
    outcome = make_client(transport).send_hrv(make_measurement())
    assert (outcome.status, outcome.reason) == ("failed", "timeout")
    assert len(transport.requests) == 3


def test_network_error_fails_after_three_attempts() -> None:
    error = urllib.error.URLError("connection refused")
    transport = FakeTransport([error, error, error])
    outcome = make_client(transport).send_hrv(make_measurement())
    assert (outcome.status, outcome.reason) == ("failed", "network")
    assert outcome.http_status is None
    assert len(transport.requests) == 3


def test_timeout_error_fails_with_timeout_reason() -> None:
    transport = FakeTransport([TimeoutError("timed out")] * 3)
    outcome = make_client(transport).send_hrv(make_measurement())
    assert (outcome.status, outcome.reason) == ("failed", "timeout")


def test_url_error_wrapping_timeout_is_timeout() -> None:
    error = urllib.error.URLError(socket.timeout("slow"))
    transport = FakeTransport([error] * 3)
    outcome = make_client(transport).send_hrv(make_measurement())
    assert (outcome.status, outcome.reason) == ("failed", "timeout")


def test_rate_limit_backs_off_when_no_retry_after() -> None:
    sleeps = Sleeps()
    transport = FakeTransport([json_response(429)] * 3)
    outcome = make_client(transport, sleeps=sleeps).send_hrv(make_measurement())
    assert (outcome.status, outcome.reason) == ("failed", "rate_limited")
    assert sleeps == [1.0, 4.0]


def test_rate_limit_retry_after_is_respected() -> None:
    sleeps = Sleeps()
    transport = FakeTransport(
        [json_response(429, headers={"Retry-After": "10"}), json_response(201)]
    )
    outcome = make_client(transport, sleeps=sleeps).send_hrv(make_measurement())
    assert outcome.status == "sent"
    assert sleeps == [10.0]


def test_rate_limit_retry_after_over_sixty_aborts() -> None:
    sleeps = Sleeps()
    transport = FakeTransport([json_response(429, headers={"Retry-After": "61"})])
    outcome = make_client(transport, sleeps=sleeps).send_hrv(make_measurement())
    assert (outcome.status, outcome.reason) == ("failed", "rate_limited")
    assert len(transport.requests) == 1
    assert sleeps == []


def test_rate_limit_retry_after_of_sixty_is_accepted() -> None:
    sleeps = Sleeps()
    transport = FakeTransport(
        [json_response(429, headers={"Retry-After": "60"}), json_response(201)]
    )
    make_client(transport, sleeps=sleeps).send_hrv(make_measurement())
    assert sleeps == [60.0]


def test_non_numeric_retry_after_falls_back_to_backoff() -> None:
    sleeps = Sleeps()
    transport = FakeTransport(
        [json_response(429, headers={"Retry-After": "soon"}), json_response(201)]
    )
    make_client(transport, sleeps=sleeps).send_hrv(make_measurement())
    assert sleeps == [1.0]


def test_retry_after_is_case_insensitive() -> None:
    sleeps = Sleeps()
    transport = FakeTransport(
        [json_response(429, headers={"retry-after": "3"}), json_response(201)]
    )
    make_client(transport, sleeps=sleeps).send_hrv(make_measurement())
    assert sleeps == [3.0]


def test_a_non_retryable_status_after_a_retry_stops_immediately() -> None:
    sleeps = Sleeps()
    transport = FakeTransport([json_response(503), json_response(401)])
    outcome = make_client(transport, sleeps=sleeps).send_hrv(make_measurement())
    assert (outcome.status, outcome.reason) == ("blocked", "auth")
    assert len(transport.requests) == 2
    assert sleeps == [1.0]


def test_error_detail_is_sanitized_truncated_and_redacted() -> None:
    detail = "bad secret-token\n" + "x" * 300
    transport = FakeTransport([json_response(400, {"detail": detail})] * 3)
    outcome = make_client(transport).send_hrv(make_measurement())
    assert outcome.status == "rejected"
    assert outcome.detail is not None
    assert "secret-token" not in outcome.detail
    assert "\n" not in outcome.detail
    assert len(outcome.detail) <= 200


def test_html_error_body_is_not_exposed_in_detail() -> None:
    body = b"<html><body>Cloudflare blocked " + b"x" * 500 + b"</body></html>"
    transport = FakeTransport([Response(403, body, {})])
    outcome = make_client(transport).send_hrv(make_measurement())
    assert outcome.status == "blocked"
    assert outcome.detail is None or "<html" not in outcome.detail


def test_invalid_hrv_is_rejected_without_a_request() -> None:
    transport = FakeTransport()
    outcome = make_client(transport).send_hrv(make_measurement(rmssd_ms="0"))
    assert (outcome.status, outcome.reason) == ("rejected", "validation")
    assert transport.requests == []


def test_invalid_hr_is_rejected_without_a_request() -> None:
    transport = FakeTransport()
    outcome = make_client(transport).send_hr(make_measurement(heart_rate_bpm="200"))
    assert (outcome.status, outcome.reason) == ("rejected", "validation")
    assert transport.requests == []


def test_error_status_with_json_list_body_is_mapped() -> None:
    transport = FakeTransport([json_response(500, ["duplicate"])] * 3)
    outcome = make_client(transport).send_hrv(make_measurement())
    assert (outcome.status, outcome.reason) == ("failed", "server_error")


def test_success_with_date_time_or_id_does_not_change_key() -> None:
    transport = FakeTransport(
        [json_response(201, {"id": 42, "date_time": "1999-01-01T00:00:00Z"})]
    )
    outcome = make_client(transport).send_hrv(make_measurement())
    assert outcome.status == "sent"
    assert transport.requests[0].json["date_time"] == "2026-12-01T05:55:00Z"


def test_plain_text_error_detail_is_truncated_without_newlines() -> None:
    body = ("first line\nsecond line " + "x" * 300).encode("utf-8")
    transport = FakeTransport([Response(400, body, {})])
    outcome = make_client(transport).send_hrv(make_measurement())
    assert outcome.detail is not None
    assert "\n" not in outcome.detail
    assert len(outcome.detail) == 200


def test_non_standard_6xx_is_not_treated_as_5xx() -> None:
    sleeps = Sleeps()
    transport = FakeTransport([Response(600, b"weird", {})])
    outcome = make_client(transport, sleeps=sleeps).send_hrv(make_measurement())
    assert outcome.status == "rejected"
    assert sleeps == []
    assert len(transport.requests) == 1
