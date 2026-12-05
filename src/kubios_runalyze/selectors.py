"""Structural selectors for the Kubios UI dumps.

Nothing here depends on the device language: tabs, History rows, the daily
filter and detail fields are recognised by structure, order, ``bounds``,
``content-desc`` and class.  English labels are only used where the app itself
renders fixed English text (the Readiness fields and the mood label).
"""

from __future__ import annotations

import re
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from .errors import PhoneError

KUBIOS_PACKAGE = "com.kubioshrvapp"

_BOUNDS_RE = re.compile(r"^\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]$")
_HEADER_RE = re.compile(r"^[A-Za-z]+\s+\d{4}$")
_DATED_HEADER_RE = re.compile(r"^[A-Za-z]{3}\s+\d{1,2}\.\d{1,2}\.$")
_FILTER_PREFIX = "daily measurements only,"
_NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


@dataclass(frozen=True)
class Bounds:
    left: int
    top: int
    right: int
    bottom: int

    @classmethod
    def parse(cls, raw: str | None) -> "Bounds | None":
        if not raw:
            return None
        match = _BOUNDS_RE.fullmatch(raw.strip())
        if match is None:
            return None
        left, top, right, bottom = (int(value) for value in match.groups())
        if right < left or bottom < top:
            return None
        return cls(left, top, right, bottom)

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    @property
    def center(self) -> tuple[int, int]:
        return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)

    @property
    def area(self) -> int:
        return max(0, self.width) * max(0, self.height)

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom

    def vertical_overlap(self, other: "Bounds") -> int:
        return min(self.bottom, other.bottom) - max(self.top, other.top)

    def horizontal_overlap(self, other: "Bounds") -> int:
        return min(self.right, other.right) - max(self.left, other.left)


@dataclass(frozen=True)
class UiNode:
    index: int
    text: str
    content_desc: str
    resource_id: str
    class_name: str
    package: str
    bounds: Bounds | None
    clickable: bool = False
    scrollable: bool = False
    checkable: bool = False
    checked: bool = False
    selected: bool = False
    enabled: bool = True
    parent: int | None = None

    @property
    def label(self) -> str:
        return " ".join(self.text.split())

    @property
    def description(self) -> str:
        return " ".join(self.content_desc.split())


@dataclass(frozen=True)
class UiDocument:
    nodes: tuple[UiNode, ...]
    package: str

    def clickable_target(self, node: UiNode) -> UiNode | None:
        """Return the node itself or its nearest clickable ancestor."""
        current: UiNode | None = node
        seen: set[int] = set()
        while current is not None and current.index not in seen:
            seen.add(current.index)
            if current.clickable and current.bounds is not None:
                return current
            if current.parent is None:
                return None
            current = self.nodes[current.parent]
        return None


def _bool(value: str | None) -> bool:
    return (value or "").strip().lower() == "true"


def parse_dump(xml: str) -> UiDocument:
    """Parse and validate a ``uiautomator dump`` hierarchy."""
    if not xml or not xml.strip():
        raise PhoneError("UI dump is empty")
    if "ERROR:" in xml:
        raise PhoneError(f"UI dump reported an error: {xml.strip()[:200]}")
    try:
        root = ET.fromstring(xml.strip())
    except ET.ParseError as exc:
        raise PhoneError(f"UI dump is not valid XML: {exc}") from None
    if root.tag != "hierarchy":
        raise PhoneError(
            f"UI dump root is {root.tag!r}, expected 'hierarchy'"
        )

    nodes: list[UiNode] = []
    package = ""

    def visit(element: ET.Element, parent: int | None) -> None:
        nonlocal package
        index = len(nodes)
        bounds = Bounds.parse(element.get("bounds"))
        node = UiNode(
            index=index,
            text=element.get("text", ""),
            content_desc=element.get("content-desc", ""),
            resource_id=element.get("resource-id", ""),
            class_name=element.get("class", ""),
            package=element.get("package", ""),
            bounds=bounds,
            clickable=_bool(element.get("clickable")),
            scrollable=_bool(element.get("scrollable")),
            checkable=_bool(element.get("checkable")),
            checked=_bool(element.get("checked")),
            selected=_bool(element.get("selected")),
            enabled=_bool(element.get("enabled")),
            parent=parent,
        )
        nodes.append(node)
        if parent is None and node.package and not package:
            package = node.package
        if not package and node.package:
            package = node.package
        for child in element.findall("node"):
            visit(child, index)

    for child in root.findall("node"):
        visit(child, None)

    if not nodes or not any(node.bounds is not None for node in nodes):
        raise PhoneError("UI dump contains no usable nodes")
    if not package:
        raise PhoneError("UI dump does not expose the foreground package")
    return UiDocument(nodes=tuple(nodes), package=package)


def _normalise_label(text: str) -> str:
    collapsed = " ".join(text.split()).casefold()
    decomposed = unicodedata.normalize("NFKD", collapsed)
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _text_to_right(document: UiDocument, label: UiNode) -> str | None:
    if label.bounds is None:
        return None
    candidates: list[UiNode] = []
    for node in document.nodes:
        if node.index == label.index or node.bounds is None:
            continue
        if not node.label:
            continue
        if node.bounds.left < label.bounds.right - 4:
            continue
        if node.bounds.vertical_overlap(label.bounds) <= 0:
            continue
        candidates.append(node)
    if not candidates:
        return None
    candidates.sort(key=lambda node: (node.bounds.left, node.bounds.top))
    return candidates[0].text.strip()


def _rightmost_text_to_right(document: UiDocument, label: UiNode) -> str | None:
    if label.bounds is None:
        return None
    candidates: list[UiNode] = []
    for node in document.nodes:
        if node.index == label.index or node.bounds is None:
            continue
        if not node.label:
            continue
        if node.bounds.left < label.bounds.right - 4:
            continue
        if node.bounds.vertical_overlap(label.bounds) <= 0:
            continue
        candidates.append(node)
    if not candidates:
        return None
    candidates.sort(key=lambda node: (node.bounds.right, node.bounds.top))
    return candidates[-1].text.strip()


def _bubble_row_span(document: UiDocument, label: UiNode) -> tuple[int, int] | None:
    """Horizontal span a bubble may occupy above a label.

    PNS/SNS have a ``0`` reference mark on the label row; physiological age has
    the chronological age (``-``, a number or the setup link) there instead.
    The bubble can sit far to the right of the reference for a positive SNS
    value, so the row is widened to the containing content area, not just the
    label text or the values written on the label row.
    """
    if label.bounds is None:
        return None
    left, right = label.bounds.left, label.bounds.right
    for node in document.nodes:
        if node.index == label.index or node.bounds is None:
            continue
        if not node.label:
            continue
        if node.bounds.left < right - 4:
            continue
        if node.bounds.vertical_overlap(label.bounds) <= 0:
            continue
        right = node.bounds.right

    parent_index = label.parent
    while parent_index is not None:
        parent = document.nodes[parent_index]
        if parent.bounds is not None:
            left = min(left, parent.bounds.left)
            right = max(right, parent.bounds.right)
        parent_index = parent.parent
    return left, right


def _text_above_number(
    document: UiDocument, label: UiNode, max_gap: int = 60
) -> str | None:
    if label.bounds is None:
        return None
    span = _bubble_row_span(document, label)
    candidates: list[UiNode] = []
    for node in document.nodes:
        if node.index == label.index or node.bounds is None:
            continue
        text = node.label
        if not text or _NUMBER_RE.fullmatch(text) is None:
            continue
        gap = label.bounds.top - node.bounds.bottom
        if gap < 0 or gap > max_gap:
            continue
        # A bubble is a small text node directly above the bar. Taller nodes
        # are values or labels from another row and must not be mistaken for it.
        if node.bounds.height > 72:
            continue
        if span is not None and min(node.bounds.right, span[1]) <= max(
            node.bounds.left, span[0]
        ):
            continue
        candidates.append(node)
    if not candidates:
        return None
    candidates.sort(key=lambda node: (node.bounds.bottom, node.bounds.top))
    return candidates[-1].text.strip()


def _find_exact(
    document: UiDocument, value: str, *, clickable: bool = False
) -> list[UiNode]:
    wanted = _normalise_label(value)
    found: list[UiNode] = []
    seen_targets: set[int] = set()
    for node in document.nodes:
        if _normalise_label(node.text) != wanted and _normalise_label(
            node.content_desc
        ) != wanted:
            continue
        target = document.clickable_target(node) if clickable else node
        if target is None or target.bounds is None:
            continue
        if target.index in seen_targets:
            continue
        seen_targets.add(target.index)
        found.append(target)
    return found


def find_navigation_target(document: UiDocument, label: str) -> UiNode | None:
    """Find a bottom-navigation item by its English ``text``/``content-desc``."""
    candidates = _find_exact(document, label, clickable=True)
    if not candidates:
        return None
    # Prefer the bottom-most item, which is the navigation bar on every screen.
    candidates.sort(key=lambda node: (-node.bounds.top, node.bounds.left))
    return candidates[0]


def find_readiness_tab(document: UiDocument) -> UiNode | None:
    candidates = _find_exact(document, "Readiness", clickable=True)
    if not candidates:
        return None
    candidates.sort(key=lambda node: (node.bounds.top, node.bounds.left))
    return candidates[0]


def find_filter_switch(document: UiDocument) -> UiNode | None:
    for node in document.nodes:
        desc = _normalise_label(node.content_desc)
        if not desc.startswith(_FILTER_PREFIX):
            continue
        if node.checkable or "switch" in node.class_name.casefold():
            if node.bounds is not None:
                return node
    return None


def filter_is_checked(node: UiNode) -> bool:
    desc = node.description.casefold()
    if "showing only the daily measurements" in desc:
        return True
    if "showing full measurement history" in desc:
        return False
    return node.checked


def find_scrollable(document: UiDocument) -> UiNode | None:
    candidates = [
        node
        for node in document.nodes
        if node.scrollable and node.bounds is not None and node.bounds.area > 0
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda node: node.bounds.area)
    return candidates[-1]


def _parse_percent(text: str) -> int | None:
    raw = text.strip()
    if not raw.endswith("%"):
        return None
    digits = raw[:-1].strip()
    if not digits.isdigit():
        return None
    value = int(digits)
    if not 0 <= value <= 100:
        return None
    return value


def try_parse_history_row(content_desc: str) -> tuple[str, str, int] | None:
    """Return ``(label, category, percent)`` or ``None`` if not a row."""
    text = content_desc.strip()
    if text.count(", ") < 2:
        return None
    head, _, percent_text = text.rpartition(", ")
    percent = _parse_percent(percent_text)
    if percent is None:
        return None
    label, separator, category = head.partition(", ")
    if not separator or not label.strip():
        return None
    cleaned = category.rstrip()
    if cleaned.endswith(" /"):
        cleaned = cleaned[:-2].rstrip()
    if not cleaned:
        return None
    return label.strip(), cleaned, percent


def parse_history_row(content_desc: str) -> tuple[str, str, int]:
    parsed = try_parse_history_row(content_desc)
    if parsed is None:
        raise PhoneError(
            "unrecognised History row content-desc "
            f"{content_desc!r}; expected 'label, category, NN%'"
        )
    return parsed


def history_rows(document: UiDocument) -> list[UiNode]:
    rows = [
        node
        for node in document.nodes
        if node.bounds is not None and try_parse_history_row(node.content_desc)
    ]
    rows.sort(key=lambda node: (node.bounds.top, node.bounds.left, node.index))
    return rows


def history_row_candidates(document: UiDocument) -> list[UiNode]:
    """Return clickable list entries, including ones with an unknown format.

    History rows are clickable containers with a ``content-desc`` inside the
    scrollable list.  Returning unparseable candidates too lets the reader fail
    with a clear format error instead of silently skipping a changed row.
    """
    container = find_scrollable(document)
    if container is None or container.bounds is None:
        return []
    navigation_labels = {"home", "trends", "history", "profile", "readiness", "custom"}
    candidates: list[UiNode] = []
    for node in document.nodes:
        if node.bounds is None or not node.clickable:
            continue
        if not node.content_desc.strip():
            continue
        if node.description.casefold() in navigation_labels:
            continue
        # The daily filter sits inside/over the scrollable on some layouts.
        # It is a control, not a measurement row.
        if _normalise_label(node.content_desc).startswith(_FILTER_PREFIX):
            continue
        if node.checkable or "switch" in node.class_name.casefold():
            continue
        if node.bounds.vertical_overlap(container.bounds) <= 0:
            continue
        if node.bounds.left < container.bounds.left - 4:
            continue
        if node.bounds.right > container.bounds.right + 4:
            continue
        if node.label and _HEADER_RE.fullmatch(node.label):
            continue
        candidates.append(node)
    candidates.sort(key=lambda node: (node.bounds.top, node.bounds.left, node.index))
    return candidates


def group_headers(document: UiDocument) -> list[UiNode]:
    headers = [
        node
        for node in document.nodes
        if node.bounds is not None
        and node.label
        and _HEADER_RE.fullmatch(node.label)
        and try_parse_history_row(node.content_desc) is None
    ]
    headers.sort(key=lambda node: (node.bounds.top, node.index))
    return headers


def is_result_screen(document: UiDocument) -> bool:
    has_title = any(
        _normalise_label(node.text) == "result" and node.bounds is not None
        for node in document.nodes
    )
    return has_title and find_scrollable(document) is not None


def detail_header(document: UiDocument) -> str | None:
    candidates: list[UiNode] = []
    for node in document.nodes:
        if node.bounds is None:
            continue
        text = node.label
        folded = text.casefold()
        if folded in {"today", "yesterday"}:
            candidates.append(node)
        elif _DATED_HEADER_RE.fullmatch(text):
            candidates.append(node)
    if not candidates:
        return None
    candidates.sort(key=lambda node: (node.bounds.top, node.bounds.left))
    text = candidates[0].label
    if text.casefold() in {"today", "yesterday"}:
        return text.upper()
    return text


def find_back_button(document: UiDocument) -> UiNode | None:
    for node in document.nodes:
        if _normalise_label(node.content_desc) == "torna indietro":
            target = document.clickable_target(node)
            if target is not None:
                return target
    image_buttons = [
        node
        for node in document.nodes
        if node.bounds is not None
        and node.clickable
        and "imagebutton" in node.class_name.casefold()
        and node.bounds.left < 160
        and node.bounds.top < 300
    ]
    if not image_buttons:
        return None
    image_buttons.sort(key=lambda node: (node.bounds.top, node.bounds.left))
    return image_buttons[0]


_LABEL_COLUMNS: dict[str, str] = {
    "heart rate": "heart_rate_bpm",
    "rmssd": "rmssd_ms",
    "pns index": "pns_index",
    "sns index": "sns_index",
    "physiological age": "physiological_age_years",
    "mean rr": "mean_rr_ms",
    "sdnn": "sdnn_ms",
    "poincare sd1": "sd1_ms",
    "poincare sd2": "sd2_ms",
    "stress index": "stress_index",
    "respiratory rate": "respiratory_rate_breaths_per_min",
    "lf power": "lf_power_ms2",
    "hf power": "hf_power_ms2",
    "lf power (n.u.)": "lf_power_nu_percent",
    "hf power (n.u.)": "hf_power_nu_percent",
    "lf/hf ratio": "lf_hf_ratio",
    "measurement quality": "measurement_quality",
    "mood": "mood_text",
}

_BUBBLE_COLUMNS = {"pns_index", "sns_index", "physiological_age_years"}


def _canonical_label(text: str) -> str | None:
    normalised = _normalise_label(text)
    if normalised.endswith(":"):
        normalised = normalised[:-1].rstrip()
    return _LABEL_COLUMNS.get(normalised)


def extract_detail_fields(document: UiDocument) -> dict[str, str]:
    """Extract the fields visible in one detail dump.

    The returned mapping is keyed by CSV column name.  A label that is present
    without a readable value maps to the empty string, so callers can tell a
    missing field from a valid empty value (``MOOD:`` and ``-`` age).
    """
    fields: dict[str, str] = {}
    label_nodes: dict[str, UiNode] = {}

    section: UiNode | None = None
    for node in document.nodes:
        if _normalise_label(node.text) == "resting hrv" and node.bounds is not None:
            section = node
            break
    section_bottom = section.bounds.bottom if section is not None else None

    for node in document.nodes:
        if node.bounds is None:
            continue
        column = _canonical_label(node.text)
        if column is None or column in label_nodes:
            continue
        if column in {"heart_rate_bpm", "rmssd_ms"}:
            # Resting HR and RMSSD are only valid under RESTING HRV; the Home
            # summary shows a live ``00 bpm`` placeholder that must be ignored.
            if section_bottom is None or node.bounds.top < section_bottom - 4:
                continue
        label_nodes[column] = node

    for column, node in label_nodes.items():
        if column in _BUBBLE_COLUMNS:
            fields[column] = _text_above_number(document, node) or ""
        elif column == "chronological_age_years":
            continue
        else:
            fields[column] = _text_to_right(document, node) or ""

    age_node = label_nodes.get("physiological_age_years")
    if age_node is not None:
        value = _rightmost_text_to_right(document, age_node)
        if value is not None:
            fields["chronological_age_years"] = value
    return fields


def looks_like_login(document: UiDocument) -> bool:
    phrases = (
        "log in",
        "login",
        "sign in",
        "sign up",
        "create account",
        "forgot password",
        "continue with google",
        "onboarding",
        "welcome to kubios",
    )
    for node in document.nodes:
        text = f"{node.text} {node.content_desc}".casefold()
        if any(phrase in text for phrase in phrases):
            return True
    return False


def looks_like_keyguard(document: UiDocument) -> bool:
    package = document.package.casefold()
    if "systemui" in package or "keyguard" in package:
        return True
    phrases = (
        "swipe up to unlock",
        "enter pin",
        "enter your pin",
        "draw pattern",
        "fingerprint",
        "face unlock",
    )
    for node in document.nodes:
        text = f"{node.text} {node.content_desc}".casefold()
        if any(phrase in text for phrase in phrases):
            return True
    return False
