<p align="center">
  <img src="../protected-assets/project/banner-mark.png" width="150" alt="Kohler Anthem Plus">
</p>

<h1 align="center">Kohler Anthem Plus</h1>

<p align="center">
  Home Assistant integration for <b>Kohler Digital Anthem</b> and <b>Anthem+</b> shower systems.
</p>

<p align="center">
  <a href="#install"><img src="https://img.shields.io/badge/HACS-custom-41BDF5" alt="HACS: custom repository"></a>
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

- [What it does](#what-it-does)
- [At a glance](#at-a-glance)
- [Two products, one integration](#two-products-one-integration)
- [How it works](#how-it-works)
- [In Home Assistant](#in-home-assistant)
- [Entities](#entities)
- [Using both together](#using-both-together)
- [Services](#services)
- [Features in detail](#features-in-detail)
- [Requirements](#requirements)
- [Install](#install)
- [Setup](#setup)
- [Automation examples](#automation-examples)
- [Troubleshooting](#troubleshooting)
- [Known limitations](#known-limitations)
- [Tested against](#tested-against)
- [Documentation](#documentation)
- [Prior art](#prior-art)
- [Contributing](#contributing)
- [License and trademarks](#license-and-trademarks)

---

## What it does

Puts your shower in Home Assistant — outlets, temperature, presets, and the Anthem Plus
controller's music, lighting and steam.

No official Kohler integration exists for this product. The community integrations that do
exist support only the older, simpler Anthem valve. This one was built by reverse-engineering
Kohler's Konnect cloud protocol from scratch, and every claim in its documentation is checked
against captured traffic from real hardware rather than against an app decompile alone.

State arrives by **push, not polling.** The integration subscribes to Kohler's Azure IoT Hub
MQTT stream and updates the moment the hardware reports a change (`iot_class: cloud_push`,
`SCAN_INTERVAL = None`). REST is read once at setup, and again on each reconnect to reseed —
the broker replays nothing when you connect, so the state has to come from somewhere.

## At a glance

* **Both products, one integration.** The Anthem valve and the Anthem+ controller appear as
  two devices, and you can have either or both.
* **Push-based.** No polling loop. Changes made at the touchscreen, in the Konnect app, or by
  the hardware itself show up in Home Assistant within seconds.
* **Per-outlet control.** Every outlet is a switch; every zone has a temperature number.
* **Presets and favourites.** The valve's stored presets and the controller's named
  favourites are both exposed as dropdowns.
* **Warmup.** Kohler's pre-heat feature as a three-option dropdown, with an optional watchdog
  that puts it back when something silently turns it off.
* **Endless Shower.** Optionally re-open a zone the valve closed on its own run-time limit.
* **One-command shower.** A `custom_shower` action: choose outlets and temperatures, and it
  goes to the valve as a single command — the form to use from an automation, because the valve
  cannot take two commands back to back. Optionally keeps the shower on past the valve's
  warm-up pause.
* **Water usage, if you want it.** One opt-in switch per device puts your water and shower
  time into Home Assistant's statistics and the Energy dashboard, from Kohler's own usage
  history — the whole history the first time you turn it on. Off by default; off means no
  extra calls.
* **Raw escape hatch.** A `send_valve_hex` service for anything the normal controls cannot do.
* **Forensics built in.** The integration writes its own MQTT capture and analysis journals,
  which is how most of `docs/` was established in the first place.

## Two products, one integration

Kohler sells two different things under the Anthem name, and an account can have either or
both. They speak different protocols, and most confusion about this system comes from
assuming there is one device when there are two.

| | **Anthem** (the valve) | **Anthem+** (the controller) |
|---|---|---|
| What it is | The digital valve itself, Wi-Fi built in | A Linux controller sitting in front of the valve |
| Adds | — | Music (needs a K-30319 amplifier), lighting, steam, a second valve body |
| Controlled by | A raw hex command word — temperature, flow, outlet mask | Activating named favourites |
| Granularity | Any outlet, any temperature, any time | Whole scenes only |
| In the code and docs | `GCS` | `HUB` |

A physical Anthem valve is **one unit containing two zones**, each with up to three outlets.

Four valve models exist, and the integration knows the outlet split for each:

| Model | Outlets | Zone 1 | Zone 2 |
|---|---|---|---|
| K-28209 | 2 | 2 | — |
| K-28210 | 3 | 3 | — |
| K-28211 | 4 | 2 | 2 |
| K-28212 | 6 | 3 | 3 |

An installation that doesn't match one of these four still works — an unrecognised outlet
split produces a usable model rather than an error.

> ⚠️ **Digital Anthem, not the mechanical Anthem.** Kohler sells both under that name. Only
> the digital, network-connected one has an API to talk to.

## How it works

**Two APIs, in two directions.** Commands go out over Kohler's Konnect REST API. State comes
back over Azure IoT Hub MQTT, which Kohler's cloud pushes to. There is no polling loop at all.

**REST is read twice, not repeatedly.** Once at setup, and again on every MQTT reconnect. The
broker replays no history on connect, so without that reseed the integration would sit blind
until the hardware happened to say something.

**The valve is commanded with a hex word.** Temperature, flow and an outlet bitmask packed
into four bytes. Temperature is a 10-bit value spanning two bytes — `°C = ((byte0 & 0x03) << 8
| byte1) / 10` — so `0x184` (388) is 38.8 °C, or 101.8 °F. Flow is a single byte from `0x10`
(16) to `0xC8` (200), where `0xC8` (200) is 100 %. The full breakdown, including the outlet
mask and the pause bit, is in [`gcs/valve_hex.md`](gcs/valve_hex.md).

**The controller is not commanded that way.** It only activates named favourites — whole
scenes configured in the Konnect app, combining outlets, temperature, lighting, music and
steam. You cannot ask it for "outlet 2 at 39 °C"; that goes to the valve.

**Both are cloud-only.** The controller exposes a local LAN API, but it can read configuration
and cannot actuate anything. Establishing that cost real debugging time; see
[`architecture.md`](architecture.md).

## In Home Assistant

One device per product, each with its own entities: an **Anthem Valve** for each valve on
the account, and an **Anthem Plus** for each controller.

**Several of either.** An account with more than one valve or controller — one per
bathroom, say — gets one device per unit, each with the full set of entities, its own
favourites and settings (Endless Shower, Warmup Auto-Restore and the learned run-time
limits are per valve), and each decoding outlets with the layout its own hardware reports,
so a 6-outlet valve and a 3-outlet valve on one account each get the right rows. To keep
their entity IDs apart, the devices are named after the unit's name in the Konnect app:
**Anthem Valve Master Bath**, **Anthem Plus Guest Bath**, and so on. With a single valve
or controller the device is plainly **Anthem Valve** or **Anthem Plus**, as it always was.
The `custom_shower` and `send_valve_hex` actions show a **Valve** field to say which valve
they are for. It appears only when there is more than one — with a single valve there is
nothing to choose, so the field is not shown, just as Zone 2 is not shown on a single-zone
valve.

## Entities

Entity IDs below assume the default device names **Anthem Valve** and **Anthem Plus**. If you
rename a device, its entity IDs change with it — and on an account with several valves or
controllers the default name already carries the Konnect name, so `switch.anthem_plus_shower`
becomes `switch.anthem_plus_master_bath_shower` and `switch.anthem_valve_shower` becomes
`switch.anthem_valve_master_bath_shower`.

### Anthem valve

| Entity | Type | What it does |
|---|---|---|
| `Shower` | switch | Turns the shower on or off. **On** starts your default shower — the outlets, temperature and flow you saved as the valve's defaults (at the Anthem touchscreen or in the Konnect app), opening the same outlets as Simple Start on the valve's card in the app; it writes nothing to the valve's settings. The only time limit on it is the valve's own **Max Shower Duration** |
| `Zone N Outlet M` | switch | One per outlet |
| `Zone N Temperature` | number | Setpoint for that zone, in your account's unit |
| `Favourite` | select | Presets **stored on the valve**, added in the Konnect app or at the first-generation touchscreen |
| `Warmup` | select | Off / All outlets / Selected outlets |
| `Endless Shower` | switch | Re-open a zone the valve closed on its run-time limit |
| `Status` | sensor | `Water Running`, `Paused`, `Warming Up`, `Idle` |
| `At Temperature` | binary sensor | Whether the water has reached its setpoint |
| `Water usage` | switch (configuration) | **Off by default.** Water used into Home Assistant's statistics and the Energy dashboard, read from the valve's usage history. **Valve-only accounts only:** when the account has an Anthem+ controller, the controller's switch is the one to use. See [Water usage](#water-usage) |

### Anthem+ controller

| Entity | Type | What it does |
|---|---|---|
| `Shower` | switch | Starts or stops the shower via the controller, opening **the controller's own default outlets** — a separate setting from the valve's |
| `System` | switch | The controller's overall system state |
| `Favourite` | select | Favourites **stored on the controller**, added in the Konnect app or at the Anthem+ touchscreen. A different list from the valve's |
| `Status` | sensor | `Water Running`, `Warming Up`, `Idle` |
| `Zone N Temperature` | sensor | Read-only; the controller offers no live temperature control |
| `Zone N Outlet M` | binary sensor | Read-only outlet state as the controller sees it |
| `Music` / `Steam` | binary sensor | Read-only accessory state |
| `Light group A` / `B` / `C` | binary sensor | Read-only on / off for each hub light group, with brightness and colour as attributes. See [Light groups](#light-groups) |
| `Water usage` | switch (configuration) | **Off by default.** The same, from the controller's usage history. On an account with a controller this is the only water usage switch — see [Water usage](#water-usage) |

### Two valves on the Anthem+ controller

The controller has two zones, zone 1 and zone 2, and each zone has up to six outlets. With one
four- or six-port valve the ports are split half and half: ports 1 to 3 are zone 1 and ports 4
to 6 are zone 2. With two valves each valve is a whole zone: the first valve is zone 1 with all
of its ports, up to six, and the second valve is zone 2 with up to six more. Which valve is
zone 1 is set on the controller's own screen ("Swap Valves 1 and 2").

* The outlets show as `Zone 1 Outlet 1` to `Zone 1 Outlet 6` and `Zone 2 Outlet 1` to
  `Zone 2 Outlet 6` on the Anthem+ controller's device. Only the outlets the zone has appear.
* There is one temperature and one flow for each zone, so there is one `Zone N Temperature`
  per zone and no separate temperature for the second valve.
* Nothing controls one valve on its own: the `Shower` switch and the favourites run the whole
  system, as they do with one valve.
* **Reload the integration after adding a valve** (Settings → Devices & services → Kohler Anthem
  Plus → the three dots → Reload). The layout is read once, when the integration sets up.
* **Outlets renumber.** With one valve, `Zone 2 Outlet 1` is the valve's port 4. After the second
  valve is added, the first valve's ports 4 to 6 become `Zone 1 Outlet 4` to `Zone 1 Outlet 6`,
  and `Zone 2 Outlet 1` is the second valve's port 1. Automations that use the old names need a
  look.
* **The valve models are detected.** With two valves, the controller's cloud configuration tells
  the integration how many outlets each valve has, and the setup does not ask for a model. The
  two valves can be different models. This follows Kohler's product line.
* The Anthem+ controller's device shows the valve model or models as its hardware version, for
  example `K-28212`, or `K-28212 + K-28210` for two valves. It is left blank when the model is
  not known.

This has not been tried on a house with two valves. If you have one, attach the diagnostics
(see [Diagnostics](#diagnostics)) to an issue and say what you see.

### Light groups

If the controller has lighting attached, it gets three binary sensors, `Light group A`,
`Light group B` and `Light group C` — one for each group the controller keeps, the same groups
the touchscreen sets. They are **read-only**: each reads On or Off, follows the touchscreen, and
has nothing to switch.

* **Why there is nothing to switch.** Kohler's cloud has no command for a light, so a toggle
  would promise something Home Assistant cannot do. Use the touchscreen or the Konnect app.
  Lights you can switch from Home Assistant are planned as a separate device later, not on this
  one.
* **Open one for the details.** Tap the sensor to see its history and attributes. The sensor
  keeps the controller's last values while the group is off. Every attribute is always present,
  and empty when unknown:

  | Attribute | Meaning |
  |---|---|
  | `hub_group` | the controller's own name for the group |
  | `brightness_percent` | the controller's brightness percentage, as sent (it sometimes sends a value above 100) |
  | `color_name` | the colour's name, as the controller sends it |
  | `color_temp_kelvin` | the white's colour temperature in Kelvin, when the controller sends one |
  | `hs_color` | `[hue in degrees, saturation in percent]`, when the controller sends a colour |
  | `error_code`, `error_state` | the controller's last error for the group. `0` and `0` is healthy; `1136` with `1` means a light listed in the group did not answer. The controller repeats it on every group and keeps it until it is cleared in the controller's own web page |
  | `multicolor` | whether the group's bulbs do colour, from the controller's configuration; empty if unknown |
  | `connectivity` | the group's connectivity, from the controller's configuration; empty if unknown |

* **A group the controller has not reported yet reads `unavailable`** rather than guessing. All
  three sensors are always created, whether or not you use all three groups.
* **It is the controller's view, not the bulbs'.** The controller publishes a change a fraction
  of a second *before* the radio command goes out, so a group can read On a moment before the
  bulbs do. A group with two or more bulbs does not follow power to a bulb, because the
  controller ignores the individual bulb reports once a group holds more than one; it follows
  the touchscreen only. Unplug a bulb that is on and the sensor keeps reading On; the controller
  marks a silent bulb off only after a minute or so. These are properties of the controller,
  not of this integration.
* **A brief ON right after an OFF is held back for a second.** When the `System` switch turns
  everything off, the controller reports each light group off, on, then off again within about
  a second. The lights themselves just go off. So an ON that arrives within a second of an OFF
  is held, and dropped if the OFF follows, which keeps that flash off the card and out of the
  history. The `System` switch does the same for its lighting part, so it does not flick
  back on either. A real ON that soon after an OFF shows up to a second late.

The single `Light` binary sensor that earlier versions created is gone; Home Assistant removes
its entity on the first load of this version. The controller's `System` switch reads on while any light group is
on, and turning it off turns the lights off — whether a favourite, the touchscreen or an
automation turned them on.

<details>
<summary><b>Diagnostic entities</b> — disabled or hidden by default, for protocol work rather than daily use</summary>

<br>

| Entity | Device | What it does |
|---|---|---|
| `MQTT Connection` | both | Whether the push stream is connected — **our** link to Kohler |
| `Valve Reachable Online` / `System Controller Reachable` | respective device | Device reachability, separate from account MQTT — see [connectivity behavior](#when-a-device-drops-off-the-cloud). `Valve Reachable Online` is enabled and visible by default |
| `Valve Connected to System Controller` | controller | Physical valve-port link; disabled and hidden by default |
| `Last Update` | both | Timestamp of the most recent message |
| `Connection Last Checked` | both | Timestamp of the last cloud reachability check. The companion to `Reachable Online`, which tells you *what* the last answer was but not *how fresh* it is |
| `Report Log` | both | Switch; one-file bug-report capture — every raw MQTT message plus the integration's own decision records — see [The Report Log switch](#the-report-log-switch) |
| `Zone N Hex` | valve | The current command word for that zone — copy it into `send_valve_hex`. |
| `Zone N Outlet M Max Run Time` | valve | That outlet's configured run-time ceiling, in seconds |
| `Zone N Active` | valve | Whether that zone is currently running water. |
| `Preset Active` | valve | Whether a stored preset (2 to 10) is driving the valve. It stays **off** while the default shower runs, however it was started — the `Shower` switch, the touchscreen, the app or an outlet switch — because the default shower is not run as a preset |
| `Warmup Auto-Restore` | valve | Switch; puts warmup back when something silently disables it |

</details>

### Each device has its own defaults and its own favourites

On a system with both products this catches people out: the valve and the controller are not
two views of one set of settings. Each stores its own, and they can differ.

**Default outlets.** Press the dial on the first-generation touchscreen and the **valve's**
default outlets open. Press the dial on the Anthem+ screen and the **controller's** defaults
open. These are separate settings, so the same gesture on two screens in the same room can
start two different showers. The `Shower` switch on each Home Assistant device does exactly
what that device's dial does. On the valve, the defaults are kept in its hidden preset 1 "Default shower", which the integration only reads and never writes or activates; if that preset is empty or not read yet, the switch reports the valve is not ready and sends nothing. Details: the [release note for 0.4.7](releases/v0.4.7.md).

**Favourites.** Both lists can be built either in the Konnect app or at the matching
touchscreen, but they are stored in different places — valve favourites live on the valve,
controller favourites live on the controller. So the two screens show **different lists**,
and so do the two `Favourite` dropdowns in Home Assistant. Only the controller's can carry
lighting, music or steam, because only the controller knows those exist.

## Using both together

### What is the combined system?

**First generation — Kohler Digital Anthem.** A digital valve plus a touchscreen interface.
The valve is the whole product: it has the Wi-Fi, it talks to Kohler's cloud, and the Konnect
app drives it from there.

> ⚠️ **The first-generation touchscreen is not a smart device.** It is an HID with a screen —
> **no Wi-Fi, no Bluetooth, no radio of any kind.** This is the single most common
> misconception about the system. The part with Wi-Fi is the valve.
>
> The useful consequence: **once set up, the touchscreen is optional.** With the valve on
> Wi-Fi and showing in Konnect, you can run a shower entirely from your phone. It is *not*
> optional for getting there — see [Common questions](#common-questions).

**Second generation — Anthem+.** Kohler added things the first-generation touchscreen had no
room for:

- **Coordinating two valve bodies** as one system — a product capability; *this integration
  is built for a single valve*, see [Known limitations](#known-limitations)
- **Zigbee hub for lighting** — the radio is there and Kohler names Sengled as its lighting brand, but **nobody has got lighting working on this hardware yet**; see
  [Known limitations](#known-limitations)
- **Music**, which needs a separate **Kohler amplifier, K-30319** — it is not built into the
  controller
- **Steam**, via Kohler's steam generator

That is more than a touchscreen can host, so Anthem+ is really **a second-generation
touchscreen attached to a Linux system controller** — a separate box that every accessory
plugs into. The controller then plugs into *the same first-generation digital valve*, and
gets its own page in the Konnect app.

**The combined system.** Because the valve is unchanged between generations and the Anthem+
controller is essentially a smarter interface for it, both can be attached at once — the
valve has two ports:

```
Kohler Konnect cloud
│
├─ Digital valve ...................... Wi-Fi   ← the only part with a radio
│  ├─ port 1 → 1st-gen touchscreen ............. HID only: no Wi-Fi, no Bluetooth
│  └─ port 2 → Anthem+ system controller ──┐
│                                          │  same box, two roles
└─ Anthem+ system controller .......... Wi-Fi ──┘  (its own Konnect page)
   ├─ Anthem+ touchscreen
   ├─ amplifier (K-30319) ............. music, sold separately
   ├─ Zigbee radio .................... lighting (never yet made to work)
   └─ steam generator
```

The system controller appears twice on purpose: it is a **client of the valve** on port 2,
and a **cloud device in its own right** over Wi-Fi. That is the whole explanation for why two
things can drive one shower — and why this integration presents two Home Assistant devices.

So an account with both products is almost always **one physical shower reached through two
touchscreens**, not two showers. They stay two Home Assistant devices anyway: they behave
differently and their state arrives on different schedules, so merging them would imply a
consistency that does not exist.

### ⚠️ Five entity names exist on both devices

The most common mistake in a combined setup is grabbing the wrong one. These names appear
twice, once per device:

| Name | On the valve | On the controller |
|---|---|---|
| `Shower` | switch — opens **the valve's own default outlets** | switch — opens **the controller's own default outlets**, a separate setting |
| `Favourite` | select — presets **stored on the valve** | select — favourites **stored on the controller**; a different list |
| `Status` | sensor — `Water Running` / `Paused` / `Warming Up` / `Idle` | sensor — `Water Running` / `Warming Up` / `Idle` |
| `Zone N Temperature` | **number** — the setpoint, writable | **sensor** — read-only |
| `Zone N Outlet M` | **switch** — writable | **binary sensor** — read-only |

The device prefix is what separates them — `switch.anthem_valve_shower` against
`switch.anthem_plus_shower`. Note the last two rows differ in *type*, not just in device: if
an entity you expected to set turns out to be read-only, you have the controller's copy.

> The valve's `Favourite` and the controller's `Favourite` are **different lists**. Valve
> presets are stored on the valve; controller favourites are scenes configured in the Konnect
> app, and only the latter can carry lighting, music or steam.

### Which device to reach for

| You want | Use | Why |
|---|---|---|
| A specific outlet, temperature or flow | **valve** | It takes a raw command word — any outlet, any temperature, any time |
| A whole scene, with lights/music/steam | **controller** | It activates named favourites only; whole scenes or nothing |
| To know whether water is actually running | **valve** | Authoritative, always |

You cannot ask the controller for "outlet 2 at 39 °C", and the valve knows nothing about
music or lighting. That split is the whole reason both devices exist.

### So which do I trigger automations on?

**Use the valve for anything about water.** `Status`, `Zone N Active` and `At Temperature` on
the Anthem Valve device are true whenever water is running, regardless of how the shower was
started.

Use the controller's entities when you specifically mean *"the controller is driving this"* —
for example, only running an automation for showers started from a favourite, or acting on
`Music` / `Steam` or the light groups, which have no valve equivalent.

A useful rule: if the automation would still make sense with the controller unplugged, it
belongs on the valve.

### Common questions

**Will running both break my shower?**

No. The valve treats each port as a source of commands; nothing about having two attached
puts it in a state it does not already handle.

**But Kohler says they can't be used together.**

Ask a Kohler representative or a technician and you will be told no. That is the consistent
answer from people.

The reasons for the spoken answer appear to be practical rather than technical: a combination
Kohler describes is a combination Kohler has to support, test and keep working across
firmware updates. Keeping the generations separate also lets the first-generation product
keep its own place in the range rather than being positioned as something you upgrade away
from.

> ⚠️ Treat this as unsupported. It works, and it is what this integration was built against,
> but firmware updates carry no guarantee and Kohler support is unlikely to help with a
> system wired this way.

**Can I use both touchscreens at the same time?**

Yes. Each screen talks to whatever it is plugged into, and is drawn by that same thing:

```
1st-gen screen  ◄──►  valve
Anthem+ screen  ◄──►  system controller  ◄──►  valve
                            └── accessories
```

A touch becomes a command; the state that comes back tells the screen what to draw — which
outlets to light up, what the interface should show. In practice the round trip is
**effectively instant**, and neither screen is waiting on the other.

**The Anthem+ screen is drawn by the system controller, not by the valve**, and that is the
whole reason the controller exists. The valve has no idea there is lighting, music or steam
in the room, or that there might be a second valve body beside it — it only knows water. The
controller is what bridges the two generations: it holds the picture the valve cannot.

They agree about water because the controller's view of the valve comes from the valve. The
Anthem+ screen simply shows more on top. What the controller can't do is see round the valve
— if the valve is driven from the first-generation screen, the controller finds out the same
way this integration does — so the controller can legitimately show `Idle` while the valve
is running water, and both are telling the truth about their own question.

**So do I have to buy an extra first-generation touchscreen?**

Only if you want the valve reachable from the Konnect app or from this integration — that
requires the valve on Wi-Fi, and the first-generation screen is the only way to put it there
(see below).

Two cases where it costs you nothing:

- **Upgrading from first generation.** Your existing screens are not scrap — keep one and it
  becomes the combined system.
- **Buying Anthem+ with two screens anyway.** Both screens cost the same, so making one of
  them a first-generation unit is a like-for-like swap.

**Can I get the valve onto Wi-Fi without the first-generation touchscreen?**

**No — and this is the one hard requirement.** The valve only raises its Wi-Fi access point,
the access point you join to hand it your network and register it in Konnect, **when told to
from the first-generation touchscreen.** There is no app-side, button, or web route to it.

Plugging an **Anthem+ touchscreen straight into the valve does nothing** — confirmed by
trying it. It is not a first-generation screen and the valve does not answer it.

So the first-generation screen is required *at least once*, to get the valve onto the network.
After that it can be unplugged and the valve stays connected — but you cannot start from an
Anthem+-only system and reach the valve over Wi-Fi.

## Services

### `kohler_anthem_plus.custom_shower`

Starts the shower with the outlets and temperature you choose, sent to the valve as **one
command**. This is the form to use whenever an automation opens an outlet *and* sets a
temperature: the valve cannot take two commands back to back (see
[Known limitations](#known-limitations)), and this sends one.

In the automation editor, add an action, search for **Custom shower**, turn on the outlets,
set the temperature, and optionally turn on **No pausing warm-up**. The same
thing in YAML:

```yaml
action: kohler_anthem_plus.custom_shower
data:
  device_id: 1a2b3c…          # only with more than one valve: the valve device's id
  zone1_temperature: 108      # in your account's unit; the slider covers 80–113 °F
  zone1_outlet_1: true        # outlets you leave out are closed
  keep_on_after_warmup: true  # optional, see below
```

Every field the action takes, with what each one does when you leave it out:

```yaml
action: kohler_anthem_plus.custom_shower
data:
  # Zone 1 — the only required field is the temperature
  zone1_temperature: 108      # required; your account's unit, 80–113 °F or 27–45 °C
  zone1_outlet_1: true        # default false — an outlet you leave out is closed
  zone1_outlet_2: false
  zone1_outlet_3: false

  # Zone 2 — omit the whole zone on a single-zone valve
  zone2_temperature: 104      # default: follows zone1_temperature
  zone2_outlet_1: false
  zone2_outlet_2: false
  zone2_outlet_3: false

  keep_on_after_warmup: true  # default false; see below
  flow: 100                   # default 100; 8–100 % of full flow
```

Every key is flat — the **Zone 1**, **Zone 2** and **Advanced** headings you see in the editor
are display only and never appear in the YAML. Outlets your valve does not have are hidden from
the form, and turning one on in hand-written YAML is an error rather than a silent no-op.

What it does:

* **It states the whole shower.** Every outlet you leave off is closed, on both zones.
  Leaving every outlet off stops the shower. Nothing is taken from what the valve last
  reported, which is exactly what makes it safe to fire from a button.
* **Temperature is per zone**, like the valve's own setpoints and the temperature entities.
  Zone 2's is optional: left unset, it follows zone 1's.
* **It fires once.** A second command during the valve's warm-up hijacks the warm-up onto the
  outlets you wrote, so this action never sends a second command on its own.
* **Flow** is under *Advanced* and defaults to full flow, like every other command from Home
  Assistant. The flow you set holds only until someone presses the flow button on the
  touchscreen, which takes over from then on.
* **No pausing warm-up.** Keeps the shower on after the valve's warm-up is finished.
  Only matters when the valve's warm-up is enabled. On such a valve every outlet command first
  runs the warm-up, and when the water is warm the valve **pauses** for two minutes, just as it
  always does — left alone, that pause ends the session. So on a warm-up-enabled valve a command
  from Home Assistant has never produced a running shower by itself. With this on, the
  integration watches the valve's own reports and, when that pause arrives, sends your outlets
  and temperature again, once. It does nothing if no warm-up follows (warm-up disabled, or the water was already
  warm), if the warm-up ends in a stop rather than a pause, if someone takes over at the wall,
  or if any other command is sent from Home Assistant in the meantime. On the reference
  system the pause is how the warm-up ends — 30 of the 31 captured — so the check is on the
  pause itself, never on the controller's warm-up flag. It has run on one valve, the
  reference K-28212, twice on 2026-09-06 — the pause arrived 35 s and 69 s after the command
  and the shower was back on 1.2 s and 0.8 s later. Please report how it behaves on yours.
  The integration waits up to 20 seconds after the command for the valve to report that the
  warm-up has started. If the valve's first report takes longer than that to come through
  Kohler's cloud, the integration treats the shower as having no warm-up and the pause ends it.
  This is rare: the report usually arrives within a second.

The response carries the two command words it sent, so the action doubles as a way to learn
the word for `send_valve_hex` below.

On a single-zone valve the Zone 2 outlets are hidden from the form automatically, as are
outlets a zone does not have.

> ⚠️ **This can start water.** It writes directly to the valve.

### `kohler_anthem_plus.send_valve_hex`

Sends a command word straight to the valve, for anything the normal controls cannot do. If
what you want is outlets plus a temperature, use `custom_shower` above; this one is for the
rest.

The workflow is copy-and-paste rather than hand-assembly. Set the shower up the way you want
it using the outlet switches and temperature controls, read the resulting code off the
`Zone N Hex` diagnostic sensor, and store that string. Sending it later reproduces that exact
state.

```yaml
action: kohler_anthem_plus.send_valve_hex
data:
  device_id: 1a2b3c…         # only with more than one valve: the valve device's id
  zone1_hex: "0184C801"      # zone 1, 38.8 °C, flow 0xC8 (200) = 100 %, outlet 1
  zone2_hex: "1184C801"      # optional; omitted entirely on a single-zone valve
```

Both fields accept 8 or 16 hex characters. On a single-zone valve the Zone 2 field is hidden
from the UI form automatically.

> ⚠️ **This can start water.** It writes directly to the valve with none of the guards the
> switches apply.

## Features in detail

### Favourites and presets

The valve stores presets; the controller stores named favourites. Both are exposed as
`select` entities, and both are configured in the Konnect app rather than here — this
integration activates them, it doesn't create them.

### Warmup

Kohler's pre-heat feature: run water until it reaches temperature, so the shower is ready
when you step in. The dropdown offers the three modes the app can actually write —
**Off**, **All outlets**, **Selected outlets**.

> **"All outlets" skips a tub filler** (measured): a warm-up that ran the tub filler would
> fill the tub, so the valve leaves that outlet closed and warms through the others.

The protocol defines five modes, including two delayed-start variants. Those remain decodable
because a valve can be holding one, but nothing defines their delay and they are refused as
write targets. If your valve is holding one, it appears in the dropdown while it is in force
and disappears once you change it.

> Which outlets "Selected outlets" refers to is **not readable from the cloud API.** That
> lives in per-zone configuration on the controller's local API.

### Warmup auto-restore

Off by default. Turn it on if your warmup mode keeps turning itself off.

On this installation, warmup kept reverting to **Off** with no visible cause. The cause is now
identified and documented: **ordinary signed-in use of the Anthem Plus controller's local web
UI silently writes the valve's warmup mode to disabled** — a PIN sign-in alone is enough —
every time, as a fixed part of its login routine. It cannot be prevented from outside the
hub's firmware, so putting the mode back is the fix that exists. Reproduced live six times in
one day; the full evidence is in [`gcs/api.md`](gcs/api.md) §3h.

When enabled, this switch sets the mode back sixty seconds after a disable this integration
did not cause — including one discovered only on reconnect, after it happened while the push
stream was down — and writes a journal entry with a window of MQTT traffic either side, which
is how the cause was established in the first place.

It is deliberately cautious. It will not undo a disable this integration performed itself, it
will not fire on a restatement after a reboot, it stops after five restores that fail to
stick, it never writes while water is running, and it does nothing at all unless it has
previously seen the mode enabled.

### Endless Shower

The valve enforces a maximum run time per outlet and closes the zone when it's reached. With
this switch on, the integration re-opens the zone with the same outlets and temperature,
producing a shower that doesn't stop on its own.

> ⚠️ This deliberately defeats a safety-adjacent limit. It is off by default, and you should
> understand why that limit exists on your installation before turning it on.

The integration recognises the valve's cut by timing each zone from when it started flowing.
**Restarting Home Assistant mid-shower keeps that timer** — but only if the zone is still
running the same outlets, flow and temperature when the integration comes back. If anything
changed while it was down, that shower's cut is not restarted (the safe way to be wrong), and
the next shower is timed normally. The cutoff records in the Report Log say which happened:
`flow_resume` or `resume_declined` with the reason.

### The Report Log switch

The one way to capture evidence for a bug report — or to document a healthy run on
hardware this integration has never been verified against. A **Report Log** switch sits on
both device pages (diagnostic section):

* **Switch on** → a new capture file starts.
* **Restart Home Assistant mid-capture** → the same file continues. "It breaks when I
  restart" is a bug report too, so the restart never splits the evidence.
* **Switch off** → the capture ends. The next switch-on starts a fresh file.

The file holds two kinds of record, on one clock, in the order they happened — so one
attachment says both what arrived and what the integration made of it:

| A line with… | is | and carries |
|---|---|---|
| `topic` | a raw MQTT message, exactly as received, before any decoding | `topic`, `payload` (or `payload_b64`), `qos`, `retain` |
| `journal` + `event` | one of the integration's own decision records | `journal` is `cutoff` (the run-time cutoff detector: every zone start and stop, every close it judged, the verdict and why), `warmup` (every warm-up mode change, who wrote it, and what Auto-Restore did about it), `connectivity` (cloud and MQTT failures, retries and recovery), `commands` (every command sent to Kohler and Kohler's answer — so a button that "did nothing" shows whether the command left, and what came back) or `water_usage` (the [Water usage](#water-usage) switch: each switch change; the first-time import and the month it starts from; each request as it went out; and each read with the time Kohler took, Kohler's reply as sent, and every statistics row written) |

The decision records are written whether or not Endless Shower and Warmup Auto-Restore are
on — the switches decide whether the integration *acts*, not whether it *records* — so a
report from an install with both off still shows, for example, a cutoff that was seen and
`skipped` because the switch was off. That is usually the whole answer.

Files land in `custom_components/kohler_anthem_plus/reports/` (a `README.txt` there explains
every record), one per capture, capped at 8 MB with continuation parts. Attach them to a
GitHub issue along with the diagnostics download. **Check them before sharing** — they
contain your device identifiers and show when the shower was used. And note the folder lives
inside the integration itself, so **updating or reinstalling the integration deletes it**;
move files you want to keep first.

> Before 0.4.1 the integration also wrote an always-on developer capture to
> `/config/kohler_anthem_plus_raw/` on every install, and had a **Start new MQTT capture**
> button for it. Both are gone: that was the author's own tooling and now lives outside the
> published integration. If your install still has that folder, a **Repairs** card offers to
> delete it; the files are inert either way. Submit deletes only when the folder holds nothing
> but the files this integration wrote; if anything else is in there, or the delete cannot
> finish, the card says so and nothing of yours is touched.

### Zigbee boards: Adding and removing a board

> **Not publicly available.** Zigbee Anthema boards are not available to install from a release:
> the **Add Zigbee Anthema board** button below does not appear, and the firmware's install page
> and repository are private. *Getting a board* describes them for reference. From *Adding a
> board* on, everything applies to a board that is already set up.

**Getting a board.** If your Kohler account has a Kohler Anthem+ controller, its entry on
**Settings → Devices & Services** shows an **Add Zigbee Anthema board** button, next to **Add hub**,
and the same choice is in the entry's ⋮ menu. It appears after the first Home Assistant restart
that follows your first sign-in, so on a new account or a newly added controller, restart Home
Assistant once. The button adds nothing by itself. It opens four short pages that show how to get a
board ready:

1. **What it is.** A Zigbee Anthema board turns the Kohler Anthem+ touchscreen into a 3-way switch
   for Home Assistant: control your lights' on/off, brightness and color from the touchscreen, or
   use its shortcut to run an automation or switch any other device on and off. The page says what
   you need: a USB-C data cable, a computer with Chrome or Firefox 151 or newer, and your 2.4 GHz Wi-Fi.
2. **Install the firmware.** A link opens the
   [install page](https://frozenmartini.github.io/zigbee-anthema/), where you plug the board
   into your computer, press **Install**, pick its port and enter your Wi-Fi name and password.
3. **Pair it with Kohler Anthem+.** A QR code to scan from Kohler Anthem+'s own web page, with the
   steps that matter: pair one board at a time, unplug the board and plug it back in so it joins,
   and save it into a group of its own. Never save a light that is already listed: that removes
   every light and resets your presets and icons.
4. **Almost done.** The last page ends the button's part. Home Assistant finds the board on your
   network by itself; from there, *Adding a board* below applies.

The board is an **M5Stack NanoC6**, about US$6, from
[M5Stack's shop](https://shop.m5stack.com/products/m5stack-nanoc6-dev-kit). Flashing it needs
Chrome, or Firefox 151 or newer, on a Windows, Mac or Linux computer. It does not work from an
iPhone, iPad, Android phone, Safari or an older Firefox, and the first page says so if your
browser is one of those; the check only advises and can be wrong, and it never stops you.

Every Zigbee board is set up from the network, never typed in: switch the board on while it is on
your Wi-Fi and Home Assistant lists it as discovered under **Settings → Devices & Services**,
under its own name. All boards sit together in one entry called **Zigbee Anthema boards**, and each
board is its own device inside it, so the integration card shows the entry once however many boards
you have.

**Adding a board.** Choose the discovered board and press **Submit**. Submit makes the board
yours: from then on only this Home Assistant can change it. A board accepts this for 10 minutes
after it is powered up, or after a short press of its button. If Home Assistant says the window is
closed, press the board's button once and press Submit again. The first board you add creates the
**Zigbee Anthema boards** entry and ends with Home Assistant's usual Success window, where you can
pick an area. Every later board is added to that same entry and ends with the message "*the board's
name* was added to Zigbee Anthema boards." That message has no area question, so set the area of a
second or later board on its device page.

If a board you already added comes back on a new address (a new router, say), Home Assistant
follows it by itself and restarts that board only. You do nothing.

**Removing a board.** Open the board's device page and choose **Delete** from its menu. Home Assistant
tells the board to give up its claim, so you can add it again later without touching it, and then
removes the board's device, entities, Mode and Lights to control. The other boards are not touched
and keep running. If the board is switched off, or cannot be reached, it is removed anyway, and the
log says to hold the board's button for 10 seconds before adding it again. Deleting the **last**
board removes the empty **Zigbee Anthema boards** entry as well; the next board you add makes a new
one. Deleting the whole entry from the integration card releases every board in it the same way.

**Pausing a board.** To stop one board doing anything while keeping it set up, set its **Mode** to
**None**: its tile then neither follows nor controls your lights, and no tap presses its Button. Its
claim and its Lights to control are kept, so picking Light, Button or Switch again carries on as
before. Disabling the board's device or its entities does not stop the board. Disable and Reload
on the **Zigbee Anthema boards** entry act on every board at once, and so does enabling or disabling
any board entity, because Home Assistant reloads the whole entry for it: every board restarts.

**When a board stops accepting Home Assistant.** This happens when the board's claim was cleared
(the 10-second button hold) or when it was claimed by another Home Assistant. Home Assistant
then asks you to reconnect it: a card in **Settings → System → Repairs** titled with the entry,
**Zigbee Anthema boards**, and a form that names the board. Hold the board's button for 10 seconds,
until its light flashes rapidly (red on newer boards), then press **Submit**. That clears only the
board's claim; its Wi-Fi, Zigbee pairing and settings stay as they are. When several boards need
this, you get their forms one after another: about a second after you finish one, the next opens,
and a form you close without finishing comes back within about a minute. Only the board you are
reconnecting restarts.

Three small limits to know about:

* The Repairs card names the entry, not the board. The form that opens from it names the board.
* If a board is deleted while the **Configure** window is open, its list is ignored when you press
  **Submit**; the other boards' lists are saved.
* If you set boards up with an earlier version, each had an entry of its own, and the first start
  after updating moves them all into **Zigbee Anthema boards** without re-adding or re-claiming
  anything (entities, history, Mode and Lights to control stay). A board whose entry you had turned off
  before updating keeps its entities turned off afterwards: turn them on from the entities list. And if
  the oldest of those entries was the one turned off, the combined entry stays off, so turn
  **Zigbee Anthema boards** on from the integration card.

### Zigbee boards: Mode

A **Zigbee Anthema board** joins the controller's Zigbee network as a light in one of its
light groups, and is its own device in Home Assistant, inside the one **Zigbee Anthema boards**
entry (*Zigbee boards: Adding and removing a board*). Its **Mode**, on the board's device page,
says what that group's tile on the Anthem+ touchscreen does:

| Mode | The tile |
|---|---|
| **Light** | follows your real lights, and controls them |
| **Button** | runs your automations, and clears by itself when they have finished |
| **Switch** | turns on and off, and your automations follow it |
| **None** | does nothing |

The board's page shows both the **Button** and the **Switch** (the Button from Home Assistant
2026.7). The one the Mode is not
using is greyed out (unavailable), and automations that start from it do not run. So you can
keep a Button automation and a Switch automation both turned on, and choose between them with the
Mode alone. In Button and Switch mode the tile's brightness and colour are ignored. Use one board
per light group. Button mode needs Home Assistant 2026.7 or later; on an older version the Mode
offers None, Light and Switch.

### Zigbee boards: Light

In **Light** mode the board keeps its light group and your real lights in step: what the
touchscreen does to the group, Home Assistant does to the lights, and when the lights change some
other way — a wall switch, a scene, an automation — the touchscreen follows. Pick the lights under
**Configure** on the **Zigbee Anthema boards** entry: it shows every board's **Lights to control**
on one page, each list under its board's name (a board whose Mode is not Light says so, and keeps
its list for when it is). Saving restarts only the boards whose list changed; the others keep
running. Nothing happens in either
direction while the Mode is not Light, or while the list is empty. A light that goes unavailable (a
wall switch that cuts its power) counts as off. After a Home Assistant restart the board waits for
lights that have not loaded yet, so the touchscreen does not flicker off and on; a saved light that
Home Assistant no longer knows is named in **Configure**, after its board's name, so you can remove it.

### Zigbee boards: Button

Tapping the tile on presses the board's **Button**. Start an automation with the **Button pressed**
trigger on it:

```yaml
triggers:
  - trigger: button.pressed
    target:
      entity_id: button.zigbee_anthema_33c544_button
```

The tile stays lit while the automations the tap started are running, and **clears by itself when
they have all finished**, but never sooner than 3 seconds after the board turns on, so that the
controller's dimming fade has ended. The touchscreen itself turns the board on about 2 seconds after
your tap, so the tile stays lit for about 5 seconds at the least. Your automation does not need to
turn anything off. The tile **stays lit**
when something went wrong, so you can see it from the shower:

* an automation stopped on an error, or at a **Stop** action set to stop with an error;
* no automation ran for the tap at all — none starts from this Button, or the one that does is
  turned off.

Everything else counts as done and clears the tile: an automation that reached its end; one that
ended early at a condition among its actions, or at a wait that timed out; one that ignored the tap
because its own conditions said no; one that ignored it because it was still running from an
earlier tap (mode **single**). So several automations can share one tile, each choosing its moment
with conditions — morning and evening, say. Only automations that have started count: one whose
trigger is still waiting out a **for** does not hold the tile.

Two more cases count as done and clear the tile: a condition among the actions that Home
Assistant could not check (a template error), which counts as false, as it does in the
automation's own trace; and an automation turned off, or automations reloaded, while it runs.

A tile that stays lit clears when you tap it off on the touchscreen. Tapping it off while
automations are running clears the tile at once; the automations carry on to their end.

**Use the Button pressed trigger — not a State trigger, and not the trigger on the board's device
page.** The Button's state is the time of its last press, and it also changes when the Button comes
back from greyed out: a Mode change, a Home Assistant restart, the board restarting or losing
Wi-Fi. A State trigger and the device page's trigger fire on that, and run your automation with no
tap. Button pressed does not.

**An automation written in YAML needs an `id:`.** From Home Assistant 2026.10.1, an automation without
one keeps no trace, so the board can see when it finishes but not whether it failed: an error in it
clears the tile. On earlier versions such an automation is judged by its running count only, with
the same result: an error in it clears the tile. Automations made in the automation editor always
have an id.

Pressing the Button from Home Assistant — its **Press**, an action, a voice assistant — runs the same
automations, as one more way to start them. The board does nothing then: the tile stays dark.

The Button's `released_by` attribute says how the last tap ended: `finished` (its automations
finished), `zigbee` (tapped off on the touchscreen) or `api` (Home Assistant released it another
way, such as the Mode being changed during the tap). `press` counts the taps since the board
started.

### Zigbee boards: Switch

Tapping the tile on turns the board's **Switch** on; tapping it off turns the Switch off. Start an
automation with a **State** trigger from **Off** to **On**, and add one from **On** to **Off** if
something should happen when the tile is tapped off:

```yaml
triggers:
  - trigger: state
    entity_id: switch.zigbee_anthema_33c544_switch
    from: "off"
    to: "on"
```

Naming the **from** state leaves out the Switch coming back from greyed out. Avoid the device page's
"Switch turned on" trigger: it also fires when the Switch comes back from unavailable (the board
restarted or lost Wi-Fi) while the tile is still on, which runs the automation again for the same
tap.

Home Assistant never clears the tile by itself in Switch mode. Turning the Switch off from Home
Assistant (an automation's action, say) clears it; turning it on from Home Assistant does nothing.
The Switch carries the same `released_by` and `press` attributes as the Button, without `finished`.

### Zigbee boards: Firmware

Each board has a **Firmware** update card on its device page. It shows the version the board runs
and the newest published release of Zigbee Anthema (`frozenmartini/zigbee-anthema` on GitHub), with
its release notes. Home Assistant checks for a new release every 6 hours, without an account or
token. If GitHub cannot be reached it keeps the last answer and logs one warning; until it has had
a first answer it tries again every 15 minutes.

> **Not publicly available.** The Zigbee Anthema firmware repository is private, so on an
> install from a release GitHub reports no published release: the card shows the version the
> board runs and never offers an update.

**Install** downloads the release's image and its `SHA256SUMS`, checks the image against them, and
only then sends it to the board, which checks it again before it switches over. The card shows the
board's progress while the image arrives, then says *installing* while the board restarts, and
finishes when the board reports the new version. Only the latest release can be installed. The
board keeps its previous firmware, and goes back to it by itself if the new one does not start
properly.

If the download fails or does not match, the install stops with the reason and nothing on the
board changes. If the board refuses the image, the card stops and the log says why. If the board
has not reported the new version within 11 minutes, the card stops showing *installing* and a
warning in the log names the version the board does report: wait until the board is online again,
check which version the card shows, and press **Install** again if it is still the old one.

### Zigbee boards: Kohler Anthem+ not following

A **Repairs** card (Settings → System → Repairs) reading "Light group A isn't following" a board
means the board changed its own light, and its light group on Kohler Anthem+ did not follow. The one
cause known is another light added to the board's group on the Anthem+ controller's own web page:
Kohler Anthem+ then ignores what the lights report, so the group stops following. A board must be
the only light in its group.

To fix it, open the controller's own web page, look at the group the card names, and remove any
other light from it. **Power every listed light before you save**: a save while a listed light is
unpowered can make the controller show an error. The card clears by itself the next time the group
follows the board.

Home Assistant waits 20 seconds for the group to follow an On and 7 seconds for an Off, and raises
the card after two changes in a row that it did not follow. Kohler Anthem+ is now and then slower
than that, so two slow changes in a row can show the card when nothing is wrong; it clears at the
next change. Two limits: it notices at the board's next change of its own, not at
the moment the other light is paired, and it does nothing while Home Assistant has no connection to
the Kohler cloud.

### Water usage

One switch on each device page, called **Water usage**, under **Configuration**, **off by
default**. Turned on, it puts your water into Home Assistant's statistics and the **Energy
dashboard**. The numbers are Kohler's own — measured by the
valve's flow sensor, the same litres the Konnect app's usage screen shows — read from the
device's usage history.

**With the switch off, nothing is read.** Turned on, it reads:

* **At once,** when you turn it on — and that first read brings in **everything** (below).
  Turned on between 00:00 and 00:05 UTC, it leaves the read to 00:05.
* **At 00:05 UTC every day,** for every closed day it is missing. It finds those days from
  its own statistic: every closed day after the newest one written, however many that is.
  The day in progress is never written.
* **Each read also checks the last 7 written days again,** in the same request. A day whose
  total Kohler now reports differently (water that reached Kohler late, say) is written
  again with Kohler's number, and the days after it are shifted to match, so Energy keeps
  showing each day as the Konnect app does. Older days are not read again.

A Home Assistant restart reads nothing; the next 00:05 UTC does. A day it could not get
(Kohler did not answer, or Home Assistant was off at 00:05 UTC) is asked for again by a retry
5 minutes later, or by the next day's read, and the days after it wait until it arrives, so a
statistic never has a gap in the middle.

**The first time: the whole history.** When a statistic has no rows yet, the switch asks
Kohler for the monthly totals from January 2022 to today, finds the first month with any
water, and then reads the days from the first of that month — in one request, or in requests
of up to 1,750 days for a longer history, oldest first, each written as it arrives. The first
row is the **first day with water**: Kohler's history can start with a run of zero days, and
those are skipped. From that day on, every day is written, days with no water included. For
example, a history whose first water was on 16 July 2026 (15.6 gallons) starts there, and a
shower-free day in August is a row of 0 between the showers. If Kohler has no water at all for
the device, nothing is written and nothing is retried; the next 00:05 UTC read asks again. If a
request fails part-way, the days already written stay and the retry continues from the newest
one.

> On an account that has only a valve, the monthly read goes to the valve's own usage history.
> The same long read works on a valve: one request for 1,767 days (January 2022 to November
> 2026) came back whole, zero days included. If Kohler ever refuses it, the switch retries as
> above and writes nothing until it works. The refusal, with Kohler's reply, is in the
> [Report Log](#the-report-log-switch): turn on the valve's **Report Log** switch, then turn
> **Water usage** off and on. Open an issue with that file if you see this.

**If you already have a statistic for this water.** Before turning the switch on:

* **Ours, from an earlier build:** it is the same statistic, and the switch carries on from
  its newest row, so nothing is counted twice. The earlier build kept only a few days, so the
  older history is not there. To bring all of it in, open **Settings → Tools → Statistics**,
  find `<device> water usage daily`, and delete it; the switch then writes it whole (turn it
  off and on, or wait for 00:05 UTC). The earlier build's `<device> shower time daily` is no
  longer kept up (below); delete it too. Home Assistant
  has no way to delete only a date range, so it is all or nothing.
* **Another integration's** (a meter, a template, a different Kohler integration): take it out
  of the Energy settings so the same water is not counted twice. Its data stays in Home
  Assistant; it is just no longer in Energy.

**What you get, per device:**

| | Water |
|---|---|
| **Water usage** | `<device> water usage daily`, `kohler_anthem_plus:water_daily_<device id>` |

The name still says "daily" because it is the name this switch has always used for its daily
rows; keeping it means a statistic from the earlier build is the same statistic, and your
Energy entry and dashboards keep pointing at it.

* **Water** is in **US gallons** when your Konnect account uses Standard units, otherwise
  litres, and it **keeps the unit it was first written in**. If you change the account's unit
  in the Konnect app later, the statistic stays in its old unit, so its history and its new
  days are never mixed: Home Assistant cannot convert an integration's statistic. To switch
  it to the new unit, reload the integration (the unit is read at setup), then delete the
  statistic in **Settings → Tools → Statistics**. The switch then imports the whole history
  again in the new unit.
* **Shower time is not written.** Kohler's history has it, but Home Assistant has no place
  that shows it the way Energy shows water, so it is left out for now. A `<device> shower time
  daily` statistic from an earlier build is no longer updated; delete it under **Settings →
  Tools → Statistics** if you like.

**The Energy dashboard.** Turning the switch on adds its water to **Energy → Water →
Individual water devices**, unless it is already there. A device with no water in Kohler's
history yet is listed with no data, and the Energy settings may flag it, until its first
day with water is read. Turning the switch off stops its
reads and leaves its statistic and its Energy entry as they are, so the history stays.
Turned on again, it fills every closed day it missed while off.

**If you deleted rows in the middle.** The switch plans from the newest row, so it does not
look for a hole between older rows. To rebuild a statistic, delete it whole (Settings →
Tools → Statistics) and the switch refills it.

**Controller and valve on the same account.** The controller's switch is the only one. The
valve's litres are the same water, so a second switch would only count it twice: with a
controller on the account the valve gets no Water usage switch. A valve-only account keeps
its valve switch. If you turned the valve's switch on in an earlier build, it is removed from
the entity list at the next start, and its two statistics and its Energy entry are yours to
remove once: **Settings → Tools → Statistics**, and the Energy settings.

**Upgrading from the build with two switches.** There used to be two switches on each
device, **Water usage** and **Water usage daily**. The first, the earlier switch that read
after each shower, is gone and is removed from the entity list at the next start. The
second is now simply **Water usage**, and it keeps its entity and its statistics. The gone
switch's two statistics, `kohler_anthem_plus:water_<device id>` (`<device> water usage`)
and `kohler_anthem_plus:shower_time_<device id>` (`<device> shower time`), stay in Home
Assistant until you delete them under **Settings → Tools → Statistics**; take
them out of the Energy settings too, so they are not counted next to the new rows.

**Hours and days.** Kohler keeps **one total per UTC day** and nothing finer. Each whole
closed day is written at noon UTC, so it falls on the same date as the Konnect app's day for
anyone from UTC−11 to UTC+11 (5 am in US Pacific summer time). A shower is filed under the UTC
day it ends.

**Which device.** On a system with both, the controller's figures are the ones the Konnect
app's controller screen shows; the litres are identical on both.

> Adding to the Energy dashboard uses a part of Home Assistant that is not meant for
> integrations, and a Home Assistant release could change it. If it fails, a warning in the
> log says so and everything else works: add the statistic yourself under **Individual water
> devices**.

#### Why water usage is daily, not per shower

An earlier build of this switch read Kohler right after each shower and wrote the water in
the hour the shower ended, which put an evening shower on your own date. It was dropped before
any release, for one reason: **Kohler keeps one total per UTC day and no shower times**, so
water that a per-shower read missed (a failed read, a restart, a day or more with Home
Assistant off) can only be filled back as whole Kohler days, never as the showers it was.
Whole days are what the switch writes, and they match the Konnect app's days row for row.
The cost is that an evening shower can fall on the next UTC day: 5 PM to 5 PM in US Pacific
summer time, 4 PM to 4 PM in winter.

Because each read starts after the statistic's newest row, a day missed, a day written and a
day missed again are all filled at the next read; nothing is lost. A hole you made yourself by
deleting rows in the middle is the one thing it does not look for.

More: [Water usage: guide, how-to and how it works](water_usage.md), and the full
[decision record](decision_water_usage_per_day.md), with the comparison numbers and the gap
cases.

## Requirements

* Home Assistant **2025.11** or later
* A Kohler Konnect account, with the shower already set up in the Konnect app
* **Internet access.** Control is cloud-only for both products. If Kohler's cloud is
  unreachable, nothing here can turn the shower on or off.

The only Python dependency is `paho-mqtt`, installed automatically.

## Install

This integration is **not in HACS's default store.** Add it as a custom repository.

### Via HACS

1. In HACS, open the ⋮ menu and choose **Custom repositories**
2. Add `https://github.com/frozenmartini/kohler-anthem-plus`, category **Integration**
3. Find **Kohler Anthem Plus** in HACS and install it
4. Restart Home Assistant

> HACS installs from **releases**, not from the latest commit.

### Manually

Copy the repository's `custom_components/kohler_anthem_plus/` directory into the same path in
your Home Assistant configuration directory, then restart Home Assistant. The folder name must
remain exactly `kohler_anthem_plus`.

## Setup

**Settings → Devices & Services → Add Integration → Kohler Anthem Plus**

1. **Sign in** with your Konnect username and password. Credentials are exchanged for a token;
   the password is not stored.
2. **Confirm your valve model** (only when needed). The integration works out the valve model
   from your account, including an Anthem+ controller with one or two valves, and then skips
   this question. It asks only when it cannot tell, with K-28212 pre-selected.

Temperature and water units are read from your Konnect account, not chosen here — set them in
the Konnect app and they follow.

The Kohler account has no Configure dialog — every setting that can change after setup is an
entity on the device page (`Endless Shower`, `Warmup`, `Warmup Auto-Restore`), where automations
and dashboards can reach it too. The **Zigbee Anthema boards** entry has one, for each board's Light
mode: every board's **Lights to control** on one page (see *Zigbee boards: Light*).

Zigbee boards are not typed in here: Home Assistant finds each one by itself as a discovered device,
and it is removed with **Delete** on its device page. If your account has a Kohler Anthem+ controller,
**Add Zigbee Anthema board** on this entry shows how to get a board ready to be found (see *Zigbee
boards: Adding and removing a board*). That button is not publicly available, and does not appear
on an install from a release.

### Diagnostics

Every device page and the integration card have a **Download diagnostics** button. It
produces one JSON report describing the whole installation — model and outlet split as
detected, what each device is reporting, configured limits — with credentials and account
identity redacted. Kohler's device ids stay in: they name every Konnect product (a valve, a
controller, a faucet, a toilet) and label every cloud message with the device it is about,
which is how the report tells one valve from another; they open nothing on their own.
For Zigbee boards, the integration card's report holds every board, and a board's own device page
reports only that board. The board's token is redacted in both.
On an Anthem+ controller the report shows, for each zone, the outlet count the controller
reports (`configuredoutlets`), `portsavailable`, how many outlet slots have a type set, and the
firmware of each zone's valve, so a two-valve house can be told apart from a one-valve one.
It also lists `valve_models`, the valve model or models detected for each controller.
If you're on hardware other than a K-28212,
attaching that file to an issue is the single most useful thing you can send.

## Automation examples

**Notify when the shower is up to temperature**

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

**Start a favourite from anywhere**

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

**Open an outlet and set its temperature, from one button**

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

One action, one command to the valve. In the UI editor this is the **Custom shower** action
with zone 1 outlet 1 on and the zone 1 temperature set; no YAML needed.

**Why not an outlet switch followed by a temperature change?** Every command carries the
complete state of both zones, and the integration fills that in from the valve's last report,
which arrives about a second *after* a command is accepted. Two valve commands back to back
build the second from the state before the first landed — here, a temperature change built
from "no outlets open", which closes the outlet you just opened
([issue #1](https://github.com/frozenmartini/kohler-anthem-plus/issues/1)). With the valve's
warm-up **off**, a delay makes the two-step form work:

```yaml
      - action: switch.turn_on
        target:
          entity_id: switch.anthem_valve_zone_1_outlet_1
      - delay: "00:00:03"
      - action: number.set_value
        target:
          entity_id: number.anthem_valve_temperature_zone_1
        data:
          value: 108
```

Three seconds is enough on every system seen. **With warm-up on, no delay helps:** a command
during the warm-up replaces the warm-up outlets with the ones you wrote, and a command after
the warm-up's pause is built from that pause, which has no outlets, so it ends the session.
Use `custom_shower`.

The raw equivalent is `send_valve_hex` with a hand-built word:

```yaml
      - action: kohler_anthem_plus.send_valve_hex
        data:
          zone1_hex: "01A6C801"   # 0x1A6 (422) = 42.2 °C = 108 °F, flow 100%, outlet 1
```

Zone 2 is re-sent as it stands when `zone2_hex` is omitted. Build the word from the *Zone N Hex*
diagnostic sensor: change the last byte for outlets (`01`, `02`, `04`, and sums), and the
temperature per the [hex reference](gcs/valve_hex.md) — or read it off `custom_shower`'s
response.

**Pre-heat when you leave work**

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

**Alert if the push stream drops** — this is about *your* connection to Kohler.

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

**Alert if the valve drops off Kohler's cloud** — a different fault, and the one that needs
you to go and unplug something. `Valve Reachable Online` is a text sensor; its `reachable`
attribute carries the plain true/false to trigger on.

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

⚠️ **Do not trigger on `unknown`.** That state means the check has not run yet — usually just
after a restart — not that anything is wrong. The same goes for the attribute being empty.

## Troubleshooting

**Entities are unavailable, or state is stale.** Check the `MQTT Connection` diagnostic binary
sensor on either device. Control is cloud-only, so an internet outage or a Kohler-side problem
takes everything with it. The integration reconnects and reseeds from REST on its own.

### When a device drops off the cloud

Connectivity has separate meanings: our account-level MQTT stream, each device's cloud
reachability, and the physical valve link reported by its controller. One working link does
not prove the others are working.

| Diagnostic | Default | Meaning |
|---|---|---|
| MQTT Connection (both devices) | Enabled, hidden | Our shared push subscription is connected |
| Valve Reachable Online | **Enabled, visible** | Text: whether the valve is reachable, and when it was last heard from or checked — see below |
| System Controller Reachable | Enabled, hidden | Cloud/own MQTT, or a successful no-PIN local liveness check |
| Connection Last Checked (both devices) | Enabled, hidden | When that device's reachability was last verified. A timestamp sensor, so `last_changed` is not needed to read it |
| Valve Connected to System Controller | Disabled, hidden | The controller's physical valve-port link |
| Valve 2 Connected to System Controller | Disabled, hidden | Created only after a second physical valve port has actually reported connected; retained thereafter |

#### Valve Reachable Online

Kohler's cloud cannot tell this integration that the valve has dropped off the internet: every
push message comes *from* the valve, so a disconnected valve just goes quiet, and a quiet valve
looks the same as an idle one. So the integration asks. When the valve has sent nothing for
three hours it makes **one cloud call** to Kohler and reads back whether the valve is connected.
Every message the valve sends restarts the three-hour wait, so a valve in daily use is rarely
asked at all. This sensor shows the answer.

"Heard from" means the valve's own message. A routine three-hour check of a valve that stayed
connected does **not** count as hearing from it, so the time keeps pointing at the last time the
valve really spoke. A check counts only when it brings news: the first connected answer after a
Disconnected or after a Home Assistant restart.

| State | Meaning |
|---|---|
| `Connected` | Heard from within the last hour |
| `Connected, last checked 5:51 AM` | Still connected, but quiet: the last message was at that time. The date is added when it was not today |
| `Reconnected, waiting for shower` | Kohler's cloud has the valve connected but holds no state for it yet (see *A blank record* below). Commands work; the valve's reply to the next one fills the state in |
| `Disconnected, last heard 1:46 AM, last checked 5:12 AM` | Kohler's cloud cannot reach the valve. *Last heard* is the valve's last message; *last checked* is the last time Kohler's cloud answered "Disconnected", so you can see the integration is still looking. A failed call (Kohler itself unreachable) does not move it |

Its `reachable` attribute is true or false (empty before the first answer), and `last_heard`
gives the time in full. In earlier versions this was an on/off sensor. The text sensor is a
new entity: the update removes the old one and adds this one, enabled and visible, with a new
entity id (search for **Valve Reachable Online**; the examples below use
`sensor.anthem_valve_valve_reachable_online`). An automation or dashboard that used the old
sensor needs the new entity, and the `reachable` attribute instead of `on` or `off`.

**How often it calls Kohler, and what that costs.**

* **While connected:** at most **8 calls a day** per valve (one every three hours of silence).
  Fewer while the valve is in use.
* **While disconnected:** retries after 1 minute, then 2, then every 5 minutes. After an hour
  they slow to every 15 minutes; after a day, hourly. Retries are part of recovery and run
  whether or not this sensor is enabled.
* **What it costs:** only the calls themselves. This integration is built to call Kohler's cloud
  when you control the water and otherwise just listen to the push (MQTT) messages the valve
  sends. This sensor adds one cheap call every three hours of silence, so the cost is a few more
  cloud calls, not a price. Leaving it on is the intended setup.

**Turning the sensor off stops the three-hour call.** With **Valve Reachable Online** disabled
the valve gets no quiet-hours check, so a valve that drops off the cloud while nothing is using it
is no longer found within three hours: it is found at your first command, which fails as offline
and then starts recovery. See *Disabling a diagnostic* below for exactly what keeps running.

⚠️ **An Anthem valve comes back online much more slowly than an Anthem+ controller.** After a
Kohler cloud outage or a Wi-Fi drop, an Anthem+ controller is normally back within a few
minutes. The Anthem valve can take **hours, or never come back on its own**. A power cycle —
unplug the valve, then plug it back in — usually brings it back online right away. Until it is
back, the shower still works at the wall, but nothing here can control it.

All are diagnostic entities. Their names can change without changing existing unique IDs.
Disabling a diagnostic does not disable recovery: the coordinator owns the watches.

**Disabling a diagnostic.** Disabling a device's reachability sensor turns off its three-hour check. With **Valve
Reachable Online** disabled the valve gets no quiet-hours check; with **System Controller
Reachable** disabled, the controller gets none. Recovery is unchanged: recovery after an MQTT
drop, retries during an outage, and the check when the controller reports water on but the
valve stays silent all still run. The cost is that an outage on a quiet device is no longer
found within three hours. It is found at the first command instead, which fails as offline
and then starts recovery. The controller's check also reads its valve-port links, so with
System Controller Reachable disabled, **Valve Connected to System Controller** (if you
enabled it) is refreshed only on a reconnect or a recovery. A valve check is one cloud call
and a controller check two, at most eight a day each and fewer while the device is in use.
Re-enabling the sensor takes effect at the next three-hour point, with no reload.

Normal operation remains push-driven, with no routine state polling. Three hours without
a device message triggers one reachability check (unless its reachability sensor is disabled,
above); silence itself never means offline.
A controller reporting water ON without a valve message for a minute can also trigger a
valve check (healthy contradiction checks have a 30-minute cooldown).

An explicit disconnected cloud answer or device-offline command response makes that device's
controls and operational readings unavailable. A failed API request instead preserves the
last diagnostic answer with `stale`/`last_error`, or unknown if none exists. MQTT loss
makes cloud-controlled operational entities unavailable across the account. Diagnostic
answers and Home Assistant-owned preferences remain accessible.

Recovery checks run after **1 minute, then 2 minutes, then every 5 minutes**. After an hour
they slow to every 15 minutes; after a day, hourly. MQTT gets one immediate reconnect
attempt before that backoff. Cloud failures share an account recovery gate, and server
`Retry-After` is respected. A device push or manual refresh can accelerate recovery.
Logging is paired: **a recovery is only announced if the loss was announced.** One warning
when something goes, one when it comes back, a long-outage informational message if it stays
away, and nothing per attempt. A restart is not an outage and says nothing at all — see
[what you see](#what-you-see-power-loss-internet-loss-and-a-restart) below. Rejected account
credentials suspend retries and request reauthentication.

#### What you see: power loss, internet loss, and a restart

Two diagnostics answer different questions, and the pair is what tells these cases apart.
`MQTT Connection` is **our** link to Kohler; `Reachable Online` is **that device's**. One
working does not imply the other.

| What happened | MQTT Connection | Reachable Online | Logged |
|---|---|---|---|
| **Home Assistant restarted**, or the integration reloaded | Reconnects within seconds | Re-verified within seconds; `Connection Last Checked` moves to now | **Nothing.** Nothing was lost, so nothing is announced |
| **Your internet, or Kohler's cloud, is unreachable** | Off, account-wide | Last answer preserved with `stale` / `last_error`; the valve's moves to `Connected, last checked <time>` after an hour | `Kohler cloud is not responding; it will be retried automatically`, and `Kohler MQTT disconnected; reconnecting`. One each on return |
| **One device loses power**, or otherwise stops reporting to Kohler | Unaffected — still connected | That device only: the valve's reads `Disconnected, last heard <time>`, the controller's is off; the other device is untouched | `Kohler <valve\|controller> <id> is unreachable through the cloud`, and `connectivity recovered` when it returns |

So: **everything unavailable at once is your side or Kohler's; one device unavailable is that
device.** Controls and operational readings go unavailable in both outage cases; diagnostic
answers and Home Assistant-owned preferences stay readable, which is why the table above is
still worth looking at during an outage.

**A blank record from Kohler's cloud.** Kohler's cloud can say the valve is connected while
holding a fresh record for it with every state field empty — seen once, after a short
reconnect, and it stayed empty until the valve was next used. The valve stays usable through
it: commands go through, its readings stay available, and the valve's answer to the first
command fills its state back in.

What the valve itself last reported wins over the blank record. A zone keeps what Home
Assistant last saw — from the valve's own status message, or from the last complete read of
Kohler's cloud — when little can have been missed since: the cloud never reported the valve
offline, the new record was made within 10 minutes of it (or before the valve's report, which
is then the newer of the two), and Home Assistant's own connection to Kohler was down for no
more than 10 minutes in total. Otherwise that zone reads unknown, and a command treats it as
closed. A zone the valve reported keeps its temperature; any other
zone's temperature reads unknown, and a command that has to send one uses the valve's own
default temperature — the one you set in the Konnect app, which is what the app sends too.

While the outlets are unknown, a warm-up change is refused, since Home Assistant cannot tell
whether a shower is running. The Warm-up selector itself reads unavailable until the valve
reports its warm-up mode. Warm-up restore and the Endless Shower restart wait until the state
is complete again; a custom shower set to keep running after warm-up does not resume itself
over a blank record. The log says `Kohler's cloud holds a blank record for it` once per
record, and `Valve Reachable Online` reads `Reconnected, waiting for shower` until the valve
reports.

`Connection Last Checked` is what tells a *stale* answer from a *current* one. `Reachable
Online` holds its last answer through a failed check rather than flipping to "unreachable" on
one bad request, so during an outage it can read reachable while being hours old. The
timestamp is the thing that says so. It is also why that entity stays **available while its
device is not** — the moment you most want to know when the last check ran is the moment the
device is down.

⚠️ **A restart used to announce a recovery.** In releases before this one, a plain restart or
reload logged `connectivity recovered` for every device and, on an unlucky boot, `MQTT
connection recovered` as well — announcing a recovery from an outage that never happened. If
you are reading back through older logs, those lines mean nothing was wrong.

For a controller cloud failure, one local `get_hub_version_info` read can distinguish
a locally alive controller from an unreachable one. It uses an unambiguous discovered
`.local` hostname (the default only on a single-controller account), a three-second timeout,
and no redirects. **No PIN, sign-in, local control or configuration write is involved.**
Local success does not make cloud controls available. Physical-link failures do not disable
unrelated controller music/light/steam readings; no controller-to-cloud-valve mapping is guessed.

On return, the integration reads current state and required metadata before restoring control.
Incomplete reads retry. Newer device pushes win over older REST responses. Normal commands
are never queued or replayed; old custom-shower resumes and cutoff restart tasks are canceled,
and session timing/masks are forgotten. An explicit stop is still attempted best-effort,
but no cloud integration can guarantee delivery during an outage.

Warmup Auto-Restore is the limited exception for a **setting**, never a water-start command:
a previously eligible pending restore survives disconnection/restart. It waits for confirmed
disabled warmup plus fresh idle state, then its normal 60-second delay and read-back. A
running shower waits for a fresh idle event, without polling solely for that purpose.
An intentional Home Assistant disable or switching Auto-Restore off cancels the pending
intent. A remembered mode alone does not create a new restore on startup.

For a broken device awaiting repair, leaving the integration enabled costs only hourly checks
after the first day. There is no automatic disable or repeated repair nag. You may disable the
whole integration from Settings if none of its devices are needed; that also disables its
healthy devices and automations.

The Report Log switch includes connectivity events in the same capture episode as raw MQTT
and the other decision trails until switched off. Restart continues that episode; normal size
limits create continuation parts. Enabling it mid-outage records the current baseline.

**Home Assistant keeps asking me to sign in again.** Kohler's identity provider rotates the
refresh token on every use. If another tool is refreshing the same grant, it invalidates the
copy Home Assistant holds. Give this integration its own sign-in.

**The Warmup dropdown has an option I didn't expect.** Your valve is holding one of the two
legacy delayed-start modes. It's shown so Home Assistant can display the true state, and it
disappears once you select something else. You can't select it.

**The shower stops after about fifteen minutes.** That's the configured maximum run time, and
it's working as designed. `Zone N Outlet M Max Run Time` shows the ceiling per outlet. The
`Endless Shower` switch will re-open the zone if you want that behaviour.

**Zone 2 entities are missing.** Expected on a single-zone valve — K-28209 and K-28210 have
one zone.

**Temperature is in the wrong unit.** It follows your Konnect account. Change it in the
Konnect app.

## Known limitations

* **Cloud-only.** No local control path exists for either product. The controller's local API
  can read configuration but cannot actuate anything.
* **No flow entity.** The codec handles flow correctly and the valve honours a flow byte, but
  the Anthem Plus touchscreen overwrites both temperature and flow, so a Home Assistant
  setpoint could not be relied on to stay put. Use `custom_shower`'s *Advanced → Flow*
  field, or `send_valve_hex`, if you need it.
* **Music, lighting and steam are read-only.** The controller exposes them as state (the
  lights as three read-only light group sensors); driving
  them means activating a favourite that includes them. This is the limit of what **Konnect**
  exposes, not what the hardware can do.
* **Which controller fronts which valve is not knowable.** Nothing on the cloud side says
  it, so on an account with more than one valve or more than one controller the valve's
  `Status` no longer folds in a controller-initiated warm-up — it reads the valve alone and
  reports `controller_warmup: null`. With exactly one of each they are assumed to be the
  same shower, as before.
* **Two valve bodies.** Anthem+ can run two bodies as one system. Showers, favourites and
  water usage work the same as with one: a shower runs as a favourite, the simple shower is
  the default, and the controller's water usage history covers both bodies. The controller
  has only zone 1 and zone 2, so with two valves each valve is a whole zone; see
  [Two valves on the Anthem+ controller](#two-valves-on-the-anthem-controller). Nothing here
  commands one valve on its own, and nothing here has yet been tried against a two-valve
  house. A body given its own
  touchscreen can join the cloud as its own valve; it then gets its own device here, like the
  two valves in [Katherine Dubé's (kedube) fork](https://github.com/kedube/ha-kohler-konnect). See
  [`architecture.md`](architecture.md) on `parts.valve1` / `parts.valve2`.
* **Lighting is unproven.** Anthem+ has a Zigbee radio and Kohler names Sengled as its lighting
  brand, without listing any models. Sengled has wound down as a company, though the bulbs are still sold — the
  real gap is that no Sengled bulb has ever been tried here. The one attempt used Philips Hue
  and did not pair. See [`hub/lighting.md`](hub/lighting.md).
* **Anthem Plus firmware 3.13 ends favourites early.** A Kohler bug: the controller drops a
  running favourite at an unpredictable moment, anywhere from seconds to minutes in, and leaves
  the water running. The touchscreen leaves favourite mode too, and the `Favourite` dropdown
  follows it back to `Off`. The water then runs until you stop it, or until the valve's own
  run-time limit. See [`hub/firmware_changes.md`](hub/firmware_changes.md#-favourites-drop-out-early-on-313--a-kohler-bug).
* **Warmup's selected outlets can't be read** from the cloud API.
* **One valve command at a time.** The valve reports a command back about a second after
  accepting it, and the next command is built from that report. Two valve commands inside that
  second undo each other — the second one closes what the first opened. With the valve's warm-up
  off, a `delay:` of about 3 s between valve actions (outlet switches, temperature, the Shower
  switch, favourites) is enough. With warm-up on, no delay makes a two-step automation work — a
  command during the warm-up hijacks it onto the outlets you wrote, and one after the warm-up's
  pause ends the session — so send everything in one command: the `custom_shower` action, or a
  single `send_valve_hex` word. The failure mode is water off, never water on.
* **Tested on specific firmware.** See below.
* **Water usage is daily at Kohler's end.** Kohler's history has one total per UTC day, so
  the [Water usage](#water-usage) switch writes one row per UTC day, each closed day whole at
  noon UTC; nothing finer exists to read.
* **The API is undocumented** and Kohler can change it without notice.

## Tested against

| Device | Firmware |
|---|---|
| Anthem Plus controller | 3.13, and 2.88 before it |
| Anthem valve | 00.74, valve body 10 |

A Kohler firmware update can change behaviour, and 3.13 did. What changed is in
[`hub/firmware_changes.md`](hub/firmware_changes.md).

The integration has worked well for multiple users so far. If you hit an error, please
[open an issue](https://github.com/frozenmartini/kohler-anthem-plus/issues) and let us know —
turning on the [Report Log switch](#the-report-log-switch) first makes it much easier to
diagnose.

## Documentation

[`docs/`](./) is a full protocol reference, not just integration notes.

| Document | What's in it |
|---|---|
| [`INDEX.md`](INDEX.md) | Index, and how to read the rest |
| [`architecture.md`](architecture.md) | **Start here.** The two-device model, topology, and why most confusion comes from conflating them |
| [`gcs/valve_hex.md`](gcs/valve_hex.md) | The valve command word, byte by byte |
| [`gcs/api.md`](gcs/api.md) | The valve's REST API |
| [`hub/cloud_api.md`](hub/cloud_api.md) | The controller's cloud API |
| [`hub/local_api.md`](hub/local_api.md) | The controller's local LAN API, and what it can't do |
| [`hub/lighting.md`](hub/lighting.md) | Lighting and Lumiwave |
| [`case_studies/`](case_studies/) | Real showers, worked through message by message |

The case studies are where the reasoning lives. They're how the run-time cutoff behaviour,
the zone interaction bugs and the valve reboot fault were each established, and they show
their working rather than just stating conclusions.

## Prior art

[`prior_art.md`](prior_art.md) credits the two projects this one started from —
[kohler-konnect-ha](https://github.com/kenyonj/kohler-konnect-ha) and
[kohler-anthem](https://github.com/yon/kohler-anthem) — and records where their readings
differ from what the wire actually does.

Those differences are framed as method rather than recency. All three projects worked from the
same app; this one additionally checks every claim against captured traffic, and where the
app's source and the wire disagree, the wire wins. That cuts both ways — two of the superseded
readings are this project's own earlier guesses.

## Contributing

Issue reports from **different hardware** are the most useful thing anyone can contribute.
A single-zone valve, a four-outlet valve, or a valve with no controller in front of it would
each test paths that have never run outside their own source code.

If you're reporting a problem, turn the [Report Log switch](#the-report-log-switch) on
before reproducing it and attach the file it writes — the raw traffic and the integration's
own decisions, together, are what make a report diagnosable. Check it for anything you'd
rather not share before attaching it; it contains your device identifiers.

## License and trademarks

The [source code for this project is licensed under the MIT License](../LICENSE).

The root README, original integration logo and branding, and everything in
[`protected-assets/`](../protected-assets/) are not licensed under the MIT License. See
[NOTICE.md](../NOTICE.md) for the permissions that cover normal use, installation, development,
and contribution to the original project.

Kohler, Anthem, Anthem+ and Konnect are trademarks of Kohler Co. This project is not
affiliated with, authorised by, or endorsed by Kohler Co., and is not a supported product.
