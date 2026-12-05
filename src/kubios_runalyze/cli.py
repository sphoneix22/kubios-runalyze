"""Command-line orchestration for kubios-runalyze.

The run order is normative (specification section 2.4): parse flags, validate
paths/``--since``/token, take the state lock, read state, read CSV, resolve and
prepare the phone, scan, merge and write the CSV, build the plan, optionally
send, then report.  A failure in the phone phase leaves CSV and state untouched.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
import traceback
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence, TextIO

from . import __version__, output
from .adb import AdbPhone
from .csv_store import CsvStore, merge_measurements
from .datetime_rules import (
    clock_consistency_error,
    desktop_skew_warning,
    format_utc_z,
    hr_carrier,
    parse_phone_clock,
)
from .errors import KubiosError, PhoneError, StorageError, UsageError
from .models import (
    DeviceRef,
    EndpointState,
    Ledger,
    Measurement,
    MeasurementState,
    Plan,
    PlannedMeasurement,
)
from .paths import (
    ensure_debug_dir,
    ensure_writable_file,
    permission_warning,
    resolve_paths,
)
from .phone import Phone, resolve_device
from .planner import build_plan
from .reader import KubiosReader, prepare_app, read_visible_filter_state
from .redact import Redactor
from .runalyze import (
    RunalyzeClient,
    Transport,
    UrllibTransport,
    hr_payload,
    hrv_payload,
)
from .state_store import StateStore
from .token import resolve_token

_SINCE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FINAL_HR_STATUSES = frozenset({"sent", "already_present", "rejected"})
_PROBLEM_STATUSES = frozenset({"rejected", "failed", "blocked"})


class _ParserExit(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


class _ArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that writes to injected streams and never calls sys.exit."""

    def __init__(self, *, stdout: TextIO, stderr: TextIO, **kwargs) -> None:
        self._stdout = stdout
        self._stderr = stderr
        super().__init__(**kwargs)

    def _print_message(self, message: str, file=None) -> None:  # type: ignore[override]
        if not message:
            return
        if file is sys.stderr:
            self._stderr.write(message)
        elif file is sys.stdout or file is None:
            self._stdout.write(message)
        else:
            file.write(message)

    def exit(self, status: int = 0, message: str | None = None) -> None:  # type: ignore[override]
        if message:
            self._print_message(message, sys.stderr)
        raise _ParserExit(status)


class _Redaction:
    """Mutable redactor holder so main() can redact errors after token loading."""

    def __init__(self) -> None:
        self.redactor = Redactor([])

    def set_secret(self, secret: str) -> None:
        self.redactor = Redactor([secret])

    def redact(self, text: str) -> str:
        return self.redactor.redact(text)


def _build_parser(
    env: Mapping[str, str], stdout: TextIO, stderr: TextIO
) -> _ArgumentParser:
    paths = resolve_paths(env=env)
    epilog = (
        "Default CSV:    " + str(paths.csv) + "\n"
        "Default state:  " + str(paths.state) + "\n"
        "Default token:  " + str(paths.token) + "\n"
        "Token override: RUNALYZE_TOKEN, then RUNALYZE_TOKEN_FILE.\n"
        "\n"
        "Exit codes:\n"
        "  0  success (including zero measurements and non-blocking warnings)\n"
        "  1  unexpected internal error\n"
        "  2  usage or configuration (flags, --since, token)\n"
        "  3  phone, ADB or Kubios UI\n"
        "  4  local storage (CSV, state, lock)\n"
        "  5  completed with problems (skipped or rejected data, failed sends)\n"
    )
    parser = _ArgumentParser(
        prog="kubios-runalyze",
        description=(
            "Read Kubios HRV Readiness measurements through ADB, archive them "
            "in a local CSV and preview or send RMSSD/resting heart rate to "
            "Runalyze."
        ),
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        stdout=stdout,
        stderr=stderr,
    )
    parser.add_argument(
        "--csv",
        metavar="PATH",
        help="CSV archive path (default: XDG data dir; env KUBIOS_CSV).",
    )
    parser.add_argument(
        "--state",
        metavar="PATH",
        help="ledger path (default: XDG state dir; env KUBIOS_STATE).",
    )
    parser.add_argument(
        "--serial",
        metavar="SERIAL",
        help="ADB serial; overrides ANDROID_SERIAL and last_device.",
    )
    parser.add_argument(
        "--since",
        metavar="YYYY-MM-DD",
        help="scan only local dates on or after this day; sending is unaffected.",
    )
    parser.add_argument(
        "--all-measurements",
        action="store_true",
        help="also read repeated/extra measurements (daily filter off).",
    )
    parser.add_argument(
        "--send",
        action="store_true",
        help="send pending HRV/RMSSD and resting heart rate to Runalyze.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="log scan details and request payloads; the token stays redacted.",
    )
    parser.add_argument(
        "--debug-dir",
        metavar="DIR",
        help="write UI dumps only to DIR (created 0700); privacy sensitive.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"kubios-runalyze {__version__}",
        help="print the version and exit.",
    )
    parser.add_argument(
        "--where",
        action="version",
        version=str(Path(__file__).resolve().parent),
        help="print the running package path and exit.",
    )
    return parser


def _configure_logging(stderr: TextIO, verbose: bool) -> tuple[logging.Logger, Callable[[], None]]:
    logger = logging.getLogger("kubios_runalyze")
    previous_handlers = list(logger.handlers)
    previous_level = logger.level
    previous_propagate = logger.propagate

    handler = logging.StreamHandler(stderr)
    handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    logger.handlers = [handler]
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.propagate = False

    def restore() -> None:
        logger.handlers = previous_handlers
        logger.setLevel(previous_level)
        logger.propagate = previous_propagate

    return logger, restore


def _parse_since(value: str | None) -> date | None:
    if value is None:
        return None
    if _SINCE.fullmatch(value) is None:
        raise UsageError("--since must be a date in YYYY-MM-DD format")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise UsageError(f"--since is not a valid date: {value}") from exc


def _utc_stamp(now: Callable[[], datetime]) -> str:
    return format_utc_z(_as_utc(now()))


def _device_ref(device, stamp: str) -> DeviceRef:
    return DeviceRef(
        serial=device.serial,
        transport=device.transport,
        last_seen_at=stamp,
    )


def _measurement_key(measurement: Measurement) -> str | None:
    try:
        return measurement.utc_key
    except (TypeError, ValueError):
        return None


def _ensure_measurement_state(
    ledger: Ledger, key: str, local_date: str
) -> MeasurementState:
    state = ledger.measurements.get(key)
    if state is None:
        state = MeasurementState(local_date=local_date)
        ledger.measurements[key] = state
    return state


def _mark_hr_alternates(ledger: Ledger, plan: Plan, local_date: str) -> None:
    """Apply the planner's same-day marks for one local date."""
    for key in plan.hr_skip_marks.get(local_date, ()):
        state = _ensure_measurement_state(ledger, key, local_date)
        if state.hr is None:
            state.hr = EndpointState(
                status="skipped",
                attempts=0,
                reason="same_day_heart_rate",
            )


def _apply_confirmed_hr_marks(ledger: Ledger, plan: Plan) -> None:
    """Persist marks whose chosen HR was already final before this run."""
    planned_by_key = {
        _measurement_key(planned.measurement): planned
        for planned in plan.rows
    }
    for local_date, chosen_key in plan.hr_choices.items():
        planned = planned_by_key.get(chosen_key)
        if planned is None:
            continue
        final = (
            planned.hr_state is not None
            and planned.hr_state.status in _FINAL_HR_STATUSES
        )
        if final or planned.hr.persist_rejected:
            _mark_hr_alternates(ledger, plan, local_date)


def _write_state(
    store: StateStore,
    ledger: Ledger,
    now: Callable[[], datetime],
    *,
    after_success: bool = False,
) -> None:
    ledger.updated_at = _utc_stamp(now)
    try:
        store.write(ledger)
    except StorageError as exc:
        if after_success:
            raise StorageError(
                "state could not be written after Runalyze accepted the "
                "request; the next run will see the value as already present. "
                + exc.message
            ) from exc
        raise


def _record_outcome(
    store: StateStore,
    ledger: Ledger,
    planned: PlannedMeasurement,
    endpoint: str,
    outcome,
    now: Callable[[], datetime],
    *,
    plan: Plan,
) -> None:
    measurement = planned.measurement
    key = _measurement_key(measurement)
    if key is None:
        raise StorageError(
            f"cannot record a send outcome for {measurement.measured_at!r}"
        )
    state = _ensure_measurement_state(ledger, key, measurement.local_date)
    previous = getattr(state, endpoint)
    attempts = (previous.attempts if previous is not None else 0) + 1
    setattr(
        state,
        endpoint,
        EndpointState(
            status=outcome.status,
            attempts=attempts,
            last_attempt_at=_utc_stamp(now),
            http_status=outcome.http_status,
            reason=outcome.reason,
        ),
    )
    if (
        endpoint == "hr"
        and planned.hr_selected
        and outcome.status in _FINAL_HR_STATUSES
    ):
        _mark_hr_alternates(ledger, plan, measurement.local_date)
    _write_state(
        store,
        ledger,
        now,
        after_success=outcome.status in {"sent", "already_present"},
    )


def _persist_local_rejection(
    store: StateStore,
    ledger: Ledger,
    planned: PlannedMeasurement,
    endpoint: str,
    now: Callable[[], datetime],
    *,
    plan: Plan,
) -> None:
    measurement = planned.measurement
    key = _measurement_key(measurement)
    if key is None:
        return
    state = _ensure_measurement_state(ledger, key, measurement.local_date)
    previous = getattr(state, endpoint)
    setattr(
        state,
        endpoint,
        EndpointState(
            status="rejected",
            attempts=previous.attempts if previous is not None else 0,
            last_attempt_at=(
                previous.last_attempt_at if previous is not None else None
            ),
            http_status=None,
            reason="validation",
        ),
    )
    if endpoint == "hr" and planned.hr_selected:
        _mark_hr_alternates(ledger, plan, measurement.local_date)
    _write_state(store, ledger, now)


def _local_action_problems(plan: Plan) -> list[str]:
    problems: list[str] = []
    for planned in plan.rows:
        measurement = planned.measurement
        for name, action in (("HRV", planned.hrv), ("HR", planned.hr)):
            if action.persist_rejected or (
                action.kind == "skip" and action.reason == "validation"
            ):
                problems.append(
                    f"{name} {measurement.measured_at}: local validation "
                    "failed; no request was made"
                )
    return problems


def _state_problems(ledger: Ledger) -> list[str]:
    problems: list[str] = []
    for key in sorted(ledger.measurements):
        state = ledger.measurements[key]
        for name, endpoint in (("HRV", state.hrv), ("HR", state.hr)):
            if endpoint is not None and endpoint.status in _PROBLEM_STATUSES:
                problems.append(f"{name} {key}: {output.state_label(endpoint)}")
    return problems


def _should_write_csv(store: CsvStore, changed: bool) -> bool:
    if not store.exists:
        return True
    if changed:
        return True
    try:
        return store.path.stat().st_size == 0
    except OSError as exc:
        raise StorageError(f"cannot inspect {store.path}: {exc}") from exc


def _dedupe(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def _make_client(
    token: str,
    *,
    transport_factory: Callable[[], Transport] | None,
    sleep,
    redactor: Redactor,
) -> RunalyzeClient:
    transport = (
        transport_factory() if transport_factory is not None else UrllibTransport()
    )
    return RunalyzeClient(
        token,
        transport=transport,
        sleep=sleep,
        redactor=redactor,
    )


def _log_payload(
    logger: logging.Logger,
    redactor: Redactor,
    name: str,
    measurement: Measurement,
) -> None:
    try:
        payload = hrv_payload(measurement) if name == "HRV" else hr_payload(measurement)
    except (TypeError, ValueError):
        return
    logger.info(
        "%s payload: %s",
        name,
        redactor.redact(json.dumps(payload, sort_keys=True)),
    )


def _send_plan(
    plan: Plan,
    *,
    token: str,
    ledger: Ledger,
    state_store: StateStore,
    now: Callable[[], datetime],
    sleep,
    logger: logging.Logger,
    verbose: bool,
    redaction: _Redaction,
    transport_factory: Callable[[], Transport] | None,
    stdout: TextIO,
) -> list[str]:
    client: RunalyzeClient | None = None
    outcomes: list[str] = []

    for planned in plan.rows:
        measurement = planned.measurement
        if not measurement.core_complete:
            continue
        for endpoint, action in (("hrv", planned.hrv), ("hr", planned.hr)):
            name = "HRV" if endpoint == "hrv" else "HR"
            if action.kind == "invalid":
                continue
            if action.persist_rejected:
                _persist_local_rejection(
                    state_store,
                    ledger,
                    planned,
                    endpoint,
                    now,
                    plan=plan,
                )
                outcomes.append(
                    f"{name} {measurement.utc_key}: rejected (local validation, "
                    "no request)"
                )
                stdout.flush()
                continue
            if not action.wants_send:
                continue
            if endpoint == "hr":
                utc_date = measurement.utc_instant.date().isoformat()
                if utc_date != measurement.local_date:
                    message = (
                        f"heart rate for local date {measurement.local_date} "
                        f"(UTC date {utc_date}) uses carrier "
                        f"{hr_carrier(measurement.measured_at)}; the local and "
                        "UTC dates differ"
                    )
                    if message not in plan.warnings:
                        plan.warnings.append(message)
            if verbose:
                _log_payload(logger, redaction.redactor, name, measurement)
            if client is None:
                client = _make_client(
                    token,
                    transport_factory=transport_factory,
                    sleep=sleep,
                    redactor=redaction.redactor,
                )
            send = client.send_hrv if endpoint == "hrv" else client.send_hr
            result = send(measurement)
            _record_outcome(
                state_store,
                ledger,
                planned,
                endpoint,
                result,
                now,
                plan=plan,
            )
            label = f"{name} {measurement.utc_key}: {result.status}"
            if result.http_status is not None:
                label += f" (HTTP {result.http_status})"
            if result.reason:
                label += f" [{result.reason}]"
            outcomes.append(label)
            logger.info("%s", label)
            if result.status in {"blocked", "failed"}:
                logger.warning("send aborted after %s", label)
                return outcomes
    return outcomes


def _run_locked(
    *,
    args,
    env: Mapping[str, str],
    paths,
    since: date | None,
    debug_dir: Path | None,
    token: str | None,
    state_store: StateStore,
    csv_store: CsvStore,
    stdout: TextIO,
    stderr: TextIO,
    phone_factory: Callable[[], Phone] | None,
    transport_factory: Callable[[], Transport] | None,
    now: Callable[[], datetime],
    sleep,
    logger: logging.Logger,
    redaction: _Redaction,
) -> int:
    warnings: list[str] = []
    problems: list[str] = []

    def warn(message: str) -> None:
        if message not in warnings:
            warnings.append(message)
        logger.warning("%s", message)

    ledger = state_store.read()
    state_warning = permission_warning(paths.state)
    if state_warning:
        warn(state_warning)

    existing = csv_store.read()
    csv_warning = permission_warning(paths.csv)
    if csv_warning:
        warn(csv_warning)

    serial = args.serial or env.get("ANDROID_SERIAL") or None
    phone = phone_factory() if phone_factory is not None else AdbPhone()
    device = resolve_device(phone, serial=serial, last_device=ledger.last_device)
    phone.set_serial(device.serial)
    logger.info("Device: %s (%s)", device.serial, device.transport)

    # Kubios resets the filter when it is restarted; capture the user's choice
    # from the current screen before prepare_app force-stops the app.
    original_filter = read_visible_filter_state(phone)
    prepare_app(phone, sleep=sleep)
    clock = parse_phone_clock(phone.read_clock())
    logger.info(
        "Phone clock: %s, zone %s",
        clock.local_now.isoformat(timespec="seconds"),
        clock.zone,
    )
    if since is not None and since > clock.local_date:
        raise UsageError(
            f"--since {since.isoformat()} is in the future compared with the "
            f"phone local date {clock.local_date.isoformat()}"
        )
    skew = desktop_skew_warning(clock, _as_utc(now()))
    if skew:
        warn(skew)

    logger.info(
        "Scanning History (%s, since %s)",
        "all measurements" if args.all_measurements else "daily",
        since.isoformat() if since else "unset",
    )
    reader = KubiosReader(
        phone,
        clock=clock,
        all_measurements=args.all_measurements,
        since=since,
        existing={
            measurement.utc_instant: measurement for measurement in existing
        },
        original_filter=original_filter,
        debug_dir=debug_dir,
        logger=logger,
        verbose=args.verbose,
        sleep=sleep,
    )
    result = reader.read()
    final_clock = parse_phone_clock(phone.read_clock())
    logger.info(
        "Phone clock after scan: %s, zone %s",
        final_clock.local_now.isoformat(timespec="seconds"),
        final_clock.zone,
    )
    inconsistency = clock_consistency_error(clock, final_clock)
    if inconsistency:
        raise PhoneError(inconsistency)

    for message in result.warnings:
        warn(message)
    for message in result.problems:
        if message not in problems:
            problems.append(message)
        logger.warning("%s", message)
    logger.info(
        "Measurements read: %d; daily instants: %d",
        len(result.measurements),
        len(result.daily_instants),
    )

    merge = merge_measurements(existing, result.measurements)
    for message in merge.warnings:
        warn(message)
    for note in merge.notes:
        warn(f"duplicate history row: {note}")
    for message in merge.problems:
        if message not in problems:
            problems.append(message)
        logger.warning("%s", message)

    # Build the plan first: an incoherent ledger must stop the run before any
    # CSV write (specification 2.4 and 7.3).
    plan = build_plan(
        merge.measurements,
        ledger,
        daily_instants=result.daily_instants,
        daily_local_dates=result.daily_local_dates,
    )

    if _should_write_csv(csv_store, merge.changed):
        csv_store.write(merge.measurements)
    logger.info(
        "CSV rows: %d existing, %d added, %d updated",
        len(existing),
        merge.added,
        merge.updated,
    )
    logger.info(
        "Plan counts: new=%d partial=%d complete=%d skipped=%d invalid=%d",
        plan.counts.new,
        plan.counts.partial,
        plan.counts.complete,
        plan.counts.skipped,
        plan.counts.invalid,
    )
    for planned in plan.rows:
        for name, action in (("HRV", planned.hrv), ("HR", planned.hr)):
            if action.kind == "skip" and action.reason:
                logger.info(
                    "%s %s skipped: %s",
                    name,
                    planned.measurement.measured_at,
                    action.reason,
                )
    stdout.write(output.render_preview(plan) + "\n")

    outcomes: list[str] = []
    if args.send:
        assert token is not None
        stamp = _utc_stamp(now)
        ledger.last_device = _device_ref(device, stamp)
        _apply_confirmed_hr_marks(ledger, plan)
        _write_state(state_store, ledger, now)
        stderr.write(output.SEND_NOTICE + "\n")
        stderr.flush()
        outcomes = _send_plan(
            plan,
            token=token,
            ledger=ledger,
            state_store=state_store,
            now=now,
            sleep=sleep,
            logger=logger,
            verbose=args.verbose,
            redaction=redaction,
            transport_factory=transport_factory,
            stdout=stdout,
        )

    for message in plan.warnings:
        warn(message)
    for message in plan.problems:
        if message not in problems:
            problems.append(message)
        logger.warning("%s", message)
    problems.extend(_local_action_problems(plan))
    problems.extend(_state_problems(ledger))
    problems = _dedupe(problems)

    exit_code = 5 if problems else 0
    stdout.write(
        output.render_summary(
            plan,
            problems=problems,
            warnings=warnings,
            outcomes=outcomes,
            exit_code=exit_code,
        )
        + "\n"
    )
    stdout.flush()
    logger.info("Run finished with exit code %d", exit_code)
    return exit_code


def _as_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None or moment.utcoffset() is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _execute(
    args,
    *,
    env: Mapping[str, str],
    stdout: TextIO,
    stderr: TextIO,
    phone_factory: Callable[[], Phone] | None,
    transport_factory: Callable[[], Transport] | None,
    now: Callable[[], datetime],
    sleep,
    logger: logging.Logger,
    redaction: _Redaction,
) -> int:
    paths = resolve_paths(
        env=env,
        cli_csv=args.csv,
        cli_state=args.state,
    )
    ensure_writable_file(paths.csv)
    ensure_writable_file(paths.state)
    since = _parse_since(args.since)
    debug_dir = None
    if args.debug_dir:
        debug_dir = ensure_debug_dir(Path(args.debug_dir).absolute())
        logger.warning(
            "--debug-dir is enabled: UI dumps in %s may contain personal "
            "health data; keep the directory private (0700) and delete it "
            "when no longer needed.",
            debug_dir,
        )

    token: str | None = None
    if args.send:
        token = resolve_token(env=env, token_path=paths.token)
        redaction.set_secret(token)

    state_store = StateStore(paths.state)
    csv_store = CsvStore(paths.csv)
    logger.info(
        "kubios-runalyze %s: %s run",
        __version__,
        "send" if args.send else "preview",
    )
    logger.info("CSV path: %s", paths.csv)
    logger.info("State path: %s", paths.state)

    with state_store.lock():
        return _run_locked(
            args=args,
            env=env,
            paths=paths,
            since=since,
            debug_dir=debug_dir,
            token=token,
            state_store=state_store,
            csv_store=csv_store,
            stdout=stdout,
            stderr=stderr,
            phone_factory=phone_factory,
            transport_factory=transport_factory,
            now=now,
            sleep=sleep,
            logger=logger,
            redaction=redaction,
        )


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    phone_factory: Callable[[], Phone] | None = None,
    transport_factory: Callable[[], Transport] | None = None,
    now: Callable[[], datetime] | None = None,
    sleep=time.sleep,
) -> int:
    """Run the CLI once and return the exit code (specification 9.5)."""

    environment = dict(os.environ if env is None else env)
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    clock = now if now is not None else (lambda: datetime.now(timezone.utc))

    parser = _build_parser(environment, out, err)
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except _ParserExit as exc:
        return exc.code

    logger, restore_logging = _configure_logging(err, args.verbose)
    redaction = _Redaction()
    try:
        return _execute(
            args,
            env=environment,
            stdout=out,
            stderr=err,
            phone_factory=phone_factory,
            transport_factory=transport_factory,
            now=clock,
            sleep=sleep,
            logger=logger,
            redaction=redaction,
        )
    except KubiosError as exc:
        err.write(f"error: {redaction.redact(exc.message)}\n")
        err.flush()
        return exc.exit_code
    except Exception as exc:  # noqa: BLE001 - the CLI owns the exit code
        if args.verbose:
            traceback.print_exc(file=err)
        else:
            message = redaction.redact(f"{type(exc).__name__}: {exc}")
            err.write(f"error: unexpected failure: {message}\n")
        err.flush()
        return 1
    finally:
        restore_logging()


def run() -> None:
    """Console-script entry point."""

    raise SystemExit(main())
