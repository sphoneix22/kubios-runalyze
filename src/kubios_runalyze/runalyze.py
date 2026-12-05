"""Runalyze HTTP contract: payloads, headers, transport and send outcomes."""

from __future__ import annotations

import http.client
import json
import math
import random
import re
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Callable, Mapping, Protocol

from . import __version__
from .datetime_rules import hr_carrier
from .models import Measurement
from .redact import Redactor

DEFAULT_BASE_URL = "https://runalyze.com"
HRV_PATH = "/api/v1/metrics/hrv"
HR_PATH = "/api/v1/metrics/heartRateRest"


@dataclass(frozen=True)
class Response:
    """Raw HTTP response returned by a transport."""

    status: int
    body: bytes
    headers: Mapping[str, str]


class Transport(Protocol):
    """Minimal POST transport; implementations may raise on network errors."""

    def post(
        self,
        url: str,
        *,
        body: bytes,
        headers: Mapping[str, str],
        timeout: float,
    ) -> Response: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


class UrllibTransport:
    """``urllib`` transport with verified TLS and no redirect following."""

    def __init__(self) -> None:
        context = ssl.create_default_context()
        self._opener = urllib.request.build_opener(
            _NoRedirect(),
            urllib.request.HTTPSHandler(context=context),
        )

    def post(
        self,
        url: str,
        *,
        body: bytes,
        headers: Mapping[str, str],
        timeout: float,
    ) -> Response:
        request = urllib.request.Request(
            url,
            data=body,
            headers=dict(headers),
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=timeout) as response:
                return Response(
                    status=response.status,
                    body=response.read(),
                    headers=dict(response.headers.items()),
                )
        except urllib.error.HTTPError as exc:
            with exc:
                return Response(
                    status=exc.code,
                    body=exc.read(),
                    headers=dict(exc.headers.items()) if exc.headers else {},
                )


@dataclass(frozen=True)
class SendOutcome:
    """Result of one endpoint send, mapped from the specification matrix."""

    status: str
    http_status: int | None = None
    reason: str | None = None
    detail: str | None = None


def _number(value: str, field: str) -> Decimal:
    try:
        number = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} must be a finite number") from exc
    if not number.is_finite():
        raise ValueError(f"{field} must be a finite number")
    return number


def hrv_payload(measurement: Measurement) -> dict[str, object]:
    """Build the HRV payload (specification section 8.2)."""

    rmssd = _number(measurement.rmssd_ms, "rmssd")
    if rmssd <= 0:
        raise ValueError("rmssd must be greater than zero")
    if rmssd == rmssd.to_integral_value():
        rmssd_value: int | float = int(rmssd)
    else:
        rmssd_value = float(rmssd)
    return {
        "date_time": measurement.utc_key,
        "rmssd": rmssd_value,
        "measurement_type": "awake",
        "source": "api",
    }


def hr_payload(measurement: Measurement) -> dict[str, object]:
    """Build the resting-heart-rate payload (specification section 8.2)."""

    try:
        moment = datetime.fromisoformat(measurement.measured_at)
    except ValueError as exc:
        raise ValueError("measured_at must be a valid local timestamp") from exc
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("measured_at must carry an offset")
    if moment.microsecond:
        raise ValueError("measured_at must not have fractions")

    heart_rate = _number(measurement.heart_rate_bpm, "heart_rate")
    if heart_rate != heart_rate.to_integral_value():
        raise ValueError("heart_rate must be an integer")
    value = int(heart_rate)
    if not 20 <= value <= 160:
        raise ValueError("heart_rate must be between 20 and 160")
    return {
        "date_time": hr_carrier(measurement.measured_at),
        "heart_rate": value,
        "source": "api",
    }


def build_headers(token: str, *, user_agent: str | None = None) -> dict[str, str]:
    """Build the Runalyze request headers; never adds ``Authorization``."""

    return {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": user_agent or f"kubios-runalyze/{__version__}",
        "token": token,
    }


MAX_ATTEMPTS = 3
RETRY_DELAYS = (1.0, 4.0)
MAX_RETRY_AFTER = 60.0
MAX_DETAIL = 200
_WHITESPACE = re.compile(r"\s+")


def _header(headers: Mapping[str, str], name: str) -> str | None:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return None


def _retry_after(headers: Mapping[str, str]) -> float | None:
    raw = _header(headers, "Retry-After")
    if raw is None:
        return None
    try:
        seconds = float(raw.strip())
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return seconds


def _is_timeout(error: BaseException) -> bool:
    if isinstance(error, TimeoutError):
        return True
    if isinstance(error, urllib.error.URLError):
        reason = error.reason
        if isinstance(reason, TimeoutError):
            return True
        if isinstance(reason, str) and "timed out" in reason.lower():
            return True
    return False


def _transient_reason(status: int) -> str:
    if status == 429:
        return "rate_limited"
    if status == 408:
        return "timeout"
    return "server_error"


class RunalyzeClient:
    """Send measurements to Runalyze and map every outcome to ``SendOutcome``."""

    def __init__(
        self,
        token: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        transport: Transport | None = None,
        sleep=time.sleep,
        timeout: float = 30.0,
        jitter: Callable[[], float] | None = None,
        user_agent: str | None = None,
        redactor: Redactor | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._transport = transport if transport is not None else UrllibTransport()
        self._sleep = sleep
        self._timeout = timeout
        self._jitter = jitter if jitter is not None else (
            lambda: random.uniform(0.0, 0.25)
        )
        self._headers = build_headers(token, user_agent=user_agent)
        self._redactor = redactor if redactor is not None else Redactor([token])

    def send_hrv(self, measurement: Measurement) -> SendOutcome:
        try:
            payload = hrv_payload(measurement)
        except (TypeError, ValueError) as exc:
            return self._local_rejection(exc)
        return self._send(HRV_PATH, payload)

    def send_hr(self, measurement: Measurement) -> SendOutcome:
        try:
            payload = hr_payload(measurement)
        except (TypeError, ValueError) as exc:
            return self._local_rejection(exc)
        return self._send(HR_PATH, payload)

    # -- internals --------------------------------------------------------
    def _local_rejection(self, error: BaseException) -> SendOutcome:
        return SendOutcome(
            status="rejected",
            reason="validation",
            detail=self._sanitize(str(error)),
        )

    def _sanitize(self, text: str) -> str | None:
        cleaned = _WHITESPACE.sub(" ", text).strip()
        cleaned = self._redactor.redact(cleaned)
        return cleaned[:MAX_DETAIL] or None

    def _detail(self, response: Response) -> str | None:
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except (UnicodeError, ValueError):
            content_type = _header(response.headers, "Content-Type") or ""
            if "html" in content_type.lower():
                # HTML (for example a Cloudflare block page) is never echoed.
                return None
            if response.body.lstrip().startswith(b"<"):
                return None
            try:
                return self._sanitize(response.body.decode("utf-8"))
            except UnicodeError:
                return None
        messages: list[str] = []

        def collect(value: object) -> None:
            if isinstance(value, str):
                messages.append(value)
            elif isinstance(value, Mapping):
                for item in value.values():
                    collect(item)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    collect(item)

        collect(payload)
        if not messages:
            return None
        return self._sanitize("; ".join(messages))

    def _is_duplicate(self, response: Response) -> bool:
        """Detect a duplicate only from ``detail`` or ``violations``.

        A validation message elsewhere in the JSON body is not a duplicate
        signal, and plain text or HTML bodies are never inspected.
        """
        try:
            payload = json.loads(response.body.decode("utf-8"))
        except (UnicodeError, ValueError):
            return False
        if not isinstance(payload, Mapping):
            return False

        messages: list[str] = []
        detail = payload.get("detail")
        if isinstance(detail, str):
            messages.append(detail)
        violations = payload.get("violations")
        if isinstance(violations, (list, tuple)):
            for violation in violations:
                if isinstance(violation, str):
                    messages.append(violation)
                elif isinstance(violation, Mapping):
                    for key in ("message", "detail"):
                        value = violation.get(key)
                        if isinstance(value, str):
                            messages.append(value)
        return any("duplicate" in message.casefold() for message in messages)

    def _map_response(self, response: Response) -> SendOutcome | None:
        """Return a terminal outcome, or ``None`` for a retryable status."""

        status = response.status
        detail = self._detail(response)
        if 200 <= status < 300:
            return SendOutcome(status="sent", http_status=status)
        if status == 422:
            if self._is_duplicate(response):
                return SendOutcome(
                    status="already_present",
                    http_status=status,
                    reason="duplicate",
                    detail=detail,
                )
            return SendOutcome(
                status="rejected",
                http_status=status,
                reason="validation",
                detail=detail,
            )
        if 500 <= status < 600 or status in (408, 429):
            return None
        if 300 <= status < 400:
            return SendOutcome(
                status="blocked",
                http_status=status,
                reason="redirect",
                detail=detail,
            )
        if status == 401:
            reason = "auth"
        elif status == 403:
            reason = "forbidden"
        elif status == 404:
            reason = "not_found"
        elif status == 409:
            reason = "conflict"
        elif status < 200:
            reason = "validation"
        else:
            reason = "validation"
        return SendOutcome(
            status="blocked" if reason in {"auth", "forbidden", "not_found"} else "rejected",
            http_status=status,
            reason=reason,
            detail=detail,
        )

    def _backoff(self, failure_number: int) -> float:
        base = RETRY_DELAYS[min(failure_number - 1, len(RETRY_DELAYS) - 1)]
        jitter = max(0.0, float(self._jitter()))
        return base + jitter

    def _send(self, path: str, payload: Mapping[str, object]) -> SendOutcome:
        url = self._base_url + path
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")

        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self._transport.post(
                    url,
                    body=body,
                    headers=self._headers,
                    timeout=self._timeout,
                )
            except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
                reason = "timeout" if _is_timeout(exc) else "network"
                if attempt == MAX_ATTEMPTS:
                    return SendOutcome(
                        status="failed",
                        reason=reason,
                        detail=self._sanitize(str(exc)),
                    )
                self._sleep(self._backoff(attempt))
                continue

            outcome = self._map_response(response)
            if outcome is not None:
                return outcome

            detail = self._detail(response)
            if attempt == MAX_ATTEMPTS:
                return SendOutcome(
                    status="failed",
                    http_status=response.status,
                    reason=_transient_reason(response.status),
                    detail=detail,
                )

            if response.status == 429:
                retry_after = _retry_after(response.headers)
                if retry_after is not None:
                    if retry_after > MAX_RETRY_AFTER:
                        return SendOutcome(
                            status="failed",
                            http_status=response.status,
                            reason="rate_limited",
                            detail=detail,
                        )
                    self._sleep(retry_after)
                    continue

            self._sleep(self._backoff(attempt))

        raise AssertionError("retry loop must return")  # pragma: no cover
