# openACE command audit (2026-09-22)

What openACE registers on the printer, what each command is for, whether it overlaps a standard
command, and whether a slicer (OrcaSlicer) ever needs to emit it. Rebuilt from `klipper/extras/openace.py`
after the 2026-09-20 command batch (facades for Fluidd/Mainsail; vendor filament macros routed; PREHEAT,
OPENACE_RESUME and OPENACE_LEARNED_PATHS removed).

Legend for "Slicer": **yes** = emitted by the slicer or its start G-code; **reads** = the slicer reads the
data openACE publishes, no command; **no** = operator, front-end or recovery use only.

## Print-time surface (what a print actually touches)

| Command | Purpose | Standard overlap | Slicer |
|---|---|---|---|
| `T<n>` (T0..T31) | Select virtual tool n: head change + filament change as needed. openACE owns these when `own_tool_commands` allows; the vendor's handlers are preserved as `_OPENACE_VENDOR_T<n>`. | The standard tool command. | **yes** (every tool change) |
| `SDCARD_PRINT_FILE ... OPENACE_MAP="[[s,v],...]"` | The ONLY per-print routing map (spec section 3, decision 2026-09-13): pairs of sliced tool s to openACE virtual tool v, validated and frozen at start. A parameter of the print-start command, so it comes from whatever starts the print (front end, screen client, slicer's Moonraker call), never from inside the file. Nobody sends it on the ZR-Ultra today. | none | **yes, by the print starter** (not the G-code) |
| Vendor start macro (`START_PRINT` on the ZR-Ultra; adapter-declared `VENDOR_START_MACROS`) | Wrapped as a BOUNDARY: a selection refused inside it unwinds the rest of the macro (no heating/purge on a wrong or cold head), pauses the print (native pause first, then the vendor PAUSE) and records the macro's own arguments; `RESUME` re-runs the macro whole (`START_MACRO_RESTARTABLE`), refreshes the pause states at the position it finished in, then runs the vendor RESUME. A repeat failure stays paused. Cleared with the job. | Vendor macro, wrapped not replaced. | no |
| Job-submission preflight | On `SDCARD_PRINT_FILE` (and again at `M24`): every tool the job can reach (the OPENACE_MAP pairs, the file's `INITIAL_TOOL` and `T<n>` lines in its first 1 MB, resolved through the frozen map) is checked without moving: unit connected, slot positively present, sensor and macros present, no unresolved stop, temperature known, departing-filament unload prerequisites. Any problem refuses the start in one message; the response says which tools were checked and what could not be. | none | no (automatic) |
| `PAUSE` / `RESUME` / `CANCEL_PRINT` | Standard; openACE wraps RESUME (reconnect, recover, re-select, then vendor RESUME) and CANCEL_PRINT (drop job). | Standard commands, wrapped not replaced. | no (standard flow) |
| `M104` / `M109 T<n>` | Standard heating; openACE routes a T argument through the tool map to the physical heater. | Standard commands, routed. | **yes** (standard, no openACE-specific form) |
| Published `lane_data` (Moonraker database) | One row per assigned tool, key `openace_tool_<n>`. AFC keys exactly as AFC writes them: `lane` (string index), `extruder_index` (int), `material`, `color` (#RRGGBB), `bed_temp`, `nozzle_temp`, `spool_id`, `weight`. openACE adds: `unit` (unit id, the key to group lanes by; null for a hand-fed tool), `unit_name` (display label only, never a key), `slot` (null for a hand-fed tool), `name` (display name, `<maker> <line> <material> <colour>` when those parts are set), `loaded` (a verified load of this source only). `lane` is the tool number (a row is a tool), so there is no `map`. Head ids, sensors, load evidence and blocking are in `printer.openace`; find a lane's head there by `extruder_index`. Republished on config edits, load-record changes and slot events. | AFC's publication. | **reads** (filament sync and unit grouping) |
| `SET_COLOR LANE=<key> COLOR=RRGGBB`, `SET_MATERIAL LANE=<key> MATERIAL=<name>` | AFC's lane-keyed filament commands as openACE's interop surface: `<key>` is the published `openace_tool_<n>` (also `T<n>` or `<n>`), resolved through the DEFAULT map; only the named field changes, every other identity field is kept; a fresh slot gets nozzle_temp 0 (unknown) with a note, never an invented temperature; AFC's DENSITY/DIAMETER/EMPTY_SPOOL_WEIGHT are accepted and ignored. Declined (and listed in status, no facade) when a real AFC object exists or another handler holds the name. | AFC's commands. | **yes** (Orca's AFC renderer pushes filament edits with these; no Orca change needed) |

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
| `units` | list of `{id, name, generation, binding, slots}` | Every configured ACE: `id` (e.g. `ace0`), display `name` (OPENACE_RENAME_UNIT), `generation` (`ace` / `ace2`), `binding` (`usb_serial:...` or `usb_path:...`), `slots` (count). |
| `heads` | list of `{id, extruder, extruder_index, feed, toolhead_sensor, hand_loaded, sensor, contents}` | Every head. `feed` is `ace` when some tool routes an ACE slot to the head and `direct` otherwise; it follows the tool map and changes without a restart. `extruder_index` is the physical index a T command names. `sensor` is the head's presence sensor read now (`true` filament, `false` none, `null` no presence sensor or unreadable). `contents` is one word for a screen: `ace` or `hand_loaded` (recorded load), `empty` (recorded), `present_unknown_source` (no record, but the sensor sees filament), `empty_unrecorded` (no record, sensor sees none), or `unknown`. A few seconds after start, openACE records any head with no record and a clear sensor as empty; a head whose sensor sees filament stays unrecorded, since a sensor shows that filament is there but not which spool it came from. A head left unknown on purpose (an interrupted change, or `OPENACE_RECOVER FORGET=1`) is never settled this way; only `OPENACE_RECOVER` resolves it. State saved before 2026-09-24 recorded every head, so any head saved as unknown then is treated as unknown on purpose until `OPENACE_RECOVER HEAD=<h>` resolves it. |
| `destinations` | list of `{head, unit, slot}` | Every distinct source + head some tool uses; `unit`/`slot` are null for a hand-fed head. Derived from the tools, not configured separately: this is the set of routes. |
| `unrouted_slots` | list of `{unit, slot, present, name, material}` | Every ACE slot no tool uses. Since a tool IS the route, openACE does not know which head such a slot reaches, so it is listed here as inventory outside routing rather than disappearing. `present` is what the unit reports (null when disconnected). A configuration screen can offer these for assignment. |
| `blocked_tools` | map tool → reason | ACE tools that can't be selected right now because their head holds filament that was loaded by hand. openACE can't take hand-loaded filament out, so the head is out of swaps until someone pulls the filament out and runs `OPENACE_RECOVER HEAD=<h>`, which marks the head empty once its sensor agrees (a head with no sensor: `OPENACE_RECOVER HEAD=<h> EMPTY=1`). Uses the running job's map during a print. |
| `blocked_slots` | list of `{unit, slot, head}` | The ACE slots routed to a hand-loaded head, for the same reason. `heads[].hand_loaded` marks the head itself. Both changes are logged to the console. |
| `default_tool_map` | `{"<n>": {head, unit, slot}}` | Which destination each virtual tool T<n> resolves to when no job map is active. Same numbering as `lane_data`'s `openace_tool_<n>`. |
| `tool_extruder_index`, `tool_head` | `{"<n>": int}`, `{"<n>": "h<k>"}` | Which PHYSICAL extruder index and head each tool prints with, resolved through the ACTIVE map (the frozen job map while a print runs, else the default map). This is what a vendor macro reads when it must address the head a sliced tool will use, e.g. a probe-with-initial-tool step: `{% set idx = printer.openace.tool_extruder_index[INITIAL_TOOL|string] %}` then `{% set heater = 'extruder' if idx == 0 else 'extruder%d' % idx %}`. |
| `inventory` | `{"<unit>:<slot>" or "<head>": {material, color, nozzle_temp, bed_temp, name, spool_id, weight, source}}` | Filament identity per destination; `source` is `user` or `rfid`; `color` is `#RRGGBB`. Absent key = no identity recorded. |
| `loaded` | `{"<head>": {state, destination, identity, evidence, verified}}` | What each head holds: `state` is `loaded` / `empty` / `unknown`; `verified` is true only for sensor-corroborated evidence (`evidence` = `persisted` means remembered from before a restart). |
| `job` | `{source, file, pairs, active, state, ...}` or null | The frozen per-print map: `source` is `override` (OPENACE_MAP was given) or `default_frozen`; `pairs` are `[sliced, virtual]`. |
| `operation` | str or null | A change / unload / qualification in progress, else null. |
| `devices` | `{units: {<id>: {status, connected, port_present, firmware, slots: [...]}}}` | Live unit state; each slot: `index`, `present` (true/false/null), `motion`, `filament` word, identity when the ACE reports one. |
| `alerts` | list of `{severity, kind, unit, slot, head, message}` | Top-severity operator alerts; empty when there are none. `kind` `assist_stop_unconfirmed` (`severity` `critical`): a feed-assist stop on `unit`:`slot` stayed unconfirmed while the print is paused or no print runs. An ACE 2 assist feeds without bound when nothing pulls, and openACE cannot stop it: power the unit off or unplug it, then run `OPENACE_RECOVER`. Shown on the console once when it appears; it clears by itself once a confirmed stop resolves it. A screen should show it prominently. |
| `inventory_publication`, `persistence`, `heater_routing`, `last_error`, `declined_commands` | str / dict | Health: whether `lane_data` is current, whether the state file is writable, whether M104/M109 routing is verified, the last error, and interop commands another add-on owns. |

Not part of the contract (may change): `capabilities`, `layout`, `ownership_*`, `vendor_handlers`,
`pending_temps`, `expectations_declared`, `qualification`, `adaptive_swap`.

## Operator commands on ACE-fed heads (screen / Fluidd buttons)

| Command | Purpose | Standard overlap | Slicer |
|---|---|---|---|
| `LOAD_FILAMENT T=<i>` | Vendor macro, routed through openACE on an ACE-fed head (TOOL= or the one tool mapping to the head's filament). | Vendor macro, taken over on ACE heads only; preserved as `_OPENACE_VENDOR_LOAD_FILAMENT`. | no |
| `UNLOAD_FILAMENT T=<i>`, `RETRACT_FILAMENT T=<i>` | Vendor macros, routed to `OPENACE_UNLOAD` semantics on ACE-fed heads. | Vendor macros, taken over on ACE heads only. | no |
| `EXTRUDE_FILAMENT T=<i>` | Vendor purge, run with the feed assist on and a verified load. | Vendor macro, taken over on ACE heads only. | no |
| `OPENACE_SELECT TOOL=<n>` | What every `T<n>` calls; usable directly. | Same as T<n>. | no |
| `OPENACE_UNLOAD HEAD=<h> [TO_UNIT=1]` | Unload a head back toward its ACE; TO_UNIT parks it at the ACE (eject). | none | no |
| `OPENACE_SET_CLEARANCE HEAD=<h> MM=<n>` | Write a head's hub clearance by hand instead of measuring it. Normally the first adaptive load on a route measures how far the hub is and saves it; this is for when you already know the number. It is stored exactly like a measured one, against the current route, so it stops being trusted the moment the route changes. Refused on a head with no ACE slot wired to it, and during a print. | none | no |
| `OPENACE_LOAD_DIRECT HEAD=<h> [TEMP=<c>] [PRIME=<mm>] [DONE=1]` | A head fed by a spool on top of it rather than by an ACE. Without `DONE`: select that head, park it and heat it, then say so and wait. With `DONE=1`: check its sensor if it has one, prime, record the load and return the head to standby. `TEMP` overrides the filament identity's own temperature. `PRIME` defaults to the printer's grip-to-nozzle distance (80 mm on the ZR-Ultra), sent in steps of at most 10 mm; `PRIME=0` extrudes nothing. Refused on an ACE-fed head (use `T<n>`) and while a print is running. | none | no |
| `OPENACE_RECOVER [HEAD=<h>] [CONFIRM=1] [CLEAR_PAUSE=1] [FORGET=1] [EMPTY=1]` | Reconcile loaded state, resolve pending stops, confirm/forget a load, drop a pending swap retry. `HEAD=<h> EMPTY=1` records the head as empty on your word (for a head with no sensor, after you pull hand-loaded filament); refused if a sensor still sees filament. | none | no |
| `OPENACE_STATUS` | Topology, maps, loaded state, learned hub clearances, route fingerprints. | none | no |
| `OPENACE_ASSIST_OFF` | Stop persistent feed assist with a confirmed stop. | none | no |
| `OPENACE_ACE_RETRACT UNIT= SLOT= MM= CONFIRM=1` | Maintenance: pull a slot back a bounded distance at the ACE only (e.g. seat a filament before RESUME). | none | no |
| `OPENACE_ACE_FEED UNIT= SLOT= MM= CONFIRM=1` | Maintenance: push a slot forward a bounded distance (1..300 mm) at the ACE only, even when the slot reads empty (e.g. push the last of a spool out of the unit's gears). Nothing is measured and no record changes. | none | no |
| `OPENACE_QUALIFY STAGE=...` | Maintenance and measurement: step-by-step supervised filament moves (clear a jam, measure a hub path, test capture/reverse). It grants nothing and gates nothing; it reports what it observed as candidate measurements for the operator to put into the config (nothing is written automatically). | none | no |

## Configuration and topology (persisted)

| Command | Purpose | Slicer |
|---|---|---|
| `OPENACE_ASSIGN_SLOT UNIT= SLOT= HEAD=<head>\|none` | Say which head an ACE slot feeds, without naming a tool: openACE picks the tool number (and keeps the existing one when the slot is moved). `HEAD=none` unassigns the slot. This is what a screen uses. |
| `OPENACE_MAP_TOOL TOOL= HEAD= [UNIT= SLOT=]` / `OPENACE_UNMAP_TOOL` | Define a printer tool as a source plus a head. With `UNIT` and `SLOT` the tool is fed from that ACE slot; without them it is loaded by hand. **Defining a tool IS declaring the route**: there is no separate wiring step, and which head a slot reaches is whatever its tools say. One rule is enforced: an ACE slot cannot fork, so the same slot may not appear with two different heads. Several slots may feed one head (the hub), and several tools may share one source. Re-running `MAP_TOOL` for an existing tool replaces its source in one step. | no |
| `OPENACE_SET_FILAMENT HEAD= [UNIT= SLOT=] MATERIAL= COLOR=RRGGBB TEMP= [BED= VENDOR= LINE= COLOR_NAME= | NAME=] [SPOOL_ID=]` | The fully addressed native identity command (COLOR without `#`: Klipper treats `#` as a comment). The display name is built as `<VENDOR> <LINE> <MATERIAL> <COLOR_NAME>`, e.g. `VENDOR=Sunlu LINE=Basic COLOR_NAME=Green` gives "Sunlu Basic PLA Green"; the parts are kept separately and the name follows a later material change. `NAME=` is a free-form alternative for a spool that fits no pattern; give one or the other. Front ends that know openACE topology use it; Orca uses the AFC lane commands above. | no |
| `OPENACE_RENAME_UNIT` | Display name. | no |
| `OPENACE_UNIT_ACCEPT` | Adopt a replacement ACE after an identity change. | no |
| `OPENACE_RESET_STATE [FORCE=1]` | Discard an unreadable stored state. | no |

## Job map maintenance

| Command | Purpose | Slicer |
|---|---|---|
| `OPENACE_JOB_MAP` | Re-establish the job map for a print openACE did not see start (after a restart or resume). | no |
| `OPENACE_JOB_CLEAR` | Drop the frozen job map (also automatic on complete / cancel / error / restart). | no |

## Not registered (removed)

2026-09-20: `OPENACE_PREHEAT` (use routed `M104 T<n>`), `OPENACE_RESUME` (use `RESUME`), `OPENACE_LEARNED_PATHS`
(folded into `OPENACE_STATUS`), `OPENACE_LOAD` (use the routed `LOAD_FILAMENT` / `OPENACE_SELECT`).
2026-09-22: `MMU_SLICER_TOOL_MAP` (Happy Hare expectations vocabulary): nothing emitted it and no client takes
openACE for Happy Hare; the interop surface is AFC-shaped (`lane_data`, `SET_COLOR`/`SET_MATERIAL`) plus
`OPENACE_MAP`. The per-job expectations model stays for the purge matrix and identity checks.

## What a slicer has to know, in one line

Emit standard `T<n>` and standard `M104/M109`; read `lane_data` for the filament inventory (the flush
matrix is read from the sliced file's own header). For per-print ROUTING (sliced tool -> openACE tool) the implemented channel is `OPENACE_MAP` on
`SDCARD_PRINT_FILE`, which the print starter must pass; on the ZR-Ultra nothing passes it yet, so a
remapped print falls back to the frozen default map (live 2026-09-22: T0 printed green). The Orca side adopted OPENACE_MAP on 2026-09-22. Every other openACE command is
operator, front-end or recovery use.
