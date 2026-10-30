"""Zigbee Anthema boards: found on the network, claimed, and followed.

A board is an M5Stack NanoC6 that joins the Anthem Plus hub's Zigbee network as a fake
bulb. All boards sit in one config entry of this domain, "Zigbee Anthema boards", one row
per board, and each board is its own device. A board is found by zeroconf
(``_zigbee-anthema._tcp``), locked to this Home Assistant with a one-time claim, and kept
live over its event stream. HA connects to the board, never the other way round.

**Nothing in this package imports the valve code**, and nothing here talks to Kohler's
cloud or the hub. ``api``, ``state`` and ``stream`` have no Home Assistant imports and
are tested offline against a fake board.
"""
