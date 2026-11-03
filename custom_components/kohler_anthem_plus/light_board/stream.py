"""Following a board's event stream for as long as its entry is loaded.

``GET /events`` sends the full state, then one ``change`` per change, each numbered by
the board's change counter. This keeps the state current and says when it is not:

* **A gap in the numbers** means an event was missed. The stream is reopened after
  ``BACKOFF_FIRST_SECONDS``, and the full state it starts with replaces everything. Not a
  loss: nothing is reported.
* **A lost stream** — the board off, the link silent for ``STREAM_READ_TIMEOUT_SECONDS``,
  or the board ending it — is followed by **one** ``GET /state`` (the poll fallback, the
  board protocol §5). A state from the poll goes to ``on_state`` like any other, so the
  entities stay available while only the stream is down. Only when the poll fails too is
  the link lost, and ``on_lost`` hears the poll's error. Then the stream is reopened with
  a backoff, and every failed reopening makes its one poll again.
* **A refused token, or a board no longer claimed,** won't mend by retrying soon, so
  those retry only every ``STUCK_RETRY_SECONDS``. Fixing them is the reauth flow's job.

The 45 s ping gap is the stream's read timeout (``api.STREAM_READ_TIMEOUT_SECONDS``),
not a timer here.

No Home Assistant imports: the entry passes in the API client and two callbacks, so this
is tested offline against a fake board. **The board's ``message`` text is never logged**;
only its error code is.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from .api import BoardApi, BoardApiError
from .state import apply_change

_LOGGER = logging.getLogger(__name__)

BACKOFF_FIRST_SECONDS = 1
BACKOFF_MAX_SECONDS = 60
STUCK_RETRY_SECONDS = 300
# A stream must stay up this long to count as mended: one that brings the state and then
# ends at once keeps backing off, and is logged only once.
STABLE_SECONDS = 30
# Errors that retrying soon will not mend.
STUCK = ("unauthorized", "claim_required")


class BoardStream:
    """Runs until cancelled. ``on_state`` gets every new full state, from the stream or
    from a poll. ``on_lost`` gets the error when the stream and its poll have both
    failed, and again only if a later attempt fails another way, or after a poll has
    brought a state back: once per cause, not once per retry."""

    def __init__(
        self,
        api: BoardApi,
        on_state: Callable[[dict[str, Any]], None],
        on_lost: Callable[[BoardApiError], None],
        *,
        name: str,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._api = api
        self._on_state = on_state
        self._on_lost = on_lost
        self._name = name
        self._sleep = sleep
        self.state: dict[str, Any] | None = None
        self.connected = False
        self.gaps = 0
        self.polls = 0
        self._connected_at = 0.0

    async def run(self) -> None:
        failures = 0
        warned: str | None = None  # the cause last logged for this outage
        reported: str | None = None  # the cause last given to on_lost
        while True:
            try:
                gap = await self._follow()
            except BoardApiError as err:
                lost = err
            else:
                if gap:
                    # A fresh stream starts with the full state, which is all a missed
                    # event needs.
                    self.gaps += 1
                    _LOGGER.debug("Zigbee board %s: missed an event, reopening", self._name)
                    await self._sleep(BACKOFF_FIRST_SECONDS)
                    continue
                lost = BoardApiError("stream_ended")
            if self.connected:
                # A stream was being followed. Only one that stayed up counts as mended,
                # for the backoff and the log.
                self.connected = False
                # The stream brought the entities a state, so this loss is new to report.
                reported = None
                if time.monotonic() - self._connected_at >= STABLE_SECONDS:
                    failures, warned = 0, None
            if lost.code != warned:
                _LOGGER.warning(
                    "Zigbee board %s: no event stream (%s). Retrying", self._name, lost.code
                )
                warned = lost.code
            failed = await self._poll()
            if failed is None:
                # The board answers; only its stream is down. The entities have the
                # state, so the next failed poll is a new loss to report.
                reported = None
                stuck = False
            else:
                if failed.code != reported:
                    reported = failed.code
                    self._notify(self._on_lost, failed)
                stuck = failed.code in STUCK
            if stuck:
                delay = STUCK_RETRY_SECONDS
            else:
                delay = min(BACKOFF_FIRST_SECONDS * 2**failures, BACKOFF_MAX_SECONDS)
                failures += 1
            await self._sleep(delay)

    async def _poll(self) -> BoardApiError | None:
        """One ``GET /state`` for a stream that would not open. None when it brought a
        state (delivered through ``on_state``), else its error."""
        self.polls += 1
        try:
            raw = await self._api.state()
        except BoardApiError as err:
            self.state = None
            return err
        self.state = dict(raw)
        self._notify(self._on_state, self.state)
        return None

    def _notify(self, callback: Callable[[Any], None], value: Any) -> None:
        """A fault in what the entry does with a state must not end the stream: nothing
        would restart it until the board restarts."""
        try:
            callback(value)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Zigbee board %s: handling its state failed", self._name)

    async def _follow(self) -> bool:
        """Follow one stream. True when it was left for a gap, False when the board
        ended it. Raises ``BoardApiError`` when it failed."""
        last_id: int | None = None
        # This stream's own state: a change is applied only on top of the state that
        # opened the same stream, never on top of a poll's.
        current: dict[str, Any] | None = None
        async with contextlib.aclosing(self._api.events()) as events:
            async for event in events:
                if current is None and event.kind != "state":
                    raise BoardApiError("bad_response", "the first event is not a state")
                if event.kind == "state":
                    current = dict(event.data)
                    self.state = current
                    last_id = event.event_id
                    if not self.connected:
                        self.connected = True
                        self._connected_at = time.monotonic()
                        _LOGGER.info("Zigbee board %s: following its live state", self._name)
                    self._notify(self._on_state, self.state)
                elif event.kind == "change":
                    if (
                        last_id is not None
                        and event.event_id is not None
                        and event.event_id != last_id + 1
                    ):
                        return True
                    last_id = event.event_id
                    current = apply_change(current, event.data)
                    self.state = current
                    self._notify(self._on_state, self.state)
                # Any other kind is from a newer board, and ignored.
        return False
