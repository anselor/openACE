# select (openace/coordinator/select.py)

All line numbers are in `openace/coordinator/select.py` unless another file is named.

How a failure travels, so "today" can be read correctly:
- A `_LoadFailure` returned inside a load attempt goes to the retry loop in `_change_filament` (1406-1448). Stages `feed`, `capture`, `assist`, `finish_load` are pulled back and retried up to `load_attempts` (5). Stages `heat` and `park` are not retried.
- `self._fail(...)` calls `abort()` (recovery.py:130): it closes the operation, stops the units, and returns a failed `Outcome`. Nothing retries after it.
- A failed `Outcome` reaching the Klipper binding (klipper/extras/openace.py:2823) pauses the print when a job is active (RESUME reselects the tool). Outside a job it raises a console error ending "Run OPENACE_RECOVER before printing resumes."
- So nothing in this file cancels a print by itself. The damage is: operations that end without the 5 retries, refusals that demand a RECOVER ritual, and a pull-back that can run on stale numbers.

## Summary

Counts: KEEP 44, SOFTEN 26, REMOVE 3, UNSURE 5 (78 findings; near-identical sites are grouped).

The five that matter most:

1. **2136-2175 capture failures bypass the retry loop.** `_capture` returns `self._fail(...)` (an `Outcome`), and `_change_filament` line 1410 returns any `Outcome` straight away. Every capture failure ends the load on attempt 1, with no pull-back and no retry, although `capture` is listed as retryable. Rule 2 is broken for the whole capture stage.
2. **1573-1584 retry pull-back uses stale feed numbers (missing limit, rule 6).** With the head sensor clear, the pull-back distance comes from `adaptive_status["attempts"]`, which is not reset per attempt, not filtered by source, and not reset at all on the plain `_edge_feed` path or when the attempt failed at line 1627 before feeding. A parked filament can be pulled back by a previous load's 1.4 m.
3. **2117-2123 "could not be pulled all the way back" still ends the feed when the shortfall is over 10 mm.** A short pull-back that moved is progress; the next feed runs to the sensor. It should stop only when nothing moved.
4. **1440 a failed retry pull-back ends all remaining attempts**, and the pull-back itself can be refused by recipe checks (1595-1597 "path_clear_mm must be measured" is still reachable on a first-ever load with nothing learned) and by a heater wait (1602).
5. **1324-1326 "head loaded state is not verified; run OPENACE_RECOVER"** refuses a load into a head whose sensor reads clear, on non-hub heads only (hub heads proceed). Also **725**: a refused buffer preparation marks the head unknown before anything moved, which then triggers this refusal on the next try.

Also worth an early look: 618 (an unresolved stop on any unit refuses every selection, including other units and hand-fed heads), 614 (pause left behind outside a print blocks the next command), 2371-2394 (a sensor blip during purge fails a load whose sensor reads present now), 1770 (the purge macro's own reason is dropped: "finish_load failed").

## Findings

### select.py:301 / 344 tool is unassigned
- class: KEEP
- trigger: `preheat` / `select_tool` called for a tool number with no mapping. Only used by tests and callers without a binding; the binding resolves before calling.
- today: failed Outcome (console error; pause in a print)
- message: "T%d is unassigned; run OPENACE_MAP_TOOL"
- should: input validation; there is no destination to act on
- risk of changing: low, nothing to change

### select.py:314 preheat target out of range
- class: KEEP
- trigger: preheat target not a finite number in 0..max_temp
- today: failed Outcome returned to the preheat caller (openace_runtime.py:654)
- message: "target %r outside 0..300"
- should: input validation; prevents an over-temperature heater target
- risk of changing: low

### select.py:317-321 preheat refused on material check or temperature band
- class: SOFTEN
- trigger: (a) the slicer expectation does not match the slot's filament record; (b) the preheat target differs from the spool's recorded nozzle temperature by more than `temp_tolerance`
- today: failed Outcome (ok=False). The other skip cases in this function return ok=True with a "skipped" reason.
- message: "preheat target %.0f is outside %d of %s's %d"
- should: preheat is speculative. Return ok=True "skipped: ..." like lines 324-331 so no caller can treat it as an error. The real selection validates again at 634. (b) is a strict band on a number the slicer chose.
- risk of changing: low, the worst case is a head that was not preheated

### select.py:323-331 preheat skipped
- class: KEEP
- trigger: no active head known, same head, head cannot heat while docked, head busy
- today: ok=True with a "skipped" reason; nothing stops
- message: "skipped: ..."
- should: already the right shape (log and carry on)
- risk of changing: low

### select.py:333 / 767 / 771 / 1622 set_temp rejected
- class: KEEP
- trigger: the printer adapter refuses a heater target
- today: 333 fails the preheat; 767/771 `_fail` (pause in print); 1622 `_LoadFailure("heat")`, not retried, pause in print
- message: "set_temp rejected: %s"
- should: prevents feeding or purging into a head that will not heat (cold extrusion, jam)
- risk of changing: medium, 1622 could be retried once but a rejected target rarely fixes itself

### select.py:357-360 prepare_direct bad head or temperature
- class: KEEP
- trigger: unknown head name; temperature not in 0..max
- today: failed Outcome to the console
- message: "head %s is not configured" / "no temperature for head %s"
- should: input validation of a typed command
- risk of changing: low

### select.py:364-372 / 416 / 426 / 483-487 / 726-730 operation in progress or resources busy
- class: KEEP
- trigger: another operation holds the head, the printer motion key, or a slot (`blocks_submission`, `operation_manager.open` returns None)
- today: failed Outcome; in a print the binding pauses
- message: "an operation is in progress; run OPENACE_RECOVER" / "resources busy: [...]"
- should: prevents two motions on the same head or slot at once (collision in the hub, extruder fighting the ACE). The text "run OPENACE_RECOVER" is misleading when the other operation is simply still running; say "wait for it to finish" as line 1050 does.
- risk of changing: low for the wording, high for the check

### select.py:366-368 prepare_direct printer preflight
- class: UNSURE
- trigger: the printer adapter's `preflight(("change_tool","park"))` returns problems
- today: failed Outcome to the console, before anything moves
- message: whatever the adapter returns
- should: depends on what the adapter checks. If it reports missing macros, keep; if it checks "qualified" flags, that is a dev-time gate (rule 5). I would need the adapter's preflight (another audit area) to say.
- risk of changing: medium, unknown content

### select.py:382 / 385 / 389 prepare_direct head select, park, heat failed
- class: KEEP
- trigger: the tool change, the park move, or the heater did not complete
- today: `_fail`, console error (this is an operator command outside the load flow)
- message: "head %s selection failed: %s" / "park did not complete: %s" / "head %s did not reach %.0f: %s"
- should: hardware actions that really failed; hand-feeding into an unparked or cold head jams it
- risk of changing: low

### select.py:408-412 complete_direct bad arguments
- class: KEEP
- trigger: prime distance or step not a valid whole number; unknown head
- today: refusal result to the console
- message: "invalid prime distance or step" / "head %s is not configured"
- should: input validation
- risk of changing: low

### select.py:419-420 / 455-458 complete_direct sensor does not confirm filament
- class: KEEP
- trigger: the head has a sensor and it does not read present before, or after, priming
- today: refusal; after priming the head is marked unknown
- message: "head %s inlet does not confirm filament" / "inlet does not confirm filament after priming"
- should: this is rule 4 applied correctly: the sensor says nothing is there, so recording a load would let a print run on air. One softening: after priming (455-458), record the head empty by sensor (as line 513 does) instead of "unknown, interrupted", which later triggers the RECOVER refusals at 563.
- risk of changing: low

### select.py:422-423 complete_direct head not mounted
- class: SOFTEN
- trigger: priming requested and the head is not the mounted, active one
- today: refusal to the console
- message: "head %s is not mounted; prepare the manual load first"
- should: mount it (as 780-792 does for a selection) and carry on, or record the load without priming. Refusing protects nothing; the operator has just inserted filament.
- risk of changing: low

### select.py:441-454 manual prime motion unconfirmed
- class: KEEP
- trigger: an extrude was accepted but no completion or "stopped" evidence came back
- today: operation held, head marked unknown, refusal
- message: "manual prime motion unconfirmed: ..." / "printer motion is unconfirmed"
- should: the extruder may still be moving; starting another move on top is the harm. The follow-up (head marked unknown, needing RECOVER) is heavier than needed when the sensor still reads present.
- risk of changing: medium

### select.py:478-482 runout tail purge preconditions
- class: KEEP
- trigger: head does not hold ACE-fed filament, or its sensor does not read clear
- today: failed Outcome; the print is already paused by the runout
- message: "head %s does not hold an ACE-fed filament" / "head %s sensor does not read clear"
- should: pushing 100 mm and recording the head empty while the sensor still sees filament would make the next load collide with it
- risk of changing: low

### select.py:496-511 runout tail purge park, heat, extrude, abort
- class: KEEP
- trigger: park failed, heater not ready, extruder refused, or the operation was stopped
- today: the head is still recorded empty (513) and the Outcome is ok=False with the reason; print stays paused
- message: "could not reach the purge position: ..." / "head %s did not reach %.0f to purge the tail" / "tail purge aborted"
- should: already "log and carry on" in effect; the heat check prevents cold extrusion
- risk of changing: low

### select.py:595-601 source conflict: hand-fed filament vs ACE tool (and the reverse)
- class: KEEP
- trigger: the head is recorded loaded by hand and an ACE tool is selected, or it holds ACE filament and a hand-fed tool is selected. Called from 361, 413, 660, 1054, 1202.
- today: failed Outcome before motion; pause in a print
- message: "head %s holds filament that was loaded by hand; pull it out, then run OPENACE_RECOVER HEAD=%s ..." / "head %s holds filament from %s; run OPENACE_UNLOAD HEAD=%s, then load it by hand"
- should: prevents feeding ACE filament into an occupied head (jam), and prevents an ACE strand being relabelled as loose hand-fed filament
- risk of changing: high, a real collision

### select.py:561-592 source conflict: "unknown on purpose" records block hand-fed tools
- class: SOFTEN
- trigger: the head's record is `unknown` (an interrupted change, a failed ACE load, FORGET, or continuity "never established") and a hand-fed tool is selected, or the record's last source was the other kind
- today: failed Outcome; the operator must run one of three OPENACE_RECOVER forms (CONFIRM=1, FORGET=1, or empty) before the head can be used; pause in a print
- message: "head %s is unknown on purpose (an interrupted change or FORGET): filament the sensor sees may be from any source, so a hand-fed tool cannot record it as loaded. Check the head, then: OPENACE_RECOVER HEAD=%s CONFIRM=1 ..." (and two similar texts at 571 and 583)
- should: this is a prove-the-state-first requirement (rule 5); the comments cite review rounds, not a hardware event. For a hand-fed head, a present sensor is the evidence (rule 4): accept it and record the load. Keep one case: the unknown record names an ACE slot that still reads present (a strand may still be attached to the ACE); pause there with one plain sentence.
- risk of changing: medium, wrong material could be printed if the operator left a different spool in the head

### select.py:614-617 selection refused while paused
- class: SOFTEN
- trigger: a pause record exists for the current job key and any selection arrives
- today: failed Outcome. In a print this is correct (the print is paused and RESUME clears it at openace.py:4280). Outside a print, a load that used its 5 attempts leaves the pause behind and the operator's next load command is refused; I found it cleared only on an operator stop (openace.py:1553-1556) or CLEAR_PAUSE.
- message: "openACE is paused after a failed %s (%s); fix the cause and run RESUME (retries T%s first) or OPENACE_RECOVER CLEAR_PAUSE=1 to clear"
- should: when no job is active, a new explicit selection is the retry: clear the pause and proceed. Keep the refusal inside a job.
- risk of changing: low

### select.py:618-620 any unit's unresolved stop refuses every selection
- class: SOFTEN
- trigger: `_unit_stop_refusal(*self.units)`: any configured unit, including ones this selection does not use, has an unconfirmed stop or is no longer configured
- today: failed Outcome before motion; pause in a print; needs OPENACE_RECOVER
- message: "unit %s has an unresolved stop; run OPENACE_RECOVER"
- should: check only the units this change moves (the destination's and the departing source's). A hand-fed head or another ACE is not affected by an unconfirmed stop elsewhere. For the units involved the check is worth keeping (an ACE 2 that did not confirm a stop may still be feeding), but it should try the stop again itself before refusing.
- risk of changing: medium

### select.py:629-633 hand-fed head needs material and temperature in a job
- class: SOFTEN
- trigger: a hand-fed tool is selected during a job and its record has no material or no nozzle temperature
- today: failed Outcome at "validate"; pauses the print
- message: "material is not set for head %s; use OPENACE_SET_FILAMENT" / "no load temperature for head %s; set TEMP with OPENACE_SET_FILAMENT"
- should: selecting a hand-fed head moves no filament; the slicer supplies the temperature. A missing label should be a warning, not a paused print. The same list is used at job submission (1065), where refusing before the print starts is reasonable.
- risk of changing: low

### select.py:634-636 slicer expectation does not match the filament record
- class: KEEP
- trigger: `validate()` (model/expectations.py): material, nozzle or temperature expectation mismatch
- today: failed Outcome; pause in a print
- message: from `validate`
- should: printing the wrong material ruins the print. The temperature tolerance inside `validate` is a band and belongs to that file's audit.
- risk of changing: medium

### select.py:646-659 strand at the head but its ACE slot reads empty
- class: KEEP
- trigger: an interrupted change left filament at the head sensor, and the slot it came from now reads empty
- today: failed Outcome "slot_empty"; pause in a print
- message: "head %s reads filament, and the last change there was moving %s slot %d, but that slot now reads empty. Look at what is in the head: a loose strand has to be pulled out by hand; ..."
- should: nothing can pull that strand back; feeding another filament would collide with it in the head or hub
- risk of changing: high

### select.py:663-666 / 744-751 "preserve temperature" selection re-proves the load first
- class: UNSURE
- trigger: a selection with `preserve_temperature` (the resume path) and `resume_destination_problems` returns anything: load not verified, material missing, sensor not present, head not mounted
- today: failed Outcome before or just after reserving; the print stays paused
- message: joined problems, for example "%s is not the verified load in head %s; head %s is not verified mounted and selected (active=..., mounted=...)"
- should: as written, a selection that is asked to fix the head (mount it, load it) is refused because the head is not already mounted and loaded. That looks self-defeating, but I could not tell from this file which resume paths pass `preserve_temperature` and whether they always follow a successful normal selection. If they can be the first selection after a pause, this should be removed: let the selection mount and load, then check.
- risk of changing: medium, resume logic lives in the binding

### select.py:677-678 previous source unavailable for adaptive clearance
- class: SOFTEN
- trigger: a hub head holds a verified load from a source that is no longer in the hub candidate list (its slot does not read present, or its unit is gone or not measuring)
- today: failed Outcome "preflight" before motion; pause in a print; the same text again at 1100 and adaptive_flow.py:143
- message: "previous source is unavailable for adaptive clearance"
- should: say what is wrong in plain words ("the spool in Slot N that is loaded in Head M reads empty or its unit is disconnected") and pause. If the slot is empty with filament still in the head, that is the runout case and should go to the runout handling rather than a preflight refusal.
- risk of changing: medium

### select.py:689-693 / 1103-1104 / 1595-1597 unload recipe problems
- class: SOFTEN
- trigger: `_unload_recipe` (unload.py:33-77) reports a problem: unload mode, capture step outside 1..5, "path_clear_mm must be measured (1..5000)", no adapter recipe, envelope outside 1..200 mm
- today: 693 refuses the selection; 1104 refuses at job submission; 1597 ends the retry loop ("the pull-back before retrying did not complete: ...") and the load fails
- message: "[openace_path %s] path_clear_mm must be measured (1..5000)" and the others
- should: configuration errors (mode, step, missing adapter recipe) are fine at 693 and 1104, before anything moves. At 1595 they must not end a retry: the path-length case is still reachable for a non-hub source with nothing learned and nothing configured (first load ever, failing at capture or purge). There the pull-back should fall back to what this attempt measured it fed (`_fed_mm()`, less a margin), which is known.
- risk of changing: medium, the fallback distance must never exceed what was fed

### select.py:705-709 buffer preflight
- class: KEEP
- trigger: ACE 2 not in buffer assist mode, unit not connected, or the slot does not positively read filament
- today: failed Outcome "preflight"; pause in a print
- message: "ACE2 load requires assist_mode: buffer; idle ACE2 blocks extruder pulling" / "unit %s is not connected" / slot presence text
- should: nothing can be loaded from an empty slot or a disconnected unit, and pausing is the right response. An "unknown" slot reading is treated like empty; that could wait briefly for a fresh status first.
- risk of changing: low

### select.py:710-725 buffer preparation refused, and the head is marked unknown
- class: SOFTEN
- trigger: `_prepare_buffer_selection` (assist.py:478-499) returns a reason: resources busy, an assist owner not enabled, the previous head's assist stop not confirmed, reconcile failed, or cancelled
- today: `self.loaded.mark_unknown(d.head)` and a failed Outcome "reserve". The destination head's record is destroyed although no filament moved, so the next selection hits "loaded state is not verified; run OPENACE_RECOVER" (1326) or the unattributed pause (1336).
- message: "could not confirm previous head assist stopped" / "assist stop unresolved; run OPENACE_RECOVER" / "could not reconcile buffer assist; run OPENACE_RECOVER" / "resources busy"
- should: refuse (or pause) without touching the loaded record. The unconfirmed assist stop itself is worth keeping: an ACE 2 feeds without bound when nothing pulls.
- risk of changing: low for dropping `mark_unknown`

### select.py:713-716 / 738-743 / 943-963 / 1119-1152 selection preflight
- class: KEEP
- trigger: `_preflight` problems: slot not present, adapter action checks, no load temperature, `capture_mm` not set, `capture_step_mm` outside 1..10, bad purge volume, adapter has no extrude, adapter `preflight_load`
- today: failed Outcome before anything moves; pause in a print
- message: "no load temperature for head %s ..." / "[openace_head %s] capture_mm is not set ..." and others
- should: configuration and input validation done while refusing is still free; no temperature means cold extrusion. Two caveats for the adapter's audit: `printer.preflight` and `preflight_load` may carry "qualified" gates (rule 5), and this runs on every tool change in a print, so a config value that cannot change mid-print is re-checked and can only ever fire on the first change.
- risk of changing: low here; the adapter content is the open question

### select.py:774-792 head select or mount failed
- class: KEEP
- trigger: the vendor tool change did not report the head active and mounted within `select_timeout_s`
- today: `_fail`; pause in a print
- message: "head %s selection failed" / "head %s is the active extruder but is not mounted and could not be: ..."
- should: moving filament into a head that is not where it should be. Line 779 drops the executor's reason; include it.
- risk of changing: low

### select.py:793-794 / 807-808 / 820-825 / 1395-1396 / 1700-1701 / 1707-1708 / 1714-1715 / 1722-1725 / 1765-1768 / 1778-1779 / 1805-1806 / 2010-2013 / 2155-2158 / 2164-2167 / 1904-1906 / 510-511 / 449-450 operation closed or aborting
- class: KEEP
- trigger: an operator stop or an abort reached this operation (`_closed`, `_aborting`)
- today: the flow stops issuing commands and returns the abort reason; the retry loop does not retry (1429)
- message: "operation %s already finished (%s); nothing further is issued" / "load aborted: ..."
- should: rule 7, obey a stop immediately. These are the reason a stop works between steps.
- risk of changing: high

### select.py:803-806 final heater readiness
- class: KEEP
- trigger: after a successful load, the head does not reach the load temperature within `heat_timeout_s` and `ready_band_c` (2 C)
- today: `_fail("ready")`; pause in a print. The filament stays loaded and recorded.
- message: "head %s did not reach %.0f"
- should: handing a cold head back to a print is cold extrusion. The 2 C band is a wait condition here, not an instant test, which is fine.
- risk of changing: low

### select.py:812-819 assist start or stop after the load
- class: KEEP
- trigger: buffer assist could not be started for a print, or could not be confirmed off outside a print
- today: `_fail("assist")` although the filament is loaded; pause in a print
- message: "assist-off after load unconfirmed; run OPENACE_RECOVER" or the start reason
- should: an ACE 2 without assist blocks the extruder (ruined print); assist left on with nothing pulling feeds without bound (2026-09-19). Compare 1798-1801, where the same assist-off failure after the commit is only a note; the two should agree.
- risk of changing: medium

### select.py:832-837 selection completed but "held"
- class: UNSURE
- trigger: the operation finished its commit while a stop or printer-motion confirmation is still outstanding
- today: failed Outcome "held" although the load succeeded and the head is ready; pauses the print and asks for OPENACE_RECOVER
- message: "selection completed but motion evidence remains unresolved; run OPENACE_RECOVER"
- should: if the outstanding item is an unconfirmed ACE stop, keep (unbounded feed). If it is a missed completion event for a printer macro that has plainly ended, this is proof-of-state and should be a warning. I could not tell from this file which obligations can still be open at this point.
- risk of changing: medium

### select.py:1047-1107 job submission preflight (`preflight_destination`)
- class: KEEP
- trigger: called for a retry after an internal error (openace.py:4267) and at job submission: operation in progress, unresolved stop, source conflict, slot not present, hand-fed head sensor not present, sensor configured but not usable, recipe errors
- today: returns a list; the caller prints "the internal-error retry is not safe yet: ..." and the print stays paused
- message: for example "head %s: inlet sensor reads %s; load filament before printing"
- should: read-only checks before a print or a retry; nothing is ended. Two items inherit softer verdicts from elsewhere: 1074-1076 (see 1221) and 1100-1104 (see 677 and 689).
- risk of changing: low

### select.py:981-1029 resume readiness proofs (`resume_destination_problems`)
- class: SOFTEN
- trigger: RESUME's check that the required tool can be handed back: no operation open, verified load equals the destination, material set, inlet present, head mounted and selected, temperature inside 2 C of target at this instant, `verify_print_ready`, unit stop, slot present, feed assist established
- today: returns a list; the binding prints "T%s is not ready to resume: ..." and the print stays paused (openace.py:4044-4047). Nothing is cancelled, but RESUME does not continue.
- message: "head %s is not verified mounted and selected (active=%r, mounted=%r)" / "head %s is not ready at its requested temperature (current=%r, target=%r)" / "head %s's extrusion readiness cannot be verified on this target" / "feed assist for %s is not established" / "material is not set for head %s"
- should: keep the checks that mean a ruined print if skipped: inlet not present (990-994), head cold or heater off (1004), unresolved unit stop (1017). Change the rest from "refuse" to "do it": not mounted, select the head; temperature outside the band, wait for the heater (it is an instant 2 C test today, so an overshoot refuses); assist not established, start it. Remove "material is not set" (a label) and 1010-1011 (an adapter without `verify_print_ready` can never resume).
- risk of changing: medium, the binding has several callers with different flags

### select.py:1205-1208 hand-fed head has no filament
- class: KEEP
- trigger: selecting a hand-fed tool whose sensor does not read present
- today: `_fail("feed")`; pause in a print
- message: "no filament on direct head %s (sensor %s)"
- should: rule 4; printing with an empty head ruins the print, and pausing is the right response
- risk of changing: low

### select.py:1202-1204 / 1209-1213 hand-fed head: conflict and "unknown on purpose" re-check
- class: REMOVE
- trigger: the same `_source_conflict` already evaluated at 660-662 for the same selection, plus a second "defensive" test of the held-unknown flag after the sensor has read present
- today: `_fail("preflight")`
- message: "head %s is unknown on purpose; run OPENACE_RECOVER HEAD=%s CONFIRM=1, or pull it out and run OPENACE_RECOVER HEAD=%s"
- should: delete. 660 already ran on the same record a moment earlier; 1209 is marked "Defensive (track 1 re-review round 3)". The sensor reads present at this point, which is the evidence rule 4 asks for.
- risk of changing: low, duplicate of an earlier check

### select.py:1219-1221 hand-fed head without a sensor needs CONFIRM every session
- class: SOFTEN
- trigger: a hand-fed head with no usable presence sensor and no load verified in this Klipper session (a remembered record does not count)
- today: `_fail("feed")`; pause in a print; also listed at 1074-1076
- message: "direct head %s has no qualified presence sensor and no verified load this session; run OPENACE_RECOVER HEAD=%s CONFIRM=1"
- should: accept the remembered record. With no sensor there is nothing better than what the operator last said, and asking again after every restart is a ritual. Keep the refusal only when there is no record at all.
- risk of changing: medium, a print can start with the filament removed since the last session

### select.py:1324-1326 head state "not verified" refuses the change
- class: SOFTEN
- trigger: no hub candidates for this change, and the head's record is unknown, an unverified empty, or an unverified load
- today: `_fail("unload")` before anything moves; no pause record of its own (the binding pauses in a print); operator must run OPENACE_RECOVER
- message: "head %s loaded state is not verified; run OPENACE_RECOVER HEAD=%s"
- should: read the head sensor. Clear: the head is empty, load (this is what already happens for hub heads, which reach 1327 and proceed when the sensor reads clear). Present with a record naming a source: unload that source. Present with no source named: pause with a plain message, as 1327-1336 does. Sensorless heads keep the refusal.
- risk of changing: medium

### select.py:1327-1336 filament in the head from an unknown source (hub head)
- class: KEEP
- trigger: hub head, no verified source, and the sensor does not read clear
- today: pause record plus `_fail("attribution")`
- message: from `_unattributed_head_refusal`
- should: retracting candidates to guess which one is in the head wound a bystander spool out of its slot (2026-11-27); feeding into an occupied head jams. Pause is the right response. One softening: an unreadable sensor (None) is treated like present; re-read before pausing.
- risk of changing: high

### select.py:1340-1345 park failed
- class: KEEP
- trigger: the park move did not complete
- today: `_fail("park")`; pause in a print
- message: "park did not complete: %s"
- should: a head that is not at the purge position would purge onto the print
- risk of changing: low

### select.py:1348-1350 runout sensor could not be quieted
- class: UNSURE
- trigger: the adapter could not disable the head's runout sensor for the change
- today: `_fail("quiet")` before motion; pause in a print
- message: from the adapter
- should: if an armed runout sensor only causes a spurious vendor pause during the unload, log and carry on. If the vendor's runout macro moves the head or extruder mid-change, keep. I need the adapter's behaviour to decide.
- risk of changing: medium

### select.py:1356-1359 unload temperature not reached
- class: KEEP
- trigger: heater not at the unload temperature within the timeout
- today: `_fail("unload")`; pause in a print
- message: "head %s did not reach unload temperature %.0f"
- should: pulling filament out of a cold nozzle strips it or breaks it in the head
- risk of changing: low

### select.py:1362-1364 / 1399-1401 could not save the in-transit record
- class: SOFTEN
- trigger: writing the "filament is moving" record to disk returned False
- today: `_fail("persist")`; the tool change ends; pause in a print, and RESUME hits the same failure until save_variables works
- message: "could not record the change on disk before moving filament; fix persistence (save_variables) and retry"
- should: log a warning and carry on. The record only matters if Klipper restarts in the middle of this change; a failing disk write must not stop a print's tool change.
- risk of changing: medium, a crash mid-change would then restore a stale record

### select.py:1369-1392 unload retries and the unload pause
- class: SOFTEN
- trigger: the unload failed. It is retried only when the failure is typed retryable, the unit has no unresolved stop, and it either needs a re-seat or is adaptive. An untyped reason, a non-adaptive clearance stall (comment at 1372), a stranded re-seat failure (1868, class INSPECT), or a failed re-seat (1378-1380) go straight to pause.
- today: pause record plus `_fail("unload")`
- message: the unload reason, sometimes with "; re-seat failed: ..."
- should: rule 2 says every feeding error retries before pausing. Give the non-retryable paths the same count (default `unload_retries` 4): a clearance stall can simply run the clearance retract again from where the filament is. Keep the stop-unresolved and operator-abort exits.
- risk of changing: medium, a clearance retry must stay bounded by the remaining length

### select.py:1410-1414 a failed Outcome inside the retry loop is returned as final
- class: SOFTEN
- trigger: `_load_attempt` returns any `Outcome`. The only failed Outcomes it can return are from `_capture` (2152-2174), which uses `self._fail`.
- today: the loop returns it at once: no pull-back, no retry, no pause record, and "loaded on attempt N of M" is appended to `last_note` even though it failed. `_fail` has already aborted the operation, so the filament is left at the head sensor with the record in transit.
- message: "the ACE half of capture step %d of %d (%d mm) on %s: %s" / "the extruder half of capture step ... failed on head %s" / "head %s did not reach %.0f before capture step 0"
- should: `_capture` should return `_LoadFailure("capture", ...)` (heat failure as stage "heat"), so the loop pulls back and retries; `_missed_at_head` already expects stage "capture" and would then move the head to an alternate feed position, which today never happens for a capture miss. Stop and abort cases stay final.
- risk of changing: low, it restores the documented behaviour

### select.py:1428-1430 which load failures are retried
- class: SOFTEN
- trigger: the attempt failed with stage `heat` or `park`, or the unit has an unresolved stop, or the attempt count is used up
- today: no retry; the load fails; a pause record is written only if `result.pause` is set or a retry already happened (1446), otherwise the binding pauses in a print
- message: the stage's reason, with " (attempt N of M)" after retries
- should: the count limit and the stop check are right. A `heat` failure before the purge (1713) leaves captured filament in the head and ends the load; it should pause and let RESUME continue from the purge rather than start over. A `park` failure from `feed_position` (1639, 1649) could fall back to the purge position for the next attempt instead of ending.
- risk of changing: medium

### select.py:1437-1440 a failed retry pull-back ends all remaining attempts
- class: SOFTEN
- trigger: `_pull_back_for_retry` returns any reason: assist not confirmed off (1572), recipe problems (1597), heater wait (1604), head could not return or park (1609, 1612), the unload itself, or a short `_load_pull_back` (1584)
- today: no further attempts; pause (a retry was recorded) and fail
- message: "%s; the pull-back before retrying did not complete: %s"
- should: stop only when moving on could do harm: assist still on, or the filament is still gripped in the extruder (sensor present and the unload failed). When the head sensor reads clear the next attempt just feeds to the sensor again, so a short or refused pull-back should be logged and the next attempt made. Park and heater failures here should pause.
- risk of changing: medium

### select.py:1571-1572 retry pull-back: assist not confirmed off
- class: KEEP
- trigger: buffer assist on the head could not be confirmed stopped
- today: ends the retries, pause
- message: "feed assist could not be confirmed off"
- should: retracting against a running feed assist grinds or jams the filament; an unconfirmed ACE 2 assist feeds without bound
- risk of changing: medium

### select.py:1573-1584 retry pull-back with the head sensor clear (missing limit)
- class: UNSURE
- trigger: the attempt failed, the head sensor reads clear, and the computed "still out" length is above max(30 mm, 10 % of what was fed)
- today: pulls that length back through `_load_pull_back` (95 % of it when 200 mm or more). Below the threshold it returns "" and the retry starts from where the filament is.
- message: none unless the pull-back falls short (see 2117)
- should: this is the opposite problem to the rest of the audit. The length comes from `_fed_and_not_returned_mm` (1509-1530), which sums every row in `self.adaptive_status["attempts"]`. That list is reset only by `_assist_load` (1986) and `_adaptive_arrive` (adaptive_flow.py:149). It is NOT reset, and rows are not filtered by source or operation, when: (a) the attempt fails at 1627 (slot presence or unit connection) before feeding; (b) the feed used `_edge_feed` (1690, units that do not measure travel); (c) attempt N ended with a full unload in the sensor-present branch (1613), which is not recorded as a pull-back, and attempt N+1 then fails early. In those cases a filament already parked in its slot is pulled back by up to 95 % of an earlier feed (about 1.4 m): the spool is ejected from the ACE, against rule 6. It is also a long retract with the head sensor reading clear. Fix: clear the feed tally at the start of each attempt, tag it with source and attempt, subtract the unload done at 1613, and pull back nothing when this attempt fed nothing. I mark it UNSURE only because I did not confirm whether `_adaptive_backoff` stops on the slot-empty flag.
- risk of changing: low, it only narrows when a retract runs

### select.py:1601-1604 retry pull-back: heater wait
- class: KEEP
- trigger: filament is in the head (sensor present) and the nozzle does not reach temperature for the pull-back
- today: ends the retries, pause
- message: "head %s did not reach %.0f for the pull-back"
- should: a cold pull strips or breaks the filament in the head
- risk of changing: low

### select.py:1607-1612 retry pull-back: head could not return or park
- class: KEEP
- trigger: `feed_position(0)` or `park` did not complete before the unload
- today: ends the retries, pause
- message: "the head could not be returned to the purge position: ..." / "the head could not be parked for the pull-back: ..."
- should: the unload's tip-shaping extrudes; doing that away from the purge position puts plastic on the print. These moves were added to satisfy the unload's own "no longer parked" check, which belongs to the unload audit.
- risk of changing: low

### select.py:1625-1627 slot empty or unit disconnected at the start of an attempt
- class: SOFTEN
- trigger: the unit is not connected or the slot does not read present when an attempt begins
- today: `_LoadFailure("feed")`, which is retryable: up to 4 more attempts, each preceded by `_pull_back_for_retry` (see 1573 for what that can do on stale numbers), and each failing the same way
- message: "unit %s is not connected" or the slot presence text
- should: nothing was fed, so there is nothing to pull back and nothing to retry by moving. Wait briefly for the unit or slot to come back (an ACE disconnect is meant to recover by itself), then pause with the plain reason. Do not enter the pull-back.
- risk of changing: low

### select.py:1633-1641 / 1646-1649 / 1443-1445 moving the head to and from an alternate feed position
- class: SOFTEN
- trigger: `feed_position` did not complete, going out or coming back
- today: `_LoadFailure("park", pause="park")`: not retried; pause and fail. At 1443 the failure to return is appended to the reason.
- message: "the head could not be moved to feed position %d: %s" / "the head could not be returned to the purge position: %s"
- should: going out (1639): the alternate position is an optimisation; log it and make the attempt from the purge position. Coming back (1649): keep, the purge must happen at the purge position, and pausing is right.
- risk of changing: low

### select.py:1654-1661 sensorless load
- class: KEEP
- trigger: head has no sensor and no `sensorless_load_mm`; or the length-based feed failed
- today: `_LoadFailure("feed")`, retried with a pull-back (the sensor-present branch of 1567, whose recipe then reports "automatic unload requires a presence sensor", so the retry ends at 1440)
- message: "head %s has no sensor and no sensorless_load_mm" / "length-based feed of %s failed: %s"
- should: the missing length is configuration and should be refused in preflight (943), not on attempt 1. The retry path for sensorless heads cannot work as written; either skip retries for them or give them a length-based pull-back.
- risk of changing: low

### select.py:1668-1692 feed to the head failed
- class: KEEP
- trigger: `_adaptive_arrive`, `_assist_load` or `_edge_feed` returned a reason
- today: `_LoadFailure("feed")`, pulled back and retried up to 5 times, then pause
- message: the feed's reason, prefixed at 1424 with "the filament stopped about %d mm from the unit; ..."
- should: this is rule 2 working as intended
- risk of changing: low

### select.py:1710-1713 heater not ready before the purge
- class: KEEP
- trigger: the head does not reach load temperature after capture
- today: `_LoadFailure("heat")`: not retried, load fails with filament captured (see 1428 for the softer follow-up)
- message: "head %s did not reach %.0f before purge"
- should: prevents cold extrusion
- risk of changing: low

### select.py:1718-1721 buffer assist would not start for the purge
- class: KEEP
- trigger: `_start_buffer` returned a reason
- today: `_LoadFailure("assist")`, retried with pull-back
- message: from `_start_buffer`
- should: an idle ACE 2 blocks the extruder; purging against it grinds the filament. Retrying the assist start alone, before pulling the whole filament back, would be cheaper.
- risk of changing: low

### select.py:1757-1764 / 2272-2288 assist stop after the purge, and the 180 s assist bound
- class: SOFTEN
- trigger: (a) the assist-off stop is not confirmed; (b) the host timer `assist_max_s` (180 s) fired during the purge and recorded an "assist failure". Only for units without buffer mode (ACE 1 style assist).
- today: `_LoadFailure("finish_load")`. (a) is then not retried because of the stop check at 1430. (b) pulls the filament back and reloads although the purge completed.
- message: "could not confirm feed assist stopped on %s" / "feed assist on %s:%d exceeded its %.0fs bound and was stopped"
- should: (a) keep. (b) stopping the assist at the bound is right, but when it was stopped cleanly, the purge finished and the sensor reads present, the load is good: note it and commit. A purge longer than 180 s otherwise fails every time.
- risk of changing: low, ACE 1 path only

### select.py:1769-1770 purge macro failed
- class: SOFTEN
- trigger: the `finish_load` printer action returned not ok
- today: `_LoadFailure("finish_load")`, pulled back and retried
- message: "finish_load failed"
- should: retrying is right, but the action's own reason is thrown away, so the operator and the log see nothing useful. Include `finish_load.reason`. If the reason is a macro error rather than a feed problem, a full pull-back and reload five times is the wrong retry; pause instead.
- risk of changing: low

### select.py:1773-1777 / 2371-2394 inlet continuity at commit
- class: SOFTEN
- trigger: after the purge, either the sensor does not read present now, or it reads present now but changed away from present at any moment since arrival (`_inlet_watch`), or it is unreadable
- today: `_LoadFailure("finish_load")`, pulled back and retried; after the last attempt the pause text tells the operator to run OPENACE_RECOVER with CONFIRM or FORGET
- message: "head %s: inlet sensor %s, so continuity of %s is not established; not recorded as loaded. Check the head, then OPENACE_RECOVER HEAD=%s with CONFIRM=1 UNIT=%s SLOT=%d ... or FORGET=1; ..."
- should: keep the fresh read: clear now means the filament is not in the head, and a retry is right. Remove the history test (a blip that returned): only one source can be in this head during this load, so "a returning level does not restore provenance" protects nothing and contradicts rule 4. Give an unreadable sensor one re-read. Shorten the message to what happened; the RECOVER recipe is wrong advice when RESUME simply retries.
- risk of changing: low

### select.py:1784-1786 / 1553-1565 purge starved
- class: KEEP
- trigger: the ACE's counters show less refill than `load_verify_fraction` (30 %) of the purge, for purges of 60 mm or more, unless the reading has gaps and still shows half of what is required
- today: `_LoadFailure("finish_load", pause="feed")`, pulled back and retried
- message: "the ACE fed at most %.0f mm while the purge needed %.0f mm: the filament is not being pulled through (slipping, snagged or not gripped)"
- should: prevents a print on an empty plate (2026-11-26). It is a threshold on a measurement, but a loose one (30 %, with a floor and a gap allowance) and it retries rather than ends.
- risk of changing: medium

### select.py:1788-1791 printer reports a feed path problem
- class: KEEP
- trigger: the adapter's `feed_path_problem` (tangle or tension switch) returns text
- today: `_LoadFailure("finish_load", pause="tangle")`, pulled back and retried, then pause
- message: from the adapter
- should: a tangled spool starves the print
- risk of changing: low

### select.py:1883-1884 re-seat before an unload retry: sensor not present
- class: KEEP
- trigger: after trying to feed the outgoing filament back to the head, the sensor still does not read present
- today: the unload retry loop breaks and pauses (1378-1380, 1391)
- message: "%s inlet does not read present before the unload retry"
- should: rule 6: no long retract without the head sensor confirming filament
- risk of changing: medium

### select.py:1932-1934 fast leg failed for a reason other than a shortfall
- class: KEEP
- trigger: the one fast feed command failed with a class that is not measured shortfall (session change, unconfirmed stop, telemetry)
- today: `_assist_load` returns it at 1997-1998; the attempt fails and the outer loop retries
- message: the feed's reason
- should: a shortfall is already treated as progress here (1929-1933), which matches rule 3. The remaining cases are not about distance.
- risk of changing: low

### select.py:1945-1947 automatic retract disabled by config
- class: REMOVE
- trigger: `adaptive_auto_retract` set false
- today: every pull-back returns "automatic retract is disabled" with class INSPECT, so every stalled feed ends as "could not be pulled all the way back"
- message: "automatic retract is disabled"
- should: remove the option. With it off, rule 2 (pull back and retry) cannot work at all; it is a leftover switch from an older design.
- risk of changing: low, default is on

### select.py:1954-1974 pull-back loop: budget, no measured travel, remainder chase
- class: SOFTEN
- trigger: up to 8 retract commands are issued until the measured remainder reaches zero; it stops early on the command budget, a command reason, or a reading that is missing or not above zero
- today: returns a summary with a reason; the caller (2117) turns it into a failure
- message: "attempt budget exhausted while pulling the filament back" / "no measured reverse travel"
- should: two changes. The chase: the ACE under-reads reverse travel, so asking again for the measured remainder pulls further than was fed; the 95 % target at 2108 leaves no margin when the under-read is 5 % or more. Do not issue a follow-up command for a remainder under about 10 % of the target. The stop: a zero or missing reading on one command should be "no progress on this command"; the head sensor and the slot's presence flag are the facts to consult, and a slot reading empty must end the retract at once.
- risk of changing: medium

### select.py:2003-2008 fast leg met resistance
- class: KEEP
- trigger: the fast leg barely moved (under 10 mm and the unit's no-progress verdict)
- today: pulled back, attempt fails, outer loop retries
- message: "%s:%d met resistance after %.0f mm on the fast leg before reaching the %s inlet; filament pulled back; inspect the path, then RESUME"
- should: correct flow. The words "inspect the path, then RESUME" are shown during retries 1-4, when nothing is asked of the operator.
- risk of changing: low

### select.py:2014-2015 / 2098 feed time or command budget exhausted
- class: KEEP
- trigger: 1800 s or 300 commands used by one feed attempt
- today: the attempt fails without its own pull-back; the outer loop pulls back and retries
- message: "load time budget exhausted; inspect the filament path" / "load attempt budget exhausted; inspect the filament path"
- should: a bound on a loop that could otherwise run for ever against a dead sensor; generous enough not to bite in normal use
- risk of changing: low

### select.py:2023-2024 probe returned a reason
- class: SOFTEN
- trigger: `_adaptive_probe` (adaptive.py) reports any reason, including its guard and telemetry verdicts ("outside plausible motion envelope", park checks)
- today: the attempt ends at once, with no pull-back inside the feed; the outer loop then decides
- message: the probe's reason
- should: use the typed classes as the nudge does at 2056: a measured shortfall or implausible reading is credited as whatever moved and the feed carries on to the sensor; only stop, abort, session change or an unconfirmed stop end the attempt. The reasons themselves belong to the adaptive audit.
- risk of changing: medium

### select.py:2025-2027 probe has no reliable travel reading
- class: REMOVE
- trigger: a probe finished without a finite, non-negative travel number
- today: the attempt ends: "load probe has no reliable measured forward travel"
- message: "load probe has no reliable measured forward travel"
- should: count it as 0 mm and carry on. Arrival is decided by the head sensor (rule 4); the distance is only used for the over-distance bound at 2089, and the time and command budgets still bound the loop.
- risk of changing: low

### select.py:2056-2060 nudge failed for a non-physical reason
- class: KEEP
- trigger: the short plain feed failed with a class that is not a shortfall (session change, bad telemetry, unconfirmed stop)
- today: the attempt ends; outer loop retries unless the stop is unresolved
- message: "the nudge toward the %s inlet failed: %s"
- should: an unconfirmed stop or a changed session is not something to push through
- risk of changing: low

### select.py:2064-2088 stalled feed: short re-push, then full pull-back
- class: KEEP
- trigger: a probe reported contact (the filament stopped)
- today: backs off 50 mm and pushes again up to twice; then pulls back fully and, with `retries=0` from the load path, fails the attempt so the outer loop retries
- message: "%s:%d met resistance before reaching the %s inlet on %d attempts; filament pulled back; inspect the spool and path, then RESUME"
- should: this is the owner's rule as designed. Note line 2074: the re-push is skipped when the 50 mm back-off measured nothing, which is a no-progress test and fine.
- risk of changing: low

### select.py:2089-2097 fed past the expected arrival distance
- class: KEEP
- trigger: total forward travel exceeds the learned route length plus 300 mm, or 2000 mm when nothing is learned
- today: pulled back; attempt fails; outer loop retries
- message: "%s:%d fed %.0f mm without the %s inlet tripping (expected arrival within %.0f mm); fed length retracted; ..."
- should: a dead sensor or a tube off its fitting would otherwise pile filament out of the path. It is a distance bound, but a one-sided generous one. The 2000 mm cap for an unlearned route will refuse a first load on any route longer than that; it is configurable (`adaptive_arrival_cap_mm`).
- risk of changing: medium

### select.py:2112-2124 "could not be pulled all the way back"
- class: SOFTEN
- trigger: after the pull-back, the measured remainder is above 10 mm, or the retract reported a reason, or nothing was withdrawn
- today: a typed failure with class INSPECT; `_assist_load` returns it (2005, 2080, 2091) and the attempt fails. The outer loop tries one more pull-back (1583) and, if that is also short, ends all attempts (1440).
- message: "%s:%d could not be pulled all the way back (%.0f of %.0f mm: %s); inspect the path before anything else moves"
- should: the 10 mm tolerance fixed the 2 mm case but it is still a band. Rule 3: if anything came back, that is progress; log the shortfall and return "" so the next attempt feeds to the sensor. Fail only when nothing was withdrawn. "Before anything else moves" matters only for another source through the same hub, and the in-transit record already names this one.
- risk of changing: medium

### select.py:2149-2152 heater not ready before capture
- class: KEEP
- trigger: head below load temperature when capture starts
- today: `_fail("capture")`: final (see 1410)
- message: "head %s did not reach %.0f before capture step 0"
- should: the extruder half-steps must not run cold. The response should be a pause that RESUME continues, not an abort through the capture bug.
- risk of changing: low

### select.py:2159-2174 capture step failed (ACE half or extruder half)
- class: SOFTEN
- trigger: a 1..10 mm ACE feed or the matching extruder move did not complete
- today: `_fail("capture")`: operation aborted, no retry (see 1410)
- message: "the ACE half of capture step %d of %d (%d mm) on %s: %s" / "the extruder half of capture step %d of %d (%d mm) failed on head %s: %s"
- should: return a `_LoadFailure("capture")` so the load is pulled back and retried, with the alternate feed position
- risk of changing: low

### select.py:2337-2340 closed-operation text
- class: KEEP
- trigger: any command attempted after the operation finished
- today: nothing more is issued
- message: "operation %s already finished (%s); nothing further is issued"
- should: rule 7. The text is internal wording; the operator sees it in pause reasons after a stop.
- risk of changing: low
