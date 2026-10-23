"""A light board's own config entry: setup, unload and removal.

The integration's ``__init__`` hands a board entry here before any Kohler code runs, so a
board never builds the account coordinator, never registers the valve services, never
gets the account's update listener and never appears in ``hass.data[DOMAIN]``. That dict
holds one coordinator per Kohler account, and the unload, services and diagnostics code
all read it as "the accounts".

A board entry has **no update listener at all**: discovery rewrites its ``host`` when the
board moves (``_abort_if_unique_id_configured(updates=…)``), which reloads it, and from
Core 2026.12 that may not be combined with an update listener.

HA owns the board's one device card and its entities, fed by the board's event stream
(``coordinator.BoardCoordinator``). The stream runs as the entry's background task, so
unloading the entry ends it. In role Shortcut the device also carries the Shortcut switch
(``light_board/switch.py``), available only in that role. Each board also gets a Firmware
update entity (``light_board/update.py``); the releases coordinator it reads is shared by
every board and lives at ``hass.data[RELEASES_KEY]``, never in the accounts' dict.

The entry's one option, "Mirrors these lights" (``OPT_MIRROR_LIGHTS``), is set in its
options flow (``flow.LightBoardOptionsFlow``), which reloads the entry itself on save:
still no update listener. The ``mirror.Mirror`` built here reads it once.

Beside the Mirror, ``following.HubFollowing`` watches whether the hub's light group follows
the board's own changes, and raises a Repairs card for the board when it does not.

Deleting the entry releases the claim (``POST /release``), best effort: the entry is
removed even when the board is off, and holding the board's button for 10 s clears the
claim later.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import DEFAULT_PORT, BoardApi, BoardApiError
from .coordinator import BoardCoordinator
from .following import HubFollowing
from .mirror import Mirror
from .releases import async_get_releases

_LOGGER = logging.getLogger(__name__)

# Config-entry data. ``kind`` has the same name and place as the audio node's, so the
# entry kinds are told apart the same way when the branches meet.
DATA_KIND = "kind"
KIND_LIGHT_BOARD = "light_board"
DATA_HOST = "host"
DATA_PORT = "port"
DATA_TOKEN = "token"
DATA_BOARD_ID = "board_id"
DATA_MAC = "mac"
DATA_NAME = "name"

# Config-entry *option*, not data: the light entity ids the board mirrors (default none).
OPT_MIRROR_LIGHTS = "mirror_lights"

# For diagnostics: what never leaves Home Assistant.
TO_REDACT = {DATA_TOKEN}

# Platform modules at the integration's root hand a board entry to ``light_board``'s own.
PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]


def is_board_entry(entry: ConfigEntry) -> bool:
    return entry.data.get(DATA_KIND) == KIND_LIGHT_BOARD


def board_api(hass: HomeAssistant, entry: ConfigEntry) -> BoardApi:
    return BoardApi(
        async_get_clientsession(hass),
        entry.data[DATA_HOST],
        token=entry.data.get(DATA_TOKEN),
        port=entry.data.get(DATA_PORT, DEFAULT_PORT),
    )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Never waits on the board: an entry whose board is off loads, with its entities
    unavailable until the stream or a poll brings a state."""
    coordinator = BoardCoordinator(hass, entry, board_api(hass, entry))
    entry.runtime_data = coordinator
    # Before the stream starts, so the first state finds it.
    mirror = Mirror(hass, coordinator, entry)
    coordinator.mirror = mirror
    await mirror.async_start()
    entry.async_on_unload(mirror.async_stop)
    # The hub-following watch: it raises the Repairs card when the hub's group stops
    # following the board, and clears it when the entry goes.
    following = HubFollowing(hass, coordinator, entry)
    coordinator.following = following
    await following.async_start()
    entry.async_on_unload(following.async_stop)
    entry.async_create_background_task(
        hass, coordinator.stream.run(), f"light board {entry.title} events"
    )
    # The first board starts the shared releases check (in the background: never waits
    # on GitHub) before its Firmware entity loads.
    async_get_releases(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # The stream is the entry's background task and ends with it; closing the
    # coordinator stops a loss that lands afterwards from starting a reauth.
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        entry.runtime_data.async_close()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Release the claim. Never raises: the entry goes whether or not the board hears."""
    host = entry.data.get(DATA_HOST)
    if not (host and entry.data.get(DATA_TOKEN)):
        return
    try:
        await board_api(hass, entry).release()
        _LOGGER.info("Released light board %s", entry.title)
    except BoardApiError as err:
        _LOGGER.warning(
            "Could not release light board %s (%s). The entry is removed anyway; hold "
            "the board's button for 10 s to clear its claim",
            entry.title,
            err.code,
        )
