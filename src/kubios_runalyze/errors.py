"""Typed errors carrying the CLI exit code they map to.

Exit codes are defined in the specification, section 9.5.  Services raise the
most specific subclass; the CLI turns it into a message and an exit status.
"""

from __future__ import annotations


class KubiosError(Exception):
    """Base class for expected failures."""

    exit_code = 1

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class UsageError(KubiosError):
    """Invalid flags, configuration or token (exit 2)."""

    exit_code = 2


class PhoneError(KubiosError):
    """Phone transport, ADB or Kubios UI failure (exit 3)."""

    exit_code = 3


class DateTimeFormatError(PhoneError):
    """A History label or group header is not in a supported format (exit 3)."""


class StorageError(KubiosError):
    """Local CSV, state or lock problem (exit 4)."""

    exit_code = 4


class ProblemError(KubiosError):
    """Completed with non-fatal problems (exit 5)."""

    exit_code = 5


class InvalidMeasurement(ValueError):
    """A single measurement has a semantically invalid date/time.

    This is not fatal for the run: the reader reports it as a problem and skips
    the measurement, so the process exits 5 after the other rows are handled.
    """
