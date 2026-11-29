# target-and-config

Files audited (worktree `/home/anselor/source/openACE/.worktrees/rebuild`):
`config/openace-zr_ultra.cfg` (cfg), `klipper/extras/openace_printer_base.py` (base),
`klipper/extras/openace_printer_zr_ultra.py` (zr), `klipper/extras/openace_adapter_zr_ultra.py` (adapter),
`openace/drivers/runtime.py` (runtime), `openace/drivers/telemetry.py` (telemetry),
`openace/drivers/stop_engine.py` (stop_engine), `openace/transport/session.py` (session).

Scope limit: I followed each refusal to the first caller outside these files, not to the final
pause/console outcome. Where the outcome depends on the coordinator or binding, the finding says so.

## Summary

Counts (59 findings; near-identical sites grouped):

| class | count |
|---|---|
| KEEP | 29 |
| SOFTEN | 21 |
| REMOVE | 4 |
| UNSURE | 5 |

The five that matter most:

1. `base:1153` **at_park 0.5 mm band** (SOFTEN) - the source of "head not verified at purge position" and "unload head is no longer parked"; three of its four callers have no exemption for an alternate feed position. It should re-park, never refuse.
2. `runtime:762` **one lost feed/retract acknowledgement becomes a fault plus a unit-wide lock** (SOFTEN) - the ACE is documented in this same code as dropping replies routinely; stop acks were given a tolerant policy, move acks were not.
3. `telemetry:171` and `telemetry:266` **two travel envelopes reject a measurement outright** (REMOVE / SOFTEN) - the 1.25x "diagnostic" band silently makes the reading invalid, and the "plausible" band is the "re-push was skipped" message. Add `telemetry:269`: a 1 mm spring-back on a stalled feed is rejected as "wrong direction" instead of reported as no progress.
4. `base:716`/`base:752` **every macro refusal is classified as a native safety error and re-raised** (UNSURE) - any `action_raise_error` in the cfg leaves `park()`/`finish_load()` as an exception. Whether that pauses or ends the print is decided outside my files and must be confirmed.
5. `cfg:242` / `zr:245` **load refused when load_mm + capture_mm + purge exceeds max_extrude_only_distance** (SOFTEN) - Klipper applies that limit per move; openACE applies it to the sum, so a large slicer purge volume refuses the whole load at preflight, and RESUME hits the same refusal again.

Also worth a look: `runtime:716` (any unresolved stop obligation locks the whole unit and tells the operator to run OPENACE_RECOVER), `runtime:935` (one unreadable status sample faults a printing head's assist), `stop_engine:79` (a missing timestamp makes a stop hang 120 s then fault), `zr:552` (a missing fan or `box_modify_t3` reading makes every staged RESUME refuse), `base:1246` (failing to quiet a runout sensor fails the filament change in order to avoid a pause).

## Findings

### config/openace-zr_ultra.cfg:94 park refused: not homed during a print
- class: KEEP
- trigger: `_OPENACE_ZRU_PARK` runs with X or Y unhomed while `print_stats` is printing/paused.
- today: `action_raise_error` -> park ACTION_FAILED -> coordinator fails the "park" stage (see base:716 for how the raised error travels).
- message: "openACE: _OPENACE_ZRU_PARK refused: x and y are not homed during a print; openACE will not home mid-print"
- should: prevents homing inside a print (moves the print's reference; WM+ bottom-Z shuts down). Real harm.
- risk of changing: high, homing mid-print ruins the print.

### config/openace-zr_ultra.cfg:97 park refused: not homed and no Wondermaker+
- class: KEEP
- trigger: unhomed, idle, `wmp_recovery` object absent.
- today: macro error -> park fails; outside a print this is a console error.
- message: "openACE: _OPENACE_ZRU_PARK refused: x and y are not homed, and without Wondermaker+ openACE will not home (G28 would swap to the probe tool)"
- should: prevents a plain G28 that swaps heads with filament mid-path. The message could say "home the printer, then repeat".
- risk of changing: medium, G28 on this machine changes tools.

### config/openace-zr_ultra.cfg:145 feed-position macro: POS and homing checks
- class: KEEP
- trigger: `POS` not 0/1/2 (line 145); X or Y unhomed (line 148).
- today: macro error -> `feed_position` ACTION_FAILED (base:970).
- message: "openACE: _OPENACE_ZRU_FEED_POSITION needs POS=0, 1 or 2" / "... refused: x and y are not homed"
- should: input validation, and a G0 while unhomed would raise inside Klipper anyway. Note the coordinator should treat a failed alternate position as "skip this position, keep retrying at the current one", not as a failed load.
- risk of changing: low.

### config/openace-zr_ultra.cfg:181 macro argument validation (MM, PURGE, CLASS, REMAINDER)
- class: KEEP
- trigger: non-finite or out-of-range parameter. Sites: cfg:181 (EXTRUDE MM 1..10), cfg:206 (RETRACT MM 1..40), cfg:238 (PURGE >= 0), cfg:296 (CLASS), cfg:299 (REMAINDER 0..max_extrude_only_distance, a single move so the limit is Klipper's own), cfg:323 and cfg:327 (ASSIST_PULL MM 1..100 and <= max_extrude_only_distance). Python duplicates: base:1042, base:1060-1063, base:1079, base:986.
- today: macro error or `OpResult(False)` before anything moves.
- message: e.g. "openACE: _OPENACE_ZRU_EXTRUDE refused: MM=%s is not a finite number in 1..10"
- should: plain validation of values openACE itself computes; they fire only on a programming error.
- risk of changing: low.

### config/openace-zr_ultra.cfg:184 cold-extrusion guards in every extruder macro
- class: KEEP
- trigger: current nozzle temperature below `min_extrude_temp` when the macro renders. Sites: cfg:184, cfg:209, cfg:245, cfg:274, cfg:302, cfg:330; Python equivalents zr:760 and zr:775.
- today: macro error -> ACTION_FAILED for that step.
- message: "openACE: _OPENACE_ZRU_PURGE refused: %s is at %.0f C, below min_extrude_temp %.0f C"
- should: prevents cold extrusion / grinding a jam into the head. The response upstream should be "reheat and retry the step", since a head that cooled during a long pause is the ordinary cause.
- risk of changing: high, cold extrusion jams the head.

### config/openace-zr_ultra.cfg:242 load refused: load_mm + purge exceeds max_extrude_only_distance
- class: SOFTEN
- trigger: `load_mm + purge_mm3/2.405 > max_extrude_only_distance` (cfg:242). The preflight twin zr:245 also adds `capture_mm`, which is never extruded in the same move; base:1361 additionally requires `load_mm <= max_extrude_only_distance`.
- today: preflight problem (`preflight_load`, called from select.py:1150) refuses the load before anything moves; inside the macro it is an `action_raise_error`. The same numbers recur on RESUME, so the refusal repeats.
- message: "a load on head %s needs %.1f mm of extrude-only motion (load_mm %g + capture_mm %g + %.1f mm^3 / %.3f) but [%s] max_extrude_only_distance is %g"
- should: Klipper enforces `max_extrude_only_distance` per G1 move, not on a running total. The macro already issues the load and the purge as two moves. Check each move separately and split a long purge into chunks no longer than the limit; never refuse a load because the slicer asked for a large flush volume.
- risk of changing: low, Klipper itself still rejects any single over-long move.

### config/openace-zr_ultra.cfg:269 unload material cannot be quoted
- class: KEEP
- trigger: MATERIAL contains a quote, `#`, `*`, `;`, backslash (cfg:269; Python twin zr:716).
- today: unload_prep refused.
- message: "openACE: unload MATERIAL is missing or cannot be quoted safely"
- should: prevents a malformed G-code line reaching the vendor tip-shaping macro. The "missing" half is a separate finding (zr:714).
- risk of changing: low.

### klipper/extras/openace_printer_zr_ultra.py:714 unload refused: no filament identity set
- class: SOFTEN
- trigger: the head's recorded material is empty when an unload (including the unload half of a swap) starts.
- today: `auto_unload_recipe` returns the problem; `unload_prep` returns `OpResult(False)` (zr:755); unload.py:63 also reads it as a preflight refusal.
- message: "set the filament identity (OPENACE_SET_FILAMENT) before unloading"
- should: fall back to `Unknown`. The code already supports it: `_tip_classes("Unknown")` (zr:698) accepts every class and the vendor macro then picks by temperature. An unlabelled spool must not block a swap.
- risk of changing: low, the vendor fallback path already exists and the class is read back from the macro.

### klipper/extras/openace_printer_zr_ultra.py:733 unload refused: capture_mm not set in config
- class: SOFTEN
- trigger: `[openace_head] capture_mm` is 0 (its default, cfg:40).
- today: `auto_unload_recipe` returns no recipe -> unload refused. The matching load gate is select.py:1133 (outside this area).
- message: "set capture_mm for head %s in [openace_head %s] before unloading"
- should: the value only feeds the retract remainder (`load_mm + capture_mm + 10`). Ship a target default for the ZR-Ultra head and let an operator override it; a config edit must not be a precondition (the owner's zero-config rule). If the remainder is short, the head sensor still reading present is the evidence to retract a little more.
- risk of changing: medium, a wrong default leaves the tip short of clearing the gears, which the head sensor shows.

### config/openace-zr_ultra.cfg:345 stale gate text in the shipped config
- class: REMOVE
- trigger: none at runtime; comments at cfg:38 ("a load on this head is refused until it is set"), cfg:56-58 ("refuses routed operations until you run OPENACE_JOB_MAP"), cfg:341-349 ("needs observed tip_shape:h0:pla, unload_reverse:h0:5, and path_clear:ace0:0 tokens", "[openace_path] path_clear_mm: <operator-measured and qualified ...>").
- today: documents gates the owner removed (tokens) or objects to (path_clear_mm must be measured). cfg:314 says "There are no qualification tokens" and cfg:345 says the opposite.
- message: n/a
- should: delete the token paragraph; if the code behind cfg:38 and cfg:56 is softened, update those lines too. Nothing reads these comments.
- risk of changing: low, comments only.

### klipper/extras/openace_printer_base.py:1153 at_park: toolhead must be within 0.5 mm of the park target
- class: SOFTEN
- trigger: `gcode_position` X/Y more than `PARK_TOLERANCE_MM` (0.5, base:56) from the park macro's `park_x`/`park_y`; or any of the read failures at base:1134, 1137, 1141, 1144, 1148, 1150. Callers: unload.py:148, adaptive.py:86, measure.py:702, qualify.py:1212.
- today: the caller refuses its step. adaptive.py:84 exempts a head openACE itself moved to an alternate feed position; unload.py:148, measure.py:702 and qualify.py:1212 do not, so they still refuse there.
- message: "unload head is no longer parked: gcode position X.. Y.. is N mm from the park target X-13 Y80 (tolerance 0.5)" / "head not verified at purge position"
- should: a pull-back does not care where the head is, and a feed only needs the head mounted. Where position does matter (purge), the purge path already re-parks through the macro. Replace the refusal with action: if not at park and the step needs park, run the park macro again; for pull-backs drop the check. Keep `at_park` as a reporting helper only.
- risk of changing: low, the only position-sensitive step (purge) parks itself.

### klipper/extras/openace_printer_base.py:1120 park macro must declare park_x / park_y
- class: REMOVE
- trigger: the configured park macro has no `park_x`/`park_y` variable, or a non-finite one (base:1102, 1105, 1120, 1124). Used by `at_park` and by `preflight_qualify` (base:1187).
- today: `at_park` returns False (so every caller above refuses); qualification preflight refuses.
- message: "park macro %s declares no park_x variable; openACE needs the target it parks at to revalidate the toolhead position"
- should: exists only to feed the 0.5 mm revalidation. With that check softened, an operator's own park macro needs no contract variables. Nothing else reads them except `_OPENACE_ZRU_FEED_POSITION` (cfg:150), which reads its own target's macro directly.
- risk of changing: low.

### klipper/extras/openace_printer_base.py:598 macro not configured or not registered
- class: KEEP
- trigger: an action's macro name is empty or not a registered command. Sites: base:598-601 via `_qualified` (called at base:678, 940, 983, zr:711), base:1219-1225 and zr:230-236 in `preflight_load`, base:968, base:1045-1048, 1064-1067, 1082-1086, zr:722, zr:725.
- today: `OpResult(False)` or a preflight problem before anything moves.
- message: "%s is configured to call %r, which is not registered on this printer; set %s_macro in [openace] ..."
- should: prevents discovering a missing purge/wipe macro with filament half-loaded in a hot nozzle. This is an install fact, constant for a session, not a runtime proof.
- risk of changing: low.

### klipper/extras/openace_printer_base.py:686 selection did not make the head active / mounted
- class: KEEP
- trigger: after `_CHANGE_TOOL`, the active extruder is not the requested head (base:686) or `_mount_check` fails (base:694).
- today: ACTION_FAILED for `select_head`.
- message: "after _CHANGE_TOOL T=1 the printer reports h0 active" / "the active extruder is h1 but it is not mounted: <evidence>"
- should: prevents feeding filament into a head that is still in its dock and purging in mid-air. See zr:629 for the one part of the evidence I could not judge.
- risk of changing: high.

### klipper/extras/openace_printer_base.py:948 mount re-check after park and after a feed-position move
- class: SOFTEN
- trigger: after the park macro (base:946-948) or the feed-position macro (base:972-975) returns, `_mount_check` reads not-mounted.
- today: ACTION_FAILED; select.py:1343 turns a failed park into a failed change.
- message: "head %s is no longer mounted after park: %s"
- should: the shipped macros only move X/Y; they cannot unmount a tool. The check was added against a mis-configured park macro (`PARK_CURRENT_TOOL`). Keep failing when the dock switch reads True (the tool really is in its dock). For a hall reading alone out of band, re-read once after a short settle before failing.
- risk of changing: medium, depends on how noisy the hall value is right after a move.

### klipper/extras/openace_printer_zr_ultra.py:629 mount evidence: hall Raw must be inside 3450..6000
- class: UNSURE
- trigger: `custom_hall` Raw outside the band (zr:629), or any piece missing/unreadable: zr:603, 607, 610, 613, 615, 617, 620, 624, 626, 628. `mounted()` feeds `snapshot().mounted`, which adaptive.py:78, unload.py:143, measure.py:699 and qualify.py:1208 re-check before nearly every step.
- today: "not mounted" -> the step is refused ("unload head is no longer mounted", "head session or mounted state changed").
- message: "hall Raw %s outside 3450..6000"
- should: unknown. The dock switch and active extruder are solid evidence. The band is the vendor's own number for accepting a tool change, not a measured property of a tool sitting still. I would need the spread of Raw across the four heads at rest and during X/Y travel. If it sits near an edge on any head, the mid-operation re-checks should use the dock switch only.
- risk of changing: medium, a head that really fell off must still stop the feed.

### klipper/extras/openace_printer_base.py:766 abort checks before, during and after every script
- class: KEEP
- trigger: `abort_check()` returns a reason (operator stop or coordinator abort). Sites: base:764-767, 796-800, 811, 847-854; zr:548-549; zr:668-676 (inside the scoped M104/M109 handler).
- today: the action fails with "aborted ..."; the motion barrier still runs first so the machine is known to be still.
- message: "aborted before purge was issued: <reason>"
- should: this is the owner's rule 7 (obey a stop immediately) at the printer layer.
- risk of changing: high.

### klipper/extras/openace_printer_base.py:716 every macro error is classified "critical" and re-raised
- class: UNSURE
- trigger: a script raises `printer.command_error` that is not one of openACE's own interruption types. That includes every `action_raise_error` in the cfg (not homed, below min temp, bad argument) and ordinary Klipper errors such as "Move out of range" or "Extrude only move too long".
- today: `_critical_exception` (base:716-717) is true, so `_report_script_failure` emits ACTION_FAILED and then re-raises the original at base:752. The same rule applies in `set_temp` (base:924), `quiet_sensor` (zr:272), `verify_motion_stopped` (base:892) and `run_resume_stage` (zr:586-588). The exception leaves `park()`, `finish_load()`, `extrude()` and so on instead of returning a failed result.
- message: the macro's own text, as a raw G-code error.
- should: I could not establish from these files whether the binding turns that exception into a pause or lets it reach the print's G-code stream, which ends the print. `is_safety_exception` (base:719) is consulted at about a dozen sites in `klipper/extras/openace.py` and each one re-raises. If it reaches the stream, only a shutdown should count as critical; a macro's ordinary refusal should be a failed action that pauses. This needs a trace through `openace.py` and a live test with a deliberately failing park.
- risk of changing: high, this is the boundary between "pause" and "print ended".

### klipper/extras/openace_printer_base.py:840 motion state unknown after a barrier failure or shutdown
- class: KEEP
- trigger: `toolhead.wait_moves()` raised, or the printer shut down while a script's moves were queued (base:825-846); also `verify_motion_stopped` at base:894 and base:896, and a failed outer `SAVE_GCODE_STATE` at base:770-774.
- today: ACTION_FAILED with `motion: unknown`; the coordinator keeps the printer reserved.
- message: "...so whether the queued moves finished is UNKNOWN -- treat this head as uncertain and run OPENACE_RECOVER"
- should: prevents starting ACE motion while the toolhead may still be travelling. Fires only on a Klipper shutdown or an internal error, where nothing can continue anyway.
- risk of changing: low to leave, high to remove.

### klipper/extras/openace_adapter_zr_ultra.py:148 no verified physical heater command
- class: KEEP
- trigger: `[gcode_macro M104]`/`M109` missing, without `rename_existing`, target not registered, or the rename target is not upstream's bound `extruder.cmd_M104/M109` (adapter:148, 154, 158, 161, 164). Consumed at base:915 and zr:719.
- today: `set_temp` returns `OpResult(False)`; unload preflight refuses. Decided once at start-up.
- message: "no verified physical heater primitive: rename target %s is not the upstream extruder handler ..."
- should: prevents heating through the vendor's mapped M104, which would heat a different head than the one being loaded (then cold extrusion on the real one). One caution: another add-on wrapping M104 disables all openACE heating; status should say so prominently at start-up.
- risk of changing: high, wrong head heated.

### klipper/extras/openace_printer_base.py:1050 extruder helper refused: head is not the active extruder
- class: KEEP
- trigger: `extrude`/`retract`/`assist_pull`/`unload_prep` called for a head that is not the active extruder (base:1050, 1066, 1087; zr:756).
- today: `OpResult(False)`, nothing moves.
- message: "head %s is not the active extruder, so an extrude would drive another head"
- should: prevents turning another head's extruder against its loaded filament.
- risk of changing: high.

### klipper/extras/openace_printer_base.py:1212 preflight: load temperature and purge volume
- class: KEEP
- trigger: load target not finite or below `min_extrude_temp` (base:1209-1213, 1175-1179); purge volume not finite or negative (base:1214, base:986).
- today: preflight problem; the load is refused before anything moves.
- message: "load target %g C for head %s is below [%s] min_extrude_temp %g C"
- should: prevents a load that would stall cold at the nozzle.
- risk of changing: low.

### klipper/extras/openace_printer_base.py:1246 quiet_sensor failure fails the filament change
- class: SOFTEN
- trigger: the head has no `toolhead_sensor` (base:1246), the sensor object is missing (base:1251), it does not report `enabled` (base:1256), `SET_FILAMENT_SENSOR` raised (base:1266), or the vendor's delayed pause could not be cancelled (base:1270, zr:315). Shutdown case at base:1248.
- today: `(False, reason)` -> operations.py:528 -> select.py:1348 fails the change at stage "quiet"; qualify.py and measure.py refuse likewise.
- message: "could not quiet the runout sensor of head h1: toolhead sensor %r does not report whether it is enabled, so openACE could not restore it afterwards"
- should: the only consequence of not quieting is that the vendor's runout handler may pause during the swap, which is recoverable. Failing the swap to avoid a possible pause is backwards. A head with no sensor has nothing to quiet: return ok. In the other cases log a warning and continue. The path-sensor half (zr:265-274) already behaves this way.
- risk of changing: low, worst case is a vendor pause mid-swap.

### klipper/extras/openace_printer_base.py:366 resume refused: can_extrude is not true
- class: KEEP
- trigger: the head's extruder reports `can_extrude` false when the print is about to continue (base:363, 366; used at select.py:1007 and zr:534).
- today: a readiness problem; the print stays paused.
- message: "head %s reports can_extrude=False; check its heater readings before continuing"
- should: prevents resuming a print cold. The message should tell the operator that RESUME will reheat, if it does.
- risk of changing: high.

### klipper/extras/openace_printer_base.py:128 pause/resume coordinate and heater-intent capture errors
- class: KEEP
- trigger: native G-code state unavailable or non-finite (base:118, 128), return state missing (base:141, 179), wrong head selected for the frame rebase (base:167), unreadable offsets (base:173, 184), heater target unreadable (base:207), saved target missing/invalid (base:251, 255, 258), unowned state name (base:353, 356); ZR: axes unhomed or unreadable before RESUME (zr:338, 342), original print temperature not established (zr:418).
- today: RuntimeError/ValueError; openace.py:4070-4077 reports "the print stays paused" for the return-state case.
- message: "ZR return axes %s are not homed ...; restore the target's axis reference before RESUME; no automatic homing"
- should: prevents returning to a wrong coordinate (a crash into the part or a layer shift) and resuming at recovery temperature instead of print temperature. These leave the print paused, which satisfies rule 1. One caution: base:207 is also called at pause time (openace.py:3424, 3630); a heater whose target is momentarily unreadable must not stop the pause itself. I did not trace that.
- risk of changing: high.

### klipper/extras/openace_printer_zr_ultra.py:509 staged RESUME refused: head is below the raised park plane
- class: SOFTEN
- trigger: current Z is more than 0.01 mm below the Z the vendor PAUSE parked at (zr:507-509). Related entry checks: not mounted (zr:490-492), XYZ not homed (zr:495), frame data missing (zr:506, 514, 517), wipe/return path outside axis limits (zr:524).
- today: `StageResult(False, ...)` for every physical stage; the print stays paused and RESUME repeats the refusal until the operator moves Z by hand.
- message: "head is at Z%.2f; restore the raised park plane Z%.2f before RESUME"
- should: the harm (dragging the nozzle through the part on the way to the wiper) is real, so the condition stays. The response should be to raise Z to the plane, which is always the safe direction, and continue. Keep zr:495 and zr:524 as refusals: a move unhomed or out of range would raise mid-travel.
- risk of changing: medium, an automatic Z move during resume needs a hardware check.

### klipper/extras/openace_printer_zr_ultra.py:552 staged RESUME refused: a fan or mapping reading was missing at pause
- class: SOFTEN
- trigger: at pause time any of `fan`, `fan_generic auxiliary_fan` was unreadable, or any of `box_modify_t0..t3` was not an int 0..3 (zr:361-366, 373-380; the range is hard-coded to 4). The list is stored as `unavailable`.
- today: every stage of the staged RESUME returns `StageResult(False)` (zr:551-552). The capture is frozen, so repeating RESUME cannot change it.
- message: "original WM fan/mapping settings are unavailable; no motion was issued"
- should: a missing fan speed should default to leaving the fan as it is, and a missing mapping variable should be skipped in the metadata stage (zr:564-565). Neither justifies a print that cannot be resumed. What happens after this refusal (whether the binding falls back to the vendor's own RESUME) is outside my files.
- risk of changing: medium, wrong part-cooling on resume affects quality, not safety.

### klipper/extras/openace_printer_zr_ultra.py:449 staged RESUME disabled unless six vendor macros match stored SHA-256 hashes
- class: UNSURE
- trigger: the source of `RESUME`, `E_axis_move`, `WIPE_NOZZLE`, `M106`, `M24` or `M190` differs from the hashes at zr:144-151 (any vendor firmware update or operator edit), or the other shape checks at zr:456-468 fail.
- today: `resume_continuation_plan` returns None; `run_resume_stage` answers "this target does not recognize the RESUME stage" (zr:546). resume.py:586 then treats the continuation as not matching.
- message: "this target does not recognize the RESUME stage"
- should: this is a fingerprint of a development-time configuration. I need to know what resume.py does when the plan is None: if it falls back to the vendor RESUME untouched, the gate is harmless; if a pending continuation then cannot complete, a firmware update silently breaks resume after a filament fault.
- risk of changing: medium.

### klipper/extras/openace_printer_zr_ultra.py:771 unload_prep failed: vendor macro reported no class / no target
- class: SOFTEN
- trigger: after tip shaping, `_TIP_SHAPE_RETRACT.result` is not one of the classes expected for the material (zr:770-772), or the heater target is unreadable or below `min_extrude_temp` (zr:774-776). Preflight twin: custom unload macro not the verified one (zr:717-718).
- today: ACTION_FAILED after the tip-shaping moves have already run; the unload stops with the tip shaped and partly retracted.
- message: "_TIP_SHAPE_RETRACT returned no supported fresh class: 'petg'"
- should: the class only selects how much further to retract (57 vs 27 mm net, zr:139). If the class is unexpected or missing, assume the smaller net retraction (27), which gives the longer clearing remainder, and continue; the head sensor going clear is the real evidence. Stopping here leaves hot filament sitting in the heat break.
- risk of changing: medium, the longer remainder must still respect max_extrude_only_distance.

### openace/drivers/runtime.py:664 feed/retract refused: slot reports no filament
- class: KEEP
- trigger: the last status sample says the slot is empty, or no sample has ever described the slot (`_present[slot]` is False or None).
- today: `OpResult(False)`, nothing sent.
- message: "slot %d reports no filament"
- should: this is the owner's rule that the ACE slot-empty flag is a stop condition; a retract on an empty slot is the "pulled out of the ACE" case. One fix inside it: `None` (never observed, just after connect) should say "slot state not read yet" and be retried after the next status sample, not reported as empty.
- risk of changing: high for the False case, low for the None wording.

### openace/drivers/runtime.py:656 unit not connected / slot does not exist
- class: KEEP
- trigger: transport not connected or slot index out of range. Sites: runtime:428, 499, 656, 868; stop_engine:198.
- today: `OpResult(False)` with the unit's fault text.
- message: "unit ace0 is not connected: <fault>"
- should: nothing can be sent. The retry/reconnect policy belongs above the driver.
- risk of changing: low.

### openace/drivers/runtime.py:694 move length, timeout and speed validation
- class: KEEP
- trigger: non-finite or non-positive length/timeout/speed; speed outside 1..100 mm/s (runtime:686-688); length above `max_feed_mm` 1500 (runtime:693).
- today: `OpResult(False)`.
- message: "length 1519 mm is outside 1..1500 for ace0"
- should: validation, plus a hard cap on one command's travel, which is a real guard against over-retracting. Callers must chunk a longer route (a 1519 mm path exceeds 1500) rather than treat this refusal as a failure.
- risk of changing: medium, raising the cap lengthens the worst-case uncommanded travel.

### openace/drivers/runtime.py:716 any unresolved stop obligation locks the whole unit until OPENACE_RECOVER
- class: SOFTEN
- trigger: any slot on the unit has an entry in `_stop_obligations`. Obligations are created by a move whose ack timed out (runtime:762), a move that outran its deadline (runtime:960), a connection loss (runtime:647), and every stop until confirmed (stop_engine:205).
- today: `_busy_reason` refuses every feed, retract and assist-on anywhere on the unit.
- message: "unit ace0 has unresolved stop obligations on slots [1]; run OPENACE_RECOVER"
- should: the condition is real (a motor may be running), but the remedy is mechanical: send a stop and wait for it to confirm. The driver or the retry loop should do that itself, then proceed. The operator should hear about it only if the stop cannot be confirmed.
- risk of changing: medium, the automatic stop must be confirmed before the next move starts.

### openace/drivers/runtime.py:719 unit serialises motion; slot already moving or being stopped
- class: KEEP
- trigger: another slot on the unit has a move or an unconfirmed stop in flight (runtime:712-715, 719-722), or this slot does (runtime:708, 710).
- today: `OpResult(False)`.
- message: "unit %s serialises motion (concurrent slots unverified): slot %d is busy under %s"
- should: prevents two filaments moving into a shared hub at once and two commands fighting on one slot.
- risk of changing: high.

### openace/drivers/runtime.py:704 motion refused while a 0.5 s counter read is pending
- class: SOFTEN
- trigger: a completion's `get_feed_info` read (up to 0.5 s, one retry) is outstanding on this slot, or on any slot of the unit when `concurrent_slots` is off.
- today: `OpResult(False)` for the new move.
- message: "per-move telemetry capture pending"
- should: a diagnostic read must not refuse motion. Either queue the move behind the read (it is bounded at about 1 s) or drop the capture and mark that measurement lost. It is mostly reachable from a second slot on the same unit, e.g. the tail-advance at runtime:860.
- risk of changing: low.

### openace/drivers/runtime.py:762 one lost acknowledgement to a feed/retract is a fault plus a stop obligation
- class: SOFTEN
- trigger: the reply to `feed_filament`/`unwind_filament`/`start_feed_assist` does not arrive within `request_timeout_s` (3 s), arrives late (session:837-841), or the session drops. A rejection the unit actually sent goes to runtime:758 instead.
- today: the move record is dropped, MOTION_FAULT `POSSIBLY_EXECUTED` is emitted, and the slot gets a stop obligation that locks the unit (runtime:716).
- message: "the unit did not acknowledge feeding: timeout"
- should: this code records that the ACE drops about one reply in eight under load (session:751-753) and that three status replies in a row were lost by chance (runtime:788-789). Stop acks were given a tolerant policy for exactly this (stop_engine:440-456); move acks were not. On a written-but-unacknowledged move, look at the next status samples: slot moving means adopt the move as acknowledged; slot idle for a few samples means it never started, so resend. Fault only if the status cannot say.
- risk of changing: medium, a resend after a move that did run would double the travel, so the idle evidence must postdate the write.

### openace/drivers/runtime.py:758 the unit rejected a motion command
- class: KEEP
- trigger: the unit answered with a non-success code, or the transport refused before writing (no id, encode error).
- today: MOTION_FAULT `NOT_SUBMITTED`, no obligation.
- message: "the unit rejected feeding: <msg>"
- should: a truthful report that nothing moved; the retry loop above decides what to do.
- risk of changing: low.

### openace/drivers/runtime.py:805 six failed status polls fault a printing head's assist
- class: SOFTEN
- trigger: `STATUS_FAILURE_TOLERANCE` (6) consecutive failed `get_status` requests, including admission refusals (runtime:569-576), while a buffer assist is active. It re-fires on every further failed poll.
- today: MOTION_FAULT on the assisting slot; during a print that becomes a pause.
- message: "status read failed: timeout (6 consecutive)"
- should: buffer assist runs inside the ACE and does not need the host. Loss of status alone is not evidence that feeding stopped; a real disconnect arrives separately through `on_connection`. Try a connection renew first, and fault once (not per poll) only if that fails or the printer's own tangle/runout switch trips.
- risk of changing: medium, a dead unit would be noticed later, by the head's sensors rather than by the host.

### openace/drivers/runtime.py:935 one unreadable status sample faults an active assist
- class: SOFTEN
- trigger: during buffer assist a single status sample gives the slot a state that is not moving, not error and not known idle (an unknown or unparsed slot word).
- today: MOTION_FAULT immediately, on one sample.
- message: "buffer assist motion status unavailable"
- should: ignore it and wait for the next sample; fault only after several in a row, the same tolerance given to failed polls a few lines above.
- risk of changing: low.

### openace/drivers/runtime.py:915 motion or error seen during the post-move counter read
- class: SOFTEN
- trigger: within the capture window after a move completed, the slot reads moving or error.
- today: the slot is added to `_unexpected_motion` (which blocks the whole unit via runtime:706) and MOTION_FAULT is emitted.
- message: "motion/error during telemetry capture"
- should: the same situation outside the capture window goes through `_watch_stopped`, which exempts the ACE's own `preloading` (stop_engine:522-526). Apply the same exemption here, and for anything else invalidate the measurement and let `_watch_stopped` judge the motion.
- risk of changing: low.

### openace/drivers/stop_engine.py:527 motion or error observed after a confirmed stop
- class: KEEP
- trigger: a slot openACE stopped reads feeding/retracting/assisting or an error state in a later sample (not `preloading`).
- today: a priority stop is sent at once, MOTION_FAULT is emitted, and the unit refuses new motion (runtime:706) until that stop confirms (stop_engine:511 clears it).
- message: "motion/error observed after confirmed stop; recovery required" / "unexpected motion after stop; recover before starting motion"
- should: prevents the unbounded-assist runaway recorded at select.py:1794. The automatic stop is the right response. Two softenings inside it: the text should not say "recovery required" when the stop it just sent will clear the state on its own, and a slot that lands in a clearable error here needs the automatic clear described under stop_engine:498.
- risk of changing: high for the stop, low for the wording.

### openace/drivers/stop_engine.py:498 a stop on a slot in a latched error can never confirm
- class: SOFTEN
- trigger: the slot's state is `error` (for example `assist_error`). `known_idle` is false for it, so `_stop_sample` never counts a sample.
- today: the stop waits until its deadline (`max_feed_s`, 120 s, runtime:481), then faults at stop_engine:327-335. The unit is blocked meanwhile, and afterwards the operator must run OPENACE_RECOVER, which calls `recover_error` (recovery.py:298).
- message: "the stop was never confirmed within its bound"
- should: the driver already knows the cure (runtime:414-426: a 1 mm rollback clears `assist_error`, `feed_error`, `rollback_error`, `preload_error`). For those four, the stop engine should run the clear itself and then confirm. Keep refusing for `motor_error` (runtime:433), where driving the motor again could worsen a mechanical fault.
- risk of changing: medium, the 1 mm rollback is live-proven but only from the recovery command.

### openace/drivers/stop_engine.py:79 ACE2 follow-up stop never sent when the start's write time is unknown
- class: SOFTEN
- trigger: `_guard_due` returns None because the delivery journal has no write time for the move's start handle and it was not cancelled before writing (stop_engine:358).
- today: the follow-up stop is never issued, so the stop cannot confirm; it waits 120 s and faults.
- message: status detail "start delivery time unavailable; recover", then "the stop was never confirmed within its bound"
- should: use `guard.created + SETUP_GUARD_S` as the fallback. `_stop_runtime_prepare` already cancelled anything unsent, so a start that is neither written nor cancelled is in the writer's hands and goes out within milliseconds. Waiting two minutes over a missing timestamp is proof-of-state.
- risk of changing: medium, the 300 ms guard exists because the ACE2 ignores a stop that lands during start-up.

### openace/drivers/stop_engine.py:462 stop not acknowledged, not sent, expired, or cut off by a disconnect
- class: KEEP
- trigger: the stop's send was refused (stop_engine:219-220, 231-248, 90-92); its ack failed outside the tolerated ACE2 timeout case (stop_engine:462-469); the session dropped first (stop_engine:302-308); it outran its bound (stop_engine:327-335).
- today: MOTION_FAULT with `stop_confirmed: False`; the obligation stays.
- message: "the stop was not acknowledged: <reason>" / "the connection was lost before the stop was confirmed"
- should: these say truthfully that openACE does not know the motor stopped, which is what prevents a second filament being fed into a path that may still be moving. The 120 s bound on a stop is far longer than a stop needs and could be a few seconds, with a re-send.
- risk of changing: high.

### openace/drivers/runtime.py:433 error clearing refused
- class: KEEP
- trigger: `recover_error` when the slot is not in error (runtime:431), is in `motor_error` (runtime:433), the unit has other motion or captures (runtime:438, 441), or the pending stop has not been acknowledged yet (stop_engine:319).
- today: `OpResult(False)` to recovery.py:298.
- message: "%s:%d reports motor_error, which openACE will not drive through; inspect the unit, then power-cycle it"
- should: `motor_error` is the case where re-driving could damage the feeder. The "not acknowledged yet; try again" case (stop_engine:319) is transient and should be waited out by the caller instead of shown to the operator.
- risk of changing: medium.

### openace/drivers/runtime.py:527 assist-off refused because a stop is already in flight
- class: SOFTEN
- trigger: `assist(on=False)` while an unconfirmed stop exists on the slot.
- today: `OpResult(False)`.
- message: "a stop is already in flight on ace0:1 (<op>) and has not been confirmed"
- should: the caller wants the slot stopped and a stop is already under way. Return success tied to the existing stop (or let the caller wait on it) rather than a failure.
- risk of changing: low.

### openace/drivers/runtime.py:492 assist refused: disabled, wrong direction, wrong purpose
- class: UNSURE
- trigger: `assist_mode` is `disabled` (runtime:492); bad direction or purpose (runtime:486, 488); rollback assist on ACE 1 (runtime:490).
- today: `OpResult(False)`.
- message: "feed assist is disabled on %s. ... Set assist_mode in [openace_unit %s] once the hardware check has passed."
- should: the direction/purpose checks are plain validation and stay. The "disabled" text describes a development gate and a config edit. cfg:313 says ACE 2 registration defaults to buffer, so it may be unreachable for the owner's units. I need the binding's default for a newly added ACE 2 and ACE 1 to say whether this can fire in the product; if it can, the message must name the command, not a config section.
- risk of changing: low.

### openace/drivers/runtime.py:250 unit identity refused
- class: KEEP
- trigger: the device on the port reports a different firmware UID than the one bound to this unit id (runtime:250), or identification data is malformed or unsendable (runtime:193, 205, 216).
- today: the open fails; the unit stays disconnected.
- message: "unit %s: the device on this port identifies as %s but %s was bound here; openACE refuses to adopt a different unit -- re-check the cabling, then update [openace_unit %s]"
- should: prevents feeding the wrong spools into the heads after two ACEs swap USB ports. The message should point to the unit commands, not a config section.
- risk of changing: high.

### openace/drivers/telemetry.py:171 "diagnostic" 1.25x envelope invalidates the measurement
- class: REMOVE
- trigger: decoder, motor length or steps exceed `requested + max(4.9 mm, 25%)`.
- today: `record["valid"] = False`; `_observation_refusal` (telemetry:233) then rejects the observation as "invalid completed directional telemetry", so `_measured_travel` (observations.py:42) returns no travel.
- message: "outside commanded envelope; attribution or counter value uncertain" in diagnostics; "travel rejected: invalid completed directional telemetry" to the caller.
- should: the comment on the line says "Generous diagnostic envelope, NOT a mechanical travel allowance. Keep raw outliers", but the code makes it a rejection, and a tighter one than the "plausible" check at telemetry:258 (2x + 50), which therefore never decides anything for finite moves. Keep the note as a tag and leave `valid` true. This is a strict band on a measurement.
- risk of changing: low, the wider torn-read check at telemetry:260 still applies.

### openace/drivers/telemetry.py:266 reading outside the plausible motion envelope
- class: SOFTEN
- trigger: a counter exceeds `2 x requested + 50` for a finite move, or `elapsed_s x 100 + 50` for an assist probe.
- today: the observation is rejected; the caller gets no travel (the "re-push was skipped" case). The uncommitted change in this file only adds a log line.
- message: "telemetry outside plausible motion envelope"
- should: the purpose is to drop torn or garbage reads. Do that by re-reading the counters once (they hold until the next move starts) and, if the value repeats, reporting it as measured with a flag. A missing measurement must not end a step: the caller should fall back to the head sensor. Do not use an unexplained large reading to extend a pull-back; that is the remainder-chasing case that drew filament out of the ACE.
- risk of changing: medium, the consumers decide pull-back lengths from this number.

### openace/drivers/telemetry.py:269 small reverse reading rejected as "wrong direction"
- class: SOFTEN
- trigger: the decoder is negative on a feed or positive on a rollback, by any amount.
- today: observation rejected, no travel reported.
- message: "wrong telemetry direction"
- should: a feed that stalls and springs back reads -1 or -2 mm. That is the clearest "no progress" signal the unit can give, and the owner's rule is to stop only on no progress. Report a small opposite-sign reading (a few encoder quanta) as measured travel 0. Keep rejecting a large opposite-sign value.
- risk of changing: low.

### openace/drivers/telemetry.py:251 attribution checks: timestamps, start handle, wire-field validity, padding
- class: UNSURE
- trigger: unit/session/identity mismatch (telemetry:227); record not valid, stale, padded or not from a completed move (telemetry:233-242); a counter or timestamp missing (telemetry:245-247); no start handle or timestamps out of order (telemetry:248-251, and the precursor at telemetry:166-168); a wire field not flagged valid (telemetry:253-254).
- today: observation rejected; the caller gets no travel.
- message: "telemetry write/read attribution unavailable" / "invalid wire telemetry fields" / "invalid telemetry siblings/timestamps"
- should: the session/identity and wire-field checks stop a stale counter from a previous move being credited to this one, which matters because a wrong travel figure drives pull-back lengths. The timestamp chain (submitted <= written <= read <= received <= now) and `start_written_at is None` look like proof-of-state: the delivery journal forgetting a handle would reject a good reading. I need the frequency of each reason in the printer's logs to say which ones ever fire.
- risk of changing: medium.

### openace/drivers/telemetry.py:131 counter read lost: measurement abandoned after 0.5 s
- class: SOFTEN
- trigger: the `get_feed_info` read after a move times out twice inside `CAPTURE_S` (0.5 s), is refused by the transport, or no time remains before the move's deadline (telemetry:96-100, 122-131).
- today: the record stays invalid and the completion is emitted with a rejected observation.
- message: "telemetry unavailable: timeout" / "no diagnostic time remains"
- should: the unit drops about one read in eight under load (session:751-753), so two losses in a row are not rare. The counters hold until the next move starts and the slot is reserved meanwhile; allow a few more attempts (about 2 s) before giving up, and never tie the read to the move's own deadline.
- risk of changing: low, it delays the completion event by at most the extra attempts.

### openace/drivers/runtime.py:300 probe travel only measured on allow-listed ACE firmware
- class: REMOVE
- trigger: the unit's firmware string is not in the profile's `unloaded_probe_firmware` list.
- today: capability `assist_probe_travel` is False and assist observations are `unmeasured` (telemetry:214-216). adaptive.py:163 then refuses with "assist probe travel is not qualified; use finite-feed probing" and measure.py:114 with "... not qualified for this firmware; use MODE=feed".
- message: "ACE firmware %s is not qualified for probe counters; run the burst experiment to requalify"
- should: a development-time qualification list. An ACE firmware update would silently turn off assist measurement and send the operator to an experiment. Measure on every firmware and log a one-time warning for an unlisted version; the plausibility check already catches counters that behave differently.
- risk of changing: medium, counters on an untested firmware could restart mid-session and under-report travel.

### openace/drivers/runtime.py:931 slot error or deadline during a move
- class: KEEP
- trigger: the unit reports an error state on a slot with a tracked move (runtime:924-932), or a move outlives its deadline (runtime:950-960).
- today: MOTION_FAULT with the unit's error word, or a `POSSIBLY_EXECUTED` fault with an obligation.
- message: "feed_error" / "feeding did not finish within its bound"
- should: these are the real feeding errors the retry rule is about; the driver reports and the coordinator retries.
- risk of changing: low.

### openace/transport/session.py:450 request refused: not connected, queue full, no id
- class: KEEP
- trigger: `send` while disconnected (session:447), with 7 ordinary requests outstanding (8 for a stop) (session:448-450), or no free wire id (session:452-454).
- today: an immediate failed `Result`; drivers turn it into "the request was not sent: <error>".
- message: "the request was not sent: queue_full"
- should: bounded queue with a reserved slot so a stop always gets out. Callers should treat `queue_full` as "try again shortly", not as a failed move.
- risk of changing: low.

### openace/transport/session.py:840 reply after the deadline is discarded as a timeout
- class: KEEP
- trigger: the unit's answer arrives after `timeout_s`; also requests that expire in the queue or before the write (session:697-699, 713, 724-726, 931-935).
- today: the request completes with `timeout`; a feed then follows the lost-ack path (runtime:762).
- message: "timeout"
- should: a late "ok" is not evidence about now. The softening belongs in how the driver treats a move's timeout (runtime:762), not here.
- risk of changing: low.

### openace/transport/session.py:410 connect refused while the previous session's threads are alive; shutdown
- class: KEEP
- trigger: the old reader/writer threads have not exited within 2 s (session:404-415); the session object was shut down (session:367-376); the attempt was superseded (session:397-399, 405-407, 638-652); the port failed to open (session:622-636).
- today: `on_ready(False, reason)`; the unit stays disconnected until the next attempt.
- message: "unit %s: the previous connection's threads are still running; refusing to open a second one"
- should: prevents two writers on one serial port, which would corrupt frames including a stop. The reconnect loop above must keep retrying.
- risk of changing: low.

### openace/transport/session.py:827 mismatched, undecodable or unencodable frames
- class: KEEP
- trigger: a reply's command does not match its request (session:822-829); a frame cannot be decoded (session:679-681); a request cannot be encoded after 8 id retries (session:804-815); invalid allocator arguments (session:190).
- today: the frame is dropped and logged, or the request completes with an encode error.
- message: "dropped a reply to id %d answering command %s, which is not what that request asked"
- should: prevents a status reply being read as a move's acknowledgement.
- risk of changing: low.
