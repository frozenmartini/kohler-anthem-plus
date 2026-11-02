"""Authenticated REST client for the Kohler Konnect cloud API.

Wraps :class:`~.auth.KohlerAuth` with the headers every call needs, transparent token
refresh, and translation of Kohler's two error channels into exceptions.

Kohler reports failure in two places and you have to check both:

* the HTTP status, and
* a ``statusCode`` field **inside** a 200/400 body — ``900`` means the device is offline,
  ``902`` means it is running and refuses the edit.

A request can therefore "succeed" with HTTP 200 and still have done nothing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any

import aiohttp

from .auth import AuthError, AuthUnavailable, KohlerAuth
from .connectivity import RecoveryBackoff, error_label
from .models import OutletStateSource, resolve_outlet_source
from .const import (
    API_BASE,
    APIM_SUBSCRIPTION_KEY,
    CUSTOMER_DEVICE,
    GCS_ADVANCE_STATE,
    GCS_PRESETS,
    GCS_STATE,
    GCS_USAGE,
    HUB_CONFIGURATION,
    HUB_EXPERIENCES,
    HUB_FAVORITES,
    HUB_STATE,
    HUB_USAGE,
    MOBILE_SETTINGS,
    SKU_GCS,
    SKU_HUB,
    STATUS_DEVICE_OFFLINE,
    STATUS_DEVICE_RUNNING,
    STATUS_OTA_IN_PROGRESS,
)

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)


class KohlerError(Exception):
    """A Kohler API call failed."""

    def __init__(self, message: str, payload: Any = None, status: int | None = None) -> None:
        super().__init__(message)
        self.payload = payload
        #: HTTP status when this came from a response, else None. Lets a caller tell apart
        #: failures that mean different things — a 404 on a collection endpoint is "empty",
        #: not "broken" — without parsing the message string.
        self.status = status


class DeviceOffline(KohlerError):
    """The device is powered off or has lost its cloud link (statusCode 900).

    Expected and transient — surface it gently rather than as a failure.
    """


class CloudUnavailable(KohlerError):
    """Shared cloud failure; callers must wait for the account's recovery gate."""

    def __init__(self, retry_after: float = 0, status: int | None = None) -> None:
        super().__init__("Kohler cloud is temporarily unavailable", status=status)
        self.retry_after = retry_after


class DeviceRunning(KohlerError):
    """The device is running and refuses the change (statusCode 902).

    Editing a HUB favourite requires the system to be stopped first. Activating one is
    allowed at any time, which is why the practical pattern is to pre-create a favourite
    per state and switch by activation rather than editing at runtime.
    """


class OtaInProgress(KohlerError):
    """Kohler's cloud says a firmware update is in progress (statusCode 903).

    Every HUB command is refused while it does, and the flag has been seen to outlast a
    finished update by hours (``docs/hub/firmware.md``). Waiting and power cycles didn't
    clear it; removing the hub from the Konnect app and adding it again did.
    """


class Device:
    """One device on the account."""

    def __init__(self, raw: dict[str, Any]) -> None:
        self.raw = raw
        self.device_id: str = raw.get("deviceId") or raw.get("deviceid") or ""
        self.sku: str = raw.get("sku") or ""
        self.name: str = raw.get("logicalName") or raw.get("name") or self.device_id
        self.serial_number: str | None = raw.get("serialNumber")

    def __repr__(self) -> str:
        return f"<Device {self.sku} {self.device_id} {self.name!r}>"


class Customer:
    """The account record, which is also where the device list lives.

    Devices are nested under ``customerHome[].devices[]`` — note the singular key, which is
    easy to guess wrong. The account also decides the units the API reports in.
    """

    def __init__(self, raw: dict[str, Any]) -> None:
        self.raw = raw
        # "Fahrenheit" or "Celsius". Kohler's REST API and the GCS valve byte both report
        # Celsius regardless; this is the account's *display* preference, which the mobile
        # app converts to locally. The HUB's favourite temperatures, however, ARE in this
        # unit — so it decides how HUB writes are encoded.
        self.temperature_unit: str = raw.get("temperatureUnit") or "Fahrenheit"
        self.water_units: str = raw.get("waterUnits") or "Standard"
        self.devices: list[Device] = [
            Device(device)
            for home in _as_list(raw.get("customerHome") or raw.get("homes"))
            if isinstance(home, dict)
            for device in _as_list(home.get("devices"))
            if isinstance(device, dict)
        ]

    def device(self, sku: str) -> Device | None:
        """The first device with the given SKU, or None."""
        return next((d for d in self.devices if d.sku == sku), None)

    def devices_of(self, sku: str) -> list[Device]:
        """Every device with the given SKU."""
        return [d for d in self.devices if d.sku == sku]

    @property
    def gcs_devices(self) -> list[Device]:
        """Anthem digital valves on the account."""
        return self.devices_of(SKU_GCS)

    @property
    def hub_devices(self) -> list[Device]:
        """Anthem Plus system controllers on the account."""
        return self.devices_of(SKU_HUB)

    @property
    def has_gcs(self) -> bool:
        """Whether the account has at least one Anthem digital valve."""
        return bool(self.gcs_devices)

    @property
    def has_hub(self) -> bool:
        """Whether the account has at least one Anthem Plus controller."""
        return bool(self.hub_devices)

    @property
    def other_devices(self) -> list[Device]:
        """Devices this integration does not support.

        The Konnect app covers many Kohler product lines (DTV, Numi, Blade, faucets, and
        more). They appear on the same account and must be ignored rather than treated as
        a malformed Anthem device.
        """
        return [d for d in self.devices if d.sku not in (SKU_GCS, SKU_HUB)]

    @property
    def supported_devices(self) -> list[Device]:
        """Anthem devices this integration can drive."""
        return self.gcs_devices + self.hub_devices

    @property
    def outlet_source(self) -> OutletStateSource | None:
        """Which channel should feed outlet, temperature, and flow entities.

        GCS wins whenever it is present — see
        :func:`~.models.resolve_outlet_source` for why HUB-sourced outlets would go stale
        rather than merely lag on a both-devices account.
        """
        return resolve_outlet_source(self.has_gcs, self.has_hub)

    def describe(self) -> str:
        """A short human summary of what was found, for logs and the config flow.

        Note a GCS and a HUB on one account are often the SAME physical shower, reached
        through two different touchscreen interfaces — see :mod:`.models` for why. They are
        still presented as two separate devices: they behave differently, and the HUB's
        state consistently trails the valve's.
        """
        parts = []
        if self.has_gcs:
            parts.append(f"{len(self.gcs_devices)} Anthem valve(s)")
        if self.has_hub:
            parts.append(f"{len(self.hub_devices)} Anthem Plus controller(s)")
        if not parts:
            return "no Anthem devices found on this account"
        summary = " and ".join(parts)
        if self.other_devices:
            skus = ", ".join(sorted({d.sku for d in self.other_devices}))
            summary += f" (ignoring other Kohler devices: {skus})"
        return summary


# Account-level identifiers, kept out of the command record. The device id is recorded on its
# own, once, as `device_id`.
_COMMAND_BODY_OMIT = frozenset({"tenantId", "deviceId"})
_UNUSED_SLOT_WORDS = frozenset({"00000000", "0000000000000000"})


def describe_command(
    method: str, path: str, body: dict[str, Any] | None
) -> dict[str, Any]:
    """What a command asked for, compact enough for one journal line.

    `solowritesystem` carries seven secondary-valve slots that are always the unused
    sentinel; they are dropped, so the record shows only the words that mean something.
    """
    described: dict[str, Any] = {"method": method.upper(), "endpoint": path}
    if not isinstance(body, dict):
        return described
    if body.get("deviceId"):
        described["device_id"] = body["deviceId"]
    kept: dict[str, Any] = {}
    for key, value in body.items():
        if key in _COMMAND_BODY_OMIT:
            continue
        if isinstance(value, dict):
            value = {
                k: v for k, v in value.items()
                if not (isinstance(v, str) and v in _UNUSED_SLOT_WORDS)
            }
        kept[key] = value
    if kept:
        described["body"] = kept
    return described


def _reply_fields(payload: Any) -> dict[str, Any]:
    """Kohler's in-body verdict, when the reply has one — e.g. `903` "OTA in progress"."""
    if not isinstance(payload, dict):
        return {}
    fields: dict[str, Any] = {}
    if payload.get("statusCode") is not None:
        fields["status_code"] = payload["statusCode"]
    message = payload.get("message")
    if message:
        fields["message"] = str(message)[:200]
    return fields


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


class KohlerClient:
    """Authenticated access to the Kohler Konnect cloud API."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        auth: KohlerAuth,
        tenant_id: str | None = None,
    ) -> None:
        self._session = session
        self._auth = auth
        self._tenant_id = tenant_id
        self._cloud_backoff = RecoveryBackoff()
        self._cloud_lock = asyncio.Lock()
        self._auth_blocked = False
        self._server_retry_until = 0.0
        self._failure_epoch = 0
        self.on_connectivity = None
        # Called with ("command_sent" | "command_result", **fields) around every request that
        # is not a GET. See `async_request`.
        self.on_command = None
        self._command_seq = 0

    @property
    def cloud_available(self) -> bool:
        return self._cloud_backoff.since is None and not self._auth_blocked

    @property
    def cloud_retry_delay(self) -> float:
        return self._cloud_backoff.remaining

    def request_recovery(self) -> None:
        """A user-requested refresh may investigate a network failure immediately."""
        if time.monotonic() >= self._server_retry_until:
            self._cloud_backoff.due = None

    def _connection_event(self, event: str, **fields: Any) -> None:
        if self.on_connectivity is not None:
            self.on_connectivity(event, **fields)

    @property
    def auth(self) -> KohlerAuth:
        """The underlying auth handler, for persisting a rotated refresh token."""
        return self._auth

    @property
    def tenant_id(self) -> str | None:
        """The account id every device call is keyed on."""
        return self._tenant_id or self._auth.tenant_id

    def _command_event(self, event: str, **fields: Any) -> None:
        if self.on_command is None:
            return
        try:
            self.on_command(event, **fields)
        except Exception:  # diagnostics must never interrupt a command
            _LOGGER.debug("Kohler command journal failed", exc_info=True)

    async def async_request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        allow_retry: bool = True,
    ) -> Any:
        """Request once, recording every command — anything but a GET — and its outcome.

        **Why commands are recorded here, and nowhere else.** The MQTT capture shows what the
        devices said, never what was asked of them. On 2026-09-24 three commands from Home
        Assistant produced no device reaction at all — a `stopall`, an outlet switch and a
        `custom_shower` — and the evidence ran out at the same place every time: nothing said
        whether a request left, or what Kohler answered. Every write in the integration comes
        through this method, so this is the one place a record cannot be bypassed.

        Two records per command, paired by `seq`: `command_sent` before the request, and
        `command_result` after it, with the time taken and either `accepted` (and Kohler's
        in-body `statusCode`, when it sends one) or the error. The account's `tenantId` is
        dropped from the recorded body. Reads are not recorded here at all, and nor is the MQTT
        session's own registration POST, which `async_register_mobile_device` sends through
        the gate directly.
        """
        if method.upper() == "GET":
            return await self._async_gated_request(
                method, path, json_body=json_body, allow_retry=allow_retry
            )
        self._command_seq += 1
        seq = self._command_seq
        described = describe_command(method, path, json_body)
        self._command_event("command_sent", seq=seq, **described)
        started = time.monotonic()
        try:
            result = await self._async_gated_request(
                method, path, json_body=json_body, allow_retry=allow_retry
            )
        except asyncio.CancelledError:
            self._command_done(seq, described, started, "cancelled")
            raise
        except Exception as err:
            self._command_done(
                seq, described, started, "failed",
                reply=getattr(err, "payload", None), error=error_label(err),
            )
            raise
        self._command_done(seq, described, started, "accepted", reply=result)
        return result

    def _command_done(
        self, seq: int, described: dict[str, Any], started: float, outcome: str,
        *, reply: Any = None, error: str | None = None,
    ) -> None:
        """The `command_result` record and its log line — one shape for every outcome."""
        elapsed = _elapsed_ms(started)
        fields = _reply_fields(reply)
        if error is not None:
            fields = {"error": error, **fields}
        self._command_event(
            "command_result", seq=seq, endpoint=described["endpoint"],
            outcome=outcome, ms=elapsed, **fields,
        )
        _LOGGER.info(
            "Kohler command %s %s %s in %d ms%s%s",
            described["method"], described["endpoint"], outcome, elapsed,
            f": {error}" if error else "",
            f" (statusCode {fields['status_code']})" if "status_code" in fields else "",
        )

    async def _async_gated_request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        allow_retry: bool = True,
    ) -> Any:
        """Request once, with one shared recovery gate for every device and MQTT."""
        if self._auth_blocked:
            raise AuthError("Kohler reauthentication required")
        recovering = self._cloud_backoff.since is not None
        if recovering:
            await self._cloud_lock.acquire()
        epoch = self._failure_epoch
        try:
            if self._auth_blocked:
                raise AuthError("Kohler reauthentication required")
            if self._cloud_backoff.remaining:
                raise CloudUnavailable(self._cloud_backoff.remaining)
            try:
                result = await self._async_request(
                    method, path, json_body=json_body, allow_retry=allow_retry
                )
            except (CloudUnavailable, AuthUnavailable) as err:
                first = self._cloud_backoff.since is None
                # Requests already in flight when the first failure arrived must not
                # accelerate backoff once per device. Only a new recovery probe does.
                delay = self._cloud_backoff.remaining
                if first or recovering:
                    self._failure_epoch += 1
                    delay = self._cloud_backoff.fail(minimum=getattr(err, "retry_after", 0))
                if getattr(err, "retry_after", 0):
                    self._server_retry_until = time.monotonic() + err.retry_after
                    self._cloud_backoff.due = max(self._cloud_backoff.due or 0, self._server_retry_until)
                self._connection_event(
                    "cloud_failed" if first else "cloud_retry_failed",
                    error=error_label(err), retry_in=delay,
                )
                raise
            except DeviceOffline:
                # The API answered successfully; its device verdict is a separate fact.
                if self._cloud_backoff.since is not None and epoch == self._failure_epoch:
                    self._cloud_backoff.reset()
                    self._server_retry_until = 0.0
                    self._connection_event("cloud_recovered")
                device_id = (json_body or {}).get("deviceId") or path.rsplit("/", 1)[-1]
                # Reads own their freshness checks. A delayed GET's 900 must not
                # override a newer device push before the watcher can discard it.
                if method.upper() != "GET":
                    self._connection_event("device_offline", device_id=device_id)
                raise
            except AuthError:
                if not self._auth_blocked:
                    self._auth_blocked = True
                    self._connection_event("auth_required")
                raise
            if self._cloud_backoff.since is not None and epoch == self._failure_epoch:
                self._cloud_backoff.reset()
                self._server_retry_until = 0.0
                self._connection_event("cloud_recovered")
            return result
        finally:
            if recovering:
                self._cloud_lock.release()

    async def _async_request(
        self, method: str, path: str, *, json_body: dict[str, Any] | None = None,
        allow_retry: bool = True,
    ) -> Any:
        """Make an authenticated request, refreshing the token once on a 401."""
        token = await self._auth.async_get_access_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Ocp-Apim-Subscription-Key": APIM_SUBSCRIPTION_KEY,
            "Accept": "application/json",
        }
        if json_body is not None:
            headers["Content-Type"] = "application/json"

        try:
            async with self._session.request(
                method,
                f"{API_BASE}{path}",
                json=json_body,
                headers=headers,
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                text = await resp.text()
                status = resp.status
                retry_header = getattr(resp, "headers", {}).get("Retry-After", "0")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CloudUnavailable() from err

        if status == 429 or status >= 500:
            try:
                retry_after = max(0, float(retry_header))
            except (TypeError, ValueError):
                from email.utils import parsedate_to_datetime
                import time
                try:
                    retry_after = max(0, parsedate_to_datetime(retry_header).timestamp() - time.time())
                except (TypeError, ValueError, OverflowError):
                    retry_after = 0
            raise CloudUnavailable(retry_after, status)

        # A 401 usually means the access token aged out mid-flight; one retry with a
        # freshly minted token is enough. Retrying more would mask a real auth failure.
        if status == 401 and allow_retry:
            # INFO, not DEBUG. This is rare, it costs a token refresh plus a second round
            # trip — seconds, not milliseconds — and it is the only thing in this client that
            # can make a single call take that long. A 5.05 s valve restore on 2026-08-15
            # could not be explained afterwards precisely because this line was invisible
            # under default logging. See the session 8 handoff.
            _LOGGER.info(
                "401 from %s — the access token aged out mid-request; refreshing it and "
                "retrying once. Expect this call to take a few seconds longer than usual",
                path,
            )
            # Say "this token was rejected" rather than "refresh now". The distinction
            # matters when calls overlap, which here they routinely do: if another
            # caller already refreshed while this request was in flight, the token it
            # holds is good, this invalidates nothing, and the retry below picks it
            # up without a round trip. Calling async_refresh() unconditionally instead
            # would redeem the rotating refresh token once per 401 — and B2C retires the
            # previous one on every redeem, so two concurrent 401s left the loser
            # presenting a dead token and looking like a revoked account.
            self._auth.invalidate_access_token(token)
            return await self._async_request(
                method, path, json_body=json_body, allow_retry=False
            )
        if status == 401:
            raise AuthError("Kohler rejected a freshly refreshed access token")

        payload: Any = None
        if text:
            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                payload = text

        self._raise_for_payload(status, path, payload)
        return payload

    @staticmethod
    def _raise_for_payload(status: int, path: str, payload: Any) -> None:
        """Translate Kohler's HTTP status and in-body statusCode into exceptions."""
        inner = payload.get("statusCode") if isinstance(payload, dict) else None
        if inner == STATUS_DEVICE_OFFLINE:
            raise DeviceOffline(
                "The Kohler device is offline. Check that it is powered on and "
                "connected to Wi-Fi.",
                payload,
            )
        if inner == STATUS_DEVICE_RUNNING:
            raise DeviceRunning(
                "The system is running, so this change was rejected. Stop it first "
                "(stopall), then retry.",
                payload,
            )
        if inner == STATUS_OTA_IN_PROGRESS:
            raise OtaInProgress(
                "Kohler's cloud says the Anthem Plus is updating its firmware, so it refuses "
                "Anthem Plus commands. If the update has finished, remove the Anthem Plus "
                "in the Konnect app and add it again.",
                payload,
                status,
            )
        if status >= 400:
            detail = payload if isinstance(payload, str) else repr(payload)
            raise KohlerError(
                f"{path} failed with HTTP {status}: {detail}", payload, status
            )

    # ------------------------------------------------------------------ #
    # Reads
    # ------------------------------------------------------------------ #
    async def async_get_customer(self) -> Customer:
        """Read the account: its devices plus the units the API reports in."""
        tenant_id = self.tenant_id
        if not tenant_id:
            raise AuthError("No tenant id available; sign in first.")
        payload = await self.async_request(
            "GET", CUSTOMER_DEVICE.format(tenant_id=tenant_id)
        )
        if not isinstance(payload, dict):
            raise KohlerError("Unexpected customer-device response", payload)
        return Customer(payload)

    async def async_register_mobile_device(
        self, mobile_device_id: str | None = None
    ) -> dict[str, Any]:
        """Register a mobile client and return Azure IoT Hub credentials.

        This is how the real-time MQTT status stream is reached. The returned settings
        carry ``ioTHub`` (hostname), ``deviceId`` (the MQTT client id to use), ``username``
        and ``password`` (a short-lived SAS token).

        The credentials are per-session and must NEVER be persisted or logged — obtain
        them fresh on each connect.

        ``mobile_device_id`` **should** be persisted and reused, though: it is the identity,
        not a credential. Omitting it generates a throwaway one, which registers what Kohler
        sees as another phone on every single connect.
        """
        tenant_id = self.tenant_id
        if not tenant_id:
            raise AuthError("No tenant id available; sign in first.")
        device_id = mobile_device_id or uuid.uuid4().hex[:16]
        payload = {
            "tenantId": tenant_id,
            "mobileDeviceId": device_id,
            "username": "HomeAssistant",
            "os": "Android",
            "devicePlatform": "FirebaseCloudMessagingV1",
            "deviceHandle": f"ha_{device_id}",
            "tags": ["FirmwareUpdate"],
        }
        # Straight to the gated request, not `async_request`: this POST is the MQTT session's
        # own registration, repeated on every connect and reconnect, not a command to a
        # device. Recorded as one, a flaky connection would bury the real commands in the
        # `commands` journal. Its failures still reach the connectivity trail through the gate.
        data = await self._async_gated_request("POST", MOBILE_SETTINGS, json_body=payload)
        settings = (data or {}).get("ioTHubSettings") or {}
        if not settings.get("ioTHub"):
            raise KohlerError("Kohler returned no IoT Hub settings", data)
        return settings

    async def async_get_gcs_state(self, device_id: str) -> Any:
        """Live valve state: both zone words' fields, warmup, and the active preset.

        The read that seeds every valve entity at setup and on each MQTT reconnect, and
        the same field the Konnect app reads for warmup (``warmUpState.warmUp``). Partly
        cached on Kohler's side — the device's own MQTT push is the final word.
        """
        return await self.async_request("GET", GCS_STATE.format(device_id=device_id))

    async def async_get_gcs_settings(self, device_id: str) -> dict[str, Any]:
        """Read the valve's own settings block, including its outlet topology.

        This is the authoritative source for how many outlets sit on each valve — it comes
        from the valve itself, so it works without an Anthem Plus controller. Note the path
        is ``gcs-state/gcsadvancestate/…``, NOT the plain ``gcs-configuration/…``, which
        returns null for every structural field on a controller-attached valve.
        """
        payload = await self.async_request(
            "GET", GCS_ADVANCE_STATE.format(device_id=device_id)
        )
        if not isinstance(payload, dict):
            return {}
        return payload.get("setting") or {}

    async def async_get_hub_state(self, device_id: str) -> dict[str, Any]:
        """Live HUB status: per-zone shower, steam, music, light."""
        return await self.async_request("GET", HUB_STATE.format(device_id=device_id))

    async def async_get_gcs_presets(self, device_id: str) -> dict[str, Any]:
        """The valve's stored presets, as ``gcsPresetExperienceDetails[]``.

        Only needed to seed and as a backstop: the device pushes ``GCS_PRESET_STS`` on every
        create, edit, rename, and delete, so preset changes do not need polling.
        """
        return await self.async_request("GET", GCS_PRESETS.format(device_id=device_id))

    async def async_get_usage(
        self, kind: str, device_id: str, from_date: str, to_date: str, interval: str = "Day"
    ) -> Any:
        """Water usage per UTC day or per month, from the controller's history (`kind="hub"`,
        `hub-usage`) or the valve's (`kind="valve"`, `gcs-usage`). Dates are `YYYY-MM-DD`,
        both inclusive. `interval` is `"Day"` or `"Month"`; anything else raises `ValueError`
        before any request.

        Read only by the opt-in "Water usage" switch (`water_usage.py`): a `"Month"` read when
        its statistic is empty, to find the first month with water, then `"Day"` reads in
        chunks of at most `WATER_USAGE_CHUNK_DAYS` days. See `usage.py` for the reply and
        `docs/gcs/api.md` for what was measured about it.

        **Outside the account's outage gate** (`_async_gated_request`), on purpose. Through
        the gate, a 429, a 5xx or a timeout from this optional read would count as the whole
        cloud failing: every device marked lost and every command refused for a minute or
        more, possibly just as someone turns the shower back on. Here a failure is only this
        read's, and the caller retries it. It still respects the gate's state: no read while a
        recovery is pending or the sign-in is blocked.
        """
        if interval not in ("Day", "Month"):
            raise ValueError(f"usage interval must be Day or Month, not {interval!r}")
        if self._auth_blocked:
            raise AuthError("Kohler reauthentication required")
        if self._cloud_backoff.remaining:
            raise CloudUnavailable(self._cloud_backoff.remaining)
        path = (HUB_USAGE if kind == "hub" else GCS_USAGE).format(device_id=device_id)
        return await self._async_request(
            "GET", f"{path}?FromDate={from_date}&ToDate={to_date}&Interval={interval}"
        )

    async def async_get_hub_favorites(self, device_id: str) -> dict[str, Any]:
        """The HUB's saved favourites — the unit of control for this device."""
        return await self.async_request("GET", HUB_FAVORITES.format(device_id=device_id))

    async def async_get_hub_experiences(self, device_id: str) -> dict[str, Any]:
        """The HUB's firmware experience programs, grouped by category."""
        return await self.async_request(
            "GET", HUB_EXPERIENCES.format(device_id=device_id)
        )

    async def async_get_hub_configuration(self, device_id: str) -> dict[str, Any]:
        """Zones, outlets, installed parts, and capability flags."""
        return await self.async_request(
            "GET", HUB_CONFIGURATION.format(device_id=device_id)
        )


def _as_list(value: Any) -> list[Any]:
    """Coerce a possibly-missing API list field into a list."""
    return value if isinstance(value, list) else []
