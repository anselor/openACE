# coordinator-motion

Scope: `openace/coordinator/` adaptive.py, adaptive_flow.py, edge_feed.py, unload.py, unload_only.py, assist.py, recovery.py, operations.py, motion_executor.py, load_verification.py, typed_failure.py (`observation.py` does not exist; the file is `observations.py`, read for `_measured_travel`). Callers in `select.py` were read only to learn what happens after a refusal. Read-only audit; nothing was run on hardware.

How a refusal ends today (needed to read the "today" lines):
- Load side: a refusal inside a feed becomes `_LoadFailure("feed", ...)`; `select.py` retries up to `load_attempts` (5) with a pull-back in between, then `_pause` + `_fail`. Stages outside `RETRYABLE_LOAD_STAGES` ("heat", "park", "persist") get no retry, and "heat" gets no `_pause` either.
- Unload side: only `NO_PROGRESS` and `NOT_SUBMITTED` are retried (`unload.py:17`); every other class goes straight to `_pause` + `_fail`.
- Anything classed `STOP_UNCONFIRMED` also latches a unit-wide hold (`_mark_stop_pending`) that blocks every later guard until `recover()` confirms a stop. RESUME runs `recover()` first (klipper/extras/openace.py:4205) and stays paused if the report is not ok.

## Summary

Counts: KEEP 38, SOFTEN 46, REMOVE 10, UNSURE 6 (100 findings; grouped sites counted once).

The five that matter most:
1. **unload.py:145 park check in `_auto_guard`** (REMOVE): "unload head is no longer parked" still guards every reverse and every ACE-only clearance retract, with a 0.5 mm tolerance and no `_feed_at` exemption; the adaptive guard's twin (adaptive.py:86) is only half-exempted.
2. **Unmeasured or "implausible" telemetry ends the move** (SOFTEN, adaptive.py:138/293/639, edge_feed.py:404/496, unload.py:271): a finished move whose reading is missing, suspect or wrong-signed fails the feed, even one that reached the head sensor, and its travel is not credited.
3. **adaptive_flow.py:433 and :349 strict "all the way back" bands** (SOFTEN): the hub-flow twins of the fixed "1517 of 1519 mm" message have no tolerance, and `:342` pulls back the full measured feed and chases the remainder (the 95 % rule lives only in `select._load_pull_back`).
4. **Missing limit, the counter-example class** (edge_feed.py:55 `MotionProgress` on retracts; adaptive_flow.py:474 occupant extensions; adaptive_flow.py:216 pre-clear): catch-ups chase an under-reading encoder up to twice the target, each contact drifts the incoming filament further back, and the occupant can be pulled 100 mm further up to 30 times. Only the slot-empty flag stops these, after the filament has left.
5. **Identity erased on assist/stop trouble** (SOFTEN, assist.py:120/239/335/354/439, recovery.py:231): a missing assist ACK, an assist fault or an "unexpected motion" event marks heads `unknown`; RESUME's `recover()` then answers "filament present but source unverified" and needs a typed CONFIRM, although nothing changed which filament is in the head.

Also high: `unload.py:17` (unload retries only two classes), `unload.py:60` ("path_clear_mm must be measured"), `adaptive.py:471` (extra stop confirmation after a finished finite move latches a unit hold), pull-backs cut short by forward budgets and deadlines (`adaptive.py:510/583`, `adaptive_flow.py:186`), `assist.py:305` (operator assist-off refused while an operation runs).

## Findings

### adaptive.py:39 operation closed / operator abort (all guards)
- class: KEEP
- trigger: the operation was aborted or already finished. Same check at adaptive.py:55, :58, :423; adaptive_flow.py:93, :98; unload.py:88, :103, :106, :218, :246, :608; edge_feed.py:239, :472; motion_executor.py:152, :187, :224, :260, :286; assist.py:493.
- today: the step returns OPERATOR_ABORT; nothing further is issued.
- message: "aborted: <reason>" / "operation <op> already finished (<cause>); nothing further is issued"
- should: stay. This is rule 7 (obey a stop immediately).
- risk of changing: high, it is the stop path.

### adaptive.py:47 printer motion barrier missing or unconfirmed
- class: KEEP
- trigger: the adapter has no `settle_motion`, or it returned not-ok/raised (a Klipper-side barrier failure). Same at unload.py:94, :102 (and re-raise at :99), assist.py:427-435.
- today: a motion hold is recorded (`hold_motion`), the step fails TARGET_ACTION_FAILED; load side retries then pauses, unload side pauses at once. The hold needs `recover()`.
- message: "no printer motion barrier" / "printer motion barrier unconfirmed: <why>" / "motion barrier failed: <why>"
- should: stay for forward feeds and extruder moves (toolhead state really is unknown). For an ACE-only pull-back the toolhead is irrelevant; that could be exempted, but the barrier only fails when Klipper is already in trouble.
- risk of changing: medium, rare trigger, real meaning.

### adaptive.py:61 source driver, session, connection or fault changed
- class: SOFTEN
- trigger: unit object replaced, disconnected, new session, device identity changed, or `snapshot().fault` set. Same family at adaptive.py:385, :422, :446, :483, :493; adaptive_flow.py:107; edge_feed.py:244-253, :472; unload.py:579.
- today: SESSION_OR_DEVICE_CHANGED (+DEVICE_ERROR on fault); the attempt ends; outer loop cannot pull back either (same guard), so it pauses.
- message: "source disconnected or session/identity/fault changed"
- should: disconnect/new session must stop (nothing can be commanded). A latched unit *fault* with the link up should be cleared in place (`recover_error`, as `recover()` does at recovery.py:295) and the attempt retried, per rule 2; today the only way out is pause then RESUME.
- risk of changing: medium, error-clear behaviour of the ACE mid-operation needs a hardware check.

### adaptive.py:68 wiring, configuration revision or filament identity changed
- class: REMOVE
- trigger: `head_for_slot` differs, or the identity record for the source differs from the one frozen at start, or `configuration_revision` moved. Same at unload.py:137, edge_feed.py:267 (there it also compares the slot's RFID identity from the live unit snapshot).
- today: SESSION_OR_DEVICE_CHANGED; attempt ends; pull-back hits the same guard.
- message: "source wiring/configuration/filament identity changed" / "source identity changed during edge feed" / "unload source wiring/filament identity changed"
- should: drop the identity and revision comparisons. A colour/material edit, an RFID re-read (recovery.py:246 writes `identities` on SLOT_INSERTED) or any unrelated settings edit does not move filament. Keep only the wiring comparison (slot now feeds another head), or better refuse the edit while an operation is open.
- risk of changing: low, nothing physical depends on the identity record during a move.

### recovery.py:65 unresolved stop on the unit (`_unit_stop_refusal`)
- class: SOFTEN
- trigger: the driver lists a stop obligation or any operation holds the unit as unresolved. Called from adaptive.py:72, :382, :424, :497; adaptive_flow.py:100; unload_only.py:30; assist.py:385; also `stop_pending` checks at unload.py:584, :586-591, edge_feed.py:269, :473, assist.py:309, recovery.py:447.
- today: STOP_UNCONFIRMED; the call itself promotes the obligation to a held operation; every guard on that unit then refuses until `recover()`. The load loop does not retry over it; pause.
- message: "unit <u> has an unresolved stop on slots [..]; run OPENACE_RECOVER"
- should: before refusing, send one more confirmed stop for the listed slots and carry on when it confirms (that is all `recover()` does at recovery.py:339). Refuse only when that fails.
- risk of changing: medium, an ACE in assist that really did not stop feeds without bound.

### adaptive.py:75 source slot reads empty
- class: KEEP
- trigger: the ACE slot flag is `False`. Same at edge_feed.py:256, :475, unload.py:133 (`_source_slot_empty` :558), assist.py:68, adaptive.py:387, :421.
- today: INSPECT; motion stops; pause.
- message: "slot <u>:<n> is empty (the unit reports no filament)" / "unload source ... reports no filament: the filament has left the ACE; reload the spool, then run OPENACE_RECOVER"
- should: stay. This is the stop condition of rule 6 (filament has left the gear; nothing may retract further) and a feed from an empty slot cannot work.
- risk of changing: high.

### adaptive.py:75 source slot flag unreadable (None)
- class: SOFTEN
- trigger: the slot's `present` is `None` for one snapshot. The adaptive guard is polled on every pump while a probe or retract runs (adaptive.py:220, :600), so one unknown sample kills a move in flight. Same at edge_feed.py:256, assist.py:68; unload.py:113-132/:602-623 allows one re-read after 1 s.
- today: SENSOR_UNREADABLE; attempt ends (a running retract becomes POSSIBLY_EXECUTED); unload pauses with "check the unit, then OPENACE_RECOVER".
- message: "presence of slot ... is not available (...); positive presence evidence is required" / "unload source ... filament flag is unreadable (re-read after 1.0 s); nothing further moves"
- should: tolerate a short run of unknown samples (keep the last known value for a few seconds) before stopping; unknown is not "empty".
- risk of changing: medium, a link that stays silent must still stop the retract within seconds (rule 6).

### adaptive.py:78 head not active or not mounted (ACE-only moves)
- class: SOFTEN
- trigger: printer session changed, the active head is not this head, or it is not mounted. Same at unload.py:141-144.
- today: SESSION_OR_DEVICE_CHANGED / TARGET_ACTION_FAILED; attempt ends; pause.
- message: "head session or mounted state changed" / "unload head is no longer mounted"
- should: keep for extruder moves (tip shaping, extruder reverse, capture). For a pull-back or hub-clearance retract the ACE moves filament in a tube; mount state protects nothing. Skip it when only the ACE moves.
- risk of changing: low for retracts.

### adaptive.py:86 head not verified at purge position
- class: REMOVE
- trigger: `at_park` is missing or says the gcode position is more than 0.5 mm (`PARK_TOLERANCE_MM`) from the park target. Bypassed only when `_feed_at[head]` is non-zero; `_assist_load` passes `require_park=False`, `_adaptive_arrive` (adaptive_flow.py:306) and every `_adaptive_backoff_once` (:570, :592, :600, :637) do not.
- today: TARGET_ACTION_FAILED; attempt ends; a running pull-back polled at :600 is cut and marked POSSIBLY_EXECUTED.
- message: "head not verified at purge position"
- should: delete from this guard. openACE itself feeds at alternate head positions, so position is not a safety condition for moving filament in the tube; only extrusion (capture, purge) needs the purge position and those have their own park action.
- risk of changing: low, the operation holds `printer:motion` throughout.

### adaptive.py:89 no qualified head sensor
- class: KEEP
- trigger: the head's capabilities have no presence sensor. Same at edge_feed.py:227, :254, unload.py:54.
- today: INTERNAL_ERROR / SENSOR_UNREADABLE; attempt ends.
- message: "qualified inlet sensor required" / "head <h> has no qualified inlet sensor" / "automatic unload requires a presence sensor on head <h> (toolhead_sensor)"
- should: stay. Without a presence reading a feed has no stop and an unload would be a blind full-length retract (rule 6).
- risk of changing: high.

### adaptive.py:95 head sensor reads present before a feed starts
- class: SOFTEN
- trigger: `clear=True` and the sensor reads present at the start of a probe/fast leg/nudge. Same at edge_feed.py:283-287, :329-331, :333-339 (two consecutive reads; a flip between them fails).
- today: INSPECT; attempt ends; the retry's pull-back then sees "present" and runs the full heated unload.
- message: "inlet unavailable or not clear" / "head <h> inlet sensor already triggered with no known filament" / "inlet reads present before chunk N with no arrival edge; sensor stuck or filament already present; inspect the head"
- should: when this operation has already fed this source and nothing else moved, a present reading is the arrival (rule 4): return arrived. Keep the refusal only for the very first command of an operation into a head with no fed length.
- risk of changing: medium, a stuck-on sensor would be taken for arrival; capture and the purge check catch that later.

### adaptive.py:95 head sensor unreadable
- class: SOFTEN
- trigger: `read_presence` returns `None`, after one re-read where allowed. Same at adaptive.py:285, edge_feed.py:329, :429, unload.py:151-155, :378, :385, :533.
- today: SENSOR_UNREADABLE; attempt ends; applies to pull-backs too.
- message: "inlet unavailable or not clear" / "inlet reading unavailable after the assist stop" / "inlet reading unavailable after edge feed" / "qualified inlet is unavailable or no longer clear"
- should: keep for forward feeds (no arrival evidence). For a pull-back bounded by the measured feed (`require_clear=False`) the sensor is not needed; do not check it. Elsewhere allow more than one re-read.
- risk of changing: low for pull-backs, medium elsewhere.

### adaptive.py:138 move has no usable telemetry
- class: SOFTEN
- trigger: `_measured_travel` (observations.py:37) finds no observation for the move, or the unit marked it not-measured (for example "telemetry outside plausible motion envelope", drivers/telemetry.py:266), or the number is not finite. Sites: adaptive.py:293 (probe), :451-456 (ACE retract command), :524-526 and :639-642 (pull-back), adaptive_flow.py:253, :318, :415; edge_feed.py:404-412 (feed chunk), :496-501 (capture); unload.py:271-279.
- today: probe: reason set, attempt ends. Pull-back: INSPECT, `actual_mm` None, callers report "no measured reverse travel"/"could not be pulled all the way back". Feed chunk: INSPECT **before** the post-chunk sensor read at edge_feed.py:416, so a chunk that reached the head still fails. Unload: INSPECT, not retryable, pause.
- message: "travel <status>: <reason>" / "feed telemetry invalid: ...; operator inspection required (...)" / "capture telemetry invalid: ..." / "adaptive reverse observation unavailable; operator assessment required: ..." / "adaptive probe has no reliable measured forward travel"
- should: log it and carry on. The move completed and its stop was confirmed. Read the head sensor first (arrival wins). Credit a retract with the commanded length (over-crediting a retract is the safe side for rule 6) and a feed with the commanded length toward the arrival cap. Stop only when several consecutive moves are unmeasured.
- risk of changing: medium, crediting must err toward "more came back" on retracts and "more went out" on feeds.

### adaptive.py:142 wrong telemetry direction
- class: REMOVE
- trigger: a feed reads negative or a retract reads positive. Same at edge_feed.py:406, :497, unload.py:272.
- today: as the previous finding (attempt ends / INSPECT / pause).
- message: "wrong telemetry direction" / "wrong encoder direction (encoder <n> mm)"
- should: treat as an unmeasured move (previous finding). The code already knows the counter restarts mid-move (adaptive.py:244-248); a sign flip is a reading artefact, not motion in the wrong direction.
- risk of changing: low.

### adaptive.py:152 probe deadline argument out of range
- class: SOFTEN
- trigger: `time_s` is not in (0, 240]. Callers pass `min(adaptive_probe_s, deadline - now)`, which is zero or negative once the flow deadline has just passed. Same at :323.
- today: reason set; attempt ends as a feed failure.
- message: "probe host deadline must be finite in (0,240] seconds"
- should: report the real condition (time budget spent) and clamp instead of validating; this is an internal argument, not something a person typed.
- risk of changing: low.

### adaptive.py:159 unit lacks buffer assist for the assist probe
- class: KEEP
- trigger: the unit is not in buffer mode or does not need assist while loading. Related config checks: assist.py:61, :190-194, adaptive.py:330, unload.py:49-53, :226, :749-761.
- today: reason set; attempt ends.
- message: "ACE2 buffer assist required" / "assist_mode: buffer is required" / "motion telemetry unavailable"
- should: stay as configuration validity (the wrong primitive for this unit).
- risk of changing: low.

### adaptive.py:163 assist probe travel "not qualified"
- class: REMOVE
- trigger: `assist_probe_travel(unit)` false inside `_adaptive_assist_probe`.
- today: unreachable in practice: the only caller (`_adaptive_probe` :316) already checked it.
- message: "assist probe travel is not qualified; use finite-feed probing"
- should: delete; leftover of the qualification design.
- risk of changing: low.

### adaptive.py:165 previous assist owner remains
- class: SOFTEN
- trigger: the head still has an assist owner when a probe starts (an earlier stop was unconfirmed, or a rollback owner was left). Same idea at assist.py:203-208 and :392-396.
- today: reason set; attempt ends; `_start_buffer` returns "assist owner is unresolved; recover before starting another".
- message: "previous assist owner remains" / "assist owner is unresolved; recover before starting another" / "assist owner on <h> is <state> (...); run OPENACE_RECOVER"
- should: stop that owner with a confirmed stop (`_stop_buffer`) and continue when it confirms; refuse only if the stop fails.
- risk of changing: medium.

### adaptive.py:211 stop requested before assist submission
- class: SOFTEN
- trigger: the watch was stopped between arming and submitting; one cause is the head sensor tripping in that gap (`watch['arrived']` true).
- today: recorded as a failure; `why` at :274 carries it; attempt ends even if the filament arrived.
- message: "stop requested before assist submission"
- should: if `arrived` is set, return arrived; otherwise skip this slice without failing.
- risk of changing: low.

### adaptive.py:216 assist command rejected / faulted
- class: KEEP
- trigger: the unit refuses the assist start or reports a motion fault for it (:226).
- today: attempt ends; outer loop pulls back and retries, then pauses. Matches rule 2.
- message: "assist rejected: <reason>" / "<fault reason>"
- should: stay (a plain resubmit before the pull-back would be cheaper, see the rejected-command finding).
- risk of changing: low.

### adaptive.py:290 assist start ACK unavailable
- class: SOFTEN
- trigger: the slice ran and stopped cleanly but no ASSIST_READY event was seen.
- today: reason set; travel not recorded; attempt ends, even when the sensor shows arrival. Stall detection (:237) is also skipped without the ACK, so the slice sits out its full time first.
- message: "assist start ACK unavailable"
- should: if the sensor reads present or travel was observed, the assist ran; ignore the missing ACK. With neither, count it as a no-travel slice and let the normal contact handling run.
- risk of changing: low.

### adaptive.py:358 probe travel discarded on a non-shortfall failure
- class: SOFTEN
- trigger: the finite-feed probe ended on any class outside NO_PROGRESS/BUDGET_EXHAUSTED/NO_ARRIVAL (deadline, rejected chunk, telemetry, stop).
- today: `travel_mm` is set to `None`, so `select._fed_and_not_returned_mm` does not count what earlier chunks pushed out; the retry's pull-back is short by that length.
- message: (the feed's own reason)
- should: always return the measured travel alongside the reason.
- risk of changing: low.

### adaptive.py:371 ACE retract command: CONFIRM=1, argument and busy checks
- class: KEEP
- trigger: operator command without CONFIRM=1, unknown unit/slot, MM out of 1..max_feed_mm, an operation or trial running, or the unit/slot reserved (:372-380, :392-400).
- today: refusal string to the console.
- message: "CONFIRM=1 is required" / "unknown unit or invalid slot" / "MM must be an integer in 1..N" / "an operation or qualification trial is in progress" / "unit/slot is reserved; stop assist or recover first"
- should: stay: typed-command validation, and a manual retract can pull a spool out of the ACE.
- risk of changing: low.

### adaptive.py:382 ACE retract command refused on pending stop, fault or busy slot
- class: SOFTEN
- trigger: an unresolved stop, any pending abort, a unit fault, or the slot not `known_idle`.
- today: refusal to the console. The command exists to free a jam, and a jam usually leaves exactly this state.
- message: "abort/recovery pending" / "unit disconnected, faulted or slot not idle; stop assist/recover first"
- should: do the stop confirmation and error clear itself, then retract. Refuse only when disconnected.
- risk of changing: medium.

### adaptive.py:388 ACE retract command requires telemetry
- class: REMOVE
- trigger: the unit does not report per-move travel; also :451-456 where a finished retract with a bad reading is reported as failed and the operation aborted.
- today: refusal, or "ok: false" after the filament already moved.
- message: "attributable motion telemetry is required" / "travel ...: ..."
- should: drop. The code's own comment (:408) says MM authorises commanded travel, not an encoder target; one command, one stop, report the reading if there is one.
- risk of changing: low.

### adaptive.py:471 extra stop confirmation after a finished finite move (`_adaptive_stop_completed`)
- class: SOFTEN
- trigger: a retract ended with MOTION_DONE, then the follow-up stop did not confirm (one retry allowed only when the slot reads idle and nothing else is pending). Reported at adaptive.py:444, :627-636; same pattern after each feed chunk at edge_feed.py:391-394 and :488-492, unload.py:259, and after an assist slice at adaptive.py:274.
- today: STOP_UNCONFIRMED; `motion_executor.stop` (:495) latches the unit hold; no retry over it; pause; `recover()` needed. In `edge_feed` this also discards an arrival the sensor already showed.
- message: "backoff stop unconfirmed" / "ACE retract stop unconfirmed; run OPENACE_RECOVER" / "could not confirm edge feed stopped within its deadline" / "ACE capture stop unconfirmed" / "ACE reverse stop unconfirmed" / "assist stop unconfirmed"
- should: for a finite move that reported done, a slot that reads idle is stopped; log the missing confirmation and carry on. Keep the hard requirement for assist stops (assist feeds without bound) and for moves that were cut short.
- risk of changing: medium, needs the driver's idle reading to be trustworthy after MOTION_DONE.

### adaptive.py:510 pull-back cut by the attempt budget
- class: SOFTEN
- trigger: the shared command count (`adaptive_attempts`, 300) or `command_limit` runs out during a pull-back. Same at select.py:1960, adaptive_flow.py:186 and :220 (checked before the occupant's or a candidate's retract), :397.
- today: BUDGET_EXHAUSTED; the pull-back stops with filament still out; then "could not be pulled all the way back"; pause.
- message: "attempt budget exhausted while pulling the filament back" / "adaptive attempt budget exhausted"
- should: a pull-back is bounded by the measured feed and by the slot-empty flag; do not charge it to the forward attempt budget. Keep the budget for forward probes only.
- risk of changing: low.

### adaptive.py:533 pull-back length outside 1..maximum
- class: SOFTEN
- trigger: `mm` is not a whole number in range; the non-rollback maximum is 50, so a configured `preclear_mm` above 50 fails every time. Same at :566, unload.py:752.
- today: INTERNAL_ERROR; attempt ends.
- message: "backoff MM must be an integer in 1..N" / "adaptive source retract must be whole millimetres in 1..N"
- should: clamp or split (as :503 already does for rollbacks) instead of failing on an internal argument.
- risk of changing: low.

### adaptive.py:583 pull-back refused because the time budget is spent
- class: SOFTEN
- trigger: the caller's remaining deadline is zero or less (the flow's 1800 s `adaptive_timeout_s`, or 60 s `retract_timeout_s`). Same at adaptive.py:430, adaptive_flow.py:96 (checked inside `rollback_source`), unload.py:223.
- today: DEADLINE_EXPIRED / BUDGET_EXHAUSTED; filament stays out; pause.
- message: "rollback deadline exhausted" / "ACE retract absolute deadline expired" / "adaptive swap time budget exhausted; inspect the filament paths" / "clearance deadline exhausted"
- should: give a pull-back its own allowance sized from its length; a wall-clock cap on the whole flow must not strand filament in the hub.
- risk of changing: low.

### adaptive.py:597 retract command rejected by the unit
- class: SOFTEN
- trigger: `unit.retract`/`unit.feed` returns not-ok (the ACE drops overlapping requests). Same at edge_feed.py:359-365, :485-487, motion_executor.py:160-165.
- today: NOT_SUBMITTED; pull-back or feed ends. On the load side the outer loop then pulls the whole length back before trying again; on a pull-back it ends in pause.
- message: "backoff rejected: <reason>" / "edge feed rejected: <reason>" / "ACE capture feed failed: <reason>"
- should: nothing moved, so resubmit two or three times after a short settle before treating it as a failure.
- risk of changing: low.

### adaptive.py:605 retract did not complete (timeout or motion fault)
- class: SOFTEN
- trigger: the waiter timed out or a MOTION_FAULT arrived for the retract. Same shape at unload.py:240-245 with `_ace_reverse_fault` :291-322, and edge_feed.py:374-389.
- today: POSSIBLY_EXECUTED / DEVICE_ERROR; `actual_mm` stays None even after a confirmed stop; not retryable on the unload side ("until track 3 can bound it"); pause.
- message: "backoff motion did not complete" / "ACE reverse failed: <reason>; stop confirmed" / "edge feed failed: <fault>"
- should: after the stop confirms, read the move's observation (it is already in `detail["observed_mm"]` at unload.py:316), credit it and continue with the shortfall (rule 3). Pause only on no progress.
- risk of changing: medium.

### adaptive.py:637 guard after a completed pull-back discards its travel
- class: SOFTEN
- trigger: the retract finished and stopped, then the post-move guard fails (park, sensor, identity, slot flag).
- today: the reason is returned and the observation is never read (:638), so `actual_mm` is None; callers see nothing withdrawn and may command the same length again.
- message: (the guard's reason)
- should: always read and return the travel of a completed move, then report the guard. Uncredited reverse travel is how the 2026-09-20 full re-retract happened (unload.py:284).
- risk of changing: low.

### adaptive_flow.py:31 head holds filament of unknown source (`_unattributed_head_refusal`)
- class: KEEP
- trigger: the head sensor does not read clear and no record names the source (:176; also select.py:1327).
- today: INSPECT; pause at stage "attribution"; operator must run OPENACE_RECOVER with CONFIRM/FORGET or empty the head.
- message: "head <h>: inlet sensor reads present but the filament in it is not attributed to a source (candidates: ...); openACE does not retract candidates to identify it. ..."
- should: stay. Retracting the wrong slot pulls a parked spool out of the ACE; feeding another into an occupied head jams it. (A head with exactly one possible source could settle itself, as `settle_direct_heads` does for hand-fed heads.)
- risk of changing: high.

### adaptive_flow.py:143 previous source not among the adaptive sources
- class: UNSURE
- trigger: the outgoing filament's slot is not a candidate (its slot does not read present, or its unit lacks assist/telemetry). select.py:677 refuses the same thing at preflight.
- today: reason; feed failure; pause after retries (or a preflight refusal with no pause).
- message: "previous source is unavailable for adaptive clearance; inspect its presence and connection"
- should: need to know whether this can fire when a spool ran out and its tail was just unloaded. If so it should proceed as a load into an empty head.
- risk of changing: medium.

### adaptive_flow.py:174 head sensor not clear after the unload
- class: KEEP
- trigger: entering the feed with a known old source and the sensor still reads present or unreadable; also :206 after the occupant's rollback.
- today: reason; attempt ends; retries; pause.
- message: "adaptive entry requires a clear qualified inlet after the unload; recover unknown head attribution" / "normal rollback did not clear the inlet; inspect the head"
- should: stay: feeding a second filament into an occupied head jams it.
- risk of changing: high.

### adaptive_flow.py:188 occupant clearance budget (3000 mm)
- class: KEEP
- trigger: the total commanded occupant retract would exceed `adaptive_clearance_mm`. Also :223.
- today: reason; attempt ends; pause after retries.
- message: "adaptive clearance budget exhausted; inspect the hub"
- should: stay, but it is too loose to do its job: see the missing-limit finding at :474.
- risk of changing: low.

### adaptive_flow.py:216 pre-clear of every candidate and discovery cycling
- class: REMOVE
- trigger: `old is None` with more than one source wired to the head, reachable when the head is not a verified empty but its sensor reads clear (select.py:670 only empties the list for a verified-empty head). Failure exits: :221, :224, :247-250 ("did not retract during the pre-clear"), :253, :441-444 ("all candidate sources stalled").
- today: every candidate spool is pulled back `preclear_mm` (50) per attempt, then candidates are cycled to the head; any exit ends the attempt.
- message: "slot <u>:<n> did not retract during the 50 mm pre-clear; check the hub before anything else moves, then RESUME (...)" / "all candidate sources stalled before the inlet; ..."
- should: remove the branch. A clear head sensor means the head is empty (rule 4); load the requested spool and nothing else. This is the same motion that wound Green out of its slot (select.py:671-675); taking it away removes motion, it adds none.
- risk of changing: low.

### adaptive_flow.py:322 total forward travel budget (6000 mm)
- class: KEEP
- trigger: forward travel summed over all probes in one attempt exceeds `adaptive_travel_mm`.
- today: reason; attempt ends; the outer loop pulls back what is out and retries.
- message: "adaptive forward-travel budget exhausted; inspect the filament paths"
- should: stay: bounds filament piled out of the path when the sensor never trips.
- risk of changing: low.

### adaptive_flow.py:340 no arrival within the expected distance
- class: KEEP
- trigger: the source has fed more than the known route + 300 mm (or 2000 mm when unknown) without the sensor tripping.
- today: the fed length is pulled back, then the occupant is pulled further and the feed retried, or the attempt ends with a reason; outer loop retries; pause.
- message: "<u>:<n> fed N mm without the <h> inlet tripping (expected arrival within N mm); fed length retracted; ..."
- should: stay (live: 4.2 m fed into a head). The margin is generous, not a strict band.
- risk of changing: medium.

### adaptive_flow.py:342 overfeed pull-back chases the full measured length
- class: SOFTEN
- trigger: the no-arrival path calls `_overfeed_retract` with the whole `source_forward`, and :349 counts it withdrawn only when `remaining_mm <= 0`.
- today: up to 8 commands chase the remainder by the unit's under-reading count, so the tip ends behind where it started; if the count never reaches zero the message says it "may still be in the hub" and the attempt ends.
- message: "... only N mm came back (short), so it may still be in the hub; inspect the hub. ..."
- should: use the same rule as `select._load_pull_back` (stop at 95 % of the fed length, accept within 10 mm, never chase). This is the counter-example in the brief; the fix was applied to one of two callers.
- risk of changing: low, it reduces reverse motion.

### adaptive_flow.py:433 "could not be pulled all the way back out of the hub"
- class: SOFTEN
- trigger: after a contact, the retreat's measured travel is less than fed length + `hub_spring_mm`; a second retract of the difference plus another spring length is issued, and `actual + extra < required` (no tolerance) fails.
- today: reason; attempt ends; pause after retries. The second retract also over-pulls by design.
- message: "<u>:<n> could not be pulled all the way back out of the hub (N of N mm); inspect the hub before anything else moves"
- should: accept within the 10 mm motion tolerance, stop on no progress only, and do not add a second spring length; one retreat of fed + spring is the hub-jam rule.
- risk of changing: medium, the retreat is what keeps two filaments apart in the hub; the tolerance must stay small against `hub_spring_mm` (30).

### adaptive_flow.py:447 feed stalled, terminal exits
- class: KEEP
- trigger: contact after the retreats and occupant extensions are used up (:447, :462-467, :472).
- today: reason; attempt ends with the target already pulled back; outer loop retries to `load_attempts`; pause; RESUME retries.
- message: "source is not advancing to the inlet; inspect spool and filament path" / "<target> stalled after <occupant> used its saved hub clearance and N longer retracts; target pulled back; inspect the spool and paths, then RESUME" / "adaptive retry limit reached; ..." / "adaptive attempt budget exhausted; inspect the filament paths"
- should: stay: this is "stop on no progress, then pause" (rules 2 and 3).
- risk of changing: low.

### adaptive_flow.py:474 occupant extension has no physical limit (missing limit)
- class: UNSURE
- trigger: each failed arrival or stall pulls the occupant back another `clearance_extension_mm` (100): up to `load_retries` (4) times on the stall path and up to `adaptive_corrections` (30) on the no-arrival path (:350-358), bounded only by the 3000 mm budget.
- today: nothing refuses; the occupant can be drawn back far past the hub.
- message: none
- should: cap total extension at the distance from the hub back to the ACE less a margin. I need the tube length between ACE and hub on this printer to say whether 400 mm, or 3000 mm, can eject the occupant. The slot-empty flag fires only after it has left.
- risk of changing: low, adding a cap only reduces motion.

### edge_feed.py:55 `MotionProgress` stop after five no-progress moves
- class: KEEP
- trigger: five consecutive commands each observed under min(5 mm, 10 %).
- today: NO_PROGRESS; feeds treat it as contact (retreat and retry); unload retries with a re-seat.
- message: "<src>: 5 consecutive no-progress moves; observed N / target N mm, commanded N mm; inspect spool/rewind or filament path; ..."
- should: stay: this is the "no progress" stop of rule 3.
- risk of changing: low.

### edge_feed.py:58 `MotionProgress` on retracts: catch-ups chase the count, single-command callers fail the 10 mm band
- class: SOFTEN
- trigger: a retract's observed total is more than 10 mm short of the target (`tolerance` :45-49). With catch-ups allowed, further retracts are issued up to twice the target (:39). With `command_limit=1` (unload_only.py:178, adaptive.py:410) `next_mm` returns 0 and the caller gets a refusal.
- today: with catch-ups: an encoder that under-reads reverse travel (the docstring says about 5 %) makes every long retract pull that much extra; adaptive_flow retreats (:407, :426) do this on every contact, so the incoming filament creeps back toward the ACE. With one command: BUDGET_EXHAUSTED "catch-up budget exhausted"; `_retract_to_unit` stops its walk-back after the first 300 mm step that reads under 290; `ace_retract` aborts and reports failure after a completed move.
- message: "<src>: catch-up budget exhausted; observed N / target N mm, commanded N mm; ..." / "retract to the ACE stopped after N mm: ..."
- should: for retracts, never command more in total than the target (commanded, not observed, is the ceiling) and treat a completed single command as done. Catch-ups belong to feeds, where the head sensor is the stop.
- risk of changing: medium, unload clearance currently relies on catch-ups to reach its saved distance; ending a little short there must be acceptable (the next load's contact handling covers it).

### edge_feed.py:225 feed plan arguments invalid
- class: KEEP
- trigger: total/tail lengths not whole or inconsistent (configuration `feed_to_sensor_mm`/`feed_retry_mm`).
- today: INTERNAL_ERROR; feed ends.
- message: "feed_retry_mm must be zero or a whole number less than feed_to_sensor_mm"
- should: stay as configuration validation (better done once at config load).
- risk of changing: low.

### edge_feed.py:241 feed absolute deadline
- class: KEEP
- trigger: the feed's own timeout passed. Capture twin at :478-480.
- today: DEADLINE_EXPIRED; attempt ends; outer loop retries.
- message: "edge feed absolute deadline expired" / "capture absolute deadline expired"
- should: stay: bounds a feed command that never reports back.
- risk of changing: low.

### edge_feed.py:246 unit fault or slot motion error during a feed
- class: KEEP
- trigger: `snapshot().fault` set, or the slot's motion state is "error" (:263); MOTION_FAULT for the chunk (:374).
- today: DEVICE_ERROR; attempt ends; outer loop pulls back and retries; pause.
- message: "unit fault: <f> (ACE <u> reported it during the feed to <h> after ...; possible causes: ...)" / "source slot reports a motion fault (...)"
- should: stay (see adaptive.py:61 for clearing the error in place before the retry).
- risk of changing: low.

### edge_feed.py:431 arrival edge seen, sensor clear after the stop
- class: SOFTEN
- trigger: the chunk was ended by the sensor's present event, and the read after the confirmed stop is clear.
- today: INSPECT; feed ends; attempt fails.
- message: "inlet edge no longer reads present after stop: head sensor reading unstable on <h> (arrival edge seen, then clear after the stop, ...)"
- should: treat as "not there yet" and feed the next chunk, exactly as the assist probe now does (adaptive.py:277-289, changed after this paused a print on 2026-09-28).
- risk of changing: low.

### edge_feed.py:435 feed stalled or envelope spent
- class: KEEP
- trigger: five no-progress chunks (contact), commands spent (:438), or the envelope fed with no arrival (:440).
- today: shortfall classes; callers retreat, push again or pull back and retry.
- message: "... 5 consecutive no-progress moves ..." / "edge feed ended before the inlet sensor saw filament; distance budget exhausted; filament did not reach the head sensor on <h> after N mm without resistance: check the route/tube or the head sensor"
- should: stay.
- risk of changing: low.

### edge_feed.py:444 exception inside the feed
- class: KEEP
- trigger: any exception while submitting or waiting.
- today: INTERNAL_ERROR (+POSSIBLY_EXECUTED); returned as a failed feed, not raised.
- message: "edge feed exception: <exc>"
- should: stay: this is the right shape (a failure the retry loop can handle, nothing reaches the console as an error).
- risk of changing: low.

### edge_feed.py:472 capture feed: abort, session, fault and stop lumped into one refusal
- class: SOFTEN
- trigger: any of abort, disconnect, new session, unit fault, identity change or an unresolved stop before a capture command.
- today: capture fails; the stage is retryable, so the outer loop runs a full heated unload and tries again.
- message: "capture aborted or unit/session/stop state changed"
- should: split it: abort stops; an unresolved stop gets one re-confirmation (see recovery.py:65); a fault gets an error clear. The message should say which one fired.
- risk of changing: low.

### unload.py:17 unload retries only NO_PROGRESS and NOT_SUBMITTED
- class: SOFTEN
- trigger: any unload failure with another class (POSSIBLY_EXECUTED, DEVICE_ERROR, BUDGET_EXHAUSTED, INSPECT, SENSOR_UNREADABLE, TARGET_ACTION_FAILED, untyped = INTERNAL_ERROR at :355-357). `select._unload_retryable` and the loops at unload_only.py:123 and select.py:1369 also skip a non-adaptive clearance stall.
- today: straight to `_pause` + `_fail` with no retry. The comment says "until track 3 can bound it".
- message: (the step's reason)
- should: rule 2: after a confirmed stop, retry from where the filament is (re-seat to the sensor if it reads present, clearance-only if it reads clear), up to `unload_retries`, then pause. Exclude only operator abort, unconfirmed stop and slot-empty.
- risk of changing: medium, a retry must start from a sensor reading, never from an assumed position.

### unload.py:60 path_clear_mm must be measured
- class: SOFTEN
- trigger: a non-adaptive unload with no `[openace_path]` value and no learned length passed in. select.py:691 and unload_only.py:53 do not pass the learned length; only `_pull_back_for_retry` does.
- today: preflight refusal: the selection or OPENACE_UNLOAD ends before moving, with no pause recorded; inside a retry it ends the retry and pauses.
- message: "[openace_path <u>:<n>] path_clear_mm must be measured (1..5000)"
- should: never a refusal. Use the learned length, else the configured `retract_mm`, else do the sensor-bounded reverse and skip the long clearance (distance 0, as adaptive mode already allows). The head sensor, not a measured number, is what makes the unload safe.
- risk of changing: medium, a clearance that is too short leaves the old filament in the hub for the next load to meet.

### unload.py:63 printer unload recipe preflight
- class: UNSURE
- trigger: the adapter has no `auto_unload_recipe`, returns errors, or its remainders are not finite 1..200 mm (:63-75).
- today: preflight refusal as above.
- message: "printer adapter has no qualified automatic unload recipe" / "automatic reverse envelope must be finite and 1..200 mm before tip shaping" / "automatic reverse recipe has no class envelopes"
- should: the adapter's own errors are outside these files; I could not tell which of them are real printer facts and which are leftovers of the qualification scheme.
- risk of changing: medium.

### unload.py:145 unload head is no longer parked
- class: REMOVE
- trigger: `at_park` missing or the gcode position is more than 0.5 mm from the park target, checked by `_auto_guard` before and after every step: tip shaping, each extruder reverse, each ACE reverse and every hub-clearance retract (:371, :502, :514, :521, :642, :652, :709, :722, :728, :755, :772, :267, :193). No `_feed_at` exemption exists here.
- today: TARGET_ACTION_FAILED; not retryable; pause. The vendor tip-shaping macro and the purge both move the head (select.py:1605 re-parks before a retry for this reason).
- message: "unload head is no longer parked: gcode position X.. Y.. is N mm from the park target ..." / "printer cannot verify purge position"
- should: delete from the guard. Reverse moves do not extrude, and ACE retracts move filament in a tube; where the head sits protects nothing. If the tip-shaping macro needs a position, the park action before it provides one.
- risk of changing: low.

### unload.py:151 head sensor reads present during the hub clearance
- class: KEEP
- trigger: `require_clear=True` and the sensor reads present before or after a clearance retract; also the clearance-only retry at :378.
- today: INSPECT; pause.
- message: "qualified inlet is unavailable or no longer clear" / "inlet reads present again after the clearance stalled; assess the path manually (...)"
- should: stay as a stop for the long retract: filament at the sensor is still in the extruder's grip and the ACE would grind against it. The better response at :378 is to fall back to the normal reverse (retry with re-seat) and not end, see unload.py:17.
- risk of changing: medium.

### unload.py:156 heater not at the frozen reverse temperature
- class: KEEP
- trigger: `temp_observed_ready` false before an extruder reverse.
- today: TARGET_ACTION_FAILED; pause.
- message: (adapter text)
- should: stay: a cold extruder reverse strips or jams the filament.
- risk of changing: high.

### unload.py:256 clearance deadline checked around a completed retract
- class: REMOVE
- trigger: the clock passed the clearance deadline after the retract finished (:256 before its stop confirmation, :264 after it, :655 after the whole clearance).
- today: BUDGET_EXHAUSTED; the move's travel is not read or credited (:264 returns before the telemetry); not retryable; pause. At :256 it returns without confirming the stop at all.
- message: "clearance deadline exhausted before stop confirmation" / "clearance stop exceeded deadline" / "clearance deadline exhausted during final verification"
- should: delete. The work is done; failing it afterwards protects nothing and loses the measurement. The non-adaptive deadline is `retract_timeout_s` = 60 s for the whole clearance.
- risk of changing: low.

### unload.py:338 extruder reverse failed
- class: SOFTEN
- trigger: the printer's retract action returned not-ok (rejected, timed out or failed). Also raises at :334-337 after `_hold_extruder`.
- today: TARGET_ACTION_FAILED; not retryable ("Track 1 adds no retries"); pause; a motion hold if the barrier did not complete.
- message: "extruder reverse failed: <reason>"
- should: when nothing was submitted (`before_motion`), retry it; otherwise pause as now.
- risk of changing: low.

### unload.py:385 unload refused because the head sensor reads clear
- class: SOFTEN
- trigger: the record says loaded, the sensor reads clear (or unreadable) at the start of the unload.
- today: INSPECT / SENSOR_UNREADABLE; not retryable; pause. After RESUME, `recover()` records the head empty and the old filament stays in the tube.
- message: "automatic unload requires inlet present before tip shaping; assess unknown path manually"
- should: on a clear reading, bring the filament back to the sensor first (`_reseat_stranded` already does this for an interrupted change) and then unload; a full-length retract without the sensor is what rule 6 forbids, so re-seating is the allowed route.
- risk of changing: medium.

### unload.py:391 feed assist not confirmed off before the unload
- class: KEEP
- trigger: the assist stop before tip shaping did not confirm; also :550 and :743 after the reverse.
- today: STOP_UNCONFIRMED; pause; unit hold.
- message: "feed assist could not be confirmed off before unload; run OPENACE_RECOVER" / "rollback assist stop unconfirmed after the reverse; recovery required"
- should: stay: assist pushing while the extruder pulls back popped the head's intake fitting off (2026-09-20).
- risk of changing: high.

### unload.py:444 no frozen reverse temperature for a retry
- class: SOFTEN
- trigger: `retry=True` but the first attempt never stored `reverse_target`.
- today: TARGET_ACTION_FAILED; pause.
- message: "no frozen reverse temperature for the unload retry"
- should: fall back to the filament's unload temperature (the caller already heated to it) rather than fail on a missing internal field.
- risk of changing: low.

### unload.py:468 tip shaping failed
- class: KEEP
- trigger: the vendor tip-shaping action returned not-ok.
- today: TARGET_ACTION_FAILED; pause; motion hold when its barrier did not complete.
- message: "tip shaping failed: <reason>"
- should: stay as pause-and-resume (the macro is the printer's).
- risk of changing: low.

### unload.py:476 tip shaping result must equal the preflight recipe
- class: REMOVE
- trigger: the macro's returned `remainder` differs from the frozen recipe's value for its class, or target/remainder are not finite.
- today: TARGET_ACTION_FAILED after the tip is already shaped; not retryable; the same mismatch repeats on RESUME.
- message: "tip shaping returned invalid/unqualified reverse recipe"
- should: drop the equality test. Use the returned remainder clamped to 1..200 mm; it only bounds how far the extruder reverses, and the head sensor ends the reverse.
- risk of changing: low.

### unload.py:485 sensor read present again after its clear edge
- class: REMOVE
- trigger: a clear event was seen during tip shaping and the sensor now reads present or unreadable.
- today: INSPECT; not retryable; pause.
- message: "inlet changed back after its clear edge; assess the path manually (head sensor reading unstable ...)"
- should: delete. The reverse loop that follows runs until the sensor reads clear and is bounded by the envelope; a flicker at the switch point is its normal starting state.
- risk of changing: low.

### unload.py:507 sensor still present after 50 mm of paired reverse
- class: SOFTEN
- trigger: pairs mode: observed reverse reached `inlet_clear_limit_mm` (50) with the sensor still present.
- today: INSPECT; not retryable; pause.
- message: "<h> inlet sensor still reads present after N mm of observed paired reverse (limit N mm = 2x inlet-to-nip); sensor stuck or the filament tip sits deeper than a normal load; inspect the head before any further motion (...)"
- should: keep the stop (it prevents the long rollback against a stuck sensor, the 2026-09-19 incident) but class it NO_PROGRESS so the re-seat-and-retry loop runs before the pause, as the end-of-envelope case at :533 already does.
- risk of changing: low.

### unload.py:533 sensor still present after the whole reverse envelope
- class: KEEP
- trigger: the reverse used its envelope and the sensor is not clear.
- today: NO_PROGRESS (retried with a re-seat up to `unload_retries`, then pause) or SENSOR_UNREADABLE.
- message: "inlet did not provide a fresh clear edge within reverse envelope (N mm; head sensor on <h> reads present after ...); possible causes: ..."
- should: stay; the wording is stale (no "fresh edge" is required any more).
- risk of changing: low.

### unload.py:670 rollback-assist hooks from the tip-shaping macro
- class: UNSURE
- trigger: the macro hook runs outside an unload, or the assist cannot be armed (:670-674), or does not confirm off (:699-700).
- today: a reason string goes back to the binding (klipper/extras/openace.py:3961, :3977); I did not follow what it does with it.
- message: "no openACE unload in progress; rollback assist not armed" / "rollback assist could not be armed: <why>" / "rollback assist did not confirm off after the tip-shape pulls; the unload will stop"
- should: the first should be silent outside an unload; for the others I need the binding's handling (if it raises inside the vendor macro it can end a print).
- risk of changing: medium.

### unload.py:712 rollback assist could not start for the assisted reverse
- class: SOFTEN
- trigger: `_start_buffer(direction="rollback")` returned a reason.
- today: DEVICE_ERROR; not retryable; pause.
- message: (from `_start_buffer`, e.g. "assist start was not acknowledged; load refused")
- should: fall back to the paired 5 mm reverse for this unload, which needs no assist.
- risk of changing: medium.

### unload_only.py:27 OPENACE_UNLOAD refused while paused
- class: SOFTEN
- trigger: `self.paused` is set.
- today: refusal to the console.
- message: "openACE is paused after a failed <stage> (<reason>); run OPENACE_RECOVER CLEAR_PAUSE=1 to clear first"
- should: allow it. Unloading a head is what a person does at a pause; clearing the pause first throws away what RESUME would retry.
- risk of changing: medium, RESUME must re-read the head afterwards (it does, through `recover()`).

### unload_only.py:30 OPENACE_UNLOAD refused for an unresolved stop on any unit
- class: SOFTEN
- trigger: any configured unit has a stop obligation, including units this head does not use.
- today: refusal to the console.
- message: "unit <u> has an unresolved stop ...; run OPENACE_RECOVER"
- should: check only the head's own unit, after one re-confirmation (recovery.py:65).
- risk of changing: low.

### unload_only.py:33 unknown head, hand-loaded head, busy resources
- class: KEEP
- trigger: bad HEAD argument (:33), filament loaded by hand (:40), another operation holds the head or unit (:69).
- today: refusal to the console.
- message: "unknown head <h>" / "head <h> holds filament that was loaded by hand, which openACE cannot unload; ..." / "resources busy: [...]"
- should: stay: command validation.
- risk of changing: low.

### unload_only.py:43 head's load is not a verified ACE load
- class: KEEP
- trigger: the record is unknown, unverified or has no source.
- today: refusal to the console.
- message: "head <h> loaded state is not a verified ACE load; run OPENACE_RECOVER HEAD=<h>"
- should: stay: the unload has to know which slot to retract; the wrong one is pulled out of the ACE.
- risk of changing: high.

### unload_only.py:48 no unload temperature
- class: KEEP
- trigger: the loaded filament's identity has no nozzle temperature.
- today: refusal to the console.
- message: "no unload temperature for head <h>: set the filament identity (OPENACE_SET_FILAMENT)"
- should: stay: tip shaping and the extruder reverse need a hot nozzle.
- risk of changing: medium.

### unload_only.py:81 heat, select, park and quiet-sensor steps
- class: UNSURE
- trigger: `set_temp` rejected (:83), head selection or mount failed (:91, :98), in-transit record could not be saved (:101), park failed (:109), the runout sensor could not be quieted (:110-112), heat timeout (:118).
- today: `_fail` with no pause (operator command, console result).
- message: "set_temp rejected: ..." / "head <h> selection failed" / "could not record the unload on disk before moving filament; fix persistence (save_variables) and retry" / "park did not complete" / "could not quiet the runout sensor of head <h>: ..." / "head <h> did not reach unload temperature N"
- should: most are real. I could not tell whether a failed quiet-sensor step and the disk-record precondition protect anything for a manual unload outside a print; both look like candidates to log and continue.
- risk of changing: medium.

### unload_only.py:148 retract-to-unit left an unresolved stop
- class: KEEP
- trigger: after the head is empty, the walk-back to the ACE left a stop unconfirmed.
- today: reported as a failure so reservations stay held.
- message: "ACE stop unconfirmed after the retract to the unit"
- should: stay (subject to the softening at adaptive.py:471).
- risk of changing: low.

### assist.py:101 assist fault marks the head unknown
- class: SOFTEN
- trigger: `_buffer_fault` without `preserve_load`: assist MOTION_FAULT (:182), slot lost filament mid-change (:172), assist start not acknowledged (:239) or raised (:237), unconfirmed stop on shutdown or cleanup (:335, :342, :354, :372), unconfirmed assist-off after a purge (:439, :447).
- today: head record becomes `unknown`, the assist owner is held with the unit unresolved, a running operation on that head is aborted, the pause callback fires. On RESUME, `recover()` finds "present, unknown" and ends at recovery.py:551 asking for a typed CONFIRM; the print stays paused until then.
- message: "assist start was not acknowledged; load refused" / "<fault reason>" and later "head <h>: filament present but source unverified; candidates [...]. Confirm with one of: ..."
- should: pause, yes; erase the record, no. None of these events changes which filament is in the head. Keep the source as it was (as the lost-link case already does at :113-118) and let the head sensor say whether it is still there. A missing start ACK should first be answered with a confirmed stop and one restart.
- risk of changing: medium, the unconfirmed assist stop itself must stay critical (assist feeds without bound).

### assist.py:305 operator assist-off refused while an operation runs
- class: SOFTEN
- trigger: OPENACE assist-off for a head while any workflow, trial or selection preparation is active; or no owner but some stop unresolved (:309).
- today: refusal string to the console (klipper/extras/openace.py:4544).
- message: "an operation or qualification trial is in progress; use its stop/abort path" / "assist is not owned, but a stop remains unresolved; run OPENACE_RECOVER"
- should: rule 7. Treat it as a stop: request the abort of the running operation for that head, and with no owner simply send the assist-off to the head's slot. A stop is always safe to send.
- risk of changing: low.

### assist.py:385 purge-with-assist refused
- class: SOFTEN
- trigger: `run_with_assist` (wraps the vendor purge/extrude macro): unresolved stop on the unit, unit not connected, an existing owner that is not the enabled feed owner of this destination in this session, or resources busy (:385-410); assist start failed (:416-419).
- today: returns a reason before the macro runs; the binding (openace.py:2691) decides.
- message: "unit <u> has an unresolved stop; run OPENACE_RECOVER" / "assist owner on <h> is <state> (...); run OPENACE_RECOVER" / "resources busy: [...]" / "feed assist could not be started: ..."
- should: for the first two, re-confirm the stop or stop the stale owner and start a fresh assist, then run the macro. Not connected and busy stay.
- risk of changing: medium.

### assist.py:462 buffer reconciliation at a new unit session
- class: SOFTEN
- trigger: after every unit reconnect, an assist-off is sent to every slot and all must confirm; one unconfirmed fails (:465-476). Reached from `_prepare_buffer_selection` :491 and `recover()` (recovery.py:321).
- today: a held "buffer-reconcile" operation; selection refused; `recover()` reports not ok, so RESUME stays paused.
- message: "could not reconcile buffer assist; run OPENACE_RECOVER" / "unit <u>: buffer assist reconciliation failed"
- should: retry the unconfirmed slots a few times, and accept a slot that reads idle with no owner. This is a proof-of-state step at a session boundary.
- risk of changing: medium.

### assist.py:484 selection refused because some assist owner is not enabled
- class: SOFTEN
- trigger: any head's assist owner is in a state other than enabled when a selection for any head is prepared.
- today: preflight refusal.
- message: "assist stop unresolved; run OPENACE_RECOVER"
- should: try the confirmed stop for that owner first (the next lines already do this for enabled owners) and refuse only if it fails.
- risk of changing: low.

### assist.py:488 previous head's assist did not stop
- class: KEEP
- trigger: the confirmed stop of another head's assist failed while preparing a selection.
- today: preflight refusal; owner held.
- message: "could not confirm previous head assist stopped"
- should: stay: an assist left running on a head that no longer pulls feeds filament without bound.
- risk of changing: high.

### assist.py:510 FORGET and EMPTY head commands
- class: KEEP
- trigger: unknown head, an operation in progress, EMPTY=1 on a head that holds an ACE load (:533-538), sensor reads filament (:541) or cannot be read (:543).
- today: refusal to the console.
- message: "head <h> is not configured" / "an operation or qualification trial is in progress" / "head <h> does not hold hand-loaded filament; EMPTY=1 only clears a hand load (...)" / "head <h>: the sensor still sees filament; pull it out first" / "head <h>: its sensor cannot be read right now; check it and try again"
- should: stay: command validation; erasing an ACE load on someone's word lets another source feed into an occupied head.
- risk of changing: medium.

### recovery.py:217 unexpected-motion event marks every head of the unit unknown
- class: SOFTEN
- trigger: the driver reports MOTION_FAULT with `unexpected_motion` for a slot.
- today: a held synthetic operation with the unit unresolved, `mark_unit_unknown` for all heads fed by that unit, `request_abort` of whatever is running, pause callback.
- message: (driver reason); later "head <h>: filament present but source unverified; ..."
- should: stop and pause as now, but leave the head records alone; each head's sensor says whether its filament is still there (rule 4). I did not check what makes the driver raise this (a spool being inserted starts the ACE's own motion); if that can, it must not abort a running print's operation.
- risk of changing: medium.

### recovery.py:253 slot removed during an operation
- class: KEEP
- trigger: SLOT_REMOVED for a slot an open operation tracks (not an assist owner, not a synthetic hold).
- today: `abort(op, ...)` immediately; the workflow sees the closed operation and ends through its pause path.
- message: "slot <u>:<n> removed mid-operation"
- should: stay: this is the slot-empty flag stopping a retract (rule 6).
- risk of changing: high.

### recovery.py:303 recover(): error not cleared, stop not confirmed, unit disconnected, motion not verified
- class: KEEP
- trigger: `recover_error` failed (:303-311), a pending unit is disconnected (:332), a slot stop did not confirm (:351), the motion barrier still fails or cannot be verified (:362-375).
- today: `report.ok = False`; RESUME prints "recovery incomplete; the print stays paused".
- message: "<u>:<n> error could not be cleared (...); power-cycle the unit (...)" / "unit <u> disconnected; stop unconfirmed — reconnect and rerun OPENACE_RECOVER" / "unit <u>: could not confirm stop" / "<op>: the printer cannot verify that motion stopped (...); restart Klipper before printing"
- should: stay: these are real "may still be moving" conditions and the outcome is pause, not cancel. One change: scope the verdict to the units and head the resuming job uses; today a pending stop on an unrelated unit keeps the print paused.
- risk of changing: medium.

### recovery.py:402 "a new recovery obligation arrived; rerun OPENACE_RECOVER"
- class: SOFTEN
- trigger: an obligation remains after the pass although nothing else failed.
- today: `report.ok = False`; RESUME stays paused; the operator must repeat the command.
- message: "a new recovery obligation arrived while recovery was running; rerun OPENACE_RECOVER"
- should: run the pass again itself (two or three times) before reporting.
- risk of changing: low.

### recovery.py:417 confirmation command validation
- class: KEEP
- trigger: CONFIRM for a destination that is not this head's (:417, :441), the sensor reads clear (:462), or the sensor is configured but unreadable (:430).
- today: `report.ok = False` with a question.
- message: "<d> is not a destination of <h>" / "head <h>: sensor shows no filament; confirmation of <d> rejected" / "head <h>: confirmation of <d> rejected -- ..."
- should: stay: typed-command validation, and it trusts the sensor.
- risk of changing: low.

### recovery.py:446 confirmation refused for unit state
- class: SOFTEN
- trigger: CONFIRM names a slot whose unit is disconnected or has an unresolved stop, or whose slot does not read present (:451).
- today: `report.ok = False`.
- message: "<d>: unit <u> is disconnected or has an unresolved stop; cannot confirm" / "slot <u>:<n> is empty (the unit reports no filament)"
- should: a confirmation records which filament is in the head and moves nothing; unit state should not block it. A slot that reads empty with filament at the head is the spool's tail (`_on_tail`, assist.py:37) and is a valid thing to confirm.
- risk of changing: low.

### recovery.py:477 head not assessed because its unit is disconnected
- class: SOFTEN
- trigger: the head's recorded source unit is not connected.
- today: `report.ok = False`.
- message: "head <h>: unit <u> disconnected; cannot verify"
- should: assess the head by its own sensor; the unit's link says nothing about what is in the head.
- risk of changing: low.

### recovery.py:489 verified load demoted because the sensor was unreadable at RECOVER
- class: SOFTEN
- trigger: a verified load and one `read_presence` that returns `None`.
- today: the record is demoted (`mark_continuity_unestablished`), `report.ok = False`, the operator must CONFIRM.
- message: "head <h>: recorded as loaded from <d> but its sensor is unreadable -- nothing confirms the load; the record is kept as history. ..."
- should: report and stay paused, but leave the record verified and read again; one unreadable sample is not evidence that the load changed.
- risk of changing: low.

### recovery.py:498 record and sensor disagree; unknown head with filament
- class: KEEP
- trigger: recorded empty but the sensor reads filament (:498-507), or filament present with no usable record (:551-556).
- today: `report.ok = False`; the operator must name the source, empty the head or FORGET.
- message: "head <h>: recorded as empty but its sensor reads filament -- the record and the sensor contradict each other. ..." / "head <h>: filament present but source unverified; candidates [...]. Confirm with one of: ..."
- should: stay: the source decides which slot a later unload retracts. Most arrivals at this branch are caused upstream by records erased without need (assist.py:101, recovery.py:217); fix those first.
- risk of changing: high.

### operations.py:71 exceptions raised into a workflow
- class: UNSURE
- trigger: internal invariants: `Operation._record` on a removed record (:71), `open` on an existing id (:138), `open_stage` (:164, :167), `restore_lease` (:735); and re-raises in my files at unload.py:99, :337, :462, assist.py:238, :289-292, unload_only.py:158-164.
- today: the exception leaves the coordinator after `cleanup_exception` aborts the operation.
- message: "operation <op> is no longer active" / "assist lease transfer must be atomic" / the original exception
- should: I did not follow the binding to see whether an exception from a T command ends the print. If it does, these should become a failure plus pause (rule 1), as `edge_feed` does at :444.
- risk of changing: medium.

### operations.py:141 reservation busy
- class: KEEP
- trigger: `open()` cannot acquire the head, `printer:motion` or unit keys. Surfaces at adaptive.py:399, unload_only.py:69, assist.py:405-410, :482.
- today: the command is refused before anything moves.
- message: "resources busy: [...]" / "unit/slot is reserved"
- should: stay: two operations moving the same unit or head at once.
- risk of changing: high.

### operations.py:625 abort converted to a hold while a stop or barrier is unresolved
- class: KEEP
- trigger: an operation finishes with unresolved units or a motion hold.
- today: its reservations stay held until `recover()` confirms; RESUME runs that.
- message: (the abort reason)
- should: stay, with the softening at recovery.py:65 and adaptive.py:471 so fewer holds are created.
- risk of changing: medium.

### motion_executor.py:266 heater readiness band
- class: SOFTEN
- trigger: temperature not within `ready_band_c` (2.0 °C) of the target by the heat timeout; overshoot up to +6 °C and "still cooling toward a lower target" are already accepted (:305-335).
- today: not ok; callers call `_fail("unload", ...)` (select.py:1359, unload_only.py:118) or `_LoadFailure("heat", ...)` (select.py:1713). "heat" is not a retryable stage and carries no pause flag, so a first-attempt heat timeout ends the selection without `_pause`.
- message: "head <h> did not reach unload temperature N" / "head <h> did not reach N before purge"
- should: keep a lower limit (cold extrusion is real harm) but accept anything from a few degrees under the target upward, and make a heat timeout a pause that RESUME retries.
- risk of changing: medium, the lower limit must stay above the material's safe extrusion temperature.

### motion_executor.py:482 unconfirmed stop latches the unit
- class: KEEP
- trigger: a stop and its one retry did not confirm, or the unit is disconnected.
- today: `mark_stop_pending` creates the unit hold.
- message: "unit disconnected or session changed" / "stop unconfirmed"
- should: stay for stops of moves that may still be running and for assist; see adaptive.py:471 for finished finite moves.
- risk of changing: high.

### load_verification.py:115 purge verification verdict
- class: KEEP
- trigger: the ACE's counted movement during the purge is below `fraction` × extruded length.
- today: this file only returns a verdict (`failed`/`unverified`/`unsupported`); it refuses nothing. `select._purge_starved` turns `failed` into a retryable "finish_load" failure with its own allowances.
- message: "ACE movement was below the verification threshold"
- should: stay: catches filament that is not being pulled through before the print continues on air.
- risk of changing: low.

### typed_failure.py:62 untyped reason treated as an internal error
- class: SOFTEN
- trigger: any plain-string reason (`classes_of` → INTERNAL_ERROR). Many reasons in adaptive.py and adaptive_flow.py are plain strings ("assist stop unconfirmed", "adaptive attempt budget exhausted", "wrong telemetry direction", ...).
- today: never a shortfall and never retryable on the unload side (unload.py:355-357), so a string returned by a lower layer ends the unload in a pause with no retry.
- message: (the string)
- should: type the remaining plain strings at their source so the retry decision sees what happened; "fail closed" on text turns ordinary conditions into terminal ones.
- risk of changing: low.
