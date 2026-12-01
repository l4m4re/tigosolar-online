"""Tests for the Tigo public-share backend."""

from collections.abc import Iterable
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
    DOMAIN,
)
from custom_components.tigo.coordinator import TigoDataUpdateCoordinator, _EnergyState
from custom_components.tigo.sensor import (
    _panel_metrics_for_capabilities,
    _TigoEnergyStoredData,
    TigoPanelEnergy,
    TigoSystemProduction,
    async_setup_entry as async_setup_sensor_entry,
)
from custom_components.tigo.topology import InverterMeta, PanelMeta, Topology
from pytest_homeassistant.common import MockConfigEntry, MockEntityPlatform

from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.restore_state import (
    RestoredExtraData,
    StoredState,
    async_get as async_get_restore_state,
    async_load as async_load_restore_state,
)
from homeassistant.util import dt as dt_util


@pytest.mark.parametrize(
    (
        "lifetime_kwh",
        "previous_today_kwh",
        "previous_day",
        "current_today_wh",
        "expected_kwh",
    ),
    [
        pytest.param(5000, 0.2, "2026-11-30", 300, 5000.1, id="same-day-delta"),
        pytest.param(250, 1.4, "2026-11-29", 50, 250.05, id="new-day"),
        pytest.param(5000, None, None, 300, 5000, id="legacy-state-without-metadata"),
    ],
)
def test_energy_state_restores_after_initial_refresh(
    lifetime_kwh: float,
    previous_today_kwh: float | None,
    previous_day: str | None,
    current_today_wh: float,
    expected_kwh: float,
) -> None:
    """Restore lifetime energy after a daily reading was already fetched."""
    energy = _EnergyState(cumulative_wh=current_today_wh, d_prev=current_today_wh)

    energy.restore_lifetime(
        lifetime_kwh,
        previous_today_kwh,
        previous_day,
        "2026-11-30",
    )

    assert energy.lifetime_kwh == expected_kwh
    assert energy.today_kwh == current_today_wh / 1000
    energy.apply(current_today_wh + 50)
    assert energy.lifetime_kwh == pytest.approx(expected_kwh + 0.05)


def test_tigo_energy_restore_data_keeps_daily_baseline() -> None:
    """Persist sensor state with its daily energy restoration context."""
    stored = _TigoEnergyStoredData(5000.1, "kWh", 0.3, "2026-11-30")

    assert stored.as_dict() == {
        "native_value": 5000.1,
        "native_unit_of_measurement": "kWh",
        "today_kwh": 0.3,
        "day": "2026-11-30",
    }


@pytest.mark.asyncio
async def test_energy_entities_restore_after_first_coordinator_refresh(
    hass: HomeAssistant,
) -> None:
    """Restore system and panel counters before their initial HA state write."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id="tigo-87406")
    entry.add_to_hass(hass)
    coordinator = TigoDataUpdateCoordinator(hass, entry, Mock(), 87406)
    meta = PanelMeta(
        index=0,
        equipment_id="A1",
        serial="101",
        model="TS4-A-O",
        object_id="101",
        label="A1",
        inverter_label="Inverter 1",
        mppt_label="MPPT 1",
        string_label="String A",
        inverter_id=1,
        string_id=2,
    )
    coordinator.topology = Topology(inverters=[], panels=[meta])
    coordinator._meta.current_date = "2026-11-30"
    coordinator._sys_energy = _EnergyState(cumulative_wh=300, d_prev=300)
    coordinator._panel_energy["101"] = _EnergyState(cumulative_wh=250, d_prev=250)
    coordinator.data = coordinator._build_result()

    system_sensor = TigoSystemProduction(coordinator, 87406)
    panel_sensor = TigoPanelEnergy(
        coordinator,
        meta,
        {"identifiers": {(DOMAIN, "101")}, "name": "Panel A1"},
    )
    registry = er.async_get(hass)
    restore_state = async_get_restore_state(hass)
    await async_load_restore_state(hass, load_empty=True)
    for sensor, lifetime_kwh, today_kwh, object_id in (
        (system_sensor, 5000.0, 0.2, "system-production"),
        (panel_sensor, 2000.0, 0.1, "panel-energy"),
    ):
        registry_entry = registry.async_get_or_create(
            "sensor",
            DOMAIN,
            sensor.unique_id,
            config_entry=entry,
            suggested_object_id=object_id,
        )
        extra_data = _TigoEnergyStoredData(lifetime_kwh, "kWh", today_kwh, "2026-11-30")
        restore_state.last_states_by_entity_registry_id[registry_entry.id] = (
            StoredState(
                State(registry_entry.entity_id, str(lifetime_kwh)),
                RestoredExtraData(extra_data.as_dict()),
                dt_util.utcnow(),
                registry_entry.id,
            )
        )

    platform = MockEntityPlatform(hass, domain="sensor", platform_name=DOMAIN)
    platform.config_entry = entry
    await platform.async_add_entities([system_sensor, panel_sensor])

    assert coordinator.data["system"]["lifetime_energy_kwh"] == 5000.1
    assert coordinator.data["panels"]["A1"]["energy_kwh_lifetime"] == 2000.15
    assert hass.states.get(system_sensor.entity_id).state == "5000.1"
    assert hass.states.get(panel_sensor.entity_id).state == "2000.15"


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
async def test_public_share_system_power_includes_reclaimed_power(
    hass: HomeAssistant,
) -> None:
    """Aggregate public-share power must include both exposed panel series."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id="tigo-87406")
    entry.add_to_hass(hass)
    coordinator = TigoDataUpdateCoordinator(
        hass, entry, Mock(), 87406
    )
    coordinator.topology = Topology(
        inverters=[],
        panels=[
            PanelMeta(
                index=0,
                equipment_id="A1",
                serial="101",
                model="TS4-A-O",
                object_id="101",
                label="A1",
                inverter_label="Inverter 1",
                mppt_label="MPPT 1",
                string_label="String A",
                inverter_id=1,
                string_id=2,
            )
        ],
    )
    coordinator._panel_vals["A1"] = {"pin": 48.38, "reclaimedPower": 1.62}

    assert coordinator._build_result()["system"]["power_w"] == 50.0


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
async def test_sensor_devices_use_registry_ids_for_parent_links(
    hass: HomeAssistant,
) -> None:
    """Panel device metadata references the registered inverter ID."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id="tigo-87406")
    entry.add_to_hass(hass)
    topology = Topology(
        inverters=[InverterMeta(inverter_id=1, label="Inverter 1", is_monitored=True)],
        panels=[
            PanelMeta(
                index=0,
                equipment_id="A1",
                serial="101",
                model="TS4-A-O",
                object_id="101",
                label="A1",
                inverter_label="Inverter 1",
                mppt_label="MPPT 1",
                string_label="String A",
                inverter_id=1,
                string_id=2,
            )
        ],
    )
    hass.data[DOMAIN] = {
        entry.entry_id: {
            "coordinator": Mock(
                topology=topology,
                data={
                    "meta": {
                        "capabilities": {
                            "public_share": True,
                            "panel_metrics": ["pin"],
                        }
                    }
                },
            ),
            "system_id": 87406,
        }
    }
    entities: list[Entity] = []

    def add_entities(
        new_entities: Iterable[Entity], update_before_add: bool = False
    ) -> None:
        entities.extend(new_entities)

    await async_setup_sensor_entry(hass, entry, add_entities)

    registry = dr.async_get(hass)
    system = registry.async_get_device_by_identifier((DOMAIN, "87406"), entry.entry_id)
    inverter = registry.async_get_device_by_identifier(
        (DOMAIN, "inv_1"), entry.entry_id
    )
    assert system is not None
    assert inverter is not None
    assert inverter.via_device_id == system.id

    panel = next(entity for entity in entities if entity.unique_id == "tigo_101_power")
    assert panel.device_info is not None
    assert panel.device_info["via_device_id"] == inverter.id
    assert "via_device" not in panel.device_info
    panel_device = registry.async_get_or_create(
        config_entry_id=entry.entry_id, **panel.device_info
    )
    assert panel_device.via_device_id == inverter.id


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

    coordinator.data = data
    coordinator.restore_system_energy(5000, 0.2, data["meta"]["date"])

    assert coordinator.data["system"]["lifetime_energy_kwh"] == 5000.1
