"""Kubios UI reader: preflight, History navigation, scanning and details.

The reader is the only service that knows how to drive the Kubios screens.  It
talks to the :class:`~kubios_runalyze.phone.Phone` boundary and returns a
:class:`~kubios_runalyze.models.ReadResult`; it never imports the CLI.
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

from . import selectors
from .datetime_rules import detail_header, resolve_history_row
from .errors import DateTimeFormatError, InvalidMeasurement, PhoneError
from .models import Measurement, PhoneClock, ReadResult
from .phone import AppInfo, Phone
from .reader_parsing import HistoryEntry, map_detail_fields

_INTERACTION_DELAY = 0.25
_DUMP_RETRY_DELAY = 0.5
_ROW_SWIPE_DURATION_MS = 400
_DETAIL_SWIPE_LIMIT = 10
_REVEAL_HEADER_SWIPES = 5

def prepare_app(
    phone: Phone,
    *,
    package: str = "com.kubioshrvapp",
    sleep: Callable[[float], None] = time.sleep,
    timeout: float = 10.0,
) -> AppInfo:
    """Wake the phone, launch Kubios and wait for a valid foreground dump."""
    logger = logging.getLogger(__name__)

    for _attempt in range(3):
        phone.wake()
        sleep(_INTERACTION_DELAY)
        if phone.is_screen_on():
            break
    else:
        raise PhoneError(
            "phone screen did not turn on after three KEYCODE_WAKEUP attempts; "
            "turn it on manually and retry"
        )

    keyguard = phone.is_keyguard_active()
    if keyguard is True:
        raise PhoneError(
            "phone is locked (keyguard active); unlock it manually and retry"
        )
    if keyguard is None:
        document = _try_dump(phone)
        if document is not None and selectors.looks_like_keyguard(document):
            raise PhoneError(
                "phone is showing the lock screen; unlock it manually and retry"
            )

    phone.force_stop(package)
    component = phone.resolve_activity(package)
    if not component:
        raise PhoneError(
            f"Kubios HRV ({package}) is not installed or has no launcher "
            "activity; install it and log in manually"
        )
    phone.start_app(component)

    document = None
    unrecognised: selectors.UiDocument | None = None
    attempts = max(1, int(timeout / _DUMP_RETRY_DELAY))
    for _attempt in range(attempts):
        sleep(_DUMP_RETRY_DELAY)
        candidate = _try_dump(phone)
        if candidate is None:
            continue
        if candidate.package != package:
            continue
        if selectors.looks_like_login(candidate):
            raise PhoneError(
                "Kubios is showing the login/onboarding screen; log in "
                "manually and retry"
            )
        if not _looks_like_kubios_main_screen(candidate):
            unrecognised = candidate
            continue
        document = candidate
        break

    if document is None:
        if unrecognised is not None:
            raise PhoneError(
                "Kubios is showing an unrecognised screen; the app UI may "
                "have changed or onboarding may be incomplete"
            )
        raise PhoneError(
            f"Kubios ({package}) did not come to the foreground within "
            f"{timeout:g} s; start it manually and retry"
        )

    try:
        info = phone.app_version(package)
    except PhoneError as exc:
        logger.warning("Kubios version is unavailable: %s", exc.message)
        info = AppInfo()
    if info.version_name or info.version_code:
        logger.info(
            "Kubios HRV versionName=%s versionCode=%s",
            info.version_name or "unknown",
            info.version_code or "unknown",
        )
    else:
        logger.warning(
            "Kubios version is unknown; continuing with the generic selectors"
        )
    return info


def _try_dump(phone: Phone) -> selectors.UiDocument | None:
    try:
        return selectors.parse_dump(phone.dump_ui())
    except (PhoneError, ValueError):
        return None


def read_visible_filter_state(phone: Phone) -> bool | None:
    """Read the daily filter state from the current screen, if visible.

    Kubios resets the filter to its default when the process is restarted, so
    the CLI captures the user's choice before :func:`prepare_app` force-stops
    the app.  Any dump or screen mismatch is ignored: this is best effort.
    """
    try:
        document = selectors.parse_dump(phone.dump_ui())
    except (PhoneError, ValueError):
        return None
    if document.package != selectors.KUBIOS_PACKAGE:
        return None
    switch = selectors.find_filter_switch(document)
    if switch is None:
        return None
    return selectors.filter_is_checked(switch)


def _looks_like_kubios_main_screen(document: selectors.UiDocument) -> bool:
    if selectors.find_readiness_tab(document) is not None:
        return True
    if selectors.find_filter_switch(document) is not None:
        return True
    return any(
        selectors.find_navigation_target(document, label) is not None
        for label in ("Home", "Trends", "History", "Profile")
    )


class KubiosReader:
    """Read the Readiness history from an already launched Kubios app."""

    def __init__(
        self,
        phone: Phone,
        *,
        clock: PhoneClock,
        all_measurements: bool = False,
        since: date | None = None,
        existing: Mapping[datetime, Measurement] | None = None,
        original_filter: bool | None = None,
        debug_dir: Path | None = None,
        logger: logging.Logger | None = None,
        verbose: bool = False,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        max_swipes: int = 300,
        time_limit: float = 900.0,
    ) -> None:
        self.phone = phone
        self.clock = clock
        self.all_measurements = all_measurements
        self.since = since
        self.original_filter = original_filter
        self.existing = {
            instant.astimezone(timezone.utc): measurement
            for instant, measurement in (existing or {}).items()
        }
        self.debug_dir = debug_dir
        self.logger = logger or logging.getLogger(__name__)
        self.verbose = verbose
        self.sleep = sleep
        self.monotonic = monotonic
        self.max_swipes = max_swipes
        self.time_limit = time_limit

        self._started = 0.0
        self._swipes = 0
        self._dump_sequence = 0
        self._entries: list[HistoryEntry] = []
        self._entry_by_instant: dict[datetime, HistoryEntry] = {}
        self._seen_rows: set[tuple[str, str]] = set()
        self._daily_instants: set[datetime] = set()
        self._daily_local_dates: dict[datetime, str] = {}
        self._daily_entries = 0
        self._problems: list[str] = []
        self._warnings: list[str] = []
        # Labels successfully resolved under any header; a pending problem from
        # an ambiguous occurrence of the same row is dropped at the end.
        self._resolved_labels: set[str] = set()
        self._ambiguous_problems: dict[tuple[str, str], str] = {}

    # -- public API -----------------------------------------------------
    def read(self) -> ReadResult:
        self._started = self.monotonic()
        self._swipes = 0
        self._dump_sequence = 0
        self._entries = []
        self._entry_by_instant = {}
        self._seen_rows = set()
        self._daily_instants = set()
        self._daily_local_dates = {}
        self._daily_entries = 0
        self._problems = []
        self._warnings = []
        self._resolved_labels = set()
        self._ambiguous_problems = {}

        document = self._navigate_to_history()
        switch = selectors.find_filter_switch(document)
        if switch is None:
            raise PhoneError(
                "the 'Daily measurements only' switch was not found on "
                "History; the Kubios UI may have changed"
            )
        original_checked = (
            self.original_filter
            if self.original_filter is not None
            else selectors.filter_is_checked(switch)
        )

        measurements: list[Measurement] = []
        try:
            if self.all_measurements:
                self._ensure_filter(True)
                self._scroll_to_top()
                self._scan_pass(daily=True)
                self._scroll_to_top()
                self._ensure_filter(False)
                self._scroll_to_top()
                self._scan_pass(daily=False)
                if self._daily_entries == 0 and self._entries:
                    self._warn(
                        "the daily History list is empty while the full list "
                        "has measurements; the HR fallback will use the first "
                        "measurement of each day"
                    )
            else:
                self._ensure_filter(True)
                self._scroll_to_top()
                self._scan_pass(daily=True)
            self._flush_ambiguous_problems()
            measurements = self._read_details()
        finally:
            self._restore_filter(original_checked)

        if self.verbose:
            self.logger.info(
                "History scan finished: %d history rows, %d daily instants, "
                "%d measurements read",
                len(self._entries),
                len(self._daily_instants),
                len(measurements),
            )
        measurements.sort(key=lambda measurement: measurement.utc_instant)
        return ReadResult(
            measurements=measurements,
            daily_instants=set(self._daily_instants),
            daily_local_dates=dict(self._daily_local_dates),
            problems=list(self._problems),
            warnings=list(self._warnings),
        )

    # -- navigation and dumps ------------------------------------------
    def _navigate_to_history(self) -> selectors.UiDocument:
        document = self._dump("start")
        # This build recreates the list (resetting the daily filter to its
        # default) when the already-selected History/Readiness tab is tapped.
        # The filter is only rendered on the Readiness list, so seeing it means
        # we are already on the requested screen: keep the list untouched.
        if selectors.find_filter_switch(document) is not None:
            return document

        target = selectors.find_navigation_target(document, "History")
        if target is not None:
            self._tap(target)
            document = self._dump("history")
            if selectors.find_filter_switch(document) is not None:
                return document
        elif selectors.find_readiness_tab(document) is None:
            raise PhoneError(
                "History tab was not found in the Kubios bottom navigation; "
                "the Kubios UI may have changed"
            )

        tab = selectors.find_readiness_tab(document)
        if tab is None:
            raise PhoneError(
                "History -> Readiness tab was not found; the Kubios UI may "
                "have changed"
            )
        self._tap(tab)
        document = self._dump("readiness")

        if selectors.find_filter_switch(document) is None:
            raise PhoneError(
                "the History list is not usable: the 'Daily measurements "
                "only' switch is missing"
            )
        return document

    def _dump(self, tag: str) -> selectors.UiDocument:
        self._check_limits()
        try:
            raw = self.phone.dump_ui()
        except PhoneError as exc:
            raise PhoneError(f"UI dump failed ({tag}): {exc.message}") from None
        self._save_debug(tag, raw)
        try:
            document = selectors.parse_dump(raw)
        except PhoneError as exc:
            raise PhoneError(
                f"UI dump is not usable while reading Kubios ({tag}): "
                f"{exc.message}"
            ) from None
        if document.package != selectors.KUBIOS_PACKAGE:
            raise PhoneError(
                f"the active window belongs to {document.package!r}, not "
                f"{selectors.KUBIOS_PACKAGE!r}; bring Kubios to the foreground "
                "and retry"
            )
        return document

    def _save_debug(self, tag: str, raw: str) -> None:
        if self.debug_dir is None:
            return
        try:
            self.debug_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._dump_sequence += 1
            name = f"{self._dump_sequence:04d}.xml"
            (self.debug_dir / name).write_text(raw, encoding="utf-8")
            if self.verbose:
                self.logger.info("Saved UI dump %s (%s)", name, tag)
        except OSError as exc:
            self._warn(f"could not save a UI dump to {self.debug_dir}: {exc}")

    def _tap(self, node: selectors.UiNode) -> None:
        if node.bounds is None:
            raise PhoneError("cannot tap a UI node without bounds")
        x, y = node.bounds.center
        self.phone.tap(x, y)
        self.sleep(_INTERACTION_DELAY)

    def _check_limits(self) -> None:
        if self.monotonic() - self._started > self.time_limit:
            raise PhoneError(
                "the phone phase exceeded its time limit "
                f"({self.time_limit:g} s); no CSV or state was written"
            )

    def _swipe_list(self, container: selectors.UiNode, direction: str) -> None:
        if container.bounds is None:
            raise PhoneError("scrollable container has no bounds")
        self._swipes += 1
        if self._swipes > self.max_swipes:
            raise PhoneError(
                f"the History scan exceeded {self.max_swipes} swipes before "
                "the list became stable; no CSV or state was written"
            )
        self._check_limits()
        bounds = container.bounds
        x = (bounds.left + bounds.right) // 2
        if direction == "up":
            y1 = bounds.top + int(bounds.height * 0.78)
            y2 = bounds.top + int(bounds.height * 0.28)
        else:
            y1 = bounds.top + int(bounds.height * 0.28)
            y2 = bounds.top + int(bounds.height * 0.72)
        self.phone.swipe(x, y1, x, y2, _ROW_SWIPE_DURATION_MS)
        self.sleep(_INTERACTION_DELAY)

    def _swipe_detail(self, container: selectors.UiNode) -> None:
        if container.bounds is None:
            raise PhoneError("detail ScrollView has no bounds")
        self._check_limits()
        bounds = container.bounds
        x = (bounds.left + bounds.right) // 2
        y1 = bounds.top + int(bounds.height * 0.78)
        y2 = bounds.top + int(bounds.height * 0.28)
        self.phone.swipe(x, y1, x, y2, _ROW_SWIPE_DURATION_MS)
        self.sleep(_INTERACTION_DELAY)

    def _visible_signature(
        self, rows: list[selectors.UiNode]
    ) -> tuple[str, ...]:
        return tuple(sorted({row.description for row in rows}))

    # -- filter ---------------------------------------------------------
    def _ensure_filter(self, target: bool) -> bool:
        """Set the daily filter to ``target``; return whether a tap was needed."""
        document = self._dump("filter")
        node = selectors.find_filter_switch(document)
        if node is None:
            raise PhoneError(
                "the 'Daily measurements only' switch was not found on History"
            )
        if selectors.filter_is_checked(node) == target:
            return False
        self._tap(node)
        document = self._dump("filter-check")
        node = selectors.find_filter_switch(document)
        if node is None:
            raise PhoneError(
                "the 'Daily measurements only' switch disappeared after tapping it"
            )
        if selectors.filter_is_checked(node) != target:
            state = "on" if target else "off"
            raise PhoneError(
                f"could not turn the 'Daily measurements only' filter {state}; "
                "the History list would not be the requested one"
            )
        return True

    def _restore_filter(self, original: bool) -> None:
        try:
            document = self._dump("filter-restore")
            node = selectors.find_filter_switch(document)
            if node is None:
                # Opening and closing details can leave the list scrolled, with
                # the filter off-screen on a reduced viewport.  Return to the
                # top before giving up on the restore.
                document = self._scroll_to_top()
                node = selectors.find_filter_switch(document)
            if node is None:
                self._warn(
                    "could not restore the 'Daily measurements only' filter: "
                    "the switch is no longer visible"
                )
                return
            if selectors.filter_is_checked(node) == original:
                return
            self._tap(node)
            document = self._dump("filter-restore-check")
            node = selectors.find_filter_switch(document)
            if node is None or selectors.filter_is_checked(node) != original:
                self._warn(
                    "could not restore the original 'Daily measurements only' "
                    "filter state; leaving the app as it is"
                )
        except PhoneError as exc:
            self._warn(
                "could not restore the original 'Daily measurements only' "
                f"filter state: {exc.message}"
            )

    def _scroll_to_top(self) -> selectors.UiDocument:
        previous: tuple[str, ...] | None = None
        while True:
            document = self._dump("list-top")
            container = selectors.find_scrollable(document)
            if container is None:
                raise PhoneError(
                    "the History scroll container was not found; cannot return "
                    "to the top of the list"
                )
            rows = selectors.history_rows(document)
            signature = self._visible_signature(rows)
            if previous == signature:
                return document
            previous = signature
            self._swipe_list(container, "down")

    # -- scanning -------------------------------------------------------
    def _scan_pass(self, *, daily: bool) -> None:
        carried_header: str | None = None
        previous_signature: tuple[str, ...] | None = None
        reveal_swipes = 0
        if self.verbose:
            self.logger.info(
                "History scan pass: %s", "daily" if daily else "full"
            )

        while True:
            document = self._dump("history-daily" if daily else "history-full")
            if (
                selectors.find_filter_switch(document) is None
                and selectors.find_readiness_tab(document) is None
            ):
                raise PhoneError(
                    "the History screen is no longer usable while scanning; "
                    "the Kubios UI may have changed"
                )
            container = selectors.find_scrollable(document)
            if container is None:
                raise PhoneError(
                    "the History scroll container was not found while scanning"
                )

            headers = selectors.group_headers(document)
            candidates = selectors.history_row_candidates(document)
            parsed: dict[int, tuple[str, str, int]] = {}
            for row in candidates:
                parsed[row.index] = selectors.parse_history_row(row.content_desc)
            rows = list(candidates)

            items: list[tuple[selectors.UiNode, bool]] = [
                (header, True) for header in headers
            ] + [(row, False) for row in rows]
            items.sort(
                key=lambda item: (
                    item[0].bounds.top if item[0].bounds else 0,
                    item[0].index,
                )
            )

            current_header = carried_header
            saw_header = False
            missing_header = False
            stop = False
            for node, is_header in items:
                if is_header:
                    current_header = node.label
                    saw_header = True
                    continue
                label, category, percent = parsed[node.index]
                if current_header is None:
                    missing_header = True
                    break
                # A row above the first visible header has its real group
                # header above the viewport; the carried header may belong to
                # the next group.  A failed resolution here is ambiguous, not a
                # definitive bad row: a later dump can still read it under the
                # right header.
                ambiguous = not saw_header
                if self.verbose:
                    self.logger.info(
                        "History row: %s | header: %s",
                        node.description,
                        current_header,
                    )
                identity = (label, current_header)
                if identity in self._seen_rows:
                    continue
                self._seen_rows.add(identity)
                try:
                    moment = resolve_history_row(label, current_header, self.clock)
                except DateTimeFormatError:
                    raise
                except InvalidMeasurement as exc:
                    message = (
                        f"measurement {label!r} in {current_header!r} skipped: "
                        f"{exc}"
                    )
                    if ambiguous:
                        self._ambiguous_problems[
                            (label, current_header)
                        ] = message
                    else:
                        self._problems.append(message)
                    continue

                self._resolved_labels.add(label)
                for warning in moment.warnings:
                    self._warn(warning)
                if self.since is not None and moment.local.date() < self.since:
                    stop = True
                    break
                if daily:
                    instant = moment.utc.replace(microsecond=0)
                    self._daily_instants.add(instant)
                    self._daily_local_dates[instant] = (
                        moment.local.date().isoformat()
                    )
                    self._daily_entries += 1

                entry = HistoryEntry(
                    label=label,
                    header=current_header,
                    category=category,
                    percent=percent,
                    moment=moment,
                    content_desc=node.description,
                )
                if moment.utc not in self._entry_by_instant:
                    self._entry_by_instant[moment.utc] = entry
                    self._entries.append(entry)

            if missing_header:
                reveal_swipes += 1
                if reveal_swipes > _REVEAL_HEADER_SWIPES:
                    raise PhoneError(
                        "no valid month/year group header appeared above the "
                        "first visible History row after "
                        f"{_REVEAL_HEADER_SWIPES} swipes"
                    )
                self._swipe_list(container, "down")
                previous_signature = None
                continue

            carried_header = current_header
            if stop:
                return

            signature = self._visible_signature(rows)
            if previous_signature == signature:
                return
            previous_signature = signature
            self._swipe_list(container, "up")

    def _flush_ambiguous_problems(self) -> None:
        reported: set[str] = set()
        for (label, _header), message in self._ambiguous_problems.items():
            if label in self._resolved_labels or label in reported:
                continue
            reported.add(label)
            self._problems.append(message)
        self._ambiguous_problems.clear()

    # -- details --------------------------------------------------------
    def _list_usable(self, document: selectors.UiDocument) -> bool:
        return (
            selectors.find_scrollable(document) is not None
            and (
                selectors.find_filter_switch(document) is not None
                or selectors.find_readiness_tab(document) is not None
            )
        )

    def _find_row(self, entry: HistoryEntry) -> selectors.UiNode:
        restarted = False
        while True:
            document = self._dump("find-row")
            if not self._list_usable(document):
                raise PhoneError(
                    "the History list is not usable while opening a measurement"
                )
            rows = selectors.history_rows(document)
            for row in rows:
                if row.description == entry.content_desc:
                    return row
            container = selectors.find_scrollable(document)
            if container is None:
                raise PhoneError("the History scroll container disappeared")
            previous = self._visible_signature(rows)
            self._swipe_list(container, "up")
            document = self._dump("find-row-next")
            rows = selectors.history_rows(document)
            for row in rows:
                if row.description == entry.content_desc:
                    return row
            if self._visible_signature(rows) == previous:
                if restarted:
                    raise PhoneError(
                        f"the History row {entry.display} disappeared from the "
                        "list and cannot be opened"
                    )
                self._scroll_to_top()
                restarted = True

    def _read_details(self) -> list[Measurement]:
        self._scroll_to_top()
        produced: list[Measurement] = []
        ordered = sorted(
            self._entries, key=lambda entry: entry.instant, reverse=True
        )
        for entry in ordered:
            existing = self.existing.get(entry.instant)
            if existing is not None and not existing.unread_fields:
                continue
            document = self._open_detail(entry)
            if document is None:
                message = (
                    f"measurement {entry.display} skipped: the RESULT detail "
                    "screen or its date header could not be verified"
                )
                self._warn(message)
                self._problems.append(message)
                continue
            fields = self._scroll_detail(document)
            if fields is None:
                self._leave_detail(document)
                message = (
                    f"measurement {entry.display} skipped: the detail ScrollView "
                    "is not usable"
                )
                self._warn(message)
                self._problems.append(message)
                continue
            self._leave_detail(document)
            measurement = self._build_measurement(entry, fields, existing)
            if measurement is not None:
                produced.append(measurement)
        return produced

    def _open_detail(self, entry: HistoryEntry) -> selectors.UiDocument | None:
        expected = detail_header(entry.label)
        for attempt in range(2):
            row = self._find_row(entry)
            self._tap(row)
            document = self._dump("detail")
            if selectors.is_result_screen(document):
                actual = selectors.detail_header(document)
                if actual == expected:
                    return document
                self._warn(
                    f"measurement {entry.display}: detail header {actual!r} "
                    f"does not match {expected!r}; retrying once"
                )
                self._leave_detail(document)
            else:
                self._warn(
                    f"measurement {entry.display}: the RESULT detail screen did "
                    f"not appear (attempt {attempt + 1} of 2)"
                )
                self._return_to_list(document)
        return None

    def _return_to_list(
        self, document: selectors.UiDocument
    ) -> selectors.UiDocument:
        if self._list_usable(document):
            return document
        back = selectors.find_back_button(document)
        if back is None:
            raise PhoneError(
                "the detail screen did not open and no back button was found; "
                "the Kubios UI may have changed"
            )
        self._tap(back)
        document = self._dump("history-after-detail")
        if not self._list_usable(document):
            raise PhoneError(
                "the History list did not become usable after closing the "
                "detail screen; the Kubios UI may have changed"
            )
        return document

    def _leave_detail(self, document: selectors.UiDocument) -> selectors.UiDocument:
        back = selectors.find_back_button(document)
        if back is None:
            raise PhoneError(
                "the detail back button ('Torna indietro' or top-left "
                "ImageButton) was not found; the Kubios UI may have changed"
            )
        self._tap(back)
        document = self._dump("history-after-detail")
        if not self._list_usable(document):
            raise PhoneError(
                "the History list did not become usable after closing the "
                "detail screen; the Kubios UI may have changed"
            )
        return document

    def _scroll_detail(
        self, document: selectors.UiDocument
    ) -> dict[str, str] | None:
        fields: dict[str, str] = {}
        seen_labels: set[str] = set()
        warned_duplicates: set[str] = set()
        no_new_labels = 0
        swipes = 0
        while True:
            page = selectors.extract_detail_fields(document)
            new_labels = set(page) - seen_labels
            for column, value in page.items():
                if column not in fields:
                    fields[column] = value
                elif not fields[column] and value:
                    # The label was visible while its bubble was clipped at the
                    # top edge; a later page can still supply the real value.
                    fields[column] = value
                elif (
                    value
                    and value != fields[column]
                    and column not in warned_duplicates
                ):
                    warned_duplicates.add(column)
                    self._warn(
                        f"detail field {column} was read again with a different "
                        f"value ({fields[column]!r} -> {value!r}); keeping the "
                        "first value"
                    )
            seen_labels.update(new_labels)
            if new_labels:
                no_new_labels = 0
            else:
                no_new_labels += 1

            if no_new_labels >= 2 or swipes >= _DETAIL_SWIPE_LIMIT:
                return fields
            container = selectors.find_scrollable(document)
            if container is None:
                return None
            self._swipe_detail(container)
            swipes += 1
            document = self._dump("detail-scroll")
            if selectors.find_back_button(document) is None:
                return None

    # -- field mapping --------------------------------------------------
    def _build_measurement(
        self,
        entry: HistoryEntry,
        fields: Mapping[str, str],
        existing: Measurement | None,
    ) -> Measurement | None:
        mapping = map_detail_fields(
            measured_at=entry.measured_at,
            readiness_percent=str(entry.percent),
            readiness_category=entry.category,
            fields=fields,
            existing=existing,
        )
        if mapping.core_missing:
            message = (
                f"measurement {entry.display} skipped: RESTING HRV heart rate "
                "or RMSSD is missing or unreadable in the detail"
            )
            self._warn(message)
            self._problems.append(message)
            return None

        if existing is None:
            missing = [
                column
                for column in mapping.unread_fields
                if column not in mapping.unreadable_fields
            ]
            if missing:
                self._warn(
                    f"measurement {entry.display}: optional fields unread: "
                    + ", ".join(missing)
                )
            if mapping.unreadable_fields:
                self._warn(
                    f"measurement {entry.display}: optional fields present but "
                    "unreadable: " + ", ".join(mapping.unreadable_fields)
                )
        return Measurement(
            values=mapping.values,
            unread_fields=mapping.unread_fields,
        )

    # -- helpers --------------------------------------------------------
    def _warn(self, message: str) -> None:
        if message not in self._warnings:
            self._warnings.append(message)
        self.logger.warning(message)
