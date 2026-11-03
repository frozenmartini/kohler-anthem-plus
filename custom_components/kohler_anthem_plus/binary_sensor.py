"""Binary sensors.

Two unrelated groups live here:

* **Valve diagnostics** — stream health, and per-zone and at-temperature readings. Mostly
  disabled by default; they matter when something is not behaving, not day to day.
* **Controller outlets** — created *only* on accounts with no Anthem Valve. Where a valve
  exists it owns the outlets, as switches.

The controller's accessory readings (music, steam, the three hub light groups) are also here,
read-only.

The controller's view of a session driven through the valve's own API is unreliable —
measured across 95 such episodes: 51 reported immediately, 12 late, 32 never, and
preset-driven openings never (0 of 15). Outlet entities sourced from it on such an account
would freeze through an unpredictable share of showers, which is worse than not existing.
See ``anthem_plus.models.resolve_outlet_source``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .anthem_plus import HubLightGroup
from .anthem_plus.models import OutletStateSource, resolve_outlet_source
from .blip_hold import OnBlipHold
from .const import (
    DOMAIN,
    EXPOSE_CONTROLLER_WATER_STATE,
    SIGNAL_SECOND_BODY,
    cloud_connection_unique_id,
)
from .coordinator import Controller, KohlerAnthemPlusCoordinator, Valve
from .entity import KohlerControllerEntity, KohlerValveEntity
from .light_board import binary_sensor as board_binary_sensor
from .light_board import entry as board_entry


def second_body_entities(
    coordinator: KohlerAnthemPlusCoordinator, valve: Valve
) -> list[BinarySensorEntity]:
    """The read-only "Active" sensors for a valve's second body: zones 3 and 4."""
    return [ValveZoneActiveSensor(coordinator, valve, zone) for zone in (3, 4)]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up valve diagnostics, and controller outlets where they are the only source."""
    # A Zigbee board lives in the shared boards entry: none of the account's entities below.
    if board_entry.is_board_entry(entry):
        await board_binary_sensor.async_setup_entry(hass, entry, async_add_entities)
        return
    coordinator: KohlerAnthemPlusCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[BinarySensorEntity] = []
    # Valves whose second-body sensors are already added, so the signal never adds twice.
    second_body_added: set[str] = set()

    # One set per valve — each is its own device with its own state and layout.
    for valve in coordinator.valves:
        entities += [
            ValveAtTemperatureSensor(coordinator, valve),
            MqttConnectionSensor(coordinator, valve),
            # "Valve Reachable Online" was a binary sensor here until 2026-10-31; it is a
            # text sensor now (`sensor.ValveReachableOnlineSensor`).
            ValvePresetActiveSensor(coordinator, valve),
        ]
        # One per zone the model actually has. A single-zone valve must not get a "Zone 2"
        # that is permanently off — `model.zones` is the only correct source for this.
        entities += [
            ValveZoneActiveSensor(coordinator, valve, zone) for zone in valve.model.zones
        ]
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

    # Everything derived from SHOWER_VALVE_STS is created on a controller-only account,
    # where it is the only water state there is — and, since 2026-08-18, on a both-devices
    # account too, via EXPOSE_CONTROLLER_WATER_STATE.
    #
    # It does put two contradicting answers on one dashboard during a valve-driven session:
    # the valve reports an open outlet, the controller `status: OFF` with an all-zero array.
    # They are answering different questions and both answers are true. See
    # EXPOSE_CONTROLLER_WATER_STATE for why the second one is worth a row.
    source = resolve_outlet_source(
        bool(coordinator.valves), bool(coordinator.controllers)
    )
    controller_water = source is OutletStateSource.HUB_MQTT or (
        bool(coordinator.controllers) and EXPOSE_CONTROLLER_WATER_STATE
    )

    # One set per controller. An account can carry several — the cloud lists them all and
    # the one stream carries messages for all — and each is its own device with its own
    # state, its own accessories, and its own outlet layout.
    for controller in coordinator.controllers:
        # Stream health and physical-device reachability answer different questions. The
        # MQTT row is account-level transport; Cloud Connection is this controller's own
        # `hub-state.connectionState`, checked after prolonged controller silence.
        entities += [
            ControllerMqttConnectionSensor(coordinator, controller),
            ControllerCloudConnectionSensor(coordinator, controller),
        ]

        capabilities = controller.capabilities

        def attached(present: bool, known: bool = capabilities.known) -> bool:
            """Whether to create an accessory entity.

            ``not known or present``, never plain ``present``: an unread or failed
            configuration leaves every capability False, which is indistinguishable from a
            genuine "no accessories". Erring towards creating means a missed read costs a
            sensor reading unknown, not a silently absent entity.
            """
            return not known or present

        # The accessories are independent of the water path: MUSIC_STS and friends report
        # the controller's own hardware regardless of what drives the valve.
        #
        # Gated on `hub-configuration.parts`, which is the ONLY source of what hardware
        # exists. Message arrival cannot be used: the controller emitted STEAM_STS on this
        # system (10 messages) while `parts` reported it NotConnected, so subscribing would
        # create entities for hardware nobody owns, permanently reading OFF. The light groups
        # use the same gate.
        if attached(capabilities.music):
            entities.append(ControllerMusicSensor(coordinator, controller))
        if attached(capabilities.steam):
            entities.append(ControllerSteamSensor(coordinator, controller))
        if attached(capabilities.light):
            # The hub has exactly three groups, and the REST seed carries all three on
            # every read seen. Created always, whether or not a group has been heard yet:
            # one that has not is `unavailable`, which is honest and keeps entities from
            # appearing mid-session.
            entities += [
                ControllerLightGroupSensor(coordinator, controller, letter)
                for letter in ("a", "b", "c")
            ]

        if controller_water:
            # This controller's layout, not the entry's: a second bathroom need not have
            # the same valve model. See `Controller.model`.
            model = controller.model
            entities += [
                ControllerOutletSensor(coordinator, controller, zone, outlet)
                for zone in model.zones
                for outlet in range(1, model.outlets_in_zone(zone) + 1)
            ]

    async_add_entities(entities)

    # A second physical valve may first become visible after recovery. Never remove
    # a known port's diagnostic just because that valve is temporarily disconnected.
    added_links: set[tuple[str, int]] = set()

    def add_links() -> None:
        new = []
        for controller in coordinator.controllers:
            for port in controller.cloud_watch.links:
                key = (controller.device_id, port)
                if key not in added_links:
                    added_links.add(key)
                    new.append(ControllerValveLinkSensor(coordinator, controller, port))
        if new:
            async_add_entities(new)

    add_links()
    entry.async_on_unload(coordinator.async_add_listener(add_links))


class ValveAtTemperatureSensor(KohlerValveEntity, BinarySensorEntity):
    """On once the system reports reaching its temperature setpoint.

    The device's own ``atTemp`` judgement, not a comparison we make — it matches exactly
    when the touchscreen stops flashing and shows a solid setpoint.

    System-level: carried on the primary valve word even when another zone is the one
    delivering water, so it is right regardless of which zone the main shower is plumbed to.
    Expect a brief lag after a setpoint change, mirroring the screen's re-flash.
    """

    _attr_name = "At Temperature"
    _attr_icon = "mdi:thermometer-check"
    # `HEAT` gives the on/off states the labels "Hot"/"Normal" and the matching colour,
    # which reads better on a dashboard than a bare On/Off. The explicit icon is kept so the
    # thermometer survives — a device class supplies its own icon otherwise.
    _attr_device_class = BinarySensorDeviceClass.HEAT

    def __init__(self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve) -> None:
        super().__init__(coordinator, valve)
        self._attr_unique_id = f"{self._device_id}_at_temperature"

    @property
    def is_on(self) -> bool | None:
        state = self._state
        return None if state is None else state.at_temperature


class ValveDiagnosticBinarySensor(KohlerValveEntity, BinarySensorEntity):
    """Base for valve diagnostics: hidden unless deliberately enabled."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False


class MqttConnectionMixin:
    """The MQTT-health entity, shared by both devices.

    **One stream serves the whole account**, so the valve's copy and the controller's copy
    always read the same value. That redundancy is deliberate: the connection is what every
    entity on *either* device depends on, and someone looking at the Anthem Plus device page
    should not have to know that the diagnostic lives on the valve. On a controller-only
    account there is no valve page for it to live on at all.

    Mixed in ahead of the device base so these properties win the MRO; the base supplies the
    device binding and the diagnostic category.
    """

    _attr_name = "MQTT Connection"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_registry_enabled_default = True
    _attr_entity_registry_visible_default = False

    @property
    def available(self) -> bool:
        return not self.coordinator._closing

    @property
    def is_on(self) -> bool | None:
        stream = self.coordinator.stream
        return None if stream is None else bool(stream.connected)

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        stream = self.coordinator.stream
        return {
            "answer_source": "mqtt",
            "last_error": stream.last_error if stream else None,
            "next_check": datetime.fromtimestamp(stream.next_retry_at, timezone.utc).isoformat() if stream and stream.next_retry_at else None,
        }


class MqttConnectionSensor(MqttConnectionMixin, ValveDiagnosticBinarySensor):
    """Whether the account's push subscription is connected.

    Device reachability is separate. Keepalive detects a broken socket; no message-age
    threshold is a device verdict. Both device copies report the same transport.
    """

    def __init__(self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve) -> None:
        super().__init__(coordinator, valve)
        self._attr_unique_id = f"{self._device_id}_mqtt_connection"


class ControllerDiagnosticBinarySensor(KohlerControllerEntity, BinarySensorEntity):
    """Base for controller diagnostics: hidden unless deliberately enabled."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False


class ControllerMqttConnectionSensor(
    MqttConnectionMixin, ControllerDiagnosticBinarySensor
):
    """The controller's copy of the MQTT-health diagnostic. See :class:`MqttConnectionMixin`.

    Reports identically to the valve's copy — same stream, same account. Pair it with
    ``sensor.anthem_plus_last_update``: connected alongside a stale timestamp is the
    signature of a half-open socket that has not yet failed its keepalive.
    """

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, controller: Controller
    ) -> None:
        super().__init__(coordinator, controller)
        self._attr_unique_id = f"{self._device_id}_mqtt_connection"


class ControllerCloudConnectionSensor(KohlerControllerEntity, BinarySensorEntity):
    """Controller reachability from cloud/own MQTT or a no-PIN local probe.

    Local liveness does not enable cloud control. Enabled, hidden and diagnostic;
    coordinator-owned recovery does not depend on whether this entity is enabled.
    """

    _attr_name = "System Controller Reachable"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_visible_default = False
    _attr_entity_registry_enabled_default = True

    @property
    def available(self) -> bool:
        return not self.coordinator._closing

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, controller: Controller
    ) -> None:
        super().__init__(coordinator, controller)
        self._attr_unique_id = cloud_connection_unique_id(self._device_id)

    @property
    def is_on(self) -> bool | None:
        return self._controller.cloud_watch.connected

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        return self._controller.cloud_watch.attributes


class ControllerValveLinkSensor(KohlerControllerEntity, BinarySensorEntity):
    """A physical controller port's link, independent of GCS cloud reachability."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_registry_enabled_default = False
    _attr_entity_registry_visible_default = False

    def __init__(self, coordinator, controller, port: int) -> None:
        super().__init__(coordinator, controller)
        self._port = port
        self._attr_unique_id = f"{self._device_id}_valve{port}_controller_connection"
        self._attr_name = "Valve Connected to System Controller" if port == 1 else "Valve 2 Connected to System Controller"

    @property
    def available(self) -> bool:
        return not self.coordinator._closing

    @property
    def is_on(self) -> bool | None:
        return self._controller.cloud_watch.links.get(self._port)

    @property
    def extra_state_attributes(self):
        watch = self._controller.cloud_watch
        return {
            "answer_source": "cloud",
            "stale": watch.links_stale,
            "last_error": watch.link_error,
            "last_checked": datetime.fromtimestamp(watch.links_checked, timezone.utc).isoformat() if watch.links_checked else None,
        }


class ValveZoneActiveSensor(KohlerValveEntity, BinarySensorEntity):
    """Whether this zone is actually delivering water.

    **"Active" means flowing, which is not the same as "has outlets assigned".** A paused
    valve keeps its assignment in byte 3 — `0x41` is "paused, outlet 1 still assigned" — but
    no water comes out. This reads the same definition the run-time cutoff detector uses:
    a non-empty mask *and* not paused. Anything else would make the two disagree on screen
    about the state one of them is acting on.

    Diagnostic but **enabled by default**, unlike the stream-health sensors: this is the
    clearest view of what the valve is doing, and its `flowing_for_seconds` attribute is the
    number that decides whether a run-time cutoff is imminent.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_icon = "mdi:water"

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve, zone: int
    ) -> None:
        super().__init__(coordinator, valve)
        self._zone = zone
        self._attr_name = f"Zone {zone} Active"
        self._attr_unique_id = f"{self._device_id}_zone_{zone}_active"

    @property
    def _word(self):
        state = self._state
        return None if state is None else state.zone_word(self._zone)

    @property
    def is_on(self) -> bool | None:
        word = self._word
        if word is None:
            return None
        return bool(word.outlet_mask) and not word.paused

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Enough to see *why* it reads as it does, and how close a cutoff is.

        `seconds_remaining` is the useful one during a shower. It is None when the limit is
        unknown, when the zone is idle, or after a reconnect — the detector drops its timings
        across a gap rather than reporting a duration it cannot stand behind, and this shows
        that honestly instead of substituting a zero.
        """
        word = self._word
        if word is None:
            return {}
        model = self._valve.model
        # A second-body zone (3 or 4) has no outlet count in the model: three bits, numbered
        # after the first body's outlets, and the user works out which is which.
        second_body = self._zone > 2
        if second_body:
            base = model.total_outlets + (self._zone - 3) * 3
            bits = range(3)
        else:
            base = sum(model.outlets_in_zone(z) for z in model.zones if z < self._zone)
            bits = range(model.outlets_in_zone(self._zone))
        attributes: dict[str, object] = {
            "outlet_mask": f"0x{word.outlet_mask:02X}",
            # The outlets this zone would resume to — present even while paused, which is
            # exactly when `is_on` is False but the assignment still matters.
            "assigned_outlets": [base + bit + 1 for bit in bits if word.outlet(bit)],
            "paused": word.paused,
        }
        flowing_for = self._valve.zone_flowing_for(self._zone)
        attributes["flowing_for_seconds"] = (
            None if flowing_for is None else round(flowing_for, 1)
        )
        limits = self._valve.run_time_limits_for_zone(self._zone)
        attributes["run_time_limit_seconds"] = list(limits)
        attributes["seconds_remaining"] = (
            None
            if flowing_for is None or not limits
            else round(min(limits) - flowing_for, 1)
        )
        return attributes


class ValvePresetActiveSensor(KohlerValveEntity, BinarySensorEntity):
    """Whether a stored preset or experience is currently driving the valve.

    From `presetOrExperienceId`, and it answers **"is a preset driving this"** — never "is
    water running". Two consequences worth knowing, both measured:

    * It **latches for the whole session.** Changing temperature, flow, or which outlets are
      open does not clear it, so it stays on even once the shower bears no resemblance to the
      preset as saved.
    * It is cleared by **both pause and stop** — any `0x40` or `00`/`00`.

    Opening an outlet directly leaves this off with water flowing, which is the normal case
    for anything driven from Home Assistant — the Shower switch included: it sends preset 1's
    stored words as a plain valve write and no longer starts a preset, so this stays off
    while that default shower runs.

    It also has a bearing on the run-time cutoff: a cutoff during a preset-driven session
    (presets 2-10, however started) pauses *every* zone the preset owns, not only the
    one that expired.

    **Known false negative: a preset started during warm-up.** The valve applies the preset's
    valve word but never sets `presetOrExperienceId`, so this reads OFF while the preset is
    demonstrably in effect — and it does not correct itself when warm-up ends, because
    warm-up ending pauses the valve and ends the session. All 12 `warmUpInProgress` samples
    in the capture corpus carry a preset id of `0`. This is the device's behaviour, not a
    decode problem, and it is reported rather than papered over: guessing "a preset is
    probably running" from a warm-up flag would be inventing state. Pair it with
    `select.anthem_valve_warmup` and the valve word if the distinction matters. Full evidence in `docs/gcs/api.md`.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "Preset Active"
    _attr_icon = "mdi:playlist-star"

    def __init__(self, coordinator: KohlerAnthemPlusCoordinator, valve: Valve) -> None:
        super().__init__(coordinator, valve)
        self._attr_unique_id = f"{self._device_id}_preset_active"

    @property
    def is_on(self) -> bool | None:
        state = self._state
        return None if state is None or not self._valve.cloud_watch.favorite_ready else state.active_preset_id is not None

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        state = self._state
        if state is None:
            return {}
        preset_id = state.active_preset_id
        preset = state.presets.get(preset_id) if preset_id is not None else None
        return {
            "preset_id": preset_id,
            # None rather than a placeholder when the id is one no stored preset matches:
            # ids are slots, and an experience run from the controller shares the id space
            # without appearing in `presets` at all.
            "preset_name": preset.name if preset else None,
        }


class ControllerAccessorySensor(KohlerControllerEntity, BinarySensorEntity):
    """Base for the controller's accessory on/off sensors.

    Each is created only when ``hub-configuration.parts`` reports the hardware attached, and
    each reads a single boolean the controller pushes for that subsystem. Independent of the
    water path — these are the controller's own hardware, reported the same way whatever
    drives the shower, so they are unaffected by the valve-versus-controller split that
    governs the outlet entities.

    Both are on/off only. The controller reports no detail on these channels, and the
    REST equivalents are cached: ``amplifierSettings.monoVolume`` was observed not following
    a live volume change made on the touchscreen, so a volume entity built on it would lie.
    """

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, controller: Controller, key: str
    ) -> None:
        super().__init__(coordinator, controller)
        self._key = key
        self._attr_unique_id = f"{self._device_id}_{key}"

    @property
    def is_on(self) -> bool | None:
        state = self._state
        return None if state is None else getattr(state, f"{self._key}_on")


class ControllerMusicSensor(ControllerAccessorySensor):
    """Whether the controller's amplifier is playing. From ``MUSIC_STS``.

    The only accessory exercised live on the tested system — 24 clean state transitions in
    the captures. Note ``parts`` reports the amplifier under **``amplifier``**, while the
    ``music`` key is null, so a presence check must look at both.
    """

    _attr_name = "Music"
    _attr_icon = "mdi:music"

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, controller: Controller
    ) -> None:
        super().__init__(coordinator, controller, "music")


class ControllerSteamSensor(ControllerAccessorySensor):
    """Whether the steam generator is running. From ``STEAM_STS``.

    **Never exercised** — no steam is attached to the tested system. The captured messages
    do carry a populated attribute (``status``, ``totaltime``, ``temperature``,
    ``starttime``), so the shape is known even though the ON case has never been seen.
    """

    _attr_name = "Steam"
    _attr_icon = "mdi:hot-tub"

    def __init__(
        self, coordinator: KohlerAnthemPlusCoordinator, controller: Controller
    ) -> None:
        super().__init__(coordinator, controller, "steam")


# The hub's hue and saturation run 0-254.
HUB_COLOR_MAX = 254


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


class ControllerLightGroupSensor(KohlerControllerEntity, BinarySensorEntity):
    """One hub light group, as the hub last reported it. Read-only.

    The hub groups its bulbs: the touchscreen sets a *group*, and ``LIGHT_STS`` speaks for the
    group, never for a single bulb. The controller reports up to three (``groupA``..``groupC``)
    and one sensor is created for each on every controller that has lighting attached.

    **A sensor, not a light** (owner, 2026-10-13). Kohler's cloud has no light command, so an
    entity with a toggle would promise something that cannot happen, and the Anthem Plus card
    is for reading. Switchable lights belong to a separate Zigbee Anthema device, later.
    Step 0 of the lighting work (0.5.0) built these as ``light`` entities; their unique ids are
    reused here, in this domain, and ``__init__._REMOVED_DOMAINS`` clears the old rows.

    No ``device_class``: Home Assistant's ``light`` class reads "Detected" / "Clear", and the
    card should say On / Off. Brightness, colour and the group's last error are attributes, so
    the detail view shows them without nine extra entities. Every attribute is always present,
    ``None`` when unknown, and keeps the hub's last value while the group is off.

    The hub's view has limits that are documented in ``docs/user_guide.md`` § Light groups.
    """

    def __init__(
        self,
        coordinator: KohlerAnthemPlusCoordinator,
        controller: Controller,
        letter: str,
    ) -> None:
        super().__init__(coordinator, controller)
        self._group_name = f"group{letter.upper()}"
        self._attr_name = f"Light group {letter.upper()}"
        self._attr_unique_id = f"{self._device_id}_light_group_{letter}"
        # Keeps the hub's OFF-ON-OFF on "stop all" from showing its ON; see `blip_hold`.
        self._blip = OnBlipHold(self.async_write_ha_state)

    @property
    def _group(self) -> HubLightGroup | None:
        """The group's state, or None until the hub has said anything about it."""
        state = self._state
        if state is None:
            return None
        group = state.lights.get(self._group_name)
        return group if group is not None and group.seen else None

    @property
    def available(self) -> bool:
        return super().available and self._group is not None

    @property
    def is_on(self) -> bool | None:
        group = self._group
        return None if group is None else self._blip.show(group.is_on)

    @property
    def icon(self) -> str:
        return "mdi:lightbulb-group" if self.is_on else "mdi:lightbulb-group-off"

    @callback
    def _handle_coordinator_update(self) -> None:
        group = self._group
        self._blip.feed(self.hass, None if group is None else group.is_on)
        super()._handle_coordinator_update()

    async def async_will_remove_from_hass(self) -> None:
        self._blip.cancel()
        await super().async_will_remove_from_hass()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        group = self._group
        settings = self._controller.capabilities.light_settings.get(self._group_name, {})
        multicolor = str(settings.get("multiColor", "")).strip().lower()

        kelvin = None
        hs_color = None
        if group is not None:
            mireds = group.color_temp_mireds
            # No range clamp: with no light entity there is no Home Assistant range to
            # respect, and the hub's 145-380 mireds is 2632-6897 K, shown as sent.
            if mireds is not None and mireds > 0:
                kelvin = round(1_000_000 / mireds)
            # Hue and saturation only count as a colour together. The clamp is for the
            # out-of-range values the hub sends now and then. Clamp before scaling so
            # even a huge parsed integer cannot overflow the float conversion.
            if group.hue is not None and group.saturation is not None:
                hs_color = [
                    round(_clamp(group.hue, 0, HUB_COLOR_MAX) * 360 / HUB_COLOR_MAX, 1),
                    round(_clamp(group.saturation, 0, HUB_COLOR_MAX) * 100 / HUB_COLOR_MAX, 1),
                ]
        return {
            "hub_group": self._group_name,
            # As the hub sent it, unclamped (the captures contain "110").
            "brightness_percent": None if group is None else group.brightness_pct,
            "color_name": None if group is None else group.color_name,
            "color_temp_kelvin": kelvin,
            "hs_color": hs_color,
            # `error_code` "1136" with `error_state` "1" is the hub's sticky "a listed
            # light did not answer"; "0" / "0" is healthy. The hub repeats it on every group.
            "error_code": None if group is None else group.error_code,
            "error_state": None if group is None else group.error_state,
            "multicolor": {"true": True, "false": False}.get(multicolor),
            "connectivity": settings.get("connectivity"),
        }


class ControllerOutletSensor(KohlerControllerEntity, BinarySensorEntity):
    """One outlet within one zone, as the controller reports it.

    **This is the controller's belief, not the plumbing.** It does not observe a
    valve-driven session, so during one it reads OFF with an all-zero array while water is
    running — the **Anthem Valve** outlet sensors are what answer "is water coming out of
    this outlet". What these rows answer instead is "does the controller know", which is
    what decides whether its ``stopall`` and its 60-minute session ceiling apply.

    ``Controller.water_is_running`` is the any-of over exactly these, and backs both
    Anthem Plus switches, so a switch here can never disagree with the rows beneath it.

    Addressed per zone for the same reason as the valve's switches: the controller's data is
    per zone, and a global numbering needs a model-dependent split that can be got wrong.
    Each zone reports a **6-slot array padded regardless of hardware**, so only the leading
    slots belonging to that zone's valve carry meaning — reading all six would give a
    2-outlet valve six outlets.
    """

    _attr_icon = "mdi:shower-head"

    def __init__(
        self,
        coordinator: KohlerAnthemPlusCoordinator,
        controller: Controller,
        zone: int,
        outlet: int,
    ) -> None:
        super().__init__(coordinator, controller)
        self._zone = zone
        self._outlet = outlet
        self._attr_name = f"Zone {zone} Outlet {outlet}"
        self._attr_unique_id = f"{self._device_id}_zone_{zone}_outlet_{outlet}"

    @property
    def available(self) -> bool:
        return super().available and not self._controller.water_link_failed

    @property
    def is_on(self) -> bool | None:
        state = self._state
        if state is None:
            return None
        zone = state.zones.get(self._zone)
        if zone is None:
            return None
        if self._outlet - 1 >= len(zone.outlets):
            return None
        return zone.outlets[self._outlet - 1]
