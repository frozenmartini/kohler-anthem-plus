"""A Zigbee board's Zigbee link: whether it has joined the hub's network."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import BoardCoordinator
from .entity import BoardEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    def add(coordinator: BoardCoordinator) -> None:
        async_add_entities([BoardZigbeeJoined(coordinator)])

    entry.runtime_data.async_register_platform(Platform.BINARY_SENSOR, add)


class BoardZigbeeJoined(BoardEntity, BinarySensorEntity):
    _attr_name = "Zigbee joined"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, coordinator: BoardCoordinator) -> None:
        super().__init__(coordinator, "zigbee_joined")

    @property
    def is_on(self) -> bool | None:
        return self.board.joined
