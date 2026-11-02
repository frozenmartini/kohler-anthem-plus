"""The Kohler account's "Add Zigbee Anthema board" button: four pages that show how to get one.

Home Assistant puts the button on the integration page next to **Add hub**, because the
account entry offers a *subentry type* (``zigbee_anthema_board``). It is offered only to an
account that has a Kohler Anthem+ controller (a device of ``CONTROLLER_MODEL`` in the device
registry), because the board turns that touchscreen into a switch.

* **After the next restart.** Core asks the entry for its subentry types once, on the first
  read, and keeps the answer until Home Assistant restarts. A new account, or a controller
  added to an account, therefore shows the button after the next restart. Nothing here
  resets that cached answer.
* **Information only.** Start shows what the board is (page 1, with a line on whether the
  browser in use can flash it); Next shows the install page's link (page 2) and the pairing
  code for Kohler Anthem+ (page 3); the last Next ends on a closing page that says where the
  board will appear. The flow **adds nothing**: no subentry, no entry, no registry write, no
  network call. A board is still added by discovery alone (``flow``).
* **The pictures** (the board's photo and the pairing code) are served from ``static/`` at
  ``STATIC_URL``, registered the first time the flow opens, once per Home Assistant run. A
  Home Assistant without ``http`` (a bare test) skips that and the pages still work. Static
  files need no login: nothing private may ever go in ``static/``.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.core import HomeAssistant, async_get_hass_or_none
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.http import current_request

from ..const import CONTROLLER_MODEL, STATIC_URL, SUBENTRY_ADD_BOARD
from . import entry as board_entry
from .browser import browser_line

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import Any

_LOGGER = logging.getLogger(__name__)

# The ``hass.data`` key that says the static path is registered. A key of its own, outside
# ``hass.data[DOMAIN]``, which holds accounts only.
STATIC_FLAG = "kohler_anthem_plus_static"

STATIC_DIR = Path(__file__).parent / "static"
PHOTO_FILE = "nanoc6.png"
QR_FILE = "pairing-qr.png"

# M5Stack's shop page for the NanoC6 Dev Kit (checked 2026-11-01), and the Zigbee Anthema
# project's web installer.
BUY_URL = "https://shop.m5stack.com/products/m5stack-nanoc6-dev-kit"
INSTALL_URL = "https://frozenmartini.github.io/zigbee-anthema/"


def account_has_controller(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Whether the account has a Kohler Anthem+ controller device (disabled ones count)."""
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return any(device.model == CONTROLLER_MODEL for device in devices)  # ADD:controller


def supported_subentry_types(entry: ConfigEntry) -> dict[str, type[ConfigSubentryFlow]]:
    """The subentry types the account entry offers: the button, or nothing. Never raises."""
    try:
        if board_entry.is_board_entry(entry):
            return {}
        hass = async_get_hass_or_none()
        if hass is None or not account_has_controller(hass, entry):
            return {}
    except Exception:  # noqa: BLE001 - a failed check must never break the integrations page
        _LOGGER.debug("Add Zigbee Anthema board: the controller check failed", exc_info=True)
        return {}
    return {SUBENTRY_ADD_BOARD: AddBoardSubentryFlow}


async def async_register_images(hass: HomeAssistant) -> None:
    """Serve ``static/`` at ``STATIC_URL``, once per Home Assistant run."""
    if STATIC_FLAG in hass.data:  # ADD:static-once
        return
    register = getattr(getattr(hass, "http", None), "async_register_static_paths", None)
    if register is None:
        return
    # Set before the await, so a second flow opened meanwhile does not register again.
    hass.data[STATIC_FLAG] = True
    from homeassistant.components.http import StaticPathConfig

    try:
        await register([StaticPathConfig(STATIC_URL, str(STATIC_DIR), cache_headers=False)])
    except RuntimeError:
        _LOGGER.debug("Add Zigbee Anthema board: the static path was already registered")
    except Exception:  # noqa: BLE001 - the pictures are optional; the pages must still open
        # Anything else: the path is not registered, so let the next flow try again.
        hass.data.pop(STATIC_FLAG, None)
        _LOGGER.debug("Add Zigbee Anthema board: the static path failed to register", exc_info=True)


def _user_agent() -> str | None:
    """The User-Agent of the request that opened the flow, or ``None`` (a test, a websocket)."""
    request = current_request.get()
    headers = getattr(request, "headers", None)
    if headers is None:
        return None
    value = headers.get("User-Agent")
    return value if isinstance(value, str) else None


class AddBoardSubentryFlow(ConfigSubentryFlow):
    """Three information pages and a closing page. Creates nothing."""

    async def async_step_user(
        self, user_input: Mapping[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Page 1: what the board is, where to buy it, and whether this browser can flash it."""
        if user_input is not None:
            return await self.async_step_install()
        await async_register_images(self.hass)
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({}),
            description_placeholders={
                "photo_url": f"{STATIC_URL}/{PHOTO_FILE}",
                "buy_url": BUY_URL,
                "browser": browser_line(_user_agent()),
            },
            last_step=False,
        )

    async def async_step_install(
        self, user_input: Mapping[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Page 2: the install page's link and the three things to do there."""
        if user_input is not None:
            return await self.async_step_pair()
        return self.async_show_form(
            step_id="install",
            data_schema=vol.Schema({}),
            description_placeholders={"install_url": INSTALL_URL},
            last_step=False,
        )

    async def async_step_pair(
        self, user_input: Mapping[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Page 3: pairing the board with Kohler Anthem+; then the closing page."""
        if user_input is not None:
            return self.async_abort(reason="next_steps")
        return self.async_show_form(
            step_id="pair",
            data_schema=vol.Schema({}),
            description_placeholders={"qr_url": f"{STATIC_URL}/{QR_FILE}"},
            last_step=False,
        )
