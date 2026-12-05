"""Unit tests for the pure send planner (specification 7.1-7.4)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from kubios_runalyze.errors import StorageError
from kubios_runalyze.models import (
    CSV_COLUMNS,
    EndpointState,
    Ledger,
    Measurement,
    MeasurementState,
)
from kubios_runalyze.planner import build_plan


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


def measurement(**overrides: str) -> Measurement:
    return Measurement(values=make_values(**overrides))


def at(text: str) -> datetime:
    """Parse a test instant and normalise it to UTC."""
    return datetime.fromisoformat(text).astimezone(timezone.utc)


def endpoint(
    status: str,
    *,
    attempts: int = 1,
    reason: str | None = None,
) -> EndpointState:
    return EndpointState(status=status, attempts=attempts, reason=reason)


def state(
    local_date: str,
    *,
    hrv: EndpointState | None = None,
    hr: EndpointState | None = None,
) -> MeasurementState:
    return MeasurementState(local_date=local_date, hrv=hrv, hr=hr)


def ledger(**entries: MeasurementState) -> Ledger:
    return Ledger(measurements=dict(entries))


# -- ordering, deduplication and HRV state mapping -------------------------


def test_rows_are_sorted_by_instant_and_deduplicated() -> None:
    later = measurement(measured_at="2026-12-01T07:10:00+01:00", rmssd_ms="50")
    earlier = measurement(measured_at="2026-12-01T06:55:00+01:00", rmssd_ms="44")
    duplicate = measurement(measured_at="2026-12-01T06:55:00+01:00", rmssd_ms="99")

    plan = build_plan([later, earlier, duplicate], Ledger())

    assert [row.measurement.utc_key for row in plan.rows] == [
        earlier.utc_key,
        later.utc_key,
    ]
    assert plan.rows[0].measurement.rmssd_ms == "44"
    assert plan.counts.new == 2


@pytest.mark.parametrize(
    ("endpoint_state", "kind", "reason"),
    [
        (None, "send", None),
        (endpoint("sent"), "done", None),
        (endpoint("already_present"), "done", None),
        (endpoint("rejected", reason="validation"), "skip", "validation"),
        (endpoint("skipped", reason="same_day_heart_rate"), "skip", "same_day_heart_rate"),
        (endpoint("failed", reason="network"), "retry", None),
        (endpoint("blocked", reason="auth"), "blocked", None),
    ],
)
def test_hrv_action_follows_the_ledger(
    endpoint_state: EndpointState | None, kind: str, reason: str | None
) -> None:
    row = measurement()
    ledger_state = state(
        "2026-12-01",
        hrv=endpoint_state,
        hr=endpoint("sent"),
    )

    plan = build_plan([row], ledger(**{row.utc_key: ledger_state}))

    action = plan.rows[0].hrv
    assert action.kind == kind
    assert action.reason == reason


def test_missing_hrv_entry_is_send() -> None:
    row = measurement()

    plan = build_plan([row], Ledger())

    assert plan.rows[0].hrv.kind == "send"
    assert plan.rows[0].hrv_state is None


# -- per-endpoint validation -----------------------------------------------


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "not-a-number"])
def test_invalid_rmssd_rejects_only_hrv(value: str) -> None:
    row = measurement(rmssd_ms=value)

    plan = build_plan([row], Ledger())

    assert plan.rows[0].hrv.kind == "skip"
    assert plan.rows[0].hrv.reason == "validation"
    assert plan.rows[0].hrv.persist_rejected
    assert plan.rows[0].hr.kind == "send"


@pytest.mark.parametrize("value", ["20", "160", "74.0", "74.00"])
def test_heart_rate_accepts_integers_and_zero_fractions(value: str) -> None:
    row = measurement(heart_rate_bpm=value)

    plan = build_plan([row], Ledger())

    assert plan.rows[0].hr.kind == "send"


@pytest.mark.parametrize("value", ["19", "161", "74.5", "74.0001", "nan", "x"])
def test_invalid_heart_rate_rejects_only_hr(value: str) -> None:
    row = measurement(heart_rate_bpm=value)

    plan = build_plan([row], Ledger())

    assert plan.rows[0].hrv.kind == "send"
    assert plan.rows[0].hr.kind == "skip"
    assert plan.rows[0].hr.reason == "validation"
    assert plan.rows[0].hr.persist_rejected


def test_both_invalid_values_are_both_skipped() -> None:
    row = measurement(rmssd_ms="0", heart_rate_bpm="10")

    plan = build_plan([row], Ledger())

    assert plan.rows[0].hrv.kind == "skip"
    assert plan.rows[0].hr.kind == "skip"
    assert plan.counts.skipped == 1
    assert plan.counts.new == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"readiness_percent": ""},
        {"heart_rate_bpm": ""},
        {"rmssd_ms": ""},
    ],
)
def test_core_incomplete_row_is_invalid_for_both_endpoints(
    overrides: dict[str, str],
) -> None:
    row = measurement(**overrides)

    plan = build_plan([row], Ledger())

    assert plan.rows[0].hrv.kind == "invalid"
    assert plan.rows[0].hr.kind == "invalid"
    assert not plan.rows[0].hrv.wants_send
    assert not plan.rows[0].hr.wants_send
    assert plan.counts.invalid == 1
    assert any("core_fields_missing" in problem for problem in plan.problems)


def test_unparseable_measured_at_is_invalid() -> None:
    row = measurement(measured_at="not-a-date")

    plan = build_plan([row], Ledger())

    assert plan.rows[0].hrv.kind == "invalid"
    assert plan.rows[0].hr.kind == "invalid"
    assert plan.counts.invalid == 1
    assert any("invalid_local_date" in problem for problem in plan.problems)


# -- resting heart-rate selection ------------------------------------------


def test_daily_view_selects_the_daily_measurement() -> None:
    earlier = measurement(measured_at="2026-12-01T06:55:00+01:00", heart_rate_bpm="70")
    later = measurement(measured_at="2026-12-01T07:10:00+01:00", heart_rate_bpm="80")

    plan = build_plan(
        [earlier, later],
        Ledger(),
        daily_instants={later.utc_instant},
    )

    by_key = {row.measurement.utc_key: row for row in plan.rows}
    assert by_key[later.utc_key].hr_selected
    assert by_key[later.utc_key].hr.kind == "send"
    assert by_key[earlier.utc_key].hr_alternate
    assert by_key[earlier.utc_key].hr.kind == "skip"
    assert by_key[earlier.utc_key].hr.reason == "same_day_heart_rate"
    assert plan.hr_choices["2026-12-01"] == later.utc_key
    assert plan.hr_skip_marks == {"2026-12-01": (earlier.utc_key,)}


def test_without_daily_view_the_earliest_measurement_is_selected() -> None:
    earlier = measurement(measured_at="2026-12-01T06:55:00+01:00", heart_rate_bpm="70")
    later = measurement(measured_at="2026-12-01T07:10:00+01:00", heart_rate_bpm="80")

    plan = build_plan([later, earlier], Ledger(), daily_instants=set())

    by_key = {row.measurement.utc_key: row for row in plan.rows}
    assert by_key[earlier.utc_key].hr_selected
    assert by_key[later.utc_key].hr_alternate
    assert plan.hr_choices["2026-12-01"] == earlier.utc_key


def test_existing_non_skipped_hr_entry_wins_over_daily_view() -> None:
    earlier = measurement(measured_at="2026-12-01T06:55:00+01:00", heart_rate_bpm="70")
    later = measurement(measured_at="2026-12-01T07:10:00+01:00", heart_rate_bpm="80")

    plan = build_plan(
        [earlier, later],
        ledger(
            **{
                later.utc_key: state(
                    "2026-12-01", hrv=endpoint("sent"), hr=endpoint("already_present")
                )
            }
        ),
        daily_instants={earlier.utc_instant},
    )

    by_key = {row.measurement.utc_key: row for row in plan.rows}
    assert by_key[later.utc_key].hr_selected
    assert by_key[later.utc_key].hr.kind == "done"
    assert by_key[earlier.utc_key].hr_alternate
    assert plan.hr_choices["2026-12-01"] == later.utc_key
    assert plan.hr_skip_marks == {"2026-12-01": (earlier.utc_key,)}


def test_two_non_skipped_hr_entries_for_one_date_are_inconsistent() -> None:
    first = measurement(measured_at="2026-12-01T06:55:00+01:00")
    second = measurement(measured_at="2026-12-01T07:10:00+01:00")

    with pytest.raises(StorageError):
        build_plan(
            [first, second],
            ledger(
                **{
                    first.utc_key: state("2026-12-01", hr=endpoint("sent")),
                    second.utc_key: state("2026-12-01", hr=endpoint("already_present")),
                }
            ),
        )


def test_failed_selected_hr_is_retried_without_fallback() -> None:
    earlier = measurement(measured_at="2026-12-01T06:55:00+01:00")
    later = measurement(measured_at="2026-12-01T07:10:00+01:00")

    plan = build_plan(
        [earlier, later],
        ledger(**{earlier.utc_key: state("2026-12-01", hr=endpoint("failed", reason="network"))}),
        daily_instants={earlier.utc_instant},
    )

    by_key = {row.measurement.utc_key: row for row in plan.rows}
    assert by_key[earlier.utc_key].hr_selected
    assert by_key[earlier.utc_key].hr.kind == "retry"
    assert by_key[later.utc_key].hr.kind == "skip"
    assert plan.hr_skip_marks == {"2026-12-01": (later.utc_key,)}
    assert plan.hr_choices["2026-12-01"] == earlier.utc_key


def test_blocked_selected_hr_is_retried_without_fallback() -> None:
    earlier = measurement(measured_at="2026-12-01T06:55:00+01:00")
    later = measurement(measured_at="2026-12-01T07:10:00+01:00")

    plan = build_plan(
        [earlier, later],
        ledger(**{earlier.utc_key: state("2026-12-01", hr=endpoint("blocked", reason="auth"))}),
    )

    by_key = {row.measurement.utc_key: row for row in plan.rows}
    assert by_key[earlier.utc_key].hr.kind == "blocked"
    assert by_key[later.utc_key].hr.kind == "skip"
    assert plan.hr_skip_marks == {"2026-12-01": (later.utc_key,)}


def test_rejected_selected_hr_does_not_fall_back() -> None:
    earlier = measurement(measured_at="2026-12-01T06:55:00+01:00")
    later = measurement(measured_at="2026-12-01T07:10:00+01:00")

    plan = build_plan(
        [earlier, later],
        ledger(
            **{
                earlier.utc_key: state(
                    "2026-12-01", hr=endpoint("rejected", reason="validation")
                )
            }
        ),
    )

    by_key = {row.measurement.utc_key: row for row in plan.rows}
    assert by_key[earlier.utc_key].hr.kind == "skip"
    assert by_key[earlier.utc_key].hr.reason == "validation"
    assert by_key[earlier.utc_key].hrv.kind == "send"
    assert by_key[later.utc_key].hr.kind == "skip"
    assert plan.hr_skip_marks == {"2026-12-01": (later.utc_key,)}


def test_skipped_entry_on_the_selected_measurement_is_inconsistent() -> None:
    row = measurement()

    with pytest.raises(StorageError):
        build_plan(
            [row],
            ledger(
                **{
                    row.utc_key: state(
                        "2026-12-01",
                        hr=endpoint("skipped", reason="same_day_heart_rate"),
                    )
                }
            ),
            daily_instants={row.utc_instant},
        )


def test_skipped_entry_is_not_a_choice_and_does_not_block_another_selection() -> None:
    skipped = measurement(measured_at="2026-12-01T06:55:00+01:00")
    selected = measurement(measured_at="2026-12-01T07:10:00+01:00")

    plan = build_plan(
        [skipped, selected],
        ledger(
            **{
                skipped.utc_key: state(
                    "2026-12-01",
                    hr=endpoint("skipped", reason="same_day_heart_rate"),
                )
            }
        ),
        daily_instants={selected.utc_instant},
    )

    by_key = {row.measurement.utc_key: row for row in plan.rows}
    assert by_key[selected.utc_key].hr_selected
    assert by_key[selected.utc_key].hr.kind == "send"
    assert by_key[skipped.utc_key].hr_alternate
    assert plan.hr_choices["2026-12-01"] == selected.utc_key


def test_selected_measurement_missing_from_csv_is_a_problem_without_fallback() -> None:
    row = measurement(measured_at="2026-12-01T06:55:00+01:00")
    missing_key = "2026-12-01T04:00:00Z"

    plan = build_plan(
        [row],
        ledger(**{missing_key: state("2026-12-01", hr=endpoint("sent"))}),
    )

    assert plan.hr_choices["2026-12-01"] == missing_key
    assert any("missing_selected_measurement" in problem for problem in plan.problems)
    assert plan.rows[0].hr.kind == "skip"
    assert plan.rows[0].hr.reason == "same_day_heart_rate"
    assert plan.hr_skip_marks == {}


def test_daily_selected_measurement_missing_from_csv_is_a_problem() -> None:
    row = measurement(measured_at="2026-12-01T06:55:00+01:00")
    missing = measurement(measured_at="2026-12-01T07:10:00+01:00")

    plan = build_plan([row], Ledger(), daily_instants={missing.utc_instant})

    assert plan.hr_choices["2026-12-01"] == missing.utc_key
    assert any("missing_selected_measurement" in problem for problem in plan.problems)
    assert plan.rows[0].hr.kind == "skip"
    assert plan.hr_skip_marks == {}


def test_tie_with_different_heart_rates_skips_the_day() -> None:
    first = measurement(measured_at="2026-12-01T06:55:00+01:00", heart_rate_bpm="70")
    second = measurement(measured_at="2026-12-01T07:10:00+01:00", heart_rate_bpm="80")

    plan = build_plan(
        [first, second],
        Ledger(),
        daily_instants={first.utc_instant, second.utc_instant},
    )

    assert plan.hr_choices == {}
    assert all("same_day_heart_rate" in problem for problem in plan.problems)
    assert all(row.hr.kind == "skip" for row in plan.rows)


def test_tie_with_equal_heart_rates_picks_the_earliest_measurement() -> None:
    first = measurement(measured_at="2026-12-01T06:55:00+01:00", heart_rate_bpm="70.0")
    second = measurement(measured_at="2026-12-01T07:10:00+01:00", heart_rate_bpm="70")

    plan = build_plan(
        [second, first],
        Ledger(),
        daily_instants={first.utc_instant, second.utc_instant},
    )

    assert plan.problems == []
    assert plan.hr_choices["2026-12-01"] == first.utc_key


def test_skip_marks_exclude_invalid_and_already_skipped_rows() -> None:
    selected = measurement(measured_at="2026-12-01T06:55:00+01:00")
    alternate = measurement(measured_at="2026-12-01T07:10:00+01:00")
    invalid = measurement(measured_at="2026-12-01T07:20:00+01:00", rmssd_ms="")
    already_skipped = measurement(measured_at="2026-12-01T07:30:00+01:00")

    plan = build_plan(
        [selected, alternate, invalid, already_skipped],
        ledger(
            **{
                selected.utc_key: state("2026-12-01", hr=endpoint("sent")),
                already_skipped.utc_key: state(
                    "2026-12-01",
                    hr=endpoint("skipped", reason="same_day_heart_rate"),
                ),
            }
        ),
        daily_instants={selected.utc_instant},
    )

    assert plan.hr_skip_marks == {"2026-12-01": (alternate.utc_key,)}


def test_skip_marks_are_sorted_by_instant() -> None:
    selected = measurement(measured_at="2026-12-01T08:00:00+01:00")
    early = measurement(measured_at="2026-12-01T06:55:00+01:00")
    late = measurement(measured_at="2026-12-01T07:10:00+01:00")

    plan = build_plan(
        [selected, late, early],
        ledger(**{selected.utc_key: state("2026-12-01", hr=endpoint("sent"))}),
    )

    assert plan.hr_skip_marks == {"2026-12-01": (early.utc_key, late.utc_key)}


# -- resume, counts and determinism ----------------------------------------


def test_resume_retries_only_the_missing_endpoint() -> None:
    row = measurement()

    first = build_plan([row], Ledger())
    assert first.rows[0].hrv.kind == "send"
    assert first.rows[0].hr.kind == "send"
    assert first.counts.new == 1

    second = build_plan(
        [row],
        ledger(**{row.utc_key: state("2026-12-01", hrv=endpoint("sent"))}),
    )
    assert second.rows[0].hrv.kind == "done"
    assert second.rows[0].hr.kind == "send"
    assert second.counts.partial == 1
    assert second.counts.new == 0


def test_state_loss_returns_every_row_to_pending() -> None:
    rows = [
        measurement(measured_at="2026-12-01T06:55:00+01:00"),
        measurement(measured_at="2026-12-02T06:55:00+01:00"),
        measurement(measured_at="2026-12-03T06:55:00+01:00"),
    ]

    plan = build_plan(rows, Ledger())

    assert [row.hrv.kind for row in plan.rows] == ["send", "send", "send"]
    assert [row.hr.kind for row in plan.rows] == ["send", "send", "send"]
    assert plan.counts.new == 3


def test_both_rejected_endpoints_count_as_skipped() -> None:
    row = measurement()

    plan = build_plan(
        [row],
        ledger(
            **{
                row.utc_key: state(
                    "2026-12-01",
                    hrv=endpoint("rejected", reason="validation"),
                    hr=endpoint("rejected", reason="validation"),
                )
            }
        ),
    )

    assert plan.rows[0].hrv.kind == "skip"
    assert plan.rows[0].hr.kind == "skip"
    assert plan.counts.skipped == 1


def test_locally_invalid_selected_hr_marks_the_other_rows() -> None:
    selected = measurement(measured_at="2026-12-01T06:55:00+01:00", heart_rate_bpm="0")
    alternate = measurement(measured_at="2026-12-01T07:10:00+01:00")

    plan = build_plan(
        [selected, alternate],
        Ledger(),
        daily_instants={selected.utc_instant},
    )

    assert plan.rows[0].hr.persist_rejected
    assert plan.hr_skip_marks == {"2026-12-01": (alternate.utc_key,)}


def test_two_non_skipped_hr_entries_are_detected_even_if_one_row_is_absent() -> None:
    row = measurement()
    absent_key = "2026-12-01T04:00:00Z"

    with pytest.raises(StorageError):
        build_plan(
            [row],
            ledger(
                **{
                    row.utc_key: state("2026-12-01", hr=endpoint("sent")),
                    absent_key: state("2026-12-01", hr=endpoint("failed")),
                }
            ),
        )


def test_dates_without_a_daily_instant_fall_back_independently() -> None:
    first = measurement(measured_at="2026-12-01T06:55:00+01:00")
    second = measurement(measured_at="2026-12-02T06:55:00+01:00")

    plan = build_plan(
        [first, second],
        Ledger(),
        daily_instants={first.utc_instant},
    )

    assert plan.hr_choices == {
        "2026-12-01": first.utc_key,
        "2026-12-02": second.utc_key,
    }


def test_daily_instant_absent_from_csv_keeps_its_local_date() -> None:
    absent = datetime(2026, 11, 30, 23, 30, tzinfo=timezone.utc)
    row = measurement(measured_at="2026-12-02T06:55:00+01:00")

    plan = build_plan(
        [row],
        Ledger(),
        daily_instants={absent},
        daily_local_dates={absent: "2026-12-01"},
    )

    assert plan.hr_choices == {
        "2026-12-01": "2026-11-30T23:30:00Z",
        "2026-12-02": row.utc_key,
    }
    assert any(
        "missing_selected_measurement: 2026-12-01" in problem
        for problem in plan.problems
    )


def test_plan_is_deterministic_for_the_same_inputs() -> None:
    rows = [
        measurement(measured_at="2026-12-01T07:10:00+01:00"),
        measurement(measured_at="2026-12-01T06:55:00+01:00"),
    ]

    first = build_plan(rows, Ledger(), daily_instants={rows[0].utc_instant})
    second = build_plan(rows, Ledger(), daily_instants={rows[0].utc_instant})

    assert first.hr_choices == second.hr_choices
    assert first.hr_skip_marks == second.hr_skip_marks
    assert [row.measurement.utc_key for row in first.rows] == [
        row.measurement.utc_key for row in second.rows
    ]


def test_complete_and_partial_counts() -> None:
    complete = measurement(measured_at="2026-12-01T06:55:00+01:00")
    partial = measurement(measured_at="2026-12-02T06:55:00+01:00")

    plan = build_plan(
        [complete, partial],
        ledger(
            **{
                complete.utc_key: state(
                    "2026-12-01", hrv=endpoint("sent"), hr=endpoint("already_present")
                ),
                partial.utc_key: state("2026-12-02", hrv=endpoint("sent")),
            }
        ),
    )

    assert plan.counts.complete == 1
    assert plan.counts.partial == 1
    assert plan.counts.new == 0
