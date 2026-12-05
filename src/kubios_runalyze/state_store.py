"""Persistent run ledger for the state file (specification section 6.7).

The ledger only records per-endpoint outcomes and the last device.  It never
contains RMSSD or heart-rate values: those stay in the CSV and in the preview.
"""

from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterator, Mapping

from .atomic import atomic_write
from .errors import StorageError
from .models import (
    ENDPOINT_STATUSES,
    TRANSPORTS,
    DeviceRef,
    EndpointState,
    Ledger,
    MeasurementState,
)
from .paths import ensure_parent_dir

_SCHEMA_VERSION = 1
_UTC_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
_LOCAL_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_TOP_LEVEL_KEYS = frozenset(
    {"schema_version", "updated_at", "last_device", "measurements"}
)
_DEVICE_KEYS = frozenset({"serial", "transport", "last_seen_at"})
_MEASUREMENT_KEYS = frozenset({"local_date", "hrv", "hr"})
_ENDPOINT_KEYS = frozenset(
    {"status", "attempts", "last_attempt_at", "http_status", "reason"}
)
_ENDPOINT_REQUIRED_KEYS = frozenset({"status", "attempts"})


def _use_windows_locking() -> bool:
    return os.name == "nt"


def _msvcrt_module() -> Any:
    import msvcrt  # type: ignore[import-not-found]

    return msvcrt


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


class StateStore:
    """Read, write and lock the per-endpoint JSON ledger."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    @property
    def lock_path(self) -> Path:
        return self.path.with_name(f"{self.path.name}.lock")

    # -- public API -------------------------------------------------------
    def read(self) -> Ledger:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return Ledger()
        except (OSError, UnicodeError) as exc:
            raise StorageError(
                f"cannot read state file {self.path}: {exc}"
            ) from exc
        try:
            document = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
        except (json.JSONDecodeError, ValueError) as exc:
            raise StorageError(f"invalid state file {self.path}: {exc}") from exc
        return self._ledger_from_document(document)

    def write(self, ledger: Ledger) -> None:
        document = self._document_from_ledger(ledger)
        payload = (
            json.dumps(document, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
        atomic_write(
            self.path,
            payload,
            error_prefix="cannot write state file",
        )

    @contextmanager
    def lock(self) -> Iterator[None]:
        ensure_parent_dir(self.path)
        lock_path = self.lock_path
        try:
            descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            raise StorageError(
                f"cannot open state lock {lock_path}: {exc}"
            ) from exc
        try:
            try:
                self._acquire_lock(descriptor)
            except OSError as exc:
                raise StorageError(
                    f"state is locked by another process: {lock_path}"
                ) from exc
            try:
                yield
            finally:
                try:
                    self._release_lock(descriptor)
                except OSError:
                    pass
        finally:
            try:
                os.close(descriptor)
            except OSError:
                pass

    @staticmethod
    def _acquire_lock(descriptor: int) -> None:
        if _use_windows_locking():
            locking = _msvcrt_module()
            os.lseek(descriptor, 0, os.SEEK_SET)
            locking.locking(descriptor, locking.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)

    @staticmethod
    def _release_lock(descriptor: int) -> None:
        if _use_windows_locking():
            locking = _msvcrt_module()
            os.lseek(descriptor, 0, os.SEEK_SET)
            locking.locking(descriptor, locking.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_UN)

    # -- validation helpers ----------------------------------------------
    def _invalid(self, where: str, detail: str) -> StorageError:
        return StorageError(f"invalid state file {self.path}: {where}: {detail}")

    def _require_mapping(self, value: object, where: str) -> Mapping[str, Any]:
        if not isinstance(value, dict):
            raise self._invalid(where, "expected an object")
        return value

    def _check_keys(
        self, value: Mapping[str, Any], allowed: frozenset[str], where: str
    ) -> None:
        unknown = sorted(set(value) - allowed)
        if unknown:
            raise self._invalid(where, f"unknown keys {unknown}")

    def _require_keys(
        self, value: Mapping[str, Any], required: frozenset[str], where: str
    ) -> None:
        missing = sorted(required - set(value))
        if missing:
            raise self._invalid(where, f"missing keys {missing}")

    def _check_schema_version(self, value: object) -> None:
        if not _is_int(value) or value != _SCHEMA_VERSION:
            raise self._invalid(
                "schema_version", f"unsupported version {value!r}"
            )

    def _check_utc_timestamp(self, value: object, where: str) -> str:
        if not isinstance(value, str) or _UTC_TIMESTAMP.fullmatch(value) is None:
            raise self._invalid(where, f"expected UTC RFC 3339 Zulu, got {value!r}")
        try:
            datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError as exc:
            raise self._invalid(where, f"invalid timestamp {value!r}") from exc
        return value

    def _check_local_date(self, value: object, where: str) -> str:
        if not isinstance(value, str) or _LOCAL_DATE.fullmatch(value) is None:
            raise self._invalid(where, f"expected YYYY-MM-DD, got {value!r}")
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise self._invalid(where, f"invalid date {value!r}") from exc
        return value

    def _check_updated_at(self, value: object) -> str:
        if not isinstance(value, str):
            raise self._invalid("updated_at", "expected a string")
        if value:
            self._check_utc_timestamp(value, "updated_at")
        return value

    def _check_status(self, value: object, where: str) -> str:
        if not isinstance(value, str) or value not in ENDPOINT_STATUSES:
            raise self._invalid(where, f"unknown status {value!r}")
        return value

    def _check_attempts(self, value: object, where: str) -> int:
        if not _is_int(value) or value < 0:
            raise self._invalid(
                where, f"expected a non-negative integer, got {value!r}"
            )
        return value

    def _check_reason(self, value: object, where: str) -> str:
        if not isinstance(value, str):
            raise self._invalid(where, "reason must be a string")
        if "\n" in value or "\r" in value:
            raise self._invalid(where, "reason must not contain newlines")
        return value

    def _check_http_status(self, value: object, where: str) -> int:
        if not _is_int(value) or not 100 <= value <= 599:
            raise self._invalid(
                where, f"expected an HTTP status code, got {value!r}"
            )
        return value

    # -- document -> ledger ----------------------------------------------
    def _ledger_from_document(self, document: object) -> Ledger:
        data = self._require_mapping(document, "state")
        self._check_keys(data, _TOP_LEVEL_KEYS, "state")
        self._require_keys(data, _TOP_LEVEL_KEYS, "state")

        self._check_schema_version(data["schema_version"])
        updated_at = self._check_updated_at(data["updated_at"])
        last_device = self._device_from_json(data["last_device"])

        raw_measurements = data["measurements"]
        if not isinstance(raw_measurements, dict):
            raise self._invalid("measurements", "expected an object")

        measurements: dict[str, MeasurementState] = {}
        for key, raw_state in raw_measurements.items():
            self._check_utc_timestamp(key, f"measurements key {key!r}")
            measurements[key] = self._measurement_from_json(raw_state, key)

        return Ledger(
            schema_version=_SCHEMA_VERSION,
            updated_at=updated_at,
            last_device=last_device,
            measurements=measurements,
        )

    def _device_from_json(self, value: object) -> DeviceRef | None:
        if value is None:
            return None
        data = self._require_mapping(value, "last_device")
        self._check_keys(data, _DEVICE_KEYS, "last_device")
        self._require_keys(data, _DEVICE_KEYS, "last_device")
        serial = data["serial"]
        transport = data["transport"]
        if not isinstance(serial, str) or not serial:
            raise self._invalid("last_device.serial", "expected a non-empty string")
        if not isinstance(transport, str) or transport not in TRANSPORTS:
            raise self._invalid(
                "last_device.transport", f"unknown transport {transport!r}"
            )
        last_seen_at = self._check_utc_timestamp(
            data["last_seen_at"], "last_device.last_seen_at"
        )
        return DeviceRef(
            serial=serial, transport=transport, last_seen_at=last_seen_at
        )

    def _measurement_from_json(
        self, value: object, key: str
    ) -> MeasurementState:
        where = f"measurements[{key!r}]"
        data = self._require_mapping(value, where)
        self._check_keys(data, _MEASUREMENT_KEYS, where)
        if "local_date" not in data:
            raise self._invalid(where, "missing key 'local_date'")
        local_date = self._check_local_date(
            data["local_date"], f"{where}.local_date"
        )
        hrv = self._endpoint_from_json(
            data.get("hrv"), f"{where}.hrv", present="hrv" in data
        )
        hr = self._endpoint_from_json(
            data.get("hr"), f"{where}.hr", present="hr" in data
        )
        return MeasurementState(local_date=local_date, hrv=hrv, hr=hr)

    def _endpoint_from_json(
        self, value: object, where: str, *, present: bool
    ) -> EndpointState | None:
        if not present:
            return None
        data = self._require_mapping(value, where)
        self._check_keys(data, _ENDPOINT_KEYS, where)
        self._require_keys(data, _ENDPOINT_REQUIRED_KEYS, where)
        status = self._check_status(data["status"], f"{where}.status")
        attempts = self._check_attempts(data["attempts"], f"{where}.attempts")

        last_attempt_at = data.get("last_attempt_at")
        if last_attempt_at is not None:
            last_attempt_at = self._check_utc_timestamp(
                last_attempt_at, f"{where}.last_attempt_at"
            )
        http_status = data.get("http_status")
        if http_status is not None:
            http_status = self._check_http_status(
                http_status, f"{where}.http_status"
            )
        reason = data.get("reason")
        if reason is not None:
            reason = self._check_reason(reason, f"{where}.reason")

        return EndpointState(
            status=status,
            attempts=attempts,
            last_attempt_at=last_attempt_at,
            http_status=http_status,
            reason=reason,
        )

    # -- ledger -> document ----------------------------------------------
    def _document_from_ledger(self, ledger: Ledger) -> dict[str, Any]:
        if not isinstance(ledger, Ledger):
            raise StorageError(f"invalid ledger for state file {self.path}")
        self._check_schema_version(ledger.schema_version)
        updated_at = self._check_updated_at(ledger.updated_at)

        last_device: dict[str, Any] | None = None
        if ledger.last_device is not None:
            device = ledger.last_device
            if not isinstance(device, DeviceRef):
                raise self._invalid("last_device", "expected DeviceRef or None")
            if not isinstance(device.serial, str) or not device.serial:
                raise self._invalid(
                    "last_device.serial", "expected a non-empty string"
                )
            if device.transport not in TRANSPORTS:
                raise self._invalid(
                    "last_device.transport",
                    f"unknown transport {device.transport!r}",
                )
            last_device = {
                "serial": device.serial,
                "transport": device.transport,
                "last_seen_at": self._check_utc_timestamp(
                    device.last_seen_at, "last_device.last_seen_at"
                ),
            }

        measurements: dict[str, Any] = {}
        for key in sorted(ledger.measurements):
            self._check_utc_timestamp(key, f"measurements key {key!r}")
            state = ledger.measurements[key]
            where = f"measurements[{key!r}]"
            if not isinstance(state, MeasurementState):
                raise self._invalid(where, "expected MeasurementState")
            entry: dict[str, Any] = {
                "local_date": self._check_local_date(
                    state.local_date, f"{where}.local_date"
                )
            }
            if state.hrv is not None:
                entry["hrv"] = self._endpoint_to_json(state.hrv, f"{where}.hrv")
            if state.hr is not None:
                entry["hr"] = self._endpoint_to_json(state.hr, f"{where}.hr")
            measurements[key] = entry

        return {
            "schema_version": _SCHEMA_VERSION,
            "updated_at": updated_at,
            "last_device": last_device,
            "measurements": measurements,
        }

    def _endpoint_to_json(self, endpoint: object, where: str) -> dict[str, Any]:
        if not isinstance(endpoint, EndpointState):
            raise self._invalid(where, "expected EndpointState")
        entry: dict[str, Any] = {
            "status": self._check_status(endpoint.status, f"{where}.status"),
            "attempts": self._check_attempts(
                endpoint.attempts, f"{where}.attempts"
            ),
        }
        if endpoint.last_attempt_at is not None:
            entry["last_attempt_at"] = self._check_utc_timestamp(
                endpoint.last_attempt_at, f"{where}.last_attempt_at"
            )
        if endpoint.http_status is not None:
            entry["http_status"] = self._check_http_status(
                endpoint.http_status, f"{where}.http_status"
            )
        if endpoint.reason is not None:
            entry["reason"] = self._check_reason(
                endpoint.reason, f"{where}.reason"
            )
        return entry
