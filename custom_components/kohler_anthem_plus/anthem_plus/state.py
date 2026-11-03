"""Device state assembled from the MQTT stream and REST snapshots.

Each device type keeps its own state object. They are fed from two directions:

* ``apply_envelope()`` for live MQTT updates, and
* ``apply_rest_state()`` once at startup, because MQTT is event-driven and says nothing
  until the shower next changes. Without a seed read, a restart leaves every entity unknown
  until somebody touches the shower.

Both are pure data — no Home Assistant imports — so they can be exercised offline against
captured payloads.
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from typing import Any, Container

from .const import (
    LIGHT_GROUP_PREFIX,
    MSG_GCS_OUTLET_CONFIG,
    MSG_GCS_PRESET_STATUS,
    MSG_GCS_SOLO_STATUS,
    MSG_GCS_WARMUP_STATUS,
    MSG_HUB_FAVORITE,
    MSG_HUB_FAVORITES_SNAPSHOT,
    MSG_HUB_LIGHT,
    MSG_HUB_MUSIC,
    MSG_HUB_SHOWER_VALVE,
    MSG_HUB_STEAM,
    SKU_GCS,
    SKU_HUB,
    WARMUP_DISABLED,
    WARMUP_IN_PROGRESS,
)
from .hub import outlet_flags, zone_number
from .models import ValveModel
from .mqtt import Envelope
from .valve_hex import (
    FLOW_BYTE_MAX,
    FLOW_BYTE_MIN,
    PRESET_WORD,
    ValveHexError,
    ValveWord,
    celsius_to_unit,
    decode_word,
)

_LOGGER = logging.getLogger(__name__)


def _is_warmup_in_progress(value: object) -> bool:
    """Whether a warmup status field means warmup is actually running.

    Compare the whole value, never a suffix. The two states are ``warmUpInProgress`` and
    ``warmUpNotInProgress``, and **"NotInProgress" ends with "InProgress"** — a suffix test
    reports warmup running 100% of the time. That shipped, and because ``Warming Up``
    outranks ``Water Running`` in the status sensor, it pinned the sensor to a single value
    forever. 444 of the 453 captured messages carry the negative form.
    """
    return str(value).strip().lower() == WARMUP_IN_PROGRESS.lower()


def _flag(value: object) -> bool | None:
    """Normalise the HUB's ``"0"``/``"1"`` flags, distinguishing absent from false.

    The controller sends these as **strings**, and only ``"0"`` and ``"1"`` have ever been
    observed. Returning None for anything else — including the ``null`` every non-shower
    message carries for ``showerwarmup`` — is what keeps an unrelated ``MUSIC_STS`` from
    clearing a warm-up that is genuinely still running. A plain ``bool()`` would do exactly
    that, and ``bool("0")`` is True, which would invert it.
    """
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "on"}:
        return True
    if text in {"0", "false", "off"}:
        return False
    return None


def _preset_id_or_none(value: object) -> int | None:
    """Normalise ``presetOrExperienceId``. ``"0"`` means *no preset*, not preset zero."""
    try:
        number = int(str(value))
    except (TypeError, ValueError):
        return None
    return number or None


def _preset_list_words(entry: dict[str, Any], valves: int) -> tuple[str, ...]:
    """The valve words of one ``gcs-preset`` entry, from ``valveDetails[].hexString``.

    Keyed by ``valveIndex`` (``"Valve1"``…), so the list's order does not matter; an entry
    with an odd index is skipped and the rest kept. Only the model's ``valves`` are read,
    as on the push, so the two sources compare equal and a reconcile does not flap.
    """
    by_number: dict[int, Any] = {}
    for detail in entry.get("valveDetails") or []:
        if not isinstance(detail, dict):
            continue
        index = str(detail.get("valveIndex") or "").strip()
        if not index.lower().startswith("valve"):
            continue
        try:
            number = int(index[5:])
        except ValueError:
            continue
        if number <= valves:
            by_number[number] = detail.get("hexString")
    return _valve_words(by_number)


def _valve_words(by_number: dict[int, Any]) -> tuple[str, ...]:
    """A preset's 3-byte valve words in valve order — index 0 is ``Valve1``.

    ``by_number`` maps a 1-based valve number to the word as read. Words are upper-cased so
    the REST read and the push compare equal. A missing or malformed word leaves ``""`` in
    its place, so every other word keeps its valve's position. ``()`` when none is usable.
    """
    words: dict[int, str] = {}
    for number, value in by_number.items():
        if number < 1:
            continue
        word = str(value or "").strip().upper()
        if PRESET_WORD.fullmatch(word):
            words[number] = word
    if not words:
        return ()
    return tuple(words.get(number, "") for number in range(1, max(words) + 1))


def outlet_limits_from_settings(payload: Any) -> dict[int, OutletLimits]:
    """Read per-outlet limits from a ``gcsadvancestate`` response.

    The same data the valve announces over MQTT as ``READ_GCS_OUTLET_CONFIG_CFG``, but
    **readable on demand** — which MQTT is not, since it arrives unprompted roughly twice a
    session. Verified live 2026-08-17; see ``docs/gcs/api.md`` §1c.

    Two traps, both of which yield plausible-looking wrong numbers rather than an error:

    * **The key spelling differs from MQTT.** REST says ``maximumRuntime`` /
      ``maximumFlowrate`` / ``minimumFlowrate`` / ``defaultFlowrate``; MQTT capitalises the
      ``T`` and ``R``. Reading with the MQTT spelling silently finds nothing at all.
    * **REST returns DISPLAY units where MQTT returns WIRE units.** Flow arrives as ``50``
      where MQTT says ``200``. Everything is converted to the byte scale here, so the two
      sources are interchangeable — ``OutletLimits`` means byte scale whatever filled it.

    Outlets that cannot be parsed are skipped rather than guessed at.
    """
    limits: dict[int, OutletLimits] = {}
    # Accepts either the whole `gcsadvancestate` response or the `setting` block on its own,
    # because `KohlerClient.async_get_gcs_settings` already unwraps it while a raw capture
    # does not. Cheaper than making every caller remember which one it is holding.
    source = payload if isinstance(payload, dict) else {}
    if "valveSettings" not in source:
        source = source.get("setting") if isinstance(source.get("setting"), dict) else {}
    if not isinstance(source, dict):
        return limits
    for valve in source.get("valveSettings") or []:
        if not isinstance(valve, dict):
            continue
        for entry in valve.get("outletConfigurations") or []:
            if not isinstance(entry, dict):
                continue
            try:
                outlet_id = int(str(entry.get("outLetId")))
            except (TypeError, ValueError):
                continue

            def _flow(key: str, item: dict = entry) -> int | None:
                """Display flow -> byte scale, the units OutletLimits is defined in."""
                try:
                    return int(round(float(str(item.get(key))) * 4))
                except (TypeError, ValueError):
                    return None

            try:
                run_time: int | None = int(str(entry.get("maximumRuntime")))
            except (TypeError, ValueError):
                run_time = None
            low, high = _flow("minimumFlowrate"), _flow("maximumFlowrate")
            if low is None or high is None:
                continue
            try:
                default_temperature: float | None = float(str(entry.get("defaultOutletTemperature")))
            except (TypeError, ValueError):
                default_temperature = None
            if default_temperature is not None and not math.isfinite(default_temperature):
                # "nan" and "inf" parse, but no command can carry them: fall back to 38.0.
                default_temperature = None
            limits[outlet_id] = OutletLimits(
                outlet_id, low, high, run_time, _flow("defaultFlowrate"), default_temperature
            )
    return limits


@dataclass(frozen=True)
class OutletLimits:
    """Per-outlet flow bounds the valve reports, on the **byte** scale (0x10-0xC8).

    Confirmed against the Konnect decompile: the app bounds its flow slider with
    ``outletConfigurations[].getMinimumFlowrate()`` / ``getMaximumFlowrate()`` taken from
    this same configuration, so these are the real limits rather than a convention. They are
    **not** guaranteed to be 16/200 on every system — this install reports identical figures
    for all six outlets only because flow control is disabled system-wide.
    """

    outlet_id: int
    minimum_flow_byte: int
    maximum_flow_byte: int
    # Seconds before the valve closes the water on its own — `maximumRunTime`. Reported
    # per outlet, but **timed per zone**: the clock starts when the zone begins flowing
    # and outlet changes within it do not reset it (see `runtime_cutoff.py`, where getting
    # that wrong is documented in detail). 900 s on the reference install today, 3600 s
    # before it was reconfigured — every outlet there has always agreed.
    #
    # None when this outlet's value has not been learned yet. Never assume one.
    maximum_run_time: int | None = None
    # The outlet's configured starting flow, byte scale, from `defaultFlowRate`.
    #
    # **Nothing reads this yet.** Captured deliberately on 2026-08-17 for a later question:
    # flow control is disabled system-wide on this install, and if a Kohler firmware update
    # ever fixes the controller's flow handling, the per-outlet default and maximum are what
    # a flow entity would have to be bounded by. Cheap to record now, impossible to
    # reconstruct retroactively.
    default_flow_byte: int | None = None
    # The outlet's default temperature in °C, from `defaultOutletTemperature` — the default
    # the Konnect app sets ("37.7" over REST, "377" tenths over MQTT; 2026-10-29). What a
    # command sends for a zone whose temperature is unknown — see `zone_default_temperature`.
    default_temperature_celsius: float | None = None


@dataclass(frozen=True)
class GcsPreset:
    """One stored preset slot.

    ``name`` is empty for a free slot — that is exactly how a deletion is reported, so an
    empty name means "this slot holds nothing", not "unnamed preset".

    ``valve_words`` holds the stored 3-byte valve words (``hexString``), upper-case, in
    valve order — index 0 is ``Valve1``; ``()`` when the source carried none, and ``""`` stands
    in for a valve whose word was missing or malformed while a later one was usable. Preset
    1's are what the Shower switch sends (``preset_words_to_pair``). Part of ``==``, so a
    changed word is a changed preset.
    """

    preset_id: int
    name: str
    is_experience: bool = False
    valve_words: tuple[str, ...] = ()

    @property
    def is_empty(self) -> bool:
        """True for a free slot: no name, or no valve data."""
        return not self.name.strip()

    @property
    def is_selectable(self) -> bool:
        """Whether this can be offered to a user as a scene to run.

        Experiences are excluded: they carry no valve data and cannot be started the same
        way, despite sharing the id space via ``presetOrExperienceId``.
        """
        return not self.is_empty and not self.is_experience


@dataclass
class GcsState:
    """Live state of one Anthem digital valve.

    Outlet, temperature, and flow all come from the valve command word, which is the
    authoritative source whenever a GCS device exists.
    """

    model: ValveModel
    temperature_unit: str = "Fahrenheit"

    valve1: ValveWord | None = None
    valve2: ValveWord | None = None
    # The second physical valve body under one controller: zones 3 and 4, from
    # `secondaryValve2` and `secondaryValve3` (`docs/architecture.md`). Read-only: nothing
    # writes to it, and no command path, cutoff or warm-up logic reads these two.
    valve3: ValveWord | None = None
    valve4: ValveWord | None = None
    warmup_mode: str | None = None
    warmup_in_progress: bool | None = None
    # Reported by the device but not exposed: the value changes erratically between
    # messages and does not behave like a monotonic counter, so any statistics built on it
    # would be meaningless.
    total_volume: str | None = None
    last_update: float | None = None

    # Stored presets, keyed by slot id. Ids are **slots, not positions**: creating fills the
    # lowest free slot and deleting empties one in place, so a deleted preset arrives as a
    # record with an empty name. Kept as a dict rather than a list so an empty slot can
    # overwrite its predecessor without disturbing the others.
    presets: dict[int, GcsPreset] = field(default_factory=dict)
    # Which preset is currently driving the valve, from `presetOrExperienceId`.
    #
    # Latches for the whole session and survives temperature and flow changes, but is
    # cleared by **both** pause and stop — so it answers "is a preset driving this", never
    # "is water running". Opening an outlet directly leaves it None with water flowing.
    #
    # **None does not mean "no preset" while warm-up is running.** A preset activated during
    # warm-up applies its valve word but never sets the field, and does not latch
    # retroactively when warm-up ends. All 12 `warmUpInProgress` samples in the corpus carry
    # `0`. Treat None + warm-up as *unknown*, not as absence — see `docs/gcs/api.md`.
    active_preset_id: int | None = None
    # Per-outlet flow bounds, keyed by the device's own 0-based `outLetId`. Arrives over
    # MQTT one outlet per message, unprompted, so this fills in gradually and may stay
    # partial — every reader must tolerate a missing entry.
    outlet_limits: dict[int, OutletLimits] = field(default_factory=dict)
    # Zones whose word is held but whose temperature is not known: set when Kohler's cloud
    # answers with a blank record, cleared by the next word the valve reports for them.
    # See `Valve.note_blank_record`.
    unknown_temperatures: set[int] = field(default_factory=set)
    # The zones the last status message reported in full. `Valve.handle_envelope` clears it
    # before each message and records the zones it names (`Valve.note_valve_report`).
    reported_zones: set[int] = field(default_factory=set)

    def _flags(self, *, flowing: bool) -> list[bool]:
        words = {1: self.valve1, 2: self.valve2}
        result: list[bool] = []
        for outlet in range(1, self.model.total_outlets + 1):
            valve_number, bit = self.model.outlet_location(outlet)
            word = words.get(valve_number)
            assigned = bool(word and word.outlet(bit))
            if flowing and word is not None and word.paused:
                assigned = False
            result.append(assigned)
        return result

    def zone_outlets(self, zone: int, *, flowing: bool = True) -> list[bool]:
        """Outlet flags for one zone, indexed from 0 within that zone.

        The zone-native view, matching how the hardware and every API surface address
        outlets. ``flowing=False`` returns the assignment a paused session will resume to.
        """
        word = self.valve1 if zone == 1 else self.valve2
        count = self.model.outlets_in_zone(zone)
        if word is None:
            return [False] * count
        if flowing and word.paused:
            return [False] * count
        return [word.outlet(bit) for bit in range(count)]

    def zone_word(self, zone: int) -> ValveWord | None:
        """The decoded command word for one zone (zones 3 and 4 are the second body)."""
        return {1: self.valve1, 2: self.valve2, 3: self.valve3, 4: self.valve4}.get(zone)

    @property
    def has_second_body(self) -> bool:
        """True when the valve currently reports a word for zone 3 or zone 4."""
        return self.valve3 is not None or self.valve4 is not None

    @property
    def outlets(self) -> list[bool]:
        """Per-outlet flags for outlets actually **flowing water**.

        A paused valve keeps its outlet assignment in byte 3 (``0x41`` is "paused, outlet 1
        still assigned"), but no water comes out. Anything answering "is this outlet on"
        therefore has to clear the assignment while paused, or a paused shower reads as
        running.
        """
        return self._flags(flowing=True)

    @property
    def assigned_outlets(self) -> list[bool]:
        """Per-outlet flags as stored in byte 3, ignoring pause.

        This is what the session will resume to. Use :attr:`outlets` for "is water coming
        out of this outlet".
        """
        return self._flags(flowing=False)

    @property
    def is_running(self) -> bool:
        """True when water is actually flowing from any outlet."""
        return any(self.outlets)

    @property
    def is_paused(self) -> bool:
        """True when the session is held.

        The pause bit is independent of the outlet bits, so this only checks the flag —
        with the guard that a system with water flowing somewhere is running, not paused.
        A genuinely paused system does not have one valve held while another flows.
        """
        words = [w for w in (self.valve1, self.valve2) if w is not None]
        if not words:
            return False
        return any(w.paused for w in words) and not self.is_running

    @property
    def at_temperature(self) -> bool | None:
        """Whether the system has reached its temperature setpoint.

        **System-level, and read from the primary valve only.** The secondary valve never
        asserts this bit — 0 of 133 in a session where it was the *only* zone running and
        the water demonstrably came up to temperature. The primary word carries the
        judgement for the whole system.

        That is consistent with Kohler's own expectation that zone 1 / outlet 1 is the main
        shower: system-level status lives on ``primaryValve1`` regardless of which zone the
        plumbing actually feeds. An install that puts the main shower on zone 2 still gets
        its at-temperature signal here.

        Verified against the hardware: the bit set at the exact moment the touchscreen
        stopped flashing and showed a solid setpoint, and cleared when the shower stopped.
        It may lag a second or two after a setpoint change, matching the brief re-flash the
        screen shows.
        """
        return None if self.valve1 is None else self.valve1.at_temperature

    @property
    def at_flow(self) -> bool | None:
        """Whether the system has reached its flow setpoint.

        Read from the primary valve, matching :attr:`at_temperature`.

        Never observed set on the test system — but that system has **flow control disabled**
        at the fixture, worked around because it is reportedly broken on HUB firmware 2.88.
        The likely reading is therefore "flow control is off, so nothing reports flow",
        not "the firmware never drives this bit". The measured-flow byte is also flat zero
        there, which is consistent.

        Untested either way: confirming it needs a system with flow control enabled.
        """
        return None if self.valve1 is None else self.valve1.at_flow

    @property
    def has_fault(self) -> bool | None:
        """Whether any valve is reporting a fault (byte 3's errorFlag).

        **Not surfaced as an entity, deliberately** — kept because the decode is correct and
        costs nothing, not because anything consumes it. The bit has never been observed
        set: 0 of 992 captured valve words. Exposing a sensor that has only ever been "no
        problem" claimed a fault detector nobody had tested, so the entity was removed and
        this stayed. If a fault is ever captured, the entity is the easy part to restore.

        See also :attr:`error_codes` — byte 7 reads a constant ``1`` on the tested unit, so
        a nonzero code is not a fault. This flag is the only fault signal.
        """
        words = [w for w in (self.valve1, self.valve2) if w is not None]
        if not words:
            return None
        return any(w.error_flag for w in words)

    @property
    def error_codes(self) -> dict[str, int]:
        """Per-zone error code from the status word's byte 7."""
        codes = {}
        for number, word in ((1, self.valve1), (2, self.valve2)):
            if word is not None and word.error_code is not None:
                codes[f"zone{number}"] = word.error_code
        return codes

    @property
    def _measuring_word(self) -> ValveWord | None:
        """The first valve actually reporting live measurements, if any.

        The "not populated" signature is the whole measurement block reading zero —
        temperature AND flow together. Gating on temperature alone would be wrong: the
        encoding represents sub-25.6 C fine (4.0 C is ``0028C8xx``), and an ice-shower
        session could legitimately report a very low temperature while water is flowing.
        Requiring flow to be zero as well keeps that case trustworthy.

        Without this, a unit that never populates the block shows a confident 32 F on a
        dashboard, which is worse than showing nothing.
        """
        for word in (self.valve1, self.valve2):
            if word is None or word.measured_temperature_celsius is None:
                continue
            if word.measured_temperature_celsius > 0 or (word.measured_flow_percent or 0) > 0:
                return word
        return None

    @property
    def reports_measurements(self) -> bool:
        """Whether this valve populates the live-feedback half of its status word."""
        return self._measuring_word is not None

    @property
    def measured_temperature(self) -> float | None:
        """Actual water temperature the valve measures, in the account's unit.

        Distinct from the setpoint — the difference is a real drift signal. ``None`` when
        the valve does not report measurements.
        """
        word = self._measuring_word
        if word is None or word.measured_temperature_celsius is None:
            return None
        return celsius_to_unit(word.measured_temperature_celsius, self.temperature_unit)

    @property
    def measured_flow_percent(self) -> float | None:
        """Actual flow the valve measures, as a percentage.

        Gated on the temperature reading, because a measured flow of 0 is legitimate for a
        closed valve and cannot itself distinguish "closed" from "not reported".
        """
        word = self._measuring_word
        return None if word is None else word.measured_flow_percent

    @property
    def temperature(self) -> float | None:
        """Setpoint in the account's unit, taken from valve1."""
        if self.valve1 is None:
            return None
        return celsius_to_unit(self.valve1.temperature_celsius, self.temperature_unit)

    @property
    def flow_percent(self) -> float | None:
        """Flow as a percentage, taken from valve1."""
        return None if self.valve1 is None else self.valve1.flow_percent

    @property
    def warmup_enabled(self) -> bool | None:
        """Whether warmup is enabled on the fixture.

        When disabled, Kohler's cloud accepts a warmup command with HTTP 200 and the device
        ignores it — so surfacing this is the difference between a silent no-op and a clear
        message.
        """
        if self.warmup_mode is None:
            return None
        return self.warmup_mode != WARMUP_DISABLED

    def apply_envelope(self, envelope: Envelope) -> bool:
        """Apply a GCS message. Returns True if Home Assistant should re-render.

        **Every message from the valve advances `last_update`** — whatever its code, whether
        or not this class knows how to decode it, and whether or not it carried anything new.
        That is what the sensor means: the last time the device was heard from, which is a
        liveness signal, not a change feed.

        It used to be set inside three of the four decode handlers, so it only moved for
        `GCS_SOLO_STS`, `GCS_WARM_STS` and `GCS_PRESET_STS`. Everything else the valve emits —
        `READ_GCS_OUTLET_CONFIG_CFG`, `READ_GCS_EXPERIENCE_STS`, `GCS_RECIEVED_STS`,
        `DEVICE_REBOOT_STS`, `READ_GCS_UI_CFG`, the firmware report — left the timestamp
        stale, so a valve that was plainly talking could look silent for hours.
        """
        if envelope.sku != SKU_GCS:
            return False
        # Before dispatch: an undecodable message is still proof of life.
        self.last_update = envelope.received_at
        handler = {
            MSG_GCS_SOLO_STATUS: self._apply_solo,
            MSG_GCS_WARMUP_STATUS: self._apply_warmup,
            MSG_GCS_PRESET_STATUS: self._apply_preset,
            MSG_GCS_OUTLET_CONFIG: self._apply_outlet_config,
        }.get(envelope.code)
        if handler is not None:
            handler(envelope)
        # Always True: `last_update` moved, so the sensor has something new to show even when
        # nothing else did. The handlers' own change flags are subsumed by this.
        return True

    def _apply_outlet_config(self, envelope: Envelope) -> bool:
        """Record the per-outlet flow bounds the valve reports.

        One outlet per message and never on request, so this is opportunistic: it sharpens
        the flow entity's range once the device happens to announce, and the constants stand
        in until then.
        """
        changed = False
        for attribute in envelope.attributes:
            if not isinstance(attribute, dict):
                continue
            try:
                outlet_id = int(str(attribute.get("outLetId")))
                low = int(str(attribute.get("minimumFlowRate")))
                high = int(str(attribute.get("maximumFlowRate")))
            except (TypeError, ValueError):
                continue
            try:
                run_time: int | None = int(str(attribute.get("maximumRunTime")))
            except (TypeError, ValueError):
                run_time = None
            try:
                default_flow: int | None = int(str(attribute.get("defaultFlowRate")))
            except (TypeError, ValueError):
                default_flow = None
            try:
                # Tenths of °C on the wire, where REST gives °C.
                default_temperature: float | None = int(str(attribute.get("defaultOutletTemperature"))) / 10
            except (TypeError, ValueError):
                # An announcement without it keeps the default the settings read gave.
                previous = self.outlet_limits.get(outlet_id)
                default_temperature = previous.default_temperature_celsius if previous is not None else None
            limits = OutletLimits(outlet_id, low, high, run_time, default_flow, default_temperature)
            if self.outlet_limits.get(outlet_id) != limits:
                self.outlet_limits[outlet_id] = limits
                changed = True
        return changed

    def zone_temperature(self, zone: int) -> float | None:
        """The zone's temperature in °C, or None when it is not known."""
        word = self.zone_word(zone)
        if word is None or zone in self.unknown_temperatures:
            return None
        return word.temperature_celsius

    def zone_default_temperature(self, zone: int) -> float:
        """The valve's own default temperature for a zone, in °C, else 38.0.

        From that zone's **first** outlet, like `zone_flow_limits`. The Konnect app sets
        the same default on every outlet and sends it when it knows nothing better; on
        2026-10-31 it ran a shower at exactly this value (37.7 °C) against a blank record.
        """
        first_outlet = 1 if zone == 1 else self.model.outlets_in_zone(1) + 1
        limits = self.outlet_limits.get(first_outlet - 1)
        if limits is None or limits.default_temperature_celsius is None:
            return 38.0
        return limits.default_temperature_celsius

    def zone_flow_limits(self, zone: int) -> tuple[int, int]:
        """Flow bounds for a zone as **byte** values, falling back to the constants.

        Taken from that zone's **first** outlet, matching what the app does — it bounds the
        slider with `outletConfigurations[0]` of each valve rather than combining outlets.
        """
        first_outlet = 1 if zone == 1 else self.model.outlets_in_zone(1) + 1
        limits = self.outlet_limits.get(first_outlet - 1)
        if limits is None:
            return FLOW_BYTE_MIN, FLOW_BYTE_MAX
        return limits.minimum_flow_byte, limits.maximum_flow_byte

    def _apply_preset(self, envelope: Envelope) -> bool:
        """Apply a pushed preset record.

        The device pushes one of these on every create, edit, rename, and delete, and all
        ten slots after a reboot — so nothing has to poll for preset changes. A delete
        arrives as the same ``presetId`` with an empty name.

        The valve words come from the ``Valve1``…``ValveN`` keys, N = the model's valve
        count; the push's later slots carry junk and are not read. A push that carries none
        of those keys keeps the words already held, the way ``is_experience`` is kept: an
        absent key says nothing about the words, and dropping them would leave the Shower
        switch "not ready" until the next full read. A key that is present replaces them,
        a malformed word or a delete's ``000000`` included.
        """
        changed = False
        slots = range(1, len(self.model.zones) + 1)
        for attribute in envelope.attributes:
            if not isinstance(attribute, dict):
                continue
            raw_id = attribute.get("presetId")
            try:
                preset_id = int(str(raw_id))
            except (TypeError, ValueError):
                continue
            valve_words = _valve_words({n: attribute.get(f"Valve{n}") for n in slots})  # KEEP:push
            if not any(f"Valve{n}" in attribute for n in slots):
                held = self.presets.get(preset_id)
                valve_words = held.valve_words if held is not None else ()
            preset = GcsPreset(
                preset_id=preset_id,
                name=str(attribute.get("name") or "").strip(),
                # The push carries no experience flag; the REST list does. Preserve what a
                # previous seed established rather than silently demoting one to a preset.
                is_experience=(
                    self.presets[preset_id].is_experience
                    if preset_id in self.presets
                    else False
                ),
                valve_words=valve_words,
            )
            if self.presets.get(preset_id) != preset:
                self.presets[preset_id] = preset
                changed = True
        return changed

    def _apply_solo(self, envelope: Envelope) -> bool:
        attribute = envelope.attribute(MSG_GCS_SOLO_STATUS) or (
            envelope.attributes[0] if envelope.attributes else None
        )
        if attribute is None:
            return False
        try:
            valve1 = decode_word(str(attribute.get("primaryValve1") or ""))
        except ValveHexError:
            _LOGGER.debug("Undecodable primaryValve1 in %s", envelope.code)
            return False
        valve2 = None
        reported = {1, 2}
        if self.model.uses_valve2:
            try:
                valve2 = decode_word(str(attribute.get("secondaryValve1") or ""))
            except ValveHexError:
                valve2 = self.valve2
                reported = {1}

        # The second body: a missing, empty or all-zero word means "not fitted" (None); an
        # undecodable one keeps the previous value, as `secondaryValve1` does.
        bodies: dict[int, ValveWord | None] = {3: self.valve3, 4: self.valve4}
        for zone, key in ((3, "secondaryValve2"), (4, "secondaryValve3")):
            raw = str(attribute.get(key) or "").strip()
            if raw.strip("0") == "":  # BODY:zero-word
                bodies[zone] = None
                continue
            try:
                bodies[zone] = decode_word(raw)
            except ValveHexError:
                _LOGGER.debug("Undecodable %s in %s", key, envelope.code)

        self.reported_zones = set(reported)
        unknown = self.unknown_temperatures - reported
        changed = (
            (valve1, valve2) != (self.valve1, self.valve2)
            or (bodies[3], bodies[4]) != (self.valve3, self.valve4)
            or unknown != self.unknown_temperatures
        )
        self.valve1, self.valve2 = valve1, valve2
        self.valve3, self.valve4 = bodies[3], bodies[4]
        self.unknown_temperatures = unknown
        if (volume := attribute.get("totalVolume")) is not None:
            changed |= volume != self.total_volume
            self.total_volume = volume
        if (status := attribute.get("warmUpStatus")) is not None:
            in_progress = _is_warmup_in_progress(status)
            changed |= in_progress != self.warmup_in_progress
            self.warmup_in_progress = in_progress
        if "presetOrExperienceId" in attribute:
            active = _preset_id_or_none(attribute.get("presetOrExperienceId"))
            changed |= active != self.active_preset_id
            self.active_preset_id = active
        return changed

    def _apply_warmup(self, envelope: Envelope) -> bool:
        attribute = envelope.attributes[0] if envelope.attributes else None
        if attribute is None:
            return False
        # The MQTT message spells this key **all lowercase** (`warmup`), where the REST
        # `warmUpState` object spells it `warmUp`. Confirmed against 9 captured
        # GCS_WARM_STS messages, whose only keys are `code` and `warmup`. Matching just the
        # REST spelling made this handler a no-op and left the mode to the next poll.
        mode = (
            attribute.get("warmup")
            or attribute.get("warmUp")
            or attribute.get("warmUpMode")
        )
        changed = mode is not None and mode != self.warmup_mode
        if mode is not None:
            self.warmup_mode = str(mode)
        return changed

    def apply_rest_state(self, payload: dict[str, Any]) -> None:
        """Seed from a ``gcs-state`` read, so entities are populated before any event."""
        state = (payload or {}).get("state") or {}
        for number, attr in ((1, "valve1"), (2, "valve2")):
            valve = state.get(attr) or {}
            mask = 0
            for bit, key in enumerate(("out1", "out2", "out3")):
                if str(valve.get(key)) == "1":
                    mask |= 1 << bit
            setpoint = valve.get("temperatureSetpoint")
            flow = valve.get("flowSetpoint")
            try:
                celsius = float(setpoint) if setpoint is not None else 38.0
            except (TypeError, ValueError):
                celsius = 38.0
            try:
                # gcs-state reports flow on the device's own 0-50 scale.
                percent = float(flow) * 2 if flow is not None else 0.0
            except (TypeError, ValueError):
                percent = 0.0
            word = ValveWord(
                prefix=1 if number == 1 else 0x11,
                temperature_celsius=celsius,
                flow_percent=percent,
                outlet_mask=mask,
                paused=str(valve.get("pauseFlag")) == "1",
            )
            if number == 1:
                self.valve1 = word
            elif self.model.uses_valve2:
                self.valve2 = word

        self.unknown_temperatures.clear()

        warm = state.get("warmUpState") or {}
        self.warmup_mode = warm.get("warmUp") or self.warmup_mode
        progress = warm.get("state")
        if progress is not None:
            self.warmup_in_progress = _is_warmup_in_progress(progress)
        self.total_volume = state.get("totalVolume") or self.total_volume
        if "presetOrExperienceId" in state:
            self.active_preset_id = _preset_id_or_none(state.get("presetOrExperienceId"))
        self.last_update = time.time()

    def apply_preset_list(self, payload: dict[str, Any]) -> bool:
        """Seed every preset slot from a ``gcs-preset`` read. Returns True if changed.

        Replaces the whole mapping rather than merging, so a preset deleted while Home
        Assistant was not listening disappears instead of lingering.
        """
        details = (payload or {}).get("gcsPresetExperienceDetails")
        if not isinstance(details, list):
            return False
        presets: dict[int, GcsPreset] = {}
        for entry in details:
            if not isinstance(entry, dict):
                continue
            try:
                preset_id = int(str(entry.get("presetId")))
            except (TypeError, ValueError):
                continue
            presets[preset_id] = GcsPreset(
                preset_id=preset_id,
                name=str(entry.get("title") or entry.get("logicalName") or "").strip(),
                # Kohler sends this as the string "True"/"False", so `bool(value)` would be
                # true for both.
                is_experience=str(entry.get("isExperience")).strip().lower() == "true",
                valve_words=_preset_list_words(entry, len(self.model.zones)),
            )
        if presets == self.presets:
            return False
        self.presets = presets
        return True

    def selectable_presets(self, hidden: Container[int] = ()) -> list[GcsPreset]:
        """Presets a user may choose, lowest slot first.

        Empty slots and experiences are dropped, plus anything in ``hidden`` — preset 1 is
        the valve's mandatory default-shower configuration and the Konnect app does not list
        it either.
        """
        return [
            preset
            for _, preset in sorted(self.presets.items())
            if preset.is_selectable and preset.preset_id not in hidden
        ]

    def preset_by_name(
        self, name: str, hidden: Container[int] = ()
    ) -> GcsPreset | None:
        """Resolve a preset by name, case-insensitively.

        Names are resolved **at call time** rather than a remembered id, because a deleted
        slot is reused: a cached id stays valid while pointing at a different scene.

        Takes the same ``hidden`` set as :meth:`selectable_presets` deliberately — a name
        that cannot be offered must not be resolvable either, or a caller can reach a preset
        the UI hides.
        """
        wanted = name.strip().lower()
        for preset in self.selectable_presets(hidden=hidden):
            if preset.name.strip().lower() == wanted:
                return preset
        return None


@dataclass
class HubZone:
    """One HUB water zone, which maps to one valve."""

    status: str | None = None
    outlets: list[bool] = field(default_factory=list)
    temperature: Any = None
    flowrate: Any = None


def _light_number(value: object) -> int | None:
    """Parse one of the controller's numeric strings (``"100"``, ``"250"``), or None.

    ``LIGHT_STS`` sends every number as a string, and sends ``""`` where the field does not
    apply: a white has no hue or saturation, a colour has no colour temperature. Both that and
    anything unparseable (``"abc"``, ``None``, ``nan``) mean "no value" — never an exception,
    because one odd attribute must not stop the rest of the message being applied.
    """
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return int(float(text))
    except (ValueError, OverflowError):
        return None


def _light_text(value: object) -> str | None:
    """A stripped string, with ``""`` and ``None`` both meaning "no value"."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


@dataclass
class HubLightGroup:
    """One light group of the controller, as the hub reports it.

    The hub has up to three (``groupA``..``groupC``) and each is a unit of its own: the
    touchscreen sets a group, never a single bulb, and ``LIGHT_STS`` speaks for the group.
    Everything is optional because the two sources do not carry the same fields — the REST
    seed has no error fields at all — and because the hub leaves a field empty when it does
    not apply (a white has no hue, a colour has no colour temperature).

    All values are as the hub sent them, **not** clamped: the live capture contains
    ``brightness "110"``, and whether to clamp is the entity's decision, not the model's.
    ``hue`` and ``saturation`` are 0-254, ``color_temp_mireds`` is mireds (145-380 seen).
    """

    name: str
    is_on: bool | None = None
    brightness_pct: int | None = None
    color_name: str | None = None
    hue: int | None = None
    saturation: int | None = None
    color_temp_mireds: int | None = None
    # Strings, as sent. `"0"` / `"0"` is healthy; `"1136"` / `"1"` is the sticky "a listed
    # light did not answer" error, which the hub repeats on every group at once.
    error_code: str | None = None
    error_state: str | None = None
    # True once any message or seed has carried this group. Distinguishes "the hub says
    # this group is off" from "nothing has been heard about this group yet".
    seen: bool = False
    # Monotonic time (`time.monotonic()`) of the last time `is_on` moved; None until it has.
    # Read only by a Zigbee board's hub-following watch (`light_board/following.py`); the
    # group sensors do not read it.
    changed_at: float | None = None


def parse_light_attribute(
    attribute: object, *, rest: bool
) -> tuple[str, dict[str, Any]] | None:
    """Read one light entry into ``(group name, {field: value})``, or None if it is not one.

    Shared by the MQTT and REST paths so there is exactly one place that knows the shape. The
    returned dict holds **only the fields the entry actually carried**, so a message without
    a ``state`` block cannot blank a group's colour; a field that is present but empty
    (``"hue": ""``) is returned as None, because that is the hub saying "not applicable".

    ``rest`` selects the casing. MQTT sends ``colorinfo`` / ``colortemperature``; the REST
    ``hub-state`` read sends ``colorInfo`` / ``colorTemperature``. REST entries carry no
    ``component``, ``errorcode`` or ``errorstate``, so those never appear in the result then.

    An entry whose ``status`` is neither ``ON`` nor ``OFF`` leaves ``is_on`` out entirely —
    the same reading of silence as ``HubState._status_flag``.
    """
    if not isinstance(attribute, dict):
        return None
    name = str(attribute.get("name") or "").strip()
    if not name.startswith(LIGHT_GROUP_PREFIX):
        return None

    fields: dict[str, Any] = {}
    if "status" in attribute:
        status = str(attribute.get("status") or "").strip().upper()
        if status in {"ON", "OFF"}:
            fields["is_on"] = status == "ON"

    state = attribute.get("state")
    if isinstance(state, dict):
        if "brightness" in state:
            fields["brightness_pct"] = _light_number(state.get("brightness"))
        temp_key = "colorTemperature" if rest else "colortemperature"
        if temp_key in state:
            fields["color_temp_mireds"] = _light_number(state.get(temp_key))
        info = state.get("colorInfo" if rest else "colorinfo")
        if isinstance(info, dict):
            if "color" in info:
                fields["color_name"] = _light_text(info.get("color"))
            if "hue" in info:
                fields["hue"] = _light_number(info.get("hue"))
            if "saturation" in info:
                fields["saturation"] = _light_number(info.get("saturation"))

    if not rest:
        if "errorcode" in attribute:
            fields["error_code"] = _light_text(attribute.get("errorcode"))
        if "errorstate" in attribute:
            fields["error_state"] = _light_text(attribute.get("errorstate"))
    return name, fields


@dataclass
class HubState:
    """Live state of one Anthem Plus system controller.

    Note the HUB's view of a valve-driven session is unreliable: measured across 95 such
    episodes, 51 were reported immediately, 12 late, and 32 never — with preset-driven
    openings never reported at all (0 of 15). On an account that also has a GCS device,
    read outlets from the valve instead; see :func:`~.models.resolve_outlet_source`.
    """

    model: ValveModel

    zones: dict[int, HubZone] = field(default_factory=dict)
    music_on: bool | None = None
    steam_on: bool | None = None
    # Light groups by the hub's own name (`groupA`...), in the order first heard. The old
    # single `light_on` flag read only the first attribute of `LIGHT_STS` and so spoke for
    # group A alone; see the `light_on` property for what it means now.
    lights: dict[str, HubLightGroup] = field(default_factory=dict)
    active_favorite_id: str | None = None
    # The running favourite's name, as `FAVORITE_STS` reports it. Kept beside the id because
    # the message carries both, and the name is usable before the favourites list has been
    # seeded — see `_apply_favorite`.
    active_favorite_name: str | None = None
    favorites: list[dict[str, Any]] = field(default_factory=list)
    last_update: float | None = None
    # Whether the controller is running a warm-up cycle. Carried on `SHOWER_VALVE_STS` at the
    # `data` level rather than inside `attributes`, so it is per-message, not per-zone.
    #
    # Observed 9 times in 260 captured `SHOWER_VALVE_STS` messages, and **every one of those
    # nine also had both zones ON** — warm-up runs water, exactly as on the valve. That is
    # why anything presenting this must rank it above "running": reporting a warm-up as an
    # ordinary shower hides why the water started with nobody there.
    #
    # None until a message or a read says otherwise; absent from every other HUB message.
    shower_warmup: bool | None = None

    @property
    def outlets(self) -> list[bool]:
        """Per-outlet flags across both zones, in global numbering."""
        flags = list(self.zones.get(1, HubZone()).outlets)
        flags += [False] * max(0, self.model.outlets_valve1 - len(flags))
        if self.model.uses_valve2:
            second = list(self.zones.get(2, HubZone()).outlets)
            second += [False] * max(0, self.model.outlets_valve2 - len(second))
            flags += second
        return flags[: self.model.total_outlets]

    @property
    def is_running(self) -> bool:
        return any(z.status == "ON" for z in self.zones.values())

    @property
    def light_on(self) -> bool | None:
        """Whether any light group is on; None until a group has said either way.

        Derived, so it cannot disagree with ``lights``. Kept because the "any subsystem
        active" attributes on the switch and the diagnostics dump still read it, and it
        means what it always meant: is there light on in the system.
        """
        known = [g.is_on for g in self.lights.values() if g.is_on is not None]
        return any(known) if known else None

    @light_on.setter
    def light_on(self, value: None) -> None:
        # Exists for one caller: the REST reseed in the coordinator clears the accessory
        # flags with `music_on = steam_on = light_on = None` before re-reading, so that
        # fields the new read omits stay unknown instead of inheriting pre-gap values. A
        # true/false has no meaning on a derived value and is refused rather than ignored.
        if value is not None:
            raise AttributeError("light_on is derived from `lights`; set a group instead")
        self.reset_lights()

    def reset_lights(self) -> None:
        """Forget what is known about every light group, keeping the groups listed.

        The keys stay so a reader holding a group name still finds it; each group goes back to
        unseen, which is what makes an entity report unavailable rather than stale. The error
        fields survive: the REST seed that follows never carries them, and the hub repeats a
        bulb error only when the group's state next changes, so clearing them would hide a
        standing error after every reseed.
        """
        for name, old in self.lights.items():
            self.lights[name] = HubLightGroup(
                name=name, error_code=old.error_code, error_state=old.error_state
            )

    def _merge_light(self, name: str, fields: dict[str, Any]) -> bool:
        """Apply parsed fields to a group, creating it on first sight. True if anything moved.

        ``changed_at`` is stamped when ``is_on`` moved, and only then: a message repeating
        the same on/off with a new brightness or colour leaves it."""
        group = self.lights.get(name)
        changed = group is None or not group.seen
        if group is None:
            group = self.lights[name] = HubLightGroup(name=name)
        moved = "is_on" in fields and fields["is_on"] != group.is_on  # CHANGED_AT:moved
        group.seen = True
        for key, value in fields.items():
            if getattr(group, key) != value:
                setattr(group, key, value)
                changed = True
        if moved:
            group.changed_at = time.monotonic()  # CHANGED_AT:set
        return changed

    def apply_envelope(self, envelope: Envelope) -> bool:
        """Apply a HUB message. True for every HUB message, False for anything else.

        Same contract as :meth:`GcsState.apply_envelope`: every message from the
        controller advances ``last_update`` whether or not this class decodes it, because
        that timestamp means "last heard from", not "last changed" — so there is always
        something new to render and the handlers' own change flags are subsumed.
        """
        if envelope.sku != SKU_HUB:
            return False
        # Before dispatch, for the same reason as the valve: the controller emits plenty this
        # class does not decode — `SYSTEM_STS`, `STATUS_SNAPSHOT`, `LUMIWAVE_STS` and the
        # four `*_EXP_SNAPSHOT` codes — and every one of them is proof it is alive.
        self.last_update = envelope.received_at
        handler = {
            MSG_HUB_SHOWER_VALVE: self._apply_valve,
            MSG_HUB_MUSIC: self._apply_music,
            MSG_HUB_STEAM: self._apply_steam,
            MSG_HUB_LIGHT: self._apply_light,
            MSG_HUB_FAVORITE: self._apply_favorite,
            MSG_HUB_FAVORITES_SNAPSHOT: self._apply_favorites_snapshot,
        }.get(envelope.code)
        if handler is not None:
            handler(envelope)
        return True

    def _apply_valve(self, envelope: Envelope) -> bool:
        changed = False
        # `showerwarmup` sits beside `attributes` under `data`, not within it. Note the
        # casing: MQTT sends `showerwarmup`, the REST read sends `showerWarmUp`.
        warmup = _flag((envelope.raw.get("data") or {}).get("showerwarmup"))
        if warmup is not None and warmup != self.shower_warmup:
            self.shower_warmup = warmup
            changed = True
        for attribute in envelope.attributes:
            number = zone_number(attribute)
            if number is None:
                continue
            count = (
                self.model.outlets_valve1 if number == 1 else self.model.outlets_valve2
            )
            zone = HubZone(
                status=attribute.get("status"),
                outlets=outlet_flags(attribute.get("outlets"), count),
                temperature=attribute.get("temperature"),
                flowrate=attribute.get("flowrate"),
            )
            if self.zones.get(number) != zone:
                self.zones[number] = zone
                changed = True
        return changed

    def _status_flag(self, envelope: Envelope, component: str | None = None) -> bool | None:
        for attribute in envelope.attributes:
            if component and attribute.get("component") not in (component, None):
                continue
            status = str(attribute.get("status") or "").upper()
            if status in {"ON", "OFF"}:
                return status == "ON"
        return None

    def _apply_music(self, envelope: Envelope) -> bool:
        # Music telemetry is on/off only. Source, volume, and track are not reported on
        # either channel unless a favourite is driving it.
        value = self._status_flag(envelope, "amplifier")
        changed = value is not None and value != self.music_on
        if value is not None:
            self.music_on = value
        return changed

    def _apply_steam(self, envelope: Envelope) -> bool:
        value = self._status_flag(envelope)
        changed = value is not None and value != self.steam_on
        if value is not None:
            self.steam_on = value
        return changed

    def _apply_light(self, envelope: Envelope) -> bool:
        """Apply `LIGHT_STS` to every group it carries, not just the first.

        One message holds one attribute per group that exists (one, two or three have all
        been seen). Reading only the first, as this once did, made the whole controller look
        like group A. A group absent from a message is left alone: the hub reports the
        groups it has, and silence about one is not a statement about it.
        """
        changed = False
        for attribute in envelope.attributes:
            parsed = parse_light_attribute(attribute, rest=False)
            if parsed is not None:
                changed |= self._merge_light(*parsed)
        return changed

    def _apply_favorite(self, envelope: Envelope) -> bool:
        """Track which favourite is running, from `FAVORITE_STS`.

        ⚠️ **This message carries `id` / `name` / `status` inside its attributes, and never
        `favoriteid`.** That key is real, but it belongs to the *accessory* messages —
        `MUSIC_STS`, `LIGHT_STS` and `STEAM_STS` each carry top-level `favoriteid` and
        `experienceid`. An earlier version of this method read `favoriteid` here, so it
        resolved to `None` on every message, `active_favorite_id` was permanently unset, and
        the controller's Favourite dropdown snapped back to `Off` the moment any other
        message arrived. Corrected 2026-08-21 against a live activation.

        ⚠️ **Nor are those a substitute — they answer a different question.** An accessory's
        `favoriteid` is attribution for *that component*: "the music playing right now was
        started by favourite 2". Whether favourite 2 is still running is not the same thing,
        because **a favourite is a composite and its components are optional** — it bundles
        `water`, `steam`, `music` and `light`, and carries only what the owner put in it and
        what the hub is wired to. So:

        * A favourite with no music never appears in `MUSIC_STS` at all. Four of this
          account's six favourites carry no music; watching `favoriteid` would report nothing
          running while the shower is on.
        * Attribution drops before the favourite does. Measured 2026-08-21, `MUSIC_STS` went
          to `favoriteid: "0"` at 07:23:59.150Z, **0.6 s before** `FAVORITE_STS` reported the
          favourite itself `OFF` at 07:23:59.766Z.

        `FAVORITE_STS` is the one message that speaks for the favourite. See
        `docs/hub/cloud_api.md` §5.5 for the component table and the three different ways an
        absent component is spelled.

        **`status` matters as much as `id`.** Start and stop carry the *same* id and differ
        only in `status`, so keying on the id alone would latch the dropdown on forever::

            {"id": "1", "name": "Hair Wash", "status": "ON"}    <- activated
            {"id": "1", "name": "Hair Wash", "status": "OFF"}   <- stopped, 96 s later

        A missing `status` is treated as ON, the same direction of error as `_name_of` and
        the `isExperience` filter in `select.py`: prefer showing a favourite over hiding one.

        The name travels with the message, which is why it is kept — it lets the dropdown
        show a running favourite before the favourites list has been seeded.
        """
        favorite_id: str | None = None
        name: str | None = None
        for attribute in envelope.attributes:
            if not isinstance(attribute, dict):
                continue
            # `favoriteid` accepted only as a fallback, for a firmware that might use the
            # accessory messages' spelling here. Live traffic uses `id`.
            identifier = attribute.get("id") or attribute.get("favoriteid")
            if identifier is None:
                continue
            if str(attribute.get("status") or "").strip().upper() == "OFF":
                # An explicit stop. Break rather than continue, so a trailing attribute
                # cannot resurrect the favourite the controller just turned off.
                favorite_id = name = None
                break
            favorite_id = str(identifier)
            name = str(attribute.get("name") or "").strip() or None
            break

        # "0" means nothing is driving the system.
        if str(favorite_id) in {"0", "None", ""}:
            favorite_id = name = None

        changed = (favorite_id, name) != (
            self.active_favorite_id,
            self.active_favorite_name,
        )
        self.active_favorite_id = favorite_id
        self.active_favorite_name = name
        return changed

    def _apply_favorites_snapshot(self, envelope: Envelope) -> bool:
        # Snapshots carry the whole list and arrive on connect, which is a second, free
        # answer to cold start alongside the REST seed.
        if not envelope.attributes:
            return False
        self.favorites = list(envelope.attributes)
        return True

    def apply_rest_state(self, payload: dict[str, Any]) -> None:
        """Seed from a ``hub-state`` read."""
        state = (payload or {}).get("state") or {}
        for entry in state.get("shower") or []:
            number = zone_number(entry)
            if number is None:
                continue
            count = (
                self.model.outlets_valve1 if number == 1 else self.model.outlets_valve2
            )
            self.zones[number] = HubZone(
                status=entry.get("status"),
                outlets=outlet_flags(entry.get("outlets"), count),
                temperature=entry.get("temperature"),
                flowrate=entry.get("flowRate"),
            )
        music = (state.get("musicStateModel") or {}).get("status")
        if music is not None:
            self.music_on = str(music).upper() == "ON"
        steam = (state.get("hubSteamState") or {}).get("status")
        if steam is not None:
            self.steam_on = str(steam).upper() == "ON"
        lights = state.get("light")
        if isinstance(lights, list):
            for entry in lights:
                parsed = parse_light_attribute(entry, rest=True)
                if parsed is not None:
                    self._merge_light(*parsed)
        # Top level, beside `state` rather than inside it — and camelCase here, against the
        # all-lowercase `showerwarmup` MQTT sends for the same thing.
        warmup = _flag((payload or {}).get("showerWarmUp"))
        if warmup is not None:
            self.shower_warmup = warmup
        self.last_update = time.time()
