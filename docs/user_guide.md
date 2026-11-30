<p align="center">
  <img src="../protected-assets/project/banner-mark.png" width="150" alt="Kohler Anthem Plus">
</p>

<h1 align="center">Kohler Anthem Plus</h1>

<p align="center">
  Home Assistant integration for <b>Kohler Digital Anthem</b> and <b>Anthem+</b> shower systems.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Home%20Assistant-2025.11%2B-41BDF5" alt="Home Assistant 2025.11 or later">
  <img src="https://img.shields.io/badge/source%20code-MIT-green" alt="Source code: MIT">
</p>

<p align="center">
  <sub>Unofficial. Not affiliated with or endorsed by Kohler.</sub>
</p>

<p align="center">
  <sub>The full guide. For the short overview, see the <a href="../README.md">README</a>.</sub>
</p>

---

## Contents

**Start here**

- [What it does](#what-it-does)
- [Requirements](#requirements)
- [Install](#install)
- [Setup](#setup)

**Using it**

- [The two products](#the-two-products)
- [Entities](#entities)
- [Using both together](#using-both-together)
- [Services](#services)
- [Features in detail](#features-in-detail)
- [Automation examples](#automation-examples)

**When something is wrong**

- [Troubleshooting](#troubleshooting)
- [Known limitations](#known-limitations)
- [Tested against](#tested-against)
- [Contributing](#contributing)

**More**

- [How it works](#how-it-works)
- [Documentation](#documentation)
- [Prior art](#prior-art)
- [License and trademarks](#license-and-trademarks)

---

## What it does

It puts your Kohler shower in Home Assistant. You can turn outlets on and off, set the
temperature, start a favourite, and see what the shower is doing.

- **Both products.** It works with the Anthem valve, the Anthem Plus controller, or both.
- **Live.** Change something at the touchscreen or in the Konnect app and Home Assistant shows
  it within seconds. Nothing is checked on a timer.
- **Per-outlet control.** Every outlet on the valve is a switch, and every zone has a
  temperature.
- **Favourites.** The valve's and the controller's favourites are both dropdowns.
- **Custom shower.** One action for automations that sets the outlets and the temperature
  together.
- **Warm-up.** Kohler's pre-heat, as a dropdown.
- **Endless Shower.** Turns the shower back on when the valve reaches its time limit.
- **Water usage.** One switch adds your water to the Energy dashboard, with your whole history.
- **Music, steam and lights.** On Anthem Plus, each shows as a sensor.

Control goes through Kohler's cloud, so the shower needs internet access to be controlled from
Home Assistant.

## Requirements

- Home Assistant **2025.11** or later.
- A Kohler Konnect account, with the shower already set up in the Konnect app.
- Internet access. If Kohler's cloud is unreachable, nothing here can turn the shower on or off.
  It still works at the touchscreen.

The only Python dependency is `paho-mqtt`. It is installed automatically.

## Install

### Marketplace (Home Assistant 2026.11 or newer)

1. Open **Settings**, then **Marketplace**, and search for **Kohler Anthem Plus**.
2. Select **Install**.
3. Restart Home Assistant.

If it does not appear, open the ⋮ menu and choose **Custom repositories**. Paste
`https://github.com/frozenmartini/kohler-anthem-plus` and choose the type **Integration**. You
will be asked to connect GitHub first.

### HACS (Home Assistant before 2026.11)

1. Open HACS and search for **Kohler Anthem Plus**.
2. Download it.
3. Restart Home Assistant.

If it does not appear, open the ⋮ menu in HACS, choose **Custom repositories**, and add this
repository with the type **Integration**.

### Manually

Copy the repository's `custom_components/kohler_anthem_plus/` directory into the same path in
your Home Assistant configuration directory, then restart Home Assistant. The folder name must
stay exactly `kohler_anthem_plus`.

## Setup

1. Open **Settings**, then **Devices & Services**.
2. Select **Add Integration** and search for **Kohler Anthem Plus**.
3. Sign in with your Konnect username and password.

That is usually all. The integration reads your account, works out which hardware you have, and
builds the devices for you.

- **Your password is not stored.** It is exchanged for a token.
- **Units follow your Konnect account.** To change them, change them in the Konnect app.
- **You may be asked for your valve model.** This happens only when the integration cannot tell
  it from your account. K-28212 is pre-selected.
- **There is no Configure dialog.** Every setting you can change later is an entity on the device
  page, so automations and dashboards can reach it too.

### Diagnostics

Every device page and the integration card have a **Download diagnostics** button. It gives you
one JSON file that describes your whole installation: the model and outlets it detected, what
each device reports, and the configured limits.

- Your credentials and account identity are removed.
- Kohler's device ids stay in. They tell one device from another in the report, and they open
  nothing on their own.
- On an Anthem Plus controller, the file also shows each zone's outlet count, the firmware of
  each zone's valve, and the valve models it detected. That is how a two-valve house is told
  from a one-valve one.

If your hardware is anything other than a K-28212, this file is the most useful thing you can
attach to an issue.

## The two products

Kohler sells two products under the Anthem name. Your account can have either one, or both.

| | **Anthem** (the valve) | **Anthem Plus** (the controller) |
|---|---|---|
| What it is | The digital valve, with Wi-Fi built in | A System Controller that sits in front of the valve |
| What it adds | | Music (with the K-30319 amplifier), lights, steam, a second valve |
| What you can control | Any outlet and any temperature, at any time | The default shower and your favourites |
| Name in the code and docs | `GCS` | `HUB` |

Each one becomes its own device in Home Assistant: **Anthem Valve** and **Anthem Plus**.

### Valve models

One Anthem valve has up to two zones, and each zone has up to three outlets.

| Model | Outlets | Zone 1 | Zone 2 |
|---|---|---|---|
| K-28209 | 2 | 2 | None |
| K-28210 | 3 | 3 | None |
| K-28211 | 4 | 2 | 2 |
| K-28212 | 6 | 3 | 3 |

A valve that does not match one of these four still works. You get a usable device, not an
error.

> ⚠️ **Only the digital Anthem is supported.** Kohler also sells a mechanical Anthem under the
> same name. It has no network connection, so there is nothing to talk to.

### More than one valve or controller

If your account has several, for example one per bathroom, each one gets its own device with
its own entities, favourites and settings.

- The devices are named after the name you gave them in the Konnect app, such as
  **Anthem Valve Master Bath** or **Anthem Plus Guest Bath**.
- With only one valve or controller, the device is plainly **Anthem Valve** or **Anthem Plus**.
- The `custom_shower` and `send_valve_hex` actions show a **Valve** field so you can say which
  valve you mean. With one valve, the field is not shown.

## Entities

The entity ids in this guide assume the default device names, **Anthem Valve** and
**Anthem Plus**. If you rename a device, or have several, the ids change with the name:
`switch.anthem_valve_shower` becomes `switch.anthem_valve_master_bath_shower`.

### Anthem valve

| Entity | Type | What it does |
|---|---|---|
| `Shower` | switch | Turns the shower on and off. On starts your default shower |
| `Zone N Outlet M` | switch | One per outlet |
| `Zone N Temperature` | number | The temperature for that zone, in your account's unit |
| `Favourite` | select | The favourites stored on the valve |
| `Warmup` | select | Off, All outlets, or Selected outlets |
| `Endless Shower` | switch | Turns the shower back on when the valve reaches its time limit |
| `Status` | sensor | `Water Running`, `Paused`, `Warming Up` or `Idle` |
| `At Temperature` | binary sensor | Whether the water has reached the temperature you set |
| `Water usage` | switch | Off by default. Adds your water to the Energy dashboard. See [Water usage](#water-usage) |

About the `Shower` switch:

- The default shower is the outlets, temperature and flow you saved as the valve's defaults, at
  the Anthem touchscreen or in the Konnect app. It is the same shower as Simple Start in the app.
- The switch only reads those defaults. It never changes them.
- If the valve has no default saved, or it has not been read yet, the switch says the valve is
  not ready and sends nothing.
- The only time limit is the valve's own **Max Shower Duration**.

### Anthem+ controller

| Entity | Type | What it does |
|---|---|---|
| `Shower` | switch | Turns the shower on and off. On opens the controller's own default outlets |
| `System` | switch | On while anything is on: water, music, steam or lights. Turn it off to stop all of them |
| `Favourite` | select | The favourites stored on the controller |
| `Status` | sensor | `Water Running`, `Warming Up` or `Idle` |
| `Zone N Temperature` | sensor | The temperature the zone is set to. Read-only |
| `Zone N Outlet M` | binary sensor | Whether that outlet is on. Read-only |
| `Music`, `Steam` | binary sensor | Whether each is on. Read-only |
| `Light group A`, `B`, `C` | binary sensor | Whether each light group is on. Read-only. See [Light groups](#light-groups) |
| `Water usage` | switch | Off by default. Adds your water to the Energy dashboard. See [Water usage](#water-usage) |

### Each device has its own defaults and favourites

If you have both products, this is the part that surprises people. The valve and the controller
do not share settings. Each one keeps its own.

- **Default shower.** Press the dial on the Anthem touchscreen and the valve's default outlets
  open. Press the dial on the Anthem Plus touchscreen and the controller's default outlets open.
  They can be different showers. Each `Shower` switch in Home Assistant does what its own
  device's dial does.
- **Favourites.** Valve favourites are stored on the valve, and controller favourites on the
  controller. So the two touchscreens show different lists, and so do the two `Favourite`
  dropdowns.
- **Music, lights and steam.** Only a controller favourite can include them.

You create defaults and favourites in the Konnect app or at the touchscreen. This integration
starts them. It does not create or change them.

### Two valves on the Anthem+ controller

The controller has two zones, and each zone can have up to six outlets.

- **With one valve,** the ports are split in half. Ports 1 to 3 are zone 1 and ports 4 to 6 are
  zone 2.
- **With two valves,** each valve is a whole zone. The first valve is zone 1 and the second is
  zone 2. You choose which valve is zone 1 on the controller's own screen, with "Swap Valves 1
  and 2".

What you see in Home Assistant:

- Outlets show as `Zone 1 Outlet 1` to `Zone 1 Outlet 6` and `Zone 2 Outlet 1` to
  `Zone 2 Outlet 6`. Only the outlets you have appear.
- There is one temperature per zone. The second valve has no separate temperature.
- Nothing controls one valve by itself. The `Shower` switch and the favourites run the whole
  system.
- The valve models are detected, and the two valves can be different models. The controller's
  device shows them as its hardware version, for example `K-28212 + K-28210`.

Two things to do when you add a second valve:

1. **Reload the integration.** Open Settings, then Devices & services, then Kohler Anthem Plus,
   then the three dots, then Reload. The layout is read only at setup.
2. **Check your automations.** Outlets are renumbered. With one valve, `Zone 2 Outlet 1` is the
   valve's port 4. With two, the first valve's ports 4 to 6 become `Zone 1 Outlet 4` to
   `Zone 1 Outlet 6`, and `Zone 2 Outlet 1` is the second valve's port 1.

This has not been tried in a house with two valves. If you have one, please attach your
[diagnostics](#diagnostics) to an issue and say what you see.

### Light groups

If your controller has lights attached, you get three sensors: `Light group A`, `Light group B`
and `Light group C`. They are the same groups the touchscreen uses.

- Each one reads On or Off and follows the touchscreen.
- They can't be switched from Home Assistant. Kohler's cloud has no command for a light. Use the
  touchscreen or the Konnect app.
- All three are always created, even if you use fewer groups. A group the controller has not
  reported yet reads `unavailable`.
- The controller's `System` switch is on while any light group is on. Turning it off turns the
  lights off.

Open a sensor to see more. It keeps the controller's last values while the group is off.

| Attribute | Meaning |
|---|---|
| `hub_group` | The controller's own name for the group |
| `brightness_percent` | Brightness, as the controller sends it. It sometimes sends a value above 100 |
| `color_name` | The colour's name |
| `color_temp_kelvin` | The white's colour temperature, when the controller sends one |
| `hs_color` | Hue in degrees and saturation in percent, when the controller sends a colour |
| `error_code`, `error_state` | The controller's last error for the group. `0` and `0` is healthy |
| `multicolor` | Whether the group's bulbs do colour |
| `connectivity` | The group's connectivity |

Every attribute is always there, and empty when it is not known.

<details>
<summary>Light groups: the fine print</summary>

<br>

- **Error `1136` with state `1`** means a light listed in the group did not answer. The
  controller repeats it on every group and keeps it until it is cleared in the controller's own
  web page.
- **The sensor shows the controller's view, not the bulbs'.** The controller reports a change a
  moment before it tells the bulbs, so a group can read On just before the lights come on.
- **A group with two or more bulbs follows the touchscreen only.** If you cut power to a bulb
  that is on, the sensor keeps reading On. The controller marks a silent bulb off only after a
  minute or so.
- **A quick On right after an Off is held back for a second.** When `System` turns everything
  off, the controller reports each group off, on, then off again within about a second. The
  lights just go off. The integration holds that On back, so it never shows on the card or in
  the history. A real On that soon after an Off shows up to a second late.

</details>

### Diagnostic entities

These are hidden or disabled by default. You don't need them for daily use.

| Entity | Device | What it does |
|---|---|---|
| `MQTT Connection` | both | Whether Home Assistant's own link to Kohler is connected |
| `Valve Reachable Online` | valve | Whether Kohler's cloud can reach the valve. Enabled and visible by default. See [When a device drops off the cloud](#when-a-device-drops-off-the-cloud) |
| `System Controller Reachable` | controller | The same, for the controller |
| `Valve Connected to System Controller` | controller | Whether the valve is plugged into the controller. Disabled by default |
| `Last Update` | both | When the last message arrived |
| `Connection Last Checked` | both | When the device's connection was last checked |
| `Report Log` | both | Records a file for a bug report. See [The Report Log switch](#the-report-log-switch) |
| `Zone N Hex` | valve | The zone's current command word, to copy into `send_valve_hex` |
| `Zone N Outlet M Max Run Time` | valve | That outlet's time limit, in seconds |
| `Zone N Active` | valve | Whether that zone is running water |
| `Preset Active` | valve | Whether a stored favourite (2 to 10) is running. Off while the default shower runs |
| `Warmup Auto-Restore` | valve | Puts warm-up back when something turns it off. See [Warmup auto-restore](#warmup-auto-restore) |

## Using both together

The valve has two ports. Plug the Anthem Plus system into one and an Anthem touchscreen into the
other, and both control the same shower.

> ⚠️ Kohler does not officially support this setup.

### How it fits together

An Anthem shower is a digital valve with a touchscreen plugged into it. The valve connects to
your Wi-Fi, and the Konnect app and Home Assistant control the shower through it.

Anthem Plus uses the same valve, but puts a System Controller between the valve and the
touchscreen. The controller is where the music, lights and steam plug in, and it has its own
Wi-Fi.

The valve's two ports can take two Anthem touchscreens, or, in an Anthem Plus system, one of
them takes the System Controller. An Anthem touchscreen plugged into the other port still works,
so the two systems run together.

<p align="center">
<picture><source media="(prefers-color-scheme: dark)" srcset="../protected-assets/readme-d3f/system-anim-dark.svg"><img src="../protected-assets/readme-d3f/system-anim-light.svg" width="374" alt="Animation. The valve and the System Controller each reach the Kohler Konnect cloud over Wi-Fi. The Anthem touchscreen plugs into valve port 1 and the System Controller into port 2. The controller adds music, lights, steam and the Anthem Plus touchscreen. A tap on the Anthem touchscreen starts the water at the valve, and the Anthem Plus touchscreen shows the shower on. A tap on the Anthem Plus touchscreen stops it, and the Anthem touchscreen follows."></picture>
</p>

- The Anthem touchscreen has no Wi-Fi and no Bluetooth. The part with Wi-Fi is the valve.
- Music needs Kohler's K-30319 amplifier. It is sold separately.
- The controller connects to Kohler's cloud by itself as well as being plugged into the valve.
  That is why one shower shows as two devices in Home Assistant.

### What it's like to use

Turn the water on at either touchscreen and the other one shows it. They can't disagree about
the water, because there is only one valve behind them.

The settings are separate, though. The valve and the controller each remember their own default
shower and their own favourites, so the two screens can start different showers. A favourite
with music, lights or steam has to be saved on the Anthem Plus side.

### Which device to use in Home Assistant

| You want to | Use | Why |
|---|---|---|
| Turn on a certain outlet, or set a temperature | Valve | It takes any outlet and any temperature, at any time |
| Start a favourite with music, lights or steam | Controller | Only the controller knows about them |
| Know whether water is running | Valve | It is always right about the water |

For automations, use the valve for anything about water. Its `Status`, `Zone N Active` and
`At Temperature` are right however the shower was started.

Use the controller's entities when you mean the controller itself: a shower started from one of
its favourites, or `Music`, `Steam` and the light groups.

A simple test: if the automation would still make sense with the controller unplugged, it
belongs on the valve.

### ⚠️ Five entity names exist on both devices

The most common mistake is picking the wrong one. These names appear twice, once per device.

| Name | On the valve | On the controller |
|---|---|---|
| `Shower` | Switch. Opens the valve's default outlets | Switch. Opens the controller's default outlets |
| `Favourite` | Favourites stored on the valve | Favourites stored on the controller |
| `Status` | `Water Running`, `Paused`, `Warming Up`, `Idle` | `Water Running`, `Warming Up`, `Idle` |
| `Zone N Temperature` | Number. You can set it | Sensor. Read-only |
| `Zone N Outlet M` | Switch. You can switch it | Binary sensor. Read-only |

The start of the entity id tells them apart: `switch.anthem_valve_shower` and
`switch.anthem_plus_shower`. If an entity you expected to change turns out to be read-only, you
have the controller's copy.

The controller can show `Idle` while the valve runs water. That happens when the shower was
started at the Anthem touchscreen or on the valve's device, because the controller did not start
it. Both are correct about their own part.

### Common questions

**Will running both break my shower?**

No. The valve was built to take commands from both ports, so it doesn't matter that one of them
now comes from the controller.

**Kohler says the two can't be used together. Is that true?**

They can, and this integration was built on a shower set up this way. But Kohler does not
support it. A Kohler update could stop it working one day, and their support won't help with it.

**Can I use both touchscreens at the same time?**

Yes. Each one shows the shower and lets you control it, and neither slows the other down. The
Anthem Plus touchscreen adds lights, music and steam on top.

**Do I have to buy an Anthem touchscreen?**

Only if you want to reach the valve from the Konnect app or from this integration. That needs
the valve on Wi-Fi, and only an Anthem touchscreen can put it there. Two cases cost you nothing
extra:

- You are upgrading from Anthem. Keep one of your touchscreens.
- You are buying Anthem Plus with two touchscreens anyway. Both cost the same, so make one of
  them an Anthem touchscreen.

**Can I get the valve onto Wi-Fi without an Anthem touchscreen?**

No. This is the one hard requirement. The valve only opens its Wi-Fi setup when it is told to
from an Anthem touchscreen. There is no app, button or web page for it, and an Anthem Plus
touchscreen plugged straight into the valve does nothing.

You need the Anthem touchscreen at least once. After the valve is on your network, you can
unplug it and the valve stays connected.

## Services

### `kohler_anthem_plus.custom_shower`

One action that starts the shower the way you want it: which outlets, and what temperature.

Use it in automations instead of switching outlets and setting the temperature one by one. The
valve can't take two commands in a row, so Custom shower sends everything at once.

> ⚠️ **This can start water.** It writes directly to the valve.

#### Add it in the automation editor

1. Add an action and search for **Kohler Anthem Plus: Custom shower**.
2. Turn on the outlets you want.
3. Set the temperature.
4. If your valve uses warm-up, turn on **No pausing warm-up**.

<p align="center">
<picture><source media="(prefers-color-scheme: dark)" srcset="../protected-assets/readme-custom-shower/custom-shower-anim-dark.svg"><img src="../protected-assets/readme-custom-shower/custom-shower-anim-light.svg" width="300" alt="Animation: tap Add action in a new automation, the Custom shower form opens, and outlets 1 and 2 are turned on."></picture>
</p>

#### Or write it in YAML

```yaml
action: kohler_anthem_plus.custom_shower
data:
  zone1_temperature: 108      # required
  zone1_outlet_1: true        # default off
  zone1_outlet_2: false
  zone1_outlet_3: false
  zone2_temperature: 104      # optional, else zone 1's
  zone2_outlet_1: false
  zone2_outlet_2: false
  zone2_outlet_3: false
  keep_on_after_warmup: true  # default off
  flow: 100                   # 8-100, default 100
```

- Only `zone1_temperature` is required. Leave out anything else you don't need.
- Every field sits at the same level. The Zone 1, Zone 2 and Advanced headings in the editor are
  only there to group them.
- If you have more than one valve, add `device_id` to say which one.
- Turning on an outlet your valve doesn't have gives an error.

#### Good to know

- Any outlet you don't turn on is turned off, in both zones. Turn them all off to stop the shower.
- Temperature is in the unit your Kohler account uses: 80 to 113 °F, or 27 to 45 °C.
- Zone 2's temperature is optional. Leave it out and it uses zone 1's.
- Flow goes from 8 to 100 %, and is full unless you change it. It stays there until someone
  presses the flow button on the touchscreen.
- On a one-zone valve, the editor shows no Zone 2. It also hides outlets a zone doesn't have.
- The action's response holds the command words it sent. You can reuse them with
  `send_valve_hex` below.

#### No pausing warm-up

Warm-up is the valve's pre-heat. It runs the water until it reaches temperature, then pauses it,
so the shower is ready when you step in. If nobody resumes it within two minutes, the valve turns
the shower off.

That works at the touchscreen, but not for an automation. A shower started from Home Assistant
gets warmed, paused, and then switched off.

**No pausing warm-up** fixes that. When the valve pauses, the integration sends your outlets and
temperature again, once, and the water keeps running. Turn it on in the action, or set
`keep_on_after_warmup: true` in YAML.

- It only matters when warm-up is on. You set that with the valve's **Warmup** dropdown.
- It won't fight you. If you stop the shower, change something at the touchscreen, or send
  another command, it leaves the shower alone.
- The integration waits up to 20 seconds for the valve to report that warm-up has started. That
  report usually arrives within a second. If it takes longer than 20 seconds, the pause ends the
  shower as before.

### `kohler_anthem_plus.send_valve_hex`

Sends a command word straight to the valve, for anything the normal controls can't do. If you
want outlets and a temperature, use `custom_shower` above.

> ⚠️ **This can start water.** It writes directly to the valve, with none of the checks the
> switches apply.

You don't have to build the word by hand:

1. Set the shower the way you want it, with the outlet switches and the temperature.
2. Copy the code from the `Zone N Hex` diagnostic sensor.
3. Send that code later to get the same shower.

```yaml
action: kohler_anthem_plus.send_valve_hex
data:
  device_id: 1a2b3c…         # only with more than one valve
  zone1_hex: "0184C801"      # zone 1, 38.8 °C, flow 100 %, outlet 1
  zone2_hex: "1184C801"      # optional
```

- Both fields take 8 or 16 hex characters.
- Leave `zone2_hex` out and zone 2 is sent again as it stands.
- On a one-zone valve, the editor shows no Zone 2 field.
- The word's layout is in the [hex reference](gcs/valve_hex.md).

## Features in detail

### Favourites and presets

The valve and the controller each store their own favourites. Both show as a `Favourite`
dropdown.

You create them in the Konnect app or at the touchscreen. This integration starts them. It does
not create or change them.

### Warmup

Warm-up is Kohler's pre-heat. It runs the water until it reaches temperature, so the shower is
ready when you step in.

The `Warmup` dropdown has three options: **Off**, **All outlets** and **Selected outlets**.

- **All outlets skips a tub filler.** Otherwise the warm-up would fill the tub. The valve warms
  through the other outlets.
- **Which outlets "Selected outlets" means can't be read from Kohler's cloud.** You choose them
  at the touchscreen.
- **You may see a fourth option.** Kohler's system also has two delayed-start modes. If your
  valve is holding one, it appears in the dropdown so Home Assistant shows the truth. You can't
  select it, and it disappears once you choose something else.

### Warmup auto-restore

Off by default. Turn it on if your warm-up keeps turning itself off.

Why that happens: signing in to the Anthem Plus controller's local web page turns the valve's
warm-up off, every time. It is part of the controller's sign-in, and it can't be prevented from
outside. Putting the setting back is the fix. The evidence is in [`gcs/api.md`](gcs/api.md) §3h.

With the switch on, the integration puts warm-up back 60 seconds after something else turned it
off. That includes a change that happened while Home Assistant was disconnected.

It is careful about when it acts:

- It never undoes a change you made from Home Assistant.
- It never writes while water is running. It waits until the shower is idle.
- It does nothing until it has seen warm-up turned on at least once.
- It stops after five restores that don't stick.
- A restore that was waiting when Home Assistant restarted is still done afterwards.

### Endless Shower

The Anthem valve lets you set a maximum shower duration of up to 60 minutes. When the time is
up, the valve turns the shower off. If you want a longer shower, you have to turn it back on
yourself.

With Endless Shower on, the integration does that for you. It turns the shower back on right
away, with the same outlets and temperature.

> ⚠️ The time limit is a safeguard. Endless Shower is off by default, so be sure you are happy
> to run without the limit before you turn it on.

It survives a Home Assistant restart, as long as the shower is still running the same outlets,
flow and temperature when Home Assistant comes back. If something changed, that shower is left
alone and the next one is handled as normal. The [Report Log](#the-report-log-switch) says which
happened: `flow_resume` or `resume_declined`, with the reason.

### The Report Log switch

Report Log records a file you can attach to a bug report. The switch is on both device pages,
in the diagnostic section.

1. Turn the switch on. A new file starts.
2. Make the problem happen.
3. Turn the switch off. The file ends.

If you restart Home Assistant while it is on, the same file continues. So a problem that only
shows after a restart is still one file.

What is in the file:

- Every message from Kohler, exactly as it arrived.
- The integration's own records: what it decided and why. They cover the time limit, warm-up,
  the connection, every command sent with Kohler's answer, and water usage.
- These records are written even when Endless Shower and Warmup Auto-Restore are off. Then they
  show what the integration saw and chose not to act on.

Where the files are:

- In `custom_components/kohler_anthem_plus/reports/`, one file per recording. A `README.txt`
  there explains every record.
- A file is capped at 8 MB. A longer recording continues in a second part.
- **Updating or reinstalling the integration deletes this folder.** Move files you want to keep
  first.

**Check a file before you share it.** It holds your device identifiers and shows when the shower
was used. Then attach it to a GitHub issue, together with your [diagnostics](#diagnostics).

<details>
<summary>The file format, and a note for installs older than 0.4.1</summary>

<br>

| A line with | is | and carries |
|---|---|---|
| `topic` | a message from Kohler, before any decoding | `topic`, `payload` (or `payload_b64`), `qos`, `retain` |
| `journal` and `event` | one of the integration's own records | `journal` is `cutoff`, `warmup`, `connectivity`, `commands` or `water_usage` |

Both kinds are on one clock, in the order they happened.

Before 0.4.1 the integration also wrote a developer capture to `/config/kohler_anthem_plus_raw/`
and had a **Start new MQTT capture** button. Both are gone. If your install still has that
folder, a **Repairs** card offers to delete it. It deletes only when the folder holds nothing
but the files this integration wrote. If anything else is in there, the card says so and nothing
of yours is touched.

</details>

### Water usage

One switch, called **Water usage**, adds your shower's water to Home Assistant's Energy
dashboard. It is under **Configuration** on the device page, and it is off by default.

The numbers are Kohler's own, measured by the valve's flow sensor. They match what the Konnect
app shows.

#### Where to find the switch

- If you have only the Anthem valve, the switch is on the valve.
- If you have an Anthem Plus controller, the switch is on the controller, and the valve has
  none. It is the same water, so a second switch would count it twice.

#### What happens when you turn it on

- **Your whole history comes in.** The first read brings in every day, starting from your first
  day with water.
- **Then it updates once a day,** at 00:05 UTC. It fills in every finished day that is missing.
  The day in progress is never written.
- **The last 7 days are checked again** on every read, in case some water reached Kohler late.
- **It is added to the Energy dashboard** for you, under Energy, then Water, then Individual
  water devices.

With the switch off, nothing is read. Your history and the Energy entry stay as they are. Turn
it on again and it fills in the days it missed.

#### Good to know

- **One total per day.** Kohler keeps nothing finer, so there is no figure for a single shower.
- **Days are UTC days.** A shower counts on the UTC day it ends, so an evening shower can land
  on the next day. In US Pacific time the day runs from 5 PM to 5 PM in summer and 4 PM to 4 PM
  in winter.
- **Gallons or litres.** It uses US gallons when your Konnect account is set to Standard units,
  and litres otherwise.
- **Shower time is not included.** Home Assistant has no place to show it.
- **A missed day is not lost.** If Kohler did not answer, or Home Assistant was off, the day is
  asked for again 5 minutes later or at the next daily read.
- **A new device may show no data at first.** The Energy settings may flag it until its first
  day with water is read.

#### If you want to start over

Home Assistant can't delete part of a statistic. To rebuild it:

1. Open **Settings**, then **Tools**, then **Statistics**.
2. Find `<device> water usage daily` and delete it.
3. Turn the switch off and on, or wait for 00:05 UTC. The whole history is written again.

Do this too if you deleted rows in the middle, or changed your account's unit in the Konnect
app. For a unit change, reload the integration first, because the unit is read at setup. Until
you do, the statistic stays in the unit it started with.

#### If another integration already tracks this water

Take the other one out of the Energy settings, so the same water is not counted twice. Its data
stays in Home Assistant.

<details>
<summary>Upgrading from an earlier build</summary>

<br>

- **The statistic is the same one.** The switch carries on from its newest row, so nothing is
  counted twice. An earlier build kept only a few days. To bring in your whole history, delete
  the statistic as described above.
- **There used to be two switches,** Water usage and Water usage daily. The first is gone. The
  second is now simply Water usage, and it keeps its entity and its statistic.
- **Old statistics you can delete:** `<device> water usage` and `<device> shower time` from the
  removed switch, and `<device> shower time daily`. Take them out of the Energy settings too.
- **A valve switch on an account with a controller** is removed at the next start. Its statistic
  and its Energy entry are yours to remove.

</details>

<details>
<summary>How the reads work, in detail</summary>

<br>

- The statistic is `<device> water usage daily`, with the id
  `kohler_anthem_plus:water_daily_<device id>`.
- The first read asks Kohler for monthly totals from January 2022, finds the first month with
  water, and reads the days from the first of that month. A long history is read in requests of
  up to 1,750 days, oldest first.
- The first row is the first day with water. From then on every day is written, including days
  with no water.
- If Kohler has no water at all for the device, nothing is written. The next daily read asks
  again.
- If a request fails part-way, the days already written stay, and the retry continues from the
  newest one.
- Each finished day is written at noon UTC, so it falls on the same date as the Konnect app's
  day for anyone from UTC−11 to UTC+11.
- If you turn the switch on between 00:00 and 00:05 UTC, the read waits until 00:05.
- A Home Assistant restart reads nothing. The next 00:05 UTC does.
- A day whose total Kohler later reports differently is written again, and the days after it
  are shifted to match.
- Adding to the Energy dashboard uses a part of Home Assistant that is not meant for
  integrations. If a Home Assistant release changes it, a warning in the log says so, and you
  can add the statistic yourself under Individual water devices.
- If a read is refused, the reply is in the [Report Log](#the-report-log-switch). Turn Report
  Log on, turn Water usage off and on, and open an issue with the file.

</details>

More: the [water usage guide](water_usage.md), and why it is daily in the
[decision record](decision_water_usage_per_day.md).

## Automation examples

Every example is ready to paste. Change the entity ids to match yours.

**Tell me when the shower is warm**

```yaml
automation:
  - alias: Shower ready
    triggers:
      - trigger: state
        entity_id: binary_sensor.anthem_valve_at_temperature
        to: "on"
    actions:
      - action: notify.mobile_app
        data:
          message: Shower is at temperature.
```

**Start a favourite at a set time**

```yaml
automation:
  - alias: Morning shower
    triggers:
      - trigger: time
        at: "06:30:00"
    actions:
      - action: select.select_option
        target:
          entity_id: select.anthem_plus_favourite
        data:
          option: Morning
```

**Open an outlet at a temperature, from one button**

```yaml
automation:
  - alias: Rain head at 108
    triggers:
      - trigger: state
        entity_id: input_button.rain_head
    actions:
      - action: kohler_anthem_plus.custom_shower
        data:
          zone1_temperature: 108
          zone1_outlet_1: true
          keep_on_after_warmup: true   # only matters with the valve's warm-up on
```

This is the [Custom shower](#kohler_anthem_pluscustom_shower) action. You can build the same
thing in the editor without YAML.

**Turn warm-up on when you leave work**

```yaml
automation:
  - alias: Warm the shower on the way home
    triggers:
      - trigger: zone
        entity_id: person.me
        zone: zone.work
        event: leave
    actions:
      - action: select.select_option
        target:
          entity_id: select.anthem_valve_warmup
        data:
          option: All outlets
```

**Tell me if Home Assistant loses its link to Kohler**

```yaml
automation:
  - alias: Anthem push stream lost
    triggers:
      - trigger: state
        entity_id: binary_sensor.anthem_valve_mqtt_connection
        to: "off"
        for: "00:05:00"
    actions:
      - action: persistent_notification.create
        data:
          message: Lost the push connection to the Anthem valve.
```

**Tell me if the valve drops off Kohler's cloud**

This is a different fault, and it is the one that needs you to power-cycle the valve. Trigger
on the sensor's `reachable` attribute, which is true or false.

```yaml
automation:
  - alias: Anthem valve offline
    triggers:
      - trigger: state
        entity_id: sensor.anthem_valve_valve_reachable_online
        attribute: reachable
        to: false
    actions:
      - action: persistent_notification.create
        data:
          message: >-
            Kohler cannot reach the Anthem valve. The shower still works at the wall.
            Power-cycle the valve to bring it back.
```

> ⚠️ Don't trigger on `unknown`, or on the attribute being empty. That only means the check has
> not run yet, usually just after a restart.

### Why not an outlet switch, then a temperature change?

The valve can't take two commands in a row. Each command carries the whole shower, and the
integration fills it in from the valve's last report, which arrives about a second after a
command. A second command sent inside that second is built from the old state, so it closes the
outlet the first one opened ([issue #1](https://github.com/frozenmartini/kohler-anthem-plus/issues/1)).

- **With warm-up off,** a 3-second delay between the two steps works:

  ```yaml
        - action: switch.turn_on
          target:
            entity_id: switch.anthem_valve_zone_1_outlet_1
        - delay: "00:00:03"
        - action: number.set_value
          target:
            entity_id: number.anthem_valve_zone_1_temperature
          data:
            value: 108
  ```

- **With warm-up on,** no delay helps. Use `custom_shower`.

If you prefer the raw form, `send_valve_hex` does it in one command too:

```yaml
      - action: kohler_anthem_plus.send_valve_hex
        data:
          zone1_hex: "01A6C801"   # 42.2 °C = 108 °F, flow 100 %, outlet 1
```

To build a word, start from the `Zone N Hex` sensor or from `custom_shower`'s response. The last
byte is the outlets: `01`, `02`, `04`, or their sum. The rest is in the
[hex reference](gcs/valve_hex.md).

## Troubleshooting

### Quick answers

**Everything is unavailable, or nothing updates.**
Check the `MQTT Connection` sensor on either device. Control goes through Kohler's cloud, so an
internet outage or a problem at Kohler takes everything with it. The integration reconnects by
itself.

**Only one device is unavailable.**
That device has dropped off Kohler's cloud. For the valve, unplug it and plug it back in. See
[When a device drops off the cloud](#when-a-device-drops-off-the-cloud).

**Home Assistant keeps asking me to sign in again.**
Something else is using the same Kohler sign-in, and each use cancels the other's. Give this
integration its own sign-in.

**The shower stops by itself after a while.**
That is the valve's time limit, working as designed. `Zone N Outlet M Max Run Time` shows the
limit for each outlet. Turn on [Endless Shower](#endless-shower) if you want it to keep running.

**The shower started from an automation turns itself off after warm-up.**
Use the [Custom shower](#kohler_anthem_pluscustom_shower) action with **No pausing warm-up** on.

**My automation opens an outlet and then it closes again.**
Two valve commands were sent too close together. See
[Why not an outlet switch, then a temperature change?](#why-not-an-outlet-switch-then-a-temperature-change)

**Zone 2 is missing.**
That is expected on a one-zone valve. K-28209 and K-28210 have one zone.

**The temperature is in the wrong unit.**
It follows your Konnect account. Change it in the Konnect app.

**The Warmup dropdown has an option I didn't expect.**
Your valve is holding one of Kohler's two delayed-start modes. It disappears once you choose
something else.

**Warm-up keeps turning itself off.**
Turn on [Warmup auto-restore](#warmup-auto-restore).

### When a device drops off the cloud

There are two different connections, and one can work while the other doesn't.

- **`MQTT Connection`** is Home Assistant's own link to Kohler.
- **`Valve Reachable Online`** and **`System Controller Reachable`** say whether Kohler's cloud
  can reach that device.

| What happened | MQTT Connection | Reachable Online |
|---|---|---|
| Home Assistant restarted | Back within seconds | Checked again within seconds |
| Your internet or Kohler's cloud is down | Off | Keeps its last answer |
| One device lost power or Wi-Fi | Still on | That device reads disconnected. The other is untouched |

So if everything is unavailable at once, the problem is your internet or Kohler. If one device
is unavailable, it is that device.

> ⚠️ **An Anthem valve comes back much more slowly than an Anthem Plus controller.** After an
> outage, the controller is normally back within a few minutes. The valve can take hours, or
> never come back by itself. Unplug the valve and plug it back in, and it usually returns right
> away. Until then the shower still works at the wall.

#### Valve Reachable Online

A valve that drops off the internet just goes quiet, and a quiet valve looks the same as an idle
one. So when the valve has sent nothing for 3 hours, the integration asks Kohler once whether it
is still connected. Every message from the valve restarts the 3 hours.

| The sensor says | Meaning |
|---|---|
| `Connected` | The valve sent something within the last hour |
| `Connected, last checked 5:51 AM` | Still connected, but quiet. The valve's last message was at that time |
| `Reconnected, waiting for shower` | Kohler has the valve connected but holds no state for it yet. Commands work, and the next one fills the state in |
| `Disconnected, last heard 1:46 AM, last checked 5:12 AM` | Kohler can't reach the valve. Last heard is the valve's last message. Last checked is the last time Kohler answered, so you can see the integration is still looking |

- The date is added to a time when it was not today.
- The `reachable` attribute is true or false, and empty before the first answer. `last_heard`
  gives the time in full.
- In earlier versions this was an on/off sensor. The text sensor is a new entity with a new id,
  `sensor.anthem_valve_valve_reachable_online`. An automation that used the old one needs the
  new entity and the `reachable` attribute.

How often it asks Kohler:

- **While connected:** at most 8 times a day, and fewer when the valve is in use.
- **While disconnected:** after 1 minute, then 2, then every 5 minutes. After an hour it slows
  to every 15 minutes, and after a day to once an hour.

**You can turn the sensor off.** Disable `Valve Reachable Online` and the 3-hour check stops.
A valve that drops off while nobody is using it is then found at your next command, which fails
as offline and starts the retries. The same goes for `System Controller Reachable`. Enable the
sensor again and the check returns at the next 3-hour point, with no reload.

<details>
<summary>All the connection sensors</summary>

<br>

| Sensor | Default | Meaning |
|---|---|---|
| MQTT Connection (both devices) | Enabled, hidden | Home Assistant's link to Kohler is connected |
| Valve Reachable Online | Enabled, visible | Whether Kohler can reach the valve, and when it was last heard from or checked |
| System Controller Reachable | Enabled, hidden | Whether Kohler can reach the controller, or it answered on your network |
| Connection Last Checked (both devices) | Enabled, hidden | When that device's connection was last checked |
| Valve Connected to System Controller | Disabled, hidden | Whether the valve is plugged into the controller |
| Valve 2 Connected to System Controller | Disabled, hidden | Created only after a second valve has reported connected |

`Connection Last Checked` tells you how fresh an answer is. During an outage, `Reachable Online`
keeps its last answer, so it can read connected while being hours old. This sensor stays
available even when its device is not.

</details>

<details>
<summary>What works and what doesn't during an outage</summary>

<br>

- **A device Kohler reports as disconnected:** its controls and readings become unavailable.
- **Home Assistant's link to Kohler is down:** every control on the account becomes unavailable.
- **A check that failed** (Kohler did not answer) keeps the last answer and marks it `stale`
  with `last_error`.
- **Diagnostic answers and your own settings stay readable** throughout.
- **Commands are never saved up and sent later.** A stop is still tried, but nothing can
  guarantee it arrives during an outage.
- **When the device returns,** the integration reads its current state before giving the
  controls back. Anything it was in the middle of, such as an Endless Shower restart or a
  no-pausing warm-up, is dropped.
- **Warmup auto-restore is the one exception.** A restore that was waiting is still done once
  the shower is idle. It is a setting, never a command that starts water.
- **The log is quiet.** One warning when something goes, one when it comes back, and nothing per
  retry. A restart is not an outage and logs nothing.
- **If Kohler rejects your sign-in,** retries stop and Home Assistant asks you to sign in again.
- **A broken device you are waiting to repair** costs one check an hour after the first day. You
  don't need to disable anything.

</details>

<details>
<summary>How the checks work, in detail</summary>

<br>

- A valve check is one call to Kohler. A controller check is two.
- "Heard from" means the valve's own message. A routine 3-hour check of a valve that stayed
  connected does not count, so the time keeps pointing at when the valve last spoke. A check
  counts only when it brings news: the first connected answer after a Disconnected, or after a
  Home Assistant restart.
- If the controller reports water on but the valve says nothing for a minute, the valve is
  checked too. That check has a 30-minute cooldown.
- Home Assistant's own link gets one immediate reconnect before the retry steps. A message from
  the device or a manual refresh speeds things up.
- For a controller that Kohler can't reach, the integration asks the controller once on your
  network whether it is alive. No PIN or sign-in is used, and nothing is changed. A local answer
  does not bring the cloud controls back.
- The controller's check also reads whether its valve is plugged in. With
  `System Controller Reachable` disabled, `Valve Connected to System Controller` is refreshed
  only on a reconnect.
- In releases before this one, a plain restart logged `connectivity recovered`. If you see that
  in old logs, nothing was wrong.
- Report Log records connection events too. Turn it on during an outage and it records the
  current state as a starting point.

</details>

<details>
<summary>A blank record from Kohler's cloud</summary>

<br>

Kohler's cloud can say the valve is connected while holding no state for it. This was seen once,
after a short reconnect, and it lasted until the valve was next used.

- The valve stays usable. Commands go through, and the valve's answer to the first one fills
  the state back in.
- `Valve Reachable Online` reads `Reconnected, waiting for shower`, and the log says
  `Kohler's cloud holds a blank record for it` once.
- A zone keeps what Home Assistant last saw when little can have been missed: Kohler never
  reported the valve offline, the new record was made within 10 minutes, and Home Assistant's
  own link was down for no more than 10 minutes in total. Otherwise the zone reads unknown, and
  a command treats it as closed.
- A zone with an unknown temperature uses the valve's default temperature when a command needs
  one. That is the one you set in the Konnect app.
- While the outlets are unknown, a warm-up change is refused, and the Warmup dropdown reads
  unavailable until the valve reports it.
- Warmup auto-restore and Endless Shower wait until the state is complete again. A custom shower
  with no pausing warm-up does not resume over a blank record.

</details>

## Known limitations

- **Cloud-only.** Neither product can be controlled locally. The controller has a local
  interface, but it can only read settings.
- **One valve command at a time.** Two commands sent within about a second undo each other, and
  the result is water off, never water on. Use
  [`custom_shower`](#kohler_anthem_pluscustom_shower) to send everything at once. More in
  [Why not an outlet switch, then a temperature change?](#why-not-an-outlet-switch-then-a-temperature-change)
- **No flow entity.** The touchscreens overwrite the flow with their own setting, so a flow set
  from Home Assistant would not stay put. If you need it, use the Flow field of `custom_shower`,
  or `send_valve_hex`.
- **Music, lights and steam are read-only.** To turn them on, start a favourite that includes
  them. This is the limit of what Kohler's cloud offers, not of the hardware.
- **Lighting bulbs.** Kohler names Sengled as its lighting brand, without listing models. No
  Sengled bulb has been tried here, and a Philips Hue bulb did not pair. See
  [`hub/lighting.md`](hub/lighting.md).
- **Anthem Plus firmware 3.13 can end a favourite early.** This is a Kohler bug. The controller
  drops a running favourite at an unpredictable moment, from seconds to minutes in, and leaves
  the water running. The `Favourite` dropdown goes back to `Off`. The water runs until you stop
  it or the valve reaches its time limit. See
  [`hub/firmware_changes.md`](hub/firmware_changes.md#-favourites-drop-out-early-on-313--a-kohler-bug).
- **Two valves on one controller have not been tested.** Showers, favourites and water usage
  should work as with one valve, and nothing controls one valve by itself. See
  [Two valves on the Anthem+ controller](#two-valves-on-the-anthem-controller). A second valve
  with its own touchscreen can also join Kohler's cloud as its own valve, and then it gets its
  own device here, like the two valves in
  [Katherine Dubé's (kedube) fork](https://github.com/kedube/ha-kohler-konnect).
- **With several valves or controllers, the valve's `Status` reads the valve alone.** Kohler's
  cloud does not say which controller sits in front of which valve, so a warm-up started by a
  controller is not shown in the valve's `Status`. With one of each, they are taken to be the
  same shower.
- **Warm-up's selected outlets can't be read** from Kohler's cloud.
- **Water usage is one total per UTC day.** Kohler keeps nothing finer.
- **Kohler's API is undocumented,** and Kohler can change it without notice.
- **Tested on specific firmware.** See below.

This is an unofficial, community-built integration, and it comes with no warranty of any kind.
Anything that can run water deserves that caution.

## Tested against

| Device | Firmware |
|---|---|
| Anthem Plus controller | 3.13, and 2.88 before it |
| Anthem valve | 00.74, valve body 10 |

A Kohler firmware update can change behaviour, and 3.13 did. What changed is in
[`hub/firmware_changes.md`](hub/firmware_changes.md).

## Contributing

Reports from different hardware are the most useful thing anyone can contribute. A one-zone
valve, a four-outlet valve, or a valve with no controller would each test something that has
only been tested on paper.

To report a problem:

1. Turn the [Report Log switch](#the-report-log-switch) on.
2. Make the problem happen, then turn the switch off.
3. Download your [diagnostics](#diagnostics).
4. Check both files for anything you would rather not share. They hold your device identifiers.
5. [Open an issue](https://github.com/frozenmartini/kohler-anthem-plus/issues) and attach both.

## How it works

You don't need this to use the integration. It is here for the curious.

- **Commands go out one way and state comes back another.** Commands are sent through Kohler's
  Konnect REST API. State comes back through an Azure IoT Hub MQTT stream that Kohler's cloud
  publishes to.
- **Shower state is never polled.** The REST API is read for state only at setup and again
  each time the MQTT connection comes back. That second read is needed because the stream
  replays no history. Two things do run on a timer: the check that each device is reachable,
  every 3 hours, and the water usage read, once a day when you turn it on.
- **The valve takes a hex command word.** It packs the temperature, the flow and the outlets
  into four bytes. The layout is in [`gcs/valve_hex.md`](gcs/valve_hex.md).
- **The controller takes favourites.** You can start its default shower or one of its
  favourites. You can't ask it for one outlet at one temperature. That goes to the valve.
- **Both are cloud-only.** See [`architecture.md`](architecture.md).

## Documentation

[`docs/`](./) is a full protocol reference, not just notes on the integration.

| Document | What's in it |
|---|---|
| [`INDEX.md`](INDEX.md) | The index, and how to read the rest |
| [`architecture.md`](architecture.md) | Start here. The two devices and how they connect |
| [`gcs/valve_hex.md`](gcs/valve_hex.md) | The valve command word, byte by byte |
| [`gcs/api.md`](gcs/api.md) | The valve's REST API |
| [`hub/cloud_api.md`](hub/cloud_api.md) | The controller's cloud API |
| [`hub/local_api.md`](hub/local_api.md) | The controller's local API, and what it can't do |
| [`hub/lighting.md`](hub/lighting.md) | Lighting |
| [`case_studies/`](case_studies/) | Real showers, worked through message by message |

## Prior art

Two community projects came before this one:
[kohler-konnect-ha](https://github.com/kenyonj/kohler-konnect-ha) and
[kohler-anthem](https://github.com/yon/kohler-anthem). Both cover the Anthem valve.

Early work on the valve side of this integration began from forks of them. That work was set
aside, and the integration was then written from scratch. The Anthem Plus side has been original
work from the start. This integration shares no code with either project.

[`prior_art.md`](prior_art.md) records where the findings differ.

## License and trademarks

The [source code for this project is licensed under the MIT License](../LICENSE).

The root README, the original integration logo and branding, and everything in
[`protected-assets/`](../protected-assets/) are not licensed under the MIT License. See
[NOTICE.md](../NOTICE.md) for what you may do with them.

Kohler, Anthem, Anthem+ and Konnect are trademarks of Kohler Co. This project is not affiliated
with, authorised by, or endorsed by Kohler Co., and is not a supported product.
