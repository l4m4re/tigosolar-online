"""Classify Tigo minute availability against local solar events."""

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
import json
import logging
import math
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import astral
from astral import Observer
from astral.sun import dawn, dusk, sunrise, sunset

if __package__:
    from .audit_minute_coverage import CoverageAuditError, write_private_report
    from .source_archive import (
        DEFAULT_TIMEZONE,
        _load_json,
        discover_node_files,
    )
else:
    from audit_minute_coverage import CoverageAuditError, write_private_report
    from source_archive import DEFAULT_TIMEZONE, _load_json, discover_node_files

SCHEMA_VERSION = 2
VALUE_CLASSES = ("null", "zero", "positive", "negative", "invalid")
WINDOWS = ("night", "twilight", "sun_up")
EVENT_MARGIN = timedelta(minutes=10)
_LOGGER = logging.getLogger(__name__)


def _load_observer(config_path: Path) -> tuple[Observer, str]:
    """Load location in memory from a Home Assistant core.config file."""
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
        data = config["data"]
        latitude = data["latitude"]
        longitude = data["longitude"]
        timezone_name = data.get("time_zone", DEFAULT_TIMEZONE)
    except (KeyError, OSError, TypeError, json.JSONDecodeError) as err:
        raise CoverageAuditError("invalid Home Assistant core.config location") from err

    if (
        isinstance(latitude, bool)
        or not isinstance(latitude, (int, float))
        or not math.isfinite(latitude)
        or not -90 <= latitude <= 90
        or isinstance(longitude, bool)
        or not isinstance(longitude, (int, float))
        or not math.isfinite(longitude)
        or not -180 <= longitude <= 180
        or not isinstance(timezone_name, str)
    ):
        raise CoverageAuditError("invalid Home Assistant core.config location")

    try:
        ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as err:
        raise CoverageAuditError("unknown Home Assistant timezone") from err
    return Observer(latitude=float(latitude), longitude=float(longitude)), timezone_name


def _solar_events(
    observer: Observer, local_date: date, timezone: ZoneInfo
) -> tuple[datetime, datetime, datetime, datetime]:
    """Return local civil dawn, sunrise, sunset, and civil dusk."""
    try:
        events = (
            dawn(observer, date=local_date, depression=6, tzinfo=timezone),
            sunrise(observer, date=local_date, tzinfo=timezone),
            sunset(observer, date=local_date, tzinfo=timezone),
            dusk(observer, date=local_date, depression=6, tzinfo=timezone),
        )
    except ValueError as err:
        raise CoverageAuditError(
            f"solar events are unavailable for {local_date.isoformat()}"
        ) from err
    return tuple(event.replace(tzinfo=None) for event in events)  # type: ignore[return-value]


def _classify_window(
    timestamp: datetime,
    *,
    civil_dawn: datetime,
    sunrise_at: datetime,
    sunset_at: datetime,
    civil_dusk: datetime,
    margin: timedelta = EVENT_MARGIN,
) -> str:
    """Classify a local timestamp without treating absence as zero."""
    day_start = sunrise_at + margin
    day_end = sunset_at - margin
    if not civil_dawn - margin <= day_start < day_end <= civil_dusk + margin:
        raise CoverageAuditError("solar-event boundaries overlap or are unordered")
    if day_start <= timestamp < day_end:
        return "sun_up"
    if (
        civil_dawn - margin <= timestamp < day_start
        or day_end <= timestamp < civil_dusk + margin
    ):
        return "twilight"
    return "night"


def _classify_value(value: object) -> str:
    """Separate absent, zero, positive, negative, and malformed samples."""
    if value is None:
        return "null"
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or (isinstance(value, float) and not math.isfinite(value))
    ):
        return "invalid"
    if value == 0:
        return "zero"
    if value > 0:
        return "positive"
    return "negative"


def build_solar_coverage_report(
    input_dir: Path,
    ha_core_config: Path,
    *,
    event_margin_minutes: int = 10,
) -> dict[str, object]:
    """Summarize raw samples by solar window, retaining null and zero separately."""
    if event_margin_minutes < 0 or event_margin_minutes > 60:
        raise CoverageAuditError("event margin must be between 0 and 60 minutes")
    observer, location_timezone = _load_observer(ha_core_config)
    margin = timedelta(minutes=event_margin_minutes)
    files = discover_node_files(input_dir)
    if not files:
        raise CoverageAuditError("input directory contains no optimizer-day files")

    node_ids = {path.parent.name for path in files}
    archive_dates = sorted(
        {date.fromisoformat(path.name.removesuffix(".json.gz")) for path in files}
    )
    date_count = (archive_dates[-1] - archive_dates[0]).days + 1
    dates_missing = date_count - len(archive_dates)
    point_counts = Counter()
    classes_by_window = {
        window: Counter(dict.fromkeys(VALUE_CLASSES, 0)) for window in WINDOWS
    }
    classes_by_month: defaultdict[str, Counter] = defaultdict(Counter)
    availability = Counter({"true": 0, "false": 0, "missing_or_invalid": 0})
    timezone_files = Counter()
    positive_night_by_hour = Counter()
    positive_night_by_month = Counter()
    positive_night_power_w: list[float] = []
    positive_night_optimizer_days: set[tuple[str, date]] = set()
    positive_night_dates: set[date] = set()
    positive_night_boundary_distance = {
        "before_civil_dawn": Counter(
            {"under_30_minutes": 0, "30_minutes_to_2_hours": 0, "over_2_hours": 0}
        ),
        "after_civil_dusk": Counter(
            {"under_30_minutes": 0, "30_minutes_to_2_hours": 0, "over_2_hours": 0}
        ),
    }
    files_without_numeric_sun_up = 0
    files_without_numeric_solar_window = 0
    malformed_points = 0
    malformed_timestamps = 0
    file_date_mismatches = 0
    aware_timestamps = 0
    solar_events: dict[
        tuple[date, str], tuple[datetime, datetime, datetime, datetime]
    ] = {}

    for path in files:
        file_date = date.fromisoformat(path.name.removesuffix(".json.gz"))
        envelope = _load_json(path)
        data = envelope.get("data")
        if not isinstance(data, dict):
            raise CoverageAuditError(f"{path} has no data object")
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
            raise CoverageAuditError(f"{path} has no solar-total point list")

        data_available = data.get("dataAvailable")
        if data_available is True:
            availability["true"] += 1
        elif data_available is False:
            availability["false"] += 1
        else:
            availability["missing_or_invalid"] += 1

        timezone_name = data.get("timezone", location_timezone)
        if not isinstance(timezone_name, str):
            raise CoverageAuditError(f"{path} has an invalid timezone")
        try:
            timezone = ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as err:
            raise CoverageAuditError(f"{path} has an unknown timezone") from err
        timezone_files[timezone_name] += 1
        event_key = (file_date, timezone.key)
        if event_key not in solar_events:
            solar_events[event_key] = _solar_events(observer, file_date, timezone)
        civil_dawn, sunrise_at, sunset_at, civil_dusk = solar_events[event_key]
        day_start = sunrise_at + margin
        day_end = sunset_at - margin
        twilight_start = civil_dawn - margin
        twilight_end = civil_dusk + margin
        if not twilight_start <= day_start < day_end <= twilight_end:
            raise CoverageAuditError("solar-event boundaries overlap or are unordered")
        file_has_sun_up_value = False
        file_has_solar_window_value = False

        for point in solar_total["data"]:
            if (
                not isinstance(point, list)
                or len(point) != 2
                or not isinstance(point[0], str)
            ):
                malformed_points += 1
                continue
            raw_timestamp, raw_value = point
            try:
                timestamp = datetime.fromisoformat(raw_timestamp)
            except ValueError:
                malformed_timestamps += 1
                continue
            if timestamp.tzinfo is not None:
                timestamp = timestamp.astimezone(timezone).replace(tzinfo=None)
                aware_timestamps += 1
            if timestamp.date() != file_date:
                file_date_mismatches += 1

            if day_start <= timestamp < day_end:
                window = "sun_up"
            elif (
                twilight_start <= timestamp < day_start
                or day_end <= timestamp < twilight_end
            ):
                window = "twilight"
            else:
                window = "night"
            value_class = _classify_value(raw_value)

            point_counts[window] += 1
            classes_by_window[window][value_class] += 1
            month = timestamp.strftime("%Y-%m")
            classes_by_month[month][f"{window}_{value_class}"] += 1
            if value_class in ("zero", "positive") and window != "night":
                file_has_solar_window_value = True
                if window == "sun_up":
                    file_has_sun_up_value = True
            if value_class == "positive" and window == "night":
                positive_night_by_hour[timestamp.hour] += 1
                positive_night_by_month[month] += 1
                positive_night_power_w.append(float(raw_value))
                positive_night_optimizer_days.add((path.parent.name, file_date))
                positive_night_dates.add(file_date)
                if timestamp < twilight_start:
                    boundary = "before_civil_dawn"
                    distance_minutes = (twilight_start - timestamp).total_seconds() / 60
                else:
                    boundary = "after_civil_dusk"
                    distance_minutes = (timestamp - twilight_end).total_seconds() / 60
                distance_band = (
                    "under_30_minutes"
                    if distance_minutes < 30
                    else "30_minutes_to_2_hours"
                    if distance_minutes < 120
                    else "over_2_hours"
                )
                positive_night_boundary_distance[boundary][distance_band] += 1

        files_without_numeric_sun_up += not file_has_sun_up_value
        files_without_numeric_solar_window += not file_has_solar_window_value

    return {
        "schema_version": SCHEMA_VERSION,
        "dataset": "tigo_minute_coverage_by_solar_window",
        "read_only": True,
        "contains_coordinates": False,
        "contains_optimizer_ids": False,
        "contains_raw_power_values": False,
        "contains_power_value_aggregates": True,
        "source": {
            "archive_start_date": archive_dates[0].isoformat(),
            "archive_end_date": archive_dates[-1].isoformat(),
            "calendar_day_count": date_count,
            "calendar_days_missing": dates_missing,
            "optimizer_count": len(node_ids),
            "optimizer_day_file_count": len(files),
            "timezone_file_counts": dict(sorted(timezone_files.items())),
            "location_source": "Home Assistant core.config (coordinates kept in memory)",
            "location_timezone": location_timezone,
        },
        "method": {
            "astral_version": astral.__version__,
            "civil_dawn_dusk_solar_depression_degrees": 6,
            "sunrise_sunset_margin_minutes": event_margin_minutes,
            "civil_twilight_margin_minutes": event_margin_minutes,
            "window_definitions": {
                "sun_up": "sunrise + margin through sunset - margin",
                "twilight": "civil dawn - margin through sunrise + margin, and sunset - margin through civil dusk + margin",
                "night": "all remaining local timestamps",
            },
        },
        "observations": {
            "data_available_file_counts": dict(availability),
            "point_counts_by_solar_window": dict(point_counts),
            "value_class_counts_by_solar_window": {
                window: dict(classes_by_window[window]) for window in WINDOWS
            },
            "value_class_counts_by_local_month_and_window": {
                month: dict(sorted(counts.items()))
                for month, counts in sorted(classes_by_month.items())
            },
            "positive_night_samples_by_local_hour": dict(
                sorted(positive_night_by_hour.items())
            ),
            "positive_night_samples_by_local_month": dict(
                sorted(positive_night_by_month.items())
            ),
            "positive_night_sample_aggregates": {
                "sample_count": len(positive_night_power_w),
                "optimizer_day_file_count": len(positive_night_optimizer_days),
                "local_date_count": len(positive_night_dates),
                "power_w": _positive_power_summary(positive_night_power_w),
                "distance_from_civil_boundary": {
                    side: dict(counts)
                    for side, counts in positive_night_boundary_distance.items()
                },
            },
            "optimizer_day_files_without_numeric_sun_up_sample": files_without_numeric_sun_up,
            "optimizer_day_files_without_numeric_solar_window_sample": files_without_numeric_solar_window,
            "malformed_point_count": malformed_points,
            "malformed_timestamp_count": malformed_timestamps,
            "timestamp_file_date_mismatch_count": file_date_mismatches,
            "timezone_aware_point_count": aware_timestamps,
        },
        "interpretation": [
            "Astronomical windows classify expected light, not whether a null was a communication failure.",
            "Civil twilight and event margins are retained separately; no samples are filled or interpolated.",
            "Rare positive samples classified as night require source timestamp/value semantics review.",
            "Power summaries are aggregate-only; no per-sample values are retained.",
            "File counts cover only optimizer IDs present in the archive, not a verified complete physical roster.",
        ],
    }


def _positive_power_summary(values: list[float]) -> dict[str, object]:
    """Return aggregate-only magnitude bands and quantiles for night samples."""
    bands = Counter(
        {
            "at_most_1_w": 0,
            "over_1_to_10_w": 0,
            "over_10_to_100_w": 0,
            "over_100_w": 0,
        }
    )
    for value in values:
        if value <= 1:
            bands["at_most_1_w"] += 1
        elif value <= 10:
            bands["over_1_to_10_w"] += 1
        elif value <= 100:
            bands["over_10_to_100_w"] += 1
        else:
            bands["over_100_w"] += 1

    if not values:
        return {
            "sample_count": 0,
            "min": None,
            "median": None,
            "p95_nearest_rank": None,
            "max": None,
            "magnitude_band_counts": dict(bands),
        }

    ordered = sorted(values)
    p95_index = math.ceil(0.95 * len(ordered)) - 1
    return {
        "sample_count": len(ordered),
        "min": ordered[0],
        "median": median(ordered),
        "p95_nearest_rank": ordered[p95_index],
        "max": ordered[-1],
        "magnitude_band_counts": dict(bands),
    }


def main() -> int:
    """Run the solar coverage report from local archive and HA config files."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--ha-core-config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--event-margin-minutes", type=int, default=10)
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()

    try:
        report = build_solar_coverage_report(
            args.input,
            args.ha_core_config,
            event_margin_minutes=args.event_margin_minutes,
        )
        result = write_private_report(args.output, report, replace=args.replace)
    except CoverageAuditError as err:
        _LOGGER.error("solar coverage audit failed: %s", err)
        return 2

    observations = report["observations"]
    _LOGGER.info(
        "%s: %s optimizer-day files; night positive samples=%s",
        result,
        report["source"]["optimizer_day_file_count"],
        sum(observations["positive_night_samples_by_local_hour"].values()),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
