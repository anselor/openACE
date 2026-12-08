# openACE command reference

What openACE registers on the printer, what each command is for, whether it overlaps a standard
command, and whether a slicer (OrcaSlicer) ever needs to emit it. The source is the `_register(...)`
calls in `klipper/extras/openace.py`; this page was last checked against them on 2026-11-28.

Every public command also appears as a macro button in Fluidd and Mainsail. Names that start with an
underscore are internal and get no button.

Numbering: command arguments are the real 0-based values (`SLOT=0` is the first slot, `TOOL=0` is
`T0`, `h0` is the first head). Messages openACE prints for a person count from 1 ("Slot 1", "Head 1").

A screen client reads four separate status objects (`openace_ui`, `openace_progress`, `openace_dryer`,
`openace_editor`). Those are specified in
[contracts/openace-status-v1/README.md](contracts/openace-status-v1/README.md), not here.

Legend for "Slicer": **yes** = emitted by the slicer or its start G-code; **reads** = the slicer reads the
data openACE publishes, no command; **no** = operator, front-end or recovery use only.

## Print-time surface (what a print actually touches)

| Command | Purpose | Standard overlap | Slicer |
|---|---|---|---|
| `T<n>` (T0..T31) | Select virtual tool n: head change + filament change as needed. openACE owns these when `own_tool_commands` allows; the vendor's handlers are preserved as `_OPENACE_VENDOR_T<n>` (registered at startup for each head the vendor had a handler for). | The standard tool command. | **yes** (every tool change) |
| `SDCARD_PRINT_FILE ... OPENACE_MAP="[[s,v],...]"` | The ONLY per-print routing map (spec section 3, decision 2026-09-13): pairs of sliced tool s to openACE virtual tool v, validated and frozen at start. A parameter of the print-start command, so it comes from whatever starts the print (front end, screen client, slicer's Moonraker call), never from inside the file. Nobody sends it on the ZR-Ultra today. | none | **yes, by the print starter** (not the G-code) |
| Vendor start macro (`START_PRINT` on the ZR-Ultra; adapter-declared `VENDOR_START_MACROS`) | Wrapped as a BOUNDARY: a selection refused inside it unwinds the rest of the macro (no heating/purge on a wrong or cold head), pauses the print (native pause first, then the vendor PAUSE) and records the macro's own arguments; `RESUME` re-runs the macro whole (`START_MACRO_RESTARTABLE`), refreshes the pause states at the position it finished in, then runs the vendor RESUME. A repeat failure stays paused. Cleared with the job. | Vendor macro, wrapped not replaced. | no |
| Job-submission preflight | On `SDCARD_PRINT_FILE` (and again at `M24`): every tool the job can reach (the OPENACE_MAP pairs, the file's `INITIAL_TOOL` and `T<n>` lines in its first 1 MB, resolved through the frozen map) is checked without moving: unit connected, slot positively present, sensor and macros present, no unresolved stop, temperature known, departing-filament unload prerequisites. Any problem refuses the start in one message; the response says which tools were checked and what could not be. | none | no (automatic) |
| `PAUSE` / `RESUME` / `CANCEL_PRINT` | Standard; openACE wraps RESUME (reconnect, recover, re-select, then vendor RESUME) and CANCEL_PRINT (drop job). After a load that failed every attempt, RESUME starts the attempts again. | Standard commands, wrapped not replaced. | no (standard flow) |
| Spool runout | Automatic. When the ACE slot feeding the printing head runs out, the print carries on with what is left in the tube. When the tail reaches the head and the printer pauses, openACE purges `runout_purge_mm` (default 100 mm) to clear it. Then one of three things happens: the same slot already holds a new spool, so it is loaded and the print continues; or another slot feeding the same head holds the same maker, material and colour, so the print continues on that slot; or the print stays paused until you replace the spool and `RESUME`. | The printer's own runout pause, extended. | no (automatic) |
| `M104` / `M109 T<n>` | Standard heating; openACE routes a T argument through the tool map to the physical heater. | Standard commands, routed. | **yes** (standard, no openACE-specific form) |
| Published `lane_data` (Moonraker database) | One row per assigned tool, key `openace_tool_<n>`. AFC keys exactly as AFC writes them: `lane` (string index), `extruder_index` (int), `material`, `color` (#RRGGBB, or #RRGGBB00 for clear filament: Orca's alpha 0), `bed_temp`, `nozzle_temp`, `spool_id`, `weight`. openACE adds: `unit` (unit id, the key to group lanes by; null for a hand-fed tool), `unit_name` (display label only, never a key), `slot` (null for a hand-fed tool), `name` (display name, `<maker> <line> <material> <colour>` when those parts are set), `loaded` (a verified load of this source only). `lane` is the tool number (a row is a tool), so there is no `map`. Head ids, sensors, load evidence and blocking are in `printer.openace`; find a lane's head there by `extruder_index`. Republished on config edits, load-record changes and slot events. | AFC's publication. | **reads** (filament sync and unit grouping) |
| `SET_COLOR LANE=<key> COLOR=RRGGBB` (or `RRGGBB00` for clear filament), `SET_MATERIAL LANE=<key> MATERIAL=<name>` | AFC's lane-keyed filament commands as openACE's interop surface: `<key>` is the published `openace_tool_<n>` (also `T<n>` or `<n>`), resolved through the DEFAULT map; only the named field changes, every other identity field is kept; a fresh slot gets nozzle_temp 0 (unknown) with a note, never an invented temperature; AFC's DENSITY/DIAMETER/EMPTY_SPOOL_WEIGHT are accepted and ignored. Declined (and listed in status, no facade) when a real AFC object exists or another handler holds the name. | AFC's commands. | **yes** (Orca's AFC renderer pushes filament edits with these; no Orca change needed) |

Nothing else below is ever needed by a slicer.

## The native status object: `printer.objects.query?openace`

The `openace` Klipper printer object is the documented, stable view for clients that know openACE
(Orca's `openace` dialect detects it in `printer.objects.list`). `lane_data` stays AFC-shaped for
generic readers, plus the few keys a filament list needs (`unit`, `unit_name`, `slot`, `name`, `loaded`), which the modified OrcaSlicer reads directly. Group by `unit`; `unit_name` is a label. Anything structural beyond that (wiring, heads,
the frozen job, live device state) is read here, and can be subscribed to with `printer.objects.subscribe` like any other object. Keys a client should use:

| Key | Shape | Meaning |
|---|---|---|
| `api_version`, `software_version` | int, str | Contract version (bump = shape change) and openACE version. |
| `config_revision`, `state_revision` | int | Bumped on every persisted configuration edit / every runtime state change; poll or subscribe on these. |
| `units` | list of `{id, name, label, generation, binding, slots}` | Every configured ACE: `id` (e.g. `ace0`), display `name` (OPENACE_RENAME_UNIT), `label` (its display letter, e.g. `A`; see "Unit letters and slot labels"), `generation` (`ace` / `ace2`), `binding` (`usb_serial:...` or `usb_path:...`), `slots` (count). |
| `heads` | list of `{id, extruder, extruder_index, feed, toolhead_sensor, hand_loaded, sensor, contents, tip_profile}` | Every head. `tip_profile` is the tip profile chosen for this hand-fed head (`OPENACE_TIP_SELECT HEAD=`), or null. `feed` is `unit` when some tool routes an ACE slot to the head and `direct` otherwise; it follows the tool map and changes without a restart. `extruder_index` is the physical index a T command names. `sensor` is the head's presence sensor read now (`true` filament, `false` none, `null` no presence sensor or unreadable). `contents` is one word for a screen: `ace` or `hand_loaded` (recorded load), `empty` (recorded), `present_unknown_source` (no record, but the sensor sees filament: "not loaded by openACE; checked at the next load or unload"), `empty_unrecorded` (no record, sensor sees none), or `unknown`. A few seconds after start, openACE records any head with no record and a clear sensor as empty. A head with one route (one ACE slot, or hand-fed only) whose sensor sees filament is recorded as loaded from that route, its filament reported as assumed. On a head with two or more routes, filament openACE did not load is identified at the next load or unload: each slot is pushed and pulled a short way, and the one that does not move is the filament in the head. openACE never asks what is in a head. |
| `destinations` | list of `{head, unit, slot}` | Every distinct source + head some tool uses; `unit`/`slot` are null for a hand-fed head. Derived from the tools, not configured separately: this is the set of routes. |
| `unrouted_slots` | list of `{unit, slot, present, name, material}` | Every ACE slot no tool uses. Since a tool IS the route, openACE does not know which head such a slot reaches, so it is listed here as inventory outside routing rather than disappearing. `present` is what the unit reports (null when disconnected). A configuration screen can offer these for assignment. |
| `blocked_tools` | map tool → reason | ACE tools that can't be selected right now because their head holds filament that was loaded by hand. Selecting one makes openACE free that filament (tip shape, one extruder reverse) and ask for it to be pulled out; once the head's sensor reads clear, the ACE tool loads. Uses the running job's map during a print. |
| `blocked_slots` | list of `{unit, slot, head}` | The ACE slots routed to a hand-loaded head, for the same reason. `heads[].hand_loaded` marks the head itself. Both changes are logged to the console. |
| `default_tool_map` | `{"<n>": {head, unit, slot}}` | Which destination each virtual tool T<n> resolves to when no job map is active. Same numbering as `lane_data`'s `openace_tool_<n>`. |
| `tool_extruder_index`, `tool_head` | `{"<n>": int}`, `{"<n>": "h<k>"}` | Which PHYSICAL extruder index and head each tool prints with, resolved through the ACTIVE map (the frozen job map while a print runs, else the default map). This is what a vendor macro reads when it must address the head a sliced tool will use, e.g. a probe-with-initial-tool step: `{% set idx = printer.openace.tool_extruder_index[INITIAL_TOOL|string] %}` then `{% set heater = 'extruder' if idx == 0 else 'extruder%d' % idx %}`. |
| `inventory` | `{"<unit>:<slot>" or "<head>": {material, color, transparent, nozzle_temp, bed_temp, name, vendor, line, color_name, spool_id, weight, source}}` | Filament identity per destination; `source` is `user` or `rfid`; `color` is `#RRGGBB` (`""` when none) and `transparent` says clear filament (COLOR-01). Absent key = no identity recorded. |
| `loaded` | `{"<head>": {state, destination, identity, evidence, verified}}` | What each head holds (`identity` has the `inventory` shape, `transparent` included): `state` is `loaded` / `empty` / `unknown`; `verified` is true only for sensor-corroborated evidence (`evidence` = `persisted` means remembered from before a restart). |
| `job` | `{source, file, pairs, active, state, ...}` or null | The frozen per-print map: `source` is `override` (OPENACE_MAP was given) or `default_frozen`; `pairs` are `[sliced, virtual]`. |
| `operation` | str or null | A change / unload in progress, else null. |
| `devices` | `{units: {<id>: {status, connected, port_present, firmware, slots: [...]}}}` | Live unit state; each slot: `index`, `present` (true/false/null), `motion`, `filament` word, identity when the ACE reports one. |
| `alerts` | list of `{severity, kind, unit, slot, head, message}` | Top-severity operator alerts; empty when there are none. `kind` `assist_stop_unconfirmed` (`severity` `critical`): a feed-assist stop on `unit`:`slot` stayed unconfirmed while the print is paused or no print runs. An ACE 2 assist feeds without bound when nothing pulls, and openACE cannot stop it: power the unit off or unplug it, then try again. Shown on the console once when it appears; it clears by itself once a confirmed stop resolves it. A screen should show it prominently. |
| `tip_shaping` | `{recipe_version, profiles_revision, available, unavailable_reason, profiles, material_map, last}` | openACE's own tip shaping (see "Tip shaping" below). `profiles`: every profile without its moves: `{name, label, builtin, net_retract_mm, forward_mm, reverse_mm, unload_temp_c, fan, duration_s, in_use_by: [{kind, id, label}]}` (`kind` `material` / `slot` / `head`; `label` is what a person reads: `PLA`, `A2`, `Head 3`; `fan` is null until a fan setting is allowed). `material_map`: material key → profile, the recipe's defaults with the user's entries over them. `profiles_revision` changes on every profile or choice change; re-read the moves with `OPENACE_TIP_PROFILE_GET` then. `last`: the last tip shape, `{head, head_label, profile, net_mm, target_c, result, reason}` (`result` `running`, `done`, `stopped` or `failed`), or null. `available` false (with the reason) when the recipe could not be loaded: every unload is refused then. |
| `inventory_publication`, `persistence`, `heater_routing`, `last_error`, `declined_commands` | str / dict | Health: whether `lane_data` is current, whether the state file is writable, whether M104/M109 routing is verified, the last error, and interop commands another add-on owns. |

Not part of the contract (may change): `capabilities`, `layout`, `ownership_*`, `vendor_handlers`,
`pending_temps`, `expectations_declared`, `adaptive_swap`, `load_verify`,
`path_clear_mm`, `unload_modes`, `unit_settings`, `source_settings`, `unit_discovery`, `unload`,
`edge_feed`, `hub_check`, `assist`, `recovery`, `printer_target`.

`printer_target` holds the printer target's own facts. On the ZR-Ultra it is
`{"purge_position": {"x", "y", "source", "problem"}, "dock_lane_y": {"y", "source", "problem"}}`:
the spot the last park went to and the lane it used (no sideways move behind it), `source`
`"saved"` (save_variables `purge_position` / `dock_lane_y`) or `"default"` (absent or invalid;
X-13 Y285, the wiper spot, since 2026-12-06; lane Y260), and `problem` naming a rejected value. It is `{}` until the first park after a
restart.

## Unit letters and slot labels

People read letters, not `ace0`. Every registered unit has a display letter (`A`, `B`, ...): it takes
the lowest free letter when it is registered and keeps it from then on, across reconnects, renames,
restarts and the removal of another unit (remove A and B stays B; the next unit added takes A). The
letter is saved with openACE's state; state saved before letters existed gets them in sorted id order
(`ace0` is A, `ace1` is B). A slot is the letter and its 1-based number: `ace0` slot index 1 is `A2`.
A name set with `OPENACE_RENAME_UNIT` is a description shown beside the letter ("ACE A - Garage").
Messages and screens use these labels ("ACE A is disconnected", "Slot A2 is not feeding").

Ids are unchanged everywhere they are stored or typed. In addition, every `OPENACE_` command that names
an existing unit accepts the labels:

- `UNIT=A` (any case) is the unit with that letter, the same as `UNIT=ace0`.
- `SLOT=A2` alone is that unit and slot, the same as `UNIT=ace0 SLOT=1`. For example
  `OPENACE_ASSIGN_SLOT SLOT=A2 HEAD=h1`. A `SLOT=A2` beside a `UNIT` that is a different unit is refused.
- A plain `SLOT=<number>` stays 0-based, as before.

`OPENACE_UNIT_ADD UNIT=<id>` is the exception: it names a unit that does not exist yet, so its `UNIT` is
always an id. Its answer says which letter the unit got ("ACE B registered (ace1)").

## Operator commands on ACE-fed heads (screen / Fluidd buttons)

| Command | Purpose | Standard overlap | Slicer |
|---|---|---|---|
| `LOAD_FILAMENT T=<i>` | Vendor macro, routed through openACE on an ACE-fed head (TOOL= or the one tool mapping to the head's filament). | Vendor macro, taken over on ACE heads only; preserved as `_OPENACE_VENDOR_LOAD_FILAMENT`. | no |
| `UNLOAD_FILAMENT T=<i>`, `RETRACT_FILAMENT T=<i>` | Vendor macros, routed to `OPENACE_UNLOAD` semantics on ACE-fed heads. | Vendor macros, taken over on ACE heads only. | no |
| `EXTRUDE_FILAMENT T=<i>` | Vendor purge, run with the feed assist on and a verified load. | Vendor macro, taken over on ACE heads only. | no |
| `OPENACE_SELECT TOOL=<n>` | What every `T<n>` calls; usable directly. A failed load is pulled back and tried again, up to `load_attempts` times (default 5), before the print pauses. | Same as T<n>. | no |
| `OPENACE_UNLOAD HEAD=<h> [TO_UNIT=1]` | Unload a head back toward its ACE; TO_UNIT parks it at the ACE (eject). | none | no |
| `OPENACE_LOAD_DIRECT HEAD=<h> [TEMP=<c>] [PRIME=<mm>] [DONE=1]` | A head fed by a spool on top of it rather than by an ACE. Without `DONE`: select that head, park it and heat it, then say so and wait. With `DONE=1`: check its sensor if it has one, prime, record the load and return the head to standby. `TEMP` overrides the filament identity's own temperature. `PRIME` defaults to the printer's grip-to-nozzle distance (80 mm on the ZR-Ultra), sent in steps of at most 10 mm; `PRIME=0` extrudes nothing. Refused on an ACE-fed head (use `T<n>`) and while a print is running. | none | no |
| `OPENACE_LOAD_DIRECT HEAD=<h> GRIPPED=<mm> [TEMP=<c>] [ID=<id>] [ORIGIN=preload]` | PRELOAD-01: one call for a hand-fed head whose filament is already held `GRIPPED` mm past its sensor (the screen grips it after an insertion). With the sensor reading filament: pick up the head, move it to the purge position, heat it, push the rest of the way to the nozzle, purge and wipe there, record the load and return the heater to standby. Reported in `openace_progress` (`kind` `load_direct`; `origin` `preload` only with `ORIGIN=preload`) and stoppable through `openace/abort` by its id; a stop or failure after the push started leaves the head in transit, and the same call retries. Refused while a print runs or is paused, with `DONE` or `PRIME`, and on a head with ACE filament. | none | no |
| `OPENACE_RECOVER [HEAD=<h>] [UNIT=<id>] [CLEAR_PAUSE=1]` | Reconcile loaded state by the head sensors, reopen units, resolve pending stops, drop a pending swap retry. Moves nothing and asks nothing; any other parameter (the former `CONFIRM`, `FORGET`, `EMPTY`) is refused. | none | no |
| `OPENACE_STATUS` | Topology, maps, loaded state, learned hub clearances, route fingerprints. | none | no |
| `OPENACE_LOADED_DIRECT HEAD=` | Record that a hand-fed head now holds filament. Moves and heats nothing; for a caller that did the physical load itself (the screen's own load procedure). Refused when the head's sensor reads clear. |
| `OPENACE_JOG HEAD=<h> MM=<signed> [SPEED=<mm/s>]` | A short extrude (positive) or retract (negative) on the mounted head, up to 50 mm at a time, for clearing a head by hand. Allowed when idle and while a print is paused; refused while one is running. On a head holding ACE filament the unit feeds along during an extrude (an idle ACE holds the filament, so the extruder alone cannot pull it), and a retract is limited to 10 mm; use `OPENACE_UNLOAD` to take the filament out. The E position is put back afterwards, so a paused print resumes where it stopped. Heat is yours: a cold head is refused by Klipper. | none | no |
| `OPENACE_UNLOADED_DIRECT HEAD=<h>` | The other half of `OPENACE_LOAD_DIRECT`: tell openACE that you pulled the filament out of a hand-fed head. The head is recorded empty when its sensor reads clear, or on your word when it has no readable sensor. Refused while the sensor still reads filament, while a print is running (a paused print is allowed), and on a head that holds ACE filament (use `OPENACE_UNLOAD`). | none | no |
| `OPENACE_ASSIST_OFF HEAD=<h>` | Stop the persistent feed assist for that head with a confirmed stop. The filament record is kept; select the head again to restore the assist. Refused during a print. | none | no |
| `OPENACE_UNIT_RETRACT UNIT= SLOT= MM= CONFIRM=1` | Maintenance: the ACE alone pulls a slot back a bounded distance, `MM` 1..1500 (for example to seat a filament before RESUME). Takes exactly these four parameters. Refused while a print is running; allowed while it is paused. One move, never a catch-up: openACE confirms the stop and answers `<slot> pull-back commanded N mm, observed M mm; stop confirmed` (the unit's own count, no verdict: reverse counts under-read about 5 %). A short pull-back is progress, not an error. Only no progress errors (`<slot> pull-back: no progress: observed M of commanded N mm`): a reading under min(5 mm, 10 % of `MM`), or, when `MM` is under 5, a reading of 0 (any non-zero reading counts). `OPENACE_UNIT_FEED` never errors on its travel. If that slot is the head's recorded source, the head is recorded as in transit and its sensor settles it at the next press; otherwise the slot is recorded out of rest and is found again at its next use. | none | no |
| `OPENACE_UNIT_FEED UNIT= SLOT= MM= CONFIRM=1` | Maintenance: the ACE alone pushes a slot forward a bounded distance, `MM` 1..300, even when the slot reads empty (for example to push the last of a spool out of the unit's gears, or to hear whether a feeder turns). Takes exactly these four parameters. Refused while a print is running; allowed while it is paused. One tracked move: openACE waits for it, confirms the stop and answers `commanded N mm, observed M mm` (the unit's own count), adding `it stopped early` when it came more than 10 mm short. If that slot is the head's recorded source, the head is recorded as in transit; otherwise the slot is recorded out of rest and is found again at its next use. | none | no |
| `OPENACE_FEED_INFO [UNIT=<id>]` | Read-only diagnostic: print the ACE's per-slot feed counters now. Without `UNIT` it reads the first unit. Commands no motion and gives up after 2 s. | none | no |
| `OPENACE_COUNTERS [RESET=1]` | Read-only measurement (REL-04): openACE's own cost counters since boot, or since the last `RESET=1`: status reads and builds per object (`openace`, `openace_ui`, `openace_editor`), lane_data publishes and requests (GET, POST, DELETE, failed), hot-plug scan walks and ticks, and each unit's replies (count, mean reply time, timeouts of written requests, requests that expired before they were written, late replies, failed status reads). Every operation also writes one `openace: cost (all activity during) ...` line to klippy.log when its progress row closes; it counts everything that happened during the operation, not only the operation's own work. | none | no |

**Hub stall check (RB-26).** When a load stops short of the head at or past the slot's learned hub
distance on a head that other slots also feed, and the retry pull-back has taken it back behind that hub,
each other slot of the head is fed forward once, one at a time, in measured 50 mm chunks (its unit
reserved only for its own moves, its position saved before each stretch). A slot that reaches the head's
sensor is taken home by its learned head distance, or, with none learned, the load is planned again in the
same command as a change from it (its normal unload, then the load). A slot that stops goes back what it
was fed. A slot whose unit is disconnected or whose slot reads empty is not moved. If another slot stopped
at about the same place as the load (within `shared_stall_band_mm`, default 30, compared by distance short
of the head, else past the hub), the messages say so: "A1 and A2 both stopped about 300 mm short of Head
2 without reaching it: something probably blocks the tube they share after the hub (a broken piece or a
kink). Check that tube, then press Resume." With that, the load pauses at once (no more feeding into the
tube); otherwise its remaining retries follow. It runs at most once per load.
A stop pressed during it lets the slot being moved come back first, then stops as usual; a second stop
or a link loss leaves that slot on record, and the next press takes it back before anything else moves. Published as `hub_check` in the status object; the progress `detail` is `"hub_check"` while it runs.

## Dryer

| Command | Purpose | Slicer |
|---|---|---|
| `OPENACE_DRY UNIT= MINUTES= [TEMP=<c> \| MATERIAL=<name>]` | Start a unit's dryer. Give `TEMP` or `MATERIAL`, not both; with neither, openACE uses the setting it recommends for what is in the unit. The filament in the unit sets the limit: the unit may not be heated above the drying temperature of the lowest-temperature material present (PLA beside PETG holds the unit at PLA's 45 C), and a slot with no material set counts as the most cautious one. A `TEMP` above the limit is refused with the slot that sets it. While a print is feeding from the unit the temperature is lowered further, and a dryer already running hotter is lowered when the print starts. When the unit's own limits are not known, `TEMP` is required. Refused when the dryer is already running or reports a fault. The spool is not rotated. | no |
| `OPENACE_DRY UNIT= [MATERIAL=\|TEMP=] HUMIDITY=<5-60> [MODE=until_dry\|keep_dry] [MINUTES=<max>]` | Dry by the unit's humidity reading (DRY-01). `HUMIDITY` is the level as it would read at room temperature (default from the material's drying profile, 20 %). `until_dry` stops once the box stays below the level, or when the humidity levels off above it, or after the material's usual time when the reading cannot decide; `keep_dry` then keeps the box dry, re-drying when it rises, at most 8 hours of heat a day, until stopped. `MINUTES` sets the maximum. Replaces any plan the unit has. Refused in words for a unit that reports no humidity (ACE 1), and while the unit reports a dryer fault, a dryer status openACE does not recognise, or an error of its own (no drying with a fault). If the printer loses touch with the dryer, it switches itself off within 2 hours. | no |
| `OPENACE_DRY_STOP UNIT=` | Stop a unit's dryer and end its humidity plan. | no |
| `OPENACE_DRY_CAPTURE UNIT= [MINUTES=110] [INTERVAL=20]` | Diagnostic for hardware run H1 (DRY-02): record the unit's humidity and temperature readings, with their wire types, every `INTERVAL` seconds (10-600) for `MINUTES` (1-1440) to `openace-dry-capture-<letter>-<date>-<time>.jsonl` in Klipper's logs folder (download it from the web UI's logs). Moves and heats nothing. While the unit is busy (a print), samples hold the status reading only. One recording per unit; a Klipper restart ends it. Analyse the file with `python3 scripts/h1_report.py <file> [--room T RH]`. Refused for a unit that reports no humidity (ACE 1). | no |
| `OPENACE_DRY_CAPTURE_STOP UNIT=` | Stop that recording; the reply gives the number of samples. | no |
| `OPENACE_DRY_PROFILE_SET MATERIAL= [TEMP=] [HUMIDITY=] [MIN_HOURS=] [MAX_HOURS=]` | Save your own drying profile for a material family (temperature within the material's ceiling, humidity 5-60 %, 0 < min <= max <= 24 h). | no |
| `OPENACE_DRY_PROFILE_RESET MATERIAL=` | Go back to the built-in drying profile. | no |

## Configuration and topology (persisted)

| Command | Purpose | Slicer |
|---|---|---|
| `OPENACE_ASSIGN_SLOT UNIT= SLOT= HEAD=<head>\|none` | Say which head an ACE slot feeds, without naming a tool. openACE picks the tool number: a slot no tool uses gets the lowest free number, and a slot that already has tools keeps them, moved to the new head. `HEAD=none` unassigns the slot. `SLOT` is 0-based; `SLOT=A2` alone names unit A's second slot. This is what a screen uses, so a screen only deals in slots and heads. | no |
| `OPENACE_MAP_TOOL TOOL= HEAD= [UNIT= SLOT=]` / `OPENACE_UNMAP_TOOL` | Define a printer tool as a source plus a head. With `UNIT` and `SLOT` the tool is fed from that ACE slot; without them it is loaded by hand. **Defining a tool IS declaring the route**: there is no separate wiring step, and which head a slot reaches is whatever its tools say. One rule is enforced: an ACE slot cannot fork, so the same slot may not appear with two different heads. Several slots may feed one head (the hub), and several tools may share one source. Re-running `MAP_TOOL` for an existing tool replaces its source in one step. | no |
| `OPENACE_SET_FILAMENT (UNIT= SLOT= \| HEAD=) MATERIAL= COLOR=RRGGBB[00] TEMP= [BED= VENDOR= LINE= COLOR_NAME= | NAME=] [SPOOL_ID=]` | The native identity command. Name an ACE slot with `UNIT` and `SLOT` (no `HEAD` needed, whether or not a tool uses the slot yet), or a hand-fed head with `HEAD` alone. `MATERIAL` and `TEMP` are required. COLOR is given without `#`: Klipper treats `#` as a comment. `COLOR=RRGGBB00` records clear (transparent) filament, as Orca's alpha 0; any other alpha byte is dropped. The display name is built as `<VENDOR> <LINE> <MATERIAL> <COLOR_NAME>`, e.g. `VENDOR=Sunlu LINE=Basic COLOR_NAME=Green` gives "Sunlu Basic PLA Green"; the parts are kept separately and the name follows a later material change. `NAME=` is a free-form alternative for a spool that fits no pattern; give one or the other. Front ends that know openACE topology use it; Orca uses the AFC lane commands above. | no |
| `OPENACE_RENAME_UNIT UNIT= NAME=` | A description shown beside the unit's letter ("ACE A - Garage"). It never replaces the letter. | no |
| `OPENACE_UNIT_SCAN` | List the supported USB devices attached now, with generation, serial, path and which unit has claimed each. No port is opened. The same scan also runs by itself every 10 s, so a newly plugged-in ACE shows up as a candidate (in `printer.openace.unit_discovery` and, for a screen, `openace_ui.unclaimed_candidates`) without anyone running this. Detection is automatic; registering the unit is still `OPENACE_UNIT_ADD`. A row carries `uid` once the port has identified (the ACE's firmware UID); `claimed_by` names a unit only while that unit is connected on the port. | no |
| `OPENACE_UNIT_ADD UNIT=<id> [GENERATION=] [USB_SERIAL= \| USB_PATH=] [SLOTS=] [ASSIST_MODE=] [STOP_SURVIVES_DISCONNECT=] [FEED_SPEED=] [RETRACT_SPEED=] [MAX_FEED_MM=]` | Register a unit and activate it, for example `OPENACE_UNIT_ADD UNIT=ace0 GENERATION=ace2 USB_SERIAL=<serial from the scan>`. Give `USB_SERIAL` or `USB_PATH`, not both. Saved in openACE's state, not in a config file. Refused when the id is already registered, or when two units would select the same USB endpoint. | no |
| `OPENACE_UNIT_ADOPT USB_SERIAL=<serial> \| USB_PATH=<path> [NAME=<text>] [SLOTS=<head>,<head>,...]` | Adopt an attached unit in one save: register it, optionally name it, and say which head each slot feeds, for example `OPENACE_UNIT_ADOPT USB_SERIAL=<serial from the scan> NAME="Dry box" SLOTS=h3,h3,none,h0`. openACE picks the unit id (the lowest free `ace<N>`), the letter, the generation (from the attached device) and the tool numbers (the lowest free ones). `SLOTS` is positional, first entry = first slot; `none` or an empty entry leaves that slot unassigned, and so does leaving entries off the end. All of it is saved together or none of it: a refusal (the serial or path already belongs to a registered unit, an unknown head, more entries than the unit has slots, a failed save) leaves nothing registered. Answers like `ACE B adopted (ace1): B1 -> Head 4, B2 -> Head 4, B3 unassigned, B4 -> Head 1`. An attached ACE is identified first (its firmware UID, no motion, about a second; one that does not answer within about 10 s is refused and nothing is added) and its UID is saved in the same write; an ACE that is already a registered unit is refused (`that is ACE A; nothing added`) and connected as that unit. A serial or path that an unplugged unit last used does not block adopting a new ACE on it. | no |
| `OPENACE_UNIT_SET UNIT=<id> <setting>=...` | Change saved settings of a registered unit (the same setting names as `OPENACE_UNIT_ADD`). | no |
| `OPENACE_UNIT_REMOVE UNIT=<id> [UNMAP=1]` | Remove a unit's registration. Without `UNMAP` it is refused while any tool still maps to it. With `UNMAP=1` its slots are unassigned first, so one command removes the unit; it is refused only while a head still holds that unit's filament (unload it first), which is named in the message. If the second save fails the unit is left registered with no slots assigned, and the same command finishes the job. | no |
| `OPENACE_SOURCE_SET UNIT= SLOT= [PATH_CLEAR_MM=] [UNLOAD_MODE=] [FEEDER_HOLD_MM=] [FEEDER_TO_INLET_MM=]` | Save a slot's unload policy and declared path geometry. | no |
| `OPENACE_SOURCE_RESET UNIT= SLOT= FIELDS=<a,b,...>` | Drop the named saved settings of a slot (names as in `OPENACE_SOURCE_SET`, lower or upper case). Filament state is not touched. | no |
| `OPENACE_RESET_STATE [FORCE=1]` | Discard an unreadable stored state. | no |

The editing commands in this table also accept `EXPECT_SESSION=` and `EXPECT_REVISION=`, which a
screen sends so that an edit prepared against old data is refused. A console can leave them out.

## Tip shaping

Before an ACE unload openACE shapes the filament's tip itself, from the shared recipe
(`docs/reference/tip-shaping-recipe.md`, version v1): it heats or cools the head to the unload
temperature, runs the recipe's moves, and switches the ACE's rollback assist on at the recipe's barrier
before the final pulls (a profile of your own without such a barrier: before its first pull). The screen's own tip-shaping macro is never called. A stop pressed during the tip shape
takes effect after the move that is running (up to about 12 s on the slow PLA pull).

Which shape an unload uses, first match wins: the slot's own choice (or a hand-fed head's), the material
map (a user entry over the recipe's), the recipe's rules by material name, and PLA. With no material
known, the head's target temperature decides, as the recipe says. The built-in shapes are
`recipe:pla`, `recipe:abs`, `recipe:soft` and `recipe:petg`. Profiles and choices are saved in openACE's
state; there is nothing to configure in a file.

| Command | Purpose | Slicer |
|---|---|---|
| `OPENACE_TIP_PROFILE_SET NAME=<name> [FROM=<profile>] [MOVES="E@F,E@F,\|,E@F,..."] [TEMP=<C>]` | Create or change a tip profile. `MOVES` lists the extruder moves in mm and mm/min (positive feeds, negative pulls back); `\|` is a barrier; `E@F:S` adds a pause of S seconds. `FROM` copies another profile first. `TEMP` is the unload temperature (else the recipe's). Checked against every head's extrude-only distance and speed and its unload geometry; a head that cannot be checked yet is named in the reply. Names: 1 to 24 lower-case letters, digits, `-` and `_`. Refused while that profile is running, or during a print's filament change on a head that uses it. | no |
| `OPENACE_TIP_PROFILE_DELETE NAME=<name>` | Delete a profile. Refused while it is chosen anywhere; the reply says where. | no |
| `OPENACE_TIP_PROFILE_GET [NAME=<name>]` | One JSON line: one profile with its moves, or every profile, the material map and the slot and head choices. | no |
| `OPENACE_TIP_SELECT MATERIAL=<material> \| SLOT=<A1> \| HEAD=<head> PROFILE=<name>\|DEFAULT` | Choose a profile for a material (its first word, upper case), an ACE slot, or a hand-fed head (`HEAD=3`, `HEAD=h2`). `DEFAULT` removes the choice. | no |

A park on a printer whose X or Y is not homed first homes them through the printer's own homing
(`home_macro`, a printer-target setting; on the ZR-Ultra `_OPENACE_ZRU_HOME`, which runs the stock
`G28 X Y` once, with Wondermaker+'s Z reference first when it is installed and not valid). Never
during a print: there the park fails and the print pauses.

The `unload_prep_macro` setting and the `_OPENACE_ZRU_UNLOAD_PREP` macro are gone: tip shaping calls no
macro. `_OPENACE_ZRU_UNLOAD_CLEAR` is gone too: the pull-back after the tip shape is openACE's own
(through `_OPENACE_ZRU_RETRACT`).

## Job map maintenance

| Command | Purpose | Slicer |
|---|---|---|
| `OPENACE_JOB_MAP MAP="[[s,v],...]"` or `OPENACE_JOB_MAP DEFAULT=1` | Replace the map of a print openACE did not see start (after a restart or resume). Such a print uses the current default map on its own; this command is only needed to give it a different one. Give exactly one of the two. Refused when no print is active and when the print already has a map from its start or from this command. | no |
| `OPENACE_JOB_CLEAR` | Drop the frozen job map (also automatic on complete / cancel / error / restart). | no |

## Hooks for vendor macros

These are for a printer target's own macros, not for an operator.

| Command | Purpose | Slicer |
|---|---|---|
| `OPENACE_CHECKPOINT` | Act now on a filament fault that arrived while a vendor macro was waiting on something openACE does not own (a temperature wait, for example). A target puts it immediately before a physical step. Does nothing when no fault is latched. | no |
| `_OPENACE_ROLLBACK_ASSIST_ON`, `_OPENACE_ROLLBACK_ASSIST_OFF` | Inert since openACE shapes its own tips: they reply "openACE shapes its own tips; ignored" and do nothing, so an older screen tip-shaping macro that still calls them neither fails nor arms anything. Kept for at least one release; their removal will be announced. | no |
| `_OPENACE_TIP_CHECKPOINT` | Sent by openACE between the moves of its own tip shaping: ends the tip shape there when a stop is pending. Not for macros. | no |
| `_OPENACE_VENDOR_T<n>`, `_OPENACE_VENDOR_<macro>` (for example `_OPENACE_VENDOR_LOAD_FILAMENT`) | The vendor handlers openACE preserved when it took over `T<n>` and the vendor filament macros. openACE calls them itself (on a hand-fed head the vendor macro runs unchanged). They exist only for the commands the printer actually had. | no |

## What a slicer has to know, in one line

Emit standard `T<n>` and standard `M104/M109`; read `lane_data` for the filament inventory (the flush
matrix is read from the sliced file's own header). For per-print ROUTING (sliced tool -> openACE tool) the implemented channel is `OPENACE_MAP` on
`SDCARD_PRINT_FILE`, which the print starter must pass; on the ZR-Ultra nothing passes it yet, so a
remapped print falls back to the frozen default map (live 2026-09-22: T0 printed green). The Orca side adopted OPENACE_MAP on 2026-09-22. Every other openACE command is
operator, front-end or recovery use.
