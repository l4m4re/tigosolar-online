"""Read-only access to the data exposed by a Tigo public share."""

from dataclasses import dataclass
import http.cookiejar
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from urllib.response import addinfourl

type JsonValue = (
    bool | int | float | str | list[JsonValue] | dict[str, JsonValue] | None
)

AGGREGATIONS = ("min", "hour", "day", "month", "year")


class TigoAPIError(RuntimeError):
    """The public-share page or API returned an unusable response."""


class TigoRetryableError(TigoAPIError):
    """A network or server error that may clear after a conservative wait."""


@dataclass(frozen=True)
class Series:
    """One chart series returned by the aggregate endpoint."""

    id: str
    name: str
    points: tuple[tuple[str, int | float | None], ...]


@dataclass(frozen=True)
class Aggregate:
    """Parsed chart response with the original API units and timestamps."""

    timezone: str | None
    unit: str | None
    data_available: bool
    series: tuple[Series, ...]


def parse_aggregate(payload: object) -> Aggregate:
    """Validate and parse the ECharts-shaped aggregate API response."""
    if not isinstance(payload, dict):
        raise TigoAPIError("Aggregate response must be a JSON object")
    raw_series = payload.get("series")
    if not isinstance(raw_series, list):
        raise TigoAPIError("Aggregate response has no series list")

    parsed_series: list[Series] = []
    for raw in raw_series:
        if not isinstance(raw, dict) or not isinstance(raw.get("data"), list):
            raise TigoAPIError("Aggregate response contains an invalid series")
        points: list[tuple[str, int | float | None]] = []
        for point in raw["data"]:
            if (
                not isinstance(point, list)
                or len(point) != 2
                or not isinstance(point[0], str)
                or (
                    point[1] is not None
                    and (
                        isinstance(point[1], bool)
                        or not isinstance(point[1], (int, float))
                    )
                )
            ):
                raise TigoAPIError("Aggregate response contains an invalid data point")
            points.append((point[0], point[1]))
        parsed_series.append(
            Series(
                id=str(raw.get("id", "")),
                name=str(raw.get("name", "")),
                points=tuple(points),
            )
        )

    raw_axis = payload.get("yAxis")
    unit = None
    if isinstance(raw_axis, list) and raw_axis and isinstance(raw_axis[0], dict):
        raw_unit = raw_axis[0].get("name")
        unit = raw_unit if isinstance(raw_unit, str) else None
    timezone = payload.get("timezone")
    return Aggregate(
        timezone=timezone if isinstance(timezone, str) else None,
        unit=unit,
        data_available=payload.get("dataAvailable") is True,
        series=tuple(parsed_series),
    )


def aggregate_parameters(
    *,
    system_id: int,
    start: str,
    end: str,
    aggregation: str,
    node_id: int | None = None,
    view: str = "gen",
) -> dict[str, str]:
    """Build the query observed in the public frontend's aggregate request."""
    if aggregation not in AGGREGATIONS:
        raise ValueError(f"Unsupported aggregation: {aggregation}")
    params = {
        "systemId": str(system_id),
        "view": view,
        "output": "echart",
        "type": "bar",
        "agg": aggregation,
        "start": start,
        "end": end,
        "reclaimed": "true",
        "outOfSync": "false",
    }
    if node_id is not None:
        params["ids"] = str(node_id)
    return params


def panel_nodes(payload: object) -> list[dict[str, int | str]]:
    """Return panel IDs and labels from the legacy system inventory response."""
    if not isinstance(payload, dict) or not isinstance(payload.get("structure"), list):
        raise TigoAPIError("System inventory has no structure list")
    panels: list[dict[str, int | str]] = []

    def visit(items: list[object]) -> None:
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "Panel":
                node_id = item.get("id")
                label = item.get("label")
                if isinstance(node_id, int) and isinstance(label, str):
                    panels.append({"id": node_id, "label": label})
            children = item.get("children")
            if isinstance(children, list):
                visit(children)

    visit(payload["structure"])
    return panels


class TigoShareClient:
    """Small stdlib-only client for endpoints available through a public share."""

    def __init__(
        self,
        share_url: str,
        *,
        timeout: float = 30,
        min_request_interval: float = 2,
    ) -> None:
        """Initialize a public-share client without making a network request."""
        parsed = urllib.parse.urlsplit(share_url)
        if parsed.scheme != "https" or parsed.hostname != "ei.tigoenergy.com":
            raise ValueError("share_url must use https://ei.tigoenergy.com")
        if not re.fullmatch(r"/p/[^/]+/?", parsed.path):
            raise ValueError("share_url must be a Tigo public-share URL")
        self.origin = "https://ei.tigoenergy.com"
        self.share_url = urllib.parse.urlunsplit(
            (parsed.scheme, parsed.netloc, parsed.path, "", "")
        )
        self.chart_referer = self.share_url.rstrip("/") + "/fleet/system/charts/index"
        self.timeout = timeout
        if min_request_interval < 0:
            raise ValueError("min_request_interval cannot be negative")
        self.min_request_interval = min_request_interval
        self._last_request_at: float | None = None
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies)
        )
        self.system_id: int | None = None
        self._wss_jwt: str | None = None

    def _open(self, request: urllib.request.Request) -> addinfourl:
        if self._last_request_at is not None:
            wait = self.min_request_interval - (
                time.monotonic() - self._last_request_at
            )
            if wait > 0:
                time.sleep(wait)
        self._last_request_at = time.monotonic()
        return self.opener.open(request, timeout=self.timeout)

    def connect(self) -> int:
        """Load the public share and keep its short-lived frontend token in memory."""
        request = urllib.request.Request(
            self.share_url,
            headers={
                "Accept": "text/html",
                "User-Agent": "tigo-public-share-client/0.1",
            },
        )
        try:
            with self._open(request) as response:
                html = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as err:
            raise TigoAPIError(f"Public-share page returned HTTP {err.code}") from None
        except urllib.error.URLError as err:
            raise TigoAPIError(
                f"Could not load public-share page: {err.reason}"
            ) from None

        match = re.search(r"GLOBALTIGONOCONFLICT\s*=\s*(\{.*?\})\s*;", html, re.DOTALL)
        if match is None:
            raise TigoAPIError(
                "Public-share page did not expose its system configuration"
            )
        try:
            config = json.loads(match.group(1))
        except json.JSONDecodeError:
            raise TigoAPIError(
                "Public-share system configuration was invalid"
            ) from None
        system_id = (
            config.get("SYSTEM_ID", config.get("systemId"))
            if isinstance(config, dict)
            else None
        )
        if not isinstance(system_id, int):
            raise TigoAPIError("Public-share page did not expose a system ID")

        token = next(
            (cookie.value for cookie in self.cookies if cookie.name == "wssJwt"), None
        )
        if token is None:
            raise TigoAPIError("Public-share page did not set the wssJwt cookie")
        self.system_id = system_id
        self._wss_jwt = token
        return system_id

    def get_json(self, path: str, params: dict[str, str] | None = None) -> JsonValue:
        """Make a same-origin GET using the public-share session."""
        if self._wss_jwt is None:
            self.connect()
        url = self.origin + "/" + path.lstrip("/")
        if params:
            url += "?" + urllib.parse.urlencode(params)
        for attempt in range(2):
            request = urllib.request.Request(
                url,
                headers={
                    "Accept": "application/json, text/plain, */*",
                    "Authorization": f"Bearer {self._wss_jwt}",
                    "Referer": self.chart_referer,
                    "User-Agent": "tigo-public-share-client/0.1",
                },
            )
            try:
                with self._open(request) as response:
                    return json.loads(response.read())
            except urllib.error.HTTPError as err:
                if err.code == 401 and attempt == 0:
                    self.connect()
                    continue
                if err.code == 408 or 500 <= err.code < 600:
                    raise TigoRetryableError(
                        f"Tigo API returned HTTP {err.code}; response body omitted"
                    ) from None
                raise TigoAPIError(
                    f"Tigo API returned HTTP {err.code}; response body omitted"
                ) from None
            except urllib.error.URLError as err:
                raise TigoRetryableError(
                    f"Could not reach Tigo API: {err.reason}"
                ) from None
            except (TimeoutError, ConnectionError) as err:
                raise TigoRetryableError(
                    f"Could not reach Tigo API: {err}"
                ) from None
            except json.JSONDecodeError:
                raise TigoAPIError("Tigo API response was not valid JSON") from None
        raise TigoAPIError("Tigo API authorization refresh failed")

    def calendar(self) -> dict[str, int | float | None]:
        """Return the daily-energy calendar for the shared system."""
        if self.system_id is None:
            self.connect()
        payload = self.get_json(
            "/api/v4/system/summary/calendar",
            {"systemId": str(self.system_id), "output": "map"},
        )
        if not isinstance(payload, dict):
            raise TigoAPIError("Calendar response must be a date-to-energy object")
        result: dict[str, int | float | None] = {}
        for day, value in payload.items():
            if not isinstance(day, str) or (
                value is not None
                and (isinstance(value, bool) or not isinstance(value, (int, float)))
            ):
                raise TigoAPIError("Calendar response contains an invalid entry")
            result[day] = value
        return result

    def inventory(self) -> JsonValue:
        """Load the system node tree used by the charts frontend."""
        if self.system_id is None:
            self.connect()
        return self.get_json("/data/systemconfig", {"sysid": str(self.system_id)})

    def aggregate(
        self,
        *,
        start: str,
        end: str,
        aggregation: str,
        node_id: int | None = None,
        view: str = "gen",
    ) -> JsonValue:
        """Fetch system-level or selected-node PV generation chart data."""
        if self.system_id is None:
            self.connect()
        params = aggregate_parameters(
            system_id=self.system_id,
            start=start,
            end=end,
            aggregation=aggregation,
            node_id=node_id,
            view=view,
        )
        return self.get_json("/api/v4/data/aggregate", params)
