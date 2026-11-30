"""Tests for raw Tigo minute coverage reports."""

import gzip
import json
from pathlib import Path

import pytest

from tools.tigo.audit_minute_coverage import (
    CoverageAuditError,
    build_coverage_report,
    write_private_report,
)


def _write_day(
    path: Path,
    *,
    available: bool,
    points: list[list[object]],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "node_id": 123456,
        "data": {
            "dataAvailable": available,
            "timezone": "Europe/Amsterdam",
            "series": [{"id": "solar-total", "data": points}],
        },
    }
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        json.dump(payload, stream)


def test_coverage_report_separates_null_zero_and_positive_samples(
    tmp_path: Path,
) -> None:
    """Keep missing and explicit zero observations separate by local hour."""
    input_dir = tmp_path / "min"
    _write_day(
        input_dir / "100" / "2026-06-01.json.gz",
        available=True,
        points=[
            ["2026-06-01 00:01:00", None],
            ["2026-06-01 06:00:00", 0],
            ["2026-06-01 12:00:00", 240],
            ["2026-06-01 12:01:00", -1],
        ],
    )
    _write_day(
        input_dir / "200" / "2026-06-01.json.gz",
        available=False,
        points=[["2026-06-01 12:02:00", "not-a-number"]],
    )

    report = build_coverage_report(input_dir)
    observations = report["observations"]
    hours = observations["local_hour_value_class_counts"]

    assert observations["data_available_file_counts"] == {
        "true": 1,
        "false": 1,
        "missing_or_invalid": 0,
    }
    assert observations["value_class_counts"] == {
        "null": 1,
        "zero": 1,
        "positive": 1,
        "negative": 1,
        "invalid": 1,
    }
    assert hours[0]["null"] == 1
    assert hours[6]["zero"] == 1
    assert hours[12]["positive"] == 1
    assert hours[12]["negative"] == 1
    assert hours[12]["invalid"] == 1
    assert observations["malformed_point_count"] == 0
    assert observations["optimizer_day_files_with_both"] == 1
    assert report["contains_power_values"] is False
    assert report["contains_optimizer_ids"] is False
    assert "100" not in json.dumps(report)


def test_coverage_report_counts_missing_panel_day_files(tmp_path: Path) -> None:
    """Compare observed panel-day files with the archive date rectangle."""
    input_dir = tmp_path / "min"
    _write_day(
        input_dir / "100" / "2026-06-01.json.gz",
        available=True,
        points=[["2026-06-01 12:00:00", 10]],
    )
    _write_day(
        input_dir / "200" / "2026-06-02.json.gz",
        available=True,
        points=[["2026-06-02 12:00:00", 10]],
    )

    report = build_coverage_report(input_dir)

    assert report["source"]["calendar_days_missing"] == 0
    assert report["source"]["optimizer_count"] == 2
    assert report["source"]["optimizer_day_file_count"] == 2
    assert report["source"]["expected_optimizer_day_file_count"] == 4
    assert report["source"]["optimizer_day_files_missing"] == 2


def test_coverage_report_requires_solar_total_series(tmp_path: Path) -> None:
    """Do not silently report zero coverage for an unsupported archive shape."""
    input_dir = tmp_path / "min" / "100"
    input_dir.mkdir(parents=True)
    with gzip.open(input_dir / "2026-06-01.json.gz", "wt", encoding="utf-8") as stream:
        json.dump({"data": {"dataAvailable": True, "series": []}}, stream)

    with pytest.raises(CoverageAuditError, match="solar-total series"):
        build_coverage_report(tmp_path / "min")


def test_private_report_is_idempotent_and_requires_replace(tmp_path: Path) -> None:
    """Protect private report permissions and explicit replacement semantics."""
    report_dir = tmp_path / "private"
    report_dir.mkdir(mode=0o700)
    path = report_dir / "coverage.json"

    assert write_private_report(path, {"schema_version": 1}, replace=False) == "written"
    assert path.stat().st_mode & 0o777 == 0o600
    assert (
        write_private_report(path, {"schema_version": 1}, replace=False) == "unchanged"
    )
    with pytest.raises(CoverageAuditError, match="--replace"):
        write_private_report(path, {"schema_version": 2}, replace=False)
    assert write_private_report(path, {"schema_version": 2}, replace=True) == "written"


def test_private_report_refuses_group_readable_parent(tmp_path: Path) -> None:
    """Do not place private derived data in a broadly accessible directory."""
    report_dir = tmp_path / "shared"
    report_dir.mkdir(mode=0o755)
    report_dir.chmod(0o755)

    with pytest.raises(CoverageAuditError, match="mode 0700"):
        write_private_report(report_dir / "coverage.json", {}, replace=False)
