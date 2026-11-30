"""Coordinator: holds the MQTT stream, the REST client, and per-device state.

State is **push-only**. MQTT carries every change as it happens and there is no polling
interval at all — REST is read on events, never on a clock.

Three things this has to get right:

* **Cold start.** MQTT is event-driven and silent until the shower next changes, so a
  restart would leave every entity unknown. One REST read at setup seeds everything.
* **Reconnects.** The broker replays nothing on connect: measured across 27 sessions, the
  first message is always a change event and six sessions received nothing for hours. So
  every connect re-seeds, which is what makes dropping the poll safe.
* **Token rotation.** B2C issues a new refresh token on every refresh and invalidates the
  old one. Losing it strands the account, so it is written back to the config entry
  whenever it changes.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from collections import Counter, deque
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.exceptions import (
    ServiceValidationError,
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .anthem_plus import (
    AnthemMqttStream,
    AuthError,
    AuthUnavailable,
    Device,
    DeviceOffline,
    Envelope,
    GcsDevice,
    GcsState,
    HubCapabilities,
    HubDevice,
    HubState,
    KohlerAuth,
    KohlerClient,
    KohlerError,
    ReportLog,
    ZoneCutoff,
    ZoneCutoffDetector,
    ZoneReading,
    MSG_GCS_SOLO_STATUS,
    MSG_GCS_WARMUP_STATUS,
    WARMUP_DISABLED,
    WARMUP_MODES_CURRENT,
    journal_event,
    restore_target,
    should_restore_warmup,
    ValveModel,
    describe_topology,
    get_valve_model,
    model_for_topology,
    hub_zone_layout,
    topology_from_hub_configuration,
    valve_setup_from_hub_configuration,
    topology_from_valve_settings,
    unit_to_celsius,
)
from .anthem_plus.entry_reload import reload_signature
from .anthem_plus.journal import Journals
from .anthem_plus.connectivity import error_label
from .anthem_plus.const import MSG_GCS_PRESET_STATUS, MSG_HUB_FAVORITE
from .anthem_plus.hub import zone_number
from .anthem_plus.state import outlet_limits_from_settings
from .anthem_plus.warmup_resume import Decision, WarmupResume
from .anthem_plus.valve_hex import (
    UNUSED_VALVE_WORD,
    VALVE1_PREFIX,
    VALVE2_PREFIX,
    VALVE_STOP_MASK,
    ValveHexError,
    decode_word,
    encode_word,
    normalize_word,
    preset_words_to_pair,
)
from .cloud_watch import CloudConnectionWatch
from .anthem_plus.usage import _number
from .water_usage import WaterUsage

# DEV CAPTURE SEAM. The author's own always-on capture — raw MQTT plus the cutoff and
# warm-up trails, one file each in <config>/kohler_anthem_plus_raw/ — lives in a gitignored
# `_dev/` package that exists on one machine and is never in a release. Until 0.4.1 those
# writers shipped inside `anthem_plus/`, pinned on, so every install in the world ran them.
# Now `async_setup` calls `_dev.async_install(self)` when the package is present and does
# nothing when it is not; a release always takes the second path.
#
# ⚠️ `ImportError`, not `ModuleNotFoundError`. This package is still initialising when
# `__init__.py` imports us, and `from . import _dev` against a partially initialised parent
# raises plain `ImportError` ("cannot import name '_dev' … most likely due to a circular
# import"), never the subclass. Catching the subclass let it escape and took the whole
# package import down on every install without the overlay — issue #8, shipped in 0.4.5.
# Do not narrow this back.
#
# The cost, accepted: a genuinely broken `_dev` on the one machine that has it is swallowed
# too, silently disabling the capture instead of surfacing the error. Raising here would take
# the integration down in a live house over a dev-only typo, which is worse; and the offline
# suite imports `_dev` directly, so a broken overlay fails there loudly instead.
try:
    from . import _dev
except ImportError:  # every install but the author's
    _dev = None
# For `__init__.py`: the old-capture-folder repair must never be offered on the one install
# where that folder is still being written.
DEV_CAPTURE_INSTALLED = _dev is not None
# The same package, or None, for the two other places that ask for it at call time: the
# "Add Zigbee Anthema board" button (`config_flow.py`, offered only where `_dev` is) and the
# token for the private firmware repository (`light_board/releases.py`).
DEV_OVERLAY = _dev
from .const import (
    BLANK_RECORD_MAX_STREAM_GAP_SECONDS,
    BLANK_RECORD_MAX_VALVE_GAP_SECONDS,
    CONF_MOBILE_DEVICE_ID,
    CONF_OUTLET_RUN_TIMES,
    CONF_REFRESH_TOKEN,
    CONF_RESTART_ON_RUNTIME_CUTOFF,
    CONF_TEMPERATURE_UNIT,
    CONF_TENANT_ID,
    CONF_VALVES,
    CONF_VALVE_MODEL,
    CONF_ZONE_OUTLETS,
    CONF_ZONE_SOURCE,
    ZONE_SOURCE_CONTROLLER,
    WARMUP_CONTEXT_AFTER_SECONDS,
    WARMUP_CONTEXT_BEFORE_SECONDS,
    WARMUP_CONTEXT_MAX_MESSAGES,
    DEFAULT_FLOW_PERCENT,
    DEVICE_NAME_CONTROLLER,
    DEVICE_NAME_VALVE,
    DOMAIN,
    CONF_REPORT_LOG_FILE,
    REPORT_LOG_DIR_NAME,
    REPORT_LOG_MAX_BYTES,
    RELOAD_IGNORED_DATA_KEYS,
    ENDLESS_SHOWER_NOT_SET_UP,
    ENDLESS_SHOWER_NOTHING_TO_RESTORE,
    ENDLESS_SHOWER_ON,
    CONF_LAST_WARMUP_MODE,
    CONF_WARMUP_AUTO_RESTORE,
    WARMUP_AUTO_RESTORE_DELAY_SECONDS,
    WARMUP_AUTO_RESTORE_GIVING_UP,
    WARMUP_AUTO_RESTORE_MAX_CONSECUTIVE,
    WARMUP_AUTO_RESTORE_NO_TARGET,
    WARMUP_AUTO_RESTORE_SETTLED_SECONDS,
    WARMUP_MODE_STILL_UNKNOWN,
    WARMUP_READBACK_DELAYS,
    WARMUP_SEED_RETRY_DELAYS,
    PRESET_SEED_RETRY_DELAYS,
    WARMUP_SELF_WRITE_GRACE_SECONDS,
    ENDLESS_SHOWER_RESTARTED,
    ISSUE_NOT_SET_UP,
    RELOAD_IGNORED_OPTION_KEYS,
    SCAN_INTERVAL,
    SHOWER_ON_PRESET_ID,
    ZONE_CLOCK_SAVE_DELAY_SECONDS,
    ZONE_CLOCK_STORE_VERSION,
    cloud_connection_unique_id,
    valve_reachability_unique_id,
)

_LOGGER = logging.getLogger(__name__)


def zone_clock_store(hass: HomeAssistant, entry_id: str) -> Store:
    """Where an entry's Endless Shower zone clocks are saved across a restart.

    `{"valves": {device_id: ZoneCutoffDetector.export()}}`. Also used by
    `async_remove_entry` in `__init__.py`, to delete it with the entry.
    """
    return Store(hass, ZONE_CLOCK_STORE_VERSION, f"{DOMAIN}.zone_clocks.{entry_id}")


def entry_reload_signature(entry: ConfigEntry) -> tuple[Any, ...]:
    """Fingerprint the parts of a config entry that are worth a reload.

    Shared by the coordinator, which takes one at setup, and `_async_update_listener` in
    `__init__.py`, which takes one per update and compares. Both must apply the same
    exclusions or the comparison means nothing, so there is one call site for the pair of
    key sets rather than two that can drift.
    """
    return reload_signature(
        entry.data,
        entry.options,
        ignore_data=RELOAD_IGNORED_DATA_KEYS,
        ignore_options=RELOAD_IGNORED_OPTION_KEYS,
    )


def describe_zones(zones: list[int]) -> str:
    """Name a set of zones the way the owner's hardware actually looks.

    A two-zone K-28212 has zones worth naming; a single-zone K-28209/K-28210 has exactly one
    and "zone(s) 1" reads like a template nobody finished. Shared with `switch.py` so both
    log paths phrase it identically.
    """
    if not zones:
        return "no zones"
    if len(zones) == 1:
        return f"zone {zones[0]}"
    return f"zones {', '.join(str(zone) for zone in zones)}"


def describe_duration(run_times: dict[int, int]) -> str:
    """Max Shower Duration in minutes, the way the Konnect app states it.

    Reads outlet 1 — zone 1's first outlet — because the app presents one duration for the
    whole system and every install seen has all outlets on the same value. Falls back to the
    lowest-numbered outlet that has reported, so a partly-learned valve still names a real
    number instead of nothing.
    """
    if not run_times:
        return "?"
    seconds = run_times.get(1) or run_times[min(run_times)]
    return f"{seconds / 60:g}"


def _command_half(value: str, field: str) -> str:
    """Validate a user-supplied valve word, accepting either length the system shows.

    `normalize_word` truncates to the first 8 characters, which is right for device data —
    the valve reports 16-character words whose second half is sensor feedback. But it means
    a 10-character typo silently becomes a valid, *different* command, and this input reaches
    something that opens water valves.

    So the length is checked first, and only the two lengths a person could legitimately have
    are allowed: **8** (a command word) or **16** (what `sensor.anthem_valve_zone_N_hex`
    displays, so it can be pasted straight in). Anything else is a mistake, not a shorthand.
    """
    text = str(value or "").strip()
    if len(text) not in (8, 16):
        raise HomeAssistantError(
            f"{field}: expected 8 characters (a command word) or 16 (as shown by the "
            f"Zone Hex sensor), got {len(text)}: {value!r}"
        )
    try:
        return normalize_word(text)
    except ValveHexError as err:
        raise HomeAssistantError(f"{field}: {err}") from err


def _describe_word(word: str) -> str:
    """Plain-language reading of a command word, for logs and service responses.

    Deliberately tolerant: this only ever annotates something that has already been
    validated and is about to be sent, so a decode failure must not block the write.
    """
    try:
        decoded = decode_word(word)
    except ValveHexError:
        return "undecodable"
    if word == UNUSED_VALVE_WORD:
        return "unused / closed"
    open_outlets = [
        str(index + 1) for index in range(3) if decoded.outlet_mask >> index & 1
    ]
    return (
        f"{decoded.temperature_celsius:.1f}C, {decoded.flow_percent:.0f}% flow, "
        f"outlets {','.join(open_outlets) or 'none'}"
        f"{', paused' if decoded.paused else ''}"
    )


def has_preset_list(presets: Any) -> bool:
    """Whether a GCS preset read carried the preset list. A reply without one read nothing,
    whatever its status said: the seed, its re-read and the reconcile all treat it so."""
    return isinstance(presets, dict) and isinstance(
        presets.get("gcsPresetExperienceDetails"), list
    )


def credential_is_dead(err: Exception) -> bool:
    """True when `err` means the stored credential was rejected, not that Kohler was down.

    The distinction decides whether to prompt the user, so getting it wrong is expensive in
    both directions: prompt on a network blip and reauth cards appear whenever the WAN
    flaps; miss a real rejection and the entry sits silently dead. `AuthUnavailable` is the
    only `AuthError` raised without Kohler having actually rejected anything, and
    `KohlerError` is not an auth failure at all.
    """
    return isinstance(err, AuthError) and not isinstance(err, AuthUnavailable)


def _controller_offline(controller: Controller) -> str:
    """The message for a controller that answered `statusCode 900`.

    Named, because with several controllers on the account "the controller" no longer
    says which one to go and look at.
    """
    return (
        f"{controller.name} is offline. Check that the controller is powered on and "
        "connected, then try again."
    )


class Controller:
    """One Anthem Plus system controller, with everything the coordinator keeps for it.

    An account can carry several controllers — one per bathroom is the ordinary case — and
    the cloud lists them all under one tenant, so the coordinator holds a list of these rather
    than one set of singular fields. Every controller entity is bound to exactly one of them,
    and each MQTT envelope is routed to the one whose id it carries. Until 2026-09-08 the
    coordinator kept only the *first* controller the account listed and silently ignored the
    rest.
    """

    def __init__(
        self,
        coordinator: KohlerAnthemPlusCoordinator,
        device: Device,
        hub: HubDevice,
        state: HubState,
        name: str,
    ) -> None:
        self.coordinator = coordinator
        self.device = device
        #: Command surface — favourites, `valvecontrol`, `stopall`.
        self.hub = hub
        #: Live state, fed by the REST seed and then by MQTT.
        self.state = state
        #: Device name shown in Home Assistant. "Anthem Plus" on a single-controller account,
        #: so nothing changes for an existing install; see `controller_names`.
        self.name = name
        #: Which accessories are attached. Latched by the first successful configuration
        #: read; `known` is what says whether that read has happened.
        self.capabilities = HubCapabilities()
        # CLOUD CONNECTION WATCH: one per controller, reset only by this controller's MQTT
        # messages and answered by this controller's `hub-state` endpoint.
        self.cloud_watch = CloudConnectionWatch(coordinator, self, controller=True)
        known_ports = (coordinator.entry.data.get("controller_ports") or {}).get(device.device_id, [])
        if 2 in known_ports:
            self.cloud_watch.links[2] = None
        # Set once `_apply_controller_topology` has seen a configuration with a layout in
        # it — separate from `capabilities.known`, which any successful read sets, so an
        # incomplete first response cannot pin the entry's layout on this controller
        # (Copilot's review of #3, 2026-09-10).
        self.topology_checked = False
        #: What the last `hub-configuration` read said about each zone (counts, typed slots,
        #: valve body firmware), for diagnostics. None until a read succeeds.
        self.zone_layout: dict[str, dict[str, Any]] | None = None
        #: The model of each valve on this controller, valve 1 first, from its
        #: `hub-configuration` (`valve_setup_from_hub_configuration`). Empty when the
        #: configuration does not say; shown on the device card as its Hardware line.
        self.valve_models: tuple[str, ...] = ()
        #: This controller's favourites — seeded over REST, then replaced wholesale by every
        #: `FAVORITES_SNAPSHOT`. Ids are reassigned on delete, so always resolve by name.
        self.favorites: list[dict[str, Any]] = []

    @property
    def device_id(self) -> str:
        return self.device.device_id

    @property
    def model(self) -> ValveModel:
        """Outlet layout of the valve behind this controller.

        Starts as the entry's model and is replaced by what the controller's own
        `hub-configuration` reports on the first seed — two controllers on one account can
        front different valve models, and the entry stores only one. Lives on the state
        object, which is what decodes the per-zone outlet arrays with it, so there is exactly
        one copy to get out of step. See `KohlerAnthemPlusCoordinator._apply_controller_topology`.
        """
        return self.state.model

    @property
    def water_link_failed(self) -> bool:
        """Only a sole known physical valve can be mapped to all controller water."""
        watch = self.cloud_watch
        return len(watch.links) == 1 and watch.links.get(1) is False

    @property
    def water_is_running(self) -> bool | None:
        """Whether the **controller** believes water is running. Never asks the valve.

        This is deliberately the controller's own, possibly wrong, view — and the entities
        on the Anthem Plus device are the one place that is the right answer. They are
        answering "what does this controller think it is doing", and a controller that has
        not been told about a session is not doing anything: its ``stopall`` and
        ``valvecontrol OFF`` have nothing to stop, and its own timers are not counting.

        **This replaced a valve-backed property on 2026-08-18, because that produced a false
        positive.** `resolve_outlet_source()` is right that the valve owns the *physical*
        water state, and the Anthem Valve entities read it. But feeding it to the
        controller's switches made them report a system the controller knew nothing about.
        Measured that day: a 86-minute GCS-driven shower — open at 07:52:01 local, the
        valve's 3600 s pause and our restore at 08:52, stopped by hand at 09:18 — during
        which the controller published **not one message of any kind**, `SHOWER_VALVE_STS`
        included. The capture holds five `GCS_SOLO_STS` messages and nothing else. Both
        controller switches nonetheless tracked the shower perfectly, which looked like
        health and was actually the valve wearing the controller's name.

        Read from the outlet arrays rather than ``HubState.is_running``'s zone ``status``
        so this agrees exactly with the ``ControllerOutletSensor`` binary sensors — the
        Shower switch is on if and only if one of those outlet rows is on. The two sources
        do not disagree in any capture; matching them is about the dashboard being
        self-consistent, not about correctness.

        ``None`` — "unknown", not "off" — until the controller has reported a zone at all,
        since an empty ``zones`` map pads to all-False and would otherwise read as a
        confident "no water".
        """
        state = self.state
        if not state.zones:
            return None
        return any(state.outlets)

    def __repr__(self) -> str:
        return f"<Controller {self.device_id} {self.name!r}>"


def controller_names(devices: list[Device]) -> dict[str, str]:
    """Home Assistant device name per controller, keyed by device id. See `_device_names`."""
    return _device_names(devices, DEVICE_NAME_CONTROLLER)


def split_is_from_controller(data: Mapping[str, Any]) -> bool:
    """Whether the entry's outlet split came from an Anthem Plus controller, not a valve.

    New entries say so in `CONF_ZONE_SOURCE`. An entry saved before that key existed is
    judged by its two stored fields: a save from a single valve's own answer, or from the
    setup dialog's model, stores that model's own split, so a split that differs from the
    stored model's is a controller's (only a two-valve controller save differs: valve 1's
    model never equals the two zones' totals).
    """
    source = data.get(CONF_ZONE_SOURCE)
    if source is not None:
        return source == ZONE_SOURCE_CONTROLLER
    stored = data.get(CONF_ZONE_OUTLETS)
    if not (isinstance(stored, (list, tuple)) and len(stored) == 2):
        return False
    catalogue = get_valve_model(data[CONF_VALVE_MODEL])
    return (int(stored[0]), int(stored[1])) != (
        catalogue.outlets_valve1,
        catalogue.outlets_valve2,
    )


def starting_valve_model(data: Mapping[str, Any], entry_model: ValveModel) -> ValveModel:
    """The layout an Anthem Valve is built with until its own settings say (`async_seed`).

    The Anthem Valve and the Anthem Plus controller are separate systems (owner, 2026-11-30):
    an account can hold both, and a controller's own wired valves are not the account's
    Anthem Valves. So a valve's layout comes from its own settings only. When setup read no
    valve and saved a controller's split, there is nothing known about this valve, and it
    starts as the catalogue K-28210 (one zone, three outlets): a layout that never invents a
    second zone is the safer guess. A missing zone comes back after a reload once the valve's
    read works, while a phantom zone puts controls on screen that drive outlets that do not
    exist. The controller's valve-1 model (`CONF_VALVE_MODEL` there) is the other system's
    too, so it is not the fallback either.

    A valve- or user-sourced split already holds a valve type's layout, which is used as
    stored. The old guard stays for it: a valve body has at most three outlets per zone, so a
    split over that falls back to the entry's catalogue model.
    """
    if split_is_from_controller(data):
        return get_valve_model("K-28210")
    if max(entry_model.outlets_valve1, entry_model.outlets_valve2) > 3:
        return get_valve_model(data[CONF_VALVE_MODEL])
    return entry_model


def valve_names(devices: list[Device]) -> dict[str, str]:
    """Home Assistant device name per valve, keyed by device id. See `_device_names`."""
    return _device_names(devices, DEVICE_NAME_VALVE)


def _device_names(devices: list[Device], base: str) -> dict[str, str]:
    """Home Assistant device name per device of one kind, keyed by device id.

    One controller keeps the plain "Anthem Plus" that every existing install, the user guide
    and the README's entity ids were built on. With several, each takes its Konnect name —
    what the owner called it in the app, usually the bathroom — so the two devices' entity
    ids cannot collide. Two controllers sharing a Konnect name, or one with none, fall back
    to the device id, which is at least unique.

    Names only decide entity ids at first registration; renaming a device later in Home
    Assistant does not disturb this, and neither does this disturb an existing registry row.
    """
    if len(devices) <= 1:
        return {device.device_id: base for device in devices}
    labels = {
        device.device_id: (
            device.name.strip()
            if device.name and device.name.strip() != device.device_id
            else ""
        )
        for device in devices
    }
    seen = Counter(labels.values())
    return {
        device_id: (
            f"{base} {label}"
            if label and seen[label] == 1
            else f"{base} {device_id}"
        )
        for device_id, label in labels.items()
    }


class _TaggedJournal:
    """The cutoff detector's journal: names the trail, and the valve when there are several.

    The detector satisfies `runtime_cutoff.Journal` — `note(event, **fields)` — without
    knowing which valve it belongs to or where records go. This adapter says both: every
    record is a `cutoff` trail record for the coordinator's journal fan-out, and on an
    account with several valves it is stamped `valve=<tag>`, since an untagged `flow_end`
    in a shared file would be unattributable. Passthrough with one valve, so a single-valve
    trail is byte-for-byte what it always was and the tools that read it need no change.
    """

    def __init__(self, journals: Journals, tag: str | None) -> None:
        self._journals = journals
        self._tag = tag

    def note(self, event: str, **fields: Any) -> None:
        if self._tag is None:
            self._journals.note("cutoff", event, **fields)
        else:
            self._journals.note("cutoff", event, valve=self._tag, **fields)


class Valve:
    """One Anthem digital valve, with everything the coordinator keeps for it.

    The counterpart of :class:`Controller`. Until 2026-09-08 the valve path — state, the
    run-time cutoff detector, warm-up auto-restore, the cloud reachability watch, the custom
    shower watcher and the learned limits — lived on the coordinator as singular fields,
    which meant the first valve the account listed and no other. Every one of those things
    is per valve, so they live here, and the coordinator holds a list.

    **The method bodies below are the coordinator's, moved.** They still say `self.gcs`,
    `self.gcs_state`, `self.hass`, `self.entry` and so on, which is why those names exist
    on this class as attributes and delegating properties: the history in the docstrings
    and the measurements they cite are the valuable part, and rewriting every line to a new
    vocabulary would have put all of it at risk for no behavioural gain.

    **Settings are per valve.** The Endless Shower and Warmup Auto-Restore switches, the
    remembered warm-up mode and the learned run times used to sit as flat keys on the config
    entry. They now sit under `CONF_VALVES`, keyed by device id — see `stored` / `option`
    — and the flat keys are migrated once, at setup, onto the first valve.
    """

    def __init__(
        self,
        coordinator: KohlerAnthemPlusCoordinator,
        device: Device,
        model: ValveModel,
        name: str,
        tag: str | None,
    ) -> None:
        self.coordinator = coordinator
        self.gcs_device = device
        #: Device name shown in Home Assistant. "Anthem Valve" on a single-valve account,
        #: so nothing changes for an existing install; see `valve_names`.
        self.name = name
        #: Stamped onto every journal record when the account has several valves, so the
        #: shared cutoff and warmup journals stay attributable. None keeps a single-valve
        #: journal exactly as it was.
        self.tag = tag
        self.gcs = GcsDevice(
            coordinator.client, device.device_id, coordinator.temperature_unit, model
        )
        self.gcs_state = GcsState(model, coordinator.temperature_unit)
        # CLOUD CONNECTION WATCH: one per valve, because it is this valve's reachability it
        # reports. See `cloud_watch.py`.
        self.cloud_watch = CloudConnectionWatch(coordinator, self)
        # The blank record last warned about, so a re-read of it after a stream break does
        # not warn again. Cleared by a complete reconcile. See `note_blank_record`.
        self._blank_warned = False
        self._blank_warned_record: Any = None
        # Warmup auto-restore bookkeeping. `_warmup_self_write_*` is the same idea as
        # `ZoneCutoffDetector.note_local_write`: a change we caused must not be treated
        # as the device misbehaving, or turning warmup off from the dropdown would be
        # undone a minute later.
        self._warmup_self_write_at: float | None = None
        self._warmup_self_write_mode: str | None = None
        self._warmup_restore_task: asyncio.Task | None = None
        #: The unknown-mode re-read (§3j). One at a time; cancelled by `stop()`.
        self._warmup_seed_task: asyncio.Task | None = None
        #: The failed-preset-read re-read. One at a time; cancelled by `stop()`
        #: and by a later successful seed read.
        self._preset_seed_task: asyncio.Task | None = None
        self._warmup_restores = 0
        self._warmup_restored_at: float | None = None
        # CUSTOM SHOWER: the "No pausing warm-up" watcher, one at a time, and
        # a serial that every command sent from here bumps, so the watcher can tell that
        # something else was sent after its own write. See `anthem_plus/warmup_resume.py`.
        self._custom_shower_task: asyncio.Task | None = None
        self._cutoff_tasks: set[asyncio.Task] = set()
        self._local_write_serial = 0
        # Tracks how long each zone has been flowing, so a valve-timer close can be told from
        # a real stop. Always fed, even with the option off — the cost is a dict update per
        # message, and it means enabling the option takes effect immediately rather than from
        # the next time the shower happens to start.
        self._cutoff = ZoneCutoffDetector()
        # The detector's clocks as last handed to the coordinator's store, so a restart
        # mid-shower can carry them over (`ZoneCutoffDetector.export`). Held here rather than
        # read from the detector when the store writes, and frozen while stopping
        # (`_sync_saved_clocks`): an unload forgets the detector's clocks (`stop` ->
        # `connectivity_lost`) before the unload's own save, and on a Core restart an MQTT
        # drop between the stop event and the final write would forget them the same way.
        # None until `resume_saved_clocks` has run: nothing is saved before the previous
        # process's clocks have been offered, or they would be overwritten unseen.
        self.saved_clocks: dict[str, Any] | None = None
        self._stopping = False
        # Last outlet masks seen with water actually running. The valve wipes every mask at
        # a run-time cutoff, so this is the only record of what to restore.
        self._last_open_masks: dict[int, int] | None = None
        # Same idea, for flow. Exists for the zone a preset-off pauses *alongside* the one
        # that actually hit its limit — `ZoneCutoff.reading` only ever covers the zone whose
        # own duration matched, so without this the co-paused zone has no flow source and
        # falls back to `DEFAULT_FLOW_PERCENT` on restore. See `_remember_open_masks`.
        self._last_open_flows: dict[int, float] | None = None
        # Per-outlet `maximumRunTime`, keyed by the device's own 0-based `outLetId`.
        # Restored from the config entry so the cutoff feature works from the first second
        # after a restart — see `CONF_OUTLET_RUN_TIMES` for why it has to be remembered.
        self._run_times: dict[int, int] = {
            int(key): int(value)
            for key, value in (self.stored(CONF_OUTLET_RUN_TIMES) or {}).items()
        }
        # Whether the valve's own outlet split has been read yet — see `async_seed`.
        self._topology_checked = False

    def __repr__(self) -> str:
        return f"<Valve {self.device_id} {self.name!r}>"

    # ------------------------------------------------------------------ #
    # What the moved methods reach for on the coordinator
    # ------------------------------------------------------------------ #
    @property
    def hass(self) -> HomeAssistant:
        return self.coordinator.hass

    @property
    def client(self) -> KohlerClient:
        return self.coordinator.client

    @property
    def entry(self) -> ConfigEntry:
        return self.coordinator.entry

    @property
    def temperature_unit(self) -> str:
        return self.coordinator.temperature_unit

    @property
    def stream(self) -> AnthemMqttStream | None:
        return self.coordinator.stream

    @property
    def device_id(self) -> str:
        return self.gcs_device.device_id

    @property
    def model(self) -> ValveModel:
        """This valve's outlet layout.

        Starts as the entry's model and is replaced by what the valve's own
        `gcsadvancestate` reports on the first seed — two valves on one account can be
        different models, and the entry stores only one. Lives on the state object, which is
        what decodes every word with it; `GcsDevice` keeps a copy for encoding, and
        `_apply_topology` moves both together.
        """
        return self.gcs_state.model

    @property
    def issue_id(self) -> str:
        """The Repairs issue id for an Endless Shower on this valve that cannot act.

        Per valve since 2026-09-08, so two valves raise two cards. The pre-existing id
        without a device suffix is deleted at setup and unload so an upgrade leaves no
        orphan.
        """
        return f"{ISSUE_NOT_SET_UP}_{self.entry.entry_id}_{self.device_id}"

    def _tagged(self, fields: dict[str, Any]) -> dict[str, Any]:
        """Journal fields, stamped with this valve when the account has several."""
        return fields if self.tag is None else {"valve": self.tag, **fields}

    def _push(self) -> None:
        """Re-render every entity, the way a device push does."""
        self.coordinator.async_set_updated_data(self.coordinator._snapshot())

    # ------------------------------------------------------------------ #
    # Per-valve settings on the config entry
    # ------------------------------------------------------------------ #
    def stored(self, key: str, default: Any = None) -> Any:
        """A per-valve value from `entry.data[CONF_VALVES][device_id]`."""
        return (
            (self.entry.data.get(CONF_VALVES) or {}).get(self.device_id) or {}
        ).get(key, default)

    def store(self, key: str, value: Any) -> None:
        """Write a per-valve value into `entry.data`. Reload-ignored, like the flat key was."""
        valves = dict(self.entry.data.get(CONF_VALVES) or {})
        valves[self.device_id] = {**(valves.get(self.device_id) or {}), key: value}
        self.hass.config_entries.async_update_entry(
            self.entry, data={**self.entry.data, CONF_VALVES: valves}
        )

    def option(self, key: str, default: Any = None) -> Any:
        """A per-valve value from `entry.options[CONF_VALVES][device_id]`."""
        return (
            (self.entry.options.get(CONF_VALVES) or {}).get(self.device_id) or {}
        ).get(key, default)

    def set_option(self, key: str, value: Any) -> None:
        """Write a per-valve option. The switches call this; nothing reloads on it."""
        valves = dict(self.entry.options.get(CONF_VALVES) or {})
        valves[self.device_id] = {**(valves.get(self.device_id) or {}), key: value}
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, CONF_VALVES: valves}
        )

    # ------------------------------------------------------------------ #
    # Lifecycle, driven by the coordinator
    # ------------------------------------------------------------------ #
    def attach_journals(self, journals: Journals) -> None:
        """Point the cutoff detector at the coordinator's journal fan-out, once it exists."""
        self._cutoff.journal = _TaggedJournal(journals, self.tag)

    def _note_local_write(self) -> None:
        """Count a command sent from this integration to this valve.

        Read by the custom-shower watcher: if the serial has moved since its own write,
        something else was sent in the meantime and the watcher must not resume on top
        of it. Controller commands bump every valve's serial through the coordinator, since
        which valve a controller fronts is not knowable from the cloud.
        """
        self._local_write_serial += 1

    def handle_envelope(self, envelope: Envelope) -> bool:
        """Apply one of this valve's MQTT messages. True if anything changed."""
        # Recovery must invalidate old session assumptions before processing a new frame.
        self.cloud_watch.note_gcs_message()
        was_warmup = self.gcs_state.warmup_mode
        self.gcs_state.reported_zones = set()
        changed = self.gcs_state.apply_envelope(envelope)
        if self.gcs_state.reported_zones:
            self.note_valve_report(self.gcs_state.reported_zones)
        if envelope.code == MSG_GCS_PRESET_STATUS:
            self.cloud_watch.favorite_ready = True
        if envelope.code == MSG_GCS_WARMUP_STATUS and self.gcs_state.warmup_mode:
            self.cloud_watch.warmup_ready = True
        self._handle_warmup_mode_change(
            was_warmup,
            self.gcs_state.warmup_mode,
            announced=envelope.code == MSG_GCS_WARMUP_STATUS,
        )
        self._remember_open_masks()
        self._check_runtime_cutoff()
        # A valve message is proof of reachability, and settles any pending
        # contradiction check. CLOUD CONNECTION WATCH.
        self.resume_pending_warmup()
        return changed

    def _record_is_blank(self, payload: Any) -> bool:
        """True when the cloud's record holds no operating state at all for any zone."""
        state = payload.get("state") if isinstance(payload, dict) else None
        if not isinstance(state, dict):
            return False
        keys = ("pauseFlag", "temperatureSetpoint", "flowSetpoint", "out1", "out2", "out3")
        for zone in self.model.zones:
            word = state.get(f"valve{zone}")
            if not isinstance(word, dict) or any(word.get(key) is not None for key in keys):
                return False
        return True

    def _blank_record_kept_zones(self, payload: Any) -> set[int]:
        """The zones whose held state may stand while the cloud's record is blank.

        What the valve last reported wins over a blank record (owner, 2026-10-31). A zone
        stands only when little can have been missed since we last held its complete state
        (`CloudConnectionWatch.zone_basis`: a complete reconcile, or the valve's own report
        of the zone): the cloud has not reported the valve offline since; the record was
        made no more than `BLANK_RECORD_MAX_VALVE_GAP_SECONDS` after it, which bounds the
        valve's own time off the cloud; and our stream was down for no more than
        `BLANK_RECORD_MAX_STREAM_GAP_SECONDS` in total since, because a valve message sent
        while it was down is lost.

        A record made before the valve's report is older than what the valve said, so the
        report stands. A record made before a complete cloud read is not fresh at all, and
        drops the zones that read set. `createdTimestamp` is Kohler's clock and the basis
        ours, a few seconds apart at most; a record without one keeps nothing.
        """
        if not self._record_is_blank(payload):
            return set()
        created = payload.get("createdTimestamp")
        if not _number(created):
            return set()
        down_now = self.coordinator.stream_down_total()
        kept = set()
        for zone, (at, down_mark, from_valve) in self.cloud_watch.zone_basis.items():
            if zone not in self.model.zones:
                continue
            age = created - at
            if age > BLANK_RECORD_MAX_VALVE_GAP_SECONDS or (age < 0 and not from_valve):
                continue
            if down_now - down_mark <= BLANK_RECORD_MAX_STREAM_GAP_SECONDS:
                kept.add(zone)
        return kept

    def note_valve_report(self, zones: set[int]) -> None:
        """The valve has just reported these zones' full state: what a blank record must not undo."""
        mark = self.coordinator.stream_down_total()
        now = time.time()
        for zone in zones & set(self.model.zones):
            self.cloud_watch.zone_basis[zone] = (now, mark, True)

    def note_blank_record(self, payload: Any) -> None:
        """Kohler's cloud says Connected but holds no state for the valve: stay usable.

        Seen 2026-10-31: the cloud made the valve a new record at 05:40 PDT with every
        state field null, and it stayed that way until the valve next reported — which it
        only does when used. Refusing commands until then locked the shower out of Home
        Assistant for four hours while the Konnect app ran it. Owner's decisions, 2026-10-31:

        * **Commands go through** (`CloudConnectionWatch.commandable`). The valve answers
          the first one with its full status, which fills the record, and the normal
          reconcile then makes the valve fully operational again.
        * **Nothing from the blank record is copied in.** A zone's held state stands when
          `_blank_record_kept_zones` allows; otherwise it is unknown, and a command treats
          it as closed — which can only ever close a zone, never open one.
        * **Temperature is unknown** unless the valve itself reported the zone since we last
          held it. The valve's next status message makes it known (`GcsState._apply_solo`).
          A command that has to carry an unknown one sends the valve's own default
          (`GcsState.zone_default_temperature`), as the Konnect app does.

        Automatic writes need a complete state (`operational`): the warm-up restore and the
        Endless Shower restart wait for it, and a custom shower's resume after warm-up is
        not done at all over a blank record.
        """
        watch = self.cloud_watch
        if watch.blank_record:
            # Already judged since the last reconcile or stream break. A stream break
            # judges again, and what the valve reported in the meantime stands by its own
            # `zone_basis` entry.
            return
        kept = self._blank_record_kept_zones(payload)
        reported = {zone for zone in kept if watch.zone_basis[zone][2]}
        for zone in self.model.zones:
            if zone not in kept:
                setattr(self.gcs_state, f"valve{zone}", None)
        self.gcs_state.unknown_temperatures = set(self.model.zones) - reported
        watch.blank_record = True
        # Never "operational" over a blank record, whichever path read it: a manual refresh
        # reconciles without first invalidating, and automatic writes key off this.
        watch.state_ready = False
        watch.warmup_ready = False
        created = payload.get("createdTimestamp")
        watch.journal(
            "blank_record",
            outlets="kept" if kept == set(self.model.zones) else "unknown" if not kept else "partly kept",
            created=created,
        )
        if self._blank_warned and self._blank_warned_record == created:
            # One warning per record, however many stream breaks re-read it.
            return
        self._blank_warned, self._blank_warned_record = True, created
        _LOGGER.warning(
            "Kohler valve %s: Kohler's cloud holds a blank record for it; commands still go "
            "through, and its state fills in when the valve next reports",
            self.device_id,
        )

    def connectivity_lost(self, reason: str) -> None:
        """Cancel water-capable tasks; retain only eligible warmup configuration intent."""
        self._cancel_custom_shower(reason)
        for task in tuple(self._cutoff_tasks):
            task.cancel()
        self._cutoff_tasks.clear()
        self.forget_timings()
        self._last_open_masks = self._last_open_flows = None
        self._cancel_warmup_restore(reason)
        self._cancel_warmup_seed_reread(reason)
        self.coordinator.connectivity_event("actions_cancelled", device_id=self.device_id, reason=reason)

    def resume_pending_warmup(self) -> None:
        """Reconsider a deferred setting only on fresh, idle operational evidence."""
        target = self.option("warmup_restore_pending")
        if not target or not self.warmup_auto_restore or self.option("warmup_restore_suppressed", False):
            return
        if self.gcs_state.warmup_mode != WARMUP_DISABLED:
            if self.gcs_state.warmup_mode:
                self.set_option("warmup_restore_pending", None)
            return
        if self.cloud_watch.operational and self.cloud_watch.warmup_ready and not self.gcs_state.is_running:
            self._schedule_warmup_restore(target)

    def forget_timings(self) -> None:
        """Drop the cutoff detector's clocks across a stream gap. See `_handle_connected`."""
        self._cutoff.forget()
        self._sync_saved_clocks()

    def resume_saved_clocks(self, saved: Any) -> None:
        """Offer the detector the clocks the previous process saved for this valve.

        Once, at setup, after the journals exist and before the stream starts. See
        "Carrying a zone's clock across a Home Assistant restart" in `runtime_cutoff.py`.
        """
        self._cutoff.offer_resume(saved)
        # What the store already holds, near enough — not a change worth a write.
        self.saved_clocks = self._cutoff.export()

    @callback
    def resume_clocks_from_rest(self) -> None:
        """Give saved clocks their first look from a reconciled REST snapshot."""
        masks, paused, readings = self._zone_snapshot()
        self._cutoff.resume_from_snapshot(masks, paused, self._zone_limits(), readings)
        self._sync_saved_clocks()

    @callback
    def _sync_saved_clocks(self) -> None:
        """Hand the coordinator's store the detector's clocks, when they changed."""
        if (
            self.saved_clocks is None
            or self._stopping
            # A Core restart does not unload the entry, so `stop` never runs; the store's
            # final write takes what is held here.
            or self.hass.state in (CoreState.stopping, CoreState.final_write)
        ):
            return
        clocks = self._cutoff.export()
        if clocks != self.saved_clocks:
            self.saved_clocks = clocks
            self.coordinator.schedule_clock_save()

    def stop(self) -> None:
        """Cancel everything that could fire into a torn-down coordinator."""
        # First, so the clocks forgotten below stay saved for the next process.
        self._stopping = True
        self.connectivity_lost("the integration is shutting down")
        self._cancel_warmup_restore("the integration is shutting down")
        self._cancel_warmup_seed_reread("the integration is shutting down")
        self._cancel_preset_seed_reread("the integration is shutting down")
        # Before the stream, so a timer cannot fire into a half-torn-down coordinator.
        self.cloud_watch.async_stop()

    @callback
    def _apply_topology(self, settings: dict[str, Any]) -> bool:
        """Give this valve the outlet layout its own settings report.

        The entry's model came from the config flow, which asked the *first* valve — right
        for it, and not necessarily for a second one on the account. Same reasoning as
        `KohlerAnthemPlusCoordinator._apply_controller_topology`, and the same fallback:
        a read that yields nothing leaves the entry's model in place.

        Returns whether the read said anything. `False` means the caller should not latch
        `_topology_checked`: a response with no layout in it used to pin the entry's model
        for the life of the entry (Copilot's review of #3, 2026-09-10), which on a two-valve
        account can be the wrong layout. The read runs on every seed, so the next reconnect
        gets another chance — though entities already built keep their count until a reload.
        """
        detected = topology_from_valve_settings(settings)
        if not detected:
            return False
        model = model_for_topology(*detected)
        current = self.model
        if (model.outlets_valve1, model.outlets_valve2) == (
            current.outlets_valve1,
            current.outlets_valve2,
        ):
            return True
        _LOGGER.info(
            "%s (%s) reports %s; using that for this valve instead of the entry's %s",
            self.name,
            self.device_id,
            describe_topology(detected),
            current.sku,
        )
        self.gcs_state.model = model
        self.gcs.model = model
        if not model.uses_valve2:
            self.gcs_state.valve2 = None
        return True

    async def async_seed(self) -> None:
        """Read this valve's state, limits and presets over REST.

        The valve half of `KohlerAnthemPlusCoordinator._async_seed_state`, moved here
        unchanged apart from the topology read; that docstring says when it runs.
        """
        # Layout and limits first, state second — the reverse of the order the coordinator
        # used. The state read decodes the second zone's word only if the model has a
        # second zone, so a valve whose own layout differs from the entry's must have that
        # layout applied before its state is seeded, or a single-zone valve on a two-zone
        # entry starts life with a zone 2 it does not have.
        # Per-outlet limits, including `maximumRunTime` — the number Endless Shower
        # cannot act without.
        #
        # This used to arrive **only** over MQTT, unprompted and one outlet at a time,
        # which left a blind window of unknown length after a fresh install: the switch
        # read "on" while the feature was inert, and the owner was told to go change Max
        # Shower Duration in the Konnect app purely to provoke an announcement.
        # `gcsadvancestate` carries the same data and is readable on demand — it was
        # reachable all along, in a response this integration already fetched for
        # topology (see `docs/gcs/api.md` §1c, corrected 2026-08-17).
        #
        # Runs on every re-seed, not just the first: cheap, and it re-checks the limit
        # after a reconnect rather than trusting a value that may be hours stale.
        try:
            settings = await self.client.async_get_gcs_settings(
                self.gcs_device.device_id
            )
            # The same read says how the outlets split across the zones, which is what
            # this valve decodes and encodes every word with — its own layout, not the
            # entry's. See `_apply_topology`; once is enough, plumbing does not change.
            if not self._topology_checked:
                # Latched only once the read actually said something — see `_apply_topology`.
                self._topology_checked = self._apply_topology(settings)
            limits = outlet_limits_from_settings(settings)
            if limits:
                self.gcs_state.outlet_limits.update(limits)
                # Same path an MQTT announcement takes, so the value is persisted and
                # the cutoff detector is armed without waiting for the valve to speak.
                self._learn_run_times(self.gcs_state)
        except KohlerError as err:
            _LOGGER.debug("Could not read outlet limits over REST: %s", err)

        try:
            payload = await self.client.async_get_gcs_state(
                self.gcs_device.device_id
            )
            if self.cloud_watch is not None:
                # CLOUD CONNECTION WATCH. `connectionState` is a sibling of `state` in
                # this payload, and `apply_rest_state` below reads only `state` — so
                # without this line the field we already paid for is discarded, and the
                # sensor sits at `unknown` until a trigger fires hours later. Free: no
                # extra request, and it does not consume the check cooldown.
                #
                # `notify=False` — this runs during `async_setup`, before the platforms
                # exist; every caller of this method pushes a snapshot of its own.
                self.cloud_watch.note_rest_payload(
                    payload, "REST seed (setup, reconnect or update_entity)", notify=False
                )
                if self.cloud_watch.cloud_connected is not True:
                    raise KohlerError("No current valve state while cloud reachability is unknown or offline")
                self.cloud_watch.note_record_answer(payload)
            was_warmup = self.gcs_state.warmup_mode
            # A blank record would seed made-up defaults (38 °C, no flow, outlets off) over
            # the state we last held. See `note_blank_record`.
            if self._record_is_blank(payload):
                self.note_blank_record(payload)
            else:
                # The words this writes are the cloud's, and a partly filled record's are
                # made up: no earlier report or read may vouch for them over a later blank
                # record. A complete reconcile sets the basis again.
                self.cloud_watch.zone_basis.clear()
                self.gcs_state.apply_rest_state(payload)
            mode_now = self.gcs_state.warmup_mode
            if was_warmup is not None and mode_now != was_warmup:
                # The mode moved while we were not listening. `apply_rest_state` writes
                # `warmup_mode` straight in, so this never reaches
                # `_handle_warmup_mode_change` and nothing else would record it — the
                # one way a disable can happen and leave no trace in the journal at all.
                #
                # This reseed runs on every MQTT reconnect, so the gap it covers is a
                # change during a stream outage — which the hub web UI causes for real:
                # any signed-in use of it writes `warmUpDisabled` (api.md §3h), and a
                # sign-in while the stream is down lands exactly here.
                #
                # A discovered disable restores through the same machinery as an
                # announced one: same decision function, same self-write grace, same
                # single-flight guard — and `_async_restore_warmup` waits its delay and
                # re-checks the *live* mode before writing, so "the REST read is of
                # unknown age" costs nothing by write time. What a discovery still
                # cannot have is a `before_window` — the wire context happened while
                # there was no wire — so `source: "rest"` stays on the record and the
                # `restoring` field says what was decided. Recorded-but-never-restored
                # from 2026-08-21 until 2026-08-22 (owner's decision to wire it).
                write_age, ours = self._warmup_write_status(mode_now)
                restoring = should_restore_warmup(
                    was_warmup,
                    mode_now,
                    enabled=self.warmup_auto_restore,
                    self_write_mode=self._warmup_self_write_mode,
                    self_write_age=write_age,
                    grace_seconds=WARMUP_SELF_WRITE_GRACE_SECONDS,
                )
                self._warmup_journal(
                    "mode",
                    before=was_warmup,
                    after=mode_now,
                    ours=ours,
                    source="rest",
                    restoring=restoring,
                )
                if restoring:
                    self._schedule_warmup_restore(was_warmup)
            # The third way to learn a mode, and the one `_remember_warmup_mode`'s
            # docstring used to miss. MQTT alone forgets a mode set while the stream was
            # down; our own writes alone forget a mode set from the app or touchscreen;
            # and *both* forget a mode that was simply already in force when we started.
            #
            # That third gap disabled auto-restore for seven hours on 2026-08-20: the
            # valve was in `warmUpAllOutletsWithNoStartDelay`, read correctly over REST
            # at 19:35:32Z, then disabled at 20:36:28Z — and the restore was skipped with
            # "no enabled mode has ever been seen", because no *announcement* had
            # happened in that session. See `_async_restore_warmup`.
            mode = self.gcs_state.warmup_mode
            if mode is not None and mode != WARMUP_DISABLED:
                self._remember_warmup_mode(mode)
        except KohlerError as err:
            if isinstance(err, DeviceOffline):
                self.cloud_watch.note_offline()
            _LOGGER.debug("Could not seed GCS state: %s", error_label(err))

        # ⚠️ **No mode in the payload is not a mode of "unknown" — it is a read that did not
        # answer.** `apply_rest_state` does `warm.get("warmUp") or self.warmup_mode`, so a
        # response carrying no `warmUpState.warmUp` leaves whatever was there, which at setup
        # is nothing: the select renders `unknown` and auto-restore has no target.
        #
        # Waiting for MQTT does not close it. The valve never volunteers its mode on connect
        # — over all 74 raw captures the first `GCS_WARM_STS` in a file lands between 137 s
        # and 7 h in — so the gap is bounded by nothing. Seen live 2026-09-14 19:58 PDT
        # during a restart-heavy afternoon: unknown for 20 minutes, and it only ended because
        # the owner set the mode by hand. See `docs/gcs/api.md` §3j.
        #
        # So ask again. Owner's decision, 2026-09-15.
        if self.gcs_state.warmup_mode is None:
            self._schedule_warmup_reread()


        # Presets push over MQTT on every create, edit, rename, and delete, so this is
        # only the seed — nothing re-reads them on a clock.
        #
        # ⚠️ **A failure here is no longer cosmetic.** Preset 1's stored words are what the
        # Shower switch sends, and a push only arrives when the preset changes — so without
        # this read the switch says "not ready" until the next reconnect. A WARNING, and the
        # same bounded background re-read the warm-up mode gets (owner, 2026-10-19).
        try:
            presets = await self.client.async_get_gcs_presets(
                self.gcs_device.device_id
            )
            # A reply with no preset list read nothing, and `apply_preset_list` says only
            # "unchanged" for it — the reconcile calls the same reply incomplete. Count it as
            # the failure it is, or the switch stays "not ready" with no WARNING and no retry.
            if not has_preset_list(presets):
                raise KohlerError("Kohler's reply carried no preset list")
            self.gcs_state.apply_preset_list(presets)
        except KohlerError as err:
            _LOGGER.warning(
                "Could not read the GCS presets: %s. The Shower switch waits for preset %s's "
                "stored words; reading them again in the background",
                err,
                SHOWER_ON_PRESET_ID,
            )
            self._schedule_preset_reread()
        else:
            self._cancel_preset_seed_reread("the presets were read")

    @callback
    def _schedule_warmup_reread(self) -> None:
        """Spawn the unknown-mode re-read, at most one at a time.

        **Background, not inline.** `WARMUP_SEED_RETRY_DELAYS` spans six minutes; awaiting it
        from `async_seed` would hold `async_setup_entry` open for that long and leave the entry
        in "setting up". `async_create_background_task` binds the task to this config entry —
        the API `_schedule_warmup_restore` should have used, and `stop()` cancels it as well.

        Single-flight: `async_seed` also runs on every MQTT reconnect, and a reconnect storm
        would otherwise stack a six-minute walk per reconnect, all reading the same field.

        **Checked against the whole supported range, 2026-09-15.** `hacs.json` and the README
        promise **2025.11** or later (2024.4 until 2026-10-30, 2024.2 when this was checked), so "it works on this box"
        is not the test:

        * **2024.2.0** (the floor then) — `ConfigEntry.async_create_background_task(hass, target,
          name)`, a `@callback def`. `HomeAssistant.async_create_background_task` already said
          *"will not block startup ... If you are using this in your integration, use the
          create task methods on the config entry instead"*, and `async_block_till_done`
          already awaited only `_tasks`, never `_background_tasks`. So the six-minute walk
          does not hold up startup even below the oldest release we claim now.
        * **2026.9.2** (running here) — same `@callback def`, plus an `eager_start` default we
          do not pass.

        ⚠️ Home Assistant's `dev` branch has since made it `async def`. When that reaches a
        release this call must be awaited and this method must stop being a `@callback`, or it
        binds a coroutine instead of a task and the walk silently never runs.
        """
        if self._warmup_seed_task is not None and not self._warmup_seed_task.done():
            return
        self._warmup_seed_task = self.entry.async_create_background_task(
            self.hass,
            self._async_reread_warmup_mode(),
            name=f"{DOMAIN} warmup mode re-read",
        )

    @callback
    def _cancel_warmup_seed_reread(self, reason: str) -> None:
        """Drop a pending unknown-mode re-read, saying why."""
        task = self._warmup_seed_task
        self._warmup_seed_task = None
        if task is not None and not task.done():
            _LOGGER.debug("warmup mode re-read cancelled, %s", reason)
            task.cancel()

    async def _async_reread_warmup_mode(self) -> None:
        """Ask `gcs-state` again until it carries a warmup mode, or the attempts run out.

        **Re-reads rather than falling back to `last_warmup_mode`** — owner's decision,
        2026-09-15. The persisted value is a memory of what this integration last saw, and
        presenting it as the live mode would be inventing one: a mode changed in the Konnect
        app while Home Assistant was down would be reported back as current, and the next
        genuine disable would be measured against a `before` that was never true.

        Only the warmup field is taken from the response, deliberately. A reseed runs with
        the stream up, so re-applying a whole payload fetched seconds ago could overwrite
        valve words that MQTT delivered while this was waiting.

        Sets `warmup_mode` directly, the same way `apply_rest_state` does, so it does not
        reach `_handle_warmup_mode_change`. That is right: filling in an unknown is not a
        transition, there is no `before` to restore to, and `should_restore_warmup` would
        refuse it anyway.

        Spawned by `_schedule_warmup_reread`, which explains why this is a task and not an
        inline wait. It is bound to the config entry and cancelled by `stop()`, so it cannot
        repeat the defect `_cancel_warmup_restore` exists to prevent.

        Gives up rather than looping. If six minutes of asking produced nothing, the cloud is
        not going to answer this field on the next request either, and the valve's own
        announcement is still coming — `WARMUP_MODE_STILL_UNKNOWN` says so and stops.
        """
        for delay in WARMUP_SEED_RETRY_DELAYS:
            await asyncio.sleep(delay)
            if not self.cloud_watch.operational:
                return
            if self.gcs_state.warmup_mode is not None:
                # The valve announced it while we were waiting. At these delays that is a
                # real possibility rather than a formality, and the whole point of the walk
                # is already satisfied — so stop without spending a request.
                _LOGGER.debug("Warmup mode arrived over MQTT; re-read not needed")
                return
            try:
                generation = self.cloud_watch._generation
                payload = await self.client.async_get_gcs_state(
                    self.gcs_device.device_id
                )
            except KohlerError as err:
                if isinstance(err, DeviceOffline) and generation == self.cloud_watch._generation:
                    self.cloud_watch.note_offline()
                _LOGGER.debug("Warmup mode re-read failed: %s", err)
                continue
            if generation != self.cloud_watch._generation:
                continue
            self.cloud_watch.note_rest_payload(payload, "warmup mode recovery")
            if self.cloud_watch.cloud_connected is not True or self.cloud_watch._stale:
                return
            warm = ((payload or {}).get("state") or {}).get("warmUpState") or {}
            mode = warm.get("warmUp")
            if not mode:
                continue
            mode = str(mode)
            self.gcs_state.warmup_mode = mode
            self.cloud_watch.warmup_ready = True
            _LOGGER.debug("Warmup mode arrived on a re-read after %.1fs: %s", delay, mode)
            if mode != WARMUP_DISABLED:
                # Same reason the seed does this: a mode that was simply already in force
                # when we started is the third way to learn a restore target.
                self._remember_warmup_mode(mode)
            # ⚠️ **Required because this is a task, not part of the seed.** Inside
            # `async_seed` the platforms do not exist yet and every caller pushes its own
            # snapshot afterwards, so writing the attribute was enough. This lands a minute
            # or five later, with the entities long since built and nothing else due to
            # push — without this the select would keep showing `unknown` until the next
            # MQTT message or reseed, which is the very wait this walk exists to end.
            self._push()
            self.resume_pending_warmup()
            return
        _LOGGER.warning(WARMUP_MODE_STILL_UNKNOWN)

    @callback
    def _schedule_preset_reread(self) -> None:
        """Spawn the failed-preset-read re-read, at most one at a time.

        The same shape as `_schedule_warmup_reread`, for the same reasons — read its docstring
        for the background-task API and the supported-range check, which apply here unchanged:
        `PRESET_SEED_RETRY_DELAYS` spans six minutes, so it cannot be awaited from `async_seed`,
        and a reconnect storm must not stack one walk per reconnect.

        ⚠️ The same `dev`-branch caveat too: when `ConfigEntry.async_create_background_task`
        becomes `async def` in a release, both schedulers must await it and stop being
        `@callback`s.
        """
        if self._preset_seed_task is not None and not self._preset_seed_task.done():
            return
        self._preset_seed_task = self.entry.async_create_background_task(
            self.hass,
            self._async_reread_presets(),
            name=f"{DOMAIN} preset re-read",
        )

    @callback
    def _cancel_preset_seed_reread(self, reason: str) -> None:
        """Drop a pending preset re-read, saying why."""
        task = self._preset_seed_task
        self._preset_seed_task = None
        if task is not None and not task.done():
            _LOGGER.debug("GCS preset re-read cancelled, %s", reason)
            task.cancel()

    async def _async_reread_presets(self) -> None:
        """Ask `gcs-preset` again after the seed's read failed, until one answers or the
        attempts run out.

        **Why it matters.** The Shower switch sends preset 1's stored words and, by design,
        reads nothing when it is pressed. The words come from the seed's read and from
        `GCS_PRESET_STS`, which the valve pushes only when a preset changes — so a failed seed
        read with no push behind it left the switch "not ready for control" until the next
        reconnect, with only a DEBUG line to say why.

        Mirrors `_async_reread_warmup_mode`: the same delays, the same return while the valve
        is not operational, the same generation check so a reply from before a connectivity
        change is not taken as current, and `DeviceOffline` noted the same way. Unlike that
        walk it applies the whole list — it is the list it asked for, fetched after the wait,
        so it is at least as fresh as anything MQTT delivered meanwhile.

        Spawned by `_schedule_preset_reread`, bound to the config entry, cancelled by `stop()`
        and by a later successful seed read. Gives up rather than looping, with one WARNING:
        a push or the next reconnect's seed still brings the words.
        """
        for delay in PRESET_SEED_RETRY_DELAYS:
            await asyncio.sleep(delay)
            if not self.cloud_watch.operational:
                return
            try:
                generation = self.cloud_watch._generation
                presets = await self.client.async_get_gcs_presets(
                    self.gcs_device.device_id
                )
            except KohlerError as err:
                if isinstance(err, DeviceOffline) and generation == self.cloud_watch._generation:
                    self.cloud_watch.note_offline()
                _LOGGER.debug("GCS preset re-read failed: %s", err)
                continue
            if generation != self.cloud_watch._generation:
                continue
            if not has_preset_list(presets):
                # Nothing was read, whatever the status said: ask again, as the seed does.
                _LOGGER.debug("GCS preset re-read carried no preset list")
                continue
            self.gcs_state.apply_preset_list(presets)
            _LOGGER.debug("GCS presets arrived on a re-read after %.1fs", delay)
            # A task, not part of the seed: the entities exist by now and nothing else is due
            # to push, so without this they would not see the words until the next message.
            self._push()
            return
        _LOGGER.warning(
            "The GCS presets could not be read on any attempt at startup. The Shower switch "
            "stays not ready until preset %s's stored words arrive, on a preset change or the "
            "next reconnect",
            SHOWER_ON_PRESET_ID,
        )

    def announce_readiness(self) -> None:
        """Say at startup whether the cutoff feature can act — the coordinator's old
        end-of-setup block, per valve."""
        # Say at startup whether the cutoff feature can act. The switch keeps its state
        # across restarts, so without this the only warning would be the one printed when
        # somebody last toggled it — possibly weeks ago, on a different set of known limits.
        self._journal(
            "arm",
            enabled=self.restart_on_runtime_cutoff,
            run_times=self.outlet_run_times,
            awaiting=self.outlets_awaiting_run_time,
            zone_limits={z: list(v) for z, v in self._zone_limits().items()},
        )
        if self.restart_on_runtime_cutoff:
            if self._run_times:
                # Stated positively on every start, at WARNING so it shows under default
                # logging. Silence is ambiguous — "armed" and "the feature quietly stopped
                # working" look identical from the log — and this is a feature that can
                # restart water with nobody present, so it should announce itself.
                _LOGGER.warning(
                    ENDLESS_SHOWER_ON, describe_duration(self.outlet_run_times)
                )
                # No "match the durations" nag here any more — removed 2026-08-22, owner's
                # decision. It fired on every start of every dual-product install whether or
                # not the durations differed, which this integration cannot know: the hub's
                # Max Shower Duration is not readable from the cloud (local API only, and
                # storing the hub PIN was ruled out). `runtime_cutoff.py` no longer warns
                # when an observed minute-boundary stop shows the controller PREEMPTING the
                # valve (hub limit below the valve's — Endless Shower silently defeated): that
                # warning was removed 2026-11-24, owner's decision, and preemption, like a
                # controller sweep past the valve's limit, is journalled only. The one
                # WARNING left there is a 0x00 stop that matches an announced limit.
            else:
                _LOGGER.warning(ENDLESS_SHOWER_NOT_SET_UP)

    def journal_baseline(self) -> None:
        """Record the mode in force when the warmup journal opened. See the comment inside."""
        # BASELINE: what mode was in force when this file opened, from the REST seed above.
        #
        # Without it a journal is unreadable on its own. **The valve never volunteers its
        # warmup mode on connect** — measured 2026-08-21 over all 74 raw captures: 17 hold a
        # `GCS_WARM_STS` at all, and in 16 the first one lands between 137 s and 7 h after
        # the log opened. The 17th, at +1.7 s, only looks like a connect announcement: it is
        # the echo of our own write on 08-21 at 03:40:10Z, which landed in a file that had
        # opened 1.7 s earlier *because* persisting the mode reloaded the entry — the bug
        # `cde9bf4` fixed, so that artefact cannot recur.
        #
        # So a file that records a `disabled` an hour in has no record of what was displaced
        # or since when, and an empty file cannot be told apart from a broken one.
        #
        # Written here rather than in `_async_seed_state` because the first seed runs before
        # this log exists, and this is the one place that happens exactly once per file.
        self._warmup_journal(
            "baseline",
            mode=self.gcs_state.warmup_mode,
            auto_restore=self.warmup_auto_restore,
            restores_to=self.last_warmup_mode,
            source="rest",
        )

    # ------------------------------------------------------------------ #
    # Moved from the coordinator, 2026-09-08 — bodies unchanged
    # ------------------------------------------------------------------ #
    @callback
    def async_refresh_setup_issue(self) -> None:
        """Raise or clear the Repairs card for an Endless Shower that cannot act.

        Called wherever either half of the condition can change: at setup, when the valve
        announces a limit, and when the switch is toggled. Idempotent — Home Assistant keeps
        one issue per id, so re-creating an existing one is a no-op and deleting a missing
        one is too.

        The condition is `zones_awaiting_run_time`, not "nothing known at all", so a valve
        that has reported one zone but not the other still raises it. Half-armed is not armed
        for the zone that has no limit, and that is exactly the silent case worth surfacing.
        """
        issue_id = self.issue_id
        if self.restart_on_runtime_cutoff and self.zones_awaiting_run_time:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_NOT_SET_UP,
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    @property
    def outlet_run_times(self) -> dict[int, int]:
        """Learned `maximumRunTime` per outlet, keyed by **1-based** outlet number.

        Empty until the valve announces, which it does unprompted and one outlet at a time.
        An outlet missing from here cannot be restarted after a cutoff — there is nothing to
        compare its run length against — so callers that report readiness must consult this
        rather than assuming the feature is live.
        """
        return {outlet_id + 1: seconds for outlet_id, seconds in self._run_times.items()}

    @property
    def armed_zones(self) -> list[int]:
        """Zones the cutoff feature can actually act on.

        The unit that matters, since the valve times per zone: a zone is armed as soon as
        *any* of its outlets has reported a `maximumRunTime`, because that is enough to have
        something to compare the zone's flow duration against. Outlet-level readiness is
        still reported alongside — it is what the valve announces — but a zone with one
        known outlet is protected, not half-protected.
        """
        return [zone for zone, limits in self._zone_limits().items() if limits]

    @property
    def zones_awaiting_run_time(self) -> list[int]:
        """Zones where no outlet has reported a limit yet. Empty means fully armed."""
        return [zone for zone, limits in self._zone_limits().items() if not limits]

    @property
    def outlets_awaiting_run_time(self) -> list[int]:
        """Outlets with no known limit yet, 1-based. Empty means every outlet reported."""
        known = self._run_times
        return [
            outlet
            for outlet in range(1, self.model.total_outlets + 1)
            if (outlet - 1) not in known
        ]

    @property
    def restart_on_runtime_cutoff(self) -> bool:
        """Whether to re-open an outlet the valve closed on its own run-time limit.

        Read live from the entry options rather than cached, so toggling the checkbox takes
        effect on the reload without needing a restart. Off unless explicitly enabled.
        """
        return bool(self.option(CONF_RESTART_ON_RUNTIME_CUTOFF, False))

    @callback
    def _remember_open_masks(self) -> None:
        """Keep the last outlet masks seen while water was actually running.

        **A fallback record of what a cutoff has to be undone with.** When a zone hits its
        limit the valve does not close one outlet, it clears that zone's whole mask and sets
        the pause flag in the same message — so by the time the close is detected, the record
        of what was running has already been destroyed, and rebuilding from current state
        restores nothing.

        The detector keeps its own per-zone copy of the pre-pause mask, which is more precise
        and is what the restore prefers. This snapshot still earns its place for the zone the
        detector did *not* fire on: when a preset drives the shower, the cut pauses every
        zone the preset owns, and only this has any record of what the un-expired zone was
        doing (measured 2026-08-13 20:52:46 — zone 2 expired at 3600 s, zone 1 was paused at
        1831 s).

        **Flow is snapshotted here too, for the same zone.** `ZoneCutoff.reading` only ever
        covers the zone whose *own* duration matched a limit — the detector never classifies
        the co-paused zone as a cutoff at all (its duration matches nothing), so it has no
        reading of its own to hand back. This is the only surviving record of what it was
        running, same reasoning as the mask.

        Only updated while something is open **and nothing is paused**, which is precisely
        what makes it survive the cutoff message: an all-closed or paused snapshot never
        overwrites it, so this always holds the last genuinely-flowing moment for both zones
        together.
        """
        state = self.gcs_state
        if state is None:
            return
        masks = {
            zone: (word.outlet_mask if word else 0)
            for zone, word in ((1, state.valve1), (2, state.valve2))
        }
        if not any(masks.values()):
            return
        if any(word and word.paused for word in (state.valve1, state.valve2)):
            return
        self._last_open_masks = masks
        self._last_open_flows = {
            zone: word.flow_percent
            for zone, word in ((1, state.valve1), (2, state.valve2))
            if word is not None
        }

    @callback
    def _learn_run_times(self, state: GcsState) -> None:
        """Absorb any newly announced `maximumRunTime` and remember it across restarts.

        The valve announces one outlet at a time, unprompted, so this fills in gradually and
        is the only way the figure can ever be obtained — nothing can ask for it.
        """
        learned = {
            outlet_id: limits.maximum_run_time
            for outlet_id, limits in state.outlet_limits.items()
            if limits.maximum_run_time is not None
        }
        new = {k: v for k, v in learned.items() if self._run_times.get(k) != v}
        if not new:
            return
        self._run_times.update(new)
        _LOGGER.info(
            "Learned run-time limit for outlet(s) %s: %s — the run-time cutoff feature is "
            "armed for them",
            ", ".join(str(k + 1) for k in sorted(new)),
            ", ".join(f"{v}s" for _, v in sorted(new.items())),
        )
        self.store(
            CONF_OUTLET_RUN_TIMES,
            {str(k): v for k, v in sorted(self._run_times.items())},
        )
        # The reason the Repairs card can look after itself: this is the moment the owner's
        # trip to the Konnect app pays off, and it needs no restart to be noticed.
        self.async_refresh_setup_issue()

    def _zone_limits(self) -> dict[int, tuple[int, ...]]:
        """The distinct `maximumRunTime` values configured for each zone's outlets.

        The valve reports this per outlet but **times it per zone** (see
        `anthem_plus/runtime_cutoff.py`), so there is no single "the" limit for a zone unless
        its outlets happen to agree — which they do on every install seen, all six at 900 s.

        Where they disagree, every distinct value is offered as a candidate rather than
        picking one. A mixed-limit zone has never been observed and there is no evidence for
        which value the valve would use; matching any of them means such a zone is still
        protected, and the cost is a handful of extra 10 s windows in a 15-minute session
        that would each also have to coincide with a `0x40` pause to fire.

        ⚠️ **`maximumRunTime` only. Preset timers are deliberately excluded — do not add
        them here.** A preset carries its own `time` (`GCS_PRESET_STS`), a *second*
        independent limit that stops a preset-driven session early whenever it is lower than
        `maximumRunTime`; when this was decided, this install ran a 1800 s preset under a
        3600 s hardware gate, so it was the preset that stopped the shower. Those stops land as
        `verdict: "ignored"` with a large `off_by`, and that is the intended outcome: the
        hardware gate cutting a shower short is what this feature exists to defeat, whereas a
        preset ending at its own configured duration is the system doing what the user asked.
        Restarting those would override a setting somebody chose on purpose. Owner's decision,
        2026-08-17 — see `docs/gcs/api.md`, "two independent timers".
        """
        limits: dict[int, set[int]] = {zone: set() for zone in self.model.zones}
        for outlet in range(1, self.model.total_outlets + 1):
            seconds = self._run_times.get(outlet - 1)
            if seconds is None:
                continue
            zone, _ = self.model.outlet_location(outlet)
            limits.setdefault(zone, set()).add(seconds)
        return {zone: tuple(sorted(values)) for zone, values in limits.items()}

    def run_time_limits_for_zone(self, zone: int) -> tuple[int, ...]:
        """The `maximumRunTime` candidates for one zone. Empty until the valve announces."""
        return self._zone_limits().get(zone, ())

    def zone_flowing_for(self, zone: int) -> float | None:
        """Seconds this zone has been flowing, from the cutoff detector's own clock.

        Fed on every message whether or not the restart option is on, so it is available
        regardless. None when the zone is idle, or after a reconnect until it next starts.
        """
        return self._cutoff.flowing_for(zone)

    @callback
    def _check_runtime_cutoff(self) -> None:
        """Re-open a zone the valve closed on its own timer, when the option is on.

        Off unless `restart_on_runtime_cutoff` is enabled — this **defeats a manufacturer
        cutoff**, and with no resume limit the water keeps coming back for as long as
        somebody leaves it running. That is the configured intent, not an oversight; the
        limit question was put to the owner and answered "unlimited". Every resume is logged
        at WARNING so there is always a record of water having been restarted automatically.

        **Per zone, not per outlet.** The valve's timer starts when a zone begins flowing and
        is not reset by outlet changes within that zone, so that is what has to be timed.
        Timing each outlet from its own opening — which this did until 2026-08-14 — fires
        only when a zone runs one unchanging outlet for the whole session, and misses
        everything else: 3 of 4 real cutoffs went undetected in the logs that exposed this.

        Temperature carries over because `async_apply_valve` preserves it, and flow follows
        `DEFAULT_FLOW_PERCENT` like every other write.

        Detection is duration-only and lives in `anthem_plus/runtime_cutoff.py`, which
        documents why that is sound. Nothing fires without a positive match, and every
        decision — including every *non*-match — is written to the cutoff debug log.
        """
        state = self.gcs_state
        if state is None:
            return

        self._learn_run_times(state)
        masks, paused, readings = self._zone_snapshot()
        fired = self._cutoff.update(masks, paused, self._zone_limits(), readings)
        self._sync_saved_clocks()
        if not fired or not self.restart_on_runtime_cutoff:
            if fired:
                # Detected but not acted on. Without this line the debug log would show a
                # `cutoff` verdict and no restore, which reads like a bug rather than the
                # switch being off.
                self._journal(
                    "restore",
                    skipped="restart_on_runtime_cutoff is off",
                    zones=[cut.zone for cut in fired],
                )
            return

        # Detection and restart used to log a line each. One message now covers both, and it
        # is emitted only once the water is actually back — so it never claims a restart that
        # then failed. The cut time is captured here rather than in the restart, which runs a
        # few seconds later as a task.
        cut_at = dt_util.now()
        if not self.cloud_watch.operational:
            return
        task = self.hass.async_create_task(self._async_restart_after_cutoff(fired, cut_at))
        self._cutoff_tasks.add(task)
        task.add_done_callback(self._cutoff_tasks.discard)

    def _zone_snapshot(
        self,
    ) -> tuple[dict[int, int], dict[int, bool], dict[int, ZoneReading]]:
        """Each zone's outlet mask, pause flag and reading, as the cutoff detector takes them."""
        state = self.gcs_state
        masks: dict[int, int] = {}
        paused: dict[int, bool] = {}
        readings: dict[int, ZoneReading] = {}
        for zone in self.model.zones:
            word = state.zone_word(zone)
            masks[zone] = word.outlet_mask if word else 0
            paused[zone] = bool(word and word.paused)
            if word is not None:
                # Fahrenheit unconditionally, whatever the account displays: this feeds a
                # diagnostic log that gets read alongside captures from other sessions, and
                # a unit that changes with a setting makes those incomparable.
                readings[zone] = ZoneReading(
                    flow_percent=round(word.flow_percent, 1),
                    temperature_f=round(word.temperature_celsius * 9 / 5 + 32, 1),
                )
        return masks, paused, readings

    @callback
    def _journal(self, event: str, **fields: Any) -> None:
        """A cutoff-trail record from the valve's own logic (arm, restore). Event loop.

        No-op before setup has built the fan-out. Where the record goes — the Report Log
        while its switch is on, plus the author's development capture on one machine — is
        the fan-out's business; so is getting a sink its executor open when it asks.
        """
        journals = self.coordinator.journals
        if journals is None:
            return
        journals.note("cutoff", event, **self._tagged(fields))

    async def _async_restart_after_cutoff(
        self, fired: list[ZoneCutoff], cut_at: Any
    ) -> None:
        """Put back exactly what was flowing in the zones the valve cut.

        The valve clears the zone's mask in the same message that reports the cut, so current
        state says nothing about what the shower was doing. Two independent records survive
        it — the detector's own pre-pause mask, which is the precise instant before the cut,
        and `_last_open_masks` as a fallback — and either beats rebuilding from a mask that
        has already been wiped. Measured live: rebuilding from current state brought a
        four-outlet shower back as outlet 4 alone.

        **A second zone is restored too, but only if it is also paused.** Normally a cut
        pauses just the expiring zone and leaves the other's mask untouched — 10 of the 11
        cutoffs in the corpus. The exception is when a preset is driving the shower: the cut
        is internally `{preset, action:"Off"}`, so it pauses *every* zone the preset owns,
        and the zone that did not expire has had its mask wiped just as thoroughly. Its
        timing proves nothing (1831 s in the one captured instance), so the pause flag is
        what identifies it.

        A zone that is neither cut nor paused is re-sent exactly as it reads now, so anything
        changed there in the second between the cut and this write survives.

        **Flow is restored from `cut.reading`, not left to `DEFAULT_FLOW_PERCENT`.** This is
        deliberately a different rule from `async_apply_valve`'s ordinary writes, which never
        inherit flow — that rule exists so nothing silently *adopts* the touchscreen's last
        value on an unrelated write. A restore is not that: it is putting back a value this
        code itself observed running a moment before it force-closed the zone, which is
        squarely what "restore" should mean. Measured live 2026-08-14: a preset-driven shower
        running at 82.5% was cut and had been coming back at 100% — 2.9x on zone 1, which had
        no outlet open at all. `async_apply_valve` honours whatever flow byte it is given
        exactly, uncapped and unscaled against any ceiling (verified on hardware; see
        `docs/gcs/api.md#flow-the-valve-obeys-the-touchscreen-is-what-computes-limits`), so
        replaying the observed value reproduces the observed experience regardless of whether
        the valve is calibrated — there is no ceiling to reason about either way. **Covers the
        `also_paused` zone too**, from `_last_open_flows` — the same snapshot-of-last-resort
        `_last_open_masks` provides for its mask, and for the same reason: the detector never
        classifies that zone as a cutoff (its own duration matches nothing), so it has no
        `ZoneCutoff.reading` to draw on. Falls back to `DEFAULT_FLOW_PERCENT` only when
        neither source has a value for that zone.
        """
        state = self.gcs_state
        if self.gcs is None or state is None:
            return
        if not self.cloud_watch.operational:
            return

        snapshot = self._last_open_masks or {}
        flow_snapshot = self._last_open_flows or {}
        masks: dict[int, int] = {}
        flows: dict[int, float] = {}
        also_paused: list[int] = []
        cut_zones = {cut.zone for cut in fired}
        for zone in self.model.zones:
            word = state.zone_word(zone)
            masks[zone] = word.outlet_mask if word else 0
            if zone in cut_zones or not (word and word.paused):
                continue
            # Paused alongside a cut it did not cause: the preset case above. Only the
            # snapshot can say what it was doing, since the detector never saw it expire.
            if snapshot.get(zone):
                masks[zone] = snapshot[zone]
                also_paused.append(zone)
                if zone in flow_snapshot:
                    flows[zone] = flow_snapshot[zone]
        for cut in fired:
            # The detector's mask is authoritative — it is the last mask seen flowing in that
            # exact zone. `_last_open_masks` covers the case where the detector was fed a
            # zero mask first (a snapshot ordering quirk), and 0 means "nothing to restore",
            # which is reported rather than silently sent.
            restore = cut.mask or snapshot.get(cut.zone, 0)
            if not restore:
                _LOGGER.warning(ENDLESS_SHOWER_NOTHING_TO_RESTORE)
            masks[cut.zone] = restore
            # The detector's own reading is authoritative for the zone it actually timed —
            # more precise than the snapshot, same precedence as the mask above.
            if cut.reading is not None:
                flows[cut.zone] = cut.reading.flow_percent
            elif cut.zone in flow_snapshot:
                flows[cut.zone] = flow_snapshot[cut.zone]

        self._journal(
            "restore",
            zones=[cut.zone for cut in fired],
            also_paused=also_paused,
            masks=masks,
            from_detector={cut.zone: cut.mask for cut in fired},
            from_snapshot=snapshot,
            was_flow_percent=dict(flows),
            was_temperature_f={
                cut.zone: cut.reading.temperature_f
                for cut in fired
                if cut.reading is not None
            },
            writing_flow_percent={
                zone: flows.get(zone, DEFAULT_FLOW_PERCENT)
                for zone in sorted(cut_zones | set(also_paused))
            },
            # True when every zone being restored — the cut zone(s) and any also_paused one —
            # had a captured flow to draw on, so the write below reproduces it exactly. False
            # means at least one zone had no reading and fell back to DEFAULT_FLOW_PERCENT —
            # a guess, not a restore.
            flow_preserved=all(zone in flows for zone in cut_zones | set(also_paused)),
        )
        if not any(masks.values()):
            return

        # Timed because this call, not our own logic, is where a slow restore comes from.
        # Measured over seven live cutoffs the decision above is a flat 0.4 ms while this
        # varies 0.64-5.05 s — so the only number worth recording is this one, and it belongs
        # in the cutoff log rather than `home-assistant.log`, which rotates away.
        started = time.monotonic()
        try:
            await self.async_apply_valve(
                zone_masks=masks, zone1_flow=flows.get(1), zone2_flow=flows.get(2)
            )
        except (KohlerError, HomeAssistantError) as err:
            # Never retried: a failed restart leaves the water off, which is the safe end
            # state, and a retry loop against a valve that is refusing is not.
            _LOGGER.warning("Restart after run-time cutoff failed: %s", err)
            self._journal("restore_failed", zones=[cut.zone for cut in fired], error=str(err))
            return
        restored = sorted(
            outlet
            for outlet in range(1, self.model.total_outlets + 1)
            for zone, bit in [self.model.outlet_location(outlet)]
            if masks.get(zone, 0) >> bit & 1
        )
        _LOGGER.warning(ENDLESS_SHOWER_RESTARTED, cut_at.strftime("%H:%M:%S"))
        self._journal(
            "restore_done",
            outlets=restored,
            write_seconds=round(time.monotonic() - started, 3),
        )
        # The valve does not reliably announce a restored zone — 17 of the corpus's 18
        # restores drew a GCS_SOLO_STS within 0.06-1.08 s, one drew nothing for 176.77 s
        # while the water ran — and the detector's clock used to start only on that
        # announcement. An anchor that late reads as "matches no limit" at the next cutoff
        # and leaves the water off with nothing saying why. The write that just succeeded is
        # when the water came back, so anchor there; a prompt announcement wins the race
        # harmlessly (`note_restore` skips zones already timed). Session 12 §3, fixed
        # 2026-08-22.
        self._cutoff.note_restore(
            {
                zone: masks[zone]
                for zone in cut_zones | set(also_paused)
                if masks.get(zone)
            },
            readings={
                cut.zone: cut.reading for cut in fired if cut.reading is not None
            },
        )
        self._sync_saved_clocks()

    async def async_apply_valve(
        self,
        *,
        zone1_temperature: float | None = None,
        zone2_temperature: float | None = None,
        zone1_flow: float | None = None,
        zone2_flow: float | None = None,
        zone_masks: dict[int, int] | None = None,
        paused: bool = False,
    ) -> None:
        """Re-send both valve words with selected fields overridden.

        The valve accepts no partial write: every command carries the complete state of
        both zones. So changing one zone's temperature means rebuilding both words from
        current state and re-sending. Anything not overridden is preserved, including which
        outlets are open — which is what makes it safe to adjust temperature mid-shower.

        This mirrors the Konnect app, which POSTs a fresh ``solowritesystem`` on every
        temperature, flow, or outlet adjustment.

        **Flow is the one field that does not carry forward.** Omitting it writes
        ``DEFAULT_FLOW_PERCENT`` (100%), not the valve's current value. Every other field is
        preserved, so this is a deliberate asymmetry: with no flow entities in the UI, no
        caller here can ever *mean* a particular flow, and inheriting one let the touchscreen
        dictate what Home Assistant sent. Pass ``zone1_flow``/``zone2_flow`` explicitly to
        write a specific value — the codec has always supported it.

        Consequence worth knowing: adjusting temperature from Home Assistant mid-shower now
        also restores full flow, if the wall panel had reduced it.
        """
        if self.gcs is None or self.gcs_state is None:
            raise HomeAssistantError("No Anthem valve on this account")

        state = self.gcs_state
        # Masks are per zone throughout — no global outlet numbering is involved, so no
        # model-dependent mapping can be applied wrongly here.
        masks = {
            1: state.valve1.outlet_mask if state.valve1 else 0,
            2: state.valve2.outlet_mask if state.valve2 else 0,
        }
        if zone_masks:
            masks.update(zone_masks)
        if any(masks.values()) and not paused and not self.cloud_watch.commandable:
            raise HomeAssistantError("The valve is not ready for control; waiting for connectivity and current state")

        def resolve(zone: int, temperature: float | None, flow: float | None):
            known = state.zone_temperature(zone)
            celsius = (
                unit_to_celsius(temperature, self.temperature_unit)
                if temperature is not None
                else (known if known is not None else state.zone_default_temperature(zone))
            )
            # Flow does NOT inherit from the current word — see `DEFAULT_FLOW_PERCENT`.
            # Carrying it forward meant every Home Assistant write silently adopted whatever
            # the touchscreen last set, which is below 100% in 31% of captured words and has
            # been as low as 8%.
            percent = flow if flow is not None else DEFAULT_FLOW_PERCENT
            return celsius, percent

        celsius1, flow1 = resolve(1, zone1_temperature, zone1_flow)
        valve1 = encode_word(VALVE1_PREFIX, celsius1, flow1, masks[1], paused=paused)
        if self.model.uses_valve2:
            celsius2, flow2 = resolve(2, zone2_temperature, zone2_flow)
            valve2 = encode_word(VALVE2_PREFIX, celsius2, flow2, masks[2], paused=paused)
        else:
            valve2 = UNUSED_VALVE_WORD

        # Mark before sending, with **what** was written. A close that follows our own
        # *closing* write is ours, not the valve's timer, and must not be undone — otherwise
        # stopping the shower from Home Assistant near the limit would be read as a timeout
        # and immediately restarted. An *opening* write gets no such grace: it cannot cause a
        # close, and pretending it could swallowed a real cutoff on 2026-08-14.
        #
        # `paused=True` counts as closing whatever it touches, since the water stops either
        # way and the valve reports the mask cleared.
        self._note_local_write()
        self._cutoff.note_local_write(
            {zone: (0 if paused else mask) for zone, mask in masks.items()}
        )
        try:
            await self.gcs.async_write_valves(valve1, valve2)
        except DeviceOffline as err:
            raise HomeAssistantError(
                "The Anthem valve is offline. Check that it is powered on and connected "
                "to Wi-Fi, then try again."
            ) from err
        except KohlerError as err:
            raise HomeAssistantError(f"Kohler command failed: {err}") from err

    async def async_send_valve_hex(
        self, zone1_hex: str, zone2_hex: str | None = None
    ) -> dict[str, Any]:
        """POST raw command words to ``solowritesystem``. **This can run water.**

        The escape hatch for everything the entities do not model — an outlet combination,
        flow value, or temperature the UI cannot express. It is the same endpoint every other
        control path uses; the only difference is that the caller supplies the words.

        Both words are validated with ``normalize_word`` before anything is sent. Malformed
        input is rejected locally rather than posted to a device that opens water valves, and
        the decoded meaning is logged so the journal records what was actually asked for.

        ``zone2_hex`` omitted **re-sends zone 2's current state**, so zone 2 keeps doing
        whatever it was doing. It emphatically does *not* send ``00000000``.

        That sentinel means "no valve addressed", and on a two-valve system it is measured to
        make the device **discard the entire command** — `v1=00000000 v2=11849C01` opened
        nothing, while `v1=0185C800 v2=1185C801` opened valve 2 immediately
        (`docs/gcs/api.md`). So a blank zone 2 filled with zeroes would silently throw away
        the zone 1 word the caller had just carefully built. A valve that should stay shut
        gets a well-formed word with mask ``0x00``; only a valve that does not physically
        exist gets the sentinel, which is why a single-zone model still sends it here — and
        why a single-zone model **refuses** a supplied zone 2 word (2026-09-10, Copilot's
        review of #3): with several valves on an account the form shows Zone 2 whenever any
        of them has one, and what a valve does with a word for a zone it does not have is
        not something anyone has measured. All zeroes is accepted as "no zone 2", since that
        is exactly what gets sent.

        The protocol has no partial write — every POST carries both zones — so "leave zone 2
        alone" can only be expressed by sending zone 2's own current word, which is what this
        does. Flow follows `DEFAULT_FLOW_PERCENT` like every other write.

        Returns the decoded interpretation of what was sent, so an automation or a person can
        confirm the word meant what they thought.
        """
        if self.gcs is None or self.gcs_state is None:
            raise HomeAssistantError("No Anthem valve on this account")

        word1 = _command_half(zone1_hex, "zone1_hex")

        # A typed-in sentinel is treated exactly like a blank field on a two-valve system.
        # It cannot mean anything useful there — it addresses no valve, so the device
        # discards the whole command, taking the zone 1 word with it — and "00000000 leaves
        # zone 2 alone" is the natural reading for anyone who has seen the sentinel at all.
        # Honouring it literally would satisfy nobody's intent and void the command instead.
        if zone2_hex and zone2_hex.strip("0") == "" and self.model.uses_valve2:
            _LOGGER.info(
                "send_valve_hex: zone2_hex was all zeroes, which addresses no valve; "
                "re-sending zone 2's current state instead so the command is not discarded"
            )
            zone2_hex = None

        if zone2_hex and not self.model.uses_valve2:
            if zone2_hex.strip("0") == "":
                zone2_hex = None
            else:
                raise ServiceValidationError(
                    f"{self.name} has a single zone; leave Zone 2 empty (got {zone2_hex!r})"
                )

        if zone2_hex:
            word2 = _command_half(zone2_hex, "zone2_hex")
        elif not self.model.uses_valve2:
            # The only legitimate use of the sentinel: there is genuinely no second valve.
            word2 = UNUSED_VALVE_WORD
        else:
            # Re-send zone 2 as it stands — never the sentinel, which would risk the device
            # discarding the whole command. See the docstring.
            current = self.gcs_state.valve2
            known = self.gcs_state.zone_temperature(2)
            word2 = encode_word(
                VALVE2_PREFIX,
                known if known is not None else self.gcs_state.zone_default_temperature(2),
                DEFAULT_FLOW_PERCENT,
                current.outlet_mask if current else VALVE_STOP_MASK,
                paused=current.paused if current else False,
            )

        if word1 == UNUSED_VALVE_WORD:
            # Not blocked: this is the escape hatch, the failure mode is "nothing happens"
            # rather than unexpected water, and it is a documented experiment worth being
            # able to run. But it should never be a silent surprise.
            _LOGGER.warning(
                "send_valve_hex: zone1_hex is the all-zero sentinel, which addresses no "
                "valve — the device is expected to discard this entire command, zone 2 "
                "included. To close zone 1 instead, send a word with outlet mask 00."
            )

        decoded = {
            "zone1": _describe_word(word1),
            "zone2": _describe_word(word2),
        }
        _LOGGER.info(
            "send_valve_hex: zone1=%s (%s), zone2=%s (%s)",
            word1,
            decoded["zone1"],
            word2,
            decoded["zone2"],
        )

        await self._async_write_words(word1, word2)

        return {"zone1_hex": word1, "zone2_hex": word2, "decoded": decoded}

    async def _async_write_words(self, word1: str, word2: str) -> None:
        """Send two already-validated command words in one ``solowritesystem``. **This can run
        water.**

        The write shared by `async_send_valve_hex` and the Shower switch
        (`async_start_default_shower`): the readiness check, the local-write notes, the request
        and the error mapping, in one place, so neither caller can drift from the other. It
        validates nothing and logs nothing of its own — each caller has done both in its own
        terms (the service's ``zone1_hex``/``zone2_hex``, the switch's preset 1) before this.
        """
        # Same rule as `async_apply_valve`: only the zones this word actually closes earn the
        # grace. A raw word is decoded rather than trusted — an undecodable one records
        # nothing, so a genuine cutoff is still caught.
        closing: dict[int, int] = {}
        for zone, word in ((1, word1), (2, word2)):
            if word == UNUSED_VALVE_WORD:
                continue
            try:
                parsed = decode_word(word)
            except ValveHexError:  # pragma: no cover - every caller has validated it
                continue
            # Not named `decoded`: in `async_send_valve_hex` that is the response, and reusing
            # it here returned the last zone's raw `ValveWord` instead (v0.2.7 and earlier).
            closing[zone] = 0 if parsed.paused else parsed.outlet_mask
        if any(closing.values()) and not self.cloud_watch.commandable:
            raise HomeAssistantError("The valve is not ready for control; waiting for connectivity and current state")
        self._note_local_write()
        self._cutoff.note_local_write(closing)
        try:
            await self.gcs.async_write_valves(word1, word2)
        except DeviceOffline as err:
            raise HomeAssistantError(
                "The Anthem valve is offline. Check that it is powered on and connected "
                "to Wi-Fi, then try again."
            ) from err
        except KohlerError as err:
            raise HomeAssistantError(f"Kohler command failed: {err}") from err

    async def async_custom_shower(
        self, zone1_hex: str, zone2_hex: str, *, keep_on_after_warmup: bool
    ) -> dict[str, Any]:
        """Send one complete shower command, optionally resuming it after the warm-up pause.

        The form-driven sibling of `async_send_valve_hex`: `services.py` builds the words
        from typed fields with `encode_shower`, so both are always supplied and nothing here
        is read from the valve's last report. It writes **once**. A second write during a
        warm-up hijacks it onto the written outlets (2026-09-06 live test, session 24 §2c),
        so nothing is ever held back, delayed or re-sent on its own — except the one case the
        caller opts into:

        ``keep_on_after_warmup`` — on a valve with warm-up enabled, the valve warms up and
        then **pauses** for two minutes, just as it always does; left alone, that pause
        ends the session (`anthem_plus/warmup_resume.py` has the corpus). With this
        set, a background watcher follows the GCS reports and, when that pause arrives,
        re-sends the same two words once. It does nothing if no warm-up follows the write, if
        the warm-up ends in a plain stop, if someone takes over at the wall, if any other
        command is sent from here in the meantime, or if a new custom shower replaces it.
        """
        self._cancel_custom_shower("a new custom shower was sent")
        result = await self.async_send_valve_hex(zone1_hex, zone2_hex)
        if keep_on_after_warmup:
            task = self.hass.async_create_task(
                self._async_keep_on_after_warmup(
                    result["zone1_hex"], result["zone2_hex"], self._local_write_serial
                )
            )
            task.add_done_callback(self._custom_shower_done)
            self._custom_shower_task = task
        return result

    @callback
    def _custom_shower_done(self, task: asyncio.Task) -> None:
        """Drop the finished watcher, and log anything it died of that it did not expect."""
        if self._custom_shower_task is task:
            self._custom_shower_task = None
        if task.cancelled():
            return
        if (err := task.exception()) is not None:
            _LOGGER.error("custom_shower: keep-on watcher failed: %r", err)

    @callback
    def _cancel_custom_shower(self, reason: str) -> None:
        """Drop a pending keep-on watcher, saying why."""
        task = self._custom_shower_task
        self._custom_shower_task = None
        if task is not None and not task.done():
            _LOGGER.info("custom_shower: keep-on watcher cancelled, %s", reason)
            task.cancel()

    async def _async_keep_on_after_warmup(
        self, word1: str, word2: str, serial: int
    ) -> None:
        """Re-send a custom shower once the valve's warm-up ends in its pause.

        Woken by every coordinator update and once a second regardless, so the deadlines in
        `WarmupResume` are honoured even if the valve goes quiet. Reads only the valve's own
        state — `warmUpStatus`, the pause flag and the masks — never the controller's.
        """
        poke = asyncio.Event()

        @callback
        def _on_update() -> None:
            poke.set()

        remove = self.coordinator.async_add_listener(_on_update)
        watch = WarmupResume(time.monotonic())
        try:
            while True:
                try:
                    await asyncio.wait_for(poke.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
                poke.clear()
                if self._local_write_serial != serial:
                    _LOGGER.info(
                        "custom_shower: another command was sent since; not resuming "
                        "after the warm-up"
                    )
                    return
                state = self.gcs_state
                if state is None:
                    return
                words = [state.valve1]
                if self.model.uses_valve2:
                    words.append(state.valve2)
                outcome = watch.observe(
                    time.monotonic(),
                    state.warmup_in_progress,
                    [bool(word and word.paused) for word in words],
                    [word.outlet_mask if word else 0 for word in words],
                )
                if outcome.decision is Decision.WAIT:
                    continue
                if outcome.decision is Decision.RESUME:
                    if not self.cloud_watch.operational:
                        # An automatic write that turns water on: it waits for a complete
                        # state, like the warm-up restore (owner, 2026-10-31).
                        _LOGGER.info("custom_shower: state not complete (blank record); not resuming after the warm-up")
                        return
                    _LOGGER.info(
                        "custom_shower: %s; resuming zone1=%s zone2=%s",
                        outcome.reason,
                        word1,
                        word2,
                    )
                    await self.async_send_valve_hex(word1, word2)
                else:
                    _LOGGER.info("custom_shower: %s", outcome.reason)
                return
        except HomeAssistantError as err:
            _LOGGER.warning("custom_shower: could not resume after the warm-up: %s", err)
        finally:
            remove()

    async def async_set_zone_outlet(self, zone: int, outlet: int, on: bool) -> None:
        """Open or close one outlet within a zone.

        ``outlet`` is 1-based **within that zone**, matching how the hardware and the API
        address it. Every other outlet, in both zones, is preserved.
        """
        if self.gcs_state is None:
            raise HomeAssistantError("No Anthem valve on this account")
        word = self.gcs_state.zone_word(zone)
        mask = word.outlet_mask if word else 0
        bit = 1 << (outlet - 1)
        mask = (mask | bit) if on else (mask & ~bit)
        await self.async_apply_valve(zone_masks={zone: mask})

    async def async_activate_preset(self, preset_id: int | str) -> None:
        """Start a stored GCS preset. **This runs water.**

        One call: the valve runs the preset itself, so no ``solowritesystem`` follow-up is
        needed. Verified live — the body is ``{preset, action}``.

        A preset only applies the zones it opens an outlet on; a zone left at mask ``0x00``
        keeps whatever setpoint it already had, so this cannot be used to set an idle zone's
        temperature.
        """
        if self.gcs is None:
            raise HomeAssistantError("No Anthem valve on this account")
        if not self.cloud_watch.commandable:
            raise HomeAssistantError("The valve is not ready for control")
        self._note_local_write()
        try:
            await self.gcs.async_activate_preset(preset_id, True)
        except DeviceOffline as err:
            raise HomeAssistantError(
                "The Anthem valve is offline. Check that it is powered on and connected "
                "to Wi-Fi, then try again."
            ) from err
        except KohlerError as err:
            raise HomeAssistantError(f"Kohler command failed: {err}") from err

    async def async_start_default_shower(self) -> None:
        """Run the default shower from preset 1's stored valve words. **This runs water.**

        Preset 1 is the valve's stored template — the default outlets, temperature and flow
        the setup wizard and the Konnect app keep there — never run as a preset (see
        `SHOWER_ON_PRESET_ID`). Its two words, kept from the setup read and every
        `GCS_PRESET_STS` push, become one ``solowritesystem`` through `_async_write_words`,
        at the stored flow, so a valve with flow control on keeps the user's own flow rather
        than maximum. Exactly one request; nothing follows it — no preset activation, no
        re-send, nothing written to preset 1. The water runs with no preset id, so only the
        outlets' ``maximumRunTime`` ends it.

        Words not known yet, or opening no outlet anywhere, or malformed: the existing
        not-ready error, and nothing is sent.
        """
        if self.gcs is None or self.gcs_state is None:
            raise HomeAssistantError("No Anthem valve on this account")
        preset = self.gcs_state.presets.get(SHOWER_ON_PRESET_ID)
        words = preset.valve_words if preset is not None else ()  # DEFAULT:words
        try:
            word1, word2 = preset_words_to_pair(self.model, words)
            # Judged on the command words about to be sent, so "opens something" and "what
            # goes out" cannot disagree about which zones the model has.
            opens = any(decode_word(word).outlet_mask for word in (word1, word2))
        except ValveHexError as err:
            _LOGGER.debug("Preset %s's stored words cannot start a shower: %s", SHOWER_ON_PRESET_ID, err)
            opens = False
        if not opens:
            raise HomeAssistantError("The valve is not ready for control")
        # DEBUG, like the other entity writes: `async_apply_valve` logs no line of its own, and
        # the request itself is logged at INFO by the client for every caller alike.
        _LOGGER.debug(
            "Default shower from preset %s's stored words: zone1=%s, zone2=%s",
            SHOWER_ON_PRESET_ID,
            word1,
            word2,
        )
        await self._async_write_words(word1, word2)

    async def async_stop_shower(self) -> None:
        """Stop the water: mask byte ``0x00`` on both zones, **not** the ``0x40`` pause.

        This used to pause, which read nicely as "Paused" in the status sensor. It was
        changed on 2026-08-13 because **a pause is indistinguishable from the valve's own
        run-time cutoff** — the cutoff is internally ``{preset, action:"Off"}`` and writes
        exactly the same ``0x40``. With the restart-on-cutoff option enabled, Home Assistant
        turning the shower off and the valve timing out looked identical on the wire, leaving
        only `note_local_write()`'s 30 s grace between "stopped" and "helpfully restarted".

        ✅ **The strong guarantee is back, 2026-08-18: a stop issued from here can never be
        undone by Endless Shower.** The detector requires the ``0x40`` pause flag again, and
        this method writes ``0x00``, so its stops are outside the restart-eligible set
        entirely — by shape, not by timing.

        The requirement was briefly dropped on 2026-08-17, when a real cutoff arrived as
        ``0x00`` and was ignored. Five case studies established that as **two maximum
        durations set to different values** rather than a protocol gap: only the GCS valve
        cuts with ``0x40`` and only the Anthem Plus controller with ``0x00``, the valve fires
        marginally early and the controller marginally late, so with the two durations equal
        the pause always arrives first. See `anthem_plus/runtime_cutoff.py` and
        `docs/case_studies/`.

        `note_local_write()`'s 30 s grace still applies and is now belt-and-braces rather than
        the only protection.

        Still routed through `async_apply_valve` rather than `GcsDevice.async_turn_off()`,
        which would write a flat 38.0 °C to both zones — this preserves each zone's own
        setpoint while clearing its outlets.
        """
        self.client.request_recovery()
        await self.async_apply_valve(zone_masks={1: 0, 2: 0})

    async def async_set_warmup(self, mode: str) -> bool:
        """Set the valve's warmup mode. **This does not run water now.**

        Warmup is a stored mode, not an action: an enabled mode means the valve warms up by
        itself at the start of a session. The setting persists — it survives a power cycle,
        and the valve re-announces it about 4 s after every boot.

        ``mode`` must be one of ``WARMUP_MODES_CURRENT`` — the three the current Konnect app
        offers. The two legacy delayed-start values are rejected here rather than passed
        through: the valve may still be *holding* one, and `select.py` shows it when it is,
        but nothing knows what their delay does and writing one would be guessing.

        ⚠️ **Refused while water is running.** The Konnect app checks whether any outlet on
        either valve is on and silently reverts its own control rather than calling the API;
        this mirrors that check, but says so instead of reverting. Whether the *device*
        enforces it is untested — the guard is client-side in the app, so a write during a
        shower might land, might be ignored, and there is no way to tell which from the
        response. Raising keeps us on the app's side of a question nobody has answered.
        """
        if self.gcs is None:
            raise HomeAssistantError("No Anthem valve on this account")
        if mode == WARMUP_DISABLED:
            self.set_option("warmup_restore_suppressed", True)
            self.set_option("warmup_restore_pending", None)
            self._cancel_warmup_restore("intentional Home Assistant disable")
        if mode not in WARMUP_MODES_CURRENT:
            raise HomeAssistantError(
                f"{mode!r} is not a warmup mode this integration writes. Expected one of: "
                + ", ".join(WARMUP_MODES_CURRENT)
            )
        if not self.cloud_watch.commandable:
            raise HomeAssistantError("The valve is not ready for control")
        state = self.gcs_state
        if state is not None and state.is_running:
            raise HomeAssistantError(
                "Warmup cannot be changed while the shower is running. The Konnect app "
                "blocks this too. Turn the water off and try again."
            )
        # Unknown outlets read as "not running", so the check above would pass while water
        # may be flowing. Seen only over a blank cloud record after a long gap
        # (`note_blank_record`); the valve's next message makes them known. Owner, 2026-10-31.
        if state is not None and any(state.zone_word(zone) is None for zone in self.model.zones):
            raise HomeAssistantError(
                "The valve has not reported which outlets are open yet, so warmup cannot be "
                "changed safely. Try again once the valve has reported, for example after "
                "the next shower."
            )
        # Recorded before the call, not after: the valve's echo can arrive while the POST
        # is still in flight, and a disable we caused must be recognisable by then.
        self._warmup_self_write_at = time.monotonic()
        self._warmup_self_write_mode = mode
        try:
            await self.gcs.async_set_warmup(mode)
        except DeviceOffline as err:
            raise HomeAssistantError(
                "The Anthem valve is offline. Check that it is powered on and connected "
                "to Wi-Fi, then try again."
            ) from err
        except KohlerError as err:
            raise HomeAssistantError(f"Kohler command failed: {err}") from err

        # Read the field back rather than trusting the write. A 200 here means the *cloud*
        # accepted the command; the valve can still ignore it, and does when warmup is
        # disabled on the fixture itself. `warmUpState.warmUp` is the device's own answer.
        #
        # ⚠️ **The first read is too early and will disagree.** Measured live 2026-08-20:
        # `gcs-state` still returned the OLD mode immediately after a successful POST and
        # only caught up by t+3 s, while the valve's own `GCS_WARM_STS` echo landed at
        # +3.42 s. So a single immediate read-back reports a false mismatch on every write.
        # Hence the retries: disagreement only means something after the device has had a
        # few seconds to answer.
        confirmed = None
        for delay in WARMUP_READBACK_DELAYS:
            if delay:
                await asyncio.sleep(delay)
            if not self.cloud_watch.commandable:
                return False
            confirmed = await self.async_read_warmup_mode()
            if confirmed == mode:
                if mode != WARMUP_DISABLED:
                    self.set_option("warmup_restore_suppressed", False)
                self._remember_warmup_mode(mode)
                _LOGGER.info("Warmup mode set to %s and confirmed by the valve", mode)
                return True
        if confirmed is None:
            _LOGGER.info(
                "Warmup mode %s sent to the Anthem valve; the read-back did not answer, so "
                "the stored mode is whatever the valve reports next over MQTT",
                mode,
            )
        else:
            # Past the settle window, so this is a real disagreement rather than lag. The
            # known cause is warmup being disabled on the fixture itself, where the cloud
            # accepts the command and the valve ignores it.
            _LOGGER.warning(
                "Warmup mode was set to %s but the valve still reports %s after %.0f s. The "
                "cloud accepted the command and the valve did not apply it — the usual cause "
                "is warmup being disabled on the fixture. Nothing has been retried.",
                mode,
                confirmed,
                sum(WARMUP_READBACK_DELAYS),
            )
        return False

    async def async_read_warmup_mode(self) -> str | None:
        """Read the warmup mode from the REST API and apply it, returning what it said.

        The source is `gcs-state`'s `warmUpState.warmUp` — the same field the Konnect app
        reads, and the same read that seeds this at setup and on every MQTT reconnect. It
        carries the mode axis; `warmUpState.state` beside it carries whether a warm-up is
        running, and `apply_rest_state` takes both.

        ⚠️ **REST reads here are partly cached** — `amplifierSettings.monoVolume` famously
        did not follow a live change (`docs/architecture.md`). So this is authoritative about
        what Kohler's cloud believes, which is not always what the valve did a second ago.
        The device's own push, `GCS_WARM_STS`, remains the final word and arrives by itself.

        Returns `None` if the read failed or carried no warmup field — never a guess, since
        "Off" and "we could not tell" are different answers and only one of them is safe to
        show on a control.
        """
        if self.gcs_device is None or self.gcs_state is None:
            return None
        generation = self.cloud_watch._generation
        try:
            payload = await self.client.async_get_gcs_state(self.gcs_device.device_id)
        except KohlerError as err:
            if isinstance(err, DeviceOffline) and generation == self.cloud_watch._generation:
                self.cloud_watch.note_offline()
            _LOGGER.debug("Could not read warmup mode: %s", err)
            return None
        if generation != self.cloud_watch._generation:
            return self.gcs_state.warmup_mode if self.cloud_watch.warmup_ready else None
        if self.cloud_watch is not None:
            # CLOUD CONNECTION WATCH — the fourth free read. A warmup write reads this back
            # up to three times; each one carries `connectionState` and would otherwise
            # discard it.
            self.cloud_watch.note_rest_payload(payload, "warmup read-back")
        if self.cloud_watch.cloud_connected is not True or self.cloud_watch._stale:
            return None
        warm = ((payload or {}).get("state") or {}).get("warmUpState") or {}
        mode = warm.get("warmUp")
        if not isinstance(mode, str) or not mode:
            return None
        # A read-back answers only this setting. Never overwrite newer outlet/session
        # state with the cloud's cached copy as a side effect of confirming a dropdown.
        self.gcs_state.warmup_mode = mode
        self.cloud_watch.warmup_ready = True
        # Same notification path as an MQTT update, so the dropdown lands on the confirmed
        # value and drops its optimistic guess exactly as it would on a device push.
        self._push()
        return self.gcs_state.warmup_mode

    @property
    def warmup_auto_restore(self) -> bool:
        """Whether to put the warmup mode back after something else disables it.

        Read live from the entry options, like `restart_on_runtime_cutoff`, so the switch
        takes effect immediately. Off unless explicitly enabled.
        """
        return bool(self.option(CONF_WARMUP_AUTO_RESTORE, False))

    @property
    def last_warmup_mode(self) -> str | None:
        """The last *enabled* warmup mode seen on the valve, or None if we have never seen one.

        Persisted in the entry options so a restore after a Home Assistant restart reinstates
        the mode the fixture actually had. `None` is a real answer and is treated as one: with
        no prior, auto-restore does nothing rather than picking a default, because "all
        outlets" and "selected outlets" are different fixtures' worth of water.
        """
        stored = self.option(CONF_LAST_WARMUP_MODE)
        return stored if stored in WARMUP_MODES_CURRENT else None

    def _message_window(self, since: float, until: float | None = None) -> list[dict]:
        """Messages between two monotonic instants, oldest first, without the clock field."""
        # This valve's own messages and every controller's — never another valve's.
        # The controller ones matter: `SYSTEM_STS: SYSTEM_READY` is the most
        # distinctive marker seen around a disable, and it is a controller message.
        others = {v.device_id for v in self.coordinator.valves if v is not self}
        return [
            {k: v for k, v in item.items() if k not in ("at", "device")}
            for item in self.coordinator._recent_messages
            if item["at"] >= since
            and (until is None or item["at"] <= until)
            and item.get("device") not in others
        ]

    @callback
    def _warmup_journal(self, event: str, **fields: Any) -> None:
        """A warm-up-trail record. Mirrors `_journal`."""
        journals = self.coordinator.journals
        if journals is None or self.coordinator._closing:
            return
        journals.note("warmup", event, **self._tagged(fields))

    async def _async_journal_warmup_context(self, at: float) -> None:
        """Record what arrived *after* a disable.

        Separate from the disable record because the most distinctive marker seen so far —
        `SYSTEM_STS: SYSTEM_READY` — landed 7 to 9 s afterwards in the two clearest of the
        four known cases. A record written at the moment of the disable cannot contain it.
        """
        await asyncio.sleep(WARMUP_CONTEXT_AFTER_SECONDS)
        state = self.gcs_state
        self._warmup_journal(
            "context",
            after_window=self._message_window(at),
            window_seconds=WARMUP_CONTEXT_AFTER_SECONDS,
            mode_now=None if state is None else state.warmup_mode,
        )

    @callback
    def _remember_warmup_mode(self, mode: str) -> None:
        """Record an enabled mode as what auto-restore should reinstate.

        Called from three directions, because any one of them alone leaves a gap:

        * **The valve announcing a mode over MQTT.** Alone, it forgets a mode chosen while
          the stream was down.
        * **A write of ours confirming.** Alone, it forgets a mode set from the Konnect app
          or the touchscreen — and those are most of them.
        * **The REST seed at setup** (``_async_seed_state``). Alone, neither of the other two
          knows about a mode that was simply already in force when the integration started.
          Added 2026-08-21: its absence cost a seven-hour unrestored disable on 08-20, since
          a mode read but never announced left auto-restore with no target.

        Seeing an enabled mode also ends any fight in progress: the counter that stops an
        endless restore loop is reset here, because the mode staying enabled is exactly the
        outcome that counter exists to wait for.
        """
        if not mode or mode == WARMUP_DISABLED:
            return
        if self.option("warmup_restore_pending"):
            self.set_option("warmup_restore_pending", None)
        self._warmup_restores = 0
        self._warmup_restored_at = None
        if mode != self.option(CONF_LAST_WARMUP_MODE):
            self.set_option(CONF_LAST_WARMUP_MODE, mode)

    def _warmup_write_status(self, after: str | None) -> tuple[float | None, bool]:
        """How long ago we last wrote a warmup mode, and whether ``after`` was that write.

        The pair every warmup observation needs, whichever channel it arrived on:
        ``write_age`` feeds ``should_restore_warmup``'s self-write grace, and ``ours`` is
        the journal's answer to "did we do this?" — true only when the observed mode matches
        the mode we wrote and the write is recent enough to be the cause.
        """
        write_age = (
            None
            if self._warmup_self_write_at is None
            else time.monotonic() - self._warmup_self_write_at
        )
        ours = (
            self._warmup_self_write_mode == after
            and write_age is not None
            and write_age <= WARMUP_SELF_WRITE_GRACE_SECONDS
        )
        return write_age, ours

    def _schedule_warmup_restore(self, taken_away: str | None) -> None:
        """Spawn one restore task, or record why not.

        Shared by both callers — the MQTT announcement path and the reseed discovery path —
        because two restores in flight would race `async_set_warmup` against itself over a
        single field, and the journal should say a second trigger arrived rather than let
        the tasks interleave silently.
        """
        if not self.warmup_auto_restore or self.option("warmup_restore_suppressed", False):
            return
        target = restore_target(taken_away, self.last_warmup_mode)
        if target and self.option("warmup_restore_pending") != target:
            self.set_option("warmup_restore_pending", target)
        if not self.cloud_watch.operational or not self.cloud_watch.warmup_ready or self.gcs_state.is_running:
            self._warmup_journal("restore_deferred_offline", target=target, reason="offline or not freshly idle")
            self.coordinator.connectivity_event("warmup_restore_deferred", device_id=self.device_id, target=target)
            return
        if self._warmup_restore_task is not None and not self._warmup_restore_task.done():
            self._warmup_journal("restore_skipped", reason="a restore is already pending")
            return
        self._warmup_restore_task = self.entry.async_create_background_task(
            self.hass,
            self._async_restore_warmup(taken_away),
            name=f"{DOMAIN} deferred warmup restore",
        )

    @callback
    def _cancel_warmup_restore(self, reason: str) -> None:
        """Drop a pending restore, saying why.

        The entry owns the background task, so its delay does not hold up HA startup.
        Cancel it explicitly on connectivity loss or changed intent as well as unload;
        a delayed restore must not act on state from before that event.

        Logged, never journalled: teardown is not an event the warmup journal is answering
        a question about, and `Journals.note()` after `close()` would reopen the file.
        """
        task = self._warmup_restore_task
        self._warmup_restore_task = None
        if task is not None and not task.done():
            _LOGGER.info("warmup auto-restore cancelled, %s", reason)
            # A command's own failure callback can invalidate connectivity synchronously.
            # Let that command unwind normally so it can account for a rejected write.
            if task is not asyncio.current_task():
                task.cancel()

    @callback
    def _handle_warmup_mode_change(
        self, before: str | None, after: str | None, *, announced: bool = False, source: str = "mqtt"
    ) -> None:
        """React to the valve announcing a new warmup mode.

        Two jobs: remember any enabled mode as the restore target, and notice a transition
        *into* disabled that this integration did not cause.

        ``announced`` says this envelope was a `GCS_WARM_STS` — the valve volunteering its
        mode — as opposed to any of the other messages that reach this method unchanged.
        It only matters when the mode did **not** move; a change can come from nowhere else,
        since `_apply_warmup` is the only envelope handler that writes `warmup_mode`.
        """
        record = journal_event(before, after, announced=announced)
        if record is None:
            return

        # Computed before the branch because **an announcement needs `ours` just as much as a
        # transition does** — see the note on the `announced` record below.
        write_age, ours = self._warmup_write_status(after)

        if record == "announced":
            # The valve restating a mode it is already in.
            #
            # ⚠️ **Most of these are our own dropdown writes, and the journal has to say so.**
            # Measured live 2026-08-21: `async_set_warmup` reads the mode back over REST at
            # `WARMUP_READBACK_DELAYS = (0.0, 2.0, 4.0)`, and the first of those is immediate,
            # so `apply_rest_state` has already moved `warmup_mode` by the time the valve's
            # own echo lands ~3.4 s later. `before == after`, and what would have been a
            # `mode` record with `ours: true` arrives here instead. Two dropdown changes that
            # evening produced exactly this, at +0.81 s and +0.33 s after their readbacks.
            #
            # Without `ours` the whole class is indistinguishable from the valve volunteering
            # its state — which is the one distinction §3e's open question turns on.
            #
            # Deliberately does not fall through to the disable path: a repeat of
            # `warmUpDisabled` is not a fresh disable, and `should_restore_warmup` would
            # refuse it anyway — but relying on that implicitly is how a restore loop starts.
            self._warmup_journal("announced", mode=after, ours=ours, source="mqtt")
            return

        # Every announcement is journalled, not only the disables. Establishing what a normal
        # week looks like is half of recognising the abnormal event.
        #
        # ⚠️ **That sentence was false from the day it was written until 2026-08-21.** Only
        # *changes* reached this line; a repeat returned above, and the mode a file opened on
        # was never recorded at all. Both are covered now — the `announced` record above and
        # the `baseline` record in `async_setup` — so it is true as stated. Check all three
        # before trusting it again.
        self._warmup_journal(
            "mode", before=before, after=after, ours=ours, source=source
        )

        if after != WARMUP_DISABLED:
            self._remember_warmup_mode(after)
            return

        restoring = should_restore_warmup(
            before,
            after,
            enabled=self.warmup_auto_restore,
            self_write_mode=self._warmup_self_write_mode,
            self_write_age=write_age,
            grace_seconds=WARMUP_SELF_WRITE_GRACE_SECONDS,
        )
        now = time.monotonic()
        state = self.gcs_state
        self._warmup_journal(
            "disabled",
            before=before,
            ours=ours,
            restoring=restoring,
            auto_restore=self.warmup_auto_restore,
            restores_to=restore_target(before, self.last_warmup_mode),
            water_running=None if state is None else state.is_running,
            before_window=self._message_window(now - WARMUP_CONTEXT_BEFORE_SECONDS, now),
            window_seconds=WARMUP_CONTEXT_BEFORE_SECONDS,
        )
        # The after-window is worth having whether or not we restore — an unrestored disable
        # is the cleaner observation of the two, since nothing of ours is in the way.
        self.hass.async_create_task(self._async_journal_warmup_context(now))

        if not restoring:
            return
        self._schedule_warmup_restore(before)

    async def _async_restore_warmup(self, taken_away: str | None = None) -> None:
        """Wait out the delay, re-check, and put the mode back.

        Re-checks rather than cancels: during the wait the mode may have been re-enabled by
        hand, the switch turned off, or the shower started. Every one of those means do
        nothing, and asking at the end is simpler than keeping a cancellation path correct
        for each.

        ``taken_away`` is the mode the disable moved *away* from, and it is the restore
        target. ``should_restore_warmup`` refuses unless ``before`` is a known enabled mode,
        so whenever a restore is scheduled that value is present and is the most current
        answer available — more current than ``last_warmup_mode``, which is a persisted
        memory that can be older or, before 2026-08-21, absent entirely.

        ⚠️ **It used to restore to ``last_warmup_mode`` alone, and that had a seven-hour
        failure on 2026-08-20.** The valve was disabled out of
        ``warmUpAllOutletsWithNoStartDelay``; the decision function said restore; the journal
        recorded ``"before": "warmUpAllOutletsWithNoStartDelay"`` and ``"restores_to": null``
        in the same entry — because no enabled mode had been *announced* during that
        integration session, only read over REST at setup. The mode being taken away was in
        hand the whole time and was thrown away. Seeding from REST (see
        ``_async_seed_state``) closes the same gap from the other side.
        """
        target = restore_target(taken_away, self.last_warmup_mode)
        if target is None:
            # Now unreachable for a genuine disable — kept because it is cheap, and because
            # a future caller that passes nothing should say so rather than write a default.
            _LOGGER.warning(WARMUP_AUTO_RESTORE_NO_TARGET)
            self._warmup_journal(
                "restore_skipped", reason="no enabled mode has ever been seen"
            )
            return

        if (
            self._warmup_restores >= WARMUP_AUTO_RESTORE_MAX_CONSECUTIVE
            and self._warmup_restored_at is not None
            and time.monotonic() - self._warmup_restored_at
            < WARMUP_AUTO_RESTORE_SETTLED_SECONDS
        ):
            self._warmup_journal(
                "restore_skipped",
                reason="gave up after %d restores that did not stick"
                % WARMUP_AUTO_RESTORE_MAX_CONSECUTIVE,
            )
            return

        self._warmup_journal(
            "restore_scheduled",
            target=target,
            delay_seconds=WARMUP_AUTO_RESTORE_DELAY_SECONDS,
        )
        await asyncio.sleep(WARMUP_AUTO_RESTORE_DELAY_SECONDS)

        if not self.warmup_auto_restore:
            self._warmup_journal("restore_skipped", reason="switched off during the wait")
            return
        if not self.cloud_watch.operational or not self.cloud_watch.warmup_ready or self.gcs_state.is_running or self.option("warmup_restore_suppressed", False):
            self._warmup_journal("restore_deferred_offline", target=target)
            return
        state = self.gcs_state
        if state is None or state.warmup_mode != WARMUP_DISABLED:
            # Someone got there first. Nothing to do, and saying so beats a silent return
            # when the owner is watching the log to see whether this feature works.
            _LOGGER.info(
                "Warmup was re-enabled before auto-restore ran; leaving it alone"
            )
            self._warmup_journal(
                "restore_skipped",
                reason="re-enabled during the wait",
                mode_now=None if state is None else state.warmup_mode,
            )
            return

        self._warmup_restores += 1
        self._warmup_restored_at = time.monotonic()
        if self._warmup_restores > WARMUP_AUTO_RESTORE_MAX_CONSECUTIVE:
            _LOGGER.warning(
                WARMUP_AUTO_RESTORE_GIVING_UP, WARMUP_AUTO_RESTORE_MAX_CONSECUTIVE
            )
            self._warmup_journal(
                "restore_gave_up", attempts=WARMUP_AUTO_RESTORE_MAX_CONSECUTIVE
            )
            return

        _LOGGER.warning(
            "Warmup was disabled by something other than Home Assistant. Setting it back "
            "to %s (attempt %d).",
            target,
            self._warmup_restores,
        )
        self._warmup_journal("restore", target=target, attempt=self._warmup_restores)
        self.coordinator.connectivity_event("warmup_restore_resumed", device_id=self.device_id, target=target)
        try:
            confirmed = await self.async_set_warmup(target)
        except HomeAssistantError as err:
            # Not retried. The known refusal is water running, and a shower is exactly when
            # nobody wants this fighting the valve; the next disable will schedule another.
            _LOGGER.warning("Warmup auto-restore could not write: %s", err)
            self._warmup_journal("restore_failed", target=target, error=error_label(err.__cause__ or err))
            if isinstance(err.__cause__, DeviceOffline):
                self._warmup_restores = max(0, self._warmup_restores - 1)
            return
        self._warmup_journal(
            "restore_done" if confirmed else "restore_unconfirmed",
            target=target,
            attempt=self._warmup_restores,
            mode_now=None if self.gcs_state is None else self.gcs_state.warmup_mode,
        )


class KohlerAnthemPlusCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Owns the connection and the per-device state objects."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        # `config_entry` must be passed on modern Home Assistant: without it
        # `async_config_entry_first_refresh()` refuses to run. Older releases do not accept
        # the keyword at all, so fall back rather than hard-failing on them.
        # `update_interval=SCAN_INTERVAL` disables interval polling entirely. State is
        # push-only: MQTT carries every change, and the REST reads happen on two *events* —
        # setup, and every MQTT (re)connect — rather than on a clock.
        #
        # ⚠️ **That was one event short of the truth until 2026-08-21.**
        # `async_config_entry_first_refresh()` runs immediately after `async_setup()` and the
        # base class turns it into a third read of everything. `_async_update_data` now
        # short-circuits that one, so the sentence above is enforced rather than merely
        # intended — see the comment there before removing it.
        #
        # `_async_update_data()` still exists and still works; with no interval it runs only
        # when something asks, which is what `homeassistant.update_entity` does. That is the
        # manual refresh, and there is no automatic one.
        try:
            super().__init__(
                hass,
                _LOGGER,
                name=DOMAIN,
                update_interval=SCAN_INTERVAL,
                config_entry=entry,
            )
        except TypeError:
            super().__init__(
                hass,
                _LOGGER,
                name=DOMAIN,
                update_interval=SCAN_INTERVAL,
            )
        # Kept under our own name rather than relying on the base class's `config_entry`,
        # whose presence varies by release.
        self.entry = entry
        # The entry as it looked when this coordinator was built, frozen. Home Assistant
        # mutates the `ConfigEntry` object in place, so `self.entry` is a live view and
        # cannot serve as a "before" — comparing it against the entry compares an object
        # with itself. `_async_update_listener` compares against this instead.
        self.reload_signature = entry_reload_signature(entry)
        # The stored split wins over the SKU: an install that matches no catalogue model
        # still reloads correctly, and a SKU label can never silently change topology.
        stored = entry.data.get(CONF_ZONE_OUTLETS)
        if isinstance(stored, (list, tuple)) and len(stored) == 2:
            self.model = model_for_topology(int(stored[0]), int(stored[1]))
        else:
            self.model = get_valve_model(entry.data[CONF_VALVE_MODEL])
        self.temperature_unit: str = entry.data.get(CONF_TEMPERATURE_UNIT, "Fahrenheit")

        session = async_get_clientsession(hass)
        self.auth = KohlerAuth(session, entry.data.get(CONF_REFRESH_TOKEN))
        self.client = KohlerClient(session, self.auth, entry.data.get(CONF_TENANT_ID))

        # Every Anthem valve on the account, in the order the cloud lists them, plus the
        # same objects keyed by device id for envelope routing. Empty on a controller-only
        # account. See `Valve` for what each one carries — everything that used to be a
        # singular `gcs_*` field here, and everything that acted on it.
        self.valves: list[Valve] = []
        self._valves_by_id: dict[str, Valve] = {}
        # Endless Shower's zone clocks across a restart. See `zone_clock_store`.
        self._clock_store = zone_clock_store(hass, entry.entry_id)
        # Every Anthem Plus controller on the account, in the order the cloud lists them,
        # plus the same objects keyed by device id for envelope routing. Empty on a
        # valve-only account. See `Controller` for what each one carries.
        self.controllers: list[Controller] = []
        self._controllers_by_id: dict[str, Controller] = {}
        self.stream: AnthemMqttStream | None = None
        # REPORT LOG: the user's capture behind the "Report Log" switch — one file per
        # switch-on, appended across restarts, carrying raw MQTT and both decision trails.
        # See `anthem_plus/report_log.py`.
        self.report_log: ReportLog | None = None
        # Everything that takes each raw MQTT message (`write`), handed to the stream at
        # construction; and everything that takes each trail record (`note`), reached
        # through `Valve._journal` / `_warmup_journal`. Both hold the Report Log; the
        # author's development capture adds itself to both on one machine. Built in
        # `async_setup`, once `hass.config.path` is usable.
        self.raw_sinks: list[Any] = []
        self.journals: Journals | None = None
        # One-shot: `async_setup` seeds, then `async_config_entry_first_refresh()` runs
        # milliseconds later and would seed the identical state all over again. See
        # `_async_update_data`.
        self._seeded_during_setup = False
        # Rolling record of recent messages, so a warmup disable can be journalled
        # with what surrounded it. Bounded by count and trimmed by age on read.
        self._recent_messages: deque = deque(maxlen=WARMUP_CONTEXT_MAX_MESSAGES)
        self._connectivity_events: deque = deque(maxlen=128)
        # Commands sent before the journals exist are held until `async_setup` can write them,
        # like the connectivity events above.
        self._command_events: deque = deque(maxlen=64)
        self._closing = False
        # When our MQTT stream went down, while it is down, and how long it has been down in
        # total over earlier outages. See `stream_down_total`.
        self._stream_lost_at: float | None = None
        self._stream_down_total = 0.0
        # Set just before the journal sinks are closed on unload. `_closing` comes earlier
        # and must not stop a command's result: see `command_event`.
        self._journals_closed = False
        self._reauth_requested = False
        self._reseed_task: asyncio.Task | None = None
        # The opt-in "Water usage" switches. Built at the end of `async_setup`, once the
        # devices are known. See `water_usage.py`.
        self.water_usage: WaterUsage | None = None
        self.client.on_connectivity = self._client_connectivity
        self.client.on_command = self.command_event

    # ------------------------------------------------------------------ #
    # Setup / teardown
    # ------------------------------------------------------------------ #
    def command_event(self, event: str, **fields: Any) -> None:
        """Every command sent to Kohler, and its outcome, into the `commands` journal.

        **Not gated on `_closing`**, unlike `connectivity_event`. Unload sets `_closing` first
        and only closes the journals after the stream has stopped, and a command can be in
        flight across that gap — a switch pressed as the entry reloads. Dropping its
        `command_result` there would leave a `command_sent` with no outcome, which is the
        exact ambiguity this journal exists to remove. Once the sinks are closed, records
        are dropped: a closed sink would otherwise ask to be reopened.
        """
        if self.journals is None:
            if not self._closing:
                self._command_events.append((event, fields))
            return
        if self._journals_closed:
            return
        self.journals.note("commands", event, **fields)

    def connectivity_event(self, event: str, **fields: Any) -> None:
        """One diagnostic trail, split only by the installed journal sinks."""
        if self._closing:
            return
        if self.journals is None:
            self._connectivity_events.append((event, fields))
        else:
            self.journals.note("connectivity", event, **fields)
        if event.startswith("mqtt_"):
            self.async_refresh_entities()

    def connectivity_baseline(self, emit: Any = None) -> None:
        """Make an episode opened halfway through an outage understandable."""
        emit = emit or self.connectivity_event
        emit("baseline", mqtt_connected=bool(self.stream and self.stream.connected))
        for device in [*self.valves, *self.controllers]:
            watch = device.cloud_watch
            emit("device_baseline", device_id=device.device_id,
                                    reachable=watch.connected, **watch.attributes)
            if isinstance(device, Controller):
                emit("link_baseline", device_id=device.device_id, links=dict(watch.links), stale=watch.links_stale, last_error=watch.link_error)

    def _client_connectivity(self, event: str, **fields: Any) -> None:
        self.connectivity_event(event, **fields)
        if self._closing:
            return
        devices = [*self.valves, *self.controllers]
        if event == "cloud_failed":
            # Says only what is true from here. Which mechanism retries depends on when
            # this fires: during setup Home Assistant discards this coordinator and retries
            # `async_setup_entry`, so the recovery gate below never runs; in normal operation
            # the gate is what retries. Claiming a specific one misled a session on
            # 2026-09-17 into reading a routine startup retry as a stuck integration.
            _LOGGER.warning("Kohler cloud is not responding; it will be retried automatically")
            for device in devices:
                device.cloud_watch.transport_lost("cloud service unavailable")
        elif event == "cloud_recovered":
            # WARNING, matching the onset above. `logger.default: warning` is the norm, and
            # at INFO this never appeared — the log showed the problem and never the
            # resolution, which is exactly what made the startup retries look unresolved.
            # It can only fire after that warning, so it adds nothing to a healthy log.
            _LOGGER.warning("Kohler cloud is responding again")
            for device in devices:
                if device.cloud_watch.needs_reseed:
                    device.cloud_watch._request_check("cloud service returned", force=True)
        elif event == "device_offline":
            for device in devices:
                if device.device_id == fields.get("device_id"):
                    device.cloud_watch.note_offline()
        elif event == "auth_required":
            for device in devices:
                device.cloud_watch.auth_required()
            self._handle_auth_error(AuthError("Kohler reauthentication required"))

    @callback
    def _handle_disconnected(self) -> None:
        if self._closing:
            return
        self.connectivity_event("mqtt_disconnected")
        if self._stream_lost_at is None:
            self._stream_lost_at = time.monotonic()
        for device in [*self.valves, *self.controllers]:
            device.cloud_watch.transport_lost("MQTT disconnected")
        self.async_refresh_entities()

    def remember_controller_ports(self, controller: Controller) -> None:
        if 2 not in controller.cloud_watch.links:
            return
        known = dict(self.entry.data.get("controller_ports") or {})
        if known.get(controller.device_id) != [1, 2]:
            known[controller.device_id] = [1, 2]
            self.hass.config_entries.async_update_entry(self.entry, data={**self.entry.data, "controller_ports": known})

    def stream_down_total(self) -> float:
        """Seconds our MQTT stream has been down since setup, the current outage included.

        Monotonic. The difference between two readings is how long the stream was down in
        between: what `Valve._blank_record_kept_zones` bounds.
        """
        total = self._stream_down_total
        if self._stream_lost_at is not None:
            total += time.monotonic() - self._stream_lost_at
        return total

    def reachability_sensor_enabled(self, device: Valve | Controller) -> bool:
        """Whether the device's reachability sensor is enabled. Asked by its 3-hour quiet check.

        Disabling "Valve Reachable Online" or "System Controller Reachable" turns off that
        device's quiet check, and nothing else. Read from the registry each time the check is
        due, so no reload is needed. Exact unique ids, as in the sensor platform's
        `_async_remove_retired_reachability_row`: the valve's text sensor, the controller's binary
        sensor. No row yet (a fresh install before the platform ran) counts as enabled.
        """
        if isinstance(device, Valve):
            platform, unique_id = "sensor", valve_reachability_unique_id(device.device_id)
        else:
            platform, unique_id = "binary_sensor", cloud_connection_unique_id(device.device_id)
        registry = er.async_get(self.hass)
        entity_id = registry.async_get_entity_id(platform, DOMAIN, unique_id)
        row = registry.async_get(entity_id) if entity_id else None
        return row is None or row.disabled_by is None

    def record_kind(self, device: Valve | Controller, payload: Any) -> str | None:
        """What a cloud state record holds: "complete", "blank", "partial", or None.

        None when there is no `state` object to judge at all. "blank" is a valve record with
        every operating field null (`Valve._record_is_blank`); anything short of complete
        that is not blank is "partial". Shared by the reconcile and the reachability text.
        """
        state = payload.get("state") if isinstance(payload, dict) else None
        if not isinstance(state, dict):
            return None
        if isinstance(device, Valve):
            complete = True
            for zone in device.model.zones:
                word = state.get(f"valve{zone}")
                if not isinstance(word, dict):
                    complete = False
                    break
                try:
                    complete &= all(
                        str(word.get(key)) in ("0", "1")
                        for key in ("pauseFlag", *[f"out{i}" for i in range(1, device.model.outlets_in_zone(zone) + 1)])
                    )
                    complete &= 0 <= float(word["temperatureSetpoint"]) <= 100
                    complete &= 0 <= float(word["flowSetpoint"]) <= 50
                except (KeyError, TypeError, ValueError):
                    complete = False
            if not complete and device._record_is_blank(payload):
                return "blank"
        else:
            shower = state.get("shower")
            zones = {zone_number(item): item for item in shower if isinstance(item, dict)} if isinstance(shower, list) else {}
            complete = all(
                zone in zones and str(zones[zone].get("status")).upper() in ("ON", "OFF")
                and isinstance(zones[zone].get("outlets"), list)
                for zone in device.model.zones
            )
        return "complete" if complete else "partial"

    async def async_reconcile_device(self, device: Valve | Controller, payload: Any, generation: int) -> None:
        """Adopt a complete current snapshot; never replay a pre-outage session."""
        watch = device.cloud_watch
        state = payload.get("state") if isinstance(payload, dict) else None
        if not isinstance(state, dict) or watch.cloud_connected is not True:
            return
        kind = self.record_kind(device, payload)
        if kind != "complete":
            if kind == "blank":
                device.note_blank_record(payload)
            else:
                # Partly filled is not blank: refused, as before 2026-10-31.
                watch.blank_record = False
            watch.journal("reconcile_incomplete", reason="blank record" if kind == "blank" else "missing operating state")
            return
        if generation != watch._generation or self._closing:
            return
        watch.journal("reconcile_started")
        # Stage reads before applying anything. A push/disconnect during any await wins
        # over this entire REST snapshot, including its favourite and warmup state.
        if isinstance(device, Valve):
            presets = await self.client.async_get_gcs_presets(device.device_id)
            settings = await self.client.async_get_gcs_settings(device.device_id)
            if not has_preset_list(presets):
                watch.journal("reconcile_incomplete", reason="missing preset list")
                return
        else:
            try:
                favorites = await self.client.async_get_hub_favorites(device.device_id)
            except KohlerError as err:
                if err.status != 404:
                    raise
                favorites = {"favorites": []}
            if not isinstance(favorites, dict) or not isinstance(favorites.get("favorites"), list):
                watch.journal("reconcile_incomplete", reason="missing favorite list")
                return
        if generation != watch._generation or self._closing or watch.cloud_connected is not True or watch._stale:
            watch.journal("reconcile_superseded")
            return
        if isinstance(device, Valve):
            before = device.gcs_state.warmup_mode
            watch.favorite_ready = "presetOrExperienceId" in state
            device.gcs_state.active_preset_id = None
            device.gcs_state.apply_rest_state(payload)
            device.gcs_state.apply_preset_list(presets)
            limits = outlet_limits_from_settings(settings)
            device.gcs_state.outlet_limits.clear()
            device.gcs_state.outlet_limits.update(limits)
            device._learn_run_times(device.gcs_state)
            warm = state.get("warmUpState")
            watch.warmup_ready = isinstance(warm, dict) and bool(warm.get("warmUp"))
            if watch.warmup_ready:
                device._handle_warmup_mode_change(before, device.gcs_state.warmup_mode, source="rest")
                if device.gcs_state.warmup_mode != WARMUP_DISABLED:
                    device._remember_warmup_mode(device.gcs_state.warmup_mode)
            else:
                device.gcs_state.warmup_mode = None
                device._schedule_warmup_reread()
        else:
            # Absent accessory fields stay unknown rather than inheriting pre-gap values.
            device.state.music_on = device.state.steam_on = None
            device.state.reset_lights()
            device.state.shower_warmup = None
            device.state.apply_rest_state(payload)
            device.favorites = favorites["favorites"]
            device.state.active_favorite_id = device.state.active_favorite_name = None
            watch.favorite_ready = all(
                isinstance(item, dict) and str(item.get("state", item.get("status", ""))).upper() in ("ON", "OFF")
                for item in device.favorites
            )
            if watch.favorite_ready:
                for item in device.favorites:
                    if str(item.get("state", item.get("status", ""))).upper() == "ON":
                        device.state.active_favorite_id = str(item.get("id"))
                        device.state.active_favorite_name = item.get("title") or item.get("name")
                        break
        watch.state_ready = True
        watch.needs_reseed = False
        watch.blank_record = False
        watch.journal("reconcile_done")
        if isinstance(device, Valve):
            mark, now = self.stream_down_total(), time.time()
            watch.zone_basis = {zone: (now, mark, False) for zone in device.model.zones}
            device._blank_warned = False
            # The first look at a clock saved before a restart, when the valve has said
            # nothing since. On 2026-10-06 its next message was the cut itself, 47 minutes
            # later — too late to time the zone from.
            device.resume_clocks_from_rest()
            device.resume_pending_warmup()

    async def async_setup(self) -> None:
        """Discover devices, seed state from REST, then start the MQTT stream."""
        try:
            customer = await self.client.async_get_customer()
        except AuthUnavailable as err:
            # Kohler unreachable, not a bad credential — retry setup, do not ask the user
            # to sign in again.
            raise ConfigEntryNotReady(f"Cannot reach Kohler: {err}") from err
        except AuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except KohlerError as err:
            raise ConfigEntryNotReady(f"Cannot reach Kohler: {err}") from err

        self.temperature_unit = customer.temperature_unit or self.temperature_unit
        valves = customer.gcs_devices
        controllers = customer.hub_devices
        if not valves and not controllers:
            raise ConfigEntryNotReady("No Anthem devices on this account")

        # Every valve, not the first one. Each carries its own state, cutoff detector,
        # warm-up restore, cloud watch and settings — see `Valve`. The settings move
        # first, so the first valve's `Valve.__init__` finds its learned run times where
        # they now live rather than where the single-valve versions left them.
        if valves:
            self._migrate_valve_settings(valves[0].device_id)
        names = valve_names(valves)
        valve_model = starting_valve_model(self.entry.data, self.model)
        self.valves = [
            Valve(
                self,
                device,
                valve_model,
                names[device.device_id],
                tag=device.device_id if len(valves) > 1 else None,
            )
            for device in valves
        ]
        self._valves_by_id = {v.device_id: v for v in self.valves}
        if len(self.valves) > 1:
            _LOGGER.info(
                "Account has %d Anthem valves: %s",
                len(self.valves),
                ", ".join(f"{v.name} ({v.device_id})" for v in self.valves),
            )
        # Every controller, not the first one. Each gets its own command surface and its
        # own state, both keyed by its device id: the one account-level MQTT stream carries
        # messages for all of them, and `_handle_envelope` sorts them by that id. The
        # entry's model is only the starting layout — `_async_seed_state` replaces it per
        # controller with what that controller's own configuration says.
        names = controller_names(controllers)
        self.controllers = [
            Controller(
                self,
                device,
                HubDevice(self.client, device.device_id, self.temperature_unit),
                HubState(self.model),
                names[device.device_id],
            )
            for device in controllers
        ]
        self._controllers_by_id = {c.device_id: c for c in self.controllers}
        if len(self.controllers) > 1:
            _LOGGER.info(
                "Account has %d Anthem Plus controllers: %s",
                len(self.controllers),
                ", ".join(f"{c.name} ({c.device_id})" for c in self.controllers),
            )

        try:
            await self._async_seed_state()
        except AuthUnavailable as err:
            # Same split as the customer read above. The seed swallows `KohlerError` per
            # read ("failures for one device do not blank the other"), but the token layer
            # under every read raises `AuthError`, which is not a `KohlerError` — left bare,
            # a rejection here escaped `async_setup_entry` as an unhandled exception: no
            # reauth prompt, no retry, an entry stuck on "Failed to set up". Found 2026-08-21
            # while proving the startup-read fold; fixed 2026-08-22.
            raise ConfigEntryNotReady(f"Cannot reach Kohler: {err}") from err
        except AuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        # `async_config_entry_first_refresh()` follows immediately in `async_setup_entry` and
        # would repeat every read above for nothing. Claimed here, spent in
        # `_async_update_data`.
        self._seeded_during_setup = True
        self._runtime_seed = True
        self._persist_refresh_token()

        # One identity for the life of this config entry. Generated on first setup and
        # persisted, so restarts and reconnects reuse it instead of leaving a trail of
        # dead registrations on the Kohler account.
        mobile_device_id = self.entry.data.get(CONF_MOBILE_DEVICE_ID)
        first_registration = not mobile_device_id
        if first_registration:
            mobile_device_id = uuid.uuid4().hex[:16]
            self.hass.config_entries.async_update_entry(
                self.entry,
                data={**self.entry.data, CONF_MOBILE_DEVICE_ID: mobile_device_id},
            )

        # REPORT LOG: the user's capture, in the integration's own folder (owner's choice —
        # see the const.py section). The options key holds the active episode's name; its
        # presence here means the switch was on when Home Assistant stopped, so re-attach to
        # the SAME file — a capture of "it breaks when I restart" must not lose the
        # interesting part to the restart itself.
        self.report_log = ReportLog(
            os.path.join(os.path.dirname(__file__), REPORT_LOG_DIR_NAME),
            max_bytes=REPORT_LOG_MAX_BYTES,
        )
        episode = self.entry.options.get(CONF_REPORT_LOG_FILE)
        if episode:
            await self.hass.async_add_executor_job(self.report_log.resume, episode)

        # The sinks, in the order that matters: the Report Log takes both kinds of record;
        # the valves' detectors are pointed at the fan-out; the development capture, where
        # it exists, adds its writers to both lists; and only then does anything journal —
        # `journal_baseline()` below writes the warm-up trail's first record, and a sink
        # registered after it would miss the one line that says what the file started from.
        # The stream is built last so it takes a complete `raw_sinks`.
        self.raw_sinks = [self.report_log]
        self.journals = Journals(
            schedule_prepare=lambda prepare: self.hass.async_add_executor_job(prepare)
        )
        self.journals.add(self.report_log)
        for valve in self.valves:
            valve.attach_journals(self.journals)
        if _dev is not None:
            await _dev.async_install(self)
        while self._connectivity_events:
            event, fields = self._connectivity_events.popleft()
            self.journals.note("connectivity", event, **fields)
        while self._command_events:
            event, fields = self._command_events.popleft()
            self.journals.note("commands", event, **fields)
        for valve in self.valves:
            valve.journal_baseline()
        self.connectivity_baseline()
        # Before the stream, so the first message is also the first look at a saved clock.
        saved = await self._async_load_clocks()
        for valve in self.valves:
            valve.resume_saved_clocks(saved.get(valve.device_id))

        self.stream = AnthemMqttStream(
            self.client,
            self._handle_envelope,
            on_connect=self._handle_connected,
            on_disconnect=self._handle_disconnected,
            on_event=self.connectivity_event,
            on_auth_error=self._handle_auth_error,
            mobile_device_id=mobile_device_id,
            raw_sinks=self.raw_sinks,
            # Only a brand-new identity can plausibly need provisioning time. A reused one
            # has connected before, so silence from it is real silence.
            expect_warmup=first_registration,
        )
        # Down until the first connect: a start that fails reaches no disconnect callback,
        # and the time until the reconnect loop succeeds must count as stream lost.
        if self._stream_lost_at is None:
            self._stream_lost_at = time.monotonic()
        try:
            await self.stream.async_start()
        except (AuthError, KohlerError, ConnectionError, TimeoutError) as err:
            # State is already seeded, so the integration is usable but frozen until the
            # stream recovers. A warning rather than a setup failure — the reconnect loop
            # keeps trying, and each success re-seeds.
            _LOGGER.warning("Kohler MQTT stream did not start: %s", err)
            if credential_is_dead(err):
                self._handle_auth_error(err)

        # The Repairs card used to be keyed by entry alone; it is per valve now, and an
        # upgrade must not leave the old one standing. Deleting a missing issue is a no-op.
        ir.async_delete_issue(self.hass, DOMAIN, f"{ISSUE_NOT_SET_UP}_{self.entry.entry_id}")
        for valve in self.valves:
            valve.announce_readiness()
            # Arms trigger B's countdown. Nothing is asked of Kohler until the valve has
            # actually been quiet for the full interval, and any valve message resets it.
            valve.cloud_watch.async_start()
            valve.async_refresh_setup_issue()
        for controller in self.controllers:
            # Same event-driven quiet check as the valve, but each controller's timer is
            # reset only by MQTT envelopes carrying that controller's device id.
            controller.cloud_watch.async_start()
        # Last, and guarded: an opt-in extra must never stop the integration from starting.
        # Nothing is read here; a switch that is on waits for the 00:05 UTC read.
        try:
            self.water_usage = WaterUsage(self)
            await self.water_usage.async_start()
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Water usage did not start", exc_info=True)

    @callback
    def _migrate_valve_settings(self, device_id: str) -> None:
        """Move the flat per-valve keys under `CONF_VALVES`, once.

        Before 2026-09-08 the entry held one valve's worth of settings as flat keys —
        `CONF_OUTLET_RUN_TIMES` in data; `CONF_RESTART_ON_RUNTIME_CUTOFF`,
        `CONF_WARMUP_AUTO_RESTORE` and `CONF_LAST_WARMUP_MODE` in options. They belong to
        whichever valve that install had, which on an account that has just grown a second
        one is the first the cloud lists. Copied under that device id and removed, so there
        is one scheme afterwards; a value already present per valve is never overwritten.

        Every key involved is reload-ignored, so this write does not bounce the entry.
        """
        data = dict(self.entry.data)
        options = dict(self.entry.options)
        moved_data = {
            key: data.pop(key) for key in (CONF_OUTLET_RUN_TIMES,) if key in data
        }
        moved_options = {
            key: options.pop(key)
            for key in (
                CONF_RESTART_ON_RUNTIME_CUTOFF,
                CONF_WARMUP_AUTO_RESTORE,
                CONF_LAST_WARMUP_MODE,
            )
            if key in options
        }
        if not moved_data and not moved_options:
            return
        if moved_data:
            valves = dict(data.get(CONF_VALVES) or {})
            valves[device_id] = {**moved_data, **(valves.get(device_id) or {})}
            data[CONF_VALVES] = valves
        if moved_options:
            valves = dict(options.get(CONF_VALVES) or {})
            valves[device_id] = {**moved_options, **(valves.get(device_id) or {})}
            options[CONF_VALVES] = valves
        self.hass.config_entries.async_update_entry(self.entry, data=data, options=options)
        _LOGGER.info(
            "Moved per-valve settings (%s) under valve %s",
            ", ".join(sorted([*moved_data, *moved_options])),
            device_id,
        )

    async def _async_load_clocks(self) -> dict[str, Any]:
        """The zone clocks the previous process saved, by valve device id. {} if none."""
        try:
            data = await self._clock_store.async_load()
        except (HomeAssistantError, OSError, ValueError) as err:
            _LOGGER.debug("Could not read the saved zone clocks: %s", err)
            return {}
        valves = data.get("valves") if isinstance(data, dict) else None
        return valves if isinstance(valves, dict) else {}

    @callback
    def schedule_clock_save(self) -> None:
        """Save the valves' zone clocks shortly. Called by a valve whose clocks changed."""
        self._clock_store.async_delay_save(
            self._clock_data, ZONE_CLOCK_SAVE_DELAY_SECONDS
        )

    @callback
    def _clock_data(self) -> dict[str, Any]:
        return {
            "valves": {
                valve.device_id: valve.saved_clocks
                for valve in self.valves
                if valve.saved_clocks
            }
        }

    @callback
    def _handle_auth_error(self, err: Exception) -> None:
        """Surface a rejected credential as a reauth prompt.

        Push-only removed the last thing that ran on a clock, and with it the only path that
        regularly reached ``ConfigEntryAuthFailed``. `_async_update_data` still raises it,
        but with ``SCAN_INTERVAL = None`` it fires only on a manual
        ``homeassistant.update_entity``. So without this, an expired or revoked refresh
        token leaves the entry looking healthy — MQTT down, entities frozen at their last
        values rather than unavailable, and no prompt anywhere — while the reconnect loop
        retries forever against a credential that will never be accepted.

        `async_start_reauth` is idempotent; the stream also latches, so repeated failures
        do not stack up flows.
        """
        if self._closing or self._reauth_requested:
            return
        self._reauth_requested = True
        for device in [*self.valves, *self.controllers]:
            device.cloud_watch.auth_required()
        _LOGGER.error("Kohler rejected the stored credential; reauthentication required")
        self.entry.async_start_reauth(self.hass)

    @callback
    def _handle_connected(self) -> None:
        """Re-seed whenever the stream connects.

        This is what replaces interval polling. The broker sends no state on connect — only
        future change events — so without a read here a reconnect would leave every entity
        holding whatever it had before the gap, with nothing to correct it until the shower
        was next used.
        """
        # Durations measured across a disconnect are meaningless — we cannot know what the
        # outlets did while the stream was down, and the gap has been as long as 11.9 hours.
        # Dropping the timings means a session spanning a reconnect is simply not judged,
        # rather than judged on a number we made up.
        self.connectivity_event("mqtt_connected")
        if self._stream_lost_at is not None:
            self._stream_down_total += time.monotonic() - self._stream_lost_at
        self._stream_lost_at = None
        for valve in self.valves:
            valve.forget_timings()
        if self._reseed_task is None or self._reseed_task.done():
            self._reseed_task = self.hass.async_create_task(self._async_reseed_after_connect())

    async def _async_reseed_after_connect(self) -> None:
        try:
            await self._async_seed_state()
        except (AuthError, KohlerError) as err:
            # The stream is up regardless; pushes will still arrive. Do not fail the entry
            # over a re-seed, and do not retry here — the next connect will try again.
            _LOGGER.warning("Kohler re-seed after MQTT connect failed: %s", err)
            if credential_is_dead(err):
                # A rejected credential is the one failure the next connect cannot fix,
                # and this path would otherwise absorb it silently.
                self._handle_auth_error(err)
            return
        self._persist_refresh_token()
        self.async_set_updated_data(self._snapshot())

    async def async_shutdown_stream(self) -> None:
        """Stop the MQTT stream on unload."""
        self._closing = True
        if self._reseed_task and not self._reseed_task.done():
            self._reseed_task.cancel()
        for valve in self.valves:
            valve.stop()
        if self.water_usage is not None:
            self.water_usage.stop()
        if any(valve.saved_clocks is not None for valve in self.valves):
            # Now rather than on the delay: a reload builds the next coordinator at once,
            # and it must read these, not the file as it was. While Home Assistant is
            # stopping, the store holds this for its final write instead.
            await self._clock_store.async_save(self._clock_data())
        for controller in self.controllers:
            controller.cloud_watch.async_stop()
        if self.stream is not None:
            await self.stream.async_stop()
            self.stream = None
        # The raw sinks are closed by the stream's own teardown; the journal sinks have no
        # stream to ride on, so they are released here. The Report Log is in both lists and
        # is closed twice by design — its `close()` is idempotent. Blocking — off the loop.
        if self.journals is not None:
            self._journals_closed = True
            await self.hass.async_add_executor_job(self.journals.close)

    # ------------------------------------------------------------------ #
    # Push
    # ------------------------------------------------------------------ #
    def _handle_envelope(self, envelope: Envelope) -> None:
        """Apply an MQTT message and notify entities if it changed anything."""
        changed = False
        # Valves and controllers alike: the one account-level stream carries every
        # device's messages, and the device id says whose each one is.
        valve = self._valves_by_id.get(envelope.device_id)
        if valve is not None:
            changed |= valve.handle_envelope(envelope)
            self._remember_message(envelope)
        # The one account-level stream carries every controller's messages; the device id
        # says whose this is. A message from a controller this entry does not know — one
        # added in the app since setup — falls through untouched until a reload lists it.
        controller = self._controllers_by_id.get(envelope.device_id)
        if controller is not None:
            controller.cloud_watch.note_hub_message()
            changed |= controller.state.apply_envelope(envelope)
            if envelope.code == MSG_HUB_FAVORITE:
                controller.cloud_watch.favorite_ready = True
            self._remember_message(envelope)
            if controller.state.favorites:
                controller.favorites = controller.state.favorites
            # Trigger A: a controller report of a zone ON, with the valve silent. Every
            # valve's watch hears every controller: which controller fronts which valve
            # is not knowable from the cloud, and a spurious trigger costs one
            # rate-limited read, not a verdict.
            for valve in self.valves:
                valve.cloud_watch.note_hub_envelope(envelope)
        if changed:
            self.async_set_updated_data(self._snapshot())

    def _snapshot(self) -> dict[str, Any]:
        """A cheap dict so DataUpdateCoordinator has something to hand entities.

        Entities read the state objects directly; this only carries freshness markers.
        """
        return {
            "gcs_last_update": {
                v.device_id: v.gcs_state.last_update for v in self.valves
            },
            "hub_last_update": {
                c.device_id: c.state.last_update for c in self.controllers
            },
            "mqtt_connected": bool(self.stream and self.stream.connected),
            # CLOUD CONNECTION WATCH. Carried here so a check result re-renders the entity
            # the same way a device push does — the value itself lives on the watch.
            "cloud_connected": {
                **{v.device_id: v.cloud_watch.connected for v in self.valves},
                **{c.device_id: c.cloud_watch.connected for c in self.controllers},
            },
        }

    @callback
    def async_refresh_entities(self) -> None:
        """Re-render entities from what is already in memory, with no network read.

        For state that changes without a message arriving — currently only the cloud
        reachability check, which is answered over REST on its own schedule and has no push
        source to ride in on.
        """
        if not self._closing and getattr(self, "data", None) is not None:
            self.async_set_updated_data(self._snapshot())

    # ------------------------------------------------------------------ #
    # Poll
    # ------------------------------------------------------------------ #
    async def _async_update_data(self) -> dict[str, Any]:
        if self._seeded_during_setup:
            # **The first refresh after setup is not a refresh.** `async_setup_entry` calls
            # `async_setup()` and then `async_config_entry_first_refresh()` on the next line,
            # and the base class turns that into a `_async_update_data()` — so without this,
            # every start read the whole account twice, milliseconds apart, for state that
            # could not have changed in between. Measured 2026-08-21: **five duplicate REST
            # calls per start** (gcs-state, gcsadvancestate, presets, hub-state, favorites;
            # each controller's configuration read is already skipped once its
            # `capabilities.known`).
            #
            # What the first refresh is actually *for* is populating `coordinator.data`
            # before the platforms are forwarded — `async_setup` never calls
            # `async_set_updated_data`, so `data` is None until this returns. That needs the
            # snapshot, not the network.
            #
            # **Why this is safe, and not merely cheap.** `async_setup` ends by awaiting
            # `stream.async_start()`, which returns with the socket up — so `_handle_connected`
            # has already scheduled a full re-seed of its own by the time this runs. Anything
            # that changed in the gap between the setup read and the stream coming up is
            # caught by *that* read, which happens after the connection exists rather than
            # before it. This one was redundant with it, a few hundred milliseconds earlier
            # and strictly worse placed.
            #
            # ⚠️ **Only the first one.** A manual `homeassistant.update_entity` is the only
            # other way in — with `SCAN_INTERVAL = None` there is no clock — and that one
            # must read for real, so the flag is spent here and never set again.
            self._seeded_during_setup = False
            self._persist_refresh_token()
            return self._snapshot()
        self.client.request_recovery()
        try:
            await self._async_seed_state()
        except AuthUnavailable as err:
            raise UpdateFailed(f"Kohler auth service unreachable: {err}") from err
        except AuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except KohlerError as err:
            raise UpdateFailed(f"Kohler poll failed: {err}") from err
        self._persist_refresh_token()
        return self._snapshot()

    async def _async_seed_state(self) -> None:
        """Read current state over REST into the state objects.

        Runs at setup, on every MQTT connect, and on a manual `update_entity`. Failures for
        one device do not blank the other.
        """
        if getattr(self, "_runtime_seed", False):
            for device in [*self.valves, *self.controllers]:
                device.cloud_watch.needs_reseed = True
                await device.cloud_watch.async_check_now("setup/reconnect/manual refresh")
            return
        for valve in self.valves:
            await valve.async_seed()

        for controller in self.controllers:
            device_id = controller.device_id
            # Zones, outlet types, and installed parts — installation-time facts that no
            # message ever pushes because nothing changes them at runtime. Read once and
            # keep it; re-reading on a timer polls forever for an event that happens when a
            # plumber visits.
            #
            # Read BEFORE the state, not after it as this used to: the same response says
            # how many outlets each of this controller's zones has, which decides how its
            # state decodes the zone arrays in everything that follows. See
            # `_apply_controller_topology`.
            if not controller.capabilities.known or not controller.topology_checked:
                try:
                    config = await self.client.async_get_hub_configuration(device_id)
                    controller.cloud_watch.note_configuration(config)
                    configuration = config.get("configuration") or {}
                    controller.zone_layout = hub_zone_layout(configuration)
                    if not controller.capabilities.known:
                        controller.capabilities = HubCapabilities.from_configuration(
                            configuration
                        )
                    if not controller.topology_checked:
                        # Latched only once the read said something; a later seed can still
                        # correct the model, though entities already built keep their count
                        # until a reload.
                        controller.topology_checked = self._apply_controller_topology(
                            controller, configuration
                        )
                except KohlerError as err:
                    _LOGGER.debug(
                        "Could not read HUB configuration for %s: %s", device_id, err
                    )
            try:
                payload = await self.client.async_get_hub_state(device_id)
                # CLOUD CONNECTION WATCH. `connectionState` and `lastConnected` are
                # top-level siblings of `state`; HubState intentionally reads only live
                # operating state, so give the reachability answer to its own owner first.
                controller.cloud_watch.note_rest_payload(
                    payload,
                    "REST seed (setup, reconnect or update_entity)",
                    notify=False,
                )
                if controller.cloud_watch.cloud_connected is True:
                    controller.state.apply_rest_state(payload)
            except KohlerError as err:
                if isinstance(err, DeviceOffline):
                    controller.cloud_watch.note_offline()
                _LOGGER.debug("Could not seed HUB state for %s: %s", device_id, err)
            try:
                payload = await self.client.async_get_hub_favorites(device_id)
                favorites = payload.get("favorites")
                if isinstance(favorites, list):
                    # Favourite ids are reassigned when one is deleted, so this list is the
                    # only safe way to resolve a favourite — never hardcode an id.
                    controller.favorites = favorites
            except KohlerError as err:
                if getattr(err, "status", None) == 404:
                    # Not a failure: this endpoint 404s when the controller has **no** saved
                    # favourites, rather than returning an empty list. Confirmed 2026-08-17 —
                    # the route is handled (it answers with the application's own error
                    # envelope, unlike a genuine bad path), MQTT `FAVORITES_SNAPSHOT` agrees
                    # with `attributes: []`, and `docs/hub/cloud_api.md` §5.2 has a captured
                    # 200 from when this account still had one. Logging it as an error made
                    # three misleading lines per startup.
                    controller.favorites = []
                    _LOGGER.debug("No HUB favourites are saved on %s", device_id)
                else:
                    _LOGGER.debug(
                        "Could not read HUB favourites for %s: %s", device_id, err
                    )

    @callback
    def _apply_controller_topology(
        self, controller: Controller, configuration: dict[str, Any]
    ) -> bool:
        """Give a controller the outlet layout its own configuration reports.

        The entry's model is what the config flow detected — from the valve where there is
        one, else from the first controller that answered — and it is right for that device.
        It is not necessarily right for a second controller: the ordinary reason an account
        has two is two bathrooms, and nothing says they were plumbed with the same valve
        model. So each controller decodes its zone arrays with the split its own
        `hub-configuration` states, and keeps the entry's model only when that read yields
        nothing — which is exactly the case in which the config flow would have asked.

        The model decides how many outlet entities the controller gets, which is why this
        runs inside the setup seed, before the platforms are built. Returns whether the
        configuration said anything: `controller.topology_checked` latches on `True` only,
        so a response with no layout in it is retried on the next seed rather than pinning
        the entry's model for the life of the entry (Copilot's review of #3, 2026-09-10).
        A plumber's visit still needs a reload — the entity set is built once.

        `parts` and the zone counts first say one valve or two and each valve's model
        (`valve_setup_from_hub_configuration`); that split and `controller.valve_models`
        come from it. When they do not, the zones alone decide, as before.
        """
        setup = valve_setup_from_hub_configuration(configuration)
        if setup is not None:
            controller.valve_models = setup.valves
            detected: tuple[int, int] | None = setup.zones
        else:
            detected = topology_from_hub_configuration(configuration)
        if not detected:
            return False
        model = model_for_topology(*detected)
        current = controller.model
        if (model.outlets_valve1, model.outlets_valve2) == (
            current.outlets_valve1,
            current.outlets_valve2,
        ):
            return True
        _LOGGER.info(
            "%s (%s) reports %s; using that for this controller instead of the entry's %s",
            controller.name,
            controller.device_id,
            describe_topology(detected),
            current.sku,
        )
        controller.state.model = model
        return True

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def _persist_refresh_token(self) -> None:
        """Write the rotated refresh token back to the config entry."""
        token = self.auth.refresh_token
        if token and token != self.entry.data.get(CONF_REFRESH_TOKEN):
            self.hass.config_entries.async_update_entry(
                self.entry, data={**self.entry.data, CONF_REFRESH_TOKEN: token}
            )

    # ------------------------------------------------------------------ #
    # Local writes — what the valves' custom-shower watchers count
    # ------------------------------------------------------------------ #
    def _note_local_write(self) -> None:
        """Count a controller command against every valve's custom-shower watcher.

        A valve command bumps only its own serial (`Valve._note_local_write`). A
        controller command — a favourite, the controller's own shower on/off, stop-all —
        cannot be attributed to one valve from the cloud, so it counts against all of
        them: a watcher that then declines to resume is the safe direction of error.
        """
        for valve in self.valves:
            valve._note_local_write()

    # ------------------------------------------------------------------ #
    # Report log — the consumer capture behind the "Report Log" switch
    # ------------------------------------------------------------------ #
    @property
    def report_log_active(self) -> bool:
        """Whether a capture episode is in force.

        Read from the entry options, not from the log object: the options key is what
        survives a restart, and the switch must show ON after one even in the moments
        before `async_setup` has re-attached the file.
        """
        return bool(self.entry.options.get(CONF_REPORT_LOG_FILE))

    async def async_start_report_log(self) -> None:
        """Begin a new capture episode — a fresh file, named for this moment.

        Idempotent while an episode is running: turning an already-on switch on again must
        not split the file. The episode name is persisted to the entry options so a
        restart resumes the same file; the key is in `RELOAD_IGNORED_OPTION_KEYS`, so this
        write does not reload the entry and drop the stream being captured.
        """
        # Always reached by instance lookup (`self.coordinator.async_start_report_log()`):
        # the development capture, where installed, wraps this method on the instance so a
        # switch-on also rolls its own files. Calling the class attribute would skip that.
        if self.report_log is None or self.report_log_active:
            return
        episode = await self.hass.async_add_executor_job(self.report_log.start)
        self.hass.config_entries.async_update_entry(
            self.entry,
            options={**self.entry.options, CONF_REPORT_LOG_FILE: episode},
        )
        # Both devices carry this switch; refresh them together so they never disagree.
        self.connectivity_baseline()
        self.async_update_listeners()

    async def async_stop_report_log(self) -> None:
        """End the capture episode. The files stay on disk until deleted by hand."""
        if self.report_log is not None:
            await self.hass.async_add_executor_job(self.report_log.stop)
        if CONF_REPORT_LOG_FILE in self.entry.options:
            self.hass.config_entries.async_update_entry(
                self.entry,
                options={
                    k: v
                    for k, v in self.entry.options.items()
                    if k != CONF_REPORT_LOG_FILE
                },
            )
        self.async_update_listeners()

    # ------------------------------------------------------------------ #
    # Message record — context for the valves' warmup journals
    # ------------------------------------------------------------------ #
    @callback
    def _remember_message(self, envelope: Envelope) -> None:
        """Keep a light record of every message, for the warmup journal's context windows.

        Deliberately small: a code, a sku, a timestamp, and — only for the valve's own status
        message — the four fields that tell a configuration write apart from an ordinary
        status. The raw capture beside this holds every payload in full; duplicating it here
        would make the journal unreadable for the one thing it is for.
        """
        record: dict[str, Any] = {
            # The same stamp shape the journal and the raw capture use, so the three sort
            # together on one clock.
            "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "at": time.monotonic(),
            "sku": envelope.sku,
            "code": envelope.code,
            # Which device, so `Valve._message_window` can leave other valves' traffic
            # out. Stripped again before the record reaches the journal.
            "device": envelope.device_id,
        }
        if envelope.code == MSG_GCS_SOLO_STATUS:
            attribute = envelope.attribute() or {}
            for key in (
                "configChangeIndent",
                "configWriteAllowedFlag",
                "currentSystemState",
                "warmUpStatus",
            ):
                if key in attribute:
                    record[key] = attribute[key]
        self._recent_messages.append(record)

    # ------------------------------------------------------------------ #
    # Controller commands
    # ------------------------------------------------------------------ #
    async def async_activate_favorite(
        self, controller: Controller, favorite_id: Any, name: str
    ) -> None:
        """Start a controller favourite. **This runs water.**

        The controller's only way to set water state: it has no direct temperature/outlet
        command, so a favourite is created holding that configuration and then activated.
        Activation is allowed even while something else is running.
        """
        if not controller.cloud_watch.operational:
            raise HomeAssistantError("The controller is not ready for control")
        self._note_local_write()
        try:
            await controller.hub.async_activate_favorite(favorite_id, name, True)
        except DeviceOffline as err:
            raise HomeAssistantError(_controller_offline(controller)) from err
        except KohlerError as err:
            raise HomeAssistantError(f"Kohler command failed: {err}") from err

    async def async_set_hub_shower(self, controller: Controller, on: bool) -> None:
        """Run or stop the controller's own default shower. **On runs water.**

        ``valvecontrol {valveOnOff}`` — the controller's one direct water command, and the
        only place in the system where a bare on/off exists. It works because the controller
        stores its own default configuration; the GCS valve has no equivalent, which is why
        the valve's shower switch sends the default outlets stored in preset 1.

        Off stops the water only, leaving music, steam, and lighting running. Use
        :meth:`async_stop_hub` to idle everything.
        """
        if on and (not controller.cloud_watch.operational or controller.water_link_failed):
            raise HomeAssistantError("The controller water connection is not ready")
        if not on:
            self.client.request_recovery()
        self._note_local_write()
        try:
            await controller.hub.async_set_shower(on)
        except DeviceOffline as err:
            raise HomeAssistantError(_controller_offline(controller)) from err
        except KohlerError as err:
            raise HomeAssistantError(f"Kohler command failed: {err}") from err

    async def async_stop_hub(self, controller: Controller) -> None:
        """Stop everything the controller is running — water, steam, music, lighting.

        Uses ``stopall`` rather than deactivating the active favourite, because the
        favourite may already have been replaced by whatever is running now, and a stop
        should not depend on correctly identifying what to stop.
        """
        self.client.request_recovery()
        self._note_local_write()
        try:
            await controller.hub.async_stop_all()
        except DeviceOffline as err:
            raise HomeAssistantError(_controller_offline(controller)) from err
        except KohlerError as err:
            raise HomeAssistantError(f"Kohler command failed: {err}") from err
