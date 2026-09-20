"""Tests for parsing the public Tigo API's chart responses."""

from datetime import date
import http.cookiejar
from importlib import import_module
import io
from pathlib import Path
import sys
import urllib.error
import urllib.request

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

dump_history = import_module("dump_history")
tigo_client = import_module("tigo_client")
TigoAPIError = tigo_client.TigoAPIError
aggregate_parameters = tigo_client.aggregate_parameters
panel_nodes = tigo_client.panel_nodes
parse_aggregate = tigo_client.parse_aggregate
period_chunks = dump_history.period_chunks
stored_query_matches = dump_history.stored_query_matches
fetch_aggregate = dump_history.fetch_aggregate
TigoShareClient = tigo_client.TigoShareClient
TigoRetryableError = tigo_client.TigoRetryableError
write_history_chunk = dump_history.write_history_chunk


def _cookie(name: str, value: str) -> http.cookiejar.Cookie:
    return http.cookiejar.Cookie(
        version=0,
        name=name,
        value=value,
        port=None,
        port_specified=False,
        domain="ei.tigoenergy.com",
        domain_specified=True,
        domain_initial_dot=False,
        path="/",
        path_specified=True,
        secure=True,
        expires=None,
        discard=True,
        comment=None,
        comment_url=None,
        rest={},
        rfc2109=False,
    )


def test_parse_aggregate_preserves_units_timezone_and_nulls() -> None:
    """Keep the chart's reported unit, timezone, and missing slots."""
    response = {
        "timezone": "Europe/Amsterdam",
        "yAxis": [{"name": "Wh"}],
        "dataAvailable": True,
        "series": [
            {
                "id": "solar-total",
                "name": "Total",
                "data": [["2025-10-01", 12.5], ["2025-11-01", None]],
            }
        ],
    }

    result = parse_aggregate(response)

    assert result.timezone == "Europe/Amsterdam"
    assert result.unit == "Wh"
    assert result.data_available is True
    assert result.series[0].points == (("2025-10-01", 12.5), ("2025-11-01", None))


def test_parse_aggregate_rejects_malformed_data_points() -> None:
    """Reject data points that do not match the timestamp/value shape."""
    with pytest.raises(TigoAPIError, match="invalid data point"):
        parse_aggregate({"series": [{"data": [["2025-10-01", "not a number"]]}]})


def test_aggregate_parameters_match_frontend_request() -> None:
    """Match the query fields observed on the Basic Charts page."""
    assert aggregate_parameters(
        system_id=87406,
        start="2025-10-01",
        end="2025-10-31",
        aggregation="month",
        node_id=85656993,
    ) == {
        "systemId": "87406",
        "view": "gen",
        "output": "echart",
        "type": "bar",
        "agg": "month",
        "start": "2025-10-01",
        "end": "2025-10-31",
        "reclaimed": "true",
        "outOfSync": "false",
        "ids": "85656993",
    }


def test_panel_nodes_walks_inventory_tree() -> None:
    """Find panels nested beneath the inventory's system hierarchy."""
    inventory = {
        "structure": [
            {
                "id": 10,
                "type": "String",
                "children": [{"id": 11, "type": "Panel", "label": "A1"}],
            }
        ]
    }

    assert panel_nodes(inventory) == [{"id": 11, "label": "A1"}]


def test_history_dump_skips_only_a_matching_stored_query(tmp_path: Path) -> None:
    """Keep matching periods on disk while detecting a changed date range."""
    path = tmp_path / "history.json.gz"
    query = {"aggregation": "month", "start": "2025-10-01", "end": "2025-12-31"}
    write_history_chunk(path, {"query": query, "data": {"series": []}})

    assert stored_query_matches(path, query)
    assert not stored_query_matches(path, {**query, "start": "2025-09-01"})


def test_fetch_aggregate_retries_transient_errors_with_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retry transient errors after bounded delays and parse the response."""
    delays: list[int] = []

    class FlakyClient:
        calls = 0

        def aggregate(
            self,
            *,
            start: str,
            end: str,
            aggregation: str,
            node_id: int | None,
        ) -> object:
            self.calls += 1
            if self.calls < 3:
                raise TigoRetryableError("TLS handshake timed out")
            return {"series": [{"data": []}]}

    monkeypatch.setattr(dump_history.time, "sleep", delays.append)

    response, series_count = fetch_aggregate(
        FlakyClient(),
        start="2024-05-09",
        end="2024-05-09",
        aggregation="min",
        node_id=85656993,
        label="A1",
        period_key="2024-05-09",
    )

    assert response == {"series": [{"data": []}]}
    assert series_count == 1
    assert delays == [15, 60]


def test_fetch_aggregate_does_not_retry_api_rejections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Do not retry rate limits or other non-transient API errors."""
    delays: list[int] = []

    class RejectedClient:
        calls = 0

        def aggregate(
            self,
            *,
            start: str,
            end: str,
            aggregation: str,
            node_id: int | None,
        ) -> object:
            self.calls += 1
            raise TigoAPIError("HTTP 429")

    client = RejectedClient()
    monkeypatch.setattr(dump_history.time, "sleep", delays.append)

    with pytest.raises(TigoAPIError, match="429"):
        fetch_aggregate(
            client,
            start="2024-05-09",
            end="2024-05-09",
            aggregation="min",
            node_id=85656993,
            label="A1",
            period_key="2024-05-09",
        )

    assert client.calls == 1
    assert delays == []


def test_client_waits_between_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enforce a start-to-start interval on every HTTP request."""
    clock = {"now": 0.0, "sleeps": []}

    def monotonic() -> float:
        return clock["now"]

    def sleep(seconds: float) -> None:
        clock["sleeps"].append(seconds)
        clock["now"] += seconds

    class Opener:
        share_url = "https://ei.tigoenergy.com/p/example"

        def open(
            self, request: urllib.request.Request, timeout: float
        ) -> io.BytesIO:
            if request.full_url == self.share_url:
                client.cookies.set_cookie(_cookie("wssJwt", "test-token"))
                return io.BytesIO(
                    b'window.GLOBALTIGONOCONFLICT = {"SYSTEM_ID": 87406};'
                )
            return io.BytesIO(b"{}")

    monkeypatch.setattr(tigo_client.time, "monotonic", monotonic)
    monkeypatch.setattr(tigo_client.time, "sleep", sleep)
    client = TigoShareClient(
        "https://ei.tigoenergy.com/p/example", min_request_interval=2
    )
    client.opener = Opener()

    client.connect()
    client.get_json("/api/test")
    client.get_json("/api/test")

    assert clock["sleeps"] == [2, 2]


def test_client_refreshes_expired_public_share_token_once() -> None:
    """Reload the public page after an expired bearer token response."""
    seen_authorization: list[str | None] = []

    class Opener:
        share_url = "https://ei.tigoenergy.com/p/example"
        page_count = 0
        api_count = 0

        def open(
            self, request: urllib.request.Request, timeout: float
        ) -> io.BytesIO:
            if request.full_url == self.share_url:
                self.page_count += 1
                client.cookies.set_cookie(
                    _cookie("wssJwt", f"token-{self.page_count}")
                )
                return io.BytesIO(
                    b'window.GLOBALTIGONOCONFLICT = {"SYSTEM_ID": 87406};'
                )
            self.api_count += 1
            seen_authorization.append(request.get_header("Authorization"))
            if self.api_count == 1:
                raise urllib.error.HTTPError(
                    request.full_url, 401, "Unauthorized", None, io.BytesIO()
                )
            return io.BytesIO(b'{"ok": true}')

    client = TigoShareClient(
        "https://ei.tigoenergy.com/p/example", min_request_interval=0
    )
    client.opener = Opener()
    client.connect()

    assert client.get_json("/api/test") == {"ok": True}
    assert seen_authorization == ["Bearer token-1", "Bearer token-2"]


@pytest.mark.parametrize(
    ("aggregation", "end", "expected"),
    [
        (
            "min",
            date(2025, 11, 1),
            [
                ("2025-10-31", "2025-10-31", "2025-10-31"),
                ("2025-11-01", "2025-11-01", "2025-11-01"),
            ],
        ),
        (
            "day",
            date(2025, 11, 2),
            [
                ("2025-10", "2025-10-31", "2025-10-31"),
                ("2025-11", "2025-11-01", "2025-11-02"),
            ],
        ),
        (
            "month",
            date(2026, 1, 2),
            [
                ("2025", "2025-10-31", "2025-12-31"),
                ("2026", "2026-01-01", "2026-01-02"),
            ],
        ),
    ],
    ids=("minute-daily", "day-monthly", "month-yearly"),
)
def test_period_chunks_clip_to_requested_dates(
    aggregation: str, end: date, expected: list[tuple[str, str, str]]
) -> None:
    """Use resolution-appropriate chunks clipped to the requested dates."""
    chunks = period_chunks(date(2025, 10, 31), end, aggregation)

    assert [
        (key, start.isoformat(), end.isoformat()) for key, start, end in chunks
    ] == expected
