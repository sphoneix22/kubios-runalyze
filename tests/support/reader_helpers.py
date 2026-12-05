"""Shared clock/no-sleep/reader helpers for the reader integration tests."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from kubios_runalyze.models import PhoneClock
from kubios_runalyze.phone import Phone
from kubios_runalyze.reader import KubiosReader

ROME = ZoneInfo("Europe/Rome")


def no_sleep(_seconds: float) -> None:
    return None


def clock_at(
    year: int = 2026,
    month: int = 12,
    day: int = 1,
    hour: int = 21,
    minute: int = 2,
    zone: str = "Europe/Rome",
) -> PhoneClock:
    return PhoneClock(
        local_now=datetime(year, month, day, hour, minute, tzinfo=ZoneInfo(zone)),
        zone=zone,
    )


def reader(phone: Phone, **kwargs) -> KubiosReader:
    return KubiosReader(phone, clock=clock_at(), sleep=no_sleep, **kwargs)
