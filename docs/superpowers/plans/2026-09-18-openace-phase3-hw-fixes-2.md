# Phase 3 hardware fixes, round 2: what the ZR-Ultra said before the first load

Status: APPROVED by Codex 2026-09-18 (v4 + the outer-state cleanup invariant). Software plan only: capture and unload hardware qualification stay pending. Branch `phase3-hw-fixes-2` from
main `da16fb4`. Spec: `docs/superpowers/specs/2026-09-12-openace-design.md` (section 2 step 5,
section 7 ZR-Ultra table). Evidence: read from the ZR-Ultra on 2026-09-18 with the ACE tubes connected
slot n -> head hn, all four toolhead switches clear, one spool in ACE slot 0, tool 2 on the carriage.
Nothing has moved.

## Findings (D3-D6)

| # | Finding | Evidence on the machine | Effect today |
|---|---|---|---|
| D3 | Dock-sensor polarity is inverted in `ZrUltraPrinter`, and no dock sensor is configured at all | `docked2` = False with tool 2 on the carriage, `docked0/1/3` = True; vendor `_CHECK_AND_LOCK` refuses to lock when `docked<T>.filament_detected == False` ("tool is not properly placed on the mounting bracket"); `dock_sensor_default()` is defined and never called; `_dock_sensors()` returns only explicit `dock_sensor:` options | `_read_dock` returns None, so `select_head` and the already-active path refuse every selection; with the sensor configured, a mounted head reads "not mounted" and a docked one "mounted" |
| D4 | Default macro names for `unload_prep`/`purge`/`wipe` do not exist on the ZR-Ultra | full `gcode_macro` list scanned: no `SM_UNLOAD_PREP`, `SM_PURGE`, `CLEAN_NOZZLE`; present: `WIPE_NOZZLE`, `_TIP_SHAPE_RETRACT` (`MATERIAL=`, `CLASS=`, `T=`; assumes hotend at temperature; stores the chosen class in its `result` variable), no parametric purge (vendor `EXTRUDE_FILAMENT` is fixed 100 mm at 220 C, then wipes and DOCKS) | preflight refuses `finish_load` until an operator points the names somewhere; there is nowhere to point `purge` |
| D5 | `park` default is `PARK_CURRENT_TOOL`, which UNLOCKS the tool into its dock | `PARK_CURRENT_TOOL` = `_UNLOCK_TOOL T=current` + retry; spec 2.5: park = "the active head at the purge position (a prerequisite of every unload or load)" then feed, purge, wipe with the head mounted | the coordinator would feed, purge and wipe with no tool on the carriage and nothing re-mounts it |
| D6 | The toolhead switch is the INLET switch, before the drive gears; a first load's purge volume is None -> `PURGE=0.0` | `filament0` = `T0:PC13`; its configured `insert_gcode` (wondermaker+) only prints "Filament detected on T0. Use Load on the screen" outside a print and cancels the delayed pause -- the stock chain (`ACTIVATE_EXTRUDER` / `filament_insert` 15 mm / `T0` / `M109` / `PARK_CURRENT_TOOL`) is commented out, so `filament_insert` is NOT called by the hook; vendor `LOAD_FILAMENT` pushes 100 mm at F400 starting from wherever the operator left the filament | feed-to-sensor leaves filament at the inlet; `finish_load` extrudes nothing; head recorded `loaded(BOTH)` with no filament at the nozzle |

Facts that shape the fix (all read on the machine 2026-09-18):

- **Sensor-to-grip gap.** The extruder is a 50:10 geared direct drive (`gear_ratio: 50:10`), so the
  ACE cannot push filament through idle gears; the gears must TURN to take it. The distance from the
  switch to the gear nip is unknown and is measured by the operator (procedure below).
- **Nip-to-nozzle is unknown too.** The vendor's 100 mm is the length `LOAD_FILAMENT` pushes from an
  operator-inserted start, not a measurement; it is the STARTING VALUE for `load_mm` and is qualified
  on device (first load: observe extrusion at the nozzle; adjust).
- **Runout hooks on the inlet switch.** `runout_gcode` schedules `PAUSE` through
  `delayed_gcode delayed_pause<n>` 2.5 s after the switch goes clear, when the sensor is `enabled`. The
  vendor's `_ENABLE_SENSOR` (called from its tool-change chain) enables only the active tool's sensor
  and disables the others, so selection CHANGES enabled states. Retracting past the switch during an
  unload can therefore queue a `PAUSE`.
- **Axis limits.** `stepper_x` -15..312, `stepper_y` -3..350, `stepper_z` -5..305. The vendor purge
  position `X-13 Y80` is inside them. The vendor uses it with the selected tool's gcode offset active
  (`_OFFSET_SET` after selection), and so will openACE: park runs after selection, with the same
  offsets, in the same coordinate frame as `EXTRUDE_FILAMENT`.
- **Extrusion limits.** `max_extrude_only_distance: 1000`, `min_extrude_temp: 175`, 1.75 mm filament
  (2.405 mm^3 per mm).

## Design decisions (rulings for review)

### R-D3 Mounted evidence: one predicate, fail closed

`mounted(head)` is true when, read fresh in ONE pass: (a) `toolhead.extruder` is the head's extruder;
(b) the head's dock switch object exists and its `filament_present` reads exactly `False`; (c) the hall
object exists and its `Raw` is a finite number with `3450 <= Raw <= 6000` -- the vendor's own
predicate, `_check_hall_sensor` rejects `Raw > 6000 or Raw < 3450`, endpoints accepted. Anything
missing, unreadable, non-finite or outside the band = not mounted, and `mount_evidence(head)` names
the failing piece ("dock switch 'filament_switch_sensor docked0' reads True: tool is in its dock",
"hall object 'custom_hall' missing", "hall Raw 6001 outside 3450..6000"). `snapshot().mounted`,
`select_head`'s completion check and the post-park check (R-D5) all call this one function.

Configuration: `[openace_head] dock_sensor` defaults to `filament_switch_sensor docked<n>` on the
zr_ultra adapter (`dock_sensor_default` is finally called from `_dock_sensors()`); `[openace]
mount_hall: custom_hall` and `mount_hall_band: 3450, 6000` default for zr_ultra. Polarity is a
per-adapter fact documented in the adapter ("`docked<n>` means IN THE DOCK"), not a generic option.

Tests: polarity (docked False + hall in band + active = mounted; docked True = not), endpoints 3450 and
6000 mounted, 3449 and 6001 not, `Raw` NaN/None/string not, missing dock object not, missing hall
object not, each with the evidence string naming the piece; full-extra test that the defaults are wired
with no `dock_sensor:` in config.

### R-D4 Real entry points as defaults; purge shipped by openACE

zr_ultra defaults become `wipe = WIPE_NOZZLE`, `unload_prep = _OPENACE_ZRU_UNLOAD_PREP` (task 3b),
`purge = _OPENACE_ZRU_PURGE`, `park = _OPENACE_ZRU_PARK`. The `_OPENACE_ZRU_*` macros live in
`config/openace-zr_ultra.cfg` (installed template), so a fresh install has them and the adapter's macro
scan sees them; preflight names the missing macro when the template was not installed. All stay
PENDING in `DEFAULT_MACROS` and token-gated by `verified_actions` until their on-device row passes.

### R-D5 `_OPENACE_ZRU_PARK` and the post-park mount check

The macro: refuse (`action_raise_error`) unless `xyz` is homed -- it never homes inside a filament
change; `SAVE_GCODE_STATE NAME=_openace_park`; `G90`; `G0 X-13 Y80 F6000`; `M400`;
`RESTORE_GCODE_STATE NAME=_openace_park` without `MOVE=1` (restores modal state, does not move back).
The tool stays mounted.

Adapter `park()`: after the motion barrier it calls `mounted(head)` and emits `ACTION_FAILED`
("head h0 is no longer mounted after park: <evidence>") instead of `ACTION_DONE` when it is false.
The coordinator needs no change for this: a failed park already stops the operation before
`unload_prep`, retract and feed. Regression: a printer sim whose dock switch flips to True during park
-> no `unload_prep`, no `feed`, operation fails at `park`.

### R-D6 Three distances, three names, and a capture with NO simultaneous motion

| Name | Where | Meaning | Value |
|---|---|---|---|
| `feed_to_sensor_mm` | coordinator config (existing) | ACE bound for the feed that ends on the inlet edge | unchanged |
| `capture_mm` | `[openace_head]` (NEW, per head, INTEGER mm) | inlet switch to gear nip, plus margin | operator-measured; 0 = refuse |
| `capture_step_mm` | `[openace_head]` (NEW, INTEGER mm) | the largest COMMANDED relative displacement between ACE and extruder | default 5, allowed 1..10, gated by `capture:<head>:<step>` |
| `load_mm` | `_OPENACE_ZRU_PURGE` variable | gear nip to nozzle, pushed by the extruder alone | 100 (vendor push length, NOT a measurement; qualify) |
| `PURGE` | `_OPENACE_ZRU_PURGE` parameter, mm^3 | slicer flush volume after the load | from expectations; 0 on a first load |

**Why sequential.** Two motors pushing one filament need either matched speeds or a measured
compliance, and openACE has neither: the ACE 2 feed speed units are unverified and PTFE slack is not a
number. So the capture never moves both at once. It alternates, and each half-step is an existing,
already-tested primitive:

```
# whole millimetres only: Ace2Driver._move() sends int(length_mm), so both motors are commanded the
# SAME integer d; steps = capture_mm // step, remainder = capture_mm % step (its own final step when > 0)
for i, d in enumerate(steps):                              # d in 1..capture_step_mm, integer
    ACE:      bounded feed of d, op_id `<op>:capture:<i>:ace` -> _motion(...) waits MOTION_DONE/FAULT, then confirmed stop
    extruder: printer.extrude(head, d, `<op>:capture:<i>:ext`) -> _action(...): synchronous script with the
                                             motion barrier, ACTION_DONE/ACTION_FAILED
```
Tests assert the ENCODED lengths on the emulator's wire and in the extruder script for every step,
including the remainder step (e.g. capture 23, step 5 -> 5,5,5,5,3), that no step encodes 0, and
that each half-step carries its own submission id.

What one step COMMANDS (not what it proves): the ACE is commanded d mm; the extruder is then
commanded d mm. Motor completion establishes that each motor ran its command, nothing more -- it does
not establish that the filament advanced, that the gears gripped, or that a blocked feeder stalled
and said so. The design bounds the COMMANDED relative displacement between the two motors to
`capture_step_mm` at every instant; whether that bound is physically acceptable on this head is
established only by the supervised qualification below, and capture on a head is GATED on it:
`verified_actions` carries `capture:<head>:<step>` (e.g. `capture:h0:5`), the step size the operator
qualified. Capture refuses when the token is absent or when the configured `capture_step_mm` exceeds
the qualified step; raising the step requires re-qualification.

**Supervised capture qualification** (its own acceptance row, before the first combined load): with
the tube connected, the head at load temperature and the extruder stationary, one ACE step of
`capture_step_mm` against the nip, then one extruder step. The operator records what they observed
(feeder behaviour, inlet, whether filament advanced) and, if acceptable, adds `capture:<head>:<step>`
to `verified_actions`. The row records the step size; it is the only thing that makes the bound mean
anything physically.

**`printer.extrude(head, mm, op_id)`** (NEW on the Printer protocol, optional; an adapter without it
refuses loads on heads with `capture_mm`): runs `_OPENACE_ZRU_EXTRUDE MM=<d>` through `_run_script`,
so it has the barrier, the abort checks and the shutdown rule every action has. The macro:
`SAVE_GCODE_STATE NAME=_openace_extrude`; `M220 S100`; `M221 S100` (so the commanded length IS the
physical length regardless of the caller's speed/flow overrides); `M83`; `G92 E0`;
`G1 E<MM> F390`; `M400`; `RESTORE_GCODE_STATE NAME=_openace_extrude` (restores M82/M83, M220, M221,
feedrate). A macro that raises part-way never reaches its own RESTORE, so the ADAPTER owns the error
path: the ADAPTER saves a fresh OUTER state of its own before every bracketed invocation
(`SAVE_GCODE_STATE NAME=_openace_outer_<seq>`, a per-invocation name), then runs the macro, and after
a failure -- only when the printer is not shut down -- runs `RESTORE_GCODE_STATE NAME=_openace_outer_<seq>`
(never `MOVE=1`) in its own guarded call. Because the save is the adapter's and happens before the
macro's template is rendered, a validation error raised inside the macro before ITS save can never
restore an older operation's state (Codex sign-off invariant). Regression: successful invocation ->
caller changes modal state -> next invocation fails before the macro's own SAVE -> the caller's
current state is intact. The restore runs, keeping the
ORIGINAL error as the reported reason and appending "gcode state restored" / "could not restore
gcode state: <e>" to it. Tests: a failure injected after M83/M220 S100/M221 S100 have run leaves
M82/M220/M221 as the caller had them and reports the injected error; on shutdown nothing is
dispatched. Note `M221` on this machine is a vendor macro (`rename_existing: M99221`) that calls the
native handler and, only when `T=` is given, saves a per-tool flow variable; openACE calls it without
`T`, so it is the native effect. `M220` is native. The bracket refuses when `MM` is not finite, <= 0 or > `capture_step_mm` upper bound (10), or below
`min_extrude_temp`. Tests evaluate the macro through the printer sim's template engine with
non-default M82, M220 S50 and M221 S200 in effect and assert the emitted E distance and the restored
state, and that a refusal emits no motion. `_OPENACE_ZRU_PURGE` uses the same state bracket.

**Ordering inside `_change_filament`:** edge stop confirmed -> `_heater_ready(load_temp)` (actual
readiness, right before any extrusion) -> capture loop -> `finish_load`. Preflight (R-preflight)
validated every number before selection; readiness is re-checked here because a preflight cannot
know the temperature a head will have after park.

**Failure paths** (each with a test): ACE rejection of a step -> fail at `capture`, extruder is not
moving; ACE fault/timeout/disconnect on a step -> fail at `capture`, stop issued/confirmed by the
existing unresolved-stop rules; extruder step ACTION_FAILED (barrier failed, shutdown, macro error)
-> fail at `capture`, `printer:motion` stays reserved through the existing `_motion_uncertain` path;
abort between steps -> checked before every half-step, fail at `capture`; any failure leaves the head
`unknown` with filament between switch and nip, and recovery asks the operator as it does today. A
failed capture prevents load, purge and wipe. There is no "queued extrusion outstanding" state to
reason about: every extruder half-step returns only after its barrier.

**Timeouts:** per ACE step `capture_step_timeout_s` (default 15 s, fixed, not derived from speed
units); per extruder step the existing `action_timeout_s`. Total capture time is bounded by
`steps * (both)`, and a load whose capture exceeds it fails rather than continues.

### R-preflight Every load number checked before anything moves

`_preflight` (coordinator, before selection/park/feed) receives the resolved head, the load TARGET
temperature and the purge volume and checks: `capture_mm` finite and > 0 (else "set capture_mm for
head h0 in [openace_head h0]"), `capture_step_mm` finite in 1..10, `purge_mm3` finite and >= 0, and the
adapter's `preflight_load(head, target_c, purge_mm3)`: `target_c >= min_extrude_temp` (the TARGET;
a cold head is a valid start), `load_mm + capture_mm + purge_mm3/2.405 <= max_extrude_only_distance`,
all four `_OPENACE_ZRU_*` macros registered. Actual readiness (current temperature inside the band) is
checked by `_heater_ready` immediately before capture and again before `finish_load`, as today.
Regression: a cold first load passes preflight and heats; a target below `min_extrude_temp` is refused
before selection.

`_OPENACE_ZRU_PURGE PURGE=<mm3>`: refuse below `min_extrude_temp` (current, at run time); refuse a
non-finite/negative `PURGE`; refuse when `load_mm + PURGE/2.405 > max_extrude_only_distance`; the
same `SAVE_GCODE_STATE`/`M220 S100`/`M221 S100`/`M83`/`G92 E0` bracket; `G1 E<load_mm> F400`;
`G1 E<PURGE/2.405> F300` when > 0; `M400`; `RESTORE_GCODE_STATE`. Completion proves the qualified
procedure ran, not nozzle flow.

### R-runout Head-scoped sensor quiet around filament manipulation

Not at operation entry. The adapter quiets ONLY the destination head's switch, and only around
filament manipulation: `quiet_sensor(head)` is called by the coordinator after selection and park (so
the vendor's `_ENABLE_SENSOR` effects are already in place), records that sensor's `enabled` as the
vendor left it, runs `SET_FILAMENT_SENSOR SENSOR=<name> ENABLE=0`, and cancels an already-scheduled
`delayed_pause<n>` when that object exists. `restore_sensor(head)` restores the recorded state on every
exit of the operation: success, `_fail`, abort -- including the partial-setup case where disabling
succeeded and cancelling the delayed pause failed (the sensor is restored, the operation fails before
feed). On shutdown G-code dispatch is unavailable: the adapter
logs "sensor <name> left disabled by shutdown", records it in status (`sensors.action`) and does NOT
raise, so the original failure is what the operator sees. Presence events still arrive during the quiet
(the hook is on `note_filament_present`, which runs regardless of `enabled`).

Tests: quiet after selection keeps the newly selected head's sensor disabled only for the operation and
restores exactly what the vendor set; selection flipping enabled states before quiet is honoured;
quiet failing (no such sensor) fails the operation before feed; abort restores; a scheduled
`delayed_pause` is cancelled; shutdown leaves the sensor disabled with the status note and the original
error intact.

### R-3b Unload prep must clear the gear nip (not exercised by step 3)

`_TIP_SHAPE_MOVES` nets -57 mm (pla/abs/soft) or -27 mm (petg) at the extruder (fix round 3: the
sum of the PETG branch's E moves, 15+25-40, +10/-10 x3, +35/-35, -27, is -27; the vendor's own
"net -67" comment on that branch is wrong), less than
`load_mm`, so after tip shaping the filament is still in the gears and the ACE retract would have to
back-drive the gearbox. Everything is resolved and validated BEFORE any tip-shaping motion, in
Python, where it is testable:

- The adapter's `unload_prep(head, material, op_id)` classifies `material` with a table that mirrors
  the vendor's (`TPU/TPE -> soft`, `PETG/PCTG/PET -> petg`, `ABS/ASA/HIPS/WOOD -> abs`, other known
  materials -> `pla`); an EMPTY material is refused with "set the filament identity
  (OPENACE_SET_FILAMENT) before unloading" -- fail closed rather than the vendor's temperature guess.
  It looks up the class's net retraction (`{pla: 57, abs: 57, soft: 57, petg: 27}`, the SUM OF THE E
  MOVES of each `_TIP_SHAPE_MOVES` branch read 2026-09-18, pinned by a unit test against the move
  lists; re-checked by the unload hardware row), computes `remainder = load_mm + capture_mm + 10 - net`, validates it
  finite, > 0 and <= `max_extrude_only_distance`, checks current temperature >= `min_extrude_temp`,
  and only then emits ONE bracketed script: `_OPENACE_ZRU_UNLOAD_PREP CLASS=<c> NET=<net>
  REMAINDER=<r>`.
- `_OPENACE_ZRU_UNLOAD_PREP`: state bracket (SAVE, M220 S100, M221 S100, M83, G92 E0 -- so the fixed
  net table is not invalidated by caller overrides); `_TIP_SHAPE_MOVES CLASS=<c>` directly (the
  E-moves-only vendor macro the net table mirrors, so the class the adapter validated is the class
  that runs); `_OPENACE_ZRU_UNLOAD_CLEAR CLASS=<c> REMAINDER=<r>`; RESTORE.
- `_OPENACE_ZRU_UNLOAD_CLEAR` is rendered after tip shaping ran: it validates its own `CLASS` and
  `REMAINDER` and retracts `REMAINDER`. (Fix round 2: it no longer verifies
  `_TIP_SHAPE_RETRACT.result`. The vendor's wrapper sets `result`/`source`/`material`/`slot` ONLY on
  its material-detection path; called with `CLASS=` it does exactly one thing, `_TIP_SHAPE_MOVES
  CLASS=`, and sets nothing -- its own trailing comment says so -- so the check compared against a
  stale value from an earlier touchscreen unload. `_TIP_SHAPE_RETRACT` is out of the chain entirely;
  `preflight_load` and the unload preflight require `_TIP_SHAPE_MOVES` by name. The vendor's
  unload-temperature boost (`unload_temps`, detection path only) is NOT applied by openACE, whose
  unload temperature is the loaded identity's nozzle temperature -- a policy to settle at unload
  qualification.)

Tests: adapter-level for the classification, the empty-material refusal, the remainder arithmetic and
that an invalid input emits NO script at all; template-level (through the sim's engine) for
consecutive PLA then PETG runs using each run's own class, and for the `result` mismatch refusal.
The unload row stays unqualified until its own hardware check; the first-load acceptance does not
depend on it.

## Live audit of every name the adapter uses (2026-09-18, 297 registered commands, 203 objects)

| Name | Used for | On the ZR-Ultra |
|---|---|---|
| `_CHANGE_TOOL`, `PARK_CURRENT_TOOL`, `WIPE_NOZZLE`, `_TIP_SHAPE_RETRACT` | vendor actions | registered macros |
| `SM_UNLOAD_PREP`, `SM_PURGE`, `CLEAN_NOZZLE` | current defaults | MISSING (D4) |
| `M104`/`M109` with `rename_existing` -> `M99104`/`M99109` | heater primitive | registered, "Renamed builtin" |
| `SET_FILAMENT_SENSOR`, `UPDATE_DELAYED_GCODE`, `SAVE_GCODE_STATE`, `RESTORE_GCODE_STATE`, `M83`, `G92`, `M400`, `M220` | new macros / sensor quiet | native, registered |
| `M221` | state bracket | VENDOR MACRO (`rename_existing: M99221`); native effect when called without `T` |
| `SDCARD_PRINT_FILE`, `CANCEL_PRINT` | lifecycle wraps | registered, already openACE-wrapped |
| `T0`..`T3` | ownership scan | `gcode_macro`s |
| `toolhead`, `configfile`, `virtual_sdcard`, `print_stats`, `extruder`..`extruder3`, `save_variables`, `webhooks` | lookups | objects |
| `custom_hall` | R-D3 hall band | object (`Raw`, `Raw_smooth`, `last_toolhead_position`) |
| `filament_switch_sensor filament0..3`, `docked0..3` | presence, mount evidence | objects |
| `delayed_gcode delayed_pause0..3` | pause cancellation | configured, but NOT in Moonraker's object list (no `get_status`); the adapter checks with `printer.lookup_object`, never the Moonraker list |
| `mmu` | Happy Hare detection in lifecycle | absent, expected |

Missing prerequisites become NAMED preflight refusals (task 3): each macro and object the selected
action chain needs is checked by name before motion, and the refusal says which one.

## Operator procedure to measure `capture_mm` (h0, before task 4 is deployed)

1. Printer idle and cold. Push a straight length of filament by hand into h0's inlet until Klipper
   reports `filament0` present (Claude watches the sensor and calls it).
2. Mark the filament at the inlet, keep pushing until the gear nip stops it, mark again.
3. Pull it out. Distance between the marks + 10 mm margin = `capture_mm` for h0.

## Tasks

1. **Machine facts into the research memo** (`docs/research/target-environments.md`): dock polarity
   with the `_CHECK_AND_LOCK` quote, the exact hall predicate, real macro names and what each does, axis
   limits vs the purge position and the offset frame, `filament0` runout/insert behaviour (no auto-load
   on this machine), gear ratio and extrusion limits, `_TIP_SHAPE_MOVES` net retractions per class.
2. **Adapter, D3**: `mounted()` + `mount_evidence` + dock default + hall option; tests as listed.
3. **Adapter, D4/D5/runout**: new defaults; `_OPENACE_ZRU_PARK` and `_OPENACE_ZRU_PURGE` in the
   template; post-park mount check; `preflight_load`; `quiet_sensor`/`restore_sensor`; tests as listed.
3b. **Unload wrapper**: `_OPENACE_ZRU_UNLOAD_PREP` in the template, default pointed at it; macro-level
   test of the retraction arithmetic through the printer sim's gcode capture.
4. **Coordinator, D6**: `capture_mm`/`capture_step_mm` per head into `HeadCapabilities`; R-preflight;
   the sequential capture loop using `printer.extrude` (optional on the protocol: an adapter without
   it refuses loads on heads with `capture_mm`; heads without `capture_mm` are refused naming the
   option); `_OPENACE_ZRU_EXTRUDE` in the template; coordinator tests with the printer sim and the ACE
   emulator for: step ordering and count (ACE d, stop confirmed, extruder d, ..., total = capture_mm,
   last step = remainder), readiness re-check before the first step, ACE rejection / fault / timeout /
   disconnect on a middle step, extruder ACTION_FAILED on a middle step keeps `printer:motion`
   reserved, abort between half-steps, capture failure prevents purge/wipe; the supervised capture
   qualification row in the acceptance doc; extraction gate stays green. `docs/testing/phase3-acceptance.md` step 3 rewritten: measure `capture_mm`; declare
   wiring/map/filament; first LOAD on h0 with the operator at the machine (load only: there is no
   `OPENACE_UNLOAD` yet, unload is exercised by the same-head swap in step 4, and the row says so).
5. **Correspondence + gate**: `scripts/sync_plan_correspondence.py`, `make lint test`, Codex review
   of the diff, deploy with a Klipper PROCESS restart, re-verify identification/D1/D2 before step 3.

## Out of scope (recorded, not done here)

- `OPENACE_LOAD`/`OPENACE_UNLOAD` manual commands from the spec's command table: after step 3.
- Feed assist on ACE 2 (R21) and any change to the ACE driver.
- Auto-discovery / no-file-edit configuration (user: after minimum functionality).
