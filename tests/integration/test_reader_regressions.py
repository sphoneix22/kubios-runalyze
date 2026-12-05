"""Regression tests over the synthetic Kubios fixture versions and UI anchors."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from kubios_runalyze import selectors
from kubios_runalyze.errors import PhoneError
from tests.support.fake_phone import FakeMeasurement, FakePhone
from tests.support.reader_helpers import reader

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "kubios"
VERSIONS = sorted(path for path in FIXTURES.iterdir() if path.is_dir())
REQUIRED_MANIFEST_KEYS = {
    "app_version",
    "version_code",
    "android",
    "resolution",
    "density_dpi",
    "locale",
    "timezone",
    "captured_at",
    "notes",
}


def load(version: Path, name: str) -> str:
    return (version / name).read_text(encoding="utf-8")


def history_document(version: Path) -> selectors.UiDocument:
    return selectors.parse_dump(load(version, "history_daily.xml"))


# -- fixture set and manifest -----------------------------------------


def test_every_fixture_version_has_a_complete_manifest() -> None:
    assert VERSIONS, "at least one Kubios fixture version is required"
    for version in VERSIONS:
        manifest = json.loads(load(version, "manifest.json"))
        assert REQUIRED_MANIFEST_KEYS <= set(manifest)
        assert manifest["app_version"] == version.name
        assert manifest["timezone"] == "Europe/Rome"
        assert "synthetic" in manifest["device"]


def test_every_fixture_file_is_exercised() -> None:
    expected = {
        "home.xml",
        "history_daily.xml",
        "history_full.xml",
        "history_repeated.xml",
        "history_empty.xml",
        "history_viewport.xml",
        "detail_today_top.xml",
        "detail_today_bottom.xml",
        "detail_today_imageonly_back.xml",
        "detail_yesterday.xml",
        "detail_dated.xml",
        "detail_mood_selected.xml",
        "detail_mood_empty.xml",
        "detail_mood_missing.xml",
        "login.xml",
        "dump_empty.xml",
        "dump_broken.xml",
        "manifest.json",
    }
    for version in VERSIONS:
        assert expected <= {path.name for path in version.iterdir()}


def test_home_fixture_exposes_the_bottom_navigation() -> None:
    document = selectors.parse_dump(load(VERSIONS[0], "home.xml"))

    assert document.package == selectors.KUBIOS_PACKAGE
    assert selectors.find_navigation_target(document, "History") is not None
    assert selectors.find_filter_switch(document) is None


# -- History fixtures --------------------------------------------------


def test_daily_history_fixture_structure() -> None:
    document = history_document(VERSIONS[0])

    assert document.package == selectors.KUBIOS_PACKAGE
    rows = selectors.history_rows(document)
    labels = [selectors.parse_history_row(row.content_desc)[0] for row in rows]
    assert labels == [
        "Today 06:55",
        "Yesterday 07:21",
        "Sun 29.11. 08:25",
        "Sat 28.11. 07:24",
    ]
    headers = [header.label for header in selectors.group_headers(document)]
    assert headers == ["December 2026", "November 2026"]
    switch = selectors.find_filter_switch(document)
    assert switch is not None
    assert selectors.filter_is_checked(switch) is True
    assert selectors.find_readiness_tab(document) is not None
    assert selectors.find_scrollable(document) is not None


def test_full_and_repeated_history_fixtures_expose_the_unfiltered_list() -> None:
    for name in ("history_full.xml", "history_repeated.xml"):
        document = selectors.parse_dump(load(VERSIONS[0], name))
        switch = selectors.find_filter_switch(document)
        assert switch is not None
        assert selectors.filter_is_checked(switch) is False
        rows = selectors.history_rows(document)
        assert len(rows) >= 5
        assert any("Today 18:10" in row.content_desc for row in rows)


def test_empty_history_fixture_is_valid_but_has_no_rows() -> None:
    document = selectors.parse_dump(load(VERSIONS[0], "history_empty.xml"))

    assert selectors.history_rows(document) == []
    assert selectors.group_headers(document) == []
    assert selectors.find_filter_switch(document) is not None


def test_filter_switch_is_not_guessed_when_its_description_changes() -> None:
    xml = load(VERSIONS[0], "history_daily.xml").replace(
        "Daily measurements only, Showing only the daily measurements used "
        "for readiness and trends",
        "Localized filter label",
    )
    document = selectors.parse_dump(xml)

    assert selectors.find_filter_switch(document) is None


def test_filter_switch_inside_the_scrollable_is_not_a_history_row() -> None:
    # Some real layouts place the filter control inside the scrollable, where
    # the generic clickable-row candidate scan would otherwise see it.
    xml = load(VERSIONS[0], "history_daily.xml").replace(
        'bounds="[590,255][700,325]"', 'bounds="[590,380][700,450]"'
    )
    document = selectors.parse_dump(xml)

    candidates = selectors.history_row_candidates(document)
    assert all(
        "Daily measurements only" not in node.content_desc for node in candidates
    )
    assert len(selectors.history_rows(document)) == 4


def test_viewport_fixture_contains_partially_visible_edge_rows() -> None:
    document = selectors.parse_dump(load(VERSIONS[0], "history_viewport.xml"))
    container = selectors.find_scrollable(document)
    assert container is not None and container.bounds is not None
    rows = selectors.history_rows(document)
    assert len(rows) >= 2
    assert any(
        row.bounds.top < container.bounds.top or row.bounds.bottom > container.bounds.bottom
        for row in rows
    )


# -- detail, mood and back-button fixtures ----------------------------


def test_detail_fixtures_cover_the_top_and_the_bottom_of_the_page() -> None:
    top = selectors.extract_detail_fields(
        selectors.parse_dump(load(VERSIONS[0], "detail_today_top.xml"))
    )
    bottom = selectors.extract_detail_fields(
        selectors.parse_dump(load(VERSIONS[0], "detail_today_bottom.xml"))
    )

    assert "heart_rate_bpm" in top
    assert "rmssd_ms" in top
    assert "heart_rate_bpm" not in bottom
    assert "measurement_quality" in bottom
    assert "mood_text" in bottom
    merged = {**top, **bottom}
    assert merged["heart_rate_bpm"] == "68 bpm"
    assert merged["measurement_quality"] == "GOOD"


def test_heart_rate_and_rmssd_are_only_read_under_resting_hrv() -> None:
    xml = load(VERSIONS[0], "detail_today_top.xml")
    root = ET.fromstring(xml)
    resting = next(
        node
        for node in root.iter("node")
        if " ".join((node.get("text") or "").split()) == "RESTING HRV"
    )
    parent = next(
        node for node in root.iter("node") if resting in list(node.findall("node"))
    )
    placeholder_label = ET.Element(
        "node",
        {
            "text": "Heart rate",
            "class": "android.widget.TextView",
            "package": selectors.KUBIOS_PACKAGE,
            "bounds": "[20,450][220,486]",
            "clickable": "false",
        },
    )
    placeholder_value = ET.Element(
        "node",
        {
            "text": "00 bpm",
            "class": "android.widget.TextView",
            "package": selectors.KUBIOS_PACKAGE,
            "bounds": "[240,450][520,489]",
            "clickable": "false",
        },
    )
    parent.insert(list(parent).index(resting), placeholder_value)
    parent.insert(list(parent).index(resting), placeholder_label)
    fields = selectors.extract_detail_fields(
        selectors.parse_dump(ET.tostring(root, encoding="unicode"))
    )
    assert fields["heart_rate_bpm"] == "68 bpm"
    assert fields["rmssd_ms"] == "51 ms"

    parent.remove(resting)
    without_section = selectors.extract_detail_fields(
        selectors.parse_dump(ET.tostring(root, encoding="unicode"))
    )
    assert "heart_rate_bpm" not in without_section
    assert "rmssd_ms" not in without_section


def test_detail_header_accepts_a_single_digit_day() -> None:
    xml = (
        '<hierarchy rotation="0">'
        '<node text="Tue 1.12." class="android.widget.TextView" '
        'package="com.kubioshrvapp" bounds="[300,280][418,319]" />'
        "</hierarchy>"
    )

    document = selectors.parse_dump(xml)

    assert selectors.detail_header(document) == "Tue 1.12."


def test_detail_fixtures_carry_today_yesterday_and_dated_headers() -> None:
    documents = {
        "detail_today_top.xml": "TODAY",
        "detail_yesterday.xml": "YESTERDAY",
        "detail_dated.xml": "Sun 29.11.",
    }
    for name, expected in documents.items():
        document = selectors.parse_dump(load(VERSIONS[0], name))
        assert selectors.is_result_screen(document)
        assert selectors.detail_header(document) == expected
        assert selectors.find_back_button(document) is not None


def _append_to_parent_of(xml: str, label: str, *extra: dict[str, str]) -> str:
    root = ET.fromstring(xml)
    target = next(
        node
        for node in root.iter("node")
        if " ".join((node.get("text") or "").split()) == label
    )
    parent = next(
        node for node in root.iter() if target in list(node.findall("node"))
    )
    for attributes in extra:
        parent.append(
            ET.Element(
                "node",
                {
                    "class": "android.widget.TextView",
                    "package": selectors.KUBIOS_PACKAGE,
                    "clickable": "false",
                    **attributes,
                },
            )
        )
    return ET.tostring(root, encoding="unicode")


def test_bubble_must_stay_inside_the_content_row() -> None:
    # A number above the PNS label but outside the content area is not a bubble.
    xml = _append_to_parent_of(
        load(VERSIONS[0], "detail_today_top.xml"),
        "PNS index",
        {"text": "99", "bounds": "[760,700][860,780]"},
    )

    fields = selectors.extract_detail_fields(selectors.parse_dump(xml))

    assert fields["pns_index"] == "0.31"


def test_tall_number_above_a_bubble_label_is_ignored() -> None:
    # Bubble text is about as tall as the label; a taller node is another row.
    xml = _append_to_parent_of(
        load(VERSIONS[0], "detail_today_top.xml"),
        "PNS index",
        {"text": "99", "bounds": "[500,700][600,780]"},
    )

    fields = selectors.extract_detail_fields(selectors.parse_dump(xml))

    assert fields["pns_index"] == "0.31"


def test_positive_sns_bubble_is_read_to_the_right_of_the_zero_mark() -> None:
    # Real-device geometry: a positive SNS bubble sits well to the right of
    # the ``0`` reference, over the bar, not over the label text.
    xml = (
        '<hierarchy rotation="0">'
        '<node class="android.view.ViewGroup" package="com.kubioshrvapp" '
        'bounds="[20,169][700,1610]">'
        '<node text="SNS index" class="android.widget.TextView" '
        'package="com.kubioshrvapp" bounds="[20,885][137,921]" />'
        '<node text="0" class="android.widget.TextView" '
        'package="com.kubioshrvapp" bounds="[352,885][367,921]" />'
        '<node text="0.73" class="android.widget.TextView" '
        'package="com.kubioshrvapp" bounds="[409,817][454,856]" />'
        "</node>"
        "</hierarchy>"
    )

    fields = selectors.extract_detail_fields(selectors.parse_dump(xml))

    assert fields["sns_index"] == "0.73"


def test_physiological_age_bubble_is_centred_over_the_bar() -> None:
    # Real-device geometry from ticket 01: the label is left-aligned, the
    # chronological value is on the same row, and the bubble sits over the bar
    # without overlapping the label text itself.
    xml = (
        '<hierarchy rotation="0">'
        '<node text="Physiological age" class="android.widget.TextView" '
        'package="com.kubioshrvapp" bounds="[27,1048][228,1084]" />'
        '<node text="-" class="android.widget.TextView" '
        'package="com.kubioshrvapp" bounds="[356,1048][363,1084]" />'
        '<node text="30" class="android.widget.TextView" '
        'package="com.kubioshrvapp" bounds="[360,980][405,1019]" />'
        "</hierarchy>"
    )

    fields = selectors.extract_detail_fields(selectors.parse_dump(xml))

    assert fields["physiological_age_years"] == "30"
    assert fields["chronological_age_years"] == "-"


def test_physiological_age_ignores_the_chronological_setup_link() -> None:
    # Real-device geometry: ``-`` and the setup link share the age row; only
    # the bubble above it is the physiological age.
    xml = (
        '<hierarchy rotation="0">'
        '<node class="android.view.ViewGroup" package="com.kubioshrvapp" '
        'bounds="[20,169][700,1610]">'
        '<node text="Physiological age" class="android.widget.TextView" '
        'package="com.kubioshrvapp" bounds="[20,1005][221,1041]" />'
        '<node text="-" class="android.widget.TextView" '
        'package="com.kubioshrvapp" bounds="[356,1005][363,1041]" />'
        '<node text="Set your chronol. age" class="android.widget.TextView" '
        'package="com.kubioshrvapp" bounds="[456,1005][699,1041]" />'
        '<node text="36" class="android.widget.TextView" '
        'package="com.kubioshrvapp" bounds="[360,937][405,976]" />'
        "</node>"
        "</hierarchy>"
    )

    fields = selectors.extract_detail_fields(selectors.parse_dump(xml))

    assert fields["physiological_age_years"] == "36"
    assert fields["chronological_age_years"] == "Set your chronol. age"


def _detail_scroll_frame(include_bubble: bool) -> str:
    bubble_node = (
        '<node text="36" class="android.widget.TextView" '
        'package="com.kubioshrvapp" bounds="[360,937][405,976]" />'
        if include_bubble
        else ""
    )
    return (
        '<hierarchy rotation="0">'
        '<node class="android.widget.FrameLayout" package="com.kubioshrvapp" '
        'bounds="[0,0][720,1610]">'
        '<node class="android.widget.ImageButton" content-desc="Torna indietro" '
        'package="com.kubioshrvapp" clickable="true" bounds="[0,80][96,176]" />'
        '<node text="RESULT" class="android.widget.TextView" '
        'package="com.kubioshrvapp" bounds="[96,80][300,176]" />'
        '<node class="android.widget.ScrollView" package="com.kubioshrvapp" '
        'scrollable="true" bounds="[0,176][720,1610]">'
        f"{bubble_node}"
        '<node text="Physiological age" class="android.widget.TextView" '
        'package="com.kubioshrvapp" bounds="[20,1005][221,1041]" />'
        '<node text="-" class="android.widget.TextView" '
        'package="com.kubioshrvapp" bounds="[356,1005][363,1041]" />'
        "</node>"
        "</node>"
        "</hierarchy>"
    )


def test_bubble_clipped_on_the_first_page_is_filled_from_the_next_page() -> None:
    phone = FakePhone(
        next_dumps=[_detail_scroll_frame(True), _detail_scroll_frame(True)]
    )
    reader_instance = reader(phone, monotonic=lambda: 0.0)
    document = selectors.parse_dump(_detail_scroll_frame(False))

    fields = reader_instance._scroll_detail(document)

    assert fields is not None
    assert fields["physiological_age_years"] == "36"
    assert reader_instance._warnings == []


def test_mood_fixtures_cover_selected_empty_and_missing() -> None:
    selected = selectors.extract_detail_fields(
        selectors.parse_dump(load(VERSIONS[0], "detail_mood_selected.xml"))
    )
    empty = selectors.extract_detail_fields(
        selectors.parse_dump(load(VERSIONS[0], "detail_mood_empty.xml"))
    )
    missing = selectors.extract_detail_fields(
        selectors.parse_dump(load(VERSIONS[0], "detail_mood_missing.xml"))
    )

    assert selected["mood_text"] == "Calm, good readiness"
    assert empty["mood_text"] == ""
    assert "mood_text" not in missing


def test_image_button_back_fixture_has_no_content_desc() -> None:
    document = selectors.parse_dump(
        load(VERSIONS[0], "detail_today_imageonly_back.xml")
    )

    assert "Torna indietro" not in load(
        VERSIONS[0], "detail_today_imageonly_back.xml"
    )
    back = selectors.find_back_button(document)
    assert back is not None
    assert back.class_name.endswith("ImageButton")


def test_login_and_broken_dump_fixtures() -> None:
    login = selectors.parse_dump(load(VERSIONS[0], "login.xml"))
    assert selectors.looks_like_login(login)

    with pytest.raises(PhoneError):
        selectors.parse_dump(load(VERSIONS[0], "dump_empty.xml"))
    with pytest.raises(PhoneError):
        selectors.parse_dump(load(VERSIONS[0], "dump_broken.xml"))


# -- no hardcoded coordinates -----------------------------------------


def test_every_tap_is_the_centre_of_a_rendered_node() -> None:
    version = VERSIONS[0]
    document = history_document(version)
    history_centres = {
        row.bounds.center for row in selectors.history_rows(document)
    }
    switch = selectors.find_filter_switch(document)
    assert switch is not None and switch.bounds is not None

    detail = selectors.parse_dump(load(version, "detail_today_top.xml"))
    back = selectors.find_back_button(detail)
    assert back is not None and back.bounds is not None

    measurements = [
        FakeMeasurement("Today 06:55", "December 2026", percent=64),
        FakeMeasurement("Yesterday 07:21", "November 2026", percent=72),
        FakeMeasurement("Sun 29.11. 08:25", "November 2026", percent=72),
        FakeMeasurement("Sat 28.11. 07:24", "November 2026", percent=59),
    ]
    phone = FakePhone(measurements, filter_checked=False)

    reader(phone).read()

    assert switch.bounds.center in phone.tap_centers
    assert back.bounds.center in phone.tap_centers
    for centre in history_centres:
        assert centre in phone.tap_centers


# -- header recovery ---------------------------------------------------


def _drop_group_headers(xml: str) -> str:
    root = ET.fromstring(xml)
    for parent in root.iter():
        for child in list(parent.findall("node")):
            text = " ".join((child.get("text") or "").split())
            parts = text.split()
            if (
                child.get("clickable") != "true"
                and len(parts) == 2
                and parts[0].isalpha()
                and parts[1].isdigit()
                and len(parts[1]) == 4
            ):
                parent.remove(child)
    return ET.tostring(root, encoding="unicode")


def test_a_row_without_any_group_header_fails_after_five_reveals() -> None:
    version = VERSIONS[0]
    headerless = _drop_group_headers(load(version, "history_daily.xml"))
    phone = FakePhone(
        [
            FakeMeasurement("Today 06:55", "December 2026", percent=64),
            FakeMeasurement("Yesterday 07:21", "November 2026", percent=72),
        ],
        screen="history",
        next_dumps=[headerless] * 30,
    )

    with pytest.raises(PhoneError, match="header|swipes"):
        reader(phone).read()
