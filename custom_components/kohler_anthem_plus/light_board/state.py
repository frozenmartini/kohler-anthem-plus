"""The board's state object (``GET /state``, ``GET /events``), read defensively.

The board owns the schema (the board protocol §5). This reads it the way the valve code
reads Kohler's: a missing or mistyped field is ``None`` or empty, never an exception, so
a board a firmware release ahead or behind still shows what it can.

No Home Assistant imports, so it is tested offline.
"""

from __future__ import annotations

import re
from typing import Any

ROLES = ("none", "mirror", "shortcut")
# The Mode the user picks (the select): ``light`` is the wire's ``mirror``, and ``switch`` and
# ``button`` are both the wire's ``shortcut``; which of the two is Home Assistant's own
# choice, kept in the board's options in the entry.
MODES = ("none", "light", "switch", "button")

# ``zigbee.group`` (the board protocol §5): the hub's group id as hex, ``"0x000A"``.
_HEX_GROUP = re.compile(r"(?:0[xX])?[0-9A-Fa-f]{1,4}")
_GROUP_LETTERS = {0x000A: "A", 0x000B: "B", 0x000C: "C"}


def apply_change(state: dict[str, Any], change: dict[str, Any]) -> dict[str, Any]:
    """A ``change`` event replaces each top-level key it carries, whole. No deeper
    merging: that is the contract."""
    return {**state, **change}


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _int(value: Any) -> int | None:
    # bool is an int in Python, and never a number here.
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


class BoardState:
    """A read-only view of one state object. ``raw`` is the object as the board sent
    it (after the changes applied to it), for diagnostics."""

    def __init__(self, raw: dict[str, Any]) -> None:
        self.raw = raw

    # -- the top-level objects --------------------------------------------- #
    @property
    def board(self) -> dict[str, Any]:
        return _dict(self.raw.get("board"))

    @property
    def settings(self) -> dict[str, Any]:
        return _dict(self.raw.get("settings"))

    @property
    def zigbee(self) -> dict[str, Any]:
        return _dict(self.raw.get("zigbee"))

    @property
    def light(self) -> dict[str, Any]:
        return _dict(self.raw.get("light"))

    @property
    def hub(self) -> dict[str, Any]:
        raw = self.raw
        return _dict(raw["controller"] if "controller" in raw else raw.get("hub"))  # WIRE:controller

    @property
    def button(self) -> dict[str, Any]:
        return _dict(self.raw.get("button"))

    @property
    def update(self) -> dict[str, Any]:
        return _dict(self.raw.get("update"))

    # -- board ---------------------------------------------------------------- #
    @property
    def fw(self) -> str | None:
        return _str(self.board.get("fw"))

    @property
    def name(self) -> str | None:
        return _str(self.board.get("name"))

    @property
    def board_id(self) -> str | None:
        return _str(self.board.get("id"))

    @property
    def ip(self) -> str | None:
        return _str(self.board.get("ip"))

    @property
    def rssi(self) -> int | None:
        return _int(self.board.get("rssi"))

    @property
    def uptime_s(self) -> int | None:
        return _int(self.board.get("uptime_s"))

    @property
    def ota_state(self) -> str | None:
        return _str(self.board.get("ota_state"))

    # -- settings ------------------------------------------------------------- #
    @property
    def role(self) -> str | None:
        return _str(self.settings.get("role"))

    # -- zigbee --------------------------------------------------------------- #
    @property
    def joined(self) -> bool | None:
        return _bool(self.zigbee.get("joined"))

    @property
    def short(self) -> str | None:
        return _str(self.zigbee.get("short"))

    @property
    def channel(self) -> int | None:
        return _int(self.zigbee.get("channel"))

    @property
    def last_rx_s(self) -> int | None:
        return _int(self.zigbee.get("last_rx_s"))

    @property
    def ieee(self) -> str | None:
        return _str(self.zigbee.get("ieee"))

    @property
    def group(self) -> str | None:
        """The controller's light group the board sits in (``"0x000A"``), or ``None``."""
        return _str(self.zigbee.get("group"))

    @property
    def zigbee_group(self) -> str | None:
        """The group's letter, ``"A"``, ``"B"`` or ``"C"``, read from :attr:`group`
        (``0x000A`` is A; hex, with or without the ``0x``, in either case). Any other value,
        or none, is ``None``: the hub-following watch (``following.py``) then watches
        nothing."""
        raw = self.group
        if raw is None or not _HEX_GROUP.fullmatch(raw):
            return None
        return _GROUP_LETTERS.get(int(raw, 16))

    # -- hub: what the hub has asked for (the Mirror reacts to ``seq``) ---------- #
    @property
    def hub_seq(self) -> int | None:
        return _int(self.hub.get("seq"))

    @property
    def hub_on(self) -> int | None:
        return _int(self.hub.get("on"))

    @property
    def hub_level(self) -> int | None:
        return _int(self.hub.get("level"))

    @property
    def hub_mode(self) -> int | None:
        return _int(self.hub.get("mode"))

    @property
    def hub_ct(self) -> int | None:
        return _int(self.hub.get("ct"))

    @property
    def hub_hue(self) -> int | None:
        return _int(self.hub.get("hue"))

    @property
    def hub_sat(self) -> int | None:
        return _int(self.hub.get("sat"))

    @property
    def hub_x(self) -> int | None:
        return _int(self.hub.get("x"))

    @property
    def hub_y(self) -> int | None:
        return _int(self.hub.get("y"))

    # -- light: the fake bulb's own attributes --------------------------------- #
    @property
    def light_on(self) -> int | None:
        return _int(self.light.get("on"))

    @property
    def light_level(self) -> int | None:
        return _int(self.light.get("level"))

    @property
    def light_mode(self) -> int | None:
        return _int(self.light.get("mode"))

    @property
    def light_ct(self) -> int | None:
        return _int(self.light.get("ct"))

    @property
    def light_hue(self) -> int | None:
        return _int(self.light.get("hue"))

    @property
    def light_sat(self) -> int | None:
        return _int(self.light.get("sat"))

    @property
    def light_by(self) -> str | None:
        """Who set the light last: ``zigbee`` (the Zigbee controller), ``api`` (HA's own
        change), ``self`` or ``restore``. A board before firmware 0.7.0 sends ``hub`` for
        ``zigbee`` and ``ha`` for ``api``."""
        return _str(self.light.get("by"))

    # -- button (Switch or Button mode) ------------------------------------------ #
    @property
    def held(self) -> bool | None:
        """A press is pushed and not yet released. Always false outside Switch or Button
        mode (the wire's ``shortcut`` role)."""
        return _bool(self.button.get("held"))

    @property
    def press(self) -> int | None:
        """Presses since the board started; frozen outside Switch or Button mode."""
        return _int(self.button.get("press"))

    @property
    def release_by(self) -> str | None:
        """Who released the last press: ``api`` (or ``ha`` from a board before 0.7.0),
        ``zigbee`` (or ``hub``), or ``none``. A board before firmware 0.8.0 may also say
        ``timeout``; the string passes through unchanged."""
        return _str(self.button.get("release_by"))

    # -- update (the firmware push, the board protocol §5 and §6.5) ------------ #
    @property
    def update_state(self) -> str | None:
        """``idle``, ``receiving``, ``verifying`` or ``rebooting``."""
        return _str(self.update.get("state"))

    @property
    def update_percent(self) -> int | None:
        """How much of the image has arrived, while ``receiving``."""
        return _int(self.update.get("percent"))

    @property
    def update_version(self) -> str | None:
        """The version being installed, once the board has read it from the image."""
        return _str(self.update.get("version"))

    @property
    def update_error(self) -> str | None:
        """The code of the last refusal after the image started (``sha_mismatch`` …).
        It stays until the next update starts."""
        return _str(self.update.get("error"))
