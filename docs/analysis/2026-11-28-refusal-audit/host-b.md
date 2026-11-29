# host-b: print lifecycle, pause/resume, job map, tool commands, heater handling

Files: `klipper/extras/openace.py` (2600 to end), `klipper/extras/openace_lifecycle.py`, `klipper/extras/openace_runtime.py`, `klipper/extras/openace_heater.py`.
Everything below was read from the code; nothing was run. Where a verdict depends on code outside these files (coordinator, `openace/binding/resume.py`) the block says so.

## Summary

Counts (65 findings; near-identical sites are grouped and their lines listed):

| class | count |
|---|---|
| KEEP | 30 |
| SOFTEN | 27 |
| REMOVE | 4 |
| UNSURE | 4 |

The five that matter most:

1. `openace.py:4981` + `2834` — a motion fault on a slot the tool change is itself using is latched for the print, so a swap whose retry SUCCEEDED still pauses the print afterwards (rule 2).
2. `openace.py:4255` — a Python exception during a swap gets exactly one RESUME; after that every RESUME is refused with "Repair the implementation", so the print is lost (rules 1, 2, 5).
3. `openace.py:3095` — a refusal inside any macro the target did not declare deliberately unwinds with an error, which ends the print (rule 1); the start-up scan already knows which macros these are and only warns.
4. `openace.py:4044` / `4038` — RESUME's final "is the tool ready" proof refuses on a temperature band, "material is not set", "feed assist not established", or "required tool is not established" (a print that never issued a T command cannot be resumed after a plain PAUSE) (rules 3, 4, 5).
5. `openace_heater.py:280` + `openace.py:3541/4228/4273` — an `M104/M109 T<n>` for an unassigned tool is marked "never retry": the print pauses and RESUME answers "cancel the print" forever (rule 1).

Also worth a look: `openace.py:4224` (a failed position snapshot means no park AND no resume, permanently), `openace_lifecycle.py:221` (the "job mapping not established" gate), `openace.py:3931` (a Stop tap with a stale id is ignored, rule 7), and the missing limit at `openace.py:4483` (`OPENACE_ACE_RETRACT` pulls up to 1500 mm on `CONFIRM=1` alone, rule 6).

## Findings

### klipper/extras/openace.py:2639 filament macro with no ACE driver
- class: KEEP
- trigger: vendor LOAD/UNLOAD/EXTRUDE macro on an ACE-fed head while `coordinator`/`routing` is None (only before `klippy:ready`; the coordinator is always built at line 697)
- today: console error
- message: "openace: %s on ACE-fed head %s needs the ACE driver (not loaded); run OPENACE_RECOVER or check the unit"
- should: harm prevented: the vendor macro would push/pull against the ACE with nothing driving it. Effectively dead after ready; same guard at 2769, 4041, 4368, 4397, 4475, 4540, 4577, 4676.
- risk of changing: low, nearly unreachable

### klipper/extras/openace.py:2666 LOAD_FILAMENT tool arguments
- class: KEEP
- trigger: `TOOL=` missing and not exactly one candidate (2666); tool unassigned (2671); tool loads a different head than `T=` (2673)
- today: console error
- message: "openace: %s on %s: say which filament with TOOL=<n> (candidates: ...)" / "T%d is unassigned" / "T%d loads head %s, not %s"
- should: plain input validation of a typed command
- risk of changing: low

### klipper/extras/openace.py:2682 operator motion refused while a print is running / another operation runs
- class: KEEP
- trigger: an operator filament command while `print_stats` is `printing` (allowed when `paused`), or while `self.operation` is set. Sites: 2682, 2684 (purge), 4366, 4370 (unload), 4414 (FORGET), 4438 (EMPTY), 4469, 4473 (ACE retract), 4501, 4503 (ACE feed), 4536, 4538 (assist off), 4581, 4588, 4609 (measure), 4681, 4702, 4723 (qualify), 4749 (`_qualification_motion_refusal`)
- today: console error
- message: "openace: %s is refused while a print is running" / "openace: %s is in progress; wait for it to finish"
- should: harm prevented: filament motion during a print's own moves, or two motions on one path. Two small inconsistencies: `OPENACE_ASSIST_OFF` (4536) and `FORGET` (4414) refuse even when the print is PAUSED, unlike the others; harmless but arbitrary.
- risk of changing: low

### klipper/extras/openace.py:2686 EXTRUDE_FILAMENT needs a "verified" load
- class: SOFTEN
- trigger: the purge/extrude macro on an ACE-fed head whose record is not `state == "loaded"` with a destination AND `verified` (e.g. after a restart, a cancel, a disconnect, or any step that marked the head unknown)
- today: console error; nothing moves
- message: "openace: %s on %s needs a verified load; run OPENACE_RECOVER HEAD=%s first"
- should: `verified` is proof-of-state (rule 5). What the purge actually needs is which slot to assist from. Require only a recorded destination plus the head sensor reading filament (rule 4); if the destination is unknown, say "openACE does not know which slot feeds this head" instead of sending the operator to RECOVER.
- risk of changing: medium, an extrude from the wrong slot's assist would pull against an unassisted spool

### klipper/extras/openace.py:2694 purge ended uncertain
- class: UNSURE
- trigger: `coordinator.run_with_assist` returns a reason (unresolved stop, unit not connected, assist owner mismatch, "resources busy", assist could not start, unconfirmed assist-off)
- today: console error after the fact; head may be marked unknown
- message: "openace: %s on %s: %s. Run OPENACE_RECOVER before printing resumes."
- should: need to know which of those reasons fire in practice (`openace/coordinator/assist.py:374`, outside this area). "assist owner on %s is ...; run OPENACE_RECOVER" looks like bookkeeping; an unconfirmed assist-off is real (unbounded feed).
- risk of changing: medium

### klipper/extras/openace.py:2709 T<n> is unassigned
- class: SOFTEN
- trigger: a T command whose tool resolves to nothing in the job map / default map
- today: console error outside a print; in a print it pauses through `_refuse`, and RESUME re-selects the same unassigned tool and stays paused forever (the job map is frozen, see `openace_lifecycle.py:847`)
- message: "T%d is unassigned; run OPENACE_MAP_TOOL"
- should: the refusal itself is right (there is nowhere to feed from), but mid-print the advice cannot work. Either allow the paused print's map to take the assignment, or say so. The start preflight catches this only when the file scan finished.
- risk of changing: medium, touches the frozen-map rule

### klipper/extras/openace.py:2775 selection while another operation is in progress
- class: KEEP
- trigger: `_select_impl` entered while `self.operation` is set (a reconnect pumping the reactor, a qualification trial that holds `operation` for its whole life)
- today: console error; from the print stream it pauses, RESUME retries
- message: "%s is in progress; wait for it to finish"
- should: harm prevented: two filament motions into one hub. See 4589 for the trial that can hold this forever.
- risk of changing: medium

### klipper/extras/openace.py:2784 unit blocked (`_unit_blocked`, 3937)
- class: KEEP
- trigger: destination's unit is not configured, flagged replaced, or its status is not `ready`. Called from 2784, 4604, 4699 and `openace_lifecycle.py:439`
- today: console error; from the print stream a pause, and RESUME reconnects the unit first
- message: "openace: unit %s is %s: %s"
- should: nothing can feed from a unit with no link; pause-and-resume is already the response in a print
- risk of changing: low

### klipper/extras/openace.py:2823 failed selection outside a print
- class: KEEP
- trigger: `routing.select` returned not-ok and no print is active
- today: console error, head set to standby
- message: "openace: selecting T%d failed at %s: %s. Run OPENACE_RECOVER before printing resumes."
- should: it only reports; in a print the same outcome pauses (2825). The tail "Run OPENACE_RECOVER" is boilerplate that should not be appended to failures that need no recovery.
- risk of changing: low

### klipper/extras/openace.py:2881 "The print could NOT be paused; erroring out instead"
- class: SOFTEN
- trigger: `_verified_pause` returned False (the reader still looks active, or the job/record scope changed while the vendor PAUSE yielded). Sites: 2847-2848 and 2881-2885 (`_pause_print_after_failure`, whose callers at 2794, 2815, 2818, 2825 then raise), 3112-3114 (`_refuse`), 3493-3495 (start-macro wrapper)
- today: a g-code error out of a file command: the print ends
- message: "!! openace: selecting T%d failed at %s: %s. The print could NOT be paused; erroring out instead."
- should: rule 1. The error is as fatal as what it is avoiding. Request the native suspension (`native_suspension.request`, which the async path already relies on), record the command for replay and return; raise only when Klipper is shut down.
- risk of changing: medium, if the reader genuinely keeps running the print continues on a failed swap

### klipper/extras/openace.py:2868 failed selection inside a vendor start macro unwinds the macro
- class: KEEP
- trigger: a selection fails while a declared start macro (START_PRINT) is running
- today: raises `SelectionInterrupted`; the wrapper (3465) pauses and RESUME re-runs the start macro
- message: "!! ... %s was interrupted there: its remaining start-up (heating, purge) did not run. Fix the cause and RESUME"
- should: harm prevented (live 2026-09-22): the macro's remaining lines heated and purged a cold, wrong extruder
- risk of changing: high

### klipper/extras/openace.py:4981 device motion fault during a swap is latched against the print
- class: SOFTEN
- trigger: any `MOTION_FAULT`/`CONNECTION_LOST`/`ACTION_FAILED` event from a unit while a job is active, when `_fault_concerns_print` (2943) says the slot is loaded in a head OR is one the operation in flight is using (2967). The driver emits `MOTION_FAULT` for ordinary feed failures (`openace/drivers/runtime.py:758, 781, 930`), and every subscriber gets every event.
- today: `_latch_fault` (2899) suspends the file reader at once; the checkpoint after the selection (2834) then turns it into a pause. So a feed error the coordinator's own retry loop recovered from still pauses the print after the swap succeeded.
- message: "!! openace: filament motion faulted during the print. Print paused: fix the cause, run RESUME." (the text is the unit's reason when it gave one)
- should: rule 2. A fault on a source the running operation owns belongs to that operation: let its retry loop decide and pause only if it gives up. Latch only faults on sources no operation is handling (the head that is printing).
- risk of changing: medium, a fault arriving just after the operation closed must still be caught

### klipper/extras/openace.py:2961 fault that names no unit or slot
- class: UNSURE
- trigger: a latching event with no `source` or no `slot` in its data
- today: treated as concerning the print: pause
- message: (the fault's reason)
- should: need to know which events arrive without a slot (stop-engine faults at `openace/drivers/stop_engine.py:245-535` may). If they are stale stop confirmations, pausing protects nothing.
- risk of changing: medium

### klipper/extras/openace.py:3088 refusal of an operator-typed command raises
- class: KEEP
- trigger: `_refuse` called for a command that did not come from the print file
- today: console error; a console error does not end a print
- message: "openace: <fault text>"
- should: correct response for a typed command
- risk of changing: low

### klipper/extras/openace.py:3095 refusal inside an undeclared macro (UNWIND_UNPROTECTED)
- class: SOFTEN
- trigger: a file command reaches an openACE refusal while any `gcode_macro` not listed in the target's `VENDOR_START_MACROS`/`VENDOR_HEATER_MACROS` is executing (a slicer tool-change macro, a user wrapper around T<n>); also when declared macros run with no boundary installed (`openace/binding/refusal.py:66`)
- today: native pause, then `SelectionInterrupted` propagates as an error: the print ends. The code calls this "the one place openACE overrides pause, never cancel".
- message: "%s. This happened inside %s, which the target did not declare, so its remaining body could not be allowed to run."
- should: rule 1. `_warn_about_unprotected_macros` (3196) already computes the set of macros that reach an owned command; wrap those with the same boundary at start-up instead of only logging a warning, so the unwind is caught and becomes a pause with replay.
- risk of changing: high, an auto-wrapped macro is replayed from the top on RESUME, which is only right if it is repeatable

### klipper/extras/openace.py:3466 SelectionInterrupted without a fault object is re-raised
- class: REMOVE
- trigger: a `SelectionInterrupted` whose `.fault` is not an `OpenACEFault`
- today: propagates as an error (print ends)
- message: none of its own
- should: every raiser in this file attaches a fault (2872-2875, 3091-3093, 3101-3105). It is a reviewer's belt-and-braces check; if it ever fired it would cost a print. Treat a missing fault as a generic selection failure and pause.
- risk of changing: low

### klipper/extras/openace.py:3468 nested boundary re-raises
- class: KEEP
- trigger: an interruption caught by an inner boundary (protected macro called from a protected macro)
- today: re-raised so the outermost boundary pauses
- message: none
- should: harm prevented: the outer macro's remaining heat and purge running after a failed selection
- risk of changing: high

### klipper/extras/openace.py:3476 retired command scope
- class: KEEP
- trigger: a yielding heater call returns after its job was cancelled or replaced
- today: returns quietly, or re-raises when the retirement evidence does not match
- message: none
- should: harm prevented: an old job's macro tail acting on a new job. The re-raise branch (3482) is a dev assertion; it should also return quietly.
- risk of changing: medium

### klipper/extras/openace.py:3536 "interrupted work belongs to another job"
- class: REMOVE
- trigger: the replay record's job identity differs from the current job's
- today: RESUME does nothing, print stays paused, permanently (the record never changes)
- message: "!! openace: interrupted work belongs to another job; establish its mapping before RESUME"
- should: the record is cleared on every job clear (`openace_lifecycle.py:299`) and rewritten on adoption (`resume.py:350`), so the mismatch should not occur; if it does, the stale record should be dropped and RESUME should carry on, not strand the print.
- risk of changing: low

### klipper/extras/openace.py:3541 RETRY_NEVER ("cancel the print")
- class: SOFTEN
- trigger: a recorded fault with `retry == RETRY_NEVER`. The only producer is `openace_heater.py:280`: a routed `M104/M109 T<n>` from the file whose tool is unassigned. Enforced at 3541, 4228-4232 and 4273-4276.
- today: the print pauses and every RESUME is refused
- message: "!! openace: %s. This cannot be retried; cancel the print." / "No automatic retry is permitted"
- should: rule 1. A preheat for a tool with no route is not worth a print: log it and skip the heat (the later T<n> will pause with a useful message if the tool is really used), or re-resolve on RESUME against the current map.
- risk of changing: low, the unassigned T<n> still pauses on its own

### klipper/extras/openace.py:3555 "no declared replay contract"
- class: SOFTEN
- trigger: the command a pause swallowed is not a T<n>, a heat command or `OPENACE_CHECKPOINT`
- today: RESUME refused, permanently
- message: "!! openace: %s has no declared replay contract; the print stays paused"
- should: warn that the command was not repeated and continue; a paused-forever print is worse than one skipped line.
- risk of changing: low, hard to reach

### klipper/extras/openace.py:3568 temperature-wait intent unavailable
- class: SOFTEN
- trigger: replaying a swallowed `TEMPERATURE_WAIT` when the pause record holds no captured heater intent (3568), or the target has no `restore_wait_target` (`openace_heater.py:185-187`)
- today: `ValueError`, caught at 3573: RESUME refused, permanently
- message: "!! openace: TEMPERATURE_WAIT replay failed: original temperature-wait intent is unavailable; the print stays paused"
- should: re-run the wait against the heater's current target (or skip it with a message); do not strand the print over missing bookkeeping.
- risk of changing: medium, the wait may pass against a loading temperature rather than the sliced one

### klipper/extras/openace.py:3592 start macro not restartable on this printer
- class: KEEP
- trigger: a start macro was interrupted and the adapter has `START_MACRO_RESTARTABLE = False` (the U1 adapter; the ZR-Ultra is True)
- today: RESUME refused
- message: "!! openace: %s was interrupted at T%s (%s) and cannot be repeated on this printer; cancel and restart the print"
- should: harm prevented: continuing a print whose start-up (heat, home, purge) never finished. Nothing has been printed yet at that point, so a restart costs little.
- risk of changing: medium

### klipper/extras/openace.py:3578 replay failed; print stays paused
- class: KEEP
- trigger: an exception while replaying a swallowed command or re-running the start macro (3578, 3603), or refreshing resume state after it (3640)
- today: print stays paused, next RESUME tries again
- message: "!! openace: %s replay failed: %s; the print stays paused"
- should: correct shape (pause, RESUME retries)
- risk of changing: low

### klipper/extras/openace.py:4211 "the job or fault changed during recovery"
- class: SOFTEN
- trigger: after any yielding step of RESUME, the job generation, the fault counter or the pause record differs from what was captured. Sites: 3580, 3582, 3605, 3620, 3624, 3643, 4211-4214, 4249-4252, 4294, 4299, 4308, 4319 (and the same test repeated in `resume.py:600-625`)
- today: RESUME stops, print stays paused; the operator must press RESUME again
- message: "!! openace: the job or fault changed during recovery; the print stays paused" (several sites return with no message at all)
- should: the cancelled-job half is needed. The fault-counter half fires on any new latched event, including the ones in finding 4981, so recovery's own stop commands can bounce the operator. Re-run preparation once automatically, and always say what changed.
- risk of changing: medium

### klipper/extras/openace.py:3931 stop_operation refuses an id that is not the running one
- class: SOFTEN
- trigger: `openace/abort` called with an `id` when no progress operation is running (3929), or the id is empty or differs from the running one (3931)
- today: `{"accepted": False}`; nothing is stopped
- message: "no openACE operation is running" / "operation %s is not the one running"
- should: rule 7. A Stop tapped as one operation hands over to the next (runout purge then the automatic RESUME's select) is dropped. When something is running, stop it; only ignore the tap when nothing is. Note also that operations with no progress record (purge 2689, ACE retract 4484, qualify, reconnect) can never be stopped by id, only by the id-less call.
- risk of changing: low, the worst case is stopping an operation the operator can simply repeat

### klipper/extras/openace.py:3962 rollback assist could not be armed
- class: KEEP
- trigger: `OPENACE_ROLLBACK_ASSIST_ON` inside an openACE unload when `coordinator.rollback_assist_on()` returns a reason
- today: raises `FilamentActionInterrupted`; the tip-shape macro stops, the unload fails and pauses
- message: "openace: %s; stopping the tip shaping rather than pulling unassisted"
- should: harm prevented: the extruder pulling back against an idle ACE buckles the filament in the tube. The reasons themselves live in `openace/coordinator/unload.py:663` (outside this area).
- risk of changing: high

### klipper/extras/openace.py:4038 "the required tool is not established"
- class: SOFTEN
- trigger: RESUME when neither the pause record nor `_current_tool` names a tool. `_current_tool` is only ever set by a successful openACE selection (2831), so a print that issued no T command yet, or one adopted with `OPENACE_JOB_MAP` after a restart, has none; `_prepare_resume` returns True for that case (4333) and this check then refuses.
- today: RESUME refused after an ordinary PAUSE
- message: "!! openace: the required tool is not established; select the intended tool before RESUME"
- should: rule 5. With no tool there is nothing for openACE to redo: hand over to the vendor RESUME, or take the tool from the active head's loaded record.
- risk of changing: medium

### klipper/extras/openace.py:4041 required tool has no destination
- class: KEEP
- trigger: the tool to resume on resolves to nothing (or the coordinator is None, which cannot happen after ready)
- today: RESUME refused
- message: "!! openace: T%s has no usable destination; the print stays paused"
- should: nothing to feed from; same dead end as 2709 and the same remark applies
- risk of changing: low

### klipper/extras/openace.py:4044 final readiness proof before RESUME hands back
- class: SOFTEN
- trigger: `coordinator.resume_destination_problems` (`openace/coordinator/select.py:965`) returns anything, AFTER the re-selection has already succeeded. Its list: record not `verified`; "material is not set for head"; inlet sensor not True; head not mounted and active; `abs(current - target) > ready_band_c`; `verify_print_ready` fails; unresolved unit stop; slot presence; "feed assist for %s is not established". Called at 4044, 4307, 4322, 4016-4017, and again from `resume.py`.
- today: RESUME refused; operator presses RESUME again
- message: "!! openace: T%s is not ready to resume: head %s is not ready at its requested temperature (current=..., target=...)" and the others
- should: split it. Keep: sensor reads no filament (rule 4), head not mounted, unresolved stop. Change: the temperature band should WAIT for the heater (`await_requested_heat` exists and is only used for heat replays) instead of refusing (rule 3); "material is not set" and "not the verified load" are bookkeeping after a selection that just succeeded (rule 5); a missing assist should be started, not reported.
- risk of changing: medium, cold extrusion is still stopped by Klipper's own `min_extrude_temp`

### klipper/extras/openace.py:4224 original interruption / resume state unavailable
- class: SOFTEN
- trigger: the position snapshot taken before the pause raised (`_capture_pause_evidence`, 3420), or the vendor PAUSE failed, or the saved state could not be restored. Sites: 3387-3389 (the vendor park is SKIPPED when the snapshot failed), 4075-4077, 4115, 4224-4227, 4237-4239, 4246
- today: the print is paused without parking (nozzle left on the part), and every RESUME is refused; only a start-macro replay clears the error
- message: "!! openace: original interruption state is unavailable: %s; the print stays paused" / "original resume metadata is unavailable; the print stays paused"
- should: rule 1 in effect, the print cannot be continued. A failed snapshot should fall back to what stock Klipper does: let the vendor PAUSE park and save its own state, and let the vendor RESUME restore it.
- risk of changing: medium, a wrong return position can crash into the part; the vendor's own saved state is the usual protection

### klipper/extras/openace.py:4177 required unit has no driver, and which units count as required
- class: SOFTEN
- trigger: RESUME when any unit in `_resume_units()` (4131) has no driver. That set includes every unit wired to a head the job uses, even units no job tool names (4142-4143).
- today: RESUME refused
- message: "!! openace: required unit %s has no current driver; restore its connection before RESUME"
- should: a box the print does not use must not strand it (the function's own docstring says so). Require the units the job map names plus any with an outstanding stop; an unused neighbour on the same hub only matters when a swap into that head is attempted, and the swap has its own checks.
- risk of changing: medium, an unknown filament from the disconnected box could be sitting in the shared hub

### klipper/extras/openace.py:4196 unit still disconnected after reconnect attempt
- class: KEEP
- trigger: a unit the job needs did not come back within the reopen deadline (15 s, 4808-4821)
- today: RESUME refused; pressing RESUME tries again
- message: "!! openace: unit %s is still disconnected; check its USB cable and resume again"
- should: cannot feed without the unit; shape is pause-and-retry
- risk of changing: low

### klipper/extras/openace.py:4208 "recovery incomplete; the print stays paused"
- class: UNSURE
- trigger: `coordinator.recover(head)` reports unanswered questions before the re-selection is even attempted
- today: RESUME refused
- message: "!! openace: recovery incomplete; the print stays paused: %s"
- should: need to know which questions `recover` raises for a head in a paused print (coordinator area). If they are "state not proven" questions, the re-selection that follows (which measures and retries) should run anyway and only an unresolved stop should block.
- risk of changing: high

### klipper/extras/openace.py:4255 internal error gets one RESUME, then never again
- class: REMOVE
- trigger: a non-command Python exception during a swap or a routed heat in a print (2794, 2818, `openace_heater.py:331`) or a failed deferred PAUSE (3759) sets `internal_error_id`. The first RESUME must pass `preflight_destination` (4267) and sets `internal_retry_used`; if that attempt fails again, 4256 refuses every later RESUME. Nothing resets the flag.
- today: print paused permanently
- message: "!! openace: internal error %s has already used its one automatic re-attempt; the print stays paused. Repair the implementation/continuation before retrying" / "the internal-error retry is not safe yet: %s" / "the internal-error retry has no established destination"
- should: rules 1, 2, 5. Remove the one-retry budget and the extra preflight (4255-4271). Every RESUME is an operator decision and the selection it runs has its own checks; a repeating exception simply pauses again. Nothing breaks without it.
- risk of changing: low

### klipper/extras/openace.py:4341 re-selection failed during RESUME
- class: KEEP
- trigger: `_resume_select` returned False
- today: print stays paused; RESUME retries
- message: "openace: T%s could not be loaded; the print stays paused"
- should: this is rule 2 working as intended. Also 4345-4350 (any other exception during preparation: stay paused).
- risk of changing: low

### klipper/extras/openace.py:4358 input validation of typed commands
- class: KEEP
- trigger: bad arguments. Sites: 4358 (unknown head), 4401, 4412, 4436 (RECOVER mode syntax), 4452, 4457 (CONFIRM needs a known route), 4477, 4505 (unexpected parameters), 4515 (unit not connected), 4576, 4603, 4651, 4654, 4675, 4688, 4691, 4697 (qualify arguments), 4777 (unknown unit), 4949, 4955 (lane key / colour)
- today: console error
- message: e.g. "openace: unknown head %s", "openace: use one of %s at a time", "openace: no unit %r is configured"
- should: plain input validation. "FORGET requires literal FORGET=1 and HEAD only" (4412, 4436) is fussier than it needs to be.
- risk of changing: low

### klipper/extras/openace.py:4385 coordinator verdicts reported as command errors
- class: KEEP
- trigger: the coordinator returned a failure or reason for an operator command. Sites: 4385 (unload failed), 4421 (forget), 4443 (empty), 4463 (recovery incomplete), 4491 (ACE retract), 4520, 4528, 4530 (ACE feed), 4548 (assist off), 4631, 4741 (qualify stage)
- today: console error; none of these runs from a print file
- message: e.g. "openace: unloading %s failed at %s: %s. Run OPENACE_RECOVER before printing resumes."
- should: these lines only report. Whether each underlying verdict is justified is the coordinator areas' question.
- risk of changing: low

### klipper/extras/openace.py:4479 literal CONFIRM=1 tokens
- class: REMOVE
- trigger: the command was typed without `CONFIRM=1`. Sites: 4479 (ACE retract), 4507 (ACE feed), 4584, 4706, 4710, 4731 (qualify/measure stages); repeated inside `openace/coordinator/adaptive.py:371`
- today: console error
- message: "openace: CONFIRM=1 is required"
- should: rule 5. A token proves the operator can type; it checks nothing about the machine. Nothing breaks without it, provided the real limit below exists.
- risk of changing: low

### klipper/extras/openace.py:4483 OPENACE_ACE_RETRACT distance bound
- class: KEEP
- trigger: `MM` outside 1..1500
- today: console error
- message: Klipper's own range error
- should: harm prevented: an unbounded pull. But the bound is NOT sufficient for rule 6: 1500 mm is a full path length, the command deliberately ignores the head sensor ("no inlet or mounted-head prerequisite"), and the only gate is the token above, so it can draw filament out of the ACE. It needs a real stop (slot-empty flag, or a much smaller per-call step).
- risk of changing: medium, the command exists to free hub jams and must stay usable

### klipper/extras/openace.py:4589 a qualification trial holds `operation` until resolved
- class: SOFTEN
- trigger: `OPENACE_QUALIFY` trial open (`self.operation == "qualify #n"` via `_sync_qualify_operation`); then any T command (2775), any print start (`openace_lifecycle.py:431`) and most maintenance commands
- today: refused until someone runs `STAGE=resolve`/`abort`
- message: "openace: qualify #%d is in progress; wait for it to finish"
- should: rule 5. A forgotten maintenance trial should not block printing: abort an idle trial automatically when a print start or a T command arrives, with a message.
- risk of changing: low

### klipper/extras/openace.py:4662 qualify resume discarded
- class: KEEP
- trigger: `STAGE=resume` of a trial in `pair_pending` while a print is active or Klipper is shut down
- today: the trial is stopped, console error
- message: "openace: resume discarded: a print is active; reverse motion refused"
- should: harm prevented: maintenance motion during a print
- risk of changing: low

### klipper/extras/openace.py:4805 unit not reopened
- class: KEEP
- trigger: `runtime.reopen` refused or timed out (4805, 4811-4821, 4829)
- today: informational line; the caller decides (RESUME refuses at 4196, RECOVER goes on)
- message: "openace: unit %s did not answer the reopen in time (15 s); the attempt was abandoned and the unit stays disconnected. Run OPENACE_RECOVER again to try once more."
- should: a bounded wait that reports and can be repeated
- risk of changing: low

### klipper/extras/openace.py:4949 SET_COLOR / SET_MATERIAL errors
- class: SOFTEN
- trigger: lane key does not resolve, COLOR empty, or the editor refuses the change (edits are refused while a job is active)
- today: g-code error. If a slicer ever places these in the print file, that error ends the print.
- message: "openace: COLOR is required (RRGGBB without the hash: ...)"
- should: when the command came from the file (`_cmd_from_sd`), log and return; keep the error for typed commands. I could not confirm that Orca emits these inside files.
- risk of changing: low

### klipper/extras/openace_lifecycle.py:147 "print never started within 180s"
- class: SOFTEN
- trigger: a job was activated, `print_stats` has stayed `standby` since, and `START_GRACE_S` (180 s) passed
- today: the job map is cleared; when the print does start it is seen as unannounced and the first T command pauses it with "job mapping not established"
- message: (log only) "job context reset (print never started within 180s)"
- should: rule 3, a wall-clock band. Clear only on evidence the start was abandoned (no file selected, virtual_sdcard idle), not on elapsed time.
- risk of changing: low

### klipper/extras/openace_lifecycle.py:160 established job demoted when the file name differs
- class: SOFTEN
- trigger: the job is established and `print_stats.filename` no longer equals the job's file after normalisation (a job whose `file` is None always differs)
- today: `_mark_unestablished`: the map is dropped mid-print and the next routed command pauses
- message: "openace: a print is printing but no openACE start established a job map; ... (job was established for %r; printer is now printing %r)"
- should: freeze the current default map for the new file and say so, as an ordinary start does; do not pause a running print over a string comparison.
- risk of changing: medium

### klipper/extras/openace_lifecycle.py:221 job mapping not established (`_require_established`)
- class: SOFTEN
- trigger: a print is printing/paused that no wrapped start announced (167-172: power-loss resume, a start path not in `VENDOR_START_COMMANDS`, the two cases above, or a filament fault seen first at `openace.py:3697`). Checked at `openace.py:2704` (every T), `openace_heater.py:268` (routed heat), `openace.py:4579`, `4679`.
- today: from the file: pause; RESUME is refused until the operator types `OPENACE_JOB_MAP`
- message: "job mapping not established after restart/resume, so this tool cannot be routed. Run OPENACE_JOB_MAP MAP=... or OPENACE_JOB_MAP DEFAULT=1, then RESUME"
- should: rule 5. An ordinary wrapped start with no `OPENACE_MAP` already freezes the default map without asking; do the same here automatically and announce it. Keep the pause only if a job with an explicit override map is known to have been lost.
- risk of changing: medium, a print started with an override and resumed after a restart would get default routing (wrong colours, not damage)

### klipper/extras/openace_lifecycle.py:310 OPENACE_MAP rejected
- class: KEEP
- trigger: the map text does not parse or resolve. Sites: 310, 329, 717, 861; and 816-822 (a map staged by M23 no longer resolves at M24)
- today: the start command errors before the print starts
- message: "openace: OPENACE_MAP rejected: %s"
- should: input validation; starting with a silently different map is the alternative
- risk of changing: low

### klipper/extras/openace_lifecycle.py:454 start preflight refuses the print
- class: SOFTEN
- trigger: before a start is forwarded: an operation is in progress (431), a tool used by the file is unassigned (436), its unit is blocked (439), `coordinator.preflight_destination` lists anything (449), or that call raised (452)
- today: the start command errors; no print begins
- message: "the print cannot start: ..." (summarised list)
- should: the owner asked for a pre-check (2026-09-23), and refusing a start loses nothing. But the list mixes real blockers with proof-of-state: for hand-fed heads "no verified load this session; run OPENACE_RECOVER HEAD=%s CONFIRM=1" and "material is not set"/"no load temperature" (`select.py:1030-1069`), and an exception inside the check itself. Keep unassigned tools and absent units as refusals; turn the rest into warnings, since each already pauses and resumes at the tool change that needs it.
- risk of changing: medium

### klipper/extras/openace_lifecycle.py:482 a job is already active
- class: KEEP
- trigger: a start command or M23 while a job is active and the printer reports printing/paused
- today: error
- message: "openace: a job is already active (printer reports %s); openACE will not replace the active job map..."
- should: harm prevented: replacing a running print's map
- risk of changing: low

### klipper/extras/openace_lifecycle.py:501 previous job still shutting down feed assist
- class: SOFTEN
- trigger: a start (or `OPENACE_JOB_MAP`) arrives while the previous job's teardown is waiting for assist-off to confirm
- today: `gcode.error`: the start fails (a queued next job would fail this way)
- message: "openace: the previous job is still shutting down feed assist; retry in a moment"
- should: wait for the teardown (a bounded `bridge.pump()` loop) and then start.
- risk of changing: low

### klipper/extras/openace_lifecycle.py:679 start parameters cannot be forwarded
- class: UNSURE
- trigger: a start-command value contains `#`, `*`, `;` or a newline, or a parameter name is not a valid extended name (`openace/binding/gcode_params.py:17-47`)
- today: the start errors
- message: "openace: cannot forward %s: value %r contains %r, which Klipper's extended-command parser treats as a comment ..."
- should: need to know whether stock Klipper starts a file named e.g. `part #2.gcode`. If it does, openACE is refusing a print the printer would have run.
- risk of changing: low

### klipper/extras/openace_lifecycle.py:740 M24 / native resume alias refused during an active job
- class: SOFTEN
- trigger: `M24`, or the renamed native RESUME, issued while a job is active and not from inside the verified RESUME transaction (609-618, 732-743; decision in `resume.py:259`)
- today: swallowed with a message; inside a macro it becomes an error
- message: "!! openace: M24 cannot bypass recovery and replay; use RESUME"
- should: the bypass must not happen (it would skip the re-selection), but the command's intent is clear: run the same RESUME transaction instead of refusing.
- risk of changing: medium

### klipper/extras/openace_lifecycle.py:847 job map frozen for the print
- class: SOFTEN
- trigger: `OPENACE_JOB_MAP` on a job that is already established; also 838, 841, 844 (argument checks and "no active print", which are plain validation)
- today: console error
- message: "openace: this job's map is already established and is frozen for the print's duration; use OPENACE_JOB_CLEAR after the print if you need to change it"
- should: while the print is PAUSED, let the operator point a tool at another slot and RESUME; that is the recovery for a tangled spool or an unassigned tool (2709). Refuse only while printing. This overlaps the owner's 2026-11-27 "same-family substitution" decision and needs their call.
- risk of changing: medium

### klipper/extras/openace_lifecycle.py:880 OPENACE_JOB_CLEAR while printing
- class: KEEP
- trigger: a job is active and (no `FORCE=1`, or the printer is printing/paused)
- today: console error
- message: "openace: a job map is active...; finish or cancel the print, or repeat with FORCE=1 once the printer reports it is not printing"
- should: harm prevented: dropping the map under a running print
- risk of changing: low

### klipper/extras/openace_runtime.py:238 two units resolve to one port
- class: KEEP
- trigger: a unit's binding resolves to an endpoint another unit already claimed
- today: both units are left unbound
- message: "unit %s and unit %s both resolve to %s; openACE refuses both rather than choosing one"
- should: harm prevented: commands for one box driving the other's slots (wrong filament into a hub)
- risk of changing: medium

### klipper/extras/openace_runtime.py:246 unit identity changed ("replaced")
- class: SOFTEN
- trigger: on open or reopen, the firmware UID or USB adapter serial differs from the saved record (246-255, acted on at 316-322; also blocks reopen at 376)
- today: unit closed, status `replaced`; selections refuse until `OPENACE_UNIT_ACCEPT`, which also clears loaded state
- message: "unit %s: firmware UID changed from %s to %s. openACE will not adopt a unit it did not bind... Confirm with OPENACE_UNIT_ACCEPT UNIT=%s"
- should: at idle this is fair (the slot records describe another box). During an active job on the same port it should warn and continue: a reconnect mid-print (the hub is known to reset) that trips this strands the print, and the file's own docstring says UID stability is unproven.
- risk of changing: medium

### klipper/extras/openace_runtime.py:346 renewal refused with motion in flight
- class: KEEP
- trigger: `may_renew`: unit not connected, has an active operation, or has an unresolved stop
- today: renewal refused
- message: "unit %s has motion in flight; renewing would close the only link that could stop it"
- should: harm prevented: losing the only channel that can stop a running feed (rule 7)
- risk of changing: high

### klipper/extras/openace_runtime.py:378 reopen of a connected unit
- class: KEEP
- trigger: `may_reopen` when the unit is already connected
- today: reopen skipped with an info line
- message: "unit %s is already connected"
- should: nothing to do; not an operation failure
- risk of changing: low

### klipper/extras/openace_runtime.py:404 previous session threads still alive
- class: SOFTEN
- trigger: after the join deadline the old session's reader/writer thread has not exited
- today: reopen refused; unit status `failed`
- message: "%s; openACE will not open a second connection over it. Wait for it to finish and rerun OPENACE_RECOVER, or restart Klipper."
- should: the check is right (two writers on one port). The message must not suggest restarting Klipper, which kills a paused print; say "press RESUME again".
- risk of changing: low

### klipper/extras/openace_runtime.py:549 learned path not saved when persistence is not ok
- class: KEEP
- trigger: `save_path` called while `host.persistence != "ok"`
- today: raises `RuntimeError`, caught at `openace/coordinator/adaptive_flow.py:503` and turned into a note; the load still succeeds
- message: "; load succeeded but learned clearance could not be saved: persistence is %s"
- should: already log-and-carry-on
- risk of changing: low

### klipper/extras/openace_heater.py:79 await_requested_heat returns False silently
- class: SOFTEN
- trigger: no `wait_for_physical_heater` on the target, or the head's current/target temperature is unreadable or the target is 0
- today: RESUME stops at `openace.py:4317` with no message at all
- message: none
- should: say why, and for a zero target fall through to the readiness check rather than ending RESUME.
- risk of changing: low

### klipper/extras/openace_heater.py:126 standby failure reported as a failed selection
- class: SOFTEN
- trigger: outside a print, the selection succeeded but setting the standby temperature raised
- today: g-code error from T<n>/OPENACE_SELECT; the progress record shows the load as failed (`openace.py:2742`)
- message: "openace: selection succeeded, but standby for %s failed: %s"
- should: `respond_info` and return, exactly as `failed_standby` (150) already does.
- risk of changing: low

### klipper/extras/openace_heater.py:266 M104/M109 numeric arguments
- class: KEEP
- trigger: non-numeric `T` or `S`
- today: g-code error
- message: "openace: %s takes numeric T and S values; got T=%r S=%r"
- should: input validation
- risk of changing: low

### klipper/extras/openace_heater.py:321 routed heat failed internally
- class: KEEP
- trigger: an exception inside openACE's physical heater routing
- today: typed command: raised. From the file in a job: pause through `_refuse`. Klipper command errors and shutdowns always propagate.
- message: "%s for T%d failed internally (%s: %s)"
- should: pause-and-resume is right; thermal and MCU errors must not be wrapped. It feeds the one-retry budget at `openace.py:4255`, which is the part to remove.
- risk of changing: medium
