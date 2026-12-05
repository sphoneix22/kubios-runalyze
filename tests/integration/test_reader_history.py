"""Integration tests for History navigation, filtering and virtualized scanning."""

from __future__ import annotations

import logging
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from kubios_runalyze.errors import PhoneError
from kubios_runalyze.phone import AppInfo
from kubios_runalyze.reader import (
    KubiosReader,
    prepare_app,
    read_visible_filter_state,
)
from tests.support.fake_phone import (
    COMPONENT,
    HISTORY_NAV_BOUNDS,
    PACKAGE,
    READINESS_TAB_BOUNDS,
    AmbiguousHeaderPhone,
    FakeMeasurement,
    FakePhone,
)
from tests.support.reader_helpers import clock_at, no_sleep, reader


def four_measurements() -> list[FakeMeasurement]:
    return [
        FakeMeasurement("Today 06:55", "December 2026", percent=61),
        FakeMeasurement("Yesterday 07:21", "November 2026", percent=71),
        FakeMeasurement("Sun 29.11. 08:25", "November 2026", percent=71),
        FakeMeasurement("Sat 28.11. 07:24", "November 2026", percent=63),
    ]


# -- prepare_app -------------------------------------------------------


def test_prepare_app_retries_wake_and_returns_version() -> None:
    phone = FakePhone(wake_failures=1, screen_on=False, version=AppInfo("1.8.14", "1000001"))

    info = prepare_app(phone, sleep=no_sleep)

    assert info == AppInfo("1.8.14", "1000001")
    assert phone.wake_calls == 2
    assert phone.force_stopped == [PACKAGE]
    assert phone.started_with == [COMPONENT]
    assert phone.dumps


def test_prepare_app_gives_up_when_the_screen_stays_off() -> None:
    phone = FakePhone(wake_failures=3, screen_on=False)

    with pytest.raises(PhoneError, match="screen|wake|display"):
        prepare_app(phone, sleep=no_sleep)

    assert phone.wake_calls == 3


def test_prepare_app_rejects_an_active_keyguard() -> None:
    phone = FakePhone(keyguard=True)

    with pytest.raises(PhoneError, match="unlock|locked|keyguard"):
        prepare_app(phone, sleep=no_sleep)

    assert phone.force_stopped == []


def test_prepare_app_detects_a_keyguard_from_the_dump_when_unknown() -> None:
    keyguard = (
        '<hierarchy rotation="0"><node index="0" text="Swipe up to unlock"'
        ' class="android.widget.TextView" package="com.android.systemui"'
        ' bounds="[0,0][720,1610]" /></hierarchy>'
    )
    phone = FakePhone(keyguard=None, next_dumps=[keyguard])

    with pytest.raises(PhoneError, match="unlock|locked|keyguard"):
        prepare_app(phone, sleep=no_sleep)

    assert phone.force_stopped == []


def test_prepare_app_rejects_login_and_onboarding_screens() -> None:
    phone = FakePhone(screen="login")

    with pytest.raises(PhoneError, match="log in|login|onboarding"):
        prepare_app(phone, sleep=no_sleep)


def test_prepare_app_rejects_an_unrecognised_screen() -> None:
    phone = FakePhone(screen="unknown")

    with pytest.raises(PhoneError, match="foreground|recognis|unexpected|screen"):
        prepare_app(phone, sleep=no_sleep, timeout=1.0)


def test_prepare_app_reports_a_missing_launcher_activity() -> None:
    phone = FakePhone(resolve_component=None)

    with pytest.raises(PhoneError, match="not installed|launcher|activity"):
        prepare_app(phone, sleep=no_sleep)


def test_prepare_app_warns_for_an_unknown_version(
    caplog: pytest.LogCaptureFixture,
) -> None:
    phone = FakePhone(version=None)

    with caplog.at_level(logging.WARNING, logger="kubios_runalyze.reader"):
        info = prepare_app(phone, sleep=no_sleep)

    assert info == AppInfo()
    assert any("version" in record.message.lower() for record in caplog.records)


def test_prepare_app_times_out_when_kubios_never_foregrounds() -> None:
    foreign = (
        '<hierarchy rotation="0"><node index="0" text="Other"'
        ' class="android.widget.TextView" package="com.example.other"'
        ' bounds="[0,0][720,1610]" /></hierarchy>'
    )
    phone = FakePhone(next_dumps=[foreign] * 40)

    with pytest.raises(PhoneError, match="foreground|start|Kubios"):
        prepare_app(phone, sleep=no_sleep)


def test_visible_filter_state_is_read_without_touching_the_phone() -> None:
    phone = FakePhone(
        four_measurements(), screen="history", filter_checked=False
    )

    assert read_visible_filter_state(phone) is False
    assert phone.taps == []

    phone.screen = "home"
    assert read_visible_filter_state(phone) is None


# -- navigation, filter and a simple daily scan ------------------------

def test_read_navigates_history_and_reads_a_short_daily_list() -> None:
    phone = FakePhone(four_measurements())

    result = reader(phone).read()

    assert [m.measured_at for m in result.measurements] == [
        "2026-11-28T07:24:00+01:00",
        "2026-11-29T08:25:00+01:00",
        "2026-11-30T07:21:00+01:00",
        "2026-12-01T06:55:00+01:00",
    ]
    assert result.daily_instants == {m.utc_instant for m in result.measurements}
    assert result.problems == []
    assert phone.screen == "history"
    # Navigation taps are centres of the rendered nodes, never hardcoded.
    assert _history_nav_center() in phone.tap_centers
    # History already opens on Readiness; tapping the selected tab would reset
    # the list on this Kubios build.
    assert _readiness_tab_center() not in phone.tap_centers


def test_read_returns_no_measurement_for_an_empty_valid_history() -> None:
    phone = FakePhone([])

    result = reader(phone).read()

    assert result.measurements == []
    assert result.daily_instants == set()
    assert result.problems == []


def test_read_rejects_a_dump_from_another_package() -> None:
    foreign = (
        '<hierarchy rotation="0"><node index="0" text="Other"'
        ' content-desc="History" class="android.widget.TextView"'
        ' package="com.example.other" bounds="[0,0][720,1610]" /></hierarchy>'
    )
    phone = FakePhone(four_measurements(), next_dumps=[foreign])

    with pytest.raises(PhoneError, match="Kubios|package|foreground"):
        reader(phone).read()


def test_read_rejects_an_invalid_dump() -> None:
    phone = FakePhone(four_measurements(), next_dumps=["ERROR: could not get idle state."])

    with pytest.raises(PhoneError, match="dump|XML|hierarchy"):
        reader(phone).read()


def test_read_retries_after_a_temporarily_invalid_dump() -> None:
    phone = FakePhone(
        four_measurements(),
        next_dumps=["ERROR: could not get idle state.", "<hierarchy rotation='0' />"],
    )

    # Two invalid dumps are fatal: the reader does not guess a screen.
    with pytest.raises(PhoneError):
        reader(phone).read()


def test_read_reports_a_row_with_an_invalid_content_desc() -> None:
    broken = FakeMeasurement(
        "Today 06:55",
        "December 2026",
        raw_content_desc="Today 06:55 without a percentage",
    )
    phone = FakePhone([*four_measurements(), broken])

    with pytest.raises(PhoneError, match="content-desc|row|format"):
        reader(phone).read()


@pytest.mark.parametrize("percent", [0, 100])
def test_read_accepts_percent_bounds(percent: int) -> None:
    phone = FakePhone(
        [FakeMeasurement("Today 06:55", "December 2026", percent=percent)]
    )

    result = reader(phone).read()

    assert result.measurements[0].readiness_percent == str(percent)


def test_read_rejects_a_percentage_above_one_hundred() -> None:
    bad = FakeMeasurement(
        "Today 06:55",
        "December 2026",
        raw_content_desc="Today 06:55, Normal readiness / , 101%",
    )
    phone = FakePhone([bad])

    with pytest.raises(PhoneError, match="content-desc|row|format"):
        reader(phone).read()


def test_read_skips_a_row_with_a_semantically_invalid_date() -> None:
    wrong_weekday = FakeMeasurement(
        "Sun 30.11. 07:21", "November 2026", percent=71
    )
    phone = FakePhone([*four_measurements(), wrong_weekday])

    result = reader(phone).read()

    assert len(result.measurements) == 4
    assert any("30.11" in problem for problem in result.problems)
    assert (
        sum(
            m.measured_at == "2026-11-30T07:21:00+01:00"
            for m in result.measurements
        )
        == 1
    )


def test_read_reports_a_future_row_as_a_problem() -> None:
    future = FakeMeasurement("Today 23:30", "December 2026", percent=50)
    phone = FakePhone([*four_measurements(), future])

    result = reader(phone).read()

    assert any("future" in problem.lower() for problem in result.problems)
    assert len(result.measurements) == 4


def test_read_keeps_an_ambiguous_dst_row_with_a_warning() -> None:
    measurements = [
        FakeMeasurement("Sun 25.10. 02:30", "October 2026", percent=55),
        FakeMeasurement("Sat 24.10. 07:24", "October 2026", percent=63),
    ]
    phone = FakePhone(measurements)
    reader_ = KubiosReader(
        phone,
        clock=clock_at(2026, 10, 25, 12, 0),
        sleep=no_sleep,
    )

    result = reader_.read()

    ambiguous = next(
        m for m in result.measurements if m.measured_at.startswith("2026-10-25")
    )
    assert ambiguous.measured_at == "2026-10-25T02:30:00+02:00"
    assert any("ambiguous" in warning for warning in result.warnings)


def test_read_rejects_a_non_existent_dst_row_without_stopping() -> None:
    measurements = [
        FakeMeasurement("Sun 29.03. 02:30", "March 2026", percent=55),
        FakeMeasurement("Sat 28.03. 07:24", "March 2026", percent=63),
    ]
    phone = FakePhone(measurements)
    reader_ = KubiosReader(
        phone,
        clock=clock_at(2026, 3, 29, 12, 0),
        sleep=no_sleep,
    )

    result = reader_.read()

    assert [m.measured_at for m in result.measurements] == [
        "2026-03-28T07:24:00+01:00"
    ]
    assert any("DST" in problem or "non-existent" in problem for problem in result.problems)


def test_daily_instant_carries_its_local_date_when_the_row_is_not_written() -> None:
    phone = FakePhone(
        [
            FakeMeasurement(
                "Today 00:30",
                "December 2026",
                omit_fields={"heart_rate_bpm"},
            )
        ]
    )

    result = reader(phone).read()

    assert result.measurements == []
    assert len(result.problems) == 1
    (instant,) = result.daily_instants
    assert instant == datetime(2026, 11, 30, 23, 30, tzinfo=ZoneInfo("UTC"))
    assert result.daily_local_dates[instant] == "2026-12-01"


def test_read_does_not_open_complete_rows_already_in_the_csv() -> None:
    phone = FakePhone(four_measurements())
    first = reader(phone).read()
    existing = {m.utc_instant: m for m in first.measurements}
    tap_count = len(phone.taps)
    phone.screen = "home"
    phone.history_offset = 0

    second = reader(phone, existing=existing).read()

    assert second.measurements == []
    assert len(phone.taps) == tap_count + 1  # only the History navigation tab
    assert phone.screen == "history"


# -- daily filter ------------------------------------------------------


def _history_nav_center() -> tuple[int, int]:
    return (
        (HISTORY_NAV_BOUNDS[0] + HISTORY_NAV_BOUNDS[2]) // 2,
        (HISTORY_NAV_BOUNDS[1] + HISTORY_NAV_BOUNDS[3]) // 2,
    )


def _readiness_tab_center() -> tuple[int, int]:
    return (
        (READINESS_TAB_BOUNDS[0] + READINESS_TAB_BOUNDS[2]) // 2,
        (READINESS_TAB_BOUNDS[1] + READINESS_TAB_BOUNDS[3]) // 2,
    )


@pytest.mark.parametrize("readiness_selected", [True, False])
def test_start_on_history_with_the_filter_off_does_not_tap_navigation(
    readiness_selected: bool,
) -> None:
    phone = FakePhone(
        four_measurements(),
        screen="history",
        filter_checked=False,
        readiness_selected=readiness_selected,
    )

    result = reader(phone).read()

    assert len(result.measurements) == 4
    assert _history_nav_center() not in phone.tap_centers
    assert _readiness_tab_center() not in phone.tap_centers
    assert phone.filter_toggle_count == 2
    assert phone.filter_checked is False
    assert result.warnings == []


def test_start_on_history_with_the_filter_on_needs_no_filter_tap() -> None:
    phone = FakePhone(
        four_measurements(), screen="history", filter_checked=True
    )

    result = reader(phone).read()

    assert len(result.measurements) == 4
    assert _history_nav_center() not in phone.tap_centers
    assert _readiness_tab_center() not in phone.tap_centers
    assert phone.filter_toggle_count == 0
    assert phone.filter_checked is True
    assert result.warnings == []


def test_default_daily_filter_is_turned_on_and_restored_off() -> None:
    phone = FakePhone(four_measurements(), filter_checked=False)

    result = reader(phone).read()

    assert len(result.measurements) == 4
    assert phone.filter_checked is False
    assert phone.filter_toggle_count == 2
    assert phone.tap_centers.count((645, 290)) == 2


def test_all_measurements_scans_daily_then_full_and_restores_checked() -> None:
    measurements = [
        *four_measurements(),
        FakeMeasurement("Today 12:10", "December 2026", percent=45, daily=False),
    ]
    phone = FakePhone(measurements, filter_checked=True)

    result = reader(phone, all_measurements=True).read()

    assert len(result.measurements) == 5
    assert {m.measured_at for m in result.measurements} >= {
        "2026-12-01T12:10:00+01:00"
    }
    assert len(result.daily_instants) == 4
    assert phone.filter_checked is True
    assert phone.filter_toggle_count == 2


def test_all_measurements_turns_the_filter_on_first_when_it_started_off() -> None:
    measurements = [
        *four_measurements(),
        FakeMeasurement("Today 12:10", "December 2026", percent=45, daily=False),
    ]
    phone = FakePhone(measurements, filter_checked=False)

    result = reader(phone, all_measurements=True).read()

    assert len(result.measurements) == 5
    assert phone.filter_checked is False
    assert phone.filter_toggle_count == 2


@pytest.mark.parametrize("original", [False, True])
def test_all_measurements_on_history_restores_the_original_filter(
    original: bool,
) -> None:
    measurements = [
        *four_measurements(),
        FakeMeasurement("Today 12:10", "December 2026", percent=45, daily=False),
    ]
    phone = FakePhone(
        measurements, screen="history", filter_checked=original
    )

    result = reader(phone, all_measurements=True).read()

    assert len(result.measurements) == 5
    assert phone.filter_checked is original
    assert phone.filter_toggle_count == 2
    assert _history_nav_center() not in phone.tap_centers
    assert _readiness_tab_center() not in phone.tap_centers
    assert result.warnings == []


def test_a_missing_filter_switch_is_fatal() -> None:
    phone = FakePhone(four_measurements(), filter_visible=False)

    with pytest.raises(PhoneError, match="switch|filter"):
        reader(phone).read()


def test_a_filter_that_cannot_be_turned_on_is_fatal() -> None:
    phone = FakePhone(four_measurements(), filter_checked=False, fail_filter_toggles={1})

    with pytest.raises(PhoneError, match="filter|turn"):
        reader(phone).read()


def test_all_measurements_cannot_scan_full_when_the_filter_stays_on() -> None:
    phone = FakePhone(
        four_measurements(), filter_checked=True, fail_filter_toggles={1}
    )

    with pytest.raises(PhoneError, match="filter|turn"):
        reader(phone, all_measurements=True).read()


def _november_measurements(count: int) -> list[FakeMeasurement]:
    labels = (
        "Sun 29.11.",
        "Sat 28.11.",
        "Fri 27.11.",
        "Thu 26.11.",
        "Wed 25.11.",
        "Tue 24.11.",
    )
    return [
        FakeMeasurement(f"{labels[index]} {7 + index:02d}:15", "November 2026")
        for index in range(count)
    ]


def test_restore_scrolls_to_top_when_the_switch_is_out_of_view() -> None:
    phone = FakePhone(
        _november_measurements(6),
        screen="history",
        filter_checked=False,
        viewport=(0, 350, 720, 700),
        filter_hidden_when_scrolled=True,
    )

    result = reader(phone).read()

    assert len(result.measurements) == 6
    assert result.problems == []
    assert result.warnings == []
    assert phone.filter_checked is False
    assert phone.history_offset == 0


def test_a_switch_that_stays_missing_is_only_a_warning() -> None:
    phone = FakePhone(
        _november_measurements(6),
        screen="history",
        filter_checked=False,
        viewport=(0, 350, 720, 700),
        hide_filter_after_detail=True,
    )

    result = reader(phone).read()

    assert len(result.measurements) == 6
    assert result.problems == []
    assert any("restore" in warning.lower() for warning in result.warnings)
    # The reader still returns to the top before giving up on the restore.
    assert phone.history_offset == 0


def test_a_failed_restore_is_only_a_warning() -> None:
    measurements = [
        *four_measurements(),
        FakeMeasurement("Today 12:10", "December 2026", percent=45, daily=False),
    ]
    phone = FakePhone(
        measurements, filter_checked=True, fail_filter_toggles={2}
    )

    result = reader(phone, all_measurements=True).read()

    assert len(result.measurements) == 5
    assert any("restore" in warning.lower() for warning in result.warnings)
    assert phone.filter_checked is False


def test_daily_pass_empty_while_full_list_has_rows_warns() -> None:
    phone = FakePhone(
        [FakeMeasurement("Today 12:10", "December 2026", daily=False)]
    )

    result = reader(phone, all_measurements=True).read()

    assert len(result.measurements) == 1
    assert result.daily_instants == set()
    assert any("daily" in warning.lower() for warning in result.warnings)


# -- scan accumulation, since and limits -------------------------------


@pytest.mark.parametrize(
    "viewport",
    [None, (0, 350, 720, 800)],
    ids=["normal-viewport", "reduced-viewport"],
)
def test_partial_top_row_does_not_create_a_false_header_problem(
    viewport: tuple[int, int, int, int] | None,
) -> None:
    measurements = [
        FakeMeasurement("Today 06:55", "December 2026", percent=61),
        FakeMeasurement("Yesterday 07:21", "December 2026", percent=71),
        FakeMeasurement("Sun 29.11. 08:25", "November 2026", percent=71),
        FakeMeasurement("Sat 28.11. 07:24", "November 2026", percent=63),
        FakeMeasurement("Fri 27.11. 07:23", "November 2026", percent=64),
    ]
    options = {} if viewport is None else {"viewport": viewport}
    phone = FakePhone(measurements, **options)
    reader_ = KubiosReader(
        phone,
        clock=clock_at(2026, 12, 2, 21, 2),
        sleep=no_sleep,
    )

    result = reader_.read()

    assert len(result.measurements) == 5
    assert result.daily_instants == {m.utc_instant for m in result.measurements}
    assert result.problems == []
    assert result.warnings == []


def test_an_ambiguous_partial_row_is_reported_when_never_resolved() -> None:
    phone = AmbiguousHeaderPhone()

    result = KubiosReader(
        phone,
        clock=clock_at(2026, 12, 2, 21, 2),
        sleep=no_sleep,
    ).read()

    assert result.measurements == []
    assert len(result.problems) == 1
    assert "Yesterday 07:21" in result.problems[0]
    assert "November 2026" in result.problems[0]
    assert result.warnings == []


def test_an_ambiguous_partial_row_is_cleared_by_a_later_valid_dump() -> None:
    phone = AmbiguousHeaderPhone(resolve_later=True)

    result = KubiosReader(
        phone,
        clock=clock_at(2026, 12, 2, 21, 2),
        sleep=no_sleep,
    ).read()

    assert [m.measured_at for m in result.measurements] == [
        "2026-12-01T07:21:00+01:00"
    ]
    assert result.problems == []
    assert result.warnings == []


def test_scan_always_starts_from_the_top_of_history() -> None:
    measurements = [
        FakeMeasurement("Today 06:55", "December 2026", percent=61),
        FakeMeasurement("Yesterday 07:21", "December 2026", percent=71),
        *[
            FakeMeasurement(
                ["Sat 28.11.", "Fri 27.11.", "Thu 26.11.", "Wed 25.11.",
                 "Tue 24.11.", "Mon 23.11."][index]
                + f" {6 + index:02d}:15",
                "November 2026",
            )
            for index in range(6)
        ],
    ]
    phone = FakePhone(
        measurements,
        screen="history",
        filter_checked=True,
        viewport=(0, 350, 720, 700),
    )
    # Positions the view on the November header: the December rows above it
    # would be skipped if the scan did not return to the top first.
    phone.history_offset = 270

    result = reader(phone).read()

    assert len(result.measurements) == 8
    assert len(result.daily_instants) == 8


def test_virtualized_list_accumulates_rows_across_dumps() -> None:
    # Yesterday labels must not repeat: use distinct weekdays instead.
    measurements = [
        FakeMeasurement(
            ["Sat 28.11.", "Fri 27.11.", "Thu 26.11.", "Wed 25.11.",
             "Tue 24.11.", "Mon 23.11.", "Sun 22.11.", "Sat 21.11."][index]
            + f" {6 + index:02d}:15",
            "November 2026",
        )
        for index in range(8)
    ]
    phone = FakePhone(measurements, viewport=(0, 350, 720, 700))

    result = reader(phone).read()

    assert len(result.daily_instants) == 8
    assert len(result.measurements) == 8
    assert len(phone.swipes) > 1


def test_since_limits_both_passes_without_opening_older_rows() -> None:
    measurements = [
        FakeMeasurement("Today 06:55", "December 2026", percent=61),
        FakeMeasurement(
            "Yesterday 18:10", "November 2026", percent=50, daily=False
        ),
        FakeMeasurement("Yesterday 07:21", "November 2026", percent=71),
        FakeMeasurement("Sun 29.11. 08:25", "November 2026", percent=71),
        FakeMeasurement(
            "Sat 28.11. 07:24", "November 2026", percent=63, daily=False
        ),
    ]
    phone = FakePhone(measurements)

    result = reader(
        phone, all_measurements=True, since=date(2026, 11, 29)
    ).read()

    assert len(result.measurements) == 4
    assert len(result.daily_instants) == 3
    assert all(
        not m.measured_at.startswith("2026-11-28")
        for m in result.measurements
    )
    assert any(
        m.measured_at == "2026-11-30T18:10:00+01:00"
        for m in result.measurements
    )


def test_swipe_limit_before_stability_is_fatal() -> None:
    measurements = [
        FakeMeasurement(f"Sat 28.11. {6 + index:02d}:15", "November 2026")
        for index in range(8)
    ]
    phone = FakePhone(measurements, viewport=(0, 350, 720, 700))

    with pytest.raises(PhoneError, match="swipe"):
        reader(phone, max_swipes=1).read()


def test_time_limit_is_fatal() -> None:
    ticks = iter(range(0, 10_000, 100))
    phone = FakePhone(four_measurements())

    with pytest.raises(PhoneError, match="time limit"):
        reader(
            phone,
            time_limit=1.0,
            monotonic=lambda: next(ticks),
        ).read()


def test_debug_dir_receives_raw_dumps(tmp_path) -> None:
    debug_dir = tmp_path / "debug" / "reader"
    phone = FakePhone(four_measurements())

    reader(phone, debug_dir=debug_dir).read()

    files = sorted(debug_dir.glob("*.xml"))
    assert files
    assert files[0].read_text(encoding="utf-8").startswith("<hierarchy")


def test_debug_dir_keeps_an_invalid_dump_for_diagnosis(tmp_path) -> None:
    debug_dir = tmp_path / "debug"
    phone = FakePhone(four_measurements(), next_dumps=["ERROR: no idle state"])

    with pytest.raises(PhoneError):
        reader(phone, debug_dir=debug_dir).read()

    files = list(debug_dir.glob("*.xml"))
    assert len(files) == 1
    assert "ERROR" in files[0].read_text(encoding="utf-8")
