"""Pure send plan built from the merged CSV and the local ledger.

The planner performs no I/O.  It only classifies each CSV measurement and
decides which endpoint, if any, still needs a request (specification 7.1-7.4).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import AbstractSet, Mapping, Sequence

from .datetime_rules import format_utc_z
from .errors import StorageError
from .models import (
    ENDPOINT_STATUSES,
    FINAL_ENDPOINT_STATUSES,
    Action,
    EndpointState,
    Ledger,
    Measurement,
    Plan,
    PlannedMeasurement,
)

def _parse_instant(measurement: Measurement) -> datetime | None:
    try:
        return measurement.utc_instant
    except (TypeError, ValueError):
        return None


def _endpoint_action(
    endpoint: EndpointState | None,
    *,
    valid: bool,
) -> Action:
    if endpoint is not None and endpoint.status in FINAL_ENDPOINT_STATUSES:
        if endpoint.status in {"sent", "already_present"}:
            return Action("done")
        fallback = "rejected" if endpoint.status == "rejected" else "skipped"
        return Action("skip", endpoint.reason or fallback)
    if not valid:
        return Action("skip", "validation", persist_rejected=True)
    if endpoint is None:
        return Action("send")
    if endpoint.status == "failed":
        return Action("retry")
    if endpoint.status == "blocked":
        return Action("blocked")
    raise StorageError(f"invalid endpoint status {endpoint.status!r}")


def _count_row(plan: Plan, row: PlannedMeasurement) -> None:
    if row.hrv.kind == "invalid" or row.hr.kind == "invalid":
        plan.counts.invalid += 1
        return

    wants_send = row.hrv.wants_send or row.hr.wants_send
    has_entry = row.hrv_state is not None or row.hr_state is not None

    if not wants_send:
        if any(action.kind == "done" for action in (row.hrv, row.hr)):
            plan.counts.complete += 1
        else:
            plan.counts.skipped += 1
    elif not has_entry:
        plan.counts.new += 1
    else:
        plan.counts.partial += 1


def build_plan(
    measurements: Sequence[Measurement],
    ledger: Ledger,
    *,
    daily_instants: AbstractSet[datetime] | None = None,
    daily_local_dates: Mapping[datetime, str] | None = None,
) -> Plan:
    """Build the deterministic preview plan for ``measurements``."""
    plan = Plan()

    prepared: list[tuple[Measurement, datetime | None, str | None]] = []
    for row in measurements:
        instant = _parse_instant(row)
        prepared.append(
            (row, instant, format_utc_z(instant) if instant else None)
        )

    valid_prepared = sorted(
        (item for item in prepared if item[1] is not None),
        key=lambda item: item[1],
    )
    invalid_prepared = sorted(
        (item for item in prepared if item[1] is None),
        key=lambda item: item[0].measured_at,
    )

    seen_keys: set[str] = set()
    ordered_rows: list[tuple[Measurement, datetime, str]] = []
    for row, instant, key in valid_prepared:
        assert instant is not None and key is not None
        if key in seen_keys:
            continue
        seen_keys.add(key)
        ordered_rows.append((row, instant, key))

    ledger_measurements = ledger.measurements
    rows_by_key = {key: row for row, _instant, key in ordered_rows}
    valid_by_date: dict[str, list[tuple[Measurement, datetime, str]]] = {}
    for row, instant, key in ordered_rows:
        if row.core_complete:
            valid_by_date.setdefault(row.local_date, []).append((row, instant, key))

    daily_by_date: dict[str, set[str]] = {}
    for daily_instant in daily_instants or ():
        daily_key = format_utc_z(daily_instant)
        if daily_key in rows_by_key:
            daily_date = rows_by_key[daily_key].local_date
        elif daily_key in ledger_measurements:
            daily_date = ledger_measurements[daily_key].local_date
        elif daily_local_dates and daily_instant in daily_local_dates:
            daily_date = daily_local_dates[daily_instant]
        else:
            daily_date = daily_instant.date().isoformat()
        daily_by_date.setdefault(daily_date, set()).add(daily_key)

    non_skipped_by_date: dict[str, list[str]] = {}
    for key, measurement_state in ledger_measurements.items():
        hr_state = measurement_state.hr
        if hr_state is None:
            continue
        if hr_state.status not in ENDPOINT_STATUSES:
            raise StorageError(f"invalid endpoint status {hr_state.status!r}")
        if hr_state.status == "skipped":
            continue
        non_skipped_by_date.setdefault(measurement_state.local_date, []).append(key)

    selected_by_date: dict[str, str] = {}
    ambiguous_dates: set[str] = set()
    missing_by_date: dict[str, str] = {}
    dates = sorted(
        set(valid_by_date) | set(non_skipped_by_date) | set(daily_by_date)
    )
    for local_date in dates:
        non_skipped = sorted(non_skipped_by_date.get(local_date, []))
        if len(non_skipped) > 1:
            raise StorageError(
                f"multiple heart-rate selections for local date {local_date}"
            )

        if non_skipped:
            chosen_key = non_skipped[0]
        else:
            daily_keys = sorted(daily_by_date.get(local_date, set()))
            if daily_keys:
                daily_present = [
                    candidate
                    for candidate in valid_by_date.get(local_date, [])
                    if candidate[2] in daily_keys
                ]
                if len(daily_keys) > 1 and len(daily_present) == len(daily_keys):
                    signatures = {
                        _heart_rate_signature(candidate[0].heart_rate_bpm)
                        for candidate in daily_present
                    }
                    if len(signatures) > 1:
                        ambiguous_dates.add(local_date)
                        plan.problems.append(
                            "same_day_heart_rate: ambiguous heart rate for "
                            f"{local_date}"
                        )
                        continue
                chosen_key = daily_keys[0]
            else:
                fallback = valid_by_date.get(local_date, [])
                if not fallback:
                    continue
                chosen_key = fallback[0][2]

        chosen_state = ledger_measurements.get(chosen_key)
        chosen_hr = chosen_state.hr if chosen_state else None
        if chosen_hr is not None and chosen_hr.status == "skipped":
            raise StorageError(
                f"heart rate for {chosen_key} is skipped without a choice"
            )

        selected_by_date[local_date] = chosen_key
        plan.hr_choices[local_date] = chosen_key
        if chosen_key not in rows_by_key:
            missing_by_date[local_date] = chosen_key
            plan.problems.append(
                f"missing_selected_measurement: {local_date} ({chosen_key})"
            )

    planned_by_key: dict[str, PlannedMeasurement] = {}
    for row, _instant, key in ordered_rows:
        measurement_state = ledger_measurements.get(key)
        hrv_state = measurement_state.hrv if measurement_state else None
        hr_state = measurement_state.hr if measurement_state else None

        if not row.core_complete:
            hrv = Action("invalid", "core_fields_missing")
            hr = Action("invalid", "core_fields_missing")
            plan.problems.append(f"core_fields_missing: {row.measured_at}")
        else:
            hrv = _endpoint_action(hrv_state, valid=_valid_rmssd(row.rmssd_ms))
            chosen_key = selected_by_date.get(row.local_date)
            if row.local_date in ambiguous_dates or row.local_date in missing_by_date:
                hr = Action("skip", "same_day_heart_rate")
            elif chosen_key == key:
                hr = _endpoint_action(
                    hr_state, valid=_valid_heart_rate(row.heart_rate_bpm)
                )
            else:
                hr = Action("skip", "same_day_heart_rate")

        planned = PlannedMeasurement(
            measurement=row,
            hrv=hrv,
            hr=hr,
            hrv_state=hrv_state,
            hr_state=hr_state,
            hr_selected=(
                row.local_date not in ambiguous_dates
                and selected_by_date.get(row.local_date) == key
            ),
            hr_alternate=(
                row.local_date not in ambiguous_dates
                and selected_by_date.get(row.local_date) is not None
                and selected_by_date.get(row.local_date) != key
            ),
        )
        planned_by_key[key] = planned
        plan.rows.append(planned)
        _count_row(plan, planned)

    for local_date, chosen_key in selected_by_date.items():
        chosen_planned = planned_by_key.get(chosen_key)
        if chosen_planned is None or not chosen_planned.measurement.core_complete:
            continue
        marks: list[str] = []
        for row, _instant, key in ordered_rows:
            if row.local_date != local_date or key == chosen_key:
                continue
            if not row.core_complete:
                continue
            other_state = ledger_measurements.get(key)
            other_hr = other_state.hr if other_state else None
            if other_hr is not None and other_hr.status == "skipped":
                continue
            marks.append(key)
        if marks:
            plan.hr_skip_marks[local_date] = tuple(marks)

    for row, _instant, _key in invalid_prepared:
        planned = PlannedMeasurement(
            measurement=row,
            hrv=Action("invalid", "invalid_local_date"),
            hr=Action("invalid", "invalid_local_date"),
        )
        plan.problems.append(f"invalid_local_date: {row.measured_at}")
        plan.rows.append(planned)
        _count_row(plan, planned)

    return plan


def _decimal(value: str) -> Decimal | None:
    try:
        number = Decimal(value.strip())
    except (AttributeError, InvalidOperation):
        return None
    return number if number.is_finite() else None


def _valid_rmssd(value: str) -> bool:
    number = _decimal(value)
    return number is not None and number > 0


def _valid_heart_rate(value: str) -> bool:
    number = _decimal(value)
    if number is None or number != number.to_integral_value():
        return False
    return Decimal(20) <= number <= Decimal(160)


def _heart_rate_signature(value: str) -> str:
    number = _decimal(value)
    if number is None:
        return value.strip()
    if number == number.to_integral_value():
        return str(int(number))
    return format(number.normalize(), "f")
