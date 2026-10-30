"""Mirror: a board in Light mode (role ``mirror``) and the real lights it stands for, kept in step.

The board is a fake bulb in a hub group. The hub's commands reach it and, through its
event stream, Home Assistant, which turns them into ``light.turn_on`` / ``turn_off`` on the
lights the user picked ("Lights to control", this board's option in the entry). When those
lights change otherwise (a wall switch, a scene), HA tells the board with ``POST /light``
and the board reports it to the hub as a real bulb would. **The hub is never commanded**
(the board protocol §6.1, §8): a command would come back round as a new change.

**Which hub commands count.** The board numbers them (``hub.seq``); only a higher number
is a command. A ``hub`` object that changed under the same number is the board showing
HA's own ``POST /light``, not a command. The first state after a start only seeds the
number: the hub's last command may be hours old, and a restart must not turn the room's
lights to it. A board that rebooted counts from zero again, so a lower number re-seeds.
After either, and on the first state after a lost link, the lights are compared with the
board's own light and posted when they differ (a change missed while HA or the board was
away), and when the board enters Light mode (``mirror``). The board's uptime going back counts as a
reboot too: a board whose number was still zero shows no lower one. On a reconnect where the
hub moved too, the hub wins. While a mirrored light has not loaded yet (a registered entity
with no state, or Core's restored placeholder), nothing is posted; a light HA no longer
knows counts as off. A hub
command to a group that was off and stays off (a colour or a level the touchscreen does not
show) is not applied: the lights stay as they are. A post the board did not answer is sent
again at the board's next state, by the same compare-and-post.

**No loops.** Each direction remembers the last state it sent, quantised (``mapping``),
and a light change within tolerance of either is dropped. The board itself ignores a
``POST /light`` for 3 s after a hub command; a post it ignored is checked again once that
window has passed (``RECHECK_SECONDS``). Only while in Light mode (``mirror``) and the
list is not empty; otherwise nothing, either way.
"""

from __future__ import annotations

# ``asyncio`` and Home Assistant are imported inside ``Mirror``: with the component's own
# folder first on ``sys.path``, as the offline tests put it, asyncio's ``import select``
# would find the integration's ``select.py``, which needs Home Assistant.
import logging
from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING, Any

from .mapping import TOL_CT, TOL_HS, TOL_LEVEL, TOL_XY, hub_to_service, hub_to_target
from .mapping import is_restored, lights_to_board, states_match

if TYPE_CHECKING:
    import asyncio

    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import Event, HomeAssistant, State

    from .coordinator import BoardCoordinator
    from .state import BoardState

# The mapping's names are this module's too: the tests and the Mirror read them here.
__all__ = [
    "TOL_CT", "TOL_HS", "TOL_LEVEL", "TOL_XY", "Mirror",
    "hub_to_service", "hub_to_target", "lights_to_board", "states_match",
]

_LOGGER = logging.getLogger(__name__)

_ROLE_MIRROR = "mirror"
# A post the board ignored (its echo window is 3 s after a hub command) is checked again
# this long after, with a margin.
RECHECK_SECONDS = 3.5

# After "Zigbee board <name> " (``BoardCoordinator.command``).
_POST_ERRORS = {
    "wrong_role": "is not in Light mode, so it does not take the lights' state",
}


class Mirror:
    """One board's Mirror. The light list is read once, here, from this board's own
    options: a changed list restarts this board's Mirror, which is built anew with nothing
    remembered; the other boards' Mirrors are left running."""

    def __init__(
        self, hass: HomeAssistant, coordinator: BoardCoordinator, entry: ConfigEntry
    ) -> None:
        import asyncio  # noqa: PLC0415 - see the imports above

        from .store import OPT_MIRROR_LIGHTS, board_options  # noqa: PLC0415 - see above

        self.hass = hass
        self._coordinator = coordinator
        self._entry = entry
        lights = board_options(entry, coordinator.board_id).get(OPT_MIRROR_LIGHTS)
        self._lights: list[str] = (
            [eid for eid in lights if isinstance(eid, str)] if isinstance(lights, list) else []
        )
        self._last_seq: int | None = None  # GUARD:seed
        self._last_role: str | None = None
        self._last_from_hub: dict[str, Any] | None = None
        self._last_sent: dict[str, Any] | None = None
        # The hub object and the board's uptime at the last judged state: an off group
        # that stays off, and a board that restarted, are read against them.
        self._last_hub: dict[str, Any] | None = None
        self._last_uptime: int | None = None
        # A post the board did not answer: the next judged state reconciles.
        self._pending = False
        # Set by ``on_lost``: the next state is a reconnect.
        self._lost = False
        self._closed = False
        # Hub → lights, one command after another: a burst (On, Level, then the colour
        # 1.4 s later, the touchscreen's habit) runs in order, never interleaved.
        self._hub_lock = asyncio.Lock()
        # Lights → board, one post after another, each judged against the one before. Not
        # the hub lock: a post may take the board's full timeout, and a hub command must
        # not wait behind it.
        self._post_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[None]] = set()
        self._unsubscribe: Callable[[], None] | None = None
        # The one pending re-check after a post the board ignored (``_post``).
        self._recheck: Callable[[], None] | None = None
        # Lights already warned about, until a call to them works again.
        self._warned: set[str] = set()

    @property
    def _name(self) -> str:
        return self._coordinator.board_name

    # -- Start and stop ------------------------------------------------------- #
    async def async_start(self) -> None:
        """Follow the mirrored lights. With an empty list there is nothing to follow."""
        if not self._lights:
            return
        from homeassistant.core import callback  # noqa: PLC0415
        from homeassistant.helpers.event import (  # noqa: PLC0415
            async_track_state_change_event,
        )

        @callback
        def _changed(event: Event) -> None:
            self._on_light_change(event)

        self._unsubscribe = async_track_state_change_event(
            self.hass, self._lights, _changed
        )

    def async_stop(self) -> None:
        """At unload (``entry.async_on_unload``): stop following the lights and end the
        work in flight, so nothing reaches the board or a light once the entry is gone."""
        self._closed = True
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        self._cancel_recheck()
        for task in list(self._tasks):
            task.cancel()

    # -- From the coordinator ------------------------------------------------- #
    def on_lost(self) -> None:
        """The link is down: the next state is a reconnect."""
        self._lost = True

    def on_state(self, state: BoardState) -> None:
        """Every state the coordinator gets, from the stream or a poll. Decides at once
        and leaves the calls to a task, so the stream is never held up. Never raises."""
        if self._closed:
            return
        try:
            self._judge(state)
        except Exception:  # noqa: BLE001 - the stream and the entities must carry on
            _LOGGER.exception("Zigbee board %s: the Mirror could not read a state", self._name)

    def _judge(self, state: BoardState) -> None:
        seq = state.hub_seq
        if seq is None:
            # No hub counter (a board too old for the Mirror): nothing to go by.
            return
        reconnect, self._lost = self._lost, False
        # A post the board did not answer: one more reason to reconcile, never a second
        # reconcile for the same state (the seed and a reboot reconcile anyway, and a hub
        # command wins, as on a reconnect).
        pending, self._pending = self._pending, False
        active = self._active(state)
        previous_role, self._last_role = self._last_role, state.role
        previous_hub, self._last_hub = self._last_hub, dict(state.hub)
        uptime, last_uptime = state.uptime_s, self._last_uptime
        self._last_uptime = uptime
        if self._last_seq is None:
            # The first state since the start: seed only. Never apply it.
            self._last_seq = seq
            if active:
                self._schedule(self._reconcile(dict(state.light)))
        elif seq < self._last_seq or (uptime is not None and last_uptime is not None and uptime < last_uptime - 5):  # GUARD:uptime
            # The board rebooted and counts again from zero, or restarted before the hub's
            # next command (its uptime went back; a few seconds' slack between a poll and
            # the stream).
            self._last_seq = seq
            if active:
                self._schedule(self._reconcile(dict(state.light)))
        elif seq > self._last_seq:
            # A hub command; after a lost link too: the hub wins when both moved.
            self._last_seq = seq
            if active:
                if hub_to_target(previous_hub).get("on") == 0 and hub_to_target(state.hub).get("on") == 0:  # GUARD:offoff
                    # A colour or a level written to a group that is off and stays off:
                    # nothing changed on the touchscreen, so nothing changes on the lights.
                    _LOGGER.debug(
                        "Zigbee board %s: hub command %d changed an off group; nothing applied",
                        self._name, seq,
                    )
                    if reconnect or pending or previous_role != _ROLE_MIRROR:  # RECONCILE:offoff
                        # The last branch's reason came with it: the board is shown what
                        # the lights did while it was away. One reconcile, no apply.
                        self._schedule(self._reconcile(dict(state.light)))
                else:
                    self._schedule(self._apply_hub(dict(state.hub)))
        elif active and (reconnect or pending or previous_role != _ROLE_MIRROR):
            # After a lost link, a post the board did not answer, or the role has just
            # become mirror: as at a start.
            self._schedule(self._reconcile(dict(state.light)))

    def _active(self, state: BoardState | None) -> bool:
        return bool(self._lights) and state is not None and state.role == _ROLE_MIRROR

    def _schedule(self, coro: Coroutine[Any, Any, None]) -> None:
        task = self._entry.async_create_task(
            self.hass, coro, f"Zigbee board {self._name} mirror"
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -- Hub → lights --------------------------------------------------------- #
    async def _apply_hub(self, hub: dict[str, Any]) -> None:
        import asyncio  # noqa: PLC0415 - see the imports above

        async with self._hub_lock:
            # Before the calls: a light's echo arrives while its call is still running.
            self._last_from_hub = hub_to_target(hub)
            self._last_sent = None  # the board now shows the hub's state, not what we posted
            if self._closed:
                return
            # Every light at once: a slow one (a bridge) does not hold the others back.
            # ``_call_light`` warns about its own failure; ``return_exceptions`` makes sure
            # nothing else can cancel the rest.
            await asyncio.gather(
                *(self._call_light(entity_id, hub) for entity_id in self._lights),
                return_exceptions=True,
            )

    async def _call_light(self, entity_id: str, hub: dict[str, Any]) -> None:
        """One light. A light that is unavailable or refuses is warned about once, and
        the others still follow Anthem+."""
        light = self.hass.states.get(entity_id)
        if light is None or light.state == "unavailable":
            self._warn_once(entity_id, "is unavailable")
            return
        service, data = hub_to_service(hub, light)
        if not service:
            return
        try:
            await self.hass.services.async_call(
                "light", service, {"entity_id": entity_id, **data}, blocking=True
            )
        except Exception as err:  # noqa: BLE001 - one light must not stop the rest
            self._warn_once(entity_id, f"did not take the hub's command ({err})")
            return
        self._warned.discard(entity_id)

    def _warn_once(self, entity_id: str, what: str) -> None:
        if entity_id in self._warned:
            _LOGGER.debug("Zigbee board %s: %s %s", self._name, entity_id, what)
            return
        self._warned.add(entity_id)
        _LOGGER.warning(
            "Zigbee board %s: %s %s; the other mirrored lights still follow Anthem+",
            self._name, entity_id, what,
        )

    # -- Lights → board ------------------------------------------------------- #
    def _on_light_change(self, event: Event) -> None:
        # The event's own state is not used: the aggregate reads every mirrored light,
        # and a removed one (``new_state`` None) is missing there too, so it counts as off.
        if not self._closed:
            self._schedule(self._lights_changed())

    def _light_states(self) -> list[State | None]:
        return [self.hass.states.get(entity_id) for entity_id in self._lights]

    def _not_loaded(self, states: list[State | None]) -> bool:
        """Whether a mirrored light has not loaded yet: it has an entity-registry entry
        that is not disabled, and its state is missing or Core's restored placeholder. A
        light with no entry and no state is gone, so it counts as off; a live
        ``unavailable`` does too."""
        from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

        registry = er.async_get(self.hass)
        for entity_id, state in zip(self._lights, states, strict=True):
            if state is not None and not is_restored(state):
                continue
            known = registry.async_get(entity_id)
            if known is not None and known.disabled_by is None:
                return True
        return False

    async def _lights_changed(self) -> None:
        async with self._hub_lock:  # a running hub burst finishes first: no half-applied aggregate
            pass
        async with self._post_lock:
            # The role from the latest state, not the one when the light changed.
            if self._closed or not self._active(self._coordinator.data):
                return
            states = self._light_states()
            if self._not_loaded(states):
                return  # its load comes through here again and posts only if it differs
            body = lights_to_board(states)
            if self._last_from_hub is not None and states_match(body, self._last_from_hub):  # GUARD:echo
                _LOGGER.debug("Zigbee board %s: the lights echo the hub; not posted", self._name)
                return
            if self._last_sent is not None and states_match(body, self._last_sent):  # GUARD:repeat
                return
            await self._post_or_warn(body)

    async def _reconcile(self, board_light: dict[str, Any]) -> None:
        """After a start, a board reboot or a reconnect: post the lights only when they
        differ from what the board shows."""
        async with self._post_lock:
            if self._closed:
                return
            states = self._light_states()
            if self._not_loaded(states):
                # A light not loaded yet: post nothing; its load posts only if it differs
                # from the board.
                self._last_sent = hub_to_target(board_light)
                return
            body = lights_to_board(states)
            if not states_match(body, hub_to_target(board_light)):
                await self._post_or_warn(body)

    async def async_post_lights(self) -> None:
        """Post the lights' state now. Raises ``HomeAssistantError``, naming the board,
        when the board refuses it or does not answer."""
        async with self._post_lock:
            await self._post(lights_to_board(self._light_states()))

    async def _post_or_warn(self, body: dict[str, Any]) -> None:
        """The Mirror's own posts: a refusal is one warning, and the Mirror carries on.
        A board that did not answer has not refused: the next state it sends reconciles
        (``_judge``), so the change is not lost."""
        from homeassistant.exceptions import HomeAssistantError  # noqa: PLC0415

        failure: dict[str, str] = {}
        try:
            await self._post(body, failure)
        except HomeAssistantError as err:
            _LOGGER.warning("%s. The mirrored lights' state was not sent", err)
            if failure.get("code") == "unreachable":  # GUARD:unanswered
                self._pending = True  # PENDING:set

    async def _post(self, body: dict[str, Any], failure: dict[str, str] | None = None) -> None:
        """``POST /light``. ``_last_sent`` is set only once the board has accepted it: a
        failed post, or one the board ignored, is not remembered, so the same change is
        sent next time. Not retried, except the one re-check of an ignored post.

        ``failure`` receives the board's error code: ``coordinator.command`` turns the
        error into a ``HomeAssistantError`` without it."""
        from .api import BoardApiError  # noqa: PLC0415 - see the imports above

        answer: dict[str, Any] = {}
        api = self._coordinator.api

        async def _send() -> None:
            try:
                answer.update(await api.light(**body))
            except BoardApiError as err:
                if failure is not None:
                    failure["code"] = err.code
                raise

        await self._coordinator.command(_send, errors=_POST_ERRORS)
        self._last_from_hub = None  # the board answered: the hub's echo is no longer pending
        if answer.get("ok") is False:
            # The board's echo window after a hub command: it keeps the hub's state and
            # shows it on the stream. Not an error, but the lights may now differ from the
            # board for good: ``None`` lets the same body through the repeat guard, and
            # one re-check once the window has passed settles it.
            self._last_sent = None
            _LOGGER.debug(
                "Zigbee board %s ignored the lights' state (%s)", self._name, answer.get("ignored")
            )
            self._schedule_recheck()
            return
        self._last_sent = dict(body)

    def _schedule_recheck(self) -> None:
        """One re-check at most: a new one replaces the pending one."""
        if self._closed:
            return
        from homeassistant.core import callback  # noqa: PLC0415
        from homeassistant.helpers.event import async_call_later  # noqa: PLC0415

        @callback
        def _due(_now: Any) -> None:
            self._recheck = None
            state = self._coordinator.data
            if not self._closed and self._active(state):
                self._schedule(self._reconcile(dict(state.light)))

        self._cancel_recheck()
        self._recheck = async_call_later(self.hass, RECHECK_SECONDS, _due)

    def _cancel_recheck(self) -> None:
        if self._recheck is not None:
            self._recheck()
            self._recheck = None

    def diagnostics(self) -> dict[str, Any]:
        return {
            "last_seq": self._last_seq,
            "last_from_hub": _copy(self._last_from_hub),
            "last_sent": _copy(self._last_sent),
            "pending": self._pending,
            "last_uptime": self._last_uptime,
        }


def _copy(body: dict[str, Any] | None) -> dict[str, Any] | None:
    if body is None:
        return None
    return {key: list(value) if isinstance(value, list) else value for key, value in body.items()}
