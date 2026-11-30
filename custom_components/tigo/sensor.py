"""Tigo sensor entities (v4 data model).

Device tree: System -> Inverter -> String -> Panel (device parent chain).
Unmonitored inverters get a device for organization but no sensors.

Default per-panel entities: Power + Energy. Voltage/Current/RSSI are created
only when enabled in options (the coordinator also only fetches those then).

Energy sensors are RestoreSensor: on startup they seed the coordinator's
monotonic accumulator from their last known value so the Energy Dashboard
``total_increasing`` series survives restarts.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from math import isfinite
from typing import Any, override

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorExtraStoredData,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN,
    METRIC_IIN,
    METRIC_PIN,
    METRIC_RECLAIMED,
    METRIC_RSSI,
    METRIC_VIN,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class _TigoEnergyStoredData(SensorExtraStoredData):
    """Persist daily energy context alongside the restored lifetime counter."""

    today_kwh: float | None
    day: str | None

    @override
    def as_dict(self) -> dict[str, Any]:
        """Serialize sensor and daily-counter restore data."""
        return super().as_dict() | {"today_kwh": self.today_kwh, "day": self.day}


def _restored_daily_data(
    extra_data: ExtraStoredData | None,
) -> tuple[float | None, str | None]:
    """Extract a valid saved daily counter and date, if present."""
    if extra_data is None:
        return None, None
    data = extra_data.as_dict()
    today = data.get("today_kwh")
    day = data.get("day")
    try:
        today_kwh = float(today) if today is not None else None
    except TypeError, ValueError:
        today_kwh = None
    if today_kwh is not None and (not isfinite(today_kwh) or today_kwh < 0):
        today_kwh = None
    return today_kwh, day if isinstance(day, str) else None


def _restored_lifetime(sensor_data: SensorExtraStoredData | None) -> float | None:
    """Extract a valid saved lifetime counter, if present."""
    if sensor_data is None or sensor_data.native_value is None:
        return None
    try:
        lifetime_kwh = float(sensor_data.native_value)
    except TypeError, ValueError:
        return None
    if not isfinite(lifetime_kwh) or lifetime_kwh < 0:
        return None
    return lifetime_kwh


# metric -> (suffix, name, unit, device_class, opt-in)
PANEL_METRICS = {
    METRIC_PIN: ("power", "Power", UnitOfPower.WATT, SensorDeviceClass.POWER, False),
    METRIC_VIN: (
        "voltage",
        "Voltage",
        UnitOfElectricPotential.VOLT,
        SensorDeviceClass.VOLTAGE,
        True,
    ),
    METRIC_IIN: (
        "current",
        "Current",
        UnitOfElectricCurrent.AMPERE,
        SensorDeviceClass.CURRENT,
        True,
    ),
    METRIC_RSSI: (
        "rssi",
        "Signal Strength",
        SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        None,
        True,
    ),
    METRIC_RECLAIMED: (
        "reclaimed",
        "Reclaimed Power",
        UnitOfPower.WATT,
        SensorDeviceClass.POWER,
        True,
    ),
}


def _panel_metrics_for_capabilities(capabilities: dict) -> tuple[str, ...]:
    """Return panel metrics that the selected backend actually provides."""
    if not capabilities.get("public_share"):
        return tuple(PANEL_METRICS)
    supported = set(capabilities.get("panel_metrics", ()))
    return tuple(metric for metric in PANEL_METRICS if metric in supported)


def _sys_device(system_id) -> dict:
    return {
        "identifiers": {(DOMAIN, str(system_id))},
        "name": f"System {system_id}",
        "manufacturer": "Tigo",
        "model": "System",
    }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator = data["coordinator"]
    system_id = data["system_id"]
    topo = coordinator.topology
    capabilities = (coordinator.data or {}).get("meta", {}).get("capabilities", {})
    available_metrics = _panel_metrics_for_capabilities(capabilities)

    entities: list[SensorEntity] = [
        TigoSystemPower(coordinator, system_id),
        TigoSystemProductionToday(coordinator, system_id),
        TigoSystemProduction(coordinator, system_id),
    ]

    # Inverter devices (incl. unmonitored: organization only, no sensors).
    device_registry = dr.async_get(hass)
    system_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, **_sys_device(system_id)
    )

    # Register parents first so each child can reference a resolved registry ID.
    inverter_device_ids: dict[object, str] = {}
    for inv in topo.inverters if topo else []:
        inverter_device = device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, f"inv_{inv.inverter_id}")},
            name=inv.label,
            manufacturer="Tigo",
            model="Inverter" + ("" if inv.is_monitored else " (unmonitored)"),
            via_device_id=system_device.id,
        )
        inverter_device_ids[inv.inverter_id] = inverter_device.id

    for meta in topo.panels if topo else []:
        device = {
            "identifiers": {(DOMAIN, str(meta.object_id or meta.equipment_id))},
            "name": f"Panel {meta.label}",
            "manufacturer": "Tigo",
            "model": meta.model,
            "via_device_id": inverter_device_ids.get(
                meta.inverter_id, system_device.id
            ),
            "suggested_area": meta.string_label,
        }
        for metric in available_metrics:
            suffix, mname, unit, dclass, optin = PANEL_METRICS[metric]
            enabled_default = not optin or (
                capabilities.get("public_share") is True and metric == METRIC_RECLAIMED
            )
            entities.append(
                TigoPanelSensor(
                    coordinator,
                    meta,
                    metric,
                    suffix,
                    mname,
                    unit,
                    dclass,
                    device,
                    enabled_default=enabled_default,
                )
            )
        if meta.object_id:
            entities.append(TigoPanelEnergy(coordinator, meta, device))

    _LOGGER.debug("Adding %d Tigo entities", len(entities))
    async_add_entities(entities)


class _Base(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, system_id) -> None:
        super().__init__(coordinator)
        self._system_id = system_id


class TigoSystemPower(_Base):
    _attr_name = "Current Power"
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, system_id) -> None:
        super().__init__(coordinator, system_id)
        self._attr_unique_id = f"tigo_{system_id}_current_power"
        self._attr_device_info = _sys_device(system_id)

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("system", {}).get("power_w")


class TigoSystemProductionToday(_Base):
    _attr_name = "Production Today"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, coordinator, system_id) -> None:
        super().__init__(coordinator, system_id)
        self._attr_unique_id = f"tigo_{system_id}_production_today"
        self._attr_device_info = _sys_device(system_id)

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("system", {}).get("today_energy_kwh")


class TigoSystemProduction(_Base, RestoreSensor):
    """Monotonic lifetime kWh -> the Energy Dashboard 'Solar production' source."""

    _attr_name = "Production"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator, system_id) -> None:
        super().__init__(coordinator, system_id)
        self._attr_unique_id = f"tigo_{system_id}_production"
        self._attr_device_info = _sys_device(system_id)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        lifetime_kwh = _restored_lifetime(await self.async_get_last_sensor_data())
        if lifetime_kwh is not None:
            today_kwh, day = _restored_daily_data(
                await self.async_get_last_extra_data()
            )
            self.coordinator.restore_system_energy(lifetime_kwh, today_kwh, day)

    @property
    @override
    def extra_restore_state_data(self) -> _TigoEnergyStoredData:
        system = (self.coordinator.data or {}).get("system", {})
        return _TigoEnergyStoredData(
            self.native_value,
            self._attr_native_unit_of_measurement,
            system.get("today_energy_kwh"),
            (self.coordinator.data or {}).get("meta", {}).get("date"),
        )

    @property
    def native_value(self):
        return (
            (self.coordinator.data or {}).get("system", {}).get("lifetime_energy_kwh")
        )


class TigoPanelSensor(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator,
        meta,
        metric,
        suffix,
        name,
        unit,
        dclass,
        device,
        enabled_default: bool = True,
    ) -> None:
        super().__init__(coordinator)
        self._meta = meta
        self._metric = metric
        self._attr_name = name
        # Preserve history continuity with the v1 unique_id scheme where
        # possible: tigo_{object_id}_{param}.
        base = meta.object_id or meta.equipment_id
        self._attr_unique_id = f"tigo_{base}_{suffix}"
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = dclass
        self._attr_device_info = device
        self._attr_entity_registry_enabled_default = enabled_default
        if metric == METRIC_RSSI:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        panels = (self.coordinator.data or {}).get("panels", {})
        return panels.get(self._meta.equipment_id, {}).get(self._metric)

    @property
    def extra_state_attributes(self):
        return {
            "equipment_id": self._meta.equipment_id,
            "serial": self._meta.serial,
            "model": self._meta.model,
            "inverter": self._meta.inverter_label,
            "string": self._meta.string_label,
            "full_label": self._meta.full_label,
        }


class TigoPanelEnergy(CoordinatorEntity, RestoreSensor):
    _attr_has_entity_name = True
    _attr_name = "Energy"
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator, meta, device) -> None:
        super().__init__(coordinator)
        self._meta = meta
        self._attr_unique_id = f"tigo_{meta.object_id}_energy"
        self._attr_device_info = device

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        lifetime_kwh = _restored_lifetime(await self.async_get_last_sensor_data())
        if lifetime_kwh is not None:
            today_kwh, day = _restored_daily_data(
                await self.async_get_last_extra_data()
            )
            self.coordinator.restore_panel_energy(
                self._meta.object_id, lifetime_kwh, today_kwh, day
            )

    @property
    @override
    def extra_restore_state_data(self) -> _TigoEnergyStoredData:
        panels = (self.coordinator.data or {}).get("panels", {})
        panel = panels.get(self._meta.equipment_id, {})
        return _TigoEnergyStoredData(
            self.native_value,
            self._attr_native_unit_of_measurement,
            panel.get("energy_kwh_today"),
            (self.coordinator.data or {}).get("meta", {}).get("date"),
        )

    @property
    def native_value(self):
        panels = (self.coordinator.data or {}).get("panels", {})
        return panels.get(self._meta.equipment_id, {}).get("energy_kwh_lifetime")
