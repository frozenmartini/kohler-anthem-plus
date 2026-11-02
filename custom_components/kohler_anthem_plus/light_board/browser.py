"""Which browser is opening the "Add Zigbee Anthema board" pages, and can it install the firmware.

The install page flashes a board over USB with the browser's Web Serial, which a desktop
Chrome, Edge or Opera has, and desktop Firefox from 151 (May 2026). The text names Chrome and
Firefox only (owner, 2026-11-02: Edge "Nobody uses it"); an Edge or Opera user still gets the
"can" line, because it is true. The first page of the button's flow (``add_board``) shows
one line saying whether the browser that opened it can do that, worked out from the
``User-Agent`` of the request. It advises and never blocks: Start always works.

This module imports nothing from Home Assistant, so it can be tested without it. The
answer can be wrong (Brave, an unusual browser, a proxy that rewrites the header), which is
why it is a line of advice and not a gate.
"""

from __future__ import annotations

# The two lines, English only, plain markdown (Home Assistant's strings allow no HTML).
# ``{what}`` is the second item of ``classify``'s answer.
LINE_CAN = "✓ **This browser can install the firmware** ({what})."
LINE_CANT = (
    "⚠ **This device can't install the firmware** ({what}). "
    "Please use a computer/laptop with Chrome or Firefox v.151+."
)

# The first desktop Firefox with Web Serial (Firefox 151, 2026-05-19). Not yet tried on a
# NanoC6 (owner, 2026-11-02: name it with its minimum version).
FIREFOX_WEB_SERIAL = 151


def _desktop_system(ua: str) -> str | None:
    """The desktop system a User-Agent names, as it reads in the line, else ``None``."""
    if "Windows" in ua:
        return "Windows"
    if "CrOS" in ua:
        return "a Chromebook"
    if "Macintosh" in ua:
        return "a Mac"
    if "Linux" in ua or "X11" in ua:
        return "Linux"
    return None


def _firefox_version(ua: str) -> int | None:
    """The major version after ``Firefox/``, else ``None``."""
    digits = ua.split("Firefox/", 1)[1].split(".", 1)[0]
    return int(digits) if digits.isdigit() else None


def classify(user_agent: str | None) -> tuple[bool, str] | None:
    """``(can install, what the browser is)``, or ``None`` when there is nothing to say.

    The first rule that matches wins.
    """
    ua = user_agent or ""
    if not ua:
        return None
    system = _desktop_system(ua)
    if "Home Assistant/" in ua:  # UA:app
        for token, name in (
            ("iPhone", "iPhone"),
            ("iPad", "iPad"),
            ("Android", "Android"),
            ("Macintosh", "a Mac"),
        ):
            if token in ua:
                return False, f"Home Assistant app on {name}"
        return False, "Home Assistant app"
    if "iPhone" in ua:
        return False, "iPhone"
    if "iPad" in ua:
        return False, "iPad"
    if "Android" in ua:
        return False, "Android"
    if "Firefox/" in ua:
        version = _firefox_version(ua)
        if system and version is not None and version >= FIREFOX_WEB_SERIAL:
            return True, f"Firefox on {system}"
        return False, f"Firefox {version}" if version is not None else "Firefox"
    if "Edg/" in ua and system:
        return True, f"Edge on {system}"
    if "OPR/" in ua and system:
        return True, f"Opera on {system}"
    if "Chrome/" in ua and system and "Mobile" not in ua:
        return True, f"Chrome on {system}"
    if "Safari/" in ua and "Chrome/" not in ua:
        return False, "Safari"
    return None


def browser_line(user_agent: str | None) -> str:
    """The text for the page's ``browser`` placeholder: ``""``, or a blank line and the line."""
    answer = classify(user_agent)
    if answer is None:
        return ""
    can, what = answer
    return "\n\n" + (LINE_CAN if can else LINE_CANT).format(what=what)
