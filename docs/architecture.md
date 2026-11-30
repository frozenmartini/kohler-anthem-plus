# Anthem Plus — system architecture

What the physical boxes are, which one the app is actually talking to, and which paths can
carry a control command. Read this before the endpoint references — most confusion about
this system comes from assuming there is one device and one API.

## The two products

Kohler sells two things under the Anthem name, and they are **not** a base model and an
upgrade of the same device. They have different hardware, different cloud endpoints, and
different control models.

### Anthem (SKU `GCS`) — the digital valve

A digital valve body with **built-in Wi-Fi** (and likely Bluetooth). It is a complete,
self-contained product: the valve *is* the network device. The Konnect app talks to this
valve directly through the cloud.

Because the valve holds no notion of "my default scene", **every start must specify the
entire valve state** — temperature, flow, and which outlets to open — packed into a 4-byte
command word per valve. There is no bare on/off command.

### Anthem Plus (SKU `HUB`) — valve plus system controller

A **Linux-based system controller** that drives the valves *and* integrates music, lighting,
and steam. That integration is the "Plus". The controller is the network device; the valves
hang off it.

The Konnect app sends commands to **the controller**, not to a valve. The controller stores
its own configuration, so it *does* have a default — a bare
`valvecontrol {valveOnOff:"ON"}` runs it.

> **Naming, because the SKU strings mislead.** The Anthem Plus controller's device ID on
> this account is `gcs-sious0103D` — it begins with `gcs` despite being a HUB. Device IDs
> are **not** a reliable way to tell the products apart. Use the `sku` field.

## Valve models and outlet topology

Four Anthem digital valve models, differing in outlet count **and in how those outlets are
split across the two valves** inside the command word:

| Model | Outlets | valve1 | valve2 | `secondaryValve1` |
|---|---|---|---|---|
| K-28209 | 2 | 2 | — | `00000000` (ignore) |
| K-28210 | 3 | 3 | — | `00000000` (ignore) |
| K-28211 | 4 | 2 | 2 | used |
| K-28212 | 6 | 3 | 3 | used |

**The split is not always 3+3.** On a 4-outlet K-28211 the outlets divide 2+2, so:

```text
K-28211:  Outlet 1,2 → valve1 bits 0,1      Outlet 3,4 → valve2 bits 0,1
K-28212:  Outlet 1,2,3 → valve1 bits 0,1,2  Outlet 4,5,6 → valve2 bits 0,1,2
```

Outlet 3 is therefore valve2's *first* outlet on a K-28211 but valve1's *third* on a
K-28212. Code that hardcodes "valve1 carries outlets 1-3" commands the wrong outlet on a
4-outlet system. Each valve always exposes three outlet bits; a model simply uses fewer.

On the HUB side the same model governs how many outlets appear in a favourite's
`water.zone1`.

> **Unverified:** that a 2-outlet valve uses mask bits 0 and 1, the same low bits a
> 3-outlet valve uses for its first two outlets. Only 3-outlet valves have been tested.

### Zone 1 / outlet 1 is meant to be the main shower

Kohler's documentation expects the main shower on **zone 1, outlet 1**, and the hardware
reflects that: system-level status such as `atTemp` is carried on the **primary valve word
only**, whatever the plumbing actually feeds.

Installs do deviate — the test system has its main shower on **zone 2, outlet 1** because of
a plumbing restriction, and it works normally. But it means the zone doing the work and the
zone reporting system status can be different ones. Anything reading a system-level flag
should take it from the primary valve rather than "whichever zone is running".

### "Valve" means different things on the two APIs

This is the single most confusing naming in the whole system, and it is a deliberate — but
incomplete — attempt to fix a first-generation mistake.

A physical Anthem valve is **one unit containing two zones**, each with up to three outlets.
The original GCS API named those two zones `valve1` and `valve2`, which was wrong: they are
not two valves, they are two halves of one body. The Anthem Plus API corrected the
vocabulary, and the two now disagree:

| | What `valve1`, `valve2`… count |
|---|---|
| **GCS** (`primaryValve1`, `secondaryValve1`…, `valveSettings[]`) | **Zones** — 8 slots, of which the first two carry the valve on a one-valve system |
| **HUB** (`parts.valve1`, `parts.valve2`) | **Physical valve units** |

So they line up like this:

```text
HUB valve1  =  GCS valve1 + valve2   =  primaryValve1   + secondaryValve1
```

The controller has only two zones, zone 1 and zone 2, each with up to six outlet slots. With
one valve, the valve is split half and half between the two zones. With two valves each valve
is a whole zone: the first valve is zone 1 and the second is zone 2. What `secondaryValve2` to
`secondaryValve7` hold on a two-valve system is not known, because no capture of one exists.
The integration ignores them.

#### Consequence: `parts.valve2: NotConnected` is correct, not a bug

On a single-unit install the controller reports:

```text
parts.valve1              Connected
parts.valve2              NotConnected     ← no SECOND physical valve unit
zonetwo.configuredoutlets 3                ← but zone 2 of the first unit has 3 outlets
```

Both are true. `parts.valve2` is saying "there is no second valve body", not "zone 2 is
absent". **Never gate zone-2 entities on `parts.valve2`** — on a normal 6-outlet install
that would hide half the outlets.

For topology, use **`zoneone.configuredoutlets + zonetwo.configuredoutlets`**, which
describes the zones of the first unit and is what a 6-outlet system actually has.
`parts` is read for one thing only: whether there is one valve body or two (`valve1`,
`valve2`), which decides how the zone counts name each valve's model (see "The HUB reports outlets per zone" below).

> This integration follows the **GCS** field names internally, because they are what the
> wire format uses (`primaryValve1` / `secondaryValve1`), but presents **zones** to the user.
> The internal `outlets_valve1` / `outlets_valve2` are therefore zone counts, despite the
> name.

### Outlet types mean different things on the two devices

Both devices store an **outlet type** per outlet (codes like 62, 52, 1, 11, 39, 21 —
handshower, rainshower, tub filler, and so on). What the type *does* differs:

| Device | How flow limits are derived | Does outlet type matter? |
|---|---|---|
| **Anthem** (GCS valve) | From the **flow calibration figure alone** | **No** — the type is a label |
| **Anthem Plus** (HUB) | From **outlet type × flow calibration** | **Yes** — it sets the flow envelope |

On the controller, higher-demand types permit more flow: *multiple showerheads*, *multiple
body sprays*, and *tub filler* all allow a higher maximum than a single showerhead or
handshower. The valve applies no such logic — it honours whatever flow byte it is given,
within its calibrated range.

### HUB flow control on 3.13 — the ×4 error is fixed after a recalibration

**Measured 2026-09-23, hub firmware 3.13, flow control enabled, first-gen touchscreen
disconnected, every step driven from the Anthem Plus touchscreen.** The 2.88 section below is
kept as the record it replaces. Update details: [`hub/firmware.md`](hub/firmware.md).

**Recalibrate after updating.** The update rescaled the stored flow calibration to exactly ¼
(zone 2 ports 1.65 / 1.78 / 6.80 gpm → 0.41 / 0.45 / 1.70). With that calibration every request
collapsed to the floor, `0x14` (20), exactly as on 2.88. A fresh calibration restored realistic
figures — zone 1 1.92 / 1.25 / 0.99, zone 2 1.65 / 1.72 / 7.20 gpm — and the results below are
from after it.

| Zone / outlets | Anthem Plus asks | valve byte, 3.13 | 2.88 |
|---|---|---|---|
| zone 2, outlet 1 | 100 % | `0x19` (25) | `0x14` (20) |
| zone 2, outlets 1+2 | 100 % | `0x33` (51) | `0x21` (33) |
| zone 2, outlets 1+2+3 | 100 % | `0xA0` (160) | `0x28`/`0x29` (40/41) |
| zone 2, outlets 1+2+3 | 50 / 40 / 20 % | `0x50` / `0x40` / `0x20` (80 / 64 / 32) | 60 % → `0x18` (24) |
| zone 1, outlets 1+2+3 | 100 % / 60 % | `0x3F` (63) / `0x25` (37) | `0x14` (20), never moved |
| idle, flow control on | — | `0x14` (20) | `0x14` (20) |

1. **Exactly 4× 2.88, and linear.** 1.60 byte per percent on zone 2 with three outlets, against
   0.40 on 2.88. The owner confirms it from the shower.
2. **At 100 %, the byte is the sum of the open outlets' calibrated flow**, at ≈15.1 byte per gpm:
   1.65 gpm → 25, 3.37 → 51, 10.57 → 160, and zone 1's 4.16 → 63. So 200 ≈ **13.2 gpm** — an
   independent confirmation of the 13.03 gpm per-zone scale fitted on 2026-08-14.
   "100 %" means 100 % of the calibrated flow of whichever outlets are open, **not** a fully open
   valve.
3. **That is why flow control's maximum is weaker than flow control off.** Off, the valve sits at
   `0xC8` (200) whatever is open. On, a single zone-2 outlet tops out at `0x19` (25), 12.5 % of the
   valve — its calibrated figure, which is lower than what the plumbing delivers fully open.
4. **Outlets add; they do not share.** Opening the tub filler (zone 2 port 3, 7.20 gpm) took zone 2
   from 51 to 160, adding its flow rather than dividing the existing budget; the owner felt no
   loss at the other two outlets beyond a brief dip as the high flow started. On 2.88 the same
   step went 33 → 40, which starves them.
5. **Zones are independent.** Zone 2 at 50 % was `0x50` (80) both alone and with zone 1 running.
6. **The floor is `0x14` (20)**, the outlets' configured minimum. Anything below it clamps; on a
   single zone-2 outlet, every setting from 80 % down gives the same flow.
7. **`atFlow` and the measured-flow byte stay zero** with flow control on — now tested, still
   never populated.
8. **Warm-up takes the byte of whatever started it, not a fixed `0xC8` (200).** Three warm-ups ran
   with flow control on. The panel's warm-up (09-23 16:21Z) and one started by a Home Assistant
   write of `0xC8` (09-25 01:55Z) ran at `0xC8` (200). One on 09-24 at 23:30Z ran every outlet at
   the floor, `0x14` (20), for 42 s. Its sender was not recorded. It fits the valve's own warm-up
   command, which carries no flow value, so the valve warms at its resting byte.
9. **Every outlet has its own ceiling, and a set of open outlets adds them up.** Confirmed in the
   09-23 and 09-25 captures, across almost every combination:
   - zone 1: outlet 1 15, outlet 2 19, outlet 3 29;
   - zone 2: outlet 1 25, outlet 2 26, outlet 3 109.

   The two under the floor run at `0x14` (20) when alone, and show only in the pairs: zone 1
   1+2 `0x22` (34), 1+3 `0x2C` (44), 2+3 `0x30` (48). **Zone 1's calibration list runs in the
   reverse order of the valve's outlets:** valve outlet 1 is the 0.99 gpm port, and outlet 3 alone
   read `0x1D` (29), its 1.92 gpm.
10. **An outlet press on the panel keeps the knob's percentage** and applies it to the new set's
    ceiling. At the default knob of 100 %, every press lands on the new set's full ceiling.
11. **The touchscreen never shows a flow percentage** (owner). Its "Max" is 100 % of the current
    ceiling, and its "Min" is the lowest setting.
12. **Two flow-control switches, and only the HUB's was on.** The HUB's is `flowcontrol` in the
    local `get_valve_settings` (PIN only). The valve's own is `setting.flowControl` in the cloud
    `gcs-state/gcsadvancestate/{id}`. That read `"Disabled"` in every saved copy, including after
    the HUB's switch was turned on. So everything above is HUB flow control. **Valve flow control
    has not been tested on 3.13.**

*Inference, not measured:* 2.88's bug fits a unit error — the calibrated flow sent on the
`flowSetpoint` scale (byte ÷ 4) where the byte scale was expected. ×4 is exactly the gap, and the
update rescaling the stored calibration by ¼ fits a change of unit. Proving it needs the
HUB→valve command, which the cloud stream does not carry.

**For this integration:** flow percentages are read against `0xC8` (200). With flow control on,
the Anthem Plus's "100 %" on one zone-2 outlet reads as about 12 % in Home Assistant. Flow set
from Home Assistant goes straight to the valve and bypasses the controller's scaling.

### HUB flow control is throttled — effect MEASURED, mechanism UNKNOWN

> **Firmware 2.88.** On 3.13 the ×4 error is fixed after a recalibration — see the section above.

> **⚠️ Corrected later the same day (2026-08-14).** This section first appeared as
> *"double calibration — MEASURED"*, asserting that both devices scale in series and that the
> second stage was the valve applying its own calibration. **A later test disproved the
> mechanism**: the throttling persists on a valve that has **never been calibrated**. The
> *effect* below is solid and reproduced; the *explanation* is withdrawn. See "What the
> uncalibrated-valve test showed" at the end of this section.

**The HUB's flow command is scaled down by a large, repeatable factor before it reaches the
water.** Measured directly, linear in the HUB's slider position.

The owner ran the test that had never been possible before — **HUB flow control enabled**, on
a calibrated valve, with the **first-gen touchscreen disconnected**. Capture:
`logs/2026-08-14_hub_flow_double_scaling/mqtt_raw_20260814T185418Z_*.jsonl`.

Dialling the HUB's flow slider with all three zone-2 outlets open:

| HUB asks | valve byte | valve % | ratio | gpm @ 13.03 |
|---|---|---|---|---|
| 60% | 24 | 12.0% | **0.200** | 1.56 |
| 80% | 32 | 16.0% | **0.200** | 2.08 |
| 100% | 41 | 20.5% | **0.205** | 2.67 |

**Perfectly linear, factor 0.20.** The HUB's slider is not broken — its *full scale arrives at
the valve as one fifth*. Zone 1 is worse still:

```text
11:59:47  HUB  zone=1 status=ON  FLOWRATE=100  outlets=[1,1,1,0,0,0]
          GCS  Z1 05841407  flow byte 20 = 10.0%   out[1,2,3]
```

All three zone-1 outlets open, HUB commanding **100%**, valve delivering **10%** — a **10x**
reduction. The owner independently reported "about 2.5 gpm per zone" from inside the shower;
zone 2 at byte 41 is **2.67 gpm**, and all three of that zone's outlets share it.

This is almost certainly the **"firmware 2.88 flow bug"** — the symptom that made disabling
flow control the recommended workaround. What produces it is still open.

#### What the uncalibrated-valve test showed — and what it ruled out

A second factory reset the same day, with the **GCS setup skipped entirely so the valve was
never calibrated**, the HUB calibrated with flow control on, and **no first-gen touchscreen
connected**. Capture: `logs/2026-08-14_uncalibrated_valve_test/`.

**The throttling persisted.** HUB reporting `FLOWRATE=100` throughout:

```text
zone 2, 1 outlet open   ->  byte 20 = 10.0%
zone 2, 2 outlets open  ->  byte 33 = 16.5%
zone 2, 3 outlets open  ->  byte 40 = 20.0%
zone 1, any outlet count ->  byte 20 = 10.0%   (never moved)
```

That kills two explanations at once:

* **Not the first-gen touchscreen.** Disconnected for this test, and for the sweep above.
* **Not the valve applying its own calibration.** *The valve has no calibration here.* The
  "two stages in series" reading — recorded earlier the same day, and retracted at the top of
  this section — cannot be right.

What remains, neither confirmed:

1. **The HUB alone emits the low byte.** Its own scaling is simply wrong, and the valve is
   faithfully executing what it is told.
2. **The valve has an internal default envelope** that applies even uncalibrated, and still
   scales what it receives.

Distinguishing them needs a HUB-driven flow command observed *before* the valve echoes it,
which the cloud MQTT stream cannot provide — it reports valve state, not the HUB's outbound
command.

#### New in that test: the byte tracks the outlet count

Zone 2 moved 20 → 33 → 40 as one, two, then three outlets opened, with the HUB's slider
untouched at 100% the whole time. That is a **shared per-zone budget being divided among open
outlets**, and it matches what the owner reported from inside the shower — roughly 2.5 gpm per
zone, split three ways. Zone 1 never moved off byte 20 in the same session, which is
unexplained.

#### Loose ends

* **Zone 1 scales by 0.10, zone 2 by 0.20.** The per-zone difference is unexplained; it is
  presumably the ratio of the two devices' calibrations for that zone, but the valve's own
  calibration **cannot be read** — the owner has tried the app, the touchscreen, and the cloud
  API. Only the HUB exposes its figures.
* **The two calibrations genuinely differ**, and the HUB's are not even stable: repeated
  calibrations on the HUB produce slightly different numbers each time.
* **The idle resting byte changed to 20 (10%)** on both zones once HUB flow control was
  enabled — previously 200, or the stored preset ceilings. Unexplained.
* The HUB reports `zone=1` on every `SHOWER_VALVE_STS` while zone 2's byte is what moves,
  consistent with HUB `valve1` = GCS `valve1 + valve2` (see above), but worth care when
  correlating.

<details>
<summary>The original hypothesis, before it was measured</summary>

**Owner hypothesis, 2026-08-14. Untestable from the captures at the time.**

Confirmed by the owner: when flow is driven from the **first-gen touchscreen**, the **valve**
applies the ceiling, using **its own** calibration. The screen is a peripheral relaying
touches (see above), so the scaling is valve-side.

**Both devices hold their own calibration.** So on an install with both interfaces wired in,
a HUB-driven flow command may be scaled *twice*:

```text
user asks for 100% on the Anthem Plus panel
  -> HUB scales to ITS calibrated ceiling      100%  ->  byte 158  (79.0%, zone 2)
  -> valve scales AGAIN to ITS own ceiling     158   ->  byte 125  (62.4%)
```

Compounding, per zone:

| | ceiling | HUB sends | valve re-scales to | net vs "100%" |
|---|---|---|---|---|
| zone 1 | 35.5% | byte 71 | **byte 25** | **12.6%** |
| zone 2 | 79.0% | byte 158 | **byte 125** | 62.4% |

**Zone 1 would deliver 12.6% of what was asked for** — which is exactly the "flow is so weak"
symptom that led to flow control being disabled system-wide as the recommended 2.88
workaround.

> **And the valve is arguably not supposed to be scaling at all here.** On a HUB-only install
> — what Kohler ships — the controller owns the flow envelope and there is one pass. The
> valve applies its own only because a **first-gen screen is also plugged in**, which is the
> configuration Kohler does not document. If that is right, the "2.88 flow bug" is not a
> firmware defect at all; it is two calibration stages in series, and it would only appear on
> installs wired like this one.

**Status at the time: unproven.** HUB flow control had been disabled throughout — all **366**
`SHOWER_VALVE_STS` samples with `status: ON` reported `flowrate: 100` and nothing else — so
the HUB had never been observed writing a non-maximum flow.

**The proposed test — "enable HUB flow control, ask for a mid-range flow, read the byte" —
was run, and confirmed the mechanism.** The predicted per-zone squaring (byte 25 / 125) was
not what appeared; the measured factors are 0.10 and 0.20, which is the same *shape* of
error from a different pair of constants. See the measured section above.

</details>

### The calibration figures are what set the flow ceiling

**A zone's flow ceiling is proportional to its water-line calibration**, against a maximum
that is **system-wide, shared by both zones**. Using the **Anthem Plus (HUB)** calibration
figures — the right ones here, since the HUB is what "sets the flow envelope" per the table
above, and the touchscreen that computes the ceiling *is* the HUB panel:

| | zone total, from the setup wizard's water-line calibration | ceiling |
|---|---|---|
| zone 1 | 2.11 + 1.39 + 1.06 = **4.56 gpm** | 4.56 / 13.03 = **35%** |
| zone 2 | 1.65 + 1.78 + 7.00 = **10.43 gpm** | 10.43 / 13.03 = **80%** |

**Byte 200 is the PER-ZONE maximum.** Kohler publishes 9.5 gpm per outlet and 22.0 gpm for
zone 1 + zone 2 combined, but **no per-zone figure** — and since the flow byte is per zone,
its scale has to be exactly that missing number. 13.03 gpm fills the gap:

| | rating |
|---|---|
| per outlet | 9.5 gpm — published |
| **per zone** | **~13.03 gpm — unpublished, what byte 200 represents** |
| combined | 22.0 gpm — published |

`13.03 x 2 = 26.06` exceeds the 22.0 combined rating, so both zones cannot reach byte 200
together — that is what the touchscreen's linked scaling guards. Both zones at their
*ceilings* is 14.99 gpm, only **68%** of the combined rating, so normal use never approaches
it.

> **Still fitted, never transmitted.** 13.03 is derived from this install's calibration and
> observed ceilings; the clean fit into the unpublished per-zone slot is corroboration, not
> proof. The calibration figures are **HUB-side** — correct, since the HUB computes the
> ceiling — but the GCS valve holds its own, never read. See
> [`gcs/api.md`](gcs/api.md#the-scale-byte-200-is-the-per-zone-maximum-13-gpm).

Two consequences that shape everything about flow on this system:

* **Neither zone can reach 100% alone.** Zone 1 physically tops out around 35%. A UI that
  presents 0–100% per zone is therefore describing a range that does not exist.
* **The top of the byte range is unreachable for both zones at once.** `13.03 x 2 = 26.06`
  gpm against a 22.0 combined rating, so the touchscreen's linked scaling has something real
  to protect. Their *calibrated* totals, 14.99 gpm, sit at 68% of the rating and need no
  scaling at all.

The valve is calibrated at setup: the wizard asks which outlets are default, then requires a
water-line calibration measuring each outlet's real delivery. Those numbers are what the
ceiling is computed from — so **two installs with identical hardware can have different
ceilings**, and nothing in the API exposes the figure.

Full derivation, the independent cross-check against a captured slider sweep, and the caveats
(13.03 gpm is fitted, not transmitted) are in
[`gcs/api.md`](gcs/api.md#-resolved-2026-08-14--the-ceiling-is-the-zones-plumbing-as-a-fraction-of-13-gpm).

**So the same physical outlet can legitimately carry different types on each device, and
that is not a mismatch to fix.** On the test system one outlet is a *Real Rain rainshower*
to the valve and a *regular rainshower* to the controller — deliberately, because the type
changes what the controller will permit.

> **Firmware 2.88 caveat.** The controller's per-type flow calculation is buggy on 2.88, and
> the recommended workaround is to **disable flow control on the Anthem Plus system
> entirely**. The test system runs that way, which is why every outlet reports identical
> limits (`minimumFlowRate: 16`, `maximumFlowRate: 200`) rather than per-type ones, and why
> `atFlow` and the measured-flow byte never populate. Those fields are **untested, not
> broken** — see [`gcs/valve_hex.md`](gcs/valve_hex.md).
>
> With flow control off, flow *setpoints* still work — the valve honours the flow byte — but
> nothing reports reaching a flow target and no per-type limits are applied.

### The HUB reports outlets per zone, padded to six slots

The MQTT `SHOWER_VALVE_STS` message (and the REST `hub-state`) reports each zone's outlets
as a **6-slot array**, e.g. `[1,0,0,0,0,0]` meaning *that zone's* outlet 1 is on. The
controller has two zones, **zone1** and **zone2**; which outlets each holds depends on
whether there is one valve or two, below.

Every array is padded to six slots regardless of the hardware. Only the leading slots
belonging to that zone carry meaning. With one valve:

| Model | Meaningful slots per zone |
|---|---|
| K-28209 | zone1: first **2** |
| K-28210 | zone1: first **3** |
| K-28211 | zone1: first **2**, zone2: first **2** |
| K-28212 | zone1: first **3**, zone2: first **3** |

With one valve the trailing slots are always zero and must be **ignored, not read as extra
outlets** — otherwise a 2-outlet valve appears to have six.

With two valves each valve is a whole zone, so a zone can use all six slots, and the valve's
ports 1 to 6 are that zone's outlets 1 to 6. Adding a second valve therefore moves the first
valve's ports 4 to 6 from zone 2 into zone 1 outlets 4 to 6, and `zone2` outlet 1 becomes the
second valve's port 1.

At setup the integration reads the hub's `hub-configuration` and works out the valve model or
models from it. A valve on the account (its own `gcsadvancestate`) is still read first; the
controller is used when no valve answers.

- **`parts.valve2` Connected: two valves.** Each zone is a whole valve and its
  `configuredoutlets` is that valve's total outlets: 2 is K-28209, 3 is K-28210, 4 is K-28211,
  6 is K-28212. The two valves may be different models.
- **Otherwise one valve (`parts.valve1` Connected).** A zone 2 count of 1 to 3 means a two-zone
  valve: 2+2 is K-28211, 3+3 is K-28212. A zone 2 count of 0 or none means a one-zone valve:
  zone 1 count 2 is K-28209, 3 is K-28210, and zone 2 is empty. A zone 2 count above 3 fits no
  single valve and gives no answer.
- The valve firmware (`about`) is not used to decide.

This follows Kohler's product line; no two-valve capture exists. If that gives no answer
(parts missing, `valve1` not Connected, or a count no real valve has), the integration falls
back to the older reading: each zone's outlet count is the larger of the hub's
`configuredoutlets` for that zone and the highest outlet slot that has a type set
(`outletone` to `outletsix`), at most six. If that also fails, setup asks for the valve model,
and a failed cloud read behaves as before. The result is shown as the controller device's
hardware version (`K-28212`, or `K-28212 + K-28210`) and as `valve_models` in diagnostics.

The layout is read once, when the integration sets up, so after a valve is added the
integration has to be reloaded.

Combining the two zones into a single Home Assistant numbering is what produces the global
outlet list: zone1's outlets first, then zone2's. So on a K-28211, `zone2 = [1,0,0,0,0,0]`
is **Outlet 3**, not Outlet 1 and not Outlet 4.

Because the HUB's zone arrays need this same split, **the valve model must be known even on
a HUB-only account** — it cannot be skipped just because there is no GCS device to command.
On such an account it comes from the controller's configuration, as above.

## Touchscreen interfaces decide what reaches the Konnect app

Not documented by Kohler, and it explains why an account shows what it shows:

| Interface | Plugs into | Adds to Konnect |
|---|---|---|
| **K-28214** (first-gen Anthem) | the digital valve directly | the **GCS valve** |
| **K-28214-ASC** (Anthem Plus) | the **HUB** system controller | the **HUB** only |

The Anthem Plus screen offers **no option to add the GCS valve** to the app. So an Anthem
Plus owner with only the `-ASC` screen sees a HUB on their account and no GCS, even though
a digital valve is physically installed — and therefore cannot use any GCS-only
integration.

**A digital valve has two interface ports.** The manual does not mention it, but a
first-gen K-28214 *and* a HUB controller can be connected to the **same valve**
simultaneously. Both interfaces stay consistent because they share the **wired link** to the
valve.

> ⚠️ **Corrected 2026-08-18.** This sentence previously said the interfaces "take state from
> MQTT and the wired link". They do not take state from MQTT at all. **MQTT is the Konnect
> app's UI channel** — Kohler's cloud invoking direct methods on registered *app clients*, of
> which this integration is one. Device-to-device traffic runs over the RJ wired connection,
> which cannot be sniffed. Getting this backwards produces wrong readings of every capture;
> see [`case_studies/intro.md`](case_studies/intro.md) §1. That is how one physical shower ends up as both a GCS and a HUB entry on the
same account — and it is what makes full GCS control available to an Anthem Plus owner.

### The first-gen touchscreen is a peripheral, not a controller

**Corrected 2026-08-14 by the owner, who installed it.** Easy to get backwards, and this
document previously implied otherwise in the flow sections.

| | |
|---|---|
| **The valve** | **The brain and the network device.** The Wi-Fi radio is *inside the valve*; the cloud API talks to it directly. |
| **First-gen K-28214 screen** | An **input and display peripheral** wired to the valve. It reports what the user touched and renders what the valve reports. Its one privileged action is telling the valve to open its **setup AP** for Wi-Fi onboarding. |
| **Anthem Plus (HUB)** | A separate Linux **system controller** with its own screen, wired to the valve's second port and holding its own cloud identity. |

So the two ports are **not** symmetrical. One carries a dumb peripheral; the other carries a
full computer that considers itself in charge of the valve.

> **How to tell whether a UI is physically present:** its firmware version. The valve always
> reports two slots in `READ_GCS_UI_CFG`, both with a full config block, so the config alone
> proves nothing. **`0.0` means absent.** Confirmed 2026-08-14: `UserInterface1` read `2.2`
> with the first-gen screen connected and dropped to **`0.0`** once it was unplugged, matching
> `UserInterface2` — and matching `SecondaryValve2`–`7`, which report `0` and are known absent.
>
> **This casts doubt on an attribution made elsewhere in these docs.** Several places say
> "the touchscreen computes the flow ceiling and the linked-zone scaling". If the *first-gen*
> screen is a peripheral, it cannot compute anything — meaning either the Anthem Plus panel
> did it, or the **valve itself** does. That matters because the ceiling derivation used
> **HUB** calibration figures, and a valve-side computation would use the valve's own. Flagged
> in [`gcs/api.md`](gcs/api.md#the-scale-byte-200-is-the-per-zone-maximum-13-gpm); unresolved.

## Account shapes to support

An integration cannot assume both devices are present:

| Account has | Means |
|---|---|
| GCS only | First-gen screen. Full valve control; no music, light, or steam. |
| HUB only | Anthem Plus screen alone. Favourites and experiences; **no direct outlet/temperature/flow control**. |
| Both | Both screens on one valve. Full control plus the HUB's accessories. |
| Several of either | One unit per bathroom on one account. Supported since 0.4.1 (beta): one device per unit, the single account-level MQTT stream routed by `deviceid`. Which controller fronts which valve is not something the cloud says, so the two are paired only when there is exactly one of each. Distinct from two bodies under one controller, which is still not read. |

Konnect also carries unrelated Kohler product lines (DTV, Numi, Blade, faucets). They share
the account and must be ignored rather than mistaken for Anthem hardware.

## Control paths

Three surfaces exist. Only one of them can actuate anything without extra hardware.

| Path | Reaches | Can control? | Notes |
|---|---|---|---|
| **Kohler cloud REST** | GCS and HUB | ✅ **yes** | The only usable control path. Requires a `B2C_1A_signin` token. |
| **Azure IoT Hub MQTT** | GCS and HUB | ❌ status only | Event-driven state. The app receives here; it does not publish control. |
| **HUB local LAN REST** | HUB only | ❌ **no** | Setup, config, and diagnostics. Cannot turn anything on or off. |

### The local API cannot control the shower

This is the single most surprising finding, and it is easy to waste time on. The Anthem Plus
controller serves a REST API on port 80 over plain HTTP, with its own PIN→JWT auth. It
exposes ~53 read endpoints and a large `req_update_command` surface — and **none of it
actuates the system** on firmware 2.88.

- `water_test_start` runs a **fixed** plumbing self-test (zone 1, outlet 1, ~5 seconds) and
  ignores any temperature, flow, or outlet fields you send.
- `update_*_settings` writes **stored presets and configuration**, not live state.
- The local favourite and experience commands edit the *list*; the "run this now" trigger
  goes through the **cloud**.

So the local API is genuinely useful for reading crude state and for reading and writing
configuration, and useless for control. Full detail in [`hub/local_api.md`](hub/local_api.md).

There is a fourth path — **Control4**, over a certificate-authenticated channel on `:8080`
— which *does* provide local real-time control. Reaching it requires Kohler-issued client
certificates. Parked; see `hub/local_api.md` §7.

## How control differs between the two

The two products are close to opposites in how you drive them.

| | **GCS** | **HUB** |
|---|---|---|
| Unit of control | A **valve command word** (hex) | A **favourite** (a named scene) |
| Direct "set temp/flow/outlets now" | ✅ `solowritesystem` | ❌ does not exist |
| To change settings | Send a new word | Edit a favourite, then activate it |
| Bare on/off | ❌ | ✅ `valvecontrol` |
| Scope | Water only | Water, steam, music, lighting |

On the HUB, "set outlet 1 to 104 °F" is not a command — you create a favourite holding that
configuration and activate it. And **editing a favourite is blocked while the system is
running** (HTTP 400, `statusCode 902`), so the practical pattern is to pre-create one
favourite per state you want and switch between them by activation.

### Favourite ids are reassigned, not stable

Deleting a favourite shifts the ids of the others. Confirmed by a deletion between the
2026-08-10 and 2026-08-11 reads: `AllOff-omit` moved from id 6 to id 5. **Never hardcode a
favourite id** — read the favourites list and resolve by title.

### Which favourite fields exist depends on the accessories

A favourite bundles `water`, `steam`, `music`, and `light`, but only components whose
hardware is attached are meaningful. Read `hub-configuration.parts`, where each component
reports `Connected` / `NotConnected` / `null`:

| Favourite field | Requires |
|---|---|
| `water` | `valve1` / `valve2` connected |
| `music` | `amplifier` connected |
| `light` | `light` connected |
| `steam` | `steam` connected |

The test system has an amplifier only, so `music` is the sole accessory field exercised
live; `light` and `steam` are mapped from the decompile but untested.

None of this affects **activating** a favourite — that is always just an id and a name,
whatever the favourite contains. So accessory support is a question of what you can
*build*, not what you can *run*.

⚠️ **It does affect what you can *read*, and this is a trap.** Because the components are
optional, `MUSIC_STS` / `STEAM_STS` / `LIGHT_STS` and their `favoriteid` are attribution for
one component — "the music playing now was started by favourite 2" — and **not** an answer to
"is favourite 2 running". Four of this account's six favourites carry no music at all, so
activating one of those produces no music-side evidence whatever. `FAVORITE_STS` is the only
message that speaks for the favourite. Full reasoning, the component table and the three
different ways an absent component is spelled: [`hub/cloud_api.md`](hub/cloud_api.md) §5.5.

Note `parts.valve1` / `valve2` count valve **bodies** wired to the controller, not the two
valve halves inside one multi-outlet GCS valve: a 6-outlet K-28212 still shows a single
connected valve here.

## Where state comes from

**MQTT is the state source; REST is for configuration and on-demand snapshots.**

The cloud REST reads are poll-only and partly cached — `amplifierSettings.monoVolume`, for
instance, did not follow a live volume change made on the touchscreen. Both devices push
status over Azure IoT Hub as direct-method messages on
`$iothub/methods/POST/ExecuteControlCommand`.

One subscription is account-level, so a session opened for either device receives messages
for **both**. Filter on `payload.deviceid` and `payload.sku`.

### Holding the stream — what the connection experiments established

Measured 2026-08-12, and the reason the MQTT client is shaped the way it is.

**Hold one connection. A client that connects per command receives nothing, ever.** On one
connection held for 400 s:

```text
t+  0.2s  SUBACK x4                                    (all four topics, qos 1)
t+ 60.1s  command  ->  t+ 61.2s  GCS_SOLO_STS          received
t+150.7s  command  ->  t+152.5s  GCS_SOLO_STS          received
t+241.9s  command  ->  t+243.1s  GCS_SOLO_STS          received
t+330.6s  command  ->  t+332.0s  GCS_SOLO_STS          received
```

Every command on the held connection produced a message within 1–2 s, while four earlier
attempts — each of which connected, fired and disconnected inside a minute — received nothing
at all.

**Reuse one registered identity.** `mobileDeviceId` is an *identity*, not a credential:
generate it once and persist it. Passing `None` mints a throwaway, so every connect leaves
another dead "phone" registered on the account. The SAS password *is* the credential and must
still be fetched fresh on every connect — which is why the mobile-settings POST sits in the
table above. `keepalive` is an MQTT heartbeat interval, not a connection lifetime; the
connection stays open as long as the token and the network session hold.

⚠️ **Retracted: the "60-second warm-up".** The capture notes used to state that a newly
registered mobile device receives nothing for roughly the first minute. Two things sink it.
The comparison was **confounded** — the four failing attempts did not merely fire *early*,
they each tore down inside a minute, and the reply takes 1–2 s, so elapsed time was never
isolated. And the captures **contradict** it: across 27 sessions, every one a freshly
registered identity, five received their first message inside the supposed window, at 37.1,
47.7, 50.5, 56.6 and 59.0 s. A plain client on a *pre-existing* identity sees traffic
immediately, with no warm-up of any kind. A newly registered identity may still need a
moment — plausible, weakly evidenced, and hard to retest now that the identity is persisted
and registered only once — so treat any wait as a cap on how long silence is uninformative,
and note that **a delivered message settles it instantly**, which is a far better signal than
any timer.

**Any experiment that connects, fires a command and disconnects inside a minute produces a
false negative.** Several conclusions in these documents were drawn exactly that way and had
to be retracted, including the first of the two `SHOWER_VALVE_STS` claims recorded below.

Two other things the held connection showed. **Unprompted status pairs** arrive roughly every
three minutes with no command sent (t+189.5 s, t+370.4 s), so the channel is not purely
command-driven. And the HUB's `SHOWER_VALVE_STS` followed `GCS_SOLO_STS` by 0.4–0.6 s in five
of six cases and was **absent once**, so a HUB message is likely but not guaranteed after a
GCS command.

⏱ **For message-to-message timing use the receive timestamp, not the payload's.** A capture
stamps `ts` on receipt to microseconds; the payload's own `timestamp` field is generally only
whole seconds.

### What this integration reads over REST, and when

`SCAN_INTERVAL = None` — there is no polling loop. REST is read on **setup** and on **every
MQTT (re)connect**. A manual `homeassistant.update_entity` is the only other routine way in, and
a warmup write reads `gcs-state` back up to three times to confirm itself.

Connectivity is the deliberate exception: `cloud_watch.py` investigates a controller ON/valve
silent contradiction after 60 seconds, or three hours of per-device silence. The three-hour
check is skipped while that device's reachability sensor is disabled in the entity registry
(`KohlerAnthemPlusCoordinator.reachability_sensor_enabled`, read when the check is due); the
timer keeps running, and the skip is journaled as `quiet_check_skipped`. A failed lookup
counts as enabled. Healthy
contradiction checks have a 30-minute cooldown. Detected outages/incomplete reconciliation
use 1/2/5-minute recovery, slowing to 15 minutes after an hour and hourly after a day.
The shared client gates cloud failures; each device retains an independent reachability
verdict. Controller local fallback is a no-PIN version read, not a local control transport.
See [connectivity behavior](user_guide.md#when-a-device-drops-off-the-cloud).

| Call | Taken from it |
|---|---|
| `GET /customer-device/{tenant}` | Device list (nested under `customerHome[].devices[]` — singular key), `temperatureUnit`, `waterUnits`. The unit is load-bearing: **HUB favourite temperatures are written in it** |
| `GET /gcs-state/{id}` | Both valve words — temperature, flow, outlet mask, pause flag; `warmUpState.warmUp` → mode and `warmUpState.state` → in-progress; `totalVolume` (not usage — see `gcs/valve_hex.md`); `presetOrExperienceId`. **Also `connectionState`** — a sibling of `state`, not inside it, so `apply_rest_state` does not see it; `cloud_watch.py` takes it off every one of these reads |
| `GET /gcs-state/gcsadvancestate/{id}` | Per-outlet `minimumFlowrate` / `maximumFlowrate` / `maximumRuntime` → `OutletLimits`. This is what arms Endless Shower |
| `GET /gcs-preset/{id}` | Preset id, title, `isExperience`. Kept as each preset's valve words (the 3-byte `hexString` per valve); the Shower switch reads preset 1's |
| `GET /hub-state/{id}` | Per-zone status/outlets/temperature/flowRate, `musicStateModel.status`, `hubSteamState.status`, `light[].status`, top-level `showerWarmUp` |
| `GET /hub-configuration/{id}` | Installation capabilities latch at setup; physical valve-link status is refreshed on reconnect and connectivity investigations |
| `GET /hub-experience/{id}/favorites` | The controller's favourite list — ids and titles |
| `POST /platform/api/v1/mobile/settings` | IoT Hub host, device id and SAS credentials. Not state: this is what brings the stream up, and it runs on **every connect attempt** because the password is short-lived |

**A cold start is 14 calls; a reconnect is 6** — the mobile-settings POST plus the five reseed
GETs, with `hub-configuration` skipped once known. That is for one valve and one controller;
every further valve or controller on the account adds its own reads (since 2026-09-08 each
is set up as its own device).

### Reachability — the one fact neither transport volunteers

**The valve drops off Kohler's cloud on its own and returns only on a power cycle.** While it is
gone the controller, the account and the MQTT stream can remain healthy. Historically valve
entities simply froze; explicit device reachability now gates their availability. Two levels:
`operational` (connected with a complete state) is what automatic writes wait for, and
`commandable` (operational, or connected over a blank record) is what valve entities and a
user's command need. The controller's entities stay on `operational`.

**MQTT can never report it.** Every message on that stream is published *by* the valve, so a
disconnect is silence — and `GCS_SOLO_STS.IoTActive` reads `Active` in 1 020 of 1 020 captured
samples for exactly that reason: a disconnected device cannot publish a message saying so.

**Silence cannot report it either**, and this is the measurement that decides the design.
Across a 19-day corpus the longest silence *provably benign* — capture never stopped, no reboot,
and the valve answered a command at the end of it — is **12 h 02 m**. The one real outage was
**12 h 22 m**. Twenty minutes apart. Every threshold low enough to catch the outage fires on
healthy overnight quiet, and every threshold quiet enough to live with misses it.

So silence never decides anything here; it only decides **when to ask**. The answer always comes
from device evidence, not an elapsed-time verdict. Two discovery conditions ask:

| Trigger | Needs | Evidence |
|---|---|---|
| Controller reports a zone `ON`, valve silent 60 s | a HUB | 435 of 437 zone-`ON` `SHOWER_VALVE_STS` had a valve message within 60 s; **the only 2 that did not are the outage** |
| Valve silent for 3 h | nothing | Covers valve-only accounts, and the 64 % of silence the controller sleeps through |

⚠️ **Zone `ON` only.** An all-`OFF` card is republished with no valve action during favourite
activity — every `SHOWER_VALVE_STS` in the captured favourite bursts reads `z1:OFF z2:OFF` — so
a missing valve message there means nothing.

Surfaced as `sensor.anthem_valve_valve_reachable_online` ("Valve Reachable Online"; it replaced
`binary_sensor.anthem_valve_cloud_connection` in 1.0.0), a text sensor since
2026-10-31 (`sensor.reachability_text`; it was a binary sensor). A **failed** read is never a verdict:
"we cannot reach Kohler" and "Kohler cannot reach the valve" are different faults.

⚠️ **Setup used to read the whole account three times.** `async_setup` seeds, then
`async_config_entry_first_refresh()` made the base class seed again milliseconds later, and the
preset timer sync re-read `gcs-preset` on top. Both were folded on 2026-08-21 (20 calls → 14); the timer sync itself was removed in 0.4.7.
The remaining duplication is deliberate: the post-connect reseed repeats the setup read because
the broker replays nothing, so it is the only thing that closes the gap between the setup read
and the stream existing.

Connectivity journals now record reconciliation start/completion/incomplete reads, separate
from raw MQTT. Developer capture splits this into `connectivity_*.jsonl`; a user's active
Report Log includes it alongside MQTT, cutoff and warmup records in the same episode.
Record format and the journal vocabularies are below, under
[The Report Log and the developer trails](#the-report-log-and-the-developer-trails--one-record-vocabulary).

**Auth failures cannot escape setup.** Both reads `async_setup` awaits — the customer read and
the seed — map `AuthUnavailable` → `ConfigEntryNotReady` (retry: Kohler was unreachable, the
credential was not rejected) and every other `AuthError` → `ConfigEntryAuthFailed` (reauth
prompt). The seed needs its own mapping because its internal handlers catch only `KohlerError`
per read — deliberately, so one device's failure does not blank the other — while the token
layer under every read raises `AuthError`, which is not a `KohlerError`. Until 2026-08-22 the
seed call was bare, and a token rejection there escaped `async_setup_entry` unhandled: no reauth
prompt, no retry (found 2026-08-21 while proving the startup-read fold).

| Device | Message codes |
|---|---|
| GCS | `GCS_SOLO_STS`, `GCS_WARM_STS`, `READ_GCS_EXPERIENCE_STS` |
| HUB | `SHOWER_VALVE_STS`, `STEAM_STS`, `MUSIC_STS`, `LIGHT_STS`, `FAVORITE_STS` |

### The Report Log and the developer trails — one record vocabulary

The **Report Log** switch (either device page, diagnostic section) writes one file per
switch-on into `custom_components/kohler_anthem_plus/reports/`, appended across a Home
Assistant restart, capped at 8 MB with `_p2`, `_p3`… continuation parts. The design is
[`anthem_plus/report_log.py`](../custom_components/kohler_anthem_plus/anthem_plus/report_log.py),
and the `README.txt` written beside the files lists every record. The user-facing description
is [in the user guide](user_guide.md#the-report-log-switch).

One JSON object per line, in write order, every line stamped `ts` (ISO-8601 UTC, `Z`). Two
kinds of line share the file:

```json
{"ts":"2026-08-13T15:04:28.123456Z","topic":"$iothub/methods/POST/…","qos":1,"retain":false,"payload":"{\"sku\":\"GCS\",…}"}
{"ts":"2026-08-14T02:07:11.108Z","journal":"cutoff","event":"flow_end","zone":1,"duration":900.07,"limits":[900],"mask":4,"paused":true,"verdict":"cutoff","matched":900}
{"ts":"2026-08-14T02:11:20.441Z","journal":"cutoff","event":"flow_end","zone":2,"duration":249.1,"limits":[900],"mask":2,"paused":false,"verdict":"ignored","reason":"stopped (0x00) rather than paused (0x40) — not the valve's timer"}
```

* A line with `topic` is a raw message. `payload` is the payload text **exactly as
  received** — not a re-serialised dict, so key order, duplicates and numeric formatting
  survive. Bytes that are not valid UTF-8 appear as `payload_b64` instead, with no `payload`.
* A line with `journal` and `event` is a decision record. `journal` is `cutoff` — the
  run-time cutoff detector: `arm` (what it could act on at startup), `flow_start`,
  `mask_change`, `setting_change`, `flow_end` (the verdict), `restore` / `restore_done` /
  `restore_failed`, `anchor`, `forget` — or `warmup`, whose own vocabulary is tabulated in
  [`gcs/api.md`](gcs/api.md) §3g. The two share event names, which is what `journal` is for.
  On an account with several valves a record also carries `valve`.
* `journal` is `commands` for the outgoing side, added 2026-09-24: every request to Kohler that
  is not a GET, recorded in `KohlerClient.async_request` as `command_sent` and
  `command_result`, paired by `seq`. The result carries `outcome` (`accepted`, `failed`,
  `cancelled`), `ms`, `error`, and Kohler's in-body `status_code` / `message` when present. The
  body is recorded without `tenantId`. Before this the file showed only what the devices said.
  So a command that produced no device reaction left no trace of whether it had been sent, or
  what Kohler answered. On 2026-09-24 that happened three times.

**The cutoff trail exists because that feature's real failure mode is *silence*.**
`home-assistant.log` gets a WARNING when the water is restarted, and nothing whatsoever when a
cutoff should have been detected and wasn't — which is the case that shipped undetected for a
day. The trail records every close the detector evaluated, including the ones it declined and
why, and is written whether or not Endless Shower is on: a `flow_end` with
`verdict: "cutoff"` followed by a `restore` carrying
`skipped: "restart_on_runtime_cutoff is off"` is exactly what an install with the switch off
reports.

Reading a pair together — a `GCS_SOLO_STS` whose valve word carries `0x40`, against the
`flow_end` written in the same instant — is the fastest way to answer "why did this not fire":

```sh
cd custom_components/kohler_anthem_plus/reports
jq -c 'select(.topic)   | {ts, code:(.payload|fromjson?|.data.code)}' report_*.jsonl > /tmp/a.jsonl
jq -c 'select(.journal) | {ts, journal, event, zone, verdict, reason}' report_*.jsonl > /tmp/b.jsonl
cat /tmp/a.jsonl /tmp/b.jsonl | sort -t'"' -k4 | less
```

(They are already in order in the file; the split is only to read one kind at a time. The `?`
on `fromjson` skips the odd record whose payload is not JSON — a malformed payload is kept
verbatim and a non-UTF-8 one as `payload_b64` — instead of aborting.)

**The `mqtt_raw_*.jsonl`, `cutoff_*.jsonl`, `warmup_*.jsonl` and `connectivity_*.jsonl` files
cited throughout these documents hold the same records**, split one file per Home Assistant
run per kind, written always and never pruned, by a developer package that is not part of the
published integration — see [the note on file references](INDEX.md). Their trail lines carry
no `journal` key, because the filename already says which trail it is. Nothing in a release
writes any of them.

### ⚠️ `sysid` names the message, not the device — never filter on it

**Measured 2026-08-20.** `payload.sysid` looks like a device serial and is not one. Across every
live capture, each message `code` carries exactly **one** `sysid`, and each `sysid` belongs to
exactly one `code` — a fixed token per message type, which is what
[`case_studies/intro.md`](case_studies/intro.md) means when it says the `sku` / `sysid` "names
the card, not a sender":

| `data.code` | `sysid` |
|---|---|
| `GCS_SOLO_STS` | `GCS-INJK966T6G` |
| `GCS_WARM_STS` | `GCS-INCB786T2CZ` |
| `READ_GCS_EXPERIENCE_STS` | `GCS-INXR739U7S` |
| `READ_GCS_OUTLET_CONFIG_CFG` | `GCS-INSN096T8W` |
| `READ_GCS_UI_CFG` | `GCS-INBL458T7I` |
| `GCS_PRESET_STS` | `GCS-INRB916T7R` |
| `GCS_RECIEVED_STS` | `GCS-HJNJ78U97P` |
| `DEVICE_REBOOT_STS` | `GCS-INKR097T9K` |

So **several different `sysid` values arrive from one device in one connection**, and two
captures showing different `sysid`s may be the same device seen through different message
types.

**The mapping is identical before and after the 2026-08-14 factory reset, on the same
`deviceid` (`gcs-sio32343h7` for the valve, `gcs-sious0103D` for the HUB)**. A factory
reset changed neither. `deviceid` and
`sku` are the identity fields; `sysid` is not.

**When both report the same fact, trust the GCS word.** The HUB's `SHOWER_VALVE_STS` lags
the GCS valve word by 0.3–2 seconds and briefly reports pre-transition outlets, temperature,
and flow. Verified across 315 correlated messages — every mismatch was HUB lag, never a
decode error.

### ⚠️ Silence is not state — a restored zone went 176.77 s without a valve message

**Measured 2026-08-19, confirmed with the owner 2026-08-20.** Across the 18 restores in the
clean corpus, 17 drew a `GCS_SOLO_STS` within **0.06–1.08 s**. One drew none for **176.77 s**:

```text
23:48:34.109  GCS  primaryValve1 0584c840   zone 1 cut at 900.01 s, byte 3 = 0x40
23:48:35      journal: restore_done, mask 0x04 (outlet 3), write_seconds 1.0
23:48:40.518  HUB  SHOWER_VALVE_STS  zone 1 ON, outlets [0,0,1,0,0,0]
              ... 176.77 s, no valve message ...
23:51:31.888  GCS  primaryValve1 0584c804  secondaryValve1 1184c801
```

**The water never stopped.** Owner-established 2026-08-20: outlet 3 came back a few seconds
after the cutoff and ran throughout, and the 23:51:31 message is the owner opening other
outlets from the Anthem Plus screen — which republished zone 1's *unchanged* state alongside
the new ones. Temperature `0x184` (388) = 101.8 °F and flow `0xC8` (200) = 100 % are identical
either side of the gap. This is the app-channel framing in
[`case_studies/intro.md`](case_studies/intro.md) behaving exactly as described: no card change,
no push. **Do not read valve silence as the valve being idle, stuck, or offline.**

**The consequence was ours, not Kohler's — closed 2026-08-22.** `ZoneCutoffDetector` anchored
a zone's clock only in `update()`, on the first message that shows the zone flowing; the
restore path called only `note_local_write()`, which never sets that anchor. So the detector
logged `flow_start` for zone 1 at **23:51:31**, water having run since **23:48:35** — an
anchor 176.77 s late. Had the shower continued to the valve's next cutoff, the detector would
have measured ~723 s against a 900 s limit and, at `CUTOFF_TOLERANCE_SECONDS = 2`, ignored a
real cutoff: no restore, water off, nothing in the log saying why. Not observed live — that
shower ended at 23:55:38, 1 case in 18 — but replayed as a test and the miss confirmed.
**Fixed:** the restore now calls `note_restore()`, which anchors the restored zones at the
write that demonstrably reopened the water and journals an `anchor` record. A prompt
announcement still wins the race (a zone already timed is left alone), an empty snapshot still
pops a wrong anchor, and the method is deliberately restore-only — an ordinary open can be
accepted by the cloud and dropped by the valve, and a false clock is how a *manual* pause at
the wrong second would read as a cutoff and restart water nobody is running.

### The HUB does not reflect a valve driven directly

When the shower is driven by POSTing `solowritesystem` to the GCS endpoint, and the Anthem
Plus touchscreen is never touched, **the HUB's reported state does not follow the valve.**

**Verified live 2026-08-11.** `solowritesystem` opened outlet 4 (valve2, outlet 1) at
102 °F / 100% flow. Polled `gcs-state` and `hub-state` every 4 s for 21 s:

```text
              GCS valve2          HUB
t+4s   …21s   out=[100]           z1:OFF z2:OFF  outlets [0,0,0,0,0,0]
```

The GCS reported the open outlet immediately and held it. `hub-state` reported an idle
system for the entire session. The account owner corroborates that the HUB's **Alexa and
Google Home** states also stay OFF throughout such a session — so this is not a quirk of one
read path, it is the HUB genuinely not tracking the valve.

The same run confirmed two things against hardware rather than inference:

* **Outlet 4 is valve2's first outlet** — `v2: out=[100]`, matching the K-28212 topology.
* **The flow scale is byte ÷ 4** — a 50% command produced `flowSetpoint 25`, and 100%
  produced `flowSetpoint 50`.

### Settled: the HUB reports only OFF states, never a GCS-driven open outlet

Measured 2026-08-12 with outlet 4 held open for **five minutes** via `solowritesystem`,
captured simultaneously by two independent MQTT clients (a fresh one and the long-running
bridge, both well past the warm-up window):

```text
01:38:34  GCS  GCS_SOLO_STS      v1=0184c800 → v1=0185c800 v2=1185c801   outlet 4 ON
01:38:36  GCS  GCS_SOLO_STS      v1=0585c800 v2=1185c801                 prefix 01→05
          ──────────  5 MINUTES, ZERO HUB MESSAGES  ──────────
01:43:35  GCS  GCS_SOLO_STS      v1=017cc800 v2=117cc800                 stop
01:43:35  HUB  SHOWER_VALVE_STS  zone1/zone2 status=OFF outlets=[0,0,0,0,0,0]
                                 temperature=null flowrate=null
```

So, precisely, **for `solowritesystem`**:

* The HUB **does** emit `SHOWER_VALVE_STS` in response to a GCS command — but only when the
  resulting state is **OFF**.
* It emits **nothing at all** while a GCS-driven outlet is open.
* Its messages carry `status=OFF`, an all-zero `outlets` array, and **null** `temperature`
  and `flowrate`.

The HUB therefore never reflects a `solowritesystem`-driven open outlet on any surface —
MQTT, `hub-state`, Alexa, or Google Home. Prefer the valve word whenever a GCS device exists.

#### Scope: this is about `solowritesystem`, not every GCS command

The finding above was measured with `solowritesystem` only, and it holds exactly as written:
the one transition the HUB does not report is **off → any state with an outlet on**, sent as
a raw valve write.

**Preset activation is a different trigger, and the HUB does respond to it.** First tested
2026-08-12, and consistent with the rule above rather than a counter-example to it:

```text
20:58:06  GCS  outlet 4 (zone 2 / outlet 1) OPEN via {preset, action:"On"}
20:58:07  HUB  SHOWER_VALVE_STS  zone1 OFF, zone2 OFF, outlets [0,0,0,0,0,0],
                                 temperature null, flowrate null
```

So the HUB emitted — but the **content is still wrong**, reporting the shower off one second
after water started. Emitting and reporting accurately are separate questions, and only the
first varies by trigger.

The state-source policy is unchanged: never take outlet, temperature, or flow state from the
HUB when a GCS device exists. Whether the HUB stays silent or answers with a false `OFF`, it
is not a usable source for a GCS-driven session.

> **Two earlier claims in this document were wrong and are recorded here so the same
> mistakes are not repeated.**
>
> 1. "The HUB emits no `SHOWER_VALVE_STS`" — the right conclusion from a broken
>    measurement. The client used to verify it was receiving nothing at all, including
>    `GCS_SOLO_STS`, so it could not have detected anything. See the retracted
>    "60-second warm-up" under
>    [Holding the stream](#holding-the-stream--what-the-connection-experiments-established).
> 2. "The HUB does emit `SHOWER_VALVE_STS`" — an over-correction. That test fired
>    stop-words, which are themselves OFF transitions, and OFF is exactly the case the HUB
>    does report. Testing an "is it silent?" hypothesis with a command that produces the
>    one state it is not silent about proved nothing.
>
> The lesson for future work here: a trigger that cannot distinguish the hypotheses is not
> a test. Use an **open outlet** when asking what the HUB reports about open outlets.

That fixes the state-source policy:

| Account | Outlet / temperature / flow source | Why |
|---|---|---|
| GCS + HUB | **GCS valve word** | The HUB is silent during GCS-driven sessions |
| GCS only | **GCS valve word** | The only source |
| HUB only | **HUB `SHOWER_VALVE_STS`** | No valve word available; driven by favourites, which the HUB does report |

Implemented as `resolve_outlet_source()` in `anthem_plus/models.py`, so it is a single
decision rather than a convention each entity has to remember.

### ⚠️ That policy applies to the VALVE's entities — not the controller's — 2026-08-18

The table above answers "where does the physical water state come from". It was also, until
2026-08-18, feeding the **Anthem Plus device's own switches**, and there it produced a false
positive: `switch.anthem_plus_shower` and `switch.anthem_plus_system` reported showers the
controller had never been told about.

The measurement that settled it, written up in full as
[case study 1](case_studies/01_ha_driven_shower_hub_blind.md). An 86-minute shower on
2026-08-18 — zone 2 outlet 4 open 07:52:01 local, the valve's 3600 s pause and our restore at 08:52, stopped by hand at
09:18 — driven entirely through `solowritesystem`. The capture
(`mqtt_raw_20260818T052055Z_71_0b22dd90.jsonl`) holds **five `GCS_SOLO_STS` messages and
nothing else**: no `SHOWER_VALVE_STS`, no HUB message of any code, for the whole shower.
The controller's last word of any kind had been 18:51:31 the previous evening. Both
controller switches tracked the shower faithfully throughout, which read as health and was
in fact the valve wearing the controller's name.

So the two devices answer two different questions, and both answers are true at once:

| Device | Question its entities answer | Source |
|---|---|---|
| **Anthem Valve** | Is water physically running? | GCS valve word — authoritative, always |
| **Anthem Plus** | Does the controller know about it? | HUB `SHOWER_VALVE_STS` outlet arrays only |

The second is not a lesser version of the first. It decides whether the controller's
`stopall` and `valvecontrol OFF` have anything to stop, and whether its 60-minute session
ceiling is counting — see [the 60-minute session ceiling](gcs/api.md). A controller
reporting "off" during a running shower is giving a correct and useful answer to its own
question.

Implemented as `coordinator.hub_water_is_running`, which backs both Anthem Plus switches and
is the any-of over exactly the `ControllerOutletSensor` rows, so a switch can never disagree
with the sensors beneath it. `EXPOSE_CONTROLLER_WATER_STATE` in `const.py` publishes those
rows on a both-devices account and is **no longer the temporary debugging flag its name
suggests**. Pinned by `tests/test_hub_switch_source.py`.

### Two devices, not one merged device

A GCS and a HUB on one account are usually the same physical shower reached through two
touchscreens — but they are presented as **separate Home Assistant devices**. They behave
differently, their state arrives on different schedules, and merging them would imply a
consistency that does not exist. The GCS device owns outlets, temperature, and flow; the
HUB device owns favourites, experiences, music, and its accessories.

## Why most integrations only support GCS

The upstream `yon/kohler-anthem` library reverse-engineered the GCS valve only, so the
Home Assistant integrations built on it inherit that limit. The HUB's favourite-centric
command surface, its local API, and its music/light/steam models are documented here for the
first time — that is what makes this project **Anthem Plus** rather than Anthem.

## Reading order

1. This document.
2. [`gcs/valve_hex.md`](gcs/valve_hex.md) — the valve command word, if you touch GCS at all.
3. [`gcs/api.md`](gcs/api.md) or [`hub/cloud_api.md`](hub/cloud_api.md) — the endpoints.
4. [`hub/local_api.md`](hub/local_api.md) — only if you need config, diagnostics, or Zigbee.
