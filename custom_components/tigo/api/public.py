"""Async client for the telemetry exposed by a Tigo public share.

The public web application exposes the same structured chart endpoints used by
the standalone research client.  This client keeps that access separate from
the authenticated account clients and normalizes its responses to the small
surface consumed by the shared Tigo coordinator.
"""

import asyncio
from datetime import datetime, timedelta
import json
import re
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import aiohttp

from .base import BaseTigoClient, log_raw, parse_retry_after
from .errors import TigoApiError, TigoThrottleError

PUBLIC_ORIGIN = "https://ei.tigoenergy.com"
PUBLIC_USER_AGENT = "tigo-public-share-client/1.0"
PUBLIC_MIN_REQUEST_INTERVAL = 2.0
PUBLIC_DEFAULT_TIMEZONE = "Europe/Amsterdam"
PUBLIC_RECENT_WINDOW_MINUTES = 30
_PUBLIC_PATH = re.compile(r"^/p/[^/]+/?$")
_GLOBAL_CONFIG = re.compile(r"GLOBALTIGONOCONFLICT\s*=\s*(\{.*?\})\s*;", re.DOTALL)

METRIC_PIN = "pin"
METRIC_RECLAIMED = "reclaimedPower"
PUBLIC_METRICS = frozenset((METRIC_PIN, METRIC_RECLAIMED))


def normalize_share_url(value: str) -> str:
    """Validate and canonicalize a Tigo public-share URL."""
    if not isinstance(value, str):
        raise TypeError("Public share URL must be a string")
    parsed = urlsplit(value.strip())
    if (
        parsed.scheme.lower() != "https"
        or parsed.hostname is None
        or parsed.hostname.lower() != "ei.tigoenergy.com"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not _PUBLIC_PATH.fullmatch(parsed.path)
    ):
        raise ValueError("Enter an https://ei.tigoenergy.com/p/... share URL")
    return urlunsplit(("https", "ei.tigoenergy.com", parsed.path.rstrip("/"), "", ""))


def _system_id_from_page(html: str) -> int:
    """Extract the public page's system ID from its inline configuration."""
    match = _GLOBAL_CONFIG.search(html)
    if match is None:
        raise TigoApiError("Public-share page did not expose its system configuration")
    try:
        config = json.loads(match.group(1))
    except json.JSONDecodeError as err:
        raise TigoApiError("Public-share system configuration was invalid") from err
    raw_id = config.get("SYSTEM_ID", config.get("systemId"))
    try:
        system_id = int(raw_id)
    except (TypeError, ValueError) as err:
        raise TigoApiError("Public-share page did not expose a system ID") from err
    if system_id <= 0:
        raise TigoApiError("Public-share page exposed an invalid system ID")
    return system_id


def _children(item: dict[str, Any]) -> list[dict[str, Any]]:
    children = item.get("children")
    return (
        [child for child in children if isinstance(child, dict)]
        if isinstance(children, list)
        else []
    )


def public_topology(payload: object) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Normalize the public inventory to the existing topology contract."""
    if not isinstance(payload, dict) or not isinstance(payload.get("structure"), list):
        raise TigoApiError("Public-share inventory has no structure list")

    root = next(
        (
            item
            for item in payload["structure"]
            if isinstance(item, dict) and item.get("type") == "System"
        ),
        None,
    )
    if root is None:
        raise TigoApiError("Public-share inventory has no system node")

    inverters: list[dict[str, Any]] = []
    equipments: list[dict[str, Any]] = []
    for inv in (item for item in _children(root) if item.get("type") == "Inverter"):
        inv_id = inv.get("id")
        inv_label = str(inv.get("label") or f"Inverter {len(inverters) + 1}")
        strings: list[dict[str, Any]] = []
        for string in (item for item in _children(inv) if item.get("type") == "String"):
            string_id = string.get("id")
            string_label = str(string.get("label") or "String")
            panels: list[dict[str, Any]] = []
            for panel in (
                item for item in _children(string) if item.get("type") == "Panel"
            ):
                node_id = panel.get("id")
                label = panel.get("label")
                if not isinstance(node_id, int) or not isinstance(label, str):
                    continue
                panels.append(
                    {
                        "object_id": node_id,
                        "serial": str(node_id),
                        "label": label,
                        "type": "Tigo optimizer",
                    }
                )
                equipments.append(
                    {
                        "equipmentId": label,
                        "equipmentType": "panel",
                        "equipmentSerial": str(node_id),
                        "equipmentModel": "Tigo optimizer",
                    }
                )
            if panels:
                strings.append(
                    {
                        "id": string_id,
                        "string_id": string_id,
                        "label": string_label,
                        "panels": panels,
                    }
                )
        if strings:
            inverters.append(
                {
                    "id": inv_id,
                    "inverter_id": inv_id,
                    "label": inv_label,
                    "is_monitored": False,
                    "mppts": [
                        {
                            "id": f"public-mppt-{inv_id}",
                            "label": "MPPT",
                            "strings": strings,
                        }
                    ],
                }
            )

    if not equipments:
        raise TigoApiError("Public-share inventory contains no usable panels")
    return {"system": {"inverters": inverters}}, equipments


def _point_timestamp(value: str) -> str:
    """Convert an aggregate timestamp to the coordinator's HH:MM row key."""
    if len(value) >= 16 and value[10] in " T":
        return value[11:16]
    return value[:5]


def _aggregate_summary(
    payload: object, panel_ids: tuple[int, ...], metric: str
) -> dict[str, Any]:
    """Convert ECharts series into the coordinator's summary-column shape."""
    if not isinstance(payload, dict) or not isinstance(payload.get("series"), list):
        raise TigoApiError("Public aggregate response has no series list")
    if metric not in PUBLIC_METRICS:
        raise TigoApiError(
            f"Public share does not expose panel metric {metric}", status=403
        )

    series_by_id: dict[int, dict[str, float | None]] = {}
    prefix = "solar_base-" if metric == METRIC_PIN else "solar_reclaimed-"
    for raw in payload["series"]:
        if not isinstance(raw, dict):
            continue
        series_id = raw.get("id")
        if not isinstance(series_id, str) or not series_id.startswith(prefix):
            continue
        try:
            node_id = int(series_id.removeprefix(prefix))
        except ValueError:
            continue
        points = raw.get("data")
        if not isinstance(points, list):
            continue
        values: dict[str, float | None] = {}
        for point in points:
            if (
                not isinstance(point, list)
                or len(point) != 2
                or not isinstance(point[0], str)
            ):
                continue
            value = point[1]
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float))
            ):
                continue
            values[point[0]] = value
        series_by_id[node_id] = values

    timestamps = sorted(
        {timestamp for values in series_by_id.values() for timestamp in values}
    )
    rows: list[dict[str, Any]] = []
    last_data: str | None = None
    for timestamp in timestamps:
        values = [series_by_id.get(node_id, {}).get(timestamp) for node_id in panel_ids]
        rows.append({"t": _point_timestamp(timestamp), "d": values})
        if any(value is not None for value in values):
            last_data = timestamp if last_data is None else max(last_data, timestamp)
    return {
        "dataType": metric,
        "dataset": [{"order": [str(node_id) for node_id in panel_ids], "data": rows}],
        "lastData": last_data,
    }


class TigoPublicClient(BaseTigoClient):
    """Read-only async client for one public Tigo share."""

    api_version = "public"

    def __init__(
        self,
        session: aiohttp.ClientSession,
        share_url: str,
        *,
        min_request_interval: float = PUBLIC_MIN_REQUEST_INTERVAL,
    ) -> None:
        """Initialize a throttled client for one public share."""
        super().__init__(session)
        self._session = session
        self.share_url = normalize_share_url(share_url)
        self.chart_referer = self.share_url + "/fleet/system/charts/index"
        self.min_request_interval = max(0.0, min_request_interval)
        self.system_id: int | None = None
        self._wss_jwt: str | None = None
        self._last_request_at: float | None = None
        self._request_lock = asyncio.Lock()
        self._inventory: dict[str, Any] | None = None
        self._panels: tuple[dict[str, Any], ...] | None = None
        self._timezone = ZoneInfo(PUBLIC_DEFAULT_TIMEZONE)
        self._aggregate_cache: tuple[tuple[Any, ...], object] | None = None

    async def _request_slot(self) -> None:
        async with self._request_lock:
            if self._last_request_at is not None:
                wait = self.min_request_interval - (
                    time.monotonic() - self._last_request_at
                )
                if wait > 0:
                    await asyncio.sleep(wait)
            self._last_request_at = time.monotonic()

    async def _page(self) -> str:
        await self._request_slot()
        try:
            async with self._session.get(
                self.share_url,
                headers={"Accept": "text/html", "User-Agent": PUBLIC_USER_AGENT},
            ) as response:
                body = await response.text()
                if response.status != 200:
                    raise TigoApiError(
                        f"Public-share page returned HTTP {response.status}",
                        status=response.status,
                    )
                cookie = response.cookies.get("wssJwt")
                if cookie is not None:
                    self._wss_jwt = cookie.value
                if self._wss_jwt is None:
                    for stored in self._session.cookie_jar:
                        if stored.key == "wssJwt":
                            self._wss_jwt = stored.value
                            break
                return body
        except aiohttp.ClientError as err:
            raise TigoApiError(f"Could not load public-share page: {err}") from err

    async def async_connect(self) -> int:
        """Load the public share and obtain its short-lived frontend token."""
        self._wss_jwt = None
        system_id = _system_id_from_page(await self._page())
        if self._wss_jwt is None:
            raise TigoApiError("Public-share page did not set the wssJwt cookie")
        self.system_id = system_id
        self.token = self._wss_jwt
        return system_id

    async def _request_json(
        self,
        path: str,
        params: dict[str, str] | None = None,
        *,
        retry_auth: bool = True,
    ) -> Any:
        if self._wss_jwt is None or self.system_id is None:
            await self.async_connect()
        url = PUBLIC_ORIGIN + "/" + path.lstrip("/")
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Authorization": f"Bearer {self._wss_jwt}",
            "Referer": self.chart_referer,
            "User-Agent": PUBLIC_USER_AGENT,
        }
        await self._request_slot()
        try:
            async with self._session.get(
                url, params=params, headers=headers
            ) as response:
                body = await response.text()
                if response.status == 401 and retry_auth:
                    await self.async_connect()
                    return await self._request_json(path, params, retry_auth=False)
                if response.status == 429 or (
                    response.status == 503 and "Retry-After" in response.headers
                ):
                    raise TigoThrottleError(
                        f"Public Tigo API throttled HTTP {response.status}",
                        status=response.status,
                        retry_after=parse_retry_after(
                            response.headers.get("Retry-After")
                        ),
                    )
                if response.status == 408 or 500 <= response.status < 600:
                    raise TigoApiError(
                        f"Public Tigo API returned HTTP {response.status}",
                        status=response.status,
                    )
                if response.status != 200:
                    raise TigoApiError(
                        f"Public Tigo API returned HTTP {response.status}",
                        status=response.status,
                    )
                try:
                    payload = json.loads(body)
                except json.JSONDecodeError as err:
                    raise TigoApiError(
                        "Public Tigo API response was not valid JSON"
                    ) from err
                log_raw("PUBLIC", url, payload)
                return payload
        except aiohttp.ClientError as err:
            raise TigoApiError(f"Could not reach public Tigo API: {err}") from err

    async def get_systems(self) -> list[dict[str, Any]]:
        """Return the one system exposed by this share."""
        if self.system_id is None:
            await self.async_connect()
        return [{"system_id": self.system_id, "name": f"Public share {self.system_id}"}]

    async def _get_inventory(self) -> dict[str, Any]:
        if self._inventory is None:
            payload = await self._request_json(
                "/data/systemconfig", {"sysid": str(self.system_id)}
            )
            if not isinstance(payload, dict):
                raise TigoApiError("Public-share inventory was not an object")
            self._inventory = payload
        return self._inventory

    async def get_system_layout(self, system_id: int) -> dict[str, Any]:
        """Return inventory normalized to the existing layout contract."""
        layout, equipments = public_topology(await self._get_inventory())
        self._panels = tuple(equipments)
        return layout

    async def get_equipments(self, system_id: int) -> list[dict[str, Any]]:
        """Return public panels in the same order used for aggregate columns."""
        if self._panels is None:
            _, equipments = public_topology(await self._get_inventory())
            self._panels = tuple(equipments)
        return list(self._panels)

    async def get_capabilities(self, system_id: int) -> dict[str, Any]:
        """Describe the metrics available without an authenticated account."""
        return {
            "public_share": True,
            "panel_metrics": sorted(PUBLIC_METRICS),
            "minute_resolution": True,
            "historical_aggregate": True,
        }

    async def get_system_info(self, system_id: int, date: str) -> dict[str, Any]:
        """Fetch public sunrise, sunset, timezone, and feature metadata."""
        try:
            payload = await self._request_json(
                "/system/summary/systeminfo",
                {
                    "system_id": str(system_id),
                    "date": date,
                    "resourceId": f"dateinfo-{system_id}",
                    "v": "0.1.0",
                },
            )
        except TigoApiError as err:
            if err.status in (403, 404):
                return {}
            raise
        if not isinstance(payload, dict):
            raise TigoApiError("Public system-info response was not an object")
        return payload

    async def aggregate(
        self,
        *,
        start: str,
        end: str,
        aggregation: str,
        node_ids: tuple[int, ...] = (),
    ) -> object:
        """Fetch a system or multi-panel aggregate chart in one request."""
        if aggregation not in {"min", "hour", "day", "month", "year"}:
            raise ValueError(f"Unsupported aggregation: {aggregation}")
        params = {
            "systemId": str(self.system_id),
            "view": "gen",
            "output": "echart",
            "type": "bar",
            "agg": aggregation,
            "start": start,
            "end": end,
            "reclaimed": "true",
            "outOfSync": "false",
        }
        if node_ids:
            params["ids"] = ",".join(str(node_id) for node_id in node_ids)
        return await self._request_json("/api/v4/data/aggregate", params)

    def _query_window(self, date: str) -> tuple[str, str]:
        now = datetime.now(self._timezone)
        if now.date().isoformat() == date:
            end = now.replace(second=0, microsecond=0)
            start = max(
                end - timedelta(minutes=PUBLIC_RECENT_WINDOW_MINUTES),
                end.replace(hour=0, minute=0),
            )
        else:
            start = datetime.fromisoformat(f"{date}T00:00:00").replace(
                tzinfo=self._timezone
            )
            end = start.replace(hour=23, minute=59, second=0)
        return start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S")

    async def get_panel_summary(
        self, system_id: int, date: str, metric: str, cca_uid: str
    ) -> dict[str, Any]:
        """Fetch one minute window for all public panels and normalize it."""
        del cca_uid
        if metric not in PUBLIC_METRICS:
            raise TigoApiError(
                f"Public share does not expose panel metric {metric}", status=403
            )
        equipments = await self.get_equipments(system_id)
        panel_ids = tuple(int(item["equipmentSerial"]) for item in equipments)
        start, end = self._query_window(date)
        cache_key = (date, start, end, panel_ids)
        if self._aggregate_cache is None or self._aggregate_cache[0] != cache_key:
            payload = await self.aggregate(
                start=start, end=end, aggregation="min", node_ids=panel_ids
            )
            self._aggregate_cache = (cache_key, payload)
        return _aggregate_summary(self._aggregate_cache[1], panel_ids, metric)

    async def get_agg_energy(self, system_id: int, date: str) -> dict[str, Any]:
        """Fetch current-day per-panel and system energy from the public API."""
        payload = await self._request_json(
            "/api/v4/system/summary/aggenergy",
            {
                "system_id": str(system_id),
                "date": date,
                "temp": "energy",
                "resourceId": f"data-{date}-energy",
                "_": str(int(time.time() * 1000)),
            },
        )
        if not isinstance(payload, dict):
            raise TigoApiError("Public energy response was not an object")
        return payload
