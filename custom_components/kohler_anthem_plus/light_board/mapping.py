"""The Mirror's mapping: the hub's terms and Home Assistant's lights, in both directions.

``mirror.Mirror`` keeps a board in role ``mirror`` and the real lights in step; these are
the pure functions it uses, and ``mirror`` re-exports every one. No Home Assistant import,
so they are tested offline.

* **Hub → lights** (``hub_to_service``): the hub's level is brightness as-is (1–254); a
  white sets the colour temperature, clamped to the light's own range, only on a light
  that has one; a colour sets ``hs_color`` or ``xy_color`` only on a light with colour.
  Otherwise the colour is dropped and brightness alone goes.
* **Lights → board** (``lights_to_board``): HA's light-group rule. On when any light is
  on, with the brightness and colour of the first light that is on.
* **The loop guard** (``states_match``): each direction remembers the last state it sent,
  in the shape of a ``POST /light`` body (``hub_to_target``), and a change within the
  tolerances of it is an echo. The tolerances cover a light that reports percent (level
  120 comes back as 119–122) and the hub's ten brightness steps, so no table is needed.
* **The Shortcut switch's attributes** (``press_attributes``): the press count, who
  released the last press, and the tap's brightness and colour, read from the hub object
  through ``hub_to_service`` as if for a light that takes every colour mode.

A light is read through anything **State-like**: an object with ``.state`` (a string) and
``.attributes`` (a mapping), as HA's ``State`` is. Nothing here raises on junk input: a
value of the wrong type or out of range is left out.
"""

from __future__ import annotations

import math
import types
from collections.abc import Iterable, Mapping
from typing import Any

# The loop guard's tolerances (the board protocol's units). A light that reports percent
# brings level 120 back as 119–122, and a white's mireds survive a kelvin round trip only
# roughly; within these, two states are the same.
TOL_LEVEL = 3
TOL_CT = 10
TOL_HS = 3
TOL_XY = 200

# The protocol's ranges (§6.1): level 1–254; mireds 1–0xFEFF; hue and sat 0–254; x, y to
# 0xFEFF.
_LEVEL_MIN, _LEVEL_MAX = 1, 254
_CT_MAX = 0xFEFF
_HS_MAX = 254
_XY_MAX = 0xFEFF
_XY_SCALE = 65535

# The board's ``mode``: 0 hue/sat, 1 xy, 2 colour temperature.
_MODE_HS, _MODE_XY, _MODE_CT = 0, 1, 2

# Colour modes that take ``hs_color`` or ``xy_color`` (HA converts between them).
_COLOUR_MODES = frozenset({"hs", "xy", "rgb", "rgbw", "rgbww"})
_CT_MODE = "color_temp"
_COLOUR_KEYS = ("ct", "hs", "xy")


# --------------------------------------------------------------------------- #
# Reading values that may be anything
# --------------------------------------------------------------------------- #
def _int(value: Any, low: int, high: int) -> int | None:
    """An int in range, or ``None``. A bool is never a number here."""
    if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high:
        return value
    return None


def _num(value: Any) -> float | None:
    """A finite number, or ``None``."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = float(value)
        if math.isfinite(value):
            return value
    return None


def _pair(value: Any) -> tuple[float, float] | None:
    if isinstance(value, (list, tuple)) and len(value) == 2:
        first, second = _num(value[0]), _num(value[1])
        if first is not None and second is not None:
            return first, second
    return None


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _attributes(light: Any) -> Mapping[str, Any]:
    attributes = getattr(light, "attributes", None)
    return attributes if isinstance(attributes, Mapping) else {}


def _supported(attributes: Mapping[str, Any]) -> frozenset[str]:
    modes = attributes.get("supported_color_modes")
    if isinstance(modes, str) or not isinstance(modes, Iterable):
        return frozenset()
    return frozenset(str(mode) for mode in modes if isinstance(mode, str))


def is_restored(state: Any) -> bool:
    """Whether a state is Core's START placeholder for an entity that has not loaded yet
    (``unavailable`` with ``restored: true``). A live ``unavailable`` is not marked."""
    return state is not None and _attributes(state).get("restored") is True


def _is_on(light: Any) -> bool:
    return getattr(light, "state", None) == "on"


# --------------------------------------------------------------------------- #
# Hub → lights
# --------------------------------------------------------------------------- #
def hub_to_service(hub: Any, light: Any) -> tuple[str, dict[str, Any]]:
    """The service call for **one** light, from the hub object and that light's own
    attributes: ``("turn_off", {})`` or ``("turn_on", data)``.

    ``("", {})`` when the hub object has no usable ``on``: there is nothing to do.
    Brightness is the hub's level as-is (1–254). A white sets the colour temperature,
    clamped to the light's own range, only on a light that has one; a colour sets
    ``hs_color`` or ``xy_color`` only on a light with colour. Otherwise the colour is
    dropped and brightness alone goes. ``data`` has no ``entity_id``.
    """
    hub = hub if isinstance(hub, Mapping) else {}
    on = _int(hub.get("on"), 0, 1)
    if on is None:
        return "", {}
    if on == 0:
        return "turn_off", {}

    data: dict[str, Any] = {}
    level = _int(hub.get("level"), _LEVEL_MIN, _LEVEL_MAX)
    if level is not None:
        data["brightness"] = level

    attributes = _attributes(light)
    supported = _supported(attributes)
    mode = _int(hub.get("mode"), 0, 2)
    if mode == _MODE_CT and _CT_MODE in supported:
        ct = _int(hub.get("ct"), 1, _CT_MAX)
        if ct is not None:
            kelvin = round(1_000_000 / ct)
            low = _num(attributes.get("min_color_temp_kelvin"))
            high = _num(attributes.get("max_color_temp_kelvin"))
            if high is not None:
                kelvin = min(kelvin, round(high))
            if low is not None:
                kelvin = max(kelvin, round(low))
            data["color_temp_kelvin"] = kelvin
    elif mode == _MODE_HS and supported & _COLOUR_MODES:
        hue = _int(hub.get("hue"), 0, _HS_MAX)
        sat = _int(hub.get("sat"), 0, _HS_MAX)
        if hue is not None and sat is not None:
            # 254 is 360°, which HA accepts (its range is inclusive).
            data["hs_color"] = (hue * 360 / _HS_MAX, sat * 100 / _HS_MAX)
    elif mode == _MODE_XY and supported & _COLOUR_MODES:
        x = _int(hub.get("x"), 0, _XY_MAX)
        y = _int(hub.get("y"), 0, _XY_MAX)
        if x is not None and y is not None:
            data["xy_color"] = (x / _XY_SCALE, y / _XY_SCALE)
    return "turn_on", data


def hub_to_target(obj: Any) -> dict[str, Any]:
    """The hub object, or the board's ``light`` object (the same keys), in the shape of a
    ``POST /light`` body: ``{"on", "level"?, one of "ct" / "hs" / "xy"}``. ``None`` and
    out-of-range fields are left out; an object without a usable ``on`` gives ``{}``."""
    obj = obj if isinstance(obj, Mapping) else {}
    on = _int(obj.get("on"), 0, 1)
    if on is None:
        return {}
    if on == 0:
        return {"on": 0}
    target: dict[str, Any] = {"on": 1}
    level = _int(obj.get("level"), _LEVEL_MIN, _LEVEL_MAX)
    if level is not None:
        target["level"] = level
    mode = _int(obj.get("mode"), 0, 2)
    if mode == _MODE_CT:
        ct = _int(obj.get("ct"), 1, _CT_MAX)
        if ct is not None:
            target["ct"] = ct
    elif mode == _MODE_HS:
        hue = _int(obj.get("hue"), 0, _HS_MAX)
        sat = _int(obj.get("sat"), 0, _HS_MAX)
        if hue is not None and sat is not None:
            target["hs"] = [hue, sat]
    elif mode == _MODE_XY:
        x = _int(obj.get("x"), 0, _XY_MAX)
        y = _int(obj.get("y"), 0, _XY_MAX)
        if x is not None and y is not None:
            target["xy"] = [x, y]
    return target


# --------------------------------------------------------------------------- #
# Lights → board
# --------------------------------------------------------------------------- #
def _colour(attributes: Mapping[str, Any]) -> dict[str, Any]:
    """At most one colour key, preferring the one the light's ``color_mode`` says it is
    in; a light in a mode without colour (brightness, white) gives none."""
    mode = attributes.get("color_mode")
    if mode == _CT_MODE:
        order: tuple[str, ...] = ("ct",)
    elif mode == "xy":
        order = ("xy",)
    elif mode in _COLOUR_MODES:
        order = ("hs",)
    elif mode is None:
        order = _COLOUR_KEYS
    else:
        order = ()
    for key in order:
        if key == "ct":
            kelvin = _num(attributes.get("color_temp_kelvin"))
            if kelvin is not None and kelvin > 0:
                return {"ct": _clamp(round(1_000_000 / kelvin), 1, _CT_MAX)}
        elif key == "hs":
            pair = _pair(attributes.get("hs_color"))
            if pair is not None:
                hue = _clamp(round(pair[0] * _HS_MAX / 360), 0, _HS_MAX)
                sat = _clamp(round(pair[1] * _HS_MAX / 100), 0, _HS_MAX)
                return {"hs": [hue, sat]}
        else:
            pair = _pair(attributes.get("xy_color"))
            if pair is not None:
                x = _clamp(round(pair[0] * _XY_SCALE), 0, _XY_MAX)
                y = _clamp(round(pair[1] * _XY_SCALE), 0, _XY_MAX)
                return {"xy": [x, y]}
    return {}


def lights_to_board(states: Iterable[Any]) -> dict[str, Any]:
    """The ``POST /light`` body for the mirrored lights together, by HA's light-group
    rule: on when any light is on, with the brightness and colour of the first light that
    is on. ``unavailable``, ``unknown`` and a missing light (``None``) count as off; none
    on gives ``{"on": 0}``."""
    try:
        first = next(light for light in states if _is_on(light))
    except (StopIteration, TypeError):
        return {"on": 0}
    attributes = _attributes(first)
    body: dict[str, Any] = {"on": 1}
    brightness = _num(attributes.get("brightness"))
    if brightness is not None:
        body["level"] = _clamp(round(brightness), _LEVEL_MIN, _LEVEL_MAX)
    body.update(_colour(attributes))
    return body


def states_match(a: Any, b: Any) -> bool:
    """Whether two bodies are the same state within the tolerances. ``on`` is always
    compared. Any other field missing on either side is ignored, except that two
    different colour keys (``ct`` on one side, ``hs`` on the other) are a difference."""
    a = a if isinstance(a, Mapping) else {}
    b = b if isinstance(b, Mapping) else {}
    if a.get("on") != b.get("on"):
        return False
    if not _near(a.get("level"), b.get("level"), TOL_LEVEL):
        return False
    colour_a = [key for key in _COLOUR_KEYS if key in a]
    colour_b = [key for key in _COLOUR_KEYS if key in b]
    if colour_a and colour_b and colour_a != colour_b:
        return False
    if not _near(a.get("ct"), b.get("ct"), TOL_CT):
        return False
    for key, tolerance in (("hs", TOL_HS), ("xy", TOL_XY)):
        pair_a, pair_b = _pair(a.get(key)), _pair(b.get(key))
        if pair_a is not None and pair_b is not None:
            gaps = [abs(x - y) for x, y in zip(pair_a, pair_b, strict=True)]
            if key == "hs":
                # Hue is a circle (0 and 254 are both red): a light that reports 359.6
                # degrees for the hub's 0 is the same colour, not a change.
                gaps[0] = min(gaps[0], _HS_MAX - gaps[0])
            if any(gap > tolerance for gap in gaps):
                return False
    return True


def _near(a: Any, b: Any, tolerance: int) -> bool:
    first, second = _num(a), _num(b)
    if first is None or second is None:
        return True
    return abs(first - second) <= tolerance


# --------------------------------------------------------------------------- #
# The Shortcut switch
# --------------------------------------------------------------------------- #
# A State-like light that takes every colour mode and gives no kelvin range: the tap's
# colour is shown as the hub sent it, unclamped, because there is no light to clamp to.
_ANY_LIGHT = types.SimpleNamespace(
    state="on", attributes={"supported_color_modes": ["color_temp", "hs", "xy"]}
)


def press_attributes(button: Mapping | Any, hub: Mapping | Any) -> dict[str, Any]:
    """The Shortcut switch's attributes, from the board's ``button`` and ``hub`` objects.

    ``press`` (the count since the board started) and ``released_by`` (``ha``, ``hub``,
    ``timeout``) from the button; ``brightness`` and one of ``color_temp_kelvin``,
    ``hs_color``, ``xy_color`` from what the touchscreen last sent, in the units a light
    takes. They follow the hub object as it is now, not a copy kept from the press: a
    change while the press is held is part of that press. When the hub last said Off, or
    has no usable ``on``, there are no light values. A key is present only when its value
    is known, and junk never raises.
    """
    button = button if isinstance(button, Mapping) else {}
    data: dict[str, Any] = {}
    press = button.get("press")
    if isinstance(press, int) and not isinstance(press, bool):
        data["press"] = press
    released_by = button.get("release_by")
    if isinstance(released_by, str) and released_by:
        data["released_by"] = released_by
    data.update(hub_to_service(hub, _ANY_LIGHT)[1])  # ATTRS:hub
    return data
