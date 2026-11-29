# editing-and-qualify

Files audited (worktree `/home/anselor/source/openACE/.worktrees/rebuild`):
`openace/binding/commands.py`, `openace/binding/unit_settings.py`, `openace/binding/resume.py`,
`openace/binding/refusal.py`, `openace/binding/status.py`, `openace/coordinator/qualify.py`,
`openace/coordinator/measure.py`. Where a refusal in these files is only a relay for a check that lives
elsewhere (mostly `klipper/extras/openace.py`, `openace/coordinator/select.py`, `openace/model/guards.py`,
`openace/binding/continuation.py`), the block says so and gives that line too.

## Summary

Counts (one per finding block; grouped sites count once):

| class | count |
|---|---|
| KEEP | 43 |
| SOFTEN | 37 |
| REMOVE | 14 |
| UNSURE | 2 |

96 blocks in total. Two of the REMOVE blocks are the feature-level verdicts on `qualify.py` and `measure.py`; one KEEP block (`status.py`) is informational.

The five that matter most:

1. `resume.py:590` — on a target with no staged RESUME plan, ONE failed vendor RESUME (cold-extrude error, unconfirmed return move, "did not continue") sets `handoff_interrupted` and it is never cleared: every later RESUME is refused with "restart the job". That ends a print.
2. `qualify.py:1065` + host `operation = "qualify #n"` — an open qualification/measurement trial blocks every tool change and makes `recover()` report not-ok, so RESUME stays refused until the operator knows to type `OPENACE_QUALIFY STAGE=abort` then `OPENACE_RECOVER`. Normal operation IS gated on this dev tool's state.
3. `resume.py:604` / `703` — RESUME admission re-proves the state (verified-load record, mounted+selected, temperature inside a strict band, `verify_print_ready` exists, assist owner) before AND after the vendor handoff; the post-handoff copy can re-pause a print that has just resumed.
4. `qualify.py:876` + `843` — MISSING LIMIT (the counter-example class): `unload_finish` issues the full `retract_mm` (default 900, configurable to 3000) precisely when the head sensor reads CLEAR, and `unload_more` can add up to 1000 mm more. 1900 mm exceeds the ~1519 mm path: this can draw filament out of the ACE.
5. `unit_settings.py:28-30` — `OPENACE_SOURCE_SET` (path_clear_mm, feeder_to_inlet_mm, unload_mode) is refused for the whole life of a job, paused included, and whenever any head holds filament from that unit. The settings a paused print most needs corrected cannot be corrected without cancelling it.

Answer to the scope question (qualify.py / measure.py):

- **Is the whole feature a development-time tool?** Yes. Both modules are a supervised bench procedure from the 2026-09-18 plans: single commanded steps under `TRIAL=n` ids, frozen "evidence", CONFIRM attestations, candidate numbers that are never written. The module docstring still describes the retired `capture:<head>:<step>` token it was built to earn (`qualify.py:3`); the host retired `verified_actions` and `motion_enabled` (`klipper/extras/openace.py:244-245`). `measure_result` publishes `'qualified': False` and writes nothing (`measure.py:290-294`). The two user-facing uses the docs give it ("clear a jam", "measure a hub path") are already covered by `OPENACE_ACE_RETRACT`/`OPENACE_ACE_FEED`/`OPENACE_UNLOAD` and by the learned path length (`select.py:1588-1600`). Recommendation: do not ship it (or ship it unregistered behind an explicit developer option).
- **Is anything in normal operation gated on its results?** On its RESULTS, no: nothing reads a trial outcome, no token exists. On its STATE, yes, in four places: (a) the host holds `self.operation = "qualify #n"` for the life of a trial, so `T<n>` is refused (`klipper/extras/openace.py:2775`), as are edits and maintenance commands; (b) `QualifyMixin.recover` overrides recovery and returns not-ok for an open trial, which `_prepare_resume` turns into "recovery incomplete; the print stays paused" (`klipper/extras/openace.py:4206-4209`); (c) `current_trial()` gates `OPENACE_ACE_RETRACT/FEED` (`adaptive.py:379`), assist-off, forget-head and confirm-empty (`assist.py:305,512,528`); (d) edits are refused "held by qualification trial" (`select.py:868-872`). Also, a trial's `begin` wipes the head's verified load record to `unknown` (`qualify.py:373`, `measure.py:224`). One adjacent leftover: `unload.py:61` still refuses with "path_clear_mm must be measured" when no learned length exists, and this tool is the only thing that "measures" it.

`status.py` contains no refusal site (see the one informational block).

## Findings

## commands.py

### openace/binding/commands.py:62 destination argument check
- class: KEEP
- trigger: SLOT without UNIT, UNIT without SLOT, or SLOT not a non-negative integer (lines 62, 65, 67); called at 126, 158, 189, 234, 281.
- today: `EditError` -> `gcmd.error` on the console (`_editor_call`), or `EditResult(False)` inside `map_tools`/`assign_slots`.
- message: "SLOT=%r given without UNIT; ..." / "UNIT=%s given without SLOT; ..." / "SLOT must be a non-negative integer, got %r"
- should: plain input validation of a typed command.
- risk of changing: low, nothing to change.

### openace/binding/commands.py:101 configuration is read-only (also unit_settings.py:24, 26)
- class: SOFTEN
- trigger: no `[save_variables]`, a stored `openace_state` that parsed but is not understood, or a load error (`read_only_reason` set at `klipper/extras/openace.py:419,429,435`). `unit_settings.py:26` is the same condition for unit/source edits.
- today: every edit (tool map, slot assignment, filament identity, unit add/set, source settings) is refused until `OPENACE_RESET_STATE FORCE=1` is typed on a console or Klipper is reconfigured and restarted.
- message: "persistence is not configured: add [save_variables] ..." / "the stored openace_state could not be read ... configuration is read-only until OPENACE_RESET_STATE FORCE=1 discards it" / "save_variables is required; no configuration was changed"
- should: for the corrupt case, copy the unreadable value aside (another saved variable) and carry on with defaults, writable; for no persistence, apply the edit in memory and say it will not survive a restart. A touchscreen user cannot type the reset command, and with zero configured units the product is unusable until they do. Protects data only, never hardware.
- risk of changing: medium, the "never overwrite the evidence" promise must be kept by the copy-aside.

### openace/binding/commands.py:105 route guard: a loaded head would lose its route
- class: KEEP
- trigger: an edit removes the tool route a head is currently loaded from (`openace/model/guards.py:22-29`).
- today: edit refused, console error.
- message: "head %s is currently loaded from %s, whose tool route would be removed; unload %s before this change"
- should: harm prevented: the record would name a source that no longer exists, so the next unload could not find which ACE slot to pull back, leaving filament in the hub for the next load to collide with.
- risk of changing: high, hub collision.

### openace/binding/commands.py:106 route guard: "a job map is active" blanket refusal
- class: SOFTEN
- trigger: ANY Editor commit while a job is active (`openace/model/guards.py:35-36` adds the violation regardless of what changed). Identity-only edits escape it only while the print is PAUSED (`klipper/extras/openace.py:296`). So during a running print `OPENACE_RENAME_UNIT`, `OPENACE_SET_FILAMENT`, `SET_COLOR`, `SET_MATERIAL` are all refused, although none of them changes a route.
- today: console error; if `SET_COLOR`/`SET_MATERIAL` ever arrives from inside a print file it is a `gcmd.error` from the SD stream, which ends the print.
- message: "a job map is active; wiring changes are rejected until the job completes or is cleared" (wrong text for a colour or name change)
- should: keep the refusal for edits whose topology differs (`changed` non-empty); let rename and identity edits through during a print, subject only to the per-source busy check below. Refilling an idle slot with a different spool mid-print and relabelling it is a normal thing to do.
- risk of changing: low, these edits do not touch the frozen job map or wiring.

### openace/binding/commands.py:107 route guard: a changed head is busy
- class: KEEP
- trigger: the edit changes the routes of a head that an operation has reserved or whose unit has an unconfirmed stop (`openace/model/guards.py:37-40`, fed by `klipper/extras/openace.py:1258`).
- today: edit refused, console error.
- message: "head %s %s; route changes are rejected until it is released"
- should: harm prevented: re-wiring under a feed or retract in flight would send the rest of the move, or its stop, to the wrong slot.
- risk of changing: high.

### openace/binding/commands.py:118 persist failed
- class: KEEP
- trigger: `save_variables` write raised (also `unit_settings.py:52-53`).
- today: edit not applied in memory; console error.
- message: "persist failed, so nothing was applied: %s. The in-memory configuration is unchanged; the state file's contents are unknown and openACE will not retry on its own" / "persist failed; configuration and runtime are unchanged: %s"
- should: honest report of a failed write of a typed command; nothing physical depends on it.
- risk of changing: low.

### openace/binding/commands.py:132 model errors relayed (also 163, 215, 223)
- class: KEEP
- trigger: `MapError`/`TopologyError` from `openace/model/maps.py` and `topology.py`: tool out of range, unknown head/unit, slot out of range, "slot %s:%d cannot feed both %s and %s".
- today: `EditResult(False)` -> console error or screen "refused".
- message: the model's text, e.g. "slot ace0:1 cannot feed both h0 and h1"
- should: input validation; the fork rule is the owner's 2026-09-24 tool-table decision.
- risk of changing: low.

### openace/binding/commands.py:140 stale revision (also 173)
- class: KEEP
- trigger: a screen's multi-row edit names a `config_revision` that is no longer current.
- today: refused; the screen re-reads.
- message: "the configuration changed since this edit was reviewed (revision %s, now %d); read it again"
- should: prevents applying a reviewed change to a table the reviewer did not see. Console callers are unaffected (`cmd_ASSIGN_SLOT` passes the live revision).
- risk of changing: low.

### openace/binding/commands.py:145 malformed edit rows (also 152, 178, 185, 188, 192)
- class: KEEP
- trigger: empty change list, a row that is not a mapping, missing unit/slot, the same slot twice.
- today: refused.
- message: "no tool changes were given" / "each tool change must be a mapping" / "no slot assignments were given" / "each slot assignment must be a mapping" / "each slot assignment needs a unit and a whole-number slot" / "a slot is named twice in this edit"
- should: input validation.
- risk of changing: low.

### openace/binding/commands.py:209 no free tool number
- class: KEEP
- trigger: `assign_slots` for a slot no tool uses when all `max_tools` numbers are taken.
- today: refused.
- message: "no free tool is left for %s slot %d"
- should: genuine capacity limit.
- risk of changing: low.

### openace/binding/commands.py:238 filament source naming (lines 238, 243, 245, 247, 250)
- class: KEEP
- trigger: unknown HEAD, unknown unit, slot out of range, or a HEAD that disagrees with where the slot is routed.
- today: `EditResult(False)` at 287 and 312.
- message: "HEAD=%r is not a configured head" / "unit %s is not configured" / "slot %d out of range for unit %s" / "%s:%d feeds %s, not %s; omit HEAD, or name the head its tools use"
- should: input validation. (Note the messages use raw `ace0:1` / 0-based slot, against the owner's 1-based rule.)
- risk of changing: low.

### openace/binding/commands.py:274 filament edit refused because the source's head is "busy" (used at 288-290, 313-315)
- class: SOFTEN
- trigger: the slot's head appears in `_busy_heads()` (`klipper/extras/openace.py:1258`): reserved by any operation, INCLUDING a failed operation that deliberately kept its reservations, a unit with an unconfirmed stop, or an open qualification trial.
- today: `OPENACE_SET_FILAMENT`/`SET_COLOR`/`SET_MATERIAL` refused with a console error.
- message: "head %s %s; filament changes to its sources are rejected until it is released"
- should: refuse only while a load/unload is actually executing on that head (its temperature is being read). A print paused on a failed load holds exactly these reservations, and a wrong material/temperature on that slot is a likely cause; the pause-time identity exemption at `klipper/extras/openace.py:296` is defeated by this check. The edit should apply and be used by the next attempt.
- risk of changing: low, the identity is read at the start of each attempt.

### openace/binding/commands.py:283 NAME versus VENDOR/LINE/COLOR_NAME
- class: KEEP
- trigger: both forms given.
- today: refused.
- message: "give NAME, or VENDOR/LINE/COLOR_NAME, not both: the name is built from the parts as <maker> <line> <material> <colour>"
- should: input validation.
- risk of changing: low.

### openace/binding/commands.py:291 RFID override gate (also 316)
- class: REMOVE
- trigger: `rfid_present and not override`. Every caller passes `rfid_present=False` (`klipper/extras/openace.py:2011, 4956, 4964`), so it cannot fire.
- today: dead code.
- message: "%s has RFID data; add OVERRIDE=1 to replace it"
- should: delete the parameter and the check, or wire real RFID presence and then decide. Nothing breaks: it never runs.
- risk of changing: low, unreachable.

### openace/binding/commands.py:295 colour format (also 324)
- class: KEEP
- trigger: COLOR is not RRGGBB / #RRGGBB.
- today: refused.
- message: "COLOR must be RRGGBB or #RRGGBB, got %r"
- should: input validation.
- risk of changing: low.

### openace/binding/commands.py:335 unknown unit on rename
- class: KEEP
- trigger: `OPENACE_RENAME_UNIT` names a unit that does not exist.
- today: refused.
- message: "unknown unit %s"
- should: input validation.
- risk of changing: low.

### openace/binding/commands.py:352 AFC lane key (also 356)
- class: KEEP
- trigger: `SET_COLOR`/`SET_MATERIAL LANE=` is not `openace_tool_<n>`/`T<n>`/`<n>`, or that tool is unassigned.
- today: `gcmd.error` (`klipper/extras/openace.py:4948-4949`).
- message: "LANE %r is not an openACE lane: use the published key openace_tool_<n>, T<n> or <n>" / "T%d is unassigned; assign it with OPENACE_MAP_TOOL first"
- should: input validation.
- risk of changing: low.

## unit_settings.py

### openace/binding/unit_settings.py:28 unit/source settings refused while a job is active
- class: SOFTEN
- trigger: `job_active()` true, which includes a PAUSED print. Applies to `OPENACE_UNIT_ADD/SET/REMOVE` and `OPENACE_SOURCE_SET/RESET`.
- today: `EditResult(False)` -> console error; nothing saved.
- message: "a job is active; change unit/source settings after the job is cleared"
- should: allow source settings (path_clear_mm, feeder_to_inlet_mm, feeder_hold_mm, unload_mode) and unit registration whenever no openACE motion is executing, and certainly while paused. These distances are what a paused print needs corrected (the owner's "path_clear_mm must be measured" refusal can only be answered here), and "after the job is cleared" means cancel the print. Keep the refusal only for removing or re-binding a unit the job uses.
- risk of changing: low for source settings (read at the start of each operation); medium for unit binding changes.

### openace/binding/unit_settings.py:30 unit "busy" (relays klipper/extras/openace.py:980-1000)
- class: SOFTEN
- trigger: any of: a host operation in progress (including an open qualification trial); a reservation on the unit; ANY head holding filament from that unit ("head %s retains filament from unit %s; unload or resolve it first", `openace.py:986-988`); a reserved head the unit feeds; unresolved stops; a slot not idle.
- today: refused, console error.
- message: e.g. "head %s retains filament from unit %s; unload or resolve it first"
- should: the loaded-head and reservation conditions matter only for removing a unit or changing its port binding. For `OPENACE_SOURCE_SET`/`RESET` keep just "a slot of this unit is moving right now". Today you must unload every head the unit feeds before you may correct one slot's distance: a prove-the-state-first requirement that protects nothing.
- risk of changing: low for source settings.

### openace/binding/unit_settings.py:44 candidate validation (lines 44-48)
- class: KEEP
- trigger: two units resolving to one port / discovery error (`_unit_binding_problems`), or a value outside its allowed range (`PersistenceError`, e.g. "path_clear_mm must be in 1..5000").
- today: refused.
- message: the validator's text.
- should: input validation; two units on one port would send one unit's motion to the other.
- risk of changing: low.

### openace/binding/unit_settings.py:78 registration validation (also 86, 88, 100, 117, 119, 124, 136)
- class: KEEP
- trigger: unit already registered / not registered, no option named, slot out of range, empty FIELDS.
- today: refused.
- message: "unit %s is already registered; use OPENACE_UNIT_SET" / "name at least one unit setting" / "unit %s is not registered; use OPENACE_UNIT_ADD" / "unit %s is not registered" / "slot must be in 0..%d for unit %s" / "name at least one source setting" / "FIELDS must name saved settings to reset"
- should: input validation.
- risk of changing: low.

### openace/binding/unit_settings.py:104 remove a unit that tools still use
- class: KEEP
- trigger: `OPENACE_UNIT_REMOVE` while tools map to the unit.
- today: refused.
- message: "unit %s is still mapped by %s; unmap those tools first"
- should: keeps the tool table from pointing at a unit that no longer exists (a T<n> in a print would then have no destination).
- risk of changing: low.

### openace/binding/unit_settings.py:107 "development override" blocks removal
- class: UNSURE
- trigger: the unit also has a `[openace_unit ...]` section in the config file (`registration_overrides`).
- today: refused.
- message: "unit %s has an explicit config override; remove that development override first"
- should: the refusal itself is truthful (the config section would re-create the unit at restart). The leftover is the mechanism: the owner's zero-config decision says units are managed only by commands/screen. Need to know whether config-file unit sections are still a supported product path; if not, drop the override layer (also lines 63-73 and 90-93) and this check goes with it.
- risk of changing: medium, existing installs may still carry such sections.

### openace/binding/unit_settings.py:145 reset of a setting that was never saved
- class: SOFTEN
- trigger: `OPENACE_SOURCE_RESET FIELDS=x` where x has no saved value.
- today: whole command refused, the other named fields are not reset either.
- message: "source %s has no saved %s setting"
- should: treat as already reset and succeed.
- risk of changing: low.

## refusal.py

### openace/binding/refusal.py:57 operator command -> console error
- class: KEEP
- trigger: the faulting command did not come from the print file.
- today: `RAISE` -> `gcmd.error`.
- message: the fault's text.
- should: correct for a typed command; nothing printing is harmed.
- risk of changing: low.

### openace/binding/refusal.py:63 fault inside an undeclared macro -> "the print ends"
- class: SOFTEN
- trigger: a filament fault raised from a file command while a g-code macro the target did not list in `VENDOR_START_MACROS` is running.
- today: `UNWIND_UNPROTECTED`: the host pauses, then raises `SelectionInterrupted` with nothing to catch it (`klipper/extras/openace.py:3095-3105`), so the SD stream errors and the print ends. The module comment says so: "accepting that the print ends".
- message: "%s. This happened inside %s, which the target did not declare, so its remaining body could not be allowed to run."
- should: this is the one deliberate breach of rule 1. Make it unreachable in fact rather than by hope: wrap EVERY g-code macro that can reach an openACE command with the resumable boundary at ready time (the ready-time scan already finds them), so the outcome is always `UNWIND`. The harm it guards (a macro's tail purging with no filament or a cold nozzle) is real, so do not simply return and let the tail run.
- risk of changing: high, the tail of an unknown macro running past a fault cold-purged a nozzle on 2026-09-22.

### openace/binding/refusal.py:66 declared macro but no boundary installed
- class: SOFTEN
- trigger: every running macro is declared, yet `_start_boundary` is None (an internal inconsistency).
- today: same `UNWIND_UNPROTECTED` outcome: the print ends.
- message: "declared macro(s) %s are running with no boundary installed"
- should: install the boundary on the spot (or pause and return) rather than end a print over openACE's own bookkeeping slip.
- risk of changing: medium, needs the same tail-safety as the block above.

## status.py

### openace/binding/status.py:57 blocked_tools / blocked_slots (informational, no refusal here)
- class: KEEP
- trigger: none in this file. `blocked_tools` (57-60) and `blocked_slots` (130-131) only publish that an ACE tool's head holds hand-loaded filament; the refusal lives in selection.
- today: status fields for a screen.
- message: "head %s holds hand-loaded filament" (0-based head id; the owner's rule wants "Head 2")
- should: harm prevented by the underlying refusal: feeding ACE filament into a head that already holds a hand-fed strand.
- risk of changing: low.

## resume.py

### openace/binding/resume.py:148 ValueError on a scope that is not retired
- class: SOFTEN
- trigger: `retire_command` called with a scope that `command_scope_is_retired` does not accept (line 104 calls it after only a `not current` test).
- today: a bare Python `ValueError` inside a g-code handler; Klipper treats a non-command exception as an internal error and shuts down, which ends any print.
- message: "only an admitted retired command scope may unwind"
- should: log and return None. A programming assertion must not be able to shut the printer down.
- risk of changing: low.

### openace/binding/resume.py:149 retired command unwinds its old macro (lines 149-161)
- class: KEEP
- trigger: a command that yielded (heat wait, park) wakes up after its job was cancelled or replaced.
- today: raises the boundary's interruption so the OLD macro stops.
- message: "the command scope was retired"
- should: harm prevented: the tail of a cancelled print's macro (moves, extrusion) running inside a new job.
- risk of changing: high.

### openace/binding/resume.py:165 retired command inside an unprotected macro
- class: KEEP
- trigger: as above, but the yielding command was inside a macro with no boundary.
- today: `printer.command_error`; that macro ends. The job it belonged to is already gone.
- message: "openace: retired command in unprotected macro %s; its remaining body cannot continue"
- should: same harm as above; it fires only after the job changed, so no live print is lost.
- risk of changing: medium.

### openace/binding/resume.py:207 OPENACE_CONFIRM_RESUME_REPAIR refusals (lines 207-236)
- class: SOFTEN
- trigger: after a staged RESUME stage ends "uncertain", RESUME is refused until this console command is accepted. It in turn refuses unless: literal `CONFIRM=1` (208); the print is the current paused one with no operation and no pending fault (209-215); the STAGE is declared repairable (219); the tool has a destination (223); `resume_destination_problems` is empty, i.e. verified load record, mounted and selected, at temperature (226); nothing changed while it checked (231); the target's own verification passes (233); the journal accepts (236).
- today: each is a console error; the print stays paused and RESUME keeps refusing.
- message: "openace: continuation repair requires literal CONFIRM=1" / "openace: repair requires the current recovered paused continuation" / "openace: this continuation has no repairable stage ..." / "openace: the required tool has no usable destination" / "openace: repair is blocked: ..." / "openace: repair evidence changed; confirmation was not accepted"
- should: an uncertain stage should not need a typed attestation at all: after the motion barrier returns, RESUME should re-run a repeatable stage or carry on, and pause again only if it fails. If the command stays, it must not demand heater readiness and a verified-load record merely to record "I fixed it". On a touchscreen printer this is a dead print.
- risk of changing: medium, a non-repeatable relative move run twice would misplace the nozzle; the target knows which stages are repeatable.

### openace/binding/resume.py:254 stale PAUSE body
- class: KEEP
- trigger: the vendor PAUSE macro's internal pause call wakes up after its job was cancelled or the pause record replaced.
- today: raises `PauseInterrupted`, the old macro unwinds.
- message: "the PAUSE transaction changed during vendor parking"
- should: harm prevented: an obsolete PAUSE parking the head or capturing state inside a new job.
- risk of changing: medium.

### openace/binding/resume.py:273 native reader release before the return stage, or after a new fault (lines 273-291)
- class: KEEP
- trigger: during a RESUME handoff the vendor macro reaches its native resume while (a) the plan's return move has not completed in this attempt, or (b) a new filament fault arrived (`_fault_sequence` changed).
- today: raises `ResumeInterrupted`; caught at 665-687; "RESUME interrupted: ...; the print stays paused". Pressing RESUME tries again.
- message: "native reader release requires this attempt's completed return and terminal release stage" / "the RESUME transaction changed before native reader release" / "native reader release is refused before RESUME verification"
- should: harm prevented: the file reader restarting with the nozzle not back at the print, or with the filament just reported lost. It pauses, it does not cancel.
- risk of changing: high.

### openace/binding/resume.py:292 M24 / native resume refused while a job is active
- class: SOFTEN
- trigger: `M24` or the renamed native resume (e.g. `BASE_RESUME`) issued for a paused job outside the wrapped `RESUME` (`klipper/extras/openace_lifecycle.py:613-617, 733-742`).
- today: from a console/host: a "!!" line and nothing happens. From inside a macro: `_refuse` raises a fault (294-296).
- message: "!! openace: %s cannot bypass recovery and replay; use RESUME" / "native reader release requires the verified RESUME transaction"
- should: treat it as a RESUME: route `M24`/the alias into `ResumeTransaction.run`. A host or screen whose resume button sends `M24` can otherwise never resume.
- risk of changing: medium, must not recurse when the vendor macro itself calls the alias during the handoff (that path is `self.running`, already separate).

### openace/binding/resume.py:525 RESUME already running / not paused (lines 525-532)
- class: KEEP
- trigger: a second RESUME during one, or RESUME while nothing is paused.
- today: an info line; nothing happens.
- message: "openace: RESUME is already in progress" / "openace: print is not paused; RESUME did nothing"
- should: prevents two handoffs running at once; harmless otherwise.
- risk of changing: low.

### openace/binding/resume.py:586 RESUME plan differs from the first attempt's (also 626)
- class: SOFTEN
- trigger: a continuation journal exists from an earlier attempt and the plan now computed is None or not equal. The plan is built from the RESUME command's own parameters and live values (wipe position and speed, idle timeout, head count, macro hashes; `klipper/extras/openace_printer_zr_ultra.py:434-470`). A RESUME from a different button with different parameters, a changed wipe speed, or power-loss-recovery state flipping, all mismatch.
- today: "!!" line, RESUME returns, and every later RESUME refuses the same way.
- message: "!! openace: the qualified RESUME contract or action inputs changed; the print stays paused; restore its original continuation contract"
- should: start a fresh journal against the new plan, carrying over only the completed non-repeatable stages that still exist. The operator cannot "restore a contract". As written this is a permanent refusal, i.e. a lost print.
- risk of changing: medium, a completed one-shot stage must not be repeated.

### openace/binding/resume.py:590 vendor RESUME "interrupted" with no staged plan -> permanent refusal
- class: SOFTEN
- trigger: `handoff_interrupted` is set True at line 633 BEFORE the vendor RESUME is called and is never reset anywhere (only cleared by the record being dropped on success). On any target without a staged plan (`resume_continuation_plan` returns None: the base adapter always, the ZR-Ultra whenever its vendor macro hashes do not match or WM recovery is active), one unsuccessful handoff of any kind (exception at 665, unconfirmed settle at 660, "did not continue" at 709, changed fault at 697) leaves the flag set.
- today: every following RESUME prints the message and returns. The print can never be resumed.
- message: "!! openace: vendor RESUME was interrupted and has no safe partial-restart contract; the print stays paused. Repair its continuation or restart the job"
- should: run the vendor RESUME again. Klipper's own RESUME is restartable: it restores the saved g-code state and is a no-op if not paused. Set the flag only when the vendor macro actually raised part-way, and even then allow the retry after the motion barrier. "Restart the job" is a cancel by another name (rule 1). A vendor firmware update that changes the macro text silently moves a ZR-Ultra onto this path.
- risk of changing: medium, a vendor RESUME that primes filament would prime twice (a blob, not damage).

### openace/binding/resume.py:599 preparation refused (relays klipper/extras/openace.py:4158)
- class: SOFTEN
- trigger: `_prepare_resume` returned False. Most causes are honest pauses that the next RESUME retries (unit still disconnected, recovery incomplete, reload failed). Three are permanent: a fault recorded `RETRY_NEVER` (`openace.py:4228-4232`, `4273-4276`), "internal error ... has already used its one automatic re-attempt" (`openace.py:4256-4260`), and "original interruption state is unavailable" (`openace.py:4224-4227`).
- today: "!!" line; print stays paused; for the three permanent ones every RESUME refuses again.
- message: "!! openace: %s. No automatic retry is permitted" / "!! openace: internal error %s has already used its one automatic re-attempt; the print stays paused. Repair the implementation/continuation before retrying"
- should: RESUME always retries (rule 2: "RESUME retries again"). A one-retry budget on openACE's own internal errors and a "never" policy are both ways of ending a print. Flagged here because RESUME admission is this area; the code is in `openace.py`.
- risk of changing: medium, depends on what raises `RETRY_NEVER`.

### openace/binding/resume.py:601 "the job or fault changed during ..." (also 606, 614, 623, 697)
- class: SOFTEN
- trigger: after each preparation step, `unchanged()` requires the same job, no pending fault and the same `_fault_sequence`. Any fault recorded meanwhile, including one for an inactive head or a cleanup error (`resume.py:498`), fails it.
- today: "!!" line; print stays paused; the next RESUME starts over. At 697-702 it also raises a hold after the vendor handoff has already run.
- message: "!! openace: the job or fault changed during recovery; the print stays paused" (and the "final tool validation" / "handoff preparation" / "continuation qualification" / "RESUME; continuation was not accepted" variants)
- should: a changed JOB must stop (keep). A new FAULT should be handled inside the same RESUME: loop back to preparation (bounded by the retry count) and only then pause, and ignore faults that are not about the required tool. The messages tell the operator nothing actionable.
- risk of changing: low.

### openace/binding/resume.py:604 required-tool "readiness" proof (also the `ready()` closure at 639; relays openace/coordinator/select.py:965-1030)
- class: SOFTEN
- trigger: after preparation already re-selected the tool, `_resume_validate_tool` requires all of: the head's record is a VERIFIED load of exactly this destination; material set; inlet sensor present; head "verified mounted and selected"; current temperature within `ready_band_c` of target and target > 0; the target implements `verify_print_ready`; unit has no unresolved stop; slot presence; a feed-assist owner in state enabled.
- today: "!! openace: T%s is not ready to resume: ..." and the print stays paused.
- message: "%s is not the verified load in head %s" / "head %s is not verified mounted and selected (...)" / "head %s is not ready at its requested temperature (current=%r, target=%r)" / "head %s's extrusion readiness cannot be verified on this target" / "feed assist for %s is not established"
- should: keep the two that prevent harm: inlet sensor reads no filament (printing air ruins the print; rule 4 says trust it) and a cold nozzle. For temperature, WAIT for it rather than refuse on a band (a nozzle 1 degree outside the band refuses the resume). Drop the record/"verified" proofs: the selection that just succeeded is the evidence. "cannot be verified on this target" refuses forever on a target lacking the method; remove.
- risk of changing: medium, keep the sensor and minimum-temperature checks.

### openace/binding/resume.py:649 staged continuation held
- class: SOFTEN
- trigger: the journal returned not-ok (`openace/binding/continuation.py:160-209`): a stage reported not completed, "a new fault or readiness change blocks continuation", or a stage left "executing/uncertain" by an earlier attempt.
- today: `_resume_hold_handoff` (native suspension, printer-motion hold, assist stopped) and a "!!" line. For an uncertain stage every later RESUME refuses until `OPENACE_CONFIRM_RESUME_REPAIR`.
- message: "!! openace: RESUME continuation is held: %s", e.g. "%s has uncertain motion; target-specific repair is required"
- should: a stage that did not complete is retried by the next RESUME (it is for not-started stages). For an uncertain physical stage, settle motion and re-run it when the target marks it repeatable; do not require a typed repair. See the 207 block.
- risk of changing: medium.

### openace/binding/resume.py:657 return motion "unconfirmed" after the vendor RESUME
- class: SOFTEN
- trigger: `settle_motion()` (a motion barrier) did not return ok after the vendor RESUME ran.
- today: hold + "!!" line; on a plan-less target this then becomes the permanent refusal at 590.
- message: "!! openace: RESUME return motion is unconfirmed; the print stays paused: %s"
- should: Klipper executes queued moves in order, so the file's next line cannot overtake the return move; the barrier proves nothing the queue does not already guarantee. If the barrier fails because the printer shut down, the shutdown is the event. Log it and let the print continue.
- risk of changing: medium, confirm what makes `verify_motion_stopped` fail besides shutdown.

### openace/binding/resume.py:665 exception during the vendor handoff (lines 665-692)
- class: KEEP
- trigger: the vendor RESUME raised. An openACE fault is reported and the print stays paused (686-687); a Klipper command error or shutdown is re-raised untouched (689-690); anything else is reported (691).
- today: pause retained in every case; console error for native errors.
- message: "!! openace: RESUME interrupted: %s; the print stays paused" / "!! openace: vendor RESUME failed; the print stays paused: %s"
- should: correct: native safety errors (thermal, MCU) must not be swallowed. The defect is what happens NEXT (the 590 block), not this handler.
- risk of changing: high.

### openace/binding/resume.py:703 readiness proved again AFTER the print resumed
- class: REMOVE
- trigger: after the vendor RESUME returned, `_resume_validate_tool` runs once more (703) and `unchanged()` (706).
- today: if it fails, `_resume_hold_handoff` suspends the print that has just been released: e.g. the nozzle sagged out of `ready_band_c` as extrusion restarted, or the assist owner changed state.
- message: "!! openace: T%s is not ready to resume: ..." (from validate), hold reason "required-tool evidence or fault changed during the vendor handoff"
- should: delete it. The same proof ran immediately before the handoff; a real problem after it (runout, lost filament) is caught by the normal in-print monitors, which pause properly. Nothing breaks: this check can only turn a successful resume into a second pause.
- risk of changing: low.

### openace/binding/resume.py:709 vendor RESUME returned but the print is still paused
- class: KEEP
- trigger: `_resume_is_paused()` still true after the handoff.
- today: "!!" line, hold, pause record kept so RESUME can be pressed again.
- message: "!! openace: the vendor RESUME did not continue the print; the pause is retained"
- should: honest observation that keeps the retry. (Its interaction with the 590 flag is the problem, not this line.)
- risk of changing: low.

### openace/binding/resume.py:497 assist cleanup failure becomes an "internal error" latch (lines 497-508, with note_fault 393-396)
- class: SOFTEN
- trigger: stopping the feed assist after a failed RESUME preparation raised.
- today: records an `INTERNAL_ERROR` fault, sets `internal_resolved = False`, tells the operator to run `OPENACE_RECOVER`. The next RESUME is allowed one "automatic re-attempt"; the one after that is refused for good (`klipper/extras/openace.py:4256-4260`).
- message: "!! openace: RESUME assist cleanup raised %s: %s; the print stays paused; run OPENACE_RECOVER"
- should: stop the assist again at the start of the next RESUME (it already reconciles assist) and carry on. An ACE that failed to acknowledge one stop must not put a countdown on the print.
- risk of changing: low.

## qualify.py

### openace/coordinator/qualify.py:237 the whole OPENACE_QUALIFY feature
- class: REMOVE
- trigger: n/a (feature-level). 19 stages, ~1300 lines, plus the host command at `klipper/extras/openace.py:4636-4743`.
- today: registered in the product as "Maintenance and measurement" (`openace.py:1926`).
- message: n/a
- should: do not ship it. It is the bench procedure for a token that no longer exists (docstring line 3). Nothing reads its results. What it does do in the product is hold resources and block normal operation (see the 1065 and 1294 blocks). Jam clearing is covered by `OPENACE_ACE_RETRACT`/`OPENACE_ACE_FEED`/`OPENACE_UNLOAD`. Nothing breaks without it: no other code calls `qualify()`; `recover()` (1033) would revert to the plain `RecoveryMixin` behaviour, and the `current_trial()` checks elsewhere go away.
- risk of changing: low for normal operation; medium for developers who still use it (keep it on a dev branch or behind an explicit developer option).

The blocks below classify the individual sites in case the feature stays.

### openace/coordinator/qualify.py:244 stage argument validation (lines 244-282, 296, 592-593, 626-628, 836-837, 843-844, 992-993)
- class: KEEP
- trigger: bad TEMP/LIMIT/ACE_LIMIT/MM/RESULT/STAGE values.
- today: `QualifyOutcome(False)` -> `gcmd.error`.
- message: "unload_begin requires CONFIRM=1 and finite TEMP" / "LIMIT must be a whole number in 1..200" / "ACE_LIMIT must be a whole number in 1..1000" / "clear requires CONFIRM=1 and MM in 1..40" / "resume accepts no MM" / "STAGE must be one of ..." / "assist_pull MM must be a whole number in 1..100" / "RESULT must be clear or filament, not %r"
- should: input validation of a typed command.
- risk of changing: low.

### openace/coordinator/qualify.py:288 begin: something else is running (lines 288-293, 352-355, 369-370)
- class: KEEP
- trigger: another trial is held, an operation is in flight, or a needed resource is reserved.
- today: refused.
- message: "qualification trial %d is %s; it must end (%s) before a new begin" / "an operation is in flight (%s); wait for it to finish" / "resources busy: %s"
- should: harm prevented: two filament motions on one head/hub at once.
- risk of changing: high.

### openace/coordinator/qualify.py:294 begin: unit and slot must exist and answer (lines 294-311)
- class: KEEP
- trigger: unknown unit, slot no tool uses, unit disconnected, unit has an unconfirmed stop, slot reports no spool.
- today: refused.
- message: "no unit %r is configured" / "no tool uses %s:%d, so it reaches no known head; define a tool for it first" / "unit %s is not connected"
- should: validation; an unconfirmed stop means the feeder may still be turning.
- risk of changing: low.

### openace/coordinator/qualify.py:318 begin: the head's RECORD must be in a particular state (lines 318-324)
- class: REMOVE
- trigger: `unload_begin` and `clear` require the record to be `unknown`; plain `begin` requires `verified_empty`.
- today: refused; the operator must first run `OPENACE_RECOVER` (or FORGET) to put the record in the demanded state.
- message: "unload_begin requires an unknown head and available qualified inlet reading" / "clear requires an unknown head with a qualified inlet reading present" / "head %s is %s (%s), not verified empty; run OPENACE_RECOVER and confirm it is empty before qualifying"
- should: read the inlet sensor and go by it (rule 4). The record is overwritten to `unknown` at line 373 anyway, so demanding a prior state protects nothing.
- risk of changing: low, the live sensor check stays.

### openace/coordinator/qualify.py:328 begin preflight (lines 328-341, 1235-1266)
- class: KEEP
- trigger: head has no presence sensor, no nozzle temperature known, `capture_mm`/`capture_step_mm` unset or out of range, adapter lacks extrude/retract/settle_motion, LIMIT above the adapter's reverse envelope.
- today: refused with all problems listed.
- message: "preflight: head %s has no presence sensor ..." / "no nozzle temperature for %s: ..." / "[openace_head %s] capture_mm is not set ..." / "LIMIT exceeds reverse envelope %s mm (no tip-shaping credit)"
- should: harm prevented: extruder moves with no temperature (cold extrusion) and an edge feed with no sensor to end on. One sub-check is not harm-related: "reverse trial requires configured filament identity" (338-339) when TEMP is given on the command; that one could go.
- risk of changing: medium.

### openace/coordinator/qualify.py:343 begin: assist owner and slot motion (lines 343-357)
- class: KEEP
- trigger: an assist owner that is not this source's enabled owner; any slot of the unit not known idle; assist cannot be reconciled.
- today: refused.
- message: "assist owner is not a known enabled owner of this source" / "unit slot %s has unknown or unowned motion; recover first" / "buffer assist could not be reconciled; run OPENACE_RECOVER"
- should: harm prevented: starting a retract against a feeder that is still assisting forward.
- risk of changing: medium.

### openace/coordinator/qualify.py:391 begin body halts (lines 391, 393, 398, 401, 405, 408, 414)
- class: SOFTEN
- trigger: head selection failed, active head not reported mounted, park failed, sensor quiet failed, `set_temp` rejected, revalidation refused, edge feed failed.
- today: `_Halt` -> the trial becomes `stopped`, keeps its reservations and the host `operation`; way out is `cleanup CONFIRM=1` or abort + `OPENACE_RECOVER`.
- message: "head %s selection failed" / "park did not complete: %s" / "revalidation refused before the edge feed: %s" / the edge feed's reason
- should: when nothing has moved yet (every halt here with `ace_stop=False`), close the trial and release everything; there is nothing to clean up. A failed edge feed should pull back and retry per rule 2.
- risk of changing: low.

### openace/coordinator/qualify.py:1151 revalidate: stop pending, motion barrier, abort, unit gone, print active (lines 1151-1191)
- class: KEEP
- trigger: unit has an unconfirmed stop; `settle_motion` missing, failed or raised; an abort arrived; unit disconnected; a print became active or the printer shut down (`qualification_guard`, `klipper/extras/openace.py:4745`). Called before every motion: 406, 453, 528, 547, 568, 597, 805, 812, 852, 862, 870, 928, 941, 947; and from measure.py 228, 313, 447, 572, 617, 731.
- today: stage halts, trial `stopped`.
- message: "the printer's motion barrier did not complete (%s); the toolhead may still be moving" / "aborted while the motion barrier ran: %s" / "unit %s is not connected" / "a print is active; reverse motion refused"
- should: harm prevented: filament motion during a print's moves, or after the operator said stop (rule 7).
- risk of changing: high.

### openace/coordinator/qualify.py:1192 revalidate: frozen-state and position proofs (lines 1182-1184, 1192-1214)
- class: REMOVE
- trigger: unit session or identity differs from `begin`; the slot's wiring changed; the slot's material or nozzle temperature record differs from the frozen one; printer session changed; active extruder differs; head not "mounted"; toolhead not within 0.5 mm of the park target (`at_park`).
- today: stage halts, trial `stopped`. Same family as the owner's "head not verified at purge position" and "unload head is no longer parked".
- message: "the filament identity of %s:%d changed since begin (now %r at %.0f, frozen %r at %.0f)" / "printer session changed since trial entry; abort/recover" / "the active extruder is %s's, not %s's" / "head %s is not mounted: %s" / "the toolhead is not at the park target: %s"
- should: drop them. Wiring cannot change (edits are blocked by the trial's reservation). A relabelled filament or a unit that reconnected does not make a 5 mm step dangerous. Position: an ACE feed or a few mm of extruder motion is no more harmful 1 mm from the park point than on it; the worst case is a dribble on the bed. Keep only "this head is the active extruder", because the extruder half would otherwise turn a different motor.
- risk of changing: low.

### openace/coordinator/qualify.py:1215 revalidate: temperature must already be exactly right (lines 1215-1232; callers raise at 549, 570)
- class: SOFTEN
- trigger: heater target differs from the frozen target by more than 0.01, or current temperature is not within `ready_band_c`.
- today: `ThermalRefusal`; `pair`/`resume` return a failure without moving ("nothing reheats it here", "nothing waits for it here"); in other stages it halts the trial.
- message: "head %s's heater target is %.0f, not the frozen %.0f (nothing reheats it here)" / "head %s is at %.1f C, not within %g of the frozen %.0f (nothing waits for it here)"
- should: set the target and wait for it, like every other load. Keep a floor: never run the extruder below the minimum extrude temperature. The exact-target and band tests are strict bands (rule 3).
- risk of changing: low, the minimum-temperature floor stays.

### openace/coordinator/qualify.py:1083 TRIAL id must match, including for stop and abort (lines 1079-1086)
- class: REMOVE
- trigger: `TRIAL=` missing, stale or mistyped. Only one trial can exist at a time.
- today: the stage is refused, and that includes `STAGE=stop` and `STAGE=abort` (they go through `_bind` at 716 and 730). A mistyped id means the stop is not obeyed.
- message: "TRIAL=%r is not the open trial (trial %d is open, %s); a stale or unknown id is refused" / "no qualification trial is open (TRIAL=%r); start one with STAGE=begin"
- should: with a single trial the id identifies nothing. Apply every stage, and above all stop/abort, to the open trial (rule 7). Nothing breaks: there is never a second trial to confuse it with.
- risk of changing: low.

### openace/coordinator/qualify.py:1087 stage order (lines 1087-1088, 1093-1096, 827-830)
- class: KEEP
- trigger: a stage issued from a state that does not accept it, or a forward stage in a reverse trial.
- today: refused, trial unchanged.
- message: "trial %d is %s; %s is accepted from %s only; it can go on with %s" / "forward stages cannot run in a reverse trial" / "not a reverse trial" / "rollback assist trial cannot switch to alternating pairs; stop/abort/recover first"
- should: input validation of a typed sequence.
- risk of changing: low.

### openace/coordinator/qualify.py:1089 "uncertain attempt" lock (lines 1089-1092, 1101-1105, 1130-1133)
- class: SOFTEN
- trigger: any earlier half-step whose completion was not confirmed (timeout, fault, exception after submission).
- today: every motion stage is refused from then on; only stop/abort are accepted and `OPENACE_RECOVER` closes the trial with the head unknown. The filament stays wherever it was.
- message: "trial %d has an uncertain attempt (%s); only stop and abort are accepted, and OPENACE_RECOVER closes it"
- should: once a stop is confirmed the motor is not moving; count the attempted length as possibly done and let the operator continue (cleanup at least). A short or unconfirmed move is progress, not the end (rule 3).
- risk of changing: medium, keep the lock while a stop is genuinely unconfirmed.

### openace/coordinator/qualify.py:1106 move guard: unit and session (lines 1106-1127; callers 438, 521, 540, 561, 586, 831, 920; measure.py 78, 720)
- class: SOFTEN
- trigger: unit not configured/connected, unit reconnected since begin (session differs), identity changed, unconfirmed stop, slot presence lost, another operation in flight.
- today: stage refused; for `resume` (561-564) the trial is halted.
- message: "unit %s reconnected since begin (session %s, frozen %s); the trial cannot continue" / "unit %s's identity changed since begin (%s, frozen %s)" / "an operation is in flight; wait for it to finish"
- should: keep "not connected", "unconfirmed stop" and "another operation in flight". A unit that dropped and came back is normal (the owner's rule: ACE disconnect auto-recovers); adopt the new session and continue instead of declaring the trial dead.
- risk of changing: low.

### openace/coordinator/qualify.py:629 cumulative positioning budget
- class: SOFTEN
- trigger: commanded ACE positioning so far plus this step would exceed the frozen `capture_mm`; uncertain and short attempts are charged in full.
- today: `advance`/`pair` refused.
- message: "%d mm commanded so far + %d would exceed the frozen capture_mm %d (uncertain attempts count)"
- should: keep the per-step bound (line 626, a feeder pushing far into closed gears buckles filament). Charge what was achieved, not what was commanded, and let the operator go past the configured distance: a commanded-length ledger is a strict band (rule 3).
- risk of changing: medium, pushing well past the nip grinds filament.

### openace/coordinator/qualify.py:445 "first step must be MM=1" and reverse LIMIT (lines 443-449, 838-841)
- class: REMOVE
- trigger: the first rollback pull or reverse pair is not exactly 1 mm; or the summed reverse steps reach LIMIT.
- today: refused.
- message: "first rollback pull must be MM=1" / "first reverse pair must be MM=1; observe compliance" / "rollback pull would exceed frozen LIMIT (all attempted reverse steps count)" / "reverse LIMIT reached; stop and reassess, no automatic extension"
- should: the MM=1 rule is supervision ceremony; remove. LIMIT bounds extruder reverse travel that the operator typed moments earlier; attempted-not-achieved accounting makes it fire early. Nothing breaks: each step is still bounded to 5 mm and the inlet sensor ends the sequence (line 866).
- risk of changing: low.

### openace/coordinator/qualify.py:876 ACE retract lengths in reverse and cleanup stages (lines 843-846, 876, 953) — MISSING LIMIT
- class: KEEP
- trigger: `unload_more` checks its budget against ACE_LIMIT (845, max 1000 mm). But `unload_finish` retracts the full `config.retract_mm` (876; default 900, configurable to 3000) and REQUIRES the inlet to read clear first (856, 873), and `cleanup` retracts `retract_mm` unconditionally (953). `unload_finish` followed by `unload_more` can command 900 + 1000 = 1900 mm with the head sensor clear throughout.
- today: 845 refuses over-budget `unload_more`; the 900 mm retract has no check at all.
- message: "ACE_LIMIT remaining budget exceeded; no automatic reset"
- should: keep the budget (harm prevented: pulling the filament out of the ACE, rule 6) and ADD the limit that is missing: the full-length retract must not be issued when the head sensor reads clear, and the total retracted beyond the sensor-clear edge must be bounded by the known path length. This is the same class as the owner's counter-example.
- risk of changing: high, this is the one place here that needs a limit added, not removed.

### openace/coordinator/qualify.py:432 CONFIRM=1 attestations (lines 432, 847-848, 917-919, 989-990)
- class: REMOVE
- trigger: CONFIRM=1 missing on rollback stages, `unload_finish`, `cleanup`, `resolve`.
- today: refused.
- message: "CONFIRM=1 must attest strand held in the gears and observed compliance" / "CONFIRM=1 must assess that the tip is clear of the gears" / "CONFIRM=1 is required: cleanup authorises an extruder retract and an ACE retract" / "CONFIRM=1 is required: resolve records the operator's assessment"
- should: the operator typed the stage; a second token saying they meant it proves nothing about the hardware. Nothing breaks without it.
- risk of changing: low.

### openace/coordinator/qualify.py:590 "capture qualification is required before assist trials"
- class: REMOVE
- trigger: the head's live `capture_step_mm` is smaller than the value frozen at begin, i.e. the config changed mid-trial. The message is a leftover of the token design; no "capture qualification" exists to be required.
- today: `assist_begin`/`assist_pull` refused.
- message: "capture qualification is required before assist trials"
- should: delete. Nothing depends on it.
- risk of changing: low.

### openace/coordinator/qualify.py:434 capability checks (lines 433-437, 474-475, 601-602, 609-613, 937-938)
- class: KEEP
- trigger: rollback on a trial that did not start with filament at the inlet; unit has no rollback assist; assist test on a non-ACE2 unit; assist not enabled; adapter lacks `assist_pull`/`retract`.
- today: refused or halted.
- message: "rollback assist requires a present-inlet unload_begin, never a free-strand entry" / "unit has no rollback assist capability" / "buffer assist qualification is ACE2 only" / "assist is not enabled" / "printer adapter has no assist_pull"
- should: the hardware cannot do what was asked; validation.
- risk of changing: low.

### openace/coordinator/qualify.py:866 no reverse pair when the inlet reads clear
- class: KEEP
- trigger: `unload_pair` and the head sensor does not read present.
- today: halts.
- message: "inlet is clear or unavailable; no more reverse pairs, assess before finish"
- should: harm prevented: retracting with no filament confirmed at the head (rule 6).
- risk of changing: medium.

### openace/coordinator/qualify.py:457 sensor-state preconditions that end the trial (lines 457-458, 468-469, 481-483, 815-816, 898-899)
- class: SOFTEN
- trigger: inlet not present when rollback assist arms or while arming; reading unavailable after a pull; inlet reading changed between command entry and stage start; inlet still present after `unload_more`.
- today: `_Halt` -> trial `stopped`; for a reverse trial that means abort + RECOVER only (`_next_stages`, 800-801).
- message: "rollback assist requires a fresh present inlet and strand held in the gears" / "inlet cleared while rollback assist was arming; stop and assess" / "inlet observation changed or became unavailable during entry; reassess" / "inlet is present or unavailable after unload_more; commanded budget retained; abort/recover"
- should: report the reading and leave the trial where it was so the operator can choose the next step; a sensor reading that differs from the expectation is information, not an end.
- risk of changing: low.

### openace/coordinator/qualify.py:648 ACE and extruder half-step results (lines 648-657, 689-701, 889-896, 963-973)
- class: SOFTEN
- trigger: the feed/retract/extrude was not issued, ended without `MOTION_DONE`/`ACTION_DONE` (timeout, fault, short), or the stop after it was not confirmed.
- today: trial `stopped`; an ended-without-completing step is recorded `uncertain`, which triggers the lock at 1089.
- message: "ACE feed of %d mm ended without completing (%s); the attempt is uncertain" / "the extruder %s of %d mm failed: %s; the attempt is uncertain" / "ACE reverse retract uncertain: %s" / "could not confirm %s stopped after the ACE feed of %d mm"
- should: "stop not confirmed" stays a hard stop (the feeder may still be turning). A move that ended short with a confirmed stop is progress: record it and stay in the same state (rule 3). "Was not issued" moved nothing and should not stop the trial at all.
- risk of changing: medium.

### openace/coordinator/qualify.py:399 sensor quiet / restore failures (lines 399-401, 461-463, 858-860, 900-902, 931-933)
- class: SOFTEN
- trigger: the head's runout sensor could not be quieted before a stage or restored after it.
- today: `_Halt`, trial `stopped`. At 900-902 this happens after the retract already succeeded.
- message: the operation manager's quiet problem / "sensor restore failed: %s"
- should: a failed quiet: retry once, then run anyway outside a print (no print is active, so a runout trip does nothing). A failed restore: report loudly and retry on the next stage/close; do not fail the completed stage. Do keep reporting it: a runout sensor left off matters for the next print.
- risk of changing: low.

### openace/coordinator/qualify.py:913 cleanup refused for reverse and assist trials (lines 913-916)
- class: SOFTEN
- trigger: `cleanup` on a reverse trial or after an assist test.
- today: refused; the only exits are abort + `OPENACE_RECOVER`, leaving the head unknown and the filament in place.
- message: "reverse trials cannot use forward cleanup; abort/recover" / "assist trial requires abort/recovery and operator clearing; no automatic capture cleanup"
- should: offer the ordinary unload (sensor-guided pull-back) from these states.
- risk of changing: medium.

### openace/coordinator/qualify.py:1001 resolve: the sensor overrules "clear" (lines 1001-1004)
- class: KEEP
- trigger: operator says RESULT=clear while the head sensor reads filament.
- today: refused.
- message: "RESULT=clear rejected: the inlet sensor of head %s reads present right now; contradictory sensor evidence beats the operator's word"
- should: harm prevented: recording the head empty with filament in it, so the next load pushes a second filament into the hub. Rule 4.
- risk of changing: high.

### openace/coordinator/qualify.py:1023 resolve refused while a stop or motion is unresolved (lines 1023-1030)
- class: KEEP
- trigger: the unit has an unconfirmed stop or the printer motion hold is set.
- today: refused.
- message: "... (resolve never releases one)" / "the printer's motion state is uncertain after %s (%s); run OPENACE_RECOVER"
- should: harm prevented: releasing the head for loading while a feeder may still be moving.
- risk of changing: medium.

### openace/coordinator/qualify.py:1065 recovery reports not-ok for an open trial (lines 1043-1071)
- class: SOFTEN
- trigger: `recover()` runs while a trial is held. If the trial is open (staged, positioned, paired, cleaned, ...) recovery "changes nothing about it" and sets `report.ok = False` (1066); if it is closable but a stop is still unconfirmed it "stays held" (1051).
- today: `OPENACE_RECOVER` reports a question. Inside RESUME this is `report.ok` False -> "recovery incomplete; the print stays paused" (`klipper/extras/openace.py:4206-4209`), on every press, until the operator types `OPENACE_QUALIFY TRIAL=n STAGE=abort` and `OPENACE_RECOVER`. Meanwhile the host's `operation = "qualify #n"` refuses every `T<n>` (`openace.py:2775`).
- message: "qualification trial %d is %s on %s (head %s); recovery changes nothing about it. It continues with OPENACE_QUALIFY TRIAL=%d STAGE=..." / "qualification trial %d (%s) stays held: %s; rerun OPENACE_RECOVER"
- should: recovery, and certainly a print start or RESUME, should end any trial itself: confirmed stop, restore the sensor, release reservations, head unknown, then assess the head by its sensor. A forgotten bench trial must not be able to hold a print.
- risk of changing: low, this is what abort + RECOVER already does in two steps.

### openace/coordinator/qualify.py:1294 a failed stage keeps every reservation (lines 1294-1316)
- class: SOFTEN
- trigger: any `_Halt` in any stage.
- today: `scheduler.cancel_all(reason)` (cancels every scheduled item, not only the trial's), the trial becomes `stopped`, and `head:<h>`, `printer:motion` and the unit slot stay reserved with the host `operation` set, until cleanup+resolve or abort+RECOVER. The command returns as `gcmd.error`.
- message: "stopped after %s failed: %s"
- should: when the stop is confirmed and no motion hold exists, release the reservations and close; hold only while something is genuinely unconfirmed. `cancel_all` should be scoped to the trial.
- risk of changing: medium.

### openace/coordinator/qualify.py:1283 unexpected exception re-raised from a stage (lines 1283-1285, 1166-1168)
- class: UNSURE
- trigger: any non-`_Halt` exception inside a stage body or the motion barrier.
- today: the trial is halted, then the exception is re-raised into the g-code handler. If it is not a Klipper command error, Klipper reports an internal error and shuts down.
- message: "internal error during %s"
- should: need to know which exceptions reach here in practice (adapter bugs versus native safety errors). Native safety errors must propagate; openACE's own bugs should become a console error, not a shutdown.
- risk of changing: medium.

## measure.py

### openace/coordinator/measure.py:61 the whole measure_* feature
- class: REMOVE
- trigger: n/a (feature-level). Eight stages producing a "candidate" `path_clear_mm` that is never written (`290-294`, `'qualified': False`).
- today: reachable through `OPENACE_QUALIFY STAGE=measure_*`.
- message: n/a
- should: do not ship it. The swap now learns the route length itself (`select.py:1588-1600`, added after the live "path_clear_mm must be measured" refusal). Nothing reads `candidate`. Nothing breaks without it; `unload.py:61` should stop asking for a "measured" value at the same time.
- risk of changing: low.

### openace/coordinator/measure.py:57 stage/trial/argument validation (lines 57-58, 69-77, 88-89, 101-109, 135-136, 141-147, 162-169, 175-179)
- class: KEEP
- trigger: a non-measure stage in a measurement, wrong TRIAL, unknown stage, trial already stopped, CONFIRM missing, MM/MODE/PROBE_TIME_S/RESULT/limits out of range, A and B the same source or on different heads.
- today: refused.
- message: "measurement accepts measure_* stages or stop/abort/resolve only" / "TRIAL must name the open measurement" / "measurement stopped or complete; resolve/abort/recover" / "CONFIRM=1 required" / "MM must be in 1..50" / "MODE must be assist or feed" / "PROBE_TIME_S must be finite in 1..60" / "%s must be an integer in %d..%d" / "A and B must be distinct sources" / "both sources must be wired to the same head" / "actual inlet arrival cannot be invented or relabelled"
- should: input validation. (The TRIAL-id and CONFIRM points from the qualify blocks apply here too.)
- risk of changing: low.

### openace/coordinator/measure.py:80 a failed guard destroys the measurement (lines 78-80, 112-116)
- class: SOFTEN
- trigger: `_move_guard` returns a reason (e.g. another operation briefly in flight, unit reconnected), or the probe unit cannot measure travel / assist travel.
- today: instead of refusing, it runs a stage whose only job is to raise `_Halt`: the trial becomes `stopped`, and line 74-75 then refuses every later stage. All positions and observations so far are lost.
- message: the guard's reason / "probe telemetry unsupported; no motion permitted" / "assist probe travel is not qualified for this firmware; use MODE=feed"
- should: refuse that one command and leave the trial intact. The message even tells the operator to "use MODE=feed", which is impossible once the trial is stopped.
- risk of changing: low.

### openace/coordinator/measure.py:94 bracket and sequencing rules (lines 83-87, 90-99, 117-118, 133-134, 146-147)
- class: REMOVE
- trigger: reference already taken; a retract/advance that would land outside "the observed bracket"; A's commanded total over ACE_LIMIT where forward advances are charged too; probe before reference; withdraw before a probe; result without an arrival.
- today: refused.
- message: "reference cannot be reset within a trial" / "advance must lie strictly inside an observed bracket above reference" / "refinement must lie strictly inside the observed bracket" / "absolute ACE_LIMIT exhausted; advances never replenish it" / "reference compliance and confirmed B withdrawal required"
- should: these enforce a bisection protocol, not hardware safety: "strictly inside the bracket" is a strict band on where the operator may look. The one physical bound, how far A is pulled back, should be a net distance from the sensor edge, not a ledger that also charges pushes. Nothing breaks: the withdraw credit (next block) and the clear-inlet check (304) are what protect the hub.
- risk of changing: low.

### openace/coordinator/measure.py:126 cumulative probe budgets (lines 126-130, 139-140)
- class: REMOVE
- trigger: more than 20 probes, more than 4000 mm of B feed or B withdrawal in total, more than 60 s of assist time in total.
- today: refused.
- message: "cumulative assist time budget exhausted" / "frozen probe count/feed budget exhausted" / "frozen B withdrawal budget exhausted"
- should: each probe is already bounded (PROBE_LIMIT per feed, 1..60 s per assist) and each withdrawal is bounded by what was fed. Lifetime totals protect nothing.
- risk of changing: low.

### openace/coordinator/measure.py:137 withdrawal limited to what the probe fed
- class: KEEP
- trigger: `measure_withdraw MM` is more than the remaining measured forward travel of B.
- today: refused before anything is sent.
- message: "MM exceeds remaining observed probe withdrawal credit"
- should: harm prevented: pulling B back further than it was pushed, i.e. out of the ACE (rule 6). This is the limit the owner's counter-example lacked; it is right here.
- risk of changing: high.

### openace/coordinator/measure.py:156 begin: real preconditions (lines 156-159, 170-172, 182-199, 211-212, 221-222)
- class: KEEP
- trigger: a trial or operation already running; a unit with an unconfirmed stop; a unit that cannot measure travel; disconnected; slot empty; a slot not idle; no feed speed; inlet not reading clear; resources busy.
- today: refused.
- message: "trial or operation already holds resources" / "unit %s cannot measure travel; the measurement needs measured travel from both sources" / "unit %s disconnected or unresolved stop" / "unit %s has non-idle or unknown motion" / "qualified fresh clear inlet required; clear alone is not the reference" / "measurement resources busy (both sources reserved atomically)"
- should: harm prevented: feeding B into a hub that already holds filament at the inlet, or moving a slot that is already moving.
- risk of changing: medium.

### openace/coordinator/measure.py:208 begin: record-state and identity proofs (lines 201-202, 208-209)
- class: REMOVE
- trigger: either source has no filament identity record; the head's record is anything other than `unknown` (a head recorded EMPTY is refused); any assist owner exists anywhere.
- today: refused; the operator must FORGET the head to make it "unknown" first.
- message: "configured filament identity required for both sources" / "no assist ownership and unknown head required"
- should: delete. No extruder moves in a measurement, so material and temperature are irrelevant; the live clear-inlet check at 211 is the real precondition. Nothing breaks.
- risk of changing: low.

### openace/coordinator/measure.py:243 reference and bracket failures end the trial (lines 242-243, 281-282)
- class: SOFTEN
- trigger: the reference feed did not reach the inlet within REFERENCE_LIMIT; or the operator's observation contradicts an earlier one.
- today: `_Halt` -> trial stopped, measurement lost.
- message: "reference feed did not reach inlet; datum not established" / "contradictory observed boundaries; bracket invalid"
- should: a feed that did not arrive: pull back and retry (rule 2), then report. A contradictory observation: reject that observation and keep the trial.
- risk of changing: low.

### openace/coordinator/measure.py:296 `raise` inside `finally` replaces the real failure
- class: SOFTEN
- trigger: the sensor restore returns a note while a stage is ending for another reason.
- today: `raise _Halt('sensor restore failed: ...', False)` inside the `finally` (295-298) REPLACES any in-flight `_Halt(..., True)`. The original reason is lost and `ace_stop` becomes False, so the emergency stop that the original halt asked for is not issued.
- message: "sensor restore failed: %s"
- should: never raise from the `finally`; attach the restore note to the outcome. This is a place where softening the bookkeeping check restores a stop that matters (rule 7).
- risk of changing: low.

### openace/coordinator/measure.py:306 inlet must stay clear
- class: KEEP
- trigger: the head sensor does not read clear before a reference, an A move, a probe, a confirmation or the result.
- today: `_Halt` with an ACE stop; trial stopped.
- message: "fresh qualified inlet must remain clear; position uncertain"
- should: harm prevented: B being pushed into a path that A occupies at the head (two filaments in the hub).
- risk of changing: high.

### openace/coordinator/measure.py:358 bounded source move results (lines 338-339, 341-343, 352-360, 362-364)
- class: SOFTEN
- trigger: abort pending; the unit refused the move; the move ended on a fault, timeout or (for A) the inlet tripping; the stop after it was not confirmed; the live guard changed.
- today: `_Halt` -> trial stopped.
- message: "aborted before A submission" / "A move refused: %s" / "bounded source motion failed: %s" / "source stop unconfirmed"
- should: keep abort and "stop unconfirmed" as hard stops. A refused move moved nothing: refuse the command, keep the trial. A short move with a confirmed stop is progress: record the achieved travel (rule 3).
- risk of changing: medium.

### openace/coordinator/measure.py:374 after-the-fact withdrawal overrun
- class: SOFTEN
- trigger: after a completed B withdrawal, measured reverse travel + 3 mm exceeds the remaining credit.
- today: `_Halt` with an ACE stop on a motor that has already stopped; trial lost.
- message: "observed reverse exceeds remaining probe withdrawal allowance; no corrective move"
- should: the move is over; halting protects nothing. Clamp the credit to zero, warn, and refuse further withdrawals at line 137.
- risk of changing: low.

### openace/coordinator/measure.py:399 telemetry plausibility ends the trial with B still in the hub (lines 399-406, 559-564, 588-590)
- class: SOFTEN
- trigger: the unit's travel reading is rejected, has the "wrong encoder direction", exceeds PROBE_LIMIT on an assist, the assist start was not acknowledged, or measured travel minus 3 mm is not positive.
- today: `_Halt`; `_halt` (794-798) zeroes the withdrawal credit. B has just been fed toward the hub and there is now no stage that may pull it back: the trial is stopped and line 137 would refuse anyway. Same family as the owner's "outside plausible motion envelope".
- message: "invalid probe telemetry: %s" / "invalid probe telemetry: wrong encoder direction" / "assist start acknowledgement unavailable; diagnostic observation only, zero credit" / "probe source not advancing at the ACE; obstruction location not established"
- should: when the reading cannot be trusted, fall back to the COMMANDED forward length as the withdrawal bound (it cannot exceed what was pushed, so rule 6 holds) and withdraw B before stopping. Leaving a probe filament in the shared path is the one outcome that sets up a hub collision.
- risk of changing: medium, the fallback bound must never exceed the commanded feed.

### openace/coordinator/measure.py:506 assist probe safety exits (lines 451-452, 505-506, 545-546, 552-556)
- class: KEEP
- trigger: an assist owner already exists; a stop, arrival or guard change happened before the assist was submitted; the assist stop was not confirmed; the inlet reading after the stop is unavailable or disagrees with the arrival event.
- today: `_Halt`, trial stopped, reservations held.
- message: "assist owner already exists" / "assist not submitted after stop/guard change: %s" / "assist stop unconfirmed; reservations retained" / "inlet observation unavailable or inconsistent after assist stop"
- should: harm prevented: an assist feed with no length bound left running, or started after the operator stopped.
- risk of changing: high.

### openace/coordinator/measure.py:614 edge feed and reverse edge failures (lines 612-614, 634-645)
- class: SOFTEN
- trigger: the edge feed failed for a reason other than "no arrival"; the reference reverse was refused; its stop was unconfirmed; the clear edge was not seen.
- today: `_Halt`, trial stopped.
- message: the edge feed's reason / "reference reverse refused: %s" / "reference reverse stop unconfirmed" / "fresh reference clear edge not established"
- should: keep "stop unconfirmed". For the others: pull back and retry (rule 2), then leave the trial open and report.
- risk of changing: low.

### openace/coordinator/measure.py:670 live guard: frozen-state and park proofs (lines 675-676, 682-683, 687-694, 696-705, and the override at 725-746; callers 362, 503, 514, 550, 580, 596, 607, 643, 711)
- class: REMOVE
- trigger: ANY configuration revision change since begin (a colour edit on an unrelated slot bumps it); unit session/identity/fault changed; wiring changed; identity record changed; feed speed changed; printer session changed; head not active/mounted; `at_park` missing or false; head has no sensor.
- today: `_Halt` with an ACE stop; trial stopped. On a target without `at_park` (701-703) the measurement can never run.
- message: "routing/configuration changed during measurement" / "source session/identity/fault changed during measurement" / "source filament identity changed during measurement" / "source feed speed changed during measurement" / "mounted head changed during measurement" / "park position unavailable or changed during measurement" / "inlet qualification lost during measurement"
- should: a measurement moves only ACE feeders against a head sensor; the toolhead's XY position and the filament's label have no bearing on it. Keep the first two lines of the guard (print active / shutdown, via `qualification_guard`), "unit disconnected or faulted" and "slot empty". Nothing breaks without the rest: wiring cannot change under the reservation.
- risk of changing: low.

### openace/coordinator/measure.py:788 resolve/assess blocked by a stop obligation (lines 777-792)
- class: KEEP
- trigger: either source unit has an unconfirmed stop.
- today: `resolve` refused; the candidate is discarded.
- message: the unit stop refusal text
- should: harm prevented: releasing the head while a feeder may still be moving.
- risk of changing: medium.
