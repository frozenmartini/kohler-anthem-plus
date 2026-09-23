# Anthem Plus hub firmware — updates, auto-update, and 2.88 → 3.13

What the hub's firmware update path looks like from the cloud API, the local API and MQTT, and
what changed between **2.88** and **3.13**. Measured on one install on 2026-09-22/23, across the
update itself. Flow control on 3.13 has its own section in
[`../architecture.md`](../architecture.md#hub-flow-control-on-313--the-4-error-is-fixed-after-a-recalibration).

## Summary

- **3.13 was offered as an optional update** (71 MB). Nothing in it breaks this integration,
  which talks to Kohler's cloud and never to the hub directly.
- **After updating, recalibrate the flow.** The update rescaled the stored flow calibration to
  one quarter of its value. A fresh calibration restores realistic figures, and with them 3.13
  fixes the flow-control bug that made 2.88 unusable with flow control on.
- **Kohler's cloud can stay stuck on "OTA in progress" after the update finishes.** Every HUB
  command is then refused with status `903`, including the default shower switch. A power cycle
  of both devices did not clear it within the hour.
- **The firmware download address is never visible to the owner.** Only the hub receives it.
- **Several hub web-UI buttons do nothing**, on both firmwares. See the table below.

## The update, as seen from each surface

### Cloud — what is offered

```
GET /platform/api/v1/firmware/hub/{deviceId}?releasetarget=Public
```

```json
{"firmwareUpdateAvailable": true, "url": "HUB/2026/09/313/hub_ota_firmware",
 "firmware": "3.13", "currentFirmware": "2.88", "mandatoryUpdate": false,
 "fileSizeInMb": 71, "estimatedTimeForOTA": "120", "skip": true,
 "otaStatus": "NotStarted", "configuration": "Custom"}
```

- `url` is a **storage path only** — no host, no signature — and cannot be fetched.
- `estimatedTimeForOTA` has no unit in the API; the hub's own UI says "Updates can take up to 2
  hours". The owner's update completed well inside that.
- `skip: true` — meaning not established ("already skipped" or "may be skipped").
- The app's two other firmware calls, from the Konnect app 3.0.1 decompile:
  `POST /platform/api/v1/firmware/hub/{deviceId}` starts the install, and
  `PATCH /platform/api/v1/firmware/skip/{deviceId}` with `{"firmwareVersion", "skip": true, "sku"}`
  is "Skip for now". The app reads `url` into its model and never uses it.

### Where the download address actually lives

Tried and ruled out, in order:

| Surface | Result |
|---|---|
| Cloud firmware GET | path only, as above |
| Konnect app | never downloads firmware; it asks the cloud to install, and "it goes straight to the device" (owner) |
| MQTT, on the app's own device identity | Azure IoT Hub resolves `$iothub/*` topics to the **connected** identity. The app — and this integration — only ever see what Kohler's backend relays to them; the hub's own update traffic is on the hub's identity. No update progress was relayed at all during the update. |
| Hub local API `get_online_fw_updates` | times out (15 s, 90 s and 180 s), with the hub online, on both 2.88 and 3.13 |
| Hub web UI | shows only `id` and `title` for an available update |

The signed address exists only between Kohler's backend and the hub, at install time.

### Auto-update — two settings that disagree

| Where | Field | Value on this install |
|---|---|---|
| Hub, local `GET get_fw_details` | `autoupdates` | `"false"` — the hub's page treats `1 == autoupdates` as on |
| Cloud `hub-configuration` | `firmwareUpdate.isAutoUpdate` | `true` |

Which one governs is not established. The Konnect app has **no** hub auto-update switch (its only
auto-update control is for EvoCycle). The hub's web UI does, on its `/updates` page:

```
POST /web/api/v1/device/req_update_command  {"req_command": "update_auto_toggle", "data": {"auto": false}}
POST /web/api/v1/device/req_update_command  {"req_command": "autoupdate_time",    "data": {"time": …}}
POST /web/api/v1/device/req_update_command  {"req_command": "install_update_request", "data": {"id": …}}
```

`auto` is an explicit boolean, not a flip. `install_update_request` takes an `id` from
`get_online_fw_updates`, which never answers on this install — so the hub page's **Install Update**
button never appears, and the update has to come from the app.

`get_fw_details` otherwise returns `currentlyinstalled: null` and `previouslyinstalled: {"previous": []}`
on both firmwares; the `/updates` page reads `currentlyinstalled.version` and renders half-broken
as a result. `get_recent_fw_details` returns `{"success": false, "updates": false}`.

### After the update — "OTA in progress" (`903`)

```
POST /platform/api/v1/commands/hub/valvecontrol
→ HTTP 400 {"statusCode": 903, "message": "OTA in progress."}
```

Seen roughly **5½ hours** after the hub was already reporting 3.13 locally, while the Konnect app
showed the firmware as up to date. Power-cycling the valve and the controller did not clear it.
It is a stale flag in Kohler's backend: only HUB command endpoints are refused, so anything that
drives the GCS valve directly — including this integration's Endless Shower restore — kept
working.

## The hub web UI's buttons that do nothing

Read from the hub's own web-UI bundle; identical on 2.88 and 3.13.

| Button | What it actually does |
|---|---|
| **Export Current Hub Configuration** | shows "Your configuration has been downloaded." No request is made and no file is produced. |
| **Start USB Update** → *Choose an Update File…* → *Start Update Procedure* | shows "Installing update..." for 6 s, then resets. The bundle contains no upload code at all. The file picker accepts only **`.kcf`**, which appears to be Kohler's firmware file extension. |
| **Export System Report** | **real** — `GET gcs_system_report` returns a zip: a readable `gcs_sys_report.txt` (connectivity history, system profile, error log) and a password-encrypted log archive (OpenSSL `Salted__`), presumably for Kohler support. |

Unchanged on 3.13 as well: the Zigbee unsecured-bulb bug in
[`local_api.md` §5.6](local_api.md#56-fw-288-web-ui-bug-unsecured-bulbs-are-never-sent-to-the-hub) —
the scan loop still sends only the secured list.

## What changed from 2.88 to 3.13

| Area | 2.88 | 3.13 |
|---|---|---|
| Hub version (`get_hub_version_info`) | `2.88` | `3.13` |
| Control UI / UI assets | 3.23 / 2.31 | 3.40 / 2.39 |
| Hub web UI | — | one new feature: **Anthem Sensor** (a GPIO sensor accessory). Endpoints `get_gpio_sensor_card_info`, `get_gpio_sensor_settings`; command `update_gpio_sensor_settings`. Nothing removed. |
| `get_valve_settings.warmupmode` | `"on"` / `"off"` / `"pause"` (string) | **boolean**, plus a new `pausemode` boolean |
| `get_hub_settings` | — | new `timeLimit` (minutes) and `timeLimitEnabled` — the **Ambiance Accessories Time Limit**: music and lighting switch off after that long without interaction. **On, 10 min, by default.** |
| Stored flow calibration (`get_flowrate_calibration_details`, `gcs_system_profile.flowrates`) | e.g. zone 2 ports 1.65 / 1.78 / 6.80 gpm | **exactly ¼** after the update (0.41 / 0.45 / 1.70); **1.65 / 1.72 / 7.20 after recalibrating** |
| Flow control | broken (×¼) | **works after a recalibration** — see architecture.md |
| `get_valvecard_info` serial | placeholder `GCSVALVE001` | the real serial, printed as the decimal character codes of its digits |
| `get_gcs_ui_settings` | — | new `valve_mismatch` |
| Zigbee | — | not changed by the update itself |

**Not changed:** scald limit, max shower duration, warm-up outlets, the hub clock's timezone
offset, `autoupdates`, the `get_online_fw_updates` timeout, the buttons above.

**The PIN login still disables the valve's warm-up** — every `request_user_login` on 3.13 was
still followed by `warmUpDisabled` on the valve, as documented for 2.88 in
[`local_api.md` §3a](local_api.md#3a--get_valve_settings--the-only-readable-source-of-max-shower-duration).

## Endpoints the hub web UI uses that were not otherwise documented

From the 2.88 bundle (all still present in 3.13): `connected_dev_info_menu`,
`get_amplifier_settings`, `get_amplifiercard_info`, `get_ap_mode_info`, `get_error_log_file`,
`get_light_groups_info`, `get_light_settings`, `get_lumiwave_exp_banner`, `get_lumiwave_language`,
`get_lumiwave_settings`, `get_lumiwavecard_info`, `get_steam_details`, `get_steamcard_info`,
`get_wifi_networks`, and the command `update_gcs_ui_settings`. The bundle names 67 device
endpoints on 2.88 and 69 on 3.13.
