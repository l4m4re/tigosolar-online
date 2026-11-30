"""Incrementally save Tigo optimizer history from a public share."""

import argparse
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
import gzip
import json
import logging
import os
from pathlib import Path
import time
import zlib

if __package__:
    from .tigo_client import (
        TigoAPIError,
        TigoRetryableError,
        TigoShareClient,
        panel_nodes,
        parse_aggregate,
    )
else:
    from tigo_client import (
        TigoAPIError,
        TigoRetryableError,
        TigoShareClient,
        panel_nodes,
        parse_aggregate,
    )

DEFAULT_OUTPUT = Path(__file__).parent / "data"
LOGGER = logging.getLogger(__name__)
RETRY_BACKOFF_SECONDS = (15, 60, 300)


def period_chunks(
    start: date, end: date, aggregation: str
) -> Iterator[tuple[str, date, date]]:
    """Yield date-bounded request chunks supported by the observed API."""
    if aggregation == "min":
        current = start
        while current <= end:
            yield current.isoformat(), current, current
            current += timedelta(days=1)
        return

    if aggregation in ("hour", "day"):
        current = start.replace(day=1)
        while current <= end:
            next_month = date(
                current.year + (current.month == 12), current.month % 12 + 1, 1
            )
            period_end = next_month - timedelta(days=1)
            yield current.strftime("%Y-%m"), max(current, start), min(period_end, end)
            current = next_month
        return

    current_year = start.year
    while current_year <= end.year:
        period_start = date(current_year, 1, 1)
        period_end = date(current_year, 12, 31)
        yield str(current_year), max(period_start, start), min(period_end, end)
        current_year += 1


def _safe_json(path: Path) -> dict[str, object] | None:
    try:
        content = path.read_bytes()
        if path.suffix == ".gz":
            content = gzip.decompress(content)
        payload = json.loads(content)
    except (
        OSError,
        EOFError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        zlib.error,
    ):
        return None
    return payload if isinstance(payload, dict) else None


def write_history_chunk(path: Path, payload: dict[str, object]) -> None:
    """Write a JSON history chunk atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    content = json.dumps(payload, separators=(",", ":")).encode()
    if path.suffix == ".gz":
        content = gzip.compress(content, mtime=0)
    temporary_path.write_bytes(content)
    temporary_path.replace(path)


def stored_query_matches(path: Path, query: dict[str, object]) -> bool:
    """Return whether a stored history chunk covers the exact query."""
    existing = _safe_json(path)
    return existing is not None and existing.get("query") == query


def fetch_aggregate(
    client: TigoShareClient,
    *,
    start: str,
    end: str,
    aggregation: str,
    node_id: int | None,
    label: str,
    period_key: str,
) -> tuple[object, int]:
    """Retry transient network or server errors with long, bounded waits."""
    for attempt in range(len(RETRY_BACKOFF_SECONDS) + 1):
        try:
            response = client.aggregate(
                start=start,
                end=end,
                aggregation=aggregation,
                node_id=node_id,
            )
            return response, len(parse_aggregate(response).series)
        except TigoRetryableError as err:
            if attempt == len(RETRY_BACKOFF_SECONDS):
                raise TigoRetryableError(
                    f"{label} {aggregation} {period_key} failed after "
                    f"{attempt} retries: {err}"
                ) from err
            delay = RETRY_BACKOFF_SECONDS[attempt]
            LOGGER.warning(
                "Transient failure for %s %s %s; retry %s/%s in %ss: %s",
                label,
                aggregation,
                period_key,
                attempt + 1,
                len(RETRY_BACKOFF_SECONDS),
                delay,
                err,
            )
            time.sleep(delay)
    raise AssertionError("unreachable")


def _node_directory_name(node_id: int | None) -> str:
    return "system" if node_id is None else str(node_id)


def _history_targets(
    nodes: list[dict[str, object]], *, include_system: bool, system_only: bool
) -> list[tuple[str, int | None]]:
    """Select optimizer and system requests for an archive run."""
    if system_only:
        return [("System", None)]
    targets = [(str(node["label"]), int(node["id"])) for node in nodes]
    if include_system:
        targets.append(("System", None))
    return targets


def _should_skip_stored_chunk(
    *,
    query_matches: bool,
    is_latest: bool,
    refresh_requested: bool,
    end_was_implicit: bool,
) -> bool:
    """Skip matching chunks except the newest chunk explicitly due for refresh."""
    return query_matches and not (
        is_latest and (refresh_requested or end_was_implicit)
    )


def _date_argument(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Date must use YYYY-MM-DD") from None


def main() -> int:
    """Download each missing optimizer history chunk from a public share."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--share-url",
        default=os.environ.get("TIGO_SHARE_URL"),
        help="public share URL (or set TIGO_SHARE_URL)",
    )
    parser.add_argument(
        "--aggregation",
        choices=("min", "hour", "day", "month", "year"),
        default="min",
    )
    parser.add_argument(
        "--start",
        type=_date_argument,
        help="first requested date; defaults to first day with data",
    )
    parser.add_argument(
        "--end",
        type=_date_argument,
        help="last requested date; defaults to latest day with data",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--delay",
        type=float,
        default=2.0,
        help="minimum seconds between HTTP requests (default: 2; minimum: 2)",
    )
    target_group = parser.add_mutually_exclusive_group()
    target_group.add_argument(
        "--include-system",
        action="store_true",
        help="also save system-level generation",
    )
    target_group.add_argument(
        "--system-only",
        action="store_true",
        help="save only system-level generation, without optimizer requests",
    )
    parser.add_argument(
        "--refresh-latest",
        action="store_true",
        help="re-fetch each node's newest stored chunk, including its existing dates",
    )
    args = parser.parse_args()
    if not args.share_url:
        parser.error("provide --share-url or set TIGO_SHARE_URL")
    if args.delay < 2:
        parser.error("--delay must be at least 2 seconds")

    try:
        client = TigoShareClient(args.share_url, min_request_interval=args.delay)
        system_id = client.connect()
        calendar = client.calendar()
        available_days = sorted(
            date.fromisoformat(day)
            for day, value in calendar.items()
            if value is not None
        )
        if not available_days:
            parser.exit(
                1, "error: the public share has no calendar days with production\n"
            )
        start = args.start or available_days[0]
        end = args.end or available_days[-1]
        if start > end:
            parser.error("--start must be on or before --end")

        inventory = client.inventory()
        nodes = panel_nodes(inventory)
        if not nodes and not args.system_only:
            parser.exit(1, "error: no optimizer nodes were found in system inventory\n")
        targets = _history_targets(
            nodes,
            include_system=args.include_system,
            system_only=args.system_only,
        )

        chunks = list(period_chunks(start, end, args.aggregation))
        total_chunks = len(targets) * len(chunks)
        request_count = 0
        skipped_count = 0
        processed_count = 0
        started_at = time.monotonic()
        LOGGER.info(
            "Downloading %s history for %s nodes in %s chunks; request interval %.1fs.",
            args.aggregation,
            len(targets),
            total_chunks,
            args.delay,
        )
        for label, node_id in targets:
            directory_name = _node_directory_name(node_id)
            for index, (period_key, chunk_start, chunk_end) in enumerate(chunks):
                output_path = (
                    args.output
                    / args.aggregation
                    / directory_name
                    / f"{period_key}.json.gz"
                )
                query = {
                    "aggregation": args.aggregation,
                    "start": chunk_start.isoformat(),
                    "end": chunk_end.isoformat(),
                    "node_id": node_id,
                }
                matches_query = stored_query_matches(output_path, query)
                is_latest = index == len(chunks) - 1
                if _should_skip_stored_chunk(
                    query_matches=matches_query,
                    is_latest=is_latest,
                    refresh_requested=args.refresh_latest,
                    end_was_implicit=args.end is None,
                ):
                    skipped_count += 1
                    processed_count += 1
                    continue

                try:
                    raw_response, series_count = fetch_aggregate(
                        client,
                        start=chunk_start.isoformat(),
                        end=chunk_end.isoformat(),
                        aggregation=args.aggregation,
                        node_id=node_id,
                        label=label,
                        period_key=period_key,
                    )
                except TigoAPIError as err:
                    raise TigoAPIError(
                        f"{label} {args.aggregation} {period_key} failed: {err}"
                    ) from err
                envelope: dict[str, object] = {
                    "system_id": system_id,
                    "node_id": node_id,
                    "node_label": label,
                    "query": query,
                    "fetched_at": datetime.now(UTC).isoformat(),
                    "data": raw_response,
                }
                write_history_chunk(output_path, envelope)
                request_count += 1
                processed_count += 1
                if request_count % 20 == 0 or processed_count == total_chunks:
                    elapsed = time.monotonic() - started_at
                    LOGGER.info(
                        "Progress %s/%s chunks: %s requests saved, %s skipped, "
                        "%.1f minutes elapsed; latest %s %s (%s series).",
                        processed_count,
                        total_chunks,
                        request_count,
                        skipped_count,
                        elapsed / 60,
                        label,
                        period_key,
                        series_count,
                    )

        LOGGER.info(
            "Done: %s requests saved, %s stored chunks skipped.",
            request_count,
            skipped_count,
        )
    except TigoAPIError as err:
        parser.exit(1, f"error: {err}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
