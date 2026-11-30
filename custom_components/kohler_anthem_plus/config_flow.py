"""Config flow for Kohler Anthem Plus.

Two steps:

1. ``user``  — email and password. Sign-in runs entirely server-side, so there is no
   browser round trip and nothing to paste back.
2. ``valve`` — the valve model, which decides how many outlets exist and which valve each
   one sits on. The split is detected from the API where possible (the valve's
   ``gcsadvancestate``, else the controller's configuration) and the question is skipped;
   the dropdown only appears when detection fails. A model is required even on a HUB-only
   account because the HUB's per-zone outlet arrays need the same split.

A third piece, not a step, and not in a release: where the author's ``_dev/`` package is
installed, the account entry offers an **Add Zigbee Anthema board** button (a subentry type
the overlay supplies) that shows how to get a board and adds nothing. Its page text stays in
``strings.json`` and is never shown without the overlay.

Only the rotating refresh token is stored, never the password. When the token finally
expires (B2C allows up to ~90 days) Home Assistant raises a reauth prompt that asks for the
password again.
"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant import data_entry_flow
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .anthem_plus import (
    AuthError,
    InvalidCredentials,
    KohlerAuth,
    KohlerClient,
    KohlerError,
    SignInBlocked,
)
from .anthem_plus import (
    describe_topology,
    model_for_topology,
    topology_from_hub_configuration,
    topology_from_valve_settings,
    valve_setup_from_hub_configuration,
    ValveSetup,
)
from .anthem_plus.models import (
    DEFAULT_VALVE_MODEL,
    VALVE_MODELS,
    get_valve_model,
)
from .const import (
    CONF_REFRESH_TOKEN,
    CONF_ZONE_OUTLETS,
    CONF_ZONE_SOURCE,
    ZONE_SOURCE_CONTROLLER,
    ZONE_SOURCE_USER,
    ZONE_SOURCE_VALVE,
    CONF_TEMPERATURE_UNIT,
    CONF_TENANT_ID,
    CONF_VALVE_MODEL,
    CONF_WATER_UNITS,
    DOMAIN,
)
from . import coordinator as account_coordinator
from .light_board import entry as board_entry
from .light_board.flow import LightBoardFlowMixin, LightBoardOptionsFlow

_LOGGER = logging.getLogger(__name__)

STEP_USER_SCHEMA = vol.Schema(
    {vol.Required(CONF_USERNAME): str, vol.Required(CONF_PASSWORD): str}
)


def _valve_schema() -> vol.Schema:
    """Dropdown of valve models, labelled by outlet count."""
    options = [
        SelectOptionDict(
            value=model.sku,
            label=f"{model.sku} — {model.total_outlets} outlet"
            f"{'s' if model.total_outlets != 1 else ''}",
        )
        for model in sorted(VALVE_MODELS.values(), key=lambda m: m.total_outlets)
    ]
    return vol.Schema(
        {
            vol.Required(CONF_VALVE_MODEL, default=DEFAULT_VALVE_MODEL): SelectSelector(
                SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN)
            )
        }
    )


class KohlerAnthemPlusConfigFlow(LightBoardFlowMixin, ConfigFlow, domain=DOMAIN):
    """Handle the Kohler Anthem Plus config flow.

    Two kinds of entry share it: a Kohler account per account (``user``, signed in by
    hand), and one Zigbee Anthema boards entry for every board (``zeroconf``, found on the
    network; ``light_board.flow``). A board found later is added to that entry, never given
    an entry of its own. Where the author's ``_dev/`` package is installed, the account entry
    also offers the **Add Zigbee Anthema board** button, a subentry type that shows how to
    get a board and creates nothing; an install from a release offers no subentry type.
    """

    VERSION = 1

    # No options flow, deliberately — removed 2026-08-22 on the owner's decision. Its one
    # option duplicated the Endless Shower switch, which is the better control (visible on
    # the device page, reachable from automations and dashboards), and the flow carried a
    # latent bug besides: saving it replaced the entry's options wholesale with its single
    # key, which would have wiped the stored warmup keys the moment anyone used Configure.
    # The entities that persist to `entry.options` still do; only the dialog is gone.
    # The Zigbee Anthema boards entry has one (every board's Lights to control on one page:
    # it sets one key of each changed board and returns the whole options); the account
    # entry still has none.

    @classmethod
    @callback
    def async_supports_options_flow(cls, config_entry: ConfigEntry) -> bool:
        return board_entry.is_board_entry(config_entry)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        # Raises for the account too, for a Core that never asks the method above.
        if board_entry.is_board_entry(config_entry):
            return LightBoardOptionsFlow()
        raise data_entry_flow.UnknownHandler

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        # The "Add Zigbee Anthema board" button: only where the author's `_dev/` package is
        # installed (it decides: an account with a controller), never in a release. The
        # overlay's function is documented never to raise.
        supported = getattr(account_coordinator.DEV_OVERLAY, "supported_subentry_types", None)
        if supported is None:
            return {}
        return supported(config_entry)

    # Attribute names are deliberately prefixed. Home Assistant's ConfigFlow base class
    # defines read-only properties such as `_reauth_entry_id`, and assigning to one raises
    # AttributeError when the flow is constructed — which surfaces only as a 500 from the
    # config-flow endpoint, with no hint that a name clashed.
    def __init__(self) -> None:
        self._kohler_data: dict[str, Any] = {}
        self._kohler_summary: str = ""
        self._kohler_reauth: bool = False
        self._kohler_topology: tuple[int, int] | None = None
        #: The controller's valves, when its configuration says (one or two, and each
        #: valve's model). Set, setup asks no valve model, whatever the split.
        self._kohler_valve_setup: ValveSetup | None = None
        # Whose answer `_kohler_topology` is: a ZONE_SOURCE_* value, or None when nothing answered.
        self._kohler_zone_source: str | None = None
        self._board_init()

    # ------------------------------------------------------------------ #
    # Step 1: credentials
    # ------------------------------------------------------------------ #
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await self._async_sign_in(
                    user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
                )
            except InvalidCredentials:
                errors["base"] = "invalid_auth"
            except SignInBlocked as err:
                _LOGGER.error("Kohler sign-in blocked: %s", err)
                errors["base"] = "signin_blocked"
            except (AuthError, KohlerError) as err:
                _LOGGER.error("Kohler sign-in failed: %s", err)
                errors["base"] = "cannot_connect"
            else:
                if not self._kohler_data.get("has_device"):
                    errors["base"] = "no_devices"
                else:
                    await self.async_set_unique_id(
                        user_input[CONF_USERNAME].strip().lower()
                    )
                    if not self._kohler_reauth:
                        self._abort_if_unique_id_configured()
                    return await self.async_step_valve()

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_SCHEMA, errors=errors
        )

    async def _async_sign_in(self, username: str, password: str) -> None:
        """Sign in, then read the account to see what hardware is on it."""
        session = async_get_clientsession(self.hass)
        auth = KohlerAuth(session)
        tokens = await auth.async_sign_in(username, password)
        client = KohlerClient(session, auth)
        customer = await client.async_get_customer()

        self._kohler_summary = customer.describe()
        _LOGGER.debug("Kohler account: %s", self._kohler_summary)
        self._kohler_topology = await self._async_detect_topology(client, customer)
        self._kohler_data = {
            CONF_USERNAME: username,
            CONF_REFRESH_TOKEN: tokens.refresh_token,
            CONF_TENANT_ID: tokens.tenant_id,
            CONF_TEMPERATURE_UNIT: customer.temperature_unit,
            CONF_WATER_UNITS: customer.water_units,
            "has_device": bool(customer.supported_devices),
        }

    async def _async_detect_topology(self, client, customer) -> tuple[int, int] | None:
        """Work out the outlet split without asking, if either device will tell us.

        The valve is preferred: ``gcsadvancestate`` is its own account of its hardware and
        needs no controller. A HUB-only account has no valve id to query, so it falls back
        to a controller's zone configuration — the first of them that answers. There,
        `parts` and the zone counts also say one valve or two and each valve's model
        (`valve_setup_from_hub_configuration`); that is kept in `_kohler_valve_setup`.
        """
        self._kohler_valve_setup = None
        self._kohler_zone_source = None
        # The first valve that answers. As with the controllers below, this only decides
        # the entry's model; at setup each valve reads its own layout from the same
        # endpoint, so a second valve of a different model is not held to this answer.
        for valve in customer.gcs_devices:
            try:
                setting = await client.async_get_gcs_settings(valve.device_id)
                detected = topology_from_valve_settings(setting)
                if detected:
                    _LOGGER.debug(
                        "Topology from valve %s: %s", valve.device_id, detected
                    )
                    self._kohler_zone_source = ZONE_SOURCE_VALVE
                    return detected
            except (AuthError, KohlerError) as err:
                _LOGGER.debug(
                    "Could not read valve settings for %s: %s", valve.device_id, err
                )

        # The first controller that answers. This only decides the entry's model — the
        # valve's layout, and the fallback for a controller whose own read fails. At setup
        # the coordinator reads every controller's configuration for itself, so a second
        # bathroom with a different valve is not held to this answer.
        for controller in customer.hub_devices:
            try:
                config = await client.async_get_hub_configuration(controller.device_id)
                configuration = config.get("configuration") or {}
                setup = valve_setup_from_hub_configuration(configuration)
                if setup is not None:
                    _LOGGER.debug(
                        "Valve setup from controller %s: %s, zones %s",
                        controller.device_id,
                        " + ".join(setup.valves),
                        setup.zones,
                    )
                    self._kohler_valve_setup = setup
                    self._kohler_zone_source = ZONE_SOURCE_CONTROLLER
                    return setup.zones
                detected = topology_from_hub_configuration(configuration)
                if detected:
                    _LOGGER.debug(
                        "Topology from controller %s: %s", controller.device_id, detected
                    )
                    self._kohler_zone_source = ZONE_SOURCE_CONTROLLER
                    return detected
            except (AuthError, KohlerError) as err:
                _LOGGER.debug(
                    "Could not read controller configuration for %s: %s",
                    controller.device_id,
                    err,
                )

        _LOGGER.debug("Outlet topology could not be detected; asking the user")
        return None

    # ------------------------------------------------------------------ #
    # Step 2: valve model
    # ------------------------------------------------------------------ #
    async def async_step_valve(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            chosen = get_valve_model(user_input[CONF_VALVE_MODEL])
            split = (chosen.outlets_valve1, chosen.outlets_valve2)
            # A detected split that matched a catalogue model comes back through here with
            # that model, so it keeps whoever detected it; anything else was the user's pick.
            source = (
                self._kohler_zone_source
                if self._kohler_topology == split and self._kohler_zone_source
                else ZONE_SOURCE_USER
            )
            return await self._async_save(chosen.sku, split, source)

        # The controller said which valves it has: skip the question, and save the split
        # it reported. A two-valve split (6 + 3, 6 + 6) matches no catalogue model, so
        # valve 1's model names the entry while the split is the controller's.
        setup = self._kohler_valve_setup
        if setup is not None:
            _LOGGER.info(
                "Detected %s — %s; no valve model needed",
                " + ".join(setup.valves),
                describe_topology(setup.zones),
            )
            return await self._async_save(
                setup.valves[0], setup.zones, ZONE_SOURCE_CONTROLLER
            )

        # Detection succeeded and matches a catalogue model: skip the question entirely.
        detected = self._kohler_topology
        if detected is not None:
            model = model_for_topology(*detected)
            if model.sku in VALVE_MODELS:
                _LOGGER.info(
                    "Detected %s — %s; no valve model needed",
                    model.sku,
                    describe_topology(detected),
                )
                return await self.async_step_valve({CONF_VALVE_MODEL: model.sku})

        return self.async_show_form(
            step_id="valve",
            data_schema=_valve_schema(),
            description_placeholders={"summary": self._kohler_summary},
        )

    async def _async_save(
        self, valve_model: str, zones: tuple[int, int], source: str
    ) -> ConfigFlowResult:
        """Create the entry, or on reauth update it, with a valve model, its split and whose it is.

        `source` is rewritten on reauth too, so an entry saved from a controller's split
        while every valve read failed is corrected by the next sign-in that reads a valve."""
        data = {k: v for k, v in self._kohler_data.items() if k != "has_device"}
        data[CONF_VALVE_MODEL] = valve_model
        data[CONF_ZONE_OUTLETS] = [int(zones[0]), int(zones[1])]
        data[CONF_ZONE_SOURCE] = source
        if self._kohler_reauth:
            entry_id = self.context.get("entry_id")
            entry = (
                self.hass.config_entries.async_get_entry(entry_id)
                if entry_id
                else None
            )
            if entry is not None:
                self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, **data}
                )
                # The explicit reload is required, not belt-and-braces. Reauth usually
                # changes nothing but the refresh token, and `_async_update_listener`
                # deliberately ignores that key — so leaving the reload to the listener
                # would leave `KohlerAuth` holding the dead token that caused the reauth
                # in the first place. Where other fields changed too, the listener may
                # also fire and reload a second time; harmless, and reauth is rare.
                await self.hass.config_entries.async_reload(entry.entry_id)
            return self.async_abort(reason="reauth_successful")

        return self.async_create_entry(
            title=f"Kohler Anthem Plus ({data[CONF_USERNAME]})", data=data
        )

    # ------------------------------------------------------------------ #
    # Reauth
    # ------------------------------------------------------------------ #
    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        """The stored refresh token expired or was revoked; ask for the password again.

        The Zigbee Anthema boards entry has its own reauth, one board at a time (the flow's
        ``board_id`` context): that board's token was refused, and the fix is a press of
        the board's button, not a password."""
        # entry_data is the entry's stored data, so it carries the boards entry's kind.
        if entry_data.get(board_entry.DATA_KIND) == board_entry.KIND_LIGHT_BOARD:
            return await self.async_step_board_reauth()
        self._kohler_reauth = True
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry_id = self.context.get("entry_id")
        entry = (
            self.hass.config_entries.async_get_entry(entry_id) if entry_id else None
        )
        username = (entry.data.get(CONF_USERNAME) if entry else "") or ""
        if user_input is not None:
            merged = {CONF_USERNAME: username, **user_input}
            return await self.async_step_user(merged)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            description_placeholders={"username": username},
        )


# `KohlerAnthemPlusOptionsFlow` stood here until 2026-08-22 — see the note in the config
# flow class above for why it went and what replaced it (nothing needed to: the Endless
# Shower switch was already the real control).
