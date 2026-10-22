"""A light board's buttons: identify it, pair it with Anthem+, restart it.

**Pair with Anthem+** starts the board's Zigbee steering now. Press Add on the hub's own
web page first: the board joins only inside the hub's pairing window. The join arrives
on the stream as the Zigbee joined sensor.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import BoardApi
from .coordinator import BoardCoordinator
from .entity import BoardEntity
from .state import BoardState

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
    coordinator: BoardCoordinator = entry.runtime_data
    async_add_entities(BoardButton(coordinator, d) for d in BUTTONS)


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
