"""The shape of the one "Zigbee Anthema boards" entry, and the helpers that read and write it.

Every board lives in one config entry of the domain:

* ``data`` is ``{"kind": "light_board", "layout": 2, "boards": {<board_id>: <row>}}``, a row being
  ``{"host", "port", "token", "mac", "name"}``. There is no top-level ``host`` or ``token``.
* ``options`` is ``{"boards": {<board_id>: {"mirror_lights": [...], "mode": ...}}}``. A missing
  board or key means the default.

``async_update_entry`` replaces ``data`` and ``options`` whole, so a write that copied only the
top level would drop the other boards. **Only the helpers here build a new ``data`` or
``options``**, and every one of them returns a deep copy: nothing the caller holds is changed,
and nothing returned shares a nested dict with the entry.

Pure: no I/O, and no Home Assistant import but the two types, for reading.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from ..const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

BOARDS_TITLE = "Zigbee Anthema boards"
# Not ``lightboard-…`` (an ignored board keeps that one) and never an e-mail (an account's).
BOARDS_UNIQUE_ID = "zigbee-anthema-boards"

# Config-entry data. ``kind`` has the same name and place as the audio node's, so the entry
# kinds are told apart the same way when the branches meet.
DATA_KIND = "kind"
KIND_LIGHT_BOARD = "light_board"
DATA_LAYOUT = "layout"
LAYOUT = 2
DATA_BOARDS = "boards"
# Set by the merge on a board entry it is about to remove: such an entry is neither shared
# nor legacy, and its removal releases nothing.
DATA_MERGED_INTO = "merged_into"

# A board's row. The same strings as the flat keys of a board entry before 0.14.0.
ROW_HOST = "host"
ROW_PORT = "port"
ROW_TOKEN = "token"
ROW_MAC = "mac"
ROW_NAME = "name"

# Config-entry options, per board under ``OPT_BOARDS``.
OPT_BOARDS = "boards"
# The light entity ids the board mirrors (default none).
OPT_MIRROR_LIGHTS = "mirror_lights"
# Which of Switch or Button the board's ``shortcut`` role is. Written only by the Mode select
# (and ``Shortcut.async_set_mode``); absent means Button.
OPT_MODE = "mode"
MODE_BUTTON = "button"
MODE_SWITCH = "switch"

_SOURCE_IGNORE = "ignore"

# A board's device identifier is ``(DOMAIN, "board_<id>")``. Unique ids of its entities
# (``board_<id>_<key>``) are not this and are built where the entities are.
_DEVICE_PREFIX = "board_"


def device_identifier(board_id: str) -> tuple[str, str]:
    """The device identifier of a board. ``board_id_of_identifiers`` is its inverse."""
    return (DOMAIN, f"{_DEVICE_PREFIX}{board_id}")


def board_id_of_identifiers(identifiers: Iterable[tuple[str, str]]) -> str | None:
    """The board id in a device's identifiers, or ``None`` when none of them is a board's.
    Any device's identifiers may come here (the merge reads every device), and another
    integration's can have more than two parts: read by index, never unpacked."""
    for item in identifiers:
        if len(item) < 2 or item[0] != DOMAIN or not isinstance(item[1], str):
            continue
        if item[1].startswith(_DEVICE_PREFIX):
            return item[1][len(_DEVICE_PREFIX):]
    return None


def _is_board_kind(entry: ConfigEntry) -> bool:
    return entry.data.get(DATA_KIND) == KIND_LIGHT_BOARD


def is_shared(entry: ConfigEntry) -> bool:
    """The one entry that holds every board."""
    return _is_board_kind(entry) and DATA_BOARDS in entry.data


def is_legacy(entry: ConfigEntry) -> bool:
    """A board's own entry from before 0.14.0, not yet merged into the shared one."""
    return (
        _is_board_kind(entry)
        and DATA_BOARDS not in entry.data
        and DATA_MERGED_INTO not in entry.data
        and entry.source != _SOURCE_IGNORE
    )


def shared_entry(hass: HomeAssistant) -> ConfigEntry | None:
    """The shared entry of the domain, if there is one. Ignored entries never count. There
    should be one at most; with several, the first is used and a warning says so."""
    found = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.source != _SOURCE_IGNORE and is_shared(entry)
    ]
    if not found:
        return None
    if len(found) > 1:
        _LOGGER.warning(
            "%d entries hold Zigbee boards; using the first. Delete the others",
            len(found),
        )
    return found[0]


def _boards(mapping: Mapping[str, Any], key: str) -> dict[str, Any]:
    boards = mapping.get(key)
    return boards if isinstance(boards, dict) else {}


def board_rows(entry: ConfigEntry) -> dict[str, dict[str, Any]]:
    """Every board's row, by board id. A copy: changing it changes nothing stored."""
    return {
        str(board_id): copy.deepcopy(row)
        for board_id, row in _boards(entry.data, DATA_BOARDS).items()
        if isinstance(row, dict)
    }


def board_row(entry: ConfigEntry, board_id: str) -> dict[str, Any] | None:
    """One board's row, a copy, or ``None`` when the entry has no such board."""
    row = _boards(entry.data, DATA_BOARDS).get(board_id)
    return copy.deepcopy(row) if isinstance(row, dict) else None


def board_options(entry: ConfigEntry, board_id: str) -> dict[str, Any]:
    """One board's options, a copy; ``{}`` when it has none."""
    options = _boards(entry.options, OPT_BOARDS).get(board_id)
    return copy.deepcopy(options) if isinstance(options, dict) else {}


def board_option(entry: ConfigEntry, board_id: str, key: str) -> Any:
    """One option of one board, or ``None``; **not** a copy. For a scalar read on a hot path
    (``entry.board_mode``, read on every state the entities write): never change what it
    returns, and use ``board_options`` for anything else."""
    options = _boards(entry.options, OPT_BOARDS).get(board_id)
    return options.get(key) if isinstance(options, dict) else None


def with_board(data: Mapping[str, Any], board_id: str, row: Mapping[str, Any]) -> dict[str, Any]:
    """A new ``data`` with this board's row set (added, or replaced whole)."""
    new = copy.deepcopy(dict(data))
    boards = _boards(new, DATA_BOARDS)
    boards[board_id] = copy.deepcopy(dict(row))
    new[DATA_BOARDS] = boards
    return new


def without_board(data: Mapping[str, Any], board_id: str) -> dict[str, Any]:
    """A new ``data`` without this board's row."""
    new = copy.deepcopy(dict(data))
    boards = _boards(new, DATA_BOARDS)
    boards.pop(board_id, None)
    new[DATA_BOARDS] = boards
    return new


def with_board_option(
    options: Mapping[str, Any], board_id: str, key: str, value: Any
) -> dict[str, Any]:
    """A new ``options`` with this one key of this board set. The board's other keys and the
    other boards are kept."""
    new = copy.deepcopy(dict(options))
    boards = _boards(new, OPT_BOARDS)
    board = boards.get(board_id)
    board = board if isinstance(board, dict) else {}
    board[key] = copy.deepcopy(value)
    boards[board_id] = board
    new[OPT_BOARDS] = boards
    return new


def without_board_options(options: Mapping[str, Any], board_id: str) -> dict[str, Any]:
    """A new ``options`` without this board's options."""
    new = copy.deepcopy(dict(options))
    boards = _boards(new, OPT_BOARDS)
    boards.pop(board_id, None)
    new[OPT_BOARDS] = boards
    return new


def options_shape(options: Mapping[str, Any], board_id: str) -> tuple[bool, bool]:
    """Whether ``options`` held a ``boards`` dict, and this board's dict in it. Taken before a
    write that may create either, so ``with_board_option_restored`` can undo that."""
    boards = options.get(OPT_BOARDS)
    has_boards = isinstance(boards, dict)
    return has_boards, has_boards and isinstance(boards.get(board_id), dict)


def with_board_option_restored(
    options: Mapping[str, Any],
    board_id: str,
    key: str,
    before: Any,
    shape: tuple[bool, bool],
) -> dict[str, Any]:
    """A new ``options`` with this one key of this board put back to ``before`` (``None``: the
    key was absent), the other boards and the board's other keys as they are now. A ``boards``
    dict or a board dict that the write created, and that is empty again, is dropped, so the
    options are exactly what they were. ``shape`` is ``options_shape`` from before the write."""
    had_boards, had_board = shape
    new = with_board_option(options, board_id, key, before)
    boards = new[OPT_BOARDS]
    if before is None:
        boards[board_id].pop(key, None)
    if not boards[board_id] and not had_board:
        del boards[board_id]
    if not boards and not had_boards:
        del new[OPT_BOARDS]
    return new
