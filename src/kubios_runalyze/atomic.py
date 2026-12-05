"""Shared atomic file replacement for the CSV archive and the ledger."""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path

from .errors import StorageError
from .paths import ensure_parent_dir


def atomic_write(path: Path, payload: bytes, *, error_prefix: str) -> None:
    """Replace ``path`` atomically, preserving an existing file's permissions."""
    target = Path(path)
    ensure_parent_dir(target)
    try:
        target_stat = target.stat()
    except FileNotFoundError:
        existing_mode: int | None = None
    except OSError as exc:
        raise StorageError(f"{error_prefix} {target}: {exc}") from exc
    else:
        if stat.S_ISDIR(target_stat.st_mode):
            raise StorageError(f"{error_prefix} {target}: path is a directory")
        existing_mode = stat.S_IMODE(target_stat.st_mode)

    descriptor: int | None = None
    temporary: Path | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
        )
        temporary = Path(temporary_name)
        handle = os.fdopen(descriptor, "wb")
        descriptor = None
        with handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600 if existing_mode is None else existing_mode)
        os.replace(temporary, target)
        temporary = None
        if os.name == "posix":
            _fsync_directory(target.parent)
    except OSError as exc:
        raise StorageError(f"{error_prefix} {target}: {exc}") from exc
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        if temporary is not None:
            try:
                temporary.unlink()
            except OSError:
                pass


def _fsync_directory(directory: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(directory, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
