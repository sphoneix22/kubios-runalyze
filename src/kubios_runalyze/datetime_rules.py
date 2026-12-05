"""Phone clock, timezone and History timestamp rules.

This module is the only place that knows how History labels (``Today``,
``Yesterday`` and English weekdays/months) map to absolute instants.  It never
touches the desktop clock for conversions and never relies on the process
timezone: every calculation uses the IANA zone read from the phone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import DateTimeFormatError, InvalidMeasurement, PhoneError
from .models import PhoneClock
from .phone import PhoneClockRaw

UTC = timezone.utc
_FIVE_MINUTES = timedelta(minutes=5)
_ONE_MINUTE = timedelta(minutes=1)

_CLOCK_RE = re.compile(
    r"(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})"
    r"T(?P<hour>\d{2}):(?P<minute>\d{2}):(?P<second>\d{2})"
    r"(?P<sign>[+-])(?P<offset_hour>\d{2})(?P<offset_minute>\d{2})"
)
_TIME = r"(?P<hour>\d{2}):(?P<minute>\d{2})"
_RELATIVE_RE = re.compile(r"(?P<word>today|yesterday)\s+" + _TIME, re.IGNORECASE)
_DATED_RE = re.compile(
    r"(?P<weekday>[A-Za-z]{3})\s+(?P<day>\d{1,2})\.(?P<month>\d{1,2})\.\s+"
    + _TIME,
    re.IGNORECASE,
)
_DATED_TITLE_RE = re.compile(
    r"(?P<weekday>[A-Za-z]{3})\s+(?P<day>\d{1,2})\.(?P<month>\d{1,2})\.",
    re.IGNORECASE,
)
_HEADER_RE = re.compile(r"(?P<month>[A-Za-z]+)\s+(?P<year>\d{4})")

_MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}
_WEEKDAYS = {
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}

_WEEKDAY_TITLES = {
    "mon": "Mon",
    "tue": "Tue",
    "wed": "Wed",
    "thu": "Thu",
    "fri": "Fri",
    "sat": "Sat",
    "sun": "Sun",
}


@dataclass(frozen=True)
class ResolvedMoment:
    """A History row resolved against the validated phone clock."""

    local: datetime
    measured_at: str
    utc: datetime
    warnings: tuple[str, ...]


def _normalise(text: str) -> str:
    return " ".join(text.split())


def _load_zone(name: str) -> ZoneInfo:
    zone_name = name.strip()
    if not zone_name:
        raise PhoneError(
            "phone timezone is empty (persist.sys.timezone); "
            "set an IANA zone on the phone and retry"
        )
    try:
        return ZoneInfo(zone_name)
    except (ValueError, ZoneInfoNotFoundError, OSError):
        raise PhoneError(
            f"phone timezone {zone_name!r} is not a valid IANA zone; "
            "check the phone timezone and its tzdata"
        ) from None


def parse_phone_clock(raw: PhoneClockRaw) -> PhoneClock:
    """Validate ``date +%Y-%m-%dT%H:%M:%S%z`` and the phone IANA zone."""
    zone = _load_zone(raw.zone)
    match = _CLOCK_RE.fullmatch(raw.date_output.strip())
    if match is None:
        raise PhoneError(
            f"unrecognised phone clock output {raw.date_output.strip()!r}; "
            "expected YYYY-MM-DDTHH:MM:SS+hhmm"
        )

    offset_minutes = int(match["offset_minute"])
    if offset_minutes > 59:
        raise PhoneError(
            f"unrecognised phone clock offset in {raw.date_output.strip()!r}"
        )
    offset = timedelta(
        hours=int(match["offset_hour"]), minutes=offset_minutes
    )
    if match["sign"] == "-":
        offset = -offset

    try:
        naive = datetime(
            int(match["year"]),
            int(match["month"]),
            int(match["day"]),
            int(match["hour"]),
            int(match["minute"]),
            int(match["second"]),
        )
    except ValueError as exc:
        raise PhoneError(
            f"phone clock date is invalid: {raw.date_output.strip()!r} ({exc})"
        ) from None

    local = naive.replace(tzinfo=zone)
    if local.utcoffset() != offset:
        # An ambiguous wall time during a DST fall-back can be reported with
        # either fold; accept the one matching ``date +%z``.
        second_fold = local.replace(fold=1)
        if second_fold.utcoffset() != offset:
            raise PhoneError(
                f"phone clock offset {match['sign']}{match['offset_hour']}:"
                f"{match['offset_minute']} does not match zone {zone.key!r} "
                f"at {naive.isoformat()}; check the phone timezone"
            )
        local = second_fold

    return PhoneClock(local_now=local, zone=zone.key)


def clock_consistency_error(before: PhoneClock, after: PhoneClock) -> str | None:
    """Return an error when the local date or zone changed during the scan."""
    if before.zone != after.zone:
        return (
            "phone timezone changed during the scan "
            f"({before.zone!r} -> {after.zone!r}); retry the run"
        )
    if before.local_now.date() != after.local_now.date():
        return (
            "phone local date changed during the scan "
            f"({before.local_now.date().isoformat()} -> "
            f"{after.local_now.date().isoformat()}); retry the run"
        )
    return None


def desktop_skew_warning(clock: PhoneClock, desktop_now: datetime) -> str | None:
    """Warn when desktop and phone UTC clocks differ by more than five minutes."""
    if desktop_now.tzinfo is None or desktop_now.utcoffset() is None:
        desktop = desktop_now.replace(tzinfo=UTC)
    else:
        desktop = desktop_now
    phone_utc = clock.local_now.astimezone(UTC)
    desktop_utc = desktop.astimezone(UTC)
    skew = abs(phone_utc - desktop_utc)
    if skew <= _FIVE_MINUTES:
        return None
    return (
        f"desktop clock differs from phone clock by {skew} "
        f"(phone {phone_utc.isoformat(timespec='seconds')}, "
        f"desktop {desktop_utc.isoformat(timespec='seconds')}); "
        "using the phone clock"
    )


def _parse_header(header: str) -> tuple[int, int]:
    text = _normalise(header)
    match = _HEADER_RE.fullmatch(text)
    if match is None:
        raise DateTimeFormatError(
            f"unrecognised History group header {header!r}; "
            "expected an English month and a four-digit year"
        )
    month = _MONTHS.get(match["month"].lower())
    if month is None:
        raise DateTimeFormatError(
            f"unrecognised History group header {header!r}; "
            "expected an English month and a four-digit year"
        )
    return int(match["year"]), month


def _parse_clock_time(match: re.Match[str]) -> tuple[int, int]:
    hour = int(match["hour"])
    minute = int(match["minute"])
    if hour > 23 or minute > 59:
        raise InvalidMeasurement(
            f"invalid History time {match['hour']}:{match['minute']}"
        )
    return hour, minute


def resolve_history_row(
    label: str, group_header: str, clock: PhoneClock
) -> ResolvedMoment:
    """Resolve a History row to a local and UTC instant.

    Unrecognised labels or headers raise :class:`DateTimeFormatError` (fatal).
    Incoherent headers/weekdays, future rows and non-existent DST hours raise
    :class:`InvalidMeasurement` (the row is skipped, not the run).
    """
    zone = _load_zone(clock.zone)
    header_year, header_month = _parse_header(group_header)
    text = _normalise(label)

    relative = _RELATIVE_RE.fullmatch(text)
    if relative is not None:
        hour, minute = _parse_clock_time(relative)
        if relative["word"].lower() == "today":
            local_date = clock.local_now.date()
        else:
            local_date = clock.local_now.date() - timedelta(days=1)
        if (local_date.year, local_date.month) != (header_year, header_month):
            raise InvalidMeasurement(
                f"History header {group_header!r} does not match "
                f"{label!r} ({local_date.isoformat()})"
            )
        local_time = datetime(
            local_date.year, local_date.month, local_date.day, hour, minute
        )
    else:
        dated = _DATED_RE.fullmatch(text)
        if dated is None:
            raise DateTimeFormatError(
                f"unrecognised History label {label!r}; expected "
                "'Today HH:MM', 'Yesterday HH:MM' or 'DDD DD.MM. HH:MM'"
            )
        weekday = _WEEKDAYS.get(dated["weekday"].lower())
        if weekday is None:
            raise DateTimeFormatError(
                f"unrecognised History weekday in label {label!r}"
            )
        hour, minute = _parse_clock_time(dated)
        month = int(dated["month"])
        day = int(dated["day"])
        if month != header_month:
            raise InvalidMeasurement(
                f"History header {group_header!r} does not match month "
                f"{month:02d} in label {label!r}"
            )
        try:
            local_date = datetime(header_year, month, day).date()
        except ValueError as exc:
            raise InvalidMeasurement(
                f"invalid History date in label {label!r}: {exc}"
            ) from None
        if local_date.weekday() != weekday:
            raise InvalidMeasurement(
                f"History weekday in {label!r} does not match "
                f"{local_date.isoformat()}"
            )
        local_time = datetime(
            local_date.year, local_date.month, local_date.day, hour, minute
        )

    phone_wall_time = clock.local_now.replace(tzinfo=None)
    if local_time > phone_wall_time + _ONE_MINUTE:
        raise InvalidMeasurement(
            f"History row {label!r} is more than one minute in the future "
            f"relative to the phone clock ({phone_wall_time.isoformat()})"
        )

    local = local_time.replace(tzinfo=zone)
    utc = local.astimezone(UTC)
    if utc.astimezone(zone).replace(tzinfo=None) != local_time:
        raise InvalidMeasurement(
            f"History row {label!r} falls in a non-existent local hour "
            f"in {zone.key} (DST start)"
        )

    warnings: tuple[str, ...] = ()
    if local.utcoffset() != local.replace(fold=1).utcoffset():
        warnings = (
            "ambiguous local time "
            f"{local.isoformat(timespec='seconds')} in {zone.key} "
            "(DST fall-back); using fold=0",
        )

    return ResolvedMoment(
        local=local,
        measured_at=local.isoformat(timespec="seconds"),
        utc=utc,
        warnings=warnings,
    )


def detail_header(label: str) -> str:
    """Return the title expected on the detail screen for a History label."""
    text = _normalise(label)
    relative = _RELATIVE_RE.fullmatch(text)
    if relative is not None:
        return relative["word"].upper()

    dated = _DATED_RE.fullmatch(text) or _DATED_TITLE_RE.fullmatch(text)
    if dated is None:
        raise DateTimeFormatError(
            f"unrecognised History label {label!r}; cannot derive a detail header"
        )
    weekday_key = dated["weekday"].lower()
    weekday = _WEEKDAY_TITLES.get(weekday_key)
    month = int(dated["month"])
    day = int(dated["day"])
    if weekday is None or not 1 <= month <= 12 or not 1 <= day <= 31:
        raise DateTimeFormatError(
            f"unrecognised History label {label!r}; cannot derive a detail header"
        )
    # The app prints the day and month without a leading zero (``Tue 1.12.``).
    # Preserve the label's numeric text so the expected detail title matches it.
    return f"{weekday} {dated['day']}.{dated['month']}."


def format_utc_z(moment: datetime) -> str:
    """Format an aware datetime as an RFC 3339 UTC instant with ``Z``."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("format_utc_z requires a timezone-aware datetime")
    return moment.astimezone(UTC).replace(microsecond=0).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def hr_carrier(measured_at: str) -> str:
    """Turn a local RFC 3339 ``measured_at`` into the HR ``date_time`` carrier.

    The carrier keeps the local wall time and only swaps the offset for ``Z``;
    it is not an absolute instant and must not be used for deduplication.
    """
    moment = datetime.fromisoformat(measured_at)
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(
            f"measured_at must carry an offset to build the HR carrier: {measured_at!r}"
        )
    return moment.replace(tzinfo=None).isoformat(timespec="seconds") + "Z"
