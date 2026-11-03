"""Buttons: only Zigbee boards have them. See ``light_board.button``."""

from __future__ import annotations

from .light_board.button import async_setup_entry

__all__ = ["async_setup_entry"]
