"""Config-flow steps for a Zigbee board: found by zeroconf, claimed with one press.

A board announces itself as ``_zigbee-anthema._tcp`` (the board protocol §2; the old
``_kohlerlight._tcp`` is still accepted). Home Assistant
offers it under Discovered; Configure shows ``board_confirm``, and Submit claims the board
(``POST /claim``), which works only while its claim window is open: ten minutes after
power-up or after a press of its button. The token the claim returns is stored in the
entry, the only place it lives.

* **No manual add.** A board's device is created only by discovery. The account's **Add
  Zigbee Anthema board** button (the author's ``_dev/`` package only) shows how to get,
  install and pair a board, and adds nothing.
* **A board that moved** gets its new address from its next announcement, whatever else
  is true, so that check comes before every other one after the unique id is set. The
  flow writes the row itself and restarts that board; the unique-id helper's address-update
  argument is never used, because it would reload the entry and every board in it.
* **A refused token** brings the user to ``board_reauth`` for that board (the flow's
  ``board_id`` context): hold the board's button for 10 s, which clears its claim and
  nothing else, then Submit claims it again.

Discovery never finishes a flow by itself: the confirm step is always shown.

**Configure** on the boards entry (``LightBoardOptionsFlow``) is one page with a "Lights to
control" field for every board (``mirror.Mirror``, Light mode). The account entry has no
Configure.
"""

from __future__ import annotations

import copy
import logging
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from awesomeversion import AwesomeVersion
from homeassistant.config_entries import ConfigFlowResult, OptionsFlow
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
)

from . import entry as board_entry
from . import store
from .api import API_VERSION, DEFAULT_PORT, BoardApi, BoardApiError
from .coordinator import find_board_device
from .state import BoardState

if TYPE_CHECKING:
    from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

_LOGGER = logging.getLogger(__name__)

# Tells a board's unique id from a Kohler account's in ``.storage``.
UNIQUE_ID_PREFIX = "lightboard-"

# The oldest Core a Zigbee board runs on: the coordinator's config_entry= and _get_reauth_entry
# arrived in 2024.11. The integration's own floor is 2025.11 (hacs.json), above this, so on
# any supported Core the gate passes; it stays as a guard, as the audio node's does. The
# "connected via" link needs 2026.8 and is simply left out before it.
MIN_CORE_VERSION = "2024.11.0"


def board_supported() -> bool:
    """Whether this Core is new enough for Zigbee boards."""
    return AwesomeVersion(HA_VERSION) >= AwesomeVersion(MIN_CORE_VERSION)


class LightBoardFlowMixin:
    """Config-flow steps for a Zigbee board. Mixed into the domain's ConfigFlow."""

    # Supplied by ConfigFlow / the flow class.
    hass: Any
    context: Any

    def _board_init(self) -> None:
        """Per-flow state. Called from the flow class's ``__init__``."""
        self._board_host: str = ""
        self._board_port: int = DEFAULT_PORT
        self._board_id: str = ""
        self._board_mac: str = ""
        # The zeroconf instance name: the board's own name.
        self._board_name: str = ""

    # ------------------------------------------------------------------ #
    # Discovery
    # ------------------------------------------------------------------ #
    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        txt = discovery_info.properties or {}
        board_id = _txt(txt, "id")
        if not board_id:
            return self.async_abort(reason="not_a_board")
        # Before the address update below: an IPv6 host must never be written into an
        # entry (the client builds IPv4 URLs). A set-up board keeps its last address.
        if discovery_info.ip_address.version == 6:
            return self.async_abort(reason="ipv6_not_supported")
        port = discovery_info.port or DEFAULT_PORT
        await self.async_set_unique_id(f"{UNIQUE_ID_PREFIX}{board_id}")
        # A board already in the shared entry gets its new address before any other check,
        # so a board that moved is always followed. Only that board restarts.
        shared = store.shared_entry(self.hass)
        if shared is not None and store.board_row(shared, board_id) is not None:  # FLOW:known
            await self._async_follow_board(shared, board_id, discovery_info.host, port)
            return self.async_abort(reason="board_already_configured")
        # No address update here: it would reload the whole entry. This now matches only
        # an Ignored board (its entry keeps the flow's unique id).
        self._abort_if_unique_id_configured(
            # Not the default reason: its text speaks of a Kohler account.
            error="board_already_configured",
        )
        if not board_supported():
            return self.async_abort(reason="board_core_too_old")
        if _txt(txt, "api") != str(API_VERSION):
            return self.async_abort(reason="unsupported_api")
        if _txt(txt, "state") == "claimed":
            # Claimed by another Home Assistant, or by this one before a rebuild.
            return self.async_abort(reason="board_already_claimed")
        self._board_host = discovery_info.host
        self._board_port = port
        self._board_id = board_id
        self._board_mac = _txt(txt, "mac")
        self._board_name = _instance_name(discovery_info) or board_id
        self.context["title_placeholders"] = {"name": self._board_name}
        return await self.async_step_board_confirm()

    async def _async_follow_board(
        self, entry: Any, board_id: str, host: str, port: int
    ) -> None:
        """Write a known board's announced address into its row and restart that board.
        An unchanged address writes and restarts nothing."""
        row = store.board_row(entry, board_id)
        if row is None or (
            row.get(store.ROW_HOST) == host and row.get(store.ROW_PORT, DEFAULT_PORT) == port
        ):
            return
        row[store.ROW_HOST] = host
        row[store.ROW_PORT] = port
        self.hass.config_entries.async_update_entry(
            entry, data=store.with_board(entry.data, board_id, row)
        )
        # Also while the entry is loading: a board it has already started is on the old
        # address. The restart does nothing when the entry is not loaded; its next load
        # reads the row.
        await _async_restart(self.hass, entry, board_id)

    async def async_step_board_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The user's go. Submit claims the board; a closed window shows the form again,
        saying to press the board's button."""
        errors: dict[str, str] = {}
        if user_input is not None:
            api = BoardApi(
                async_get_clientsession(self.hass),
                self._board_host,
                port=self._board_port,
            )
            result, error = await self._async_board_claim(api)
            if result is not None:
                return result
            if error is None:
                return await self._async_board_create(api)
            errors["base"] = error
        return self.async_show_form(
            step_id="board_confirm",
            errors=errors,
            description_placeholders={
                "name": self._board_name,
                "id": self._board_id,
                "host": self._board_host,
            },
        )

    async def _async_board_claim(
        self, api: BoardApi
    ) -> tuple[ConfigFlowResult | None, str | None]:
        """``POST /claim``. Sets ``api.token`` on success and returns ``(None, None)``;
        otherwise an abort, or the form's error key."""
        try:
            api.token = await api.claim()
        except BoardApiError as err:
            # The code only: the board's message is free text.
            _LOGGER.warning(
                "Zigbee board %s: claim refused (%s, HTTP %s)",
                self._board_host,
                err.code,
                err.status,
            )
            if err.code == "window_closed":
                return None, "claim_window_closed"
            if err.code == "already_claimed":
                return self.async_abort(reason="board_already_claimed"), None
            return None, "board_cannot_connect"
        return None, None

    async def _async_board_create(self, api: BoardApi) -> ConfigFlowResult:
        """The entry, at once: it is the only place the token lives. One ``GET /state``
        confirms the token and reads the board's own name, id and firmware; if it fails,
        the entry is made from the announcement instead, never lost."""
        state = BoardState({})
        try:
            state = BoardState(await api.state())
        except BoardApiError as err:
            _LOGGER.warning(
                "Zigbee board %s: claimed, but its state could not be read (%s)",
                self._board_host,
                err.code,
            )
        name = state.name or self._board_name
        board_id = state.board_id or self._board_id
        _LOGGER.info(
            "Zigbee board %s claimed (firmware %s)", name, state.fw or "unknown"
        )
        row = {
            store.ROW_HOST: self._board_host,
            store.ROW_PORT: self._board_port,
            store.ROW_TOKEN: api.token,
            store.ROW_MAC: self._board_mac,
            store.ROW_NAME: name,
        }
        # Read again here, after the claim's ``await``: two boards confirmed together must
        # give one entry. Nothing is awaited between this read and the return.
        shared = store.shared_entry(self.hass)
        if shared is not None:
            known = store.board_row(shared, board_id) is not None
            self.hass.config_entries.async_update_entry(
                shared, data=store.with_board(shared.data, board_id, row)
            )
            # a board claimed again restarts; a new one starts
            await _async_restart(self.hass, shared, board_id, add=not known)
            return self.async_abort(
                reason="board_added", description_placeholders={"name": name}
            )
        await self.async_set_unique_id(store.BOARDS_UNIQUE_ID, raise_on_progress=False)
        return self.async_create_entry(
            title=store.BOARDS_TITLE,
            data={
                store.DATA_KIND: store.KIND_LIGHT_BOARD,
                store.DATA_LAYOUT: store.LAYOUT,
                store.DATA_BOARDS: {board_id: row},
            },
        )

    # ------------------------------------------------------------------ #
    # Reauth: the board refused the token, or is no longer claimed.
    # ------------------------------------------------------------------ #
    async def async_step_board_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """One board's reauth form. The board is the flow's ``board_id`` context (set by
        the reauth queue), else the ``reauth_board`` the queue passed as the flow's data."""
        entry = self._get_reauth_entry()
        init_data = getattr(self, "init_data", None) or {}
        board_id = str(
            self.context.get("board_id") or init_data.get("reauth_board") or ""
        )
        row = store.board_row(entry, board_id) if board_id else None
        if row is None:
            return self.async_abort(reason="board_removed")
        errors: dict[str, str] = {}
        if user_input is not None:
            # While Submit is under way the reauth queue leaves this form open, even when the
            # board's token works again meanwhile (``ReauthQueue.recovered``): Core cannot
            # close a flow from inside its own step.
            self.context[board_entry.REAUTH_CLAIMING] = True
            try:
                self._board_host = row.get(store.ROW_HOST, "")
                api = BoardApi(
                    async_get_clientsession(self.hass),
                    self._board_host,
                    port=row.get(store.ROW_PORT, DEFAULT_PORT),
                )
                result, error = await self._async_board_claim(api)
                if result is not None:
                    return result
                if error is None:
                    # Read again after the claim's ``await``: the board may have been deleted.
                    row = store.board_row(entry, board_id)
                    if row is None:
                        return self.async_abort(reason="board_removed")
                    row[store.ROW_TOKEN] = api.token
                    self.hass.config_entries.async_update_entry(
                        entry, data=store.with_board(entry.data, board_id, row)
                    )
                    # This board only: a reload would restart every board in the entry. Also
                    # while the entry is loading, as a move is (``_async_follow_board``).
                    await _async_restart(self.hass, entry, board_id)
                    return self.async_abort(reason="reauth_successful")
                errors["base"] = error
            finally:
                self.context[board_entry.REAUTH_CLAIMING] = False
        return self.async_show_form(
            step_id="board_reauth",
            errors=errors,
            description_placeholders={
                "name": row.get(store.ROW_NAME) or board_id,
                "host": row.get(store.ROW_HOST, ""),
            },
        )


async def _async_restart(hass: Any, entry: Any, board_id: str, *, add: bool = False) -> None:
    """Restart one board from a flow, after its change is written (``add``: start a board new
    to the entry). Never raises for the board: ``entry`` has logged a failure at ERROR, naming
    the board, and the change stays written for the board's next restart or the entry's next
    load. So the flow ends as it would have, and the user is never shown an error for a change
    that was saved (a claim's token above all). A cancellation goes on."""
    try:
        if add:
            await board_entry.async_add_board(hass, entry, board_id)
        else:
            await board_entry.async_restart_board(hass, entry, board_id)
    except Exception:  # noqa: BLE001 - logged by ``entry``
        pass


def _txt(txt: dict[str, Any], key: str) -> str:
    """One TXT value as text. Core decodes them; bytes are handled for safety."""
    value = txt.get(key)
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    return value.strip() if isinstance(value, str) else ""


def _instance_name(discovery_info: ZeroconfServiceInfo) -> str:
    """``Zigbee Anthema 33c544._zigbee-anthema._tcp.local.`` → the board's name."""
    name = discovery_info.name or ""
    suffix = f".{discovery_info.type}" if discovery_info.type else ""
    if suffix and name.endswith(suffix):
        name = name[: -len(suffix)]
    return name.strip()


class LightBoardOptionsFlow(OptionsFlow):
    """Configure on the boards entry: one page, a "Lights to control" field for every board.

    Each field is labelled with its board's name as Home Assistant shows it (the device's,
    the user's own if set, else the row's): the field's key is that label, which the
    frontend shows when the strings have no text for a key (true from Core 2024.11 on). A board
    whose Mode is not Light says so in its label; its list is kept and used once it is.
    Saving restarts **only the boards whose list changed** (``entry.async_restart_board``),
    each of which builds a new Mirror with it. The entry has no update listener (see
    ``entry``), so the flow does the restarts itself, after it has written the options: a
    restart reads the new list. A plain ``OptionsFlow``: Core's reloading variant would reload
    every board. The entry is read by id: the flow's entry attribute is missing on Core below
    2024.12. The options hold each board's Mode (``store.OPT_MODE``) too, so a save sets one
    key of each changed board and never replaces the dict: Core writes the dict the flow
    returns over the options, so the update and the returned data both carry every board's
    Mode.
    """

    def __init__(self) -> None:
        # (field key, board id) of the page last shown, in the page's order.
        self._fields: list[tuple[str, str]] = []

    def _boards_entry(self) -> Any:
        return self.hass.config_entries.async_get_entry(self.handler)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Every board's "Lights to control" on one page."""
        entry = self._boards_entry()
        rows = store.board_rows(entry) if entry is not None else {}
        key = store.OPT_MIRROR_LIGHTS
        if user_input is not None and self._fields:
            options = entry.options if entry is not None else {}
            changed: list[str] = []
            for field, board_id in self._fields:
                # A board deleted while the page was open, or a field the form did not
                # send: that board is left as it is.
                if board_id not in rows or field not in user_input:
                    continue
                ids = [eid for eid in user_input[field] or [] if isinstance(eid, str)]
                if ids != list(store.board_options(entry, board_id).get(key) or []):
                    options = store.with_board_option(options, board_id, key, ids)
                    changed.append(board_id)
            if changed:
                self.hass.config_entries.async_update_entry(entry, options=options)
            # Only a changed list needs a new Mirror, and only that board's.
            # One board's failed restart does not keep the others on their old list.
            for board_id in changed:
                await _async_restart(self.hass, entry, board_id)  # RELOAD
            # Read after the restarts: whatever was written meanwhile (the Mode) stays.
            return self.async_create_entry(
                title="", data=copy.deepcopy(dict(entry.options)) if entry else {}
            )
        if not rows:
            # No boards left (deleted while this was open): nothing to change.
            return self.async_create_entry(
                title="", data=copy.deepcopy(dict(entry.options)) if entry else {}
            )

        devices = dr.async_get(self.hass)
        names = {bid: _shown_name(devices, entry.entry_id, bid, row) for bid, row in rows.items()}
        counts: dict[str, int] = {}
        for name in names.values():
            counts[name] = counts.get(name, 0) + 1
        # The field's key is its label, so no two may match, even when a board's own name
        # reads like another's label ("Kitchen (abc123)").
        used: set[str] = set()
        runtime = getattr(entry, "runtime_data", None)
        registry = er.async_get(self.hass)
        self._fields = []
        schema: dict[Any, Any] = {}
        unknown_lines: list[str] = []
        for board_id in sorted(names, key=lambda bid: (names[bid].lower(), bid)):
            name = names[board_id]
            # Two boards of one name are told apart by their id.
            label = f"{name} ({board_id})" if counts[name] > 1 else name
            if _role_of(runtime, board_id) not in (None, "mirror"):
                label = f"{label} (not in Light mode)"
            while label in used:
                label = f"{label} ({board_id})"
            used.add(label)
            current = list(store.board_options(entry, board_id).get(key) or [])
            self._fields.append((label, board_id))
            schema[vol.Optional(label, default=current)] = EntitySelector(
                EntitySelectorConfig(domain="light", multiple=True)
            )
            # A saved id that Home Assistant no longer knows (no registry entry, no state) is
            # named, so the user can remove it. Nothing is dropped here.
            unknown = [
                eid for eid in current
                if isinstance(eid, str) and registry.async_get(eid) is None
                and self.hass.states.get(eid) is None
            ]
            if unknown:
                unknown_lines.append(f"{label}: {', '.join(unknown)}")
        note = (
            "\n\nHome Assistant no longer knows these saved lights. Remove them from the list "
            "if they are gone for good. " + "; ".join(unknown_lines) + "."
            if unknown_lines else ""
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(schema),
            description_placeholders={"unknown_lights": note},
        )


def _shown_name(
    devices: dr.DeviceRegistry, entry_id: str, board_id: str, row: dict[str, Any]
) -> str:
    """The board's name as its device page shows it: the user's name for the device, else the
    device's own, else the row's, else the id."""
    device = find_board_device(devices, store.device_identifier(board_id), entry_id)
    return (
        (device.name_by_user or device.name if device is not None else None)
        or row.get(store.ROW_NAME)
        or board_id
    )


def _role_of(runtime: Any, board_id: str) -> str | None:
    """The board's live role (``mirror`` is Light mode), or ``None`` when it is not known yet."""
    boards = getattr(runtime, "boards", None)
    board = boards.get(board_id) if isinstance(boards, dict) else None
    data = getattr(getattr(board, "coordinator", None), "data", None)
    return getattr(data, "role", None)
