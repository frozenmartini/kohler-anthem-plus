"""Detect how many outlets sit on each valve, without asking the user.

Two sources, both verified live, in preference order:

1. **The valve itself** — ``gcs-state/gcsadvancestate/{deviceId}`` returns a
   ``valveSettings[]`` array with ``noOfOutlets`` per valve. Authoritative, and needs no
   controller. Only available when the account has a GCS device.
2. **The controller** — ``hub-configuration/{deviceId}`` reports ``configuredoutlets`` and
   the outlet type in each of six slots per zone. The only option on a HUB-only account,
   which by definition has no valve id to query.

Either yields the split directly, so nothing has to be inferred from a flat outlet count or
from gaps in outlet ids. (Outlet ids turn out to be dense ``0..N-1`` with the zone boundary
at N/2, but that arithmetic is never needed: both sources group outlets by valve already.)

Detection can still fail — an unreachable device, an unexpected payload — so callers must
keep a manual fallback.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from .models import SKU_BY_OUTLETS, VALVE_MODELS

_LOGGER = logging.getLogger(__name__)

# valveSettings entries are named "Valve1", "Valve2", … in order.
_VALVE_PREFIX = "valve"

# The controller's two zones and their six outlet slots in `hub-configuration`. With one valve
# each zone holds half of it (up to three outlets); with two valves each zone is a whole valve,
# up to six (Kohler's System Controller Homeowners Guide, "Double Valve Setups").
_HUB_ZONES = (("1", "zoneone", "zoneOne"), ("2", "zonetwo", "zoneTwo"))
_HUB_SLOTS = ("outletone", "outlettwo", "outletthree", "outletfour", "outletfive", "outletsix")
MAX_OUTLETS_PER_ZONE = len(_HUB_SLOTS)


def _as_int(value: object) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def topology_from_valve_settings(setting: dict) -> tuple[int, int] | None:
    """Read ``(outlets_valve1, outlets_valve2)`` from a valve settings block.

    ``setting`` is the ``setting`` object of a ``gcsadvancestate`` response. Its
    ``valveSettings`` array carries all eight valve slots; unpopulated ones report
    ``noOfOutlets`` of 0.

    The sibling ``outlets`` total is deliberately ignored — it was ``null`` on the tested
    system while the per-valve counts were correct.
    """
    entries = (setting or {}).get("valveSettings")
    if not isinstance(entries, list):
        return None

    counts: dict[int, int] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("valve") or "").strip().lower()
        if not name.startswith(_VALVE_PREFIX):
            continue
        index = _as_int(name[len(_VALVE_PREFIX) :])
        if index in (1, 2):
            counts[index] = _as_int(entry.get("noOfOutlets"))

    first, second = counts.get(1, 0), counts.get(2, 0)
    if first <= 0:
        return None
    return first, second


def _typed_slots(zone: dict) -> int:
    """The highest of a zone's six slots with an outlet type set, 1-based; 0 for none.

    The Konnect app draws a zone's outlet icons from these slots and treats ``null`` and
    ``0`` as empty, so this is the same reading.
    """
    highest = 0
    for position, key in enumerate(_HUB_SLOTS, start=1):
        if _as_int(zone.get(key)) != 0:
            highest = position
    return highest


def _zone_outlets(zone: dict) -> int:
    """One zone's outlet count: ``configuredoutlets`` or the highest typed slot, the larger.

    The two agree on every capture so far (one valve, 3 + 3). On a two-valve system nobody
    has captured which of them counts a whole six-port zone, so the larger one is taken:
    it never hides an outlet the app would draw.
    """
    count = max(_as_int(zone.get("configuredoutlets")), _typed_slots(zone))
    return min(count, MAX_OUTLETS_PER_ZONE)


def topology_from_hub_configuration(configuration: dict) -> tuple[int, int] | None:
    """Read ``(zone1, zone2)`` outlet counts from a ``hub-configuration`` response.

    Used for HUB-only accounts, which have no valve to query directly, and for every
    controller's own layout.

    Reads the zones, **not** ``parts.valve1``/``valve2``. Those count physical valve units,
    while the zones are what the controller reports outlets by — so a single 6-outlet unit
    reports ``parts.valve2: NotConnected`` while genuinely having a populated zone 2, and two
    valves make each zone a whole valve of up to six outlets. See ``_zone_outlets``.
    """
    config = configuration or {}
    first = _zone_outlets(config.get("zoneone") or {})
    second = _zone_outlets(config.get("zonetwo") or {})
    if first <= 0:
        return None
    return first, second



@dataclass(frozen=True)
class ValveSetup:
    """The valves on one Anthem Plus system controller, read from its configuration.

    ``valves`` holds each valve body's SKU, valve 1 first; ``zones`` is the controller's
    ``(zone1, zone2)`` outlet split.
    """

    valves: tuple[str, ...]
    zones: tuple[int, int]

    @property
    def two_valves(self) -> bool:
        return len(self.valves) == 2


def _connected(parts: dict, key: str) -> bool:
    return str(parts.get(key) or "").strip().lower() == "connected"


def _configured(config: dict, zone_key: str) -> int:
    zone = config.get(zone_key)
    return _as_int(zone.get("configuredoutlets")) if isinstance(zone, dict) else 0


def valve_setup_from_hub_configuration(configuration: dict) -> ValveSetup | None:
    """Work out one valve or two, and each valve's model, from ``hub-configuration``.

    The rule, from the owner's hardware and Kohler's product line:

    - ``parts.valve2`` Connected: **two valves**. Each zone is a whole valve, so each
      zone's ``configuredoutlets`` is that valve's total: 2 K-28209, 3 K-28210,
      4 K-28211, 6 K-28212. The two can be different models.
    - Otherwise **one valve** (``parts.valve1`` Connected). A zone 2 count of 1–3 means
      a two-zone valve: 2 + 2 is K-28211, 3 + 3 is K-28212. Zone 2 missing, null or
      ``"0"`` means a one-zone valve: zone 1 at 2 is K-28209, 3 is K-28210, and zone 2
      has no outlets. A zone 2 count above 3 fits no single valve.

    ``about`` (valve firmware) is not used. Returns ``None`` when ``parts`` is missing,
    ``valve1`` is not Connected, or a count fits no real valve; callers then fall back to
    :func:`topology_from_hub_configuration`.
    """
    config = configuration if isinstance(configuration, dict) else {}
    parts = config.get("parts")
    if not isinstance(parts, dict) or not _connected(parts, "valve1"):
        return None
    first = _configured(config, "zoneone")
    second = _configured(config, "zonetwo")

    if _connected(parts, "valve2"):
        valve1, valve2 = SKU_BY_OUTLETS.get(first), SKU_BY_OUTLETS.get(second)
        if valve1 is None or valve2 is None:
            return None
        return ValveSetup(valves=(valve1, valve2), zones=(first, second))

    if second > 3:
        # One valve body has at most three outlets per zone; a bigger zone 2 without
        # `valve2` is a payload no real valve sends. No answer, rather than a one-zone
        # model that would drop zone 2's outlets.
        return None
    if 1 <= second <= 3:
        zones = (first, second)
    else:
        zones = (first, 0)
    for sku, model in VALVE_MODELS.items():
        if (model.outlets_valve1, model.outlets_valve2) == zones:
            return ValveSetup(valves=(sku,), zones=zones)
    return None

def hub_zone_layout(configuration: dict) -> dict[str, dict[str, object]]:
    """What a ``hub-configuration`` says about each zone, for diagnostics.

    The raw counts, the highest typed slot, and the firmware of the valve body in that zone
    (``about.zoneOne``: ``{"valveOne": "10", "valveTwo": null}``, null meaning none plugged
    in). Firmware versions only: nothing identifying.

    Diagnostics only, and it runs in the setup seed before the layout is applied, so an
    odd shape gives empty fields here rather than an exception.
    """

    def as_dict(value: object) -> dict:
        return value if isinstance(value, dict) else {}

    config = as_dict(configuration)
    about = as_dict(config.get("about"))
    layout: dict[str, dict[str, object]] = {}
    for number, zone_key, about_key in _HUB_ZONES:
        zone = as_dict(config.get(zone_key))
        bodies = about.get(about_key) or {}
        layout[number] = {
            "configuredoutlets": zone.get("configuredoutlets"),
            "portsavailable": zone.get("portsavailable"),
            "typed_slots": _typed_slots(zone),
            "valve_firmware": {
                key: bodies.get(key) for key in ("valveOne", "valveTwo")
            } if isinstance(bodies, dict) else None,
        }
    return layout


def describe(topology: tuple[int, int]) -> str:
    """A short human summary, e.g. ``"2 zones, 3 + 3 outlets"``."""
    first, second = topology
    if not second:
        return f"1 zone, {first} outlet{'s' if first != 1 else ''}"
    return f"2 zones, {first} + {second} outlets"
