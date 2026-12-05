import json
import os
import stat
from pathlib import Path

import pytest

from kubios_runalyze.errors import StorageError
from kubios_runalyze.models import (
    DeviceRef,
    EndpointState,
    Ledger,
    MeasurementState,
)
from kubios_runalyze import state_store
from kubios_runalyze.state_store import StateStore


def make_ledger() -> Ledger:
    return Ledger(
        updated_at="2026-12-02T06:30:00Z",
        last_device=DeviceRef(
            serial="192.168.1.23:37123",
            transport="tcp",
            last_seen_at="2026-12-02T06:25:00Z",
        ),
        measurements={
            "2026-12-01T05:55:00Z": MeasurementState(
                local_date="2026-12-01",
                hrv=EndpointState(
                    status="sent",
                    attempts=1,
                    last_attempt_at="2026-12-02T06:26:00Z",
                    http_status=201,
                ),
                hr=EndpointState(
                    status="already_present",
                    attempts=1,
                    last_attempt_at="2026-12-02T06:26:01Z",
                    http_status=422,
                    reason="duplicate",
                ),
            ),
            "2026-11-30T06:21:00Z": MeasurementState(
                local_date="2026-11-30",
                hr=EndpointState(
                    status="failed",
                    attempts=2,
                    last_attempt_at="2026-12-02T06:27:00Z",
                    reason="timeout",
                ),
            ),
        },
    )


def test_missing_state_file_reads_as_empty_ledger(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")

    assert store.read() == Ledger()


def test_empty_ledger_round_trips(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")

    store.write(Ledger())

    assert store.read() == Ledger()
    assert json.loads(store.path.read_text(encoding="utf-8")) == {
        "schema_version": 1,
        "updated_at": "",
        "last_device": None,
        "measurements": {},
    }


def test_ledger_round_trips_through_write_and_read(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    ledger = make_ledger()

    store.write(ledger)

    assert store.read() == ledger


def test_write_uses_spec_shape_and_stable_order(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    ledger = make_ledger()

    store.write(ledger)
    first_bytes = store.path.read_bytes()
    document = json.loads(first_bytes)

    assert list(document) == [
        "schema_version",
        "updated_at",
        "last_device",
        "measurements",
    ]
    assert document["schema_version"] == 1
    assert document["updated_at"] == ledger.updated_at
    assert list(document["last_device"]) == ["serial", "transport", "last_seen_at"]
    assert list(document["measurements"]) == [
        "2026-11-30T06:21:00Z",
        "2026-12-01T05:55:00Z",
    ]

    hrv = document["measurements"]["2026-12-01T05:55:00Z"]["hrv"]
    hr = document["measurements"]["2026-12-01T05:55:00Z"]["hr"]
    assert list(hrv) == ["status", "attempts", "last_attempt_at", "http_status"]
    assert list(hr) == [
        "status",
        "attempts",
        "last_attempt_at",
        "http_status",
        "reason",
    ]
    # A missing endpoint stays pending and has no entry at all.
    assert "hrv" not in document["measurements"]["2026-11-30T06:21:00Z"]

    # Values never enter the ledger.
    assert b"rmssd" not in first_bytes.lower()
    assert b"heart_rate" not in first_bytes.lower()

    store.write(ledger)
    assert store.path.read_bytes() == first_bytes


def make_document() -> dict:
    return {
        "schema_version": 1,
        "updated_at": "2026-12-02T06:30:00Z",
        "last_device": {
            "serial": "192.168.1.23:37123",
            "transport": "tcp",
            "last_seen_at": "2026-12-02T06:25:00Z",
        },
        "measurements": {
            "2026-12-01T05:55:00Z": {
                "local_date": "2026-12-01",
                "hrv": {
                    "status": "sent",
                    "attempts": 1,
                    "last_attempt_at": "2026-12-02T06:26:00Z",
                    "http_status": 201,
                },
                "hr": {
                    "status": "already_present",
                    "attempts": 1,
                    "last_attempt_at": "2026-12-02T06:26:01Z",
                    "http_status": 422,
                    "reason": "duplicate",
                },
            }
        },
    }


def _set_schema_version(document: dict) -> None:
    document["schema_version"] = 2


def _set_schema_version_string(document: dict) -> None:
    document["schema_version"] = "1"


def _set_bad_updated_at(document: dict) -> None:
    document["updated_at"] = "2026-12-02 06:30:00"


def _set_bad_device_transport(document: dict) -> None:
    document["last_device"]["transport"] = "wifi"


def _set_bad_key(document: dict) -> None:
    document["measurements"]["2026-12-01 05:55:00"] = document[
        "measurements"
    ].pop("2026-12-01T05:55:00Z")


def _set_impossible_key(document: dict) -> None:
    document["measurements"]["2026-13-01T05:55:00Z"] = document[
        "measurements"
    ].pop("2026-12-01T05:55:00Z")


def _set_unknown_status(document: dict) -> None:
    document["measurements"]["2026-12-01T05:55:00Z"]["hrv"]["status"] = "pending"


def _set_float_attempts(document: dict) -> None:
    document["measurements"]["2026-12-01T05:55:00Z"]["hrv"]["attempts"] = 1.5


def _set_bool_attempts(document: dict) -> None:
    document["measurements"]["2026-12-01T05:55:00Z"]["hrv"]["attempts"] = True


def _set_reason_with_newline(document: dict) -> None:
    document["measurements"]["2026-12-01T05:55:00Z"]["hr"]["reason"] = (
        "duplicate\ninjected"
    )


def _drop_local_date(document: dict) -> None:
    del document["measurements"]["2026-12-01T05:55:00Z"]["local_date"]


def _set_bad_local_date(document: dict) -> None:
    document["measurements"]["2026-12-01T05:55:00Z"]["local_date"] = "2026-13-01"


def _add_measurement_value(document: dict) -> None:
    document["measurements"]["2026-12-01T05:55:00Z"]["rmssd_ms"] = "44"


def _add_top_level_value(document: dict) -> None:
    document["heart_rate_bpm"] = 74


def _set_hrv_not_object(document: dict) -> None:
    document["measurements"]["2026-12-01T05:55:00Z"]["hrv"] = "sent"


def _drop_attempts(document: dict) -> None:
    del document["measurements"]["2026-12-01T05:55:00Z"]["hrv"]["attempts"]


def _set_bad_attempt_at(document: dict) -> None:
    document["measurements"]["2026-12-01T05:55:00Z"]["hrv"][
        "last_attempt_at"
    ] = "yesterday"


def _drop_measurements(document: dict) -> None:
    del document["measurements"]


def _set_measurements_list(document: dict) -> None:
    document["measurements"] = []


@pytest.mark.parametrize(
    "mutate",
    [
        _set_schema_version,
        _set_schema_version_string,
        _set_bad_updated_at,
        _set_bad_device_transport,
        _set_bad_key,
        _set_impossible_key,
        _set_unknown_status,
        _set_float_attempts,
        _set_bool_attempts,
        _set_reason_with_newline,
        _drop_local_date,
        _set_bad_local_date,
        _add_measurement_value,
        _add_top_level_value,
        _set_hrv_not_object,
        _drop_attempts,
        _set_bad_attempt_at,
        _drop_measurements,
        _set_measurements_list,
    ],
)
def test_incoherent_state_documents_are_rejected(
    tmp_path: Path, mutate
) -> None:
    path = tmp_path / "state.json"
    document = make_document()
    mutate(document)
    text = json.dumps(document)
    path.write_text(text, encoding="utf-8")

    with pytest.raises(StorageError):
        StateStore(path).read()

    assert path.read_text(encoding="utf-8") == text


def test_invalid_json_is_rejected_without_overwriting(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(StorageError):
        StateStore(path).read()

    assert path.read_text(encoding="utf-8") == "{not json"


def test_duplicate_json_keys_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    text = '{"schema_version": 1, "schema_version": 1}'
    path.write_text(text, encoding="utf-8")

    with pytest.raises(StorageError):
        StateStore(path).read()


def test_write_refuses_invalid_ledger_and_keeps_previous_file(
    tmp_path: Path,
) -> None:
    store = StateStore(tmp_path / "state.json")
    store.write(make_ledger())
    before = store.path.read_bytes()

    broken = make_ledger()
    broken.measurements["2026-12-01T05:55:00Z"].hrv.reason = "bad\nreason"

    with pytest.raises(StorageError):
        store.write(broken)

    assert store.path.read_bytes() == before


def test_new_state_file_and_directories_are_private(tmp_path: Path) -> None:
    path = tmp_path / "one" / "two" / "state.json"
    store = StateStore(path)

    store.write(make_ledger())

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.parent.parent.stat().st_mode) == 0o700
    # Only the state file and its parent directories were created.
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["one"]


def test_existing_state_file_keeps_its_permissions(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text("{}", encoding="utf-8")
    path.chmod(0o640)
    store = StateStore(path)

    store.write(make_ledger())

    assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_failed_replace_keeps_previous_file_and_removes_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = StateStore(tmp_path / "state.json")
    store.write(make_ledger())
    before = store.path.read_bytes()

    def fail_replace(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail_replace)

    with pytest.raises(StorageError):
        store.write(Ledger(updated_at="2026-12-02T07:00:00Z"))

    assert store.path.read_bytes() == before
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["state.json"]


def test_state_path_that_is_a_directory_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.mkdir()

    with pytest.raises(StorageError):
        StateStore(path).write(make_ledger())


def test_failed_fsync_keeps_previous_file_and_removes_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = StateStore(tmp_path / "state.json")
    store.write(make_ledger())
    before = store.path.read_bytes()

    def fail_fsync(descriptor: int) -> None:
        raise OSError("I/O error")

    monkeypatch.setattr(os, "fsync", fail_fsync)

    with pytest.raises(StorageError):
        store.write(Ledger(updated_at="2026-12-02T07:00:00Z"))

    assert store.path.read_bytes() == before
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["state.json"]


@pytest.mark.parametrize(
    "status",
    ["sent", "already_present", "rejected", "failed", "blocked", "skipped"],
)
def test_all_endpoint_statuses_round_trip(tmp_path: Path, status: str) -> None:
    store = StateStore(tmp_path / "state.json")
    ledger = Ledger(
        updated_at="2026-12-02T06:30:00Z",
        measurements={
            "2026-12-01T05:55:00Z": MeasurementState(
                local_date="2026-12-01",
                hrv=EndpointState(status=status, attempts=1),
            )
        },
    )

    store.write(ledger)

    assert store.read() == ledger


def test_lock_is_exclusive_and_leaves_an_empty_lock_file(
    tmp_path: Path,
) -> None:
    store = StateStore(tmp_path / "state.json")
    assert store.lock_path == tmp_path / "state.json.lock"

    with store.lock():
        assert store.lock_path.exists()
        assert store.lock_path.read_bytes() == b""
        with pytest.raises(StorageError) as caught:
            with StateStore(store.path).lock():
                pass
        assert str(store.lock_path) in str(caught.value)

    with store.lock():
        pass


def test_lock_is_released_when_the_body_raises(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")

    with pytest.raises(RuntimeError):
        with store.lock():
            raise RuntimeError("boom")

    with store.lock():
        pass


def test_lock_creates_private_state_directory(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "nested" / "state.json")

    with store.lock():
        pass

    assert stat.S_IMODE(store.path.parent.stat().st_mode) == 0o700
    assert store.lock_path.exists()


class FakeMsvcrt:
    LK_NBLCK = 2
    LK_UNLCK = 0

    def __init__(self, *, busy: bool = False) -> None:
        self.busy = busy
        self.calls: list[tuple[int, int, int]] = []

    def locking(self, descriptor: int, mode: int, size: int) -> None:
        self.calls.append((descriptor, mode, size))
        if mode == self.LK_NBLCK and self.busy:
            raise OSError("already locked")


def test_windows_lock_uses_msvcrt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeMsvcrt()
    monkeypatch.setattr(state_store, "_use_windows_locking", lambda: True)
    monkeypatch.setattr(state_store, "_msvcrt_module", lambda: fake)
    store = StateStore(tmp_path / "state.json")

    with store.lock():
        assert [call[1:] for call in fake.calls] == [(fake.LK_NBLCK, 1)]

    assert [call[1:] for call in fake.calls] == [
        (fake.LK_NBLCK, 1),
        (fake.LK_UNLCK, 1),
    ]
    assert store.lock_path.read_bytes() == b""


def test_windows_busy_lock_raises_storage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeMsvcrt(busy=True)
    monkeypatch.setattr(state_store, "_use_windows_locking", lambda: True)
    monkeypatch.setattr(state_store, "_msvcrt_module", lambda: fake)
    store = StateStore(tmp_path / "state.json")

    with pytest.raises(StorageError) as caught:
        with store.lock():
            pass

    assert str(store.lock_path) in str(caught.value)
    assert [call[1:] for call in fake.calls] == [(fake.LK_NBLCK, 1)]
