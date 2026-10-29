"""Config-flow steps for a Zigbee board: found by zeroconf, claimed with one press.

A board announces itself as ``_zigbee-anthema._tcp`` (the board protocol §2; the old
``_kohlerlight._tcp`` is still accepted). Home Assistant
offers it under Discovered; Configure shows ``board_confirm``, and Submit claims the board
(``POST /claim``), which works only while its claim window is open: ten minutes after
power-up or after a press of its button. The token the claim returns is stored in the
entry, the only place it lives.

* **No manual add.** ``async_step_user`` stays the Kohler sign-in; a board is added by
  discovery only.
* **A board that moved** gets its new address from its next announcement, whatever else
  is true, so that check comes before every other one after the unique id is set.
* **A refused token** brings the user to ``board_reauth``: hold the board's button for
  10 s, which clears its claim and nothing else, then Submit claims it again.

Discovery never finishes a flow by itself: the confirm step is always shown.

**Configure** on a board entry (``LightBoardOptionsFlow``) has one field, "Lights to control"
(``mirror.Mirror``, Light mode). The account entry has no Configure.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from awesomeversion import AwesomeVersion
from homeassistant.config_entries import ConfigEntry, ConfigFlowResult, OptionsFlow
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import EntitySelector, EntitySelectorConfig

from . import entry as board_entry
from .api import API_VERSION, DEFAULT_PORT, BoardApi, BoardApiError
from .state import BoardState

if TYPE_CHECKING:
    from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

_LOGGER = logging.getLogger(__name__)

# Tells a board's unique id from a Kohler account's in ``.storage``.
UNIQUE_ID_PREFIX = "lightboard-"

# The oldest Core a Zigbee board runs on: the coordinator's config_entry=, _get_reauth_entry
# and data_updates= on async_update_reload_and_abort all arrived in 2024.11. The integration
# as a whole supports older Cores (hacs.json), so the board kind is gated on its own, as the
# audio node is. The "connected via" link needs 2026.8 and is simply left out before it.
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
        # A board already set up here gets its new address before any other check, so
        # a board that moved is always followed. This reloads its entry.
        self._abort_if_unique_id_configured(
            updates={
                board_entry.DATA_HOST: discovery_info.host,
                board_entry.DATA_PORT: port,
            },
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
        _LOGGER.info(
            "Zigbee board %s claimed (firmware %s)", name, state.fw or "unknown"
        )
        return self.async_create_entry(
            title=name,
            data={
                board_entry.DATA_KIND: board_entry.KIND_LIGHT_BOARD,
                board_entry.DATA_HOST: self._board_host,
                board_entry.DATA_PORT: self._board_port,
                board_entry.DATA_TOKEN: api.token,
                board_entry.DATA_BOARD_ID: state.board_id or self._board_id,
                board_entry.DATA_MAC: self._board_mac,
                board_entry.DATA_NAME: name,
            },
        )

    # ------------------------------------------------------------------ #
    # Reauth: the board refused the token, or is no longer claimed.
    # ------------------------------------------------------------------ #
    async def async_step_board_reauth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry: ConfigEntry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            self._board_host = entry.data[board_entry.DATA_HOST]
            api = BoardApi(
                async_get_clientsession(self.hass),
                self._board_host,
                port=entry.data.get(board_entry.DATA_PORT, DEFAULT_PORT),
            )
            result, error = await self._async_board_claim(api)
            if result is not None:
                return result
            if error is None:
                return self.async_update_reload_and_abort(
                    entry, data_updates={board_entry.DATA_TOKEN: api.token}
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="board_reauth",
            errors=errors,
            description_placeholders={
                "name": entry.title,
                "host": entry.data.get(board_entry.DATA_HOST, ""),
            },
        )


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
    """Configure on a board entry: "Lights to control" (Light mode).

    Saving a changed list reloads the entry, which builds a new Mirror with it. The entry has
    no update listener (see ``entry``), so the flow schedules the reload itself, after it
    has written the options: the reload may start running at once, and must read the new
    list. A plain ``OptionsFlow``: Core's reloading variant would raise the board's oldest
    Core above ``MIN_CORE_VERSION``. The options hold the Mode (``entry.OPT_MODE``) too, so
    a save merges its key into them and never replaces the dict: Core writes the dict the
    flow returns over the options, so both the update and the returned data carry the Mode.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        key = board_entry.OPT_MIRROR_LIGHTS
        if user_input is not None:
            ids = [eid for eid in user_input.get(key) or [] if isinstance(eid, str)]
            changed = self.hass.config_entries.async_update_entry(
                self.config_entry, options={**self.config_entry.options, key: ids}
            )
            # Only a changed list needs a new Mirror (``async_update_entry`` says so).
            if changed:
                self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)  # RELOAD
            return self.async_create_entry(
                title="", data={**self.config_entry.options, key: ids}
            )

        current = self.config_entry.options.get(key)
        # A saved id that Home Assistant no longer knows (no registry entry, no state) is
        # named, so the user can remove it. Nothing is dropped here.
        registry = er.async_get(self.hass)
        unknown = [
            eid for eid in current or []
            if isinstance(eid, str) and registry.async_get(eid) is None
            and self.hass.states.get(eid) is None
        ]
        note = (
            "Home Assistant no longer knows these saved lights. Remove them from the "
            f"list if they are gone for good: {', '.join(unknown)}."
            if unknown else ""
        )
        schema = vol.Schema(
            {
                vol.Optional(key, default=list(current or [])): EntitySelector(
                    EntitySelectorConfig(domain="light", multiple=True)
                )
            }
        )
        return self.async_show_form(
            step_id="init", data_schema=schema, description_placeholders={"unknown_lights": note}
        )
