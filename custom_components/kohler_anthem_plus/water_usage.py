"""The "Water usage" switch: shower water into Home Assistant's statistics.

**Opt-in, per device, off by default.** Every Anthem Plus controller gets one **Water usage**
switch. An Anthem valve gets one only on an account with no controller: with a controller on
the account, the controller's history already counts the valve's water (owner, 2026-11-01:
"for combo user, only shows water usage inside hub"), so `usage_devices` lists the controllers
alone. Two valves on an account with no controller are two devices with a statistic each.
Off: no request is ever made.

**Each closed UTC day is written whole**, exactly as Kohler reports it, one row at noon UTC of
that day, 0 included (owner, 2026-10-31: "the daily read must report the closed day as is").
Today's partial day is never written. At 00:05 UTC every day after the statistic's own newest
row is read, with no cap (owner, 2026-11-01: "There's no need to limit to 14 days"). The
newest row is read fresh each time, since the owner may delete rows while Home Assistant runs.
A day the reply leaves out, or a write that fails, stops that statistic there; one retry five
minutes later, or the next day's read, asks for it again. A hole between older rows is not
looked for: to fill one, delete the statistic and the switch refills it.

**The last 7 written days are re-checked** on every read (`WATER_USAGE_RECHECK_DAYS`; owner,
2026-11-21: "We need to add the safe guard", "Yes, 7 days"). The same request starts at the
7th day up to the newest row, and each of those rows is compared with Kohler's number for its
day. From the first that differs, that row and every row after it are written again, with
Kohler's numbers and the running total shifted, in one write: Home Assistant updates a row
written again at the same hour rather than adding one. A day Kohler now reports lower is
corrected too, so the statistic stays the day as Kohler reports it. A re-checked day the reply
leaves out keeps its amount. A row not at noon UTC is never rewritten, and nothing before it is
re-checked. Older days are never read again.

**The whole history when the statistic is empty.** One `Interval=Month` read from
`WATER_USAGE_IMPORT_FROM` (2022-01-01) to today finds the first month with water; the days
from the first of that month are then read in chunks of at most `WATER_USAGE_CHUNK_DAYS`,
oldest first, each written as it arrives. The first row is the first day with water (owner,
2026-11-01: "Only first day with water"); from there every day is written, 0 included. A
Month reply with no water at all writes nothing into the empty statistic and is not retried;
the next 00:05 read asks again. The other statistic, if it has rows, is caught up all the same.

**Where it goes.** An external statistic per device, named after it:
`kohler_anthem_plus:water_daily_<device>` — the id and name the daily switch has always had,
so the statistic and the Energy entry carry on. Water
is in litres, or US gallons on a "Standard" account (the account's own `water_units`), and
keeps the unit it was first written in: the recorder converts only its own statistics, never
an integration's, so a changed account unit is not followed until the statistic is deleted
and imported again. Turning the switch on adds its water statistic to the Energy dashboard as
an **individual water device**, unless it is already there.

**Shower time is off** (`WATER_USAGE_SHOWER_TIME`; owner, 2026-11-02: no time statistic without
a place to show it, as Energy shows water). The code is kept: on, a second statistic,
`…:shower_time_daily_<device>` in minutes from `onDuration`, is planned and written beside the
water, each on its own.

**Turning the switch on reads at once**, except between 00:00 and 00:05 UTC, when it leaves
the read to the 00:05 one. A restart reads nothing (owner, 2026-10-30: "Read at next"); the
next 00:05 does.

**What the journal records** (`water_usage`, in the Report Log): every switch change, the
import's month read, each day `request` as it goes out, and each chunk `filled` with Kohler's
raw reply and every statistics row written, with the statistic's id and unit; a re-check that
rewrote rows is `corrected` (each changed day's old and new amount), one that could not compare
a day is `recheck_skipped`. Times are UTC.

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
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from .anthem_plus.usage import (
    GALLONS_PER_LITRE,
    RECHECK_TOLERANCE,
    chunks,
    day_noon,
    days_between,
    first_difference,
    first_month_with_water,
    parse_months,
    parse_usage,
    recheck_start,
    rows_for,
    rows_from,
    statistic_slug,
)
from .const import (
    CONF_WATER_UNITS,
    CONF_WATER_USAGE,
    DOMAIN,
    WATER_USAGE_CHUNK_DAYS,
    WATER_USAGE_DAILY_HOUR,
    WATER_USAGE_DAILY_MINUTE,
    WATER_USAGE_IMPORT_FROM,
    WATER_USAGE_RECHECK_DAYS,
    WATER_USAGE_RETRY_SECONDS,
    WATER_USAGE_SHOWER_TIME,
    WATER_USAGE_STORE_VERSION,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.storage import Store

    from .coordinator import KohlerAnthemPlusCoordinator

_LOGGER = logging.getLogger(__name__)

#: The switch's key in the device's options entry: `{device_id: {"daily": bool}}`.
DAILY = "daily"

#: The trail name in the Report Log (`journals.note`).
JOURNAL = "water_usage"

UNIT_LITRES = "L"
UNIT_GALLONS = "gal"
UNIT_MINUTES = "min"

# What armed a read: the 00:05 UTC read and the read when the switch is turned on, each with
# its retry. Each pair has its own timer, so one never replaces the other.
DAY, DAY_RETRY = "daily", "daily_retry"
FILL, FILL_RETRY = "daily_on", "daily_on_retry"
_RETRY = {DAY: DAY_RETRY, FILL: FILL_RETRY}
_SLOT = {DAY: "daily", DAY_RETRY: "daily", FILL: "fill", FILL_RETRY: "fill"}

#: The statistics a device writes, by the name the plan and the journal use. Shower time is
#: off (`WATER_USAGE_SHOWER_TIME`): its statistic is named but never written.
_STATISTICS = ("water", "time") if WATER_USAGE_SHOWER_TIME else ("water",)


def usage_devices(coordinator: Any) -> list[tuple[str, Any]]:
    """The devices that get a "Water usage" switch, as `(kind, device)`.

    Every controller (`"hub"`). Valves (`"valve"`) only on an account with no controller: the
    controller's history counts the valve's water too (owner, 2026-11-01). `WaterUsage` and
    `switch.py` both build from this, so the switches and the counts never disagree.
    """
    devices: list[tuple[str, Any]] = [("hub", controller) for controller in coordinator.controllers]
    if not coordinator.controllers:  # WATER:combo
        devices += [("valve", valve) for valve in coordinator.valves]
    return devices


def water_usage_store(hass: HomeAssistant, entry_id: str) -> Store:
    """Where an entry's water usage state is kept. Also deleted by `async_remove_entry`.

    `{"devices": {device_id: {"daily": {"unit": "gal"}}}}`: the unit each device's water
    statistic was last written in, which it keeps while it has rows (`WaterUsage._async_plan`).
    """
    from homeassistant.helpers.storage import Store

    return Store(hass, WATER_USAGE_STORE_VERSION, f"{DOMAIN}.water_usage.{entry_id}")


def water_unit(entry_data: dict[str, Any]) -> str:
    """The account's water unit: US gallons for "Standard", as the Konnect app shows it, else litres."""
    return UNIT_GALLONS if (entry_data.get(CONF_WATER_UNITS) or "Standard") == "Standard" else UNIT_LITRES


class UsageStatistic:
    """One external statistic: a running sum of hourly rows.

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
            self._last = _row(row)
        self._read = True
        return self._last

    async def async_rows(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """The hourly rows from `start` up to, not including, `end`, oldest first, read fresh.

        What a read re-checks against Kohler's reply: the last written days.
        """
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import statistics_during_period

        found = await get_instance(self._hass).async_add_executor_job(
            statistics_during_period, self._hass, start, end, {self.statistic_id}, "hour", None, {"state", "sum"}
        )
        return [_row(row) for row in (found or {}).get(self.statistic_id) or []]

    async def async_newest(self) -> dict[str, Any] | None:
        """The newest row, read fresh from the recorder rather than from what is kept here.

        The switch finds its missing days from it: the owner may delete rows, or the whole
        statistic, in Settings → Tools → Statistics while Home Assistant runs.
        """
        self._read, self._last = False, None
        return await self._async_last()

    def _write(self, rows: list[dict[str, Any]]) -> None:
        """One `async_add_external_statistics` call for `rows`."""
        from homeassistant.components.recorder.models import (
            StatisticData,
            StatisticMeanType,
            StatisticMetaData,
        )
        from homeassistant.components.recorder.statistics import async_add_external_statistics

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
            self._hass,
            metadata,
            [StatisticData(start=row["start"], state=row["state"], sum=row["sum"]) for row in rows],
        )

    async def async_add_rows(self, points: list[tuple[datetime, float]]) -> list[dict[str, Any]]:
        """Add each `(hour, amount)` in turn, in one write (see `rows_for`). Returns the rows.

        A chunk of days is one call, so an import of months is a handful of writes, not one
        per day. Nothing is written for no points.
        """
        if not points:
            return []
        rows = rows_for(await self._async_last(), points)
        self._write(rows)
        self._last = rows[-1]
        return rows

    async def async_write_rows(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Write `rows` as given, in one write; a row at an hour that has one replaces it.

        A re-check's rewrite: the rows from the first day that differs, their sums already
        built (`rows_from`), then any new days. The newest of them is the newest row after.
        """
        if not rows:
            return []
        self._write(rows)
        self._last, self._read = rows[-1], True
        return rows


async def async_add_to_energy(hass: HomeAssistant, statistic_id: str) -> str:
    """Add `statistic_id` to the Energy dashboard's individual water devices.

    Returns what happened: "added", or "present" (already listed). `async_update` replaces the
    whole list it is given, so the list is read, appended to and written back whole. Only one
    device's water can count the same water: on a combo account only the controller has a
    switch (`usage_devices`).
    """
    from homeassistant.components.energy.data import EnergyManager, async_get_manager

    manager = await async_get_manager(hass)
    data = manager.data or EnergyManager.default_preferences()
    current = list(data.get("device_consumption_water") or [])
    listed = {item.get("stat_consumption") for item in current}
    if statistic_id in listed:
        return "present"
    await manager.async_update({"device_consumption_water": [*current, {"stat_consumption": statistic_id}]})
    return "added"


class Track:
    """A device's count: its two statistics and the unit the water was last written in.

    The water statistic's `unit` is the account's until `_async_plan` finds rows; then it is
    the saved one, so rows are never relabelled.
    """

    def __init__(self, owner: WaterUsage, device_id: str, name: str) -> None:
        slug = statistic_slug(device_id)
        # "daily" in the ids and names, as the daily switch always had them: the house's rows,
        # its Energy entry and its dashboards point at these.
        self.water = owner.statistic_factory(
            f"{DOMAIN}:water_daily_{slug}", f"{name} water usage daily", owner.unit, "volume"
        )
        self.time = owner.statistic_factory(
            f"{DOMAIN}:shower_time_daily_{slug}", f"{name} shower time daily", UNIT_MINUTES, "duration"
        )
        #: The unit the water statistic was last written in, as saved.
        self.saved_unit: str | None = None

    def statistic(self, name: str) -> Any:
        return self.water if name == "water" else self.time

    def load(self, saved: dict[str, Any]) -> None:
        unit = saved.get("unit")
        self.saved_unit = unit if unit in (UNIT_LITRES, UNIT_GALLONS) else None
        if self.saved_unit:
            self.water.unit = self.saved_unit

    def export(self) -> dict[str, Any]:
        return {"unit": self.saved_unit}


class DeviceUsage:
    """One controller's or one valve's switch, count, timers and statistics."""

    def __init__(self, owner: WaterUsage, kind: str, device_id: str, name: str) -> None:
        self.owner = owner
        self.kind = kind
        self.device_id = device_id
        self.name = name
        self.track = Track(owner, device_id, name)
        self.timers: dict[str, Callable[[], None]] = {}
        self.pending: dict[str, str] = {}
        # One read at a time: two reads planning from the same newest row would both write
        # the same days.
        self.lock = asyncio.Lock()

    def switch(self) -> bool:
        """The switch's state, read live from the entry's options (`["daily"]` only)."""
        return bool(((self.owner.options().get(self.device_id)) or {}).get(DAILY, False))

    def cancel(self, slot: str | None = None) -> None:
        for key in [slot] if slot else list(self.timers):
            cancel = self.timers.pop(key, None)
            self.pending.pop(key, None)
            if cancel is not None:
                cancel()

    def export(self) -> dict[str, Any]:
        return {DAILY: self.track.export()}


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
        energy: Callable[[HomeAssistant, str], Awaitable[str]] | None = None,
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
        self.devices: dict[str, DeviceUsage] = {
            device.device_id: DeviceUsage(self, kind, device.device_id, device.name)
            for kind, device in usage_devices(coordinator)
        }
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

    # ------------------------------------------------------------------ #
    # The switch
    # ------------------------------------------------------------------ #
    def options(self) -> dict[str, Any]:
        return self.entry.options.get(CONF_WATER_USAGE) or {}

    def is_on(self, device_id: str) -> bool:
        device = self.devices.get(device_id)
        return device is not None and device.switch()

    async def async_set(self, device_id: str, on: bool) -> None:
        """The switch turned on or off. Saved in the entry's options, read live from there.

        The device's options entry holds only `{"daily": on}`. A device with no switch raises `KeyError`.
        """
        device = self.devices[device_id]
        was_on = device.switch()
        options = dict(self.options())
        options[device_id] = {DAILY: on}
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, CONF_WATER_USAGE: options}
        )
        self._note("switch", device, on=on)
        if on and not was_on:
            # Whole days only, so a stretch while it was off is filled like any missing days;
            # an empty statistic imports the whole history.
            self._create_task(self.async_read(device, FILL))
        if not on:
            device.cancel()
        self._sync()

    async def _async_prepare(self, device: DeviceUsage) -> None:
        """The switch's first read: the Energy dashboard lists its water."""
        statistic_id = device.track.water.statistic_id
        try:
            outcome = await self._energy(self.hass, statistic_id)
        except Exception as err:  # noqa: BLE001 - Home Assistant's internal API; never fatal
            self._note("energy_failed", device, error=_describe(err))
            _LOGGER.warning(
                "%s: could not add %s to the Energy dashboard; add it by hand under "
                "individual water devices: %s", device.name, statistic_id, err,
            )
            return
        self._note("energy", device, outcome=outcome, statistic=statistic_id)

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    async def async_start(self) -> None:
        """Load the saved units and arm the 00:05 read if a switch is on.

        Nothing is read here (owner, 2026-10-30: "Read at next"). A saved unit that is not the
        account's is kept and noted: the recorder will not convert an integration's statistic
        (its `change_statistics_unit` refuses any source but its own), and relabelling the rows
        would mix gallons and litres in one sum (owner, 2026-11-02: freeze once it has rows).
        """
        try:
            data = await self._store.async_load() or {}
        except Exception as err:  # noqa: BLE001 - start over rather than fail the integration
            _LOGGER.warning("Water usage state unreadable, starting over: %s", err)
            data = {}
        saved = data.get("devices") if isinstance(data, dict) else None
        for device_id, device in self.devices.items():
            entry = (saved or {}).get(device_id) if isinstance(saved, dict) else None
            daily = entry.get(DAILY) if isinstance(entry, dict) else None
            device.track.load(daily if isinstance(daily, dict) else {})
        for device in self.devices.values():
            if device.track.saved_unit and device.track.saved_unit != self.unit:
                self._note("unit_kept", device, unit=device.track.saved_unit, account=self.unit)
                _LOGGER.info(
                    "%s: the Konnect account now uses %s; %s keeps %s while it has rows. Delete it "
                    "to import it again in %s",
                    device.name, self.unit, device.track.water.statistic_id, device.track.saved_unit, self.unit,
                )
        self._sync()
        self._note("started", None, unit=self.unit,
                   on=[device.device_id for device in self.devices.values() if device.switch()])

    def stop(self) -> None:
        self._stopped = True
        for device in self.devices.values():
            device.cancel()
        if self._remove_daily is not None:
            self._remove_daily()
            self._remove_daily = None

    def _sync(self) -> None:
        """Arm the 00:05 UTC timer only while a switch is on."""
        if self._stopped:
            return
        want_daily = any(device.switch() for device in self.devices.values())
        if want_daily and self._remove_daily is None:
            self._remove_daily = self._track_daily(self._on_daily)
        elif not want_daily and self._remove_daily is not None:
            self._remove_daily()
            self._remove_daily = None

    # ------------------------------------------------------------------ #
    # Triggers
    # ------------------------------------------------------------------ #
    def _on_daily(self, _now: Any = None) -> None:
        """00:05 UTC: one read per device that is on. A retry still pending skips it."""
        for device in self.devices.values():
            if device.switch() and _SLOT[DAY] not in device.timers:
                self._fire(device, DAY)

    def _arm(self, device: DeviceUsage, trigger: str, delay: float) -> None:
        if self._stopped:
            return
        slot = _SLOT[trigger]
        device.cancel(slot)
        device.pending[slot] = trigger
        device.timers[slot] = self._call_later(delay, lambda: self._fire(device, trigger, slot))

    def _fire(self, device: DeviceUsage, trigger: str, slot: str | None = None) -> None:
        if slot is not None:
            device.timers.pop(slot, None)
            device.pending.pop(slot, None)
        if not self._stopped:
            self._create_task(self.async_read(device, trigger))

    # ------------------------------------------------------------------ #
    # The read
    # ------------------------------------------------------------------ #
    async def async_read(self, device: DeviceUsage, trigger: str) -> None:
        """One read for `device`: plan, import if a statistic is empty, then the days in chunks."""
        async with device.lock:
            await self._async_read(device, trigger)

    async def _async_read(self, device: DeviceUsage, trigger: str) -> None:
        if self._stopped or not device.switch():
            return
        if trigger == FILL:
            # Under the read's lock, before anything is written.
            await self._async_prepare(device)
        requested_at = self._now()
        if trigger in (FILL, FILL_RETRY) and _before_daily_read(requested_at):
            # Turned on in the minutes before 00:05 UTC: yesterday may not be whole yet (the
            # controller files a shower about 2 minutes after water off), and a read now would
            # plan other days than the 00:05 read seconds later. If the recorder had not saved
            # this one's rows by then, that read would start its running sum again from the
            # wrong row. So the 00:05 read does it all.
            self._note("fill_waits", device, trigger=trigger, until="00:05 UTC")
            return
        today = requested_at.astimezone(timezone.utc).date()
        yesterday = today - timedelta(days=1)
        try:
            plan = await self._async_plan(device.track)
        except Exception as err:  # noqa: BLE001 - the recorder could not say; the retry asks again
            self._read_failed(device, trigger, requested_at, err, None, stage="statistics")
            return
        for name in _STATISTICS:
            if plan[name]["off_noon"]:
                self._note("recheck_skipped", device, trigger=trigger, statistic=name, days=plan[name]["off_noon"],
                           reason="a row not at noon UTC is not rewritten, nor anything before it")
        if any(plan[name]["start"] is None for name in _STATISTICS):
            if not await self._async_import_start(device, trigger, plan, today, requested_at):
                return
        for name in _STATISTICS:
            if plan[name]["start"] is not None:  # an empty statistic with no water stays empty
                plan[name]["days"] = days_between(plan[name]["start"], yesterday)
        wanted = [name for name in _STATISTICS if plan[name]["days"] or plan[name]["recheck"]]
        if not wanted:
            self._note("up_to_date", device, trigger=trigger, plan=_plan_summary(plan))
            return
        first = min(_row_day(plan[name]["recheck"][0]) if plan[name]["recheck"] else plan[name]["start"]
                    for name in wanted)
        await self._async_chunks(device, trigger, plan, chunks(first, today, WATER_USAGE_CHUNK_DAYS), requested_at)

    async def _async_plan(self, track: Track) -> dict[str, dict[str, Any]]:
        """Where each statistic starts, from its own newest row, read fresh.

        Rows → the day after the newest. No rows → `start` None: the import decides it. Each
        statistic is planned on its own, so a shower time that failed to write is caught up
        without writing the water again.

        `recheck` is the rows of the last `WATER_USAGE_RECHECK_DAYS` days up to the newest,
        oldest first, read fresh: the rows this read compares with Kohler's reply. Only rows at
        noon UTC, and only those after the newest row that is not (`off_noon` lists their
        days): a rewrite from before such a row would leave its running total behind.

        The water's unit is settled here: the saved one while it has rows, else the account's,
        so a statistic the owner deleted is imported again in the account's unit.
        """
        plan: dict[str, dict[str, Any]] = {}
        for name in _STATISTICS:
            statistic = track.statistic(name)
            last = await statistic.async_newest()
            newest = _row_day(last) if last else None
            recheck: list[dict[str, Any]] = []
            off_noon: list[str] = []
            if last:
                window = day_noon(recheck_start(newest, WATER_USAGE_RECHECK_DAYS).isoformat())
                for row in await statistic.async_rows(window, last["start"] + timedelta(hours=1)):
                    day = _row_day(row)
                    if row["start"] == day_noon(day.isoformat()):
                        recheck.append(row)
                    else:
                        off_noon.append(day.isoformat())
                        recheck = []
            plan[name] = {
                "newest": newest,
                "start": newest + timedelta(days=1) if newest else None,
                "importing": False,
                "days": [],
                "recheck": recheck,
                "off_noon": off_noon,
            }
        track.water.unit = (track.saved_unit or self.unit) if plan["water"]["newest"] else self.unit
        return plan

    async def _async_import_start(
        self, device: DeviceUsage, trigger: str, plan: dict[str, dict[str, Any]], today: date,
        requested_at: datetime,
    ) -> bool:
        """One month read for the statistics with no rows: they start on the first of the
        first month with water. False when the read ends here: a failure, or no water ever
        with nothing else to catch up. With no water, a statistic that has rows is still
        caught up (owner, 2026-11-02: "Carry on"); the empty one keeps no start."""
        empty = [name for name in _STATISTICS if plan[name]["start"] is None]
        to_date = today.isoformat()
        payload: Any = None
        try:
            payload = await self.coordinator.client.async_get_usage(
                device.kind, device.device_id, WATER_USAGE_IMPORT_FROM, to_date, interval="Month"
            )
            months = parse_months(payload, device.kind)
            if months is None:
                raise ValueError("the reply carried no usage list")
        except Exception as err:  # noqa: BLE001 - logged; the retry asks again
            self._read_failed(device, trigger, requested_at, err, payload, stage="import",
                              interval="Month", from_date=WATER_USAGE_IMPORT_FROM, to_date=to_date)
            return False
        first_month = first_month_with_water(months)
        heard = {"interval": "Month", "from_date": WATER_USAGE_IMPORT_FROM, "to_date": to_date,
                 "requested_at": _iso(requested_at), "answered_in_s": self._since(requested_at),
                 "reply": _reply(payload)}
        if first_month is None:
            # Never any water, or Kohler has none: not a failure, so no retry. A 0 row now
            # would read as days written; the next 00:05 read asks again.
            self._note("no_history", device, trigger=trigger, statistics=empty, **heard)
            return len(empty) < len(_STATISTICS)
        start = date.fromisoformat(f"{first_month}-01")
        for name in empty:
            plan[name]["start"] = start
            plan[name]["importing"] = True
        self._note("import", device, trigger=trigger, first_month=first_month, statistics=empty,
                   **{"from": start.isoformat()}, **heard)
        return True

    async def _async_chunks(
        self, device: DeviceUsage, trigger: str, plan: dict[str, dict[str, Any]],
        ranges: list[tuple[str, str]], requested_at: datetime,
    ) -> None:
        """Request each chunk oldest first and write it as it arrives.

        A failed request, a day the reply leaves out, or a failed write arms the one retry;
        what was written before stays, and the retry plans from the new newest row. The
        re-checked rows in a chunk are compared first (`_recheck`); a difference rewrites them
        from there, and the chunk's new days follow in the same write.
        """
        track = device.track
        wanted = {name: set(plan[name]["days"]) for name in _STATISTICS}
        held = {name: plan[name]["recheck"] for name in _STATISTICS}
        # Importing and no row yet: zero days are skipped until the first day with water.
        waiting = {name: plan[name]["importing"] for name in _STATISTICS}
        stopped: dict[str, Any] = {}
        wrote = False
        retry = False
        for number, (from_date, to_date) in enumerate(ranges, 1):
            if self._stopped or not device.switch():
                break  # off or unloaded mid-import: no more requests, no retry; what was written stays
            chunk = f"{number}/{len(ranges)}"
            days = days_between(date.fromisoformat(from_date), date.fromisoformat(to_date))
            targets = [name for name in _STATISTICS if name not in stopped
                       and (wanted[name] & set(days) or any(_row_day(row).isoformat() in days for row in held[name]))]
            if not targets:
                continue
            self._note("request", device, trigger=trigger, interval="Day", from_date=from_date, to_date=to_date,
                       chunk=chunk, plan=_plan_summary(plan), **{"for": targets})
            chunk_at = self._now()
            payload: Any = None
            try:
                payload = await self.coordinator.client.async_get_usage(
                    device.kind, device.device_id, from_date, to_date, interval="Day"
                )
                totals = parse_usage(payload, device.kind)
                if totals is None:
                    raise ValueError("the reply carried no usage list")
            except Exception as err:  # noqa: BLE001 - logged; the retry continues from the newest row
                self._read_failed(device, trigger, chunk_at, err, payload, chunk=chunk,
                                  interval="Day", from_date=from_date, to_date=to_date)
                break  # `_read_failed` armed the retry
            rows: dict[str, list[dict[str, Any]]] = {}
            chunk_stopped: dict[str, Any] = {}
            for name in targets:
                scale = _water_factor(track.water.unit) if name == "water" else 1 / 60
                index = 0 if name == "water" else 1
                points: list[tuple[datetime, float]] = []
                for day in days:
                    if day not in wanted[name]:
                        continue
                    if day not in totals:
                        chunk_stopped[name] = {"day": day, "error": "the reply left this day out"}
                        break
                    if waiting[name] and totals[day][0] == 0:  # WATER:import-start
                        continue
                    waiting[name] = False
                    points.append((day_noon(day), totals[day][index] * scale))
                rewrite, changes = self._recheck(device, trigger, name, held[name], days, totals, scale, index)
                if rewrite or points:
                    statistic = track.statistic(name)
                    try:
                        if rewrite:
                            written = await statistic.async_write_rows([*rewrite, *rows_for(rewrite[-1], points)])
                        else:
                            written = await statistic.async_add_rows(points)
                    except Exception as err:  # noqa: BLE001 - logged; the retry or the next read writes it
                        first_day = (rewrite[0]["start"] if rewrite else points[0][0]).date().isoformat()
                        chunk_stopped[name] = {"day": first_day, "error": _describe(err)}
                        _LOGGER.warning("%s: %s from %s not written; the next read retries it: %s",
                                        device.name, name, first_day, err)
                        written = []
                    if written and not wrote:
                        # Saved with the first rows, not after the loop: a cancellation (unload, HA
                        # stop) between chunks must not leave rows without their unit, or a later
                        # Metric switch would write litres into a gallons statistic (review 2026-11-30).
                        wrote = True
                        track.saved_unit = track.water.unit
                        await self._async_save()
                    if written and rewrite:
                        # Later chunks compare against, and build on, the rows as now written.
                        held[name] = [*held[name][: len(held[name]) - len(rewrite)], *rewrite]
                        self._note("corrected", device, trigger=trigger, chunk=chunk, statistic=name,
                                   statistic_id=statistic.statistic_id, unit=statistic.unit,
                                   **{"from": _row_day(rewrite[0]).isoformat()}, changes=changes,
                                   rewritten=len(rewrite))
                    rows[name] = [{"day": row["start"].date().isoformat(), "start": row["start"].isoformat(),
                                   "state": row["state"], "sum": row["sum"]} for row in written]
            stopped.update(chunk_stopped)
            if chunk_stopped:
                retry = True
            self._note(
                "filled", device, trigger=trigger, chunk=chunk, from_date=from_date, to_date=to_date,
                statistics={name: {"statistic": track.statistic(name).statistic_id,
                                   "unit": track.statistic(name).unit} for name in _STATISTICS},
                rows=rows, stopped=chunk_stopped, totals=totals, requested_at=_iso(chunk_at),
                answered_in_s=self._since(chunk_at), reply=_reply(payload),
            )
            if len(stopped) == len(_STATISTICS):
                break
        if retry:
            self._arm_retry(device, trigger)

    def _recheck(
        self, device: DeviceUsage, trigger: str, name: str, held: list[dict[str, Any]], days: list[str],
        totals: dict[str, tuple[float, float]], scale: float, index: int,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """The rows to write again for `name` after this chunk's reply, and the days that changed.

        `held` is the statistic's re-checked rows, oldest first, up to its newest. Each one whose
        day is in the chunk is compared with Kohler's amount for it; from the first that
        differs, every held row is written again (`rows_from`), with Kohler's amount where the
        reply has its day and the row's own where it does not, each sum moved by the change up
        to it (a sum adjusted by hand stays adjusted). Nothing to write is `([], [])`. A
        re-checked day the reply leaves out is noted `recheck_skipped`.
        """
        in_chunk = [row for row in held if _row_day(row).isoformat() in days]
        left_out = [_row_day(row).isoformat() for row in in_chunk if _row_day(row).isoformat() not in totals]
        if left_out:
            self._note("recheck_skipped", device, trigger=trigger, statistic=name, days=left_out,
                       reason="the reply left these days out; their rows stay")
        kohler = {row["start"]: totals[_row_day(row).isoformat()][index] * scale
                  for row in in_chunk if _row_day(row).isoformat() in totals}
        differs = first_difference(held, kohler)
        if differs is None:
            return [], []
        tail = held[differs:]
        rewrite = rows_from(tail, kohler)
        changes = [{"day": _row_day(old).isoformat(), "old": old["state"], "new": new["state"],
                    "difference": new["state"] - old["state"]}
                   for old, new in zip(tail, rewrite) if abs(new["state"] - old["state"]) > RECHECK_TOLERANCE]
        return rewrite, changes

    def _read_failed(
        self, device: DeviceUsage, trigger: str, requested_at: datetime, err: BaseException, payload: Any,
        stage: str = "request", chunk: str | None = None, **fields: Any,
    ) -> None:
        self._note("read_failed", device, trigger=trigger, stage=stage, chunk=chunk,
                   requested_at=_iso(requested_at), answered_in_s=self._since(requested_at),
                   error=_describe(err), reply=_reply(payload), **fields)
        if trigger in _RETRY.values():
            # The retry failed too and arms nothing: say so in the normal log, not only the Report Log.
            _LOGGER.warning("%s: water usage read failed again (%s); the next 00:05 UTC read tries again: %s",
                            device.name, stage, err)
        else:
            _LOGGER.debug("%s: water usage read failed (%s, %s): %s", device.name, trigger, stage, err)
        self._arm_retry(device, trigger)

    def _arm_retry(self, device: DeviceUsage, trigger: str) -> None:
        """One retry, 5 minutes later; a retry that fails is not retried again."""
        retry = _RETRY.get(trigger)
        if retry is not None and _SLOT[retry] not in device.timers:
            self._arm(device, retry, WATER_USAGE_RETRY_SECONDS)

    def _since(self, moment: datetime) -> float:
        return round((self._now() - moment).total_seconds(), 3)

    async def _async_save(self) -> None:
        """Save every device's unit. A failure keeps it in memory; the next save tries again."""
        data = {"devices": {device_id: device.export() for device_id, device in self.devices.items()}}
        try:
            await self._store.async_save(data)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Water usage state not saved: %s", err)

    def _note(self, event: str, device: DeviceUsage | None, **fields: Any) -> None:
        journals = getattr(self.coordinator, "journals", None)
        if journals is None:
            return
        if device is not None:
            fields = {"device": device.device_id, **fields}
        journals.note(JOURNAL, event, **fields)

    def diagnostics(self) -> dict[str, Any]:
        """For the diagnostics download: each device's switch and statistics. No secrets."""
        return {
            device.device_id: {
                "kind": device.kind,
                "on": device.switch(),
                "unit": device.track.water.unit,
                "account_unit": self.unit,
                "water_statistic": device.track.water.statistic_id,
                "time_statistic": device.track.time.statistic_id if "time" in _STATISTICS else None,
                "pending": dict(device.pending),
            }
            for device in self.devices.values()
        }


def _plan_summary(plan: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The plan as the journal shows it: dates as ISO strings, the days as a range and a count."""
    summary: dict[str, Any] = {}
    for name, entry in plan.items():
        days = entry.get("days") or []
        summary[name] = {
            "newest": entry["newest"].isoformat() if entry.get("newest") else None,
            "importing": entry.get("importing", False),
            "from": days[0] if days else None,
            "to": days[-1] if days else None,
            "days": len(days),
            "recheck_from": _row_day(entry["recheck"][0]).isoformat() if entry.get("recheck") else None,
            "recheck_days": len(entry.get("recheck") or []),
        }
    return summary


def _row(row: dict[str, Any]) -> dict[str, Any]:
    """A recorder statistics row as the `{start, state, sum}` dict this module works with."""
    return {
        "start": datetime.fromtimestamp(row["start"], timezone.utc),
        "state": float(row.get("state") or 0.0),
        "sum": float(row.get("sum") or 0.0),
    }


def _row_day(row: dict[str, Any]) -> date:
    """The UTC day a statistics row is on."""
    return row["start"].astimezone(timezone.utc).date()


def _water_factor(unit: str) -> float:
    """Kohler's litres into the water statistic's unit."""
    return GALLONS_PER_LITRE if unit == UNIT_GALLONS else 1.0


def _before_daily_read(moment: datetime) -> bool:
    """True from 00:00 to the 00:05 UTC daily read, while yesterday may still be filling in."""
    utc = moment.astimezone(timezone.utc)
    return (utc.hour, utc.minute) < (WATER_USAGE_DAILY_HOUR, WATER_USAGE_DAILY_MINUTE)


def _describe(err: BaseException) -> str:
    return f"{type(err).__name__}: {err}"[:300]


def _iso(moment: datetime) -> str:
    """UTC, the journal's own timestamp format."""
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _reply(payload: Any) -> Any:
    """Kohler's reply as it came, for the journal. The account's `tenantId` is left out, as
    in the command journal, should a reply ever carry it."""
    if isinstance(payload, dict):
        return {key: value for key, value in payload.items() if key != "tenantId"}
    return payload
