"""Offline end-to-end acceptance tests for the kubios-runalyze CLI.

The whole run is exercised through the public ``cli.main`` seam with a
:class:`~tests.support.fake_phone.FakePhone`, a
:class:`~tests.support.fake_http.FakeTransport` and temporary XDG directories.
No test touches ADB, the network, a real token or the user's home directory.

Exit-code coverage from specification section 9.5:

* ``0`` success, zero measurements and idempotent reruns;
* ``1`` unexpected internal exception;
* ``2`` missing/insecure token and malformed ``--since``;
* ``3`` missing phone and future ``--since``;
* ``4`` corrupt CSV, corrupt state and busy lock;
* ``5`` partial send failure and other non-fatal problems.
"""

from __future__ import annotations

import stat
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path

from kubios_runalyze import cli
from kubios_runalyze.csv_store import CsvStore
from kubios_runalyze.models import VALUE_COLUMNS, Measurement
from kubios_runalyze.output import PREVIEW_WARNING, SEND_NOTICE
from kubios_runalyze.phone import PhoneClockRaw
from kubios_runalyze.state_store import StateStore
from tests.support.cli_helpers import (
    csv_path,
    make_env,
    state_path,
    write_token,
)
from tests.support.fake_http import FakeTransport, json_response
from tests.support.fake_phone import (
    AmbiguousHeaderPhone,
    FakeMeasurement,
    FakePhone,
)

NOW = datetime(2026, 12, 1, 20, 5, 0, tzinfo=timezone.utc)
TOKEN = "fake-token-value"
TODAY = FakeMeasurement("Today 06:55", "December 2026", percent=61)


def invoke(
    tmp_path: Path,
    *argv: str,
    env: dict[str, str] | None = None,
    phone: FakePhone | None = None,
    transport: FakeTransport | None = None,
    phone_factory=None,
):
    """Run ``cli.main`` once and return ``(code, stdout, stderr)``."""

    stdout = StringIO()
    stderr = StringIO()
    active_phone = phone if phone is not None else FakePhone([TODAY])
    active_transport = transport if transport is not None else FakeTransport()
    if phone_factory is None:
        phone_factory = lambda: active_phone  # noqa: E731
    code = cli.main(
        list(argv),
        env=make_env(tmp_path) if env is None else env,
        stdout=stdout,
        stderr=stderr,
        phone_factory=phone_factory,
        transport_factory=lambda: active_transport,
        now=lambda: NOW,
        sleep=lambda _seconds: None,
    )
    return code, stdout.getvalue(), stderr.getvalue()


# -- regression: debug dumps and verbose logs -------------------------


def test_debug_dir_uses_sequential_dump_names_and_is_private(tmp_path: Path) -> None:
    debug_dir = tmp_path / "dumps"

    code, _out, err = invoke(tmp_path, "--debug-dir", str(debug_dir))

    assert code == 0, err
    assert stat.S_IMODE(debug_dir.stat().st_mode) == 0o700
    names = sorted(path.name for path in debug_dir.iterdir())
    assert names
    assert names == [f"{number:04d}.xml" for number in range(1, len(names) + 1)]
    assert names[0] == "0001.xml"
    assert "personal health data" in err


def test_verbose_logs_raw_history_labels_and_scan_details(tmp_path: Path) -> None:
    env = make_env(tmp_path, RUNALYZE_TOKEN=TOKEN)
    transport = FakeTransport(default=json_response(201))

    code, out, err = invoke(
        tmp_path,
        "--send",
        "--verbose",
        env=env,
        phone=FakePhone([TODAY]),
        transport=transport,
    )

    assert code == 0, err
    assert "History row" in err
    assert TODAY.content_desc in err
    assert "December 2026" in err
    assert TOKEN not in out
    assert TOKEN not in err
    assert "Content-Type" not in err
    assert "Authorization" not in err


# -- default preview and acquisition flags ----------------------------


def test_default_run_reads_daily_history_and_previews(tmp_path: Path) -> None:
    extra = FakeMeasurement(
        "Today 10:10", "December 2026", percent=71, daily=False
    )
    phone = FakePhone([TODAY, extra])
    transport = FakeTransport()

    code, out, err = invoke(tmp_path, phone=phone, transport=transport)

    assert code == 0, err
    assert PREVIEW_WARNING in out
    assert "send" in out.lower()
    rows = CsvStore(csv_path(tmp_path)).read()
    assert [row.measured_at for row in rows] == ["2026-12-01T06:55:00+01:00"]
    assert rows[0].rmssd_ms == "49"
    assert rows[0].heart_rate_bpm == "71"
    assert stat.S_IMODE(csv_path(tmp_path).stat().st_mode) == 0o600
    assert not state_path(tmp_path).exists()
    assert transport.requests == []
    assert phone.filter_checked is True
    assert "rmssd" not in err.lower()
    assert "heart_rate" not in err.lower()
    assert "payload" not in err.lower()


def test_filter_choice_survives_a_cold_start(tmp_path: Path) -> None:
    yesterday = FakeMeasurement(
        "Yesterday 07:21", "November 2026", percent=72
    )
    phone = FakePhone(
        [TODAY, yesterday],
        screen="history",
        filter_checked=False,
        reset_filter_on_start=True,
    )

    code, _out, err = invoke(tmp_path, phone=phone)

    assert code == 0, err
    assert phone.filter_checked is False
    assert len(CsvStore(csv_path(tmp_path)).read()) == 2


def test_reduced_viewport_partial_row_run_exits_zero(tmp_path: Path) -> None:
    measurements = [
        FakeMeasurement("Today 06:55", "December 2026", percent=61),
        FakeMeasurement("Yesterday 07:21", "December 2026", percent=71),
        FakeMeasurement("Sun 29.11. 08:25", "November 2026", percent=71),
        FakeMeasurement("Sat 28.11. 07:24", "November 2026", percent=63),
        FakeMeasurement("Fri 27.11. 07:23", "November 2026", percent=64),
    ]
    phone = FakePhone(measurements, viewport=(0, 350, 720, 800))
    phone.clock = PhoneClockRaw(
        date_output="2026-12-02T21:02:03+0100", zone="Europe/Rome"
    )

    code, _out, err = invoke(tmp_path, phone=phone)

    assert code == 0, err
    rows = CsvStore(csv_path(tmp_path)).read()
    assert [row.measured_at for row in rows] == [
        "2026-11-27T07:23:00+01:00",
        "2026-11-28T07:24:00+01:00",
        "2026-11-29T08:25:00+01:00",
        "2026-12-01T07:21:00+01:00",
        "2026-12-02T06:55:00+01:00",
    ]


def test_unresolved_ambiguous_row_run_exits_five(tmp_path: Path) -> None:
    phone = AmbiguousHeaderPhone()
    phone.clock = PhoneClockRaw(
        date_output="2026-12-02T21:02:03+0100", zone="Europe/Rome"
    )

    code, _out, err = invoke(tmp_path, phone=phone)

    assert code == 5, err
    assert "Yesterday 07:21" in err
    assert CsvStore(csv_path(tmp_path)).read() == []


def test_all_measurements_reads_the_full_history_and_restores_filter(
    tmp_path: Path,
) -> None:
    extra = FakeMeasurement(
        "Today 10:10", "December 2026", percent=71, daily=False
    )
    phone = FakePhone([TODAY, extra])

    code, _out, err = invoke(tmp_path, "--all-measurements", phone=phone)

    assert code == 0, err
    rows = CsvStore(csv_path(tmp_path)).read()
    assert [row.measured_at for row in rows] == [
        "2026-12-01T06:55:00+01:00",
        "2026-12-01T10:10:00+01:00",
    ]
    assert phone.filter_checked is True


def test_since_excludes_older_history_rows(tmp_path: Path) -> None:
    yesterday = FakeMeasurement(
        "Yesterday 07:21", "November 2026", percent=72
    )
    phone = FakePhone([TODAY, yesterday])

    code, _out, err = invoke(
        tmp_path, "--since", "2026-12-01", phone=phone
    )

    assert code == 0, err
    rows = CsvStore(csv_path(tmp_path)).read()
    assert [row.measured_at for row in rows] == ["2026-12-01T06:55:00+01:00"]


def test_since_does_not_limit_sending_of_existing_rows(tmp_path: Path) -> None:
    write_token(tmp_path)
    CsvStore(csv_path(tmp_path)).write([measurement_row()])
    transport = FakeTransport(default=json_response(201))

    code, out, err = invoke(
        tmp_path,
        "--send",
        "--since",
        "2026-12-01",
        phone=FakePhone([TODAY]),
        transport=transport,
    )

    assert code == 0, err
    assert len(transport.requests) == 4
    ledger = StateStore(state_path(tmp_path)).read()
    old = ledger.measurements["2026-11-30T05:55:00Z"]
    assert old.hrv is not None and old.hrv.status == "sent"
    assert old.hr is not None and old.hr.status == "sent"
    assert "2026-11-30T05:55:00Z" in out


def test_send_sends_one_hr_per_local_date(tmp_path: Path) -> None:
    write_token(tmp_path)
    extra = FakeMeasurement(
        "Today 10:10", "December 2026", percent=71, daily=False
    )
    transport = FakeTransport(default=json_response(201))

    code, _out, err = invoke(
        tmp_path,
        "--send",
        "--all-measurements",
        phone=FakePhone([TODAY, extra]),
        transport=transport,
    )

    assert code == 0, err
    assert [request.url for request in transport.requests] == [
        "https://runalyze.com/api/v1/metrics/hrv",
        "https://runalyze.com/api/v1/metrics/heartRateRest",
        "https://runalyze.com/api/v1/metrics/hrv",
    ]
    assert all(request.headers["token"] == TOKEN for request in transport.requests)
    ledger = StateStore(state_path(tmp_path)).read()
    early = ledger.measurements["2026-12-01T05:55:00Z"]
    late = ledger.measurements["2026-12-01T09:10:00Z"]
    assert early.hrv is not None and early.hrv.status == "sent"
    assert early.hr is not None and early.hr.status == "sent"
    assert late.hrv is not None and late.hrv.status == "sent"
    assert late.hr is not None and late.hr.status == "skipped"
    assert late.hr.reason == "same_day_heart_rate"


def test_send_success_is_idempotent_on_a_second_run(tmp_path: Path) -> None:
    write_token(tmp_path)
    first = FakeTransport(default=json_response(201))

    code, _out, err = invoke(
        tmp_path, "--send", phone=FakePhone([TODAY]), transport=first
    )

    assert code == 0, err
    assert len(first.requests) == 2
    csv_before = csv_path(tmp_path).read_bytes()
    state_before = StateStore(state_path(tmp_path)).read()

    second = FakeTransport(default=json_response(201))
    code, out, err = invoke(
        tmp_path, "--send", phone=FakePhone([TODAY]), transport=second
    )

    assert code == 0, err
    assert SEND_NOTICE in err
    assert second.requests == []
    assert csv_path(tmp_path).read_bytes() == csv_before
    state_after = StateStore(state_path(tmp_path)).read()
    assert state_after.measurements == state_before.measurements
    assert len(CsvStore(csv_path(tmp_path)).read()) == 1
    assert "sent" in out.lower()


def test_partial_failure_resumes_only_the_missing_endpoint(tmp_path: Path) -> None:
    write_token(tmp_path)
    first = FakeTransport(
        [
            json_response(201),
            json_response(500),
            json_response(500),
            json_response(500),
        ]
    )

    code, _out, err = invoke(
        tmp_path, "--send", phone=FakePhone([TODAY]), transport=first
    )

    assert code == 5, err
    key = "2026-12-01T05:55:00Z"
    ledger = StateStore(state_path(tmp_path)).read()
    assert ledger.measurements[key].hrv is not None
    assert ledger.measurements[key].hrv.status == "sent"
    assert ledger.measurements[key].hr is not None
    assert ledger.measurements[key].hr.status == "failed"
    csv_before = csv_path(tmp_path).read_bytes()

    second = FakeTransport(default=json_response(201))
    code, _out, err = invoke(
        tmp_path, "--send", phone=FakePhone([TODAY]), transport=second
    )

    assert code == 0, err
    assert [request.url for request in second.requests] == [
        "https://runalyze.com/api/v1/metrics/heartRateRest"
    ]
    ledger = StateStore(state_path(tmp_path)).read()
    assert ledger.measurements[key].hr is not None
    assert ledger.measurements[key].hr.status == "sent"
    assert ledger.measurements[key].hr.attempts == 2
    assert ledger.measurements[key].hrv is not None
    assert ledger.measurements[key].hrv.attempts == 1
    assert csv_path(tmp_path).read_bytes() == csv_before


def test_zero_measurements_creates_header_only_csv_and_exits_zero(
    tmp_path: Path,
) -> None:
    code, out, err = invoke(tmp_path, phone=FakePhone([]))

    assert code == 0, err
    path = csv_path(tmp_path)
    assert path.exists()
    assert path.read_text(encoding="utf-8").startswith("measured_at,")
    assert CsvStore(path).read() == []
    assert PREVIEW_WARNING in out
    assert not state_path(tmp_path).exists()


# -- fatal local, phone and configuration failures --------------------


def test_corrupt_csv_exits_four_without_phone_or_overwrite(tmp_path: Path) -> None:
    path = csv_path(tmp_path)
    path.parent.mkdir(parents=True)
    broken = "wrong,header\n"
    path.write_text(broken, encoding="utf-8")
    calls: list[str] = []

    def phone_factory():
        calls.append("phone")
        raise AssertionError("the phone must not be used")

    code, _out, err = invoke(tmp_path, phone_factory=phone_factory)

    assert code == 4
    assert calls == []
    assert path.read_text(encoding="utf-8") == broken
    assert not state_path(tmp_path).exists()
    assert "header" in err.lower()


def test_corrupt_state_exits_four_without_phone_or_overwrite(
    tmp_path: Path,
) -> None:
    path = state_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    calls: list[str] = []

    def phone_factory():
        calls.append("phone")
        raise AssertionError("the phone must not be used")

    code, _out, err = invoke(tmp_path, phone_factory=phone_factory)

    assert code == 4
    assert calls == []
    assert path.read_text(encoding="utf-8") == "{not json"
    assert not csv_path(tmp_path).exists()
    assert "state" in err.lower()


def test_busy_lock_exits_four_before_the_phone(tmp_path: Path) -> None:
    store = StateStore(state_path(tmp_path))
    calls: list[str] = []

    def phone_factory():
        calls.append("phone")
        raise AssertionError("the phone must not be used")

    with store.lock():
        code, _out, err = invoke(tmp_path, phone_factory=phone_factory)

    assert code == 4
    assert calls == []
    assert not csv_path(tmp_path).exists()
    assert "locked" in err.lower()
    assert str(store.lock_path) in err


def test_missing_phone_exits_three_without_writing(tmp_path: Path) -> None:
    class NoDevicePhone(FakePhone):
        def list_devices(self):
            return []

        def mdns_services(self):
            return []

        def connect(self, serial):
            return None

    code, out, err = invoke(tmp_path, phone=NoDevicePhone([]))

    assert code == 3
    assert out == ""
    assert "No usable Android device" in err
    assert not csv_path(tmp_path).exists()
    assert not state_path(tmp_path).exists()


def test_missing_token_exits_two_before_the_phone(tmp_path: Path) -> None:
    calls: list[str] = []

    def phone_factory():
        calls.append("phone")
        raise AssertionError("the phone must not be used")

    code, out, err = invoke(tmp_path, "--send", phone_factory=phone_factory)

    assert code == 2
    assert calls == []
    assert out == ""
    assert "token" in err.lower()
    assert not csv_path(tmp_path).exists()
    assert not state_path(tmp_path).exists()


def test_insecure_token_file_exits_two_before_the_phone(tmp_path: Path) -> None:
    write_token(tmp_path).chmod(0o644)
    calls: list[str] = []

    def phone_factory():
        calls.append("phone")
        raise AssertionError("the phone must not be used")

    code, _out, err = invoke(tmp_path, "--send", phone_factory=phone_factory)

    assert code == 2
    assert calls == []
    assert "chmod 600" in err


def test_future_since_exits_two_after_preflight_without_scanning(
    tmp_path: Path,
) -> None:
    phone = FakePhone([TODAY])

    code, out, err = invoke(
        tmp_path, "--since", "2026-12-02", phone=phone
    )

    assert code == 2
    assert out == ""
    assert phone.force_stopped
    assert phone.started_with
    assert "future" in err.lower()
    assert not csv_path(tmp_path).exists()
    assert not state_path(tmp_path).exists()


def test_unexpected_exception_exits_one(tmp_path: Path) -> None:
    def phone_factory():
        raise RuntimeError("injected boom")

    code, out, err = invoke(tmp_path, phone_factory=phone_factory)

    assert code == 1
    assert out == ""
    assert "unexpected failure" in err.lower()
    assert "RuntimeError" in err
    assert "injected boom" in err
    assert not csv_path(tmp_path).exists()
    assert not state_path(tmp_path).exists()


def measurement_row(
    measured_at: str = "2026-11-30T06:55:00+01:00",
    *,
    percent: str = "61",
    heart_rate: str = "71",
    rmssd: str = "49",
) -> Measurement:
    values = {name: "" for name in VALUE_COLUMNS}
    values.update(
        {
            "measured_at": measured_at,
            "readiness_percent": percent,
            "readiness_category": "Normal readiness",
            "heart_rate_bpm": heart_rate,
            "rmssd_ms": rmssd,
        }
    )
    return Measurement(values=values)
