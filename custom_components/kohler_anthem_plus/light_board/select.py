"""A light board's role: what its button does (the board protocol §6.3).

``none`` leaves the fake bulb alone, ``mirror`` reports the real light to the hub, and
``shortcut`` turns a press into an event. A role change is live on the board, with no
reboot. The new role arrives on the stream; the dropdown never shows a value the board
has not reported.
"""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import BoardCoordinator
from .entity import BoardEntity
from .state import ROLES


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([BoardRoleSelect(entry.runtime_data)])


class BoardRoleSelect(BoardEntity, SelectEntity):
    _attr_name = "Role"
    _attr_translation_key = "role"
    _attr_icon = "mdi:gesture-tap-button"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: BoardCoordinator) -> None:
        super().__init__(coordinator, "role")
        self._attr_options = list(ROLES)

    @property
    def current_option(self) -> str | None:
        role = self.board.role
        return role if role in ROLES else None

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.set_settings(role=option)
