"""Water usage from Kohler's usage history — the arithmetic, with no Home Assistant in it.

Kohler keeps one usage total per device per **UTC day**: litres (`volume`) and seconds of
water (`onDuration`). Nothing finer exists — `Interval=Hour` is refused, and a time zone or a
date offset is ignored (`docs/gcs/api.md`, measured 2026-10-30). The same history can be asked
for per month (`Interval=Month`, keys `YYYY-MM`). The controller's history is `hub-usage`, the
valve's is `gcs-usage`; the two replies differ only in the name of the list.

One "Water usage" switch per device writes each closed UTC day whole, at noon UTC of that day
(`day_noon`), into a running sum (`next_row`, `rows_for`). The days still to write are every
day after the statistic's own newest row (`days_between`), with no cap. An empty statistic is
an import: one month read finds the first month with water (`parse_months`,
`first_month_with_water`), and the days from there are read in chunks (`chunks`), oldest
first; zero days before the first day with water are not written.

Each read also re-checks the statistic's last written days (`recheck_start`, the 7 days up to its
newest row): a day whose amount differs from Kohler's reply (`first_difference`) is written
again with Kohler's number, and so is every row after it, each sum moved by the change
(`rows_from`), so the later days keep their own amounts.

`water_usage.py` drives this from Home Assistant; everything here is plain data in and out.
"""

from __future__ import annotations

import math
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


def parse_usage(payload: Any, kind: str) -> dict[str, tuple[float, float]] | None:
    """`{"2026-10-30": (litres, seconds), …}` from a usage reply.

    None when the reply has no list at all — a reply that cannot be read, which must not be
    taken for "no water". An empty list is a real answer, `{}`: no water on either day. A row
    whose numbers or date are missing or malformed is skipped; a row with only a volume counts
    its time as 0 (`_usage_rows`).
    """
    rows = _usage_rows(payload, kind)
    if rows is None:
        return None
    totals: dict[str, tuple[float, float]] = {}
    for key, litres, seconds in rows:
        # Only a real date: days are compared as ISO strings and `day_noon` parses them, so
        # one malformed key would fail every later daily read at the same row.
        try:
            day = date.fromisoformat(key[:10]).isoformat()
        except ValueError:
            continue
        totals[day] = (litres, seconds)
    return totals


def _usage_rows(payload: Any, kind: str) -> list[tuple[str, float, float]] | None:
    """The rows of a Day or Month reply as `(intervalKey, litres, seconds)`: the reply's shape, held once.

    None without the list. A row that is not an object, has no string key, or whose volume is
    not a finite number of 0 or more is skipped; a missing or malformed time counts as 0.
    """
    rows = payload.get(USAGE_LIST_KEYS[kind]) if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return None
    found: list[tuple[str, float, float]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        key, volume, seconds = row.get("intervalKey"), row.get("volume"), row.get("onDuration")
        if not isinstance(key, str) or not _number(volume) or volume < 0:
            continue
        found.append((key, float(volume), float(seconds) if _number(seconds) and seconds >= 0 else 0.0))
    return found


def _number(value: Any) -> bool:
    """A real, finite number: JSON's `NaN` and `Infinity` parse as floats and would poison a sum."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def day_noon(day: str) -> datetime:
    """12:00 UTC on `day`: where the switch writes a closed day (owner, 2026-10-31).

    Noon, so the row falls on the same date as the Kohler app's day for anyone from UTC−11
    to UTC+11; at 23:00 UTC everyone east of London would see each day one date late.
    """
    return datetime.combine(date.fromisoformat(day), time(12), tzinfo=timezone.utc)


_MONTH = re.compile(r"^[0-9]{4}-[0-9]{2}$")


def parse_months(payload: Any, kind: str) -> dict[str, tuple[float, float]] | None:
    """`{"2026-07": (litres, seconds), …}` from an `Interval=Month` reply.

    As `parse_usage`, keyed by month: None without the list, `{}` for an empty one, zeros kept,
    a malformed row skipped. The key is the first seven characters of `intervalKey`, so a
    day-shaped key (`2026-07-16`) counts towards its month; two rows for one month add up. Only
    a month a date can hold is kept (not `0000-05`, not `2026-13`): the import starts on the
    first of it.
    """
    rows = _usage_rows(payload, kind)
    if rows is None:
        return None
    months: dict[str, tuple[float, float]] = {}
    for key, litres, seconds in rows:
        month = key[:7]
        if _MONTH.match(month) is None:
            continue
        try:
            date.fromisoformat(f"{month}-01")
        except ValueError:
            continue
        total, secs = months.get(month, (0.0, 0.0))
        months[month] = (total + litres, secs + seconds)
    return months


def first_month_with_water(months: dict[str, tuple[float, float]]) -> str | None:
    """The earliest `YYYY-MM` whose litres are above 0; None when there is none."""
    return min((month for month, (litres, _s) in months.items() if litres > 0), default=None)


def days_between(first: date, last: date) -> list[str]:
    """Every day from `first` to `last`, both included, oldest first, as ISO dates.

    Empty when `first` is after `last`.
    """
    return [(first + timedelta(days=n)).isoformat() for n in range(max(0, (last - first).days + 1))]


def chunks(first: date, last: date, size: int) -> list[tuple[str, str]]:
    """`(from, to)` ranges covering `first` to `last`, both included, oldest first.

    Each is at most `size` days and the last ends on `last`. Empty when `first` is after
    `last`. One range is one usage request.
    """
    if size < 1:
        raise ValueError(f"a chunk must be at least one day, not {size}")
    ranges: list[tuple[str, str]] = []
    start = first
    while start <= last:
        end = min(start + timedelta(days=size - 1), last)
        ranges.append((start.isoformat(), end.isoformat()))
        start = end + timedelta(days=1)
    return ranges


def next_row(last: dict[str, Any] | None, hour: datetime, amount: float) -> dict[str, Any]:
    """The statistics row that adds `amount` at `hour`, given the newest row there is.

    The same hour again rewrites that hour with both amounts: an import for an hour that has a
    row overwrites it. A row newer than `hour` cannot be written behind, so the amount goes into
    that row instead.
    """
    if last is None:
        return {"start": hour, "state": amount, "sum": amount}
    if last["start"] >= hour:
        return {"start": last["start"], "state": last["state"] + amount, "sum": last["sum"] + amount}
    return {"start": hour, "state": amount, "sum": last["sum"] + amount}


def rows_for(last: dict[str, Any] | None, points: list[tuple[datetime, float]]) -> list[dict[str, Any]]:
    """The statistics rows that add each `(hour, amount)` in turn, after the newest row `last`.

    Each row is built on the one before (`next_row`), so the sums run on consecutively. What
    `UsageStatistic.async_add_rows` writes in one call.
    """
    rows: list[dict[str, Any]] = []
    for hour, amount in points:
        last = next_row(last, hour, amount)
        rows.append(last)
    return rows


def recheck_start(newest: date, days: int) -> date:
    """The first day a read re-checks: `days` days up to and including `newest`, the newest row's day.

    Rows are written every day, 0 included, so these are the statistic's last `days` written
    days; a statistic with fewer rows re-checks what it has.
    """
    if days < 1:
        raise ValueError(f"a re-check must be at least one day, not {days}")
    return newest - timedelta(days=days - 1)


#: How far a written row may sit from Kohler's number and still be the same day: a gallon row is
#: Kohler's integer litres times `GALLONS_PER_LITRE`, so an unchanged day compares equal or
#: within a rounding of the stored float.
RECHECK_TOLERANCE = 1e-6


def first_difference(
    written: list[dict[str, Any]], kohler: dict[datetime, float], tolerance: float = RECHECK_TOLERANCE
) -> int | None:
    """The index in `written` (oldest first) of the first row whose `state` is not Kohler's amount.

    `kohler` maps a row's `start` to Kohler's amount in the statistic's unit. A row with no
    amount there (the reply left its day out) is not compared. None when nothing differs.
    """
    for index, row in enumerate(written):
        amount = kohler.get(row["start"])
        if amount is not None and abs(amount - row["state"]) > tolerance:
            return index
    return None


def rows_from(written: list[dict[str, Any]], kohler: dict[datetime, float]) -> list[dict[str, Any]]:
    """`written` (oldest first, from the first day that differs) as a re-check writes it again.

    Each row's `state` is Kohler's amount for its `start` where `kohler` has one, else its own,
    and its `sum` moves by every change up to and including it. So the first row's total starts
    from the one before it (its `sum − state`), and a later row keeps its own step from the row
    before: a sum adjusted by hand (Home Assistant's Adjust sum) or a hole's water is not lost.
    """
    rows: list[dict[str, Any]] = []
    shift = 0.0
    for row in written:
        amount = kohler.get(row["start"], row["state"])
        shift += amount - row["state"]
        rows.append({"start": row["start"], "state": amount, "sum": row["sum"] + shift})
    return rows


def statistic_slug(device_id: str) -> str:
    """A device id as a statistic id may carry it: lowercase `[a-z0-9_]`.

    `gcs-sious0103D` → `gcs_sious0103d`. Two device ids that differ only in case or
    punctuation would collide; Kohler's do not.
    """
    return re.sub(r"[^a-z0-9_]", "_", device_id.lower())
