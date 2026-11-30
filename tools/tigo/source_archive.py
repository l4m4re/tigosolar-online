"""Reusable readers for the Tigo public-share source archive."""

from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
import gzip
import json
from pathlib import Path
from zoneinfo import ZoneInfo

DEFAULT_TIMEZONE = "Europe/Amsterdam"


def _load_json(path: Path) -> dict[str, object]:
    """Load one gzip JSON envelope."""
    with gzip.open(path, "rt", encoding="utf-8") as source:
        value = json.load(source)
    if not isinstance(value, dict):
        raise TypeError(f"{path} does not contain a JSON object")
    return value


def _parse_timestamp(value: str, timezone: ZoneInfo) -> datetime | None:
    """Convert a Tigo local timestamp to UTC, rejecting ambiguous values."""
    try:
        local = datetime.fromisoformat(value)
    except ValueError:
        return None

    first = local.replace(tzinfo=timezone, fold=0)
    second = local.replace(tzinfo=timezone, fold=1)
    if first.utcoffset() != second.utcoffset():
        return None
    return first.astimezone(UTC)


def _series_points(data: object) -> Iterable[tuple[str, object]]:
    """Yield points from a Tigo chart response."""
    if not isinstance(data, dict):
        return
    raw_series = data.get("series")
    if not isinstance(raw_series, list):
        return
    for raw_series_item in raw_series:
        if not isinstance(raw_series_item, dict):
            continue
        if raw_series_item.get("id") != "solar-total":
            continue
        raw_points = raw_series_item.get("data")
        if not isinstance(raw_points, list):
            continue
        for raw_point in raw_points:
            if (
                isinstance(raw_point, list)
                and len(raw_point) == 2
                and isinstance(raw_point[0], str)
            ):
                yield raw_point[0], raw_point[1]
        return


def discover_node_files(input_dir: Path) -> list[Path]:
    """Return sorted minute archive files below an archive directory."""
    return sorted(
        path
        for path in input_dir.glob("*/????-??-??.json.gz")
        if path.parent.name.isdecimal()
    )


def discover_date_files(input_dir: Path) -> dict[str, list[Path]]:
    """Group archive files by their local calendar date."""
    grouped: defaultdict[str, list[Path]] = defaultdict(list)
    for path in discover_node_files(input_dir):
        grouped[path.name.removesuffix(".json.gz")].append(path)
    return dict(sorted(grouped.items()))
