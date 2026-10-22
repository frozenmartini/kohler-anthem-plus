"""Zigbee Anthema's firmware releases: one shared coordinator for the whole integration.

Asks GitHub, anonymously, for the newest release of the firmware repository every
``RELEASES_INTERVAL`` and holds what the boards' Firmware update entities need. There is one
per Home Assistant, not one per board: the answer is the same for every board, and the
anonymous API allows few requests an hour per address. It belongs to no config entry, so it
is stored at ``hass.data[RELEASES_KEY]``, a key of its own, never under the integration's
domain key, which other code reads as "the accounts".

``data`` is None until the first answer (and while the repository has no release), and stays
the last good answer through an outage. An outage is one WARNING, at its first failed check, and
nothing more until a check succeeds (the owner's call at P1, 2026-10-22): a GitHub that does not
answer is not a fault of this integration, so it never reaches Home Assistant's coordinator as an
``UpdateFailed``, which that coordinator would log at ERROR. Until the first answer the checks
come every ``RELEASES_RETRY_INTERVAL``, so a failed check at start-up does not leave the cards
blank for six hours. The request carries no credentials, ever.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from ..const import (
    RELEASES_INTERVAL,
    RELEASES_KEY,
    RELEASES_RETRY_INTERVAL,
    ZIGBEE_ANTHEMA_RELEASES_URL,
    ZIGBEE_ANTHEMA_REPO,
)

_LOGGER = logging.getLogger(__name__)

__all__ = [
    "Release",
    "ZigbeeAnthemaReleases",
    "async_get_releases",
    "ZIGBEE_ANTHEMA_RELEASES_URL",
    "ZIGBEE_ANTHEMA_REPO",
]


@dataclass(frozen=True)
class Release:
    """One published release of Zigbee Anthema, as the board's update entity needs it."""

    version: str  # "0.7.0" (the tag without a leading "v")
    url: str  # html_url
    notes: str  # the body, as written (Markdown)
    image_url: str  # browser_download_url of zigbee-anthema-<version>.bin
    sums_url: str  # browser_download_url of SHA256SUMS
    published_at: str  # ISO 8601, for diagnostics


class ZigbeeAnthemaReleases(DataUpdateCoordinator[Release | None]):
    """One per Home Assistant, shared by every board entry. ``data`` is None until the
    first answer, and stays the last good answer through an outage."""

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=None,
            name="Zigbee Anthema releases",
            update_interval=RELEASES_INTERVAL,
        )
        self.etag: str | None = None
        self.last_error: str | None = None

    async def _async_update_data(self) -> Release | None:
        """The newest release, or the last good answer through an outage, logged once."""
        try:
            release = await self._async_fetch()
        except UpdateFailed as err:
            # No answer yet at all: try again soon, not in six hours.
            self.update_interval = (
                RELEASES_RETRY_INTERVAL if self.data is None else RELEASES_INTERVAL
            )
            if self.last_error is None:
                _LOGGER.warning(
                    "Zigbee Anthema releases could not be checked: %s; keeping the last answer"
                    " and trying again in %s",
                    err,
                    self.update_interval,
                )
            self.last_error = str(err)
            return self.data
        if self.last_error is not None:
            _LOGGER.debug("Zigbee Anthema releases answered again")
        self.last_error = None
        self.update_interval = RELEASES_INTERVAL
        return release

    async def _async_fetch(self) -> Release | None:
        """Ask GitHub for the newest release; a 304 keeps what is held."""
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.etag:
            headers["If-None-Match"] = self.etag  # ETAG
        # The module global, read here, so a test can point it at a local server.
        url = ZIGBEE_ANTHEMA_RELEASES_URL
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                url, headers=headers, timeout=aiohttp.ClientTimeout(total=20)
            ) as resp:
                status = resp.status
                if status == 304:
                    return self.data
                if resp.status == 404:  # NOT_FOUND
                    _LOGGER.debug("Zigbee Anthema has no published release yet")
                    # The held ETag belongs to an answer no longer held: a 304 for it later
                    # would keep None.
                    self.etag = None
                    return None
                if status != 200:
                    raise UpdateFailed(f"GitHub answered {status}")
                etag = resp.headers.get("ETag")
                try:
                    body = await resp.json(content_type=None)
                except ValueError:
                    body = None
        except (aiohttp.ClientError, TimeoutError) as err:
            raise UpdateFailed(
                f"GitHub did not answer ({type(err).__name__})"
            ) from None
        release = _parse(body)
        # Only an answer that parsed earns its ETag: a 304 later must mean "this one".
        self.etag = etag
        return release

    def diagnostics(self) -> dict[str, Any]:
        """What a diagnostics download shows. Never the release notes."""
        release = self.data
        return {
            "version": release.version if release else None,
            "published_at": release.published_at if release else None,
            "etag": self.etag,
            # Our own outage (``last_error``) or anything else HA's coordinator caught.
            "last_check_ok": self.last_error is None and self.last_update_success,
            "last_error": self.last_error,
        }


def _parse(body: Any) -> Release:
    """A 200 answer as a ``Release``, or ``UpdateFailed`` naming what is missing."""
    if not isinstance(body, dict) or not isinstance(body.get("tag_name"), str):
        raise UpdateFailed("the release answer could not be read")
    tag = body["tag_name"]
    version = tag[1:] if tag.startswith("v") else tag
    assets = body.get("assets")
    urls: dict[str, str] = {}
    if isinstance(assets, list):
        for asset in assets:
            if isinstance(asset, dict) and isinstance(asset.get("name"), str):
                url = asset.get("browser_download_url")
                if isinstance(url, str):
                    urls[asset["name"]] = url
    image_name = f"zigbee-anthema-{version}.bin"
    for name in (image_name, "SHA256SUMS"):
        if name not in urls:
            raise UpdateFailed(f"release v{version} has no {name} asset")
    return Release(
        version=version,
        url=str(body.get("html_url") or ""),
        notes=body.get("body") or "",
        image_url=urls[image_name],
        sums_url=urls["SHA256SUMS"],
        published_at=str(body.get("published_at") or ""),
    )


def async_get_releases(hass: HomeAssistant) -> ZigbeeAnthemaReleases:
    """The shared coordinator, created on the first call and stored at
    ``hass.data[RELEASES_KEY]``."""
    releases = hass.data.get(RELEASES_KEY)
    if releases is None:
        releases = hass.data[RELEASES_KEY] = ZigbeeAnthemaReleases(hass)
        # A background task, not the entry's: it must outlive the first board entry, and no
        # board entry waits on GitHub to load.
        hass.async_create_background_task(
            releases.async_refresh(), "Zigbee Anthema releases first fetch"
        )
    return releases
