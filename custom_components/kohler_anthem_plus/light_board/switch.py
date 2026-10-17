"""A light board's Shortcut switch: the touchscreen's tap, as a switch an automation reads.

In role ``shortcut`` the board's light group is a button on the touchscreen, not a light.
A tap that turns the group on is a **press**: the board counts it and holds it (``button``
in the board protocol §5), and this switch is on while it is held. It is a switch, like a
helper boolean, so the device page's Automations offer "Shortcut turned on" and "turned
off" with no trigger of this integration's own.

A press ends in one of two ways. **Home Assistant releases it**: turning the switch off
calls ``POST /button/release`` (§6.2), the board reports Off and the tile clears; an
automation does this when it has finished. **The board releases it**: the touchscreen's own
Off, or the board's timeout (*Release after*). ``released_by`` says which. Either way the
switch follows the board's ``button`` change on the stream and never sets its own state.

Turning it on from Home Assistant does nothing: a press is the touchscreen's, and nothing
on the board makes one. It is quiet rather than an error, so an area's "turn on", a scene or
the HomeKit bridge does not fail because this switch is among its targets. Outside role
``shortcut`` the board holds no press, so the switch is unavailable rather than off.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import BoardCoordinator
from .entity import BoardEntity
from .mapping import press_attributes

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([BoardShortcutSwitch(entry.runtime_data)])


class BoardShortcutSwitch(BoardEntity, SwitchEntity):
    _attr_name = "Shortcut"
    _attr_translation_key = "shortcut"
    _attr_icon = "mdi:gesture-tap"

    def __init__(self, coordinator: BoardCoordinator) -> None:
        super().__init__(coordinator, "shortcut")

    @property
    def available(self) -> bool:
        # Read from the current state, so a role change shows at once.
        return super().available and self.board.role == "shortcut"  # GUARD:role

    @property
    def is_on(self) -> bool:
        """Held, from the board. No ``button`` object, or a value of the wrong type,
        reads as off."""
        return self.board.held is True

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return press_attributes(self.board.button, self.board.hub)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Nothing: only the touchscreen presses. The state stays as the board says."""
        _LOGGER.debug(
            "Light board %s: a press comes from the touchscreen; turning on does nothing",
            self.coordinator.board_name,
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Release the press. The switch turns off when the board's ``button`` change
        arrives on the stream, not here."""
        released = await self.coordinator.command(
            self.coordinator.api.button_release,
            errors={"wrong_role": "is not in the Shortcut role"},
        )
        if not released:
            # ``no_press``: the touchscreen or the board's timeout released it first.
            _LOGGER.debug(
                "Light board %s: the press was already released",
                self.coordinator.board_name,
            )
