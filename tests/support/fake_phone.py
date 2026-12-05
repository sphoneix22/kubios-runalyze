"""A scripted, stateful phone double for reader integration tests.

The fake renders synthetic but structurally faithful Kubios screens: a Home
screen with the bottom navigation bar, the ``History -> Readiness`` list with
its daily filter, and the ``RESULT`` detail scroll view.  It records every
input event and can simulate dump failures, wrong detail headers, missing rows
and a phone that stays locked or asleep.

No test data in this module is real: labels, values and identifiers are
invented.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from kubios_runalyze.phone import AdbDevice, AppInfo, MdnsService, PhoneClockRaw

PACKAGE = "com.kubioshrvapp"
SERIAL = "FAKE0000000001"
COMPONENT = f"{PACKAGE}/.MainActivity"
SCREEN_WIDTH = 720
SCREEN_HEIGHT = 1610

NAV_BAR_TOP = 1460
HISTORY_NAV_BOUNDS = (360, NAV_BAR_TOP, 540, SCREEN_HEIGHT)
READINESS_TAB_BOUNDS = (0, 150, 360, 240)
CUSTOM_TAB_BOUNDS = (360, 150, 720, 240)
FILTER_SWITCH_BOUNDS = (590, 255, 700, 325)
FILTER_CONTAINER_BOUNDS = (20, 245, 700, 335)
HISTORY_VIEWPORT = (0, 350, SCREEN_WIDTH, 1450)
DETAIL_VIEWPORT_TOP = 176
BACK_BUTTON_BOUNDS = (0, 80, 96, 176)

FILTER_CHECKED_DESC = (
    "Daily measurements only, Showing only the daily measurements used for "
    "readiness and trends"
)
FILTER_UNCHECKED_DESC = (
    "Daily measurements only, Showing full measurement history, including "
    "repeated measurements."
)

DEFAULT_DETAIL_FIELDS: dict[str, str] = {
    "heart_rate_bpm": "71 bpm",
    "rmssd_ms": "49 ms",
    "pns_index": "0.27",
    "sns_index": "-0.18",
    "physiological_age_years": "35",
    "chronological_age_years": "-",
    "mean_rr_ms": "824.18 ms",
    "sdnn_ms": "60.33 ms",
    "sd1_ms": "30.47 ms",
    "sd2_ms": "74.2 ms",
    "stress_index": "7.91",
    "respiratory_rate_breaths_per_min": "12.6 breaths/min",
    "lf_power_ms2": "2190.87 ms\u00b2",
    "hf_power_ms2": "598.42 ms\u00b2",
    "lf_power_nu_percent": "78.55 %",
    "hf_power_nu_percent": "21.45 %",
    "lf_hf_ratio": "3.66",
    "measurement_quality": "GOOD",
}


def _header_for(label: str) -> str:
    text = " ".join(label.split())
    if text.lower().startswith("today "):
        return "TODAY"
    if text.lower().startswith("yesterday "):
        return "YESTERDAY"
    return " ".join(text.split()[:2])


@dataclass
class FakeMeasurement:
    """One History row and the detail page it opens."""

    label: str
    header: str
    category: str = "Normal readiness"
    percent: int = 61
    daily: bool = True
    fields: dict[str, str] = field(default_factory=dict)
    mood_present: bool = True
    mood_text: str = ""
    detail_headers: list[str] | None = None
    open_failures: int = 0
    raw_content_desc: str | None = None
    frame_overrides: dict[int, dict[str, str]] = field(default_factory=dict)
    omit_fields: set[str] = field(default_factory=set)

    @property
    def content_desc(self) -> str:
        if self.raw_content_desc is not None:
            return self.raw_content_desc
        return f"{self.label}, {self.category} / , {self.percent}%"

    def resolved_fields(self) -> dict[str, str]:
        merged = dict(DEFAULT_DETAIL_FIELDS)
        merged.update(self.fields)
        for column in self.omit_fields:
            merged.pop(column, None)
        return merged

    def next_detail_header(self) -> str:
        if self.detail_headers:
            if len(self.detail_headers) == 1:
                return self.detail_headers[0]
            return self.detail_headers.pop(0)
        return _header_for(self.label)


@dataclass(frozen=True)
class Tap:
    x: int
    y: int


@dataclass(frozen=True)
class Swipe:
    x1: int
    y1: int
    x2: int
    y2: int
    duration_ms: int


def _attr(parent: ET.Element, node: ET.Element, name: str, value: object) -> None:
    node.set(name, str(value))


def make_node(
    parent: ET.Element,
    *,
    cls: str,
    bounds: tuple[int, int, int, int] | None,
    text: str = "",
    content_desc: str = "",
    clickable: bool = False,
    scrollable: bool = False,
    checkable: bool = False,
    checked: bool = False,
    selected: bool = False,
    resource_id: str = "",
    package: str = PACKAGE,
) -> ET.Element:
    node = ET.SubElement(parent, "node")
    index = len(parent.findall("node")) - 1
    attributes = {
        "index": index,
        "text": text,
        "resource-id": resource_id,
        "class": cls,
        "package": package,
        "content-desc": content_desc,
        "checkable": str(checkable).lower(),
        "checked": str(checked).lower(),
        "clickable": str(clickable).lower(),
        "enabled": "true",
        "focusable": "false",
        "focused": "false",
        "scrollable": str(scrollable).lower(),
        "long-clickable": "false",
        "password": "false",
        "selected": str(selected).lower(),
    }
    if bounds is not None:
        attributes["bounds"] = (
            f"[{bounds[0]},{bounds[1]}][{bounds[2]},{bounds[3]}]"
        )
    for name, value in attributes.items():
        node.set(name, str(value))
    return node


class FakePhone:
    """Phone protocol implementation driven by a small Kobios screen model."""

    def __init__(
        self,
        measurements: Sequence[FakeMeasurement] | None = None,
        *,
        screen: str = "home",
        filter_checked: bool = True,
        clock: PhoneClockRaw | None = None,
        version: AppInfo | None = AppInfo("1.8.14", "1000001"),
        serial: str = SERIAL,
        reset_on_back: bool = False,
        back_failures: int = 0,
        break_list_after_back: bool = False,
        broken_open_attempts: int = 0,
        wake_failures: int = 0,
        screen_on: bool = True,
        keyguard: bool | None = False,
        resolve_component: str | None = COMPONENT,
        next_dumps: Iterable[str | Exception] | None = None,
        viewport: tuple[int, int, int, int] = HISTORY_VIEWPORT,
        app_version_error: Exception | None = None,
        filter_visible: bool = True,
        filter_hidden_when_scrolled: bool = False,
        hide_filter_after_detail: bool = False,
        readiness_selected: bool = True,
        reset_filter_on_start: bool = False,
        fail_filter_toggles: set[int] | None = None,
    ) -> None:
        self.measurements = list(measurements or [])
        self.screen = screen
        self.start_screen = screen
        self.filter_checked = filter_checked
        self.filter_visible = filter_visible
        self.filter_hidden_when_scrolled = filter_hidden_when_scrolled
        self.hide_filter_after_detail = hide_filter_after_detail
        self.readiness_selected = readiness_selected
        self.reset_filter_on_start = reset_filter_on_start
        self.fail_filter_toggles = set(fail_filter_toggles or ())
        self.filter_toggle_count = 0
        self.clock = clock or PhoneClockRaw(
            date_output="2026-12-01T21:02:03+0100", zone="Europe/Rome"
        )
        self.version = version
        self.serial = serial
        self.reset_on_back = reset_on_back
        self.back_failures = back_failures
        self.break_list_after_back = break_list_after_back
        self.broken_open_attempts = broken_open_attempts
        self.broken_detail = False
        self.wake_failures = wake_failures
        self.screen_on = screen_on
        self.keyguard = keyguard
        self.resolve_component = resolve_component
        self.viewport = viewport
        self.app_version_error = app_version_error
        self._next_dumps: list[str | Exception] = list(next_dumps or [])

        self.history_offset = 0
        self.detail_offset = 0
        self.active_detail: FakeMeasurement | None = None
        self.active_detail_header = ""
        self._detail_dump_count = 0

        self.taps: list[Tap] = []
        self.swipes: list[Swipe] = []
        self.dumps: list[str] = []
        self.wake_calls = 0
        self.force_stopped: list[str] = []
        self.started_with: list[str] = []
        self.serial_selected: list[str] = []
        self.sleeps: list[float] = []

    # -- Phone protocol -------------------------------------------------
    def list_devices(self) -> list[AdbDevice]:
        return [AdbDevice(serial=self.serial, state="device", model="FakePhone")]

    def mdns_services(self) -> list[MdnsService]:
        return []

    def connect(self, serial: str) -> AdbDevice | None:
        return None

    def set_serial(self, serial: str) -> None:
        self.serial_selected.append(serial)

    def dump_ui(self) -> str:
        if self._next_dumps:
            item = self._next_dumps.pop(0)
            if isinstance(item, Exception):
                raise item
            self.dumps.append(item)
            return item
        xml = self._render()
        if self.screen == "detail":
            self._detail_dump_count += 1
        self.dumps.append(xml)
        return xml

    def tap(self, x: int, y: int) -> None:
        self.taps.append(Tap(x, y))
        self._handle_tap(x, y)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int) -> None:
        self.swipes.append(Swipe(x1, y1, x2, y2, duration_ms))
        self._handle_swipe(y1, y2)

    def wake(self) -> None:
        self.wake_calls += 1
        if self.wake_failures > 0:
            self.wake_failures -= 1
            return
        self.screen_on = True

    def is_screen_on(self) -> bool:
        return self.screen_on

    def is_keyguard_active(self) -> bool | None:
        return self.keyguard

    def read_clock(self) -> PhoneClockRaw:
        return self.clock

    def app_version(self, package: str) -> AppInfo:
        if self.app_version_error is not None:
            raise self.app_version_error
        return self.version or AppInfo()

    def force_stop(self, package: str) -> None:
        self.force_stopped.append(package)
        self.screen = self.start_screen
        self.history_offset = 0
        self.detail_offset = 0
        self.active_detail = None
        self.broken_detail = False
        if self.reset_filter_on_start:
            self.filter_checked = True

    def resolve_activity(self, package: str) -> str | None:
        return self.resolve_component

    def start_app(self, component: str) -> None:
        self.started_with.append(component)
        self.screen = self.start_screen
        self.history_offset = 0
        self.detail_offset = 0
        self.active_detail = None
        self.broken_detail = False
        if self.reset_filter_on_start:
            self.filter_checked = True

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    # -- helpers used by tests ------------------------------------------
    @property
    def tap_centers(self) -> list[tuple[int, int]]:
        return [(tap.x, tap.y) for tap in self.taps]

    def history_dump(self, *, checked: bool | None = None) -> str:
        previous = self.filter_checked
        if checked is not None:
            self.filter_checked = checked
        try:
            return self._render_history()
        finally:
            self.filter_checked = previous

    # -- layout ---------------------------------------------------------
    def _daily_measurements(self) -> list[FakeMeasurement]:
        return [m for m in self.measurements if m.daily]

    def _visible_measurements(self) -> list[FakeMeasurement]:
        return (
            self._daily_measurements()
            if self.filter_checked
            else list(self.measurements)
        )

    def _history_items(
        self,
    ) -> list[tuple[str, FakeMeasurement | None, tuple[int, int], str]]:
        """Return ``(kind, measurement, (top, bottom), text)`` in content order."""
        items: list[tuple[str, FakeMeasurement | None, tuple[int, int], str]] = []
        y = 20
        previous_header: str | None = None
        for measurement in self._visible_measurements():
            if measurement.header != previous_header:
                items.append(("header", None, (y, y + 40), measurement.header))
                previous_header = measurement.header
                y += 60
            items.append(("row", measurement, (y, y + 95), ""))
            y += 95
        return items

    def _history_height(self) -> int:
        items = self._history_items()
        if not items:
            return 0
        return items[-1][2][1] + 20

    def _max_history_offset(self) -> int:
        viewport_height = self.viewport[3] - self.viewport[1]
        return max(0, self._history_height() - viewport_height)

    def _history_rows_visible(
        self,
    ) -> list[tuple[FakeMeasurement, tuple[int, int]]]:
        rows: list[tuple[FakeMeasurement, tuple[int, int]]] = []
        top, bottom = self.viewport[1], self.viewport[3]
        for kind, measurement, (raw_top, raw_bottom), _text in self._history_items():
            if measurement is None:
                continue
            y1 = raw_top - self.history_offset + self.viewport[1]
            y2 = raw_bottom - self.history_offset + self.viewport[1]
            if y2 > top and y1 < bottom:
                rows.append((measurement, (y1, y2)))
        return rows

    # -- rendering ------------------------------------------------------
    def _render(self) -> str:
        if self.screen == "home":
            return self._render_home()
        if self.screen == "history":
            return self._render_history()
        if self.screen == "detail" and self.active_detail is not None:
            if self.broken_detail:
                return self._render_broken_detail()
            return self._render_detail()
        if self.screen == "login":
            return self._render_login()
        return self._render_unknown()

    def _new_tree(self) -> tuple[ET.Element, ET.Element]:
        root = ET.Element("hierarchy", rotation="0")
        frame = make_node(
            root,
            cls="android.widget.FrameLayout",
            bounds=(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT),
        )
        return root, frame

    @staticmethod
    def _serialise(root: ET.Element) -> str:
        return ET.tostring(root, encoding="unicode")

    def _render_home(self) -> str:
        root, frame = self._new_tree()
        make_node(
            frame,
            cls="android.widget.TextView",
            bounds=(20, 200, 300, 260),
            text="Home",
        )
        make_node(
            frame,
            cls="android.widget.TextView",
            bounds=(560, 200, 700, 260),
            text="00 bpm",
        )
        self._add_navigation(frame)
        return self._serialise(root)

    def _render_login(self) -> str:
        root, frame = self._new_tree()
        make_node(
            frame,
            cls="android.widget.TextView",
            bounds=(20, 200, 400, 260),
            text="Log in",
        )
        make_node(
            frame,
            cls="android.widget.Button",
            bounds=(20, 300, 700, 380),
            text="Continue with Google",
            clickable=True,
        )
        return self._serialise(root)

    def _render_unknown(self) -> str:
        root, frame = self._new_tree()
        make_node(
            frame,
            cls="android.widget.TextView",
            bounds=(20, 200, 500, 260),
            text="Unexpected screen",
        )
        return self._serialise(root)

    def _add_navigation(self, frame: ET.Element) -> None:
        bar = make_node(
            frame,
            cls="android.widget.LinearLayout",
            bounds=(0, NAV_BAR_TOP, SCREEN_WIDTH, SCREEN_HEIGHT),
        )
        labels = ("Home", "Trends", "History", "Profile")
        for index, label in enumerate(labels):
            left = index * (SCREEN_WIDTH // 4)
            right = left + (SCREEN_WIDTH // 4)
            item = make_node(
                bar,
                cls="android.view.ViewGroup",
                bounds=(left, NAV_BAR_TOP, right, SCREEN_HEIGHT),
                content_desc=label,
                clickable=True,
                selected=label == "History",
            )
            make_node(
                item,
                cls="android.widget.TextView",
                bounds=(left + 20, NAV_BAR_TOP + 40, right - 20, SCREEN_HEIGHT - 20),
                text=label,
            )

    def _render_history(self) -> str:
        root, frame = self._new_tree()
        make_node(
            frame,
            cls="android.widget.TextView",
            bounds=(20, 60, 300, 130),
            text="History",
        )
        tabs = make_node(
            frame,
            cls="android.widget.LinearLayout",
            bounds=(0, 150, SCREEN_WIDTH, 240),
        )
        make_node(
            tabs,
            cls="android.view.ViewGroup",
            bounds=READINESS_TAB_BOUNDS,
            content_desc="Readiness",
            clickable=True,
            selected=self.readiness_selected,
        )
        make_node(
            tabs,
            cls="android.view.ViewGroup",
            bounds=CUSTOM_TAB_BOUNDS,
            content_desc="Custom",
            clickable=True,
        )
        container = make_node(
            frame,
            cls="android.view.ViewGroup",
            bounds=FILTER_CONTAINER_BOUNDS,
            clickable=True,
        )
        desc = FILTER_CHECKED_DESC if self.filter_checked else FILTER_UNCHECKED_DESC
        filter_visible = self.filter_visible and not (
            self.filter_hidden_when_scrolled and self.history_offset > 0
        )
        if filter_visible:
            make_node(
                container,
                cls="android.widget.Switch",
                bounds=FILTER_SWITCH_BOUNDS,
                content_desc=desc,
                clickable=True,
                checkable=True,
                checked=self.filter_checked,
            )
        make_node(
            container,
            cls="android.widget.TextView",
            bounds=(160, 255, 560, 325),
            text="Daily measurements only",
        )
        scroll = make_node(
            frame,
            cls="android.widget.ScrollView",
            bounds=self.viewport,
            scrollable=True,
        )
        top = self.viewport[1]
        bottom = self.viewport[3]
        for kind, measurement, (raw_top, raw_bottom), text in self._history_items():
            y1 = raw_top - self.history_offset + self.viewport[1]
            y2 = raw_bottom - self.history_offset + self.viewport[1]
            if y2 <= top or y1 >= bottom:
                continue
            if kind == "header":
                make_node(
                    scroll,
                    cls="android.widget.TextView",
                    bounds=(20, y1, 260, y2),
                    text=text,
                )
                continue
            assert measurement is not None
            row = make_node(
                scroll,
                cls="android.view.ViewGroup",
                bounds=(0, y1, SCREEN_WIDTH, y2),
                content_desc=measurement.content_desc,
                clickable=True,
            )
            make_node(
                row,
                cls="android.widget.TextView",
                bounds=(20, y1 + 10, 240, y2 - 10),
                text=measurement.label,
            )
            make_node(
                row,
                cls="android.widget.TextView",
                bounds=(250, y1 + 10, 520, y2 - 10),
                text=f"{measurement.category} /",
            )
            make_node(
                row,
                cls="android.widget.TextView",
                bounds=(530, y1 + 10, 700, y2 - 10),
                text=f"{measurement.percent}%",
            )
        if not self._visible_measurements():
            make_node(
                scroll,
                cls="android.widget.TextView",
                bounds=(20, 380, 500, 440),
                text="No recent measurements",
            )
        self._add_navigation(frame)
        return self._serialise(root)

    def _detail_items(
        self, header: str
    ) -> list[tuple[str, str, int, int]]:
        """Return ``(kind, text, top, height)`` for the detail content."""
        assert self.active_detail is not None
        fields = self.active_detail.resolved_fields()
        overrides = self.active_detail.frame_overrides.get(self._detail_dump_count, {})
        fields.update(overrides)
        items: list[tuple[str, str, int, int]] = []
        items.append(("title", header, 210, 40))
        items.append(("title", f"{self.active_detail.percent}%", 260, 80))
        items.append(("label", "READINESS", 350, 36))
        items.append(("label", "RESTING HRV", 430, 36))

        layout: list[tuple[str, str, str]] = [
            ("heart_rate_bpm", "Heart rate", "right"),
            ("rmssd_ms", "RMSSD", "right"),
            ("pns_index", "PNS index", "bubble"),
            ("sns_index", "SNS index", "bubble"),
            ("physiological_age_years", "Physiological age", "bubble"),
            ("mean_rr_ms", "Mean RR", "right"),
            ("sdnn_ms", "SDNN", "right"),
            ("sd1_ms", "Poincar\u00e9 SD1", "right"),
            ("sd2_ms", "Poincar\u00e9 SD2", "right"),
            ("stress_index", "Stress index", "right"),
            ("respiratory_rate_breaths_per_min", "Respiratory rate", "right"),
            ("lf_power_ms2", "LF power", "right"),
            ("hf_power_ms2", "HF power", "right"),
            ("lf_power_nu_percent", "LF power (n.u.)", "right"),
            ("hf_power_nu_percent", "HF power (n.u.)", "right"),
            ("lf_hf_ratio", "LF/HF ratio", "right"),
            ("measurement_quality", "MEASUREMENT QUALITY:", "right"),
        ]
        y = 500
        for column, label, kind in layout:
            if column not in fields:
                continue
            value = fields[column]
            if kind == "bubble":
                if value:
                    items.append(("bubble", value, y - 60, 40))
                items.append(("label", label, y, 36))
                items.append(("reference", "0", y + 2, 36))
                if column == "physiological_age_years":
                    chronological = fields.get("chronological_age_years")
                    if chronological is not None:
                        items.append(("chrono", chronological, y, 36))
                y += 70
            else:
                items.append(("label", label, y, 36))
                if value:
                    items.append(("value", value, y, 39))
                y += 60
        if self.active_detail.mood_present:
            items.append(("label", "MOOD:", y, 39))
            if self.active_detail.mood_text:
                items.append(("mood", self.active_detail.mood_text, y, 39))
            else:
                items.append(("mood", "", y, 39))
            y += 60
            for face in range(5):
                items.append(("face", "", y, 40))
            y += 50
        self._detail_content_height = y + 40
        return items

    def _render_detail(self) -> str:
        assert self.active_detail is not None
        root, frame = self._new_tree()
        back = make_node(
            frame,
            cls="android.widget.ImageButton",
            bounds=BACK_BUTTON_BOUNDS,
            content_desc="Torna indietro",
            clickable=True,
        )
        make_node(
            back,
            cls="android.widget.ImageView",
            bounds=BACK_BUTTON_BOUNDS,
        )
        make_node(
            frame,
            cls="android.widget.TextView",
            bounds=(96, 80, 300, 176),
            text="RESULT",
        )
        scroll = make_node(
            frame,
            cls="android.widget.ScrollView",
            bounds=(0, DETAIL_VIEWPORT_TOP, SCREEN_WIDTH, SCREEN_HEIGHT),
            scrollable=True,
        )
        top = DETAIL_VIEWPORT_TOP
        bottom = SCREEN_HEIGHT
        face_index = 0
        for kind, text, raw_top, height in self._detail_items(self.active_detail_header):
            y1 = raw_top - self.detail_offset + top
            y2 = y1 + height
            if y2 <= top or y1 >= bottom:
                continue
            if kind == "title":
                make_node(
                    scroll,
                    cls="android.widget.TextView",
                    bounds=(20, y1, 700, y2),
                    text=text,
                )
            elif kind == "label":
                make_node(
                    scroll,
                    cls="android.widget.TextView",
                    bounds=(20, y1, 220, y2),
                    text=text,
                )
            elif kind == "value":
                make_node(
                    scroll,
                    cls="android.widget.TextView",
                    bounds=(240, y1, 520, y2),
                    text=text,
                )
            elif kind == "bubble":
                make_node(
                    scroll,
                    cls="android.widget.TextView",
                    bounds=(300, y1, 420, y2),
                    text=text,
                )
            elif kind == "reference":
                make_node(
                    scroll,
                    cls="android.widget.TextView",
                    bounds=(320, y1, 340, y2),
                    text=text,
                )
            elif kind == "chrono":
                make_node(
                    scroll,
                    cls="android.widget.TextView",
                    bounds=(480, y1, 560, y2),
                    text=text,
                )
            elif kind == "mood":
                make_node(
                    scroll,
                    cls="android.widget.TextView",
                    bounds=(220, y1, 700, y2),
                    text=text,
                )
            elif kind == "face":
                make_node(
                    scroll,
                    cls="android.widget.ImageView",
                    bounds=(20 + 100 * face_index, y1, 100 + 100 * face_index, y2),
                )
                face_index += 1
        return self._serialise(root)

    def _render_broken_detail(self) -> str:
        """Render a detail page without the RESULT title (a stalled transition)."""
        root, frame = self._new_tree()
        make_node(
            frame,
            cls="android.widget.ImageButton",
            bounds=BACK_BUTTON_BOUNDS,
            content_desc="Torna indietro",
            clickable=True,
        )
        scroll = make_node(
            frame,
            cls="android.widget.ScrollView",
            bounds=(0, DETAIL_VIEWPORT_TOP, SCREEN_WIDTH, SCREEN_HEIGHT),
            scrollable=True,
        )
        make_node(
            scroll,
            cls="android.widget.TextView",
            bounds=(20, 260, 700, 320),
            text="Loading",
        )
        return self._serialise(root)

    # -- input handling -------------------------------------------------
    @staticmethod
    def _inside(bounds: tuple[int, int, int, int], x: int, y: int) -> bool:
        return bounds[0] <= x < bounds[2] and bounds[1] <= y < bounds[3]

    def _handle_tap(self, x: int, y: int) -> None:
        if self.screen == "home":
            if self._inside(HISTORY_NAV_BOUNDS, x, y):
                self.screen = "history"
                self.history_offset = 0
            return
        if self.screen == "history":
            if self._inside(READINESS_TAB_BOUNDS, x, y):
                return
            if self._inside(FILTER_CONTAINER_BOUNDS, x, y):
                self.filter_toggle_count += 1
                if self.filter_toggle_count in self.fail_filter_toggles:
                    return
                self.filter_checked = not self.filter_checked
                self.history_offset = 0
                return
            for measurement, (top, bottom) in self._history_rows_visible():
                if self._inside((0, top, SCREEN_WIDTH, bottom), x, y):
                    if measurement.open_failures > 0:
                        measurement.open_failures -= 1
                        return
                    self.active_detail = measurement
                    self.active_detail_header = measurement.next_detail_header()
                    self.detail_offset = 0
                    self._detail_dump_count = 0
                    self.screen = "detail"
                    if self.broken_open_attempts > 0:
                        self.broken_open_attempts -= 1
                        self.broken_detail = True
                    else:
                        self.broken_detail = False
                    return
            return
        if self.screen == "detail":
            if self._inside(BACK_BUTTON_BOUNDS, x, y):
                if self.back_failures > 0:
                    self.back_failures -= 1
                    return
                self.screen = "history"
                self.active_detail = None
                self.broken_detail = False
                if self.hide_filter_after_detail:
                    self.filter_visible = False
                if self.reset_on_back:
                    self.history_offset = 0
                if self.break_list_after_back:
                    self.screen = "unknown"
                return

    def _handle_swipe(self, y1: int, y2: int) -> None:
        if y1 == y2:
            return
        if self.screen == "history":
            step = max(1, int((self.viewport[3] - self.viewport[1]) * 0.5))
            if y1 > y2:
                self.history_offset = min(
                    self._max_history_offset(), self.history_offset + step
                )
            else:
                self.history_offset = max(0, self.history_offset - step)
        elif self.screen == "detail":
            content_height = getattr(self, "_detail_content_height", 1800)
            viewport_height = SCREEN_HEIGHT - DETAIL_VIEWPORT_TOP
            maximum = max(0, content_height - viewport_height)
            if y1 > y2:
                self.detail_offset = min(maximum, self.detail_offset + 700)
            else:
                self.detail_offset = max(0, self.detail_offset - 700)


_PARTIAL_ROW_DESC = "Yesterday 07:21, Normal readiness / , 71%"


def _partial_header_dump(
    *,
    header: str,
    header_bounds: tuple[int, int, int, int],
    row_bounds: tuple[int, int, int, int] | None = None,
) -> str:
    """Render a minimal History screen for partial-header scenarios."""
    root = ET.Element("hierarchy", rotation="0")
    frame = make_node(
        root,
        cls="android.widget.FrameLayout",
        bounds=(0, 0, SCREEN_WIDTH, SCREEN_HEIGHT),
    )
    make_node(
        frame,
        cls="android.view.ViewGroup",
        bounds=READINESS_TAB_BOUNDS,
        content_desc="Readiness",
        clickable=True,
        selected=True,
    )
    make_node(
        frame,
        cls="android.widget.Switch",
        bounds=FILTER_SWITCH_BOUNDS,
        content_desc=FILTER_CHECKED_DESC,
        clickable=True,
        checkable=True,
        checked=True,
    )
    scroll = make_node(
        frame,
        cls="android.widget.ScrollView",
        bounds=(0, 350, 720, 450),
        scrollable=True,
    )
    if row_bounds is not None:
        make_node(
            scroll,
            cls="android.view.ViewGroup",
            bounds=row_bounds,
            content_desc=_PARTIAL_ROW_DESC,
            clickable=True,
        )
    make_node(
        scroll,
        cls="android.widget.TextView",
        bounds=header_bounds,
        text=header,
    )
    return ET.tostring(root, encoding="unicode")


class AmbiguousHeaderPhone(FakePhone):
    """A History list whose clipped top row can hide its real group header.

    At the top of the list the screen shows only the November header.  Once
    scrolled, a previous-month ``Yesterday`` row is clipped above that header.
    With ``resolve_later`` a further scroll reveals the December header above
    that row, so the reader can resolve it correctly.
    """

    def __init__(self, *, resolve_later: bool = False) -> None:
        super().__init__(
            [FakeMeasurement("Yesterday 07:21", "December 2026")],
            screen="history",
            filter_checked=True,
            viewport=(0, 350, 720, 450),
        )
        self.resolve_later = resolve_later
        self._clean_dump = _partial_header_dump(
            header="November 2026",
            header_bounds=(20, 450, 260, 490),
        )
        self._ambiguous_dump = _partial_header_dump(
            header="November 2026",
            header_bounds=(20, 450, 260, 490),
            row_bounds=(0, 340, SCREEN_WIDTH, 430),
        )
        self._resolved_dump = _partial_header_dump(
            header="December 2026",
            header_bounds=(20, 370, 260, 410),
            row_bounds=(0, 430, SCREEN_WIDTH, 520),
        )

    def _render_history(self) -> str:
        if self.history_offset == 0:
            return self._clean_dump
        if self.resolve_later and self.history_offset >= 75:
            return self._resolved_dump
        return self._ambiguous_dump
