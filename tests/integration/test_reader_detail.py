"""Integration tests for the RESULT detail: fields, mood and unread columns."""

from __future__ import annotations

import pytest

from kubios_runalyze.errors import PhoneError
from kubios_runalyze.models import UNREADABLE_COLUMNS, Measurement
from tests.support.fake_phone import FakeMeasurement, FakePhone
from tests.support.reader_helpers import reader


def only_measurement(
    measurement: FakeMeasurement | None = None, **kwargs
) -> Measurement:
    phone = FakePhone([measurement or FakeMeasurement("Today 06:55", "December 2026")])
    result = reader(phone, **kwargs).read()
    assert result.problems == []
    assert len(result.measurements) == 1
    return result.measurements[0]


# -- complete field mapping -------------------------------------------


def test_detail_reads_every_field_with_the_displayed_precision() -> None:
    measurement = only_measurement()

    assert measurement.values["measured_at"] == "2026-12-01T06:55:00+01:00"
    assert measurement.values["readiness_percent"] == "61"
    assert measurement.values["readiness_category"] == "Normal readiness"
    assert measurement.values["heart_rate_bpm"] == "71"
    assert measurement.values["rmssd_ms"] == "49"
    assert measurement.values["pns_index"] == "0.27"
    assert measurement.values["sns_index"] == "-0.18"
    assert measurement.values["physiological_age_years"] == "35"
    assert measurement.values["chronological_age_years"] == ""
    assert measurement.values["mean_rr_ms"] == "824.18"
    assert measurement.values["sdnn_ms"] == "60.33"
    assert measurement.values["sd1_ms"] == "30.47"
    assert measurement.values["sd2_ms"] == "74.2"
    assert measurement.values["stress_index"] == "7.91"
    assert measurement.values["respiratory_rate_breaths_per_min"] == "12.6"
    assert measurement.values["lf_power_ms2"] == "2190.87"
    assert measurement.values["hf_power_ms2"] == "598.42"
    assert measurement.values["lf_power_nu_percent"] == "78.55"
    assert measurement.values["hf_power_nu_percent"] == "21.45"
    assert measurement.values["lf_hf_ratio"] == "3.66"
    assert measurement.values["measurement_quality"] == "GOOD"
    assert measurement.values["mood_text"] == ""
    assert measurement.unread_fields == ()


def test_category_drops_the_decorative_slash_and_percent_is_validated() -> None:
    measurement = only_measurement(
        FakeMeasurement(
            "Today 06:55",
            "December 2026",
            category="Low readiness",
            percent=45,
        )
    )

    assert measurement.readiness_category == "Low readiness"
    assert measurement.readiness_percent == "45"


@pytest.mark.parametrize(
    ("pns", "sns"),
    [("0.27", "-0.18"), ("0.12", "-0.34"), ("-1.25", "1.99")],
)
def test_pns_sns_bubbles_are_read_above_the_labels_and_the_zero_is_ignored(
    pns: str, sns: str
) -> None:
    measurement = only_measurement(
        FakeMeasurement(
            "Today 06:55",
            "December 2026",
            fields={"pns_index": pns, "sns_index": sns},
        )
    )

    assert measurement.values["pns_index"] == pns
    assert measurement.values["sns_index"] == sns
    assert measurement.values["pns_index"] != "0"
    assert measurement.values["sns_index"] != "0"


@pytest.mark.parametrize(
    ("displayed", "expected"),
    [
        ("-", ""),
        ("Set your chronol. age", ""),
        ("0", "0"),
        ("41", "41"),
        ("38.5", "38.5"),
    ],
)
def test_chronological_age_supports_unset_and_numeric_values(
    displayed: str, expected: str
) -> None:
    measurement = only_measurement(
        FakeMeasurement(
            "Today 06:55",
            "December 2026",
            fields={"chronological_age_years": displayed},
        )
    )

    assert measurement.values["chronological_age_years"] == expected
    assert "chronological_age_years" not in measurement.unread_fields


def test_physiological_age_comes_from_the_bubble_not_the_chronological_value() -> None:
    measurement = only_measurement(
        FakeMeasurement(
            "Today 06:55",
            "December 2026",
            fields={
                "physiological_age_years": "38",
                "chronological_age_years": "41",
            },
        )
    )

    assert measurement.values["physiological_age_years"] == "38"
    assert measurement.values["chronological_age_years"] == "41"


def test_quality_keeps_the_displayed_case() -> None:
    measurement = only_measurement(
        FakeMeasurement(
            "Today 06:55",
            "December 2026",
            fields={"measurement_quality": "Excellent"},
        )
    )

    assert measurement.values["measurement_quality"] == "Excellent"


# -- mood --------------------------------------------------------------


def test_mood_with_text_is_preserved_verbatim() -> None:
    measurement = only_measurement(
        FakeMeasurement(
            "Today 06:55",
            "December 2026",
            mood_text="Synthetic, mood text",
        )
    )

    assert measurement.values["mood_text"] == "Synthetic, mood text"
    assert "mood_text" not in measurement.unread_fields


def test_mood_text_preserves_internal_whitespace_apostrophes_and_commas() -> None:
    text = "  L'umore: calmo,\n  ma un po' stanco  "
    measurement = only_measurement(
        FakeMeasurement(
            "Today 06:55",
            "December 2026",
            mood_text=text,
        )
    )

    assert measurement.values["mood_text"] == "L'umore: calmo,\n  ma un po' stanco"


def test_empty_mood_with_the_label_present_is_valid() -> None:
    measurement = only_measurement(
        FakeMeasurement("Today 06:55", "December 2026", mood_text="")
    )

    assert measurement.values["mood_text"] == ""
    assert "mood_text" not in measurement.unread_fields


def test_missing_mood_label_goes_to_unread_fields() -> None:
    phone = FakePhone(
        [FakeMeasurement("Today 06:55", "December 2026", mood_present=False)]
    )

    result = reader(phone).read()

    assert len(result.measurements) == 1
    measurement = result.measurements[0]
    assert "mood_text" in measurement.unread_fields
    assert any("mood_text" in warning for warning in result.warnings)


# -- optional fields ---------------------------------------------------


def test_missing_optional_field_is_unread_and_warned() -> None:
    phone = FakePhone(
        [
            FakeMeasurement(
                "Today 06:55", "December 2026", omit_fields={"sdnn_ms"}
            )
        ]
    )

    result = reader(phone).read()

    measurement = result.measurements[0]
    assert measurement.unread_fields == ("sdnn_ms",)
    assert measurement.values["sdnn_ms"] == ""
    assert any("sdnn_ms" in warning for warning in result.warnings)


def test_unreadable_optional_value_is_unread_and_warned() -> None:
    phone = FakePhone(
        [
            FakeMeasurement(
                "Today 06:55",
                "December 2026",
                fields={"sdnn_ms": "not a number"},
            )
        ]
    )

    result = reader(phone).read()

    measurement = result.measurements[0]
    assert "sdnn_ms" in measurement.unread_fields
    assert measurement.values["sdnn_ms"] == ""
    assert any("sdnn_ms" in warning for warning in result.warnings)


def test_all_optional_fields_missing_still_produces_a_core_complete_row() -> None:
    phone = FakePhone(
        [
            FakeMeasurement(
                "Today 06:55",
                "December 2026",
                mood_present=False,
                omit_fields=set(UNREADABLE_COLUMNS),
            )
        ]
    )

    result = reader(phone).read()

    assert len(result.measurements) == 1
    measurement = result.measurements[0]
    assert measurement.core_complete
    assert measurement.unread_fields == UNREADABLE_COLUMNS
    assert result.problems == []


# -- core fields and failures -----------------------------------------


def test_missing_core_field_skips_only_that_measurement() -> None:
    phone = FakePhone(
        [
            FakeMeasurement(
                "Today 06:55",
                "December 2026",
                omit_fields={"heart_rate_bpm"},
            ),
            FakeMeasurement("Sat 28.11. 07:24", "November 2026", percent=63),
        ]
    )

    result = reader(phone).read()

    assert [m.measured_at for m in result.measurements] == [
        "2026-11-28T07:24:00+01:00"
    ]
    assert len(result.problems) == 1
    assert "heart rate" in result.problems[0].lower()
    assert any("heart rate" in warning.lower() for warning in result.warnings)


def test_unreadable_core_field_skips_the_measurement() -> None:
    phone = FakePhone(
        [
            FakeMeasurement(
                "Today 06:55",
                "December 2026",
                fields={"rmssd_ms": "n/a"},
            )
        ]
    )

    result = reader(phone).read()

    assert result.measurements == []
    assert len(result.problems) == 1
    assert "rmssd" in result.problems[0].lower()


# -- opening, header checks, back and resume --------------------------


def test_wrong_detail_header_is_retried_once_then_read() -> None:
    phone = FakePhone(
        [
            FakeMeasurement(
                "Today 06:55",
                "December 2026",
                detail_headers=["WRONG", "TODAY"],
            )
        ]
    )

    result = reader(phone).read()

    assert len(result.measurements) == 1
    assert result.measurements[0].measured_at == "2026-12-01T06:55:00+01:00"
    assert any("header" in warning.lower() for warning in result.warnings)


def test_wrong_detail_header_twice_skips_with_a_problem_and_continues() -> None:
    phone = FakePhone(
        [
            FakeMeasurement(
                "Today 06:55",
                "December 2026",
                detail_headers=["WRONG", "WRONG"],
            ),
            FakeMeasurement("Sat 28.11. 07:24", "November 2026", percent=63),
        ]
    )

    result = reader(phone).read()

    assert [m.measured_at for m in result.measurements] == [
        "2026-11-28T07:24:00+01:00"
    ]
    assert len(result.problems) == 1
    assert "header" in result.problems[0].lower()


def test_detail_that_does_not_open_is_retried_once_then_skipped() -> None:
    phone = FakePhone(
        [
            FakeMeasurement(
                "Today 06:55", "December 2026", open_failures=2
            ),
            FakeMeasurement("Sat 28.11. 07:24", "November 2026", percent=63),
        ]
    )

    result = reader(phone).read()

    assert [m.measured_at for m in result.measurements] == [
        "2026-11-28T07:24:00+01:00"
    ]
    assert len(result.problems) == 1


def test_detail_without_result_returns_to_the_list_before_retrying() -> None:
    phone = FakePhone(
        [FakeMeasurement("Today 06:55", "December 2026")],
        broken_open_attempts=1,
    )

    result = reader(phone).read()

    assert len(result.measurements) == 1
    assert result.problems == []
    assert any("RESULT" in warning for warning in result.warnings)
    assert phone.screen == "history"


def test_detail_without_result_twice_skips_with_a_problem_and_continues() -> None:
    phone = FakePhone(
        [
            FakeMeasurement("Today 06:55", "December 2026"),
            FakeMeasurement("Sat 28.11. 07:24", "November 2026", percent=63),
        ],
        broken_open_attempts=2,
    )

    result = reader(phone).read()

    assert [m.measured_at for m in result.measurements] == [
        "2026-11-28T07:24:00+01:00"
    ]
    assert len(result.problems) == 1
    assert "RESULT" in result.problems[0]
    assert phone.screen == "history"


def test_failed_back_is_fatal() -> None:
    phone = FakePhone(
        [FakeMeasurement("Today 06:55", "December 2026")],
        back_failures=1,
    )

    with pytest.raises(PhoneError, match="back|History|usable"):
        reader(phone).read()


def test_list_unusable_after_back_is_fatal() -> None:
    phone = FakePhone(
        [FakeMeasurement("Today 06:55", "December 2026")],
        break_list_after_back=True,
    )

    with pytest.raises(PhoneError, match="History|usable"):
        reader(phone).read()


def test_list_reset_to_top_after_back_resumes_without_duplicates() -> None:
    measurements = [
        FakeMeasurement(
            ["Sat 28.11.", "Fri 27.11.", "Thu 26.11.", "Wed 25.11.", "Tue 24.11."][
                index
            ]
            + f" {6 + index:02d}:15",
            "November 2026",
        )
        for index in range(5)
    ]
    phone = FakePhone(
        measurements,
        viewport=(0, 350, 720, 600),
        reset_on_back=True,
    )

    result = reader(phone).read()

    assert len(result.measurements) == 5
    assert len({m.utc_instant for m in result.measurements}) == 5


def test_duplicate_field_value_keeps_the_first_and_warns() -> None:
    phone = FakePhone(
        [
            FakeMeasurement(
                "Today 06:55",
                "December 2026",
                frame_overrides={1: {"mean_rr_ms": "999.99 ms"}},
            )
        ]
    )

    result = reader(phone).read()

    assert result.measurements[0].values["mean_rr_ms"] == "824.18"
    assert any(
        "different value" in warning.lower() for warning in result.warnings
    )


def test_existing_partial_row_fills_only_the_unread_columns() -> None:
    measurement = FakeMeasurement("Today 06:55", "December 2026")
    phone = FakePhone([measurement])
    first = reader(phone).read().measurements[0]
    partial = Measurement(
        values={**first.values, "sdnn_ms": "", "mood_text": ""},
        unread_fields=("sdnn_ms", "mood_text"),
    )

    measurement.fields = {
        "heart_rate_bpm": "99 bpm",
        "sdnn_ms": "99.99 ms",
    }
    measurement.mood_text = "Another synthetic mood"
    phone.screen = "home"
    phone.history_offset = 0
    phone.taps.clear()

    result = reader(phone, existing={first.utc_instant: partial}).read()

    assert len(result.measurements) == 1
    updated = result.measurements[0]
    assert updated.values["heart_rate_bpm"] == "71"
    assert updated.values["sdnn_ms"] == "99.99"
    assert updated.values["mood_text"] == "Another synthetic mood"
    assert updated.unread_fields == ()
    assert phone.tap_centers.count((360, 477)) == 1


def test_existing_partial_row_clears_unread_mood_when_no_face_is_selected() -> None:
    measurement = FakeMeasurement("Today 06:55", "December 2026")
    phone = FakePhone([measurement])
    first = reader(phone).read().measurements[0]
    partial = Measurement(
        values={**first.values, "mood_text": ""},
        unread_fields=("mood_text",),
    )
    phone.screen = "home"
    phone.history_offset = 0

    result = reader(phone, existing={first.utc_instant: partial}).read()

    assert len(result.measurements) == 1
    assert result.measurements[0].values["mood_text"] == ""
    assert result.measurements[0].unread_fields == ()


def test_existing_partial_row_keeps_unread_fields_that_are_still_missing() -> None:
    measurement = FakeMeasurement(
        "Today 06:55", "December 2026", omit_fields={"sdnn_ms"}
    )
    phone = FakePhone([measurement])
    first = reader(phone).read().measurements[0]
    partial = Measurement(
        values={**first.values, "sdnn_ms": ""},
        unread_fields=("sdnn_ms",),
    )
    phone.screen = "home"
    phone.history_offset = 0

    result = reader(phone, existing={first.utc_instant: partial}).read()

    assert len(result.measurements) == 1
    assert result.measurements[0].unread_fields == ("sdnn_ms",)
