"""Deterministic paths and local write guards.

The specification (section 9.3) defines where the CSV, the state file and the
token live on POSIX and Windows.  Resolution never touches the filesystem: the
environment and the platform are injected so the same rules can be exercised
offline, including the Windows branch on any host.
"""

from __future__ import annotations

import ntpath
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from .errors import StorageError


@dataclass(frozen=True)
class Paths:
    csv: Path
    state: Path
    token: Path


def _home(env: Mapping[str, str]) -> str:
    return env.get("HOME") or env.get("USERPROFILE") or str(Path.home())


def _absolute(raw: str, platform: str) -> Path:
    if platform == "win32":
        if not ntpath.isabs(raw):
            raw = ntpath.join(os.getcwd(), raw)
        return Path(raw)
    return Path(raw).absolute()


def resolve_paths(
    *,
    env: Mapping[str, str],
    cli_csv: str | None = None,
    cli_state: str | None = None,
    platform: str = sys.platform,
) -> Paths:
    home = _home(env)
    if platform == "win32":
        local = env.get("LOCALAPPDATA") or ntpath.join(home, "AppData", "Local")
        roaming = env.get("APPDATA") or ntpath.join(home, "AppData", "Roaming")
        default_csv = ntpath.join(local, "hrv", "kubios-readiness.csv")
        default_state = ntpath.join(local, "hrv", "state.json")
        token = ntpath.join(roaming, "hrv", "runalyze-token")
    else:
        data_home = env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
        state_home = env.get("XDG_STATE_HOME") or os.path.join(home, ".local", "state")
        config_home = env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
        default_csv = os.path.join(data_home, "hrv", "kubios-readiness.csv")
        default_state = os.path.join(state_home, "hrv", "state.json")
        token = os.path.join(config_home, "hrv", "runalyze-token")

    csv_raw = cli_csv or env.get("KUBIOS_CSV") or default_csv
    state_raw = cli_state or env.get("KUBIOS_STATE") or default_state
    return Paths(
        csv=_absolute(csv_raw, platform),
        state=_absolute(state_raw, platform),
        token=_absolute(token, platform),
    )


def _create_private_dir(path: Path) -> None:
    """Create ``path`` and every missing ancestor with exact mode ``0700``."""
    missing: list[Path] = []
    current = path
    while not current.exists() and current != current.parent:
        missing.append(current)
        current = current.parent
    for directory in reversed(missing):
        try:
            directory.mkdir(mode=0o700)
            directory.chmod(0o700)
        except OSError as exc:
            raise StorageError(
                f"cannot create directory {directory}: {exc}"
            ) from exc
    if not path.is_dir():
        raise StorageError(f"{path} is not a directory")


def ensure_parent_dir(path: Path) -> None:
    """Create ``path``'s parent directory with mode ``0700`` when missing."""
    parent = path.parent
    if parent.is_dir():
        return
    _create_private_dir(parent)


def ensure_writable_file(path: Path) -> None:
    """Reject paths that are directories or cannot be written.

    A missing file is acceptable when its nearest existing ancestor is a
    writable directory; the ``0600`` creation itself belongs to the atomic
    writer in ``csv_store``/``state_store``.
    """
    if path.exists():
        if path.is_dir():
            raise StorageError(f"{path} is a directory")
        if not os.access(path, os.W_OK):
            raise StorageError(f"{path} is not writable")
        return
    ancestor = path.parent
    while not ancestor.exists() and ancestor != ancestor.parent:
        ancestor = ancestor.parent
    if not ancestor.is_dir() or not os.access(ancestor, os.W_OK):
        raise StorageError(f"cannot write {path}")


def ensure_debug_dir(path: Path) -> Path:
    """Create the debug-dump directory with mode ``0700`` when missing."""
    if path.is_dir():
        return path
    _create_private_dir(path)
    return path


def permission_warning(path: Path) -> str | None:
    """Warn when a CSV/state file is readable by group or others.

    The permissions are deliberately left untouched: the specification asks
    for a warning only.
    """
    if os.name == "nt":
        return None
    try:
        mode = path.stat().st_mode
    except OSError:
        return None
    if stat.S_IMODE(mode) & 0o044:
        return (
            f"{path} is readable by group or others; "
            f"run chmod 600 {path} to restrict access"
        )
    return None
