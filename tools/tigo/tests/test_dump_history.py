"""Tests for Tigo history download target selection."""

from datetime import date

import pytest

from tools.tigo.dump_history import (
    _history_targets,
    _should_skip_stored_chunk,
    period_chunks,
)


@pytest.mark.parametrize(
    ("aggregation", "start", "end", "expected"),
    [
        pytest.param(
            "hour",
            date(2023, 7, 13),
            date(2023, 9, 2),
            [
                ("2023-07", date(2023, 7, 13), date(2023, 7, 31)),
                ("2023-08", date(2023, 8, 1), date(2023, 8, 31)),
                ("2023-09", date(2023, 9, 1), date(2023, 9, 2)),
            ],
            id="hourly-calendar-months",
        ),
        pytest.param(
            "min",
            date(2024, 3, 30),
            date(2024, 4, 1),
            [
                ("2024-03-30", date(2024, 3, 30), date(2024, 3, 30)),
                ("2024-03-31", date(2024, 3, 31), date(2024, 3, 31)),
                ("2024-04-01", date(2024, 4, 1), date(2024, 4, 1)),
            ],
            id="minute-calendar-days",
        ),
    ],
)
def test_period_chunks(
    aggregation: str,
    start: date,
    end: date,
    expected: list[tuple[str, date, date]],
) -> None:
    """Chunk hourly queries by month while retaining daily minute requests."""
    assert list(period_chunks(start, end, aggregation)) == expected


@pytest.mark.parametrize(
    ("include_system", "system_only", "expected"),
    [
        (False, False, [("A1", 100)]),
        (True, False, [("A1", 100), ("System", None)]),
        (False, True, [("System", None)]),
    ],
    ids=("optimizers", "optimizers-and-system", "system-only"),
)
def test_history_targets(
    include_system: bool,
    system_only: bool,
    expected: list[tuple[str, int | None]],
) -> None:
    """Select the requested aggregate scope without extra optimizer calls."""
    nodes = [{"label": "A1", "id": 100}]

    assert (
        _history_targets(
            nodes,
            include_system=include_system,
            system_only=system_only,
        )
        == expected
    )


@pytest.mark.parametrize(
    ("query_matches", "is_latest", "refresh_requested", "end_was_implicit", "expected"),
    [
        pytest.param(True, False, True, False, True, id="refresh-does-not-refetch-history"),
        pytest.param(True, True, True, False, False, id="explicit-refresh-refetches-latest"),
        pytest.param(True, True, False, True, False, id="implicit-end-refreshes-latest"),
        pytest.param(True, False, False, True, True, id="implicit-end-keeps-history"),
        pytest.param(False, False, True, False, False, id="query-mismatch-still-fetches"),
        pytest.param(True, True, False, False, True, id="explicit-end-keeps-matching-latest"),
    ],
)
def test_refresh_only_fetches_the_latest_matching_chunk(
    query_matches: bool,
    is_latest: bool,
    refresh_requested: bool,
    end_was_implicit: bool,
    expected: bool,
) -> None:
    """Refresh flags do not turn a bounded update into a historical re-download."""
    assert (
        _should_skip_stored_chunk(
            query_matches=query_matches,
            is_latest=is_latest,
            refresh_requested=refresh_requested,
            end_was_implicit=end_was_implicit,
        )
        is expected
    )
