# openACE's own tip shaping, and running without WM+ (TIP-01, REL-04)

Status: design accepted by review round 2 (YES); revision 5 (implementation review: arm at the recipe's M400, one homing call, cold-head fallback); revision 4 adds the reviewer's notes and the implementation plan (§8); owner answered Q1 and Q3, 2026-11-30, for adversarial review. Docs only. Base: `rebuild` at 0dcc9eb
(the PLA net already reads 110, a481e3a).

Owner decisions:
- WM+ and openACE keep parallel tip-shaping implementations; both follow one shared recipe,
  `docs/reference/tip-shaping-recipe.md` (v1, with a JSON block).
- R1: on the ZR-Ultra openACE **may use** WM+ macros when present and **must not require** them.
- Per-material and user-defined tip shaping are R1.
- Q1 (owner, 2026-11-30): "openACE can manage its own when it is active." openACE **always** uses its
  own executor; WM+ runs its `_TIP_SHAPE_*` macros only when openACE is absent. No macro mode, no
  version gating; WM+ still mirrors the recipe JSON and runs its own drift test.
- Q3 (owner rule, zero-config): ACE setup only via commands or the screen, never config edits; user
  tip profiles live in saved state only.

"Stock" below means the vendor's ZR-Ultra firmware configuration, checked against WM+'s preserved
copy `Wondermaker_plus:config/stock/*.cfg` at 53d7bbe (read with `git show`; there is no stock copy in
this repo). "WM+-only" means it exists only in `config/live/*` or WM+'s Klipper extras.

---

## 1. Inventory: what openACE calls or reads on the ZR-Ultra

| # | Name | Where openACE uses it | Stock? | Verdict |
|---|---|---|---|---|
| 1 | `_TIP_SHAPE_RETRACT` (+ `_TIP_SHAPE_MOVES`, its `result` variable) | `openace_printer_zr_ultra.py:131` `VENDOR_TIP_SHAPE`; checked `:213-227`, `:500-540`; run by `_OPENACE_ZRU_UNLOAD_PREP` (`config/openace-zr_ultra.cfg:266-286`) and `unload_prep` `:542-570` | **no** (not in `config/stock`) | **WM+-only: openACE stops calling it** (§2) |
| 2 | `NET_RETRACT_MM` | `openace_printer_zr_ultra.py:139` | — | a hand copy of #1's nets; removed (§2.4) |
| 3 | `_OPENACE_ROLLBACK_ASSIST_ON/OFF` | openACE's own commands (`openace.py:2162-2165`, `:4595`, `:4623`), called from inside WM+'s `_TIP_SHAPE_MOVES`; `unload.py:423`, `:716-760` | openACE | the coordinator arms/disarms directly (§2.5); the G-code commands stay as inert shims for at least one release (§2.6) |
| 4 | `wmp_recovery.z_reference_valid`, `_WMP_HOME_Z_BOTTOM` | `_OPENACE_ZRU_PARK` homing branch (`config/openace-zr_ultra.cfg:87-108`) | **no** | **WM+-only** (§3.1) |
| 5 | `_CHANGE_TOOL T=<physical>` | `DEFAULT_MACROS` `:110`, `_selection_command` `:193` | yes (`stock/change_macros.cfg`) | stock; WM+ patches it, so behaviour without WM+ needs a hardware check (§3.2) |
| 6 | `WIPE_NOZZLE` | `wipe` default (`openace_adapter_zr_ultra.py:105-107`) | yes (`stock/fz-wipe-nozzle.cfg`) | stock |
| 7 | `M109`/`M104` vendor macros (logical `T` via `box_modify_t<n>`) | scoped to the physical head during tip shaping (`:450-485`); heater primitive bypasses `box_modify` (`openace_heater.py:14`) | yes (`stock/macros.cfg`) | stock; own tip shaping no longer needs the scope (§2.3) |
| 8 | `save_variables` `box_modify_t<n>` | read for the vendor `T<n>` chain and start-print meshing (`status.py:94`, `openace.py:2804`) | yes | stock |
| 9 | `RESUME` variables `resume_temperature<n>`, `resume_bed` | `prepare_resume_handoff` `:342-370` | yes (`stock/macros.cfg:219-225`) | stock |
| 10 | `PAUSE` (`rename_existing: BASE_PAUSE`), states `PAUSE_STATE`/`PAUSE`/`PAUSEPARK` | `pause_macro_owns_native` `:376`, `after_start_replay` `:306` | yes | stock; WM+ rewrites PAUSE, so the `pause_resume.is_paused` needle is checked on both (§3.2) |
| 11 | `delayed_gcode delayed_pause<n>` | `_cancel_vendor_runout_pause` `:295` | yes (`stock/extruder<n>.cfg`) | stock |
| 12 | `filament_switch_sensor filament<n>`, `docked<n>`, `path_<n>`; `custom_hall`; `neopixel T<n>_RGB` | sensors, mount evidence, LEDs (`:173-190`, `:245-293`, `:400-445`) | yes (`stock/extruder<n>.cfg`, `hub.cfg`, `printer.cfg`) | stock |
| 13 | `START_PRINT`, `CANCEL_PRINT`, `LOAD_FILAMENT`, `UNLOAD_FILAMENT`, `T<n>` | wrapped by the lifecycle and command takeover (`openace_adapter_zr_ultra.py:44-93`, `openace_lifecycle.py`) | yes | stock |
| 14 | `_OPENACE_ZRU_*` (PARK, FEED_POSITION, EXTRUDE, RETRACT, PURGE, UNLOAD_PREP, UNLOAD_CLEAR, ASSIST_PULL) | `config/openace-zr_ultra.cfg` | openACE | openACE's own; only #1 and #4 inside them reach WM+ |
| 15 | WM+ `wm_material`, `_WMP_WITHDRAWAL_CHECKPOINT`, `_WMP_TIP_PHASE_REPORT` (`openace_phase_report`) | **not read by openACE** (grep: no reference); WM+'s macro uses them internally | no | none |

Result: two WM+-only dependencies, both reached through openACE's own macros: tip shaping (#1) and
unhomed-park homing (#4). Everything else is stock or openACE's own. Two stock macros that WM+
replaces (#5 `_CHANGE_TOOL`, #10 `PAUSE`/`RESUME`) behave differently with and without WM+ and need a
hardware pass without WM+ (H4).

---

## 2. openACE's own tip shaping

### 2.1 Data
- **Shipped recipe**: `openace/recipes/tip_shaping.json`, byte-for-byte the JSON object of
  `docs/reference/tip-shaping-recipe.md` §6 (recipe v1), loaded at start-up and validated (§2.7).
  `recipe_version` is published (§4).
- **Schema additions for v2+ (optional, absent in v1)**: per move `{"e": mm, "f": mm/min,
  "fan": 0..1, "dwell_s": 0..30}` as an alternative to `[e, f]`; per profile `"unload_temp_c"`.
  v1 has no fan or dwell, so its executor runs none (identical to WM+). **Fan fields are refused**
  (in the shipped file and in user profiles) until H6 identifies which fan `M106` drives on the active
  head (finding 8).
- **Drift test** (`tests/contracts/test_tip_recipe_drift.py`): parses the fenced ```json block in the
  recipe document and asserts it equals the shipped file; recomputes forward/reverse/net per class from
  its moves and asserts the stated numbers. WM+ mirrors the JSON and runs its own drift test against
  its macros; there is no runtime coupling between the two.

### 2.2 Profiles
A **profile** = name, moves (ordered, with `M400` barrier markers), optional unload temperature (else
the material table), optional fan (v2, after H6). Sources:
- **built-in**: the recipe's classes `pla`, `abs`, `soft`, `petg` (read-only, named `recipe:pla` etc.);
- **user**: saved state only (`openace_state`, persistence feature `tip_profiles`), created by
  command or screen (owner Q3 / zero-config rule). No config-file sections.

Commands (plain names on the screen; command names only in docs):
- `OPENACE_TIP_PROFILE SET NAME=<n> [FROM=<profile>] [MOVES="20@400,10@1500,-35@3000,|,-35@3300,..."]
  [TEMP=<C>]` (`|` = barrier; `FROM` copies then overrides);
- `OPENACE_TIP_PROFILE DELETE NAME=<n>` (refused while selected anywhere: say where);
- `OPENACE_TIP_PROFILE GET [NAME=<n>]` (one JSON line, for screens);
- `OPENACE_TIP_SELECT MATERIAL=<key> PROFILE=<n>|DEFAULT`, `OPENACE_TIP_SELECT SLOT=<A1> PROFILE=...`,
  `OPENACE_TIP_SELECT HEAD=<Head 3> PROFILE=...` (hand-fed heads).
Edits are refused while that profile is running, and never during a print's swap on a head that uses it.

**Validation** (refused with the reason, nothing saved), at SET and again at each unload (finding 5):
- name `[a-z0-9_-]{1,24}`, not starting `recipe:`; at most 32 profiles; at most 40 moves;
- each move: `e` finite, `|e| <= 150`, non-zero; `f` in 10..6000 mm/min; `dwell_s` 0..30; no `fan`
  before H6;
- per **configured head** the profile can run on (`[openace_head]` sections; heads not configured are
  skipped and the reply names them, e.g. "not checked for Head 4: not configured"):
  `|e| <= max_extrude_only_distance` and `f / 60 <= max_extrude_only_velocity` for every move, and the
  unload remainder (§2.4) in `(0, max_extrude_only_distance]`. `_extruder_settings` (base `:1298-1312`)
  gains `max_extrude_only_velocity` (Klipper's default when unset);
- at least one retracting move; **net retract** (computed, §2.4) `> 0`;
- total forward travel <= 150 mm (no purge-sized pushes hidden in a tip profile);
- `TEMP` within the heater's `min_extrude_temp .. max_temp - 5`;
- estimated duration (sum of `|e|/f` + dwell) <= 120 s.
At unload the same per-head checks run for that head only; a failure refuses the unload before heating.

### 2.3 Selection and temperature (one place, `openace/coordinator/tip_shaping.py`)
Profile for an unload of slot X (or a hand-fed head), first match wins:
1. the slot's (or hand head's) `tip_profile` override;
2. the material map: key = first word of the material, upper case (as recipe §3); a user entry wins
   over the default map;
3. the recipe's class rules (recipe §4: prefixes; `Unknown` -> temperature fallback on the head's
   target: 225..235 soft, >= 255 abs, else pla);
4. `recipe:pla`.
Unload temperature: the profile's `TEMP`, else recipe §3 (`unload_temps`, 250 default, ABS without
material 280), capped at `max_temp - 5`. With no material known, the class fallback reads the head's target; a cold
idle head (target below `min_extrude_temp`) uses the last target the print set for that head
(`HeaterRouting.last_print_target`), else 250 (implementation review). The material comes from openACE's own record (slot identity or
hand identity); `wm_material` is never needed.

**Heating (finding 4).** `heater_primitive.heat_physical_checked(index, temp, wait=True, waiter)`
(`openace_adapter_zr_ultra.py:30`) with an openACE waiter that, each poll: raises a stop when
`abort_check()` is true; fails after its timeout; and returns only when the head's temperature has
been within **±2 °C of the target for 3 s**, **cooling included** (PETG shapes at 235 after printing at
250). Heating uses `heat_timeout_s`; a **cooling** wait has its own `tip_cool_timeout_s` (new, default
180 s), because a passive 250 -> 235 °C drop on a parked head can exceed a minute. (Klipper's own
`M109` `check_busy` also waits on a drop; the waiter is openACE's so it can poll the stop and use the
tighter band and settle time.)
No vendor `M109`, so no `_unload_heater_scope` (`:450-485`).
Under the owner's rule (2026-12-01: "Actions that require ACE coordination should primarily be openACE
managed. Otherwise we should use the adapter to wrap whatever the printer's macro is."): the target
temperature is set through the printer's own physical heater handler (the preserved `M104`), which is the
wrap; the settle wait belongs to the tip shape, which is openACE-managed because it coordinates with the
ACE (rollback assist). A plain `M109` could neither see a stop nor be trusted with the head: the vendor
`M104`/`M109` route `T` through `box_modify_t<n>` and can heat another head. The "active extruder == head" check
(`:547-548`) stays and runs before heating and again before the first segment.

### 2.4 Execution and net retract
**Layering (finding 9).** The coordinator owns the sequence; the adapter only runs G-code. The adapter
gains one primitive, `run_tip_segment(head, lines, op_id)` (a bracketed script, base `_run_bracketed`
`:736`), plus `save_tip_state` / `restore_tip_state`. The coordinator's `TipShaper` loop
(`openace/coordinator/tip_shaping.py`) heats, saves state, runs the segments, arms and disarms the
rollback assist itself (no adapter -> coordinator calls), and restores state.

**G-code state (finding 1).** One named state around the whole tip shape:
1. `SAVE_GCODE_STATE NAME=_openace_tip` once, before segment 1;
2. every segment: `M83`, `G92 E0`, `M220 S100`, `M221 S100`, its moves, `M400`; segments never save
   or restore state themselves;
3. `RESTORE_GCODE_STATE NAME=_openace_tip` (no MOVE) after the last segment, on **every exit**:
   success, stop and failure (in a `finally`), **never after a shutdown** (dispatch is gone; the
   base's outer-state rule 7 applies, `openace_printer_zr_ultra.py` docstring).
`run_tip_segment` is a variant of `_run_bracketed` **without the OUTER_STATE save/restore** (it uses
`_run_script_outcome` and reports failures itself), so tip shaping has exactly one save/restore layer,
and the `_openace_tip` restore is always the **last** G-code state command of the run (after the assist
disarm). T13 asserts both: no `_openace_outer` save/restore inside tip shaping, and the final restore last,
for success, stop and failure.
This restores the print's absolute/relative E mode, its E position, and its M220/M221 factors, which an
M82 slicer depends on. Today that restore comes from `_OPENACE_ZRU_UNLOAD_PREP`'s own save/restore,
which this design removes. (`_OPENACE_ZRU_UNLOAD_CLEAR` was later removed; see section 2.4.)

**Holds (review note 1).** The `printer:motion` lease and `_unload_in_progress` (`unload.py:423`) are
held across the **whole** TipShaper run (heating through restore), not per segment. Each segment has its
own submission id `sub = <op>:tip:<n>` and `issued` record; when a segment fails or raises, the
existing check runs on **that** segment: if anything was submitted (`not _nothing_submitted(issued)`) and
the submission did not report stopped, `_hold_extruder(op, sub, ...)` keeps `printer:motion` held, as
`unload.py:478-489` does today for the single macro.

**Segments.** A profile splits at its `M400` markers. The rollback assist is armed after the barrier of
the **first marker that comes before the final pull phase** (the first marker with a pull after it):
for all four v1 classes that is the recipe's own `M400`, exactly where WM+'s macro arms, so pla and abs
run `[+20, +10, -35, -5, +25, +15] | ARM [-35, -5, -100 or -47]`. A profile with **no marker before any
of its pulls** gets a forced split before its first reverse move instead (finding 2c), so its assist is
still armed after a barrier and before its first pull. So does a profile that pulls the filament back **more than
40 mm** (`UNASSISTED_PULL_MAX_MM`, recipe v1's own -35, -5) before that marker, counting pull travel not
undone by a following forward move at its deepest point (implementation review, guard). (Revision 5, implementation review NO: the
earlier forced split before pla/abs's first pull armed the assist before the re-plunge, 2.1 s and
4.75 s of forward motion with the ACE paying out; the ACE 2 raises `assist_error` about 1 s after
pulling stops, so H1 would likely have paused. The first pulls of pla/abs now run unassisted, as they
always have under WM+.) Moves
inside a segment are queued back-to-back, as in WM+'s macro, so timing (the slow cone pulls) is
unchanged; `_OPENACE_TIP_CHECKPOINT` sits between moves (§2.5).

**Net retract** = -(sum of `e`); forward/reverse likewise. Computed from the profile, never a table:
`NET_RETRACT_MM` (`:139`) and the per-class remainder table in `auto_unload_recipe` (`:525-535`) go.
Remainder = `load_mm + capture_mm + UNLOAD_MARGIN_MM - net` for the selected profile only (today every
class is checked because the macro chose the class after the fact; openACE now chooses first). The
ACTION_DONE data keep their shape (`class` -> `profile`, `net`, `remainder`, `target`), so
`unload.py:493-511` (`tip_net_mm`, RB-25) is unchanged.

**No macro path** (owner Q1): openACE never calls `_TIP_SHAPE_RETRACT`, present or not. Removed:
`VENDOR_TIP_SHAPE` (`:131`), the `_OPENACE_ZRU_UNLOAD_PREP` macro (`config/openace-zr_ultra.cfg:266-286`)
and the `unload_prep` macro setting, the vendor-result read (`:555-562`), `_tip_classes` (`:487-498`,
replaced by §2.3), and `_unload_heater_scope` (`:450-485`). `_OPENACE_ZRU_UNLOAD_CLEAR` is removed as well
(decided 2026-12-01: a pre-release leftover; nothing called it, and the pull-back after the tip shape is
the coordinator's own, through `_OPENACE_ZRU_RETRACT`). It is no longer a required macro.

### 2.5 Rollback assist, stops and fan
**Arming (finding 2).** Before the armed segment (§2.4: after the first marker before the final pull
phase, or before the first pull when the profile has no such marker):
- (a) the coordinator calls `rollback_assist_on()` (`unload.py:716`). A non-empty reason means **that
  segment and everything after it are never sent**: with a stop in progress the tip shape ends as
  "stopped", otherwise it fails with the reason ("rollback assist could not be armed: ...; stopping the
  tip shaping rather than pulling unassisted"). This mirrors `cmd_ROLLBACK_ASSIST_ON`
  (`openace.py:4603-4617`). The ACE 1 inert path (returns "" without arming) is unchanged.
- (b) once armed, `rollback_assist_off()` (`unload.py:739`) runs in a `finally` on **every** exit
  (success, stop, failure; not after a shutdown, where the existing stop obligations apply), because the
  ACE 2 raises `assist_error` about 1 s after pulling stops. It runs before the state restore.
- (c) the arm always follows a barrier (§2.4): a marker, or the forced split of a profile without one.

**Stops (finding 6).** A stop arrives through the webhook/API path (Moonraker), not G-code, and sets the
coordinator's abort flag at once. It takes effect:
- between segments: the coordinator checks `abort_check()` before sending each segment;
- inside a segment: `_OPENACE_TIP_CHECKPOINT` (new, registered by openACE) between moves raises
  `FilamentActionInterrupted` carrying a stop fault (`OpenACEFault(SELECTION_FAILED, "stopped",
  retry=RETRY_AFTER_RECOVERY)`, as `openace.py:4606-4608`) when a stop is pending. TipShaper maps that
  fault, and a stop seen between segments or while heating, to `last.result = "stopped"` and an
  **operator stop** (the stop path), never a fault pause. A checkpoint runs at G-code dispatch, after the
  previous move has been queued; Klipper keeps about 2 s of moves queued ahead, so the real latency is
  **the rest of the current move plus whatever is already queued: up to about 12 s on the PLA cone pull**
  (move 8, `-5 mm at F25`), about 6 s on abs/pla move 4 (`-5 at F50`). The screen says "Stopping after
  the current move".
The failure path (`unload.py:478-489` `_hold_extruder`) is unchanged; the tip-shaped marker
`_tip_shaped` (`unload.py:513-515`) is unchanged.

**v2 timing guards (review note 5).** Until qualified on hardware: inside the armed span (from the arm to
the last reverse move), the time spent **not pulling** between two pulls, forward moves and pauses
**added up across consecutive moves**, may not exceed `ARMED_FORWARD_MAX_S` (4 s, the longest such gap
recipe v1 already runs: petg's third cooling move), because the ACE 2 raises `assist_error` about 1 s
after pulling stops. A profile over it is refused at SET and at unload ("not qualified: N s without
pulling (from move M) while the ACE pays out").

**Fan (v2, finding 8).** When fan fields are allowed (after H6): the part-fan speed is read before
segment 1 and restored on every exit (same `finally` as the state restore). Until then no profile may
carry a fan field. When they are allowed, the adapter wraps the printer's fan command through a new
primitive (owner's rule, 2026-12-01: a non-ACE action is the printer's macro, wrapped); openACE writes
no raw `M106`.

### 2.6 Rolling updates with WM+ (finding 3)
openACE and WM+ are two packages updated independently on the same printer. This is **cross-package
coexistence, not legacy-state compatibility**, so it does not conflict with the owner's "no old builds
before R1" rule (that rule is about openACE's own saved state and migrations).
- openACE keeps `_OPENACE_ROLLBACK_ASSIST_ON` / `_OPENACE_ROLLBACK_ASSIST_OFF` registered as **inert
  shims for at least one release**: they reply "openACE shapes its own tips; ignored" and do nothing.
  An older WM+ macro that still calls them, run while openACE is installed, then neither fails nor arms
  anything.
- WM+ guards its hook calls with "command present" (`'gcode_macro ...'` is not enough: it checks the
  registered command list) and treats the existence of `printer.openace.tip_shaping` as "openACE shapes
  its own tips": its own unload path is not used for openACE-managed heads.
- Removal of the shims is a later, announced change once WM+'s guarded release is out.

### 2.7 Start-up checks
Recipe file present, parses, `recipe_version` known: else openACE starts with all unloads refused and
says why (no crash). Each built-in class is then checked against each configured head's limits (§2.2); a
class that fails a head's limits is refused **for that class on that head only**, with the reason
("PLA tip shape not usable on Head 3: move 9 (-100 mm) exceeds max_extrude_only_distance 80"); other
classes and heads are unaffected. `_load_entry_point_problems`
(`:213-227`) no longer requires `_TIP_SHAPE_RETRACT`.

---

## 3. The other WM+-only dependency, and stock macros WM+ changes

### 3.1 Unhomed park (`_OPENACE_ZRU_PARK`, `config/openace-zr_ultra.cfg:87-108`)
Today: unhomed X/Y outside a print -> WM+'s `_WMP_HOME_Z_BOTTOM` (when its Z reference is invalid),
then `G28 Y`, `G28 X`; without `wmp_recovery` it refuses. During a print it always refuses.

Decided by the owner 2026-12-01 (Q2): "it should be fair to expect that the adapter layer would call
through to a printer-specific homing macro." Implemented as:
- the printer interface gains `home_axes(head, axes, op_id)`; the coordinator calls it (X and Y) before
  every park and never names a macro. Nothing to home: done at once, no G-code. Inside a print: a failed
  action with a plain reason (the park fails, the print pauses), never a home;
- the homing command is a printer-target setting (`home` role, `home_macro` in `[openace]`, no config
  edit needed); the ZR-Ultra default is openACE's `_OPENACE_ZRU_HOME AXIS=XY`, called **once** with the
  axes that need it, so the stock override's `z_rise` runs once (implementation review). It runs one
  stock `G28 X Y` through the vendor's `[homing_override]`, never a bare `G28` (which would pick up the
  probe tool). When WM+ is installed and its Z reference is not valid, `_WMP_HOME_Z_BOTTOM` runs
  first, as the old park did. The WM+ step lives in the shipped macro, not in Python (the no-screen-
  product-names rule for code);
- `_OPENACE_ZRU_PARK` itself never homes; reached unhomed it refuses without moving.
Stock `[homing_override]` (`stock/printer.cfg:311-354`) calls `Z_HOMING` (the probe-tool pickup) only for
a Z or XYZ home, but every branch first runs `QUERY_ENDSTOPS` and `z_rise`, a Z move on a possibly
unhomed Z: H5 watches the first unhomed park home through it.

### 3.2 Stock macros WM+ replaces
- `_CHANGE_TOOL` (stock vs WM+ live differ): openACE relies only on its contract (physical index in,
  mounted head out, checked by `_mount_check`); H4 runs selections on stock `_CHANGE_TOOL`.
- `PAUSE`/`RESUME`: `pause_macro_owns_native` checks the `BASE_PAUSE` + `pause_resume.is_paused`
  needles; H4 checks a pause/resume swap on stock macros. `resume_temperature<n>` exist in stock.
No code change is planned for these; a failure in H4 becomes its own item.

---

## 4. Status contract additions (`printer.openace`, JSON only)
```
"tip_shaping": {
  "recipe_version": "v1",
  "profiles_revision": int,
  "profiles": [{"name": "recipe:pla", "label": "PLA (recipe v1)", "builtin": true,
                "net_retract_mm": 110, "forward_mm": 70, "reverse_mm": 180,
                "unload_temp_c": null, "fan": null, "duration_s": 9.6,
                "in_use_by": [{"kind": "material", "id": "PLA", "label": "PLA"},
                              {"kind": "slot", "id": "ace0:1", "label": "A2"},
                              {"kind": "head", "id": "h2", "label": "Head 3"}]}],
  "material_map": {"PLA": "recipe:pla", "PETG": "recipe:petg", ...},
  "last": {"head": "h1", "head_label": "Head 2", "profile": "recipe:pla", "net_mm": 110,
           "target_c": 250, "result": "done" | "stopped" | "failed", "reason": ""} | null
}
```
- `fan` has one type: `null` (no fan field) or a number 0..1 (v2, after H6).
- Head references carry the 1-based label ("Head 2") beside the id; slots use unit letters ("A2").
- `profiles_revision` is bumped by any profile **or selection** change (SET, DELETE, TIP_SELECT), so a
  screen re-reads on either. `in_use_by` is computed once per revision and cached; status building does
  no per-poll scan.
- Slot rows gain `"tip_profile": "<name>" | null` (override only); hand-fed head rows the same. Full move
  lists are not in status (status-building cost, 2026-11-27 reactor finding): a screen re-reads them
  with `OPENACE_TIP_PROFILE GET` when `profiles_revision` changes.

---

## 5. Tests
Rig and unit tests:
- T1 drift: recipe document JSON == `openace/recipes/tip_shaping.json`; per-class sums == stated nets.
- T2 executor: for each built-in class the generated lines are exactly: one `SAVE_GCODE_STATE
  NAME=_openace_tip`; per segment `M83`, `G92 E0`, `M220 S100`, `M221 S100`, the recipe moves in order
  with checkpoints between moves, `M400`; one `RESTORE_GCODE_STATE NAME=_openace_tip` at the end; the
  arm at the recipe's `M400` (pla/abs: `[20,10,-35,-5,25,15] | ARM [-35,-5,-100 or -47]`), and the forced
  split before the first reverse move only for a profile with no marker before its pulls; no fan/dwell
  lines for v1.
- T3 net/remainder: pla remainder = `load_mm + capture_mm + 10 - 110`; a profile whose remainder <= 0 or
  > `max_extrude_only_distance` is refused at SET and at unload.
- T4 validation: each rule in §2.2 rejects with its reason, including a move faster than
  `max_extrude_only_velocity` on one head, and the "not checked for Head 4: not configured" note.
- T5 selection precedence: slot override > material map (user over default) > class rules > pla;
  `Unknown` uses the temperature fallback.
- T6 temperature: profile TEMP > recipe table > 250; ABS without material 280; capped at max_temp - 5;
  heated through `heat_physical_checked`, no `M109` sent; cooling 250 -> 235 waits for the drop to
  within ±2 °C; a stop during heating ends it as "stopped"; a timeout fails it.
- T7 hooks: `rollback_assist_on` called once, after a barrier: at the first marker before the final pull
  phase, or before the first reverse move when a user profile has no marker before its pulls; `off` after the last segment; inert outside an openACE unload;
  ACE 1 path inert.
- T7b arming failure: `rollback_assist_on` returns a reason -> the pull segment is never sent; failure
  with the reason; with a stop pending, "stopped" instead.
- T8 stop: a stop during segment 2 raises at the next checkpoint; `rollback_assist_off` and the state
  restore both run (in that order); extruder hold on that segment's `sub`; `last.result = "stopped"`;
  the stop kind is an operator stop, not a fault pause. Also a failure
  in segment 2: off + restore run. After a shutdown neither is sent.
- T9 no macro path: with `_TIP_SHAPE_RETRACT` registered on the rig, an unload never calls it.
- T10 independence: a rig with no `_TIP_SHAPE_RETRACT`, no `wmp_recovery`, no `_WMP_*` loads, unloads and
  swaps; `_load_entry_point_problems` reports nothing WM+-related; an unhomed park homes through the target's
  homing call (one `G28 X Y`, stock routine) and then parks (owner, 2026-12-01).
- T11 persistence: user profiles and selections survive a restart; deleting a selected profile refused.
- T12 status: `tip_shaping` is JSON-serialisable (the 2026-09-27 rule), has no move lists, `fan` is
  `null` or a number, head labels present; `profiles_revision` changes on TIP_SELECT; `in_use_by` not
  recomputed between revisions.
- T13 print state (also asserts no `_openace_outer` save/restore inside tip shaping, and the
  `_openace_tip` restore is the last state command): a print in **M82** (absolute E) with `M221 S95` and `M220 S90` swaps on a head (tip
  shape + unload + load); afterwards the E mode, E position, M220 and M221 are exactly as before, for a
  successful swap, a stopped tip shape and a failed one.
- T14 coexistence: with openACE installed, calling `_OPENACE_ROLLBACK_ASSIST_ON` / `_OFF` (an older WM+
  macro) replies "openACE shapes its own tips; ignored", arms nothing and raises nothing.

Hardware (ZR-Ultra; not run until approved):
- **H1 PLA comparison**, one head, same spool: (a) WM+ `_TIP_SHAPE_RETRACT` run with openACE detached
  (WM+'s own unload, the reference), (b) openACE's own executor. For each: commanded E log (net 110),
  unload temperature reached, inlet clear-edge point, the unload remainder retract
  (`load_mm + capture_mm + 10 - 110`) completing within `max_extrude_only_distance`, the tip (photo,
  diameter at 5 mm), and the next load from that tip. Pass: identical commanded moves and comparable
  tips over three runs each.
- H2 PETG and ABS spot checks of the same comparison (one run each); PETG confirms the cool-down wait
  from 250 to 235 °C.
- H3 stop pressed during the PLA slow pull: stops after the current move (measure the latency), assist
  off confirmed, print state restored.
- H4 WM+ detached (owner's "detach and restore" procedure): select, swap, unload and pause/resume a
  swap on stock `_CHANGE_TOOL`, `PAUSE`, `RESUME`; an M82 print resumes with its E position intact.
- H5 unhomed park without WM+ (Q2 decided 2026-12-01): watch the first unhomed park home safely through
  the stock routine (`_OPENACE_ZRU_HOME AXIS=XY` -> one `G28 X Y` through `[homing_override]`): what
  `z_rise` moves, no tool change, then the park.
- H6 (before any fan field): which fan stock `M106 P0` drives on the active head.

## 6. Owner questions
- Q1 decided (owner): openACE always uses its own executor when active.
- Q2 decided by the owner 2026-12-01: the adapter calls a printer-specific homing macro (section 3.1).
- Q3 decided (owner rule): saved state only.

## 7. Review log
- Round 1 (on ed33d3d): NO, 3 blockers, all taken here: one named G-code state saved before the first
  segment and restored on every exit except shutdown (T13); rollback-assist arming failure stops before
  any pull, disarm in a `finally`, a forced barrier before the first reverse move (T7, T7b, T8); inert
  hook shims for rolling updates with WM+, stated as cross-package coexistence (T14). Also taken:
  `heat_physical_checked` with an abort-polling, timed, ±2 °C settling waiter (cooling included);
  per-head `max_extrude_only_distance`/`velocity` validation at SET and unload, unconfigured heads
  skipped and named; real stop latency stated (about 12 s worst case); unhomed park refuses by default
  without WM+; fan restore on every exit and fan fields refused until H6; the coordinator runs the
  segment loop (no adapter -> coordinator calls); `_OPENACE_ZRU_UNLOAD_CLEAR` loses its class whitelist;
  status `fan` single type, head labels, `profiles_revision` on selection changes, cached `in_use_by`.
- Round 2 (on 8f30de8): YES. Notes folded in (revision 4): per-segment hold check and whole-run lease;
  one save/restore layer (`run_tip_segment` without OUTER_STATE, `_openace_tip` restore last); cooling
  wait with its own timeout and a 3 s settle, the M109 sentence corrected; stop fault classification;
  v2 dwell and long-forward guards in the armed span; start-up refusal per class per head;
  `in_use_by` as `{kind, id, label}`.

## 8. Implementation plan

Each step lands with its tests green; steps 1-5 change no behaviour on their own.

1. **Recipe data and model.** `openace/recipes/tip_shaping.json` (recipe v1 JSON). New
   `openace/domain/tip_recipe.py`: `load_recipe(path)`, `Profile` (name, moves, barriers, temp, fan),
   `profile_from_class(recipe, cls)`, `totals(profile)` (forward, reverse, net), `segments(profile)`
   (split at markers plus the forced split before the first reverse move), `validate_profile(profile,
   head_limits)` (§2.2; per-head reasons; skipped heads named; v2 armed-span guards). Tests: T1, T4,
   T2 (segment split), T3 (net/remainder arithmetic).
2. **Shared extruder hold.** Move `_hold_extruder` from `openace/coordinator/qualify.py:704` (that file
   leaves with AUD-04) to `openace/coordinator/operations.py` beside `_nothing_submitted`; `unload.py` and
   `qualify.py` call the shared one. Tests: the existing unload hold tests, unchanged.
3. **Adapter primitives.** `klipper/extras/openace_printer_base.py`: `run_tip_segment(head, lines,
   op_id)` (no OUTER_STATE; `_run_script_outcome`; ACTION_DONE or failure with submitted/completed);
   `save_tip_state(head, op_id)`; `restore_tip_state(head, op_id)` (no MOVE; skipped after a shutdown);
   `heat_and_settle(head, target_c, op_id, abort_check, timeout_s, settle_s=3, band_c=2)` over
   `heater_primitive.heat_physical_checked`; `_extruder_settings` (`:1298`) gains
   `max_extrude_only_velocity`; `tip_limits(head)` returns `load_mm`, `capture_mm`, margin and the
   distance/velocity limits. Interface in `openace/interfaces/printer.py`; rig fakes in
   `tests/conftest.py`. Tests: T2 (exact lines, one save/restore pair), T6.
4. **Stop checkpoint.** `klipper/extras/openace.py`: register `_OPENACE_TIP_CHECKPOINT`
   (`cmd_TIP_CHECKPOINT`): raises `FilamentActionInterrupted` with the stop fault when a stop is pending
   for the running tip shape, else returns. Tests: T8 (checkpoint part).
5. **Selection and saved profiles.** `openace/coordinator/tip_shaping.py` `select_profile(source,
   identity, head_target)` (§2.3); persistence feature `tip_profiles` in `openace/model/persistence.py`
   and `openace/binding/state_store.py` (profiles, material map, slot/head overrides,
   `profiles_revision`). Tests: T5, T11.
6. **TipShaper run.** `openace/coordinator/tip_shaping.py` `TipShaper.run(old, recipe, op)`: hold the
   lease and `_unload_in_progress` for the whole run; active-extruder check; per-head limits for the
   chosen profile; `heat_and_settle` (heat or cool timeout); `save_tip_state`; per segment: abort check,
   arm before the first reverse segment (`rollback_assist_on`; a reason -> stop or failure before
   sending), `run_tip_segment` with its own `sub`/`issued` and hold check; `finally`:
   `rollback_assist_off` if armed, then `restore_tip_state` (both skipped after a shutdown); a stop
   fault -> `"stopped"` and an operator stop; ACTION_DONE data (`profile`, `net`, `remainder`,
   `target`). `openace/coordinator/unload.py:465-515`: replace the `self.printer.unload_prep` action with
   `TipShaper.run`; `tip_net_mm` and `_tip_shaped` unchanged. Tests: T7, T7b, T8, T9, T13.
7. **Remove the macro path.** `klipper/extras/openace_printer_zr_ultra.py`: delete `VENDOR_TIP_SHAPE`,
   `NET_RETRACT_MM`, `_tip_classes`, `_unload_heater_scope`, `unload_prep`; `auto_unload_recipe` becomes
   the per-profile remainder check over `tip_limits`; `_load_entry_point_problems` drops
   `_TIP_SHAPE_RETRACT`. `klipper/extras/openace_adapter_zr_ultra.py:105-107`: drop the `unload_prep`
   default. `config/openace-zr_ultra.cfg`: delete `_OPENACE_ZRU_UNLOAD_PREP`; `_OPENACE_ZRU_UNLOAD_CLEAR`
   loses its class whitelist (later removed outright, 2026-12-01, with its required-macro check). Start-up class x head refusal (§2.7). Tests: T3, T10, a start-up
   per-class refusal test.
8. **Coexistence shims.** `klipper/extras/openace.py` `cmd_ROLLBACK_ASSIST_ON/OFF` (`:4595`, `:4623`)
   become inert ("openACE shapes its own tips; ignored"). Test: T14. WM+ change in its own repo: guard
   the hook calls on command presence and on `printer.openace.tip_shaping`.
9. **Commands.** `openace/binding/commands.py` and `klipper/extras/openace.py`: `OPENACE_TIP_PROFILE
   SET/DELETE/GET`, `OPENACE_TIP_SELECT MATERIAL=/SLOT=/HEAD=`; validation at SET with per-head reasons;
   refused while running or during a print's swap on that head; `profiles_revision` bump. Tests: T4,
   T11.
10. **Status.** `openace/binding/status.py` / `ui_status.py`: `tip_shaping` (§4), slot and hand-head
    `tip_profile`, `in_use_by` objects cached per revision. Test: T12.
11. **Park without WM+** (Q2 decided by the owner 2026-12-01). `home_axes` on the printer interface,
    called by the coordinator before every park; the ZR-Ultra target's `home` setting defaults to
    `_OPENACE_ZRU_HOME AXIS=XY` (one stock `G28 X Y`, WM+ bottom-Z first when present); `_OPENACE_ZRU_PARK` no
    longer homes. Test: T10 (park part), `tests/klipper/test_home_axes.py`.
12. **Docs.** `docs/commands.md` (new commands, removed `unload_prep` setting, shims), contract fixtures
    in `tests/contracts`; `docs/reference/tip-shaping-recipe.md` stays v1.
13. **Hardware** (after deploy, printer idle, owner present): H1, H2, H3, H4; H5 on the first unhomed park; H6 before any
    fan field.
