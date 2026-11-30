"""Audit raw Tigo minute availability by local wall-clock hour."""

import argparse
from collections import Counter
from datetime import date, datetime
import json
import math
import os
from pathlib import Path
import stat
import sys
import tempfile
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if __package__:
    from .source_archive import (
        DEFAULT_TIMEZONE,
        _load_json,
        discover_node_files,
    )
else:
    from source_archive import DEFAULT_TIMEZONE, _load_json, discover_node_files

SCHEMA_VERSION = 1
VALUE_CLASSES = ("null", "zero", "positive", "negative", "invalid")


class CoverageAuditError(ValueError):
    """Raised when the archive cannot be audited without guessing."""


def build_coverage_report(input_dir: Path) -> dict[str, Any]:
    """Summarize raw value availability without estimating energy."""
    files = discover_node_files(input_dir)
    if not files:
        raise CoverageAuditError("input directory contains no optimizer-day files")

    node_ids = {path.parent.name for path in files}
    archive_dates = sorted(
        {date.fromisoformat(path.name.removesuffix(".json.gz")) for path in files}
    )
    if len(archive_dates) != (archive_dates[-1] - archive_dates[0]).days + 1:
        missing_dates = (
            (archive_dates[-1] - archive_dates[0]).days + 1 - len(archive_dates)
        )
    else:
        missing_dates = 0
    expected_panel_days = len(node_ids) * (
        (archive_dates[-1] - archive_dates[0]).days + 1
    )

    classes_by_hour = {
        hour: Counter(dict.fromkeys(VALUE_CLASSES, 0)) for hour in range(24)
    }
    total_classes = Counter(dict.fromkeys(VALUE_CLASSES, 0))
    availability = Counter({"true": 0, "false": 0, "missing_or_invalid": 0})
    timezones: Counter[str] = Counter()
    panel_days_with_positive = 0
    panel_days_with_zero = 0
    panel_days_without_numeric = 0
    panel_days_with_both = 0
    dates_with_positive: set[date] = set()
    dates_with_zero: set[date] = set()
    point_count = 0
    malformed_points = 0
    malformed_timestamps = 0
    timestamp_date_mismatches = 0
    timezone_aware_points = 0

    for path in files:
        envelope = _load_json(path)
        data = envelope.get("data")
        if not isinstance(data, dict):
            raise CoverageAuditError(f"{path} has no data object")
        series = data.get("series")
        selected_series = (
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
        if selected_series is None:
            raise CoverageAuditError(f"{path} has no solar-total series")
        raw_points = selected_series.get("data")
        if not isinstance(raw_points, list):
            raise CoverageAuditError(f"{path} has malformed solar-total points")

        data_available = data.get("dataAvailable")
        if data_available is True:
            availability["true"] += 1
        elif data_available is False:
            availability["false"] += 1
        else:
            availability["missing_or_invalid"] += 1

        timezone_name = data.get("timezone", DEFAULT_TIMEZONE)
        if not isinstance(timezone_name, str):
            raise CoverageAuditError(f"{path} has an invalid timezone")
        try:
            timezone = ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as err:
            raise CoverageAuditError(f"{path} has an unknown timezone") from err
        timezones[timezone_name] += 1
        file_date = date.fromisoformat(path.name.removesuffix(".json.gz"))
        file_has_positive = False
        file_has_zero = False
        file_has_numeric = False

        for raw_point in raw_points:
            if (
                not isinstance(raw_point, list)
                or len(raw_point) != 2
                or not isinstance(raw_point[0], str)
            ):
                malformed_points += 1
                continue
            raw_timestamp, raw_value = raw_point
            try:
                timestamp = datetime.fromisoformat(raw_timestamp)
            except ValueError:
                malformed_timestamps += 1
                continue
            if timestamp.tzinfo is not None:
                timestamp = timestamp.astimezone(timezone).replace(tzinfo=None)
                timezone_aware_points += 1
            if timestamp.date() != file_date:
                timestamp_date_mismatches += 1

            point_count += 1
            if raw_value is None:
                value_class = "null"
            elif (
                isinstance(raw_value, bool)
                or not isinstance(raw_value, (int, float))
                or (isinstance(raw_value, float) and not math.isfinite(raw_value))
            ):
                value_class = "invalid"
            elif raw_value == 0:
                value_class = "zero"
                file_has_zero = True
                file_has_numeric = True
            elif raw_value > 0:
                value_class = "positive"
                file_has_positive = True
                file_has_numeric = True
            else:
                value_class = "negative"

            total_classes[value_class] += 1
            classes_by_hour[timestamp.hour][value_class] += 1

        panel_days_with_positive += file_has_positive
        panel_days_with_zero += file_has_zero
        panel_days_without_numeric += not file_has_numeric
        panel_days_with_both += file_has_positive and file_has_zero
        if file_has_positive:
            dates_with_positive.add(file_date)
        if file_has_zero:
            dates_with_zero.add(file_date)

    return {
        "schema_version": SCHEMA_VERSION,
        "dataset": "tigo_raw_minute_coverage_by_local_hour",
        "read_only": True,
        "contains_power_values": False,
        "contains_optimizer_ids": False,
        "source": {
            "archive_start_date": archive_dates[0].isoformat(),
            "archive_end_date": archive_dates[-1].isoformat(),
            "calendar_day_count": (archive_dates[-1] - archive_dates[0]).days + 1,
            "calendar_days_missing": missing_dates,
            "optimizer_count": len(node_ids),
            "optimizer_day_file_count": len(files),
            "expected_optimizer_day_file_count": expected_panel_days,
            "optimizer_day_files_missing": expected_panel_days - len(files),
            "timezone_file_counts": dict(sorted(timezones.items())),
        },
        "observations": {
            "data_available_file_counts": dict(availability),
            "point_count": point_count,
            "value_class_counts": dict(total_classes),
            "local_hour_value_class_counts": [
                {"local_hour": hour, **dict(classes_by_hour[hour])}
                for hour in range(24)
            ],
            "optimizer_day_files_with_positive_samples": panel_days_with_positive,
            "optimizer_day_files_with_explicit_zero_samples": panel_days_with_zero,
            "optimizer_day_files_with_both": panel_days_with_both,
            "optimizer_day_files_without_numeric_samples": panel_days_without_numeric,
            "calendar_dates_with_positive_samples": len(dates_with_positive),
            "calendar_dates_with_explicit_zero_samples": len(dates_with_zero),
            "malformed_point_count": malformed_points,
            "malformed_timestamp_count": malformed_timestamps,
            "timestamp_file_date_mismatch_count": timestamp_date_mismatches,
            "timezone_aware_point_count": timezone_aware_points,
        },
        "interpretation": [
            "Local-hour counts describe archive records, not irradiance or expected production.",
            "Null, explicit zero, positive, negative, and invalid values remain distinct.",
            "A wall-clock hour does not uniquely identify the repeated autumn DST hour.",
            "Optimizer file presence does not prove the roster is the complete physical installation.",
        ],
    }


def write_private_report(path: Path, report: dict[str, Any], *, replace: bool) -> str:
    """Write a deterministic private report, refusing silent replacement."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise CoverageAuditError("refusing to follow a report symlink")
    parent_mode = stat.S_IMODE(path.parent.stat().st_mode)
    if parent_mode & 0o077:
        raise CoverageAuditError("report directory must be private (mode 0700)")
    content = (
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode()
    if path.exists():
        if path.read_bytes() == content:
            return "unchanged"
        if not replace:
            raise CoverageAuditError("report differs; pass --replace to overwrite")

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return "written"


def main() -> int:
    """Run the offline coverage audit CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    try:
        report = build_coverage_report(args.input)
        outcome = write_private_report(args.output, report, replace=args.replace)
    except (CoverageAuditError, OSError, TypeError, ValueError) as err:
        sys.stderr.write(f"Tigo coverage audit failed: {err}\n")
        return 2
    summary = report["observations"]
    sys.stdout.write(
        f"{outcome}: {report['source']['optimizer_day_file_count']} optimizer-day files; "
        f"{summary['point_count']} points; "
        f"null={summary['value_class_counts']['null']} "
        f"zero={summary['value_class_counts']['zero']} "
        f"positive={summary['value_class_counts']['positive']}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
