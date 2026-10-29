"""A Zigbee board's Mode: what its button does (the board protocol §6.3).

* **None** leaves the fake bulb alone (the wire's role ``none``).
* **Light** reports the real light to the hub (role ``mirror``).
* **Switch** and **Button** turn a press into an event (both are the wire's role
  ``shortcut``); the board cannot tell them apart. Which of the two is Home Assistant's own
  choice, kept in the entry's options: stored here when the board leaves None or Light, and
  by ``Shortcut.async_set_mode`` when it is already a Switch or a Button, which also
  releases a press that is held when the mode changes. Button needs Core 2026.7 or later
  and is not offered before it.

A role change is live on the board, with no reboot. The new role arrives on the stream; the
dropdown never shows a value the board has not reported.
"""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import BoardCoordinator
from .entity import BoardEntity
from .entry import MODE_BUTTON, OPT_MODE, board_mode, button_supported
from .state import MODES

# The wire's role for each Mode that is not a Switch or a Button.
_ROLE_OF_MODE = {"none": "none", "light": "mirror"}
_ROLE_OF_READING = {role: mode for mode, role in _ROLE_OF_MODE.items()}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([BoardRoleSelect(entry.runtime_data)])


class BoardRoleSelect(BoardEntity, SelectEntity):
    _attr_name = "Mode"
    _attr_translation_key = "role"
    _attr_icon = "mdi:gesture-tap-button"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: BoardCoordinator) -> None:
        super().__init__(coordinator, "role")
        self._attr_options = [
            mode for mode in MODES if mode != MODE_BUTTON or button_supported()
        ]

    @property
    def current_option(self) -> str | None:
        role = self.board.role
        if role == "shortcut":
            return board_mode(self.coordinator.config_entry)
        return _ROLE_OF_READING.get(role)

    async def async_select_option(self, option: str) -> None:
        if option == MODE_BUTTON and not button_supported():
            # Not offered; Core's service validation refuses it first, so only a direct call gets here.
            raise HomeAssistantError("Button mode needs Home Assistant 2026.7 or later")
        if option in _ROLE_OF_MODE:
            # Another role: the board clears a held press itself, and the stored mode is
            # left as it was.
            await self.coordinator.set_settings(role=_ROLE_OF_MODE[option])
            return
        if self.board.role != "shortcut":
            # The mode is stored before the role is written, so the role's arrival on the
            # stream already reads it; a refused write puts the options back. No press is
            # held outside the role, so there is nothing to release.
            entry = self.coordinator.config_entry
            before = entry.options
            if option != self.coordinator.shortcut.mode:
                self.hass.config_entries.async_update_entry(
                    entry, options={**before, OPT_MODE: option}
                )
            try:
                await self.coordinator.set_settings(role="shortcut")
            except HomeAssistantError:
                self.hass.config_entries.async_update_entry(entry, options=dict(before))
                raise
            self.coordinator.async_update_listeners()
            return
        # Releases a press that is held, stores the mode and refreshes the entities.
        await self.coordinator.shortcut.async_set_mode(option)
