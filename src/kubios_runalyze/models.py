"""Domain models shared by all services.

The CSV column order is normative (specification section 6.2).  A
:class:`Measurement` always carries the 22 value columns; ``unread_fields`` is
the 23rd CSV column and is kept separately so merge logic can reason about it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Mapping, Sequence

CSV_COLUMNS: tuple[str, ...] = (
    "measured_at",
    "readiness_percent",
    "readiness_category",
    "heart_rate_bpm",
    "rmssd_ms",
    "pns_index",
    "sns_index",
    "physiological_age_years",
    "chronological_age_years",
    "mean_rr_ms",
    "sdnn_ms",
    "sd1_ms",
    "sd2_ms",
    "stress_index",
    "respiratory_rate_breaths_per_min",
    "lf_power_ms2",
    "hf_power_ms2",
    "lf_power_nu_percent",
    "hf_power_nu_percent",
    "lf_hf_ratio",
    "measurement_quality",
    "mood_text",
    "unread_fields",
)

VALUE_COLUMNS: tuple[str, ...] = CSV_COLUMNS[:-1]

CORE_COLUMNS: tuple[str, ...] = (
    "measured_at",
    "readiness_percent",
    "heart_rate_bpm",
    "rmssd_ms",
)

# Optional columns 6-22: the only names allowed in unread_fields.
UNREADABLE_COLUMNS: tuple[str, ...] = CSV_COLUMNS[5:22]

ENDPOINT_STATUSES: frozenset[str] = frozenset(
    {"sent", "already_present", "rejected", "failed", "blocked", "skipped"}
)
FINAL_ENDPOINT_STATUSES: frozenset[str] = frozenset(
    {"sent", "already_present", "rejected", "skipped"}
)
TRANSPORTS: frozenset[str] = frozenset({"usb", "tcp"})

ACTION_KINDS: frozenset[str] = frozenset(
    {"send", "retry", "done", "skip", "blocked", "invalid"}
)


@dataclass(frozen=True)
class Measurement:
    """One Readiness measurement.

    ``values`` contains exactly the 22 value columns; missing values are empty
    strings, never ``None``.  ``unread_fields`` is ordered by CSV schema.
    """

    values: Mapping[str, str]
    unread_fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        missing = [name for name in VALUE_COLUMNS if name not in self.values]
        extra = [name for name in self.values if name not in VALUE_COLUMNS]
        if missing or extra:
            raise ValueError(
                f"measurement values must contain exactly the 22 value columns "
                f"(missing={missing}, extra={extra})"
            )
        object.__setattr__(
            self, "values", {name: str(self.values[name]) for name in VALUE_COLUMNS}
        )
        seen: list[str] = []
        for name in self.unread_fields:
            if name not in UNREADABLE_COLUMNS:
                raise ValueError(f"{name!r} is not an unreadable optional column")
            if name in seen:
                raise ValueError(f"duplicate unread field {name!r}")
            seen.append(name)
        ordered = [name for name in UNREADABLE_COLUMNS if name in seen]
        if seen != ordered:
            raise ValueError("unread_fields must follow the CSV schema order")
        object.__setattr__(self, "unread_fields", tuple(seen))

    # -- common views -----------------------------------------------------
    def get(self, column: str) -> str:
        return self.values.get(column, "")

    @property
    def measured_at(self) -> str:
        return self.values["measured_at"]

    @property
    def readiness_percent(self) -> str:
        return self.values["readiness_percent"]

    @property
    def readiness_category(self) -> str:
        return self.values["readiness_category"]

    @property
    def heart_rate_bpm(self) -> str:
        return self.values["heart_rate_bpm"]

    @property
    def rmssd_ms(self) -> str:
        return self.values["rmssd_ms"]

    @property
    def utc_instant(self) -> datetime:
        """Absolute instant in UTC, derived from the local RFC 3339 timestamp."""
        moment = datetime.fromisoformat(self.measured_at)
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise ValueError(f"measured_at must carry an offset: {self.measured_at!r}")
        if moment.microsecond:
            raise ValueError(f"measured_at must not have fractions: {self.measured_at!r}")
        return moment.astimezone(timezone.utc)

    @property
    def utc_key(self) -> str:
        """Ledger key: UTC, RFC 3339 Zulu, whole seconds."""
        return self.utc_instant.strftime("%Y-%m-%dT%H:%M:%SZ")

    @property
    def local_date(self) -> str:
        """Local calendar date encoded in ``measured_at``."""
        return self.measured_at[:10]

    @property
    def core_complete(self) -> bool:
        return all(self.get(name) != "" for name in CORE_COLUMNS)

    # -- conversions ------------------------------------------------------
    def as_row(self) -> list[str]:
        return [self.values[name] for name in VALUE_COLUMNS] + [
            ";".join(self.unread_fields)
        ]

    @classmethod
    def from_row(cls, row: Sequence[str]) -> "Measurement":
        if len(row) != len(CSV_COLUMNS):
            raise ValueError(
                f"expected {len(CSV_COLUMNS)} columns, got {len(row)}"
            )
        values = dict(zip(VALUE_COLUMNS, row[:-1], strict=True))
        unread = tuple(part for part in row[-1].split(";") if part)
        return cls(values=values, unread_fields=unread)

    def with_updates(
        self,
        values: Mapping[str, str],
        unread_fields: Sequence[str] | None = None,
    ) -> "Measurement":
        merged = dict(self.values)
        merged.update(values)
        unread = self.unread_fields if unread_fields is None else tuple(unread_fields)
        return Measurement(values=merged, unread_fields=unread)


@dataclass(frozen=True)
class PhoneClock:
    """Validated phone clock and IANA zone at the time of a dump."""

    local_now: datetime
    zone: str

    @property
    def local_date(self):
        return self.local_now.date()


@dataclass(frozen=True)
class DeviceInfo:
    """A resolved ADB device."""

    serial: str
    transport: str
    model: str = ""

    def __post_init__(self) -> None:
        if self.transport not in TRANSPORTS:
            raise ValueError(f"invalid transport {self.transport!r}")


@dataclass
class EndpointState:
    """Ledger entry for one endpoint and one measurement."""

    status: str
    attempts: int
    last_attempt_at: str | None = None
    http_status: int | None = None
    reason: str | None = None


@dataclass
class MeasurementState:
    local_date: str
    hrv: EndpointState | None = None
    hr: EndpointState | None = None


@dataclass
class DeviceRef:
    serial: str
    transport: str
    last_seen_at: str

    def __post_init__(self) -> None:
        if self.transport not in TRANSPORTS:
            raise ValueError(f"invalid transport {self.transport!r}")


@dataclass
class Ledger:
    schema_version: int = 1
    updated_at: str = ""
    last_device: DeviceRef | None = None
    measurements: dict[str, MeasurementState] = field(default_factory=dict)


@dataclass(frozen=True)
class ReadResult:
    """What a History scan produced for the current run."""

    measurements: list[Measurement] = field(default_factory=list)
    daily_instants: set[datetime] = field(default_factory=set)
    # UTC instant -> local date, for daily rows that may not reach the CSV.
    daily_local_dates: dict[datetime, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Action:
    """Planned action for one endpoint of one measurement."""

    kind: str
    reason: str | None = None
    persist_rejected: bool = False

    def __post_init__(self) -> None:
        if self.kind not in ACTION_KINDS:
            raise ValueError(f"invalid action kind {self.kind!r}")

    @property
    def label(self) -> str:
        if self.kind == "skip":
            return f"skip:{self.reason}" if self.reason else "skip"
        return self.kind

    @property
    def wants_send(self) -> bool:
        return self.kind in {"send", "retry", "blocked"}


@dataclass
class PlannedMeasurement:
    measurement: Measurement
    hrv: Action
    hr: Action
    hrv_state: EndpointState | None = None
    hr_state: EndpointState | None = None
    hr_selected: bool = False
    hr_alternate: bool = False


@dataclass
class PlanCounts:
    new: int = 0
    partial: int = 0
    complete: int = 0
    skipped: int = 0
    invalid: int = 0


@dataclass
class Plan:
    rows: list[PlannedMeasurement] = field(default_factory=list)
    counts: PlanCounts = field(default_factory=PlanCounts)
    warnings: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    # local date -> UTC key of the HR measurement selected for that date.
    hr_choices: dict[str, str] = field(default_factory=dict)
    # local date -> UTC keys of other measurements in the same date; they are
    # marked skipped only once the chosen HR reaches a final state.
    hr_skip_marks: dict[str, tuple[str, ...]] = field(default_factory=dict)
