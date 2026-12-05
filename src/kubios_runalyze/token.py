"""Resolve the Runalyze API token from the environment or a file.

The token must never appear in argv, logs or exception messages.  Files on
POSIX are expected to be private to their owner; permissions are reported, not
fixed automatically.
"""

from __future__ import annotations

import stat
import sys
from pathlib import Path
from typing import Mapping

from .errors import UsageError

TOKEN_ENV = "RUNALYZE_TOKEN"
TOKEN_FILE_ENV = "RUNALYZE_TOKEN_FILE"


def _read_token_file(path: Path, *, platform: str) -> str:
    try:
        info = path.stat()
    except OSError as exc:
        raise UsageError(
            f"Runalyze token not configured: create {path} with mode 0600 "
            f"or set {TOKEN_ENV}."
        ) from exc

    if not stat.S_ISREG(info.st_mode):
        raise UsageError(
            f"Runalyze token path {path} is not a regular file; "
            f"create it with mode 0600 or set {TOKEN_ENV}."
        )

    if platform != "win32":
        # 0o077 covers every group/other bit: such a file is more permissive
        # than the required 0600 and is rejected instead of silently fixed.
        if info.st_mode & 0o077:
            raise UsageError(
                f"Runalyze token file {path} is readable by group/others; "
                f"run chmod 600 {path}."
            )
        if not info.st_mode & stat.S_IRUSR:
            raise UsageError(
                f"Runalyze token file {path} is not readable; run chmod 600 {path}."
            )

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise UsageError(
            f"Runalyze token file {path} could not be read; "
            f"run chmod 600 {path}."
        ) from exc

    token = text.strip()
    if not token:
        raise UsageError(
            f"Runalyze token file {path} is empty; write the token or set "
            f"{TOKEN_ENV}."
        )
    return token


def resolve_token(
    *,
    env: Mapping[str, str],
    token_path: Path,
    platform: str = sys.platform,
) -> str:
    """Return the token following the specification precedence.

    ``RUNALYZE_TOKEN`` wins over ``RUNALYZE_TOKEN_FILE``, which wins over the
    default ``token_path`` passed by the CLI.  An explicitly named file that is
    missing is an error, not a reason to fall back to the default.
    """

    if TOKEN_ENV in env:
        token = env[TOKEN_ENV].strip()
        if not token:
            raise UsageError(
                f"Runalyze token is empty: set {TOKEN_ENV} or create "
                f"{token_path} with mode 0600."
            )
        return token

    if TOKEN_FILE_ENV in env:
        raw_path = env[TOKEN_FILE_ENV].strip()
        if not raw_path:
            raise UsageError(
                f"{TOKEN_FILE_ENV} is empty: point it to the token file or "
                f"unset it."
            )
        return _read_token_file(Path(raw_path), platform=platform)

    return _read_token_file(token_path, platform=platform)
