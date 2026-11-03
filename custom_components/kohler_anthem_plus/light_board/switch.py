"""A Zigbee board's Switch: the touchscreen's tap, as a switch an automation reads.

In Switch mode (the wire's role ``shortcut``) the board's light group is a button on the
touchscreen, not a light. A tap that turns the group on is a **press**: the board counts it
and holds it (``button`` in the board protocol §5), and this switch is on while it is held.
A tap on the touchscreen turns it on; a tap off turns it off. It is a switch, like a helper
boolean, so the device page's Automations offer "Switch turned on" and "turned off" with no
trigger of this integration's own.

Home Assistant never releases a press by itself in Switch mode. Turning the switch off
calls ``POST /button/release`` (§6.2), the board reports Off and the tile clears; the
touchscreen's own Off releases it too. ``released_by`` says which: ``api`` or ``zigbee``.
Either way the switch follows the board's ``button`` change on the stream and never sets
its own state. Its attributes are ``press`` and ``released_by`` only, no brightness or
colour.

Turning it on from Home Assistant does nothing: a press is the touchscreen's, and nothing
on the board makes one. It is quiet rather than an error, so an area's "turn on", a scene or
the HomeKit bridge does not fail because this switch is among its targets. Outside Switch
mode the switch is unavailable rather than off: in Button mode the Button carries the tap,
and in Light or None mode the board holds no press.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import BoardCoordinator
from .entity import BoardEntity
from .entry import MODE_SWITCH, board_mode
from .mapping import press_attributes

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    def add(coordinator: BoardCoordinator) -> None:
        async_add_entities([BoardShortcutSwitch(coordinator)])

    entry.runtime_data.async_register_platform(Platform.SWITCH, add)


class BoardShortcutSwitch(BoardEntity, SwitchEntity):
    _attr_name = "Switch"
    _attr_translation_key = "shortcut"
    _attr_icon = "mdi:toggle-switch-outline"

    def __init__(self, coordinator: BoardCoordinator) -> None:
        super().__init__(coordinator, "shortcut")

    @property
    def available(self) -> bool:
        # Read from the current state and the entry's mode, so a role or mode change shows
        # at once.
        entry, board_id = self.coordinator.config_entry, self.coordinator.board_id
        if board_mode(entry, board_id) != MODE_SWITCH:  # GUARD:mode
            return False
        return super().available and self.board.role == "shortcut"  # GUARD:role

    @callback
    def _handle_coordinator_update(self) -> None:
        """A fresh context before every coordinator-driven write. An entity's writes reuse
        its last context for a few seconds, so without this an attribute or availability
        change (a mode change, the board dropping off Wi-Fi) would be filed as a child of
        whatever last acted on the switch."""
        self.async_set_context(Context())
        super()._handle_coordinator_update()

    @property
    def is_on(self) -> bool:
        """Held, from the board. No ``button`` object, or a value of the wrong type,
        reads as off."""
        return self.board.held is True

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return press_attributes(self.board.button)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Nothing: only the touchscreen presses. The state stays as the board says."""
        _LOGGER.debug(
            "Zigbee board %s: a press comes from the touchscreen; turning on does nothing",
            self.coordinator.board_name,
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Release the press. The switch turns off when the board's ``button`` change
        arrives on the stream, not here."""
        released = await self.coordinator.command(
            self.coordinator.api.button_release,
            errors={"wrong_role": "is not in Switch or Button mode"},
        )
        if not released:
            # ``no_press``: the touchscreen released it first.
            _LOGGER.debug(
                "Zigbee board %s: the press was already released",
                self.coordinator.board_name,
            )
