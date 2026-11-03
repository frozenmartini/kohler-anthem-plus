"""The one "Zigbee Anthema boards" entry: every board's start, stop, restart and removal.

The integration's ``__init__`` hands a board entry here before any Kohler code runs, so a
board never builds the account coordinator, never registers the valve services, never
gets the account's update listener and never appears in ``hass.data[DOMAIN]``. That dict
holds one coordinator per Kohler account, and the unload, services and diagnostics code
all read it as "the accounts".

**One entry holds every board** (``store``: a row per board in ``data``, its options under
``options["boards"]``), and **each board is still its own device** with its own entities.
``entry.runtime_data`` is a ``BoardsRuntime``: a ``BoardRuntime`` per board, the platforms'
adders and the reauth queue.

**A change to one board restarts that board only.** Nothing here reloads the entry for one
board's sake, and the entry has **no update listener at all**. A board's
``BoardCoordinator`` lives as long as the board is in the loaded entry; a restart
(``async_restart_board``) gives it a new client and event stream from its row, and builds its
Mirror, hub-following watch and Button judge again from its options. Its entities are kept.
``async_add_board`` starts a board whose row was just written and adds its entities;
``async_remove_board`` stops it, releases its claim and drops its row and options. One board's
add, restart and remove never interleave (the board's own lock); different boards never wait
for each other.

HA owns each board's device card and its entities, fed by the board's event stream. The
stream runs as a background task of the entry, kept by the board's runtime so one board's
can end alone. The board's Mode (``light_board/select.py``) is None, Light, Switch or Button.
In Switch mode the device also carries the Switch (``light_board/switch.py``), and in Button
mode the Button (``light_board/button.py``), each available only in its own mode. Each board
also gets a Firmware update entity (``light_board/update.py``); the releases coordinator it
reads is shared by every board and lives at ``hass.data[RELEASES_KEY]``, never in the
accounts' dict.

A board has two options. "Lights to control" (``store.OPT_MIRROR_LIGHTS``) is set in the options
flow (``flow.LightBoardOptionsFlow``), which restarts that board on save. The ``mirror.Mirror``
built at the board's start reads it once. The Mode between Switch and Button (``OPT_MODE``) is
written by the Mode select, through ``shortcut.Shortcut.async_set_mode``, with no restart.

Beside the Mirror, ``following.HubFollowing`` watches whether the hub's light group follows
the board's own changes, and raises a Repairs card for the board when it does not.
``shortcut.Shortcut`` judges a Button press: it presses the Button on a tap and releases the
board when the automations it started have finished.

**A refused token** asks the ``ReauthQueue`` for that board's form. Core keeps one reauth
form open per entry, so the queue opens one board's at a time, and the next one a second
after the previous one has restarted its board, or after its board was deleted (a deleted
board's open form is closed at once).

Deleting a board's device (``async_remove_board_device``), or the whole entry, releases the
claim (``POST /release``), best effort: the board is removed even when it is off, and holding
its button for 10 s clears the claim later. Deleting the last board removes the entry too.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from awesomeversion import AwesomeVersion
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry
from homeassistant.const import Platform
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.data_entry_flow import UnknownFlow
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later

from ..const import DOMAIN, ISSUE_HUB_NOT_FOLLOWING
from . import store
from .api import DEFAULT_PORT, BoardApi, BoardApiError
from .coordinator import BoardCoordinator
from .entity import configuration_url
from .following import HubFollowing
from .mirror import Mirror
from .releases import async_get_releases
from .shortcut import Shortcut

_LOGGER = logging.getLogger(__name__)

# The names callers imported from here before 0.14.0; the values live in ``store``. A
# board's row has the same keys a board's own entry had.
DATA_KIND = store.DATA_KIND
KIND_LIGHT_BOARD = store.KIND_LIGHT_BOARD
DATA_HOST = store.ROW_HOST
DATA_PORT = store.ROW_PORT
DATA_TOKEN = store.ROW_TOKEN
DATA_NAME = store.ROW_NAME
# Only in a board's own entry from before 0.14.0 (the merge reads it): a row is keyed by it.
DATA_BOARD_ID = "board_id"

OPT_MODE = store.OPT_MODE
MODE_BUTTON = store.MODE_BUTTON
MODE_SWITCH = store.MODE_SWITCH

# Button mode needs ``button.pressed`` as an automation trigger, which works without a Labs
# flag from Core 2026.7. The board kind itself (``flow.MIN_CORE_VERSION``) runs on older Cores.
MIN_CORE_BUTTON_VERSION = "2026.7.0"

# While a board waits for its reauth form, the queue looks again this often: a form that
# was dismissed, or one Core dropped, opens again. Not a setting.
REAUTH_RECHECK_SECONDS = 60
# After a board's form has restarted it, the next board's form opens this much later: the
# finishing form is still open while it restarts the board, and Core drops a second form
# started then.
REAUTH_NEXT_SECONDS = 1
# A reauth flow's context key, ``True`` while its Submit is under way (``flow``): the queue
# never closes that form under it.
REAUTH_CLAIMING = "claiming"


def button_supported() -> bool:
    """Whether this Core is new enough for Button mode."""
    return AwesomeVersion(HA_VERSION) >= AwesomeVersion(MIN_CORE_BUTTON_VERSION)


def board_mode(entry: ConfigEntry, board_id: str) -> str:
    """``MODE_SWITCH`` or ``MODE_BUTTON``: the board's stored mode, else Button. Button reads
    as Switch on a Core that has no Button mode. Sync, and never raises."""
    # Not ``board_options``: this runs on every state the Button, Switch and Mode write, and
    # a string needs no copy.
    stored = store.board_option(entry, board_id, OPT_MODE)
    mode = stored if stored in (MODE_SWITCH, MODE_BUTTON) else MODE_BUTTON
    if mode == MODE_BUTTON and not button_supported():
        return MODE_SWITCH
    return mode

# Platform modules at the integration's root hand a board entry to ``light_board``'s own.
PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]


def is_board_entry(entry: ConfigEntry) -> bool:
    return entry.data.get(DATA_KIND) == KIND_LIGHT_BOARD


def board_api(hass: HomeAssistant, row: Mapping[str, Any]) -> BoardApi:
    """The client for one board, from its row."""
    return BoardApi(
        async_get_clientsession(hass),
        row[DATA_HOST],
        token=row.get(DATA_TOKEN),
        port=row.get(DATA_PORT, DEFAULT_PORT),
    )


def _remove_timing_numbers(hass: HomeAssistant, board_id: str) -> None:
    """The board's three timing numbers no longer exist: drop their registry rows, once, so
    no unavailable entity is left behind."""
    registry = er.async_get(hass)
    removed = 0
    for key in ("settle_ms", "rearm_ms", "off_after_s"):
        entity_id = registry.async_get_entity_id("number", DOMAIN, f"board_{board_id}_{key}")
        if entity_id is not None:
            registry.async_remove(entity_id)
            removed += 1
    if removed:
        _LOGGER.debug(
            "Zigbee board %s: removed %d timing number(s) that no longer exist",
            board_id,
            removed,
        )


# ---------------------------------------------------------------------- #
# The runtime
# ---------------------------------------------------------------------- #
class ReauthQueue:
    """The boards waiting for a reauth form, opened one at a time.

    Core opens at most one reauth flow per entry and silently drops a second start while
    one is open, and a board's stream reports a refused token only once. So a refused board
    waits here until its token works again (its next good state) or it is deleted; its
    form opens when no other is open, and the queue looks again every
    ``REAUTH_RECHECK_SECONDS`` while any board waits. A board whose token works again
    without its form has that form closed, unless it is being submitted, so the next
    board's opens.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, boards: BoardsRuntime) -> None:
        self._hass = hass
        self._entry = entry
        self._boards = boards
        self._waiting: set[str] = set()
        self._recheck: CALLBACK_TYPE | None = None
        self._next: CALLBACK_TYPE | None = None
        self._stopped = False

    @property
    def waiting(self) -> frozenset[str]:
        return frozenset(self._waiting)

    @callback
    def request(self, board_id: str) -> None:
        """The board refused its token, or is no longer claimed: it needs its form."""
        if self._stopped:
            return
        self._waiting.add(board_id)
        self._kick()

    @callback
    def resolved(self, board_id: str) -> None:
        """The board's token works again, or the board is gone: it needs no form."""
        self._waiting.discard(board_id)
        if not self._waiting:
            self._cancel_recheck()

    @callback
    def recovered(self, board_id: str) -> None:
        """A good state from the board (its token works). A board that was waiting leaves
        the queue, its open form closes unless it is being submitted, and the next board's
        form opens. Never closes a form from inside that form's own step: a submitting form
        is left to finish, and ``resolved`` (which its restart calls) closes nothing."""
        if board_id not in self._waiting:
            return
        self.resolved(board_id)
        for flow in list(self._entry.async_get_active_flows(self._hass, {SOURCE_REAUTH})):
            context = flow["context"]
            if context.get("board_id") != board_id or context.get(REAUTH_CLAIMING):
                continue
            try:
                self._hass.config_entries.flow.async_abort(flow["flow_id"])
            except UnknownFlow:
                continue
            _LOGGER.debug(
                "Zigbee board %s: closed its reauth form, its token works again",
                self._boards.board_name(board_id),
            )
        self._kick()

    @callback
    def after_restart(self, board_id: str) -> None:
        """The board has restarted (its form, if it had one, is finishing): the next
        board's form opens ``REAUTH_NEXT_SECONDS`` later, once that form has closed."""
        self.resolved(board_id)
        if self._stopped:
            return
        self._cancel_next()
        self._next = async_call_later(self._hass, REAUTH_NEXT_SECONDS, self._on_next)  # REAUTH:next

    @callback
    def after_remove(self, board_id: str) -> None:
        """The board was deleted, and its form (if it had one) was closed: it leaves the
        queue, and the next board's form opens ``REAUTH_NEXT_SECONDS`` later, as after a
        restart."""
        self.after_restart(board_id)

    @callback
    def stop(self) -> None:
        """At unload: no timer outlives the entry, and nothing is asked again."""
        self._stopped = True
        self._waiting.clear()
        self._cancel_recheck()
        self._cancel_next()

    @callback
    def _on_next(self, _now: datetime) -> None:
        self._next = None
        self._kick()

    @callback
    def _on_recheck(self, _now: datetime) -> None:
        self._recheck = None
        self._kick()

    @callback
    def _kick(self) -> None:
        if self._stopped or not self._waiting:
            self._cancel_recheck()
            return
        if self._recheck is None:
            self._recheck = async_call_later(
                self._hass, REAUTH_RECHECK_SECONDS, self._on_recheck
            )
        if any(True for _ in self._entry.async_get_active_flows(self._hass, {SOURCE_REAUTH})):
            return
        board_id = min(self._waiting, key=lambda b: (self._boards.board_name(b).casefold(), b))
        name = self._boards.board_name(board_id)
        _LOGGER.debug("Zigbee board %s: opening its reauth form", name)
        self._entry.async_start_reauth(
            self._hass,
            context={"board_id": board_id, "title_placeholders": {"name": name}},
            data={"reauth_board": board_id},
        )

    def _cancel_recheck(self) -> None:
        if self._recheck is not None:
            self._recheck()
            self._recheck = None

    def _cancel_next(self) -> None:
        if self._next is not None:
            self._next()
            self._next = None


class BoardRuntime:
    """One board in the loaded entry: its coordinator (for as long as the board is there),
    and the pieces a restart builds again: the event stream's task, the Mirror, the
    hub-following watch and the Button's judge."""

    def __init__(self, board_id: str, coordinator: BoardCoordinator) -> None:
        self.board_id = board_id
        self.coordinator = coordinator
        # Taken by this board's add, restart and remove, never by another board's.
        self.lock = asyncio.Lock()
        self.stream_task: asyncio.Task[None] | None = None
        # True once started: from then on the platforms may add its entities.
        self.running = False
        # The platforms whose entities this board already has, for this entry load.
        self.platforms: set[Platform] = set()
        self._stops: list[Callable[[], Any]] = []

    @property
    def mirror(self) -> Mirror | None:
        return self.coordinator.mirror

    @property
    def following(self) -> HubFollowing | None:
        return self.coordinator.following

    @property
    def shortcut(self) -> Shortcut | None:
        return self.coordinator.shortcut

    async def async_start(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Build the pieces from the board's options and start the stream. A piece that
        fails to start stops the ones before it."""
        coordinator = self.coordinator
        try:
            # Before the stream starts, so the first state finds it.
            mirror = Mirror(hass, coordinator, entry)
            coordinator.mirror = mirror
            await mirror.async_start()
            self._stops.append(mirror.async_stop)
            # The hub-following watch: it raises the Repairs card when the hub's group
            # stops following the board.
            following = HubFollowing(hass, coordinator, entry)
            coordinator.following = following
            await following.async_start()
            self._stops.append(following.async_stop)
            # The Button's judge: presses the Button on a tap and releases the press when
            # the automations it started are done. Before the stream, so the first state
            # finds it.
            shortcut = Shortcut(hass, coordinator, entry)
            # A restart keeps the Button entity, which attaches itself only when it is
            # added: the new Shortcut takes the id the entity left on the coordinator.
            if coordinator.button_id is not None:
                shortcut.attach_button(coordinator.button_id)
            coordinator.shortcut = shortcut
            await shortcut.async_start()
            self._stops.append(shortcut.async_stop)
        except BaseException:
            self.stop_now()
            raise
        self.stream_task = entry.async_create_background_task(
            hass, coordinator.stream.run(), f"Zigbee board {coordinator.board_name} events"
        )

    @callback
    def stop_now(self) -> asyncio.Task[None] | None:
        """Cancel the stream and stop the pieces, at once; the coordinator stays. Returns
        the cancelled stream task, which ends at its next step. Idempotent."""
        task, self.stream_task = self.stream_task, None
        if task is not None:
            task.cancel()
        while self._stops:
            stop = self._stops.pop()
            try:
                stop()
            except Exception:  # noqa: BLE001 - one piece must not keep the others running
                _LOGGER.exception(
                    "Zigbee board %s: stopping a part failed", self.coordinator.board_name
                )
        coordinator = self.coordinator
        coordinator.mirror = None
        coordinator.following = None
        coordinator.shortcut = None
        return task

    async def async_stop(self) -> None:
        """As ``stop_now``, and wait for the stream to end, so its connection is closed
        before a new one opens."""
        task = self.stop_now()
        if task is not None and not task.done():
            await asyncio.wait({task})


class BoardsRuntime:
    """``entry.runtime_data``: every board of the loaded entry, the platforms' adders and
    the reauth queue."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.boards: dict[str, BoardRuntime] = {}
        self.reauth = ReauthQueue(hass, entry, self)
        self._adders: dict[Platform, Callable[[BoardCoordinator], None]] = {}
        self.stopped = False

    @callback
    def async_register_platform(
        self, platform: Platform, add: Callable[[BoardCoordinator], None]
    ) -> None:
        """Called once by each platform's setup: ``add`` makes one board's entities of that
        platform. It is called for every board now, and for each board added later; never
        twice for one board in one entry load."""
        self._adders[platform] = add
        for runtime in list(self.boards.values()):
            if runtime.running:
                self._add(runtime, platform, add)

    @callback
    def add_entities(self, runtime: BoardRuntime) -> None:
        """A board has started: every platform registered so far adds its entities."""
        for platform, add in list(self._adders.items()):
            self._add(runtime, platform, add)

    def _add(
        self,
        runtime: BoardRuntime,
        platform: Platform,
        add: Callable[[BoardCoordinator], None],
    ) -> None:
        if self.stopped or platform in runtime.platforms:
            return
        runtime.platforms.add(platform)
        add(runtime.coordinator)

    def board_name(self, board_id: str) -> str:
        """The board's name: its coordinator's, else its row's, else its id."""
        runtime = self.boards.get(board_id)
        if runtime is not None:
            return runtime.coordinator.board_name
        row = store.board_row(self.entry, board_id) or {}
        return str(row.get(DATA_NAME) or board_id)

    @callback
    def stop(self) -> None:
        """At unload: every board's stream and pieces stop, every coordinator closes, the
        queue stops. Idempotent."""
        if self.stopped:
            return
        self.stopped = True
        self.reauth.stop()
        for runtime in self.boards.values():
            runtime.stop_now()
            runtime.coordinator.async_close()


def _runtime(entry: ConfigEntry) -> BoardsRuntime | None:
    """The entry's runtime while it is loaded (or loading), else ``None``."""
    runtime = getattr(entry, "runtime_data", None)
    if isinstance(runtime, BoardsRuntime) and not runtime.stopped:
        return runtime
    return None


async def _async_start_board(
    hass: HomeAssistant, entry: ConfigEntry, boards: BoardsRuntime, board_id: str
) -> None:
    """Build and start one board from its row, then add its entities."""
    row = store.board_row(entry, board_id)
    if row is None or board_id in boards.boards:
        return
    coordinator = BoardCoordinator(hass, entry, board_id, board_api(hass, row))
    runtime = BoardRuntime(board_id, coordinator)
    # Placed before the first wait, so a second add of the same board finds it.
    boards.boards[board_id] = runtime
    async with runtime.lock:
        # Before the platforms load, so the removed numbers never come back as unavailable.
        _remove_timing_numbers(hass, board_id)
        try:
            await runtime.async_start(hass, entry)
        except BaseException:
            if boards.boards.get(board_id) is runtime:
                del boards.boards[board_id]
            coordinator.async_close()
            raise
        if boards.stopped:
            # The entry unloaded while this board started.
            runtime.stop_now()
            coordinator.async_close()
            return
        runtime.running = True
        boards.add_entities(runtime)


async def _async_start_board_logged(
    hass: HomeAssistant, entry: ConfigEntry, boards: BoardsRuntime, board_id: str
) -> None:
    """``_async_start_board`` for a board added or restarted later: a failure is logged at
    ERROR, naming the board, as a failed restart is, and raised."""
    try:
        await _async_start_board(hass, entry, boards, board_id)
    except Exception:
        # ``Exception`` only: a cancellation goes on unlogged.
        _LOGGER.exception("Zigbee board %s did not start", boards.board_name(board_id))
        raise


def _update_configuration_url(hass: HomeAssistant, coordinator: BoardCoordinator) -> None:
    """The board moved: its device's link follows. Its entities are kept, and they set the
    link only when they are made."""
    device = coordinator.board_device()
    if device is not None:
        dr.async_get(hass).async_update_device(
            device.id, configuration_url=configuration_url(coordinator)
        )


# ---------------------------------------------------------------------- #
# The entry
# ---------------------------------------------------------------------- #
async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Never waits on a board: a board that is off loads, with its entities unavailable
    until its stream or a poll brings a state. An entry with no boards loads too, and a
    board that fails to start is logged and left out, never failing the others."""
    if not store.is_shared(entry):
        if store.is_legacy(entry):
            # The merge at start did not take this board's entry; it reads no flat shape.
            _LOGGER.error(
                "Zigbee board entry %s was not merged; restart Home Assistant",
                entry.data.get(DATA_NAME) or entry.data.get(DATA_BOARD_ID) or entry.entry_id,
            )
        else:
            _LOGGER.debug("Zigbee board entry %s is being removed; not set up", entry.entry_id)
        return False
    boards = BoardsRuntime(hass, entry)
    entry.runtime_data = boards
    # Also when the setup fails part way: nothing started here outlives it.
    entry.async_on_unload(boards.stop)
    for board_id in store.board_rows(entry):
        try:
            await _async_start_board(hass, entry, boards, board_id)
        except Exception:  # noqa: BLE001 - one board must not keep the others down
            # ``Exception`` only: a cancellation goes on. The board is not in the runtime
            # (``_async_start_board`` drops it); its next restart or the next load tries again.
            _LOGGER.exception("Zigbee board %s did not start", boards.board_name(board_id))
    # The shared releases check (in the background: never waits on GitHub), before the
    # Firmware entities load.
    async_get_releases(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # Closing the coordinators stops a loss that lands afterwards from asking for a form.
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        boards = getattr(entry, "runtime_data", None)
        if isinstance(boards, BoardsRuntime):
            boards.stop()
    return unloaded


async def async_add_board(hass: HomeAssistant, entry: ConfigEntry, board_id: str) -> None:
    """The board's row is already written: start it and add its entities. Only the data
    when the entry is not loaded: its next load builds from it. A board already running
    restarts instead, from its new row."""
    boards = _runtime(entry)
    if boards is None:
        return
    if board_id in boards.boards:
        await async_restart_board(hass, entry, board_id)
        return
    await _async_start_board_logged(hass, entry, boards, board_id)


async def async_restart_board(hass: HomeAssistant, entry: ConfigEntry, board_id: str) -> None:
    """Read the board's row and options again: a new client and stream, and a new Mirror,
    hub-following watch and Button judge. The coordinator and the entities are kept, and no
    other board is touched. A restart that fails is logged at ERROR, naming the board, and
    raised; a client that cannot be built from the row fails it before the board stops."""
    boards = _runtime(entry)
    if boards is None:
        return
    runtime = boards.boards.get(board_id)
    if runtime is None:
        # A row the runtime has not started yet: start it.
        await _async_start_board_logged(hass, entry, boards, board_id)
    else:
        async with runtime.lock:
            row = store.board_row(entry, board_id)
            if boards.stopped or boards.boards.get(board_id) is not runtime or row is None:
                return
            coordinator = runtime.coordinator
            stopped = False
            try:
                # Before the stop: a row that makes no client leaves the board on its old one.
                api = board_api(hass, row)
                await runtime.async_stop()  # RESTART:one
                stopped = True
                old_host = coordinator.host
                coordinator.read_row()
                coordinator.set_api(api)
                if coordinator.host != old_host:
                    _update_configuration_url(hass, coordinator)
                await runtime.async_start(hass, entry)
            except Exception:
                # ``Exception`` only: a cancellation goes on unlogged.
                _LOGGER.exception(
                    "Zigbee board %s: restart failed%s",
                    coordinator.board_name,
                    "; it is not connected until it restarts again or the entry reloads"
                    if stopped
                    else "; the board was left as it was",
                )
                raise
            if boards.stopped:
                runtime.stop_now()
                return
            _LOGGER.debug("Zigbee board %s: restarted", coordinator.board_name)
    boards.reauth.after_restart(board_id)


async def async_remove_board(
    hass: HomeAssistant, entry: ConfigEntry, board_id: str, *, release: bool = True
) -> None:
    """Stop the board, drop its row and options, close its open reauth form, release its
    claim (best effort) and clear its Repairs card. The last board's removal removes the
    entry too."""
    boards = _runtime(entry)
    name = boards.board_name(board_id) if boards is not None else board_id
    runtime = boards.boards.get(board_id) if boards is not None else None
    if boards is not None and runtime is not None:
        async with runtime.lock:
            # The row goes first, under the lock: a discovery or a save that lands while
            # the board stops finds no row to start it from again.
            row, last = _drop_row(hass, entry, board_id)
            if boards.boards.get(board_id) is runtime:
                del boards.boards[board_id]
                await runtime.async_stop()
                runtime.coordinator.async_close()
                await runtime.coordinator.async_shutdown()
    else:
        row, last = _drop_row(hass, entry, board_id)
    # The owner's "Close it at once": the next waiting board's form follows a second later.
    _abort_reauth_forms(hass, entry, board_id)
    if boards is not None:
        boards.reauth.after_remove(board_id)
    if row is not None:
        name = str(row.get(DATA_NAME) or name)
    if release and row is not None:
        await _async_release(hass, row, name, "The board")  # DELETE:release
    ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_HUB_NOT_FOLLOWING}_{board_id}")
    if row is None:
        return
    _LOGGER.info("Removed Zigbee board %s", name)
    # Only the delete that dropped the last row removes the entry, once, even when another
    # delete's release is still under way. A board that joined during the release keeps it.
    if (
        last
        and not store.board_rows(entry)
        and hass.config_entries.async_get_entry(entry.entry_id) is entry
    ):
        # The owner's "Remove it too": an entry with no board left goes. It releases
        # nothing more, having no rows.
        hass.async_create_task(hass.config_entries.async_remove(entry.entry_id))  # DELETE:last


def _drop_row(
    hass: HomeAssistant, entry: ConfigEntry, board_id: str
) -> tuple[dict[str, Any] | None, bool]:
    """Drop the board's row and options in one write. Returns the row as it was (it holds
    the token the release needs), or ``None`` when the entry has no such board, and whether
    this drop left the entry with no board. Never waits, so of two deletes at once only one
    drops the last row."""
    row = store.board_row(entry, board_id)
    if row is None:
        return None, False
    hass.config_entries.async_update_entry(
        entry,
        data=store.without_board(entry.data, board_id),
        options=store.without_board_options(entry.options, board_id),
    )
    return row, not store.board_rows(entry)


@callback
def _abort_reauth_forms(hass: HomeAssistant, entry: ConfigEntry, board_id: str) -> None:
    """Close the deleted board's open reauth form, if it has one. A form reached any other
    way still ends with "This board is no longer set up." (``flow``)."""
    for flow in list(entry.async_get_active_flows(hass, {SOURCE_REAUTH})):
        if flow["context"].get("board_id") == board_id:
            hass.config_entries.flow.async_abort(flow["flow_id"])
            _LOGGER.debug("Zigbee board %s: closed its reauth form, the board is deleted", board_id)


async def async_remove_board_device(
    hass: HomeAssistant, entry: ConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Delete on a board's device page: the board leaves the entry. A board device with no
    row left (its board is already gone) is removed too. ``False`` for a device that is no
    board's, and on a board's own entry from before 0.14.0, which Core then refuses."""
    board_id = store.board_id_of_identifiers(device_entry.identifiers)
    # Not ``board_row``: a legacy entry has no rows either, and its device must stay.
    if board_id is None or not store.is_shared(entry):
        return False
    await async_remove_board(hass, entry, board_id, release=True)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Release every board's claim. Never raises: the entry goes whether or not the boards
    hear. A board's own entry from before 0.14.0 is released from its flat ``host`` and
    ``token`` as before; one the merge emptied has neither and releases nothing."""
    rows = store.board_rows(entry)
    if rows:
        await asyncio.gather(
            *(
                _async_release(hass, row, str(row.get(DATA_NAME) or board_id), "The entry")
                for board_id, row in rows.items()
            )
        )
        return
    flat = dict(entry.data)
    name = str(flat.get(DATA_NAME) or flat.get(DATA_BOARD_ID) or entry.entry_id)
    await _async_release(hass, flat, name, "The entry")


async def _async_release(
    hass: HomeAssistant, row: Mapping[str, Any], name: str, removed: str
) -> None:
    """``POST /release`` with the board's token, best effort. Nothing without a host and a
    token. Never raises."""
    if not (row.get(DATA_HOST) and row.get(DATA_TOKEN)):
        return
    try:
        await board_api(hass, row).release()
        _LOGGER.info("Released Zigbee board %s", name)
    except BoardApiError as err:
        _LOGGER.warning(
            "Could not release Zigbee board %s (%s). %s is removed anyway; hold "
            "the board's button for 10 s to clear its claim",
            name,
            err.code,
            removed,
        )
