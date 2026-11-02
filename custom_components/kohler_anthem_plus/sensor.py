"""Valve status and diagnostics.

One headline entity, ``Status``, collapses what the valve is doing into a single value so a
dashboard needs one card rather than four booleans.

Everything else here is diagnostic and **disabled by default**: useful when something looks
wrong, noise otherwise. Enable them individually from the device page. The two
``Connection Last Checked`` sensors are the exception — enabled but hidden, so that the
history exists to look back through; unhide them from the device page.

**No measured-temperature or measured-flow entities.** Bytes 4-6 of the status word carry
live sensor feedback, and on this hardware they read zero in every message ever captured —
including 239 with an outlet open. Entities that can only ever report ``unknown`` are noise,
so they were removed. The decode is intact and both values still appear as attributes on the
hex sensor, where a zero reads as data rather than as a broken entity.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant, callback, split_entity_id
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .anthem_plus.models import OutletStateSource, resolve_outlet_source
from .anthem_plus.valve_hex import celsius_to_unit, encode_word
from .const import (
    DOMAIN,
    EXPOSE_CONTROLLER_WATER_STATE,
    REACHABILITY_FRESH_SECONDS,
    SIGNAL_SECOND_BODY,
    cloud_connection_unique_id,
    valve_reachability_unique_id,
)
from .coordinator import Controller, KohlerAnthemPlusCoordinator, Valve
from .entity import KohlerControllerEntity, KohlerValveEntity
from .light_board import entry as board_entry
from .light_board import sensor as board_sensor

_LOGGER = logging.getLogger(__name__)

# The four states the valve can be in, in priority order. "Warming Up" outranks "Water
# Running" because warmup does run water — reporting it as an ordinary shower would hide
# why the water started on its own.
STATE_RUNNING = "Water Running"
STATE_PAUSED = "Paused"
STATE_WARMING = "Warming Up"
STATE_IDLE = "Idle"
VALVE_STATES = [STATE_RUNNING, STATE_PAUSED, STATE_WARMING, STATE_IDLE]

# The controller's vocabulary is the valve's minus "Paused" — see `ControllerStatusSensor`.
# Same strings for the three it does have, so the two sensors can be compared directly and
# templated against interchangeably.
CONTROLLER_STATES = [STATE_RUNNING, STATE_WARMING, STATE_IDLE]


def second_body_entities(
    coordinator: KohlerAnthemPlusCoordinator, valve: Valve
) -> list[SensorEntity]:
    """The read-only sensors for a valve's second body: zones 3 and 4.

    Hex and temperature for each. Nothing writes to the second body; these only show what
    the valve reports for it.
    """
    return [
        ValveHexSensor(coordinator, valve, 3),
        ValveHexSensor(coordinator, valve, 4),
        ValveZoneTemperatureSensor(coordinator, valve, 3),
        ValveZoneTemperatureSensor(coordinator, valve, 4),
    ]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the valve sensors, or the controller's where it is the only water source."""
    # A Zigbee board lives in the shared boards entry: none of the account's entities below.
    if board_entry.is_board_entry(entry):
        await board_sensor.async_setup_entry(hass, entry, async_add_entities)
        return
    coordinator: KohlerAnthemPlusCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = []
    # Valves whose second-body sensors are already added, so the signal never adds twice.
    second_body_added: set[str] = set()

    # One set per valve — each is its own device with its own state and layout.
    for valve in coordinator.valves:
        _async_adopt_reachability_row(hass, entry, valve)
        entities += [
            ValveStatusSensor(coordinator, valve),
            ValveLastUpdateSensor(coordinator, valve),
            # CLOUD CONNECTION WATCH. Created for every valve, including on valve-only
            # accounts — the quiet-interval trigger needs no controller.
            ValveReachableOnlineSensor(coordinator, valve),
            ValveConnectionLastCheckedSensor(coordinator, valve),
            ValveHexSensor(coordinator, valve, 1),
            OutletMaxRunTimeSensor(coordinator, valve, 1),
        ]
        if valve.model.uses_valve2:
            entities.append(ValveHexSensor(coordinator, valve, 2))
        # A second valve body, once the valve has reported one (remembered across restarts).
        if valve.second_body:
            second_body_added.add(valve.device_id)
            entities += second_body_entities(coordinator, valve)

    @callback
    def _add_second_body(device_id: str) -> None:
        """The valve has just reported a second body for the first time."""
        if device_id in second_body_added:
            return
        valve = next((v for v in coordinator.valves if v.device_id == device_id), None)
        if valve is None:
            return
        second_body_added.add(device_id)
        async_add_entities(second_body_entities(coordinator, valve))

    entry.async_on_unload(
        async_dispatcher_connect(
            hass, SIGNAL_SECOND_BODY.format(entry_id=entry.entry_id), _add_second_body
        )
    )

    # Controller-only accounts get the zone temperature from SHOWER_VALVE_STS. Not created
    # where a valve exists: the valve reports its own setpoint per zone, and the controller
    # goes stale the moment the valve is driven directly.
    source = resolve_outlet_source(
        bool(coordinator.valves), bool(coordinator.controllers)
    )
    controller_water = source is OutletStateSource.HUB_MQTT or (
        bool(coordinator.controllers) and EXPOSE_CONTROLLER_WATER_STATE
    )
    # One set per controller: each is its own device with its own state and — since a
    # second bathroom need not have the same valve — its own outlet layout.
    for controller in coordinator.controllers:
        # Diagnostic, and about the controller's *reporting* rather than the water, so both
        # are created for every controller — unlike everything gated below.
        entities += [
            ControllerLastUpdateSensor(coordinator, controller),
            ControllerConnectionLastCheckedSensor(coordinator, controller),
        ]

        if controller_water:
            entities += [
                ControllerZoneTemperatureSensor(coordinator, controller, zone)
                for zone in controller.model.zones
            ]
            # Same gate as the outlet sensors, and for the same reason: this reports water
            # state from the controller, which contradicts the valve during a valve-driven
            # session (`status: OFF` with an all-zero outlet array while water runs). On a
            # controller-only account it is the authoritative answer; alongside a valve it
            # is a comparison tool.
            entities.append(ControllerStatusSensor(coordinator, controller))

    async_add_entities(entities)


class ValveStatusSensor(KohlerValveEntity, SensorEntity):
    """What the shower is doing right now, as one value.

    The headline entity, and **the one place the two devices are deliberately merged.**
    Everything else water-related on a both-devices account reads the valve alone, because
    the controller cannot see a valve-driven session and would contradict it. Warm-up is the
    exception: the valve and the controller each have their *own* warm-up function, and
    either one running means water is about to move. Reading only the valve would miss a
    controller-initiated warm-up entirely.

    That asymmetry is intentional and runs one way only. `ControllerStatusSensor` stays
    purely HUB-derived — it exists to show what the controller believes, and folding valve
    state into it would destroy the comparison it is there to provide.
    """

    _attr_name = "Status"
    _attr_icon = "mdi:shower"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = VALVE_STATES

    def __init__(self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve) -> None:
        super().__init__(coordinator, valve)
        self._attr_unique_id = f"{self._device_id}_status"

    @property
    def _hub_warmup(self) -> bool:
        """Whether the controller reports a warm-up of its own.

        From `data.showerwarmup` on the controller's `SHOWER_VALVE_STS`. False on a
        valve-only account, where there is no controller to ask — and False on an account
        with **several** controllers or several valves, where there is no way to tell
        which controller fronts this valve: `hub-configuration` names no valve, so merging
        a controller's warm-up would report the guest bathroom's as this shower's. There
        the valve is read alone, and `controller_warmup` below says so with a None.
        """
        if not self._paired:
            return False
        return bool(self.coordinator.controllers[0].state.shower_warmup)

    @property
    def _paired(self) -> bool:
        """Whether the account has exactly one valve and one controller — the only case in
        which the two can be assumed to be the same shower."""
        return len(self.coordinator.controllers) == 1 and len(self.coordinator.valves) == 1

    @property
    def native_value(self) -> str | None:
        state = self._state
        if state is None or state.valve1 is None:
            return None
        # Order matters: a paused session still has a temperature and outlets configured,
        # and warmup runs water without anyone having started a shower.
        if state.is_paused:
            return STATE_PAUSED
        if state.warmup_in_progress or self._hub_warmup:
            return STATE_WARMING
        if state.is_running:
            return STATE_RUNNING
        return STATE_IDLE

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Which device claimed the warm-up, so a merged value stays explainable.

        Without this, "Warming Up" on a both-devices account gives no clue which warm-up is
        running — and the two are independent, so the answer is genuinely useful when the
        wall panel and Home Assistant appear to disagree.
        """
        state = self._state
        return {
            "valve_warmup": bool(state and state.warmup_in_progress),
            # None — "not asked", not "no" — when the pairing is ambiguous; see
            # `_hub_warmup`. False on a valve-only account, as it always was.
            "controller_warmup": (
                self._hub_warmup
                if self._paired or not self.coordinator.controllers
                else None
            ),
        }


class ValveDiagnosticSensor(KohlerValveEntity, SensorEntity):
    """Base for the diagnostics: hidden unless deliberately enabled."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False


class ValveLastUpdateSensor(ValveDiagnosticSensor):
    """When the valve last reported.

    Carries the event's own timestamp rather than relying on ``last_changed``, which Home
    Assistant stamps when it writes the state — so a restart would otherwise reset it to
    the restart time.
    """

    _attr_name = "Last Update"
    _attr_icon = "mdi:clock-check-outline"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve) -> None:
        super().__init__(coordinator, valve)
        self._attr_unique_id = f"{self._device_id}_last_update"

    @property
    def native_value(self) -> datetime | None:
        state = self._state
        if state is None or state.last_update is None:
            return None
        return datetime.fromtimestamp(state.last_update, tz=timezone.utc)


def _async_adopt_reachability_row(hass: HomeAssistant, entry: ConfigEntry, valve: Valve) -> None:
    """Move the retired "Valve Reachable Online" binary sensor's registry row to the text sensor.

    Until 2026-10-31 it was a connectivity binary sensor, `<device id>_cloud_connection`.
    A sensor cannot take over a binary sensor's row, so the old row is removed and the new
    one created in its image: the same object id (only the domain changes, `binary_sensor.`
    becomes `sensor.`), and the owner's choices on it — hidden, disabled, name, area.

    Looked up by exact unique id, never by suffix: the controller's "System Controller
    Reachable" binary sensor is also `<its device id>_cloud_connection` and stays.

    The new row is created with its own name (`has_entity_name`, `original_name`): Home
    Assistant refuses an area on an entity with no name of its own. Nothing here may stop
    the platform loading, so a failure is logged and the sensor is created fresh instead.
    """
    registry = er.async_get(hass)
    old_id = registry.async_get_entity_id("binary_sensor", DOMAIN, cloud_connection_unique_id(valve.device_id))
    old = registry.async_get(old_id) if old_id else None
    if old is None:
        return
    try:
        registry.async_remove(old.entity_id)
        new = registry.async_get_or_create(
            "sensor",
            DOMAIN,
            valve_reachability_unique_id(valve.device_id),
            config_entry=entry,
            device_id=old.device_id,
            suggested_object_id=split_entity_id(old.entity_id)[1],
            disabled_by=old.disabled_by,
            hidden_by=old.hidden_by,
            has_entity_name=True,
            original_name=ValveReachableOnlineSensor._attr_name,
            entity_category=EntityCategory.DIAGNOSTIC,
        )
        # `async_get_or_create` turns `disabled_by=None` into integration-disabled when the
        # entry has "Enable newly added entities" off, so the owner's enabled sensor would
        # come back disabled — and its device's 3-hour quiet check with it. Set it back.
        changes: dict[str, Any] = {}
        if new.disabled_by != old.disabled_by:
            changes["disabled_by"] = old.disabled_by
        if old.name:
            changes["name"] = old.name
        if old.area_id:
            changes["area_id"] = old.area_id
        if changes:
            registry.async_update_entity(new.entity_id, **changes)
    except Exception:  # noqa: BLE001 - the sensors must load whatever the registry says
        _LOGGER.warning(
            "Could not carry %s over to the Valve Reachable Online text sensor; it is "
            "created fresh",
            old.entity_id,
            exc_info=True,
        )


def _clock(stamp: float, now: float) -> tuple[str, float | None]:
    """A wall time as the reachability text shows it, and when that text next changes.

    `5:51 AM` today; `Oct 30, 5:51 AM` on an earlier day, with the year when it is not this
    one. A time shown from today goes stale at local midnight, when the date has to be
    added, so that is returned too.
    """
    when = dt_util.as_local(datetime.fromtimestamp(stamp, timezone.utc))
    today = dt_util.as_local(datetime.fromtimestamp(now, timezone.utc)).date()
    text = f"{when.hour % 12 or 12}:{when.minute:02d} {'AM' if when.hour < 12 else 'PM'}"
    if when.date() == today:
        return text, dt_util.start_of_local_day(today + timedelta(days=1)).timestamp()
    day = f"{when:%b} {when.day}" + (f" {when.year}" if when.year != today.year else "")
    return f"{day}, {text}", None


def reachability_text(watch: Any, now: float) -> tuple[str | None, float | None]:
    """The "Valve Reachable Online" state, and the wall time it next changes by itself.

    Owner's design, 2026-10-31. "Heard" is the valve's own message, or a check that found
    it Connected with a complete record (`CloudConnectionWatch.heard_at`):

    * heard within `REACHABILITY_FRESH_SECONDS`: `Connected`;
    * longer ago, still Connected: `Connected, last checked 5:51 AM` — a quiet valve is
      still reachable, so the first word stays;
    * the cloud says Disconnected: `Disconnected, last heard 5:51 AM`;
    * Connected over a blank record, nothing heard since: `Reconnected, waiting for
      shower` — the valve's next message fills the record (`Valve.note_blank_record`).

    None before the first answer, which Home Assistant shows as unknown.
    """
    if watch is None or watch.connected is None:
        return None, None
    heard = watch.heard_at
    if watch.connected is False:
        if heard is None:
            return "Disconnected", None
        text, changes = _clock(heard, now)
        return f"Disconnected, last heard {text}", changes
    if watch.blank_waiting:
        return "Reconnected, waiting for shower", None
    if heard is None or now < heard + REACHABILITY_FRESH_SECONDS:
        return "Connected", None if heard is None else heard + REACHABILITY_FRESH_SECONDS
    text, changes = _clock(heard, now)
    return f"Connected, last checked {text}", changes


class ValveReachableOnlineSensor(KohlerValveEntity, SensorEntity):
    """The valve's reachability as text: whether it is connected, and since when it was heard.

    Replaced the connectivity binary sensor of the same name on 2026-10-31, owner's
    decision: an on/off verdict renewed only by three-hourly checks read `Connected`
    through four hours in which no command could reach the valve. See `reachability_text`
    for the states; the `reachable` attribute keeps the plain true/false for automations.

    Enabled and hidden by default; the coordinator owns recovery even if this entity is
    disabled. API errors keep the last answer, with stale/error attributes.
    """

    _attr_name = "Valve Reachable Online"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_visible_default = False
    _attr_entity_registry_enabled_default = True

    def __init__(self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve) -> None:
        super().__init__(coordinator, valve)
        self._attr_unique_id = valve_reachability_unique_id(self._device_id)
        self._change_cancel = None

    @property
    def available(self) -> bool:
        # Not the base class's `commandable` gate: an unreachable valve is exactly when this
        # entity has something to say.
        return not self.coordinator._closing

    @property
    def native_value(self) -> str | None:
        return reachability_text(self._valve.cloud_watch, time.time())[0]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The plain verdict, when last heard, and the check's evidence and freshness."""
        watch = self._valve.cloud_watch
        if watch is None:
            return {}
        heard = watch.heard_at
        return {
            "reachable": watch.connected,
            "last_heard": None if heard is None else datetime.fromtimestamp(heard, timezone.utc).isoformat(),
            **watch.attributes,
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._arm_change()

    async def async_will_remove_from_hass(self) -> None:
        self._cancel_change()
        await super().async_will_remove_from_hass()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._arm_change()
        super()._handle_coordinator_update()

    def _cancel_change(self) -> None:
        if self._change_cancel is not None:
            self._change_cancel()
            self._change_cancel = None

    def _arm_change(self) -> None:
        """Wake when the text changes with no message: the one-hour mark, or midnight."""
        self._cancel_change()
        now = time.time()
        changes = reachability_text(self._valve.cloud_watch, now)[1]
        if changes is not None:
            self._change_cancel = async_call_later(self.hass, max(changes - now, 1.0), self._changed)

    @callback
    def _changed(self, _now: Any) -> None:
        self._change_cancel = None
        self._arm_change()
        self.async_write_ha_state()


class ValveConnectionLastCheckedSensor(ValveDiagnosticSensor):
    """When the valve's cloud reachability was last verified.

    The companion to "Valve Reachable Online", answering the one thing
    that entity cannot: whether its verdict is fresh. ``last_changed`` will not do — it
    moves when reachable/unreachable flips, not when a check ran, so a stable verdict looks
    hours old however recently it was confirmed.

    **Enabled and hidden by default**, unlike the rest of this file's diagnostics, matching
    the reachability entity it belongs beside. A disabled entity records nothing, so
    enabling it later starts its history from that moment; this one exists to be read
    *backwards* after something looked wrong, which needs the rows already written.
    """

    _attr_name = "Connection Last Checked"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_registry_enabled_default = True
    _attr_entity_registry_visible_default = False

    def __init__(self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve) -> None:
        super().__init__(coordinator, valve)
        self._attr_unique_id = f"{self._device_id}_connection_last_checked"

    @property
    def available(self) -> bool:
        # Deliberately not the base class's `commandable` gate: an unreachable device is
        # exactly when the time of the last check matters, and the base would take this
        # entity unavailable at that moment. Same reasoning as the reachability sensor.
        return not self.coordinator._closing

    @property
    def native_value(self) -> datetime | None:
        watch = self._valve.cloud_watch
        return None if watch is None else watch.last_checked_at


class ValveHexSensor(ValveDiagnosticSensor):
    """The valve command word for one zone.

    The single most useful thing to look at when behaviour is surprising: it shows exactly
    what the valve believes, before any decoding. It is also the **intended way to build a
    `kohler_anthem_plus.send_valve_hex` call** — set the shower up with the ordinary outlet
    switches and temperature controls, read the word off here, and paste it into the service.

    **Reports the 8-character command half**, uppercased. Two deliberate normalisations:

    * *Truncated* — the device sends 16 characters, whose second half is live sensor
      feedback. On this hardware measured temperature and flow read zero in every message
      ever captured, so the extra half is 8 zeroes that only make the value harder to copy.
      Nothing is lost: `measured_temperature_celsius`, `measured_flow_percent`, `error_code`
      and `error_flag` are all still published as attributes.
    * *Uppercased* — the device sends lowercase, `encode_word` emits uppercase. Before this,
      the sensor flipped case depending on whether the value arrived over MQTT or came from
      the REST seed, which is a poor thing to ask anyone to copy from.

    It must never rebuild the string from the decoded fields. The version that did was
    written against the superseded ``25.6 + byte1/10`` temperature reading and kept it after
    the codec moved to the 10-bit encoding. The two agree between 25.6 °C and 51.1 °C, so it
    looked right in every ordinary shower and produced nonsense at the edges — a 0 °C
    "full cold" setpoint, which the hardware genuinely accepts, rendered its temperature
    byte as ``-100``. So the truncation above is a slice of `raw`, never a re-encode.

    Over a blank cloud record it still shows the held word, temperature included, while the
    zone's temperature is unknown (`GcsState.unknown_temperatures`); `temperature_known` says
    which. See `Valve.note_blank_record`.
    """

    _attr_icon = "mdi:hexadecimal"

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve, zone: int
    ) -> None:
        super().__init__(coordinator, valve)
        self._zone = zone
        self._attr_name = f"Zone {zone} Hex"
        self._attr_unique_id = f"{self._device_id}_zone_{zone}_hex"

    @property
    def _word(self):
        state = self._state
        if state is None:
            return None
        return state.zone_word(self._zone)

    @property
    def native_value(self) -> str | None:
        word = self._word
        if word is None:
            return None
        # A REST-seeded word has no wire string. Encode the command half with the current
        # codec rather than showing nothing, so the sensor is useful before the first MQTT
        # message arrives after a restart. `encode_word` already returns 8 uppercase chars.
        if not word.raw:
            return encode_word(
                word.prefix,
                word.temperature_celsius,
                word.flow_percent,
                word.outlet_mask,
                paused=word.paused,
            )
        # Slice, never re-encode — see the class docstring.
        return word.raw[:8].upper()

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        word = self._word
        if word is None:
            return {}
        return {
            "temperature_celsius": word.temperature_celsius,
            "temperature_known": self._state.zone_temperature(self._zone) is not None,
            "flow_percent": word.flow_percent,
            # `flow_percent` is reported exactly as the word carries it — this sensor's job
            # is to be faithful to the raw word — but on an **idle** valve that number is not
            # the commanded flow. The corpus has 296 such words, in recurring pairs like
            # 34.5%/82.5%, with `totalFlow` collapsing to 2 in the same message and
            # everything back to normal seconds later. So the value is flagged rather than
            # hidden: read `flow_percent` only when this is True.
            "flow_is_live": bool(word.outlet_mask) and not word.paused,
            "flow_setpoint": word.flow_setpoint,
            "outlet_mask": f"0x{word.outlet_mask:02X}",
            "paused": word.paused,
            "prefix": f"0x{word.prefix:02X}",
            "at_temperature": word.at_temperature,
            "at_flow": word.at_flow,
            "error_flag": word.error_flag,
            "error_code": word.error_code,
            "measured_temperature_celsius": word.measured_temperature_celsius,
            "measured_flow_percent": word.measured_flow_percent,
            # Absent on a REST-seeded word, present on anything from MQTT.
            "from_device": bool(word.raw),
        }


class OutletMaxRunTimeSensor(ValveDiagnosticSensor):
    """The `maximumRunTime` the valve has reported for one outlet.

    Learned two ways: read over REST from `gcsadvancestate` at setup and on every MQTT
    reconnect (the 2026-08-17 correction — this was long believed unreadable on demand),
    and absorbed from the valve's unprompted one-outlet-at-a-time MQTT announcements.
    Both funnel through `Valve._learn_run_times`. This sensor exists so a
    shower-time-limit change made on the panel or the app shows up in Home Assistant
    without waiting for a shower: watch this value after changing the limit, rather than
    guessing whether it took.

    **Reads `unknown` until this specific outlet has been learned at least once** —
    normally within seconds of Home Assistant starting, via the REST read, but genuinely
    unknown before that, not zero. It is also the same figure the run-time cutoff feature arms itself from
    (`Valve.outlet_run_times`), so a value showing up here means that outlet is now
    protected by the cutoff, too.

    One outlet only, deliberately — every outlet observed on this install has agreed (all six
    at the same `maximumRunTime`), so a second one would just repeat this value. If a future
    install disagrees per outlet, `Valve.outlet_run_times` already has the full map;
    only the entity is limited to one.
    """

    _attr_icon = "mdi:timer-cog-outline"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_entity_registry_enabled_default = True

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve, outlet: int
    ) -> None:
        super().__init__(coordinator, valve)
        self._outlet = outlet
        zone, _ = valve.model.outlet_location(outlet)
        self._attr_name = f"Zone {zone} Outlet {outlet} Max Run Time"
        self._attr_unique_id = f"{self._device_id}_outlet_{outlet}_max_run_time"

    @property
    def available(self) -> bool:
        """A learned setting, not a live reading — available once known, not gated on state."""
        return self.coordinator.last_update_success

    @property
    def native_value(self) -> int | None:
        return self._valve.outlet_run_times.get(self._outlet)


class ControllerDiagnosticSensor(KohlerControllerEntity, SensorEntity):
    """Base for controller diagnostics: hidden unless deliberately enabled."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False


class ControllerLastUpdateSensor(ControllerDiagnosticSensor):
    """When the controller last reported.

    The counterpart to ``sensor.anthem_valve_last_update``, and **not redundant with it** —
    the two devices report on entirely separate schedules. The controller can go a whole
    valve-driven session without saying anything (32 of 95 measured episodes), so a
    controller timestamp that lags the valve's by an hour is normal here rather than a
    fault.

    Carries the event's own timestamp rather than relying on ``last_changed``, which Home
    Assistant stamps when it writes the state — so a restart would otherwise reset it to the
    restart time.
    """

    _attr_name = "Last Update"
    _attr_icon = "mdi:clock-check-outline"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, controller: Controller
    ) -> None:
        super().__init__(coordinator, controller)
        self._attr_unique_id = f"{self._device_id}_last_update"

    @property
    def native_value(self) -> datetime | None:
        state = self._state
        if state is None or state.last_update is None:
            return None
        return datetime.fromtimestamp(state.last_update, tz=timezone.utc)


class ControllerConnectionLastCheckedSensor(ControllerDiagnosticSensor):
    """When the controller's cloud reachability was last verified.

    The counterpart to `ValveConnectionLastCheckedSensor`; see it for why this one is
    enabled-but-hidden and why it stays available while the device is not. Not redundant
    with the valve's: the two devices are checked on their own schedules, so the pair is
    what shows whether a problem is one device or the account.
    """

    _attr_name = "Connection Last Checked"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_registry_enabled_default = True
    _attr_entity_registry_visible_default = False

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, controller: Controller
    ) -> None:
        super().__init__(coordinator, controller)
        self._attr_unique_id = f"{self._device_id}_connection_last_checked"

    @property
    def available(self) -> bool:
        return not self.coordinator._closing

    @property
    def native_value(self) -> datetime | None:
        watch = self._controller.cloud_watch
        return None if watch is None else watch.last_checked_at


class ControllerStatusSensor(KohlerControllerEntity, SensorEntity):
    """What the controller believes the shower is doing, from the controller's own data.

    Deliberately **three states, not four: the controller has no concept of "Paused".** That
    is not an omission here, it is absent from the protocol. Across 466 HUB messages in 32
    capture sessions, no attribute key resembling pause, hold, or suspend appears anywhere,
    and per-zone ``status`` takes exactly two values, ``ON`` and ``OFF`` — 264 and 256
    observations. Pause is a GCS concept: bit ``0x40`` of the valve command word. A paused
    session therefore surfaces here as ``Idle``, and the only way to distinguish it is
    ``sensor.anthem_valve_status``, which is on the other device by design.

    Sources, all HUB-native — nothing here reads the valve:

    * **Warming Up** — ``data.showerwarmup`` on ``SHOWER_VALVE_STS``
    * **Water Running** — any zone's ``status`` is ``ON``
    * **Idle** — everything else

    Warm-up outranks running because warm-up *is* running water: all 9 observed warm-up
    messages also had both zones ON, so testing "running" first would mask every one of them.

    Seeded from the ``hub-state`` REST read at setup and on each reconnect, then driven by
    MQTT — the same path as every other controller entity. Without that seed it would read
    ``unknown`` from every restart until the controller next said something, which has been
    as long as 11.9 hours.
    """

    _attr_name = "Status"
    _attr_icon = "mdi:shower"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = CONTROLLER_STATES

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, controller: Controller
    ) -> None:
        super().__init__(coordinator, controller)
        self._attr_unique_id = f"{self._device_id}_status"

    @property
    def available(self) -> bool:
        return super().available and not self._controller.water_link_failed

    @property
    def native_value(self) -> str | None:
        state = self._state
        if state is None:
            return None
        if state.shower_warmup:
            return STATE_WARMING
        if state.is_running:
            return STATE_RUNNING
        return STATE_IDLE

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        state = self._state
        if state is None:
            return {}
        return {
            # Exposed so a stale or never-populated warm-up reads as data rather than as a
            # confident False: None means no message has ever carried the field.
            "shower_warmup": state.shower_warmup,
            "zone_status": {
                number: zone.status for number, zone in sorted(state.zones.items())
            },
            # A standing reminder on the entity itself that this cannot say "Paused".
            "supports_paused": False,
        }


class ControllerZoneTemperatureSensor(KohlerControllerEntity, SensorEntity):
    """Temperature the controller reports for one zone.

    From ``SHOWER_VALVE_STS``, and **only created on a controller-only account** — where a
    valve exists, its own per-zone setpoint is authoritative and this would go stale the
    moment the valve is driven directly.

    Reported in the **account's** unit rather than Celsius: unlike the GCS valve word, which
    is always tenths of a degree Celsius, the controller sends whatever unit the account is
    configured for. Captured values of ``102`` alongside a 38.8 °C valve setpoint confirm it
    is following the Fahrenheit preference.

    ``null`` while the zone is off, which is why this has no ``state_class`` — it is a live
    reading, not a statistic, and gaps are normal rather than missing data.
    """

    _attr_device_class = SensorDeviceClass.TEMPERATURE

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, controller: Controller, zone: int
    ) -> None:
        super().__init__(coordinator, controller)
        self._zone = zone
        self._attr_name = f"Zone {zone} Temperature"
        self._attr_unique_id = f"{self._device_id}_zone_{zone}_temperature"
        fahrenheit = coordinator.temperature_unit.lower().startswith("f")
        self._attr_native_unit_of_measurement = (
            UnitOfTemperature.FAHRENHEIT if fahrenheit else UnitOfTemperature.CELSIUS
        )

    @property
    def available(self) -> bool:
        return super().available and not self._controller.water_link_failed

    @property
    def native_value(self) -> float | None:
        state = self._state
        zone = None if state is None else state.zones.get(self._zone)
        if zone is None or zone.temperature is None:
            return None
        try:
            return float(zone.temperature)
        except (TypeError, ValueError):
            return None


class ValveZoneTemperatureSensor(KohlerValveEntity, SensorEntity):
    """The temperature the valve reports for one zone of a second valve body.

    Read-only, zones 3 and 4 only, created once the valve first reports a second body.
    Unlike the controller's reading this comes from the valve word, which is always Celsius,
    so it is converted to the account's unit at the edge. ``None`` while the zone has no
    word. No ``state_class``: a live reading, not a statistic.
    """

    _attr_device_class = SensorDeviceClass.TEMPERATURE

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve, zone: int
    ) -> None:
        super().__init__(coordinator, valve)
        self._zone = zone
        self._attr_name = f"Zone {zone} Temperature"
        self._attr_unique_id = f"{self._device_id}_zone_{zone}_temperature"
        fahrenheit = coordinator.temperature_unit.lower().startswith("f")
        self._attr_native_unit_of_measurement = (
            UnitOfTemperature.FAHRENHEIT if fahrenheit else UnitOfTemperature.CELSIUS
        )

    @property
    def native_value(self) -> float | None:
        state = self._state
        if state is None:
            return None
        celsius = state.zone_temperature(self._zone)
        if celsius is None:
            return None
        return round(celsius_to_unit(celsius, self.coordinator.temperature_unit), 1)
