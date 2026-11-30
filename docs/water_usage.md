# Water usage: guide, how-to and how it works

The **Water usage** switch puts the water your Kohler system measures into Home Assistant's statistics and the
**Energy dashboard**. This page is the walk-through. The switch's entry in the full guide is
[Water usage](user_guide.md#water-usage); why it counts per day and not per shower is in
[`decision_water_usage_per_day.md`](decision_water_usage_per_day.md).

## At a glance

- One switch per device, **off by default**. With it off, nothing is ever read.
- It writes **one row per day**, each closed day whole, exactly as Kohler reports it.
- The first time it is turned on it brings in **your whole history**.
- After that it reads once a day, at 00:05 UTC, and fills every closed day it is missing.
- The numbers are Kohler's own: measured by the valve's flow sensor, the same litres the Konnect app's usage screen shows.

## Turn it on

1. Open the device page: the **Anthem Plus** controller if your account has one, otherwise the **Anthem** valve.
2. Under **Configuration**, turn on **Water usage**.
3. Wait a minute or two for the first read (the whole history can take a few requests). Turned on between 00:00 and
   00:05 UTC, it leaves the first read to 00:05.
4. Open **Settings → Dashboards → Energy → Water**. The statistic is listed under **Individual water devices**: the
   switch adds it for you unless it is already there.

You get one statistic per device, named `<device> water usage daily`. The name says "daily" because that is what this
switch's statistic has always been called, so a statistic from an earlier build is the same statistic and your
dashboards keep pointing at it.

Water is in **US gallons** when your Konnect account uses Standard units, otherwise litres. Shower time is not written:
Home Assistant has no place that shows it the way Energy shows water.

## How-to

### Bring in all of my history

Turn the switch on. When the statistic has no rows, it asks Kohler for the monthly totals from January 2022, finds the
first month with any water, then reads the days from the first of that month, oldest first, each written as it arrives.
The first row is the first day with water; from there every day is written, days with no water included. Nothing needs
to be set.

### Use it when I already have a statistic for this water

- **From an earlier build of this integration:** it is the same statistic, and the switch carries on from its newest row,
  so nothing is counted twice. An earlier build kept only a few days, so older history is not there. To bring all of it
  in, delete `<device> water usage daily` under **Settings → Tools → Statistics**, then turn the switch off and on (or
  wait for 00:05 UTC). Home Assistant cannot delete a date range, so it is all or nothing.
- **From another integration, a meter or a template:** take it out of the Energy settings so the same water is not
  counted twice. Its data stays in Home Assistant.

### Rebuild the statistic from scratch

Delete it under **Settings → Tools → Statistics**, then turn the switch off and on. It writes the whole history again.
Use this too if you deleted rows in the middle of the statistic: the switch plans from the newest row and does not look
for a hole between older rows.

### Change the unit

Home Assistant cannot convert an integration's statistic, so the statistic **keeps the unit it was first written in**
even if you change the account's unit in the Konnect app. To move to the new unit, reload the integration (the unit is
read at setup), delete the statistic under **Settings → Tools → Statistics**, and the switch imports the whole history
again in the new unit.

### Stop it

Turn the switch off. No more reads are made; the statistic and its Energy entry stay, so the history stays. Turned on
again, it fills every closed day it missed while it was off.

### See what it did

Turn on the device's **Report Log** switch, then turn **Water usage** off and on. The log records each switch change,
the first-time import and the month it starts from, each request as it went out, each read with how long Kohler took
and Kohler's reply, and every statistics row written. Attach that file to an issue if something looks wrong.

## How it works

### What Kohler provides

Kohler's usage history has **one total per UTC day** and nothing finer: no shower times, and a request for hours is
refused. A UTC day runs 5 PM to 5 PM in US Pacific summer time and 4 PM to 4 PM in winter. A shower is filed under the
UTC day it ends. The integration cannot split a Kohler day into "your evening" and "your next morning".

### When it reads

| When | What it does |
|---|---|
| Switch turned on | Reads at once, and the first read brings in everything. Between 00:00 and 00:05 UTC it leaves the read to 00:05 |
| 00:05 UTC every day | Reads every closed day after the newest row it has written, and re-checks the 7 days up to that row |
| A Home Assistant restart | Reads nothing; the next 00:05 UTC does |
| A failed read | One retry 5 minutes later, or the next day's read |

The day in progress is never written. It is written when it closes.

### Which days it asks for

Each read first looks at the statistic's **own newest row**, read fresh from Home Assistant each time (you may delete
rows while Home Assistant runs). It then writes every closed day after that row, up to yesterday. The request itself
starts 7 written days earlier and runs to today: see **The last 7 days are checked again** below. There is no cap, so a gap of a day or a month is filled in one read. Days are written oldest first. If Kohler leaves a day out of
its reply, or a write fails, the statistic stops there and the retry or the next read continues from the newest row, so
a statistic never has a gap in the middle.

For example, with Home Assistant off for the read that closes day 1 and again for the read that closes day 3: the read
that closes day 2 starts after the newest row (day 0) and writes days 1 and 2; the read that closes day 4 starts after
day 2 and writes days 3 and 4. Nothing is lost.

### The last 7 days are checked again

The same request also covers the **7 days up to the newest row**, so a normal 00:05 UTC read asks for 9 days (the 7
written ones, yesterday, and today) in one request. Each of those 7 rows is compared with Kohler's number for its day. If
one differs, that row is written again with Kohler's number, and so is every row after it, so the running total carries
the difference and the later days keep their own amounts. All of it is one write. A day Kohler now reports lower is
corrected too: the statistic follows Kohler's history, which is what the Konnect app shows.

This is a safeguard for water Kohler gets late. If a shower reaches Kohler only after its day was written (for example,
a valve that comes back to Kohler's cloud some time after your internet does), the next 00:05 UTC read within the week
picks it up. Kohler has not been seen changing a closed day: two full reads of one house's history, two days apart,
agreed on every day. The Report Log records a correction as `corrected`, with each changed day's old and new amount.

If Kohler's reply leaves one of the 7 days out, that day keeps its amount; only its running total moves if an earlier
day is corrected. Days older than the 7 are never read again.

### What it writes

One row per closed day at **noon UTC** of that day, with the day's water as Kohler reports it, 0 included. Noon UTC falls
on the same date as the Konnect app's day for anyone from UTC−11 to UTC+11 (5 AM in US Pacific summer time). The
statistic's running total never resets and Energy uses only the differences between rows, so day, month and year bars
are all sums of the daily amounts.

### Which device

On an account with an Anthem Plus controller, **the controller's switch is the only one**. The valve's litres are the
same water, so a second switch would only count it twice, and the valve gets no Water usage switch. A valve-only
account keeps its valve switch. The controller's figures are the ones the Konnect app's controller screen shows.

## Limits

- **Daily, not per shower.** Hourly placement and your own local dates are not possible: Kohler keeps no shower times.
  See [`decision_water_usage_per_day.md`](decision_water_usage_per_day.md).
- **Only the last 7 written days are checked again.** A change Kohler makes to an older day is not followed. Delete the
  statistic and let the switch refill it to bring in Kohler's whole history as it stands.
- **A hole in the middle is not filled.** Rows deleted by hand with later rows kept are not looked for. Delete the whole
  statistic and let the switch refill it.
- **The API is undocumented** and Kohler can change it without notice.
- **If Kohler refuses a read,** the switch retries and writes nothing until it works. The days are asked for in
  chunks of 1,750 days at most, so an account that goes back to January 2022 needs two requests. A read of about 1,767
  days has come back whole from a valve's usage history. A refusal, with Kohler's reply, is in
  the Report Log.
