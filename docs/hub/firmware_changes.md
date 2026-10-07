# Anthem Plus hub firmware — what changed between versions

What each hub firmware changed. It covers the local API, the settings the hub stores, and the
web UI. The update process itself is in [`firmware.md`](firmware.md): how it is offered, auto-update,
the stuck `903` "OTA in progress", and the buttons that do nothing.

Evidence is one install, measured with the local API before and after the update. Where a field is
known only from the hub's web-UI bundle, the text says so.

## 2.88 → 3.13 (updated 2026-09-23)

| Area | 2.88 | 3.13 |
|---|---|---|
| Hub version (`get_hub_version_info`) | `2.88` | `3.13` |
| Control UI / UI assets | 3.23 / 2.31 | 3.40 / 2.39 |
| Hub web UI | — | **Anthem Sensor** (a GPIO sensor accessory): endpoints `get_gpio_sensor_card_info`, `get_gpio_sensor_settings`; command `update_gpio_sensor_settings`. And *(found 2026-10-07)* a **Captured Routines** tab beside Presets on the Favorites page, reading `gcs_favorites.recordedexperiences` — rename and delete only, see [`local_api.md`](local_api.md#reading-favourites-gcs_favorites--and-the-timer-313-added). Nothing removed. |
| `get_valve_settings.warmupmode` | `"on"` / `"off"` / `"pause"` (string) | **boolean**, plus a new `pausemode` boolean |
| `get_hub_settings` | — | new `timeLimit` and `timeLimitEnabled`: the **Ambiance Accessories Time Limit**. **On, 10 min, by default.** See [below](#ambiance-accessories-time-limit). |
| Favourites (`gcs_favorites`, MQTT `FAVORITES_SNAPSHOT`) | no timer; a favourite runs until stopped | **a timer per favourite**, stored as `water.duration` in minutes (`0.5` … `60`, `180` = "off"), plus a top-level `duration`. ⚠️ Favourites also **drop out early** on 3.13. See [below](#favourites-gain-a-timer). |
| Stored flow calibration (`get_flowrate_calibration_details`, `gcs_system_profile.flowrates`) | e.g. zone 2 ports 1.65 / 1.78 / 6.80 gpm | **exactly ¼** after the update (0.41 / 0.45 / 1.70); **1.65 / 1.72 / 7.20 after recalibrating** |
| Flow control | broken (×¼) | **works after a recalibration**. See [`../architecture.md`](../architecture.md#hub-flow-control-on-313--the-4-error-is-fixed-after-a-recalibration). |
| `get_valvecard_info` serial | placeholder `GCSVALVE001` | the real serial, printed as the decimal character codes of its digits |
| `get_gcs_ui_settings` | — | new `valve_mismatch` |
| Zigbee | — | not changed by the update itself |

**Not changed:** scald limit, max shower duration, warm-up outlets, the hub clock's timezone
offset, `autoupdates`, the `get_online_fw_updates` timeout, and the
[buttons that do nothing](firmware.md#the-hub-web-uis-buttons-that-do-nothing).

**The PIN login still disables the valve's warm-up.** On 3.13 every `request_user_login` was
still followed by `warmUpDisabled` on the valve, as documented for 2.88 in
[`local_api.md` §3a](local_api.md#3a--get_valve_settings--the-only-readable-source-of-max-shower-duration).

### Ambiance Accessories Time Limit

A new setting on the hub web UI's settings page, beside Bluetooth and Zigbee. The UI's own
description, verbatim from the 3.13 bundle:

> **Ambiance Accessories Time Limit**
> Select a time value and your ambiance features such as music or lighting will automatically
> turn off after that period of uninterrupted interaction with the interface.

"Uninterrupted interaction" is Kohler's wording. It presumably means a period *without*
interaction.

**Read it:** `GET get_hub_settings`, Bearer token required. That makes it a PIN login, with the
warm-up side effect above.

```json
{"btenabled":false,"daylightsaving":true,"language":"english","tempunit":"Fahrenheit",
 "timeLimit":10,"timeLimitEnabled":true,"waterunits":"Gallons","zigbeeEnabled":true,
 "datetime":"…","timezone":"…"}
```

| Field | Meaning | Values |
|---|---|---|
| `timeLimitEnabled` | the switch | boolean. With it off, the UI greys out the dropdown |
| `timeLimit` | the limit, **minutes** | the UI offers **10 / 20 / 30 / 45 / 60** |

Neither field exists on 2.88. Both have read `10` / `true` on this install at every read on 3.13.
Those were three reads over 2026-09-23, and 10 minutes is also the value the owner set.

**Not visible anywhere else.** It is in no cloud read and no MQTT message. The cloud's GCS state
has a `setting.eco.ecoTimeLimit`, which belongs to the GCS eco setting and is unrelated. **This
integration cannot see the setting**, because it never signs in to the hub.

**How the UI writes it:** a **whole-record** replace of the hub settings:

```
POST /web/api/v1/device/req_update_command
{"req_command": "update_hub_settings",
 "data": {"language", "waterunits", "tempunit", "timezone", "daylightsaving", "datetime",
          "btenabled", "zigbeeEnabled", "timeLimitEnabled", "timeLimit"}}
```

The same record carries the clock (`datetime`, `timezone`) and the Zigbee and Bluetooth switches.
So a write built from a stale read can set any of those back. The setup wizard sends the same
`data` under `hub_config_init`. Nothing here has been written by this project.

**Seen working, 2026-10-07, with lighting** (two Zigbee bulbs, `timeLimit` 10, enabled):

```text
01:39:11Z  LIGHT_STS ON,ON      lights on from the touchscreen
01:45:51.802  SHOWER_VALVE_STS OFF,OFF   water stopped at the controller (the controller's message
01:45:51.882  GCS 0184C800 / 1184C800    80 ms before the valve's 00/00: a stop from the controller)
01:55:52.307  LIGHT_STS OFF,OFF  nobody sent anything                              +600.4 s
01:57:53.312  LIGHT_STS OFF,OFF  group A's colour reset to the stored preset        +121.0 s
```

- **It turns the lights off**, and MQTT reports it as an ordinary `LIGHT_STS` with `status: OFF`.
- **The timer runs from the last activity at the controller, not from when the lights came on.**
  The lights had been on for 16.7 minutes; they went off 10 minutes and 0.4 s after the water
  was stopped at the controller. Home Assistant had sent nothing since 01:37:49.
- **The controller's two-minute session-end reset follows it** (121.0 s later), as after any
  session end — see [case study 7 §6](../case_studies/07_the_controller_sweeps.md#6--the-shower-does-not-end-when-the-water-stops).

**Still not established:**

- **Whether a command from the Konnect app, the cloud API or this integration counts as
  interaction.** If not, music or lighting started from Home Assistant may be switched off by the
  hub `timeLimit` minutes after the last touch at the panel.
- **Music**, and **whether water is affected**. The description names only music and lighting.

### Favourites gain a timer

**New in 3.13: a favourite can carry a timer.** The Konnect app offers 30 s; 1–10 min; 15, 20,
25, 30, 45 and 60 min; and **off**. Off is the default, and it is how every favourite behaved on
2.88: no timer of the favourite's own. The valve's `maximumRunTime` still applies either way. On
this install that is 3600 s, and a favourite with timing off was cut there on 2026-09-24.

The full favourite record is `GET gcs_favorites`, and its shape on both firmwares is in
[`local_api.md` §4](local_api.md#reading-favourites-gcs_favorites--and-the-timer-313-added).
The same record arrives over cloud MQTT as `FAVORITES_SNAPSHOT` after every create or edit, so
the timer can be read without signing in to the hub.

**The timer is `water.duration`, in minutes, as a decimal.** Four favourites created in the app
on 2026-09-24:

| Timer set in the app | `water.duration` |
|---|---|
| 30 s | `0.5` |
| 2 min | `2.0` |
| 15 min | `15.0` |
| off | `180.0` |

`180` is the value that means "off": the 3.13 web UI shows `| N min` for every other value and
hides it at 180. The top-level **`duration`** was `0` on all four, and its meaning is unknown.
Neither field exists on 2.88, in `gcs_favorites` or in `FAVORITES_SNAPSHOT`.

**Activation looks the same with or without a timer.** `FAVORITE_STS` carries only
`{"id", "name", "status"}` on 3.13, exactly as on 2.88. The timer is not in it.

**When the timer runs out, the hub stops the water.** The 30 s favourite ran 30 s and the 2 min
favourite ran 2 min 00 s. At the end, in this order:

1. `SHOWER_VALVE_STS` with `favoriteid: "0"`, the running zones still ON, and `flowrate`
   reported as `100`
2. `FAVORITE_STS` `status: "OFF"`
3. The valve's `GCS_SOLO_STS` with every outlet mask `0x00`, followed by `SHOWER_VALVE_STS`
   with both zones OFF

**The flow each favourite sends follows the flow calibration.** With flow control on, the flow
byte the valve receives is the favourite's percentage × the open outlets' calibrated gpm × ≈15.1.
Below `0x14 (20)`, the outlets' `minimumFlowrate`, it is raised to `0x14`. That is the same rule
measured in
[`../architecture.md`](../architecture.md#hub-flow-control-on-313--the-4-error-is-fixed-after-a-recalibration).
All seven zones in the four favourites matched it:

| Favourite zone | Asks for | Outlets (calibrated gpm) | % × gpm × 15.1 | Valve received |
|---|---|---|---|---|
| 30 s, zone 1 | 30 % | 1, 2, 3 (4.16) | 18.8 | `0x14 (20)`, floor |
| 30 s, zone 2 | 60 % | 1, 2 (3.37) | 30.5 | `0x1E (30)` |
| 2 min, zone 1 | 50 % | 3 (0.99) | 7.5 | `0x14 (20)`, floor |
| 2 min, zone 2 | 100 % | 1 (1.65) | 24.9 | `0x19 (25)` |
| 15 min, zone 1 | 50 % | 1 (1.92) | 14.5 | `0x14 (20)`, floor |
| 15 min, zone 2 | 100 % | 2 (1.72) | 26.0 | `0x1A (26)` |
| off, zone 2 | 100 % | 1 (1.65) | 24.9 | `0x19 (25)` |

`SHOWER_VALVE_STS` keeps reporting the favourite's own percentage (`30`, `60`, `50`, `100`), not
the byte the valve was given.

### ⚠️ Favourites drop out early on 3.13 — a Kohler bug

**The hub ends a running favourite on its own, at an unpredictable moment, and leaves the water
running.** It happened in six of the eight favourite runs on 2026-09-24, all started at the
touchscreen with nothing else sending commands:

| Favourite | Timer | Ran for | Ended by |
|---|---|---|---|
| Default | off | 9 min 06 s | early drop |
| Default | off | 6 min 34 s | early drop |
| Default | off | 59 s | early drop |
| Default | off | 5 s | early drop |
| Default | off | 8 min 26 s | early drop |
| thirty seconds | 30 s | 30 s | its timer |
| two minutes | 2 min | 2 min 00 s | its timer |
| fifteen minutes | 15 min | 42 s | early drop |

An early drop is:

1. `SHOWER_VALVE_STS` with `favoriteid: "0"` and the favourite's own settings unchanged
2. `FAVORITE_STS` `status: "OFF"`
3. **Nothing from the valve.** The water runs on at the favourite's settings until something else
   stops it, or until the valve's `maximumRunTime`.

**The touchscreen agrees with MQTT.** The owner watched one drop happen. The touchscreen left
favourite mode at the moment the hub reported OFF, going from the favourite's timer view to the
ordinary shower view. So the hub really does end the favourite. MQTT reports it accurately.

What was ruled out:

- **Home Assistant.** No command was sent around any drop.
- **The valve.** It reports every change of state, and it sent nothing at any of the six drops.
  The one thing that cannot be ruled out is a command repeating the settings already in force,
  because that would change nothing and so send nothing.
- **The favourite's timer.** Five of the drops were on timing off, one on 15 min, all at
  different times.
- **The flow calibration mismatch.** The 30 s and 2 min favourites both held zone 1 at the
  `0x14` floor, well off what they asked for, and still ran to their timers.
- **The hub's readable system report.** `gcs_system_report` has no entry at or near any drop. Its
  detailed logs are in the password-encrypted archive.

The two short favourites may simply have finished before a drop came.

**Flow control is not the cause.** Tried 2026-10-03 with HUB flow control **off**: "fifteen
minutes", started from Home Assistant, dropped **13 s** in, during its warm-up. Started again,
it dropped **1 min 21 s** later, after settling. Both drops had the same signature as above, the
valve sent nothing, and the water ran on. Home Assistant sent nothing at either drop.

**What this means in Home Assistant.** The controller's `Favourite` dropdown follows
`FAVORITE_STS`, so it goes back to `Off` at the drop, correctly. The water does not stop, and the
controller's own shower state still shows it running.

### Also seen on 3.13, not yet explained

- **Cloud delivery lag.** On 2026-09-24 the hub's messages for one favourite activation reached
  MQTT **40 s** after the hub timestamped them. The rest of the day's traffic arrived within
  about a second.
- **A `stopall` that did nothing.** `stopall` sent from Home Assistant at 13:25:51 local on
  2026-09-24 produced no MQTT message from the hub or the valve, and the water kept running.
  `valvecontrol` OFF (the controller's default-shower switch), sent about a minute later, stopped
  it at once. The Home Assistant log has no error for it. Whether Kohler's cloud accepted the
  `stopall` is not established, and this is one occurrence so far.
  **Retested 2026-09-30: it worked.** Kohler's cloud accepted `stopall` in 0.6 s, the hub
  reported both zones off a second later, and the water stopped. That was with the valve itself
  off Kohler's cloud, so the hub stopped it over its wired link. The 09-24 failure has not
  recurred.
