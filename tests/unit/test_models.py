from datetime import datetime, timezone

import pytest

from kubios_runalyze.models import (
    CORE_COLUMNS,
    CSV_COLUMNS,
    Measurement,
    PhoneClock,
)


def make_values(**overrides: str) -> dict[str, str]:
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
    return values


def test_schema_has_23_columns_in_order() -> None:
    assert len(CSV_COLUMNS) == 23
    assert CSV_COLUMNS[0] == "measured_at"
    assert CSV_COLUMNS[-1] == "unread_fields"
    assert CORE_COLUMNS == (
        "measured_at",
        "readiness_percent",
        "heart_rate_bpm",
        "rmssd_ms",
    )


def test_measurement_round_trips_through_csv_row() -> None:
    measurement = Measurement(
        values=make_values(mood_text="Synthetic, mood text"),
        unread_fields=("pns_index", "mood_text"),
    )
    row = measurement.as_row()
    assert len(row) == 23
    assert row[-1] == "pns_index;mood_text"
    assert Measurement.from_row(row) == measurement


def test_measurement_derives_utc_key_and_local_date() -> None:
    measurement = Measurement(values=make_values())
    assert measurement.utc_instant == datetime(2026, 12, 1, 5, 55, tzinfo=timezone.utc)
    assert measurement.utc_key == "2026-12-01T05:55:00Z"
    assert measurement.local_date == "2026-12-01"
    assert measurement.core_complete


def test_measurement_rejects_bad_unread_order() -> None:
    with pytest.raises(ValueError):
        Measurement(
            values=make_values(),
            unread_fields=("mood_text", "pns_index"),
        )


def test_measurement_rejects_non_optional_unread_field() -> None:
    with pytest.raises(ValueError):
        Measurement(values=make_values(), unread_fields=("measured_at",))


def test_measurement_rejects_fractional_timestamp() -> None:
    measurement = Measurement(
        values=make_values(measured_at="2026-12-01T06:55:00.500+01:00")
    )
    with pytest.raises(ValueError):
        _ = measurement.utc_instant


def test_phone_clock_exposes_local_date() -> None:
    from zoneinfo import ZoneInfo

    clock = PhoneClock(
        local_now=datetime(2026, 12, 1, 6, 55, tzinfo=ZoneInfo("Europe/Rome")),
        zone="Europe/Rome",
    )
    assert clock.local_date.isoformat() == "2026-12-01"
