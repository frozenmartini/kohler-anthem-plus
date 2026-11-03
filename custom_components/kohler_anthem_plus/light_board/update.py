"""A Zigbee board's Firmware update entity: the latest Zigbee Anthema release, installed.

The release comes from one coordinator shared by every board (``releases.py``), the
board's version from its stream (``board.fw``). **The install:** Home Assistant downloads
``SHA256SUMS`` and the image and checks the digest before anything reaches the board,
then pushes it (``POST /update``, the board protocol §6.5) with the digest in a header;
the board checks it again. The service call returns once the board answers, and the
board reboots two seconds later.

**A lost answer** is not a refusal: on a weak link the ``200`` can be lost while the board
installs (step 3.5's house check), so ``BoardApi.update`` returns ``None`` and the board's
own report decides. **The wait:** the card says "installing" until the board reports the
new version, or until its stream shows it refused the image it was receiving, or for
``INSTALL_WAIT_SECONDS`` (the first-start check's 10-minute Zigbee window plus a minute; a
board that fails it rolls back), then clears with a warning. It
stays available while the board reboots, so the progress reaches the state machine.
``in_progress`` is a property, not Core's attribute: Core clears that attribute when
``async_install`` returns, which is before the reboot.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime
from typing import Any

import aiohttp

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import UpdateFailed

from ..const import INSTALL_WAIT_SECONDS
from .coordinator import BoardCoordinator
from .entity import BoardEntity
from .releases import Release, ZigbeeAnthemaReleases, async_get_releases, async_github_token

_LOGGER = logging.getLogger(__name__)

# The two downloads (step 4.4's DECISIONS §2.3). GitHub's asset links redirect; aiohttp
# follows them, and drops the ``Authorization`` header when the redirect leaves the host.
_SUMS_SECONDS = 30
_IMAGE_SECONDS = 120

_SHA256_HEX = re.compile(r"[0-9a-fA-F]{64}")

# The words a refusal of ``POST /update`` is shown in, after "Zigbee board <name> ". The
# board's own message is free text and never shown (``coordinator._COMMAND_ERRORS``).
_UPDATE_ERRORS = {
    "busy": "is already installing an update. Try again when it is done",
    "sha_mismatch": "received a damaged image. Try again",
    "bad_image": "refused the image: it is not a valid firmware image for this board",
    "wrong_firmware": "refused the image: it is firmware for another kind of device",
    "too_large": "refused the image: it is larger than the board's update slot",
    "bad_request": "refused the update request",
    "internal": "could not write the update. Try again",
}


def _expected_digest(sums: str, name: str) -> str | None:
    """The digest ``SHA256SUMS`` gives for ``name`` (GNU format: ``<64 hex>  <name>``, a
    ``*`` before the name in binary mode), lower-cased. Only the exact name counts, so
    the ``-factory`` image's line is never taken."""
    for line in sums.splitlines():
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest, file_name = parts[0], parts[1].strip().removeprefix("*")
        if file_name == name and _SHA256_HEX.fullmatch(digest):
            return digest.lower()
    return None


def _first_line(text: str) -> str | None:
    """The notes' first line of text: a Markdown heading (``# Zigbee Anthema 0.7.0``) is
    skipped, as the card shows the summary as it is."""
    for line in text.splitlines():
        if (line := line.strip()) and not line.startswith("#"):
            return line[:255]
    return None


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    releases = async_get_releases(hass)

    def add(coordinator: BoardCoordinator) -> None:
        async_add_entities([BoardFirmwareUpdate(coordinator, releases)])

    entry.runtime_data.async_register_platform(Platform.UPDATE, add)


class BoardFirmwareUpdate(BoardEntity, UpdateEntity):
    _attr_name = "Firmware"
    _attr_translation_key = "firmware"
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.PROGRESS
        | UpdateEntityFeature.RELEASE_NOTES
    )
    _attr_title = "Zigbee Anthema firmware"
    # Core files an installable update entity under Configuration unless told otherwise.
    _attr_entity_category = None

    def __init__(
        self, coordinator: BoardCoordinator, releases: ZigbeeAnthemaReleases
    ) -> None:
        super().__init__(coordinator, "firmware")
        self._releases = releases
        self._installing = False
        # The release's version, which the board should report, until the wait ends.
        self._target: str | None = None
        # The stream has shown this push arrive (``receiving`` or ``verifying``), so an
        # ``idle`` with an error after it is the board refusing this image.
        self._push_seen = False
        self._cancel_wait: CALLBACK_TYPE | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        releases = self._releases
        self.async_on_remove(releases.async_add_listener(self.async_write_ha_state))

    async def async_will_remove_from_hass(self) -> None:
        self._cancel_timer()
        # A push still running when the entity goes must not start a wait afterwards.
        self._installing = False
        self._target = None
        await super().async_will_remove_from_hass()

    @property
    def available(self) -> bool:
        # The card stays available while the board reboots mid-install.
        return super().available or self._installing

    @property
    def installed_version(self) -> str | None:
        return self.board.fw

    @property
    def latest_version(self) -> str | None:
        return release.version if (release := self._releases.data) else None

    @property
    def release_url(self) -> str | None:
        return release.url if (release := self._releases.data) else None

    @property
    def release_summary(self) -> str | None:
        return _first_line(release.notes) if (release := self._releases.data) else None

    async def async_release_notes(self) -> str | None:
        return (release.notes or None) if (release := self._releases.data) else None

    @property
    def in_progress(self) -> bool:
        return self._installing

    @property
    def update_percentage(self) -> int | None:
        """The board's own percentage while the image arrives; 100 once it is in and
        the board checks it and reboots. Indeterminate once the stream has gone: the
        held ``rebooting`` is stale then."""
        if not self.coordinator.last_update_success:
            return None
        state = self.board.update_state
        if state == "receiving":
            return self.board.update_percent
        if state in ("verifying", "rebooting"):
            return 100
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        release = self._releases.data
        return {
            "update_state": self.board.update_state,
            "update_error": self.board.update_error,
            "release_published_at": release.published_at if release else None,
        }

    # -- the install ---------------------------------------------------------- #
    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Download, check, push; then return, and let the board's report (or the wait)
        end the install. ``backup`` is ignored: the board keeps its previous image."""
        fail = f"Zigbee board {self.coordinator.board_name} cannot install:"
        release = self._releases.data
        if self._installing:
            raise HomeAssistantError(f"{fail} an install is already running")
        if release is None:
            raise HomeAssistantError(f"{fail} no release is known yet")
        if version is not None and version != release.version:
            raise HomeAssistantError(f"{fail} only the latest release can be installed")

        self._installing = True
        self._push_seen = False
        self.async_write_ha_state()
        # Every failure from here clears the install before it raises.
        try:
            image, expected = await self._download_checked(release)
            answer = await self.coordinator.command(
                lambda: self.coordinator.api.update(image, expected),
                errors=_UPDATE_ERRORS,
            )
        except BaseException:
            self._installing = False
            self.async_write_ha_state()
            raise
        if answer is None:
            _LOGGER.debug(
                "Zigbee board %s: the answer to the push was lost; waiting for %s",
                self.coordinator.board_name,
                release.version,
            )
        if self._installing:  # False if the entity was removed during the push
            self._start_wait(release.version)

    async def _download_checked(self, release: Release) -> tuple[bytes, str]:
        """The image and its digest from ``SHA256SUMS``, or an error. Nothing is sent to
        the board unless the image matches."""
        fail = f"Zigbee board {self.coordinator.board_name} cannot install:"
        image_name = f"zigbee-anthema-{release.version}.bin"
        sums = await self._download(release.sums_url, "the checksums", _SUMS_SECONDS)
        expected = _expected_digest(sums.decode("utf-8", "replace"), image_name)
        if expected is None:
            raise HomeAssistantError(f"{fail} SHA256SUMS has no line for {image_name}")
        image = await self._download(release.image_url, "the image", _IMAGE_SECONDS)
        if hashlib.sha256(image).hexdigest() != expected:  # GUARD:digest
            raise HomeAssistantError(
                f"{fail} the downloaded image does not match SHA256SUMS"
            )
        return image, expected

    async def _download(self, url: str, what: str, seconds: int) -> bytes:
        fail = f"Zigbee board {self.coordinator.board_name} could not download {what}"
        session = async_get_clientsession(self.hass)
        timeout = aiohttp.ClientTimeout(total=seconds)
        # The firmware repository is private: only the author's overlay has a token, and the
        # API asset address it opens answers the file itself only for this Accept
        # (``releases.py``). With no token the request is as it always was.
        headers: dict[str, str] = {}
        try:
            token = await async_github_token(self.hass)
        except UpdateFailed as err:
            raise HomeAssistantError(f"{fail} ({err})") from None
        if token:
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/octet-stream"}
        try:
            async with session.get(url, headers=headers, timeout=timeout) as resp:
                if resp.status != 200:
                    raise HomeAssistantError(f"{fail} ({resp.status})")
                return await resp.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise HomeAssistantError(f"{fail} ({type(err).__name__})") from None

    # -- the wait for the board's report -------------------------------------- #
    @callback
    def _start_wait(self, version: str) -> None:
        self._target = version
        # The module's name, read now: a test shortens the wait by patching it here.
        wait = INSTALL_WAIT_SECONDS
        self._cancel_wait = async_call_later(self.hass, wait, self._wait_timed_out)
        # After a lost answer the board may already be back on the new version.
        self._finish_if_installed()
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        if self._installing and self.board.update_state in ("receiving", "verifying"):
            self._push_seen = True
        self._finish_if_installed()
        super()._handle_coordinator_update()

    @callback
    def _finish_if_installed(self) -> None:
        """End the wait on the board's new version, or on its refusal of this push."""
        if self._target is None:
            return
        board = self.board
        name = self.coordinator.board_name
        if board.fw == self._target:
            _LOGGER.info("Zigbee board %s is on %s", name, self._target)
        elif self._push_seen and board.update_state == "idle" and board.update_error:
            # A refusal whose answer was lost: the board says why on its stream.
            words = _UPDATE_ERRORS.get(
                board.update_error, f"refused the update ({board.update_error})"
            )
            _LOGGER.warning("Zigbee board %s %s", name, words)
        else:
            return
        self._cancel_timer()
        self._target = None
        self._installing = False

    @callback
    def _wait_timed_out(self, _now: datetime) -> None:
        self._cancel_wait = None
        _LOGGER.warning(
            "Zigbee board %s did not report %s within %d minutes; it reports %s",
            self.coordinator.board_name,
            self._target,
            round(INSTALL_WAIT_SECONDS / 60),
            self.board.fw,
        )
        self._target = None
        self._installing = False  # WAIT:timeout
        self.async_write_ha_state()

    @callback
    def _cancel_timer(self) -> None:
        if self._cancel_wait is not None:
            self._cancel_wait()
            self._cancel_wait = None
