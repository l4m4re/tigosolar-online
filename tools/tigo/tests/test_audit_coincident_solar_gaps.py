"""Tests for coincident Tigo optimizer gaps during modeled sun-up."""

from datetime import date, timedelta
import gzip
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from astral import Observer
import pytest

from tools.tigo.audit_coincident_solar_gaps import (
    _parse_local_timestamp,
    build_coincident_gap_report,
)
from tools.tigo.audit_minute_coverage import CoverageAuditError
from tools.tigo.audit_solar_day_coverage import _solar_events


def _write_day(path: Path, points: list[list[object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        json.dump(
            {
                "node_id": int(path.parent.name),
                "data": {
                    "dataAvailable": True,
                    "timezone": "Europe/Amsterdam",
                    "series": [{"id": "solar-total", "data": points}],
                },
            },
            stream,
        )


def _write_config(path: Path) -> None:
    path.write_text(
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


def test_report_separates_coincident_nulls_from_missing_timestamps(
    tmp_path: Path,
) -> None:
    """Count aligned nulls without treating absent points as null readings."""
    local_day = date(2026, 6, 1)
    timezone = ZoneInfo("Europe/Amsterdam")
    _civil_dawn, sunrise_at, _sunset, _civil_dusk = _solar_events(
        Observer(latitude=52.0, longitude=5.0), local_day, timezone
    )
    start = (sunrise_at + timedelta(minutes=30)).replace(second=0, microsecond=0)
    timestamps = [start + timedelta(minutes=offset) for offset in range(5)]
    labels = [timestamp.strftime("%Y-%m-%d %H:%M:%S") for timestamp in timestamps]
    points_by_node = {
        "100": [
            [labels[0], None],
            [labels[1], None],
            [labels[2], None],
            [labels[3], None],
            [labels[4], None],
        ],
        "200": [
            [labels[0], 1],
            [labels[1], None],
            [labels[2], None],
            [labels[3], None],
            [labels[4], None],
        ],
        "300": [
            [labels[0], 0],
            [labels[1], None],
            [labels[2], None],
            [labels[4], None],
        ],
    }
    input_dir = tmp_path / "min"
    for node_id, points in points_by_node.items():
        _write_day(input_dir / node_id / f"{local_day}.json.gz", points)
    config_path = tmp_path / "core.config"
    _write_config(config_path)

    report = build_coincident_gap_report(input_dir, config_path)
    source = report["source"]
    observations = report["observations"]
    encoded = json.dumps(report)

    assert source["optimizer_count"] == 3
    assert observations["data_available_file_counts"] == {
        "true": 3,
        "false": 0,
        "missing_or_invalid": 0,
    }
    assert observations["timestamps_all_optimizer_values_null"] == 3
    assert observations["longest_consecutive_all_optimizer_null_minutes"] == 2
    assert observations["complete_timestamp_null_optimizer_count_histogram"] == {
        "0": 0,
        "1": 1,
        "2": 0,
        "3": 3,
    }
    assert observations["timestamps_missing_any_optimizer_sample"] > 0
    assert observations["timestamps_missing_all_optimizer_samples"] == (
        observations["expected_sun_up_minute_count"] - 5
    )
    assert report["contains_coordinates"] is False
    assert report["contains_optimizer_ids"] is False
    assert report["contains_raw_power_values"] is False
    assert all(node_id not in encoded for node_id in points_by_node)
    assert "latitude" not in encoded
    assert "longitude" not in encoded


def test_report_aligns_offset_aware_samples_by_utc_instant(
    tmp_path: Path,
) -> None:
    """Equivalent timestamps with different offsets describe one shared minute."""
    local_day = date(2026, 6, 1)
    input_dir = tmp_path / "min"
    _write_day(
        input_dir / "100" / f"{local_day}.json.gz",
        [["2026-06-01T12:00:00+02:00", None]],
    )
    _write_day(
        input_dir / "200" / f"{local_day}.json.gz",
        [["2026-06-01T10:00:00+00:00", None]],
    )
    config_path = tmp_path / "core.config"
    _write_config(config_path)

    report = build_coincident_gap_report(input_dir, config_path)

    assert report["observations"]["timestamps_all_optimizer_values_null"] == 1
    assert (
        report["observations"]["complete_timestamp_null_optimizer_count_histogram"]["2"]
        == 1
    )


def test_local_timestamp_parser_resolves_repeated_hour_by_occurrence() -> None:
    """Repeated naive autumn-hour labels map to their two distinct UTC instants."""
    timezone = ZoneInfo("Europe/Amsterdam")

    first_local, first_utc = _parse_local_timestamp("2026-10-25 02:30:00", timezone, 0)
    second_local, second_utc = _parse_local_timestamp(
        "2026-10-25 02:30:00", timezone, 1
    )

    assert first_local == second_local
    assert second_utc - first_utc == timedelta(hours=1)
    with pytest.raises(CoverageAuditError, match="repeats an ambiguous timestamp"):
        _parse_local_timestamp("2026-10-25 02:30:00", timezone, 2)


def test_local_timestamp_parser_rejects_nonexistent_spring_time() -> None:
    """Do not invent a UTC instant for a nonexistent local clock time."""
    with pytest.raises(CoverageAuditError, match="nonexistent local timestamp"):
        _parse_local_timestamp("2026-03-29 02:30:00", ZoneInfo("Europe/Amsterdam"), 0)
