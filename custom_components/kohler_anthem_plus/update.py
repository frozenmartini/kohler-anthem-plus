"""Update entities: only Zigbee boards have them. See ``light_board.update``."""

from __future__ import annotations

from .light_board.update import async_setup_entry

__all__ = ["async_setup_entry"]
