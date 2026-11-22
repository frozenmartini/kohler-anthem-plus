# Kohler Konnect — **GCS** (Anthem Wi-Fi valve) API notes

Companion to [`../hub/cloud_api.md`](../hub/cloud_api.md). Same auth, headers, and base URL
(see that doc §1). SKU string: **`GCS`**. This account's GCS device: `gcs-sio32343h7`.

Derived from the Konnect 3.0.1 decompile + the `kohler-anthem` library + the working
`kohler-konnect-ha` integration. **Not** all live-tested — marked where relevant.

> **Valve hex lives in [`valve_hex.md`](valve_hex.md), not here.** That document is
> capture-derived and authoritative; the byte tables that used to appear in this file were
> decompile-guesses and two of them were wrong. See
> [Superseded readings](valve_hex.md#superseded-readings) for what changed and why.

---

## 1. GCS is architecturally the opposite of the HUB

- **GCS** = the **digital valve body itself**, with built-in Wi-Fi (and likely Bluetooth).
  The Konnect app talks to *this valve* directly. It has **no "run my default"** — every
  start must specify the exact valve state. **There is no `gcs/valvecontrol` / bare on-off.**
- **HUB** ("Anthem Plus") = **valve + a Linux system controller** that additionally
  integrates music, lighting, and steam — hence the "Plus". The Konnect app sends commands
  to *the controller*, which drives its valves. A bare
  `valvecontrol {valveOnOff:"ON"}` runs the controller's own stored default.

The HUB also serves a **local** REST API on the LAN for reading crude state and reading or
writing configuration — but **no control** can be sent over local HTTP. See
[`../hub/local_api.md`](../hub/local_api.md).

Most Home Assistant Kohler Konnect integrations only support GCS, because the upstream
`yon/kohler-anthem` library only reverse-engineered the GCS device.

Full GCS command set (`ApiConstant.java`): `solowritesystem`, `controlpresetorexperience`,
`startpreset`, `writepreset`, `createpreset`, `writeoutletconfig`, `valvereset`, `warmup`,
`factoryreset`, `writeuiconfig`, `uiconfigsuccess`, `bathfillervolume`.

> ## ⚠️ IMPORTANT — `action:"Off"` pauses **and** clears the active preset
>
> `{preset, action:"Off"}` does **two** things, and both matter:
>
> 1. **Byte 3 → `0x40` (PAUSE)** on every zone the preset is driving. Not `0x00`. It
>    *pauses*; it does not stop. The temperature byte survives.
> 2. **`presetOrExperienceId` → `0`** — whatever preset was active is cleared.
>
> **The valve's run-time cutoff performs this same `action:"Off"`.** Verified live
> 2026-08-13 by driving a two-zone preset and firing `action:"Off"` by hand: the resulting
> words were byte-identical to a real cutoff apart from the setpoint. So a run-time limit
> does not close an outlet — **it ends the experience.**
>
> The consequences follow from that single fact:
>
> * A **preset-driven** session loses **every zone the preset drives**, because a preset is a
>   two-zone object — each carries a 6-hex word for `Valve1` *and* `Valve2`.
> * A **directly-driven** session (`presetOrExperienceId: 0`) has no preset to end, so only
>   the zone that fired is paused.
> * Anything restoring a session must replay the state captured **before** the cutoff. By the
>   time the pause is visible, the masks are already gone.
>
> Contrast `solowritesystem` with mask `0x00`, which is a genuine stop: byte 3 `0x00`, preset
> id untouched. The two are distinguishable on the wire, which is what made the
> identification possible. Details: [Stop — `action:"Off"`](#stop--actionoff-is-verified-2026-08-13-and-it-pauses-rather-than-stops).
>
> A `0x40` pause on its own does **not** imply a preset was involved — the touchscreen's own
> pause button produces `0x40` with `presetOrExperienceId` already `0`. It is the
> *combination* of `0x40` **and** a preset id changing to `0` that identifies an ended preset.

### The preset id survives outlet changes — it marks a *session*, not a *state*

**`presetOrExperienceId` says which preset was last started, not what is currently open.** It
persists across outlet additions and removals, so it goes stale the moment anyone adjusts the
shower:

```text
19:52:48  preset=1  open: 4          preset 1 activated (it defines outlet 4 alone)
20:22:15  preset=1  open: 3 4        outlet added — id still 1
20:34:23  preset=1  open: 3 4 5      id still 1
20:44:44  preset=1  open: 2 3 4 5    id still 1, state now nothing like preset 1
```

**Never restore a session by re-activating the stored preset id.** Doing that at 20:44 would
have reopened outlet 4 alone and dropped three outlets. The outlet masks are the only
trustworthy record of what was running.

#### What actually clears it: **any `40`, or `00`/`00`**

That is the whole rule. Every observed transition to `0`, across all captures:

| Trigger | Observed at |
|---|---|
| **`0x40` on *any* zone** | 19:14:38, 21:31:22 (one zone) · 20:52:46, 21:40:23 (both) |
| **`00` on *both* zones** | 21:58:29 — id drops on the next message |

The asymmetry is the point, and it is what makes the id survive ordinary use:

* **One** zone at `40` is enough. A pause ends the session however much else is running.
* **One** zone at `00` is not. Observed in 6 messages with zone 1 at `00` and the preset still
  active, because zone 2 was still open. On a 3+3 valve, opening outlet 5 alongside outlet 4
  moves *zone 2* from `01` to `03` and never touches zone 1 — so zone 1 sits at `00` for the
  whole session while the preset stays live.

That is why adding and removing outlets never disturbs the id: those writes change a mask
from one non-zero value to another, or leave a zone at `00` that was already `00`. Neither
`40` nor `00`/`00` is ever sent.

Two caveats:

* The id can lag by one message. At 21:58:28 both masks read `00` with the id still `1`; it
  cleared at 21:58:29. Anything keying on the id must tolerate that one-frame delay.
* Every observed `40` landed on a zone that had been running. A `40` on an already-idle zone
  while another zone runs has not been seen, so "any `40`" is untested in that corner.

#### ⚠️ Correction, 2026-08-15 — "one zone at `40` is enough" is wrong for a two-zone preset

The 08-13 corpus above never happened to test a preset driving *both* zones with only one of
them paused. An owner experiment on 08-14 did, on the first-gen touchscreen, preset 2
("Workout A"), and the rule as stated does not survive it —
`mqtt_raw_20260814T181113Z_71_fbcedad8.jsonl`:

```text
18:15:17.832  preset=2  Z1 outlets 1+3 @ 67.5%     Z2 outlet 4 @ 17.0%   (Z1 manually adjusted)
18:15:30.835  preset=2  Z1 unchanged  @ 67.5%      Z2 PAUSED (0x40)      <- one zone pauses
18:15:31.600  preset=2  Z1 outlet 1 @ 38.5%        Z2 still paused        <- 19s, id unchanged
18:15:50.636  preset=0  Z1 ALSO PAUSED (0x40)      Z2 still paused        <- only now clears
```

Zone 2 sat paused for **19 continuous seconds** — two more `GCS_SOLO_STS` messages, both
confirmed present, nothing between them — while zone 1 kept running under the same preset. The
id held "2" throughout and only dropped once zone 1 *also* paused.

**The corrected rule: the session ends when every zone the preset owns is paused or stopped,
not any single one.** The 08-13 finding wasn't wrong so much as untested in exactly this corner
— every `40` it saw belonged to a session where that was the only zone running, so "one zone"
and "every zone the preset owns" were indistinguishable in that data. They aren't the same rule,
and this is the case that tells them apart.

**Reactivating the preset while it is running behaves differently from pausing it.** Pressing
the preset again — even mid-session, even with manual adjustments in place — produces a
distinctive three-message pattern: both zones pause, the id flickers off and back on within
~100-200ms, then **both zones reopen at the preset's original stored configuration**, discarding
whatever had been manually changed. Observed six times in under two minutes in the same capture,
consistent every time (`presetId=2` dumps `Valve1=118421` / `Valve2=058422` → 16.5% / 17.0%,
matching what every reopening restored to, byte for byte).

**No live countdown or time-remaining field exists anywhere on the wire.** Checked directly by
dumping the complete attribute set of every `GCS_SOLO_STS` in this window — only
`presetOrExperienceId`, `configChangeIndent`, `totalFlow`/`totalVolume` (not usage; see
[`valve_hex.md`](valve_hex.md#totalflow-and-totalvolume-are-not-water-usage--settled-2026-10-26)),
and the two valve words.
`GCS_PRESET_STS`'s `time` field is the preset's *static configured* duration, sent once as
config, never as a running countdown. Whatever a touchscreen displays as a countdown is computed
and held locally on the panel — it is not transmitted.

**None of this affects the *restore* logic.** The run-time cutoff detector never reads
`presetOrExperienceId` — it tracks per-zone mask and pause state only, and a real
`maximumRunTime` cutoff pauses every zone a preset owns in one atomic message, a different shape
from the staggered manual pattern above.

> ⚠️ **An earlier revision of this paragraph said "None of this affects the integration."
> That is wrong, and 2026-08-17 disproved it.** The preset's `time` is a *second, independent
> timer* that can stop a shower the detector cannot account for, because the detector only ever
> learns `maximumRunTime`. See
> [**§1a — two independent run-time limits**](#-confirmed-2026-08-17--two-independent-timers-hardware-maximumruntime-vs-software-preset-time).
> The sentence is accurate about the restore path only, which is what it was originally
> measuring.

### `presetOrExperienceId` is a **GCS** fact, and almost nothing sets it

Measured across three live experiments on 2026-08-13:

| Started by | `presetOrExperienceId` | Stop writes |
|---|---|---|
| First-gen touchscreen "Default shower" | **`0` — never set** | `0x40` **pause** |
| Anthem Plus controller, its own default | **`0` — never set** | `0x00` **stop** |
| Home Assistant `controlpresetorexperience` `action:"On"` | **`1`** | — |

**Neither panel's "Default shower" activates a GCS preset**, despite the name. Both drive the
valve directly, leaving the preset id at `0`. The controller in particular tells the valve
*which outlets to open*, not *which preset to run* — the two products keep separate favourite
sets, so a HUB favourite has no GCS preset id to name. `presetOrExperienceId` therefore marks
only a preset the **valve itself** was told to run, which in practice means one activated
through the cloud API.

#### Which surface writes which stop — measured

| Control surface | Stop writes | Notes |
|---|---|---|
| **Anthem Plus panel** (the main control) | **`00`/`00`** | confirmed twice on 2026-08-13, plus two earlier stops. No pause flag in any capture. |
| Home Assistant, since 2026-08-13 | **`00`/`00`** | `async_stop_shower()`; was `0x40` until the cutoff work made a pause ambiguous |
| `solowritesystem` mask `0x00` | `00`/`00` | the generic stop |
| **First-generation touchscreen** (side wall) | **`0x40`** | the *only* surface observed pausing. On the reference system it is a secondary panel used while seated. |
| **The valve's run-time cutoff** | **`0x40`** | internally `{preset, action:"Off"}` |

**Only two things write `0x40`: the first-gen touchscreen, and the cutoff.** That used to make
"a close is a cutoff only if its zone is paused" a usable discriminator — every stop a user is
likely to issue writes `0x00` and was ignored by construction.

> ⚠️ **Retired 2026-08-17.** The table above is still accurate about who writes what, but the
> discriminator built on it is gone: the valve's **60-minute session ceiling** ends a zone
> with `0x00`, so requiring the pause flag ignored a real cutoff. See "the 60-minute session
> ceiling" below. Duration alone now decides, and the flag is recorded rather than obeyed.

The exception worth designing around is a **GCS-only install**, which has no Anthem Plus
panel. There the touchscreen is the primary surface, so a `0x40` stop is routine rather than
rare, and only the tolerance window separates it from a cutoff. See
`CUTOFF_TOLERANCE_SECONDS`.

The two panels also stop differently, which is worth not conflating:

* Touchscreen stop → `0x40`, a pause. Resuming reopens the same outlets.
* Controller stop → `0x00`, a genuine stop.
* Controller stopping a **preset** session clears the masks with `0x00` while the preset id is
  still set, and the id drops to `0` about a second later — **two messages**. That is *not*
  `action:"Off"`, which does `0x40` and the id clear in **one**. The distinction is what keeps
  the run-time cutoff identifiable as `action:"Off"` specifically.
* A resume after any of these comes back with `presetOrExperienceId: 0` — **the preset is
  never restored**.

### Warm-up: two independent systems, and a flag you will usually miss

Analysed across the full corpus — 773 GCS status messages and 289 HUB `SHOWER_VALVE_STS`.

**There are two separate warm-up implementations and their flags never coincide.**

| | Flag | Events observed | Overlap with the other |
|---|---|---|---|
| Valve | `GCS_SOLO_STS.warmUpStatus = warmUpInProgress` | 10 | **none within 2 minutes** |
| Controller | `SHOWER_VALVE_STS.showerwarmup = 1` | 9 | **none within 2 minutes** |

Zero of the 19 events had a counterpart on the other device. Anything reporting "Warming Up"
must therefore read **both** — either one alone misses roughly half of them. That is why
`ValveStatusSensor` merges the two.

> ✅ **2026-08-21: the independence runs deeper than the flags.** The two warm-ups are
> separate *settings* on separate devices — the hub's `warmupmode`/`warmupOutlets` in its
> local config versus the valve's `GCS_WARM_STS` mode — and the hub's web UI overwrites the
> valve's setting, which the hub itself never uses. That is what §3e's "unexplained" disables
> were. Full story and fingerprint: §3h.

The valve's warm-up is gated by a mode, and the observations track it exactly:

```text
GCS_WARM_STS.warmup:  warmUpAllOutletsWithNoStartDelay      (08-07)
                      warmUpDisabled                        (08-08 onward)
                      warmUpSelectedOutletsWithNoStartDelay (08-13 19:46)
```

Valve warm-ups appear on 08-07/08-08, stop entirely while the mode reads `warmUpDisabled`,
and resume on 08-13 once it was re-enabled. Note the mode also decides the shape: the
`AllOutlets` events opened outlets **1,2,3,4,5**, while the single `SelectedOutlets` event
opened **outlet 4 alone**.

#### There is no temperature threshold in the API

Searched every captured attribute for a warm-up or threshold setting. The only warm-up
configuration that exists anywhere is `GCS_WARM_STS.warmup` — an enum of *disabled / all
outlets / selected outlets*. **No temperature gate is exposed.** If the firmware has one it
uses the inlet reading, which the valve never publishes (bytes 4-6 of the status word are
zero in every capture).

#### Why warm-up "only happens when the water is cold"

It is a **duration** effect, not a gate — and mostly a sampling artefact:

* Every observed controller warm-up was visible in **1-2 messages** and no more.
* The stream is event-driven, so a warm-up that finishes quickly can produce **no message at
  all** with the flag set. Measured directly: the Anthem Plus default on 08-13 23:37 ran a
  7-second all-outlets warm-up burst, and the controller's first status message arrived at
  23:37:24 — *after* it had finished. The event is plainly visible in the valve words and
  entirely absent from the flag.
* Idle time before the session, as a proxy for cold pipes:
  **median 1.6 h before a warm-up session vs 0.2 h before a normal one** (n=8 / n=72).

So warm-up most likely runs whenever its mode allows, and is only *observable* when cold
water makes it last long enough to survive a status message. Two of the eight warm-up
sessions began after ~0 idle, so it is not a hard cold-pipes gate either.

**Consequence for any status entity: absence of the flag is not absence of warm-up.** Do not
build logic that treats "no warm-up flag" as "definitely not warming up".

#### Warm-up can run without either warm-up flag being set

The controller's default ran a warm-up that opened outlets **1,2,3,4,5** for ~7 s before
settling to outlet 4. Throughout, GCS `warmUpStatus` read `warmUpNotInProgress` (all 44
messages in the capture) and HUB `showerwarmup` read `0`.

So a panel-initiated warm-up is **invisible to both warm-up indicators**. Anything reporting
"Warming Up" from those fields will miss it; the only signature is the brief all-outlets
burst. Consequence for the integration: `sensor.anthem_valve_status` shows *Water Running*,
not *Warming Up*, for a controller-started warm-up.

## 1a. Reads

Probed live 2026-08-12 against a HUB-attached GCS. Base `/devices/api/v1/device-management`.

| Purpose | Path | Status |
|---|---|---|
| **Live valve state** | `gcs-state/{deviceId}` | ✅ the useful one — see below |
| **Presets / experiences** | `gcs-preset/{deviceId}` | ✅ `gcsPresetExperienceDetails[]` |
| Device configuration | `gcs-configuration/{deviceId}` | ⚠️ exists, mostly **null** here — see below |
| Water usage history | `gcs-usage/{deviceId}?FromDate=&ToDate=&Interval=` | ✅ contract recovered 2026-09-10/11 by kedube; confirmed on this install 2026-10-27; read by the opt-in "Water usage" switches — see below |

Returning **404**, so they do not exist under these names: `gcs-outlet-config`,
`gcs-outletconfig`, `gcs-outlet-configuration`, `gcs-valve-config`,
`gcs-valve-configuration`, `gcs-diagnostics`, `gcs-about`, `gcs-settings`, `gcs-ui-config`,
`gcs-experience`, and `gcs-configuration` under `/v2/`.

### `gcs-state` — the valve's own view

```json
{ "state": {
    "warmUpState": {"warmUp": "warmUpDisabled", "state": "warmUpNotInProgress"},
    "currentSystemState": "normalOperation", "presetOrExperienceId": "0",
    "totalVolume": "536930904", "totalFlow": "413.25",
    "valve1": { "atFlow": "0", "atTemp": "0", "flowSetpoint": "50",
                "temperatureSetpoint": "38.8", "errorFlag": "0", "errorCode": "1",
                "out1": "0", "out2": "0", "out3": "0", "pauseFlag": "0",
                "outletOne": {"outletTemp": "0", "outletFlow": "0"}, … },
    "valve2": { … }, "valve3": { … } },
  "connectionState": "Connected" }
```

The per-valve fields mirror the MQTT status word exactly — `atFlow`, `atTemp`, `errorFlag`,
`errorCode`, `pauseFlag`, per-outlet booleans, and both setpoints. This is what seeds entity
state at startup, since MQTT says nothing until the shower next changes.

`totalVolume` and `totalFlow` are not water usage. Here `totalFlow` is the MQTT value ÷ 4, and
both are leaked memory or an uptime counter; see
[`valve_hex.md`](valve_hex.md#totalflow-and-totalvolume-are-not-water-usage--settled-2026-10-26).
Real usage is [`gcs-usage`](#gcs-usage--per-period-water-usage-the-series-behind-the-apps-chart).

**Top-level fields beside `state`.** Reads taken on 2026-10-31 carry, besides
`connectionState`: `createdTimestamp`, `lastConnected` and `lastDisConnected` (Unix seconds),
`lastUpdatedSource`, `deviceConnectionEventSequenceNumber`, `eTag`, `ioTHub` and `sku`. Earlier
notes here said `gcs-state` has no `lastConnected`; the earlier captures were trimmed to
`state` + `connectionState`, so that was never shown either way. `gcsadvancestate` carries
the same top-level fields (`1790152670` = 2026-09-23 08:37:50Z in the fw-2.88 snapshot), and
the controller's `hub-state` has the `connectionState` / `lastConnected` pair.

- `lastUpdatedSource` reads `"Heartbeat"` in every valve record seen, healthy ones
  included, so on its own it says nothing about a fault.
- `lastConnected` advances with the valve's heartbeat: 15 minutes apart on 2026-09-23,
  exactly 60 minutes apart in two reads on 2026-10-31 (which a 15-minute heartbeat also fits).
- `createdTimestamp` is when the cloud made this record. It does not move with the heartbeat.

### ⚠️ A blank record: `Connected`, with every state field null (2026-10-31)

Kohler's cloud can answer `connectionState: "Connected"` while every operating field in
`state` is null — both zones' `temperatureSetpoint`, `flowSetpoint`, `pauseFlag`,
`out1`–`out3`, plus `warmUpState`, `presetOrExperienceId`, `totalFlow` and `totalVolume` —
with `ready: "false"`:

```json
{ "connectionState": "Connected", "lastUpdatedSource": "Heartbeat",
  "createdTimestamp": 1793450409, "lastConnected": 1793460693, "lastDisConnected": null,
  "state": { "ready": "false", "presetOrExperienceId": null,
             "warmUpState": {"warmUp": null, "state": null},
             "valve1": { "temperatureSetpoint": null, "flowSetpoint": null, "pauseFlag": null,
                         "out1": null, "out2": null, "out3": null, … },
             "valve2": { … all null … } } }
```

Seen once, on the reference install:

| PDT, 2026-10-31 | What |
|---|---|
| 05:34:34 | a complete record, read after a 2 s break in this integration's MQTT stream |
| 05:40:09 | `createdTimestamp`: the cloud made a new record for the valve |
| 05:51:34 | the record read blank after another 2 s stream break, and stayed blank |
| 08:35, 09:38 | two more reads: blank, same `createdTimestamp`, same `deviceConnectionEventSequenceNumber`; only the heartbeat fields moved |
| 09:47:53 | the shower was started from the Konnect app; the valve answered with `GCS_SOLO_STS` |
| 09:49:30 | the **same** record (same `createdTimestamp` and sequence number) now held the valve's state — `warmUpState.warmUp` still null, `ready` still `"false"` |

So the heartbeat alone never fills the record; **the valve's own status message does**, and
the valve sends one only when it is used. The cloud never reported the valve `Disconnected`
(`lastDisConnected` stayed null), so when — or whether — the valve itself dropped off is not
known. Why the cloud made a new record at 05:40 is not known either.

**The Konnect app is unaffected:** it shows the valve online with its default temperature and
sends a full `solowritesystem` regardless. It ran the shower at 37.7 °C, the valve's
`defaultOutletTemperature`. A client that refuses to send until it has a complete state is
locked out until someone uses the valve another way; this integration was, for four hours,
until this was handled. What it does now is described in the user guide (*A blank record from Kohler's
cloud*).

**The default temperature is readable on demand.** `gcsadvancestate`'s
`setting.valveSettings[].outletConfigurations[]` carries `defaultOutletTemperature` per outlet
in **°C** (`"37.7"`); the MQTT `READ_GCS_OUTLET_CONFIG_CFG` carries the same in **tenths**
(`"377"`). Changing the default temperature in the Konnect app rewrites it on all six outlets
(2026-10-19 to `393`, 2026-10-29 to `377`, each pushed over MQTT).

### `gcs-configuration` — null on a HUB-attached valve

Every structural field comes back `null`: `zoneone`, `zonetwo`, `parts`, `valve1Settings`,
`valve2Settings`, `systemConfiguration`, `systemSettings`. Only `about.firmware` (valve
firmware, `00.74` here) and `firmwareOTADetails` carry data.

The reason was assumed to be that a valve wired to an Anthem Plus controller reports its
configuration **through the controller**, leaving whether a GCS-only install populates these
fields unknown.

✅ **Answered 2026-09-11 by Katherine Dubé (kedube), PR #7.** Her account has no controller
at all — two K-28210 valves speaking straight to the cloud — and its diagnostics report every
one of the seven structural fields as unpopulated, with the call itself succeeding. So the
controller is not the reason: these fields are null on every install shape seen so far, and
outlet topology has to come from `gcsadvancestate`, which is where this integration already
reads it. Nothing needs to change; the open question is closed.

### `gcs-usage` — per-period water usage, the series behind the app's chart

**Finding by Katherine Dubé (kedube), 2026-09-10/11, submitted in PR #7.** The PR was not
merged — the integration did not implement water usage then — but the protocol finding is hers
and is recorded here so nobody has to recover it again.

**The integration reads it only behind the opt-in "Water usage" switch** (added 2026-10-30,
off by default): the valve's switch reads `gcs-usage` (only on an account with no controller),
the controller's reads [`hub-usage`](#hub-usage--the-same-litres-keyed-by-the-controller).
One switch per device, read at 00:05 UTC for every closed day its own statistic is missing,
and at once when the switch is turned on. The same `Interval=Day` request also covers the 7 days
up to and including the statistic's newest row, so a normal day asks for 9 days (`FromDate`
7 written days back, `ToDate` today); those 7 are compared with the reply and rewritten from
the first that differs. A statistic with no rows is filled whole: one
`Interval=Month` request from `FromDate=2022-01-01` to today finds the first month with
water, then one `Interval=Day` request from the first of that month to today (a longer span
would split at 1,750 days, oldest first). On `hub-usage`, this read (59 months from 2022-01-01)
was accepted on 2026-11-01. On 2026-11-02 one `Interval=Day` request for 2022-01-01 → 2026-11-02,
1,767 days, returned every day, zeros included, in under 2 s (about 250 KB) on both `hub-usage`
and `gcs-usage`. `Interval=Month` on `gcs-usage` is known only from her account (below), not
from this install. With the switch off no usage call is ever made. See the user
guide's *Water usage* section and `water_usage.py`. The
interval table below comes from her two K-28210 valves, GCS-only, with no controller. The call
was **confirmed on the reference (HUB-attached) install on 2026-10-27**, using the valve's own
device id. See [Confirmed on a HUB-attached install](#confirmed-on-a-hub-attached-install-2026-10-27).

**The query parameters are PascalCase**, which is why the endpoint sat unsolved: every other
endpoint in this API is camelCase, and a probe of fifteen camelCase and lowercase candidates
returned the same generic 400 as a bare call. Recovered from the Konnect APK's Retrofit
annotations — `getAnthemWaterUsageData` on `com/kohler/hermoth/data/network/DeviceApiCall`:

```
GET /devices/api/{version}/device-management/gcs-usage/{deviceId}
    ?FromDate=<date>&ToDate=<date>&Interval=<MONTH|DAY>
```

Three `@Query` parameters, no headers beyond the usual bearer token and subscription key, and
no body. `hub-usage` and `numi-usage` declare the same three (`hub-usage` confirmed live, 2026-10-27). `Interval` is not
case-sensitive: her probes sent `DAY`/`MONTH`, the app sends `Day`/`Month`, and both return
200.

| `Interval` | Result on her account |
|---|---|
| `MONTH` | ✅ 200 — one entry per month, 13 buckets over 400 days |
| `DAY` | ✅ 200 — one entry per day, 15 buckets over 14 days |
| `WEEK` | ❌ 400 at 400, 90 **and 28** days (four buckets) — so not a row cap, the interval is simply refused |
| `YEAR` | ❌ 400 |
| `HOUR` | ❌ 400 (`hub-usage`, this install, 2026-10-30) |
| bare call (control) | ❌ 400 |

All three date formats tried were accepted and returned identical payloads: `yyyy-MM-dd`,
ISO-8601 with `Z`, `MM-dd-yyyy`.

**A 400 from this endpoint means "something about the request was wrong", never "this
feature does not exist"** — the same uniform error covers a wrong parameter case, an
unsupported interval, and no parameters at all. On this install it also covers a `ToDate`
after the current UTC day: `ToDate=2026-10-31` sent at 23:54 UTC on 10-30 returned 400, and
the same call ending 10-30 returned 200. `hub-usage` accepted the later date.

Response — `AnthemWaterUsageModel`, from its Gson `@SerializedName` annotations: `deviceId`
and `interval` echoed back; `gcsUsageDataDetailsList[]`, one entry per period with
`timestamp`, `volume`, `onDuration`, `averageBlendTemperature`,
`numberOfTimesValveSwitchedOn`, `intervalKey`; plus `min`/`max`/`avg` rollups of each.

Units, from the app's bytecode and her live data:

* **`volume` is litres** whatever the account's `waterUnits`. The app multiplies by
  `0.264172` (litres → US gallons) only when `waterUnits == "Standard"`.
* **`onDuration` is seconds.**
* `averageBlendTemperature` and `numberOfTimesValveSwitchedOn` have **no call sites in the
  app**; the observed temperatures (~78 against real setpoints near 105 °F) match no
  plausible unit. Treat both as unexplained.
* The `avg*` rollups are the range total divided by the inclusive **day** count, whatever the
  interval — an artifact the app displays uncorrected.

**Cross-check that makes the two series trustworthy:** her `DAY` buckets for 2026-09 summed
to exactly the 465 L the `MONTH` series reported for that month — same unit, same window.

The app never relates any of this to `totalFlow` / `totalVolume`. Its MQTT model
(`MqttAnthemSoloStatus`) has getters for both, but they are used only to copy the values into
`AnthemValveStateModel`, which has setters and no getter, so the app never reads them back.
Neither is usage; see
[`valve_hex.md`](valve_hex.md#totalflow-and-totalvolume-are-not-water-usage--settled-2026-10-26).

#### What the app's usage screen calls

From the Konnect 3.0.1 decompile. The usage screen's view model picks the endpoint by the
device's SKU:

| SKU | Endpoint (`ApiConstant`) |
|---|---|
| `GCS` | `gcs-usage` (`GCS_WATER_USAGE_API`) |
| `HUB` | `hub-usage` (`ANTHEM_HUB_GET_WATER_USAGE_API`) |
| `DTV` | its own DTV call |

The app sends only two intervals:

| Tab | `Interval` | Range |
|---|---|---|
| Week | `Day` | the current week |
| Month | `Day` | the current month |
| Year | `Month` | the current year |

Shower time on that screen is `onDuration` ÷ 60, in minutes. Volume is `volume` in litres,
converted to gallons only for a `Standard` account. **Nothing on the usage screen comes from
MQTT.**

**Each device has its own usage screen**: the valve's shows `gcs-usage`, the controller's
shows `hub-usage`. Checked against the app on 2026-10-30: 2026-10-20 on the controller's screen
read 216.36 gal and 1 hr 49 min, which is `hub-usage` (819 L, 6573 s); the valve's figure would
have been 2 hr 6 min. On an install with a controller, **its screen gives the true shower time**
(see [On-time](#on-time-the-valve-over-counts-some-showers)). The litres are the same on both on most days, not all (see [`hub-usage`](#hub-usage--the-same-litres-keyed-by-the-controller)).

**The app's days are UTC days, labelled as local dates.** The app builds `FromDate` and `ToDate`
from the phone's calendar, as dates with no time or zone, and draws the buckets in the order
they arrive. So a shower after 17:00 PDT appears under the next date. Checked: 2026-10-22 read
123.9 gal and 1 hr 11 min, the 469 L and 4319 s of that UTC day, which hold only the morning
shower; the 18:12 PDT shower is under 10-23. Minutes are shown without the seconds (71.95 min
reads 1 hr 11 min). The app's history goes back to 1 January of the previous year.

#### Confirmed on a HUB-attached install, 2026-10-27

One `Interval=Day` call for 2026-10-20 → 10-26 against the valve's device id, on the reference
install (K-28212 valve plus an Anthem Plus controller):

```json
{ "deviceId": "…", "interval": "Day",
  "gcsUsageDataDetailsList": [
    { "intervalKey": "2026-10-26", "timestamp": 1792972800, "volume": 521,
      "averageBlendTemperature": 77, "onDuration": 4881, "numberOfTimesValveSwitchedOn": 1 },
    … ] }
```

* **The buckets are UTC days.** Each `timestamp` is 00:00 UTC on its `intervalKey`. For a
  user in PDT, a shower after 17:00 local counts toward the next date.
* **It is what the owner sees.** The owner read 81 min and 137.63 gal for 10-26, and 63 min
  and 100.65 gal for 10-25. The series gave 4881 s and 521 L (81.4 min, 137.63 gal), and
  3802 s and 381 L (63.4 min, 100.65 gal). The 63 minutes is wrong, though: that day's only
  shower ran 28 minutes. See
  [On-time: the valve over-counts some showers](#on-time-the-valve-over-counts-some-showers).
* **`volume` is measured, not calculated.** This valve has never been calibrated and has flow
  control off, so it has no calibrated figures to multiply by. The average rate while
  running also varies from day to day with the outlets used, 1.69 to 3.59 gpm over the week,
  using `hub-usage`'s on-time. A fixed rate cannot produce that. The valve has a flow sensor; calibration could not measure each
  outlet's gpm without one.
* `averageBlendTemperature` read 74.5–78 here, against setpoints near 102 °F, and is still
  unexplained.

#### MQTT cannot replace it

The valve words do carry enough to *estimate* flow: the flow byte and the outlet mask per
zone, plus the pause bit and the message times. The estimate needs one input that is not in
MQTT, the controller's per-outlet calibrated gpm (see
[`architecture.md`](../architecture.md#hub-flow-control-on-313--the-4-error-is-fixed-after-a-recalibration)).
The rule is gpm = min(flow byte ÷ 15.1, Σ the open outlets' calibrated gpm), integrated over
each state's duration.

Tried against the series above:

| UTC day | 10-20 | 10-21 | 10-22 | 10-23 | 10-24 | 10-25 | 10-26 |
|---|---|---|---|---|---|---|---|
| `gcs-usage` | 819 L | 689 L | 469 L | 1201 L | 331 L | 381 L | 521 L |
| MQTT estimate | 830 L | 670 L | 454 L | 1250 L | 288 L | 343 L | 518 L |
| Error | +1.3 % | −2.7 % | −3.2 % | +4.1 % | −13.1 % | −10.0 % | −0.6 % |

It is close on most days but 10–13 % out on two of them. It is also impossible on an install
with no controller, or with an uncalibrated one. **Use `gcs-usage`; do not use the estimate.**

#### `hub-usage` — the same litres, keyed by the controller

The same call against the controller's device id (`Interval=Day`, 2026-10-20 → 10-26)
returns 200 with a differently shaped body:

```json
{ "deviceId": "…", "interval": "Day",
  "anthemHubUsageDataDetailsList": [
    { "intervalKey": "2026-10-26", "volume": 521, "averageBlendTemperature": 75,
      "onDuration": 4883, "maximumHotInletTemperature": 99, "minimumHotInletTemperature": 79 },
    … ],
  "maxVolume": 1201, "minVolume": 331, "avgVolume": 630.14, … }
```

* **`volume` is identical to `gcs-usage` on most days, to the litre.** The controller has no
  flow measurement of its own, so this is the valve's figure relayed. Over 2026-08-15 → 10-31
  (both endpoints read together on 10-31), 48 of the 75 days with water were identical. On 26
  the valve was higher, mostly by 7–79 L (several by 19–22 L, about one 40-second run), with
  2026-08-18 +601 L and 09-23 +265 L the largest; on 08-17, 09-06 and 09-11 the controller had
  0 L while the valve had water. On one day (09-28) the controller was higher, by 286 L. Over
  the whole range: valve 49,309 L, controller 47,352 L. 10-13 → 10-30 were identical apart from
  10-19.
* **Once, the valve counted a shower twice.** On 2026-10-31 (UTC) a shower started with
  `solowritesystem` and stopped on the controller's touchscreen added 232 L to the controller
  and 464 L to the valve, with the valve's `onDuration` also counting it twice. It followed a
  shower whose stop the valve never reported, the same night. Seven earlier showers started and
  stopped the same way were identical in litres. The valve's `onDuration` runs high on most of
  those days (see below), but by amounts that are not a copy of the shower.
* **There is no `timestamp` and no `numberOfTimesValveSwitchedOn`.** It adds
  `maximumHotInletTemperature` and `minimumHotInletTemperature`.
* `averageBlendTemperature` (75) and the two inlet temperatures (99 and 79) were the same on
  all seven days, which looks like defaults, not readings. Their units are unknown.
* **Its `onDuration` is the shower's wall-clock time.** It matches the span of open outlets in
  the MQTT log to within seconds on every day, counting short closed gaps inside a shower.
* **A day's figures did not change later.** 10-20 and 10-21, read again on 10-30, were the
  same to the litre and the second as on 10-27.

#### Nothing finer than a UTC day — tried 2026-10-30

On this install:

| Endpoint | Request | Result |
|---|---|---|
| `hub-usage` | `Interval=Hour` | 400 |
| `hub-usage` | `FromDate=2026-10-20T00:00:00-07:00&ToDate=2026-10-21T00:00:00-07:00&Interval=Day` | 200, the UTC days unchanged: the offset is ignored |
| `hub-usage` | `…&Interval=Day&TimeZone=PST`, and `TimeZone=UTC` | 200, identical to each other and to the UTC days |
| both | `FromDate=2026-10-20&ToDate=2026-10-30&Interval=Day&TimeZone=America/Los_Angeles` | 200, every day identical to the litre and the second to the same days read without it |

`TimeZone` is a parameter of Kohler's EvoCycle usage endpoints (`evo-usage`,
`evo-dashboard/waterusage`) in the same API; the usage calls for `GCS` and `HUB` do not declare
it, and both ignore it. The decompile has no other usage call for these devices, no
interval besides `Day` and `Month`, and no per-shower or hourly figure anywhere. **The finest
water usage Kohler provides is one total per UTC day.** For a Home Assistant Energy dashboard
that means daily statistics written at each UTC day's own date (as utility integrations such
as Suez Water do), not a sensor whose jump would land at the hour it was fetched.

#### When a shower reaches the cloud, and which day it is filed under — measured 2026-10-30

Two showers on this install, with the water-on and water-off times taken from the valve's MQTT
messages (PDT):

| Shower | Added to the day | `gcs-usage` had it | `hub-usage` had it |
|---|---|---|---|
| 16:11:23 → 16:25:37 | 98 L, 855 s | not read | by 16:28:00, within 2 min 23 s of water off; not at 16:25:52 |
| 16:52:26 → 17:05:02 | 78 L, 756 s on both | between 17:05:00 and 17:05:15, **within 13 s** of water off | between 17:07:00 and 17:07:15, **about 2 min** after water off |

The second shower was read on both endpoints every 15 s from 17:04:45 to 17:08:00.

* **Nothing is counted while the water runs.** `hub-usage` was unchanged 8 minutes into the
  first shower, and both endpoints were unchanged 4, 6½ and 12 minutes into the second.
* **Each shower arrives whole, once it ends.** The day's total rose by exactly that shower, and
  its `onDuration` matched the MQTT span to the second (756 s) or within one (855 s against
  854 s).
* **The valve's series gets it first; the controller's follows about 2 minutes later.**
* **A shower is filed under the UTC day it ends.** The second shower started at 23:52:26 UTC on
  10-30 and ended at 00:05:02 UTC on 10-31. All of it, including the 7 min 34 s before
  midnight, went to 10-31. 10-30 stayed at 1116 L on both endpoints.

**Stops inside a shower** (from the MQTT logs and the daily `numberOfTimesValveSwitchedOn`,
10-20 → 10-30):

* `hub-usage` counts a closed gap as part of the shower: 10-25's 88 s stop is inside its
  1680 s. *Inference:* the controller waits about 2 minutes after water off before it closes
  and uploads a shower, which is the 2-minute delay above.
* The valve counts the 60-minute cutoff and its immediate restart (a 2 s gap) as one switch-on
  (10-22, 10-26, 10-28: count 1), and its `onDuration` leaves out those 2 s. Longer stops are
  mostly counted as new switch-ons, with no clean threshold found.
* Whether the valve uploads at a stop inside a shower, or only at the end, is untested.

Two showers make these observations, not guarantees. They mean a reader can take the day's
total just before and shortly after each shower, and record the difference at the shower's own
water-off time in local time; a read after each UTC day closes then catches anything missed.

#### On-time: the valve over-counts some showers

| UTC day | 10-20 | 10-21 | 10-22 | 10-23 | 10-24 | 10-25 | 10-26 |
|---|---|---|---|---|---|---|---|
| `hub-usage` `onDuration` | 6573 s | 4956 s | 4319 s | 9351 s | 1460 s | 1680 s | 4883 s |
| `gcs-usage` `onDuration` | 7560 s | 8813 s | 4317 s | 11112 s | 1460 s | 3802 s | 4881 s |
| Valve − controller | +987 s | +3857 s | −2 s | +1761 s | 0 s | +2122 s | −2 s |
| A shower started at the valve? | yes | yes | no | yes | no | yes | no |

10-25 shows it most plainly. Its only shower ran 20:32:50–21:00:50 UTC, 1680 s, which matches
`hub-usage` exactly. Warm-up took 39 s of that and a closed gap 88 s. The valve counted 3802 s.

**The over-count happens on exactly the four days with a shower started at the valve.** Each
of those was started by this integration's `custom_shower` action, which writes the valve word
directly (`solowritesystem`), and the owner stopped each one on the Anthem Plus touchscreen.
Showers started through the controller (`valvecontrol`, the integration's Shower switch,
including the controller-started showers on those same four days) count correctly.

*Inference, not confirmed:* a session the valve opened, but the controller closed, leaves the
valve's own timer running after the water stops. Where the timer stops is unknown. It does not
fit a fixed amount, the outlets' 3600 s `maximumRunTime`, a multiple of the shower's length, or
any event in the logs. The test is to start a shower at the valve, stop it on the GCS
touchscreen, and compare the two endpoints for that day.

Later showers started the same way kept the pattern: 10-29 +1801 s, 10-30 +4435 s (that one
also had a Shower switch start in the middle), 10-31 a whole extra copy (see `hub-usage`
above). **10-27 had none** (−5 s) from the same start and the same stop, so the over-count is
not certain even for a valve-started shower. Litres were unaffected on every one of these days
but 10-31.

**For a consumer:** take litres from one endpoint, never both added: they agree on most days
but not all. Energy-style use needs litres only, so the on-time error does not touch it. Take shower time from `hub-usage` on an
install with a controller. Without a controller, the valve both starts and stops every session,
so its own `onDuration` is the only figure, and it is presumably unaffected (untested).

### Outlet topology: read it from the controller

When a HUB is present, the valve's outlet layout is available in full from
`hub-configuration/{hubDeviceId}`:

```json
"zoneone": {"configuredoutlets": "3", "portsavailable": "3",
            "outletone": 62, "outlettwo": 52, "outletthree": 1, "defaultoutlets": []},
"zonetwo": {"configuredoutlets": "3", "portsavailable": "3",
            "outletone": 11, "outlettwo": 38, "outletthree": 21, "defaultoutlets": [1]}
```

`configuredoutlets` per zone gives the split directly — 3+3 above, identifying a K-28212.

The outlet **type codes** line up positionally with the MQTT `READ_GCS_OUTLET_CONFIG_CFG`
enumeration, in **5 of 6** positions:

```text
MQTT ids 0-5    62  52   1  11  39  21
zone1 + zone2   62  52   1  11  38  21
                                 ^^  disagree
```

Id 4 is type **39** to the valve and **38** to the controller — and that is **not an error**.
The two devices hold independent outlet-type assignments for the same physical fixture: on
the test system that outlet is configured as a *Real Rain* rainshower on the valve, and as a
*regular rainshower* on the controller (a deliberate choice, because flow control is buggy
on the controller's firmware).

So outlet **type** is per-device configuration, not a property of the plumbing. Do not treat
the two sources as one truth, and do not "fix" a mismatch — it may be intentional. The
*count* and *position* still agree, which is what matters for topology.

#### Outlet type does not affect the valve

The valve derives its flow limits from the **flow calibration figure alone** — outlet type
plays no part. On the GCS side it is effectively a label.

Type *does* matter on the Anthem Plus controller, which computes per-outlet flow limits from
type against calibration. That is why the two devices can legitimately disagree about the
same fixture. See [`../architecture.md`](../architecture.md#outlet-types-mean-different-things-on-the-two-devices).

### `READ_GCS_OUTLET_CONFIG_CFG` (MQTT) — right data, wrong shape for setup

The valve does enumerate its outlets, with per-outlet limits:

```json
{"outLetId": "0", "outLetType": "62", "outLetFlags": "1",
 "minimumOutletTemperature": "150", "defaultOutletTemperature": "388",
 "maximumOutletTemperature": "450",
 "minimumFlowRate": "16", "defaultFlowRate": "200", "maximumFlowRate": "200",
 "maximumRunTime": "3600"}
```

Temperatures are tenths of °C (388 = 38.8 °C) and flow rates are **byte** units
(200 = `0xC8` = 100%).

Unusable during setup, though: **one outlet per message**, arriving unprompted and
event-driven — 42 messages across 20 capture sessions, seven per outlet. A config flow cannot
wait out the ~60 s MQTT warm-up.

#### What the run-time cutoff actually does: pauses a zone and clears its mask

Measured live 2026-08-13, a four-outlet **preset-driven** shower reaching zone 2's 3600 s
limit. Both zones are cleared here because a preset was active — a directly-driven session
loses only the zone that expired, and the timer is the *zone's*; both points are established
below.

```text
19:52:48  0584c800 / 1184a501   outlet 4 opens          <- zone 2 starts flowing
20:22:15  0584c804 / 1184c801   outlet 3 added
20:34:23  0584c804 / 1184c803   outlet 5 added
20:44:44  0584c806 / 1184c803   outlet 2 added  (2,3,4,5 running)
20:52:46  0584c840 / 1184c840   CUTOFF: both zones paused, ALL masks 0
```

**It does not close one outlet.** Byte 3 goes to `0x40` — pause flag set, outlet mask zeroed
— on the primary *and* the secondary here, for a limit reached in zone 2 alone. The
temperature byte survives untouched.

#### ✅ CONFIRMED 2026-08-17 — two independent timers: hardware `maximumRunTime` vs. software preset `time`

**There is not one run-time limit on this system. There are two, from different layers, and the
more restrictive one wins.**

| | where it lives | scope | nature |
|---|---|---|---|
| **`maximumRunTime`** | per outlet, `READ_GCS_OUTLET_CONFIG_CFG` | every session, however started | **hardware gate** — the valve enforces it |
| **preset `time`** | per preset, `GCS_PRESET_STS` | only while that preset drives the session | **software gate** — a stored duration the preset carries |

**A preset's `time` cannot exceed the hardware gate.** Set a preset above `maximumRunTime` and
the valve clamps the session to `maximumRunTime` anyway. Set it below — as this install
was on 2026-08-17 — and the preset stops the shower first, well short of a limit the valve would
happily have allowed.

##### The observation that forced this

On 2026-08-17 the install had **`maximumRunTime` 3600 s** on all six outlets and **preset 1
`time` 1800 s**. Two preset-driven runs, both stopped by the preset:

```text
14:57:24 → 15:27:24   1799.90 s   paused (0x40)
15:35:00 → 16:04:59   1799.66 s   paused (0x40)
```

0.24 s apart from each other, 1800.3 s short of the limit the cutoff detector was armed with.
The second run was a deliberate re-test — preset 1 activated again specifically to see whether
it would stop at 30 minutes a second time. It did.

##### Why preset 1 held a stale value

The preset does **not** follow later changes to `maximumRunTime`. It keeps whatever was in force
when it was written:

| UTC | `maximumRunTime` | preset 1 `time` |
|---|---|---|
| 2026-08-14 20:04:37 | → **1800** (factory reset restores the default) | |
| 2026-08-14 20:04:45 | | wiped by the reset — `name ""`, `time "0"` |
| 2026-08-15 00:00:04 | 1800 | **recreated → 1800** |
| 2026-08-15 00:21:08 | → **3600** | **still 1800** |
| 2026-08-15 → 08-17 | 900 ↔ 3600, seven more times | **never moved** |

Preset 1 was rebuilt inside the 20-minute window when the post-reset default was 1800, and froze
it.

##### Nothing re-syncs it — `time` is only ever what the last writer sent

Tested directly on 2026-08-17, in both directions:

| action | `time` after |
|---|---|
| Change the **default outlet** in the Konnect app | **1800** — the app rewrote the preset's outlet flags and wrote `1800`. This test started from 1800, so it could not tell "kept" from "reset"; on 2026-10-19 a default-temperature change in the app replaced a stored `3600` with `1800` (*Preset 1 is a stored template*, below) |
| `writepreset` with an explicit `"time": "3600"` | **3600** — applied, confirmed by read-back and by the device's own `GCS_PRESET_STS` push |

So the field is neither derived nor protected. It is a plain stored value, and no app-side or
device-side path makes it follow `maximumRunTime`. An earlier revision of this section said
"rewriting the preset is what re-syncs it" — **wrong in both directions**: a rewrite does not
re-sync, and a deliberate `time` write does not need to rewrite anything else.

##### ⚠️ Preset 1 is a stored template — its timer is never used

Preset 1 is hidden from the owner in **both** the first-generation touchscreen and the Konnect
app, and there is no interface anywhere that shows or edits its timer. That is not an oversight
to be fixed: **nothing Kohler ships ever runs preset 1 as a preset.** The valve has no function
that stores the default outlets inside the valve itself, so Kohler keeps them in preset 1,
"Default shower", as a settings store. Starting the default shower reads the outlets saved there
and sends them as a direct write (`solowritesystem`, `presetOrExperienceId` `0`), with no timer.
Every preset record must carry a `time`, so preset 1 is saved with the factory `1800` — and that
value is never read. It is a leftover of storing the default as a preset (the hardware's
architecture limit), not a limit anything enforces.

| Finding | Evidence |
|---|---|
| Preset 1 lives on the **GCS** (the valve), and carries a `time` | every `GCS_PRESET_STS` comes from the GCS device; the Anthem Plus hub never sends one |
| It is created at setup with the factory `1800` | in the logs files, 2026-08-14 the factory reset wiped it (`time 0`) and 2026-08-15 it was recreated with `time 1800`, `maxRun 1800`, before the hub's first message |
| Its `time` never follows `maximumRunTime` | 21 `maximumRunTime` changes between 2026-08-13 and 08-20; preset 1 moved only at the reset, at setup and at one deliberate `writepreset` (2026-08-17). The `writeoutletconfig` test (900/1800/3600 on six outlets, 2026-08-17) produced no preset push |
| When preset 1 *is* run as a preset, its timer bites | 2026-08-17, two runs with `presetOrExperienceId` `1`, both paused (`0x40`) at 30:00 with all six outlets at `3600` (the two runs above) |
| **Nothing Kohler ships runs it as a preset** | 335 shower starts in the logs files: `presetOrExperienceId` `1` appears only after an acknowledged cloud command (11 starts — this integration's Shower switch and the August API tests). From 2026-09-25, 25 starts with no command of ours and no hub lead, all `0` |
| The Konnect app's Start reads preset 1 as a template | decompile of Konnect 3.0.1: `Pi/A.java:472` defaults the preset to `"1"`; `Pi/A.java:787` builds `solowritesystem` from preset 1's outlets plus the on-screen temperature and flow; `p315jj/h.java:1913-1918` hides id `1` from every preset list |
| **Simple Start** on the app's valve card does the same | pressed 2026-10-19 on the valve's card: `presetOrExperienceId` `0` throughout, warm-up first, then zone 2 outlet 1 — exactly preset 1's outlets (`Valve1 0184c8` none, `Valve2 0584c8` outlet 1) |
| Preset 1 is where the app saves the default settings | the default temperature was set to 103 °F in the Konnect app on 2026-10-19: preset 1 was rewritten (`0189c8` / `0589c8`, 39.3 °C) with `time 1800`, alongside `defaultOutletTemperature 393` on all six outlets. A temperature change was the only one tested; whether a changed default outlet rewrites the words the same way was not |
| The hub's **Simple Start** is a different thing | the Anthem Plus card's button of the same name (`ANTHEM_HUB_POST_SIMPLE_START_STOP_API` in 3.0.1): `hub/valvecontrol {valveOnOff}`, the hub's own default; [case study 2](../case_studies/02_hub_commanded_shower_15min.md) shows `presetOrExperienceId` `0` |

Limits: the decompile is 3.0.1, and the phone app is a newer build. Simple Start (End Shower while
running) is on both the valve's card and the Anthem Plus card, and they send different commands;
the valve card's button is known from the wire, the hub card's from the decompile. The first-generation touchscreen is known only by its effect on the wire. One
hub-started shower was checked.

So **the Shower switch used to be the one thing that ran preset 1 as a preset** (the activation
call, `controlpresetorexperience {preset 1, On}`), which woke the 1800 s timer — 30 minutes on a
factory-setup install. See
[**What the integration does with preset 1**](#what-the-integration-does-with-preset-1) below.

Presets 2-10 are different: they are visible and editable in the app, their timers are the
owner's choice, and on the first-generation touchscreen that same value is the **countdown
displayed during a run** (it clears when the preset id clears). The integration leaves them
strictly alone.

##### Preset-driven vs. directly-driven, on the wire

The two are distinguishable, which is what confirmed the mechanism rather than merely fitting it:

```text
15:34:59.975  GCS_RECIEVED_STS   messageRecievedAndExecuted    <- preset activation is acked
15:35:00.061  GCS_SOLO_STS       presetOrExperienceId "1"      <- preset drives the session
16:04:59.725  GCS_SOLO_STS       1184c840  id "0"              <- preset timer expires: PAUSE
16:05:02.032  GCS_SOLO_STS       1184c801  id "0"              <- resumed by solowritesystem
```

The resume 2.3 s later was a **`solowritesystem` write, not a preset activation** — no
`GCS_RECIEVED_STS` appeared for it, and `presetOrExperienceId` stayed `0`. That session was
outside the preset's timer entirely.

⚠️ **Untested:** whether a directly-driven session then runs to the full `maximumRunTime`. This
one was stopped by hand at 444.67 s (`paused: false` — a real stop, not a timer), so the
prediction that it would have run to 3600 s is inference, not measurement.

##### What the integration does with preset 1

**Since 0.4.7 the integration never writes preset 1 and never activates it.**

Up to 0.4.6 it did both. The Shower switch activated preset 1 with `controlpresetorexperience`,
which brought the hidden 1800 s timer into play, and — to stop that timer cutting showers short —
setup sent one `writepreset` that raised preset 1's `time` to 3600 whenever it differed. That
write was a patch for a problem the activation caused. It is removed, together with the constants
and the planner behind it. Nothing in the integration calls `writepreset` on preset 1 any more.

What it does now:

* **It reads preset 1 and keeps its words.** Each preset's raw valve words (three bytes per
  valve, for example `Valve1 "0189c8"`, `Valve2 "0589c8"`) are kept from the setup `gcs-preset`
  read and from every `GCS_PRESET_STS` push, replacing the old words. The Konnect app rewrites
  the whole preset with every change to the defaults, so the words are always the current default.
  Only `Valve1` and `Valve2` drive anything; later slots in a push carry junk (see
  [When the preset list is pushed](#when-the-preset-list-is-pushed)).
* **The Shower switch runs the default shower from those words.** On decodes preset 1's two
  words into outlets, temperature and flow, and sends them in **one** `solowritesystem` — nothing
  after it, no preset activation. The water runs with `presetOrExperienceId` `0`, so only the
  outlets' `maximumRunTime` ends it. A zone that preset 1 opens nothing on is sent as an addressed
  word with outlet mask `0x00` and preset 1's temperature, never `00000000` (which makes the
  device discard the whole command). Off is unchanged.
* **If the words are not there**, the switch says the valve is not ready for control and sends
  nothing: preset 1 not read yet, or empty (a factory reset with setup skipped).
* **The Preset Active sensor stays off** for a Shower-switch start, as it does for the
  touchscreen, the app and an outlet switch: it follows `presetOrExperienceId`, which is `0`.
* **Nothing restores preset 1's old value.** An install that ran 0.4.x with the 3600 write keeps
  whatever preset 1 holds. Nothing reads it, and it can never outlast `maximumRunTime`. The
  Konnect app puts `1800` back the next time the default settings change, as does a factory reset.
* Presets 2-10 are never read for this purpose and never written, as before.

The cutoff feature is unaffected: it tracks `maximumRunTime` only (below).

##### What this means for the run-time cutoff feature

**Decision, owner's call 2026-08-17: the cutoff feature tracks `maximumRunTime` only. Preset
timers are deliberately out of scope and must not be folded in.**

A preset stopping at its own configured duration is the system working as configured — the user
chose that duration. The feature exists to defeat the *hardware* gate cutting a shower short, not
to override a preset's own setting. Restarting a preset-timer stop would resume showers the user
deliberately configured to end.

Consequences to expect, none of which are faults:

* A preset-timer stop logs `verdict: "ignored"` with a large `off_by` (1800.3 s here). Correct,
  and the `reason` field still says exactly why nothing was restarted.
* `sensor.<valve>_zone_N_outlet_1_max_run_time` shows the hardware gate. It is not the number
  that will stop a preset-driven shower, and is not meant to be.

##### This finding is what removed the limit-guessing code

The integration used to infer limits the valve had never announced: `MissedCutoffWatcher`
collected declined pauses and, once three landed within 2 s of each other, offered the duration
as a "suspected limit" that `ACT_ON_LEARNED_LIMITS` could promote into a real one.

**Removed 2026-08-17.** It rested on an assumption this section disproves — that repeated
identical pause durations mean an unannounced *hardware* limit. They do not. They are the
ordinary signature of a **preset timer**, and presets 2-10 are the owner's own settings. The
machinery would have offered 1800 s here, correctly identifying a real timer, and acting on it
would have restarted showers configured to end.

With both limits now understood there is nothing left to infer, so the detector fires **only**
on announced `maximumRunTime`. `test_no_limit_guessing.py` asserts the absence, including that
six identical 1799.9 s pauses in a row produce no fire and no suspicion.

##### The rule, confirmed by a controlled two-cutoff experiment

Run 2026-08-13 with `maximumRunTime` lowered to 900 s and four outlets opened at staggered
times, on a **directly-driven** session (`presetOrExperienceId: 0`):

```text
15:16:35  outlet 4 on
15:20:16  outlet 3 added
15:24:07  outlet 2 added
15:28:03  outlet 5 added

15:31:35  0584c806 / 1184c840   outlet 4 expires (899.96 s)
                                 zone 2 -> 0x40 PAUSE, mask cleared
                                 ZONE 1 UNTOUCHED, still mask 06 (outlets 2,3)

15:35:16  0584c840 / 1184c803   outlet 3 expires (899.95 s)
                                 zone 1 -> 0x40 PAUSE, mask cleared
                                 ZONE 2 UNTOUCHED, still mask 03 (outlets 4,5)
```

**The valve sends `0x40` with a cleared mask to the zone that expired, and re-sends the
other zone's mask unchanged.** Both zones fired independently within one session, in opposite
order, so this is not an artefact of which zone happens to be primary.

Two further facts the experiment pins down:

* **Accuracy is sub-second.** 899.96 s and 899.95 s against a 900 s limit.
* Each zone runs its own clock, and they fire independently.

> #### ⚠️ CORRECTION (2026-08-14) — this experiment did **not** show a per-outlet timer
>
> An earlier reading of this run concluded "the timer is per outlet, not per zone", reasoning
> that outlet 3 expired while outlet 2, opened 3m51s later, was stopped as collateral.
>
> **The run cannot distinguish the two models.** In both cutoffs the outlet that "expired" was
> the one that *started its zone*, so "900 s since that outlet opened" and "900 s since that
> zone began flowing" name the same instant. Both hypotheses fit every line above.
>
> Captures from 2026-08-14 do distinguish them, and the timer is **per zone**:
>
> ```text
> 01:36:34  zone 1 all closed
> 01:37:00  outlet 1 on          <- zone 1 starts flowing
> 01:43:20  outlet 3 added
> 01:45:55  outlet 1 closed      <- the outlet that started the zone is now OFF
> 01:52:00  0x40, mask cleared   <- 900.0 s after 01:37:00
>                                   outlet 1 had run 189 s; outlet 3, 520 s
> ```
>
> No outlet was open for 900 s, yet the zone was cut at exactly 900 s from when it began
> flowing. Three of the four cutoffs in that session have this shape. Full statistics and the
> consequences for anything restarting the shower are in
> [`valve_hex.md`](valve_hex.md#-important--maximumruntime-is-reported-per-outlet-but-timed-per-zone).

##### …but not always both zones. A directly-driven session stops only the affected zone

The same valve behaved differently when the session was **not** preset-driven
(`presetOrExperienceId: 0`):

```text
02:46:07  0185c804 / 1185c800   zone 1 outlet 3 opens                  <- clock starts
03:39:03  0585c804 / 1185c801   zone 2 outlet 4 added, 53 min in
03:46:07  0585c840 / 1185c801   EXACTLY 3600 s later: zone 1 paused
                                and cleared — ZONE 2 UNTOUCHED, still 0x01
03:48:07  0585c800 / 1185c801   zone 2 still running two minutes on
```

So the two observed behaviours are:

| Session started by | `presetOrExperienceId` | Effect of one outlet hitting its limit |
|---|---|---|
| `solowritesystem` directly | `0` | **that zone** paused and cleared; the other zone runs on |
| preset / experience | non-zero | **both zones** paused and cleared, and the preset id clears to `0` |

**Resolved 2026-08-14 — the preset reading is correct.** Replaying the whole corpus with
zone-level timing gives 11 cutoffs, and exactly one of them paused a zone that was nowhere
near its own limit:

| Cutoff | Zone that expired | Other zone | Preset |
|---|---|---|---|
| 08-13 20:52:46 | zone 2, 3598.7 s | zone 1 paused too, at **1831 s** | **1** |
| the other 10 | one zone at its limit | untouched, still flowing | `0` |

Zone 1 had 1769 s left and was cleared anyway, so "always per-zone" is excluded: something
stopped a zone whose own timer had not run out, and a preset was active in that one case and
no other. The valve ends the *experience*, and the experience owns both zones.

Consequences for anything restoring a session:

* Replay a pre-cutoff snapshot; never rebuild from current state.
* Restore the zone that expired **and** any zone that is merely *paused* alongside it. The
  second zone's timing proves nothing — only its pause flag identifies it.

The consequence for anything trying to resume: **by the time the close is visible, the record
of what was running is already gone.** Rebuilding a command from current state can only
restore the outlet that fired. The state has to be captured *before* the cutoff message —
which is why `Valve._remember_open_masks` keeps a snapshot and refuses to overwrite it
from a paused or all-closed word.

This session also reads as per-outlet at first glance — outlet 4 opened at 19:52:48 and the
cut landed 3598 s later, while outlets 2, 3 and 5, added 8, 30 and 18 minutes in, were
nowhere near their own limits. But outlet 4 is also what *started zone 2 flowing*, so the two
clocks coincide again. **It is the zone's timer**; see the correction above.

#### ⭐ CONFIRMED 2026-08-17 — the 60-minute session ceiling, and it stops rather than pauses

> ### ⚠️ SCOPED 2026-08-18 — this ceiling does **not** count when Home Assistant starts the shower
>
> Everything below is accurate for a session the Anthem Plus controller commanded, which is
> what was measured on 2026-08-17. A shower started through `solowritesystem` is a different
> case, and the controller's clock does not run for it at all.
>
> Measured 2026-08-18: a `solowritesystem`-started shower ran **5172.7 s wall clock** — 86
> minutes — past a 60-minute ceiling that never fired, while the controller published **zero**
> MQTT messages for the entire session. A clock anchored at the open would have expired at
> 08:52:01.179 local; the shower ran until 09:18:13.
>
> Full walkthrough, both capture files quoted in full:
> [case study 1](../case_studies/01_ha_driven_shower_hub_blind.md).
>
> **What still holds:** the mechanism, the arithmetic, the `0x00` signalling, and the ceiling
> itself for panel-started showers. **What is now scoped:** who it applies to. A GCS
> *preset*-started shower remains unmeasured.
>
> ### ✅ And the mitigation is now the fix — 2026-08-18
>
> **Set the valve's `maximumRunTime` and the controller's Max Shower Duration to the SAME
> value.** Measured across five case studies: the valve fires slightly **early** (−0.08 to
> −0.23 s against its limit) and the controller slightly **late** (+0.20 to +1.00 s), so with
> equal durations the valve's `0x40` pause always arrives first — by 1.087 s in the one
> session where both were at 900 s — and is always the actionable signal. The controller's
> `0x00` then lands on a zone Endless Shower has already restored.
>
> That is why `runtime_cutoff.py` **requires the pause flag again** as of 2026-08-18. A `0x00`
> at a matching duration is now declined and logged at WARNING naming this configuration as
> the likely cause. See [`../case_studies/03_both_ceilings_at_15_minutes.md`](../case_studies/03_both_ceilings_at_15_minutes.md).

**There is a third timer.** Beyond the per-outlet `maximumRunTime` and a preset's own `time`,
the valve ends a zone **3600 s after that zone first started flowing** — and that clock keeps
running while the water is off between restarts, so nothing that reopens the valve can
outrun it.

Measured on a directly-driven session (`presetOrExperienceId: 0`), Endless Shower on,
`maximumRunTime` `900` on all six outlets:

```text
17:43:07.255  0584c804              zone 1 opens                <- session clock starts
17:58:07.135  0584c840  899.88 s    paused -> restarted at 17:58:08.582   (1.45 s off)
18:13:08.496  0584c840  899.91 s    paused -> restarted at 18:13:10.690   (2.19 s off)
18:28:10.452  0579c840  899.76 s    paused -> restarted at 18:28:11.987   (1.54 s off)
18:43:07.462  056ec800  895.47 s    STOPPED — no 0x40, nothing restarted it
```

The arithmetic is what identifies it. Flow: 899.88 + 899.91 + 899.76 + 895.47 = **3595.02 s**.
Water-off gaps: 1.45 + 2.19 + 1.54 = **5.18 s**. Total **3600.20 s**, wall clock, from the
zone's first opening — the final leg short of its own 900 s limit by exactly the time the
restarts had the valve closed.

Two things follow, and both matter to anything restarting a shower:

* **The ceiling counts the gaps.** It is wall clock since the zone opened, not accumulated
  flow — accumulated flow would have allowed a full fourth leg and cut at 3600 s of water.
* **It signals with `0x00`, not `0x40`.** Every `maximumRunTime` expiry in the corpus pauses;
  this one stops. That is consistent with it being a session *end* rather than a hold — the
  valve reported `configWriteAllowedFlag` back to `1` at the same instant, which it does when
  the primary valve goes idle, while zone 2 kept running for another six minutes untouched.

**✅ MECHANISM CONFIRMED by the owner, 2026-08-17 — it is the HUB's own timer, not the
valve's.** The two devices each enforce a maximum shower duration, independently, and they
signal it differently:

| | where it is set | value on this install | what it writes |
|---|---|---|---|
| **GCS valve** | `maximumRunTime`, per outlet | 900 s (15 min) | **`0x40`** — pause, mask cleared |
| **Anthem Plus HUB** | its own max shower duration | **60 min** | **`0x00`** — stop |

So `0x00` was never a strange valve behaviour. It is the HUB stopping the shower, using the
same plain stop every HUB-issued stop uses — exactly what the control-surface table above
already says the Anthem Plus panel writes. The valve pauses; the controller stops. Once the
two timers are seen as belonging to two devices, every number lines up.

⚠️ **This also corrects a belief carried in earlier notes: the HUB's shower duration is NOT
ignored.** It was thought to be inert because of the firmware 2.88 bug that broke HUB flow
control. It is live, it is still 60 minutes, and it ended this shower.

**It is timed per zone, from the start of that zone's continuous run.** The stop cleared zone
1 only; zone 2 kept running for another six minutes and was never touched. Zone 1's clock
started at 17:43:07 — when zone 1 *re-opened* — not at 17:39:07 when the shower itself began,
because zone 1 had been closed from 17:39:37 to 17:43:07. Zone 2's own 60 minutes was never
reached; its last continuous run began at 18:21:25.

**A 3.5-minute gap resets the HUB's clock; a 1.5-second one does not.** That is the whole
reason the ceiling caught us: our restore closes the valve for 1.2–2.2 s, which the HUB reads
as the same session continuing, so the gaps are counted rather than resetting anything.
**Where the threshold sits between 1.5 s and 3.5 min is unmeasured.**

**Where the setting lives is unknown.** It is in **no capture on disk** — not the local
`hub_config` read, not any cloud HUB response; a search of every HUB and config capture for a
field valued 60 or 3600 returns nothing. Reading it, so the cutoff detector could use it as an
announced limit instead of inferring anything, is an open item.

> ##### ⚠️ Consequence: "a cutoff always pauses" was retired on 2026-08-17
>
> The detector required the `0x40` flag, so this cutoff was logged
> `verdict: "ignored", reason: "stopped (0x00) rather than paused (0x40)"` and the shower
> stayed off with the owner still in it. **At the owner's instruction the flag is no longer
> required** — `0x00` and `0x40` are treated alike, and duration does the whole job.
>
> Replaying all 1267 valve samples in the corpus through the changed detector fires **25**
> times, every one a genuine timer event within tolerance of a real limit, and **no false
> positives** — the 91 recorded stops never came closer than 123 s to a limit, this ceiling
> excepted at 4.53 s. What it costs is stated in `anthem_plus/runtime_cutoff.py`: a
> deliberate stop landing inside the tolerance window now gets restarted, and Home
> Assistant's own stops are protected by `note_local_write()`'s grace rather than by the flag.
>
> ⚠️ **Dropping the flag does not catch the ceiling at every Max Shower Duration.** A
> duration must still match an announced `maximumRunTime` within `CUTOFF_TOLERANCE_SECONDS`,
> and 3600 only lands near one because the limit is 900 (4 × 900 ≈ 3600, minus the gaps). At
> 20 or 25 minutes the ceiling falls mid-leg and is logged as an ordinary unexplained stop.
> Closing that needs the session clock tracked explicitly.

#### A valve reboot dumps the complete set — the only known way to force it

**Power-cycling the valve emits one `READ_GCS_OUTLET_CONFIG_CFG` per outlet, in id order,
about a second apart, a few seconds after `DEVICE_REBOOT_STS`.** Measured 2026-08-13 on the
K-28212:

```text
19:41:43.443  DEVICE_REBOOT_STS
19:41:48.614  READ_GCS_OUTLET_CONFIG_CFG   outLetId 0   maximumRunTime 3600
19:41:49.804  …                            outLetId 1
19:41:51.008  …                            outLetId 2
19:41:52.023  …                            outLetId 3
19:41:53.227  …                            outLetId 4
19:41:54.329  …                            outLetId 5   (11 s after the reboot marker)
```

All six carried identical limits: `maximumRunTime` 3600 s, flow 16–200, temperature 150–450.
Outlet types were 62, 52, 1, 11, 39, 21 — the same as the documented mapping.

Two consequences:

* **There is a way to know when the set is complete after all.** `DEVICE_REBOOT_STS` marks
  the start, and one message per outlet follows. Anything needing the full configuration can
  ask the owner to power-cycle the valve rather than waiting indefinitely.
* **Nothing can request this over the network.** Every plausible REST name 404s
  (`gcs-outlet-config`, `gcs-outletconfig`, `gcs-outlet-configuration`, `gcs-valve-config`),
  so a physical reboot is the only trigger anyone has found. That is why the integration
  **persists** what it learns — see `CONF_OUTLET_RUN_TIMES`.
Useful *after* setup as a cross-check that the selected model matches the hardware.

#### It cannot give the per-zone split on its own

There is **no zone field** — just a flat `outLetId`. On the test system the ids line up as
zone 1 then zone 2, but two readings fit that evidence equally and a 3+3 system cannot
separate them:

| | A: ids are dense | B: ids are slotted per zone |
|---|---|---|
| K-28212 (3+3) | `0 1 2 3 4 5` | `0 1 2 3 4 5` — identical |
| K-28211 (2+2) | `0 1 2 3` | `0 1 _ 3 4 _` — **gaps reveal the split** |

If **B** holds, a gap in the id sequence would give the per-zone counts directly, and the
model selection could be dropped for any account that receives these messages. Confirming it
needs a capture from a **K-28209, K-28210, or K-28211** — any valve that does not populate
all six slots.

`outLetFlags` is `1` for every outlet here, so it does not distinguish installed from absent
on this system either.

## 1c. `writeoutletconfig` — setting Max Shower Duration

**Sources:** JADX decompile of Konnect **3.0.1**, plus live verification on this account
2026-08-17. ⚠️ **The store version at the time of writing is 3.0.5**, so every statement below
that describes the *app* is pinned to 3.0.1 and may have moved. Statements about the *device*
were verified live.

```
POST /platform/api/v1/commands/gcs/writeoutletconfig
```

### ⚠️ Where the app disagrees with the hardware

This is the important framing: **what the Konnect app exposes is narrower than what the valve
holds, and in one case the app misreads the valve outright.** Do not infer device limits from
app behaviour.

| | Konnect 3.0.1 | This valve, live |
|---|---|---|
| Max Shower Duration picker | **15/20/25/30 min** (900–1800 s) — `IntRange(15,30)` filtered to multiples of 5 | holds **3600** |
| Value→index mapper `p1()` (dead code) | 15–60 min, step 5 → **900–3600** | consistent |
| Upper bound constant / clamp / validation | **none anywhere on the send path** | unknown |

`p185fj/o.java` declares `min=15, max=30, step=5`, but **only the step is ever read** — nothing
references the bounds. They document intent and enforce nothing.

So 3600 is legal in the designed domain and simply unreachable from 3.0.1's picker. 2700 has
never been observed for the same reason: no shipped picker could produce it, even though `p1()`
maps it to index 6.

> ### 🚨 3.0.1 misreads any value above 1800 — and one tap rewrites it
>
> `p185fj/o.java:24-36` snaps the device's value into 15–30 before choosing a wheel index.
> Trace `a(60)`: `60 >= 20` → `i11 = 25`; `60 < 25` false; `(60 >= 30) && (60 == 30)` false →
> **returns 25**.
>
> **On a valve set to 3600, the app displays 25 min, and tapping Save writes 1500.** Anything
> above 1800 is mis-displayed and one accidental Save from being silently cut. A vendor defect;
> nothing this integration can prevent. Worth telling any user who has a duration above 30 min.

### The envelope

Wrapper key is **`gcsOutletConfigControlModel`** — same envelope as `writepreset`, different key
and inner model. Every value is a **string**.

```json
{ "deviceId": "gcs-…", "sku": "GCS", "tenantId": "<tenant-guid>",
  "gcsOutletConfigControlModel": {
    "outLetId": "0", "outLetType": "62", "outLetFlags": "1",
    "minimumOutletTemperature": "150", "defaultOutletTemperature": "388",
    "maximumOutletTemperature": "450",
    "minimumFlowrate": "16", "defaultFlowrate": "200", "maximumFlowrate": "200",
    "maximumRuntime": "3600" } }
```

`maxVolume` exists in the model and the app sends it on its commissioning path; it is absent
from both read surfaces here, so this integration omits it. `purge` is declared but **has no
setter** — R8 stripped it as unreachable, so the app's real body is 11 keys and never 12.

### 🚨 The read and write key spellings differ

| MQTT read (`READ_GCS_OUTLET_CONFIG_CFG`) | REST write body |
|---|---|
| `maximumRunTime` | **`maximumRuntime`** |
| `maximumFlowRate` | **`maximumFlowrate`** |
| `minimumFlowRate` | **`minimumFlowrate`** |
| `defaultFlowRate` | **`defaultFlowrate`** |

Capital `T`/`R` on the read side, lowercase on the write side. The temperature keys and
`outLetId` / `outLetType` / `outLetFlags` match on both.

**Do not build a write body by copying MQTT keys.** Gson drops unmatched keys silently, the API
returns 201, and nothing is applied — four of eleven fields would vanish. That is the same
lenient-success failure that cost seven guesses on `writepreset`, and it would look exactly like
a device-side limit.

### ✅ CORRECTION — outlet config IS readable on demand

**`gcsadvancestate` carries `setting.valveSettings[].outletConfigurations[]`.** Verified live
2026-08-17. This integration has always called that endpoint — `topology.py` reads
`noOfOutlets` from the same response — and simply never looked inside the array.

This corrects a claim repeated in `const.py` and in §1a of this document: that `maximumRunTime`
is *"otherwise unobtainable on demand"* and that *"there is no REST endpoint for outlet
configuration"*. The **read-only paths** listed as 404 (`gcs-outlet-config` and friends) really
do 404 — but the data was reachable all along under `gcsadvancestate`.

### Units — the read source decides whether you convert

| Read source | Temperatures | Flow rates | Before writing |
|---|---|---|---|
| MQTT `READ_GCS_OUTLET_CONFIG_CFG` | tenths °C (`388`) | byte units (`200`) | **pass through** |
| REST `gcsadvancestate` | °C (`38.8`) | display (`50`) | **×10 and ×4** |

Verified live: REST returned `maximumOutletTemperature: "45"`, `minimumFlowrate: "4"`,
`defaultOutletTemperature: "38.8"` — display units, settling an open question the decompile
could only infer. The write body wants wire units either way (`v0()` = ×10, `t0()` = ×4).

`v0()` special-cases one value: 49.0 °C → `488`, not 490 — 488 tenths is exactly 120 °F.

> 🚨 **`maximumOutletTemperature` is the scald limit.** Whole-record replace means omitting it,
> or writing it on the wrong scale, changes it. Assert the outgoing value matches what was read
> before every write, and abort if not.

### ✅ VERIFIED 2026-09-15 — the valve enforces the scald limit in firmware

**The valve clamps an over-limit temperature down to `maximumOutletTemperature` and reports the
clamped value.** The app's slider is *not* the only thing standing between a third-party client
and water above the owner's configured ceiling.

Deliberate live test on the reference K-28212, whose limit is `maximumOutletTemperature` = 450
tenths °C (45.0 °C / 113 °F) on all six outlets. Sent via `send_valve_hex`, bypassing every
Home Assistant-side bound:

| | sent | echoed by the valve |
|---|---|---|
| zone 1 | `01CDC804` — 0x1CD (461 tenths) = **115.0 °F**, outlet 3 | `01c2c8…` — 0x1C2 (450) = **113.0 °F** |
| zone 2 | `11CDC800` — 0x1CD (461 tenths) = **115.0 °F**, no outlet | `11c2c8…` — 0x1C2 (450) = **113.0 °F** |

Both zones clamped. **Zero** occurrences of `cd` in the capture for the whole episode; every
`primaryValve1` and `secondaryValve1` word carried `c2`. The write was *accepted* — no error in
the Home Assistant log, no rejection from the API — and silently reduced. The wall touchscreen
switched its temperature display to **"Max"**, which is the same event seen from the panel.

Two things follow:

* **A client cannot drive the valve past the owner's configured limit.** This is the opposite
  of the working assumption, which extrapolated from flow, `maximumRunTime` and
  `maxshowerduration` writes — all of which this API *does* accept unclamped (§1c, §2, and
  `hub/local_api.md`). Temperature is not like them, which in hindsight is the expected
  asymmetry: temperature **is** the scald limit.
* **Treat the echo as truth still holds, and now does useful work.** A client that reads its
  own setpoint back from the valve self-corrects to the clamped value rather than displaying a
  temperature the water never reached.

> **Still not proven:** that the valve clamps *every* field. This result is for temperature
> against `maximumOutletTemperature` only. Flow and runtime remain unclamped on the evidence
> in §1c and §2.

### One outlet per call, chained on success

There is **no list form**. The app writes N sequential calls, one per outlet, each carrying that
outlet's complete record with the same `maximumRuntime`, and only issues the next after a 2xx
(`p185fj/m.java:514-518`). **A failure mid-loop leaves outlets in mixed state.**

### The response proves nothing

```java
class CommandSuccessResponseModel { String correlationId; Long timestamp; }
```

No status, no error code, no echo of the applied value. The app performs **no read-back** — on
the last outlet's success it waits 5000 ms and shows a local dialog. So a 201 means *accepted for
delivery*, never *applied*. **Verify by reading the value back**, and allow time: an immediate
`gcsadvancestate` read still shows the old value, because that document only updates once the
device reports.

### ✅ Verified live — 2026-08-17, K-28212, six outlets

Eighteen writes, three values, shower off. **Every one applied exactly. Nothing was clamped,
nothing was ignored, and no other field moved.**

| value | outlets written | read back | scald limit | flow bounds |
|---|---|---|---|---|
| **900** | 6 | `900 x6` | `45` unchanged | `50` / `4` unchanged |
| **1800** | 6 | `1800 x6` | `45` unchanged | `50` / `4` unchanged |
| **3600** | 6 | `3600 x6` | `45` unchanged | `50` / `4` unchanged |

Every call returned **HTTP 201** with `{correlationId, timestamp}`.

**This is the app-vs-hardware gap made concrete.** Konnect 3.0.1's picker can only produce
900–1800, yet **3600 was written and accepted**, exactly as the dead `p1()` mapper's 900–3600
domain predicts. The picker range is a UI limitation, not a device limit.

⚠️ **Values above 3600 have deliberately not been tested.** Everything above is inside the
designed domain; the real ceiling question is still open.

#### ❌ 3600 is the ceiling — three values above it were rejected

| value | > 3600 | ×300 | ×900 | in 3.0.5 picker | result |
|---|---|---|---|---|---|
| 3601 | yes | no | no | no | **rejected** |
| 3900 | yes | yes | no | no | **rejected** |
| **4500** | yes | **yes** | **yes** | no | **rejected** |

4500 satisfies every grid hypothesis on the table — 300, 900 and 1800 — so grid rules are
eliminated as the explanation for its rejection. **3600 is the effective maximum.**

**The rejection signature is silence.** Every one returned **HTTP 201** with a `correlationId`,
then produced *nothing*: no device push, no state change, no error anywhere. Identical to a
malformed-body rejection. A 201 from this endpoint means "accepted for delivery" and nothing
more, for out-of-range values as much as for wrong shapes.

What makes that readable at all is the null test: writing 3600 **over** 3600 *did* produce a
device push. So silence means rejected, not "nothing changed so nothing was announced". Without
that control the two are indistinguishable.

> ⚠️ **Still open, and deliberately unanswered:** whether 3600 is a *ceiling* or simply the top
> of an *allowed list*. The 3.0.5 picker is curated rather than uniform — 15/20/25/30/45/60 min
> = 900/1200/1500/1800/2700/3600 — skipping 35/40/50/55. A 300-multiple absent from that list,
> **2100** (35 min), would decide it. Not tested; the owner's interest was only in whether 3600
> could be exceeded, and it cannot.
>
> It matters only for entity design: a `number` bounded 900–3600 step 300, versus a `select` of
> exactly six values.

##### Build note — the picker moved between app versions

| Konnect build | Max Shower Duration options |
|---|---|
| **3.0.1** (the decompile) | 15/20/25/30 min → 900–1800 |
| **3.0.5** (current store) | 15/20/25/30/45/60 min → 900–3600 |

So 3.0.1's narrow list really was a UI limitation, exactly as the dead `p1()` mapper implied —
and 3600 was writable all along. **The current app's own maximum now coincides with the device's.**
This is the cleanest example of the rule that app behaviour is not evidence of hardware
capability: same valve, same firmware, two different apparent limits.

#### Four practical findings from the run

1. **An immediate read-back lies.** `gcsadvancestate` is a cloud document that updates only when
   the device reports. Reading it ~1 s after a 201 still showed the *old* value; the change
   appeared within the 25 s wait. Do not conclude "ignored" from a fast read — that is exactly
   how a working write looks like a device-side limit.
2. **A no-change write still triggers a device push.** The null test — writing 3600 over 3600 —
   produced a `READ_GCS_OUTLET_CONFIG_CFG` announcement anyway. So `writeoutletconfig` is a
   reliable way to **force** an outlet-config announcement, which is otherwise unprompted and
   arrives roughly twice a session. That has obvious value for the cutoff feature's cold start.
3. **The integration picks it up with no extra work.** `_learn_run_times` sees the device push
   and persists to the config entry unaided — observed mid-sweep holding `1800` for all six, then
   `3600` after the restore. The whole loop is: write → cloud → valve → MQTT → coordinator →
   config entry.
4. **The write order is per outlet and the device echoes per outlet.** Six writes produced six
   pushes, ~0.5 s apart, matching the app's chained loop.

### The app refuses to send while water is running

`p185fj/h.java:284-303` gates Save on three conditions — offline, valve not found, and any outlet
running — the last raising *"Settings cannot be saved while any outlet is running."* Whether the
cloud or firmware enforces this too is untested; the app never gets that far. **Run any
experiment with the shower off.**

Nothing else is sent: no `uiconfigsuccess`, no state re-read, no follow-up of any kind.

## 2. Direct "turn on water" = `solowritesystem` (no preset read needed)

`POST /platform/api/v1/commands/gcs/solowritesystem`
Body `AnthemWriteSoloStatusRequestModel` = `{deviceId, sku:"GCS", tenantId, gcsValveControlModel}`.

```json
{
  "deviceId": "gcs-sio32343h7", "sku": "GCS", "tenantId": "<oid>",
  "gcsValveControlModel": {
    "primaryValve1":   "0179C801",
    "secondaryValve1": "1179C801",
    "secondaryValve2": "00000000"
  }
}
```

Word layout is `[valve index + status/temp-high][temp low][flow][outlet mask + state]` —
decoded fully in [`valve_hex.md`](valve_hex.md). For the example above: byte 0 `01` =
valve 1 with the temperature high bit, temp `79` → 37.7 °C ≈ 100 °F, flow `C8` = 100%,
mask `01` = outlet 1 open.

`secondaryValve2` … `secondaryValve7` are `00000000` on this system. Since the second-valve-body
build the integration decodes `secondaryValve2` and `secondaryValve3` as zones 3 and 4 of a
second physical body, read-only: an all-zero word means "not fitted" and anything else is
decoded like `primaryValve1`. No capture of a fitted second body exists yet; see
[`architecture.md`](../architecture.md).

> **On a two-valve system, send a real word for BOTH valves every time.** `00000000` means
> "no valve addressed" and appears to make the device discard the *entire* command — a
> command sent as `v1=00000000 v2=11849C01` opened nothing, while `v1=0185C800 v2=1185C801`
> (an addressed but closed valve 1) opened valve 2 immediately. A valve that should stay
> shut gets mask `0x00`, not the all-zero sentinel.

**Key point:** the library reads the `default shower` preset only to reuse your configured
temp/flow/outlets — a convenience, **not required**. To just turn on water, send
`solowritesystem` with a fixed word and skip the preset read.

**`solowritesystem` is how the app drives the shower**, but it is *not* the only way to run a
preset — see §2a. An earlier revision of this document claimed
`controlpresetorexperience` merely "selects" a preset and that a `solowritesystem` follow-up
was unavoidable. That was a symptom of the library sending the wrong body: with the correct
`{preset, action}` shape, activation is a single call.

### ⚠️ One valve command at a time — the echo lags the write (GitHub issue #1, 2026-09-03)

A `solowritesystem` write carries the complete state of both zones, so a client changing one
field must supply every other field from *somewhere*. The only source is the valve's own
`GCS_SOLO_STS` report, and that arrives over MQTT **after** the REST call has already
returned — 1.1–2.1 s on the system documented here, 0.12–0.65 s between paired reports in the
reporter's capture. Two writes inside that gap, the second built from reported state, produce
this (the reporter's K-28212, warm-up disabled):

| HA receipt (UTC) | Δ | `primaryValve1` | decodes to |
|---|---|---|---|
| `20:37:54.366Z` | | `019bc80100000001` | `0x19B` (411) = 41.1 °C = 106 °F, mask `0x01` — outlet 1 opened |
| `20:37:54.586Z` | +0.219 s | `01a6c80000000001` | `0x1A6` (422) = 42.2 °C = 108 °F, mask **`0x00`** — closed again |

The automation was `switch.turn_on` on zone 1 outlet 1 followed immediately by
`number.set_value 108`. The temperature write was built while the reported mask still read
`0x00`, so it carried `0x00`, and the valve did what it was told: 108 °F, water off. With a 3 s
`delay:` between the two actions it worked, because the first write's echo had landed.
(Report log `report_20260903T203019Z`, rids 47–48.)

**The rule, and why it is a rule rather than a fix in the integration.** With the valve's
warm-up **disabled** (the reporter's case — `warmUpDisabled` in their diagnostics,
`warmUpNotInProgress` in all 17 of their messages), space valve commands so each one's echo has
landed before the next is built: **3 s is enough on every such system seen.** With warm-up
**enabled, no delay makes a two-step automation work** — a command inside the warm-up hijacks
it (below), and a command after the warm-up's pause is built from the paused word, whose
assignment is cleared, so it writes mask `0x00` and ends the session. There the answer is one
complete write with `send_valve_hex`, which is what the Konnect app effectively does: it builds
every write from its own known outlets. An integration-side fix was
built, reviewed and live-tested on 2026-09-06 (a remembered "last written" baseline for the
next write) and **withdrawn by the owner the same day**: on a valve with warm-up enabled it
made things worse. Opening an outlet starts the valve's warm-up on the warm-up set
(`0x07`/`0x03` here) and the word reports *those* outlets; a second write inside the warm-up —
however it is built — is **applied immediately and replaces the warm-up set with the written
outlets**, so the warm-up ran on the chosen outlet alone (cold water on the user), then ended
in the valve's normal post-warm-up pause with nobody to resume it. Gating on the warm-up flag
is not an answer either: the flag can clear while the sequence is still running, and §3 already
records warm-ups that never showed a flag at all. So the safe shape is the simple one — one
command that says everything; and where two are unavoidable, warm-up off and a 3 s gap.

**2026-09-06, later the same day — `custom_shower` ships the one-command rule as a form.**
`kohler_anthem_plus.custom_shower` takes outlets, a temperature per zone and an optional flow
as typed fields and sends **one** complete write built from those fields alone (`encode_shower` in
`anthem_plus/valve_hex.py`): an outlet left off is closed, a zone with nothing on is
written `0x00`, nothing is read from the report. It fires once. Its opt-in *Keep shower on
after warm-up* (**beta** — two runs on one valve as of 2026-09-06) re-sends the same two words
once the valve's warm-up ends in its pause, judged from the GCS stream only
(`anthem_plus/warmup_resume.py`). The corpus behind that rule — 33
valve warm-ups 2026-08-07 → 2026-09-06 (the two `custom_shower` runs that evening included),
minus the two interrupted by Home Assistant writes that day, so 31 natural endings, first
report after `warmUpInProgress` clears:

| ending | count | then |
|---|---|---|
| `0x40` on both zones, masks cleared, atTemp set | 24 | a person picks outlets 6–175 s later, or the pause self-terminates at +120 s |
| zone 1 `0x40`, zone 2 still on its half of the warm-up set (`0x03`) | 3 | both zones `0x40` 0.1–0.2 s later |
| warm-up set still on (`0x07`/`0x03`) with the status already cleared | 2 | both zones `0x40` 0.1–0.2 s later |
| zone 1 plain `0x00`, zone 2 `0x40` | 1 | the person picked zone 2 outlet 1 at +8.8 s |
| plain `0x00`/`0x00`, no pause | 1 | a new warm-up began 14 s later — a wall restart, not a natural end |

So the pause bit is present on at least one zone in **30 of 31**, and on both within 0.2 s in
29. The watcher's rule: `warmUpInProgress` must be seen within 20 s of the write, else there is
nothing to do (the window was 10 s until 2026-10-08 — see below); then the first
report with the status cleared **and** a pause bit on any zone triggers one re-send; a
status-cleared report with masks `0x00` and no pause is a stop and abandons; unpaused outlets
other than the warm-up's own (the masks of the last `warmUpInProgress` report) mean a person
picked them and abandon at once — sticky, so their later pause is never mistaken for the
warm-up's; the warm-up's own outlets still running unpaused for more than 3 s abandon too;
180 s is the hard cap; any other command sent from the integration in between cancels it. The controller's
`showerwarmup` flag is never consulted — it never coincides with the valve's `warmUpStatus`
(0 of 30 and 0 of 50 above). **This is not the withdrawn baseline**: it is per call, opt-in,
re-sends only its own caller's words, and never delays, gates or rebuilds a write.

**2026-10-08 — the first-echo window widened from 10 s to 20 s.** It was 10 s on the belief
that the valve's first echo always lands 1.1–2.1 s after the REST call returns. Over the 34
accepted valve writes in the command journal (2026-09-25 → 10-08) the median is 0.66 s, but two
took longer than 10 s: **13.4 s** (2026-09-25, an all-off write, so nothing depended on it) and
**11.9 s** (2026-10-08 01:49Z, a `custom_shower` with *No pausing warm-up* on). In that second
one the watcher gave up at 10.05 s ("no warm-up within 10 s"), the valve's first
`GCS_SOLO_STS` arrived 1.8 s later already saying `warmUpInProgress` (`0x07`/`0x03`), and the
warm-up ended 28.6 s after that in its normal `0x40` pause on both zones, with nothing left
watching to re-send. The controller's `SHOWER_VALVE_STS` showed the warm-up outlets 1.0 s
after the write; the delay was in the valve's own report reaching the cloud. Twenty seconds
covers both slow cases. It is deliberately not wider: the owner has seen a valve whose water is
already warm behave differently, and the window is the time a no-warm-up shower keeps its
watcher open. A longer window cannot cause a resume on its own; a resume still needs
`warmUpInProgress` seen first.

**What the corpus says about the valve's own warm-up, learned the same day** (31 episodes,
2026-08-07 → 09-06): it runs 8–69 s, **ends in `0x40` on both zones with the assignment
cleared and atTemp set** in 24 of 30 cases, and then waits for a human to select outlets at the
wall — or self-terminates at +120 s. It never hands off to a selection by itself (the
*controller's* warm-up does — case study 2 §6e — two products, two behaviours). Consequence:
**a Home Assistant outlet switch on a warm-up-enabled valve warms up, pauses, and ends;**
it does not run the outlet unless something resumes. A stop written during warm-up (mask
`0x00`) takes effect at once.

## 2a. Presets — read, activate, update, create

**Live-verified 2026-08-12** unless a row says otherwise. Bodies originate in the Konnect
3.0.1 decompile.

| Purpose | Method + path | Body | Status |
|---|---|---|---|
| Read | `GET /devices/api/v1/device-management/gcs-preset/{deviceId}` | — | ✅ verified |
| Activate | `POST …/commands/gcs/controlpresetorexperience` | `{deviceId, sku, tenantId, preset, action:"On"}` | ✅ **verified live** |
| Stop | same | same with `action:"Off"` | ✅ **verified live 2026-08-13** — pauses (0x40), clears preset id |
| Update existing | `POST …/commands/gcs/writepreset` | wrapper `gcsPresetControlModel` | ✅ **verified live** |
| Create new | `POST …/commands/gcs/createpreset` | flat, no wrapper, no `presetId` | ❓ untested |

### Activate — one call, no valve write

```json
{ "deviceId": "…", "sku": "GCS", "tenantId": "<oid>",
  "preset": "<presetId>", "action": "On" }
```

**Verified live**: preset 1 activated, water ran for 60 s, zone 2 outlet 1 opened at the
preset's stored temperature and flow. **The valve runs the stored preset itself** — no
`solowritesystem` follow-up, no select-then-open sequence.

```text
13:58:06  activate preset 1     -> {"correlationId": "03f76e3c-…"}
13:58:11  v2 out=[100] t=38.9 f=50
13:58:53  v1 atTemp=1              primary valve asserts while zone 2 runs
```

The REST response carries **only a `correlationId`** — it says the request was accepted, not
that anything happened. Judge success from `gcs-state` or MQTT, never from the response.

#### Activation applies only the zones it opens an outlet on

Preset 1's valve1 word was `0185C8` — 38.9 °C, mask `0x00`. The valve **ignored that
setpoint**: valve 1 stayed at `017cc800` (38.0 °C) before, during, and after, while valve 2
took the preset's values.

```text
preset valve1 = 0185C8 (38.9C, no outlets)  ->  device valve1 unchanged 017cc800 (38.0C)
preset valve2 = 0585C8 (38.9C, outlet 1)    ->  device valve2 became   1185c801 (38.9C)
```

So a preset **cannot** set an idle zone's temperature. Only a zone it also opens.

#### `GCS_RECIEVED_STS` — a command acknowledgement

Activation emits an MQTT message not in the documented GCS code list, ahead of the state
message (Kohler's spelling):

```json
{"status": "messageRecievedAndExecuted", "sysId": "GCS-INVE989T6Y", "code": "GCS_RECIEVED_STS"}
```

Two occurrences across all captures. Since the REST response proves nothing, this is the
cheapest signal that a command actually **executed** rather than merely being accepted.

> ### ✅ "Default shower" is created by the SETUP WIZARD, not a factory constant
>
> Established 2026-08-14 by factory resetting the valve and **skipping setup entirely**:
>
> ```text
> preset  1  name=''  time=0  V1=000000  V2=000000
> preset  2..10       same — all ten slots blank
> ```
>
> The wizard asks which outlets are the default and then requires a water-line calibration;
> preset 1 is written from those answers. Skip setup and the valve has **no presets at all**.
>
> This explains why preset 1's stored flow drifted across every capture (36.0/78.0 →
> 34.5/82.5 → 35.5/79.0) and why its `time` moved between 1800 s and 3600 s — it was never a
> fixed reference. Anything keyed to preset 1's values is keyed to *that install's* setup run.
>
> **Factory defaults, visible for the first time on an un-set-up valve:**
> `maximumRunTime` **1800 s**, `defaultOutletTemperature` **380** (38.0 °C),
> `minimumFlowRate` 16, `maximumFlowRate` 200, `outletType` null.
>
> #### Confirmed again 2026-08-15, and preset 1 is back
>
> The owner completed the default-outlet setup that had been skipped, and preset 1 reappeared:
>
> ```text
> 2026-08-15T00:00:04  preset 1  name='Default shower'  time=1800  V1=017cc8  V2=057cc8
> 2026-08-15T00:20:31  preset 1  name='Default shower'  time=1800  V1=0184c8  V2=0584c8
> ```
>
> Two results, both new:
>
> * **`time` came back as `1800`, the factory default above** — not the `3600` it held before
>   the reset. **The owner reports this 30-minutes-per-outlet value overrides the max shower
>   time set on the HUB.** The valve re-announces `maximumRunTime` for all six outlets within
>   **5–11 s of every reboot** (08-13 19:41:48 → 3600; 08-14 20:04:37 → **1800**), so a limit
>   set on the panel can silently revert. Changes *not* near a reboot are the owner's.
> * **Its stored flow is `C8` — 100% on both zones**, where every pre-reset capture held a
>   ceiling value (34.5/82.5, then 35.5/79.0). A preset fossilises whatever the valve reported
>   when it was written, so this is independent confirmation that an uncalibrated valve has **no
>   ceiling at all** — see
>   [`valve_hex.md`](valve_hex.md#an-uncalibrated-valve-has-no-ceiling--measured-2026-08-15).
>
> The `defaultOutletTemperature` 380 also shows up directly: `017cc8` decodes to 38.0 °C.

### `presetOrExperienceId` — which preset is running

Carried in **every** `GCS_SOLO_STS` and in `gcs-state`, so the device tells you which preset
is active without being asked. **It latches for the whole session**, it is not a one-shot
blip. Verified live 2026-08-12 across activation, pause, resume, stop, and manual writes:

| Event | Valve word | `presetOrExperienceId` |
|---|---|---|
| Activate preset 4 | `v2=1186c801` | **`4`** — latches |
| **Pause** (mask `0x40`) | `v2=1186c840` | **`0`** — cleared |
| Resume / re-activate | `v2=1186c801` | **`4`** — latches again |
| Setpoint changed mid-session | `v2=118ac801` | **`4`** — **survives** |
| **Stop** (mask `0x00`) | `v2=118ac800` | **`0`** — cleared |
| Outlet opened by `solowritesystem` | `v2=118ac801` | **`0`** — never set |

Four consequences:

- **Pause and stop both clear it.** The field cannot distinguish a held session from a
  finished one — read the pause bit for that.
- **It survives temperature and flow changes.** Adjusting setpoints mid-session leaves the
  preset latched, so "which preset is running" is not invalidated by the user nudging a dial.
- **Only a preset activation sets it.** Opening an outlet with `solowritesystem` leaves it at
  `0`, even with water running. It means *"a preset is driving this"*, not *"water is on"*.
- **The clear lags by one message.** On stop, the device emits the new valve state still
  carrying the old id, then a second message with `0`, both inside the same second:

  ```text
  21:47:39  presetId=4  v2=1184c800   outlets already closed
  21:47:39  presetId=0  v2=1184c800   id cleared
  ```

  Anything driven off this field will briefly show the preset after it stopped.

Presets and **experiences** share this one field, which is why it is not called `presetId`.
Resolve it against the preset list's `isExperience` flag before displaying it as a preset.

> #### ⚠️ IMPORTANT — a preset activated **during warm-up** never latches
>
> Reported by the owner and confirmed twice: start a preset while the valve is running its
> warm-up sequence and `presetOrExperienceId` **stays `0` for that whole session**, even
> though the preset's own valve word is applied.
>
> ```text
> 22:06:26  GCS_WARM_STS                                  warm-up already running
> 22:06:54  GCS_RECIEVED_STS                              owner activates preset 1
> 22:06:55  Z2=1184A501  preset=0  warmUpInProgress       word applied, id NOT set
> 22:08:03  Z2=1184C840  preset=0  warmUpNotInProgress    warm-up ends -> 0x40 pause
> ```
>
> **The effect lands, the label does not.** `1184A501` is the preset's own word — note the
> 82.5% flow, which no Home Assistant write ever produces (those are always 100%). The valve
> is doing what the preset says; it just never records *which* preset.
>
> **It does not latch retroactively when warm-up finishes.** A second activation is required,
> and the corpus contains exactly that case:
>
> ```text
> 12:51:34  GCS_RECIEVED_STS                              first activation, during warm-up
> 12:51:34  Z2=1184A501  preset=0  warmUpInProgress       id NOT set
> 12:52:39  Z2=1184A540  preset=0  warmUpNotInProgress    warm-up ends, valve pauses
> 12:52:47  GCS_RECIEVED_STS                              owner activates AGAIN
> 12:52:48  Z2=1184A501  preset=1  warmUpNotInProgress    id latches this time
> ```
>
> Across the whole corpus, **all 12 samples carrying `warmUpInProgress` have
> `presetOrExperienceId: 0`** — the field has never once been non-zero during warm-up.
>
> Note also what warm-up *ending* does: it writes `0x40` with the mask cleared, so the water
> stops and the session is over. That is why the first case above never latched even after
> warm-up finished — there was no session left to label.
>
> Consequences:
>
> * Anything answering "is a preset driving this" is **wrong during warm-up**, in the
>   direction of under-reporting. `binary_sensor.anthem_valve_preset_active` reads OFF for a
>   preset that is demonstrably in effect.
> * Do not infer "no preset" from `0` while `warmUpStatus` is `warmUpInProgress`. The honest
>   reading of that combination is *unknown*.
> * The run-time cutoff is unaffected: it keys off duration, never the preset id. (It keyed
>   off the pause flag too until 2026-08-17 — see "the 60-minute session ceiling".)

### Stop — `action:"Off"` is VERIFIED (2026-08-13), and it pauses rather than stops

Fired for the first time on 2026-08-13 against a running preset 1. It is accepted, it stops
the water, and it clears `presetOrExperienceId` to `0`:

```text
21:30:56  preset=1  0584c800 / 1184a501   preset running, outlet 4 open
21:31:22  preset=0  0584c800 / 1184a540   action:"Off" -> zone 2 byte 3 = 0x40 PAUSE
```

**The distinguishing detail is `0x40`, not `0x00`.** Stopping the same outlet through
`solowritesystem` with mask `0x00`, minutes later on the same valve, gives a plain stop with
no pause flag:

```text
21:31:58  preset=0  057cc800 / 117cc801   direct write, outlet 4 open
21:32:13  preset=0  017cc800 / 117cc800   solowritesystem mask 0x00 -> byte 3 = 0x00
```

So the two stop paths are distinguishable on the wire:

| Path | Byte 3 of the affected zone | Preset id |
|---|---|---|
| `{preset, action:"Off"}` | `0x40` — **pause** | cleared to `0` |
| `solowritesystem` mask `0x00` | `0x00` — stop | unchanged |

**This identifies a preset-driven run-time cutoff.** Such a cutoff produces `0x40` and clears
the preset id — the `action:"Off"` signature, not the `solowritesystem` one. ⚠️ It is *not* a
complete test for "was this the valve's timer": the 60-minute session ceiling ends a directly
driven zone with `0x00` and no preset was ever involved. The valve ends the *experience*
rather than closing an outlet, which is why a preset-driven session loses both zones: a
preset is definitionally a two-zone object, carrying a 6-hex word for `Valve1` **and**
`Valve2` on every stored preset.

#### Confirmed on a two-zone preset: the match is exact

Repeated with a preset that opens outlets in **both** zones — `Test twozone`, whose words
`1186c8` / `0586c8` decode to zone 1 outlet 3 and zone 2 outlet 1:

```text
21:39:53  preset=2  0586c804 / 1186c801   both zones running
21:40:23  preset=0  0586c840 / 1186c840   action:"Off" -> BOTH zones 0x40 PAUSE
```

Set beside the run-time cutoff measured an hour earlier:

```text
20:52:46  preset=0  0584c840 / 1184c840   CUTOFF, preset-driven session
```

**The same double `0x40`, the same preset-id clear, the same surviving temperature byte.**
The only difference is the setpoint itself (`86` = 39.0 °C here, `84` there), which is just
the two presets' own temperatures.

That closes the question the preset-1 run left open. `action:"Off"` pauses **every zone the
preset is driving** — one zone when the preset opens one, both when it opens both — and it
is what the valve does internally when a run-time limit is reached. The behaviour is one
mechanism, not two:

| Session | What the cutoff ends | Zones paused |
|---|---|---|
| preset / experience | the preset | every zone that preset drives |
| `solowritesystem` direct | nothing — no preset exists | only the zone that fired |

So "a preset-driven cutoff stops both zones" is not a special case. Ending a preset stops
what the preset was running, and a preset is a two-zone object by construction.

#### Original note, kept for context

`action` is documented as an `"On"` / `"Off"` toggle, but **only `"On"` has ever been
fired.** The verified stop is `solowritesystem` with mask `0x00` (`stop_pair()`), which has
run many times. Prefer it: a stop is the wrong place to exercise an unproven code path.

> **Library discrepancy.** `kohler-anthem` posts `presetOrExperienceId` to this endpoint.
> The app's model has no such field — it uses `preset` + `action`. The library's body is
> accepted with a correlationId and then ignored, which is why presets "returned success but
> nothing happened", and why a `solowritesystem` hack was bolted on to compensate.
> Confirmed live: the library's body left `presetOrExperienceId` at `'0'` and moved no valve.

### Update — `writepreset`

```json
{ "deviceId": "…", "sku": "GCS", "tenantId": "<oid>",
  "gcsPresetControlModel": {
    "presetId": "<id>",
    "name": "My Shower", "time": "1800", "volume": "",
    "valve1": "0179c8", "valve2": "1179c8",
    "valve3": "", "valve4": "", "valve5": "", "valve6": "",
    "valve7": "000000", "valve8": "000000"
  } }
```

`createpreset` takes the same fields **flat** — no wrapper, no `presetId`.

Valve values are the **3-byte preset word** ([`valve_hex.md`](valve_hex.md)), not the 4-byte
command word. Unused valves are empty strings.

**Verified live 2026-08-12** on both presets, judged by read-back:

```text
preset 2 "Test favourite"   1190c8 / 0589c8  ->  0185c8 / 0585c8   APPLIED
preset 1 "Default shower"   018448 / 05849c  ->  0185c8 / 0585c8   APPLIED
```

Preserve `name`, `time`, and `volume` from the existing preset unless you mean to change
them — the write replaces the whole record, so an omitted field is a silent edit.

#### It rewrites the derived `outlets` array too

Only `hexString`s were sent, yet the server's per-outlet `outlets` array followed byte 0:

```text
preset 2 Valve1  byte0 11 -> 01   outlets 001 -> 000
preset 2 Valve2  byte0 05 -> 05   outlets 100 -> 100  (unchanged, as sent)
```

The backend **recomputes `outlets` from byte 0 of `hexString`** — independent confirmation,
from the write direction, that preset words carry the outlet mask at `0x04`/`0x08`/`0x10`.

#### Change only the temperature by masking byte 0

Because byte 0 mixes outlet bits with the temperature's top two bits, rebuilding it from
scratch silently drops the outlet assignment. Mask instead, and copy the flow byte:

```python
new_byte0 = (old_byte0 & 0x1C) | ((tenths >> 8) & 0x03)
word = f"{new_byte0:02X}{tenths & 0xFF:02X}{old_byte2:02X}"
```

#### Prefer whole Celsius — but it is a convention, not a constraint

App-created presets mostly hold whole Celsius: `39.0`, `40.0`, `41.0`. A Fahrenheit
conversion lands between them (102 °F → 38.9 °C), which the device accepts but is not what it
usually stores. 38.0 °C is `017cc8`, matching exactly what the valve reports when idle
(`017cc800`).

**It is not a hard rule, though.** One app-created preset stored **38.3 °C** — which is
100.94 °F, i.e. a whole *Fahrenheit* 101 °F. So the app can produce tenths, and the storage
is plain tenths-of-°C either way. Treat whole Celsius as the tidy default to write, not as
something the device enforces or the app guarantees.

### Three ways this returns success and changes nothing

The backend is lenient: it accepts the request and applies nothing when the shape is wrong.

1. Posting to `createpreset` when you meant to edit — that makes a *new* preset, never edits.
2. Omitting the `gcsPresetControlModel` wrapper, or `presetId` inside it — no target.
3. Sending 4-byte command words where 3-byte preset words belong.

All three were hit in practice. The wrapper key was eventually found by probing: seven other
candidate names returned a .NET `NullReferenceException`, `gcsPresetControlModel` returned a
correlationId.

### Preset 1 "Default shower" is special — but **not** protected

It is the device's mandatory default-shower configuration and is **hidden from the app's
preset list**. It is a **stored template**, never run as a preset: the app's Start button does
**not** activate it. The button reads preset 1's outlets and builds a `solowritesystem` from them plus the
temperature and flow on screen. Preset 1 *seeds* what that button actuates; it is not itself
activated. The Konnect 3.0.1 decompile shows it: `Pi/A.java:472` defaults the preset to `"1"`,
`Pi/A.java:787` builds the write from preset 1's outlets, and `p315jj/h.java:1913-1918` filters
id `1` out of every preset list. Simple Start on the app's valve card does the same on the wire
(`presetOrExperienceId` `0` throughout, 2026-10-19). Why it is built this way, and what this
integration does with it, is in
[what the integration does with preset 1](#what-the-integration-does-with-preset-1).

Being hidden and special made it reasonable to suspect preset 1 was protected. **It is not.** Both `writepreset`
and `controlpresetorexperience` work on it exactly like any other preset, verified live.

The precaution was still worth taking: preset 2 was written **first**, because
`writepreset` has three documented ways to return success and change nothing (below). Had
preset 1 alone failed, "protected" and "malformed request" would have been
indistinguishable.

### Preset ids are **fixed slots**, not list positions

There are always **ten** preset slots. A device reboot enumerates all of them, empty ones
included:

```text
2026-08-11T18:51:43  id=1   'Default shower'  v1=018448 v2=05849c
2026-08-11T18:51:45  id=2   ''                v1=000000 v2=000000
…
2026-08-11T18:51:49  id=10  ''                v1=000000 v2=000000
```

So **creating a preset fills the lowest free slot and renumbers nothing.** Captured live at
the moment of creation — a preset added from the app took **id 3**, with ids 1 and 2 keeping
both their ids and their contents:

```text
2026-08-12T06:49:51  id=3  'Flush out'  v1=1d86c8 v2=0d86c8
```

Confirmed independently by the REST read afterwards.

> **Why a new preset can *look* like id 2.** Two reasons, and both are real. The app **hides
> preset 1**, so an id-3 preset appears *second* in its list. And a **freed slot is reused**
> — if slot 2 had been emptied earlier, the next preset created genuinely does become id 2.
> App position is not `presetId`.

#### Deleting empties the slot — it does **not** renumber

**Confirmed live 2026-08-12** by creating, deleting, and re-creating while watching the push
messages:

```text
21:22:20  id=4  'Twotwentyone'      created  -> lowest free slot
21:22:59  id=5  'Twotwentythree'    created  -> next free slot
21:26:48  id=4  ''  V1=000000 V2=000000      DELETED -> slot emptied in place
21:27:21  id=4  'Twotwentyseven'    created  -> reused the freed slot 4
```

Two things settled:

- **A deletion is pushed as an empty-slot message** — same `presetId`, `name: ""`, and
  all-zero valve words. There is no separate delete event to watch for.
- **Ids of other presets do not move.** `Twotwentythree` stayed id 5 across the deletion of
  id 4.

This is the **opposite of HUB favourites**, where deleting genuinely does shift the others
([`../architecture.md`](../architecture.md#favourite-ids-are-reassigned-not-stable)). Do not
carry that intuition across: GCS presets are slots, HUB favourites are a list.

A cached id is therefore safe against *other* presets changing, but not against **its own**
slot being deleted and refilled — the id stays valid while pointing at a different scene.
Resolving by **name** is still the robust choice.

### When the preset list is pushed

`GCS_PRESET_STS` arrives over MQTT — **there is no polling to do**. Two triggers, both
observed:

| Trigger | What arrives |
|---|---|
| A preset is **created or edited** (app, or your own `writepreset`) | one message, **only the changed preset** |
| **Device reboot** (`DEVICE_REBOOT_STS`) | all ten slots, one message each, ~6 s |

The message carries the whole record, so nothing needs re-reading:

```json
{"code": "GCS_PRESET_STS", "presetId": "2", "name": "Test favourite",
 "time": "3600", "volume": "0", "Valve1": "017cc8", "Valve2": "057cc8", …}
```

Note `Valve1`…`Valve8` are **capitalised** here, where `writepreset` sends them lowercase.
Slots 3-8 carry stale junk (`0000c0`, `080020`, `18ec00`) on this system — read only as many
valves as the model has.

The practical consequence: a client that subscribes can track preset edits **live, with no
reload and no poll**. One that ignores these messages and caches an id will silently activate
the wrong scene after a delete.

### Flow: the valve obeys, the *touchscreen* is what computes limits

**Resolved 2026-08-13, decompile plus live test.** Byte 2 is
`round(setpoint₀₋₅₀ × 4)` = `round(percent₀₋₁₀₀ × 2)`, encoded against the per-outlet
`[minimumFlowRate, maximumFlowRate]` = `[16, 200]` here.

**A direct `solowritesystem` flow byte is honoured exactly.** Verified against hardware —
three values, one to three outlets open in a zone, every echo matching the command:

```text
write f=74  (37%)  outlets 100  -> echo 11844a04   held
write f=74  (37%)  outlets 101  -> echo 11844a05   held, 2 outlets
write f=74  (37%)  outlets 111  -> echo 11844a07   held, 3 outlets
write f=100 (50%)  outlets 111  -> echo 11846407   held
```

The other zone was never disturbed: zone 1 stayed at 200 throughout. **No clamping, no
recomputation, no linking.**

#### Then what produced the varying ceilings?

Captures show the same outlet set topping out at 200 in one session and 69 in another, and
the byte moving on its own when outlets change (`31 ↔ 58 ↔ 165`). **None of that is the
valve, and none of it is the app.**

There are three actors, not two:

| Actor | Flow control | Behaviour |
|---|---|---|
| **Konnect app** | **removed** | pins app-created favourites to 100 % |
| **Anthem Plus touchscreen** | present | linked zones, varying ceiling, recomputes on outlet change |
| **Valve firmware** | executes | honours whatever word it receives |

Every "messy" capture was driven from the **touchscreen**, which nobody has decompiled. It
computes the linked-zone scaling (`byte = 16 + p × (ceiling − 16)`, ratio held across both
zones) and whatever ceiling it is applying, then sends a finished word. The valve just obeys.

The app decompile correctly contains none of this — `zone1FlowRateMax` / `zone2FlowRateMax`
are assigned in exactly one place (`Li\o.java m4()`) from a static
`outletConfigurations[0].getMaximumFlowrate()` = 200, with nothing that sums flow across
outlets, consults a system budget, or scales by temperature. The app's slider *thumb* is
re-read from the echoed `flowSetpoint` on every `GCS_SOLO_STS` (observer `f4()` → `m4()`),
which is why it appears to top out at 34 % — it is mirroring a value the touchscreen chose.

#### ✅ RESOLVED 2026-08-14 — the ceiling is the zone's plumbing, as a fraction of ~13 gpm

**A zone's flow ceiling is proportional to its water-line calibration.** The byte is a
fraction of a system-wide maximum, not of each zone's own capacity — and that one fact
explains every "unpredictable ceiling" observation in this document.

> **Read the scale caveat below before quoting a gpm figure.** What the captures *determine*
> is the proportionality. The absolute value of byte 200 rests on one further assumption, and
> Kohler's published rating for this valve does not match the obvious reading.

Setup forces a **water-line calibration**, measuring each outlet's actual delivery. These are
the **Anthem Plus (HUB) figures** on the reference install:

| | outlet 1 | outlet 2 | outlet 3 | zone total |
|---|---|---|---|---|
| zone 1 | 2.11 gpm | 1.39 gpm | 1.06 gpm | **4.56 gpm** |
| zone 2 | 1.65 gpm | 1.78 gpm | **7.00 gpm** | **10.43 gpm** |

> **The GCS valve holds its own, separate calibration, and it has not been read.** Using HUB
> numbers here is deliberate and consistent: the ceiling is computed by the **touchscreen**,
> which *is* the Anthem Plus panel, and
> [`../architecture.md`](../architecture.md#outlet-types-mean-different-things-on-the-two-devices)
> already records that the HUB derives flow limits from `outlet type x flow calibration` and
> "sets the flow envelope", while the valve uses calibration alone with no type. So a
> HUB-computed ceiling explained by HUB calibration is the right pairing.
>
> It does mean the valve's own figures are an untested cross-check. If they differ materially
> from the HUB's, this derivation needs redoing against them.

Divide each zone's total by the observed ceiling and both give the same answer:

```text
zone 1    4.56 gpm / 0.355  =  12.85 gpm
zone 2   10.43 gpm / 0.790  =  13.20 gpm
```

Across all three ceiling pairs ever captured — six independent figures — the mean is
**12.99 gpm**, range 12.64–13.37, stdev 0.31. Least-squares fit: **M = 13.03 gpm**.

```text
gpm = (byte / 200) x 13.03

byte  16    8.0%    1.04 gpm    the floor — identical for both zones
byte  71   35.5%    4.63 gpm    zone 1 flat out
byte 158   79.0%   10.30 gpm    zone 2 flat out
byte 200  100.0%   13.03 gpm    unreachable by either zone alone
```

So zone 1's ceiling is 35% because `4.56 / 13.03 = 35%`, and zone 2's is 79% because
`10.43 / 13.03 = 80%`. **Zone 2 sits so much higher only because its outlet 3 calibrates at
7.00 gpm** — a tub filler — which is most of that zone's capacity on its own.

##### Independent cross-check

Against the `#43-49` sweep recorded above, which played no part in deriving the model:

| | |
|---|---|
| minimum flow (byte 16) | **1.04 gpm**, identical both zones — matches "both hit 16 together" |
| zone 1 span above minimum | 3.45 gpm |
| zone 2 span above minimum | 9.71 gpm |
| predicted span ratio | **2.81** |
| measured sweep ratio | **2.81** ✓ |

Note the raw capacity ratio is 10.43/4.56 = **2.29**, *not* 2.81. The 16-byte floor accounts
for the difference, and the model reproduces it.

##### What this explains

* **Why the ceilings differ per zone** — different plumbing, one shared denominator.
* **Why zone 1 can never reach 100%** — it physically cannot pass 13 gpm. The app slider
  "topping out at 34%" was mirroring a real hydraulic limit, not a UI defect.
* **What linked zones actually guards.** Both zones at byte 200 would be `13.03 x 2 = 26.06`
  gpm against the 22.0 gpm combined rating — **118%**. So the *top of the range* has to be
  scaled when both zones run.

  > **Correction, 2026-08-14.** An earlier revision of this section said linked zones exists
  > because "both zones flat out is 14.99 gpm against a 13.03 rating — 115%". That compared a
  > **combined** capacity against a **per-zone** limit, which is not a valid comparison. Both
  > zones at their calibrated capacities is 14.99 gpm against the **22.0 gpm combined**
  > rating — **68%**, comfortably inside. The ceilings alone do not force any scaling; only
  > the unreachable top of the byte range does.
* **Why `getMaximumFlowrate()` = 200 is not the ceiling.** 200 is the absolute byte cap; the
  effective ceiling is a hydraulic fact the app never sees, because the calculation lives in
  the touchscreen and the inputs are calibration figures.

##### What is still not exact

The best fit predicts 35.0% / 80.0%; the three observed pairs are 35.5/79.0, 34.5/82.5 and
36.0/78.0 — **±1.5 percentage points** around a fixed ratio. The residual is consistent with
the touchscreen recomputing and rounding per session.

**So the ceiling is not random. It is a fixed hydraulic ratio with recalculation noise on
top.** The earlier "same outlet set topped out at 200 in one session and 69 in another" is
the difference between *no ceiling applied yet* (200, the raw cap) and *the ceiling applied*
(69) — not two different ceilings.

##### The scale: byte 200 is the **per-zone** maximum, ~13 gpm

Kohler publishes two figures for the K-28212 and, tellingly, not the third:

| | rating |
|---|---|
| per outlet | 9.5 gpm |
| **per zone** | **not published** |
| zone 1 + zone 2 combined | 22.0 gpm |

**The flow byte is per zone** — each zone's word carries its own — so its scale has to be a
per-zone maximum. That is exactly the slot Kohler leaves empty, and 13.03 gpm fills it:

```text
per outlet    9.50 gpm    published
PER ZONE     13.03 gpm    unpublished  <- what byte 200 represents
combined     22.00 gpm    published
```

Sanity check in both directions:

* `13.03 x 2 = 26.06 gpm` exceeds the 22.0 combined rating, so **both zones cannot reach
  byte 200 together.** That is what the touchscreen's linked scaling guards against.
* Both zones at their *ceilings* is 14.99 gpm — **68% of the combined rating**, comfortably
  inside. Normal use never approaches the limit.

This also **eliminates the rival reading.** "Byte 200 = 22.0 gpm" would put both zones at
44.0 gpm — double the combined rating — which is incoherent for a per-zone field. Only a
per-zone figure works, and the data fixes it at ~13.

> **Still fitted, not transmitted.** No message carries 13.03; it is derived from this
> install's calibration and its observed ceilings. The clean fit into the unpublished
> per-zone slot is corroboration, not proof.
>
> Remaining caveats:
> 1. The calibration figures are **HUB-side**, one reading per outlet, one install. The GCS
>    valve's own calibration has never been read.
>    **⚠️ And the numbers used may be the wrong set.** The owner has confirmed (2026-08-14)
>    that when flow is driven from the **first-gen touchscreen**, it is the **valve** that
>    applies the ceiling, using **its own** calibration — the screen is only a peripheral
>    relaying touches. The fit above used **HUB** figures. It works, which implies the two
>    calibrations are close (both measure the same pipes), but **the derivation should be
>    redone against the valve's own calibration** once those numbers are read off the
>    first-gen screen. If they differ materially, the fit is coincidence.
> 3. The model assumes a zone's ceiling equals its full calibrated total. Natural, but not
>    independently confirmed.
> 4. A second install with different calibration would test it properly — and if 13.03 is a
>    product figure rather than plumbing, it should reappear there.

#### The touchscreen hijacks both zones the moment it is touched

This is the finding that makes flow impractical to expose, and it is worth stating precisely.

**Merely opening the touchscreen's flow control rewrites the valve**, before any adjustment
is made. Captured live while Home Assistant held zone 2 at a deliberate 100 % and zone 1
untouched at 200 — **times below are UTC; locally this is 2026-08-12 at 19:00**, inside the
owner's worst hour of flow thrashing (34 distinct flow values that hour, full 8–100 % sweeps):

```text
#7   01:59:49Z   Z2 f=200  out=111      our state, stable        (local 08-12 18:59:49)
#8   02:00:07Z   Z1 f=200 -> 69         <- flow control opened   (local 08-12 19:00:07)
#9   02:00:07Z   Z2 f=200 -> 165        0.2 s later
```

Note what appears the instant the panel is touched: **69 and 165** — byte-for-byte the
calibration-derived ceilings established above (34.5 % and 82.5 %). The panel is not choosing
arbitrary numbers; it is applying the hydraulic limit.

Nobody dragged anything. Opening the panel re-seeded **both** zones to values of its own
choosing, and everything after that scaled from the new pair.

Three properties make this impossible to model or defend against:

* **It rewrites zones you never touched.** Zone 1 had no outlet open and no involvement; it
  was rewritten anyway.
* **The re-seed values depend on prior state**, so they are not a fixed signature. Had HA set
  zone 2 to 50 % first, the panel would have re-seeded to different numbers.
* **The ceiling it applies is not exposed by any field**, though it is no longer a mystery —
  it is the zone's calibrated capacity over a ~13 gpm system maximum, derived above. The
  "200 in one session, 69 in another" pair is *ceiling not yet applied* versus *applied*.
  What remains unpredictable in practice is **when** the panel decides to apply or recompute
  it, which is enough to make a Home Assistant setpoint unreliable.

Afterwards it holds both zones in a fixed ratio above the floor of 16 — the sweep at
`#10-#26` keeps `span₂/span₁ ≈ 2.8` across every step — so a per-zone setpoint written by
anyone else simply cannot survive contact with it.

#### Consequences for a third-party client

* **Write what you want; the valve keeps it.** Per-zone, at any outlet count.
* **You are not subject to the touchscreen's linking** — until somebody touches the panel,
  at which point both zones are overwritten regardless of what you set.
* **Treat the echo as truth**, always.

> **Not proven:** that the valve *never* clamps. We did not reproduce the state in which a 69
> ceiling appeared, so the honest claim is "every write we made was honoured", not "no write
> can be reduced".
>
> ⚠️ **Partly answered 2026-09-15 — and the answer is that it does clamp temperature.** A
> 115 °F write came back as 113 °F, the outlet's `maximumOutletTemperature`. See §1c,
> "the valve enforces the scald limit in firmware". The sentence above stands for the *flow*
> and *runtime* writes it was written about; it must not be read as covering temperature.

#### Why the Home Assistant integration exposes no flow control

Given the above, flow entities were **removed** from the integration on 2026-08-13:
`number.*_flow_zone_1`, `number.*_flow_zone_2`, and `binary_sensor.*_at_flow`.

The reasoning is not that flow cannot be written — it demonstrably can, exactly and per zone.
It is that a setpoint the wall panel silently overwrites, to values that depend on hidden
state, is worse than no control at all: the user sets 37 %, someone opens the panel, and the
number changes on its own with no explanation. `atFlow` went with it, having never once been
observed set in any capture.

**The protocol layer is untouched** — `valve_hex.py` still encodes and decodes byte 2 in
full, `GcsState` still exposes flow and the per-outlet limits, and `async_apply_valve()`
still accepts `zone1_flow` / `zone2_flow`. Re-adding the entities is a UI change only, and
would become worthwhile if Kohler fixes the 2.88 flow calculation or if the touchscreen's
ceiling rule is ever recovered from its firmware.

Context: this system has flow control disabled system-wide (the **2.88** workaround) and the
Konnect app has removed flow control altogether — every app-created favourite stores flow
`50` (100 %), while the factory "Default shower" still holds real per-zone values (18 / 39).

#### …and why every Home Assistant write now forces 100 %

Removing the entities was only half the fix, and the other half was missed until 2026-08-13
(session 5). `async_apply_valve()` still resolved an unspecified flow as *the value already in
the valve* — so with no flow UI left to specify one, **every** command Home Assistant sent
carried whatever the touchscreen had last written.

Measured over **1,346 captured valve words**: 927 at 100 % (`0xC8`), and **419 — 31 % — below
it**, the lowest `0x10` = **8 %**. About a third of the time, opening an outlet from Home
Assistant produced a reduced flow, with nothing in the UI to explain or correct it.

So flow is now the **one field that does not carry forward**: omitting it writes
`DEFAULT_FLOW_PERCENT` (100 %), while every other field is still preserved. The reasoning is
the same as for removing the entities — with no way to express a flow, no caller can *mean*
one, and inheriting merely relays the panel's intent under Home Assistant's name.

Explicit `zone1_flow` / `zone2_flow` still work and are still honoured exactly. The side
effect to remember is that a temperature change from Home Assistant mid-shower now also
restores full flow.

### Preset flow is real, despite the UI

The create-preset **UI** hardcodes flow to 50 (max), so app-made presets show 100%. The data
model and controller support per-valve variable flow — proven by the factory "Default
shower", which stored flow 18 / 39. Via `createpreset` / `writepreset` any flow byte can be
set.

**The device does honour a stored flow on activation** — confirmed by the live run above,
where the valve came up at the preset's flow 50 (`0xC8`, 100%) rather than a default.

## 3. Warmup is a **setting/mode toggle**, NOT a "run now" command

*Re-confirmed 2026-08-20 against Konnect Android 3.0.1, with the enable path exercised live.*

`POST /platform/api/v1/commands/gcs/warmup`
Body `AnthemWriteWarmUpRequestModel` = `{deviceId, sku:"GCS", tenantId, warmUp:"<mode>"}`.

**Exactly four fields exist.** No duration, no delay, no outlet list, no temperature — the
request model has four `@SerializedName` fields and nothing else. Path is templated in the APK
as `/platform/api/{version}/commands/gcs/warmup`; the app substitutes `v1`.

`warmUp` mode values (from the decompile — `Si\y.java`, `p218gj\q.java`):

| `warmUp` value | Meaning | Current app offers it? | Status |
|---|---|---|---|
| `warmUpDisabled` | Off | **yes** | decompile |
| `warmUpAllOutletsWithNoStartDelay` | Enable — all outlets, start immediately | **yes** | ✅ **live 2026-08-20** |
| `warmUpSelectedOutletsWithNoStartDelay` | Enable — selected outlets only, start immediately | **yes** | ✅ **held by this valve right now** — live GET, 2026-08-20 |
| `warmUpAllOutlets` | Enable — all outlets. ✅ **Written and exercised live 2026-08-21, twice**: accepted by current firmware (200 + echo). **Warm-up target = min(setpoint, `0x17C` (380) = 38.0 °C)** — a fixed ceiling that binds only above 38.0 °C. Measured: at a `0x184` (388) setpoint (displayed 102 °F) warm-up ran at `0x17C` (380); at a `0x179` (377) = 100 °F setpoint it ran at `0x179` (377), refuting all three of §3i's candidate readings (fixed-38.0, floor-to-°C, −`0x8` tenths). Setpoint restored at pause end. Pause behaviour is **identical** to `…WithNoStartDelay` (2 min at `0x40`/`0x40`, then `00`/`00`); `delayStart` read `"Disabled"` on both panels throughout, before and after | no — legacy; **no user surface writes it** | ✅ **live 2026-08-21** |
| `warmUpSelectedOutlets` | Enable — selected outlets only, presumed to mirror the above | no — legacy | ⚠️ unverified |

> ✅ **RESOLVED 2026-08-21, owner tiebreak: the app writes all three current modes.** The
> second decompile pass ("Start-Delay Verdicts", §3i) claimed exhaustively that the app
> writes only two values and never Selected. The owner confirms every pre-08-20 mode change
> — including Selected — was made **through the Konnect app** (only 08-20's integration
> writes and 08-21's HA dropdown were not), and that the app and the GCS touchscreen offer
> **the same options on the same path**. Measured the same evening: the touchscreen, cycled
> through its three options, wrote exactly the three suffixed enums (`warmUpDisabled`,
> `warmUpAllOutletsWithNoStartDelay`, `warmUpSelectedOutletsWithNoStartDelay`) — never the
> legacy pair. So the second pass has a **missing write site** for Selected (most plausibly a
> dynamically assembled enum string, which its literal greps would miss), its "exhaustive"
> label is wrong for T2's writer census, and **no user surface writes the legacy pair** —
> those reach the valve only via the raw API.
>
> **Write three, decode five.** The two delayed-start variants stay decodable because a valve
> could be holding one, but nothing establishes what their delay is — the app has no control
> that sets one, and "delay" appears nowhere in its 3,278 string resources.
>

> ⚠️ **"All outlets" excludes the tub filler — measured 2026-08-22, owner-confirmed.** A
> warm-up under `warmUpAllOutletsWithNoStartDelay` opened zone 1 at `0x07` (all three
> outlets) but zone 2 at `0x03` — and zone 2 outlet 3 is this install's **tub filler**,
> assigned, not empty. So "all outlets" means "all outlets that make sense to warm through":
> a warm-up that runs the tub filler would fill the tub. One install, one fixture type
> excluded so far — whether the exclusion is by the tub-filler outlet *type* specifically or
> some broader rule is unestablished; a second excluded type would distinguish. Capture:
> `reports/report_20260822T191054Z.jsonl` (19:11:22Z, the first consumer Report Log episode).
> ✅ **Settled deliberately, 2026-08-20.** The owner set each mode from the current Konnect
> app to confirm the names, and `gcs-state` read back
> `warmUpSelectedOutletsWithNoStartDelay` — the value the decompile called unverified and
> never-sent. It is in the app, and it is writable.
>
> ✅ **And the write path is proven from this integration.** `GcsDevice.async_set_warmup()`
> posted `warmUpAllOutletsWithNoStartDelay` to a live valve on 2026-08-20; the cloud returned
> a `correlationId`, the field changed, and the valve pushed the matching `GCS_WARM_STS`. See
> `tests/probe_warmup_write.py`.
>
> ⚠️ **`warmUpEnabled` does not exist.** It appears in some older Python projects. It is not in
> the APK. Do not send it. `tests/test_warmup_select.py` fails if that string — or either of
> the removed `set_warmup` service constants — reappears in this integration's source.

State is separate, on two axes (`AnthemWarmupStateModel`):

- `warmUpState.warmUp` = the mode above (which mode / disabled)
- `warmUpState.state` = `warmUpInProgress` / `warmUpNotInProgress` (running now?)
- also: MQTT `MqttAnthemSoloStatus.warmUpStatus`; settings `AnthemSettingsModel.warmUpMode`

**Consequences:**

- **No separate "run warmup"** — the command *is* the enable/disable + mode toggle.
- **Independently settable** via `/commands/gcs/warmup`, but the app **blocks the toggle
  while the system is active** (`q.V(boolean)` → `V0(state)` guard reverts it), so set it
  when idle.
- **Runs automatically** once enabled, per the chosen mode; `state` tells you when it is in
  progress.
- When warmup is *disabled on the fixture*, Kohler's cloud still returns HTTP 200 for a
  warmup command but the device silently ignores it. The HA integration reads
  `warmUpState.warmUp` to surface this rather than appearing to no-op.

### 3a. ⚠️ Four ways this call fails while returning success

Established by decompile 2026-08-20. Every one of these gets a success code back, so **a 200
means accepted, never applied** — the only confirmation is the valve's own `GCS_WARM_STS` echo.

| # | The trap | What we do about it |
|---|---|---|
| 1 | **Omitting `warmUp` gives a 200 that does nothing.** The most common bug in existing implementations, because published curl examples show the three-field body — `kohler-anthem` has it. | `GcsDevice.async_set_warmup()` raises `ValueError` on an empty or blank mode, so a caller that cannot name one never reaches the API. |
| 2 | **`presetOrExperienceId: "0"` does not stop warmup.** Posting id `0` to `controlpresetorexperience` clears a running preset and leaves the mode enabled — a different field on a different endpoint. `kohler-anthem`'s `stop_warmup` does this. | `async_disable_warmup()` writes `warmUp: "warmUpDisabled"`. A test asserts nothing warmup-related ever posts to `controlpresetorexperience`. |
| 3 | **The mode is not "warming up right now".** `warmUpState.warmUp` is the mode; `warmUpState.state` is `warmUpInProgress` / `warmUpNotInProgress`. A control bound to the wrong axis reads off almost always, since a warm-up is over in seconds. | The `Warmup` dropdown *is* the mode, with `Off` as one of its choices. In-progress stays on the Status sensor, and both appear as attributes on the dropdown. |
| 4 | **The app refuses the toggle while water is running** — it checks whether any outlet on either valve is on and reverts its own toggle rather than calling the API. Whether the *device* enforces this is untested; the guard is client-side. | `KohlerAnthemPlusCoordinator.async_set_warmup()` raises if `is_running`, saying so rather than reverting silently. |

### 3b. Reading it back

`GET /devices/api/v1/device-management/gcs-state/gcsadvancestate/{deviceId}` — captured live
2026-08-20 from a valve with warmup on:

```json
{"state": {
  "warmUpState": {"warmUp": "warmUpAllOutletsWithNoStartDelay",
                  "state": "warmUpNotInProgress"},
  "currentSystemState": "normalOperation",
  "presetOrExperienceId": "0"}}
```

✅ **Read live 2026-08-20**, both `gcs-state/{deviceId}` and
`gcs-state/gcsadvancestate/{deviceId}` returning byte-identical `warmUpState`:

```json
{"warmUp": "warmUpSelectedOutletsWithNoStartDelay", "state": "warmUpNotInProgress"}
```

**The plain `gcs-state` read is enough** — it carries the same `warmUpState` as
`gcsadvancestate`, and it is the read this integration already makes at setup, on every MQTT
reconnect, and after every warmup write. No second endpoint is needed for this field.

Two fields not to use: **`setting.warmUpMode` returns `null`** — confirmed live 2026-08-20
and re-confirmed 2026-08-21 *after* a session of mode changes from the touchscreen, the app
path, and raw API writes: still `null`, so nothing populates it and it stays a dead field —
and `setting.uiConfig[].delayStart` is a control-panel setting, not a warmup field (§3i T3:
pure pass-through, no UI, value domain unknowable from the APK; it read `"Disabled"` on both
panels before and after every warmup experiment on 08-21).

### The settle window — measured 2026-08-20

**A write is not visible to the next read.** Timed against this valve:

```text
08:01:34.815  POST .../commands/gcs/warmup   accepted, correlationId returned
08:01:34      GET gcs-state  -> still warmUpSelectedOutletsWithNoStartDelay   ← the OLD mode
08:01:38.2    GCS_WARM_STS   -> warmUpAllOutletsWithNoStartDelay   (+3.42 s, MQTT)
08:01:3x      GET gcs-state  -> warmUpAllOutletsWithNoStartDelay   (by t+3 s)
```

So **an immediate read-back reports a false mismatch every time.** Anything confirming a write
has to allow a few seconds first — `WARMUP_READBACK_DELAYS` in `const.py` spans 6 s over three
attempts, and only the last disagreement is treated as a failure.

**Both channels are reliable and they agree.** Two mode changes on 2026-08-20 — one from the
Konnect app at 07:47:12, one from this integration's own POST at 08:01:34 — each produced a
`GCS_WARM_STS` push *and* an updated REST field. ⚠️ *An earlier draft of this section claimed
the app's change was never pushed over MQTT. That was wrong: it compared a fresh REST read
against a capture analysed before the change landed.*

Over MQTT the same mode arrives as `GCS_WARM_STS.warmup`, spelled **all lowercase**, where REST
spells it `warmUp`. `GcsState` matches both.

### 3c. In Home Assistant

**`select.anthem_valve_warmup`** — a CONFIG-category dropdown on the valve device. Its state
*is* the mode, shown under the app's own names:

| dropdown | writes |
|---|---|
| `Off` | `warmUpDisabled` |
| `All outlets` | `warmUpAllOutletsWithNoStartDelay` |
| `Selected outlets` | `warmUpSelectedOutletsWithNoStartDelay` |

Attributes carry `warmup_mode` (the raw string) and `warmup_in_progress` (the other axis).

**A valve holding a legacy delayed-start mode is shown, not hidden**: that mode is appended to
the options for as long as it is in force, because Home Assistant logs an error on every update
when the current option is missing from the list. It is refused as a write target and drops off
the list once the mode moves on.

⚠️ Which outlets count as "selected" is **not** exposed by any cloud API — it is per-zone
`warmupOutlets` on the controller's local API. So the dropdown picks the mode; the selection
itself is configured on the device.

**And that is the whole intended scope — closed 2026-08-22, owner's decision.** This
integration deliberately offers no warmup *configuration* for the hub side: hub owners set
the outlet selection themselves through the controller's local web UI, and the three modes
the dropdown writes (off / all outlets / selected outlets) are enough surface. The dropdown
does not exist to manage warmup — it exists because the hub keeps resetting the valve's mode
to `warmUpDisabled` over its wired link (§3h), and something in Home Assistant has to be able
to see that and put the mode back. Reading `warmupOutlets` would add nothing to that job, and
would need the local API and the hub PIN, both ruled out. Carried since session 12 §6 as
"'selected outlets' not readable from the cloud"; struck as by-design, not a gap.

*Superseded 2026-08-20: this was briefly `switch.anthem_valve_warmup`, and before that the
read-only `binary_sensor.anthem_valve_warmup_enabled`. Both are gone — a two-state control
cannot express three modes, and the binary sensor duplicated what the dropdown now shows.*

### 3f. `switch.anthem_valve_warmup_auto_restore` — putting the mode back

A **diagnostic switch, off by default**, that answers the hub's warmup-disable writes (once
§3e's open question, solved in §3h) by undoing
them. When the valve announces `warmUpDisabled` over MQTT and this integration did not cause
it, the mode is set back **60 s later** to the last enabled mode seen on the valve. Since
2026-08-22 a disable *discovered* by the reconnect reseed — the mode read back different over
REST after an MQTT outage — restores through the same machinery: same decision function, same
delay, and the restore re-checks the live mode before writing, so acting on a read of unknown
age never writes against current state. A hub sign-in during an outage was the hole this
closes.

| | |
|---|---|
| **Restores to** | the last enabled mode observed — never a default. Remembered from both the MQTT announcement and our own confirmed writes, and persisted in the entry options so it survives a restart. With no remembered mode it does nothing and logs why. |
| **Ignores our own `Off`** | choosing `Off` on the dropdown is a write we made; the echo that follows it is recognised for 30 s and not undone. Otherwise `Off` could never be selected. Scoped to the *mode written*: a write that enabled warmup does not excuse a disable arriving after it. |
| **Ignores restatements** | the valve re-announces its mode ~4 s after every boot, and it rebooted 25 times in a week here. Only a transition out of a *known enabled* mode counts, so the first mode seen after a restart is never treated as something being taken away. |
| **Stops fighting** | five consecutive restores that fail to stick and it gives up with a WARNING. A retry loop against something actively rewriting the field is traffic, not a fix. Seeing the mode enabled again resets the count. |
| **Never during a shower** | the write is refused while water is running, mirroring the app. The next disable schedules another attempt. |
| **Cancelled on unload** | the pending restore is dropped when the config entry unloads, reloads or is removed (`Valve.stop` → `_cancel_warmup_restore`). Fixed 2026-09-15: it used to be spawned with `hass.async_create_task`, which is bound to Home Assistant's lifetime rather than the entry's, so it outlived an unload and wrote the mode ~60 s later through a client session that unload does not close. A stored-setting write, never water — `async_set_warmup` cannot run any — but an unloaded entry should not still be talking to the valve. |

The decision — *is this a disable we should undo?* — is
[`anthem_plus/warmup.py`](../../custom_components/kohler_anthem_plus/anthem_plus/warmup.py)'s `should_restore_warmup()`, kept out of
the Home Assistant layer so `tests/test_warmup_auto_restore.py` can test the real function
rather than a copy of it.

⚠️ **It treats a symptom.** It does not identify what rewrites the field, and left to itself
it would make the fault *less* visible by papering over it. §3g is the answer to that.

### 3g. The warmup journal — the evidence that settled §3e

*(Built to hunt §3e's unexplained disables; on 2026-08-21 it caught four of them live and the
question closed — §3h. It stays on as the watchdog that proves each restore and would catch
the hub's behaviour changing.)*

`warmup_*.jsonl` in the development capture folder (see
[`../architecture.md`](../architecture.md), "The Report Log and the developer trails"),
beside the raw MQTT capture and the cutoff journal, on the same UTC clock so all three
interleave. **On by default** and independent of
the auto-restore switch: the event fires a few times a week, so a log that had to be switched
on first would miss it, and an *unrestored* disable is the cleaner observation of the two.
`README-warmup.txt` is written alongside and carries the analysis notes.

| record | when | what it carries |
|---|---|---|
| `baseline` | first line of every file | `mode` as read over REST at setup, plus `auto_restore` and `restores_to` — what the file started from |
| `mode` | the mode moved | `before`, `after`, `ours`, and `source`: `mqtt` if the valve announced it, `rest` if a reseed found it already changed — `rest` records also carry `restoring`, the restore decision (since 2026-08-22) |
| `announced` | the valve restated a mode it was already in | `mode`, `ours`. ⚠️ **A dropdown change lands here, not on `mode`** — the write reads itself back over REST at once, so our state has moved before the valve's ~3.4 s echo. `ours: true` is how you tell those from the valve volunteering |
| `disabled` | the mode went to `warmUpDisabled` | `ours`, `restoring`, `water_running`, and **`before_window`**: every MQTT message in the preceding 120 s |
| `context` | 45 s after a disable | **`after_window`** — what followed |
| `restore`, `restore_done`, `restore_skipped`, `restore_failed`, `restore_gave_up` | auto-restore acting | target, attempt number, and the reason for every decline |

⚠️ **`baseline` and `announced` were added 2026-08-21, and the journals before that date are
thinner than this table implies.** Until then only *transitions* were recorded: the `mode` row
above used to read "every warmup announcement", and that was never true. Two consequences for
anything already captured — **a file with no records means "no transitions", not "nothing
happened"**, and the valve's restatements are missing entirely, including the ~4 s post-boot
`GCS_WARM_STS`. **28 of the 43 announcements in the raw corpus are restatements**, so on the
pre-08-21 journals the raw capture is the only complete record of them.

⚠️ **A `mode` record with `source: rest` never carries a `before_window`** — the mode moved
while the MQTT stream was down, so the wire context of the change happened while there was no
wire. Three eras for anything already captured: before 2026-08-21 this case was not recorded at
all (the one way a disable could happen and leave no trace in the journal); from 08-21 to 08-22
it was recorded with `restored: false` and deliberately not restored; since 2026-08-22 it
carries `restoring` and a discovered disable restores through the same machinery as an
announced one (§3f).

**Why both windows.** The four known disables sit inside a burst of configuration re-sync
traffic, but the most distinctive marker — `SYSTEM_STS: SYSTEM_READY` — landed **7 to 9 s
after** the disable in the two clearest cases, along with `configChangeIndent` stepping on
`GCS_SOLO_STS`. A record written at the moment of the event cannot contain its own strongest
evidence, so the after-window is a separate record written a minute later.

Each windowed message keeps only `ts`, `sku`, `code`, and for `GCS_SOLO_STS` the four fields
that distinguish a configuration write from an ordinary status — `configChangeIndent`,
`configWriteAllowedFlag`, `currentSystemState`, `warmUpStatus`. The raw capture beside it holds
every payload in full; duplicating that here would bury the one thing this file is for.

#### What a *known-cause* warmup change looks like on the wire — 2026-08-21

The method below asks what an unexplained change has that a quiet hour does not. That comparison
needs the third case too: a change whose cause is known. Two clean samples, both the owner
setting the mode from the Home Assistant dropdown:

| | change 1 | change 2 |
|---|---|---|
| `GCS_WARM_STS` carrying the new mode | 07:52:44.970Z | 07:53:12.710Z |
| `READ_GCS_EXPERIENCE_STS` | 07:52:49.679Z (**+4.71 s**) | 07:53:17.468Z (**+4.76 s**) |

So a deliberate write produces **a small, consistent two-message burst**: the echo, then an
experience catalogue about 4.7 s behind it. Nothing else on either channel.

Worth having for three reasons. It is a re-sync burst with a known cause, so "sat inside a burst
of config traffic" is **not on its own evidence of an external writer**. It is *small* — two
messages — where the unexplained disables sit in something larger, so burst size may discriminate.
And `READ_GCS_EXPERIENCE_STS` following a warmup write at a fixed offset is a signature to
subtract before reading any window.

⚠️ Both were journalled as **`announced`, not `mode`** — the REST readback moves our state before
the echo lands (§3g). Both carry `ours: true`, which is the only thing separating them from the
valve volunteering; check that field before treating an `announced` as unexplained.

**The method:** collect several `disabled` records, then look for what their windows share and
a quiet hour does not. ⚠️ Absence of a message means "nothing was pushed", never "nothing
happened" — MQTT here is the Konnect app's UI channel, not device-to-device traffic.

#### Does auto-restore spoil the evidence?

**For one disable, no.** Both windows close before a restore could fire — the forward window is
45 s against a 60 s restore delay, and `test_warmup_journal.py` fails if that ordering is ever
reversed. It was not always so: both were 60 s when first written, which put the close of the
evidence window at the same instant as the write, leaving it to coroutine scheduling whether
our own traffic landed inside the evidence.

**For a repeat, yes, mildly.** A restore is a write — a POST plus the valve's echo ~3.4 s later
— so if the mode is disabled again within a couple of minutes, our traffic sits inside that
second event's `before_window`. It is identifiable (`restore` records are timestamped and the
`mode` record after one carries `ours: true`), but it is noise in the middle of the evidence,
and a restore may itself provoke whatever is doing this.

**Widening the windows is not the answer.** The marker being hunted lands within 10 s; a longer
window collects noise, not signal. The trade is simply: **off** for the cleanest series,
**on** for a shower that warms up reliably while the question stays open.

✅ **What disables this setting is SOLVED — 2026-08-21: the Anthem Plus hub's web UI.** Any
signed-in UI action writes the valve's warmup mode from the hub's own (stale) copy. The full
evidence — a controlled live reproduction plus the fingerprint that matches every historical
disable — is in §3h. The old framing ("the writer is unidentified; leading candidate the
controller over the RJ wired link") was close: it is the controller, but firing on UI events,
not spontaneously.

### 3d. ⚠️ Library bug — `start_warmup` sends no mode

*This is §3a traps 1 and 2 as they appear in real code — kept because it is the specific
implementation most likely to be copied from.*

`kohler-anthem`'s `start_warmup` sends `{tenantId, deviceId, sku}` with **no `warmUp`
field** → the device ignores it (200 but no-op). `stop_warmup` sends
`controlpresetorexperience` id `0`, which is unrelated.

Fix: `start_warmup` → `warmUp:"warmUpAllOutletsWithNoStartDelay"`; disable →
`warmUp:"warmUpDisabled"`.

### 3e. Still open

| question | what is known | how to settle it |
|---|---|---|
| What *is* the "start delay"? | ⚠️ **The name is not recoverable from the APK — established by the second decompile pass, 2026-08-21 (§3i).** Behaviourally (owner shower, same day): the 2-min `0x40`/`0x40` pause happens under **both** suffixes (killing both the hub "Water Stays ON/Pauses" mapping and the pause reading of the name), and the delayed variant warmed at `0x17C` (380) = exactly 38.0 °C instead of the `0x184` (388) setpoint. The dig closed the remote-/scheduled-start lead (T4: no such flow; the one "Auto Warmup" string is dead and speaks of a bath) and found **no code branching on the suffix at all** (T2) — so whatever "delay" means, it lives in valve firmware, the panel UI, or Kohler's documentation, not the app. | ✅ **The discriminating run happened 2026-08-21** (owner shower at a `0x179` (377) = 100 °F setpoint): warm-up ran at `0x179` (377), refuting all three candidates. The measured rule: **target = min(setpoint, `0x17C` (380) = 38.0 °C)** — the legacy variant is the same warm-up with a 38.0 °C ceiling. Whether that cap is what "start delay" ever *named* remains unknown — but its behaviour is now fully characterised. |
| Is `delayStart` the referent? | ⚠️ **Probably a dead end — second decompile pass, 2026-08-21 (§3i T3), now with provable scope.** Ten occurrences in 30,765 files: model declarations plus seven identical pass-through copy sites; never compared, never assigned a literal, no UI binding, and `delay` has zero hits in all ~3,240 string resources. **Its value domain is unknowable from the APK** — `"Disabled"` is just what this device reports. Firmware *could* still read it, but the app cannot set it meaningfully. | Deprioritized: flipping it via `writeuiconfig` means guessing blind values into a **whole-record replace** with no known domain — poor risk for a field the app provably ignores. |
| Which outlets are "selected"? | Not exposed by the cloud API. The per-outlet `warmup` flag exists only on the MQTT **read** model; the writable outlet-config model has no such field. The local hub has per-zone `warmupOutlets` arrays. | The local hub API — [`../hub/local_api.md`](../hub/local_api.md), not the cloud one. |
| ~~What keeps disabling it?~~ | ✅ **SOLVED 2026-08-21 — the hub's web UI. See §3h.** The experiment this row proposed was run by the owner: PIN sign-in alone disabled the mode within seconds, twice more for other UI actions, with the journal recording empty 120 s before-windows. | — |

### 3h. ✅ SOLVED 2026-08-21 — what disables warmup: the hub's web UI

**The writer behind the "unexplained" disables is the Anthem Plus controller, and the trigger
is ordinary, signed-in use of its web UI.** Established live on 2026-08-21 by the owner
driving the UI step by step while the journal (§3g) and the raw capture recorded — four
disables in one day, three of them inside a single web UI session with deliberately empty
120 s before-windows, so nothing else was in flight:

| local time (UTC−7) | UI action | mode disabled? |
|---|---|---|
| 07:39:40 | config edit, experiences removed (the hub first stopped the running shower — its stated UI behaviour, not part of the bug) | ✅ |
| 11:37:01 | **signing in with the PIN — nothing else** | ✅ |
| 11:43:58 | scanning the SD card for music | ✅ |
| 11:47:20 | changing a valve setting | ✅ |
| ~11:49:30 | logging out | ❌ — two *same-value* `warmUpAllOutletsWithNoStartDelay` announcements, no change |

The SD-card scan is the telling one: it has nothing to do with water, so the write is not
tied to valve-related actions. The hub runs one fixed routine on (seemingly) every UI action:

1. **write `warmUpDisabled` to the valve.** ⚠️ *Corrected later the same day:* an earlier
   version of this section said the value was "the hub's stale record of the valve settings".
   **It is not — no readable hub config holds it** (see the probe below). It behaves as a
   constant in the routine itself, hardcoded or defaulted — the §3d bug shape, in the hub's
   own firmware.
2. **+2.6–3.2 s:** publish its snapshots — `SHOWER_EXP_SNAPSHOT`, `STEAM_EXP_SNAPSHOT`,
   `ICE_SHOWER_EXP_SNAPSHOT`, `LUMIWAVE_EXP_SNAPSHOT`, `FAVORITES_SNAPSHOT`.
3. **+4.7–5.0 s:** read back the valve's experience slots (`READ_GCS_EXPERIENCE_STS`).

The write itself is invisible on our MQTT channel (wired RJ link or cloud-direct to the
valve); the first observable is the valve's `GCS_WARM_STS` echo, then the burst. The offsets
are constant to the tenth of a second across eight days — one program, not coincidence:

| disable (UTC) | snapshot burst after | experience read after |
|---|---|---|
| 08-13 21:13:39 | +2.7 s | +4.8 s |
| 08-20 20:36:28 (the 7 h disable) | +2.7 s | +4.8 s |
| 08-21 14:39:40 | +2.6 s | +4.7 s |
| 08-21 18:37:01 | +2.8 s | +5.0 s |
| 08-21 18:43:58 | +2.7 s | +4.9 s |
| 08-21 18:47:20 | +3.2 s | +4.9 s |

Every `warmUpDisabled` in the corpus either matches this signature or is a post-reboot
restatement from the 08-14/08-15 Moes-outlet storm (`DEVICE_REBOOT_STS` ~4 s before, the mode
not actually changing). The 08-19 06:34:31Z disable — 62 s after the mode had been enabled —
sits between two such bursts: "it always gets reverted" is this routine firing while a UI
session was open.

#### Probed with the PIN, same day: the value is in no readable hub config

Two local-API logins (19:20:30Z, 19:23:05Z — `request_user_login` alone triggers the routine,
so each probe was also the experiment) read **all 13 useful GET endpoints** while the push
landed. Results:

* `get_valve_settings.warmupmode` read **`"on"`** ("Water Stays ON") in the same seconds that
  both logins pushed `warmUpDisabled`. A field reading `on` cannot be the source of a
  `disabled` write. It has never tracked the valve either — on 08-18 it read `on` while the
  valve's mode had been disabled for four days.
* **No other endpoint carries any warmup field at all.** The literal string `warmUpDisabled`
  exists on *no* hub surface, local or cloud — hub MQTT carries only the live flags
  `showerwarmup`/`steamwarmup`, cloud `hub-state` only `showerWarmUp`. The enum lives solely
  on valve surfaces (`GCS_WARM_STS`, `gcs-state`, `gcsadvancestate`) — the *result* of the
  push, never its source.
* So `warmupmode` is the hub's **own** warmup setting (it and `warmupOutlets` predict the
  hub-run session warmup in case study 2 field by field), not a copy of the valve's mode —
  and the disable is not read from anywhere observable.

**Logout is client-side only.** The hub UI bundle's sign-out is
`logout(){localStorage.removeItem("currentUser")}` — no HTTP call exists (there is no logout
`req_command`). "Warmup survives logout" means *no trigger fires*, not that a correcting value
is pushed. The two same-value `warmUpAllOutletsWithNoStartDelay` announcements observed once
at 18:49Z on 08-21, ~1–2 min after a restore, did **not** recur after the probe cycles;
their trigger is unidentified and they changed nothing.

**Owner-supplied semantics for `warmupmode`** (2026-08-21): "Water Stays ON" / "Water
Pauses" / off describe what the hub does after *its* warm-up. ⚠️ An earlier version of this
paragraph proposed mapping these onto the valve enum's `…WithNoStartDelay` suffix — **that
mapping was tested the same day and is dead**: the valve's 2-min post-warm-up pause happens
under both suffixes (owner shower under `warmUpAllOutlets`, wire-verified), so the hub option
and the valve suffix are unrelated — one more instance of the two warmups being independent.
What the suffix *does* change is the warm-up target temperature — see §3's mode table and
§3e's start-delay row.

#### Why the hub can afford this bug: the two warmups are independent settings

The hub never *uses* the valve's warmup mode. It has its own, entirely separate warmup:

| | setting lives in | "active" flag on MQTT |
|---|---|---|
| **Hub warmup** | hub local config — `warmupmode: "on"`, per-zone `warmupOutlets` ([`../hub/local_api.md`](../hub/local_api.md)) | `SHOWER_VALVE_STS.showerwarmup = "1"` (a sibling `steamwarmup` exists and has never been seen set) |
| **Valve warmup** | the valve's own mode — `GCS_WARM_STS` / REST `warmUpState.warmUp` | `GCS_SOLO_STS.warmUpStatus = warmUpInProgress` |

A hub-started session warms up under the *hub's* setting, driving the valves itself — during
which the valve reports `warmUpStatus: warmUpNotInProgress` even with the valve mode enabled
(measured 2026-08-21 14:36Z). The valve's mode only governs valve-started water. Across the
corpus, 19 hub warm-up runs produced zero mode changes within ±10 minutes — starting hub
warmup does **not** write the valve's mode; only UI sessions do. So the field this routine
tramples is one no Kohler flow ever reads back: on the owner's own hardware the hub's warmup
stays permanently on while the valve's kept "mysteriously" turning off. Flag-level
independence was already measured in §1's "Warm-up: two independent systems"; this is the
settings-level counterpart, and the disable bug is where the two worlds touch.

**Also ruled out by the same data:** reboots (the mode survives them), Home Assistant (the
journal's `ours` flags), any MQTT-visible command (empty before-windows), and hub-warmup
starts (19 clean trials).

**Consequence:** with auto-restore (§3f) ON, every hub web UI session knocks the valve's
warmup off and the integration puts it back — six for six on 2026-08-21 (four owner-driven,
two probe logins), 63–69 s each, end to end. Without it, one PIN entry silently costs the setting until someone notices: that is
exactly what the 08-20 seven-hour disable was.

### 3i. The second decompile pass — "Start-Delay Verdicts", 2026-08-21

A second, targeted pass over the same Konnect 3.0.1 APK (30,765 `.java` files), briefed by
the "Start-Delay Dig" artifact after the legacy-mode shower test, returned via the
"Start-Delay Verdicts" artifact. ⚠️ **The pass ran in a different environment** (Windows,
`D:\kohler-work\`, its own notes file `GCS_NOTES.md`) — its claim that "`docs/gcs/api.md`
does not exist" is true only of that machine; the two note sets must now be reconciled by
hand.

**Verdicts, all five targets closed:**

1. **T1 — the warm-up temperature is not app-side.** No numeric warm-up field or temperature
   arithmetic anywhere near warm-up code (`380`/`0x17C`: 0 hits in the anthem tree;
   all 247 `warmUp` hits classified). The strongest finding is the number itself:
   `0x17C` (380) is **exactly 38.0 °C and is not producible by any Kohler client** — it is
   not a rung on the app's 64-entry Fahrenheit ladder (`h.z()`: 100 °F → `0x179` (377),
   101 °F → `0x17F` (383)), and the Celsius path emits only whole degrees. The valve chose a
   round Celsius target on its own. Three readings fit the single observed sample equally:
   **fixed 38.0 °C**, **setpoint floored to whole °C**, **setpoint − `0x8` (8) tenths** —
   predicting `0x17C` (380) / `0x172` (370) / `0x171` (369) at a 100 °F setpoint.
   ✅ **The discriminating run happened the same evening (owner shower, setpoint
   `0x179` (377) = 100 °F) and refuted all three: warm-up ran at `0x179` (377), the setpoint
   itself.** The rule that fits every sample is a fourth reading nobody had proposed —
   **warm-up target = min(setpoint, `0x17C` (380) = 38.0 °C)**, a fixed ceiling that binds
   only above 38.0 °C. (Under `…WithNoStartDelay` no ceiling applies: six corpus warm-ups at
   a `0x184` (388) setpoint all ran at `0x184` (388). So the *measured* meaning of the legacy
   variant is: same warm-up, capped at 38.0 °C.)
2. **T2 — no code branches on the enum suffix.** Both readers (`q.java:892–904`,
   `y.java:843`) collapse all four "on" enums into one Boolean. Single write funnel
   `q.java:965 setWarmUp()` → … → `PlatformApiCall.writeWarmUpAPI`; write guard
   `h.java:1028 V0()` is "any outlet open", not enum-related. ⚠️ Its companion claim —
   the app writes only **two** values, never Selected — was **refuted by the owner's
   tiebreak the same day**: every pre-08-20 mode change including Selected went through the
   Konnect app, so the pass has a missing write site (see the resolved blockquote in the
   mode table). Its *reader* findings (the 4-way OR collapse) are unaffected.
3. **T3 — `delayStart` is pure pass-through**, now with provable scope (§3e row updated).
4. **T4 — no remote/scheduled start exists in this build.** `text_auto_warmup` ("automatically
   warmup the bath at a set time interval") is declared and never referenced — a vestige, and
   of a bath. `delay`, `preheat`, `remote start`: 0 hits; `schedule` hits are other products.
   The origin of the word "delay" is **not recoverable from this APK**.
5. **T5 — the 2-min pause is firmware-only** (no 120/120000 constant in the anthem tree), and
   the write-side byte-3 builder `h.s1()` (`p315jj/h.java:450`) **confirms the bit map this
   project already carries** in `anthem_plus/valve_hex.py`: bits 0–2 outlets, bit 6 (`0x40`)
   zone run/pause — which is *why* the suffix never controlled the pause — and bit 7 (`0x80`)
   = `skipWarmUp` on write. All five call sites pass `"0"`; the app never sets it. Matches
   our decoder's read/write duality note (read = `errorFlag`); its write meaning remains
   **untested on hardware**, and testing it means starting water with warm-up bypassed —
   safety-relevant, owner-present only.

**Display-scale note adopted from the pass:** `0x184` (388) is what the app's ladder writes
for a *displayed* **102 °F** (the arithmetic 101.8 °F is not a value any UI shows). When
naming setpoints against app/panel behaviour, prefer the display value.

### 3j. ✅ FIXED 2026-09-15 — a seed read that carries no mode at all

**Distinct from §3e and §3h.** Those are about the mode being *changed*. This is about a
`gcs-state` read coming back with **no `warmUpState.warmUp` in it**, which is not a mode of
"unknown" — it is a read that did not answer.

`GcsState.apply_rest_state` merges rather than overwrites:

```python
self.warmup_mode = warm.get("warmUp") or self.warmup_mode
```

An absent field therefore leaves whatever was already there. On a reseed that is correct — a
half-answered read must not blank a mode already known. **At setup there is nothing there**,
so the mode stays `None`, `select.anthem_valve_warmup_mode` renders `unknown`, and
auto-restore has no target: `_async_restore_warmup` would skip with *"no enabled mode has
ever been seen"*, the same failure that cost seven hours on 2026-08-20 (§3g).

#### Waiting for MQTT does not close it

**The valve never volunteers its mode on connect.** Over all 74 raw captures the first
`GCS_WARM_STS` in a file lands between **137 s and 7 h** in (§3g). So nothing bounds how long
the control stays unknown, and until it resolves the integration cannot restore a disable it
would otherwise have caught.

#### Observed once, 2026-09-14

| local (UTC−7) | what |
|---|---|
| 19:58:53 | setup; REST seed produced `{"event":"baseline","mode":null,…}` — the control shows unknown |
| 19:58 → 20:19 | **20 minutes**, zero MQTT messages in the session's raw capture |
| 20:19:17 | `GCS_WARM_STS` carrying `warmUpAllOutletsWithNoStartDelay`, journalled `announced` with `ours: true` |

`ours: true` (a self-write inside `WARMUP_SELF_WRITE_GRACE_SECONDS` = 30 s) means it ended
because **the owner set the mode by hand**, not because the integration recovered. The
afternoon in question had ~51 integration setups — the owner was restarting Core repeatedly
while working on an unrelated integration — so a seed racing a connection that had not
settled is the likely shape. It is the only such baseline in the journal corpus.

#### The fix: ask again, do not fall back

When the mode is still `None` after the seed, `Valve.async_seed` calls
`_schedule_warmup_reread()`, which spawns `_async_reread_warmup_mode()` as a background task.
That task re-reads `gcs-state` at **`WARMUP_SEED_RETRY_DELAYS = (60.0, 300.0)`** — a
six-minute window — and stops at the first answer. Walked only when the mode is unknown, so a
normal start pays nothing at all.

Five choices worth stating, because each rules out a plausible alternative:

1. **Re-read rather than fall back to `last_warmup_mode`.** The persisted value is a memory
   of what this integration last saw. Presenting it as the live mode would invent one: a mode
   changed in the Konnect app while Home Assistant was down would be reported back as fact,
   and the next genuine disable would be judged against a `before` that was never true.
2. **Minutes, not seconds.** `WARMUP_READBACK_DELAYS` chases the echo of *our own* write and
   knows one is coming; this waits on a cloud that answered nothing. The one observation sat
   unknown for 20 minutes, so a walk that gave up in seconds would likely have missed it.
3. **A background task, not an inline wait** — forced by choice 2. Home Assistant applies no
   timeout to `async_setup_entry` (`SLOW_SETUP_WARNING` and `SLOW_SETUP_MAX_WAIT` wrap the
   integration's `async_setup` only, and config entries are set up outside that block), so an
   inline six-minute wait would not be warned about — it would simply hold the entry in
   `SETUP_IN_PROGRESS`, with **every entity of the integration absent**, and at 300 s
   bootstrap would name the domain in *"Setup timed out for stage 2 waiting on … - moving
   forward"*. `entry.async_create_background_task` binds the task to the config entry, and
   `Valve.stop` cancels it alongside the restore task.
4. **Only the warmup field is taken from the response.** A reseed runs with the stream up, so
   re-applying a whole payload fetched minutes earlier could overwrite valve words MQTT
   delivered while the re-read was waiting. For the same reason the walk re-checks before each
   read and exits without spending a request if the valve announced its mode meanwhile.
5. **A successful read pushes.** Inside the seed the platforms do not exist yet and every
   caller pushes its own snapshot afterwards, so writing the attribute was enough. As a task
   it lands after the entities are built with nothing else due to push — so it calls
   `_push()`, or the control would keep reading `unknown` with the right value behind it.

If every attempt still comes back empty the mode stays `None` and the integration logs
`WARMUP_MODE_STILL_UNKNOWN` at WARNING — it says so rather than inventing a value.

> **Compatibility.** `hacs.json` promises **2025.11** or later (2024.4 until 2026-10-30). The task API was checked at
> both ends, the low one older still: in **2024.2.0**
> `ConfigEntry.async_create_background_task(hass, target, name)` is already a
> `@callback def`, `HomeAssistant.async_create_background_task` already documented
> *"will not block startup"*, and `async_block_till_done` already awaited `_tasks` only — so
> the walk does not delay startup even below the oldest release we claim. **2026.9.2** is the same
> call plus an `eager_start` default we do not pass. ⚠️ Home Assistant's `dev` branch has made
> the method `async def`; when that reaches a release the call must be awaited and
> `_schedule_warmup_reread` must stop being a `@callback`, or it binds a coroutine instead of
> a task and the walk silently never runs.

Covered by `tests/test_warmup_seed_reread.py` (private; see the note on test locations in the
project README).

## 4. Where to look in the decompile

GCS is product package `anthem`, **not** `anthemhub`.

- **Endpoints:** `com\utils\network\retrofit\proxy\ApiConstant.java` (grep `gcs`, `ANTHEM_`).
- **Interface:** `com\kohler\hermoth\data\network\PlatformApiCall.java` (grep `Anthem…RequestModel`).
- **Command bodies:** `com\utils\network\retrofit\proxy\platform\model\anthem\` —
  `AnthemWriteSoloStatusRequestModel`, `AnthemWriteWarmUpRequestModel`,
  `AnthemWritePresetStartRequestModel`, `AnthemPresetStartStopRequestModel`,
  `AnthemWritePresetControlRequestModel`, `AnthemValveResetRequestModel`,
  `AnthemWriteCreatePresetRequestModel`, `AnthemWriteOutletConfigurationRequestModel`,
  `AnthemWriteUIConfigurationRequestModel`.
- **Valve model:** `com\kohler\hermoth\products\anthem\data\model\AnthemValveControlModel`
  (`gcsValveControlModel`).
- **State / warmup:** `com\kohler\hermoth\products\anthem\data\model\` —
  `AnthemWarmupStateModel`, `State`, `AnthemValveStateModel`, `AnthemSettingsModel`,
  `mqtt\MqttAnthemSoloStatus`.
- **Warmup / valve logic** (obfuscated GCS ViewModels): `p218gj\q.java`, `Si\y.java`,
  `Si\u.java`, `Di\r.java`, `Ei\r.java`, `Fi\z.java`
  (grep `warmUp` / `AnthemWriteSoloStatusRequestModel`).
