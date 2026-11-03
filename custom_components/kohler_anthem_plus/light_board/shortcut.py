"""Shortcut: a board in Button mode, its press, and the automations that press runs.

In the ``shortcut`` role the board holds a press when the touchscreen taps its tile, and
the tile stays lit until something releases it. In **Button mode** Home Assistant does:
on a tap this presses the board's Button entity under a context of its own, collects the
automation runs that press started (their context's parent is the press), reads each
run's trace when it ends, and releases the press (``POST /button/release``) when every
run is done, but never sooner than ``_MIN_HOLD_S`` after the tap. A run that went wrong
keeps the tile lit: the touchscreen's Off clears it.
In **Switch mode** nothing here acts; the Switch follows ``held`` as a level.

**A tap** is ``held`` rising from false to true between two states on the same link.
The first state after a start, and the first after a lost link, only seed: a press held
before Home Assistant was listening is nobody's tap, and it stays lit until tapped off.

**The verdict** of each run is ``judge.classify`` of its trace. A run is matched to its
trace by the run's own context id (``automation_triggered``), and its trace is read
``_RECHECK_DELAY_S`` after the automation's ``current`` count falls (the count falls a few
loop turns before the trace is marked stopped), and at every safety poll (``_POLL_S``).
Runs that never fired ``automation_triggered`` (their own conditions said no, a ``single``
run already going, a ``variables:`` error) are found by one scan of the trace store just
after the press, if nothing else was seen by then. Nothing reacted at all: the tile stays
lit, and a late run (a ``for:`` trigger) is still judged when it starts.

**Degraded runs** have no trace to read (an automation with no ``id:``, a trace the
store already dropped, the ``trace`` component not loaded): such a run is done when its
automation's ``current`` count is back at or below what it was when the run started.
One warning per press says which automation, and why.

**The press closes, unjudged,** when the board's press ends by any other route (the
touchscreen's Off, a role change, a reboot), when the link is lost, when the mode
changes, and at unload. The automations' runs carry on: nothing here stops them.

Only ``button_release()`` is ever sent to the board.
"""

from __future__ import annotations

# Home Assistant is imported inside the functions, as in ``mirror``: with the component's
# own folder first on ``sys.path``, asyncio's ``import select`` would find ``select.py``.
# The trace helpers and the automation event also wait for the components to be there.
from datetime import datetime
import logging
import time
from typing import TYPE_CHECKING, Any

from . import judge

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Callable, Coroutine

    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import Context, Event, HomeAssistant

    from .coordinator import BoardCoordinator
    from .state import BoardState

_LOGGER = logging.getLogger(__name__)

# The re-read after an automation's ``current`` count falls (and the scan after the
# press): its trace is marked stopped a few loop turns after the count falls.
_RECHECK_DELAY_S = 0.1
# The safety poll while a press is open: a missed state change, a degraded run, and the
# release tried again after the board said busy. Not a setting, and it ends nothing.
_POLL_S = 2.0
# The shortest time a press is held before the judge releases it, counted from the tap.
# The hub turns a group on with MoveToLevelWithOnOff and a fade of up to 3.0 s (its Slow
# dimming speed); a release that lands inside the fade is undone when the fade turns the
# board back on (house check, 2026-10-29). Not a setting.
_MIN_HOLD_S = 3.0

# The wire's role for Switch and Button mode (``state.ROLES``).
_ROLE_SHORTCUT = "shortcut"


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _started_before(short: dict[str, Any], t0: datetime) -> bool:
    """Whether the trace started before the press. A start that cannot be compared (a
    restored trace's string, a missing one) is kept: the parent test decides."""
    try:
        start = (short.get("timestamp") or {}).get("start")
        if isinstance(start, str):
            start = datetime.fromisoformat(start)
        return bool(start < t0)
    except Exception:  # noqa: BLE001 - not comparable: keep it
        return False


class _Run:
    """One automation run the press started (one per run context, not per automation:
    ``parallel`` and ``queued`` give one automation several)."""

    __slots__ = ("baseline", "degraded", "entity_id", "key", "outcome", "run_ctx", "word")

    def __init__(
        self, entity_id: str | None, run_ctx: str, key: str | None, baseline: int | None
    ) -> None:
        self.entity_id = entity_id
        self.run_ctx = run_ctx
        # ``automation.<id>``: the trace store's key. ``None``: no ``id:``, degraded.
        self.key = key
        # The automation's ``current`` when the run started, not counting the run.
        self.baseline = baseline
        # Why this run is judged by its count, or ``None`` while its trace is read.
        self.degraded: str | None = None if key is not None else "no id"
        # A final word (``DONE``, ``IGNORED``, ``NOT_DONE``) once known; never re-read.
        self.outcome: str | None = None
        # The run's own ``script_execution``, for the log.
        self.word: str | None = None

    @property
    def name(self) -> str:
        return self.entity_id or self.key or self.run_ctx


class _Press:
    """The open press: one at a time per board."""

    def __init__(self, ctx: Context, t0: datetime, number: int | None) -> None:
        self.ctx = ctx
        self.t0 = t0
        # When the tap was heard, for ``_MIN_HOLD_S``.
        self.at = time.monotonic()
        # The board's own count of presses (``button.press``); may be ``None``.
        self.number = number
        self.runs: dict[str, _Run] = {}
        # One state subscription per automation that ran, while the press is open.
        self.watched: dict[str, Callable[[], None]] = {}
        # The ``button.press`` call has returned (and the scan is due once).
        self.pressed = False
        self.scan_due = False
        # The judge's own release is in flight: the board's ``held: false`` is that.
        self.releasing = False
        # The mode is changing: the judging of this press has ended.
        self.ending = False
        # The press's one warning is spent.
        self.warned = False
        # The press's one judge error traceback is spent.
        self.errored = False


class Shortcut:
    """The Button's judge for one board, and the store of its Mode (Switch or Button)."""

    def __init__(
        self, hass: HomeAssistant, coordinator: BoardCoordinator, entry: ConfigEntry
    ) -> None:
        self.hass = hass
        self._coordinator = coordinator
        self._entry = entry
        # The first state after a start, and after a lost link, only seeds.
        self._seed = True
        # ``held`` at the last state; ``False`` so that the seed flag alone stops a press
        # already held at the first state.
        self._prev_held: bool | None = False
        self._press: _Press | None = None
        self._button_id: str | None = None
        # The board's press number the judge released last (the Button reads
        # ``released_by: finished`` from it). Cleared at a new tap and a lost link.
        self.finished_press: int | None = None
        self._unsub_triggered: Callable[[], None] | None = None
        self._recheck_cancel: Callable[[], None] | None = None
        self._poll_cancel: Callable[[], None] | None = None
        self._hold_cancel: Callable[[], None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        # One recheck at a time; a request that lands meanwhile runs once more after it.
        self._checking = False
        self._again = False
        self._closed = False

    @property
    def _name(self) -> str:
        return self._coordinator.board_name

    @property
    def mode(self) -> str:
        """``switch`` or ``button``: this board's stored mode (``entry.board_mode``)."""
        from .entry import board_mode  # noqa: PLC0415 - ``entry`` imports this module

        return board_mode(self._entry, self._coordinator.board_id)

    # -- Start and stop ------------------------------------------------------- #
    async def async_start(self) -> None:
        """Hear every automation run that starts, for the board's life."""
        from homeassistant.components.automation import (  # noqa: PLC0415
            EVENT_AUTOMATION_TRIGGERED,
        )
        from homeassistant.core import callback  # noqa: PLC0415

        self._closed = False
        self._seed = True

        @callback
        def _triggered(event: Event) -> None:
            self._on_triggered(event)

        if self._unsub_triggered is None:
            self._unsub_triggered = self.hass.bus.async_listen(
                EVENT_AUTOMATION_TRIGGERED, _triggered
            )

    def async_stop(self) -> None:
        """When the board stops or unloads: close the press, stop listening and end
        the work in flight. The automations' runs carry on. Idempotent."""
        self._closed = True
        if self._press is not None:
            self._close(self._press, "unload")
        if self._unsub_triggered is not None:
            self._unsub_triggered()
            self._unsub_triggered = None
        self._cancel_timers()
        for task in list(self._tasks):
            task.cancel()

    # -- The Button ----------------------------------------------------------- #
    def attach_button(self, entity_id: str) -> None:
        """The Button entity, once it is added: a tap presses it."""
        self._button_id = entity_id

    def detach_button(self) -> None:
        """The Button entity is gone: a tap presses nothing."""
        self._button_id = None

    @property
    def button_id(self) -> str | None:
        """The attached Button's entity id, else ``None``. A restart of the board carries
        it to the new Shortcut, because the entity is kept and not added again."""
        return self._button_id

    # -- From the coordinator ------------------------------------------------- #
    def on_state(self, state: BoardState) -> None:
        """Every state the coordinator gets, after the entities have it. Decides at once
        and leaves the calls to a task. Never raises."""
        if self._closed:
            return
        try:
            self._on_state(state)
        except Exception:  # noqa: BLE001 - the stream and the entities must carry on
            _LOGGER.exception(
                "Zigbee board %s: the Button's judge could not read a state", self._name
            )

    def on_lost(self) -> None:
        """The link is down: the press cannot be released, and the next state only
        seeds. Never raises."""
        try:
            self._seed = True
            self.finished_press = None
            if self._press is not None:
                self._close(self._press, "the link to the board was lost")
        except Exception:  # noqa: BLE001 - the coordinator must carry on
            _LOGGER.exception(
                "Zigbee board %s: the Button's judge could not close a press", self._name
            )

    def _on_state(self, state: BoardState) -> None:
        seeding, self._seed = self._seed, False  # GUARD:tapseed
        previous_held, self._prev_held = self._prev_held, state.held
        press = self._press
        if press is not None and state.held is not True and not press.releasing:  # JUDGE:close
            self._close(press, "the press ended on the board")
        if not seeding and previous_held is False and state.held is True:  # EDGE:tap
            self._tap(state)

    # -- A tap ---------------------------------------------------------------- #
    def _tap(self, state: BoardState) -> None:
        from .entry import MODE_BUTTON  # noqa: PLC0415 - ``entry`` imports this module

        if state.role != _ROLE_SHORTCUT or self.mode != MODE_BUTTON:
            return  # Switch mode: the Switch follows ``held``
        if self._press is not None:
            self._close(self._press, "a new tap")
        self.finished_press = None
        button_id = self._button_id
        if button_id is None:
            _LOGGER.debug(
                "Zigbee board %s: tap %s, but the Button is not added yet; the press stays held",
                self._name,
                state.press,
            )
            return
        from homeassistant.core import Context  # noqa: PLC0415
        from homeassistant.util import dt as dt_util  # noqa: PLC0415

        press = _Press(Context(), dt_util.utcnow(), state.press)
        self._press = press
        _LOGGER.info("tap %s on %s: pressing %s", press.number, self._name, button_id)
        self._arm_poll(press)
        self._schedule(self._press_button(press, button_id))

    async def _press_button(self, press: _Press, button_id: str) -> None:
        """Press the Button under the press's context: every automation it starts carries
        that context as its parent."""
        try:
            await self.hass.services.async_call(
                "button",
                "press",
                {"entity_id": button_id},
                blocking=True,
                context=press.ctx,
            )
        except Exception as err:  # noqa: BLE001 - the runs it started are judged anyway
            if not self._live(press):
                return
            self._warn(
                press,
                "Zigbee board %s: pressing %s for press %s failed: %s",
                self._name,
                button_id,
                press.number,
                err,
            )
        if not self._live(press):
            return
        press.pressed = True
        press.scan_due = True
        self._schedule_recheck(press)

    # -- Collect the runs ----------------------------------------------------- #
    def _on_triggered(self, event: Event) -> None:
        """``automation_triggered``: a run started. Ours when its parent is the press."""
        try:
            press = self._press
            if press is None or press.ending or event.context.parent_id != press.ctx.id:
                return
            run_ctx = event.context.id
            if run_ctx in press.runs:
                return
            entity_id = event.data.get("entity_id")
            current = self.hass.states.get(entity_id) if isinstance(entity_id, str) else None
            attributes = current.attributes if current is not None else {}
            aid = attributes.get("id")
            key = f"automation.{aid}" if aid else None  # JUDGE:skipnone
            # The event fires before the run's own count write: this excludes the run.
            run = _Run(entity_id, run_ctx, key, _int(attributes.get("current")))
            press.runs[run_ctx] = run
            _LOGGER.debug(
                "Zigbee board %s: press %s started %s", self._name, press.number, run.name
            )
            if run.degraded is not None:
                self._warn_degraded(press, run)
            if isinstance(entity_id, str):
                self._watch(press, entity_id)
        except Exception:  # noqa: BLE001 - the bus must carry on
            _LOGGER.exception(
                "Zigbee board %s: the Button's judge could not read a run", self._name
            )

    def _watch(self, press: _Press, entity_id: str) -> None:
        """Follow the automation's ``current`` count while the press is open."""
        if entity_id in press.watched:
            return
        from homeassistant.core import callback  # noqa: PLC0415
        from homeassistant.helpers.event import (  # noqa: PLC0415
            async_track_state_change_event,
        )

        @callback
        def _changed(event: Event) -> None:
            old, new = event.data.get("old_state"), event.data.get("new_state")
            before = _int(old.attributes.get("current")) if old is not None else None
            after = _int(new.attributes.get("current")) if new is not None else None
            # A run ended. Not judged here: the trace is marked stopped a few turns later.
            if before is not None and (after is None or after < before):
                self._schedule_recheck(press)

        press.watched[entity_id] = async_track_state_change_event(
            self.hass, [entity_id], _changed
        )

    # -- Rechecks and the poll ------------------------------------------------ #
    def _schedule_recheck(self, press: _Press) -> None:
        """One re-read ``_RECHECK_DELAY_S`` from now; a pending one is left alone."""
        if not self._live(press) or self._recheck_cancel is not None:
            return
        from homeassistant.core import callback  # noqa: PLC0415
        from homeassistant.helpers.event import async_call_later  # noqa: PLC0415

        @callback
        def _due(_now: Any) -> None:
            self._recheck_cancel = None
            if self._live(press):
                self._schedule(self._recheck(press))

        self._recheck_cancel = async_call_later(self.hass, _RECHECK_DELAY_S, _due)

    def _schedule_hold(self, press: _Press, wait: float) -> None:
        """Every run is done before ``_MIN_HOLD_S``: judge again when it is up. A run that
        starts meanwhile joins the press and is waited for."""
        if not self._live(press) or self._hold_cancel is not None:
            return
        from homeassistant.core import callback  # noqa: PLC0415
        from homeassistant.helpers.event import async_call_later  # noqa: PLC0415

        @callback
        def _due(_now: Any) -> None:
            self._hold_cancel = None
            if self._live(press):
                self._schedule(self._recheck(press))

        _LOGGER.debug(
            "Zigbee board %s: press %s: every run is done; held %.1f s more",
            self._name,
            press.number,
            wait,
        )
        self._hold_cancel = async_call_later(self.hass, wait, _due)

    def _arm_poll(self, press: _Press) -> None:
        """The safety poll: a recheck every ``_POLL_S`` while the press is open."""
        from homeassistant.core import callback  # noqa: PLC0415
        from homeassistant.helpers.event import async_call_later  # noqa: PLC0415

        @callback
        def _tick(_now: Any) -> None:
            self._poll_cancel = None
            if self._live(press):
                # The next poll is set first: a recheck that closes the press cancels it too.
                self._arm_poll(press)
                self._schedule(self._recheck(press))

        if self._poll_cancel is not None:
            self._poll_cancel()
        self._poll_cancel = async_call_later(self.hass, _POLL_S, _tick)

    async def _recheck(self, press: _Press) -> None:
        """Judge the open press, one recheck at a time."""
        if self._checking:
            self._again = True
            return
        self._checking = True
        try:
            target: _Press | None = press
            while target is not None and self._live(target):
                self._again = False
                await self._judge(target)
                target = self._press if self._again else None
        except Exception:  # noqa: BLE001 - the next poll tries again
            # One traceback per press; a failure that repeats at every poll goes to DEBUG.
            if target is not None and target.errored:
                _LOGGER.debug(
                    "Zigbee board %s: the Button's judge could not read the runs",
                    self._name,
                    exc_info=True,
                )
            else:
                if target is not None:
                    target.errored = True
                _LOGGER.exception(
                    "Zigbee board %s: the Button's judge could not read the runs", self._name
                )
        finally:
            self._checking = False

    async def _judge(self, press: _Press) -> None:
        if not press.pressed:
            return  # the press call has not returned: the scan is not yet due
        if press.scan_due:
            found = await self._scan(press)
            # Cleared once the scan has returned: a scan that raised is tried again.
            press.scan_due = False
            if not self._live(press):
                return
            if not found and not press.runs:  # JUDGE:scan
                _LOGGER.info(
                    "Zigbee board %s: press %s stays lit: nothing reacted",
                    self._name,
                    press.number,
                )
                return
            for run_ctx, run in found.items():
                # A run already recorded keeps its record; only a run never heard joins.
                press.runs.setdefault(run_ctx, run)
        elif not press.runs:
            return  # nothing to judge yet
        for run in list(press.runs.values()):
            if run.outcome is None:
                await self._read(press, run)
                if not self._live(press):
                    return
            if run.outcome == judge.NOT_DONE:
                _LOGGER.info(
                    "Zigbee board %s: press %s stays lit: %s ended %s",
                    self._name,
                    press.number,
                    run.name,
                    run.word or "not done",
                )
                self._close(press, "a run did not finish")
                return
        if any(run.outcome is None for run in press.runs.values()):
            return  # still running
        wait = _MIN_HOLD_S - (time.monotonic() - press.at)
        if wait > 0:  # JUDGE:hold
            self._schedule_hold(press, wait)
            return
        await self._release(press)

    async def _read(self, press: _Press, run: _Run) -> None:
        """Read one run's trace, or its count when it is degraded; set its outcome when
        it is final."""
        if run.degraded is None and not self._traces_loaded():
            run.degraded = "trace component not loaded"
            self._warn_degraded(press, run)
        if run.degraded is None and run.key is not None:
            from homeassistant.components.trace.util import (  # noqa: PLC0415
                async_get_trace,
                async_list_contexts,
            )

            ext: dict[str, Any] | None = None
            info = (await async_list_contexts(self.hass, run.key)).get(run.run_ctx)
            if not self._live(press):
                return
            if info is not None:
                try:
                    ext = await async_get_trace(self.hass, run.key, info["run_id"])
                except KeyError:
                    ext = None
                if not self._live(press):
                    return
            if ext is None or ext.get("not_triggered"):
                run.degraded = "trace evicted"
                self._warn_degraded(press, run)
            else:
                verdict = judge.classify(ext)
                if verdict != judge.RUNNING:
                    run.outcome = verdict
                    run.word = str(ext.get("script_execution") or "error")
                    _LOGGER.debug(
                        "Zigbee board %s: press %s: %s ended %s (%s)",
                        self._name,
                        press.number,
                        run.name,
                        run.word,
                        verdict,
                    )
                return
        # Degraded: done when the automation's count is back at or below its baseline.
        current = self.hass.states.get(run.entity_id) if run.entity_id else None
        count = _int(current.attributes.get("current")) if current is not None else None
        if current is None or count is None or count <= (run.baseline or 0):
            run.outcome = judge.DONE
            run.word = "by its count"

    async def _scan(self, press: _Press) -> dict[str, _Run]:
        """Once per press, just after the press call returns, whether or not a run was
        seen: the runs that never fired ``automation_triggered`` (their own conditions,
        ``single``, a ``variables:`` error) are in the trace store with the press as
        their parent. What it finds joins the runs already recorded, never replaces them."""
        if not self._traces_loaded():
            return {}
        from homeassistant.components.trace.util import (  # noqa: PLC0415
            async_get_trace,
            async_list_traces,
        )

        found: dict[str, _Run] = {}
        shorts = await async_list_traces(self.hass, "automation", None)
        for short in shorts:
            if not self._live(press):
                return {}
            if not isinstance(short, dict) or short.get("not_triggered"):
                continue
            item_id = short.get("item_id")
            if item_id is None or str(item_id) == "None":
                continue
            if _started_before(short, press.t0):
                continue
            key = f"automation.{item_id}"
            try:
                ext = await async_get_trace(self.hass, key, short.get("run_id"))
            except KeyError:
                continue
            if judge.parent_of(ext) != press.ctx.id:
                continue
            run_ctx = judge.context_field(ext, "id") or f"{key}/{short.get('run_id')}"
            run = _Run(self._automation_entity(str(item_id)), run_ctx, key, None)
            verdict = judge.classify(ext)
            if verdict != judge.RUNNING:
                run.outcome = verdict
                run.word = str(ext.get("script_execution") or "error")
            found[run_ctx] = run
        if not self._live(press):
            return {}
        _LOGGER.debug(
            "Zigbee board %s: press %s: the scan found %d run(s)",
            self._name,
            press.number,
            len(found),
        )
        return found

    def _automation_entity(self, item_id: str) -> str | None:
        for state in self.hass.states.async_all("automation"):
            if state.attributes.get("id") == item_id:
                return state.entity_id
        return None

    def _traces_loaded(self) -> bool:
        components = self.hass.config.components
        return "trace" in components and "automation" in components

    # -- Release -------------------------------------------------------------- #
    async def _release(self, press: _Press) -> None:
        """Every run is done: the tile clears."""
        from .api import BoardApiError  # noqa: PLC0415

        press.releasing = True
        try:
            released = await self._coordinator.api.button_release()
        except BoardApiError as err:
            if not self._live(press):
                return
            self._warn(
                press,
                "Zigbee board %s: press %s could not be released (%s); trying again",
                self._name,
                press.number,
                err.code,
            )
            press.releasing = False  # JUDGE:retry
            return
        if not self._live(press):
            return
        if released:
            self.finished_press = press.number
            _LOGGER.info(
                "Zigbee board %s: press %s released: %d run(s) finished",
                self._name,
                press.number,
                len(press.runs),
            )
        else:
            _LOGGER.debug(
                "Zigbee board %s: press %s was already released on the board",
                self._name,
                press.number,
            )
        self._close(press, "released")
        if released:
            # The Button re-reads ``released_by: finished`` at once.
            self._coordinator.async_update_listeners()

    # -- The Mode ------------------------------------------------------------- #
    async def async_set_mode(self, mode: str) -> None:
        """The Mode select's Switch or Button: release a held press, end its judging,
        store the mode, and let the Button and the Switch re-read it. Never raises for
        the board: the mode is stored anyway."""
        from .api import BoardApiError  # noqa: PLC0415
        from .entry import MODE_BUTTON, MODE_SWITCH  # noqa: PLC0415
        from .store import OPT_MODE, with_board_option  # noqa: PLC0415

        if mode not in (MODE_BUTTON, MODE_SWITCH) or mode == self.mode:
            return
        press = self._press
        # The judge's own release is in flight: that one POST releases the press.
        releasing = press is not None and press.releasing
        if press is not None:
            press.ending = True
        # Stored before the release is awaited: a tap during it already sees the new mode.
        # Only this board's key, in a copied nested dict; one update, no reload.
        self.hass.config_entries.async_update_entry(
            self._entry,
            options=with_board_option(
                self._entry.options, self._coordinator.board_id, OPT_MODE, mode
            ),
        )
        state = self._coordinator.data
        if state is not None and state.held is True and not releasing:
            try:
                released = await self._coordinator.api.button_release()  # MODE:release
            except BoardApiError as err:
                self._warn(
                    press,
                    "Zigbee board %s: the press could not be released for the mode change (%s)",
                    self._name,
                    err.code,
                )
            else:
                _LOGGER.debug(
                    "Zigbee board %s: mode %s: the held press %s",
                    self._name,
                    mode,
                    "released" if released else "was already released",
                )
        if press is not None and press is self._press:
            self._close(press, "the mode changed")
        self._coordinator.async_update_listeners()

    # -- Helpers -------------------------------------------------------------- #
    def _live(self, press: _Press) -> bool:
        """The press is still the open one, and still judged."""
        return press is self._press and not press.ending and not self._closed

    def _close(self, press: _Press, why: str) -> None:
        """Close the press unjudged (or after the verdict): drop its runs, its
        subscriptions, the pending recheck and the poll. The runs carry on."""
        if press is not self._press:
            return
        self._press = None
        for unsubscribe in press.watched.values():
            unsubscribe()
        press.watched.clear()
        press.runs.clear()
        self._cancel_timers()
        _LOGGER.debug("Zigbee board %s: press %s closed: %s", self._name, press.number, why)

    def _cancel_timers(self) -> None:
        if self._recheck_cancel is not None:
            self._recheck_cancel()
            self._recheck_cancel = None
        if self._poll_cancel is not None:
            self._poll_cancel()
            self._poll_cancel = None
        if self._hold_cancel is not None:
            self._hold_cancel()
            self._hold_cancel = None

    def _warn_degraded(self, press: _Press, run: _Run) -> None:
        self._warn(
            press,
            "Zigbee board %s: press %s: %s is judged by its running count (%s)",
            self._name,
            press.number,
            run.name,
            run.degraded,
        )

    def _warn(self, press: _Press | None, message: str, *args: Any) -> None:
        """At most one WARNING per press; the rest at DEBUG."""
        if press is not None and press.warned:
            _LOGGER.debug(message, *args)
            return
        if press is not None:
            press.warned = True
        _LOGGER.warning(message, *args)

    def _schedule(self, coro: Coroutine[Any, Any, None]) -> None:
        if self._closed:
            coro.close()
            return
        task = self._entry.async_create_task(
            self.hass, coro, f"Zigbee board {self._name} shortcut"
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
