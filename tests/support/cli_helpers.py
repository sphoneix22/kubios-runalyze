"""Shared XDG environment and file-path helpers for the CLI tests."""

from __future__ import annotations

from pathlib import Path


def make_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {
        "HOME": str(tmp_path / "home"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
    }
    env.update(extra)
    return env


def csv_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "hrv" / "kubios-readiness.csv"


def state_path(tmp_path: Path) -> Path:
    return tmp_path / "state" / "hrv" / "state.json"


def token_path(tmp_path: Path) -> Path:
    return tmp_path / "config" / "hrv" / "runalyze-token"


def write_token(
    tmp_path: Path, token: str = "fake-token-value"
) -> Path:
    path = token_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path
