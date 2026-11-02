"""Outlet switches for the Anthem valve.

One switch per outlet, showing state and accepting commands — the same element does both,
like the Konnect app. Because ``is_on`` reads the valve's reported state rather than
remembering what Home Assistant last sent, a switch follows changes from **any** origin:
the app, the physical touchscreen, a preset, or another automation.

Outlets are addressed **per zone**, matching the hardware: a multi-outlet Anthem is
physically two valve bodies joined, and every API surface addresses them separately. That
also removes a whole class of bug — a global "outlet 1-6" numbering has to be split across
zones differently on every model (2+2 on a K-28211, 3+3 on a K-28212), and getting that
split wrong silently operates the wrong outlet.

Turning one on re-sends the complete valve command with that outlet's bit set and every
other outlet in both zones preserved, at whatever the zone's temperature and flow numbers
hold. The valve accepts no partial write.

Switches are **optimistic**: the toggle moves immediately and the reported state corrects it
about a second later when the valve echoes back. Without that, every tap would sit visibly
stuck for the round trip (measured 1.1-2.1 s on real hardware).
"""

from __future__ import annotations

import logging
import os
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from homeassistant.helpers.entity import EntityCategory

from .blip_hold import OnBlipHold
from .const import (
    CONF_RESTART_ON_RUNTIME_CUTOFF,
    CONF_WARMUP_AUTO_RESTORE,
    DOMAIN,
    ENDLESS_SHOWER_NOT_SET_UP,
    ENDLESS_SHOWER_ON,
    WARMUP_AUTO_RESTORE_DELAY_SECONDS,
    WARMUP_AUTO_RESTORE_NO_TARGET,
    WARMUP_AUTO_RESTORE_ON,
    WATER_USAGE_DAILY_HOUR,
    WATER_USAGE_DAILY_MINUTE,
    WATER_USAGE_SHOWER_TIME,
)
from .coordinator import (
    Controller,
    KohlerAnthemPlusCoordinator,
    Valve,
    describe_duration,
)
from .entity import KohlerControllerEntity, KohlerValveEntity
from .light_board import entry as board_entry
from .light_board import switch as board_switch
from .select import OptimisticOptionMixin
from .water_usage import usage_devices

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up a switch per outlet, per zone, when the account has a valve."""
    # A Zigbee board lives in the shared boards entry: its Switch, none of the account's.
    if board_entry.is_board_entry(entry):
        await board_switch.async_setup_entry(hass, entry, async_add_entities)
        return
    coordinator: KohlerAnthemPlusCoordinator = hass.data[DOMAIN][entry.entry_id]
    _async_remove_retired_water_rows(hass, coordinator)
    entities: list[SwitchEntity] = []
    # A valve has a "Water usage" switch only on an account with no controller.
    usage_valves = {device.device_id for kind, device in usage_devices(coordinator) if kind == "valve"}

    # One set per valve. An Anthem Plus controller has no per-outlet command: outlets are
    # chosen by activating a favourite, so a controller-only account gets no outlet
    # switches.
    for valve in coordinator.valves:
        model = valve.model
        entities.append(ShowerSwitch(coordinator, valve))
        entities.append(EndlessShowerSwitch(coordinator, valve))
        entities.append(WarmupAutoRestoreSwitch(coordinator, valve))
        entities.append(ValveReportLogSwitch(coordinator, valve))
        if valve.device_id in usage_valves:
            entities.append(ValveWaterUsageSwitch(coordinator, valve))
        entities.extend(
            ZoneOutletSwitch(coordinator, valve, zone, outlet)
            for zone in model.zones
            for outlet in range(1, model.outlets_in_zone(zone) + 1)
        )
    # One set per controller — each is its own device with its own command surface.
    for controller in coordinator.controllers:
        entities += [
            HubShowerSwitch(coordinator, controller),
            HubSystemSwitch(coordinator, controller),
            ControllerReportLogSwitch(coordinator, controller),
            ControllerWaterUsageSwitch(coordinator, controller),
        ]

    async_add_entities(entities)


def _async_remove_retired_water_rows(hass: HomeAssistant, coordinator: KohlerAnthemPlusCoordinator) -> None:
    """Remove the registry rows of "Water usage" switches that no longer exist.

    Until 2026-11-01 every device had two: the per-shower one, `<device id>_water_usage`, now
    gone everywhere, and the daily one, `<device id>_water_usage_daily`, which is the one
    "Water usage" switch now. A valve on an account with a controller has none
    (`usage_devices`), so its daily row goes too. Left in place, each would come back as an
    unavailable switch that invites a toggle doing nothing. Their statistics are the user's
    to delete; nothing here touches recorder data.

    Looked up by exact unique id, never by suffix, and nothing else is removed. Nothing here
    may stop the platform loading, so a failure is logged and the next row is tried.

    The combo rule is read from this setup's account alone. Should Kohler ever leave the
    controller out of one setup, the valve's switch comes back for that setup and the next
    one removes its row again, with any rename (accepted, owner 2026-11-02; never seen).
    """
    try:
        registry = er.async_get(hass)
        keep = {device.device_id for _kind, device in usage_devices(coordinator)}
        retired = [f"{device.device_id}_water_usage" for device in [*coordinator.controllers, *coordinator.valves]]
        retired += [f"{valve.device_id}_water_usage_daily" for valve in coordinator.valves if valve.device_id not in keep]
    except Exception:  # noqa: BLE001 - the switches must load whatever the registry says
        _LOGGER.warning("Could not look for retired water usage switches", exc_info=True)
        return
    for unique_id in retired:
        try:
            entity_id = registry.async_get_entity_id("switch", DOMAIN, unique_id)
            if entity_id is None:
                continue
            registry.async_remove(entity_id)
            _LOGGER.info("Removed the retired water usage switch %s", entity_id)
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Could not remove the retired water usage switch %s", unique_id, exc_info=True)


class OptimisticSwitchMixin(OptimisticOptionMixin):
    """The dropdowns' hold (``select.OptimisticOptionMixin``), for on and off.

    Until 2026-10-04 these four switches cleared their optimistic position on *any*
    coordinator update. This coordinator pushes one for every message the system sends, so
    a message about something else, or from the other device, dropped the new position
    before the device had confirmed it, and the switch flicked back for a moment. The
    dropdowns had the same fault, fixed 2026-08-21. Now the position holds until the device
    reports it, or ``OPTIMISTIC_GRACE_SECONDS`` passes. A subclass supplies
    ``_device_is_on``.
    """

    @property
    def _device_is_on(self) -> bool | None:
        """What the device itself says, ignoring a position not yet confirmed."""
        raise NotImplementedError

    @property
    def _device_option(self) -> bool | None:  # type: ignore[override]
        return self._device_is_on

    @property
    def is_on(self) -> bool | None:
        if self._optimistic is not None:
            return self._optimistic
        return self._device_is_on

    async def _async_hold(self, target: bool, action) -> None:
        """Show ``target`` at once, run ``action``, and hold it until the device agrees."""
        self._set_optimistic(target)
        try:
            await action
        except Exception:
            # The command failed, so stop showing a position the device never reached.
            self._clear_optimistic()
            raise
        self._arm_optimistic_expiry()


class ShowerSwitch(OptimisticSwitchMixin, KohlerValveEntity, SwitchEntity):
    """Whole-shower stop, as ``switch.anthem_valve_shower``.

    **Off stops the system**, sending mask byte ``0x00`` on both zones while each zone keeps
    its own temperature — see ``async_stop_shower()``.

    It used to *pause* (``0x40``), which showed as "Paused" in the status sensor and reads
    better on a dashboard. That was given up on 2026-08-13 for a concrete reason: **a pause
    is byte-identical to the valve's own run-time cutoff**, which is internally
    ``{preset, action:"Off"}``. With the restart-on-cutoff option on, "Home Assistant stopped
    the shower" and "the valve timed out" were the same event on the wire, separated only by
    a 30 s grace window. Stopping with ``0x00`` makes them different by construction.

    **On runs the default shower from preset 1's stored words** —
    ``Valve.async_start_default_shower()``, one ``solowritesystem``. The valve has no place
    of its own for its default outlets, so they live, with the default temperature and flow,
    in preset 1: a hidden template that the touchscreen and Simple Start on the Konnect app's
    valve card read and send as a plain valve write, never run as a preset. This switch does the same,
    so it neither activates nor writes preset 1, Preset Active stays off while it runs, and
    only the outlets' ``maximumRunTime`` ends it. Change the defaults in the Konnect app and
    the next "on" follows, with no code change.
    """

    _attr_icon = "mdi:shower"
    _attr_name = "Shower"

    def __init__(self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve) -> None:
        super().__init__(coordinator, valve)
        self._attr_unique_id = f"{self._device_id}_shower"

    @property
    def _device_is_on(self) -> bool | None:
        """True while water is actually flowing from any outlet, in either zone."""
        state = self._state
        if state is None or state.valve1 is None:
            return None
        return state.is_running

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self._state
        if state is None or state.valve1 is None:
            return {}
        return {"paused": state.is_paused}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_command(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_command(False)

    async def _async_command(self, target: bool) -> None:
        """Start the default shower, or stop with mask 0x00. Optimistic, like the outlets."""
        await self._async_hold(
            target,
            self._valve.async_start_default_shower()  # DEFAULT:start
            if target
            else self._valve.async_stop_shower(),
        )


class EndlessShowerSwitch(KohlerValveEntity, SwitchEntity):
    """Whether to re-open a zone the valve closed on its own run-time limit.

    **This switch is the only control for the feature.** It began life alongside a
    config-flow checkbox writing the same option; the checkbox was removed 2026-08-22
    (see `config_flow.py`) because a setting buried behind *Configure* is neither visible
    on the device page nor reachable from an automation or a dashboard, and the switch is
    all three.

    **What it does when on:** the valve shuts a zone off once it has been running for
    `maximumRunTime` (15 minutes here, per zone rather than per outlet — see
    `anthem_plus/runtime_cutoff.py`); this re-opens the outlets that were running so the
    shower carries on. It therefore **defeats a manufacturer cutoff, with no limit on
    repeats** — water keeps coming back for as long as somebody leaves it running, and the
    hardware stop is the thing being overridden. That is the owner's deliberate choice; see
    `CONF_RESTART_ON_RUNTIME_CUTOFF` in `const.py`. Every restart is logged at WARNING, and
    every decision, including the declines, goes to the cutoff debug log.

    ⚠️ **On an account with BOTH an Anthem valve and an Anthem Plus controller, the two Max
    Shower Durations must be set to the same value.** They are separate timers on separate
    devices and they signal differently — the valve **pauses** (`0x40`), the controller
    **stops** (`0x00`) — and this feature acts on the pause, because that is the only cut it
    can tell apart from somebody deliberately ending their shower. Measured across five case
    studies (`docs/case_studies/`), the valve fires marginally early and the controller
    marginally late, so with equal durations the valve always cuts first and there is always a
    pause to act on. **If the controller's is shorter, it stops the shower and nothing
    restarts it.** Since 2026-08-22 that mismatch is warned about only on evidence — a
    minute-boundary stop showing the controller preempting the valve (`runtime_cutoff.py`) —
    not nagged unconditionally at toggle or startup: the hub's number is not readable from
    the cloud, so the integration cannot know whether the durations differ until one fires.

    State lives in the config entry's **options**, per valve under `CONF_VALVES`, so the
    setting survives a restart.
    Writing options does not trigger a reload — the key is in `RELOAD_IGNORED_OPTION_KEYS`
    and `_async_update_listener` sees no reloadable difference — and the coordinator reads
    the flag live, so a toggle takes effect on the next message rather than needing a
    restart.
    """

    _attr_name = "Endless Shower"
    _attr_icon = "mdi:timer-refresh-outline"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve) -> None:
        super().__init__(coordinator, valve)
        self._attr_unique_id = f"{self._device_id}_keep_water_running"

    @property
    def available(self) -> bool:
        """A setting, not a reading — usable even before any valve state has arrived."""
        return self.coordinator.last_update_success

    @property
    def is_on(self) -> bool:
        return self._valve.restart_on_runtime_cutoff

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)

    async def _async_set(self, value: bool) -> None:
        self._valve.set_option(CONF_RESTART_ON_RUNTIME_CUTOFF, value)
        if value:
            self._log_enabled_state()
        else:
            _LOGGER.info("Endless Shower disabled")
        # Turning it off clears the Repairs card as well as raising it — an unusable feature
        # nobody has switched on is not a problem worth a card.
        self._valve.async_refresh_setup_issue()
        self.async_write_ha_state()

    def _log_enabled_state(self) -> None:
        """Say plainly, at switch-on, whether this can actually do anything yet.

        Turning it on is not enough: a zone also needs a `maximumRunTime` from at least one
        of its outlets, which arrives only on an unprompted `READ_GCS_OUTLET_CONFIG_CFG` and
        cannot be requested. Until then the switch reads "on" while the feature is inert — a
        silent no-op that is indistinguishable from a broken one, and the exact thing that
        made an early test of this look like nothing was happening.

        Reported by zone, because that is what the valve times, with the outlet detail kept
        alongside since that is the form the valve announces it in.
        """
        waiting = self._valve.zones_awaiting_run_time
        known = self._valve.outlet_run_times

        if not known:
            _LOGGER.warning(ENDLESS_SHOWER_NOT_SET_UP)
            return

        if waiting:
            # Partly armed is reported the same way as not armed at all: from the owner's
            # side the situation and the remedy are identical, and naming the zones that
            # did report would only invite trusting a half-armed feature.
            _LOGGER.warning(ENDLESS_SHOWER_NOT_SET_UP)
            return

        _LOGGER.warning(ENDLESS_SHOWER_ON, describe_duration(known))
        # The "match the durations" nag that used to follow here (and on every start) was
        # removed 2026-08-22 — see the note beside ENDLESS_SHOWER_ON in `coordinator.py`:
        # the mismatch warning is evidence-based now, and fires only when the controller is
        # observed preempting the valve.

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Readiness, visible without going to the log.

        `armed_zones` empty while the switch is on means the feature is on but inert — the
        zone is the unit that matters, since the valve's timer is per zone.
        """
        known = self._valve.outlet_run_times
        return {
            "armed_zones": self._valve.armed_zones,
            "awaiting_run_time_limit_zones": self._valve.zones_awaiting_run_time,
            "armed_outlets": sorted(known),
            "run_time_limits_seconds": {str(k): v for k, v in sorted(known.items())},
            "awaiting_run_time_limit": self._valve.outlets_awaiting_run_time,
        }


class WarmupAutoRestoreSwitch(KohlerValveEntity, SwitchEntity):
    """Put the warmup mode back when something outside Home Assistant turns it off.

    **The problem this exists for.** The valve's warmup mode does not stay where it is put:
    the Anthem Plus hub writes it back to `warmUpDisabled` on every signed-in use of its web
    UI — a constant in the hub's login/UI routine, solved 2026-08-21 after six live
    reproductions in a day. Nothing reachable from outside the hub's firmware prevents it,
    so putting the mode back is the fix that exists. See `docs/gcs/api.md` §3h.

    **What this does.** When warmup goes to `warmUpDisabled` and this integration did not
    cause it — announced by the valve over MQTT, or discovered by the reconnect reseed after
    an MQTT outage (a hub sign-in during one causes exactly that; the reseed path acts since
    2026-08-22) — wait 60 seconds, re-check that it is still disabled, and set the mode back
    to the last enabled one seen on the valve. That target is remembered in the entry
    options, so it survives a restart and reinstates what the fixture actually had — never a
    default, because "all outlets" and "selected outlets" are different fixtures' worth of
    water. With no remembered mode it does nothing and says so.

    ⚠️ **This treats a symptom.** It cannot stop the hub's routine writing the field — that
    is hub firmware — and a restore is a write to Kohler's cloud like any other. It is off by
    default because only installs whose hub web UI gets used ever see the disable; turn it on
    when the reverting is actually bothering you.

    Three things it deliberately will not do:

    * **Undo you.** Choosing `Off` on the Warmup dropdown is a write this integration made,
      and a disable it caused is recognised and ignored. Otherwise `Off` would be unusable.
    * **Fight forever.** If the mode is disabled again after each restore, it stops after five
      consecutive attempts and logs why. A retry loop against something actively rewriting the
      field is not a fix, it is just traffic.
    * **Interrupt a shower.** The write is refused while water is running, mirroring the
      Konnect app. The next disable schedules another attempt.

    State lives in the config entry's options, read live by the coordinator, so a toggle takes
    effect on the next message rather than needing a restart.
    """

    _attr_name = "Warmup Auto-Restore"
    _attr_icon = "mdi:restore-alert"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    # Off unless someone goes looking for it: this is a workaround for a device fault, not a
    # feature of the shower, and an owner who has never seen the mode revert does not need it.
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve) -> None:
        super().__init__(coordinator, valve)
        self._attr_unique_id = f"{self._device_id}_warmup_auto_restore"

    @property
    def available(self) -> bool:
        """A setting, not a reading — usable before any valve state has arrived."""
        return self.coordinator.last_update_success

    @property
    def is_on(self) -> bool:
        return self._valve.warmup_auto_restore

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """What it would restore to, and how long it waits."""
        return {
            "restores_to": self._valve.last_warmup_mode,
            "delay_seconds": WARMUP_AUTO_RESTORE_DELAY_SECONDS,
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)

    async def _async_set(self, value: bool) -> None:
        self._valve.set_option(CONF_WARMUP_AUTO_RESTORE, value)
        if not value:
            self._valve.set_option("warmup_restore_pending", None)
            self._valve._cancel_warmup_restore("auto-restore switched off")
            _LOGGER.info("Warmup Auto-Restore disabled")
        elif self._valve.last_warmup_mode is None:
            # On but inert, which is indistinguishable from broken unless it says so — the
            # same failure mode Endless Shower's readiness logging exists to prevent.
            _LOGGER.warning(WARMUP_AUTO_RESTORE_NO_TARGET)
        else:
            _LOGGER.warning(
                WARMUP_AUTO_RESTORE_ON,
                self._valve.last_warmup_mode,
                WARMUP_AUTO_RESTORE_DELAY_SECONDS,
            )
        self.async_write_ha_state()


class ZoneOutletSwitch(OptimisticSwitchMixin, KohlerValveEntity, SwitchEntity):
    """One outlet within one zone, readable and controllable.

    Entity id is ``switch.anthem_valve_zone_<z>_outlet_<n>``: Home Assistant composes it
    from the device name ("Anthem Valve") and the entity name ("Zone z Outlet n").
    """

    _attr_icon = "mdi:shower-head"

    def __init__(
        self,
        coordinator: KohlerAnthemPlusCoordinator,
        valve: Valve,
        zone: int,
        outlet: int,
    ) -> None:
        super().__init__(coordinator, valve)
        self._zone = zone
        self._outlet = outlet
        self._attr_name = f"Zone {zone} Outlet {outlet}"
        self._attr_unique_id = f"{self._device_id}_zone_{zone}_outlet_{outlet}"

    @property
    def _device_is_on(self) -> bool | None:
        state = self._state
        if state is None or state.zone_word(self._zone) is None:
            return None
        return state.zone_outlets(self._zone)[self._outlet - 1]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The assignment a paused session will resume to.

        A paused valve keeps its outlet bits set while no water flows, so ``is_on`` is off
        and this stays on — the difference between "not running" and "not selected".
        """
        state = self._state
        if state is None or state.zone_word(self._zone) is None:
            return {}
        assigned = state.zone_outlets(self._zone, flowing=False)
        return {"assigned": assigned[self._outlet - 1]}


    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)

    async def _async_set(self, target: bool) -> None:
        await self._async_hold(
            target, self._valve.async_set_zone_outlet(self._zone, self._outlet, target)
        )


class HubShowerSwitch(OptimisticSwitchMixin, KohlerControllerEntity, SwitchEntity):
    """The controller's own shower, via ``valvecontrol {valveOnOff}``.

    **The only bare on/off in the whole system.** It works because the controller stores its
    own default water configuration, so "on" has a meaning without naming a scene. The GCS
    valve has no equivalent — every start there must specify the complete valve state, which
    is why the valve's shower switch sends the default outlets stored in preset 1 instead.

    Off stops **water only**, leaving music, steam, and lighting untouched. For a true
    system-wide stop use the System switch, which calls ``stopall``.

    ``is_on`` follows reported state rather than what we last sent, so a shower started from
    the touchscreen or the app shows up here too.

    **It reports the controller's view only — never the valve's.** A shower driven straight
    at the valve through ``solowritesystem`` — which is every shower Home Assistant starts —
    reaches this switch only if the controller happens to register it, which is unreliable
    (51 of 95 immediately, 12 late, 32 never; preset-driven ones never). That is the
    intended reading, not a gap: the switch shows what the controller knows, and its own
    ``valvecontrol OFF`` can only stop a session the controller is party to. For whether
    water is physically running, read the **Anthem Valve** device's Shower switch and outlet
    sensors, which are authoritative.

    See ``Controller.water_is_running`` for the 2026-08-18 measurement that made this
    the rule.
    """

    _attr_name = "Shower"
    _attr_icon = "mdi:shower"

    @property
    def available(self) -> bool:
        return super().available and not self._controller.water_link_failed

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, controller: Controller
    ) -> None:
        super().__init__(coordinator, controller)
        self._attr_unique_id = f"{self._device_id}_shower"

    @property
    def _device_is_on(self) -> bool | None:
        return self._controller.water_is_running

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)

    async def _async_set(self, target: bool) -> None:
        await self._async_hold(
            target, self.coordinator.async_set_hub_shower(self._controller, target)
        )


class HubSystemSwitch(OptimisticSwitchMixin, KohlerControllerEntity, SwitchEntity):
    """Is anything running **that the controller knows about**, and the one control that
    stops all of it.

    ``is_on`` is true when **any** subsystem is active — water, music, steam, or lighting —
    so it answers "is the shower room doing something" in a single row, with an attribute
    breakdown naming which. Off calls ``stopall``, the only command that idles everything.

    **All four subsystems are the controller's own view, water included.** A shower driven
    at the valve through ``solowritesystem`` is invisible here, because it is invisible to
    the controller — and ``stopall``, this switch's off action, would not stop it either.
    Scoping the switch to what its own off action can reach is the point: it stays honest
    about both. The **Anthem Valve** device owns the question "is water running".

    **The two directions are deliberately asymmetric, and this is the honest part.** There is
    no "start everything" concept: the controller cannot turn on music and steam and water
    from one command, and inventing a meaning would be guesswork. So turning it **on** runs
    the controller's default shower (``valvecontrol ON``) — the nearest thing to "on" the
    hardware offers — while turning it **off** stops every subsystem.

    If that asymmetry is unwanted, the alternative is a read-only binary sensor plus a
    separate stop button. That is arguably cleaner but costs two dashboard rows for what is
    usually one glance and one tap.
    """

    _attr_name = "System"
    _attr_icon = "mdi:power"

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, controller: Controller
    ) -> None:
        super().__init__(coordinator, controller)
        self._attr_unique_id = f"{self._device_id}_system"
        # Stop all, this switch's own off, makes the hub report the lights OFF, ON, OFF
        # within a second. Without this the switch came back on for that moment
        # (owner, 2026-10-13). See `blip_hold`.
        self._light_blip = OnBlipHold(self._handle_coordinator_update)

    @property
    def _subsystems(self) -> dict[str, bool | None]:
        state = self._state
        if state is None:
            return {}
        return {
            # The controller's own outlet arrays, deliberately — not the valve's. Reading
            # the valve here made this switch report sessions the controller had never been
            # told about; see `Controller.water_is_running`.
            "water": self._controller.water_is_running,
            "music": state.music_on,
            "steam": state.steam_on,
            "light": self._light_blip.show(state.light_on),
        }

    @property
    def _device_is_on(self) -> bool | None:
        subsystems = self._subsystems
        if not subsystems:
            return None
        return any(bool(v) for v in subsystems.values())

    @callback
    def _handle_coordinator_update(self) -> None:
        state = self._state
        self._light_blip.feed(self.hass, None if state is None else state.light_on)
        super()._handle_coordinator_update()

    async def async_will_remove_from_hass(self) -> None:
        self._light_blip.cancel()
        await super().async_will_remove_from_hass()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Which subsystems are on, so "System: on" is never a mystery.

        Accessories the controller does not have report ``None`` rather than ``False``: it
        emits STEAM_STS and LIGHT_STS even for hardware that is not installed, so a flat
        False would imply a steam generator that is merely idle.
        """
        return dict(self._subsystems)

    async def async_turn_on(self, **kwargs: Any) -> None:
        # Water only — see the class docstring on why "on" cannot mean everything.
        await self._async_set(
            True, self.coordinator.async_set_hub_shower(self._controller, True)
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False, self.coordinator.async_stop_hub(self._controller))

    async def _async_set(self, target: bool, action) -> None:
        await self._async_hold(target, action)


class _ReportLogSwitch(SwitchEntity):
    """Shared half of the Report Log switch — the one capture a user turns on for a bug.

    **What it is for.** A user who hits a bug — or wants to document a healthy run on
    hardware this integration has never been verified against — flips this on, uses the
    shower, flips it off, and attaches the resulting file to a GitHub issue. The file holds
    every raw MQTT message **and** the integration's own reasoning — the run-time cutoff
    detector's and the warm-up watcher's decision records — interleaved on one clock, so
    one attachment says what arrived and what was made of it (the trails joined the file in
    0.4.1; before that they went only to the author's development capture). **One file per
    switch-on**, and a Home Assistant restart mid-capture appends to the **same** file
    rather than starting a new one, because "it breaks when I restart" is a bug report too.
    Semantics live in `anthem_plus/report_log.py`.

    **One capture, two switches.** The same switch appears on the valve and the controller
    device pages (whichever exist), mirroring the diagnostics buttons — both toggle the one
    underlying capture and always show the same state, refreshed together through
    `async_update_listeners`.

    Files land inside the integration's own folder
    (`custom_components/kohler_anthem_plus/reports/`) — the owner's choice, so reports sit
    with the code they describe. Known consequence, also stated in the folder's README: a
    HACS update or reinstall replaces that folder, so files worth keeping should be moved
    out before updating.
    """

    _attr_name = "Report Log"
    _attr_icon = "mdi:record-rec"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:
        """A tool, not a reading — usable before any device state has arrived."""
        return self.coordinator.last_update_success

    @property
    def is_on(self) -> bool:
        return self.coordinator.report_log_active

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Where the capture is going, visible without shell access."""
        log = self.coordinator.report_log
        path = log.path if log is not None else None
        return {
            "file": os.path.basename(path) if path else None,
            "folder": "custom_components/kohler_anthem_plus/reports",
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_start_report_log()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_stop_report_log()


class ValveReportLogSwitch(_ReportLogSwitch, KohlerValveEntity):
    """The Report Log switch on the Anthem Valve device page."""

    def __init__(self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve) -> None:
        super().__init__(coordinator, valve)
        self._attr_unique_id = f"{self._device_id}_report_log"


class ControllerReportLogSwitch(_ReportLogSwitch, KohlerControllerEntity):
    """The Report Log switch on the Anthem Plus device page."""

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, controller: Controller
    ) -> None:
        super().__init__(coordinator, controller)
        self._attr_unique_id = f"{self._device_id}_report_log"


class _WaterUsageSwitch(SwitchEntity):
    """A device's "Water usage" switch. Off by default; see `water_usage.py`.

    On: at 00:05 UTC every closed UTC day after the statistic's newest row is written whole,
    and the first time, with the statistic empty, the device's whole history is imported. The
    device's water goes into its statistic (shower time is off, `WATER_USAGE_SHOWER_TIME`), and
    is added to the Energy dashboard when turned on. Off: no request is made. A controller always has one; a
    valve only on an account with no controller (`usage_devices`).

    The state lives in the entry's options (`CONF_WATER_USAGE`), reload-ignored, so a toggle
    takes effect at once and survives a restart.
    """

    _attr_entity_category = EntityCategory.CONFIG

    def _setup(self) -> None:
        self._attr_name = "Water usage"
        self._attr_icon = "mdi:water"
        # The daily switch's unique id, so the existing entity keeps its row and entity id.
        self._attr_unique_id = f"{self._device_id}_water_usage_daily"

    @property
    def available(self) -> bool:
        """A setting, not a reading — usable before any device state has arrived."""
        return self.coordinator.last_update_success and self.coordinator.water_usage is not None

    @property
    def is_on(self) -> bool:
        usage = self.coordinator.water_usage
        return usage is not None and usage.is_on(self._device_id)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Where the numbers go and when they are read, visible without the docs."""
        usage = self.coordinator.water_usage
        device = None if usage is None else usage.devices.get(self._device_id)
        if device is None:
            return {}
        daily = f"{WATER_USAGE_DAILY_HOUR:02d}:{WATER_USAGE_DAILY_MINUTE:02d} UTC"
        attrs: dict[str, Any] = {
            "reads": f"{daily}, every closed day; the whole history when first turned on",
            "water_statistic": device.track.water.statistic_id,
            "unit": device.track.water.unit,
        }
        if WATER_USAGE_SHOWER_TIME:
            attrs["shower_time_statistic"] = device.track.time.statistic_id
        return attrs

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.water_usage.async_set(self._device_id, True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.water_usage.async_set(self._device_id, False)
        self.async_write_ha_state()


class ValveWaterUsageSwitch(_WaterUsageSwitch, KohlerValveEntity):
    """The "Water usage" switch on the Anthem Valve device page: reads `gcs-usage`. Only on an
    account with no controller."""

    def __init__(self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve) -> None:
        super().__init__(coordinator, valve)
        self._setup()


class ControllerWaterUsageSwitch(_WaterUsageSwitch, KohlerControllerEntity):
    """The "Water usage" switch on the Anthem Plus device page: reads `hub-usage`."""

    def __init__(self, coordinator: KohlerAnthemPlusCoordinator, controller: Controller) -> None:
        super().__init__(coordinator, controller)
        self._setup()
