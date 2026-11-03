# Kohler Anthem Plus — **Zigbee lighting**: pairing investigation

> Everything about the HUB's lighting subsystem: the Zigbee coordinator, the pairing
> API, the **live-tested failure of a Philips Hue bulb on fw 2.88 and 3.13**, and the
> **Sengled bulb that joined on fw 3.13** (2026-10-06), **what the hub sends a colour bulb**
> (2026-10-08), and **a non-Sengled light that joined** (2026-10-20): the hub is not Sengled-only.
>
> Extends [`local_api.md`](local_api.md) §5, which documents the endpoints. This file
> documents what happens when you actually *use* them against real hardware.
>
> Tested 2026-08-15 against hub fw **2.88** with a Philips Hue bulb, and retried through the
> web UI on fw **3.13** on 2026-10-05 (§2d). One installation, one bulb brand — see
> [Limits of this result](#limits-of-this-result).

---

## ✅ 2026-10-20: the hub is not Sengled-only

An ESP32-C6 test device that presents itself as an ordinary Zigbee light, **not as a Sengled**, joined
the hub through its own web UI on fw 3.13, was saved into a group, and was switched from the
touchscreen. Its maker name was `ESPRESSIF`, then `Zigbee Anthema`; its maker code Espressif's
`0x131B`, not Sengled's `0x1160`; its address the chip's own Espressif one, not in Sengled's
`B0:CE:18` range. Five pairings that day, each changing one thing, were all accepted.

- **The QR's content does not matter.** On this hub's unsecured network the web UI needs a QR only to
  start the scan. It took a made-up address (`0123456789ABCDEF`) and plain text (`ZigbeeAnthema`) as
  readily as a real label. The scan opens joining to every device (a general permit-join), and the
  hub lists whatever new light joins in that window, so pair one light at a time.
- **After the save the hub reads three things**: Color Control `CurrentHue` (which decides colour or
  brightness only, below), Basic `ManufacturerName` and `ApplicationVersion`. It sent no Leave for
  any of the non-Sengled values.
- **So the "Sengled only" working conclusion of 2026-10-06 does not hold** (§4, *Limits*). Why the
  Philips Hue was refused is not known. It has not been retried since the network became
  unsecured, which is now the leading explanation, untested.

## ✅ 2026-10-06: a Sengled bulb joined

On fw **3.13** a **Sengled E11-N1EA** (Element Color Plus A19) joined the hub — the first bulb
ever seen on this coordinator. Its label QR has **no install code**:

```
B0CE18140007E473-[E11-N1EA]
```

That is the bulb's EUI64 and model, and nothing else, so the web UI files it as an
*unsecured* bulb (§3a). Zigbee certification lists the E11-N1EA as **Zigbee HA 1.2**, a
default-link-key bulb.

**It was paired through the hub's own web UI.** The "Unsecured bulbs" warning appeared and was
accepted, so the UI's scan sent `bulbs: []` (§3a). **An empty-list scan does open the network
to this bulb.** §3d read that branch correctly: in the unsecured case an empty list is the
intended payload, not a defect. The 2026-08-15 Hue runs also sent `[]`, so the payload is not
what failed them.

What the hub reports since (local API, read-only):

| Read | Before (2.88, 2026-08-15) | After |
|---|---|---|
| `connected_dev_info.zigbeeconnection` | `"secured"` | **`"unsecured"`** |
| `connected_dev_info.lightbridge` | `false` | **`true`** |
| `connected_dev_info.pairedlights` | `[]` | `["140007E473"]` |
| `get_connected_light_count` | `{"devices": 0}` | `{"devices": 1}` |
| `get_lightcard_info.groupA` | `connected: 0` | `connected: 1` |

`get_light_settings` now lists the bulb:

```json
{"deviceid": "0xCA0E", "devicename": "140007E473", "group": "A",
 "multicolor": true, "status": "Connected"}
```

- `deviceid` is the bulb's 16-bit **network** address, and it is what `identify_light_device`,
  `update_light` and `delete_light` take.
- The default `devicename` is the EUI64 without Sengled's `B0CE18` prefix.
- **The network mode is now `"unsecured"`.** Nothing in the web UI sets it (§3b, §3c); the hub
  sets it from how its bulbs joined — see
  [what sets the network mode](#secured-and-unsecured-what-sets-the-network-mode-2026-10-07).

**The touchscreen controls it live, and the cloud reports it.** The changes below were made
on the controller's touchscreen, which has the live per-group control the local API lacks
(see [Even on success](#even-on-success-local-control-does-not-follow)). `LIGHT_STS` arrives
over MQTT with a populated attribute per group:

```json
{"code": "LIGHT_STS", "name": "groupA", "component": "lightgroupA", "status": "ON",
 "state": {"colorinfo": {"color": "Red", "hue": "0", "saturation": "254"},
           "brightness": "100", "colortemperature": ""}}
```

Colours carry Zigbee hue and saturation (0–254): Red is hue 0, Orange is hue 18. The whites
carry a colour temperature in mireds instead, with hue and saturation empty: Neutral White is
250 (about 4000 K) and Warm White 380 (about 2600 K). Brightness is a percentage.

### The second bulb: a Zigbee 3.0 Sengled, paired from the API

Later the same evening a **Sengled E21-N13A** (Element Classic A19 2700K, **Zigbee 3.0**) was
paired by driving the API directly, in the web UI's order. Its label *does* carry an install
code (`Z:<EUI64>$I:<install code>%M:E21N13A`), but on a network that is already `"unsecured"`
the UI empties the secured list (§3b, `previousConnection`), so it was sent `bulbs: []` like
the first. It joined on the **first** status poll, 13 s after `zigbee_scan_init`.

With a bulb in the network the scan responses carry fields not seen before:

```json
{"devices": [{"device_name": "B0CE18140014AE51", "deviceid": "0x80ED",
              "devicename": "140014AE51", "mac_id": "B0CE18140014AE51", "state": "CONNECTED"}],
 "gateway_id": "F082C0FFFE56D518",
 "group_separation": {"groupA": ["0xCA0E"], "groupB": [], "groupC": []},
 "old_entries": [{"deviceid": "0xCA0E", "devicename": "140007E473", "entry_number": 1,
                  "mac_id": "B0CE18140007E473", "state": "CONNECTED"}],
 "removed_later": [], "reset": false}
```

- **`gateway_id` is the coordinator's own EUI64.** Its OUI `F0:82:C0` is registered to
  **Silicon Laboratories** — the first identification of the lighting card's radio (§4 had
  none).
- `old_entries` lists bulbs already paired; `devices` lists only new ones.
- The UI's sequence after a find is `zigbee_scan_stop`, then
  `save_light_settings {devices: [<scanned device> + selected: true, group], groupAicon,
  groupBicon, groupCicon}` — only the new bulbs, with each group's icon (`71` = Light). Here
  the save took **33 s** and returned `{"status": "true"}`; the bulb then appears in
  `get_light_settings` with `multicolor: false`.

### `multicolor` decides what the Konnect app offers

The hub records each bulb's capability as `multicolor` in `get_light_settings`, and the
Konnect app builds its light controls from it (observed 2026-10-07):

| Bulb | Kind | `multicolor` | Konnect app shows |
|---|---|---|---|
| Sengled E11-N1EA (group A) | RGB colour | `true` | a **colour picker** with the colour choices, plus brightness |
| Sengled E21-N13A (group B) | white only, fixed 2700 K | `false` | **brightness only** — no colour picker |

Nobody sets `multicolor`: the save request carries no such field, and on the unsecured path the
scan sends no QR code, so the hub cannot know the model. **It asks the bulb for its Color Control
`CurrentHue` (`0x0300`/`0x0000`) after the save, and the answer decides** (tested 2026-10-08):

| Bulb | Device type | Color Control | `CurrentHue` | `multicolor` |
|---|---|---|---|---|
| Sengled E11-N1EA | `0x0102` | hue/sat + xy + CT | answers | `true` |
| Sengled Z01-A19NAE26 (tunable white) | `0x0101` | CT only | `0x86` unsupported | `false` |
| Sengled E21-N13A | `0x0101` | none | — | `false` |
| test device, E11 copy, device type `0x0101` | `0x0101` | hue/sat + xy + CT | answers | `true` |
| test device, E11 copy without hue | `0x0102` | CT only | `0x86` unsupported | `false` |

After the save the hub reads `CurrentHue`, then Basic `ManufacturerName` and
`ApplicationVersion`, and nothing else: not `ModelIdentifier`, and not `ColorCapabilities`. The
device type makes no difference.

**There is no whites-only mode.** The Z01-A19NAE26 is a tunable-white bulb, and its group offers
no colour temperature on the touchscreen or in the Konnect app, only brightness. The whites
(Warm, Natural, Cool) come only with the colour picker.

### The hub follows the bulb's power, not only its own commands (2026-10-07)

The E21-N13A (group B) was switched at the wall, with no command from the touchscreen, app or
API, and `LIGHT_STS` followed each change. The touchscreen showed the same. Nothing else came
over MQTT in the window.

| `LIGHT_STS` (UTC) | group B | What was done |
|---|---|---|
| 05:38:53.6 | `ON` | power restored at the wall, after a long time off |
| 05:40:54.7 | `OFF` | power cut at the wall |
| 05:41:14.6 | `ON` | power restored at the wall |
| 05:41:34.4 | `OFF` | turned off on the touchscreen (bulb still powered) |

- **Power restored → `ON`.** The bulb comes back on at power-up and rejoins, and the hub picks
  that up without being asked.
- **Power cut → `OFF`, about a minute and a half later.** A bulb with no power sends nothing, so
  the hub works this out by itself. The delay was measured on 2026-10-08 with the test device
  described [below](#what-the-hub-does-with-a-colour-bulb-2026-10-0708), unplugged while group A
  was on (one run):

  | UTC | Event |
  |---|---|
  | 04:45:03.4 | the hub acknowledges the bulb's last On/Off report |
  | 04:45:11.9 | the bulb's last log line; it was unplugged before 04:45:19 |
  | 04:45:19.0 | the next report is due, and none comes |
  | 04:46:31.1 | `LIGHT_STS` group A `OFF` |

  That is 72–79 s after the power went, and 87.6 s after the last report the hub heard. The
  hub sends the bulb nothing in between: no read, no poll. So it is probably a timeout on the
  reports, which it configures at 1–20 s (see [Pairing and after](#pairing-and-after)). For
  the E21-N13A at the wall the evening before, the owner saw `OFF` about 20 s after the cut
  (by eye, not logged). That spread suggests the hub checks on a timer of its own, so the delay
  depends on where in that cycle the power goes. More runs would show it.
- **Back on the network in about a second, and no `LIGHT_STS` of its own.** On power-up the
  device rejoined with its old address 1.0–1.3 s after boot, without a scan. The hub at once
  sent it a ZDO Match_Desc_req for the IAS Zone cluster (`0x0500`), then acknowledged its first
  report about 20 s later. The device came back off, as the hub already had it, so nothing was
  published. Twice, with the same result.
- **A missing bulb is not an error.** Both `OFF` reports carry `errorstate` `"0"` and
  `errorcode` `"0"`, exactly like a commanded off. Neither the touchscreen nor the cloud tells
  "switched off" apart from "no power".

For a fake bulb, this means the hub does track the bulb's own state, so a device that reports
on/off should reach the touchscreen and the cloud. It also means the device has to stay
reachable: a fake bulb that drops off the network will show as off, not as an error.

### Secured and unsecured: what sets the network mode (2026-10-07)

Both bulbs were then removed and paired again from the API, reading
`connected_dev_info.zigbeeconnection` after each step:

| Step | Paired afterwards | Mode |
|---|---|---|
| Start | E11-N1EA (no install code); E21-N13A (paired with `bulbs: []`) | unsecured |
| `delete_light` the E11-N1EA | E21-N13A | unsecured |
| `delete_light` the E21-N13A | none | **secured**, `lightbridge: false`; group presets reset, icons cleared |
| E21-N13A scanned **with its full QR in `bulbs`**, saved to B | E21-N13A | **secured** |
| E11-N1EA scanned with `bulbs: []`, read *before* the save | both | **unsecured** |

**The mode is `"secured"` unless a paired bulb joined without an install code, and it goes back
when the last such bulb is removed.** The E21-N13A kept the network unsecured on its own at
first because it, too, had joined without its code. The flip happens during the scan, before
`save_light_settings`; whether at the empty-list `zigbee_scan_init` or at the join itself was
not separated.

- **The install-code path works.** With the QR in `bulbs`, `zigbee_scan_init` echoes the list
  back, and the bulb appeared on the second status poll, about 27 s in (13–14 s on the default
  key). The hub only says `"secured"`; which key the bulb used is not visible from the API.
- **The web UI follows the mode.** On a secured network it sends a `$I` QR in `bulbs`; once the
  network is unsecured, or an unsecured bulb is queued, it sends `bulbs: []` (§3b). So on an
  already-unsecured network even an install-code bulb joins without its code.
- **`delete_light` tells the bulb to leave.** It takes about 37 s, and both removed bulbs went
  back into pairing mode by themselves. Re-paired, each got the same network address as before
  (`0xCA0E`, `0x80ED`).
- **Timings:** `save_light_settings` 24–33 s; `zigbee_scan_status` about 10 s per call;
  `zigbee_scan_stop` about 4.6 s. The UI's spinners hide all of this.
- `reset: false` appears in scan replies to an empty `bulbs` list.

**What this changes below.** The Hue result (§2) stands, but its explanation narrows to one:
see §4.

---

## What the hub does with a colour bulb (2026-10-07/08)

A test device that presented itself as a Sengled E11-N1EA (same identity, clusters and colour
attributes as the real bulb) was paired into group A, and every frame the hub sent it was logged.
Everything below is from that capture and from the hub's `LIGHT_STS` over MQTT at the same time.

### The coordinator is not on channel 11

`get_lightcard_info` reports `"channel": 11` every time it is asked, and that is wrong for this
hub. An active scan of all sixteen channels during a `zigbee_scan_init` window found one network
whose beacons switched from permit-join 0 to 1 — on **channel 25**. The pairing above happened
there. The coordinator's node descriptor gives manufacturer code `0x1049` (**Silicon Labs**) and
server mask `0x2C41`. Channel 11 in this house is Zigbee2MQTT's. Whether `channel` means
something else, or is simply stale, is not known.

### Pairing and after

- After the join: NWK_addr, Active_EP, Simple_Desc (endpoint 1) and Node_Desc requests.
- After `save_light_settings --group A`:
  - **Add Group `0x000A`, name `"groupA"`** — so the groups are Zigbee groups. Group B is
    `0x000B` (observed 2026-10-09); C is presumably `0x000C`.
  - a group **Off**;
  - reads of Color Control `CurrentHue`, Basic `ManufacturerName` and `ApplicationVersion`;
  - **ZDO Bind** of the bulb's On/Off cluster to the coordinator, endpoint 1;
  - **Configure Reporting** for On/Off, minimum 1 s, maximum 20 s.
- **The hub takes those On/Off reports as the bulb's sign of life.** When the test device
  stopped sending them, every touchscreen action showed in `LIGHT_STS` as `ON` and then, 0.2–0.4 s
  later, `OFF`. With reports flowing it stays `ON`.
- The Konnect app then offers group A's brightness and colours when building a favourite.

### Every command is a group broadcast

The hub never addresses the bulb directly: all light commands go to the group (`0x000A` for A),
so no bulb acknowledges them. `LIGHT_STS` is published 0.1–0.3 s before each Zigbee command.

| Touchscreen | ZCL command | Values |
|---|---|---|
| On | Level `0x04` MoveToLevelWithOnOff — not OnOff On | level 254, transition = the group's dimming speed (below) |
| Off | OnOff `0x00` Off | — |
| Brightness | Level `0x04` MoveToLevelWithOnOff | 254, 210, 180, 150, 120, 90, 60, 30, 15, 2; transition = the group's dimming speed (below) |
| Warm White | Color `0x0A` MoveToColorTemperature | 380 mireds (2632 K) |
| Natural White (`"Neutral White"` in `LIGHT_STS`) | Color `0x0A` | 250 mireds (4000 K) |
| Cool White | Color `0x0A` | 145 mireds (6897 K) — below the E11-N1EA's 154-mired limit |
| Red | Color `0x06` MoveToHueAndSaturation | hue 0, saturation 254 |
| Orange | Color `0x06` | hue 18 |
| Yellow | Color `0x06` | hue 36 |
| Green | Color `0x06` | hue 84 |
| Light Blue | Color `0x06` | hue 138, **saturation 107** |
| Blue | Color `0x06` | hue 169 |
| Purple | Color `0x06` | hue 195 |
| Pink | Color `0x06` | hue 245, **saturation 235** (`LIGHT_STS` says hue 218) |

Colour and white commands use a 0.1 s transition and carry no brightness. Hue is ZCL's 0–254 for
0–360°. Each colour's adjustment bar moves the hue toward the next colour up the list at full
saturation — values seen: Pink 236/229/222, Purple 215/205, Blue 183/174, Light Blue 158/148/143,
Green 105/100/90, Yellow 52, Orange 16, Red 4.

**Dimming speed** (2026-10-28). The hub's web UI sets a dimming speed for each group: Slow, Medium or
Fast (`dimmingspeed` in `update_lighting_settings`, see [the local API](local_api.md)). It is the
transition time the hub puts in its MoveToLevelWithOnOff commands:

| Dimming speed | Transition |
|---|---|
| Fast | `0x0005` (0.5 s) |
| Medium | `0x000F` (1.5 s) |
| Slow | `0x001E` (3.0 s) |

It only shows when the brightness changes. The On carries it too, but the light comes back at the
level it already holds, so on and off look instant; Off is a plain OnOff Off with no transition.
Colour and white changes are instant whatever the setting (0.1 s, `0x0001`). A brightness changed
while the group is off is held until the On, so that On does fade from the old level to the new one.

**A device that turns itself off during that transition can be turned back on** (2026-10-29). A Zigbee
Anthema board that switched its light off 0.1–0.35 s after the hub's On, inside a Fast or Medium transition,
was on again moments later. The hub sent nothing more, so the touchscreen's tile stayed lit. This was seen on
Zigbee Anthema boards only; other devices may behave differently. A device should therefore wait out the
longest transition, 3.0 s (Slow), before it switches itself off after an On.

**The touchscreen waits before it sends.** An On or a setting change reaches the Zigbee network about
2 s after the tap, and a run of taps is sent as one command about 2 s after the last of them. An Off
is quicker: about 1 s. Once the command is sent, bulbs react at once. This is the touchscreen's own behaviour, observed by eye; the
network only shows when the command goes out, not when the screen was tapped.

The brightness percentages in `LIGHT_STS` are not linear in the Zigbee level. Seen: 100 % → 254,
60 % → 120, 50 % → 90, 40 % → 60, 30 % → 30, 20 % → 15, 10 % → 2. The touchscreen's ten brightness
steps are the ten levels in the table above, so 90, 80 and 70 % are presumably 210, 180 and 150.

### Changing a group's settings on the touchscreen (2026-10-09)

Every setting is made the same way: Settings → scroll to the group → + / − for brightness → tap
below for colour → left / right to step through the colours and whites. The touchscreen has an
input timeout, so changes cannot be made quickly. A test device in group B logged every frame:

- **A colour or white chosen while the group is off is sent at once.** `LIGHT_STS` keeps the group
  `OFF` with the new colour, and the bulb gets the colour command but stays off.
- **A brightness chosen while the group is off is not sent.** `LIGHT_STS` shows it, and the level
  goes out with the next On (`MoveToLevelWithOnOff`).
- **A change made soon after the group went off turns it on.** Every Settings change made 9–18 s
  after the group went off (seven of seven) turned it on: `LIGHT_STS` `ON`, then `MoveToLevelWithOnOff`,
  and for a colour the colour command 1.4–1.9 s later. The touchscreen then leaves Settings for the
  light page. Changes made 21 s or more after it went off (twelve) did not. So the window is about
  20 s, probably the touchscreen still treating the group as on.
- **Turning a group on by choosing a colour sends the On first, then the colour 1.4 s later.**
- **A bulb's own Off report reaches `LIGHT_STS` in about 1–2 s** (1.1–2.1 s, eleven times).
- **The Konnect app's all off turns off only lights that a favourite turned on** (owner, by
  observation). A group turned on from its light page is left on.

### Three Sengled bulbs, as they present on the network

Read from each bulb directly (descriptors, attribute discovery, reads):

| | E11-N1EA (colour) | E21-N13A (white, 2700 K) | Z01-A19NAE26 (tunable white) |
|---|---|---|---|
| Zigbee | HA 1.2 (server mask `0x0000`) | 3.0 (`0x2C00`) | HA 1.2 (`0x0000`) |
| Install code | none | yes | none (label QR is the MAC only) |
| Endpoint 1 device | `0x0102` Color Dimmable Light | `0x0101` Dimmable Light | `0x0101` Dimmable Light |
| Color Control | hue/sat + xy + CT (`0x19`), 154–500 mireds, 4 primaries | — | CT only (`0x10`), 153–370 mireds |
| Other server clusters | Basic, Identify, Groups, Scenes, On/Off, Level, Metering, Diagnostics, `FC03`, `FC04` | same set without Color, with `FC01`, `FC02`, `FC11` | same set without manufacturer clusters |
| Basic | `sengled` / `E11-N1EA`, ZCL 1 | `sengled` / `E21-N13A`, ZCL 3 | `sengled` / `Z01-A19NAE26`, ZCL 1, power source unknown |

All three: manufacturer code `0x1160`, end device, MAC capability `0x8C` (mains, receiver on),
OTA client. After joining, each broadcasts a 180 s Mgmt_Permit_Joining request.

## ❌ Bottom line (2026-08-15, Philips Hue)

**A Philips Hue Zigbee 3.0 bulb could not be joined to the hub's Zigbee coordinator,
under conditions where every failure mode on our side had been eliminated.** The same
bulb, factory-reset and sitting beside the hub, joined Zigbee2MQTT in **13 seconds**
while the hub's own pairing window was still open.

The bulb is not the problem. The hub's coordinator simply never admits it.

**What is proven:** the join does not happen, and the cause is not the documented web-UI
bug, not the payload shape, not the radio being off, not the join window being too short,
not the bulb's reset state, not range, and not a competing coordinator stealing it.

**What is NOT proven:** *why*. The local API exposes no error surface whatsoever
(§6), so "the coordinator never opened permit-join" and "the coordinator rejected the
bulb" are indistinguishable from outside. A firmware guard is the owner's working
hypothesis and is consistent with everything observed, but it is **not established** —
see [What would actually settle it](#7-what-would-actually-settle-it).

---

## 1. The system under test

| Item | Value |
|---|---|
| Hub | fw **2.88**, `http://<HUB_IP>/web/api/v1/device/` |
| Coordinator | System Controller's **lighting card** — `get_lightcard_info` → `channel: 11`, `status: "Connected"`, `errorCode: null` (the radio itself turned out to be on channel 25 — see [What the hub does with a colour bulb](#what-the-hub-does-with-a-colour-bulb-2026-10-0708)) |
| Not a bridge | `connected_dev_info.lightbridge: false` — there is no separate Hue-style bridge |
| Network mode | `connected_dev_info.zigbeeconnection: **"secured"**` |
| Joined bulbs | `pairedlights: []`, `get_connected_light_count → {"devices": 0}` — **zero, throughout** |
| Groups | A / B / C, all `{connected: 0, disconnected: 0}`; **12 bulbs max** |
| Test bulb | Philips/Signify **LTA008** (`9290022267A`, "Hue white ambiance E27 with Bluetooth"), EUI64 `0x001788010daad238` |

**⚠️ The Zigbee radio had switched itself off.** At the start of this session
`get_zigbee_status → {"status":"false"}` and `get_hub_settings.zigbeeEnabled → false`,
even though the 2026-08-10 local-probing notes (a private handoff, since folded into
[`local_api.md`](local_api.md)) recorded it as enabled on 2026-08-10. Something turned it back off in between — plausibly
the controller reboots, caused by a faulty smart outlet on its power supply, which were
frequent in that window. **Always check the radio state before concluding anything about pairing**; it was
re-enabled here with `toggle_zigbee` (which is a *toggle*, not a set — read the state
first).

---

## 2. The two controlled experiments

Both used the same bulb, with the hub's scan driven directly via
[`zigbee_pair.py`](#tooling--how-to-reproduce-this) rather than the web UI.

### 2a. Experiment 1 — touchlink reset

| Time | Event |
|---|---|
| 10:15:28 | Zigbee2MQTT touchlink: `Reset to factory new '0x001788010daad238'`, `status: ok` |
| — | Kohler scan run, bulb beside the hub, **Z2M permit-join closed** → no join |
| 10:30:22 | Z2M permit-join opened (254 s) |
| 10:32:47 | Bulb `device_announce` to Z2M |
| 10:32:50 | `Successfully interviewed … device has successfully been paired` |

### 2b. Experiment 2 — Hue app Bluetooth reset ⭐

The stronger of the two: the reset used the Hue app over **Bluetooth**, so neither Zigbee
coordinator was involved in it at all.

| Time | Kohler hub | Zigbee2MQTT |
|---|---|---|
| 11:00:40 | `zigbee_scan_init` — window **open** | permit-join **closed** |
| 11:00:43 – 11:06:19 | open continuously, re-armed ×6, 24 polls, all `devices: []` | closed |
| | **← 5.5 minutes, Kohler the only open network, no join** | |
| 11:06:19 | **still open** | permit-join **opened** |
| **11:06:32** | **still open**, `devices: []` | **bulb announces — 13 s later** |
| 11:06:34 | `devices: []` | **paired** |
| 11:08:24 | 29th poll, `devices: []` | — |
| 11:08:43 | `scan_stop`, `pairedlights: []` | — |

Two features make this decisive:

1. **For 5.5 minutes the hub's window was the only one open** — bulb factory-fresh,
   actively searching, physically beside the hub — and nothing joined.
2. **From 11:06:19 to 11:06:32 both windows were open simultaneously**, and the bulb chose
   Z2M within 13 seconds. Its network address changed `61928 → 50544`, confirming a genuine
   fresh join rather than a cached reconnect.

### 2c. What these rule out

| Hypothesis | Eliminated by |
|---|---|
| The fw 2.88 web-UI bug (§5.6) | Bypassed entirely — API driven directly |
| Wrong `bulbs` payload shape | All three tested: `[]`, `["001788010daad238"]`, `["0x001788010daad238"]` |
| Zigbee radio off | Verified `true` before each run |
| Join window too short | 8 minutes, `scan_init` re-armed every 60 s |
| Bulb not actually reset | Disproved — it joined Z2M seconds later, twice |
| Bulb out of range | It reached Z2M's mesh *from beside the Kohler hub* |
| Z2M stealing the bulb | Its permit-join was **closed** for the first 5.5 minutes |

### 2d. Retest through the web UI on fw 3.13 (2026-10-05)

After the hub moved to fw **3.13**, a factory-reset Philips Hue bulb was taken through the
web UI's own unsecured path, accepting the risk prompt, **three separate times**. The hub
never found it, and the UI gave up after about 10 minutes each time. The same bulb joined
Zigbee2MQTT at once.

This adds a firmware, not a payload: the UI's unsecured path sends `bulbs: []` (§3a), which
§2c already covers on 2.88. The 3.13 bundle's pairing code is unchanged
([`local_api.md`](local_api.md) §5.6).

---

## 3. Live JS bundle analysis (fw 2.88)

Pulled from the running hub: `/web/main.3d1b487f7045d010.js`, 4,932,796 bytes.

### 3a. §5.6's bug is real and unchanged in shipping code

Confirmed verbatim — the scan loop hardcodes the **secured** list on both calls:

```js
for (let i = 0; i < 9; i++) {
  let r = { req_command: "zigbee_scan_status", bulbs: t.detectedBulbs, initcall: "false" };
  if (0 == i) r = { req_command: "zigbee_scan_init", bulbs: t.detectedBulbs, initcall: "true" };
  const p = yield t.zigbeeService.scanLighting(r).toPromise();
  t.scannedData = p.devices;
}
```

…while the caller empties that same list whenever unsecured bulbs are queued:

```js
this.unscuredBulbs.length > 0 && (this.detectedBulbs = []);
this.executeApiSequentially();
```

### 3b. ⭐ The "accept the risk" prompt is **purely client-side**

This is new, and it closes a question the earlier session left open. The dialog is opened
by `pairingscreen()`:

```js
pairingscreen(t) {
  this.unscuredBulbs.length > 0
    ? this.dialog.open(Xdt, {...}).afterClosed().subscribe(i => {
        this.dialog.closeAll();
        "y" == i.data && (t.next(), this.title = "Pair",
                          this.titletext = "Set Lightning Device Into Pairing Mode and Scan");
        "n" == i.data && (this.unscuredBulbs = []);
      })
    : (this.title = "Pair", this.titletext = "Turn ON Zigbee Lights",
       "unsecured" === this.previousConnection && (this.detectedBulbs = []), t.next());
}
```

Accepting the risk calls `t.next()` and changes a title. **It makes no API call.** So
nothing the user does in that dialog can flip the network from `"secured"` to
`"unsecured"` — the transition, if it exists, is entirely hub-side.

### 3c. There is no security-mode command at all

All **61** `req_command` strings in the bundle were enumerated. **None** changes Zigbee
security mode. The complete Zigbee set is only:

```
zigbee_scan_init   zigbee_scan_status   zigbee_scan_stop   toggle_zigbee   ble_on
```

Also found: **`update_gcs_ui_settings`**, which is missing from
[`local_api.md`](local_api.md) §8's inventory.

### 3d. The warning text argues *against* an install-code-only coordinator

```
UNSECURED BULBS
Adding unsecured Zigbee light bulbs can compromise the network's security.
To continue with the pairing process, please accept the associated risk when
prompted or remove the bulb(s) from your setup.
```

A warning phrased this way only makes sense if unsecured bulbs *can* join. The UI also
carries a full `previousConnection === "unsecured"` branch whose heading is **"Turn ON
Zigbee Lights"** and which sends `bulbs: []` — i.e. in unsecured mode an **empty list is
the intended payload**, not a degenerate one. That variant was tested and also failed.

### 3e. Undocumented response fields

`zigbee_scan_init` / `zigbee_scan_status` return fields not in §5.2:

| `bulbs` sent | Response |
|---|---|
| `[]` | `{"devices":[], "old_entries":[], "removed_later":[]}` |
| `["001788010daad238"]` | `{"bulbs":[…], "devices":[], "old_entries":[], "removed_later":[], "reset": false}` |

A non-empty list is **echoed back** and gains a `reset` field, so the hub does register the
identifier — the request is not being discarded. `old_entries` and `removed_later` are
always empty here and their meaning is unknown.

---

## 4. ⚠️ "Hue is the wrong kind of bulb" is not a coherent theory

Worth stating plainly, because it is the intuitive explanation and it does not hold up.

- **Hue is standard Zigbee.** Modern Hue bulbs, including this LTA008, are **Zigbee 3.0**,
  which merged the old ZLL and Zigbee-HA profiles in 2016. The bulb joined Zigbee2MQTT — a
  generic stack — in ~2 seconds, twice. Its Z2M definition exposes ordinary ZCL clusters:
  on/off `0x0006`, level `0x0008`, colour temp `0x0300`. The only Philips-specific item is
  an **opt-in, off-by-default** option Z2M describes as using "a Philips-specific protocol
  *instead of* standard Zigbee commands".
- **Kohler names Sengled but no model**, and whether a given Sengled bulb carries an install
  code is unknown. Sengled uses both kinds of label: its own app (Sengled Home 2.8.3) parses
  an install-code QR, `Z:<EUI64>$I:<install code>%M:<product code>`, and also a plain one,
  `[<model>] <EUI64>`, with no install code. Zigbee certification records put Sengled's older
  lines (`Z01-*`, most `E11-*`, `E12-*`) at **Zigbee HA 1.2** and the later `E21-*` line at
  **Zigbee 3.0**. Zigbee 3.0 allows an install code but does not require one on the label, so
  only reading a real bulb's QR settles it. *Since tested (2026-10-06): an E11-N1EA's label has
  no install code and an E21-N13A's has one; both joined without it.*
- **Coordinator silicon is irrelevant.** Whatever chip the lighting card uses (before a bulb was
  paired the API exposed only `zigbee.firmware: "1.31"` and node name `gcs_zigbee`; the scan's
  `gateway_id` has since shown a Silicon Labs radio, see the top of this file), Zigbee certification exists so certified devices interoperate. What gates a
  join is *firmware policy*: whether permit-join is truly opened, Trust Center install-code
  policy, and any vendor whitelist.

**Two Sengleds have now joined where the Hue did not** (2026-10-06, see the top of this file):
an E11-N1EA (Zigbee HA 1.2) and an E21-N13A (Zigbee 3.0), both on the first attempt, both
through the unsecured path with `bulbs: []`.

| Candidate | Status |
|---|---|
| The Zigbee 3.0 join procedure (a 3.0 bulb asks to replace the default link key after joining) | **Ruled out** — the E21-N13A is Zigbee 3.0 and joined |
| The payload or the path | **Ruled out** — the same `[]` on the same path failed the Hue and admitted both Sengleds |
| The network mode | **Unlikely** — the 2026-10-05 Hue attempt took the same UI path, warning accepted, as the E11-N1EA that joined; the Hue was refused and the mode did not change |
| **An identity whitelist in Kohler's firmware** — the `B0:CE:18` OUI, manufacturer code `0x1160`, or the model | ~~**The working conclusion** (owner, 2026-10-06): the hub admits Sengled bulbs only~~ **Ruled out 2026-10-20**: a light with none of them joined (see the top of this file) |

Strictly, the Hue has not been retried since the network became `"unsecured"`. With the
whitelist ruled out, that is the leading explanation, untested.

**The corollary below did not hold on 3.13.** *If* a Sengled QR decodes without `$I`, it lands
in `unscuredBulbs` and hits the §3a bug, which suggested Kohler's own supported brand could not
be added through the web UI. A Sengled with no `$I` did join on 3.13.

---

## 5. Zigbee join stages — why the failure is ambiguous

A join has three stages, and failure at any of them yields an identical empty result:

1. **Beacon.** The bulb broadcasts a beacon request per channel; coordinators reply with a
   beacon carrying a *permit-joining* flag. The bulb only proceeds where it is true.
2. **Association.** If permitted, it associates and is assigned a 16-bit network address.
3. **Trust Center key transport.** The network key is sent, encrypted under either the
   default link key (`ZigBeeAlliance09`) or an install-code-derived key. **Install-code
   policy and whitelists bite here.**

Failing at stage 1 means the hub never saw the bulb at all. Failing at stage 3 means it saw
it, addressed it, and dropped it. From the API both are `devices: []`.

One weak signal: hub HTTP latency roughly **doubled** during an active scan (~8 s idle
→ ~15–20 s per poll cycle), suggesting the coordinator is tasked with *something* by
`zigbee_scan_init`. Suggestive only — not proof that permit-join opens.

---

## 6. ❌ There is no error surface — all diagnostics exhausted

| Surface | Result |
|---|---|
| `zigbee_scan_status` | **No error field exists** — only `devices`, `old_entries`, `removed_later`, `reset` |
| `get_lightcard_info.errorCode` | `null` throughout, including immediately after each failed attempt |
| `get_error_log` | **Times out.** Hangs and never responds — tested at 12 s, 90 s and **170 s**, on both `{"req_command":"get_error_log"}` and `{…,"data":{}}`. Effectively dead on fw 2.88, despite §8 listing it as a diagnostic |
| `get_error_log` as a GET | Returns HTML — SPA catch-all, not a real route |
| Port 9000 internal backend | Localhost-only, unreachable from the LAN |

**No hub-side visibility into the radio layer exists.** This is the single biggest obstacle
to progressing further.

---

## 7. What would actually settle it

| Test | Cost | Answers |
|---|---|---|
| **A genuine Sengled bulb** (Kohler names no model) | ~$10–15 | *Whether local pairing can ever work.* Joins → firmware whitelist, and Hue is simply out. Fails too → the pairing path is broken/gated on fw 2.88 and no bulb will join locally |
| **Zigbee sniffer on the coordinator's channel** (25 here, not the 11 the API reports; spare CC2531/CC2652 + Wireshark) | ~$10–20 | *Why.* Does the hub's beacon advertise permit-join after `scan_init` (stage 1)? Does the bulb send an association request and does the hub ACK it (stage 2)? Does a transport-key follow (stage 3)? Also reveals the coordinator's EUI64, hence its module vendor |

The Sengled is the cheaper and more directly useful of the two. **Note the sniffer must be a
*second* radio** — an in-use coordinator cannot sniff.

---

## 8. ⚠️ Operational trap: touchlink can freeze your whole Zigbee network

Discovered the hard way during this session. **Touchlink switches the coordinator's radio
into InterPAN mode** — raw, unencrypted, cross-network frames on endpoint 254 / cluster
`0x1000`, hopping channel to channel. While in that mode the radio **cannot carry normal
network traffic**, by design.

A healthy sweep ends with `Restore InterPAN channel` and releases the lock. If it is
interrupted, the restore never runs and two locks stay held in zigbee-herdsman:

```
Touchlink operation already in progress    (Touchlink.lock)
Cannot execute command, in Inter-PAN mode  (ZStackAdapter.checkInterpanLock)
```

Zigbee2MQTT then rejects **every** command — including `permit_join`, the one needed here —
and the entire Zigbee network is frozen until cleared. Observed: 83 InterPAN failures in one
log. **Restarting Zigbee2MQTT clears it**; if it survives that, reboot the coordinator
itself (a network coordinator over TCP holds radio state independently of Z2M).

**Prefer a non-touchlink reset.** Z2M's plain **Remove** (not *Force remove* — that only
deletes the database row and leaves the bulb bound) sends an ordinary in-network leave
request, factory-resetting the bulb without ever entering InterPAN mode. The Hue app's
Bluetooth reset is better still: it touches no Zigbee coordinator at all.

**Also note:** this house's Zigbee2MQTT runs on **channel 11**, which is what the hub's API
reports for its own coordinator — but the coordinator was found on **channel 25** on
2026-10-07 (see [What the hub does with a colour bulb](#what-the-hub-does-with-a-colour-bulb-2026-10-0708)).
A freshly reset bulb scans every channel, so the Z2M mesh is still a rival for its attention:
keep Z2M's permit-join **closed** during any Kohler pairing attempt.

---

## Tooling — how to reproduce this

The script used here (`kohler-work/zigbee_pair.py`) was **shredded after the session**, along
with the PIN file it read, because it held a working path to the hub's authenticated API.
Rebuilding it is short — the login is the stdlib recipe in [`local_api.md`](local_api.md) §2,
and the scan is three calls on top of it:

```python
cmd(tok, "zigbee_scan_init",   bulbs=["001788010daad238"], initcall="true")
cmd(tok, "zigbee_scan_status", bulbs=["001788010daad238"], initcall="false")   # poll
cmd(tok, "zigbee_scan_stop")
```

Four things the throwaway version got right and a rebuild should keep:

- **Never take the PIN through a chat window.** Read it from a file the owner writes from
  their own terminal, or from an environment variable — the convention `fresh_token.sh` uses.
- **`zigbee_scan_init` is mutating** — it opens permit-join on the coordinator. Always issue
  `zigbee_scan_stop` in a `finally`. A killed process skips that, so send it manually
  afterwards.
- **Re-issue `zigbee_scan_init` every ~60 s** on runs longer than a couple of minutes. A
  single init may let the join window lapse silently, which is a failure mode
  indistinguishable from a rejected bulb.
- **Timestamp every poll.** The entire conclusion in §2b rests on aligning the hub's log
  against Zigbee2MQTT's to the second.

Check the radio first (`get_zigbee_status`, `get_hub_settings.zigbeeEnabled`) — see §1's
warning — and remember `toggle_zigbee` is a *toggle*, not a set.

---

## Limits of this result

- **One hub, one bulb brand, one installation.** The controlled experiments ran on fw 2.88;
  on 3.13 only the web UI's own path was retried (§2d). Nothing here has been reproduced on
  other hardware.
- **Not Sengled-only (2026-10-20).** A Philips Hue (Zigbee 3.0) never joined; two Sengleds, one HA 1.2
  and one Zigbee 3.0, did on 3.13, and so did a non-Sengled ESP32-C6 light. No other commercial
  brand has been tried since the network became unsecured.
- **"Firmware guarded" is a hypothesis, not a finding**, and since 2026-10-20 a weak one: no
  identity check was found. It fits the evidence and the owner
  reports no known case of anyone adding third-party lighting to this product, but §6 means
  we cannot see the coordinator's decision, so no mechanism has been demonstrated.
- **The 2.72-era behaviour is unknown.** `nclpl/anthem_shower` was built against fw 2.72;
  whether pairing worked there has not been checked.

## Even on success, local control does not follow

Per [`local_api.md`](local_api.md) §5: on fw 2.88 `update_lighting_settings` is **scene/preset
config**, not live per-bulb control. There is no "bulb on/off/dim now" command in the local
API. A paired bulb becomes part of group A/B/C and only lights when a favourite or experience
runs — and those are triggered **cloud-side**. Pairing a bulb locally would not yield locally
controllable lights.
