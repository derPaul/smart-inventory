"""Summary sensors: item count, purchase value, current value, pending items."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from . import InventoryConfigEntry
from .const import DOMAIN, SIGNAL_INVENTORY_UPDATED

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class InventorySensorDescription(SensorEntityDescription):
    value_fn: Callable[[dict[str, Any]], Any]
    monetary: bool = False


SENSORS: tuple[InventorySensorDescription, ...] = (
    InventorySensorDescription(
        key="item_count",
        translation_key="item_count",
        icon="mdi:package-variant-closed",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d["count"],
    ),
    InventorySensorDescription(
        key="purchase_total",
        translation_key="purchase_total",
        icon="mdi:cash-register",
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        monetary=True,
        value_fn=lambda d: d["purchase_total"],
    ),
    InventorySensorDescription(
        key="current_total",
        translation_key="current_total",
        icon="mdi:cash-clock",
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        monetary=True,
        value_fn=lambda d: d["current_total"],
    ),
    InventorySensorDescription(
        key="pending",
        translation_key="pending",
        icon="mdi:inbox-arrow-down",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d["pending"],
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: InventoryConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    manager = entry.runtime_data
    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        config_entry=entry,
        name=DOMAIN,
        update_method=manager.async_stats,
        # Zeitwert changes over time, so refresh periodically as well.
        update_interval=timedelta(hours=1),
    )
    await coordinator.async_config_entry_first_refresh()

    async def _changed() -> None:
        await coordinator.async_refresh()

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_INVENTORY_UPDATED, _changed)
    )
    async_add_entities(
        InventorySensor(coordinator, entry, description) for description in SENSORS
    )


class InventorySensor(CoordinatorEntity[DataUpdateCoordinator], SensorEntity):
    _attr_has_entity_name = True
    entity_description: InventorySensorDescription

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        entry: InventoryConfigEntry,
        description: InventorySensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Smart Inventory",
            entry_type=DeviceEntryType.SERVICE,
        )
        if description.monetary:
            self._attr_native_unit_of_measurement = coordinator.hass.config.currency

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data)
