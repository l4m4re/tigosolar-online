"""Tests for solar-window classification of Tigo minute coverage."""

from datetime import date, timedelta
import gzip
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from astral import Observer
import pytest

from tools.tigo.audit_minute_coverage import CoverageAuditError
from tools.tigo.audit_solar_day_coverage import (
    _classify_window,
    _solar_events,
    build_solar_coverage_report,
)


def _write_day(path: Path, *, points: list[list[object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        json.dump(
            {
                "node_id": 123456,
                "data": {
                    "dataAvailable": True,
                    "timezone": "Europe/Amsterdam",
                    "series": [{"id": "solar-total", "data": points}],
                },
            },
            stream,
        )


def test_classify_window_preserves_solar_event_margins() -> None:
    """Keep astronomical night, twilight, and sun-up intervals distinct."""
    timezone = ZoneInfo("Europe/Amsterdam")
    observer = Observer(latitude=52.0, longitude=5.0)
    civil_dawn, sunrise_at, sunset_at, civil_dusk = _solar_events(
        observer, date(2026, 6, 1), timezone
    )
    margin = timedelta(minutes=10)

    assert (
        _classify_window(
            civil_dawn - margin - timedelta(minutes=1),
            civil_dawn=civil_dawn,
            sunrise_at=sunrise_at,
            sunset_at=sunset_at,
            civil_dusk=civil_dusk,
        )
        == "night"
    )
    assert (
        _classify_window(
            sunrise_at + margin,
            civil_dawn=civil_dawn,
            sunrise_at=sunrise_at,
            sunset_at=sunset_at,
            civil_dusk=civil_dusk,
        )
        == "sun_up"
    )
    assert (
        _classify_window(
            sunset_at - margin,
            civil_dawn=civil_dawn,
            sunrise_at=sunrise_at,
            sunset_at=sunset_at,
            civil_dusk=civil_dusk,
        )
        == "twilight"
    )


def test_solar_report_classifies_samples_without_leaking_location(
    tmp_path: Path,
) -> None:
    """Aggregate by solar window without emitting coordinates or optimizer IDs."""
    observer = Observer(latitude=52.0, longitude=5.0)
    timezone = ZoneInfo("Europe/Amsterdam")
    local_day = date(2026, 6, 1)
    civil_dawn, sunrise_at, sunset_at, _civil_dusk = _solar_events(
        observer, local_day, timezone
    )
    points = [
        ["2026-06-01 00:01:00", None],
        [(civil_dawn + timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S"), 1],
        [(sunrise_at + timedelta(minutes=20)).strftime("%Y-%m-%d %H:%M:%S"), 4],
        [(sunset_at + timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S"), 0],
        ["2026-06-01 23:58:00", 2],
        ["2026-06-01 23:59:00", 8],
    ]
    input_dir = tmp_path / "min"
    _write_day(input_dir / "100" / "2026-06-01.json.gz", points=points)
    config_path = tmp_path / "core.config"
    config_path.write_text(
        json.dumps(
            {
                "data": {
                    "latitude": 52.0,
                    "longitude": 5.0,
                    "time_zone": "Europe/Amsterdam",
                }
            }
        ),
        encoding="utf-8",
    )

    report = build_solar_coverage_report(input_dir, config_path)
    observations = report["observations"]
    encoded = json.dumps(report)

    assert report["schema_version"] == 2
    assert observations["point_counts_by_solar_window"] == {
        "night": 3,
        "twilight": 2,
        "sun_up": 1,
    }
    assert observations["value_class_counts_by_solar_window"]["night"] == {
        "null": 1,
        "zero": 0,
        "positive": 2,
        "negative": 0,
        "invalid": 0,
    }
    assert observations["optimizer_day_files_without_numeric_sun_up_sample"] == 0
    assert observations["positive_night_samples_by_local_hour"] == {23: 2}
    assert observations["positive_night_sample_aggregates"] == {
        "sample_count": 2,
        "optimizer_day_file_count": 1,
        "local_date_count": 1,
        "power_w": {
            "sample_count": 2,
            "min": 2.0,
            "median": 5.0,
            "p95_nearest_rank": 8.0,
            "max": 8.0,
            "magnitude_band_counts": {
                "at_most_1_w": 0,
                "over_1_to_10_w": 2,
                "over_10_to_100_w": 0,
                "over_100_w": 0,
            },
        },
        "distance_from_civil_boundary": {
            "before_civil_dawn": {
                "under_30_minutes": 0,
                "30_minutes_to_2_hours": 0,
                "over_2_hours": 0,
            },
            "after_civil_dusk": {
                "under_30_minutes": 0,
                "30_minutes_to_2_hours": 2,
                "over_2_hours": 0,
            },
        },
    }
    assert report["contains_coordinates"] is False
    assert report["contains_optimizer_ids"] is False
    assert report["contains_raw_power_values"] is False
    assert report["contains_power_value_aggregates"] is True
    assert "123456" not in encoded
    assert "latitude" not in encoded
    assert "longitude" not in encoded


def test_solar_report_handles_no_positive_night_samples(tmp_path: Path) -> None:
    """Emit explicit empty aggregates when the archive has no night positives."""
    input_dir = tmp_path / "min"
    _write_day(
        input_dir / "100" / "2026-06-01.json.gz",
        points=[["2026-06-01 12:00:00", 10]],
    )
    config_path = tmp_path / "core.config"
    config_path.write_text(
        json.dumps(
            {
                "data": {
                    "latitude": 52.0,
                    "longitude": 5.0,
                    "time_zone": "Europe/Amsterdam",
                }
            }
        ),
        encoding="utf-8",
    )

    report = build_solar_coverage_report(input_dir, config_path)

    aggregates = report["observations"]["positive_night_sample_aggregates"]
    assert aggregates["sample_count"] == 0
    assert aggregates["power_w"]["median"] is None
    assert aggregates["power_w"]["magnitude_band_counts"] == {
        "at_most_1_w": 0,
        "over_1_to_10_w": 0,
        "over_10_to_100_w": 0,
        "over_100_w": 0,
    }


def test_solar_report_rejects_invalid_location(tmp_path: Path) -> None:
    """Require valid coordinates rather than silently using a default place."""
    input_dir = tmp_path / "min" / "100"
    input_dir.mkdir(parents=True)
    _write_day(
        input_dir / "2026-06-01.json.gz",
        points=[["2026-06-01 12:00:00", 10]],
    )
    config_path = tmp_path / "core.config"
    config_path.write_text('{"data":{"latitude":999,"longitude":5}}', encoding="utf-8")

    with pytest.raises(CoverageAuditError, match="invalid Home Assistant core.config"):
        build_solar_coverage_report(tmp_path / "min", config_path)
