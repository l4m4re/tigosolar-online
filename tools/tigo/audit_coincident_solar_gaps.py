"""Audit coincident missing Tigo optimizer samples during modeled sun-up."""

import argparse
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import astral
from astral import Observer

if __package__:
    from .audit_minute_coverage import CoverageAuditError, write_private_report
    from .audit_solar_day_coverage import _load_observer, _solar_events
    from .source_archive import _load_json, discover_node_files
else:
    from audit_minute_coverage import CoverageAuditError, write_private_report
    from audit_solar_day_coverage import _load_observer, _solar_events
    from source_archive import _load_json, discover_node_files

SCHEMA_VERSION = 1
EVENT_MARGIN = timedelta(minutes=10)


def _parse_local_timestamp(
    value: str, zone: ZoneInfo, occurrence: int
) -> tuple[datetime, datetime]:
    """Return a local wall time and UTC instant without guessing a DST fold."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as err:
        raise CoverageAuditError(
            "optimizer data contains an invalid timestamp"
        ) from err

    if parsed.tzinfo is not None:
        local = parsed.astimezone(zone)
        return local.replace(tzinfo=None), local.astimezone(UTC)

    first = parsed.replace(tzinfo=zone, fold=0)
    second = parsed.replace(tzinfo=zone, fold=1)
    first_round_trip = first.astimezone(UTC).astimezone(zone).replace(tzinfo=None)
    second_round_trip = second.astimezone(UTC).astimezone(zone).replace(tzinfo=None)
    first_valid = first_round_trip == parsed
    second_valid = second_round_trip == parsed

    if first_valid and second_valid and first.utcoffset() != second.utcoffset():
        if occurrence > 1:
            raise CoverageAuditError("optimizer data repeats an ambiguous timestamp")
        selected = parsed.replace(tzinfo=zone, fold=occurrence)
    elif first_valid:
        if occurrence:
            raise CoverageAuditError("optimizer data contains a duplicate timestamp")
        selected = first
    elif second_valid:
        if occurrence:
            raise CoverageAuditError("optimizer data contains a duplicate timestamp")
        selected = second
    else:
        raise CoverageAuditError(
            "optimizer data contains a nonexistent local timestamp"
        )

    return parsed, selected.astimezone(UTC)


def _expected_sun_up_minutes(
    local_day: date, observer: Observer, zone: ZoneInfo
) -> list[datetime]:
    """Return expected UTC minute starts between the solar-event margins."""
    _civil_dawn, sunrise_at, sunset_at, _civil_dusk = _solar_events(
        observer, local_day, zone
    )
    start = (sunrise_at + EVENT_MARGIN).replace(tzinfo=zone).astimezone(UTC)
    end = (sunset_at - EVENT_MARGIN).replace(tzinfo=zone).astimezone(UTC)
    cursor = start.replace(second=0, microsecond=0)
    if cursor < start:
        cursor += timedelta(minutes=1)
    minutes = []
    while cursor < end:
        minutes.append(cursor)
        cursor += timedelta(minutes=1)
    return minutes


def build_coincident_gap_report(
    input_dir: Path,
    ha_core_config: Path,
) -> dict[str, object]:
    """Summarize multi-optimizer nulls without retaining IDs or sample values."""
    observer, location_timezone = _load_observer(ha_core_config)
    files = discover_node_files(input_dir)
    if not files:
        raise CoverageAuditError("input directory contains no optimizer-day files")

    node_ids = {path.parent.name for path in files}
    by_day: defaultdict[date, dict[str, Path]] = defaultdict(dict)
    for path in files:
        local_day = date.fromisoformat(path.name.removesuffix(".json.gz"))
        node_id = path.parent.name
        if node_id in by_day[local_day]:
            raise CoverageAuditError("duplicate optimizer-day file")
        by_day[local_day][node_id] = path

    archive_dates = sorted(by_day)
    expected_days = (archive_dates[-1] - archive_dates[0]).days + 1
    missing_dates = expected_days - len(archive_dates)
    timezone_counts: Counter[str] = Counter()
    availability = Counter({"true": 0, "false": 0, "missing_or_invalid": 0})
    null_histogram: Counter[int] = Counter()
    expected_minute_count = 0
    complete_timestamp_count = 0
    missing_optimizer_sample_count = 0
    timestamps_missing_any_optimizer = 0
    timestamps_missing_all_optimizers = 0
    timestamps_all_optimizer_values_null = 0
    dates_with_all_optimizer_null = 0
    longest_all_optimizer_null_run = 0
    malformed_point_count = 0
    timezone_mismatch_count = 0

    for local_day in archive_dates:
        day_files = by_day[local_day]
        samples: dict[datetime, dict[str, bool]] = defaultdict(dict)
        day_zone_names: set[str] = set()

        for node_id, path in day_files.items():
            envelope = _load_json(path)
            data = envelope.get("data")
            if not isinstance(data, dict):
                raise CoverageAuditError("optimizer-day response has no data object")
            value = data.get("dataAvailable")
            if value is True:
                availability["true"] += 1
            elif value is False:
                availability["false"] += 1
            else:
                availability["missing_or_invalid"] += 1

            timezone_name = data.get("timezone", location_timezone)
            if not isinstance(timezone_name, str):
                raise CoverageAuditError(
                    "optimizer-day response has an invalid timezone"
                )
            try:
                zone = ZoneInfo(timezone_name)
            except ZoneInfoNotFoundError as err:
                raise CoverageAuditError(
                    "optimizer-day response has an unknown timezone"
                ) from err
            timezone_counts[timezone_name] += 1
            day_zone_names.add(timezone_name)

            series = data.get("series")
            solar_total = (
                next(
                    (
                        item
                        for item in series
                        if isinstance(item, dict) and item.get("id") == "solar-total"
                    ),
                    None,
                )
                if isinstance(series, list)
                else None
            )
            if solar_total is None or not isinstance(solar_total.get("data"), list):
                raise CoverageAuditError(
                    "optimizer-day response has no solar-total data"
                )

            occurrences: Counter[str] = Counter()
            for raw_point in solar_total["data"]:
                if (
                    not isinstance(raw_point, list)
                    or len(raw_point) != 2
                    or not isinstance(raw_point[0], str)
                ):
                    malformed_point_count += 1
                    continue
                raw_timestamp, raw_value = raw_point
                occurrence = occurrences[raw_timestamp]
                occurrences[raw_timestamp] += 1
                local_timestamp, utc_timestamp = _parse_local_timestamp(
                    raw_timestamp, zone, occurrence
                )
                if local_timestamp.date() != local_day:
                    timezone_mismatch_count += 1
                    continue
                if utc_timestamp.second or utc_timestamp.microsecond:
                    malformed_point_count += 1
                    continue
                if node_id in samples[utc_timestamp]:
                    raise CoverageAuditError(
                        "optimizer-day response repeats a timestamp"
                    )
                samples[utc_timestamp][node_id] = raw_value is None

        if len(day_zone_names) > 1:
            raise CoverageAuditError("optimizer-day responses disagree on timezone")
        zone = ZoneInfo(next(iter(day_zone_names), location_timezone))
        expected_minutes = _expected_sun_up_minutes(local_day, observer, zone)
        expected_minute_count += len(expected_minutes)
        day_had_all_null = False
        null_run = 0

        for timestamp in expected_minutes:
            by_node = samples.get(timestamp, {})
            present = len(by_node)
            nulls = sum(by_node.values())
            missing_optimizer_sample_count += len(node_ids) - present
            if present < len(node_ids):
                timestamps_missing_any_optimizer += 1
            if present == 0:
                timestamps_missing_all_optimizers += 1
            if present == len(node_ids):
                complete_timestamp_count += 1
                null_histogram[nulls] += 1
            all_null = present == len(node_ids) and nulls == len(node_ids)
            if all_null:
                timestamps_all_optimizer_values_null += 1
                day_had_all_null = True
                null_run += 1
                longest_all_optimizer_null_run = max(
                    longest_all_optimizer_null_run, null_run
                )
            else:
                null_run = 0

        dates_with_all_optimizer_null += day_had_all_null

    return {
        "schema_version": SCHEMA_VERSION,
        "dataset": "tigo_coincident_optimizer_nulls_by_solar_minute",
        "read_only": True,
        "contains_coordinates": False,
        "contains_optimizer_ids": False,
        "contains_raw_power_values": False,
        "source": {
            "archive_start_date": archive_dates[0].isoformat(),
            "archive_end_date": archive_dates[-1].isoformat(),
            "calendar_day_count": expected_days,
            "calendar_days_missing": missing_dates,
            "optimizer_count": len(node_ids),
            "optimizer_day_file_count": len(files),
            "optimizer_day_files_missing": len(node_ids) * expected_days - len(files),
            "timezone_file_counts": dict(sorted(timezone_counts.items())),
            "location_source": "Home Assistant core.config (coordinates kept in memory)",
            "location_timezone": location_timezone,
        },
        "method": {
            "astral_version": astral.__version__,
            "solar_window": "sunrise + 10 minutes through sunset - 10 minutes",
            "time_resolution": "one minute, aligned by UTC instant",
            "null_semantics": "explicit null samples remain unknown; they are not zero production",
        },
        "observations": {
            "data_available_file_counts": dict(availability),
            "expected_sun_up_minute_count": expected_minute_count,
            "complete_optimizer_timestamp_count": complete_timestamp_count,
            "optimizer_minute_samples_missing": missing_optimizer_sample_count,
            "timestamps_missing_any_optimizer_sample": timestamps_missing_any_optimizer,
            "timestamps_missing_all_optimizer_samples": timestamps_missing_all_optimizers,
            "timestamps_all_optimizer_values_null": timestamps_all_optimizer_values_null,
            "complete_timestamp_null_optimizer_count_histogram": {
                str(null_count): null_histogram[null_count]
                for null_count in range(len(node_ids) + 1)
            },
            "dates_with_all_optimizer_null_samples": dates_with_all_optimizer_null,
            "longest_consecutive_all_optimizer_null_minutes": longest_all_optimizer_null_run,
            "malformed_point_count": malformed_point_count,
            "timestamp_file_date_mismatch_count": timezone_mismatch_count,
        },
        "interpretation": [
            "A day-level dataAvailable flag is not a per-minute communications indicator.",
            "Coincident nulls indicate missing values across the archived optimizer series, not a proven Wi-Fi outage.",
            "No-sample timestamps and explicit null values are counted separately.",
            "This audit does not infer zero production, interpolate energy, or establish the completeness of the physical optimizer roster.",
        ],
    }


def main() -> int:
    """Run the privacy-preserving coincident-gap audit."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--ha-core-config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    try:
        report = build_coincident_gap_report(args.input, args.ha_core_config)
        outcome = write_private_report(args.output, report, replace=args.replace)
    except (CoverageAuditError, OSError, TypeError, ValueError) as err:
        sys.stderr.write(f"Tigo coincident-gap audit failed: {err}\n")
        return 2

    observations = report["observations"]
    sys.stdout.write(
        f"{outcome}: {report['source']['optimizer_day_file_count']} optimizer-day files; "
        f"all-panel-null minutes={observations['timestamps_all_optimizer_values_null']}; "
        f"longest run={observations['longest_consecutive_all_optimizer_null_minutes']} min\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
