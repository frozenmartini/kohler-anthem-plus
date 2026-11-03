"""A Zigbee board's diagnostics: its Zigbee address, when the hub last spoke to it, and
its Wi-Fi link."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    Platform,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import BoardCoordinator
from .entity import BoardEntity
from .state import BoardState


@dataclass(frozen=True, kw_only=True)
class BoardSensorDescription(SensorEntityDescription):
    value: Callable[[BoardState], str | int | None]


SENSORS = (
    BoardSensorDescription(
        key="zigbee_short",
        name="Zigbee address",
        icon="mdi:zigbee",
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda s: s.short,
    ),
    # Seconds since the last frame from the hub: the board's watchdog view.
    BoardSensorDescription(
        key="hub_last_seen",
        name="Anthem+ last seen",
        icon="mdi:timer-sand",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda s: s.last_rx_s,
    ),
    BoardSensorDescription(
        key="wifi_signal",
        name="Wi-Fi signal",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value=lambda s: s.rssi,
    ),
    BoardSensorDescription(
        key="ip_address",
        name="IP address",
        icon="mdi:ip-network",
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda s: s.ip,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    def add(coordinator: BoardCoordinator) -> None:
        async_add_entities(BoardSensor(coordinator, d) for d in SENSORS)

    entry.runtime_data.async_register_platform(Platform.SENSOR, add)


class BoardSensor(BoardEntity, SensorEntity):
    entity_description: BoardSensorDescription

    def __init__(
        self, coordinator: BoardCoordinator, description: BoardSensorDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> str | int | None:
        return self.entity_description.value(self.board)
