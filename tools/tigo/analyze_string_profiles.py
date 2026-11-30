"""Measure paired Tigo string production timing without assigning orientation."""

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime
import json
from pathlib import Path
import statistics
import sys
from zoneinfo import ZoneInfo

if __package__:
    from .source_archive import (
        DEFAULT_TIMEZONE,
        _load_json,
        _parse_timestamp,
        _series_points,
        discover_date_files,
    )
else:
    from source_archive import (
        DEFAULT_TIMEZONE,
        _load_json,
        _parse_timestamp,
        _series_points,
        discover_date_files,
    )


def _load_string_groups(layout_path: Path) -> dict[str, set[str]]:
    """Read the two string memberships from the sanitized Tigo layout."""
    layout = json.loads(layout_path.read_text(encoding="utf-8"))
    panels = layout.get("panels") if isinstance(layout, dict) else None
    if not isinstance(panels, list):
        raise TypeError(f"{layout_path} has no panels list")

    groups: dict[str, set[str]] = {"String A": set(), "String B": set()}
    for panel in panels:
        if not isinstance(panel, dict):
            continue
        group = panel.get("string")
        panel_id = panel.get("id")
        if group not in groups:
            continue
        if not isinstance(panel_id, (str, int)) or isinstance(panel_id, bool):
            raise TypeError(f"{layout_path} contains an invalid panel id")
        normalized_id = str(panel_id)
        if normalized_id in groups[group]:
            raise ValueError(f"{layout_path} contains duplicate panel ids")
        groups[group].add(normalized_id)

    if not groups["String A"] or not groups["String B"]:
        raise ValueError(f"{layout_path} must define both strings")
    if groups["String A"] & groups["String B"]:
        raise ValueError(f"{layout_path} assigns a panel to both strings")
    return groups


def _profile_metrics(
    values: dict[datetime, dict[str, float]],
    groups: dict[str, set[str]],
    timezone: ZoneInfo,
    *,
    morning_end_hour: int,
) -> dict[str, float] | None:
    """Calculate paired centroid and morning-energy-share differences."""
    expected_nodes = groups["String A"] | groups["String B"]
    totals = dict.fromkeys(groups, 0.0)
    weighted_minutes = dict.fromkeys(groups, 0.0)
    morning_totals = dict.fromkeys(groups, 0.0)
    matched_minutes = 0

    for timestamp, minute_values in values.items():
        if not expected_nodes.issubset(minute_values):
            continue
        local = timestamp.astimezone(timezone)
        minute_of_day = local.hour * 60 + local.minute
        matched_minutes += 1
        for name, nodes in groups.items():
            power = sum(minute_values[node] for node in nodes)
            totals[name] += power
            weighted_minutes[name] += minute_of_day * power
            if local.hour < morning_end_hour:
                morning_totals[name] += power

    if any(total <= 0 for total in totals.values()):
        return None

    centroid_a = weighted_minutes["String A"] / totals["String A"] / 60
    centroid_b = weighted_minutes["String B"] / totals["String B"] / 60
    morning_share_a = morning_totals["String A"] / totals["String A"]
    morning_share_b = morning_totals["String B"] / totals["String B"]
    return {
        "matched_minutes": matched_minutes,
        "centroid_delta_hours_b_minus_a": centroid_b - centroid_a,
        "morning_share_delta_b_minus_a": morning_share_b - morning_share_a,
    }


def _summarize_profiles(profiles: list[dict[str, float]]) -> dict[str, object]:
    """Summarize independent per-day directional indicators."""
    if not profiles:
        return {
            "paired_days": 0,
            "median_centroid_delta_hours_b_minus_a": None,
            "days_string_b_earlier": 0,
            "days_string_b_earlier_pct": None,
            "median_morning_share_delta_b_minus_a": None,
            "days_string_b_morning_share_higher": 0,
            "days_string_b_morning_share_higher_pct": None,
            "median_matched_minutes": None,
        }

    centroid_deltas = [
        profile["centroid_delta_hours_b_minus_a"] for profile in profiles
    ]
    morning_deltas = [
        profile["morning_share_delta_b_minus_a"] for profile in profiles
    ]
    earlier_days = sum(delta < 0 for delta in centroid_deltas)
    morning_higher_days = sum(delta > 0 for delta in morning_deltas)
    paired_days = len(profiles)
    return {
        "paired_days": paired_days,
        "median_centroid_delta_hours_b_minus_a": round(
            statistics.median(centroid_deltas), 3
        ),
        "days_string_b_earlier": earlier_days,
        "days_string_b_earlier_pct": round(100 * earlier_days / paired_days, 1),
        "median_morning_share_delta_b_minus_a": round(
            statistics.median(morning_deltas), 4
        ),
        "days_string_b_morning_share_higher": morning_higher_days,
        "days_string_b_morning_share_higher_pct": round(
            100 * morning_higher_days / paired_days, 1
        ),
        "median_matched_minutes": round(
            statistics.median(profile["matched_minutes"] for profile in profiles), 1
        ),
    }


def analyze_string_profiles(
    input_dir: Path,
    layout_path: Path,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    timezone_name: str = DEFAULT_TIMEZONE,
    daylight_start_hour: int = 6,
    morning_end_hour: int = 12,
    daylight_end_hour: int = 20,
    minimum_panel_samples: int = 600,
    minimum_matched_minutes: int = 600,
) -> dict[str, object]:
    """Analyze complete paired string profiles a calendar day at a time."""
    if start_date and end_date and start_date > end_date:
        raise ValueError("start_date must not be after end_date")
    if not 0 <= daylight_start_hour < morning_end_hour < daylight_end_hour <= 24:
        raise ValueError("daylight and morning hour boundaries are inconsistent")
    if minimum_panel_samples < 1 or minimum_matched_minutes < 1:
        raise ValueError("minimum sample counts must be positive")

    timezone = ZoneInfo(timezone_name)
    groups = _load_string_groups(layout_path)
    expected_nodes = groups["String A"] | groups["String B"]
    date_files = discover_date_files(input_dir)
    selected_dates = [
        date.fromisoformat(day)
        for day in date_files
        if (start_date is None or date.fromisoformat(day) >= start_date)
        and (end_date is None or date.fromisoformat(day) <= end_date)
    ]

    counters: Counter[str] = Counter()
    monthly_profiles: defaultdict[str, list[dict[str, float]]] = defaultdict(list)
    all_profiles: list[dict[str, float]] = []
    daylight_minutes = (daylight_end_hour - daylight_start_hour) * 60

    for local_day in selected_dates:
        day_key = local_day.isoformat()
        files = [
            path
            for path in date_files[day_key]
            if path.parent.name in expected_nodes
        ]
        file_nodes = {path.parent.name for path in files}
        counters["days_with_files"] += 1
        if expected_nodes.issubset(file_nodes):
            counters["days_with_all_panel_files"] += 1
        else:
            counters["days_missing_panel_files"] += 1

        values: defaultdict[datetime, dict[str, float]] = defaultdict(dict)
        sample_counts: Counter[str] = Counter()
        day_timezones: set[str] = set()
        conflicting_duplicates = 0

        for path in files:
            envelope = _load_json(path)
            data = envelope.get("data")
            declared_timezone = (
                data.get("timezone") if isinstance(data, dict) else None
            )
            declared_timezone = (
                declared_timezone
                if isinstance(declared_timezone, str)
                else DEFAULT_TIMEZONE
            )
            day_timezones.add(declared_timezone)
            source_timezone = ZoneInfo(declared_timezone)
            node_id = path.parent.name
            for raw_timestamp, raw_power in _series_points(data):
                timestamp = _parse_timestamp(raw_timestamp, source_timezone)
                if timestamp is None:
                    counters["ambiguous_timestamps_skipped"] += 1
                    continue
                local = timestamp.astimezone(source_timezone)
                if (
                    local.date() != local_day
                    or not daylight_start_hour <= local.hour < daylight_end_hour
                ):
                    continue
                if raw_power is None:
                    continue
                if isinstance(raw_power, bool) or not isinstance(raw_power, (int, float)):
                    counters["invalid_samples"] += 1
                    continue
                power = float(raw_power)
                if power < 0:
                    counters["invalid_samples"] += 1
                    continue
                existing = values[timestamp].get(node_id)
                if existing is not None:
                    counters["duplicate_samples"] += 1
                    if existing != power:
                        conflicting_duplicates += 1
                    continue
                values[timestamp][node_id] = power
                sample_counts[node_id] += 1

        if day_timezones and day_timezones != {timezone_name}:
            counters["days_with_timezone_mismatch"] += 1
            continue
        if conflicting_duplicates:
            counters["days_with_conflicting_duplicates"] += 1
            continue
        if expected_nodes.issubset(sample_counts) and all(
            sample_counts[node] >= minimum_panel_samples for node in expected_nodes
        ):
            counters["days_meeting_panel_sample_minimum"] += 1

        profile = _profile_metrics(
            values,
            groups,
            timezone,
            morning_end_hour=morning_end_hour,
        )
        matched_minutes = profile["matched_minutes"] if profile else 0
        if matched_minutes >= minimum_matched_minutes:
            counters["days_meeting_matched_minimum"] += 1
        if matched_minutes > daylight_minutes:
            counters["days_exceeding_expected_daylight_minutes"] += 1

        if (
            profile is None
            or matched_minutes < minimum_matched_minutes
            or not expected_nodes.issubset(sample_counts)
            or any(
                sample_counts[node] < minimum_panel_samples for node in expected_nodes
            )
        ):
            counters["days_excluded_for_coverage_or_zero_output"] += 1
            continue

        all_profiles.append(profile)
        monthly_profiles[local_day.strftime("%Y-%m")].append(profile)

    return {
        "report_schema_version": 1,
        "source": "archived Tigo optimizer solar-total minute power",
        "requested_start_date": start_date.isoformat() if start_date else None,
        "requested_end_date": end_date.isoformat() if end_date else None,
        "first_archive_date_in_scope": selected_dates[0].isoformat()
        if selected_dates
        else None,
        "last_archive_date_in_scope": selected_dates[-1].isoformat()
        if selected_dates
        else None,
        "timezone": timezone_name,
        "daylight_window_local": [daylight_start_hour, daylight_end_hour],
        "morning_window_local": [daylight_start_hour, morning_end_hour],
        "expected_daylight_minutes": daylight_minutes,
        "minimum_samples_per_panel": minimum_panel_samples,
        "minimum_common_minutes": minimum_matched_minutes,
        "group_panel_counts": {name: len(nodes) for name, nodes in groups.items()},
        "coverage": {
            "archive_dates_in_scope": len(selected_dates),
            "days_with_files": counters["days_with_files"],
            "days_with_all_panel_files": counters["days_with_all_panel_files"],
            "days_missing_panel_files": counters["days_missing_panel_files"],
            "days_meeting_panel_sample_minimum": counters[
                "days_meeting_panel_sample_minimum"
            ],
            "days_meeting_matched_minimum": counters["days_meeting_matched_minimum"],
            "days_excluded_for_coverage_or_zero_output": counters[
                "days_excluded_for_coverage_or_zero_output"
            ],
            "days_with_timezone_mismatch": counters["days_with_timezone_mismatch"],
            "days_with_conflicting_duplicates": counters[
                "days_with_conflicting_duplicates"
            ],
            "ambiguous_timestamps_skipped": counters[
                "ambiguous_timestamps_skipped"
            ],
            "invalid_samples": counters["invalid_samples"],
            "duplicate_samples": counters["duplicate_samples"],
            "days_exceeding_expected_daylight_minutes": counters[
                "days_exceeding_expected_daylight_minutes"
            ],
        },
        "overall": _summarize_profiles(all_profiles),
        "monthly": {
            month: _summarize_profiles(profiles)
            for month, profiles in sorted(monthly_profiles.items())
        },
        "interpretation_limits": [
            "Earlier local-time production is consistent with greater morning solar exposure, not proof of compass orientation.",
            "Shading, roof geometry, unequal panel capacity, clipping, and local obstructions can shift the observed profile.",
            "The analysis uses only common timestamps with non-null samples from every mapped optimizer; no values are interpolated.",
            "Tigo optimizer-side DC production is not Growatt inverter AC generation.",
        ],
    }


def main() -> int:
    """Run the offline analysis CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--layout", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--timezone", default=DEFAULT_TIMEZONE)
    parser.add_argument("--minimum-panel-samples", type=int, default=600)
    parser.add_argument("--minimum-matched-minutes", type=int, default=600)
    args = parser.parse_args()

    report = analyze_string_profiles(
        args.input,
        args.layout,
        start_date=args.start,
        end_date=args.end,
        timezone_name=args.timezone,
        minimum_panel_samples=args.minimum_panel_samples,
        minimum_matched_minutes=args.minimum_matched_minutes,
    )
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    sys.stdout.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
