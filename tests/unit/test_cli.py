"""CLI orchestration, output and exit-code tests (specification 2.4 and 9)."""

from __future__ import annotations

import stat
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path

import pytest

from kubios_runalyze import cli
from kubios_runalyze.csv_store import CsvStore
from kubios_runalyze.errors import StorageError
from kubios_runalyze.models import (
    VALUE_COLUMNS,
    DeviceRef,
    EndpointState,
    Ledger,
    Measurement,
    MeasurementState,
)
from kubios_runalyze.output import PREVIEW_WARNING, SEND_NOTICE
from kubios_runalyze.state_store import StateStore
from tests.support.cli_helpers import (
    csv_path,
    make_env,
    state_path,
    token_path,
    write_token,
)
from tests.support.fake_http import FakeTransport, json_response
from tests.support.fake_phone import FakeMeasurement, FakePhone

NOW = datetime(2026, 12, 1, 20, 5, 0, tzinfo=timezone.utc)
TODAY = FakeMeasurement("Today 06:55", "December 2026", percent=61)


def make_phone(measurements: list[FakeMeasurement] | None = None, **kwargs) -> FakePhone:
    return FakePhone(
        [TODAY] if measurements is None else measurements,
        **kwargs,
    )


def invoke(
    tmp_path: Path,
    *argv: str,
    env: dict[str, str] | None = None,
    phone: FakePhone | None = None,
    transport: FakeTransport | None = None,
    now: datetime = NOW,
) -> tuple[int, str, str, FakePhone, FakeTransport]:
    stdout = StringIO()
    stderr = StringIO()
    active_phone = phone if phone is not None else make_phone()
    active_transport = transport if transport is not None else FakeTransport()
    code = cli.main(
        list(argv),
        env=make_env(tmp_path) if env is None else env,
        stdout=stdout,
        stderr=stderr,
        phone_factory=lambda: active_phone,
        transport_factory=lambda: active_transport,
        now=lambda: now,
        sleep=lambda _seconds: None,
    )
    return code, stdout.getvalue(), stderr.getvalue(), active_phone, active_transport


def test_version_and_help_exit_zero_without_phone(tmp_path: Path) -> None:
    calls: list[str] = []

    def phone_factory() -> FakePhone:
        calls.append("phone")
        raise AssertionError("the phone must not be used")

    for flag in ("--version", "--help"):
        stdout = StringIO()
        stderr = StringIO()
        code = cli.main(
            [flag],
            env=make_env(tmp_path),
            stdout=stdout,
            stderr=stderr,
            phone_factory=phone_factory,
            now=lambda: NOW,
        )
        assert code == 0
        assert stdout.getvalue()
        assert stderr.getvalue() == ""

    assert calls == []


def test_where_prints_the_running_package_path_without_phone(
    tmp_path: Path,
) -> None:
    calls: list[str] = []

    def phone_factory() -> FakePhone:
        calls.append("phone")
        raise AssertionError("the phone must not be used")

    stdout = StringIO()
    stderr = StringIO()
    code = cli.main(
        ["--where"],
        env=make_env(tmp_path),
        stdout=stdout,
        stderr=stderr,
        phone_factory=phone_factory,
        now=lambda: NOW,
    )

    printed = stdout.getvalue().strip()
    assert code == 0
    assert Path(printed).name == "kubios_runalyze"
    assert (Path(printed) / "__init__.py").is_file()
    assert stderr.getvalue() == ""
    assert calls == []


def test_help_mentions_flags_defaults_and_exit_codes(tmp_path: Path) -> None:
    stdout = StringIO()
    code = cli.main(
        ["--help"],
        env=make_env(tmp_path),
        stdout=stdout,
        stderr=StringIO(),
        now=lambda: NOW,
    )

    text = stdout.getvalue()
    assert code == 0
    for flag in ("--csv", "--state", "--serial", "--since", "--send", "--verbose"):
        assert flag in text
    assert "0" in text and "5" in text
    assert str(tmp_path / "data") in text


def test_preview_updates_csv_and_never_uses_token_or_state(tmp_path: Path) -> None:
    phone = make_phone()

    code, out, err, unused_phone, transport = invoke(tmp_path, phone=phone)

    assert code == 0
    assert PREVIEW_WARNING in out
    assert "send" in out.lower()
    assert "2026-12-01T06:55:00+01:00" in out
    assert "Phone clock:" in err
    assert "Phone clock after scan:" in err
    assert transport.requests == []
    assert not state_path(tmp_path).exists()

    rows = CsvStore(csv_path(tmp_path)).read()
    assert len(rows) == 1
    assert rows[0].measured_at == "2026-12-01T06:55:00+01:00"
    assert rows[0].rmssd_ms == "49"
    assert rows[0].heart_rate_bpm == "71"
    assert unused_phone.started_with


def test_zero_measurements_creates_csv_header_and_exits_zero(tmp_path: Path) -> None:
    code, out, _err, _phone, _transport = invoke(tmp_path, phone=make_phone([]))

    assert code == 0
    path = csv_path(tmp_path)
    assert path.exists()
    assert path.read_text(encoding="utf-8").startswith("measured_at,")
    assert len(CsvStore(path).read()) == 0
    assert PREVIEW_WARNING in out


def test_malformed_since_is_usage_error_before_the_phone(tmp_path: Path) -> None:
    calls: list[str] = []

    def phone_factory() -> FakePhone:
        calls.append("phone")
        raise AssertionError("the phone must not be used")

    code = cli.main(
        ["--since", "01/12/2026"],
        env=make_env(tmp_path),
        stdout=StringIO(),
        stderr=StringIO(),
        phone_factory=phone_factory,
        now=lambda: NOW,
    )

    assert code == 2
    assert calls == []
    assert not csv_path(tmp_path).exists()
    assert not state_path(tmp_path).exists()


def test_send_without_a_token_is_usage_error_before_the_phone(tmp_path: Path) -> None:
    calls: list[str] = []

    def phone_factory() -> FakePhone:
        calls.append("phone")
        raise AssertionError("the phone must not be used")

    code = cli.main(
        ["--send"],
        env=make_env(tmp_path),
        stdout=StringIO(),
        stderr=StringIO(),
        phone_factory=phone_factory,
        now=lambda: NOW,
    )

    assert code == 2
    assert calls == []
    assert not csv_path(tmp_path).exists()
    assert not state_path(tmp_path).exists()


@pytest.mark.parametrize(
    "flag", ["--token", "--dry-run", "--config", "--insecure"]
)
def test_removed_flags_are_usage_errors(tmp_path: Path, flag: str) -> None:
    calls: list[str] = []

    def phone_factory() -> FakePhone:
        calls.append("phone")
        raise AssertionError("the phone must not be used")

    code = cli.main(
        [flag, "value"],
        env=make_env(tmp_path),
        stdout=StringIO(),
        stderr=StringIO(),
        phone_factory=phone_factory,
        now=lambda: NOW,
    )

    assert code == 2
    assert calls == []


def test_future_since_fails_after_preflight_before_scanning(tmp_path: Path) -> None:
    phone = make_phone()

    code, out, err, phone, _transport = invoke(
        tmp_path,
        "--since",
        "2026-12-02",
        phone=phone,
    )

    assert code == 2
    assert phone.force_stopped  # the preflight happened
    assert phone.started_with
    assert not csv_path(tmp_path).exists()
    assert not state_path(tmp_path).exists()
    assert "future" in err.lower()
    assert out == ""


def test_corrupt_state_stops_before_csv_and_phone(tmp_path: Path) -> None:
    path = state_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    calls: list[str] = []

    def phone_factory() -> FakePhone:
        calls.append("phone")
        raise AssertionError("the phone must not be used")

    code = cli.main(
        [],
        env=make_env(tmp_path),
        stdout=StringIO(),
        stderr=StringIO(),
        phone_factory=phone_factory,
        now=lambda: NOW,
    )

    assert code == 4
    assert calls == []
    assert path.read_text(encoding="utf-8") == "{not json"
    assert not csv_path(tmp_path).exists()


def test_corrupt_csv_stops_before_state_write_and_phone(tmp_path: Path) -> None:
    path = csv_path(tmp_path)
    path.parent.mkdir(parents=True)
    broken = "wrong,header\n"
    path.write_text(broken, encoding="utf-8")
    calls: list[str] = []

    def phone_factory() -> FakePhone:
        calls.append("phone")
        raise AssertionError("the phone must not be used")

    code = cli.main(
        [],
        env=make_env(tmp_path),
        stdout=StringIO(),
        stderr=StringIO(),
        phone_factory=phone_factory,
        now=lambda: NOW,
    )

    assert code == 4
    assert calls == []
    assert path.read_text(encoding="utf-8") == broken
    assert not state_path(tmp_path).exists()


def test_incoherent_duplicate_hr_state_stops_before_the_csv_write(
    tmp_path: Path,
) -> None:
    ledger = Ledger()
    ledger.measurements["2026-12-01T05:55:00Z"] = MeasurementState(
        local_date="2026-12-01",
        hr=EndpointState(status="sent", attempts=1),
    )
    ledger.measurements["2026-12-01T09:10:00Z"] = MeasurementState(
        local_date="2026-12-01",
        hr=EndpointState(status="already_present", attempts=1),
    )
    StateStore(state_path(tmp_path)).write(ledger)
    before = state_path(tmp_path).read_bytes()

    code, _out, err, _phone, _transport = invoke(
        tmp_path, phone=make_phone([])
    )

    assert code == 4, err
    assert "heart-rate" in err.lower()
    assert not csv_path(tmp_path).exists()
    assert state_path(tmp_path).read_bytes() == before


def test_incoherent_skipped_selected_hr_stops_before_the_csv_write(
    tmp_path: Path,
) -> None:
    key = "2026-12-01T05:55:00Z"
    ledger = Ledger()
    ledger.measurements[key] = MeasurementState(
        local_date="2026-12-01",
        hr=EndpointState(
            status="skipped", attempts=0, reason="same_day_heart_rate"
        ),
    )
    StateStore(state_path(tmp_path)).write(ledger)
    before = state_path(tmp_path).read_bytes()

    code, _out, err, _phone, _transport = invoke(
        tmp_path, phone=make_phone([TODAY])
    )

    assert code == 4, err
    assert "skipped" in err.lower()
    assert not csv_path(tmp_path).exists()
    assert state_path(tmp_path).read_bytes() == before


def test_busy_lock_exits_four_and_does_not_touch_files(tmp_path: Path) -> None:
    store = StateStore(state_path(tmp_path))
    calls: list[str] = []

    def phone_factory() -> FakePhone:
        calls.append("phone")
        raise AssertionError("the phone must not be used")

    with store.lock():
        code = cli.main(
            [],
            env=make_env(tmp_path),
            stdout=StringIO(),
            stderr=StringIO(),
            phone_factory=phone_factory,
            now=lambda: NOW,
        )

    assert code == 4
    assert calls == []
    assert not csv_path(tmp_path).exists()
    assert not state_path(tmp_path).exists()


def test_flag_paths_override_environment_paths(tmp_path: Path) -> None:
    env = make_env(
        tmp_path,
        KUBIOS_CSV=str(tmp_path / "env" / "env.csv"),
        KUBIOS_STATE=str(tmp_path / "env" / "env.json"),
    )
    chosen_csv = tmp_path / "chosen" / "chosen.csv"
    chosen_state = tmp_path / "chosen" / "chosen.json"

    code, _out, _err, _phone, _transport = invoke(
        tmp_path,
        "--csv",
        str(chosen_csv),
        "--state",
        str(chosen_state),
        env=env,
    )

    assert code == 0
    assert chosen_csv.exists()
    assert not (tmp_path / "env" / "env.csv").exists()


def test_serial_flag_overrides_android_serial(tmp_path: Path) -> None:
    env = make_env(tmp_path, ANDROID_SERIAL="WRONG-SERIAL")

    code, _out, err, phone, _transport = invoke(
        tmp_path,
        "--serial",
        "FAKE0000000001",
        env=env,
    )

    assert code == 0, err
    assert phone.serial_selected == ["FAKE0000000001"]


def test_since_skips_older_history_rows(tmp_path: Path) -> None:
    phone = make_phone(
        [FakeMeasurement("Yesterday 07:21", "November 2026", percent=71)]
    )

    code, _out, err, _phone, _transport = invoke(
        tmp_path,
        "--since",
        "2026-12-01",
        phone=phone,
    )

    assert code == 0, err
    assert CsvStore(csv_path(tmp_path)).read() == []


def test_all_measurements_reads_the_full_history(tmp_path: Path) -> None:
    daily = FakeMeasurement("Today 06:55", "December 2026", daily=True)
    extra = FakeMeasurement("Today 10:10", "December 2026", daily=False)
    phone = make_phone([daily, extra])

    code, _out, err, _phone, _transport = invoke(tmp_path, phone=phone)

    assert code == 0, err
    assert len(CsvStore(csv_path(tmp_path)).read()) == 1

    other = tmp_path / "all"
    code, _out, err, _phone, _transport = invoke(
        other,
        "--all-measurements",
        phone=make_phone([daily, extra]),
    )

    assert code == 0, err
    assert len(CsvStore(csv_path(other)).read()) == 2



def two_same_day() -> list[FakeMeasurement]:
    return [
        FakeMeasurement("Today 06:55", "December 2026", percent=61),
        FakeMeasurement("Today 10:10", "December 2026", percent=71),
    ]


def test_send_success_updates_state_last_device_and_skips_alternate_hr(
    tmp_path: Path,
) -> None:
    write_token(tmp_path)
    transport = FakeTransport(default=json_response(201))
    phone = make_phone(two_same_day())

    code, out, err, _phone, transport = invoke(
        tmp_path, "--send", phone=phone, transport=transport
    )

    assert code == 0, err
    assert SEND_NOTICE in err
    assert PREVIEW_WARNING in out
    assert len(transport.requests) == 3
    assert [request.url for request in transport.requests] == [
        "https://runalyze.com/api/v1/metrics/hrv",
        "https://runalyze.com/api/v1/metrics/heartRateRest",
        "https://runalyze.com/api/v1/metrics/hrv",
    ]
    assert "token" in transport.requests[0].headers

    ledger = StateStore(state_path(tmp_path)).read()
    assert ledger.last_device is not None
    assert ledger.last_device.serial == "FAKE0000000001"
    assert ledger.last_device.transport == "usb"
    assert ledger.last_device.last_seen_at == "2026-12-01T20:05:00Z"
    assert ledger.updated_at == "2026-12-01T20:05:00Z"

    early = ledger.measurements["2026-12-01T05:55:00Z"]
    late = ledger.measurements["2026-12-01T09:10:00Z"]
    assert early.hrv is not None and early.hrv.status == "sent"
    assert early.hrv.attempts == 1
    assert early.hrv.http_status == 201
    assert early.hr is not None and early.hr.status == "sent"
    assert late.hrv is not None and late.hrv.status == "sent"
    assert late.hr is not None
    assert late.hr.status == "skipped"
    assert late.hr.reason == "same_day_heart_rate"

    rows = CsvStore(csv_path(tmp_path)).read()
    assert [row.measured_at for row in rows] == [
        "2026-12-01T06:55:00+01:00",
        "2026-12-01T10:10:00+01:00",
    ]


def test_token_from_environment_is_accepted(tmp_path: Path) -> None:
    env = make_env(tmp_path, RUNALYZE_TOKEN="env-fake-token")
    transport = FakeTransport(default=json_response(201))

    code, _out, err, _phone, transport = invoke(
        tmp_path,
        "--send",
        env=env,
        phone=make_phone([TODAY]),
        transport=transport,
    )

    assert code == 0, err
    assert transport.requests
    assert transport.requests[0].headers["token"] == "env-fake-token"


def test_token_file_must_be_private(tmp_path: Path) -> None:
    path = write_token(tmp_path)
    path.chmod(0o644)
    calls: list[str] = []

    def phone_factory() -> FakePhone:
        calls.append("phone")
        raise AssertionError("the phone must not be used")

    code = cli.main(
        ["--send"],
        env=make_env(tmp_path),
        stdout=StringIO(),
        stderr=StringIO(),
        phone_factory=phone_factory,
        now=lambda: NOW,
    )

    assert code == 2
    assert calls == []
    assert not csv_path(tmp_path).exists()


def test_explicit_missing_token_file_is_usage_error(tmp_path: Path) -> None:
    env = make_env(
        tmp_path, RUNALYZE_TOKEN_FILE=str(tmp_path / "missing-token")
    )

    code, _out, err, _phone, _transport = invoke(
        tmp_path, "--send", env=env, phone=make_phone([TODAY])
    )

    assert code == 2
    assert "token" in err.lower()


def test_preflight_failure_with_send_leaves_state_untouched(tmp_path: Path) -> None:
    write_token(tmp_path)
    phone = make_phone([TODAY], keyguard=True)

    code, _out, _err, _phone, transport = invoke(
        tmp_path, "--send", phone=phone
    )

    assert code == 3
    assert transport.requests == []
    assert not state_path(tmp_path).exists()


def test_401_blocks_and_aborts_without_marking_hr_skips(tmp_path: Path) -> None:
    write_token(tmp_path)
    transport = FakeTransport([json_response(401, {"detail": "Unauthorized"})])

    code, _out, _err, _phone, transport = invoke(
        tmp_path,
        "--send",
        phone=make_phone(two_same_day()),
        transport=transport,
    )

    assert code == 5
    assert len(transport.requests) == 1
    ledger = StateStore(state_path(tmp_path)).read()
    assert len(ledger.measurements) == 1
    early = ledger.measurements["2026-12-01T05:55:00Z"]
    assert early.hrv is not None and early.hrv.status == "blocked"
    assert early.hrv.reason == "auth"
    assert early.hr is None


def test_transient_failure_after_retries_aborts_with_failed(tmp_path: Path) -> None:
    write_token(tmp_path)
    transport = FakeTransport(
        [json_response(500), json_response(500), json_response(503)]
    )
    sleeps: list[float] = []

    code = cli.main(
        ["--send"],
        env=make_env(tmp_path),
        stdout=StringIO(),
        stderr=StringIO(),
        phone_factory=lambda: make_phone(two_same_day()),
        transport_factory=lambda: transport,
        now=lambda: NOW,
        sleep=sleeps.append,
    )

    assert code == 5
    assert len(transport.requests) == 3
    assert sleeps  # retry backoff was injected, not real sleeping
    ledger = StateStore(state_path(tmp_path)).read()
    early = ledger.measurements["2026-12-01T05:55:00Z"]
    assert early.hrv is not None and early.hrv.status == "failed"
    assert early.hrv.attempts == 1
    assert early.hrv.reason == "server_error"
    assert "2026-12-01T09:10:00Z" not in ledger.measurements


def test_rejected_hr_continues_and_marks_same_day_alternate(tmp_path: Path) -> None:
    write_token(tmp_path)
    transport = FakeTransport(
        [json_response(201), json_response(400, {"detail": "bad"})]
    )

    code, _out, _err, _phone, transport = invoke(
        tmp_path,
        "--send",
        phone=make_phone(two_same_day()),
        transport=transport,
    )

    assert code == 5
    assert len(transport.requests) == 3
    ledger = StateStore(state_path(tmp_path)).read()
    early = ledger.measurements["2026-12-01T05:55:00Z"]
    late = ledger.measurements["2026-12-01T09:10:00Z"]
    assert early.hr is not None and early.hr.status == "rejected"
    assert late.hr is not None and late.hr.status == "skipped"


def test_sending_hr_warns_when_local_and_utc_dates_differ(tmp_path: Path) -> None:
    write_token(tmp_path)
    midnight = FakeMeasurement("Today 00:30", "December 2026", percent=61)
    transport = FakeTransport(default=json_response(201))

    code, out, err, _phone, _transport = invoke(
        tmp_path, "--send", phone=make_phone([midnight]), transport=transport
    )

    assert code == 0, err
    assert "2026-12-01" in err and "2026-11-30" in err
    assert "2026-12-01T00:30:00Z" in err
    assert "2026-12-01" in out and "2026-11-30" in out


def test_duplicate_hrv_is_already_present_and_does_not_stop(tmp_path: Path) -> None:
    write_token(tmp_path)
    transport = FakeTransport(
        [
            json_response(422, {"detail": "Duplicate"}),
            json_response(201),
            json_response(201),
        ]
    )

    code, out, err, _phone, transport = invoke(
        tmp_path,
        "--send",
        phone=make_phone(two_same_day()),
        transport=transport,
    )

    assert code == 0, err
    assert "already_present" in out
    ledger = StateStore(state_path(tmp_path)).read()
    early = ledger.measurements["2026-12-01T05:55:00Z"]
    assert early.hrv is not None and early.hrv.status == "already_present"
    assert early.hrv.reason == "duplicate"


def test_partial_send_resumes_only_the_missing_endpoint(tmp_path: Path) -> None:
    write_token(tmp_path)
    first = FakeTransport(
        [
            json_response(201),
            json_response(500),
            json_response(500),
            json_response(500),
        ]
    )
    code, _out, _err, _phone, _transport = invoke(
        tmp_path,
        "--send",
        phone=make_phone([TODAY]),
        transport=first,
    )
    assert code == 5
    ledger = StateStore(state_path(tmp_path)).read()
    key = "2026-12-01T05:55:00Z"
    assert ledger.measurements[key].hrv.status == "sent"
    assert ledger.measurements[key].hr.status == "failed"

    second = FakeTransport(default=json_response(201))
    code, _out, err, _phone, second = invoke(
        tmp_path,
        "--send",
        phone=make_phone([TODAY]),
        transport=second,
    )

    assert code == 0, err
    assert [request.url for request in second.requests] == [
        "https://runalyze.com/api/v1/metrics/heartRateRest"
    ]
    ledger = StateStore(state_path(tmp_path)).read()
    assert ledger.measurements[key].hr.status == "sent"
    assert ledger.measurements[key].hr.attempts == 2


def test_state_write_failure_after_successful_post_is_storage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_token(tmp_path)
    transport = FakeTransport(default=json_response(201))
    original = StateStore.write
    writes: list[int] = []

    def flaky_write(self: StateStore, ledger) -> None:
        writes.append(1)
        if len(writes) == 2:
            raise StorageError("disk full")
        original(self, ledger)

    monkeypatch.setattr(StateStore, "write", flaky_write)

    code, _out, err, _phone, transport = invoke(
        tmp_path,
        "--send",
        phone=make_phone([TODAY]),
        transport=transport,
    )

    assert code == 4
    assert len(transport.requests) == 1
    assert "after Runalyze accepted" in err
    assert "disk full" in err


def measurement_row(
    measured_at: str = "2026-12-01T06:55:00+01:00",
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


def test_local_invalid_rmssd_is_rejected_without_a_request(tmp_path: Path) -> None:
    write_token(tmp_path)
    CsvStore(csv_path(tmp_path)).write([measurement_row(rmssd="0")])
    transport = FakeTransport(default=json_response(201))

    code, _out, err, _phone, transport = invoke(
        tmp_path,
        "--send",
        phone=make_phone([]),
        transport=transport,
    )

    assert code == 5, err
    assert [request.url for request in transport.requests] == [
        "https://runalyze.com/api/v1/metrics/heartRateRest"
    ]
    ledger = StateStore(state_path(tmp_path)).read()
    state = ledger.measurements["2026-12-01T05:55:00Z"]
    assert state.hrv is not None and state.hrv.status == "rejected"
    assert state.hrv.reason == "validation"
    assert state.hrv.attempts == 0
    assert state.hr is not None and state.hr.status == "sent"


def test_core_incomplete_row_is_not_sent(tmp_path: Path) -> None:
    write_token(tmp_path)
    CsvStore(csv_path(tmp_path)).write([measurement_row(rmssd="")])
    transport = FakeTransport(default=json_response(201))

    code, _out, err, _phone, transport = invoke(
        tmp_path,
        "--send",
        phone=make_phone([]),
        transport=transport,
    )

    assert code == 5, err
    assert transport.requests == []
    assert "core_fields_missing" in err


def test_lock_stays_held_during_the_phone_phase_and_is_released(
    tmp_path: Path,
) -> None:
    holder = {"locked": False}

    def factory() -> FakePhone:
        try:
            with StateStore(state_path(tmp_path)).lock():
                pass
        except StorageError:
            holder["locked"] = True
        return make_phone()

    stdout = StringIO()
    stderr = StringIO()
    code = cli.main(
        [],
        env=make_env(tmp_path),
        stdout=stdout,
        stderr=stderr,
        phone_factory=factory,
        now=lambda: NOW,
    )

    assert code == 0, stderr.getvalue()
    assert holder["locked"] is True
    with StateStore(state_path(tmp_path)).lock():
        pass


def test_debug_dir_receives_dumps_and_is_private(tmp_path: Path) -> None:
    debug_dir = tmp_path / "dumps"

    code, _out, err, _phone, _transport = invoke(
        tmp_path, "--debug-dir", str(debug_dir)
    )

    assert code == 0, err
    assert "privacy" in err.lower() or "personal" in err.lower()
    assert stat.S_IMODE(debug_dir.stat().st_mode) == 0o700
    dumps = sorted(debug_dir.glob("*.xml"))
    assert dumps
    assert dumps[0].name == "0001.xml"


def test_preview_does_not_call_the_transport_factory(tmp_path: Path) -> None:
    def transport_factory():
        raise AssertionError("preview must not build a network transport")

    code = cli.main(
        [],
        env=make_env(tmp_path),
        stdout=StringIO(),
        stderr=StringIO(),
        phone_factory=lambda: make_phone(),
        transport_factory=transport_factory,
        now=lambda: NOW,
    )

    assert code == 0


def test_verbose_logs_payloads_but_never_the_token(tmp_path: Path) -> None:
    token = "fake-token-value"
    env = make_env(tmp_path, RUNALYZE_TOKEN=token)
    transport = FakeTransport(default=json_response(201))

    code, out, err, _phone, _transport = invoke(
        tmp_path,
        "--send",
        "--verbose",
        env=env,
        phone=make_phone([TODAY]),
        transport=transport,
    )

    assert code == 0, err
    assert "payload" in err.lower()
    assert "rmssd" in err
    assert token not in out
    assert token not in err


def test_default_logs_do_not_contain_payloads_or_values(tmp_path: Path) -> None:
    env = make_env(tmp_path, RUNALYZE_TOKEN="fake-token-value")

    code, _out, err, _phone, _transport = invoke(
        tmp_path,
        "--send",
        env=env,
        phone=make_phone([TODAY]),
        transport=FakeTransport(default=json_response(201)),
    )

    assert code == 0, err
    assert "payload" not in err.lower()
    assert "rmssd" not in err.lower()


def test_unexpected_exception_exits_one_and_redacts_the_token(
    tmp_path: Path,
) -> None:
    token = "super-secret-fake-token"
    env = make_env(tmp_path, RUNALYZE_TOKEN=token)

    def factory() -> FakePhone:
        raise RuntimeError(f"boom while using {token}")

    stdout = StringIO()
    stderr = StringIO()
    code = cli.main(
        ["--send"],
        env=env,
        stdout=stdout,
        stderr=stderr,
        phone_factory=factory,
        now=lambda: NOW,
    )

    assert code == 1
    assert "[redacted]" in stderr.getvalue()
    assert token not in stderr.getvalue()
    assert token not in stdout.getvalue()


def test_desktop_skew_is_only_a_warning(tmp_path: Path) -> None:
    later = datetime(2026, 12, 2, 6, 30, 0, tzinfo=timezone.utc)

    code, _out, err, _phone, _transport = invoke(tmp_path, now=later)

    assert code == 0
    assert "differs" in err.lower()


def test_zero_measurements_with_send_updates_last_device(tmp_path: Path) -> None:
    write_token(tmp_path)
    transport = FakeTransport(default=json_response(201))

    code, _out, err, _phone, transport = invoke(
        tmp_path, "--send", phone=make_phone([]), transport=transport
    )

    assert code == 0, err
    assert transport.requests == []
    ledger = StateStore(state_path(tmp_path)).read()
    assert ledger.last_device is not None
    assert ledger.last_device.serial == "FAKE0000000001"


def test_chosen_hr_failure_does_not_mark_the_alternate(tmp_path: Path) -> None:
    write_token(tmp_path)
    transport = FakeTransport(
        [json_response(201), json_response(500), json_response(500), json_response(500)]
    )

    code, _out, err, _phone, transport = invoke(
        tmp_path,
        "--send",
        phone=make_phone(two_same_day()),
        transport=transport,
    )

    assert code == 5, err
    ledger = StateStore(state_path(tmp_path)).read()
    early = ledger.measurements["2026-12-01T05:55:00Z"]
    assert early.hr is not None and early.hr.status == "failed"
    late = ledger.measurements.get("2026-12-01T09:10:00Z")
    assert late is None or late.hr is None


def test_orphan_retryable_state_without_csv_row_exits_five(tmp_path: Path) -> None:
    ledger = Ledger()
    ledger.measurements["2026-11-01T05:00:00Z"] = MeasurementState(
        local_date="2026-11-01",
        hrv=EndpointState(status="failed", attempts=1, reason="network"),
    )
    StateStore(state_path(tmp_path)).write(ledger)

    code, out, err, _phone, _transport = invoke(tmp_path, phone=make_phone([]))

    assert code == 5, err
    assert "failed" in out.lower()


def test_csv_path_that_is_a_directory_is_storage_error(tmp_path: Path) -> None:
    directory = tmp_path / "csv-dir"
    directory.mkdir()
    calls: list[str] = []

    def phone_factory() -> FakePhone:
        calls.append("phone")
        raise AssertionError("the phone must not be used")

    code = cli.main(
        ["--csv", str(directory)],
        env=make_env(tmp_path),
        stdout=StringIO(),
        stderr=StringIO(),
        phone_factory=phone_factory,
        now=lambda: NOW,
    )

    assert code == 4
    assert calls == []


def test_group_readable_state_logs_a_warning_without_changing_mode(
    tmp_path: Path,
) -> None:
    StateStore(state_path(tmp_path)).write(Ledger())
    state_path(tmp_path).chmod(0o644)

    code, _out, err, _phone, _transport = invoke(
        tmp_path, phone=make_phone([])
    )

    assert code == 0, err
    assert "readable by group" in err
    assert stat.S_IMODE(state_path(tmp_path).stat().st_mode) == 0o644


def test_preview_never_reads_the_token_file(tmp_path: Path) -> None:
    env = make_env(
        tmp_path,
        RUNALYZE_TOKEN_FILE=str(tmp_path / "missing-token"),
    )

    code, _out, err, _phone, _transport = invoke(
        tmp_path, env=env, phone=make_phone([TODAY])
    )

    assert code == 0, err
    assert not token_path(tmp_path).exists()


def test_phone_failure_does_not_modify_an_existing_csv(tmp_path: Path) -> None:
    path = csv_path(tmp_path)
    CsvStore(path).write([measurement_row()])
    before = path.read_bytes()

    code, _out, _err, _phone, _transport = invoke(
        tmp_path, phone=make_phone([TODAY], keyguard=True)
    )

    assert code == 3
    assert path.read_bytes() == before
    assert not state_path(tmp_path).exists()


def test_preview_does_not_update_an_existing_last_device(tmp_path: Path) -> None:
    ledger = Ledger()
    ledger.last_device = DeviceRef(
        serial="OLD-SERIAL", transport="tcp", last_seen_at="2026-01-01T00:00:00Z"
    )
    store = StateStore(state_path(tmp_path))
    store.write(ledger)
    before = state_path(tmp_path).read_bytes()

    code, _out, err, _phone, _transport = invoke(
        tmp_path, phone=make_phone([TODAY])
    )

    assert code == 0, err
    assert state_path(tmp_path).read_bytes() == before
    assert store.read().last_device.serial == "OLD-SERIAL"


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (json_response(403, {"detail": "forbidden"}), "forbidden"),
        (json_response(404, {"detail": "missing"}), "not_found"),
        (json_response(302, body=b""), "redirect"),
    ],
)
def test_blocked_outcomes_abort_with_five(
    tmp_path: Path, response, reason: str
) -> None:
    write_token(tmp_path)
    transport = FakeTransport([response])

    code, _out, _err, _phone, transport = invoke(
        tmp_path,
        "--send",
        phone=make_phone([TODAY]),
        transport=transport,
    )

    assert code == 5
    assert len(transport.requests) == 1
    ledger = StateStore(state_path(tmp_path)).read()
    state = ledger.measurements["2026-12-01T05:55:00Z"]
    assert state.hrv is not None
    assert state.hrv.status == "blocked"
    assert state.hrv.reason == reason


def test_422_validation_rejects_and_continues(tmp_path: Path) -> None:
    write_token(tmp_path)
    transport = FakeTransport(
        [
            json_response(201),
            json_response(422, {"detail": "heart_rate out of range"}),
            json_response(201),
        ]
    )

    code, _out, err, _phone, transport = invoke(
        tmp_path,
        "--send",
        phone=make_phone(two_same_day()),
        transport=transport,
    )

    assert code == 5, err
    assert len(transport.requests) == 3
    ledger = StateStore(state_path(tmp_path)).read()
    early = ledger.measurements["2026-12-01T05:55:00Z"]
    assert early.hrv is not None and early.hrv.status == "sent"
    state = ledger.measurements["2026-12-01T05:55:00Z"]
    assert state.hr is not None and state.hr.status == "rejected"
    late = ledger.measurements["2026-12-01T09:10:00Z"]
    assert late.hrv is not None and late.hrv.status == "sent"


def test_run_wraps_main_in_system_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "main", lambda: 3)

    with pytest.raises(SystemExit) as raised:
        cli.run()

    assert raised.value.code == 3


def test_state_is_written_after_each_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_token(tmp_path)
    transport = FakeTransport(default=json_response(201))
    original = StateStore.write
    snapshots: list[dict[str, tuple[str | None, str | None]]] = []

    def recording_write(self: StateStore, ledger) -> None:
        snapshots.append(
            {
                key: (
                    state.hrv.status if state.hrv is not None else None,
                    state.hr.status if state.hr is not None else None,
                )
                for key, state in ledger.measurements.items()
            }
        )
        original(self, ledger)

    monkeypatch.setattr(StateStore, "write", recording_write)
    key = "2026-12-01T05:55:00Z"

    code, _out, err, _phone, _transport = invoke(
        tmp_path,
        "--send",
        phone=make_phone([TODAY]),
        transport=transport,
    )

    assert code == 0, err
    assert snapshots == [
        {},
        {key: ("sent", None)},
        {key: ("sent", "sent")},
    ]
