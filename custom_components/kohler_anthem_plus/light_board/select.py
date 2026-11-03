"""A Zigbee board's Mode: what its button does (the board protocol §6.3).

* **None** leaves the fake bulb alone (the wire's role ``none``).
* **Light** reports the real light to the hub (role ``mirror``).
* **Switch** and **Button** turn a press into an event (both are the wire's role
  ``shortcut``); the board cannot tell them apart. Which of the two is Home Assistant's own
  choice, kept in this board's entry options: stored here when the board leaves None or Light, and
  by ``Shortcut.async_set_mode`` when it is already a Switch or a Button, which also
  releases a press that is held when the mode changes. Button needs Core 2026.7 or later
  and is not offered before it.

A role change is live on the board, with no reboot. The new role arrives on the stream; the
dropdown never shows a value the board has not reported.
"""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import _COMMAND_ERRORS, BoardCoordinator
from .entity import BoardEntity
from . import store
from .entry import MODE_BUTTON, board_mode, button_supported
from .store import OPT_MODE, with_board_option
from .state import MODES

# The wire's role for each Mode that is not a Switch or a Button.
_ROLE_OF_MODE = {"none": "none", "light": "mirror"}
_ROLE_OF_READING = {role: mode for mode, role in _ROLE_OF_MODE.items()}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    def add(coordinator: BoardCoordinator) -> None:
        async_add_entities([BoardRoleSelect(coordinator)])

    entry.runtime_data.async_register_platform(Platform.SELECT, add)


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
            return board_mode(self.coordinator.config_entry, self.coordinator.board_id)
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
            shortcut = self._shortcut()
            entry = self.coordinator.config_entry
            board_id = self.coordinator.board_id
            before = store.board_options(entry, board_id).get(OPT_MODE)
            shape = store.options_shape(entry.options, board_id)
            if option != shortcut.mode:
                self.hass.config_entries.async_update_entry(
                    entry,
                    options=with_board_option(entry.options, board_id, OPT_MODE, option),
                )
            try:
                await self.coordinator.set_settings(role="shortcut")
            except HomeAssistantError:
                # Put back only this board's mode; another board's change meanwhile stays.
                self._restore_mode(before, shape)
                raise
            self.coordinator.async_update_listeners()
            return
        # Releases a press that is held, stores the mode and refreshes the entities.
        await self._shortcut().async_set_mode(option)

    def _shortcut(self):
        """The board's Button judge. It is ``None`` while this board restarts (a Configure
        save, a moved board, a reauth): the stream is stopped and the board answers nothing,
        so a pick is refused in the words of a board that is not answering, and nothing is
        stored or sent."""
        shortcut = self.coordinator.shortcut
        if shortcut is None:
            raise HomeAssistantError(
                f"Zigbee board {self.coordinator.board_name} {_COMMAND_ERRORS['unreachable']}"
            )
        return shortcut

    def _restore_mode(self, before: str | None, shape: tuple[bool, bool]) -> None:
        """Put this board's stored mode back to ``before`` (``None``: the key was absent),
        leaving the other boards' options as they are now. ``shape`` is
        ``store.options_shape`` from before the pick. A board deleted while the write was
        awaited has no row and no options any more: nothing is put back, or its mode would
        come back with the next board of that id."""
        entry = self.coordinator.config_entry
        board_id = self.coordinator.board_id
        if store.board_row(entry, board_id) is None:
            return
        self.hass.config_entries.async_update_entry(
            entry,
            options=store.with_board_option_restored(
                entry.options, board_id, OPT_MODE, before, shape
            ),
        )
