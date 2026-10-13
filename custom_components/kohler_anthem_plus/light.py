"""Lights — one per hub light group, display-only.

The hub groups its bulbs: the touchscreen sets a *group*, and ``LIGHT_STS`` speaks for the
group, never for a single bulb. The controller reports up to three (``groupA``..``groupC``),
and one entity is created for each of them on every controller that has lighting attached.

**These lights show; they do not command.** The hub has no light command in Kohler's cloud
API, so turning one on or off from Home Assistant does nothing: no error, no message, and the
card snaps back to whatever the hub last reported. That is deliberate (owner, 2026-10-13: it
"should show nothing") — an error here would only tell the user something they can see on
the card. The state follows the touchscreen, and the group's last error is an attribute.

The hub's view has limits that are documented in ``docs/user_guide.md`` § Light groups.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .anthem_plus import HubLightGroup
from .blip_hold import OnBlipHold
from .const import DOMAIN
from .coordinator import Controller, KohlerAnthemPlusCoordinator
from .entity import KohlerControllerEntity

_LOGGER = logging.getLogger(__name__)

# Kelvin range advertised to Home Assistant. The hub sends 145-380 mireds, about 2632-6897 K,
# so a reported value can fall outside this; it is clamped into range rather than refused.
MIN_KELVIN = 2000
MAX_KELVIN = 6500

# The hub's hue and saturation run 0-254.
HUB_COLOR_MAX = 254


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create three light groups on every controller that has lighting attached."""
    coordinator: KohlerAnthemPlusCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[LightEntity] = []

    for controller in coordinator.controllers:
        capabilities = controller.capabilities

        def attached(present: bool, known: bool = capabilities.known) -> bool:
            """Whether to create an accessory entity.

            ``not known or present``, never plain ``present``: an unread or failed
            configuration leaves every capability False, which is indistinguishable from a
            genuine "no accessories". Erring towards creating means a missed read costs a
            light reading unavailable, not a silently absent entity.
            """
            return not known or present

        # Gated on `hub-configuration.parts`, the only source of what hardware exists.
        # Message arrival cannot be used: the controller emits LIGHT_STS even where `parts`
        # reports no lighting.
        if attached(capabilities.light):
            # The hub has exactly three groups, and the REST seed carries all three on
            # every read seen. Created always, whether or not a group has been heard yet:
            # one that has not is `unavailable`, which is honest and keeps entities from
            # appearing mid-session.
            entities += [
                ControllerLightGroup(coordinator, controller, letter)
                for letter in ("a", "b", "c")
            ]

    async_add_entities(entities)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


class ControllerLightGroup(KohlerControllerEntity, LightEntity):
    """One hub light group, as the hub last reported it. Display-only."""

    _attr_icon = "mdi:lightbulb-group"
    # Home Assistant requires the current mode to be in this set, and the hub pushes a
    # colour temperature even to a group of brightness-only bulbs, so the set cannot follow
    # the group's `multiColor`. BRIGHTNESS is left out on purpose: Home Assistant refuses it
    # alongside other colour modes.
    _attr_supported_color_modes = {ColorMode.COLOR_TEMP, ColorMode.HS}
    _attr_min_color_temp_kelvin = MIN_KELVIN
    _attr_max_color_temp_kelvin = MAX_KELVIN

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

    @callback
    def _handle_coordinator_update(self) -> None:
        group = self._group
        self._blip.feed(self.hass, None if group is None else group.is_on)
        super()._handle_coordinator_update()

    async def async_will_remove_from_hass(self) -> None:
        self._blip.cancel()
        await super().async_will_remove_from_hass()

    @property
    def brightness(self) -> int | None:
        group = self._group
        if group is None or group.brightness_pct is None:
            return None
        # Linear on the hub's percentage. The hub sends out-of-range values now and then
        # ("110" is in the captures), hence the clamp.
        return int(_clamp(round(group.brightness_pct * 255 / 100), 0, 255))

    @property
    def _mireds(self) -> int | None:
        group = self._group
        if group is None or group.color_temp_mireds is None or group.color_temp_mireds <= 0:
            return None
        return group.color_temp_mireds

    @property
    def _has_colour(self) -> bool:
        group = self._group
        return group is not None and group.hue is not None and group.saturation is not None

    @property
    def color_mode(self) -> ColorMode:
        """Always one of ``supported_color_modes``.

        A colour temperature wins when the hub sends one; hue and saturation otherwise. A
        group that reports neither (a bare brightness) is shown as a colour temperature with
        no value, because BRIGHTNESS cannot sit beside the other two.
        """
        if self._mireds is not None:
            return ColorMode.COLOR_TEMP
        if self._has_colour:
            return ColorMode.HS
        return ColorMode.COLOR_TEMP

    @property
    def hs_color(self) -> tuple[float, float] | None:
        group = self._group
        if group is None or not self._has_colour:
            return None
        return (
            _clamp(group.hue * 360 / HUB_COLOR_MAX, 0, 360),
            _clamp(group.saturation * 100 / HUB_COLOR_MAX, 0, 100),
        )

    @property
    def color_temp_kelvin(self) -> int | None:
        mireds = self._mireds
        if mireds is None:
            return None
        return int(_clamp(round(1_000_000 / mireds), MIN_KELVIN, MAX_KELVIN))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        group = self._group
        settings = self._controller.capabilities.light_settings.get(self._group_name, {})
        multicolor = str(settings.get("multiColor", "")).strip().lower()
        return {
            "hub_group": self._group_name,
            # As the hub sent it, unclamped: this is the hub's number, `brightness` is
            # Home Assistant's.
            "brightness_percent": None if group is None else group.brightness_pct,
            "color_name": None if group is None else group.color_name,
            # `error_code` "1136" with `error_state` "1" is the hub's sticky "a listed
            # light did not answer"; "0" / "0" is healthy. The hub repeats it on every group.
            "error_code": None if group is None else group.error_code,
            "error_state": None if group is None else group.error_state,
            "multicolor": {"true": True, "false": False}.get(multicolor),
            "connectivity": settings.get("connectivity"),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Do nothing. The hub cannot be commanded from here; see the module docstring."""
        _LOGGER.debug("%s: turn_on ignored, this light is display-only", self.entity_id)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Do nothing. The hub cannot be commanded from here; see the module docstring."""
        _LOGGER.debug("%s: turn_off ignored, this light is display-only", self.entity_id)
        self.async_write_ha_state()
