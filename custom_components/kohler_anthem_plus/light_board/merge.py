"""The one-time merge of the per-board config entries into "Zigbee Anthema boards".

Up to v0.13.0 every Zigbee board had a config entry of its own, with a flat ``data``
(``host``, ``port``, ``token``, ``board_id``, ``mac``, ``name``). From v0.14.0 one entry holds
every board as a row (``store.py``). This module turns the first shape into the second, at
the first start after the update, keeping every board's device id, entity ids, history,
options and claim, and releasing nothing. It is the only code that reads the flat shape to
build rows; ``entry.async_remove_entry`` also reads it, to release the board of a legacy entry
deleted before it was merged.

It runs from the integration's ``async_setup`` (the root ``__init__``), which Core awaits
before any entry of the domain sets up: every entry is still ``not_loaded`` there, so
nothing races the move. ``async_setup_entry`` and ``async_migrate_entry`` would both race
the other board's queued setup.

Per board entry X retired into the survivor Y, the order is fixed:

1. X's row and options are copied into Y;
2. **X's entities move first**: on Core 2024.11 a device moved before its entities brings
   them back with new entity ids and no restored state;
3. then X's device (``new_config_entry_id`` where Core has it, else add then remove);
4. X's data is rewritten to ``{"kind": "light_board", "merged_into": Y}``: with no ``host``
   or ``token`` left, the removal below releases nothing;
5. X is removed. Core's clean-up then finds no registry row still owned by X.

A step that fails before 4 is undone for that board: the entities and devices already moved
go back to X, entities first, and its row leaves Y again, so X is left as it was, token and
all, for the next start. Registries save up to 180 s late while Core starts, so a power cut
can leave a board's device pointing at a removed or retired entry: the reconcile at every
start moves such a device back onto Y, entities first. A second start therefore changes
nothing.
"""

from __future__ import annotations

import contextlib
import inspect
import logging

from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from ..const import DOMAIN
from . import store
from .api import DEFAULT_PORT

_LOGGER = logging.getLogger(__name__)

# The flat v0.13.0 data keys, read here to build rows (and by entry.async_remove_entry).
_FLAT_HOST = "host"
_FLAT_PORT = "port"
_FLAT_TOKEN = "token"
_FLAT_BOARD_ID = "board_id"
_FLAT_MAC = "mac"
_FLAT_NAME = "name"

# What a retired entry's data holds instead of its board before it is removed (step 4).
MERGED_INTO = store.DATA_MERGED_INTO


async def async_merge_board_entries(hass: HomeAssistant) -> None:
    """Merge every legacy board entry into the one boards entry. Never raises: a failure
    leaves the old entries as they are, and the next start tries again."""
    try:
        await _async_merge(hass)
    except Exception:  # noqa: BLE001 - a failed merge must never fail the integration
        _LOGGER.exception(
            "Merging the Zigbee board entries did not complete; the next start tries again"
        )


def _candidates(hass: HomeAssistant) -> list[ConfigEntry]:
    """Board entries only: never an account, never an Ignored board."""
    return [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.data.get(store.DATA_KIND) == store.KIND_LIGHT_BOARD
        and entry.source != SOURCE_IGNORE
    ]


async def _async_merge(hass: HomeAssistant) -> None:
    candidates = _candidates(hass)
    if not candidates:
        return
    shared = [entry for entry in candidates if store.is_shared(entry)]
    legacy = [entry for entry in candidates if store.is_legacy(entry)]
    retired = [entry for entry in candidates if MERGED_INTO in entry.data]

    if shared:
        survivor = shared[0]
    else:
        # The oldest legacy entry that can make a row: the first in Core's own order. It
        # keeps its entry_id, so its own device and entities need no move. One that cannot
        # is left as it is, as a later one is below, and the next one is tried.
        survivor = None
        while legacy:
            candidate = legacy.pop(0)
            if _reshape_survivor(hass, candidate):
                survivor = candidate
                break
        if survivor is None:
            # No legacy entry, or none that can make a row; only retired entries are left
            # otherwise, and nothing holds a row to move them into.
            return

    # Repair what a power cut during an earlier merge left behind, before anything else.
    _reconcile(hass, survivor, retired)
    for entry in retired:
        # Step 5 of an earlier start never ran. The entry holds no token any more and the
        # reconcile has moved its rows; one it could not move would go with the entry, so
        # such an entry is kept.
        if _still_owns(hass, entry.entry_id):
            _LOGGER.warning(
                "The old entry %s of a merged Zigbee board still has a device; it is kept",
                entry.title,
            )
            continue
        await hass.config_entries.async_remove(entry.entry_id)

    for entry in legacy:
        await _async_merge_one(hass, survivor, entry)


def _flat_row(entry: ConfigEntry) -> tuple[str, dict, dict] | None:
    """A legacy entry's board id, row and options, or None if it cannot make a row."""
    data = entry.data
    board_id = data.get(_FLAT_BOARD_ID)
    if not board_id or not data.get(_FLAT_HOST):
        return None
    row = {
        store.ROW_HOST: data[_FLAT_HOST],
        store.ROW_PORT: data.get(_FLAT_PORT, DEFAULT_PORT),
        store.ROW_TOKEN: data.get(_FLAT_TOKEN),
        store.ROW_MAC: data.get(_FLAT_MAC),
        store.ROW_NAME: data.get(_FLAT_NAME) or entry.title or board_id,
    }
    options = {
        key: entry.options[key]
        for key in (store.OPT_MIRROR_LIGHTS, store.OPT_MODE)
        if key in entry.options
    }
    return board_id, row, options


def _with_row(data: dict, options: dict, board_id: str, row: dict, board_options: dict):
    """The survivor's new data and options with this board's row and options set."""
    new_data = store.with_board(data, board_id, row)
    new_options = store.without_board_options(options, board_id)
    for key, value in board_options.items():
        new_options = store.with_board_option(new_options, board_id, key, value)
    return new_data, new_options


def _reshape_survivor(hass: HomeAssistant, survivor: ConfigEntry) -> bool:
    """Turn the oldest legacy entry into the boards entry, in place, in one update."""
    flat = _flat_row(survivor)
    if flat is None:
        _LOGGER.warning(
            "Zigbee board entry %s has no board id or address; it was not merged",
            survivor.title,
        )
        return False
    board_id, row, board_options = flat
    empty = {
        store.DATA_KIND: store.KIND_LIGHT_BOARD,
        store.DATA_LAYOUT: store.LAYOUT,
        store.DATA_BOARDS: {},
    }
    data, options = _with_row(empty, {}, board_id, row, board_options)
    hass.config_entries.async_update_entry(
        survivor,
        title=store.BOARDS_TITLE,
        unique_id=store.BOARDS_UNIQUE_ID,
        data=data,
        options=options,
    )
    _LOGGER.info("The entry of Zigbee board %s became %s", row[store.ROW_NAME], store.BOARDS_TITLE)
    return True


def _one_owner(registry: dr.DeviceRegistry) -> bool:
    """Whether a device belongs to one entry only (Core 2026.8 on), so a move is one call."""
    return "new_config_entry_id" in inspect.signature(registry.async_update_device).parameters


def _move_device(
    registry: dr.DeviceRegistry, device: dr.DeviceEntry, old_entry_id: str, new_entry_id: str
) -> None:
    """Move one device between entries, by whichever call this Core has."""
    if _one_owner(registry):
        registry.async_update_device(device.id, new_config_entry_id=new_entry_id)
    else:
        # Core 2024.11 to 2026.7: a device may hold several entries; add, then remove.
        registry.async_update_device(device.id, add_config_entry_id=new_entry_id)
        registry.async_update_device(device.id, remove_config_entry_id=old_entry_id)


async def _async_merge_one(hass: HomeAssistant, survivor: ConfigEntry, retired: ConfigEntry) -> None:
    flat = _flat_row(retired)
    if flat is None:
        _LOGGER.warning(
            "Zigbee board entry %s has no board id or address; it was not merged",
            retired.title,
        )
        return
    board_id, row, board_options = flat
    name = row[store.ROW_NAME]
    config_entries = hass.config_entries
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    # What steps 2 and 3 moved, so a failure before step 4 can move it back.
    moved_entities: list[str] = []
    moved_devices: list[str] = []

    # 1. The row and options into the survivor.
    data, options = _with_row(survivor.data, survivor.options, board_id, row, board_options)
    config_entries.async_update_entry(survivor, data=data, options=options)

    try:
        # 2. Entities first, then 3. the devices.
        for entity in er.async_entries_for_config_entry(entities, retired.entry_id):
            entities.async_update_entity(entity.entity_id, config_entry_id=survivor.entry_id)  # MERGE:entities
            moved_entities.append(entity.entity_id)
        for device in dr.async_entries_for_config_entry(devices, retired.entry_id):
            # Noted before the call: on Core 2024.11 the add can succeed and the remove fail.
            moved_devices.append(device.id)
            _move_device(devices, device, retired.entry_id, survivor.entry_id)
        # 4. No host or token left, so the removal below releases nothing.
        retired_data = {store.DATA_KIND: store.KIND_LIGHT_BOARD, MERGED_INTO: survivor.entry_id}
        config_entries.async_update_entry(retired, data=retired_data)  # MERGE:no-release
        # 5.
        await config_entries.async_remove(retired.entry_id)
    except Exception:  # noqa: BLE001 - one board's failure must not stop the others
        if retired.data.get(_FLAT_TOKEN) or retired.data.get(_FLAT_HOST):
            # Step 4 did not happen: the old entry still holds the board's token, so the
            # row leaves the survivor again. A row in the survivor whose device still
            # belongs to the old entry would make a second device for the board. What
            # moved goes back first, so X is left as it was.
            _move_back(entities, devices, survivor, retired, name, moved_entities, moved_devices)
            config_entries.async_update_entry(
                survivor,
                data=store.without_board(survivor.data, board_id),
                options=store.without_board_options(survivor.options, board_id),
            )
            _LOGGER.warning(
                "Could not move Zigbee board %s into %s; its old entry is kept and the "
                "next start tries again",
                name,
                store.BOARDS_TITLE,
                exc_info=True,
            )
        else:
            # Step 4 happened: the row in the survivor is the only copy of the token, so it
            # stays. The retired entry is removed at the next start.
            _LOGGER.warning(
                "Moved Zigbee board %s into %s, but its old entry could not be removed; "
                "the next start removes it",
                name,
                store.BOARDS_TITLE,
                exc_info=True,
            )
        return
    _LOGGER.info("Moved Zigbee board %s into %s", name, store.BOARDS_TITLE)


def _move_back(
    entities: er.EntityRegistry,
    devices: dr.DeviceRegistry,
    survivor: ConfigEntry,
    retired: ConfigEntry,
    name: str,
    moved_entities: list[str],
    moved_devices: list[str],
) -> None:
    """Undo steps 2 and 3 of a board whose merge failed: its entities back to its old entry,
    then its devices. Entities first for the same reason as the move: an entity left on the
    survivor when its device leaves it is removed by Core (from Core 2024.11 on a device
    update; from 2026.8 when the device changes entry), and with it its id."""
    stuck = []
    for entity_id in moved_entities:
        try:
            entities.async_update_entity(entity_id, config_entry_id=retired.entry_id)
        except Exception:  # noqa: BLE001 - move back what can be moved back
            stuck.append(entity_id)
    if stuck:
        # The devices stay with the survivor rather than take those entities' ids with them;
        # where a device can hold two entries (before Core 2026.8) it holds the old one too,
        # so a device update removes neither half. The next start moves the rest across.
        if not _one_owner(devices):
            for device_id in moved_devices:
                with contextlib.suppress(Exception):
                    devices.async_update_device(device_id, add_config_entry_id=retired.entry_id)
        _LOGGER.warning(
            "Could not move %s of Zigbee board %s back to its old entry; its device stays "
            "in %s until the next start",
            ", ".join(stuck),
            name,
            store.BOARDS_TITLE,
        )
        return
    for device_id in moved_devices:
        device = devices.async_get(device_id)
        if device is None:
            continue
        owners = _owners(device)
        try:
            if retired.entry_id not in owners:
                _move_device(devices, device, survivor.entry_id, retired.entry_id)
            elif survivor.entry_id in owners:
                # Core 2024.11: the add of the move went through and the remove did not.
                devices.async_update_device(device_id, remove_config_entry_id=survivor.entry_id)
        except Exception:  # noqa: BLE001 - the next start moves it across
            _LOGGER.warning(
                "Could not move the device of Zigbee board %s back to its old entry",
                name,
                exc_info=True,
            )


def _all_devices(registry: dr.DeviceRegistry) -> list[dr.DeviceEntry]:
    """Every device. Iterating ``devices`` gives the entries on newer Cores, where its
    mapping methods are deprecated, and the ids on Core 2024.11, where it is a dict."""
    return [
        registry.devices[item] if isinstance(item, str) else item
        for item in list(registry.devices)
    ]


def _owners(device: dr.DeviceEntry) -> set[str]:
    """The entries a device belongs to: one from Core 2026.8, possibly several before."""
    single = getattr(device, "config_entry_id", None)
    if single is not None:
        return {single}
    return set(device.config_entries)


def _reconcile(hass: HomeAssistant, survivor: ConfigEntry, retired: list[ConfigEntry]) -> None:
    """Move onto the survivor every device of a board in its rows whose config entry is
    gone or retired, entities first: the entities of those entries, never another entry's.
    Idempotent."""
    rows = store.board_rows(survivor)
    if not rows:
        return
    retired_ids = {entry.entry_id for entry in retired}

    def stale(entry_id: str) -> bool:
        return entry_id in retired_ids or hass.config_entries.async_get_entry(entry_id) is None

    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    for device in _all_devices(devices):
        board_id = store.board_id_of_identifiers(device.identifiers)
        if board_id not in rows:
            continue
        owners = _owners(device)
        if not owners or survivor.entry_id in owners or not all(map(stale, owners)):
            continue
        for entity in er.async_entries_for_device(
            entities, device.id, include_disabled_entities=True
        ):
            # Only the entities of the gone or retired entries: another integration's helper
            # on the board device (Switch as X, say) belongs to its own entry.
            if (
                entity.config_entry_id is not None
                and entity.config_entry_id != survivor.entry_id
                and stale(entity.config_entry_id)
            ):
                entities.async_update_entity(entity.entity_id, config_entry_id=survivor.entry_id)
        first, *rest = sorted(owners)
        _move_device(devices, device, first, survivor.entry_id)
        for owner in rest:
            devices.async_update_device(device.id, remove_config_entry_id=owner)
        _LOGGER.info(
            "Moved the device of Zigbee board %s back into %s",
            rows[board_id].get(store.ROW_NAME) or board_id,
            store.BOARDS_TITLE,
        )


def _still_owns(hass: HomeAssistant, entry_id: str) -> bool:
    """Whether any device or entity still belongs to this entry."""
    return bool(
        dr.async_entries_for_config_entry(dr.async_get(hass), entry_id)
        or er.async_entries_for_config_entry(er.async_get(hass), entry_id)
    )
