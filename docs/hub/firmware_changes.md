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
| Hub web UI | — | one new feature: **Anthem Sensor** (a GPIO sensor accessory). Endpoints `get_gpio_sensor_card_info`, `get_gpio_sensor_settings`; command `update_gpio_sensor_settings`. Nothing removed. |
| `get_valve_settings.warmupmode` | `"on"` / `"off"` / `"pause"` (string) | **boolean**, plus a new `pausemode` boolean |
| `get_hub_settings` | — | new `timeLimit` and `timeLimitEnabled`: the **Ambiance Accessories Time Limit**. **On, 10 min, by default.** See [below](#ambiance-accessories-time-limit). |
| Favourites (`gcs_favorites`, MQTT `FAVORITES_SNAPSHOT`) | no time | new **`water.duration`** (minutes; `180` = "off") and a top-level `duration`. See [below](#favourites-gain-a-water-time). |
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

**Not established:**

- **What counts as "interaction".** The description says the hub's interface. Whether a command
  from the Konnect app, the cloud API or this integration resets the timer is unknown. If it
  does not, then music or lighting started from Home Assistant may be switched off by the hub
  after `timeLimit` minutes.
- **Whether water is affected.** The description names only music and lighting.
- **When the timer starts:** when the accessory starts, or at the last touch.

All three can be tested at the fixture: start music from Home Assistant and do not touch the
panel. Then check whether it stops after 10 minutes, and whether MQTT reports the stop.

### Favourites gain a water time

The full favourite record is `GET gcs_favorites`, and its shape on both firmwares is in
[`local_api.md` §4](local_api.md#reading-favourites-gcs_favorites--and-the-timer-313-added).
In short:

- 3.13 adds **`water.duration`**, in minutes, and a top-level **`duration`**. `0` has been
  observed for the top-level one, and its meaning is unknown.
- The Konnect app's timing **"off" is stored as `water.duration: 180.0`**. The 3.13 web UI hides
  the time when it is 180. So "off" is a 3-hour water time, not an unlimited one.
- The same two fields appear in the MQTT `FAVORITES_SNAPSHOT`. On 2.88 neither did.
- **Not yet measured:** whether a 180-minute favourite runs past the valve's own `maximumRunTime`,
  which is 3600 s on this install. The lower of the two timers normally wins; see
  [`../gcs/api.md`](../gcs/api.md#-confirmed-2026-08-17--two-independent-timers-hardware-maximumruntime-vs-software-preset-time).
