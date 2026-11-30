"""Home Assistant constants for the Kohler Anthem Plus integration.

Protocol constants live in ``anthem_plus/const.py``. This module holds only what Home
Assistant itself needs: the domain, config-entry keys, and tuning.
"""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "kohler_anthem_plus"

# Zigbee Anthema's firmware releases, read for the Zigbee boards' Firmware update entity
# (``light_board/releases.py``, ``light_board/update.py``). One shared coordinator for the
# whole integration, stored at ``hass.data[RELEASES_KEY]`` — never under
# ``hass.data[DOMAIN]``, which the unload, services and diagnostics code read as "the
# accounts".
ZIGBEE_ANTHEMA_REPO = "frozenmartini/zigbee-anthema"
ZIGBEE_ANTHEMA_RELEASES_URL = (
    f"https://api.github.com/repos/{ZIGBEE_ANTHEMA_REPO}/releases/latest"
)
RELEASES_INTERVAL = timedelta(hours=6)
# Until the first answer (GitHub or the network not up when Home Assistant starts).
RELEASES_RETRY_INTERVAL = timedelta(minutes=15)
RELEASES_KEY = f"{DOMAIN}_zigbee_anthema_releases"
# How long the card says "installing" without the board reporting the new version: the
# first-start check's 10-minute Zigbee window plus a minute.
INSTALL_WAIT_SECONDS = 660

# Device display names. These also decide entity_id prefixes, because Home Assistant builds
# entity ids from the device name plus the entity name — so "Anthem Valve" + "Outlet 1"
# yields `binary_sensor.anthem_valve_outlet_1`.
#
# A second Anthem Plus controller on the account cannot also be called "Anthem Plus" — two
# devices with one name would hand the second one `_2` entity ids — so with several, each is
# suffixed with its Konnect name. See `coordinator.controller_names`.
DEVICE_NAME_VALVE = "Anthem Valve"
DEVICE_NAME_CONTROLLER = "Anthem Plus"

# The model string of the controller's device. The account's "Add Zigbee Anthema board"
# button (the author's ``_dev/`` package only) is offered only to an account with a device of
# this model, so the device and that check must read the same constant.
CONTROLLER_MODEL = "Anthem+ System Controller"

# The account entry's one subentry type: the "Add Zigbee Anthema board" button. It is
# information only and creates nothing; only the author's ``_dev/`` package offers it, and its
# page text stays in ``strings.json``.
SUBENTRY_ADD_BOARD = "zigbee_anthema_board"

# Where the button's two pictures are served (the author's ``_dev/`` package).
STATIC_URL = "/kohler_anthem_plus/static"

# ---------------------------------------------------------------------------
# Config-entry keys
# ---------------------------------------------------------------------------
# username comes from homeassistant.const.CONF_USERNAME.
CONF_REFRESH_TOKEN = "refresh_token"
CONF_TENANT_ID = "tenant_id"
CONF_VALVE_MODEL = "valve_model"
# The detected outlet split, e.g. [3, 3]. Stored alongside the SKU so an install that does
# not match a catalogue model still works, and so a later SKU rename cannot change topology.
CONF_ZONE_OUTLETS = "zone_outlets"
# Where that split came from: "valve" (an Anthem Valve's own settings), "controller" (an Anthem
# Plus controller's configuration) or "user" (the model chosen in the setup dialog). A string
# rather than a boolean because a valve's own split and a user's choice are both safe starting
# points for a valve and a controller's is not, and a third value costs nothing. The Anthem
# Valve and the Anthem Plus controller are separate systems (owner, 2026-11-30), so a valve
# never starts from a controller's split; see `starting_valve_model` in coordinator.py. Absent
# on entries saved before 1.0.0; rewritten on every setup and reauth.
CONF_ZONE_SOURCE = "zone_source"
ZONE_SOURCE_VALVE = "valve"
ZONE_SOURCE_CONTROLLER = "controller"
ZONE_SOURCE_USER = "user"
CONF_TEMPERATURE_UNIT = "temperature_unit"
CONF_WATER_UNITS = "water_units"
# The Azure IoT Hub identity this install registers as, generated once and then reused.
#
# Without this, every connect registered a fresh `uuid4()` identity — so each restart and
# each reconnect left another dead "phone" on the Kohler account. Reusing one identity also
# means any first-registration delay is paid once, ever, rather than on every connect.
#
# Stored per config entry, never global: two Home Assistant instances on one account must
# not share an identity or they would fight over the same MQTT client id.
CONF_MOBILE_DEVICE_ID = "mobile_device_id"
# Per-valve settings, keyed by the valve's device id, in both `entry.data` and
# `entry.options` — an account can carry several valves since 2026-09-08, and each has
# its own learned run times (data) and its own Endless Shower, Warmup Auto-Restore and
# remembered warm-up mode (options). The flat keys those used to be are migrated under
# here once, at setup, by `KohlerAnthemPlusCoordinator._migrate_valve_settings`.
# Reload-ignored in both lists for the same reason every one of those keys was.
CONF_VALVES = "valves"
# The "Water usage" switch, one per device, keyed by device id: `{device_id: {"daily": bool}}`
# (the key the daily switch always had). Reload-ignored: the switch writes it, and
# `water_usage.py` reads it live. See `WaterUsage`.
CONF_WATER_USAGE = "water_usage"

# ---------------------------------------------------------------------------
# Polling — deliberately none
# ---------------------------------------------------------------------------
# `None` disables the coordinator's interval entirely. This integration is push-driven:
# every state change arrives over MQTT, and REST is read on two **events** — setup, and each
# MQTT (re)connect — never on a clock.
#
# The reads cannot be dropped altogether, because **the broker replays nothing on connect**.
# Measured across 27 capture sessions: the first message after connecting is always a change
# event, never a state dump. Six sessions received nothing at all, and the longest silence
# was 11.9 hours. Without a read at connect, every restart would leave entities `unknown`
# until somebody next used the shower.
#
# `homeassistant.update_entity` still forces a refresh on demand — that is the manual path,
# and the only one.
SCAN_INTERVAL = None

# ---------------------------------------------------------------------------
# Shower switch
# ---------------------------------------------------------------------------
# Preset 1 is the stored template `switch.anthem_valve_shower` reads. The Anthem valve has no
# place of its own to keep its default outlets, so the setup wizard stores them — with the
# default temperature and flow — in preset 1, which every client hides and none runs as a
# preset: the touchscreen and Simple Start on the Konnect app's valve card read its valve words
# and send them as a plain valve write. The Shower switch does the same (`Valve.async_start_default_shower`):
# it never activates or writes preset 1, and only the outlets' `maximumRunTime` ends that
# shower. The preset's own `time` (1800 s, rewritten with every default change) is never used.
#
# Preset ids are fixed slots, not list positions, and the app hides preset 1 from its own
# list, so the id shown in the app is not this id. Adding a preset fills the lowest free slot
# (a new one became id 3, leaving 1 and 2 alone) and a deletion empties its slot in place
# without renumbering the rest (`docs/gcs/api.md`, "Preset ids are fixed slots").
SHOWER_ON_PRESET_ID = 1

# Presets never offered to the user as a choosable scene.
#
# Preset 1 is the valve's stored default-shower template and the Konnect app hides it from its
# own list, so surfacing it would show something the app does not. Its words are what
# `SHOWER_ON_PRESET_ID` above names for the Shower switch to read; it is never activated.
PRESET_HIDDEN_IDS: frozenset[int] = frozenset({1})

# ---------------------------------------------------------------------------
# The controller's own water state, published alongside the valve's
# ---------------------------------------------------------------------------
# **No longer temporary — do NOT set this back to False.** It went in as a debugging aid
# and became load-bearing on 2026-08-18.
#
# Normally nothing derived from `SHOWER_VALVE_STS` is published on an account that also has
# a valve: the controller does not observe a valve-driven session and reports `status: OFF`
# with an all-zero outlet array while water is running, so it would contradict the valve's
# own entities on the same dashboard.
#
# That contradiction turned out to be the information, not the noise. The two sources
# answer different questions — the valve "is water running", the controller "does this
# controller know about it" — and the second decides whether the controller's `stopall`,
# `valvecontrol OFF`, and 60-minute session ceiling apply at all. So the `ControllerOutlet`
# sensors are now the Anthem Plus device's reference for water, and
# `Controller.water_is_running` — which backs both controller switches — is defined to
# agree with them exactly.
#
# Turning this off would delete the rows the owner reads the controller's view from. The
# switches keep working (they read the controller's state, not the entities), but the
# evidence behind them becomes invisible.
EXPOSE_CONTROLLER_WATER_STATE = True

# ---------------------------------------------------------------------------
# REPORT LOG — the user's capture, keyed to the "Report Log" switch
# ---------------------------------------------------------------------------
# The one capture this integration ships: a switch on both device pages, one file per
# switch-on holding every raw MQTT message and both decision trails (cutoff, warm-up) on one
# clock, and a Home Assistant restart appends to the SAME file rather than starting a new
# one. See `anthem_plus/report_log.py` for the full semantics.
#
# Until 0.4.1 three always-on development captures shipped beside it, pinned on by
# constants here (ENABLE_RAW_MQTT_LOG, ENABLE_CUTOFF_DEBUG_LOG, ENABLE_WARMUP_DEBUG_LOG),
# writing to /config/kohler_anthem_plus_raw/ on every install. They were the author's own
# tooling and never belonged in a release; they now live in the author's gitignored `_dev/`
# package, and the trails they carried go into the Report Log instead (2026-09-10).
#
# The options key stores the active episode's name — its presence IS the switch state, so
# an episode survives restarts. It is in `RELOAD_IGNORED_OPTION_KEYS` for the same reason
# every switch-written key is: toggling a capture must not reload the entry and drop the
# very MQTT stream being captured.
CONF_REPORT_LOG_FILE = "report_log_file"

# Inside the integration folder, at the owner's decision (2026-08-22): reports sit with the
# integration they describe, reachable like any custom_components path. The accepted costs,
# documented in the README this capture writes beside its files: a HACS update or reinstall
# replaces the integration folder and deletes any reports still inside, and on the
# development install the directory is gitignored.
REPORT_LOG_DIR_NAME = "reports"
REPORT_LOG_MAX_BYTES = 8 * 1024 * 1024

# ---------------------------------------------------------------------------
# Run-time cutoff restart (option, default off)
# ---------------------------------------------------------------------------
# The valve shuts a **zone** off once it has been running for `maximumRunTime` — 900 s on the
# reference install now, 3600 s before it was reconfigured, reported per outlet in
# `READ_GCS_OUTLET_CONFIG_CFG` but timed per zone. With this option on, the integration
# re-opens the outlets that were running and the shower carries on.
#
# The per-zone part is not a detail: the timer starts when a zone begins flowing and does not
# reset when outlets change within it. Timing each outlet instead — which shipped until
# 2026-08-14 — misses every cutoff where somebody moved between shower heads. See
# `anthem_plus/runtime_cutoff.py`.
#
# **This defeats a manufacturer cutoff, and there is no resume limit.** Water will keep
# coming back for as long as somebody leaves it running, with no software or hardware stop
# behind it — the hardware stop is the thing being overridden. That is the owner's stated
# choice, made after the trade-off was put to them explicitly; it is not an oversight to
# "fix". Leave it default-off, keep every restart logged at WARNING, and do not extend it to
# fire on anything other than a positive run-time match.
CONF_RESTART_ON_RUNTIME_CUTOFF = "restart_on_runtime_cutoff"


# Learned per-outlet `maximumRunTime`, persisted so the cutoff feature is armed from the first
# second after a restart rather than waiting on an unprompted announcement.
#
# ⚠️ **Corrected 2026-08-17.** This comment used to say the value was "otherwise unobtainable on
# demand" because every `gcs-outlet-config`-style REST path 404s. Those paths really do 404, but
# the data was reachable all along: **`gcsadvancestate` carries
# `setting.valveSettings[].outletConfigurations[]`**, and this integration already calls that
# endpoint — `topology.py` reads `noOfOutlets` from the very same response. Verified live.
#
# Persisting is still worth it (one fewer REST round trip on the hot path), but the "blind
# window" that justified it is not the constraint it was believed to be. Reading it at setup
# was done on 2026-08-17 and runs on every reseed since — `_async_seed_state` reads
# `gcsadvancestate` and feeds `_learn_run_times`, so the window is closed and this
# persistence is now the belt to that suspender (it still arms the feature during the
# seconds before the first seed completes, and across a seed that fails).
#
# Without persistence the cutoff feature is inert after every restart until the valve happens
# to announce again, which can be a long wait and gives no sign of why nothing is happening.
# The value is installation configuration and does not drift, so remembering it is safe; a
# fresh announcement always overwrites what is stored.
CONF_OUTLET_RUN_TIMES = "outlet_run_times"

# ---------------------------------------------------------------------------
# Endless Shower — the messages the owner actually reads
# ---------------------------------------------------------------------------
# Written for someone standing in a bathroom, not for whoever wrote the integration. The
# feature is called **Endless Shower** everywhere the owner can see it; `maximumRunTime`,
# `restart_on_runtime_cutoff` and the zone/outlet split are internal and stay out of these.
#
# The one setting a user can act on is **Max Shower Duration** in the Kohler Konnect app, so
# every "it is not working" message points at exactly that and nothing else.
#
# Shared between the startup log in `coordinator.py` and the switch-on log in `switch.py`, so
# the two cannot drift into saying different things about the same state.

# Nothing to work with: no outlet has reported a duration, or only some have. Also used when
# a cutoff fires but no outlet snapshot exists to restore.
# ⚠️ **Reworded 2026-08-17 and it must stay this way.** This used to read "please reconfigure
# 'Max Shower Duration' in the Kohler Konnect app" — advice that existed only because the limit
# arrived over MQTT unprompted, so changing the app setting was the one way to provoke an
# announcement. The integration now reads it over REST at setup (`gcsadvancestate`), so that
# instruction is obsolete: this state is transient and self-healing, not something the owner
# should be sent to the app to fix.
ENDLESS_SHOWER_NOT_SET_UP = (
    "Endless Shower is ON but the shower time limit has not been read from the valve yet, so "
    "nothing will be restarted. It arms itself automatically as soon as the valve reports it."
)

# Armed. %s is the duration in whole minutes, from `describe_duration`.
ENDLESS_SHOWER_ON = (
    "Endless Shower is ON. Your shower will restart automatically every %s minutes, when "
    "'Max Shower Duration' is reached."
)

# `ENDLESS_SHOWER_MATCH_DURATIONS` stood here until 2026-08-22 — an unconditional "set the
# controller's Max Shower Duration to the SAME value" warning, printed at every start and
# every toggle of any dual-product install. Removed on the owner's decision: this integration
# cannot know whether the durations actually differ (the hub's number is local-API-only, and
# storing the hub PIN was ruled out), so the nag fired regardless. The advice itself still
# holds — the valve fires marginally early, the controller marginally late, so equal
# durations mean the valve's restorable `0x40` always wins — and the mismatch warning that
# remains is evidence-based: `runtime_cutoff.py` journals a minute-boundary stop that shows the
# controller preempting the valve, and a sweep past the valve's limit, but warns on neither (the
# preemption warning was removed 2026-11-24, owner's decision). The one WARNING left there is a
# 0x00 stop that matches an announced limit.

# A cutoff was caught and the shower put back. %s is the local time it was cut off.
ENDLESS_SHOWER_RESTARTED = "Max Shower Duration reached at %s. Restarted the shower."

# Defensive only. A cutoff cannot normally fire without a mask to restore: the detector sets
# its start time and its last-running mask on the same update, and `forget()` clears both
# together, so "timed a zone" and "knows what was in it" cannot come apart. It has never
# fired — all seven restores in the capture corpus had a mask.
#
# ⚠️ **This is NOT the "Home Assistant restarted mid-shower" case.** That one produces no log
# at all, and cannot: the clock restarts with the process, so at the valve's real cut-off the
# measured duration falls short of the limit, nothing matches, and no cutoff is detected. The
# shower simply ends. Deliberate — see `ZoneCutoffDetector`, which would rather miss a cutoff
# than reopen a valve on a duration it did not actually measure.
#
# Says nothing about zones: the owner has no use for the zone number, and the cutoff debug
# log carries it for anyone investigating. Logged once per affected zone, so two lines mean
# two zones.
# Repairs card shown while Endless Shower is on but cannot act. A log line states this once,
# at startup, and then scrolls away — it can never answer "is it still broken?", which is the
# only question the owner actually has. A repair is the opposite: it appears when the
# condition becomes true, persists while it stays true, and removes itself when the valve
# finally reports a duration. Nobody has to dismiss it.
#
# Doubles as the `translation_key`, so the text lives in `strings.json` under `issues`.
ISSUE_NOT_SET_UP = "endless_shower_not_set_up"

# Repairs card offering to delete the folder the always-on development capture wrote on
# every install before 0.4.1. Raised at setup when the folder exists and this integration
# no longer writes it; fixable — the flow deletes it, and only if every file in it is one
# of ours. Never raised where the author's `_dev/` package is installed, since that is the
# one place the folder is still live. Doubles as the `translation_key`.
ISSUE_OLD_CAPTURE_FOLDER = "old_capture_folder"
OLD_CAPTURE_DIR = "kohler_anthem_plus_raw"

# Repairs card for a Zigbee board whose light group on the Kohler hub does not follow it: the
# board changed its own light and the hub's LIGHT_STS for that group did not follow within the
# window, twice in a row (light_board/following.py). Not fixable from HA; it clears by itself
# at the next change the hub follows. Doubles as the `translation_key`.
ISSUE_HUB_NOT_FOLLOWING = "hub_not_following"
# How long the hub's LIGHT_STS has to show the board's change: 20 s for On, 7 s for Off (owner,
# 2026-10-23). The hub holds a reported On for about 16-19 s (it has reached 44.6 s) and shows
# an Off in 1-5 s (7.9 s at most). The reading must arrive inside the window; its blip stand
# (below) may finish after it, so the window's timer ends FOLLOW_BLIP_SECONDS later.
FOLLOW_WINDOW_ON_SECONDS = 20
FOLLOW_WINDOW_OFF_SECONDS = 7
# Twice in a row: a followed change resets the count, so a single slow hold never raises
# the card; two consecutive misses is a group the board is not alone in.
FOLLOW_MISSES_TO_RAISE = 2
# How long a reading must stand before it counts, so the hub's stop-all blip is not taken for
# a follow. Equal to blip_hold.BLIP_HOLD_SECONDS; repeated here because this module imports
# nothing and blip_hold imports Home Assistant (a probe holds the two equal).
FOLLOW_BLIP_SECONDS = 1.0

ENDLESS_SHOWER_NOTHING_TO_RESTORE = (
    "Endless Shower could not restart the shower, because Home Assistant has no record of "
    "what was running."
)

# ---------------------------------------------------------------------------
# What a config-entry change has to be before it is worth a reload
# ---------------------------------------------------------------------------
# Read by `_async_update_listener` in `__init__.py`; the mechanism is in
# `anthem_plus/entry_reload.py`, which also explains why the comparison needs a snapshot.
#
# Keys the running integration writes to its OWN entry. A change to one of them is
# bookkeeping, not configuration, and must never cause a reload:
#
# * `CONF_REFRESH_TOKEN` — B2C rotates it on every refresh and invalidates the previous one,
#   so the newest has to be persisted immediately or a restart comes up unauthenticated.
#   That makes it the most frequently written key here, and reloading on it would flap every
#   entity and drop MQTT for nothing.
# * `CONF_OUTLET_RUN_TIMES` — written whenever the valve announces a `maximumRunTime`, which
#   it does unprompted and **can do mid-shower**. A reload builds a new coordinator with a
#   fresh `ZoneCutoffDetector`, so every zone clock restarts at zero while the valve's own
#   timer keeps running: the exact mechanism by which a run-time cutoff gets missed. This
#   exclusion matters more than the comparison it is part of.
# * `CONF_MOBILE_DEVICE_ID` — generated once on first connect, then reused forever.
RELOAD_IGNORED_DATA_KEYS = frozenset(
    {CONF_REFRESH_TOKEN, CONF_OUTLET_RUN_TIMES, CONF_MOBILE_DEVICE_ID, CONF_VALVES, "controller_ports"}
)

# `RELOAD_IGNORED_OPTION_KEYS` is defined further down, after the warmup constants it
# names — see the Warmup auto-restore section.

# ---------------------------------------------------------------------------
# REMOVED 2026-08-15 — valve reboot counter, controller ping, outage counter
# ---------------------------------------------------------------------------
# `CONF_GCS_REBOOT_COUNT` / `CONF_GCS_REBOOT_LAST` / `CONF_HUB_LOCAL_HOST` /
# `CONF_HUB_OUTAGE_COUNT` / `CONF_HUB_OUTAGE_LAST` / `CONF_HUB_OUTAGE_LAST_SECONDS` /
# `HUB_LOCAL_POLL_SECONDS` all lived here, alongside `anthem_plus/hub_local.py`.
#
# They existed to diagnose the valve reboot fault, and that investigation is closed: the
# cause was a failing Moes smart outlet, not the Kohler hardware. With both devices moved
# off it, the counters had no remaining question to answer — and the probe was the
# integration's **only** polling loop in an otherwise push-only design, at 1 Hz against the
# controller.
#
# Stale keys may remain in the config entry on installations that ran the old code; they are
# ignored. `_async_purge_removed_diagnostics` in `__init__.py` strips them on load.
# ---------------------------------------------------------------------------
# Temperature slider bounds (Home Assistant side only)
# ---------------------------------------------------------------------------
# What the temperature sliders offer. **These are a UI gate, not a device limit.** The valve
# accepts far more — 0 °C is a real setting meaning "full cold", and the app's own ceiling is
# 48.8 °C — and `valve_hex.py` still encodes the whole range, so a preset, the touchscreen,
# or `send_valve_hex` can still put the valve outside these bounds.
#
# Narrowed to the range people actually shower in, because a slider spanning 32-119 °F makes
# every useful degree a pixel wide. 113 °F is also exactly the `maximumOutletTemperature` the
# valve reports for every outlet (450 tenths °C), so the top of the slider matches the
# hardware's own ceiling.
#
# **80 °F is a deliberate floor, not the device's.** The valve reports
# `minimumOutletTemperature` 150 tenths °C (59 °F) and the encoder goes to 0 °C ("full cold").
# Ice Shower does not need any of that range from here — it runs as a HUB *experience*
# (`ICE_SHOWER_EXP_SNAPSHOT`), not as a zone setpoint — so 80 °F costs nothing real while
# keeping the useful part of the slider legible.
#
# **113 °F is also a ceiling we will not raise**, even on a system that reports a higher
# `maximumOutletTemperature`. Owner's decision, 2026-09-15: nothing ships that offers above
# 113 °F. Tracking the device *downwards* was considered and dropped — see below.
#
# ✅ **The valve enforces its own limit, so this is presentation, not protection** — verified
# 2026-09-15 by sending 115 °F on both zones and watching the valve echo 113 °F on both
# (`docs/gcs/api.md` §1c). An owner who sets a limit below 113 cannot be made to exceed it by
# anything this integration sends; their slider simply snaps back to what the valve allowed,
# because the entity reads the echoed word. That is why the slider is NOT bounded by
# `maximumOutletTemperature`: it would be polish, not safety.
#
# Stated in Fahrenheit and converted for a Celsius account — the reverse would make these
# unrecognisable to anyone checking them against the shower.
#
# Consequence to keep in mind: if the wall panel sets a temperature below the minimum, the
# entity still *reports* it, but the slider cannot represent it accurately.
UI_TEMPERATURE_MIN_F = 80
UI_TEMPERATURE_MAX_F = 113

# ---------------------------------------------------------------------------
# Flow
# ---------------------------------------------------------------------------
# What flow Home Assistant writes when a command does not name one — which is every command
# it can currently issue, since the flow entities were removed (see `docs/gcs/api.md`).
#
# **This must not be "whatever the valve currently holds".** It used to be, and that quietly
# handed control of every HA write to the touchscreen: opening an outlet from Home Assistant
# re-sent the last flow the wall panel wrote. Measured over 1,346 captured valve words, 419 —
# **31%** — were below 100%, the lowest at **8%**. So roughly a third of the time, turning on
# a shower from Home Assistant would have produced a trickle, with nothing in the UI to
# explain why or to fix it.
#
# 100% is the only defensible default: it is what the Konnect app pins favourites to, and it
# is the one value a user who has no flow control cannot be surprised by.
DEFAULT_FLOW_PERCENT = 100.0

# ---------------------------------------------------------------------------
# Warmup dropdown labels
# ---------------------------------------------------------------------------
# The device's mode strings are camel-case protocol values and make a poor dropdown, so each
# gets a display label here.
#
# ⚠️ **These are Home Assistant's labels, not the Konnect app's.** They tracked the app's
# wording until 2026-08-21, when the owner renamed them: `All Outlets` took a capital O, and
# `Selected outlets` became **`Started Outlets`**, which describes what the mode does here
# rather than echoing the phone. So the dropdown and the app now read differently for that
# mode — deliberately. Only the labels moved; the protocol values, the write path and which
# modes are offered are all unchanged.
#
# The two legacy delayed-start modes get labels too, but they are never *offered* — they are
# only added to the dropdown when the valve is already holding one, so the entity can report
# the truth instead of blanking. Their labels follow the same wording, so the dropdown stays
# internally consistent if one ever appears. See `select.py`.
WARMUP_LABELS = {
    "warmUpDisabled": "Off",
    "warmUpAllOutletsWithNoStartDelay": "All Outlets",
    "warmUpSelectedOutletsWithNoStartDelay": "Started Outlets",
    "warmUpAllOutlets": "All Outlets (delayed start)",
    "warmUpSelectedOutlets": "Started Outlets (delayed start)",
}

# ---------------------------------------------------------------------------
# Services
# ---------------------------------------------------------------------------
# **One service, and this is the whole list.** Everything else this integration does is an
# entity — a switch, a select, a number — because an entity shows state as well as accepting
# a command, and a service only accepts one.
#
# Twelve more names lived here until 2026-08-20: `set_outlets`, `start_preset`,
# `activate_favorite`, `stop_all`, `set_warmup` and their `ATTR_*` fields. **None was ever
# registered** — they were scaffolding for a service-shaped design that entities replaced,
# and the two warmup ones additionally described an older Konnect build. A constant nothing
# reads is a claim that something exists; these claimed five services that did not.
# `tests/test_warmup_select.py` fails if the warmup pair reappears.
SERVICE_SEND_VALVE_HEX = "send_valve_hex"
# The form-driven sibling: outlets, temperature and an optional flow as typed fields, sent as
# ONE complete write. Added 2026-09-06 after GitHub issue #1 showed that every UI-built
# automation ends up as two valve commands back to back, which the valve cannot take.
SERVICE_CUSTOM_SHOWER = "custom_shower"

# ---------------------------------------------------------------------------
# Warmup auto-restore
# ---------------------------------------------------------------------------
# The Anthem Plus hub sets the valve's warmup mode back to `warmUpDisabled` on every
# signed-in use of its web UI — a constant in the hub's login/UI routine, solved 2026-08-21
# after reproducing it live six times in a day (`docs/gcs/api.md` §3h). It cannot be
# prevented from outside the hub's firmware, so this feature is the standing mitigation:
# it puts the mode back, once, a minute later.
CONF_WARMUP_AUTO_RESTORE = "warmup_auto_restore"

# The last *enabled* mode seen on the valve, persisted so a restore reinstates what was
# actually in force rather than a default. Without it there is nothing to restore to, and
# guessing "all outlets" would silently change a fixture set to "selected outlets".
CONF_LAST_WARMUP_MODE = "last_warmup_mode"


# Options the coordinator reads live from `entry.options` on every access instead of caching,
# so they already take effect the moment they are saved and a reload would be pure cost.
#
# Anything NOT listed here reloads. An option added later therefore works by default, and
# only an option proven to be read live gets added to this set — a decision someone has to
# write down rather than inherit by accident.
#
# ⚠️ **That default is safe but not free, and the warmup pair paid for it.** Both were read
# live from the first line they existed — `warmup_auto_restore`'s own docstring says "read
# live from the entry options, *like `restart_on_runtime_cutoff`*, so the switch takes effect
# immediately" — but neither was ever added here. So until 2026-08-21:
#
# * **Toggling the auto-restore switch reloaded the whole entry.** It writes
#   `CONF_WARMUP_AUTO_RESTORE`, which fell through to a reload.
# * **Choosing a warmup mode did too**, one beat later: a confirmed write calls
#   `_remember_warmup_mode`, which persists `CONF_LAST_WARMUP_MODE`.
#
# Either way every entity flapped to `unavailable` for several seconds and the MQTT stream
# was dropped and re-warmed — the exact cost `_async_update_listener` exists to avoid, paid
# on two of the integration's own controls. Reported by the owner, who saw the integration go
# unavailable every time they touched either one.
#
# `CONF_LAST_WARMUP_MODE` is written by the integration itself rather than by a user, and
# `_async_seed_state` now writes it during setup, so leaving it out also meant a reload
# chasing its own tail on the first start after the mode changed while Home Assistant was
# down.
RELOAD_IGNORED_OPTION_KEYS = frozenset(
    {
        CONF_RESTART_ON_RUNTIME_CUTOFF,
        CONF_WARMUP_AUTO_RESTORE,
        CONF_LAST_WARMUP_MODE,
        CONF_REPORT_LOG_FILE,
        CONF_VALVES,
        CONF_WATER_USAGE,
    }
)

# One minute, as asked for. Long enough that a re-sync burst has finished writing before we
# write back — restoring into the middle of one would just be overwritten again.
WARMUP_AUTO_RESTORE_DELAY_SECONDS = 60.0

# A disable *we* caused, from the dropdown, must never be undone by this — otherwise choosing
# `Off` becomes impossible. Our own writes are recorded and any matching disable inside this
# window is ignored. Generous because the device echo itself takes ~3.4 s.
WARMUP_SELF_WRITE_GRACE_SECONDS = 30.0

# If the mode is disabled again immediately after each restore, something is actively fighting
# us and a restore loop would hammer Kohler's API forever. Stop after this many consecutive
# restores that failed to stick, and say so.
WARMUP_AUTO_RESTORE_MAX_CONSECUTIVE = 5

# A restore that stayed put for this long counts as successful, and resets the counter above.
WARMUP_AUTO_RESTORE_SETTLED_SECONDS = 900.0

WARMUP_AUTO_RESTORE_ON = (
    "Warmup Auto-Restore is ON. If something sets the Anthem valve's warmup mode to Off, "
    "Home Assistant will set it back to %s after %.0f seconds. Turning warmup off from the "
    "Warmup dropdown is not affected — only changes this integration did not make."
)

WARMUP_AUTO_RESTORE_NO_TARGET = (
    "Warmup Auto-Restore is ON but no enabled warmup mode has been seen yet, so there is "
    "nothing to restore to. Pick a mode on the Warmup dropdown and it will be remembered."
)

WARMUP_AUTO_RESTORE_GIVING_UP = (
    "Warmup Auto-Restore has put the mode back %d times and it keeps being disabled again. "
    "Something on the system is actively rewriting it, and retrying is not fixing that — "
    "stopping until the mode stays enabled or Home Assistant restarts. See "
    "docs/gcs/api.md section 3e."
)

# ---------------------------------------------------------------------------
# Warmup journal — the windows a disable record carries
# ---------------------------------------------------------------------------
# The journal itself is a decision trail: it goes into the Report Log while that switch is
# on, and into the author's development capture on one machine (see the REPORT LOG section).
# Built to catch what kept disabling warmup; that question is solved (`docs/gcs/api.md` §3h
# — the hub's web UI), and the trail stays as the watchdog: it verifies every auto-restore
# end to end and would be the first thing to notice a different writer.
#
# How much wire traffic to carry in a disable record, either side of the event.
#
# 120 s back and 45 s forward, chosen from what the four known disables actually look like:
# the config re-sync burst around them (outlet configs, presets, experience snapshots) runs
# for roughly a minute beforehand, and `SYSTEM_STS: SYSTEM_READY` — the most distinctive
# marker — landed 7 to 9 s AFTER the disable in the two clearest cases. A window that only
# looked backwards would miss the strongest signal there is.
#
# ⚠️ **The forward window must stay shorter than WARMUP_AUTO_RESTORE_DELAY_SECONDS**, and
# `test_warmup_journal.py` fails if it does not. Both were 60 s when first written, which put
# the close of the evidence window at the exact instant auto-restore writes to the valve —
# so whether our own traffic landed inside the evidence depended on which coroutine the loop
# happened to run first. 45 s ends the window a clear 15 s before any intervention, which
# costs nothing: the marker being hunted arrives within 10 s.
WARMUP_CONTEXT_BEFORE_SECONDS = 120.0
WARMUP_CONTEXT_AFTER_SECONDS = 45.0

# Cap on the rolling buffer of recent messages, so a chatty hour cannot grow it without bound.
WARMUP_CONTEXT_MAX_MESSAGES = 400

# ---------------------------------------------------------------------------
# Warmup write confirmation
# ---------------------------------------------------------------------------
# How long to wait, cumulatively, before treating a read-back that disagrees with the write
# as a real failure rather than lag.
#
# Measured live 2026-08-20 against this valve: a POST accepted at 08:01:34 still read back
# the OLD mode at t+0 and the new one by t+3, with the valve's own MQTT echo at +3.42 s. An
# immediate single read therefore reports a false mismatch every time. Three attempts spanning
# 6 s clears that with margin while keeping the service call short enough for a UI action.
WARMUP_READBACK_DELAYS = (0.0, 2.0, 4.0)

# How long to wait before asking `gcs-state` again when the seed's read came back with no
# `warmUpState.warmUp` at all, and therefore how many extra reads that costs. Walked only on
# a seed that did not answer, so a normal start pays none of it.
#
# Owner's values, 2026-09-15: **+60 s and +300 s**, a six-minute window rather than the
# seconds a readback uses. The distinction matters — `WARMUP_READBACK_DELAYS` above chases an
# echo of *our own* write and knows one is coming, while this waits on a cloud that answered
# nothing and may be mid-outage. The one observation (§3j) sat unknown for 20 minutes and only
# ended by hand, so a retry that gives up in seconds would likely have missed it too.
#
# ⚠️ **These delays are why the re-read is a background task.** At this length it cannot run
# inside `async_seed`: `async_setup_entry` would not return for six minutes and the entry
# would sit in "setting up". See `Valve._schedule_warmup_reread`.
WARMUP_SEED_RETRY_DELAYS = (60.0, 300.0)

# How long to wait before each re-read of the GCS presets after the setup `gcs-preset` read
# failed. Preset 1's stored words are what the Shower switch sends (`SHOWER_ON_PRESET_ID`),
# so a failed read leaves the switch "not ready" until a push or a reconnect brings them.
# The warm-up walk's own delays (owner, 2026-10-19), and a background task for the same
# reason: see `Valve._schedule_preset_reread`.
PRESET_SEED_RETRY_DELAYS = (60.0, 300.0)

WARMUP_MODE_STILL_UNKNOWN = (
    "The Anthem valve did not report a warmup mode on any read at startup. The Warmup Mode "
    "control will stay unknown until the valve announces one. Auto-restore cannot act until "
    "then, because it has no mode to restore."
)

# ---------------------------------------------------------------------------
# CLOUD CONNECTION WATCH — is the valve still reachable by Kohler's cloud?
# ---------------------------------------------------------------------------
# Full explanation and the measurements behind every number here: `cloud_watch.py`.
#
#     grep -rn "CLOUD CONNECTION WATCH" custom_components/kohler_anthem_plus/
#
# The problem this exists for: the GCS valve drops off Kohler's cloud on its own and only
# returns on a power cycle. MQTT cannot report it — everything on that stream is published
# *by* the valve, so a disconnect is silence, and silence is indistinguishable from idle.
# Measured over a 19-day corpus: the longest silence provably benign is **12 h 02 m**, and
# the one real outage was **12 h 22 m**. No silence threshold separates them, which is why
# neither of the triggers below alerts on silence — they only decide when to *ask*.

# How close a GCS message has to be to a HUB `SHOWER_VALVE_STS` for the pair to count as
# confirmed. Both directions, so a valve message just before or just after the controller's
# report pairs it.
#
# 60 s, not 5 s. Measured across the 19-day corpus: at ±5 s there are 23 unpaired controller
# reports (3.9 %), nearly all ordinary controller lag; at ±60 s there are **4**, and **3 of
# those are the 2026-08-26 outage**. The controller normally trails the valve by 0.3–2 s, but
# a documented restore once went **176.77 s** with no valve message at all — which is why the
# rule additionally requires a zone to be ON rather than trusting timing alone.
CLOUD_CHECK_PAIR_WINDOW_SECONDS = 60.0

# Minimum spacing between REST reads, whichever trigger asks for one.
#
# The point is that a shower produces a burst of `SHOWER_VALVE_STS` — 437 zone-ON reports in
# 13 days, clustered — and an unreachable valve would make every one of them fire. One read
# per half hour is enough to answer "is it gone", since the failure lasts hours and is only
# cleared by a human at the wall.
CLOUD_CHECK_COOLDOWN_SECONDS = 1800.0

# How long the valve may be silent before we ask the cloud about it directly.
#
# ⚠️ **This is not a silence alarm and must never become one.** 3 h of quiet is completely
# normal — the corpus holds 12 h idles that were provably fine. It is the interval after
# which the *question* is worth one HTTP GET, and `connectionState` answers it definitively,
# so a "false" trigger costs one request and reports Connected.
CLOUD_CHECK_QUIET_SECONDS = 3 * 60 * 60.0

# The longest our MQTT stream may have been down, in total, since the valve's last complete
# state for that state to be kept when Kohler's cloud answers with a blank valve record.
# A valve message sent while the stream was down is lost, so this bounds what can have been
# missed. Owner's decision, 2026-10-31: 10 minutes (first written as 60 s, which the owner
# judged too short) — see `Valve._blank_record_kept_zones`.
BLANK_RECORD_MAX_STREAM_GAP_SECONDS = 600.0

# The longest the valve itself can have been off Kohler's cloud: the blank record must have
# been made within this long of the last complete state we held. A change at the valve while
# it was off the cloud never reaches us, however healthy our own stream was. 2026-10-31:
# 5.5 minutes (complete state 05:34:34 PDT, record made 05:40:09).
BLANK_RECORD_MAX_VALVE_GAP_SECONDS = 600.0

# How long "Valve Reachable Online" reads a bare `Connected` after the valve was last heard
# from; after that it reads `Connected, last checked <time>`. Owner's decision, 2026-10-31:
# the verdict comes from three-hourly checks when the valve is quiet, so a plain `Connected`
# hours later claimed more than anyone had seen. See `sensor.reachability_text`.
REACHABILITY_FRESH_SECONDS = 60 * 60.0


# The reachability entities' unique ids, in one place: the 3-hour quiet check looks them up in
# the entity registry (`KohlerAnthemPlusCoordinator.reachability_sensor_enabled`), and a
# mismatch there fails silently — a missing row counts as enabled.
def valve_reachability_unique_id(device_id: str) -> str:
    """The valve's "Valve Reachable Online" text sensor."""
    return f"{device_id}_reachable_online"


def cloud_connection_unique_id(device_id: str) -> str:
    """The controller's "System Controller Reachable" binary sensor, and the valve's retired one."""
    return f"{device_id}_cloud_connection"


# Endless Shower's zone clocks, saved so a Home Assistant restart mid-shower does not lose
# them — see "Carrying a zone's clock across a Home Assistant restart" in
# `anthem_plus/runtime_cutoff.py`. One small file per config entry in `.storage`, written a
# few seconds after a clock starts, changes or stops (and at shutdown), and deleted with
# the entry.
ZONE_CLOCK_STORE_VERSION = 1
ZONE_CLOCK_SAVE_DELAY_SECONDS = 5.0

# ---------------------------------------------------------------------------
# Water usage — the opt-in "Water usage" switch, one per device (`water_usage.py`)
# ---------------------------------------------------------------------------
# Each device's saved water unit, one small file per config entry in `.storage`, deleted with
# the entry. The statistics themselves are in the recorder.
WATER_USAGE_STORE_VERSION = 1
# One retry after a read that failed, then nothing until the next 00:05 UTC read.
WATER_USAGE_RETRY_SECONDS = 300.0
# The daily read, UTC: five minutes after the day closes, so a shower ending at 23:59 has
# reached Kohler's history.
WATER_USAGE_DAILY_HOUR = 0
WATER_USAGE_DAILY_MINUTE = 5
# The first turn-on imports the whole history: one month read from here to today finds the first
# month with water (owner, 2026-11-02: "Jan 2022 is the earliest we will read"). The Anthem
# valve launched in 2022; a 59-month read from here was accepted 2026-11-01.
WATER_USAGE_IMPORT_FROM = "2022-01-01"
# Days per `Interval=Day` request when importing or catching up. On 2026-11-02 Kohler answered
# 1,767 days (2022-01-01 to that day, the longest import the read from WATER_USAGE_IMPORT_FROM
# can ask for) in one reply for both the valve and the controller, in under 2 s. Chunks are 1,750
# days, so an account going back to 2022-01-01 now needs two requests for its first import (that
# span passed 1,750 days in mid-October 2026). (Was 120, from 124 days accepted on 2026-11-01.)
WATER_USAGE_CHUNK_DAYS = 1750
# Each read re-checks this many days up to the statistic's newest row against Kohler's reply and
# writes again, with every row after it, a day Kohler now reports differently (owner,
# 2026-11-21: "We need to add the safe guard", "Yes, 7 days"). The request starts there, so a
# normal 00:05 read asks for 9 days in one request instead of 2.
WATER_USAGE_RECHECK_DAYS = 7
# The shower time statistic (`…:shower_time_daily_<device>`, minutes from `onDuration`) is off:
# the switch writes water only. Owner, 2026-11-02: "I don't want to create time statistic
# without having proper place to show like water consumption." The code is kept; True brings
# it back, ids and names unchanged.
WATER_USAGE_SHOWER_TIME = False
