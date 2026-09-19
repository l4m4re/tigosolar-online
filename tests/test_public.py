"""Tests for the Tigo public-share backend."""

from pathlib import Path
import sys
from unittest.mock import AsyncMock, Mock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))

from custom_components.tigo.api.errors import TigoApiError, TigoThrottleError
from custom_components.tigo.api.public import (
    TigoPublicClient,
    _aggregate_summary,
    normalize_share_url,
    public_topology,
)
from custom_components.tigo.config_flow import TigoConfigFlow
from custom_components.tigo.const import (
    CONF_CONNECTION_TYPE,
    CONF_SHARE_URL,
    CONNECTION_PUBLIC,
)
from custom_components.tigo.coordinator import TigoDataUpdateCoordinator
from custom_components.tigo.sensor import _panel_metrics_for_capabilities

from homeassistant.core import HomeAssistant


def test_normalize_share_url_accepts_only_public_share_hosts() -> None:
    assert normalize_share_url(" https://ei.tigoenergy.com/p/example/ ") == (
        "https://ei.tigoenergy.com/p/example"
    )
    with pytest.raises(ValueError):
        normalize_share_url("https://mapi.tigoenergy.com/p/example")
    with pytest.raises(ValueError):
        normalize_share_url("https://ei.tigoenergy.com/p/example?x=1")


def test_public_topology_maps_inventory_to_panel_equipment_order() -> None:
    layout, equipments = public_topology(
        {
            "structure": [
                {
                    "id": 1,
                    "type": "System",
                    "children": [
                        {
                            "id": 2,
                            "type": "Inverter",
                            "label": "Inverter 1",
                            "children": [
                                {
                                    "id": 3,
                                    "type": "String",
                                    "label": "String A",
                                    "children": [
                                        {"id": 101, "type": "Panel", "label": "A1"},
                                        {"id": 102, "type": "Panel", "label": "A2"},
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ]
        }
    )

    assert [equipment["equipmentId"] for equipment in equipments] == ["A1", "A2"]
    assert (
        layout["system"]["inverters"][0]["mppts"][0]["strings"][0]["panels"][1][
            "object_id"
        ]
        == 102
    )


@pytest.mark.parametrize(
    ("metric", "series_prefix"),
    [("pin", "solar_base-"), ("reclaimedPower", "solar_reclaimed-")],
)
def test_aggregate_summary_maps_all_panel_series_to_minute_rows(
    metric: str, series_prefix: str
) -> None:
    result = _aggregate_summary(
        {
            "series": [
                {
                    "id": f"{series_prefix}101",
                    "data": [
                        ["2026-09-18 12:00:00", 10],
                        ["2026-09-18 12:01:00", None],
                    ],
                },
                {
                    "id": f"{series_prefix}102",
                    "data": [["2026-09-18 12:00:00", 20], ["2026-09-18 12:01:00", 22]],
                },
            ]
        },
        (101, 102),
        metric,
    )

    assert result["lastData"] == "2026-09-18 12:01:00"
    assert result["dataset"][0]["order"] == ["101", "102"]
    assert result["dataset"][0]["data"] == [
        {"t": "12:00", "d": [10, 20]},
        {"t": "12:01", "d": [None, 22]},
    ]


@pytest.mark.asyncio
async def test_public_client_fetches_all_panels_in_one_aggregate_request() -> None:
    client = TigoPublicClient(
        Mock(), "https://ei.tigoenergy.com/p/example", min_request_interval=0
    )
    client.system_id = 87406
    client.token = "public-token"
    client._wss_jwt = "public-token"
    client.get_equipments = AsyncMock(
        return_value=[
            {"equipmentSerial": "101", "equipmentId": "A1"},
            {"equipmentSerial": "102", "equipmentId": "A2"},
        ]
    )
    client.aggregate = AsyncMock(
        return_value={
            "series": [
                {"id": "solar_base-101", "data": [["2026-09-18 12:00:00", 10]]},
                {"id": "solar_base-102", "data": [["2026-09-18 12:00:00", 20]]},
            ]
        }
    )

    result = await client.get_panel_summary(87406, "2026-09-18", "pin", "87406")

    client.aggregate.assert_awaited_once()
    assert client.aggregate.await_args.kwargs["node_ids"] == (101, 102)
    assert result["dataset"][0]["data"][0]["d"] == [10, 20]


@pytest.mark.asyncio
async def test_public_config_flow_stores_only_share_url() -> None:
    flow = TigoConfigFlow()
    flow.hass = Mock()
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = Mock()
    flow.async_create_entry = Mock(return_value={"type": "create_entry"})

    with patch(
        "custom_components.tigo.config_flow._validate_public",
        new=AsyncMock(return_value=87406),
    ):
        result = await flow.async_step_public(
            {CONF_SHARE_URL: "https://ei.tigoenergy.com/p/example"}
        )

    assert result == {"type": "create_entry"}
    flow.async_set_unique_id.assert_awaited_once_with("tigo-87406")
    flow.async_create_entry.assert_called_once_with(
        title="Tigo Public 87406",
        data={
            CONF_CONNECTION_TYPE: CONNECTION_PUBLIC,
            CONF_SHARE_URL: "https://ei.tigoenergy.com/p/example",
            "system_id": 87406,
        },
        options={},
    )


@pytest.mark.asyncio
async def test_account_config_flow_still_stores_authenticated_credentials() -> None:
    flow = TigoConfigFlow()
    flow.hass = Mock()
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = Mock()
    flow.async_create_entry = Mock(return_value={"type": "create_entry"})

    with patch(
        "custom_components.tigo.config_flow._validate",
        new=AsyncMock(return_value=[{"system_id": 87406}]),
    ):
        await flow.async_step_account(
            {
                "email": "user@example.com",
                "password": "password",
                "premium": True,
                "api_version": "auto",
            }
        )

    flow.async_create_entry.assert_called_once_with(
        title="Tigo System 87406",
        data={
            "connection_type": "account",
            "email": "user@example.com",
            "password": "password",
            "system_id": 87406,
        },
        options={"premium": True, "api_version": "auto"},
    )


@pytest.mark.asyncio
async def test_public_config_flow_rejects_non_share_url() -> None:
    flow = TigoConfigFlow()
    flow.hass = Mock()

    result = await flow.async_step_public(
        {CONF_SHARE_URL: "https://mapi.tigoenergy.com/p/example"}
    )

    assert result["type"] == "form"
    assert result["errors"] == {CONF_SHARE_URL: "invalid_share_url"}


@pytest.mark.asyncio
async def test_public_config_flow_maps_unreachable_share_to_connection_error() -> None:
    flow = TigoConfigFlow()
    flow.hass = Mock()

    with patch(
        "custom_components.tigo.config_flow._validate_public",
        new=AsyncMock(side_effect=TigoApiError("offline")),
    ):
        result = await flow.async_step_public(
            {CONF_SHARE_URL: "https://ei.tigoenergy.com/p/example"}
        )

    assert result["type"] == "form"
    assert result["errors"] == {"base": "cannot_connect"}


def test_public_capabilities_only_register_supported_panel_metrics() -> None:
    assert _panel_metrics_for_capabilities(
        {"public_share": True, "panel_metrics": ["pin", "reclaimedPower"]}
    ) == ("pin", "reclaimedPower")
    assert "vin" in _panel_metrics_for_capabilities({})


@pytest.mark.asyncio
async def test_public_client_surfaces_retry_after_throttle() -> None:
    class Response:
        status = 429
        headers = {"Retry-After": "7"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def text(self) -> str:
            return "{}"

    class Session:
        def get(self, *_args, **_kwargs):
            return Response()

    client = TigoPublicClient(
        Session(), "https://ei.tigoenergy.com/p/example", min_request_interval=0
    )
    client.system_id = 87406
    client._wss_jwt = "public-token"

    with pytest.raises(TigoThrottleError) as raised:
        await client._request_json("/api/v4/data/aggregate")

    assert raised.value.status == 429
    assert raised.value.retry_after == 7.0


@pytest.mark.asyncio
async def test_public_coordinator_updates_panel_and_system_data(
    hass: HomeAssistant,
) -> None:
    entry = Mock(data={}, options={}, entry_id="public-test")
    client = Mock()
    client.get_system_layout = AsyncMock(
        return_value={
            "system": {
                "inverters": [
                    {
                        "id": 1,
                        "label": "Inverter 1",
                        "is_monitored": False,
                        "mppts": [
                            {
                                "id": "mppt",
                                "label": "MPPT",
                                "strings": [
                                    {
                                        "id": 2,
                                        "label": "String A",
                                        "panels": [
                                            {
                                                "object_id": 101,
                                                "serial": "101",
                                                "label": "A1",
                                                "type": "Tigo optimizer",
                                            },
                                            {
                                                "object_id": 102,
                                                "serial": "102",
                                                "label": "A2",
                                                "type": "Tigo optimizer",
                                            },
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ]
            }
        }
    )
    client.get_equipments = AsyncMock(
        return_value=[
            {
                "equipmentId": "A1",
                "equipmentType": "panel",
                "equipmentSerial": "101",
                "equipmentModel": "Tigo optimizer",
            },
            {
                "equipmentId": "A2",
                "equipmentType": "panel",
                "equipmentSerial": "102",
                "equipmentModel": "Tigo optimizer",
            },
        ]
    )
    client.get_capabilities = AsyncMock(return_value={"public_share": True})
    client.get_system_info = AsyncMock(return_value={})
    client.get_panel_summary = AsyncMock(
        return_value={
            "dataset": [
                {
                    "order": ["101", "102"],
                    "data": [{"t": "12:00", "d": [10, 20]}],
                }
            ],
            "lastData": "2026-09-18 12:00:00",
        }
    )
    client.get_agg_energy = AsyncMock(
        return_value={
            "dataset": {"101": 100, "102": 200},
            "dailyStats": {"total_agg_energy": 300},
        }
    )

    coordinator = TigoDataUpdateCoordinator(hass, entry, client, 87406)
    data = await coordinator._async_update_data()

    assert data["panels"]["A1"]["pin"] == 10
    assert data["panels"]["A2"]["pin"] == 20
    assert data["system"]["power_w"] == 30
    assert data["system"]["today_energy_kwh"] == 0.3
