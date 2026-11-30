"""Tests for evidence-bounded Tigo string profile analysis."""

from datetime import date, datetime, time, timedelta
import gzip
import json
from pathlib import Path

from tools.tigo.analyze_string_profiles import analyze_string_profiles


def _write_layout(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "panels": [
                    {"id": 981231, "string": "String A"},
                    {"id": 987654, "string": "String B"},
                ]
            }
        ),
        encoding="utf-8",
    )


def _write_day(
    input_dir: Path,
    node_id: str,
    local_day: date,
    points: list[list[object]],
) -> None:
    path = input_dir / node_id / f"{local_day.isoformat()}.json.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as target:
        json.dump(
            {
                "data": {
                    "timezone": "Europe/Amsterdam",
                    "series": [{"id": "solar-total", "data": points}],
                }
            },
            target,
        )


def _day_points(
    local_day: date, start_minute: int, end_minute: int, active_hours: range
) -> list[list[object]]:
    points: list[list[object]] = []
    for minute in range(start_minute, end_minute):
        local_time = datetime.combine(local_day, time()) + timedelta(minutes=minute)
        power = 1000 if local_time.hour in active_hours else 0
        points.append([local_time.strftime("%Y-%m-%d %H:%M:%S"), power])
    return points


def test_independent_metrics_agree_on_earlier_string_profile(
    tmp_path: Path,
) -> None:
    """Compare both strings on identical complete timestamps, without orientation claims."""
    input_dir = tmp_path / "min"
    layout = tmp_path / "layout.json"
    local_day = date(2026, 6, 15)
    _write_layout(layout)
    _write_day(
        input_dir,
        "981231",
        local_day,
        _day_points(local_day, 360, 1200, range(12, 14)),
    )
    _write_day(
        input_dir,
        "987654",
        local_day,
        _day_points(local_day, 360, 1200, range(8, 10)),
    )

    report = analyze_string_profiles(
        input_dir,
        layout,
        start_date=local_day,
        end_date=local_day,
    )

    assert report["overall"] == {
        "paired_days": 1,
        "median_centroid_delta_hours_b_minus_a": -4.0,
        "days_string_b_earlier": 1,
        "days_string_b_earlier_pct": 100.0,
        "median_morning_share_delta_b_minus_a": 1.0,
        "days_string_b_morning_share_higher": 1,
        "days_string_b_morning_share_higher_pct": 100.0,
        "median_matched_minutes": 840,
    }
    assert "981231" not in json.dumps(report)
    assert "987654" not in json.dumps(report)


def test_profile_excludes_dates_below_per_panel_sample_minimum(
    tmp_path: Path,
) -> None:
    """Do not let a sparse optimizer create a misleading daily profile."""
    input_dir = tmp_path / "min"
    layout = tmp_path / "layout.json"
    local_day = date(2026, 6, 15)
    _write_layout(layout)
    _write_day(
        input_dir,
        "981231",
        local_day,
        _day_points(local_day, 360, 1200, range(8, 10)),
    )
    _write_day(
        input_dir,
        "987654",
        local_day,
        _day_points(local_day, 360, 959, range(12, 14)),
    )

    report = analyze_string_profiles(
        input_dir,
        layout,
        start_date=local_day,
        end_date=local_day,
    )

    assert report["coverage"]["days_meeting_panel_sample_minimum"] == 0
    assert report["coverage"]["days_excluded_for_coverage_or_zero_output"] == 1
    assert report["overall"]["paired_days"] == 0


def test_profile_requires_common_complete_timestamps(
    tmp_path: Path,
) -> None:
    """Panel coverage alone cannot hide insufficient paired-minute coverage."""
    input_dir = tmp_path / "min"
    layout = tmp_path / "layout.json"
    local_day = date(2026, 6, 15)
    _write_layout(layout)
    _write_day(
        input_dir,
        "981231",
        local_day,
        _day_points(local_day, 360, 960, range(8, 10)),
    )
    _write_day(
        input_dir,
        "987654",
        local_day,
        _day_points(local_day, 600, 1200, range(12, 14)),
    )

    report = analyze_string_profiles(
        input_dir,
        layout,
        start_date=local_day,
        end_date=local_day,
    )

    assert report["coverage"]["days_meeting_panel_sample_minimum"] == 1
    assert report["coverage"]["days_meeting_matched_minimum"] == 0
    assert report["overall"]["paired_days"] == 0


def test_ambiguous_dst_samples_are_skipped(tmp_path: Path) -> None:
    """Repeated local clock labels on the autumn transition are not guessed."""
    input_dir = tmp_path / "min"
    layout = tmp_path / "layout.json"
    local_day = date(2026, 10, 25)
    _write_layout(layout)
    ambiguous_point = [["2026-10-25 02:30:00", 1000]]
    _write_day(input_dir, "981231", local_day, ambiguous_point)
    _write_day(input_dir, "987654", local_day, ambiguous_point)

    report = analyze_string_profiles(
        input_dir,
        layout,
        start_date=local_day,
        end_date=local_day,
    )

    assert report["coverage"]["ambiguous_timestamps_skipped"] == 2
    assert report["overall"]["paired_days"] == 0
