# Decision: water usage is counted per day, not per shower

**Decided 2026-11-01** by the maintainer, after building both and running them side by side from 2026-10-30. The
per-day count shipped; the per-shower switch was removed before it reached a release. For how to use the switch that
shipped, see [`water_usage.md`](water_usage.md).

**The decision.** One **Water usage** switch per device. It writes each closed UTC day whole, as Kohler reports it,
at noon UTC. It finds the days it is missing from the statistic's own newest row, with no cap, and checks the 7 days
up to that row again on every read, rewriting from the first one Kohler now reports differently. An empty statistic
imports the whole history (monthly totals from 2022-01-01, then days from the first month with water). The per-shower
switch (a read 2 min 30 s after each shower, written in the hour the shower ended) is gone.

## The deciding reason

**Kohler keeps one total per UTC day and nothing finer.** It has no shower times, and asking it for hours is refused.
Water that a per-shower read fails to catch cannot be repaired from Kohler's data, because Kohler's data can say only
how much water a whole UTC day used. It cannot say which hour, or which local day, the water fell on.

Kohler's cloud also catches a day up at its next update, and its replies have never left a day out (see *Limits*). But
those late numbers are whole-day totals. They can complete a daily statistic. They cannot be turned back into the
showers a per-shower read missed. That is why per-shower could not be made reliable with Kohler's data as a safety
net, and why it was retired.

| | Per shower | Per day |
|---|---|---|
| What it needs | A read right after each shower, with Home Assistant watching when the shower runs | One read per closed day |
| A failed read, a restart, a stream outage, a shower Home Assistant never saw | That water is lost to its own hour. It rides with the next read's hour, or is lost | Nothing lost: the next read asks for every day after the newest row, so the day is written whole |
| Whole days missed (Home Assistant off for a day or more) | Kohler can give only day totals, so nothing can place the water in an hour. The daily read would have to do it anyway | Written whole, one row per day |
| A day missed, a day written, a day missed again | Lost: it asked for yesterday and today only | Filled: each read starts after the newest row |
| Matches the Konnect app | No: per-shower used local dates, the app shows UTC days | Yes: row for row |
| Older history | Cannot be filled: Kohler has no shower times, so any hour chosen would be invented | Imported from 2022-01-01, each day whole |

## What per shower had that per day does not, and why that was accepted

- **Your own date for an evening shower.** Kohler's day runs midnight to midnight UTC, which is 5 PM to 5 PM in US
  Pacific summer time and 4 PM to 4 PM in winter. An 8:30 PM shower falls on the next Kohler day. Per-shower put it on
  the right local date; per-day cannot. Moving the daily row's hour (23:00 UTC, noon UTC) changes only the label, not
  which showers are inside Kohler's day. **Accepted:** the daily count matches the Konnect app, which was the measure of
  "right".
- **Hour-level bars in Energy.** Statistics are hourly, but daily rows sit at one hour per day. **Accepted.**
- **Shower time per shower.** Dropped with it. The daily shower-time statistic is built but switched off in the code:
  there is no place in Home Assistant to show it the way Energy shows water.

## Time zones and the history import: why they do not mix with per shower

- **Two calendars.** Kohler's day is midnight to midnight UTC. A household's day is local. A shower that ends between
  5 PM and midnight in US Pacific summer time (4 PM and midnight in winter) is on the *next* Kohler day, so Kohler's
  total for a UTC day mixes one evening with the next morning.
- **Kohler's reply is one number per UTC day and nothing about when the water ran.** The integration cannot convert
  anything to local time. All it can do with each number is pick an hour to write it in; that hour decides which date
  Energy shows it under. "Correct" therefore means correct to Kohler's day, and every day in a reply is placed the same
  way. A noon UTC row is 5 AM Pacific in summer, on the same date as its Kohler day.
- **Per shower got local dates only because it read Kohler right after each shower**, so it knew when the water ran.
  Nothing it did not watch can be given an hour.
- **So an import cannot fill a per-shower statistic.** Old months are Kohler UTC days. Any hour picked for them would
  be made up, so the per-shower statistic would stay empty for those months, while new showers sit on local dates. A
  statistic whose old rows are UTC days and whose new rows are local-hour rows has a seam where the import ends.
- **Only one running total can be lined up.** A statistic's running total never resets and Energy uses only differences
  between rows, so day, month and year bars are sums of the daily amounts. An import must line the totals up: either
  raise every later row, or start the imported rows below zero and count up to the first existing row. Rows simply
  appended would show the first existing day as a huge negative day.
- **The import as built:** monthly totals from 2022-01-01, then days from the first month with water; no 14-day cap; a
  note to users that they may want to remove prior statistics first. The start was first 2020-01-01 and was moved to
  2022-01-01. Monthly totals had gone back 400 days; one `Interval=Day` read of 1,767 days (2022-01-01 to 2026-11-02)
  came back whole on both the controller and the valve.

## The three per-shower gap cases, and what each proposal would have done

All three were proposals, never built. They are why per-shower gap filling was judged too messy.

1. **A shower's read fails** (Kohler errors at 2:30 and at the retry). The first build put the water in the hour of the
   next read that worked, often a later shower or the next morning. The proposal kept each missed shower's end time and
   shared the rise by run time. The share is an estimate, because two showers can run at different flows.
2. **Water ran while Home Assistant could not see it** (restart, off, the stream down). The proposal was a catch-up read
   a few minutes after start-up, writing the rise inside the gap. Kohler's totals rise by exactly the water used in the
   gap. If the gap crosses the 5 PM boundary, Kohler's day totals split it in two, each part written in the middle of
   its piece. A short gap pins the hour; a long one only the stretch.
3. **Whole days missed** (a gap longer than 24 hours). Kohler can give only one total per UTC day, the same as the daily
   switch gets. The proposal was to fill them like the daily switch, each day whole at noon UTC, "right for Kohler's
   day, with the same evening-shower shift. That's the limit: without shower times nothing can do better." It would have
   asked Kohler for 14 days instead of two and kept 14 days of saved totals instead of 7.

| | First build | Proposed |
|---|---|---|
| A failed read | That day lost | Filled at the next read, up to 14 days back |
| Finding gaps | Not checked | Read from the statistic's own rows |
| Per shower: a failed read | Water goes into the next read's hour | Own shower's hour, shared by run time |
| Per shower: a gap in watching | Next shower's hour; days before yesterday lost | A catch-up read after start-up |
| Per shower: whole days missed | Lost, except yesterday, which lands in the next shower's hour | Filled like the daily switch |
| Older history | None | An import, daily only |

The per-day side of this table was built (later without the 14-day cap). The per-shower side was not.

## A whole day missed, a day written, a whole day missed again

Days in UTC, with Home Assistant off for the 00:05 UTC read that closes day 1 and again for the one that closes day 3:

| Read | Per shower (yesterday and today only) | Per day (as shipped, from the newest row) |
|---|---|---|
| Closing day 1: Home Assistant off | Day 1 missed | Day 1 missed |
| Closing day 2: up | Asks for days 2 and 3. Day 1 is lost for good | Newest row is day 0, so it writes day 1 and day 2 |
| Closing day 3: off | Day 3 missed | Day 3 missed |
| Closing day 4: up | Day 3 is lost for good | Newest row is day 2, so it writes day 3 and day 4 |

The rule that makes the daily switch behave this way: "There's no need to limit to 14 days. Just check from our memory
when was last day we read water usage and filter those range to today."

## What the comparison showed (2026-10-30 to 11-01)

- **A per-shower weakness, seen.** On the night of 2026-10-30 a shower started at 23:15 PDT. The valve's stop report
  never arrived after the shower was turned off at 23:33:01 (a Kohler cloud fault: the water stopped, but the valve
  stayed silent until the valve was turned off by hand at 23:39:37). Per-shower waits for that report, so its reads ran
  at 23:42:09. The controller's count took 118 L (0x76) and 1027 s in the 23:00 PDT hour (31.17 gal in Energy). The
  valve's count did not move. The maintainer's verdict: count it as a Kohler cloud fault, since the shower did not turn
  off and the usage also failed. Nothing was built for it.
- **The valve's double count.** A shower started from Home Assistant with a hex command and stopped on the Anthem Plus
  touchscreen at 00:06:54 (about 865 s): the controller added 232 L, the valve 464 L, exactly twice. A read of both
  endpoints confirmed Kohler's own Oct 31 UTC rows: valve 563 L / 2615 s / 4 switch-ons, controller 449 L / 2779 s. The
  valve never counted the 23:15 shower and counted the 23:52 one twice. A 19:54 PDT shower, stopped without Home
  Assistant, counted the same on both (21 L). Energy (Pacific days) showed Oct 30 controller 31.17 gal, valve hidden;
  Oct 31 controller 61.29 gal, valve 122.58 gal, Home 183.86 gal. The Konnect app showed valve 148.73 gal and Anthem Plus
  118.61 gal on Oct 31.
- **Aug 15 to Oct 31, one read of each endpoint.** 75 days with water: 48 identical, 26 with the valve higher (mostly
  7 to 79 L; Aug 18 +601 L, Sep 23 +265 L; the controller read 0 on Aug 17, Sep 6 and Sep 11), 1 with the controller
  higher (Sep 28, +286 L). No day before Oct 31 was a double. All seven earlier hex-start, non-Home-Assistant-stop
  showers (Oct 20 to 29) were identical in litres; only the valve's minutes ran high. Double time was judged not to
  matter, because Energy uses water only. The controller's numbers were right every time, which is why an account with
  a controller shows only the controller's water, and no valve switch.
- **The first daily rows were short.** The daily switch, turned on at 2:44 AM PDT on Oct 31, took Kohler's total so far
  as its starting point and wrote 5.8 gal on the valve and 0 gal on the controller; Kohler's whole day was 154.5 gal and
  118.6 gal. The rule became: the daily read reports the closed day as is, with nothing taken out.
- **A failed daily read lost its day** under the first rule: each read asked only for yesterday and today, so a day whose
  5:05 PM read and 5:10 PM retry both failed, or that fell while Core was off, was never asked for again. Fixed by reading
  from the newest row.
- **The per-shower count needed the daily read underneath it.** To make it agree with Kohler's day, a closing read at
  00:05 UTC was added to it. Per-shower had become the daily read plus extra machinery.
- **Both statistics in Energy counted the water twice** when both switches were on for an account with a controller and
  a valve. The comparison put all four statistics in Energy on purpose; only the daily one was kept.
- **The first reads under the daily rule** (2026-11-01) wrote Kohler's whole Nov 1 UTC day (controller 221.9 gal and
  86.2 min, valve 221.9 gal and 140.1 min), with continuous running sums of 2,689.5 and 2,744.5 gal. The per-shower
  switch had counted everything at 12:23 PM PST, and its closing read added 0.

## Limits of the per-day build, as it ships

- **A hole in the middle of a statistic is not filled.** Rows deleted by hand with later rows kept are not looked for.
  Filling one would need every later row's running total raised. Fix: delete the statistic and the switch refills it.
  The code cannot make such a hole by itself: days are written oldest first, and a day left out of a reply or a failed
  write stops that statistic there.
- **A day left out of a reply stops the statistic and retries at the next read.** Kohler's cloud brings a missing day up
  to date at its next update, and this has not been seen to happen: across 24 fills on the maintainer's system
  (2026-11-01 to 2026-11-21, one device), none had a day left out, and no read failed. That record covers only the
  daily-rule builds, from 2026-10-31.
- **Only the last 7 written days are checked again.** Each read compares them with Kohler's reply and, from the first
  that differs, writes that row and every later one again (added 2026-11-21, as a safeguard for water a valve sends
  Kohler late). Kohler has not been seen changing a closed day: two full reads of both devices, on 2026-10-31 and
  2026-11-02, agreed on all 77 closed days. A change to an older day is not followed.
- **Kohler's daily retention is untested** beyond the 1,767-day read above.
