import os
import stat
from pathlib import Path

import pytest

from kubios_runalyze.errors import StorageError
from kubios_runalyze.paths import (
    ensure_debug_dir,
    ensure_parent_dir,
    ensure_writable_file,
    permission_warning,
    resolve_paths,
)


def test_posix_defaults_follow_xdg() -> None:
    paths = resolve_paths(env={"HOME": "/home/tester"}, platform="linux")

    assert paths.csv == Path("/home/tester/.local/share/hrv/kubios-readiness.csv")
    assert paths.state == Path("/home/tester/.local/state/hrv/state.json")
    assert paths.token == Path("/home/tester/.config/hrv/runalyze-token")


def test_posix_xdg_overrides_and_empty_values() -> None:
    paths = resolve_paths(
        env={
            "HOME": "/home/tester",
            "XDG_DATA_HOME": "/srv/data",
            "XDG_STATE_HOME": "",
            "XDG_CONFIG_HOME": "/srv/config",
        },
        platform="linux",
    )

    assert paths.csv == Path("/srv/data/hrv/kubios-readiness.csv")
    assert paths.state == Path("/home/tester/.local/state/hrv/state.json")
    assert paths.token == Path("/srv/config/hrv/runalyze-token")


def test_windows_defaults_use_local_appdata_and_appdata() -> None:
    paths = resolve_paths(
        env={
            "LOCALAPPDATA": r"C:\Users\me\AppData\Local",
            "APPDATA": r"C:\Users\me\AppData\Roaming",
        },
        platform="win32",
    )

    assert str(paths.csv) == r"C:\Users\me\AppData\Local\hrv\kubios-readiness.csv"
    assert str(paths.state) == r"C:\Users\me\AppData\Local\hrv\state.json"
    assert str(paths.token) == r"C:\Users\me\AppData\Roaming\hrv\runalyze-token"


def test_cli_flag_beats_env_and_env_beats_default(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    paths = resolve_paths(
        env={
            "HOME": "/home/tester",
            "KUBIOS_CSV": "env.csv",
            "KUBIOS_STATE": "env-state.json",
        },
        cli_csv="cli.csv",
        platform="linux",
    )

    assert paths.csv == tmp_path / "cli.csv"
    assert paths.state == tmp_path / "env-state.json"
    assert paths.token == Path("/home/tester/.config/hrv/runalyze-token")


def test_relative_paths_are_resolved_from_the_current_directory(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    paths = resolve_paths(
        env={"HOME": str(tmp_path / "home")},
        cli_csv="data/out.csv",
        cli_state="state.json",
        platform="linux",
    )

    assert paths.csv == tmp_path / "data" / "out.csv"
    assert paths.state == tmp_path / "state.json"


def test_empty_xdg_variables_fall_back_to_the_home_defaults(tmp_path) -> None:
    paths = resolve_paths(
        env={
            "HOME": str(tmp_path),
            "XDG_DATA_HOME": "",
            "XDG_STATE_HOME": "",
            "XDG_CONFIG_HOME": "",
        },
        platform="linux",
    )

    assert paths.csv == tmp_path / ".local/share/hrv/kubios-readiness.csv"
    assert paths.state == tmp_path / ".local/state/hrv/state.json"
    assert paths.token == tmp_path / ".config/hrv/runalyze-token"


def test_resolve_paths_has_no_filesystem_side_effects(tmp_path) -> None:
    home = tmp_path / "home"

    resolve_paths(env={"HOME": str(home)}, platform="linux")

    assert not home.exists()


def test_ensure_parent_dir_creates_it_with_0700(tmp_path) -> None:
    target = tmp_path / "nested" / "data" / "measurements.csv"

    ensure_parent_dir(target)

    parent = target.parent
    assert parent.is_dir()
    assert stat.S_IMODE(parent.stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "nested").stat().st_mode) == 0o700


def test_ensure_parent_dir_wraps_os_errors_in_storage_error(tmp_path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")

    with pytest.raises(StorageError, match=str(blocker)):
        ensure_parent_dir(blocker / "measurements.csv")


def test_ensure_writable_file_accepts_an_existing_writable_file(tmp_path) -> None:
    target = tmp_path / "measurements.csv"
    target.write_text("already here", encoding="utf-8")

    ensure_writable_file(target)

    assert target.read_text(encoding="utf-8") == "already here"


def test_ensure_writable_file_accepts_a_new_file_in_a_writable_directory(
    tmp_path,
) -> None:
    ensure_writable_file(tmp_path / "measurements.csv")


def test_ensure_writable_file_rejects_a_directory(tmp_path) -> None:
    with pytest.raises(StorageError, match=str(tmp_path)) as excinfo:
        ensure_writable_file(tmp_path)

    assert excinfo.value.exit_code == 4


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root can write regardless of mode bits",
)
def test_ensure_writable_file_rejects_a_read_only_file(tmp_path) -> None:
    target = tmp_path / "measurements.csv"
    target.write_text("data", encoding="utf-8")
    target.chmod(0o400)

    with pytest.raises(StorageError, match=str(target)):
        ensure_writable_file(target)


def test_ensure_debug_dir_creates_it_with_0700_and_returns_it(tmp_path) -> None:
    target = tmp_path / "dumps" / "run-1"

    result = ensure_debug_dir(target)

    assert result == target
    assert target.is_dir()
    assert stat.S_IMODE(target.stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "dumps").stat().st_mode) == 0o700


def test_ensure_debug_dir_keeps_an_existing_directory(tmp_path) -> None:
    target = tmp_path / "dumps"
    target.mkdir(mode=0o755)
    target.chmod(0o755)

    assert ensure_debug_dir(target) == target
    assert stat.S_IMODE(target.stat().st_mode) == 0o755


def test_ensure_debug_dir_rejects_a_file(tmp_path) -> None:
    target = tmp_path / "dumps"
    target.write_text("not a directory", encoding="utf-8")

    with pytest.raises(StorageError, match=str(target)):
        ensure_debug_dir(target)


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits only")
def test_permission_warning_is_silent_for_0600_or_missing(tmp_path) -> None:
    private = tmp_path / "private.csv"
    private.write_text("data", encoding="utf-8")
    private.chmod(0o600)

    assert permission_warning(private) is None
    assert permission_warning(tmp_path / "missing.csv") is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits only")
@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644])
def test_permission_warning_reports_group_or_other_readable_files(
    tmp_path, mode: int
) -> None:
    target = tmp_path / "shared.csv"
    target.write_text("data", encoding="utf-8")
    target.chmod(mode)

    warning = permission_warning(target)

    assert warning is not None
    assert str(target) in warning
    assert "chmod 600" in warning
    assert stat.S_IMODE(target.stat().st_mode) == mode
