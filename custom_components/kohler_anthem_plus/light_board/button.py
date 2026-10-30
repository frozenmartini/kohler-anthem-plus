"""A Zigbee board's buttons: identify it, pair it with Anthem+, restart it, and the Button.

**Button** is the touchscreen's tap in Button mode (the wire's role ``shortcut``): a tap
on the touchscreen presses it, so an automation triggers on "Button pressed", and the
board's tile clears by itself once those automations have run. Its ``released_by`` reads
``finished`` then. A press from Home Assistant runs the same automations and does nothing
on the board. It is unavailable outside Button mode, and absent on a Home Assistant before
2026.7 (Button mode needs the "Button pressed" trigger).

**Pair with Anthem+** starts the board's Zigbee steering now. Press Add on the hub's own
web page first: the board joins only inside the hub's pairing window. The join arrives
on the stream as the Zigbee joined sensor.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import logging
from typing import Any

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import BoardApi
from .coordinator import BoardCoordinator
from .entity import BoardEntity
from .entry import MODE_BUTTON, board_mode, button_supported
from .mapping import press_attributes
from .state import BoardState

_LOGGER = logging.getLogger(__name__)

IDENTIFY_SECONDS = 30

# The colour the controller's own web page shows each light group in. Identify lights the
# board in its group's colour, so it can be told from the others on the same page.
GROUP_COLOURS = {"0x000A": "0000FF", "0x000B": "FF00FF", "0x000C": "FFFF00"}


async def _identify(api: BoardApi, state: BoardState) -> None:
    """Identify in the board's group colour; no colour when the group is unknown."""
    group = (state.group or "").lower()
    rgb = next((c for g, c in GROUP_COLOURS.items() if g.lower() == group), None)
    await api.identify(IDENTIFY_SECONDS, rgb=rgb)


@dataclass(frozen=True, kw_only=True)
class BoardButtonDescription(ButtonEntityDescription):
    press: Callable[[BoardApi, BoardState], Awaitable[None]]


BUTTONS = (
    BoardButtonDescription(
        key="identify",
        name="Identify",
        icon="mdi:led-on",
        press=_identify,
    ),
    BoardButtonDescription(
        key="pair",
        name="Pair with Anthem+",
        icon="mdi:zigbee",
        entity_category=EntityCategory.CONFIG,
        press=lambda api, _state: api.zigbee_pair(),
    ),
    BoardButtonDescription(
        key="reboot",
        name="Restart",
        device_class=ButtonDeviceClass.RESTART,
        entity_category=EntityCategory.CONFIG,
        press=lambda api, _state: api.reboot(),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    def add(coordinator: BoardCoordinator) -> None:
        async_add_entities(BoardButton(coordinator, d) for d in BUTTONS)
        # Button mode needs the "Button pressed" trigger without a Labs flag (Core 2026.7); on
        # an older Core the board has no Button entity at all, and the Mode offers no Button.
        if button_supported():
            async_add_entities([BoardShortcutButton(coordinator)])

    entry.runtime_data.async_register_platform(Platform.BUTTON, add)


class BoardButton(BoardEntity, ButtonEntity):
    entity_description: BoardButtonDescription

    def __init__(
        self, coordinator: BoardCoordinator, description: BoardButtonDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    async def async_press(self) -> None:
        await self.coordinator.command(
            lambda: self.entity_description.press(self.coordinator.api, self.board)
        )


class BoardShortcutButton(BoardEntity, ButtonEntity):
    """The touchscreen's tap in Button mode.

    ``shortcut.Shortcut`` presses it through ``button.press`` with the tap's own context,
    so the automations it starts are children of the press and can be judged; a press from
    Home Assistant goes through the same ``async_press``, which has no way, and no need, to
    tell the two apart.
    """

    _attr_name = "Button"
    _attr_translation_key = "button"
    _attr_icon = "mdi:gesture-tap"

    def __init__(self, coordinator: BoardCoordinator) -> None:
        super().__init__(coordinator, "button")

    @property
    def available(self) -> bool:
        # Read from the current state and the entry's mode, so a role or mode change shows
        # at once.
        entry, board_id = self.coordinator.config_entry, self.coordinator.board_id
        if board_mode(entry, board_id) != MODE_BUTTON:  # GUARD:mode
            return False
        return super().available and self.board.role == "shortcut"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """``press`` and ``released_by``. ``released_by`` reads ``finished`` when the last
        release was ``Shortcut``'s, after the press's automations had run: that press is
        the board's current one and it is no longer held. Otherwise the board's own word
        (``api``, ``zigbee``; ``timeout``, ``ha``, ``hub`` from older firmware)."""
        data = dict(press_attributes(self.board.button))
        shortcut = self.coordinator.shortcut
        if shortcut is not None:
            finished = shortcut.finished_press
            if (
                finished is not None
                and finished == self.board.press
                and self.board.held is not True
            ):
                data["released_by"] = "finished"
        return data

    async def async_press(self) -> None:
        """Nothing on the board. Core has already written the press, which is what starts
        the automations; after a tap, ``Shortcut`` releases the board's press once they
        have run."""
        _LOGGER.debug(
            "Zigbee board %s: a press from Home Assistant runs the automations; "
            "the board is not told",
            self.coordinator.board_name,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # On the coordinator first, also while a restart has no Shortcut: the restart
        # attaches its new Shortcut to whatever is here then (a rename re-adds the entity).
        self.coordinator.button_id = self.entity_id
        shortcut = self.coordinator.shortcut
        if shortcut is not None:
            shortcut.attach_button(self.entity_id)

    async def async_will_remove_from_hass(self) -> None:
        self.coordinator.button_id = None
        shortcut = self.coordinator.shortcut
        if shortcut is not None:
            shortcut.detach_button()
        await super().async_will_remove_from_hass()

    @callback
    def _handle_coordinator_update(self) -> None:
        """A fresh context before every coordinator-driven write. An entity's writes reuse
        its last context for a few seconds, so without this an attribute or availability
        change (a mode change, the board dropping off Wi-Fi) would become a child of the
        press and be judged with it."""
        self.async_set_context(Context())
        super()._handle_coordinator_update()
