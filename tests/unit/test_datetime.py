"""Unit tests for phone clock validation and History date resolution."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from kubios_runalyze.datetime_rules import (
    clock_consistency_error,
    desktop_skew_warning,
    detail_header,
    format_utc_z,
    hr_carrier,
    parse_phone_clock,
    resolve_history_row,
)
from kubios_runalyze.errors import DateTimeFormatError, InvalidMeasurement, PhoneError
from kubios_runalyze.models import PhoneClock
from kubios_runalyze.phone import PhoneClockRaw

ROME = ZoneInfo("Europe/Rome")
UTC = timezone.utc


def phone_clock(when: datetime, zone: str = "Europe/Rome") -> PhoneClock:
    return PhoneClock(local_now=when, zone=zone)


def test_parse_phone_clock_accepts_android_date_format() -> None:
    clock = parse_phone_clock(
        PhoneClockRaw(date_output="2026-12-01T06:55:00+0100", zone="Europe/Rome")
    )

    assert clock.zone == "Europe/Rome"
    assert clock.local_now == datetime(2026, 12, 1, 6, 55, tzinfo=ROME)


def test_parse_phone_clock_ignores_surrounding_whitespace() -> None:
    clock = parse_phone_clock(
        PhoneClockRaw(date_output=" 2026-12-01T06:55:00+0100\n", zone="Europe/Rome\n")
    )

    assert clock.local_now == datetime(2026, 12, 1, 6, 55, tzinfo=ROME)
    assert clock.zone == "Europe/Rome"


def test_parse_phone_clock_accepts_the_second_fold_of_an_ambiguous_time() -> None:
    clock = parse_phone_clock(
        PhoneClockRaw(date_output="2026-10-25T02:30:00+0100", zone="Europe/Rome")
    )

    assert clock.local_now.utcoffset() == timedelta(hours=1)
    assert clock.local_now.fold == 1


@pytest.mark.parametrize(
    ("date_output", "zone"),
    [
        ("2026-12-01T06:55:00+0100", ""),
        ("2026-12-01T06:55:00+0100", "Mars/Olympus"),
        ("2026-12-01T06:55:00+0200", "Europe/Rome"),
        ("2026-12-01 06:55:00+0100", "Europe/Rome"),
        ("2026-02-30T06:55:00+0100", "Europe/Rome"),
        ("2026-12-01T24:00:00+0100", "Europe/Rome"),
        ("not a date", "Europe/Rome"),
    ],
)
def test_parse_phone_clock_rejects_missing_zone_bad_zone_or_bad_offset(
    date_output: str, zone: str
) -> None:
    with pytest.raises(PhoneError):
        parse_phone_clock(PhoneClockRaw(date_output=date_output, zone=zone))


def test_clock_consistency_accepts_same_date_and_zone() -> None:
    before = phone_clock(datetime(2026, 12, 1, 6, 0, tzinfo=ROME))
    after = phone_clock(datetime(2026, 12, 1, 9, 30, tzinfo=ROME))

    assert clock_consistency_error(before, after) is None


def test_clock_consistency_detects_a_local_date_change() -> None:
    before = phone_clock(datetime(2026, 12, 1, 23, 59, tzinfo=ROME))
    after = phone_clock(datetime(2026, 12, 2, 0, 1, tzinfo=ROME))

    message = clock_consistency_error(before, after)

    assert message is not None
    assert "2026-12-01" in message
    assert "2026-12-02" in message


def test_clock_consistency_detects_a_zone_change() -> None:
    before = phone_clock(datetime(2026, 12, 1, 6, 0, tzinfo=ROME))
    after = phone_clock(
        datetime(2026, 12, 1, 6, 0, tzinfo=ZoneInfo("Europe/London")),
        zone="Europe/London",
    )

    message = clock_consistency_error(before, after)

    assert message is not None
    assert "Europe/Rome" in message
    assert "Europe/London" in message


def test_desktop_skew_is_silent_up_to_five_minutes() -> None:
    clock = phone_clock(datetime(2026, 12, 1, 6, 0, tzinfo=ROME))
    desktop_now = datetime(2026, 12, 1, 5, 5, tzinfo=UTC)

    assert desktop_skew_warning(clock, desktop_now) is None

    exactly_five = datetime(2026, 12, 1, 5, 0, tzinfo=UTC)
    assert desktop_skew_warning(clock, exactly_five) is None


@pytest.mark.parametrize("delta", [timedelta(minutes=5, seconds=1), -timedelta(minutes=6)])
def test_desktop_skew_warns_beyond_five_minutes(delta: timedelta) -> None:
    clock = phone_clock(datetime(2026, 12, 1, 6, 0, tzinfo=ROME))
    desktop_now = datetime(2026, 12, 1, 5, 0, tzinfo=UTC) + delta

    warning = desktop_skew_warning(clock, desktop_now)

    assert warning is not None
    assert "desktop" in warning.lower()
    assert "phone" in warning.lower()


def test_desktop_skew_compares_instants_not_wall_times() -> None:
    clock = phone_clock(datetime(2026, 12, 1, 6, 0, tzinfo=ROME))
    desktop_now = datetime(2026, 12, 1, 5, 0, tzinfo=UTC)

    assert desktop_skew_warning(clock, desktop_now) is None


@pytest.mark.parametrize(
    ("label", "header", "measured_at", "utc_iso"),
    [
        (
            "Today 06:55",
            "December 2026",
            "2026-12-01T06:55:00+01:00",
            "2026-12-01T05:55:00+00:00",
        ),
        (
            "Yesterday 07:21",
            "November 2026",
            "2026-11-30T07:21:00+01:00",
            "2026-11-30T06:21:00+00:00",
        ),
        (
            "Sun 29.11. 08:25",
            "November 2026",
            "2026-11-29T08:25:00+01:00",
            "2026-11-29T07:25:00+00:00",
        ),
        (
            "Sat 28.11. 07:24",
            "November 2026",
            "2026-11-28T07:24:00+01:00",
            "2026-11-28T06:24:00+00:00",
        ),
        (
            "Tue 1.12. 06:55",
            "December 2026",
            "2026-12-01T06:55:00+01:00",
            "2026-12-01T05:55:00+00:00",
        ),
    ],
)
def test_spec_table_is_resolved_to_local_and_utc_instants(
    label: str, header: str, measured_at: str, utc_iso: str
) -> None:
    clock = phone_clock(datetime(2026, 12, 1, 9, 0, tzinfo=ROME))

    moment = resolve_history_row(label, header, clock)

    assert moment.local == datetime.fromisoformat(measured_at)
    assert moment.local.fold == 0
    assert moment.measured_at == measured_at
    assert moment.utc == datetime.fromisoformat(utc_iso)
    assert moment.utc.tzinfo is not None
    assert moment.warnings == ()


def test_single_digit_day_with_a_two_digit_month_is_resolved() -> None:
    clock = phone_clock(datetime(2026, 12, 5, 15, 0, tzinfo=ROME))

    moment = resolve_history_row("Thu 3.12. 08:44", "December 2026", clock)

    assert moment.measured_at == "2026-12-03T08:44:00+01:00"
    assert moment.utc == datetime(2026, 12, 3, 7, 44, tzinfo=UTC)


def test_history_words_and_month_are_case_insensitive() -> None:
    clock = phone_clock(datetime(2026, 12, 1, 9, 0, tzinfo=ROME))

    moment = resolve_history_row("  today   06:55 ", "DECEMBER 2026", clock)

    assert moment.measured_at == "2026-12-01T06:55:00+01:00"


def test_today_before_midnight_maps_to_the_previous_utc_day() -> None:
    clock = phone_clock(datetime(2026, 12, 1, 6, 0, tzinfo=ROME))

    moment = resolve_history_row("Today 00:30", "December 2026", clock)

    assert moment.measured_at == "2026-12-01T00:30:00+01:00"
    assert moment.utc == datetime(2026, 11, 30, 23, 30, tzinfo=UTC)


def test_yesterday_crosses_the_month_boundary() -> None:
    clock = phone_clock(datetime(2026, 12, 1, 5, 0, tzinfo=ROME))

    moment = resolve_history_row("Yesterday 23:59", "November 2026", clock)

    assert moment.measured_at == "2026-11-30T23:59:00+01:00"


def test_yesterday_crosses_the_year_boundary() -> None:
    clock = phone_clock(datetime(2027, 1, 1, 8, 0, tzinfo=ROME))

    moment = resolve_history_row("Yesterday 07:21", "December 2026", clock)

    assert moment.measured_at == "2026-12-31T07:21:00+01:00"


def test_leap_day_is_accepted() -> None:
    clock = phone_clock(datetime(2028, 2, 29, 12, 0, tzinfo=ROME))

    moment = resolve_history_row("Tue 29.02. 06:00", "February 2028", clock)

    assert moment.measured_at == "2028-02-29T06:00:00+01:00"


def test_leap_day_in_a_non_leap_year_is_rejected() -> None:
    clock = phone_clock(datetime(2027, 3, 1, 12, 0, tzinfo=ROME))

    with pytest.raises(InvalidMeasurement):
        resolve_history_row("Mon 29.02. 06:00", "February 2027", clock)


def test_year_comes_from_the_group_header() -> None:
    clock = phone_clock(datetime(2027, 12, 1, 12, 0, tzinfo=ROME))

    moment = resolve_history_row("Mon 29.11. 08:25", "November 2027", clock)

    assert moment.measured_at == "2027-11-29T08:25:00+01:00"


def test_historical_measurement_uses_its_own_offset_not_the_dump_day() -> None:
    clock = phone_clock(datetime(2027, 1, 15, 12, 0, tzinfo=ROME))

    moment = resolve_history_row("Wed 15.07. 06:30", "July 2026", clock)

    assert moment.measured_at == "2026-07-15T06:30:00+02:00"
    assert moment.utc == datetime(2026, 7, 15, 4, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("label", "header"),
    [
        ("Today 06:55", "November 2026"),
        ("Yesterday 07:21", "December 2026"),
        ("Sun 29.11. 08:25", "December 2026"),
    ],
)
def test_group_header_incoherent_with_the_row_is_invalid(
    label: str, header: str
) -> None:
    clock = phone_clock(datetime(2026, 12, 1, 9, 0, tzinfo=ROME))

    with pytest.raises(InvalidMeasurement):
        resolve_history_row(label, header, clock)


def test_incoherent_weekday_is_invalid() -> None:
    clock = phone_clock(datetime(2026, 12, 1, 9, 0, tzinfo=ROME))

    with pytest.raises(InvalidMeasurement):
        resolve_history_row("Mon 29.11. 08:25", "November 2026", clock)


def test_impossible_calendar_date_is_invalid() -> None:
    clock = phone_clock(datetime(2026, 12, 1, 9, 0, tzinfo=ROME))

    with pytest.raises(InvalidMeasurement):
        resolve_history_row("Sun 31.11. 08:25", "November 2026", clock)


def test_measurement_more_than_one_minute_in_the_future_is_invalid() -> None:
    clock = phone_clock(datetime(2026, 12, 1, 6, 54, tzinfo=ROME))

    with pytest.raises(InvalidMeasurement):
        resolve_history_row("Today 06:56", "December 2026", clock)


def test_measurement_exactly_one_minute_in_the_future_is_accepted() -> None:
    clock = phone_clock(datetime(2026, 12, 1, 6, 54, tzinfo=ROME))

    moment = resolve_history_row("Today 06:55", "December 2026", clock)

    assert moment.measured_at == "2026-12-01T06:55:00+01:00"


@pytest.mark.parametrize(
    "label",
    [
        "Tomorrow 06:55",
        "Today 6:55",
        "Today 06:55:00",
        "Today",
        "29.11. 08:25",
        "Sunday 29.11. 08:25",
        "",
    ],
)
def test_unrecognised_label_is_a_format_error(label: str) -> None:
    clock = phone_clock(datetime(2026, 12, 1, 9, 0, tzinfo=ROME))

    with pytest.raises(DateTimeFormatError):
        resolve_history_row(label, "December 2026", clock)


@pytest.mark.parametrize(
    "header",
    ["", "Nov 2026", "November 26", "November 2026 extra", "13 2026"],
)
def test_unrecognised_header_is_a_format_error(header: str) -> None:
    clock = phone_clock(datetime(2026, 12, 1, 9, 0, tzinfo=ROME))

    with pytest.raises(DateTimeFormatError):
        resolve_history_row("Today 06:55", header, clock)


def test_clock_with_an_invalid_zone_is_a_phone_error() -> None:
    clock = PhoneClock(
        local_now=datetime(2026, 12, 1, 9, 0), zone="Mars/Olympus"
    )

    with pytest.raises(PhoneError):
        resolve_history_row("Today 06:55", "December 2026", clock)


@pytest.mark.parametrize(
    ("clock_year", "label", "header", "measured_at", "utc_iso"),
    [
        (
            2026,
            "Sun 25.10. 02:30",
            "October 2026",
            "2026-10-25T02:30:00+02:00",
            "2026-10-25T00:30:00+00:00",
        ),
        (
            2027,
            "Sun 31.10. 02:30",
            "October 2027",
            "2027-10-31T02:30:00+02:00",
            "2027-10-31T00:30:00+00:00",
        ),
    ],
)
def test_ambiguous_dst_hour_uses_fold_zero_and_warns(
    clock_year: int, label: str, header: str, measured_at: str, utc_iso: str
) -> None:
    clock = phone_clock(datetime(clock_year, 11, 1, 12, 0, tzinfo=ROME))

    moment = resolve_history_row(label, header, clock)

    assert moment.measured_at == measured_at
    assert moment.local.fold == 0
    assert moment.local.utcoffset() == timedelta(hours=2)
    assert moment.utc == datetime.fromisoformat(utc_iso)
    assert len(moment.warnings) == 1
    assert "ambiguous" in moment.warnings[0]
    assert "fold=0" in moment.warnings[0]


@pytest.mark.parametrize(
    ("year", "label", "header"),
    [
        (2026, "Sun 29.03. 02:30", "March 2026"),
        (2027, "Sun 28.03. 02:30", "March 2027"),
    ],
)
def test_non_existent_dst_hour_is_rejected(
    year: int, label: str, header: str
) -> None:
    clock = phone_clock(datetime(year, 4, 1, 12, 0, tzinfo=ROME))

    with pytest.raises(InvalidMeasurement):
        resolve_history_row(label, header, clock)


def test_hour_after_the_spring_transition_is_valid() -> None:
    clock = phone_clock(datetime(2026, 4, 1, 12, 0, tzinfo=ROME))

    moment = resolve_history_row("Sun 29.03. 03:00", "March 2026", clock)

    assert moment.measured_at == "2026-03-29T03:00:00+02:00"
    assert moment.warnings == ()


def test_hour_after_the_autumn_transition_is_not_ambiguous() -> None:
    clock = phone_clock(datetime(2026, 11, 1, 12, 0, tzinfo=ROME))

    moment = resolve_history_row("Sun 25.10. 03:00", "October 2026", clock)

    assert moment.measured_at == "2026-10-25T03:00:00+01:00"
    assert moment.warnings == ()


def test_format_utc_z_normalises_to_zulu_seconds() -> None:
    local = datetime(2026, 12, 1, 6, 55, tzinfo=ROME)

    assert format_utc_z(local) == "2026-12-01T05:55:00Z"


def test_format_utc_z_accepts_utc_and_drops_fractions() -> None:
    moment = datetime(2026, 12, 1, 5, 55, 0, 123456, tzinfo=UTC)

    assert format_utc_z(moment) == "2026-12-01T05:55:00Z"


def test_format_utc_z_rejects_a_naive_datetime() -> None:
    with pytest.raises(ValueError):
        format_utc_z(datetime(2026, 12, 1, 5, 55))


@pytest.mark.parametrize(
    ("measured_at", "carrier"),
    [
        ("2026-12-01T06:55:00+01:00", "2026-12-01T06:55:00Z"),
        ("2026-11-30T07:21:00+01:00", "2026-11-30T07:21:00Z"),
        ("2026-10-25T02:30:00+02:00", "2026-10-25T02:30:00Z"),
    ],
)
def test_hr_carrier_keeps_the_local_wall_time(
    measured_at: str, carrier: str
) -> None:
    assert hr_carrier(measured_at) == carrier


def test_hr_carrier_rejects_a_timestamp_without_offset() -> None:
    with pytest.raises(ValueError):
        hr_carrier("2026-12-01T06:55:00")


@pytest.mark.parametrize(
    ("label", "title"),
    [
        ("Today 06:55", "TODAY"),
        ("yesterday 07:21", "YESTERDAY"),
        ("Sun 29.11. 08:25", "Sun 29.11."),
        ("sat 28.11. 07:24", "Sat 28.11."),
        ("Sun 29.11.", "Sun 29.11."),
        ("Tue 1.12. 06:55", "Tue 1.12."),
        ("Tue 1.12.", "Tue 1.12."),
        ("Thu 3.12. 08:44", "Thu 3.12."),
    ],
)
def test_detail_header_matches_the_detail_screen_title(
    label: str, title: str
) -> None:
    assert detail_header(label) == title


def test_detail_header_rejects_an_unrecognised_label() -> None:
    with pytest.raises(DateTimeFormatError):
        detail_header("29 November 2026")
