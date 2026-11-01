"""Water usage from Kohler's usage history — the arithmetic, with no Home Assistant in it.

Kohler keeps one usage total per device per **UTC day**: litres (`volume`) and seconds of
water (`onDuration`). Nothing finer exists — `Interval=Hour` is refused, and a time zone or a
date offset is ignored (`docs/gcs/api.md`, measured 2026-10-30). The controller's history is
`hub-usage`, the valve's is `gcs-usage`; the two replies differ only in the name of the list.

So "how much water did that shower use" is answered by reading the day totals after it and
taking the rise since the totals read before it. `fold` does that against the per-shower
switch's saved totals, so the same totals read twice add nothing the second time.

The daily switch keeps no totals: it writes each closed UTC day whole, at noon UTC of that
day (`day_noon`), and finds the days still to write from its own statistic's newest row
(`missing_days`).

`water_usage.py` drives this from Home Assistant; everything here is plain data in and out.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

#: The reply's list, by device kind. Everything else in the two replies has the same shape.
USAGE_LIST_KEYS = {
    "hub": "anthemHubUsageDataDetailsList",
    "valve": "gcsUsageDataDetailsList",
}

#: US gallons per litre — the factor the Konnect app converts with for a "Standard" account.
GALLONS_PER_LITRE = 0.264172

#: Saved day totals older than the newest this many are dropped: a per-shower read only ever
#: folds yesterday and today, so a week is history nothing will compare against again.
KEEP_DAYS = 7

#: The most closed days one daily read writes (`missing_days`). An empty statistic gets this
#: many at once; older missing days are left for an import (owner, 2026-10-31).
FILL_DAYS = 14


def usage_window(today: date) -> tuple[str, str]:
    """`FromDate`, `ToDate` for a per-shower read: yesterday and today, UTC.

    Yesterday, because a shower that crossed UTC midnight is filed under the day it ended and
    the closing read at 00:05 UTC is for the day that just closed. A daily read moves
    `FromDate` back to the oldest day it is missing. Not tomorrow: `gcs-usage` refuses a
    `ToDate` after today's UTC date with a 400 (`hub-usage` accepts it).
    """
    return (today - timedelta(days=1)).isoformat(), today.isoformat()


def parse_usage(payload: Any, kind: str) -> dict[str, tuple[float, float]] | None:
    """`{"2026-10-30": (litres, seconds), …}` from a usage reply.

    None when the reply has no list at all — a reply that cannot be read, which must not be
    taken for "no water". An empty list is a real answer, `{}`: no water on either day. A row
    whose numbers or date are missing or malformed is skipped; a row with only a volume counts
    its time as 0.
    """
    rows = payload.get(USAGE_LIST_KEYS[kind]) if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return None
    totals: dict[str, tuple[float, float]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        day, volume, seconds = row.get("intervalKey"), row.get("volume"), row.get("onDuration")
        if not isinstance(day, str) or not _number(volume) or volume < 0:
            continue
        # Only a real date: `fold` compares days as ISO strings and `day_end_hour` parses
        # them, so one malformed key would fail every later daily read at the same row.
        try:
            day = date.fromisoformat(day[:10]).isoformat()
        except ValueError:
            continue
        totals[day] = (float(volume), float(seconds) if _number(seconds) and seconds >= 0 else 0.0)
    return totals


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def fold(saved: dict[str, float], totals: dict[str, float]) -> tuple[dict[str, float], dict[str, float]]:
    """The rise per day since `saved`, and the totals to save next.

    A day already saved counts its rise. A day newer than every saved day counts in full: it
    began after the last read. A day older than that and never seen counts nothing — that is
    history from before the totals were taken, not a shower that was missed. Saved totals
    never go down, so a correction downwards by Kohler cannot be counted twice on the way back
    up. Only days that rose appear in the first result.
    """
    latest = max(saved) if saved else None
    added: dict[str, float] = {}
    new = dict(saved)
    for day, amount in totals.items():
        if day in saved:
            base = saved[day]
        elif latest is None or day > latest:
            base = 0.0
        else:
            new[day] = amount
            continue
        if amount > base:
            added[day] = amount - base
        new[day] = max(base, amount)
    for day in sorted(new)[:-KEEP_DAYS]:
        del new[day]
    return added, new


def hour_start(moment: datetime) -> datetime:
    """The top of the UTC hour `moment` falls in. Statistics rows start on the hour."""
    return moment.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)


def day_end_hour(day: str) -> datetime:
    """23:00 UTC on `day`, the last hour of Kohler's day: where the per-shower switch's closing
    read puts what it adds for a closed day."""
    return datetime.combine(date.fromisoformat(day), time(23), tzinfo=timezone.utc)


def day_noon(day: str) -> datetime:
    """12:00 UTC on `day`: where the daily switch writes a closed day (owner, 2026-10-31).

    Noon, so the row falls on the same date as the Kohler app's day for anyone from UTC−11
    to UTC+11; at 23:00 UTC everyone east of London would see each day one date late.
    """
    return datetime.combine(date.fromisoformat(day), time(12), tzinfo=timezone.utc)


def missing_days(newest: date | None, yesterday: date, limit: int = FILL_DAYS) -> tuple[list[str], list[str]]:
    """The closed days a daily statistic still needs, oldest first, and the older ones left out.

    `newest` is the UTC date of the statistic's newest row, None when it has no rows. Missing
    is every day after `newest` up to `yesterday`; for an empty statistic, the last `limit`
    closed days. With more than `limit` missing, the newest `limit` are written and the rest
    are returned as left out. A row dated today or later means nothing is missing. A hole
    between older rows is not looked for: filling one means raising every later row's sum,
    which is the import's job.
    """
    first = yesterday - timedelta(days=limit - 1) if newest is None else newest + timedelta(days=1)
    days = [(first + timedelta(days=n)).isoformat() for n in range(max(0, (yesterday - first).days + 1))]
    return days[-limit:], days[:-limit]


def next_row(last: dict[str, Any] | None, hour: datetime, amount: float) -> dict[str, Any]:
    """The statistics row that adds `amount` at `hour`, given the newest row there is.

    The same hour again (two showers in one hour) rewrites that hour with both: an import for
    an hour that has a row overwrites it. A row newer than `hour` cannot be written behind, so
    the amount goes into that row instead.
    """
    if last is None:
        return {"start": hour, "state": amount, "sum": amount}
    if last["start"] >= hour:
        return {"start": last["start"], "state": last["state"] + amount, "sum": last["sum"] + amount}
    return {"start": hour, "state": amount, "sum": last["sum"] + amount}


def statistic_slug(device_id: str) -> str:
    """A device id as a statistic id may carry it: lowercase `[a-z0-9_]`.

    `gcs-sious0103D` → `gcs_sious0103d`. Two device ids that differ only in case or
    punctuation would collide; Kohler's do not.
    """
    return re.sub(r"[^a-z0-9_]", "_", device_id.lower())
