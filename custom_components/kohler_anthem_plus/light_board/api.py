"""The Zigbee board's API (v1): what HA calls once a board is found.

Plain HTTP on the house network, with the claim token in ``Authorization: Bearer`` (the
board protocol §1, §4). The board serves no certificate, so there is nothing to pin.

No Home Assistant imports: the caller passes an ``aiohttp`` session, so this is tested
offline against a fake board.

**Never log a request body or the token.** ``/claim`` answers with the token; every later
call carries it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import aiohttp

API_PREFIX = "/api/v1"
API_VERSION = 1
# The default. The zeroconf record carries the real port, and a discovered board uses it.
DEFAULT_PORT = 80

# Every call answers at once: the board acts, then replies.
REQUEST_TIMEOUT_SECONDS = 10
# A lost claim answer costs the token (the board is then claimed by nobody HA knows), so
# wait longer than for anything else.
CLAIM_TIMEOUT_SECONDS = 15
# The event stream: the board sends ``: ping`` every 15 seconds, so this much silence
# means the link is dead (the board protocol §5).
STREAM_READ_TIMEOUT_SECONDS = 45
# The firmware push (``POST /update``): 13-18 s on the bench for the whole image and its
# answer; a weak link takes longer.
UPDATE_TIMEOUT_SECONDS = 120


class BoardApiError(Exception):
    """The board answered with an error, or did not answer.

    ``code`` is the board's ``error`` field (``unauthorized``, ``claim_required``,
    ``window_closed``, ``bad_request`` …, the board protocol §7), or ``unreachable`` /
    ``bad_response`` when there was no usable answer at all.
    """

    def __init__(self, code: str, message: str = "", status: int | None = None) -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class StreamEvent:
    """One event from ``GET /events``: ``state`` carries the whole state object,
    ``change`` only the top-level keys that changed. ``event_id`` is the board's change
    counter."""

    kind: str
    event_id: int | None
    data: dict[str, Any]


class SseParser:
    """Server-Sent Events, one line at a time: what ``GET /events`` sends.

    A blank line ends an event. A line starting with ``:`` is a comment (the board's
    15-second ``: ping``). Fields other than ``event``, ``id`` and ``data`` are ignored, as
    the SSE standard says.
    """

    def __init__(self) -> None:
        self._reset()

    def _reset(self) -> None:
        self._kind = ""
        self._id: str | None = None
        self._data: list[str] = []

    def feed(self, raw: bytes | str) -> StreamEvent | None:
        """One line, with or without its line ending. Returns an event when it ends one.

        Raises ``BoardApiError("bad_response")`` for an event whose data is not a JSON
        object.
        """
        text_line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        line = text_line.rstrip("\r\n")
        if line.startswith(":"):
            return None
        if line:
            field, _, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            if field == "event":
                self._kind = value
            elif field == "id":
                self._id = value
            elif field == "data":
                self._data.append(value)
            return None
        if not self._data:
            self._reset()
            return None
        kind, event_id, text = self._kind or "message", self._id, "\n".join(self._data)
        self._reset()
        try:
            data = json.loads(text)
        except ValueError as err:
            raise BoardApiError("bad_response", "an event that is not JSON") from err
        if not isinstance(data, dict):
            raise BoardApiError("bad_response", "an event that is not a JSON object")
        try:
            number = int(event_id) if event_id is not None else None
        except ValueError:
            number = None
        return StreamEvent(kind, number, data)


class BoardApi:
    """One board's API. ``token`` is the claim token, once claimed; it is set on the
    client after a claim so the same client can confirm it straight away."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        *,
        token: str | None = None,
        port: int = DEFAULT_PORT,
    ) -> None:
        self._session = session
        self._host = host
        self._port = port
        self._base = f"http://{_url_host(host)}:{port}{API_PREFIX}"
        self.token = token

    @contextlib.asynccontextmanager
    async def _response(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        timeout: aiohttp.ClientTimeout,
        data: bytes | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> AsyncIterator[aiohttp.ClientResponse]:
        """A response with a success status. Errors while it is read, as a stream is,
        become ``BoardApiError`` the same way as errors before it.

        ``data`` is a raw body, sent instead of ``body``'s JSON (aiohttp takes one or the
        other); only the firmware push sends one."""
        headers: dict[str, str] = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if extra_headers:
            headers.update(extra_headers)
        try:
            async with self._session.request(
                method,
                f"{self._base}{path}",
                json=body if data is None else None,
                data=data,
                params=params,
                headers=headers,
                # A redirect would carry the token somewhere the board did not send it.
                allow_redirects=False,
                timeout=timeout,
            ) as resp:
                if resp.status >= 400:
                    raise await _error_from(resp)
                yield resp
        except BoardApiError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as err:
            raise BoardApiError("unreachable", type(err).__name__) from err
        except ValueError as err:
            # A line too long for aiohttp's reader, or one that is not UTF-8.
            raise BoardApiError("bad_response", type(err).__name__) from err

    async def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
    ) -> dict[str, Any]:
        async with self._response(
            method,
            path,
            body=body,
            params=params,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            try:
                data = await resp.json(content_type=None)
            except (ValueError, aiohttp.ContentTypeError):
                data = None
            if not isinstance(data, dict):
                raise BoardApiError("bad_response", "not a JSON object", resp.status)
            return data

    # ------------------------------------------------------------------ #
    # Open to anyone: who the board is, and which one it is.
    # ------------------------------------------------------------------ #
    async def info(self) -> dict[str, Any]:
        return await self._request("GET", "/info")

    async def identify(self, seconds: int = 5, rgb: str | None = None) -> None:
        """Light the board's LED, so the user can tell which board this is. ``rgb`` is
        six hex digits; a board before firmware 0.7.0 ignores it."""
        params = {"s": str(int(seconds))}
        if rgb is not None:
            params["rgb"] = rgb.upper()
        await self._request("POST", "/identify", params=params)

    # ------------------------------------------------------------------ #
    # Ownership (the board protocol §3)
    # ------------------------------------------------------------------ #
    async def claim(self) -> str:
        """Lock the board to this Home Assistant. Returns the token, which the board
        gives out once. ``window_closed`` and ``already_claimed`` come back as
        ``BoardApiError`` with those codes."""
        data = await self._request("POST", "/claim", timeout=CLAIM_TIMEOUT_SECONDS)
        token = data.get("token")
        if not isinstance(token, str) or not token:
            raise BoardApiError("bad_response", "no token in the claim answer")
        return token

    async def release(self) -> None:
        await self._request("POST", "/release")

    # ------------------------------------------------------------------ #
    # Once claimed: the state, and the commands. A command returns once the board has
    # acted; the state it led to arrives on the event stream.
    # ------------------------------------------------------------------ #
    async def state(self) -> dict[str, Any]:
        return await self._request("GET", "/state")

    async def events(self) -> AsyncIterator[StreamEvent]:
        """``GET /events``: the full state first, then each change, until the board ends
        the stream or it goes quiet for ``STREAM_READ_TIMEOUT_SECONDS``.

        Close it with ``contextlib.aclosing`` when stopping early, so the connection is
        released at once (the board serves one stream at a time).
        """
        timeout = aiohttp.ClientTimeout(
            total=None,
            sock_connect=REQUEST_TIMEOUT_SECONDS,
            sock_read=STREAM_READ_TIMEOUT_SECONDS,
        )
        async with self._response("GET", "/events", timeout=timeout) as resp:
            parser = SseParser()
            async for line in resp.content:
                event = parser.feed(line)
                if event is not None:
                    yield event

    async def settings(self) -> dict[str, Any]:
        return await self._request("GET", "/settings")

    async def put_settings(self, **changes: Any) -> None:
        """Only the keys given: the board validates them together, all or nothing, and
        leaves every other setting as it is (the board protocol §6.3)."""
        await self._request("PUT", "/settings", body=dict(changes))

    async def light(
        self,
        *,
        on: int,
        level: int | None = None,
        ct: int | None = None,
        hs: tuple[int, int] | None = None,
        xy: tuple[int, int] | None = None,
    ) -> dict[str, Any]:
        """``POST /light`` (the board protocol §6.1): what the lights in Light mode are now, so
        the hub shows it. Only the keys given; the board leaves the rest as they are.

        Returns the answer: ``{"ok": false, "ignored": …}`` inside the board's echo window
        after a hub command is an answer, not an error. An error status raises
        ``BoardApiError`` as every other call does."""
        body: dict[str, Any] = {"on": on}
        if level is not None:
            body["level"] = level
        if ct is not None:
            body["ct"] = ct
        if hs is not None:
            body["hs"] = list(hs)
        if xy is not None:
            body["xy"] = list(xy)
        return await self._request("POST", "/light", body=body)

    async def zigbee_pair(self) -> None:
        """Start network steering now, inside the hub's own pairing window."""
        await self._request("POST", "/zigbee/pair")

    async def button_release(self) -> bool:
        """``POST /button/release`` (the board protocol §6.2): Home Assistant says the
        tap has been dealt with, and the board reports Off so the touchscreen clears. A
        press is held until it is released.

        ``True`` when a press was held and is now released. ``False`` for ``409
        no_press``: there was nothing to release, because the touchscreen got there
        first. That is a fact, not a refusal, so a release that arrives late does not
        fail on it. Every other error raises ``BoardApiError`` as every other call does
        (``wrong_role`` outside Switch or Button mode, ``zigbee_busy`` …)."""
        try:
            await self._request("POST", "/button/release")
        except BoardApiError as err:
            if err.code == "no_press":  # NO_PRESS
                return False
            raise
        return True

    # ------------------------------------------------------------------ #
    # Firmware (the board protocol §6.5)
    # ------------------------------------------------------------------ #
    async def update(self, image: bytes, sha256_hex: str) -> dict[str, Any] | None:
        """``POST /update``: push a firmware image the caller has already checked.

        The board hashes the body as it writes it and refuses one that does not match
        ``X-Firmware-SHA256`` (``sha_mismatch``), so the digest is checked twice. On
        success the board answers ``{"ok": true, "version": …}`` and reboots two seconds
        later; that dict is returned.

        ``None`` means the answer was lost: the connection was made and the body went (or
        may have gone), but no readable answer came back. The board may be installing, so
        this is not a refusal: the caller waits for ``board.fw``. A failure in the connect
        phase raises ``unreachable``, because then nothing was sent. A refusal raises with
        the board's code, as every other call does."""
        headers = {"Content-Type": "application/octet-stream"}
        headers["X-Firmware-SHA256"] = sha256_hex  # HEADER:sha
        try:
            async with self._response(
                "POST",
                "/update",
                data=image,
                extra_headers=headers,
                timeout=aiohttp.ClientTimeout(
                    total=UPDATE_TIMEOUT_SECONDS, sock_connect=REQUEST_TIMEOUT_SECONDS
                ),
            ) as resp:
                try:
                    data = await resp.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError):
                    return None
                return data if isinstance(data, dict) else None
        except BoardApiError as err:
            if _body_was_sent(err):  # LOST200
                return None
            raise

    async def reboot(self) -> None:
        await self._request("POST", "/reboot")


def _body_was_sent(err: BoardApiError) -> bool:
    """Whether a failed push may have reached the board (the lost 200 of the board
    protocol §6.5).

    aiohttp has no "request written" flag, so the line is drawn by the error's class: a
    refused connection, a name that does not resolve, or a timeout while connecting
    (``ClientConnectorError``, ``ConnectionTimeoutError``) sent nothing. Any other loss of
    the link (a read timeout, a reset, a dropped connection) came after the connection was
    made. A ``5xx`` with no error of the board's own is counted as after too."""
    if err.code != "unreachable":
        return False
    if err.status is not None:
        return True
    return not isinstance(
        err.__cause__, (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError)
    )


async def _error_from(resp: aiohttp.ClientResponse) -> BoardApiError:
    """The error a status of 400 or more stands for."""
    try:
        data = await resp.json(content_type=None)
    except (ValueError, aiohttp.ContentTypeError, aiohttp.ClientPayloadError):
        data = None
    if isinstance(data, dict) and data.get("error"):
        return BoardApiError(str(data["error"]), str(data.get("message") or ""), resp.status)
    if resp.status >= 500:
        # No error of the board's own: something in front of it, or the board busy
        # restarting. The same as no answer.
        return BoardApiError("unreachable", f"HTTP {resp.status}", resp.status)
    return BoardApiError("bad_response", f"HTTP {resp.status}", resp.status)


def _url_host(host: str) -> str:
    """An IPv6 literal needs brackets in a URL; anything else goes in as it is."""
    return f"[{host}]" if ":" in host and not host.startswith("[") else host
