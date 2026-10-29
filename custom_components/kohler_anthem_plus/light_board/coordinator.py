"""One Zigbee board's live state in Home Assistant, fed by its event stream.

Push only, like the valve side: there is no polling interval. ``BoardStream`` follows
``GET /events`` for as long as the entry is loaded, and every state it delivers, from the
stream or from its poll fallback, goes to the entities through this coordinator. While
neither the stream nor the poll answers, the entities are unavailable.

Commands return once the board has acted, and the state they led to arrives on the
stream, so no entity sets its own state after a command.

**A refused token** (``unauthorized``), or a board that is no longer claimed
(``claim_required``), starts Home Assistant's reauth flow for the entry: "hold the
board's button for 10 s, then Submit". No Repairs issue: the fix is a form, not a
reconnect. A refused token is still reauth, never an issue; the one Repairs issue a board
has, "the hub isn't following this board", is a different thing and lives in
``following.py``.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from ..const import DOMAIN
from .api import BoardApi, BoardApiError
from .state import BoardState
from .stream import BoardStream

if TYPE_CHECKING:
    from .following import HubFollowing
    from .mirror import Mirror
    from .shortcut import Shortcut

_LOGGER = logging.getLogger(__name__)

# The errors that need the user: a new claim, through the reauth flow.
_TOKEN_REFUSED = ("unauthorized", "claim_required")

# The words a refusal is shown in, after "Zigbee board <name> ". The board's own message
# is free text and never shown or logged.
_COMMAND_ERRORS = {
    "unreachable": "is not answering",
    "bad_response": "gave an answer Home Assistant could not read",
    "bad_request": "refused the value",
    "unauthorized": "no longer accepts this Home Assistant's token",
    "claim_required": "is no longer claimed by this Home Assistant",
    "zigbee_busy": "is busy on Zigbee. Try again shortly",
    "busy": "is installing an update. Try again when it is done",
    "storage": "could not save the change. Nothing was changed",
    "not_found": "does not know this command. Its firmware may be too old",
    "rejoining": "is rejoining its saved network. Erase it to pair it with another Zigbee controller",
    "already_joined": "is already joined to a Zigbee controller. Erase it to pair it with another",
    "wrong_role": "is not in the role this needs",
    "no_press": "has no press to release",
}


def one_controller(hass: HomeAssistant) -> tuple[str, Any, Any] | None:
    """``(entry_id, account coordinator, controller)`` when exactly one Anthem Plus
    controller is loaded across every Kohler account entry, else ``None``.

    Reads ``hass.data[DOMAIN]``, which holds the accounts and nothing else, and never
    writes to it. ``hub_device_id`` and the hub-following watch (``following.py``) both
    use it, so they agree on which hub a board belongs to.
    """
    found: list[tuple[str, Any, Any]] = []
    for entry_id, coordinator in hass.data.get(DOMAIN, {}).items():
        controllers = getattr(coordinator, "controllers", None)
        if isinstance(controllers, list):
            found.extend((entry_id, coordinator, controller) for controller in controllers)
    if len(found) != 1:
        return None
    return found[0]


def hub_device_id(hass: HomeAssistant) -> str | None:
    """The Anthem Plus controller's device id, to show the board as connected via it.

    Only when exactly one controller is loaded, across every Kohler account entry: which
    controller a board belongs to is a later step's question, and with one hub there is
    none. A board set up before its account has loaded gets no link until a reload.
    """
    found = one_controller(hass)
    if found is None:
        return None
    entry_id, _coordinator, controller = found
    lookup = getattr(dr, "async_get_device_id_by_identifier", None)
    if lookup is None:
        # A Core from before the per-entry device lookup: no link rather than the
        # deprecated tuple.
        return None
    try:
        return lookup(hass, (DOMAIN, controller.device_id), config_entry_id=entry_id)
    except ValueError:
        # The account has not registered the controller's device yet.
        return None


class BoardCoordinator(DataUpdateCoordinator[BoardState]):
    """``data`` is ``None`` until the first state arrives."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: BoardApi) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"Zigbee board {entry.title}",
            update_interval=None,
        )
        self.api = api
        self._entry = entry
        # The keys are ``entry.DATA_*``, read by name here: ``entry`` imports this module.
        self.board_id = str(entry.data.get("board_id", ""))
        self.host = str(entry.data.get("host", ""))
        self.mac = str(entry.data.get("mac", ""))
        self.board_name = str(entry.data.get("name") or entry.title)
        self.device_identifier = (DOMAIN, f"board_{self.board_id}")
        self.stream = BoardStream(api, self._on_state, self._on_lost, name=self.board_name)
        # Set at unload: a loss that lands afterwards must not start a reauth for an
        # entry that is gone.
        self._closed = False
        # Set by ``entry`` after this is built: the Mirror needs the coordinator, and it
        # hears every state and every loss from here.
        self.mirror: Mirror | None = None
        # Set by ``entry`` too: the hub-following watch, read by diagnostics. It listens to
        # this coordinator itself.
        self.following: HubFollowing | None = None
        # Set by ``entry`` too: the Button's judge (and the Mode's store). It hears every
        # state and every loss from here, after the entities have the state.
        self.shortcut: Shortcut | None = None

    @callback
    def async_close(self) -> None:
        self._closed = True

    async def _async_update_data(self) -> BoardState:
        """Only reached by a manual refresh (``homeassistant.update_entity``): the state
        is pushed, never fetched. Answer with the live one, or say there is none."""
        if self.data is None or not self.last_update_success:
            raise UpdateFailed("no live state")
        return self.data

    # ------------------------------------------------------------------ #
    # The stream
    # ------------------------------------------------------------------ #
    @callback
    def _on_state(self, raw: dict[str, Any]) -> None:
        state = BoardState(raw)
        self._sync_version(state.fw)
        self.async_set_updated_data(state)
        # After the entities: the Mirror decides at once, never raises, and leaves its
        # calls to a task.
        if self.mirror is not None:
            self.mirror.on_state(state)
        # Also after the entities: the judge presses the Button on a tap, and the Button
        # must already hold this state. Never raises.
        if self.shortcut is not None:
            self.shortcut.on_state(state)

    @callback
    def _on_lost(self, err: BoardApiError) -> None:
        # Not ``async_set_update_error``: that logs at ERROR, with the board's own message
        # text in it. The stream logs one warning per outage, by code.
        self.last_exception = UpdateFailed(err.code)
        if self.last_update_success:
            self.last_update_success = False
            self.async_update_listeners()
        if self.mirror is not None:
            # The next state is a reconnect: the Mirror compares the lights with the board.
            self.mirror.on_lost()
        if self.shortcut is not None:
            # A press seen after a reconnect is not a tap: the judge seeds again.
            self.shortcut.on_lost()
        if err.code in _TOKEN_REFUSED and not self._closed:
            # Core starts at most one reauth flow per entry; a second call while one is
            # open does nothing.
            self._entry.async_start_reauth(self.hass)

    @callback
    def _sync_version(self, version: str | None) -> None:
        """The device card shows the firmware the board reports."""
        if version is None:
            return
        registry = dr.async_get(self.hass)
        # By entry, not by identifier: an entry has the one device.
        for device in dr.async_entries_for_config_entry(registry, self._entry.entry_id):
            if device.sw_version != version:
                registry.async_update_device(device.id, sw_version=version)

    # ------------------------------------------------------------------ #
    # Commands
    # ------------------------------------------------------------------ #
    async def command(
        self,
        call: Callable[[], Awaitable[Any]] | Awaitable[Any],
        *,
        errors: dict[str, str] | None = None,
    ) -> Any:
        """Run one command: a call to make, or one already made, and return what the
        call returns. A refusal is the user's to see, so it raises. ``errors`` gives a
        command its own words for a code."""
        try:
            return await (call() if callable(call) else call)
        except BoardApiError as err:
            reason = (errors or {}).get(err.code) or _COMMAND_ERRORS.get(
                err.code, f"refused it ({err.code})"
            )
            # ``from None``: a service call run in the background logs the whole chain,
            # and the board's error carries its free text.
            raise HomeAssistantError(f"Zigbee board {self.board_name} {reason}") from None

    async def set_settings(
        self, *, errors: dict[str, str] | None = None, **changes: Any
    ) -> None:
        """Change settings. The new values arrive on the stream; nothing is written
        ahead of the board."""
        await self.command(lambda: self.api.put_settings(**changes), errors=errors)
