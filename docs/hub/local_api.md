# Kohler Anthem Plus — **LOCAL** Hub Web API Reference

> The **on-device** REST API served directly by the hub on the LAN. This is a
> *different* surface from the cloud Konnect API in `HUB_API_REFERENCE.md`
> (`/platform/api/v1/commands/...`, OAuth). No cloud, no internet required.
>
> Reverse-engineered from the hub's Angular web UI bundle (`main.*.js`) and
> live-probed against a real hub. Unofficial; may change with firmware.

- **Host:** `http://<HUB_IP>` (a.k.a. `http://kohler-myshower.local`) — plain HTTP, no TLS
- **API base:** `http://<hub>/web/api/v1/device/`
- **Server:** `Werkzeug/2.1.2 Python/3.8.3` (Flask dev server on the hub)
- **Web UI:** Angular SPA "Anthem+", static assets under `/web/*`
- **Probed hub firmware:** `2.88` (UI 3.23 / touch 5.7, amplifier 2.2, valve fw 10); re-read on
  **`3.13`** (UI 3.40) on 2026-09-23. What changed, the firmware/update endpoints and the web-UI
  buttons that do nothing: [`firmware.md`](firmware.md).

> **Firmware caveat.** The `nclpl/anthem_shower` HA integration was tested on
> **fw 2.72**. This hub runs **2.88**, and behaviour differs — notably water
> control and lighting (see §4, §5). Treat 2.72-era payloads as unverified here.

Unknown paths fall through to `index.html` (SPA catch-all), so a 200 returning
HTML means "not a real route" (e.g. `get_command` does this).

> ## ⚠️ Scope: this API is SETUP/CONFIG, not CONTROL
>
> **The `:80` local REST API cannot turn anything on or off.** It is a
> **setup / configuration / diagnostics** surface. Confirmed on fw 2.88 (field-verified):
>
> - **No live actuation.** You cannot start/stop the valve, lights, steam, or
>   music through it. `water_test_start` runs a **fixed plumbing self-test**
>   (zone1 / outlet 1, ~5 s, no parameters honoured) — it is *not* usable shower
>   control. `update_*_settings` writes **presets/config**, not live state.
> - **Favourites & experiences are launched CLOUD-SIDE.** The local
>   `add_experience` / `update_experiences` / `trigger_load_exp_click` commands
>   edit the *list/config*; the actual "run this scene now" trigger goes through
>   the **cloud Konnect API**, not this local API.
> - **Where real control lives:** (1) the **cloud** Konnect API
>   (`HUB_API_REFERENCE.md`, `/platform/api/v1/commands/...`), or (2) **Control4's
>   local certificate-authenticated channel** (see §7). Both bypass the plain
>   `:80` API for actuation.
>
> Treat everything below as "read state / write config / run setup routines /
> pair devices," **not** "control the shower."

---

## 1. Request conventions

Every request carries:

| Header | Value |
|---|---|
| `Content-Type` | `application/json` |
| `random_uuid` | a fresh `str(uuid.uuid4())` per request |
| `Authorization` | `Bearer <JWT>` (all endpoints except the pre-auth allow-list below) |

**Auth is enforced server-side.** Without a valid token every endpoint returns:

```json
HTTP 403  {"error":"Unauthorised token","message":"The request contains invalid token.","name":"Forbidden","status":"false"}
```

**Pre-auth allow-list** (interceptor lets these through with no token):
`get_hub_running_state`, `get_hub_version_info`, `hub_date_config_state`,
`set_hub_datetime`. Note `set_hub_datetime` / `hub_date_config_state` are
*mutating* yet reachable unauthenticated.

---

## 2. Authentication — PIN → JWT

**Endpoint:** `POST /web/api/v1/device/request_user_login`
**Body:** `{"req_command":"login","pin":"<enc>"}`
**Response:** `{"token":"<JWT>"}`  → store as `currentUser`; JWT payload is
`{"type":"response","exp":<unix>}`. The token observed on 2026-09-16 had a **two-hour**
lifetime (7,200 seconds); honor `exp` rather than assuming minutes. Re-login has the warmup
side effect described below. The integration's connectivity fallback uses only the pre-auth
`get_hub_version_info` endpoint: it never signs in or stores a PIN/JWT.

**PIN encryption** (mirrors the web UI's `forge` code exactly):

```
enc = base64( RSA_PKCS1v15_encrypt( public_key, sha256(pin).hexdigest_ascii ) )
```

i.e. SHA-256 the PIN, take its **64-char lowercase hex string as ASCII bytes**,
RSA-encrypt those bytes with **RSAES-PKCS1-v1_5**, base64 the ciphertext.

**Hardcoded public key** (baked into the JS bundle, 1024-bit, PKCS#1):

```
-----BEGIN RSA PUBLIC KEY-----
MIGJAoGBAOBnPtJlU6y62vyrcHgqZPAlr+FM10BpUxBvRx5u0fXNEjXcda4y3WSU
2ECzf9HcmDU5r6fD2jiFPyTuXu7jY2qzAI7QME6eoaJd2q+QLKpcUVq5MTeFo9b6
zpZlGHUiiy0NrFdKPjD+UdPXi/t1oEKaj/loWiZ7p0P02paUoI41AgMBAAE=
-----END RSA PUBLIC KEY-----
```

### Working login (pure stdlib, no deps)

```python
import hashlib, base64, json, uuid, urllib.request, os

PEM_B64 = ("MIGJAoGBAOBnPtJlU6y62vyrcHgqZPAlr+FM10BpUxBvRx5u0fXNEjXcda4y3WSU"
           "2ECzf9HcmDU5r6fD2jiFPyTuXu7jY2qzAI7QME6eoaJd2q+QLKpcUVq5MTeFo9b6"
           "zpZlGHUiiy0NrFdKPjD+UdPXi/t1oEKaj/loWiZ7p0P02paUoI41AgMBAAE=")

def _parse_pkcs1(der):
    def rl(b, i):
        l = b[i]; i += 1
        if l & 0x80:
            k = l & 0x7f; l = int.from_bytes(b[i:i+k], "big"); i += k
        return l, i
    _, i = rl(der, 1)                    # SEQUENCE
    i += 1; ln, i = rl(der, i); n = int.from_bytes(der[i:i+ln], "big"); i += ln
    i += 1; le, i = rl(der, i); e = int.from_bytes(der[i:i+le], "big")
    return n, e

N, E = _parse_pkcs1(base64.b64decode(PEM_B64))
K = (N.bit_length() + 7) // 8            # 128

def _rsa_pkcs1v15(msg: bytes) -> bytes:
    ps = b""
    while len(ps) < K - 3 - len(msg):
        b = os.urandom(1)
        if b != b"\x00": ps += b
    m = int.from_bytes(b"\x00\x02" + ps + b"\x00" + msg, "big")
    return pow(m, E, N).to_bytes(K, "big")

def login(host: str, pin: str) -> str:
    digest_hex = hashlib.sha256(pin.encode()).hexdigest()
    enc = base64.b64encode(_rsa_pkcs1v15(digest_hex.encode())).decode()
    body = json.dumps({"req_command": "login", "pin": enc}).encode()
    req = urllib.request.Request(
        f"http://{host}/web/api/v1/device/request_user_login",
        data=body, method="POST",
        headers={"Content-Type": "application/json", "random_uuid": str(uuid.uuid4())})
    return json.loads(urllib.request.urlopen(req, timeout=10).read())["token"]

def call(host, token, path, method="GET", payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        f"http://{host}/web/api/v1/device/{path}", data=data, method=method,
        headers={"Content-Type": "application/json",
                 "random_uuid": str(uuid.uuid4()),
                 "Authorization": f"Bearer {token}"})
    return json.loads(urllib.request.urlopen(req, timeout=10).read())

# t = login("<HUB_IP>", "<HUB_PIN>")
# print(call("<HUB_IP>", t, "get_hub_running_state"))
```

Related PIN commands: `POST change_user_pin` `{req_command:"change_user_pin",originalpsk,changedpsk}`
(both PINs same-encrypted), `POST generate_pin`.

---

## 3. The control endpoint: `req_update_command`

**Almost every action posts to one endpoint** and is discriminated by the
`req_command` field in the body:

```
POST /web/api/v1/device/req_update_command
Body: {"req_command":"<action>", ...action-specific fields}
```

(A handful of actions have their own routes: `request_user_login`,
`change_user_pin`, `generate_pin`, `set_hub_datetime`, `factory_reset`,
`rmt_btn_start_pairing`, `update_showroom_settings`, `update_load_exp_click`,
`ack_update_error`, `hub_date_config_state`. All others funnel through
`req_update_command`.)

> The interceptor also fires a `get_hub_running_state` check before **every**
> POST, so commands may be gated on the hub actually being reachable/idle.

---

## 3a. ⭐ `get_valve_settings` — the ONLY readable source of Max Shower Duration

**Found 2026-08-18. This endpoint answers a question the cloud API cannot.**

The Anthem Plus enforces its own maximum shower duration, independently of the valve's
per-outlet `maximumRunTime`, and it is the timer that ends a controller-commanded shower.
It appears in **no** cloud response and **no** MQTT message — a search of every capture on
disk for a field carrying the configured value returns nothing. It is here:

```
GET /web/api/v1/device/get_valve_settings        (Bearer token required)
```

Found by reading the hub's own UI bundle, which is downloadable unauthenticated:

```sh
curl -s http://<HUB_IP>/ | grep -oE 'main\.[a-z0-9]+\.js'
curl -s http://<HUB_IP>/web/main.<hash>.js -o main.js     # ~4.9 MB
```

```js
getValveSettings() { return this.commonHttpService.httpGet("web/api/v1/device/get_valve_settings") }
```

Live response, 2026-08-18 (this install):

```json
{"coldwatertimeout":"5","configuration":"Custom","flowcontrol":false,
 "lowflowstate":false,"maxshowerduration":"15","maxtemp":"113","warmupmode":"on",
 "zone1":{"defaultFlow":"100","defaultOutlets":[],"defaultTemp":"102",
          "port1":62,"port2":52,"port3":1,"ports":3,"warmupOutlets":[1,2,3]},
 "zone2":{"defaultFlow":"100","defaultOutlets":[1],"defaultTemp":"102",
          "port1":11,"port2":38,"port3":21,"ports":3,"warmupOutlets":[1,2]}}
```

| field | meaning | notes |
|---|---|---|
| `maxshowerduration` | **max shower duration, MINUTES** | dropdown offers only `15 / 30 / 45 / 60` |
| `warmupmode` | `on` / `off` / `pause` | `on` = "Water Stays ON"; only `on` observed. **3.13: a boolean, with a separate `pausemode` boolean** |
| `zoneN.warmupOutlets` | outlets opened during warm-up | 1-based **within the zone** |
| `zoneN.defaultOutlets` | outlets the shower settles to | `[]` means the zone stays shut |
| `zoneN.defaultTemp` / `defaultFlow` | °F / percent | `"102"` → `0x184` (388); `"100"` → `0xC8` (200) |
| `maxtemp` | scald limit, °F | `"113"` here |
| `coldwatertimeout` | **ice-bath function only** | ⚠️ NOT a shower timer — see below |
| `flowcontrol`, `lowflowstate` | flow-control enable | `false` on this install, system-wide |

> ⚠️ **`coldwatertimeout` is not a fourth shower timer.** It belongs to the ice-bath / ice-shower
> function, which runs as an experience rather than as ordinary shower control. Ice shower and
> experiences generally — on both the GCS and the HUB — are out of scope for this work.

**This object predicts a controller-commanded shower completely.** Every word on the wire in
[case study 2](../case_studies/02_hub_commanded_shower_15min.md) — the five-outlet warm-up, the
settle to one outlet, the temperature, the flow, and the 900.557 s cut — follows from these
fields. Verified against the capture, field by field.

It was read with a GET-only script kept outside this repository, which took the PIN from a
local credentials file and printed neither the PIN nor the JWT.

### Endpoints the bundle exposes that this document did not list

The bundle names **67** `/web/api/v1/device/*` paths. Beyond those documented elsewhere here:

```text
gcs_favorites          gcs_special_functions   gcs_system_profile     gcs_system_report
get_valve_settings     get_valve_config_info   get_valid_valve_configs
get_gcs_ui_settings    get_gcs_experiences     get_gcs_error_log      get_gcsuicard_info
get_default_details    get_favorites_details   get_water_exp_details  get_steam_exp_details
get_iceshower_exp_details  get_lumiwave_exp_details  get_flowrate_calibration_details
get_hub_settings       get_hospitality_settings  get_showroom_settings  get_hubcard_info
get_valvecard_info     get_connectivity_info   get_network_details    get_ntp_config
get_fw_details         get_recent_fw_details   get_online_fw_updates  get_ble_state
get_is_valve_supports_rmt_btn  get_rmt_btn_action  get_rmt_btn_card_info
hub_config_state       update_load_exp_click
```

**Route existence can be probed without credentials.** A real route returns
`403 {"error":"Unauthorised token"}`; a non-route falls through to the SPA and returns HTML.
So the two are distinguishable with no PIN at all.

Two more pre-auth reads confirmed live: `get_hub_version_info` → `{"version":"2.88"}`, and
`get_hub_running_state` → `{"devicename":[],"hospitality":false,"lwexp_trigger":false,
"running":false,"updates":false}`.

### ⚠️ The hub's clock may be in the wrong timezone

`get_hub_settings` on this install reports `datetime: "2026-08-18T15:07"` with
`timezone: "(UTC-06:00) … America/Guatemala"` while the house is UTC-7 — the hub runs **one
hour ahead of local time**. Harmless for MQTT analysis, whose timestamps come from Home
Assistant, but it will corrupt any correlation against a hub-side log or `get_error_log`.

### ⚠️ Side effect: authenticating here makes the hub publish to the CLOUD — and it DISABLES the valve's warmup

Each `request_user_login` was followed within seconds by a burst of five HUB snapshot messages
(`SHOWER_EXP`, `STEAM_EXP`, `ICE_SHOWER_EXP`, `LUMIWAVE_EXP`, `FAVORITES`) plus a
`READ_GCS_EXPERIENCE_STS` on the cloud MQTT stream. Reproducible over two logins. Worth knowing
before reading a capture that contains a local-API session — those records are not water
activity.

**2026-08-21: this burst is half of a bigger routine.** The login also writes
`warmUpDisabled` to the GCS valve — a constant, not a value from any readable config
(`get_valve_settings.warmupmode` read `"on"` while two probe logins pushed the disable). When
this section was first written, the 08-19 06:34:31Z "unexplained" disable sat between these
very two documented logins. Full story: [`../gcs/api.md`](../gcs/api.md) §3h. **Any PIN login
here — including a read-only script's — will disable the valve's warmup**; the integration's
auto-restore puts it back ~60 s later if enabled.

---

## 3b. 🚨 `maxshowerduration` is WRITABLE — and the valve enforces whatever you write

**Established 2026-08-19 against firmware 2.88, live, by a decompile-and-probe session.
Confirmed on hardware the same evening by three showers in this project's own captures.**

```
POST /web/api/v1/device/req_update_command
{"req_command": "update_valve_settings", "data": { ...the WHOLE record... }}
→ 200 {"status":"true"}
```

**The vendor UI offers 15 / 30 / 45 / 60 minutes. The API accepts anything.** Five writes,
every one accepted with `200 {"status":"true"}` and read back verbatim:

| sent | before | after | vs the UI's range |
|---|---|---|---|
| 75 | `"15"` | `"75"` | 25 % above the maximum |
| 5 | `"75"` | `"5"` | one third of the minimum |
| 120 | `"5"` | `"120"` | double the maximum — 7200 s |
| 3 | `"120"` | `"3"` | one fifth of the minimum |
| 120 | `"3"` | `"120"` | restored |

No clamping, no validation, no error. In every case `maxshowerduration` was the only field
that changed between the before and after records.

### ⚠️ The valve physically enforces it — measured

This is not a config store that the valve ignores. Three showers on 2026-08-19 evening, from
this project's own captures:

| setting | zone | measured | offset |
|---|---|---|---|
| **5 min** (300 s) | 2 | **300.78 s** | +0.78 s |
| **5 min** (300 s) | 1 | **300.57 s** | +0.57 s |
| **3 min** (180 s) | 2 | **180.46 s** | +0.46 s |
| **3 min** (180 s) | 1 | **180.64 s** | +0.64 s |

Same late-by-a-fraction-of-a-second signature as every controller cutoff measured at 900 s
(+0.30 to +1.25 s). **The write reaches the valve and the valve acts on it**, on the wall panel
and every other surface, with no warning to whoever is standing in the water.

> **A three-minute shower is a setting this API will accept without comment.** Treat a low
> value as a safety-relevant write, not a preference.

### What the HA integration does with this — nothing, deliberately (2026-08-22)

The integration never reads or writes `maxshowerduration`: it is cloud-only, this field is
local-API-only, and using it would mean storing the hub's PIN — ruled out by the owner. So the
cutoff detector is never fed the controller's number. A `0x00` stop that matches the valve's
own limit but carries no pause flag is declined and logged at WARNING, naming unequal
durations as the likely cause; any other stop is journalled without a warning.

*History.* From 2026-08-20 the detector also guessed a controller cutoff by shape (a `0x00`
stop landing 0.2–2.0 s past a whole minute) and warned with the guessed duration. That guess
was removed on 2026-11-24: its first live firing named a 42-minute controller limit for a
shower stopped by hand, while the controller was set to 60 minutes. The unconditional "set the
durations to the same value" reminders at startup and toggle time were removed on 2026-08-22. The equal-durations rule itself still stands
([`../case_studies/conclusions.md`](../case_studies/conclusions.md) Part C) — what changed is
only when the integration talks about it.

### Writing it safely

* **WHOLE-RECORD REPLACE.** An omitted field is a silent edit. Read `get_valve_settings`
  first, change one key, send everything back. Scalars read back as **strings** and the web UI
  POSTs them as **numbers**; both are accepted.
* ⚠️ **The same record carries `maxtemp` — the SCALD LIMIT** (113 °F on this install).
  **Assert it is unchanged after every write.** This is the same rule
  `kohler-work/write_outlet_runtime.py` already follows for the cloud path, and for the same
  reason.
* **Idle gate.** The web UI calls `get_hub_running_state` before every POST and silently
  aborts if `running` is true. Mirror that. **Do not write mid-shower.**
* **200 means ACCEPTED, not applied.** The response is only `{"status":"true"}` — no echo, no
  error code. Always verify with a read-back.
* **No valve-side read-back exists locally.** `get_valve_settings` reflects the hub's store.
  `gcs_system_profile`, `get_valvecard_info` and `get_flowrate_calibration_details` were all
  checked and none carries a runtime key. A valve-side echo needs the cloud `gcsadvancestate`
  or MQTT `READ_GCS_OUTLET_CONFIG_CFG` — **both in seconds**, where this is in **minutes**.
* **Sibling commands share the identical data block**: `valve_settings_calibration` (same
  payload, but also starts flow calibration) and `valve_config_init` /
  `valve_config_completed` (the setup wizard). Use `update_valve_settings`.

### ⚠️ The Kohler phone app will clobber it

The app's picker only reaches 15–30 min, and its snapping helper collapses any value ≥ 30 that
is not exactly 30 down to **25 min**. One Save from the phone writes 1500 s over whatever you
set. **Anything above 30 minutes is fragile by design.**

### Not established

* Where the firmware actually clamps. 3 and 120 are the tested extremes; neither bound is known.
* Long values are accepted and presumed honoured by the same mechanism, but **120 min has never
  been timed out in practice**.
* Whether the value propagates per-outlet or valve-wide is not visible from the local API.
* The config drift observed between the first and second probe writes (`warmupmode` off→on,
  both zones' `defaultOutlets` swapped) was **not caused by those writes** and its source was
  not identified. Always build the body from a fresh read.

**Provenance:** endpoint and payload shape reverse-engineered from the hub's Angular bundle
pulled from the hub itself; every read, write and read-back executed live on 2026-08-19 against
firmware 2.88. Enforcement is owner-observed and corroborated by the captures above.


## 4. WATER / VALVE — setup & self-test only (NOT control)

> **This section does not control the shower.** (See the Scope callout up top.)
> The local API has **no live valve control** on fw 2.88 — no command here turns
> water on at a chosen outlet/temperature. Real "run the shower" happens
> **cloud-side** (Konnect) or via **Control4** (§7). What's below is a fixed
> plumbing self-test, outlet identification, and calibration.

> **fw 2.88 behaviour (field-verified).** `water_test_start` runs a **fixed**
> self-test — **zone1, outlet 1, ~5 seconds only** — and ignores any
> temperature/flow/outlet fields in the body. It's a plumbing check, not control.

| Command | Body | Effect |
|---|---|---|
| `water_test_start` | `{"req_command":"water_test_start","data":{"state":"start"}}` | **fw 2.88:** fixed zone1/outlet1 ~5 s self-test (no config honoured) |
| `water_test_stop` | `{"req_command":"water_test_stop","data":{"state":"stop"}}` | Stop the self-test |
| `find_outlet` | `{"req_command":"find_outlet","data":{"zone":"<zoneN>","outlet":"<outletN>"}}` | Pulse one physical outlet to identify it (`zone`/`outlet` are numeric suffixes, e.g. `"1"`) |
| `valve_calibration_start` | `{"req_command":"valve_calibration_start", ...}` | Begin valve flow-rate calibration |
| `valve_calibration_stop` | `{"req_command":"valve_calibration_stop", ...}` | End calibration |
| `valve_settings_calibration` | `{"req_command":"valve_settings_calibration", ...}` | Apply calibration values |

**Does NOT work on 2.88 (kept only as a negative result).** The
`nclpl/anthem_shower` (fw 2.72) integration documents a per-outlet payload for
`water_test_start`; on 2.88 the extra fields are ignored (fixed self-test runs
regardless):

```json
{"req_command":"water_test_start",
 "zone1":{"temperature":38.0,"flowRate":100,"outletState":[1,0,0,0,0,0]}}
```

(The per-outlet temperature/flow/outlet-mask still *exists* as data — it lives
**inside favourite/experience objects**, keyed `water.zone1{temperature,flowRate,
outlets,outletState}` / `zone2` — but running those is cloud-side, below.)

### Favourites & experiences are launched CLOUD-SIDE

The local commands below only **edit the list/config** of favourites/experiences.
They do **not** start a scene running — the actual "run now" trigger goes through
the **cloud Konnect API** (`HUB_API_REFERENCE.md`). `trigger_load_exp_click` is a
LumiWave UI helper (arms/loads an exp for display), not a shower-start.

| Command | Body | Notes (config only) |
|---|---|---|
| `add_experience` | `{"req_command":"add_experience","id":<id>}` | Add experience to the active set |
| `remove_experience` | `{"req_command":"remove_experience","id":<id>}` | Remove experience |
| `update_experiences` | `{"req_command":"update_experiences","data":<obj>}` | Reorder/edit experiences |
| `update_favorite` | `{"req_command":"update_favorite", ...}` | Edit a favourite's stored state |
| `delete_favorite` | `{"req_command":"delete_favorite","id":<id>}` | Delete a favourite |
| `trigger_load_exp_click` | `{"req_command":"trigger_load_exp_click"}` | LumiWave: arm/load an exp for display (not a shower-start) |

Reference ids seen on this hub — favourites: `Soap Pause(1) Flush Cold(2)
Music Only(3) SD music(4) V1Z1O1(5) AllOff-omit(6)`; water experiences:
`Warm Up(17) Cool Down(18) Sleep Simple(19) Wake Up(20) Shine(21)`;
ice-shower: `Beginner Ice Shower(22) Advanced Ice Shower(23)`.

### Reading favourites: `gcs_favorites` — and the timer 3.13 added

```
GET /web/api/v1/device/get_favorites_details     (Bearer token required)
GET /web/api/v1/device/gcs_favorites             (Bearer token required)
```

`get_favorites_details` is **only a name list** — `{"favorites":[{"text":"Default","value":1}]}`.
The full records come from **`gcs_favorites`**, which is what the web UI's `getFavorites()`
reads. Both are GETs; like every PIN login, reading them disables the valve's warm-up (§3a).

Live response on **3.13**, 2026-09-24, one favourite created in the app with timing "off":

```json
{"favorites":[{"id":1,"name":"Default","duration":0,
  "water":{"duration":180.0,
           "zone1":{"temperature":null,"flowRate":null,"outlets":null,"outletState":null},
           "zone2":{"temperature":102,"flowRate":100,"outlets":1,"outletState":[1,0,0,0,0,0]}},
  "steam":{"temperature":null,"time":null},
  "light":{"groupA":{"brightness":null,"color":null},
           "groupB":{"brightness":null,"color":null},
           "groupC":{"brightness":null,"color":null}},
  "lumiwave":{"brightness":null,"color":null,"dsprprevcoloray":null},
  "music":{"source":null,"volume":null}}],
 "recordedexperiences":[]}
```

**2.88 compared with 3.13.** `gcs_favorites` exists on both. No 2.88 response was captured, so the
2.88 column is what the 2.88 web UI bundle reads from each record. The bundle is the hub's own
client, but that is not a live read. The 3.13 column is the live response above.

| Field | 2.88 | 3.13 |
|---|---|---|
| `id`, `name` | ✓ | ✓ |
| `water.zone1` / `zone2` `.{temperature, flowRate, outlets}` | ✓ | ✓ |
| `water.zoneN.outletState` | not read by the UI; present in the 2.88 MQTT record | ✓ |
| `steam.{temperature, time}` | ✓ | ✓ |
| `light.groupA/B/C.{brightness, color}` | ✓ | ✓ |
| `lumiwave.{brightness, color}` | ✓ | ✓ (plus a `dsprprevcoloray` key, spelled that way) |
| `music.{source, volume}` | ✓ | ✓ |
| **`water.duration`** | — | **new** — the favourite's timer, **minutes** as a decimal; `180` = off |
| **`duration`** (top level) | — | **new** — `0` observed, meaning unknown |
| `recordedexperiences` (beside `favorites`) | not in the 2.88 bundle | **read by the new "Captured Routines" tab**; `[]` here |

The bundles agree field for field on the favourites themselves: every field the UI reads is read
the same number of times in both builds, except `water.duration`, which appears only in 3.13.
Neither build reads the top-level `duration`. *(Corrected 2026-10-07: this table said
`recordedexperiences` was not read by the UI.)*

**The Favorites page on 3.13 has two tabs**, **Presets** (the `favorites` list) and **Captured
Routines** (`recordedexperiences`), new in 3.13. On this install the second shows "No Captured
Routines have been created yet." Both tabs offer the same three things and nothing more:

| UI action | Request |
|---|---|
| show a record's details | none — read from `gcs_favorites` |
| rename | `{"req_command": "update_favorite", "id": <id>, "name": "<new name>"}` — the dialog checks the name against both lists |
| delete | `{"req_command": "delete_favorite", "id": <id>}` |

**The web UI cannot create a favourite.** A `createFavorite` route exists in both 2.88 and 3.13
("Create New Favorite", with water-zone and steam sections only and a **Save Favorite** button),
but nothing links to it and its component has no code: the button sends nothing. Favourites are
created from the Konnect app, i.e. the cloud API ([`cloud_api.md`](cloud_api.md) §3.3). What
"captures" a routine is not visible from here.

**`water.duration` is the favourite's timer, new in 3.13.** The Konnect app offers 30 s; 1–10
min; 15, 20, 25, 30, 45 and 60 min; and off. They are stored in minutes, so 30 s is `0.5`, 2 min
is `2.0` and 15 min is `15.0`. **Off is `180`**: the 3.13 UI shows a favourite's time as
`| N min` and hides it at 180. Off is the default, and it is how every favourite behaved on 2.88.
With the timer off, the valve's own `maximumRunTime` still applies. A favourite with timing off
was cut at that limit (3600 s) on 2026-09-24; see
[`../gcs/api.md` — two independent timers](../gcs/api.md#-confirmed-2026-08-17--two-independent-timers-hardware-maximumruntime-vs-software-preset-time).
What the timer does when it runs out, and the early-drop bug, are in
[`firmware_changes.md`](firmware_changes.md#favourites-gain-a-timer).

The same record, with the same two new fields, arrives over cloud MQTT as `FAVORITES_SNAPSHOT`.
On 2.88 neither field appeared there.
The cloud REST read of favourites ([`cloud_api.md`](cloud_api.md) §5.2) had no duration key on
2.88; it has not been re-read on 3.13.

---

## 5. LIGHTING — pairing & control

> ## ❌ Pairing was live-tested 2026-08-15 and it does not work — see [`lighting.md`](lighting.md)
>
> **Update 2026-10-06: a Sengled E11-N1EA joined on fw 3.13**, with no install code on its
> label, and the network mode changed to `"unsecured"`. The Hue result below still stands.
> Details, the bulb's records and the live `LIGHT_STS` format: [`lighting.md`](lighting.md).
>
> **2026-10-07:** a Zigbee 3.0 Sengled (E21-N13A) joined both ways — with `bulbs: []`, and with
> its install-code QR in `bulbs`. `zigbeeconnection` is `"secured"` unless a paired bulb joined
> without an install code, and returns to it when that bulb is removed; it is not a one-way
> switch. `delete_light` makes the bulb leave and takes about 37 s. The scan replies now carry
> `gateway_id`, `group_separation` and `old_entries`; all in [`lighting.md`](lighting.md).
>
> **2026-10-20: the hub is not Sengled-only.** A non-Sengled light (an ESP32-C6 presenting its own
> Espressif address and maker code) joined through the web UI, was saved and switched. On the
> unsecured network the web UI accepts any QR content, even plain text, to start the scan. Details:
> [`lighting.md`](lighting.md#-2026-10-20-the-hub-is-not-sengled-only).
>
> Everything in this section is accurate as an *endpoint* reference, but bypassing the
> §5.6 bug is **not** sufficient to pair a bulb. A Philips Hue Zigbee 3.0 bulb was never
> admitted by the coordinator across two controlled experiments, while the same bulb
> joined Zigbee2MQTT in 13 seconds with the hub's own scan window still open.
>
> Three corrections to §5.5's open unknowns, from reading the live JS bundle:
> the "accept the risk" prompt is **client-side only and makes no API call**, so it cannot
> flip the network to unsecured; **no `req_command` anywhere in the bundle changes Zigbee
> security mode**; and in unsecured mode the UI's intended payload is an **empty** `bulbs`
> list, which was tested and also failed.
>
> The local API exposes **no error surface** for the radio layer, and `get_error_log`
> times out at 170 s, so the cause cannot be determined from the hub. Full evidence,
> ruled-out hypotheses and next steps: [`lighting.md`](lighting.md).

Bulbs are **Zigbee**, joined to a coordinator on the **System Controller's
lighting card** (`get_lightcard_info` → `channel:11, status:"Connected"`; this is
*not* a separate "light bridge" — `connected_dev_info.lightbridge:false`).
Organised into three groups **A / B / C**, max **12 bulbs** total.

> **fw 2.88 note.** `update_lighting_settings` is **scene/preset config**, not
> live per-bulb control — it saves the default brightness/colour/dimming a group
> uses when a scene/experience runs. There is **no direct "bulb on/off/dim now"
> command** in this local API on 2.88; live lighting happens by triggering
> favourites/experiences (or from the touchscreen).

### 5.1 Supported bulbs (the real blocker)

Kohler names **Sengled** as the lighting brand ("Sengled smart light control") but
publishes **no model list**. Which Sengled models work, and whether their QR labels
carry an install code (`$I`), is **unknown** until a real Sengled bulb is tried.

- **Sengled has wound down as a company, but the bulbs are still sold** (Home
  Depot, Amazon, secondary market). A defunct manufacturer doesn't brick already-
  made Zigbee bulbs — they still join fine. Sourcing a genuine Sengled bulb is
  the most reliable path.
- **The web UI contains NO brand/manufacturer/model whitelist** (grepped the
  whole bundle — 0 references to `sengled`/`manufacturercode`/`modelid`). The only
  gate in the browser is the QR `$I` check (below). Any brand-locking, if it
  exists at all, lives in the **coordinator firmware**, not the web app — so
  another brand's Zigbee bulb *might* pair, but that's untested. *Since tested
  (2026-10-20): a non-Sengled light joined; no identity check was found in the
  firmware either ([`lighting.md`](lighting.md#-2026-10-20-the-hub-is-not-sengled-only)).*

### 5.2 Pairing state machine (from the bundle)

The "add light" screen is **QR-driven**. You upload one image per bulb; the app
decodes it **client-side** (`ngx-scanner-qrcode` → `result[0].value`) and buckets
each decoded string:

- value **contains `$I`** → **secured** install-code bulb → `detectedBulbs[]`
- value **without `$I`** → **unsecured** (default link key) bulb → `unscuredBulbs[]`

The batch is **mutually exclusive**: queuing unsecured bulbs clears the secured
list (`unscuredBulbs.length>0 ⇒ detectedBulbs=[]`), and if the network's current
mode (`connected_dev_info.zigbeeconnection`) is `"unsecured"` the secured list is
also cleared. On the probed hub the mode is **`"secured"`**.

Then:

1. `POST req_update_command {"req_command":"zigbee_scan_init","bulbs":<detected|unscured>,"initcall":"true"}`
2. Poll `POST req_update_command {"req_command":"zigbee_scan_status","bulbs":<same>,"initcall":"false"}`
   → returns `{"devices":[ {deviceid, ...} ]}` (each gets `.selected=false`, `.group="A"`)
3. Optionally `identify_light_device` (below) to blink-confirm each found bulb
4. Commit: `POST req_update_command {"req_command":"save_light_settings","devices":<selected>,"groupAicon":<int|null>,"groupBicon":…,"groupCicon":…}`
5. `POST req_update_command {"req_command":"zigbee_scan_stop"}` to end scanning

### 5.3 `identify_light_device` — what it actually does

```json
{"req_command":"identify_light_device","deviceid":"<id>"}
```

- Takes a `deviceid` **from an already-scanned bulb** (`scannedData[i].deviceid`),
  and makes that bulb **blink** so you can tell which physical fixture it is.
- Returns `{"status":"error"}` if the bulb doesn't respond → UI offers retry/reload.
- **It cannot discover bulbs.** It only pings something `zigbee_scan_status`
  already returned. So it will *not* help find a bulb that never joined — if
  `zigbee_scan_status` yields `devices:[]`, there's no `deviceid` to identify.

### 5.4 Other light commands

| Command | Body | Effect |
|---|---|---|
| `update_light` | `{"req_command":"update_light","deviceid":"<id>","devicename":"<name>"}` | Rename a bulb |
| `delete_light` | `{"req_command":"delete_light","deviceid":"<id>"}` | Remove a bulb |
| `toggle_zigbee` | `{"req_command":"toggle_zigbee"}` | Enable/disable the Zigbee radio |
| `update_lighting_settings` | `data.{groupA,groupB,groupC}` each `{brightness 0–100, colour:"Neutral White", dimmingspeed:"Slow\|Medium\|Fast", icon}` | Save group scene presets (see note above) |

### 5.5 Why nothing pairs right now (live diagnosis, this hub)

- **Zigbee radio:** was `zigbeeEnabled:false` / `get_zigbee_status:"false"` at
  discovery; **user enabled it 2026-08-10** → now `zigbeeEnabled:true`,
  `get_zigbee_status:"true"`. (Toggle via `toggle_zigbee`.)
- `get_connected_light_count: {"devices":0}`, `connected_dev_info.pairedlights: []`
  → nothing joined yet; coordinator (lightcard) is present on channel 11.
- Network mode is `"secured"`. A bulb whose QR has **no** `$I` goes through the
  **unsecured** QR path (§5.2) — **and that path is bugged (§5.6)**. Which path a
  Sengled bulb takes is unknown until one is tried.

**"Secured" cannot be spoofed.** Secured join is a Zigbee **install-code**
handshake: the QR carries a per-bulb factory secret the coordinator uses to derive
a unique encrypted link key with *that* bulb. Feeding a fake/foreign install code
makes the key derivation mismatch → join fails. Default-link-key bulbs (most
generic Zigbee) have **no** install code, so they can only use the unsecured path —
there's nothing to present as "secure."
- **Open unknowns:** whether the coordinator firmware filters by manufacturer;
  whether an arbitrary non-`$I` QR is accepted or must encode the bulb's own
  EUI64/MAC; whether the "secured" network will admit an unsecured bulb without
  a mode switch. These need a live pairing experiment to answer.

### 5.6 fw 2.88 web-UI bug: unsecured bulbs are never sent to the hub

> **Still present on 3.13** (2026-09-23): the scan loop and the list-clearing line are unchanged
> apart from minifier renames.

The scan loop (`executeApiSequentially`) is hardcoded to send the **secured**
list on *both* calls:

```js
for (let i = 0; i < 9; i++) {
  let r = { req_command: "zigbee_scan_status", bulbs: t.detectedBulbs, initcall: "false" };
  if (i === 0) r = { req_command: "zigbee_scan_init", bulbs: t.detectedBulbs, initcall: "true" };
  const p = await t.zigbeeService.scanLighting(r).toPromise();  // POST req_update_command
  t.scannedData = p.devices;
}
```

But the caller **clears `detectedBulbs` whenever unsecured bulbs are queued**:

```js
this.unscuredBulbs.length > 0 && (this.detectedBulbs = []);
this.executeApiSequentially();
```

`unscuredBulbs` (your uploaded unsecured QR values) is used only for on-screen
display — it is **never placed in the `bulbs` field of any request**. So on the
unsecured path the hub receives:

```json
POST req_update_command  {"req_command":"zigbee_scan_init","bulbs":[],"initcall":"true"}
POST req_update_command  {"req_command":"zigbee_scan_status","bulbs":[],"initcall":"false"}   // ×8
```

i.e. an **empty** scan. That explains the field symptom: you confirm "continue
adding unsecured", the scan runs, and `devices:[]` comes back every time — the
bulb you scanned was thrown away before the request. The loop is only 9 iterations
with no inter-poll delay, so the effective join window is short (~seconds).

**Work-around (bypass the UI):** drive the endpoint directly, putting the bulb's
identifier in `bulbs` yourself, with the Sengled bulb freshly reset into pairing
mode (power-toggle 10×, end ON):

```
POST /web/api/v1/device/req_update_command
{"req_command":"zigbee_scan_init","bulbs":["<decoded-QR-value-or-EUI64>"],"initcall":"true"}
then poll:
{"req_command":"zigbee_scan_status","bulbs":["<same>"],"initcall":"false"}   # watch .devices
```

Verify with `get_connected_light_count` / `connected_dev_info.pairedlights`.
(Enable Zigbee first if `zigbeeEnabled:false` — `toggle_zigbee`.) Whether the
coordinator admits it still depends on the firmware's manufacturer handling.

---

## 6. MUSIC / AMPLIFIER control

The hub's music surface is **amplifier config + SD-card library**, not
transport control. There is **no play/pause/next/track** command in the hub web
API — transport lives on the shower touchscreen / mobile app. What the hub
exposes:

| Command | Body | Effect |
|---|---|---|
| `update_amp_settings` | see below | Set source, per-channel volume / balance / bass / treble, speaker mode |
| `update_amp_setup` | same shape as above | Same payload, used during first-time amp setup |
| `update_radio` | `{"req_command":"update_radio"}` | Turn the amplifier's Bluetooth/radio ON (no payload; UI reloads after) |
| `re_scan_sdcard` | `{"req_command":"re_scan_sdcard"}` | Rescan the SD card for songs |
| `index_sdcard` | `{"req_command":"index_sdcard"}` | Re-index the SD music library |
| `re_scan` | `{"req_command":"re_scan"}` | Generic device rescan |

**`update_amp_settings` payload:**

```json
{"req_command":"update_amp_settings",
 "data":{
   "musicSource":"sdcard",          // "sdcard" | "radio"
   "name":"Kohler Amplifier",
   "pin":"0000",                     // amplifier's own pairing PIN
   "stereo":{"active":false,"volume":50,"balance":0,"bass":0,"treble":0},
   "mono":{"active":true,"volume":50,"bass":0,"treble":0}
 }}
```

- `musicSource`: `"sdcard" | "radio"`
- `volume` / `bass` / `treble` / `balance`: integer levels (UI sliders)
- `stereo.active` / `mono.active`: which speaker mode is engaged
- SD library state is read via `get_sdcard_state` → `{sdcardfound,songs}`.
- These are **amp configuration only** — no local play/pause/on-off. Audio is
  actually started by running a "Music Only(3)" / "SD music(4)" **favourite**,
  which is a **cloud-side** trigger (§4), not a local command.

---

## 7. HOME CONTROLLER (Control4) integration

The web UI's only Control4 knob is an enable toggle + system selector; the
dropdown offers **Control4** (the bundle also contains `RTI` / `eLan` strings, but
only `[{value:"Control4",text:"Control4"}]` is wired in).

| Command | Body | Effect |
|---|---|---|
| `save_home_automation` | `{"req_command":"save_home_automation","state":<bool>,"system":"Control4"}` | Enable/disable the integration + select the system (config flag only) |

Read-back: `GET get_home_automation_info` → `{"connected":<bool>,"state":<bool>,"system":"Control4"}`
(`connected` = a Control4 controller is currently talking to the hub). The hub
also stores a full record, exposed **read-only** in `gcs_system_profile` →
`homeautomation.control4.{controller_name, controller_ip, controller_mac,
driver_version, director_ip, director_version, common_name}`. The web UI never
*writes* these — the Control4 side registers them over its own channel (below).

### 7.1 Control4 does NOT use the `:80` REST API

Correction to an earlier assumption: the `:80` PIN/JWT REST API is **setup/config
only** (see Scope callout) and **cannot actuate** the shower — so Control4 cannot
be "just a REST client" of it. Control4 provides **local, real-time control**,
which this API can't do. That control travels over a **separate, certificate-
authenticated channel**, not `/web/api/v1/device/*`.

### 7.2 Hub service/port map (live-probed 2026-08-10)

| Port | Proto | Observed | Role |
|---|---|---|---|
| **80** | HTTP (Werkzeug/Flask) | web UI + `/web/api/v1/device/*` | setup/config/diagnostics API (this doc) |
| **443** | HTTPS (Werkzeug/Flask) | 404 on `/` and on the device-API path | a **different** Flask app (separate routes; provisioning/cloud-facing?) |
| **8080** | HTTPS | **500 on every path** without the right handshake | cert-gated **machine-to-machine** endpoint — prime suspect for the Control4 channel |
| 9000 | HTTP (localhost) | `http://127.0.0.1:9000/` | internal backend the `:80` app proxies to; not remotely reachable |

Both `:443` and `:8080` present a **Kohler-issued device cert**:
`CN=gcs-sious0103D`, issuer **"Kohler Company Issuing CA"** (`O=Kohler Co.`,
`ST=Wisconsin`), valid 2025→2035. That's Kohler's own PKI — the same infrastructure
that would issue a **client** cert to a Control4 controller for mutual TLS. The
uniform 500 on `:8080` regardless of path is consistent with a service that
rejects anything lacking the expected client cert / protocol.

### 7.3 Control4 driver = Lua (`.c4z`)

Control4 drivers are **Lua**, packaged as a **`.c4z`** file (a ZIP of `driver.xml`
+ Lua modules). The controller runs a Linux-based OS; a runtime called **Director**
loads drivers. The on-wire protocol to the hub is whatever the driver implements —
here, TLS to the hub (the `:8080`/`:443` cert channel), *not* the `:80` API.

### 7.4 Can Control4's commands be sifted / replicated without Control4?

- **By probing alone: no.** The integration channel is mutual-TLS behind Kohler
  PKI, and with no Control4 controller attached there is **no live traffic** to
  capture. Probing tops out at "a cert-locked M2M service exists here."
- **Authoritative route: read the `.c4z` driver.** Obtain the Kohler Anthem Plus
  Control4 driver (Control4 driver DB / third-party mirrors / extracted from a
  Control4 OS image) and read its Lua — it reveals the exact host, port, auth
  (client cert and/or PIN), endpoints, and command formats.
- **Replicating local control without Control4** would then require speaking that
  cert-authenticated protocol (and likely holding a Kohler-issued client cert) —
  materially harder than the `:80` API. The alternative for real control remains
  the **cloud Konnect API** (`HUB_API_REFERENCE.md`).

**Open items:** confirm `:8080` is the Control4 ingress (vs cloud/app); determine
whether it requires a client cert (mutual TLS) or just the device server cert;
obtain and decompile the `.c4z` to enumerate the actual command set.

---

## 8. Full command inventory (req_command values)

All `req_command` strings found in the bundle, grouped. **Bold = state-changing.**
Reads/settings-config omitted per focus, but listed for completeness.

- **Water/valve:** `water_test_start`, `water_test_stop`, `find_outlet`,
  `valve_calibration_start`, `valve_calibration_stop`, `valve_settings_calibration`,
  `update_valve`, `update_valve_settings`
- **Experiences/favourites:** `trigger_load_exp_click`, `add_experience`,
  `remove_experience`, `update_experiences`, `update_favorite`, `delete_favorite`,
  `remove_experience`
- **Lighting:** `update_lighting_settings`, `update_light`, `save_light_settings`,
  `identify_light_device`, `delete_light`
- **Music/amp:** `update_amp_settings`, `update_amp_setup`, `update_radio`,
  `re_scan_sdcard`, `index_sdcard`, `re_scan`
- **Home automation:** `save_home_automation`
- **LumiWave/steam:** `update_lumiwave_settings`, `update_steam_settings`,
  `steam_power_clean`, `trigger_load_exp_click`
- **Remote button:** `update_rmt_btn_action`, `remote_btn_start_pairing`,
  `remote_btn_stop_pairing`, `unpair_remote_button`
- **Zigbee:** `zigbee_scan_init`, `zigbee_scan_status`, `zigbee_scan_stop`,
  `toggle_zigbee`, `ble_on`
- **Device mgmt:** `remove_device`, `reset_device`, `identify_light_device`
- **Network/hub:** `wifi_profile_details` (`data:{ssid,psk}`), `dns_name_change`,
  `extend_ap_mode`, `increase_setup_timeout`, `date_time_set`, `hub_date_config_state`,
  `hub_config_init`, `update_hub_settings`, `user_selected_config`
- **Firmware:** `install_update_request`, `autoupdate_time`, `update_auto_toggle`,
  `acknowledge_updateerror`
- **Logging/diag:** `get_error_log`, `clear_error_log`, `user_selected_logging`
- **Showroom/hospitality:** `update_showroom_settings`, `update_hospitality_settings`
- **Auth/setup:** `login`, `change_user_pin`, `user_pin_generate`, `generate_pin`
- **Danger:** `factory_reset`

---

## 9. Security notes

- Plain **HTTP only** — no TLS; tokens, PINs (encrypted) and data cross the LAN in clear.
- The RSA public key is **static and shipped in the JS**, so the PIN scheme
  stops passive plaintext-PIN replay but not an attacker who can read the bundle
  and capture one login. JWT is short-lived, which limits token replay.
- `set_hub_datetime` / `hub_date_config_state` are reachable **without auth**.
- Runs on a **Flask dev server** (`Werkzeug/2.1.2`, Python 3.8.3).
- Data behind the token includes MACs (`<MAC_1>`, `<MAC_2>`),
  serials, SSID, neighbouring-WiFi scan, and the amplifier PIN (`0000`).

---

*Live-probed 2026-08-10 against hub fw 2.88. Only read/`GET` endpoints were
exercised during discovery; no control command in §4–§7 was fired.*
