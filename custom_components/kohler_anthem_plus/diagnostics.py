"""Diagnostics for Kohler Anthem Plus — the "Download diagnostics" button.

One report, many buttons: the config entry and every device page (the Anthem Valve and
each Anthem Plus controller) all produce the **same** payload, by design — a hardware
report should describe the whole installation, because the products are one plumbing
system and half a picture has repeatedly misled this project (see
``docs/architecture.md``). The only per-button difference is the ``requested_for`` field
saying which button was pressed.

What this is for: **hardware validation reports.** Every claim in this integration is
verified against exactly one installation (a K-28212 + controller), and the support matrix
in the README only moves on evidence. This file is the evidence: model and outlet split as
detected, which devices exist, what the valve and controller are reporting, whether limits
arrived. A user on unverified hardware attaches this JSON to a "hardware report" issue and
that model's row can be marked verified.

What deliberately stays out: credentials (refresh token), account identity (username,
tenant id), and the mobile registration id — the identity this integration connects to
Kohler's MQTT broker with. Preset and favourite *names* are the owner's own words and stay
out too; counts carry the signal.

What stays in, on purpose: Kohler's device ids (``gcs-…``, ``hub-…``). A device id is how
Konnect names every product on an account — the valve, the controller, and anything else
Kohler sells with an app (kitchen faucets, toilets, …) — and every MQTT message from the
cloud carries one to say which device it is about; that is how this integration routes a
message to the right valve. Since 0.4.1 the ids also key the per-valve settings in the
entry, and they are what tells one valve's rows from another's on an account with
several. They carry no access on their own — every cloud call needs the account
credentials above, and the MQTT identity is the registration id, not the shower's — and
the project's own documentation quotes them freely. An earlier version of this docstring
promised they were redacted; they never were, and there is no reason for them to be.
Wording corrected 2026-09-10: @kedube's fork relabels them in its own reports, which is
what surfaced the mismatch here; the relabelling itself was not taken up, for the reasons
above.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry

from .const import (
    CONF_MOBILE_DEVICE_ID,
    CONF_REFRESH_TOKEN,
    CONF_TENANT_ID,
    DOMAIN,
    RELEASES_KEY,
)
from .coordinator import Controller, KohlerAnthemPlusCoordinator, Valve
from .light_board import entry as board_entry
from .light_board import store

# A board's row in the boards entry: the token never leaves Home Assistant.
_BOARD_REDACT = {store.ROW_TOKEN}

# Entry.data/options keys whose VALUES are secrets or identity. Everything else in the
# entry is validation-relevant configuration (model choice, outlet split, units, learned
# run times) and passes through.
TO_REDACT = {
    CONF_USERNAME,
    CONF_REFRESH_TOKEN,
    CONF_TENANT_ID,
    CONF_MOBILE_DEVICE_ID,
}


def _word(word: Any) -> dict[str, Any] | None:
    """One zone's valve word: the wire hex verbatim, then the decoded reading.

    ``raw`` is the word exactly as it arrived (empty for a word seeded from REST, which
    carries no wire form) — included first because the raw word is what settles disputes
    when a decode is questioned on foreign hardware.
    """
    if word is None:
        return None
    return {
        "raw": word.raw or None,
        "temperature_celsius": word.temperature_celsius,
        "flow_percent": word.flow_percent,
        "outlet_mask": word.outlet_mask,
        "paused": word.paused,
        "at_temperature": word.at_temperature,
        "at_flow": word.at_flow,
        "error_flag": word.error_flag,
        "measured_temperature_celsius": word.measured_temperature_celsius,
        "measured_flow_percent": word.measured_flow_percent,
    }


def _valve_report(valve: Valve) -> dict[str, Any]:
    """One valve's state, limits, and its own Endless Shower and warm-up settings."""
    gcs = valve.gcs_state
    model = valve.model
    return {
        # The layout this valve actually decodes with — its own, which can differ from the
        # entry's `model` when the account has several valves.
        "model": {
            "sku": model.sku,
            "outlets_valve1": model.outlets_valve1,
            "outlets_valve2": model.outlets_valve2,
        },
        "zone_words": {str(zone): _word(gcs.zone_word(zone)) for zone in model.zones},
        "is_running": gcs.is_running,
        "is_paused": gcs.is_paused,
        "warmup_mode": gcs.warmup_mode,
        "warmup_in_progress": gcs.warmup_in_progress,
        "active_preset_id": gcs.active_preset_id,
        "presets": {
            "slots_seen": len(gcs.presets),
            "selectable": sum(1 for p in gcs.presets.values() if p.is_selectable),
            "experiences": sum(1 for p in gcs.presets.values() if p.is_experience),
            "empty": sum(1 for p in gcs.presets.values() if p.is_empty),
        },
        # Keyed by the device's own 0-based outLetId. Fills in gradually over MQTT
        # and REST; a missing outlet means "never announced", not zero.
        "outlet_limits": {
            str(outlet_id): {
                "minimum_flow_byte": lim.minimum_flow_byte,
                "maximum_flow_byte": lim.maximum_flow_byte,
                "maximum_run_time": lim.maximum_run_time,
                "default_flow_byte": lim.default_flow_byte,
            }
            for outlet_id, lim in sorted(gcs.outlet_limits.items())
        },
        "last_update": gcs.last_update,
        "cloud_connected": valve.cloud_watch.connected,
        "connectivity": valve.cloud_watch.attributes,
        "endless_shower": {
            "enabled": valve.restart_on_runtime_cutoff,
            "run_times_seconds": {
                str(k): v for k, v in sorted(valve.outlet_run_times.items())
            },
            "armed_zones": valve.armed_zones,
            "zones_awaiting_run_time": valve.zones_awaiting_run_time,
            "flowing_for_seconds": {
                str(zone): valve.zone_flowing_for(zone) for zone in model.zones
            },
        },
        "warmup": {
            "mode": gcs.warmup_mode,
            "auto_restore": valve.warmup_auto_restore,
            "restores_to": valve.last_warmup_mode,
        },
    }


def _controller_report(controller: Controller) -> dict[str, Any]:
    """One controller's state, capabilities and layout. Device id deliberately absent."""
    hub = controller.state
    caps = controller.capabilities
    model = controller.model
    return {
        # The layout this controller actually decodes with — its own, which can differ
        # from the entry's `model` above when the account has several controllers.
        "model": {
            "sku": model.sku,
            "outlets_valve1": model.outlets_valve1,
            "outlets_valve2": model.outlets_valve2,
        },
        # What `hub-configuration` said per zone: shows how the layout above was chosen, and
        # what a two-valve system reports (no capture of one exists yet).
        "zone_layout": controller.zone_layout,
        # One valve or two and each one's model, from `parts` and the zone counts; empty
        # when the configuration did not say (the layout above then came from the zones).
        "valve_models": list(controller.valve_models),
        "zones": {
            str(zone): {
                "status": getattr(z, "status", None),
                "outlets": list(getattr(z, "outlets", ()) or ()),
            }
            for zone, z in sorted(hub.zones.items())
        },
        "is_running": hub.is_running,
        "shower_warmup": hub.shower_warmup,
        "music_on": hub.music_on,
        "steam_on": hub.steam_on,
        "light_on": hub.light_on,
        "lights": {name: asdict(group) for name, group in hub.lights.items()},
        "favorites_count": len(controller.favorites or []),
        "active_favorite": hub.active_favorite_id is not None,
        "capabilities": {
            "known": caps.known,
            "water": caps.water,
            "music": caps.music,
            "light": caps.light,
            "steam": caps.steam,
        },
        "last_update": hub.last_update,
        "cloud_connected": controller.cloud_watch.connected,
        "connectivity": controller.cloud_watch.attributes,
        "valve_links": {"values": controller.cloud_watch.links, "stale": controller.cloud_watch.links_stale},
    }


def _build(
    coordinator: KohlerAnthemPlusCoordinator, requested_for: str
) -> dict[str, Any]:
    """The whole installation, as this integration currently understands it."""
    model = coordinator.model

    payload: dict[str, Any] = {
        "requested_for": requested_for,
        "model": {
            "sku": model.sku,
            "name": model.name,
            "outlets_valve1": model.outlets_valve1,
            "outlets_valve2": model.outlets_valve2,
            "total_outlets": model.total_outlets,
            "zones": model.zones,
        },
        "devices": {
            "valve_present": bool(coordinator.valves),
            "valve_count": len(coordinator.valves),
            "controller_present": bool(coordinator.controllers),
            # More than one is a configuration this project has never seen run; the count
            # is what tells a report from such an account apart.
            "controller_count": len(coordinator.controllers),
        },
        "entry": {
            "data": async_redact_data(dict(coordinator.entry.data), TO_REDACT),
            "options": async_redact_data(dict(coordinator.entry.options), TO_REDACT),
        },
        "stream": {
            "mqtt_connected": bool(coordinator.stream and coordinator.stream.connected),
        },
    }

    # One entry per valve, in the cloud's order. `valve`, `endless_shower` and `warmup`
    # (singular) are kept for the first so reports from before 2026-09-08 and after read
    # the same on a single-valve account; `valves` carries all of them, each with its own
    # `endless_shower` and `warmup` nested inside.
    reports = [_valve_report(valve) for valve in coordinator.valves]
    if reports:
        payload["valve"] = {
            k: v for k, v in reports[0].items() if k not in ("endless_shower", "warmup")
        }
        payload["endless_shower"] = reports[0]["endless_shower"]
        payload["warmup"] = reports[0]["warmup"]
        payload["valves"] = reports

    # One entry per controller, in the cloud's order. `controller` (singular) is kept for
    # the first so reports from before 2026-09-08 and after read the same on a
    # single-controller account; `controllers` carries all of them.
    reports = [_controller_report(controller) for controller in coordinator.controllers]
    if reports:
        payload["controller"] = reports[0]
        payload["controllers"] = reports

    # The "Water usage" switches, per device id: the device kind, whether its switch is on, the
    # statistics' unit and the account's, the statistic ids, and any pending retry or catch-up.
    # No day totals. Absent while the feature has not started.
    usage = getattr(coordinator, "water_usage", None)
    if usage is not None:
        payload["water_usage"] = usage.diagnostics()

    return payload


def _coordinator(
    hass: HomeAssistant, entry: ConfigEntry
) -> KohlerAnthemPlusCoordinator:
    return hass.data[DOMAIN][entry.entry_id]


def _board_report(
    entry: ConfigEntry, board_id: str, row: dict[str, Any]
) -> dict[str, Any]:
    """One board: its row without the token, its options (the Mode and the lights to
    control), the last state it sent, and what its Light mode remembers. The board masks
    its webhook in the state itself; nothing else there is secret."""
    runtime = getattr(entry, "runtime_data", None)
    boards = getattr(runtime, "boards", None) or {}
    coordinator = getattr(boards.get(board_id), "coordinator", None)
    data = getattr(coordinator, "data", None)
    mirror = getattr(coordinator, "mirror", None)
    following = getattr(coordinator, "following", None)
    return {
        "data": async_redact_data(row, _BOARD_REDACT),
        "options": async_redact_data(store.board_options(entry, board_id), _BOARD_REDACT),
        "state": data.raw if data is not None else None,
        "mirror": mirror.diagnostics() if mirror is not None else None,
        "following": following.diagnostics() if following is not None else None,
    }


def _board_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry, only_board: str | None = None
) -> dict[str, Any]:
    """The boards entry: every board, or just ``only_board`` (a device page). ``releases``
    is the shared firmware check and appears once."""
    rows = store.board_rows(entry)
    if only_board is not None:
        rows = {bid: row for bid, row in rows.items() if bid == only_board}
    # Not async_get_releases: a diagnostics download must not start a fetch.
    releases = hass.data.get(RELEASES_KEY)
    return {
        "kind": store.KIND_LIGHT_BOARD,
        "boards": {bid: _board_report(entry, bid, row) for bid, row in rows.items()},
        "releases": releases.diagnostics() if releases is not None else None,
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Diagnostics from the integration card."""
    if board_entry.is_board_entry(entry):
        return _board_diagnostics(hass, entry)
    return _build(_coordinator(hass, entry), "config_entry")


async def async_get_device_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry, device: DeviceEntry
) -> dict[str, Any]:
    """Diagnostics from any device page — same report, whichever button was pressed. A
    board's device page reports only that board (its ``board_<id>`` identifier)."""
    if board_entry.is_board_entry(entry):
        mine = store.board_id_of_identifiers(device.identifiers) or ""
        return _board_diagnostics(hass, entry, only_board=mine)
    coordinator = _coordinator(hass, entry)
    requested_for = "unknown_device"
    for domain, identifier in device.identifiers:
        if domain != DOMAIN:
            continue
        for index, valve in enumerate(coordinator.valves):
            if identifier == valve.device_id:
                requested_for = (
                    "valve" if len(coordinator.valves) == 1 else f"valve_{index}"
                )
        for index, controller in enumerate(coordinator.controllers):
            if identifier == controller.device_id:
                # Plain "controller" with one, as every report so far has said; an index
                # into `controllers` when there are several — the index is the stable
                # cross-reference into the lists below, whatever the ids are.
                requested_for = (
                    "controller"
                    if len(coordinator.controllers) == 1
                    else f"controller_{index}"
                )
    return _build(coordinator, requested_for)
