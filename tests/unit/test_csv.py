"""Tests for the CSV archive: schema, dialect, validation and merge."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from kubios_runalyze.csv_store import (
    CsvStore,
    format_csv,
    merge_measurements,
    parse_csv,
    read_permissions_warning,
)
from kubios_runalyze.errors import StorageError
from kubios_runalyze.models import VALUE_COLUMNS, Measurement

HEADER = (
    "measured_at,readiness_percent,readiness_category,heart_rate_bpm,rmssd_ms,"
    "pns_index,sns_index,physiological_age_years,chronological_age_years,"
    "mean_rr_ms,sdnn_ms,sd1_ms,sd2_ms,stress_index,"
    "respiratory_rate_breaths_per_min,lf_power_ms2,hf_power_ms2,"
    "lf_power_nu_percent,hf_power_nu_percent,lf_hf_ratio,measurement_quality,"
    "mood_text,unread_fields"
)

TODAY_ROW = (
    "2030-05-14T09:30:00+02:00,54,Normal readiness,63,37,0.12,-0.34,41,,"
    "800.12,50.23,28.45,70.4,6.12,14.3,1900.12,540.67,70.12,29.88,2.35,"
    "GOOD,,"
)

YESTERDAY_ROW = (
    "2030-05-13T08:10:00+02:00,66,Normal readiness,58,39,0.21,-0.08,44,,"
    "810.50,48.77,27.01,69.9,5.44,15.1,1750.33,620.40,68.44,31.56,2.17,"
    'GOOD,"Synthetic, mood text",'
)


def make_values(**overrides: str) -> dict[str, str]:
    values = {name: "" for name in VALUE_COLUMNS}
    values.update(
        {
            "measured_at": "2026-12-01T06:55:00+01:00",
            "readiness_percent": "61",
            "readiness_category": "Normal readiness",
            "heart_rate_bpm": "74",
            "rmssd_ms": "44",
        }
    )
    values.update(overrides)
    return values


def measurement(**overrides: str) -> Measurement:
    unread = overrides.pop("unread_fields", ())
    return Measurement(values=make_values(**overrides), unread_fields=unread)


def test_parse_empty_text_is_empty_list() -> None:
    assert parse_csv("") == []


def test_parse_header_only_is_empty_list() -> None:
    assert parse_csv(HEADER + "\n") == []


@pytest.mark.parametrize(
    "text",
    [
        "",
        "measured_at,readiness_percent\n",
        HEADER.replace("mood_text", "mood"),
        HEADER.replace("mood_text,unread_fields", "unread_fields,mood_text"),
    ],
)
def test_parse_rejects_missing_or_wrong_header(text: str) -> None:
    if text == "":
        assert parse_csv(text) == []
    else:
        with pytest.raises(StorageError):
            parse_csv(text)


@pytest.mark.parametrize(
    "timestamp",
    [
        "2030-05-14T09:30:00",  # no offset
        "2030-05-14T09:30+02:00",  # no seconds
        "2030-05-14T09:30:00.500+02:00",  # fractions
        "2030-05-14 09:30:00+02:00",  # space instead of T
        "2030-13-14T09:30:00+02:00",  # impossible month
        "2030-05-14T09:30:00Z",  # not a numeric offset
    ],
)
def test_parse_rejects_invalid_timestamps(timestamp: str) -> None:
    row = TODAY_ROW.replace("2030-05-14T09:30:00+02:00", timestamp)
    with pytest.raises(StorageError):
        parse_csv(HEADER + "\n" + row + "\n")


def test_parse_rejects_wrong_field_count() -> None:
    with pytest.raises(StorageError):
        parse_csv(HEADER + "\n" + TODAY_ROW.rsplit(",", 1)[0] + "\n")


def test_parse_rejects_duplicate_instant_even_with_other_offset() -> None:
    other = TODAY_ROW.replace(
        "2030-05-14T09:30:00+02:00", "2030-05-14T07:30:00+00:00"
    )
    with pytest.raises(StorageError):
        parse_csv(HEADER + "\n" + TODAY_ROW + "\n" + other + "\n")


@pytest.mark.parametrize(
    "unread",
    [
        "mood_text;pns_index",  # wrong order
        "pns_index;;mood_text",  # empty entry
        "pns_index, mood_text",  # spaces and wrong separator
        "pns_index;pns_index",  # duplicate
        "measured_at",  # not an optional column
    ],
)
def test_parse_rejects_invalid_unread_fields(unread: str) -> None:
    row = TODAY_ROW.rsplit(",", 1)[0] + "," + unread
    with pytest.raises(StorageError):
        parse_csv(HEADER + "\n" + row + "\n")


def test_parse_preserves_precision_and_empty_cells() -> None:
    (row,) = parse_csv(HEADER + "\n" + TODAY_ROW + "\n")
    assert row.get("sd2_ms") == "70.4"
    assert row.get("chronological_age_years") == ""
    assert row.get("mood_text") == ""


def test_merge_adds_new_complete_measurement_sorted() -> None:
    later = measurement(measured_at="2026-12-01T18:10:00+01:00", rmssd_ms="45")
    earlier = measurement(measured_at="2026-12-01T06:55:00+01:00")

    result = merge_measurements([], [later, earlier])

    assert [row.measured_at for row in result.measurements] == [
        "2026-12-01T06:55:00+01:00",
        "2026-12-01T18:10:00+01:00",
    ]
    assert result.added == 2
    assert result.updated == 0
    assert result.changed
    assert result.problems == []
    assert result.warnings == []
    assert result.notes == []


def test_merge_does_not_write_new_row_without_core_fields() -> None:
    row = measurement(readiness_percent="")

    result = merge_measurements([], [row])

    assert result.measurements == []
    assert result.added == 0
    assert not result.changed
    assert len(result.problems) == 1
    assert "readiness_percent" in result.problems[0]


def test_merge_keeps_first_of_duplicate_incoming_and_notes_it() -> None:
    first = measurement(rmssd_ms="44")
    second = measurement(rmssd_ms="99")

    result = merge_measurements([], [first, second])

    assert result.measurements == [first]
    assert result.added == 1
    assert result.notes == ["duplicate_timestamp"]
    assert result.warnings == []


def test_merge_rejects_unparseable_incoming_timestamp() -> None:
    row = measurement(measured_at="2026-12-01T06:55+01:00")

    with pytest.raises(StorageError):
        merge_measurements([], [row])


def test_merge_is_unchanged_when_nothing_is_new() -> None:
    row = measurement()

    result = merge_measurements([row], [])

    assert result.measurements == [row]
    assert result.added == 0
    assert result.updated == 0
    assert not result.changed


def test_merge_never_overwrites_non_empty_values_and_warns_with_names() -> None:
    existing = measurement(rmssd_ms="44")
    incoming = measurement(rmssd_ms="50", mood_text="calm")

    result = merge_measurements([existing], [incoming])

    assert result.measurements == [existing]
    assert result.updated == 0
    assert not result.changed
    assert len(result.warnings) == 1
    assert "rmssd_ms" in result.warnings[0]
    assert "50" not in result.warnings[0]


def test_merge_fills_only_empty_cells_listed_as_unread() -> None:
    existing = measurement(
        pns_index="",
        sns_index="",
        mood_text="",
        unread_fields=("pns_index", "sns_index", "mood_text"),
    )
    incoming = measurement(
        pns_index="0.5",
        sns_index="",
        mood_text="",
        unread_fields=("sns_index",),
    )

    result = merge_measurements([existing], [incoming])

    (merged,) = result.measurements
    assert merged.get("pns_index") == "0.5"
    assert merged.get("sns_index") == ""
    assert merged.get("mood_text") == ""
    # pns_index was read, sns_index is still unread.  An empty mood_text that
    # was read is "no selection", so it is resolved too.
    assert merged.unread_fields == ("sns_index",)
    assert result.updated == 1
    assert result.changed
    assert result.warnings == []


def test_merge_does_not_fill_empty_cells_not_listed_as_unread() -> None:
    existing = measurement(pns_index="")
    incoming = measurement(pns_index="0.5")

    result = merge_measurements([existing], [incoming])

    assert result.measurements == [existing]
    assert not result.changed


def test_merge_never_grows_unread_fields() -> None:
    existing = measurement()
    incoming = measurement(unread_fields=("pns_index", "mood_text"))

    result = merge_measurements([existing], [incoming])

    assert result.measurements[0].unread_fields == ()
    assert not result.changed
    assert result.warnings == []


def test_merge_keeps_existing_local_representation_of_same_instant() -> None:
    existing = measurement(measured_at="2026-12-01T06:55:00+01:00")
    incoming = measurement(measured_at="2026-12-01T05:55:00+00:00")

    result = merge_measurements([existing], [incoming])

    assert result.measurements == [existing]
    assert not result.changed
    assert any("measured_at" in warning for warning in result.warnings)


def test_merge_keeps_rows_absent_from_history_and_reports_core_gaps() -> None:
    kept = measurement(measured_at="2026-11-29T08:25:00+01:00")
    broken = measurement(
        measured_at="2026-11-30T07:21:00+01:00", heart_rate_bpm=""
    )
    incoming = measurement(measured_at="2026-12-01T06:55:00+01:00")

    result = merge_measurements([kept, broken], [incoming])

    assert [row.measured_at for row in result.measurements] == [
        "2026-11-29T08:25:00+01:00",
        "2026-11-30T07:21:00+01:00",
        "2026-12-01T06:55:00+01:00",
    ]
    assert len(result.problems) == 1
    assert "heart_rate_bpm" in result.problems[0]
    assert result.added == 1
    assert result.changed


def test_merge_is_unchanged_when_existing_order_already_matches() -> None:
    earlier = measurement(measured_at="2026-11-30T07:21:00+01:00")
    later = measurement(measured_at="2026-12-01T06:55:00+01:00")

    result = merge_measurements([earlier, later], [earlier])

    assert result.measurements == [earlier, later]
    assert result.updated == 0
    assert not result.changed
    assert result.notes == []


def test_store_missing_file_reads_empty(tmp_path: Path) -> None:
    store = CsvStore(tmp_path / "kubios-readiness.csv")
    assert not store.exists
    assert store.read() == []


def test_store_zero_byte_file_reads_empty_and_exists(tmp_path: Path) -> None:
    path = tmp_path / "kubios-readiness.csv"
    path.write_bytes(b"")
    store = CsvStore(path)
    assert store.exists
    assert store.read() == []


def test_store_reads_valid_file(tmp_path: Path) -> None:
    path = tmp_path / "kubios-readiness.csv"
    path.write_text(HEADER + "\n" + TODAY_ROW + "\n", encoding="utf-8")
    assert CsvStore(path).read() == parse_csv(
        HEADER + "\n" + TODAY_ROW + "\n"
    )


def test_store_reports_storage_error_with_path_for_bad_file(tmp_path: Path) -> None:
    path = tmp_path / "kubios-readiness.csv"
    path.write_text("not,the,header\n", encoding="utf-8")
    with pytest.raises(StorageError) as error:
        CsvStore(path).read()
    assert str(path) in str(error.value)


@pytest.mark.parametrize(
    "payload",
    [
        b"\xef\xbb\xbf" + HEADER.encode("utf-8") + b"\n",  # UTF-8 BOM
        HEADER.encode("utf-8") + b"\n2026-12-01T06:55:00+01:00,\xff\n",
    ],
)
def test_store_rejects_bom_and_invalid_utf8(tmp_path: Path, payload: bytes) -> None:
    path = tmp_path / "kubios-readiness.csv"
    path.write_bytes(payload)
    with pytest.raises(StorageError):
        CsvStore(path).read()


def test_store_read_rejects_directory(tmp_path: Path) -> None:
    with pytest.raises(StorageError):
        CsvStore(tmp_path).read()


def test_store_write_creates_dir_0600_file_and_sorted_content(tmp_path: Path) -> None:
    path = tmp_path / "archive" / "nested" / "kubios-readiness.csv"
    store = CsvStore(path)
    today = parse_csv(HEADER + "\n" + TODAY_ROW + "\n")[0]
    yesterday = parse_csv(HEADER + "\n" + YESTERDAY_ROW + "\n")[0]

    store.write([today, yesterday])

    assert path.read_text(encoding="utf-8") == (
        HEADER + "\n" + YESTERDAY_ROW + "\n" + TODAY_ROW + "\n"
    )
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert {entry.name for entry in path.parent.iterdir()} == {path.name}


def test_store_write_empty_file_has_header(tmp_path: Path) -> None:
    path = tmp_path / "kubios-readiness.csv"
    CsvStore(path).write([])
    assert path.read_text(encoding="utf-8") == HEADER + "\n"


def test_store_write_preserves_existing_permissions(tmp_path: Path) -> None:
    path = tmp_path / "kubios-readiness.csv"
    path.write_text(HEADER + "\n", encoding="utf-8")
    path.chmod(0o640)

    CsvStore(path).write([measurement()])

    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert path.read_text(encoding="utf-8").startswith(HEADER + "\n")


def test_store_write_uses_temp_in_target_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "kubios-readiness.csv"
    replacements: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def recording_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]):
        replacements.append((Path(src), Path(dst)))
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", recording_replace)
    CsvStore(path).write([measurement()])

    (src, dst) = replacements[0]
    assert src.parent == dst.parent == tmp_path
    assert not src.exists()


def test_store_write_failure_leaves_previous_file_and_no_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "kubios-readiness.csv"
    path.write_text(HEADER + "\n", encoding="utf-8")

    def failing_replace(src: str, dst: str) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(os, "replace", failing_replace)
    with pytest.raises(StorageError):
        CsvStore(path).write([measurement()])

    assert path.read_text(encoding="utf-8") == HEADER + "\n"
    assert {entry.name for entry in tmp_path.iterdir()} == {path.name}


def test_store_write_failure_during_fsync_leaves_previous_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "kubios-readiness.csv"
    path.write_text(HEADER + "\n", encoding="utf-8")

    def failing_fsync(fd: int) -> None:
        raise OSError("simulated fsync failure")

    monkeypatch.setattr(os, "fsync", failing_fsync)
    with pytest.raises(StorageError):
        CsvStore(path).write([measurement()])

    assert path.read_text(encoding="utf-8") == HEADER + "\n"
    assert {entry.name for entry in tmp_path.iterdir()} == {path.name}


def test_store_write_fsyncs_after_flush(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "kubios-readiness.csv"
    calls: list[int] = []
    real_fsync = os.fsync

    def recording_fsync(fd: int) -> None:
        calls.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", recording_fsync)
    CsvStore(path).write([measurement()])

    assert len(calls) >= 2  # the file and, on POSIX, its directory


def test_store_write_rejects_directory_target(tmp_path: Path) -> None:
    with pytest.raises(StorageError):
        CsvStore(tmp_path).write([measurement()])


def test_permissions_warning_only_for_group_or_other_readable(
    tmp_path: Path,
) -> None:
    if os.name == "nt":
        pytest.skip("POSIX permission bits")
    path = tmp_path / "kubios-readiness.csv"
    assert read_permissions_warning(path) is None

    path.write_text("", encoding="utf-8")
    path.chmod(0o600)
    assert read_permissions_warning(path) is None

    path.chmod(0o644)
    warning = read_permissions_warning(path)
    assert warning is not None
    assert str(path) in warning


def test_parse_rejects_malformed_quoting() -> None:
    row = TODAY_ROW.rsplit(",", 1)[0] + ',"unterminated mood'
    with pytest.raises(StorageError):
        parse_csv(HEADER + "\n" + row + "\n")


def test_merge_resolves_unread_field_read_as_empty() -> None:
    existing = measurement(pns_index="", unread_fields=("pns_index",))
    incoming = measurement(pns_index="")

    result = merge_measurements([existing], [incoming])

    (merged,) = result.measurements
    assert merged.get("pns_index") == ""
    assert merged.unread_fields == ()
    assert result.updated == 1
    assert result.changed


def test_store_write_bytes_are_utf8_without_bom_and_lf(tmp_path: Path) -> None:
    path = tmp_path / "kubios-readiness.csv"
    CsvStore(path).write([measurement(mood_text="Synthetic, mood text")])
    payload = path.read_bytes()
    assert not payload.startswith(b"\xef\xbb\xbf")
    assert b"\r" not in payload
    assert b'"Synthetic, mood text"' in payload


def test_store_write_zero_byte_file_receives_header(tmp_path: Path) -> None:
    path = tmp_path / "kubios-readiness.csv"
    path.write_bytes(b"")
    path.chmod(0o640)

    CsvStore(path).write([])

    assert path.read_text(encoding="utf-8") == HEADER + "\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_format_empty_is_header_only_with_lf() -> None:
    text = format_csv([])
    assert text == HEADER + "\n"
    assert "\r" not in text


def test_format_golden_rows_sorts_by_instant() -> None:
    today = parse_csv(HEADER + "\n" + TODAY_ROW + "\n")[0]
    yesterday = parse_csv(HEADER + "\n" + YESTERDAY_ROW + "\n")[0]

    text = format_csv([today, yesterday])

    assert text == HEADER + "\n" + YESTERDAY_ROW + "\n" + TODAY_ROW + "\n"


def test_format_quotes_minimally_and_doubles_quotes() -> None:
    row = measurement(
        mood_text='Some "stress",\nnormal readiness',
        unread_fields=("pns_index", "mood_text"),
    )
    text = format_csv([row])
    # Comma and newline force quoting; embedded quotes are doubled.
    assert '"Some ""stress"",\nnormal readiness"' in text
    assert ",pns_index;mood_text\n" in text
    assert parse_csv(text) == [row]


def test_format_preserves_precision_and_decimal_point() -> None:
    row = measurement(sd2_ms="76.10", rmssd_ms="-0.1", readiness_percent="61")
    (parsed,) = parse_csv(format_csv([row]))
    assert parsed.get("sd2_ms") == "76.10"
    assert parsed.get("rmssd_ms") == "-0.1"


@pytest.mark.parametrize("row", [measurement(), measurement(mood_text="")])
def test_format_parse_round_trip(row: Measurement) -> None:
    assert parse_csv(format_csv([row])) == [row]


def test_parse_golden_rows_preserves_values_and_quoted_comma() -> None:
    rows = parse_csv(HEADER + "\n" + TODAY_ROW + "\n" + YESTERDAY_ROW + "\n")

    assert len(rows) == 2
    today, yesterday = rows
    assert today.measured_at == "2030-05-14T09:30:00+02:00"
    assert today.readiness_percent == "54"
    assert today.readiness_category == "Normal readiness"
    assert today.heart_rate_bpm == "63"
    assert today.rmssd_ms == "37"
    assert today.get("sd2_ms") == "70.4"
    assert today.get("chronological_age_years") == ""
    assert today.get("mood_text") == ""
    assert today.unread_fields == ()
    assert yesterday.get("lf_power_nu_percent") == "68.44"
    assert yesterday.get("mood_text") == "Synthetic, mood text"
