"""Hub following: notice when the hub's light group stops following a board.

A board stands in a hub light group as a fake bulb. When it changes its own light (from
Home Assistant, ``light.by`` ``api``, or ``ha`` before firmware 0.7.0; or by itself,
``self``), the hub reads the change and, as long as the board is alone in the group, its
``LIGHT_STS`` for the group follows. With a second bulb in the group it does not. So:
when a change of the board's own is not followed within its window
(``FOLLOW_WINDOW_ON_SECONDS``, 20 s, for On; ``FOLLOW_WINDOW_OFF_SECONDS``, 7 s, for Off),
``FOLLOW_MISSES_TO_RAISE`` (2) times in a row, a Repairs issue names the board and its
group; the first change the hub follows clears it.

**The inputs.** The group is the board's own ``zigbee.group`` (``BoardState.zigbee_group``):
nobody picks it and HA does not guess it. The hub's side is the one Anthem Plus controller
across the Kohler account entries (``coordinator.one_controller``, the rule
``hub_device_id`` uses), read through ``controller.state.lights["group<letter>"]`` and its
``changed_at``, the moment its ``is_on`` last moved. Nothing is written to the account and
nothing is sent to the board, the hub or the cloud.

**Why 20 s, 7 s and twice** (the owner's, 2026-10-23). The hub holds a reported On for about
16-19 s and has taken up to 44.6 s; it shows an Off in 1-5 s, 7.9 s at most. A followed change
resets the count, so a single slow hold never raises the card; two slow ones in a row can,
and the card clears at the next change the hub follows.

**Followed** means a reading of the group that is ``seen``, equals the board's new state,
moved at or after the change (``changed_at >= started_at``; the account's REST reseed stamps
``changed_at`` again without a move, and that stamp is not taken), and stands for
``FOLLOW_BLIP_SECONDS`` (1.0 s, the same as ``blip_hold.BLIP_HOLD_SECONDS``). On "stop all"
the hub publishes OFF, ON, OFF within about 0.7 s; the ON is taken back inside the second,
so it never stands. The OFF that ends such a blip does not follow a board's Off made
before the blip's first OFF: that OFF is the hub's own stop all. A board's Off made after
it is judged as usual.

**The stand runs after the window.** The hub's reading must arrive inside the window; its
``FOLLOW_BLIP_SECONDS`` stand may finish after it, so the window's timer ends that much later
(21 s, 8 s). The timer wins at its end: a reading still standing then, which can only be one
that arrived after the window, is a miss.

**Not watched, and not judged.** A change by the Zigbee controller (``zigbee``, ``hub``
before 0.7.0) or a ``restore`` starts no watch. Neither does a change while the board has
no group, while there is no controller or several, while the hub has not reported the
group yet, or while the cloud link is down (the account coordinator's
``last_update_success`` false, or the controller's ``cloud_watch.operational`` false). An
open watch is closed without a verdict when the cloud link or the board goes down, when the
group is no longer heard, when the account is reloaded, or when the Zigbee controller
changes the board itself (the touchscreen, for one): its change wins over the one being
watched (owner, 2026-10-23). The first state after the start,
and the first after the board was unavailable, only seeds: a change made while HA was away
could only miss.

**Known limit.** A change the hub already shows is a miss: the hub does not republish a
group whose state did not change, so nothing newer than the change arrives. Out of step only
happens after a miss, so a board alone in its group catches up at its next change.

Nothing is persisted: a reload or a restart starts the count at zero and clears the card.
Logging is at debug only; the card is the signal.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later

from ..const import (
    DOMAIN,
    FOLLOW_BLIP_SECONDS,
    FOLLOW_MISSES_TO_RAISE,
    FOLLOW_WINDOW_OFF_SECONDS,
    FOLLOW_WINDOW_ON_SECONDS,
    ISSUE_HUB_NOT_FOLLOWING,
)
from .coordinator import one_controller

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .coordinator import BoardCoordinator

_LOGGER = logging.getLogger(__name__)

# The ``light.by`` values that are the board's own change: HA's ``POST /light`` (``api``;
# ``ha`` before firmware 0.7.0) and the board's own Off (``self``).
OWN_BY = ("api", "ha", "self")


class HubFollowing:
    """One board's watch. Built by ``entry`` after the Mirror, closed when the board stops."""

    def __init__(
        self, hass: HomeAssistant, coordinator: BoardCoordinator, entry: ConfigEntry
    ) -> None:
        self.hass = hass
        self._coordinator = coordinator
        self._entry = entry
        self._issue_id = f"{ISSUE_HUB_NOT_FOLLOWING}_{coordinator.board_id}"
        # The board's last ``light.on`` (1 / 0 / None) and group letter.
        self._prev_on: int | None = None
        self._group: str | None = None
        # The next board state seeds only: true at the start and after the board was down.
        self._was_down = True
        # The open watch: ``_started_at`` is None when none is open.
        self._wanted_on: bool | None = None
        self._started_at: float | None = None
        self._misses = 0
        self._issue_open = False
        self._window: CALLBACK_TYPE | None = None
        self._hold: CALLBACK_TYPE | None = None
        # The one account coordinator and its controller, re-resolved on every board state.
        self._acct: Any = None
        self._controller: Any = None
        self._unsub_acct: CALLBACK_TYPE | None = None
        self._unsub_board: CALLBACK_TYPE | None = None
        # The group's last move ``(is_on, changed_at)``, and the first OFF of the last
        # stop-all blip (an ON within FOLLOW_BLIP_SECONDS of the OFF before it).
        self._last_reading: tuple[bool | None, float] | None = None
        self._blip_first_off_at: float | None = None
        # The last "not watching" cause logged, so each is logged once.
        self._logged_cause: str | None = None
        self._closed = False

    @property
    def _name(self) -> str:
        return self._coordinator.board_name

    # -- Start and stop ------------------------------------------------------- #
    async def async_start(self) -> None:
        """Listen to the board. The account is found at the board's first state."""
        self._unsub_board = self._coordinator.async_add_listener(self._on_board)

    @callback
    def async_stop(self) -> None:
        """When the board stops: no timer, listener or card outlives the board's runtime."""
        self._closed = True
        self._close()
        if self._unsub_board is not None:
            self._unsub_board()
            self._unsub_board = None
        if self._unsub_acct is not None:
            self._unsub_acct()
            self._unsub_acct = None
        self._clear_issue()  # CLEAR:unload

    # -- The board ------------------------------------------------------------ #
    @callback
    def _on_board(self) -> None:
        """Every board state, and every loss of the board."""
        if self._closed:
            return
        self._resolve()
        coordinator = self._coordinator
        state = coordinator.data
        if not coordinator.last_update_success or state is None:
            self._close_unjudged("board unavailable")
            self._was_down = True
            return
        group = state.zigbee_group
        on = state.light_on
        if group != self._group:
            # Re-paired into another group (or out of one): the old card is stale.
            self._close_unjudged("zigbee group changed")
            self._misses = 0
            self._clear_issue()
            self._group = group
            self._last_reading = None
            self._blip_first_off_at = None
            self._was_down = False
            self._prev_on = on
            return
        if self._was_down:
            self._was_down = False
            self._prev_on = on
            return
        prev, self._prev_on = self._prev_on, on
        if prev is None or on is None or on == prev:
            return
        if state.light_by not in OWN_BY:  # GUARD:by
            # The controller's own change wins: the watched target can no longer be followed.
            self._close_unjudged(f"changed by {state.light_by}")
            return
        cause = self._why_not_watch(group)
        if cause is not None:
            if cause != self._logged_cause:
                self._logged_cause = cause
                _LOGGER.debug("Zigbee board %s: not watching (%s)", self._name, cause)
            return
        self._start(bool(on), state.light_by)

    def _why_not_watch(self, group: str | None) -> str | None:
        if group is None:
            return "no zigbee group"
        if self._controller is None:
            return "no hub controller or several"
        if not self._cloud_ok():
            return "cloud link down"
        if self._read_group() is None:
            return "group not heard yet"
        return None

    def _start(self, wanted_on: bool, by: str | None) -> None:
        """A new watch replaces an open one: the hub is expected to follow the latest."""
        self._close()
        self._wanted_on = wanted_on
        self._started_at = time.monotonic()
        self._logged_cause = None
        _LOGGER.debug(
            "Zigbee board %s: %s by %s; watching group %s",
            self._name,
            "On" if wanted_on else "Off",
            by,
            self._group,
        )
        self._window = async_call_later(
            self.hass, self._window_seconds() + FOLLOW_BLIP_SECONDS, self._window_end
        )
        # The reading the hub shows now is older than the change, so it cannot satisfy
        # (``changed_at >= started_at``); noted, so a reseed's stamp of it is known for
        # one, and judged all the same, by the one rule.
        group = self._read_group()
        self._note_reading(group)
        self._judge(group)

    # -- The account ---------------------------------------------------------- #
    def _resolve(self) -> None:
        """Bind to the one controller's account coordinator, or to none. A reload of the
        account brings a new coordinator: the old one's state is frozen, so rebind."""
        found = one_controller(self.hass)
        acct = controller = None
        if found is not None and hasattr(found[1], "async_add_listener"):
            _entry_id, acct, controller = found
        if acct is self._acct and controller is self._controller:
            return
        self._close_unjudged("hub controller changed")
        if self._unsub_acct is not None:
            self._unsub_acct()
            self._unsub_acct = None
        self._acct, self._controller = acct, controller
        self._last_reading = None
        self._blip_first_off_at = None
        if acct is not None:
            self._unsub_acct = acct.async_add_listener(self._on_account)

    @callback
    def _on_account(self) -> None:
        """Every message from the hub, and every change of the account's link."""
        if self._closed:
            return
        group = self._read_group()
        self._note_reading(group)
        if self._started_at is None:
            return
        if not self._cloud_ok():
            return
        if group is None:
            self._close_unjudged("group not heard yet")
            return
        self._judge(group)

    def _judge(self, group: Any) -> None:
        """A satisfying reading must stand before it counts; one that no longer
        satisfies stops the clock."""
        if self._satisfied(group):
            if self._hold is None:
                self._hold = async_call_later(self.hass, FOLLOW_BLIP_SECONDS, self._stood)  # FOLLOW:stand
        else:
            self._cancel_hold()

    def _cloud_up(self) -> bool:
        acct = self._acct
        if acct is None or not getattr(acct, "last_update_success", True):
            return False
        return bool(getattr(getattr(self._controller, "cloud_watch", None), "operational", True))

    def _cloud_ok(self) -> bool:
        """False while the cloud link is down, and an open watch closes, not judged."""
        if not self._cloud_up():  # GUARD:cloud
            self._close_unjudged("cloud link down")
            return False
        return True

    def _read_group(self) -> Any:
        """The hub's reading of the board's group, or None until the hub has reported it.
        Read from the controller's state, never from the account coordinator's ``data``."""
        if self._controller is None or self._group is None:
            return None
        lights = getattr(getattr(self._controller, "state", None), "lights", None)
        if not isinstance(lights, dict):
            return None
        group = lights.get(f"group{self._group}")
        return group if group is not None and getattr(group, "seen", False) else None

    def _note_reading(self, group: Any) -> None:
        """Remember the group's last move, and the first OFF of a stop-all blip.

        The same on/off with a new ``changed_at`` is not a move: the account's REST reseed
        (a manual refresh, with the link up) forgets every group and reads it back, which
        stamps ``changed_at`` again."""
        changed_at = getattr(group, "changed_at", None)
        if changed_at is None:
            return
        prev = self._last_reading
        if prev is not None and (prev[1] == changed_at or prev[0] == group.is_on):
            return
        if group.is_on is True:
            if prev is not None and prev[0] is False and changed_at - prev[1] < FOLLOW_BLIP_SECONDS:
                self._blip_first_off_at = prev[1]
            else:
                self._blip_first_off_at = None
        self._last_reading = (group.is_on, changed_at)

    def _moved_at(self, group: Any) -> float | None:
        """When the group's on/off last moved: the noted move when it shows the same on/off
        (a reseed's stamp is newer and means nothing), else the group's own stamp."""
        last = self._last_reading
        if last is not None and last[0] == group.is_on:
            return last[1]
        return group.changed_at

    def _satisfied(self, group: Any) -> bool:
        """The reading is the board's new state, and newer than the change."""
        moved_at = None if group is None else self._moved_at(group)
        return (
            self._started_at is not None
            and group is not None
            and group.is_on == self._wanted_on
            and moved_at is not None and moved_at >= self._started_at  # FOLLOW:fresh
            and not (
                # The OFF that ends a stop-all blip, for an Off made before the blip.
                self._wanted_on is False
                and self._blip_first_off_at is not None
                and self._started_at <= self._blip_first_off_at
            )
        )

    # -- The verdicts --------------------------------------------------------- #
    @callback
    def _stood(self, _now: Any) -> None:
        """A satisfying reading stood for FOLLOW_BLIP_SECONDS: followed, if it still does."""
        self._hold = None
        if self._closed or self._started_at is None:
            return
        group = self._read_group()
        if not self._satisfied(group):
            return
        _LOGGER.debug(
            "Zigbee board %s: group %s followed after %.1f s",
            self._name,
            self._group,
            self._moved_at(group) - self._started_at,
        )
        self._close()
        self._misses = 0
        self._clear_issue()

    def _window_seconds(self) -> float:
        """The window for the wanted state, read at call time so a test can patch it."""
        return FOLLOW_WINDOW_ON_SECONDS if self._wanted_on else FOLLOW_WINDOW_OFF_SECONDS

    @callback
    def _window_end(self, _now: Any) -> None:
        self._window = None
        if self._closed or self._started_at is None:
            return
        if not self._cloud_ok():
            return
        self._missed()

    def _missed(self) -> None:
        self._misses += 1
        _LOGGER.debug(
            "Zigbee board %s: group %s did not follow within %g s (miss %d of %d)",
            self._name,
            self._group,
            self._window_seconds(),
            self._misses,
            FOLLOW_MISSES_TO_RAISE,
        )
        self._close()
        if self._misses >= FOLLOW_MISSES_TO_RAISE:  # RAISE:count
            self._raise_issue()

    # -- The watch and the card ----------------------------------------------- #
    def _close(self) -> None:
        """End the open watch, if any, and both its timers."""
        self._wanted_on = None
        self._started_at = None
        if self._window is not None:
            self._window()
            self._window = None
        self._cancel_hold()

    def _close_unjudged(self, cause: str) -> None:
        if self._started_at is None:
            return
        _LOGGER.debug("Zigbee board %s: watch closed, not judged (%s)", self._name, cause)
        self._close()

    def _cancel_hold(self) -> None:
        if self._hold is not None:
            self._hold()
            self._hold = None

    def _raise_issue(self) -> None:
        """One card per board; raising it again while open replaces it with the same."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_HUB_NOT_FOLLOWING,
            translation_placeholders={"board": str(self._name), "group": str(self._group)},
        )
        if not self._issue_open:
            self._issue_open = True
            _LOGGER.debug("Zigbee board %s: raised the hub-not-following issue", self._name)

    def _clear_issue(self) -> None:
        """Deleting a card that is not there is not an error."""
        ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)
        if self._issue_open:
            self._issue_open = False
            _LOGGER.debug("Zigbee board %s: cleared the hub-not-following issue", self._name)

    def diagnostics(self) -> dict[str, Any]:
        return {
            "group": self._group,
            "open": None
            if self._started_at is None
            else {"wanted_on": self._wanted_on, "started_at": self._started_at},
            "misses": self._misses,
            "issue_open": self._issue_open,
        }
