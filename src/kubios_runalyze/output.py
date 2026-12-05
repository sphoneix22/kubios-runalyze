"""Human-readable preview and summary rendering (specification 7.4 and 9.4).

Only the preview exposes measurement values.  Logs and summaries stay free of
RMSSD and heart-rate values so the default CLI output does not copy health data
outside the CSV and the explicit preview.
"""

from __future__ import annotations

from typing import Sequence

from .datetime_rules import hr_carrier
from .models import Action, EndpointState, Plan, PlannedMeasurement

PREVIEW_WARNING = (
    "Runalyze Free cannot be read: this preview reflects only the local CSV "
    "and state. If the same HRV instant already exists, Runalyze returns 422 "
    "Duplicate and keeps the existing value. For resting heart rate, Runalyze "
    "only treats the same date and time as a duplicate; a different time on "
    "the same date creates a second entry. The local state is the only guard: "
    "back it up, and after a state loss check the Runalyze UI before sending. "
    "To replace an existing Runalyze value with the Kubios one, delete it "
    "manually in the Runalyze web UI."
)

SEND_NOTICE = (
    "Sending is one-way: existing Runalyze values are never overwritten. HRV "
    "duplicates are reported as already present; a resting heart rate with the "
    "same date but a different time creates a second entry. Back up the local "
    "state and check the Runalyze UI after a state loss."
)

_COLUMNS = (
    "measured_at",
    "hrv_utc",
    "hr_carrier",
    "rmssd",
    "hr",
    "hrv_state",
    "hr_state",
    "hrv_action",
    "hr_action",
)


def _safe_utc(measurement) -> str:
    try:
        return measurement.utc_key
    except (TypeError, ValueError):
        return "invalid"


def _safe_carrier(measurement) -> str:
    try:
        return hr_carrier(measurement.measured_at)
    except (TypeError, ValueError):
        return "invalid"


def state_label(state: EndpointState | None) -> str:
    """Render one endpoint state for the preview and the summary."""
    if state is None:
        return "pending"
    if state.reason:
        return f"{state.status}:{state.reason}"
    return state.status


def _action_label(action: Action) -> str:
    return action.label


def _row_values(row: PlannedMeasurement) -> tuple[str, ...]:
    measurement = row.measurement
    return (
        measurement.measured_at or "invalid",
        _safe_utc(measurement),
        _safe_carrier(measurement),
        measurement.rmssd_ms or "-",
        measurement.heart_rate_bpm or "-",
        state_label(row.hrv_state),
        state_label(row.hr_state),
        _action_label(row.hrv),
        _action_label(row.hr),
    )


def _table(rows: Sequence[tuple[str, ...]]) -> list[str]:
    header = list(_COLUMNS)
    widths = [
        max([len(header[index])] + [len(row[index]) for row in rows])
        for index in range(len(_COLUMNS))
    ]
    lines = [
        "  ".join(
            header[index].ljust(widths[index])
            for index in range(len(_COLUMNS))
        ).rstrip()
    ]
    for row in rows:
        lines.append(
            "  ".join(
                row[index].ljust(widths[index])
                for index in range(len(_COLUMNS))
            ).rstrip()
        )
    return lines


def _counts_line(plan: Plan) -> str:
    counts = plan.counts
    return (
        f"new={counts.new} partial={counts.partial} complete={counts.complete} "
        f"skipped={counts.skipped} invalid={counts.invalid}"
    )


def render_preview(plan: Plan) -> str:
    """Render the complete preview table, counts and the fixed warning."""

    lines = ["Preview (local CSV and state only; no request is sent)", ""]
    lines.extend(_table([_row_values(row) for row in plan.rows]))
    lines.append("")
    lines.append("Counts: " + _counts_line(plan))
    if plan.warnings:
        lines.append("Warnings:")
        lines.extend(f"  - {warning}" for warning in plan.warnings)
    if plan.problems:
        lines.append("Problems:")
        lines.extend(f"  - {problem}" for problem in plan.problems)
    lines.append("")
    lines.append(PREVIEW_WARNING)
    return "\n".join(lines)


def render_summary(
    plan: Plan,
    problems: Sequence[str] = (),
    warnings: Sequence[str] = (),
    outcomes: Sequence[str] = (),
    exit_code: int = 0,
) -> str:
    """Render the final run summary, including every problem and outcome."""

    lines = ["Summary", "  Counts: " + _counts_line(plan)]
    if outcomes:
        lines.append("  Outcomes:")
        lines.extend(f"    - {outcome}" for outcome in outcomes)
    if warnings:
        lines.append("Warnings:")
        lines.extend(f"  - {warning}" for warning in warnings)
    if problems:
        lines.append("Problems:")
        lines.extend(f"  - {problem}" for problem in problems)
    lines.append(f"Exit code: {exit_code}")
    return "\n".join(lines)
