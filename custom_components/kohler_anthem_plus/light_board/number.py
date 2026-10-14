"""A light board's timings (the board protocol §6.3).

* **Settle time** — how long the board waits for the hub's commands to settle before it
  acts on them.
* **Re-arm time** — how long after one press the button takes another.
* **Release after** — how long a shortcut press stays held before the board reports Off
  itself. 0 is never; the board refuses 1–9, and that refusal is the error shown.

Each write sends its own key only. The new value arrives on the stream; the number never
shows a value the board has not reported.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import BoardCoordinator
from .entity import BoardEntity
from .state import BoardState


@dataclass(frozen=True, kw_only=True)
class BoardNumberDescription(NumberEntityDescription):
    value: Callable[[BoardState], int | None]


NUMBERS = (
    BoardNumberDescription(
        key="settle_ms",
        name="Settle time",
        icon="mdi:timer-cog-outline",
        device_class=NumberDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        native_min_value=200,
        native_max_value=10000,
        native_step=100,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        value=lambda s: s.settle_ms,
    ),
    BoardNumberDescription(
        key="rearm_ms",
        name="Re-arm time",
        icon="mdi:timer-refresh-outline",
        device_class=NumberDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        native_min_value=0,
        native_max_value=30000,
        native_step=100,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        value=lambda s: s.rearm_ms,
    ),
    BoardNumberDescription(
        key="off_after_s",
        name="Release after",
        icon="mdi:timer-off-outline",
        device_class=NumberDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        native_min_value=0,
        native_max_value=3600,
        native_step=10,
        mode=NumberMode.BOX,
        entity_category=EntityCategory.CONFIG,
        value=lambda s: s.off_after_s,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: BoardCoordinator = entry.runtime_data
    async_add_entities(BoardNumber(coordinator, d) for d in NUMBERS)


class BoardNumber(BoardEntity, NumberEntity):
    entity_description: BoardNumberDescription

    def __init__(
        self, coordinator: BoardCoordinator, description: BoardNumberDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> int | None:
        return self.entity_description.value(self.board)

    async def async_set_native_value(self, value: float) -> None:
        # The toast names the field; the board's own message is never shown.
        await self.coordinator.set_settings(
            errors={"bad_request": f"refused that {self.entity_description.name} value"},
            **{self.entity_description.key: int(value)},
        )
