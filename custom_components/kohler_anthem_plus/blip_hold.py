"""Hold back an ON that follows an OFF too closely to be believed.

On "stop all" (the System switch's off) the hub publishes each light group that was on as
OFF, then ON 0.2-0.45 s later, then OFF again 0.2-0.35 s after that. It did so on every stop
all captured from 2026-10-07 to 2026-10-13, with or without a board in the group, and with
no On on the radio. The ON is the hub's own blip, and the lights stay off. Shower and music
report one clean OFF on the same command, so only the lights need this.

An ON arriving within ``BLIP_HOLD_SECONDS`` of an OFF is held for that long and shown only
if no OFF follows. That keeps the blip off the card and out of the history. The cost is that
a real ON that soon after an OFF shows up to that much late. The light group binary sensors
(``binary_sensor.py``) and the System switch's lighting part (``switch.py``) each keep one.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later

BLIP_HOLD_SECONDS = 1.0


class OnBlipHold:
    """One on/off reading, with a quick OFF-ON-OFF kept from showing its ON.

    Feed it every reading with :meth:`feed`, and show :meth:`show` of the reading instead of
    the reading itself. ``release`` is called when a held ON outlives the window and should
    now be shown. Call :meth:`cancel` when the entity is removed.
    """

    def __init__(self, release: Callable[[], None]) -> None:
        self._release = release
        self._last: bool | None = None
        self._off_at: float | None = None
        self._cancel: CALLBACK_TYPE | None = None

    def show(self, value: bool | None) -> bool | None:
        """The reading as it should be shown: False while an ON is held."""
        return False if value is True and self._cancel is not None else value

    def feed(self, hass: HomeAssistant, value: bool | None) -> None:
        now = time.monotonic()
        if value is True:
            if (
                self._last is False
                and self._off_at is not None
                and now - self._off_at < BLIP_HOLD_SECONDS
                and self._cancel is None
            ):
                self._cancel = async_call_later(hass, BLIP_HOLD_SECONDS, self._elapsed)
        else:
            # An OFF drops a held ON; an unknown (a reseed, an unseen group) drops it too.
            self.cancel()
            if value is False and self._last is not False:
                self._off_at = now
        self._last = value

    @callback
    def _elapsed(self, _now: Any) -> None:
        """The held ON was not taken back: show it."""
        self._cancel = None
        self._release()

    def cancel(self) -> None:
        if self._cancel is not None:
            self._cancel()
            self._cancel = None
