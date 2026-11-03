"""The Kohler Anthem Plus integration.

Supports both products in the Anthem line, and works with either or both on an account —
any number of each, every valve and every controller as its own device:

* **Anthem** (SKU ``GCS``) — the digital valve with built-in Wi-Fi. Full outlet,
  temperature, and flow control.
* **Anthem Plus** (SKU ``HUB``) — the Linux system controller that adds music, lighting,
  and steam. Controlled through favourites.

State is push-only over Azure IoT Hub MQTT — there is no polling interval. REST is read on
events: once at setup and again on every MQTT (re)connect, because the broker replays
nothing on connect. All protocol handling lives in the bundled ``anthem_plus`` package,
which has no Home Assistant imports and can be tested offline.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .coordinator import (
    DEV_CAPTURE_INSTALLED,
    KohlerAnthemPlusCoordinator,
    entry_reload_signature,
    zone_clock_store,
)
from .const import DOMAIN, ISSUE_NOT_SET_UP, ISSUE_OLD_CAPTURE_FOLDER, OLD_CAPTURE_DIR
from .light_board import entry as board_entry
from .light_board import merge as board_merge
from .repairs import ASIDE_SUFFIX, inspect_old_capture_folder
from .services import async_register_services, async_unregister_services
from .water_usage import water_usage_store

_LOGGER = logging.getLogger(__name__)

# Set up from config entries only; the YAML key does nothing.
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

# ---------------------------------------------------------------------------
# Removed 2026-08-15 — valve reboot counter, controller ping, outage counter
# Removed 2026-09-10 — the "Start new MQTT capture" button (0.4.1)
# ---------------------------------------------------------------------------
# Config-entry keys the old diagnostics persisted. They are dead weight now, and leaving
# them would make `_async_update_listener` see a spurious difference on the first load.
_REMOVED_ENTRY_KEYS = (
    "gcs_reboot_count",
    "gcs_reboot_last",
    "hub_local_host",
    "hub_outage_count",
    "hub_outage_last",
    "hub_outage_last_seconds",
)

# Unique-ID suffixes of the entities those diagnostics created. Home Assistant keeps a
# registry row for every entity it has ever seen, so without this the three would linger as
# permanently unavailable rows that only a manual delete would clear.
_REMOVED_UNIQUE_ID_SUFFIXES = (
    "_reboot_count",
    "_local_outages",
    "_local_reachable",
    # The button rolled the author's always-on development capture, which no longer ships;
    # with nothing to roll, the button went too. One per config entry, on the first valve
    # (or the first controller of a controller-only account).
    "_new_mqtt_capture",
    # Step 0 of the lighting work (0.5.0): the controller's single "Light" binary sensor,
    # which read only the first light group and was never tested against real lighting, is
    # replaced by the three `Light group` entities (`_light_group_a`..`_c`). One per
    # controller. No other unique id in the component ends in `_light`, and it cannot match
    # `_light_group_*`, which end in a letter.
    "_light",
)

# Entity domains whose registry rows of this entry are all removed. 0.5.0 created three
# `Light group` *lights*; 0.5.1 shows the same groups as read-only binary sensors and reuses
# their unique ids (`_light_group_a`..`_c`) in the `binary_sensor` domain, so a suffix cannot
# tell the old rows from the new ones, but the domain can. The future Zigbee Anthema
# device must take "light" off this list when it adds lights, or they would be purged at
# every setup.
_REMOVED_DOMAINS = ("light",)


@callback
def _async_purge_removed_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Strip the removed diagnostics' stored state from Home Assistant.

    Covers both halves of "removed": the config-entry keys they persisted, and the entity
    registry rows they own. Runs on every setup and is a no-op once clean, so a downgrade
    followed by an upgrade cannot leave orphans behind.
    """
    stale = {key: entry.data[key] for key in _REMOVED_ENTRY_KEYS if key in entry.data}
    if stale:
        hass.config_entries.async_update_entry(
            entry,
            data={k: v for k, v in entry.data.items() if k not in _REMOVED_ENTRY_KEYS},
            options={
                k: v for k, v in entry.options.items() if k not in _REMOVED_ENTRY_KEYS
            },
        )
        _LOGGER.info(
            "Removed stale diagnostic keys from the config entry: %s",
            ", ".join(sorted(stale)),
        )
    elif any(key in entry.options for key in _REMOVED_ENTRY_KEYS):
        hass.config_entries.async_update_entry(
            entry,
            options={
                k: v for k, v in entry.options.items() if k not in _REMOVED_ENTRY_KEYS
            },
        )

    registry = er.async_get(hass)
    for row in list(er.async_entries_for_config_entry(registry, entry.entry_id)):
        if row.unique_id.endswith(_REMOVED_UNIQUE_ID_SUFFIXES):
            registry.async_remove(row.entity_id)
            _LOGGER.info("Removed retired diagnostic entity %s", row.entity_id)
        elif row.domain in _REMOVED_DOMAINS:
            registry.async_remove(row.entity_id)
            _LOGGER.info("Removed retired %s entity %s", row.domain, row.entity_id)


async def _async_offer_old_capture_cleanup(hass: HomeAssistant) -> None:
    """Raise, or clear, the Repairs card for a `kohler_anthem_plus_raw` folder left behind.

    Every install before 0.4.1 wrote the author's development capture there, unasked and
    unbounded. Nothing ships that writes it now, so a folder that exists is a leftover — a
    few megabytes, inert. Deleting it silently from someone's config directory is not this
    integration's call, so a repair offers it instead: Submit deletes, Ignore keeps.

    Skipped entirely on the author's install, where `_dev/` still writes the folder.

    Transitional: see the sunset note at the top of `repairs.py`.
    """
    if DEV_CAPTURE_INSTALLED:
        return
    path = hass.config.path(OLD_CAPTURE_DIR)
    found = await hass.async_add_executor_job(inspect_old_capture_folder, path)
    if found is None:
        # Absent — and only absent: a folder that cannot be read comes back as present, so
        # the card is never cleared over a leftover that is still there. This branch also
        # clears a card left from a folder deleted by hand.
        ir.async_delete_issue(hass, DOMAIN, ISSUE_OLD_CAPTURE_FOLDER)
        return
    count, size, _foreign = found
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_OLD_CAPTURE_FOLDER,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_OLD_CAPTURE_FOLDER,
        translation_placeholders={
            "path": f"/config/{OLD_CAPTURE_DIR}",
            "aside": f"/config/{OLD_CAPTURE_DIR}{ASIDE_SUFFIX}",
            "count": str(count),
            "size_mb": f"{size / (1024 * 1024):.1f}",
        },
    )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Merge the per-board entries of v0.13.0 and earlier into "Zigbee Anthema boards".

    Core awaits this before any entry of the domain sets up, so no board entry is loading
    while it moves (``light_board/merge.py``). It never fails the integration: a merge that
    did not complete leaves the old board entries as they were, the accounts load as
    always, and the next start tries again. The never-fail guarantee is the merge's own:
    ``async_merge_board_entries`` catches every ``Exception`` and logs it, so nothing here
    wraps it again."""
    await board_merge.async_merge_board_entries(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Kohler Anthem Plus from a config entry."""
    # A Zigbee board lives in the shared boards entry and shares nothing below: no
    # coordinator, no services, no update listener, no place in hass.data[DOMAIN], which
    # means "the accounts".
    if board_entry.is_board_entry(entry):
        return await board_entry.async_setup_entry(hass, entry)
    _async_purge_removed_diagnostics(hass, entry)
    await _async_offer_old_capture_cleanup(hass)
    coordinator = KohlerAnthemPlusCoordinator(hass, entry)
    try:
        await coordinator.async_setup()
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        # ⚠️ **A failed setup never reaches `async_unload_entry`.** Home Assistant calls that
        # only for an entry that reached LOADED. A `ConfigEntryNotReady` is retried — 5 s
        # doubling to a 600 s cap — with a *brand-new* coordinator, and the failed one is
        # dropped with no teardown call at all. So everything `async_shutdown_stream` exists
        # to release has to be released from here instead.
        #
        # Home Assistant does clean up one category on that path by itself: the `finally` in
        # its own `config_entries.py` runs `_async_process_on_unload` even when the retry
        # handler returns, which fires `entry.async_on_unload` callbacks and cancels
        # `entry.async_create_background_task` tasks. Of ours that covers `_warmup_seed_task`,
        # and nothing else.
        #
        # **What it does not cover, and why this block exists:** `_warmup_restore_task` spawns
        # through `hass.async_create_task`, which binds to Home Assistant's lifetime rather
        # than the entry's. `Valve.async_seed()` can schedule one and then have a later read
        # in the same pass raise `AuthError` — not a `KohlerError`, so not swallowed by the
        # per-section handlers — which `async_setup` turns into `ConfigEntryAuthFailed`.
        # Without this the task wakes `WARMUP_AUTO_RESTORE_DELAY_SECONDS` later and writes a
        # warmup mode to the valve on behalf of an entry sitting in SETUP_RETRY. It is the
        # same defect `Valve.stop()` was taught to prevent on unload (session 31 §2) — on the
        # one path that never reaches `Valve.stop()`.
        #
        # **Why it catches everything rather than `ConfigEntryNotReady`.** The stream, the
        # journals and the cloud watch are all built *after* the last statement in
        # `async_setup` that can raise, so as the code stands today they cannot leak here.
        # That is a property of the current ordering, not a guarantee: a statement added
        # after `stream.async_start()` would leave a live MQTT client and an open Report Log
        # handle behind on a `SETUP_ERROR`, which has no retry to clean up after it. Catching
        # broadly covers that the day it is written. `CancelledError` is deliberately not
        # caught — it is a `BaseException`, and awaiting teardown inside a cancellation is
        # worse than the leak.
        #
        # Safe on a half-built coordinator: `async_shutdown_stream` null-checks `stream` and
        # `journals`, and every `_cancel_*` in `Valve.stop()` null-checks its own task.
        #
        # Guarded, because teardown must never *replace* the failure that got us here:
        # `ConfigEntryNotReady` retries, an arbitrary exception out of `stream.async_stop()`
        # or a sink's `close()` would be a `SETUP_ERROR` that never retries at all. A leak is
        # the smaller loss.
        try:
            await coordinator.async_shutdown_stream()
        except Exception:
            _LOGGER.exception("Cleaning up after a failed Kohler setup did not complete")
        raise

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    if PLATFORMS:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    # Services are global, not per entry — `async_register_services` is idempotent so this
    # is safe on every entry and every reload. It registers nothing for a HUB-only account:
    # `send_valve_hex` writes to a valve endpoint that such an account does not have.
    # With several valves the actions take a `device_id` to say which one.
    async_register_services(hass, coordinator)

    # Deliberately no "GCS"/"HUB" here: those strings exist only inside Kohler's API and
    # appear nowhere the owner can see them — not the app, the manual, or the hardware.
    found = ", ".join(
        filter(
            None,
            (
                # Every device, each by the name its device page will carry — and, for a
                # valve, the layout it decodes with, which is its own rather than the entry's.
                *(
                    f"{v.name} ({v.device_id}, {v.model.sku}, {v.model.total_outlets} outlets)"
                    for v in coordinator.valves
                ),
                *(f"{c.name} ({c.device_id})" for c in coordinator.controllers),
            ),
        )
    )
    _LOGGER.info("Kohler Anthem Plus ready (%s)", found or "no devices")
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if board_entry.is_board_entry(entry):
        return await board_entry.async_unload_entry(hass, entry)
    unload_ok = True
    if PLATFORMS:
        unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        # Repairs outlive the config entry, so an entry being removed would otherwise leave a
        # card pointing at an integration that is no longer installed. Deleting a missing
        # issue is a no-op, so this is safe on a plain reload too — setup re-raises it if the
        # condition still holds.
        coordinator: KohlerAnthemPlusCoordinator = hass.data[DOMAIN].pop(entry.entry_id)
        # The per-valve ids, plus the entry-only id an install from before 2026-09-08 may
        # still be carrying.
        ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_NOT_SET_UP}_{entry.entry_id}")
        for valve in coordinator.valves:
            ir.async_delete_issue(hass, DOMAIN, valve.issue_id)
        await coordinator.async_shutdown_stream()
        if not hass.data[DOMAIN]:
            hass.data.pop(DOMAIN)
            # Only once the last entry is gone: the services are shared, so removing them
            # while another entry is still loaded would break it. The capture-folder card is
            # integration-wide the same way; left behind, it would point at a fix flow whose
            # code is no longer loaded.
            async_unregister_services(hass)
            ir.async_delete_issue(hass, DOMAIN, ISSUE_OLD_CAPTURE_FOLDER)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete what the entry kept in `.storage`: Endless Shower's saved zone clocks. A light
    board's entry kept nothing there; deleting it releases the board's claim."""
    if board_entry.is_board_entry(entry):
        await board_entry.async_remove_entry(hass, entry)
        return
    await zone_clock_store(hass, entry.entry_id).async_remove()
    # And the water usage switches' last-read totals. Their statistics stay: that is history.
    await water_usage_store(hass, entry.entry_id).async_remove()


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: ConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Delete on a device row: only a Zigbee board's. Core offers Delete on every device of
    the domain once this hook exists, an account's valve or controller too; those answer no,
    and Core then says the integration refused."""
    if not board_entry.is_board_entry(config_entry):
        return False
    return await board_entry.async_remove_board_device(hass, config_entry, device_entry)


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload only when the entry changed in a way that needs one.

    This integration writes to its own config entry while running — the rotating refresh
    token whenever B2C issues a new one, and ``maximumRunTime`` whenever the valve announces
    one, which it does unprompted and can do mid-shower. Every one of those writes fires this
    listener. Reloading on them would flap all entities to ``unavailable``, drop the MQTT
    connection with its warm-up, and reset the run-time cutoff's zone clocks while the valve's
    own timer kept running.

    So the decision is a comparison against ``coordinator.reload_signature``, the frozen
    snapshot taken when the coordinator was built. ``RELOAD_IGNORED_DATA_KEYS`` and
    ``RELOAD_IGNORED_OPTION_KEYS`` in ``const.py`` say what is excluded and why; anything
    else — including a key nobody anticipated — reloads.

    ⚠️ **Do not compare against ``coordinator.entry``.** That is the same object Home
    Assistant mutates in place, so it always equals ``entry`` and this listener becomes dead
    code that returns early every time. That was the defect here until 2026-08-17; see
    ``anthem_plus/entry_reload.py``.
    """
    coordinator: KohlerAnthemPlusCoordinator | None = hass.data.get(DOMAIN, {}).get(
        entry.entry_id
    )
    if coordinator is not None and entry_reload_signature(entry) == (
        coordinator.reload_signature
    ):
        return
    await hass.config_entries.async_reload(entry.entry_id)
