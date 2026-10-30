"""The base for a Zigbee board's entities: one entry for every board, one device per board.

Every board is in the one "Zigbee Anthema boards" entry, and each board is still its own
device, identified by ``board_<board id>``. The board is never merged with a Kohler device:
it is a Zigbee Anthema board (an M5Stack NanoC6), not Kohler's product, and it fails on its
own schedule. It is shown as connected via the Anthem Plus controller when exactly one is
loaded (``coordinator.hub_device_id``), with the device id, never the deprecated tuple.

A board's entities are made once per entry load and kept across the board's restarts, so
what they set on the device at creation can go stale: when a restart finds a new host,
``entry`` updates the device's ``configuration_url`` itself.
"""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import BoardCoordinator, hub_device_id
from .state import BoardState

_NO_STATE = BoardState({})


def configuration_url(coordinator: BoardCoordinator) -> str:
    """The link on the board's device card."""
    return f"http://{coordinator.host}"


class BoardEntity(CoordinatorEntity[BoardCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: BoardCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"board_{coordinator.board_id}_{key}"
        state = coordinator.data
        info = DeviceInfo(
            identifiers={coordinator.device_identifier},
            # The board's own name; the name in its row (its name at the claim) until
            # the first state.
            name=(state.name if state else None) or coordinator.board_name,
            manufacturer="Zigbee Anthema",
            model="Zigbee Anthema board",
            model_id="nanoc6",
            hw_version="M5Stack NanoC6",
            serial_number=coordinator.board_id,
            # Kept current by the coordinator. Set here too, for a first state that
            # arrived before the device existed.
            sw_version=state.fw if state else None,
            configuration_url=configuration_url(coordinator),
        )
        if coordinator.mac:
            info["connections"] = {(CONNECTION_NETWORK_MAC, dr.format_mac(coordinator.mac))}
        # Read once, at creation: a board set up before its account loads gets the link
        # when its entities are made again (the next start). Left out when there is none.
        via = hub_device_id(coordinator.hass)
        if via is not None:
            info["via_device_id"] = via
        self._attr_device_info = info

    @property
    def board(self) -> BoardState:
        """An empty state before the first one arrives. Home Assistant reads some
        properties even while an entity is unavailable."""
        return self.coordinator.data or _NO_STATE

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data is not None
