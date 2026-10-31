"""The "Water usage" switches: shower water and shower time into Home Assistant's statistics.

**Opt-in, per device, off by default.** Every Anthem Plus controller and every Anthem valve
gets two switches:

* **Water usage** — 2 min 30 s after each shower ends, read this device's usage history once.
* **Water usage daily** — at 00:05 UTC, read it once for the day that just closed.

Both off: no request is ever made. Each read asks for yesterday and today (UTC) and adds the
rise since the totals it last saw (`anthem_plus/usage.py`), so the two switches share one set
of saved totals and cannot count a shower twice. Whatever the per-shower reads missed — a
read that came before Kohler had the shower, a shower while Home Assistant was down — the
next read of either kind picks up.

**Where it goes.** Two external statistics per device, named after it:
`kohler_anthem_plus:water_<device>` (litres, or US gallons on a "Standard" account — the
account's own `water_units`) and `kohler_anthem_plus:shower_time_<device>` (minutes, from
`onDuration`). A per-shower read puts its rise in the hour the shower ended; the daily read
puts a closed day's rise at 23:00 UTC of that day, the finest Kohler keeps being one total
per UTC day. Turning a device's first switch on writes a 0 row so the statistic exists, then
adds the water statistic to the Energy dashboard as an **individual water device** — unless
it is already there, or the water of the other kind of device is there and that device still
has a switch on (a controller and its valve measure the same water; both counting in Energy
would count it twice).

**Turning a device's first switch on reads once at once** to take the starting totals, and
adds nothing. That is why a stretch with both switches off is never counted later as one
lump. A restart reads nothing (owner, 2026-10-30: "Read at next"); the next shower or the next
00:05 does.

⚠️ **The Energy dashboard's settings are Home Assistant's internal API** (`energy.data`), not
one meant for integrations. A release can change it without notice, so the call is guarded:
if it fails, the statistic still works and can be added by hand.

The user guide's *Water usage* section is the user-facing account; `docs/gcs/api.md` has
what was measured about the two endpoints. Home Assistant is imported lazily, inside the
default writers, so this module loads offline with every Home Assistant piece replaced.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from .anthem_plus.usage import (
    GALLONS_PER_LITRE,
    _number,
    day_end_hour,
    fold,
    hour_start,
    next_row,
    parse_usage,
    statistic_slug,
    usage_window,
)
from .const import (
    CONF_WATER_UNITS,
    CONF_WATER_USAGE,
    DOMAIN,
    WATER_USAGE_DAILY_HOUR,
    WATER_USAGE_DAILY_MINUTE,
    WATER_USAGE_READ_DELAY_SECONDS,
    WATER_USAGE_RETRY_SECONDS,
    WATER_USAGE_SEED_DELAY_SECONDS,
    WATER_USAGE_STORE_VERSION,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.storage import Store

    from .coordinator import KohlerAnthemPlusCoordinator

_LOGGER = logging.getLogger(__name__)

PER_SHOWER = "per_shower"
DAILY = "daily"
SWITCHES = (PER_SHOWER, DAILY)

#: The trail name in the Report Log (`journals.note`).
JOURNAL = "water_usage"

UNIT_LITRES = "L"
UNIT_GALLONS = "gal"
UNIT_MINUTES = "min"

# What armed a read. A shower's read and its retry share the "read" timer; the seed and its
# retry, and the daily read and its retry, each have their own, so one never replaces another.
SHOWER, SHOWER_RETRY = "water_off", "water_off_retry"
DAY, DAY_RETRY = "daily", "daily_retry"
SEED, SEED_RETRY = "seed", "seed_retry"
_RETRY = {SHOWER: SHOWER_RETRY, DAY: DAY_RETRY, SEED: SEED_RETRY}
_SLOT = {SHOWER: "read", SHOWER_RETRY: "read", DAY: "daily", DAY_RETRY: "daily", SEED: "seed", SEED_RETRY: "seed"}


def water_usage_store(hass: HomeAssistant, entry_id: str) -> Store:
    """Where an entry's last-read day totals are kept. Also deleted by `async_remove_entry`.

    `{"devices": {device_id: {"volume": {day: L}, "seconds": {day: s}, "unit": "gal"}}}`.
    A device with no `volume` has not taken its starting totals yet.
    """
    from homeassistant.helpers.storage import Store

    return Store(hass, WATER_USAGE_STORE_VERSION, f"{DOMAIN}.water_usage.{entry_id}")


def water_unit(entry_data: dict[str, Any]) -> str:
    """The account's water unit: US gallons for "Standard", as the Konnect app shows it, else litres."""
    return UNIT_GALLONS if (entry_data.get(CONF_WATER_UNITS) or "Standard") == "Standard" else UNIT_LITRES


class UsageStatistic:
    """One external statistic: a running sum, written one hourly row at a time.

    Checked against Home Assistant 2026.10.4's recorder: `mean_type` and `unit_class` must
    both be given (leaving either out breaks in 2026.11), the source must equal the part of
    the id before the colon, and a row must start on the hour. `StatisticMeanType` arrived in
    2025.4 and `unit_class` in 2025.11, which is why `hacs.json` asks for 2025.11.
    """

    def __init__(self, hass: HomeAssistant, statistic_id: str, name: str, unit: str, unit_class: str) -> None:
        self._hass = hass
        self.statistic_id = statistic_id
        self.name = name
        self.unit = unit
        self.unit_class = unit_class
        self._last: dict[str, Any] | None = None
        self._read = False

    async def _async_last(self) -> dict[str, Any] | None:
        """The newest row, read once from the recorder and then kept here."""
        if self._read:
            return self._last
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import get_last_statistics

        rows = await get_instance(self._hass).async_add_executor_job(
            get_last_statistics, self._hass, 1, self.statistic_id, True, {"state", "sum"}
        )
        found = (rows or {}).get(self.statistic_id) or []
        if found:
            row = found[0]
            self._last = {
                "start": datetime.fromtimestamp(row["start"], timezone.utc),
                "state": float(row.get("state") or 0.0),
                "sum": float(row.get("sum") or 0.0),
            }
        self._read = True
        return self._last

    async def async_add(self, hour: datetime, amount: float) -> dict[str, Any]:
        """Add `amount` at `hour` (see `next_row`). Returns the row written."""
        from homeassistant.components.recorder.models import (
            StatisticData,
            StatisticMeanType,
            StatisticMetaData,
        )
        from homeassistant.components.recorder.statistics import async_add_external_statistics

        row = next_row(await self._async_last(), hour, amount)
        metadata = StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=self.name,
            source=DOMAIN,
            statistic_id=self.statistic_id,
            unit_class=self.unit_class,
            unit_of_measurement=self.unit,
        )
        async_add_external_statistics(
            self._hass, metadata, [StatisticData(start=row["start"], state=row["state"], sum=row["sum"])]
        )
        self._last = row
        return row

    async def async_ensure(self, hour: datetime) -> bool:
        """Write a 0 row when the statistic has none, so it exists. True if one was written."""
        if await self._async_last() is not None:
            return False
        await self.async_add(hour, 0.0)
        return True

    async def async_change_unit(self, old: str) -> None:
        """Convert every row already written from `old` into this statistic's unit."""
        from homeassistant.components.recorder.statistics import async_change_statistics_unit

        await async_change_statistics_unit(
            self._hass, self.statistic_id, new_unit_of_measurement=self.unit, old_unit_of_measurement=old
        )
        self._read = False
        self._last = None


async def async_add_to_energy(hass: HomeAssistant, statistic_id: str, counterparts: set[str]) -> str:
    """Add `statistic_id` to the Energy dashboard's individual water devices.

    Returns what happened: "added", "present" (already listed), or "counterpart" (one of
    `counterparts` is listed, and both would count the same water). `async_update` replaces the
    whole list it is given, so the list is read, appended to and written back whole.
    """
    from homeassistant.components.energy.data import EnergyManager, async_get_manager

    manager = await async_get_manager(hass)
    data = manager.data or EnergyManager.default_preferences()
    current = list(data.get("device_consumption_water") or [])
    listed = {item.get("stat_consumption") for item in current}
    if statistic_id in listed:
        return "present"
    if listed & counterparts:
        return "counterpart"
    await manager.async_update({"device_consumption_water": [*current, {"stat_consumption": statistic_id}]})
    return "added"


class DeviceUsage:
    """One controller's or one valve's switches, saved totals, timers and statistics."""

    def __init__(
        self,
        owner: WaterUsage,
        kind: str,
        device_id: str,
        name: str,
        running: Callable[[], bool],
    ) -> None:
        self.owner = owner
        self.kind = kind
        self.device_id = device_id
        self.name = name
        self.running = running
        slug = statistic_slug(device_id)
        self.water = owner.statistic_factory(
            f"{DOMAIN}:water_{slug}", f"{name} water usage", owner.unit, "volume"
        )
        self.time = owner.statistic_factory(
            f"{DOMAIN}:shower_time_{slug}", f"{name} shower time", UNIT_MINUTES, "duration"
        )
        #: Last-read day totals; None until the starting totals have been taken.
        self.volume: dict[str, float] | None = None
        self.seconds: dict[str, float] = {}
        #: The unit the water statistic was last written in, as saved.
        self.saved_unit: str | None = None
        self.was_running = False
        self.timers: dict[str, Callable[[], None]] = {}
        self.pending: dict[str, str] = {}
        # One read at a time: two reads folding against the same saved totals would both
        # count the same rise.
        self.lock = asyncio.Lock()

    def switch(self, which: str) -> bool:
        return bool(((self.owner.options().get(self.device_id)) or {}).get(which, False))

    @property
    def active(self) -> bool:
        return any(self.switch(which) for which in SWITCHES)

    def cancel(self, slot: str | None = None) -> None:
        for key in [slot] if slot else list(self.timers):
            cancel = self.timers.pop(key, None)
            self.pending.pop(key, None)
            if cancel is not None:
                cancel()

    def export(self) -> dict[str, Any]:
        return {"volume": self.volume, "seconds": self.seconds, "unit": self.saved_unit}


class WaterUsage:
    """Every device's water usage on one config entry. Built by the coordinator at setup."""

    def __init__(
        self,
        coordinator: KohlerAnthemPlusCoordinator,
        *,
        store: Any = None,
        call_later: Callable[[float, Callable[[], None]], Callable[[], None]] | None = None,
        track_daily: Callable[[Callable[[Any], None]], Callable[[], None]] | None = None,
        now: Callable[[], datetime] | None = None,
        statistic_factory: Callable[[str, str, str, str], Any] | None = None,
        energy: Callable[[HomeAssistant, str, set[str]], Awaitable[str]] | None = None,
        create_task: Callable[[Awaitable[Any]], Any] | None = None,
    ) -> None:
        self.coordinator = coordinator
        self.hass = coordinator.hass
        self.entry = coordinator.entry
        self.unit = water_unit(self.entry.data)
        self._store = store if store is not None else water_usage_store(self.hass, self.entry.entry_id)
        self._call_later = call_later or self._loop_call_later
        self._track_daily = track_daily or self._ha_track_daily
        self._now = now or (lambda: datetime.now(timezone.utc))
        self.statistic_factory = statistic_factory or (
            lambda statistic_id, name, unit, unit_class: UsageStatistic(self.hass, statistic_id, name, unit, unit_class)
        )
        self._energy = energy or async_add_to_energy
        self._create_task = create_task or (
            lambda coro: self.entry.async_create_background_task(self.hass, coro, "kohler_anthem_plus water usage")
        )
        self.devices: dict[str, DeviceUsage] = {}
        for controller in coordinator.controllers:
            self.devices[controller.device_id] = DeviceUsage(
                self, "hub", controller.device_id, controller.name,
                lambda controller=controller: self._hub_running(controller),
            )
        for valve in coordinator.valves:
            self.devices[valve.device_id] = DeviceUsage(
                self, "valve", valve.device_id, valve.name,
                lambda valve=valve: bool(getattr(valve.gcs_state, "is_running", False)),
            )
        self._remove_listener: Callable[[], None] | None = None
        self._remove_daily: Callable[[], None] | None = None
        self._stopped = False

    # ------------------------------------------------------------------ #
    # Home Assistant's pieces, replaced in the offline tests
    # ------------------------------------------------------------------ #
    def _loop_call_later(self, delay: float, action: Callable[[], None]) -> Callable[[], None]:
        return self.hass.loop.call_later(delay, action).cancel

    def _ha_track_daily(self, action: Callable[[Any], None]) -> Callable[[], None]:
        from homeassistant.core import callback
        from homeassistant.helpers.event import async_track_utc_time_change

        # Marked as a callback, or Home Assistant runs it in an executor thread, where it must
        # not create a task. A bound method cannot carry the mark, hence the wrapper.
        @callback
        def _daily(now: Any) -> None:
            action(now)

        return async_track_utc_time_change(
            self.hass, _daily, hour=WATER_USAGE_DAILY_HOUR, minute=WATER_USAGE_DAILY_MINUTE, second=0
        )

    def _hub_running(self, controller: Any) -> bool:
        """Water on anywhere this controller can see: any valve on the account, or its own view.

        The valve is the authority on water (`Controller.water_is_running` explains why the
        controller's own view misses valve-started showers); the controller's view covers an
        account whose valve is not listed.
        """
        if any(getattr(valve.gcs_state, "is_running", False) for valve in self.coordinator.valves):
            return True
        return controller.water_is_running is True

    # ------------------------------------------------------------------ #
    # Switches
    # ------------------------------------------------------------------ #
    def options(self) -> dict[str, Any]:
        return self.entry.options.get(CONF_WATER_USAGE) or {}

    def is_on(self, device_id: str, which: str) -> bool:
        device = self.devices.get(device_id)
        return device is not None and device.switch(which)

    async def async_set(self, device_id: str, which: str, on: bool) -> None:
        """A switch turned on or off. Saved in the entry's options, read live from there."""
        device = self.devices[device_id]
        was_active = device.active
        options = dict(self.options())
        options[device_id] = {**(options.get(device_id) or {}), which: on}
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, CONF_WATER_USAGE: options}
        )
        self._note("switch", device, switch=which, on=on)
        if on and not was_active:
            # Totals from before the switches went off are a stretch nobody asked to count.
            device.volume, device.seconds = None, {}
            device.was_running = device.running()
            await self._async_save()
            self._create_task(self._async_activate(device))
        elif not device.active:
            device.cancel()
        elif not device.switch(PER_SHOWER):
            device.cancel("read")
        if not device.switch(DAILY):
            device.cancel("daily")
        self._sync()

    async def _async_activate(self, device: DeviceUsage) -> None:
        """A device's first switch on: the statistics exist, Energy lists water, totals taken."""
        hour = hour_start(self._now())
        # Under the read's lock, so a shower read cannot write between the check and the 0 row.
        async with device.lock:
            try:
                wrote = await device.water.async_ensure(hour)
                await device.time.async_ensure(hour)
                device.saved_unit = self.unit
                self._note("statistics_ready", device, created=wrote, water=device.water.statistic_id,
                           time=device.time.statistic_id, unit=self.unit)
            except Exception as err:  # noqa: BLE001 - the read still runs; the next write creates them
                self._note("statistics_failed", device, error=_describe(err))
                _LOGGER.warning("%s: water usage statistics not created yet: %s", device.name, err)
        await self._async_add_to_energy(device)
        await self.async_read(device, SEED)

    async def _async_add_to_energy(self, device: DeviceUsage) -> None:
        # Only a device of the other kind that is still counting blocks the add: one whose
        # switches are off has a statistic that no longer moves, and the new one starts at 0.
        counterparts = {
            other.water.statistic_id
            for other in self.devices.values()
            if other.kind != device.kind and other.active
        }
        try:
            outcome = await self._energy(self.hass, device.water.statistic_id, counterparts)
        except Exception as err:  # noqa: BLE001 - Home Assistant's internal API; never fatal
            self._note("energy_failed", device, error=_describe(err))
            _LOGGER.warning(
                "%s: could not add %s to the Energy dashboard; add it by hand under "
                "individual water devices: %s", device.name, device.water.statistic_id, err,
            )
            return
        self._note("energy", device, outcome=outcome, statistic=device.water.statistic_id)
        if outcome == "counterpart":
            _LOGGER.info(
                "%s: %s not added to the Energy dashboard: the other device's water usage is "
                "already there, and both measure the same water", device.name, device.water.statistic_id,
            )

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    async def async_start(self) -> None:
        """Load the saved totals, convert a changed unit, and arm what the switches ask for."""
        try:
            data = await self._store.async_load() or {}
        except Exception as err:  # noqa: BLE001 - start over rather than fail the integration
            _LOGGER.warning("Water usage totals unreadable, starting over: %s", err)
            data = {}
        saved = data.get("devices") if isinstance(data, dict) else None
        for device_id, device in self.devices.items():
            entry = (saved or {}).get(device_id) or {}
            volume = entry.get("volume")
            device.volume = _days(volume) if isinstance(volume, dict) else None
            device.seconds = _days(entry.get("seconds") or {})
            device.saved_unit = entry.get("unit")
            device.was_running = device.running()
        for device in self.devices.values():
            if device.saved_unit and device.saved_unit != self.unit:
                await self._async_change_unit(device)
            if device.active and device.volume is None:
                self._arm(device, SEED, WATER_USAGE_SEED_DELAY_SECONDS)
        self._sync()
        self._note("started", None, unit=self.unit, on={
            device.device_id: [which for which in SWITCHES if device.switch(which)]
            for device in self.devices.values() if device.active
        })

    async def _async_change_unit(self, device: DeviceUsage) -> None:
        old = device.saved_unit
        try:
            await device.water.async_change_unit(old)
        except Exception as err:  # noqa: BLE001 - e.g. no rows yet; nothing to convert
            self._note("unit_change_failed", device, old=old, new=self.unit, error=_describe(err))
            _LOGGER.debug("%s: water usage unit not changed: %s", device.name, err)
        else:
            self._note("unit_changed", device, old=old, new=self.unit)
            _LOGGER.info("%s: water usage converted from %s to %s", device.name, old, self.unit)
        device.saved_unit = self.unit
        await self._async_save()

    def stop(self) -> None:
        self._stopped = True
        for device in self.devices.values():
            device.cancel()
        if self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None
        if self._remove_daily is not None:
            self._remove_daily()
            self._remove_daily = None

    def _sync(self) -> None:
        """Listen for showers and arm the daily timer only while a switch asks for them."""
        if self._stopped:
            return
        want_listener = any(device.switch(PER_SHOWER) for device in self.devices.values())
        if want_listener and self._remove_listener is None:
            # What each device is doing now: tracked only while listening, so it may be stale.
            for device in self.devices.values():
                device.was_running = device.running()
            self._remove_listener = self.coordinator.async_add_listener(self._on_update)
        elif not want_listener and self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None
        want_daily = any(device.switch(DAILY) for device in self.devices.values())
        if want_daily and self._remove_daily is None:
            self._remove_daily = self._track_daily(self._on_daily)
        elif not want_daily and self._remove_daily is not None:
            self._remove_daily()
            self._remove_daily = None

    # ------------------------------------------------------------------ #
    # Triggers
    # ------------------------------------------------------------------ #
    def _on_update(self) -> None:
        """Valve running → stopped arms a read; water back on before it fires is a pause."""
        for device in self.devices.values():
            running = device.running()
            if running == device.was_running:
                continue
            device.was_running = running
            if not device.switch(PER_SHOWER):
                continue
            if running:
                if device.pending.get("read") == SHOWER:
                    device.cancel("read")
                    self._note("water_on", device, read="cancelled, a pause")
                continue
            self._note("water_off", device, read_in_s=WATER_USAGE_READ_DELAY_SECONDS)
            self._arm(device, SHOWER, WATER_USAGE_READ_DELAY_SECONDS, self._now())

    def _on_daily(self, _now: Any = None) -> None:
        for device in self.devices.values():
            if device.switch(DAILY) and "daily" not in device.timers:
                self._fire(device, DAY, None)

    def _arm(self, device: DeviceUsage, trigger: str, delay: float, off_at: datetime | None = None) -> None:
        if self._stopped:
            return
        slot = _SLOT[trigger]
        device.cancel(slot)
        device.pending[slot] = trigger
        device.timers[slot] = self._call_later(delay, lambda: self._fire(device, trigger, off_at, slot))

    def _fire(self, device: DeviceUsage, trigger: str, off_at: datetime | None, slot: str | None = None) -> None:
        if slot is not None:
            device.timers.pop(slot, None)
            device.pending.pop(slot, None)
        if not self._stopped:
            self._create_task(self.async_read(device, trigger, off_at))

    # ------------------------------------------------------------------ #
    # The read
    # ------------------------------------------------------------------ #
    async def async_read(self, device: DeviceUsage, trigger: str, off_at: datetime | None = None) -> None:
        """One usage read for `device`. `off_at` is when the shower it is for ended."""
        async with device.lock:
            await self._async_read(device, trigger, off_at)

    async def _async_read(self, device: DeviceUsage, trigger: str, off_at: datetime | None) -> None:
        if self._stopped or not device.active:
            return
        requested_at = self._now()
        from_date, to_date = usage_window(requested_at.astimezone(timezone.utc).date())
        try:
            payload = await self.coordinator.client.async_get_usage(device.kind, device.device_id, from_date, to_date)
            totals = parse_usage(payload, device.kind)
            if totals is None:
                raise ValueError("the reply carried no usage list")
        except Exception as err:  # noqa: BLE001 - every failure is logged; a later read catches up
            self._note("read_failed", device, trigger=trigger, error=_describe(err))
            _LOGGER.debug("%s: water usage read failed (%s): %s", device.name, trigger, err)
            retry = _RETRY.get(trigger)
            if retry is not None and _SLOT[retry] not in device.timers:
                self._arm(device, retry, WATER_USAGE_RETRY_SECONDS, off_at)
            return
        volume = {day: litres for day, (litres, _s) in totals.items()}
        seconds = {day: secs for day, (_l, secs) in totals.items()}
        if device.volume is None:
            # The starting totals: everything up to now is history, not something to add.
            device.volume, device.seconds = volume, seconds
            device.cancel("seed")
            await self._async_save()
            self._note("seeded", device, trigger=trigger, totals=totals)
            return
        added_litres, new_volume = fold(device.volume, volume)
        added_seconds, new_seconds = fold(device.seconds, seconds)
        placed = self._placement(trigger, off_at, requested_at)
        rows: dict[str, Any] = {}
        if added_litres:
            # The statistic first and the totals after: a write that fails leaves the totals
            # where they were, so the next read adds these litres instead of losing them.
            factor = GALLONS_PER_LITRE if self.unit == UNIT_GALLONS else 1.0
            try:
                rows["water"] = await self._async_write(device.water, placed, added_litres, factor)
            except Exception as err:  # noqa: BLE001 - logged; the next read retries it
                self._note("statistic_failed", device, trigger=trigger, added_l=sum(added_litres.values()),
                           error=_describe(err))
                _LOGGER.warning("%s: water usage not written; the next read retries it: %s", device.name, err)
                return
            device.saved_unit = self.unit
        if added_seconds:
            # Shower time is the lesser figure: a failure here loses minutes rather than
            # holding back litres that were written, which would count them twice next time.
            try:
                rows["time"] = await self._async_write(device.time, placed, added_seconds, 1 / 60)
            except Exception as err:  # noqa: BLE001
                self._note("statistic_failed", device, trigger=trigger, added_s=sum(added_seconds.values()),
                           error=_describe(err))
                _LOGGER.warning("%s: shower time not written: %s", device.name, err)
        device.volume, device.seconds = new_volume, new_seconds
        await self._async_save()
        self._note(
            "read", device, trigger=trigger, totals=totals,
            added_l=round(sum(added_litres.values()), 3), added_s=round(sum(added_seconds.values()), 3),
            rows={name: {"start": row["start"].isoformat(), "state": row["state"], "sum": row["sum"]}
                  for name, row in rows.items()},
        )

    def _placement(self, trigger: str, off_at: datetime | None, requested_at: datetime) -> Callable[[str], datetime]:
        """Which hour each day's rise goes into.

        A shower's read: the hour the shower ended, whatever day the rise is on — litres that
        arrive late ride with the next shower. Every other read: 23:00 UTC of the day the rise
        belongs to, or this hour if that is still ahead (a shower just after midnight).
        """
        if trigger in (SHOWER, SHOWER_RETRY):
            hour = hour_start(off_at or requested_at)
            return lambda _day: hour
        now_hour = hour_start(requested_at)
        return lambda day: min(day_end_hour(day), now_hour)

    async def _async_write(
        self, statistic: Any, placed: Callable[[str], datetime], added: dict[str, float], factor: float
    ) -> dict[str, Any]:
        """Write each day's rise, oldest first, into the hour `placed` gives it."""
        row: dict[str, Any] = {}
        for day in sorted(added):
            row = await statistic.async_add(placed(day), added[day] * factor)
        return row

    async def _async_save(self) -> None:
        """Save every device's totals. A failure keeps them in memory: nothing is counted twice
        while Home Assistant runs, and only a restart before the next good save could."""
        data = {"devices": {device_id: device.export() for device_id, device in self.devices.items()}}
        try:
            await self._store.async_save(data)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Water usage totals not saved: %s", err)

    def _note(self, event: str, device: DeviceUsage | None, **fields: Any) -> None:
        journals = getattr(self.coordinator, "journals", None)
        if journals is None:
            return
        if device is not None:
            fields = {"device": device.device_id, **fields}
        journals.note(JOURNAL, event, **fields)

    def diagnostics(self) -> dict[str, Any]:
        """For the diagnostics download: switches, statistics and saved totals. No secrets."""
        return {
            device.device_id: {
                "kind": device.kind,
                "switches": {which: device.switch(which) for which in SWITCHES},
                "water_statistic": device.water.statistic_id,
                "time_statistic": device.time.statistic_id,
                "unit": self.unit,
                "volume": device.volume,
                "seconds": device.seconds,
                "pending": dict(device.pending),
            }
            for device in self.devices.values()
        }


def _days(raw: dict[str, Any]) -> dict[str, float]:
    return {str(day): float(value) for day, value in raw.items() if _number(value)}


def _describe(err: BaseException) -> str:
    return f"{type(err).__name__}: {err}"[:300]

