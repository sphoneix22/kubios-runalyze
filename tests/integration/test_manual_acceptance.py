"""Regression tests for the bash manual-acceptance wizard helpers.

The wizard is not part of the runtime, but two bugs found during acceptance
were in its generated smoke data: a ledger without ``last_device`` (exit 4,
before any HTTP request) and a test date that already had a daily measurement
(so the HR test row was skipped).  These tests execute the exact bash helpers
with a temporary CSV and read the result with the production StateStore.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from kubios_runalyze.csv_store import CsvStore
from kubios_runalyze.models import VALUE_COLUMNS, Measurement
from kubios_runalyze.state_store import StateStore

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "manual-acceptance.sh"
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(
    BASH is None, reason="the manual-acceptance wizard requires bash"
)


def _measurement(measured_at: str = "2026-12-01T06:55:00+01:00") -> Measurement:
    values = {name: "" for name in VALUE_COLUMNS}
    values.update(
        {
            "measured_at": measured_at,
            "readiness_percent": "61",
            "readiness_category": "Normal readiness",
            "heart_rate_bpm": "74",
            "rmssd_ms": "44",
        }
    )
    return Measurement(values=values)


_FUNCTION = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\(\)\s*\{")


def _function(name: str) -> str:
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    try:
        start = next(
            index for index, line in enumerate(lines) if line.startswith(f"{name}()")
        )
    except StopIteration as exc:  # pragma: no cover - protects a broken edit
        raise AssertionError(f"{name} not found in {SCRIPT}") from exc
    end = next(
        index
        for index in range(start + 1, len(lines))
        if _FUNCTION.match(lines[index])
    )
    return "\n".join(lines[start:end])


def _run(script: str, *, csv_path: Path | None = None, state_path: Path | None = None) -> str:
    env = {
        **os.environ,
        "PYTHON": sys.executable,
        "SMOKE_CSV": str(csv_path or ""),
        "SMOKE_STATE": str(state_path or ""),
    }
    result = subprocess.run(
        [BASH, "-c", script],
        cwd=REPO,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def test_mark_smoke_rows_done_writes_a_state_the_tool_can_read(
    tmp_path: Path,
) -> None:
    csv_path = tmp_path / "smoke.csv"
    state_path = tmp_path / "smoke-state.json"
    measurement = _measurement()
    CsvStore(csv_path).write([measurement])

    _run(
        _function("mark_smoke_rows_done") + "\nmark_smoke_rows_done\n",
        csv_path=csv_path,
        state_path=state_path,
    )

    ledger = StateStore(state_path).read()

    assert ledger.last_device is None
    assert set(ledger.measurements) == {measurement.utc_key}


def test_explicit_smoke_date_with_a_real_measurement_is_detected(
    tmp_path: Path,
) -> None:
    csv_path = tmp_path / "smoke.csv"
    CsvStore(csv_path).write([_measurement()])
    function = _function("date_in_smoke_csv")

    busy = _run(
        function + '\ndate_in_smoke_csv "2026-12-01"\n',
        csv_path=csv_path,
    )
    free = _run(
        function + '\ndate_in_smoke_csv "2020-01-02"\n',
        csv_path=csv_path,
    )

    assert busy == "yes\n"
    assert free == ""
