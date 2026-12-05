"""CSV archive: dialect, validation, merge and atomic writes.

The file format is normative (specification section 6.3).  This module is the
only one that reads and writes the measurement CSV; it knows nothing about the
phone, the ledger or the UI.
"""

from __future__ import annotations

import csv
import io
import re
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from .atomic import atomic_write
from .errors import StorageError
from .models import (
    CORE_COLUMNS,
    CSV_COLUMNS,
    UNREADABLE_COLUMNS,
    VALUE_COLUMNS,
    Measurement,
)
from .paths import permission_warning

_TIMESTAMP = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$"
)


@dataclass
class MergeResult:
    measurements: list[Measurement]
    added: int
    updated: int
    problems: list[str]
    warnings: list[str]
    notes: list[str]
    changed: bool


def _invalid_instant(value: str) -> bool:
    return not _TIMESTAMP.fullmatch(value)


def _parse_timestamp(value: str, *, context: str) -> datetime:
    if _invalid_instant(value):
        raise StorageError(
            f"{context}: measured_at must be RFC 3339 with seconds and a "
            f"numeric offset, got {value!r}"
        )
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise StorageError(f"{context}: invalid measured_at {value!r}: {exc}") from exc
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise StorageError(f"{context}: measured_at lacks an offset: {value!r}")
    return moment


def _parse_unread(cell: str, *, context: str) -> tuple[str, ...]:
    if cell == "":
        return ()
    parts = cell.split(";")
    if any(not part or part.strip() != part for part in parts):
        raise StorageError(
            f"{context}: invalid unread_fields {cell!r} (spaces or empty entries)"
        )
    seen: list[str] = []
    for name in parts:
        if name not in UNREADABLE_COLUMNS:
            raise StorageError(
                f"{context}: {name!r} is not an optional column in unread_fields"
            )
        if name in seen:
            raise StorageError(f"{context}: duplicate unread field {name!r}")
        seen.append(name)
    ordered = [name for name in UNREADABLE_COLUMNS if name in seen]
    if seen != ordered:
        raise StorageError(
            f"{context}: unread_fields must follow the CSV schema order"
        )
    return tuple(seen)


def parse_csv(text: str) -> list[Measurement]:
    if text == "":
        return []
    try:
        rows = list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error as exc:
        raise StorageError(f"invalid CSV: {exc}") from exc
    if not rows:
        return []
    header = rows[0]
    if tuple(header) != CSV_COLUMNS:
        raise StorageError(
            f"invalid CSV header: expected the {len(CSV_COLUMNS)} schema columns"
        )
    measurements: list[Measurement] = []
    seen: set[datetime] = set()
    for number, row in enumerate(rows[1:], start=2):
        context = f"row {number}"
        if len(row) != len(CSV_COLUMNS):
            raise StorageError(
                f"{context}: expected {len(CSV_COLUMNS)} fields, got {len(row)}"
            )
        values = dict(zip(CSV_COLUMNS[:-1], row[:-1], strict=True))
        instant = _parse_timestamp(values["measured_at"], context=context)
        measurement = Measurement(
            values=values,
            unread_fields=_parse_unread(row[-1], context=context),
        )
        if instant in seen:
            raise StorageError(
                f"{context}: duplicate measured_at instant {measurement.measured_at!r}"
            )
        seen.add(instant)
        measurements.append(measurement)
    return measurements


def _sorted_rows(rows: Sequence[Measurement]) -> list[Measurement]:
    return sorted(rows, key=lambda row: row.utc_instant)


def format_csv(rows: Sequence[Measurement]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(
        buffer,
        delimiter=",",
        quotechar='"',
        quoting=csv.QUOTE_MINIMAL,
        lineterminator="\n",
    )
    writer.writerow(CSV_COLUMNS)
    for row in _sorted_rows(rows):
        writer.writerow(row.as_row())
    return buffer.getvalue()


def merge_measurements(
    existing: Sequence[Measurement], incoming: Sequence[Measurement]
) -> MergeResult:
    measurements = list(existing)
    index: dict[datetime, Measurement] = {}
    positions: dict[datetime, int] = {}
    problems: list[str] = []
    warnings: list[str] = []
    notes: list[str] = []
    added = 0
    updated = 0

    for position, row in enumerate(measurements):
        instant = _instant(row)
        if instant not in index:
            index[instant] = row
            positions[instant] = position

    seen_incoming: set[datetime] = set()
    for row in incoming:
        instant = _instant(row)
        if instant in seen_incoming:
            notes.append("duplicate_timestamp")
            continue
        seen_incoming.add(instant)
        if instant not in index:
            if row.core_complete:
                measurements.append(row)
                positions[instant] = len(measurements) - 1
                index[instant] = row
                added += 1
            else:
                missing = [
                    name for name in CORE_COLUMNS if row.get(name) == ""
                ]
                problems.append(
                    f"{row.measured_at}: missing core fields "
                    f"{', '.join(missing)}, row not written"
                )
            continue

        current = measurements[positions[instant]]
        merged, row_warnings = _merge_existing_row(current, row)
        warnings.extend(row_warnings)
        if merged != current:
            measurements[positions[instant]] = merged
            index[instant] = merged
            updated += 1

    for row in measurements:
        if not row.core_complete:
            missing = [name for name in CORE_COLUMNS if row.get(name) == ""]
            problems.append(
                f"{row.measured_at}: existing row with empty core fields "
                f"{', '.join(missing)} is not a send candidate"
            )

    measurements = _sorted_rows(measurements)
    return MergeResult(
        measurements=measurements,
        added=added,
        updated=updated,
        problems=problems,
        warnings=warnings,
        notes=notes,
        changed=measurements != list(existing),
    )


def _instant(row: Measurement) -> datetime:
    return _parse_timestamp(
        row.measured_at, context="measurement"
    ).astimezone(timezone.utc)


def _merge_existing_row(
    current: Measurement, incoming: Measurement
) -> tuple[Measurement, list[str]]:
    values = dict(current.values)
    unread = list(current.unread_fields)
    warnings: list[str] = []

    for name in current.unread_fields:
        if current.get(name) != "":
            if name not in incoming.unread_fields:
                unread.remove(name)
            continue
        reread = incoming.get(name)
        if reread != "":
            values[name] = reread
            unread.remove(name)
        elif name not in incoming.unread_fields:
            # Read successfully, but legitimately empty (no mood selected,
            # chronological age unset).
            unread.remove(name)

    differing = [
        name
        for name in VALUE_COLUMNS
        if name != "measured_at"
        and current.get(name)
        and incoming.get(name)
        and current.get(name) != incoming.get(name)
    ]
    if differing:
        warnings.append(
            f"{current.measured_at}: keeping existing values; re-read differs for "
            f"{', '.join(differing)}"
        )
    if current.measured_at != incoming.measured_at:
        warnings.append(
            f"{current.measured_at}: keeping existing measured_at; re-read was "
            f"{incoming.measured_at}"
        )
    return current.with_updates(values, unread), warnings


class CsvStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    @property
    def exists(self) -> bool:
        return self.path.exists()

    def read(self) -> list[Measurement]:
        try:
            info = self.path.stat()
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise StorageError(f"cannot read {self.path}: {exc}") from exc
        if stat.S_ISDIR(info.st_mode):
            raise StorageError(f"cannot read {self.path}: is a directory")
        if info.st_size == 0:
            return []
        try:
            payload = self.path.read_bytes()
            text = payload.decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise StorageError(f"cannot read {self.path}: {exc}") from exc
        try:
            return parse_csv(text)
        except StorageError as exc:
            raise StorageError(f"{self.path}: {exc.message}") from exc

    def write(self, rows: Sequence[Measurement]) -> None:
        try:
            text = format_csv(rows)
        except ValueError as exc:
            raise StorageError(f"cannot write {self.path}: {exc}") from exc
        atomic_write(
            self.path,
            text.encode("utf-8"),
            error_prefix="cannot write",
        )


def read_permissions_warning(path: Path) -> str | None:
    """Deprecated alias kept for the CSV API; delegate to ``paths``."""
    return permission_warning(Path(path))
