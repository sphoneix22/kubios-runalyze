"""Pure decoders for Kubios History rows and detail fields.

The reader owns navigation and dumps; this module only maps already-extracted
text to domain records.  Keeping the decoders pure makes the field rules
testable without a phone or XML fixture.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Mapping

from .datetime_rules import ResolvedMoment
from .models import UNREADABLE_COLUMNS, VALUE_COLUMNS, Measurement

_NUMBER = re.compile(r"^-?\d+(?:\.\d+)?$")
_HR_RE = re.compile(r"^(\d+)\s*bpm$")
_RMSSD_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*ms$")
_MS_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*ms$")
_PERCENT_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*%$")
_POWER_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*ms\u00b2$")
_RESP_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*breaths/min$")

_OPTIONAL_PATTERNS = {
    "pns_index": _NUMBER,
    "sns_index": _NUMBER,
    "physiological_age_years": _NUMBER,
    "mean_rr_ms": _MS_RE,
    "sdnn_ms": _MS_RE,
    "sd1_ms": _MS_RE,
    "sd2_ms": _MS_RE,
    "stress_index": _NUMBER,
    "respiratory_rate_breaths_per_min": _RESP_RE,
    "lf_power_ms2": _POWER_RE,
    "hf_power_ms2": _POWER_RE,
    "lf_power_nu_percent": _PERCENT_RE,
    "hf_power_nu_percent": _PERCENT_RE,
    "lf_hf_ratio": _NUMBER,
}


@dataclass(frozen=True)
class HistoryEntry:
    """One History row after its label has been resolved to an instant."""

    label: str
    header: str
    category: str
    percent: int
    moment: ResolvedMoment
    content_desc: str

    @property
    def instant(self) -> datetime:
        return self.moment.utc

    @property
    def measured_at(self) -> str:
        return self.moment.measured_at

    @property
    def display(self) -> str:
        return f"{self.label} ({self.header})"


@dataclass(frozen=True)
class DetailMapping:
    """Result of mapping one detail dump to CSV values."""

    values: dict[str, str]
    unread_fields: tuple[str, ...]
    unreadable_fields: tuple[str, ...]
    core_missing: bool = False


def optional_status(
    fields: Mapping[str, str], column: str
) -> tuple[bool, str, bool]:
    """Return ``(known, value, unreadable)`` for one optional column."""
    if column == "mood_text":
        if column not in fields:
            return False, "", False
        return True, fields[column].strip(), False
    if column == "chronological_age_years":
        if column not in fields:
            return False, "", False
        raw = fields[column].strip()
        if raw in {"", "-"} or "set your chronol" in raw.casefold():
            return True, "", False
        if _NUMBER.fullmatch(raw):
            return True, raw, False
        return False, "", True

    raw = fields.get(column)
    if raw is None:
        return False, "", False
    text = raw.strip()
    if not text:
        return False, "", True

    if column == "measurement_quality":
        return True, text, False
    pattern = _OPTIONAL_PATTERNS.get(column)
    if pattern is None:
        return False, "", True
    match = pattern.fullmatch(text)
    if match is None:
        return False, "", True
    value = match.group(1) if match.groups() else match.group(0)
    return True, value, False


def map_detail_fields(
    *,
    measured_at: str,
    readiness_percent: str,
    readiness_category: str,
    fields: Mapping[str, str],
    existing: Measurement | None,
) -> DetailMapping:
    """Map extracted detail text to a measurement, filling only unread cells."""
    hr_match = _HR_RE.fullmatch(fields.get("heart_rate_bpm", "").strip())
    rmssd_match = _RMSSD_RE.fullmatch(fields.get("rmssd_ms", "").strip())
    hr = hr_match.group(1) if hr_match else ""
    rmssd = rmssd_match.group(1) if rmssd_match else ""

    needs_core = existing is None or not existing.core_complete
    if needs_core and (not hr or not rmssd):
        return DetailMapping(
            values={},
            unread_fields=(),
            unreadable_fields=(),
            core_missing=True,
        )

    status = {
        column: optional_status(fields, column)
        for column in UNREADABLE_COLUMNS
    }

    if existing is not None:
        values = dict(existing.values)
        remaining: list[str] = []
        for column in existing.unread_fields:
            known, value, _unreadable = status.get(column, (False, "", False))
            if known:
                values[column] = value
            else:
                remaining.append(column)
        unread_fields = tuple(
            column for column in UNREADABLE_COLUMNS if column in remaining
        )
        return DetailMapping(
            values=values,
            unread_fields=unread_fields,
            unreadable_fields=(),
        )

    values = {column: "" for column in VALUE_COLUMNS}
    values["measured_at"] = measured_at
    values["readiness_percent"] = readiness_percent
    values["readiness_category"] = readiness_category
    values["heart_rate_bpm"] = hr
    values["rmssd_ms"] = rmssd
    unread: list[str] = []
    unreadable: list[str] = []
    for column in UNREADABLE_COLUMNS:
        known, value, is_unreadable = status[column]
        if known:
            values[column] = value
        else:
            unread.append(column)
            if is_unreadable:
                unreadable.append(column)
    return DetailMapping(
        values=values,
        unread_fields=tuple(unread),
        unreadable_fields=tuple(unreadable),
    )
