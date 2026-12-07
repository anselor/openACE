# UX-07: a Pause or Stop during tip shaping stops after the tip, before the pull-back

Status: rev 2, after the review of rev 1 (cd5e747, REVISE, five findings; each is marked **[R1]** to
**[R5]** below). Owner decision 2026-12-07. Base: `wip/purge03` d846296.

## The rule

A Pause or a Stop pressed while a filament change is **shaping the tip** of the outgoing filament
lets the tip finish. The change then stops **without starting the pull-back**: the filament stays in
the head with its shaped tip, and the print pauses. Resume does the pull-back and the rest of the change.

These rules do not change:

- A Pause or a Stop pressed during a pull-back that is already running still lets that pull-back finish
  (S2-11, owner 2026-11-29).
- A Pause during the feed is immediate, as before (it takes about 6 s).
- Anywhere else in a change (position, heating, the feed, capture, purge), and in every other
  operation, the stop is immediate.
- A request without an intent (no `intent`, and no `finish_unload` on the unscoped webhook) is
  immediate.
- A second request for the same operation while one is being held is immediate.

## Why it behaves the way it does today

Hardware, int-13 d846296, 2026-12-07 00:00, Head 4, B1 to A3 during a print. The Pause was sent on
`openace/abort` with `intent: "pause"`, 5 s into "Shaping the tip". The webhook answered
`deferred: true`. Shaping went on for about 45 s, then "Pulling B1 back to ACE B" ran for about 40 s,
and the print paused 87 s after the press.

The code that causes this:

- `stop_operation` (`klipper/extras/openace.py`, near line 7256) maps `intent` "pause" and "stop" to
  `abort_operation(..., finish_unload=True)`. That calls `coordinator.request_stop`
  (`openace/coordinator/select.py`, near line 3245), which holds the stop whenever `_stop_window` is set.
- The selection opens that window, `self._stop_window = op` (`select.py`, near line 1939), just
  before `_unload_and_withdraw`. That call runs tip shaping, the reverse, any RB-25 staging and the
  clearance retract (`slot_distances.py:1277`, `unload.py` `_automatic_unload_steps`). The held stop
  is only taken at `select.py`, near line 1974, after all of that has finished. **So the window that
  was meant for the pull-back also covers tip shaping.** A stop pressed while the tip is being shaped
  waits for the tip, then for the whole pull-back.

## The change

There are two windows where there is now one. The stop is taken at the line between them.

1. **The tip window** opens with the selection's unload window (`select.py`, near line 1939) only
   when that unload will shape a tip: a first attempt with no valid remembered tip (see "Tip memory"
   below). The coordinator marks it with `_tip_window = op`, which is a flag separate from
   `_stop_window`. Only the selection's own main unload sets it. `unload_only.py`, the feed-retry
   pull-back (`_pull_back_for_retry`), the RB-25 `_clear_path_for` window and the RB-26 hub-check
   window never set it, so a held stop in those places behaves exactly as it does today.
   **[R4]** When the tip window opens, the progress step becomes `tip_shape` at once, before the
   guards and the assist-off that come before the first segment. A stop held at any moment of the tip
   window is therefore worded "Stopping after the tip".
2. **Held stop during the tip heat or cool [R1].** `_tip_heat` passes
   `abort_check = aborting(op) or tip_hold(op)` to `heat_and_settle`, where `tip_hold(op)` is true
   while a stop is held for `op` and the tip window is open. The heat (or the cool, when the head is
   hotter than the tip temperature) ends at the next poll, and does not wait out the timeout. The
   same check is made once before the first segment, which covers a stop that lands after the heat
   has settled but before segment 0. In both cases the held stop is taken there, and the unload
   returns a **stopped before the tip** outcome: nothing is shaped, the filament has not moved, and
   `_tip_shaped` is not written. The rollback assist is not armed yet. The tip state, if it was
   saved, is restored by the usual `finally`.
3. **The checkpoint after the tip.** `run_tip_shape` has succeeded and `_tip_shaped[head]` has been
   recorded (`unload.py`, near line 555). Before the reverse is sent:
   - **[R2] First, a rejected edge stop is a fault.** A tip pull can clear the inlet, and
     `clear_edge` then sends the ACE an immediate stop. If that stop was rejected or raised,
     `edge_stop["error"]` is set and `_mark_stop_pending` has recorded an unresolved stop. The
     checkpoint returns that as `STOP_UNCONFIRMED`, the same failure the post-reverse check returns
     today. It is a real fault, so the held stop's wording is withdrawn (the S2-11 rule for a
     pull-back that fails on its own), and the attention reports it, because Resume would otherwise
     be refused for an unresolved stop with no word why.
   - Otherwise, if a stop is held for this operation, it is taken, and the unload returns a
     **stopped after the tip** outcome.
   - Either way the tip window closes there (`_tip_window = None`). From this point a newly arriving
     stop is a pull-back stop.
4. **The two stopped outcomes** are one `UnloadFailure` subclass, `StoppedAtTip(reason, shaped)`,
   with class `OPERATOR_ABORT`. The selection checks for it first, straight after
   `_unload_and_withdraw` returns, before the retry loop, the retained-filament settle and the
   `stop_after_unload` decision. It is not retryable, it is not settled as retained, it does not
   withdraw the stop wording, and it is not an unload failure. **[R4]** `_automatic_unload` does not
   write its classes into `unload_status["failure_classes"]`, and does not set
   `unload_status["reason"]`.
5. **The pull-back window** is the rest of the same unload (reverse, staging, clearance), as now. A
   stop that first arrives here is held until that pull-back ends, exactly as S2-11 says.

A retry that already has a valid remembered tip (`retry=True`, or the `_tip_shaped` pick-up in
`_automatic_unload`) shapes no tip. It has no tip window, and its whole unload is pull-back.

Once a segment has started, every segment runs to the end. A partly shaped tip is the one outcome that
wastes filament, because a tip that is not recorded as shaped is shaped again from the start.

### Tip memory [R3]

Today `_tip_shaped[head] = (source, reverse target)` is cleared only by an `OPENACE_JOG` push
(`openace.py`, near line 4384). A START_PRINT prime line, a console `G1 E`, or the screen's Extrude
all push the strand back down without clearing it, and the next change on that head would then skip
shaping a tip that is no longer there. Rev 2 does three things:

- **It saves the extruder position with the memory.** The record becomes `(source, reverse target,
  e_after)`, where `e_after` is `_extruder_position(head)` read just after the tip shape. On the
  ZR-Ultra that is `motion_report.live_position[3]` while the head is active. That is the
  toolhead's E, which `G92` does not move, and which Klipper carries for each extruder across tool
  changes.
- **The pick-up checks it.** The memory is used only if the source matches, both positions are
  readable, and the head's E now is no more than `TIP_MEMORY_FORWARD_MM` (1.0 mm) forward of
  `e_after`. Backward motion (a retract, an earlier part of the reverse) keeps it valid, because the
  tip stays shaped and is only further from the melt zone. Anything else drops the memory and the tip
  is shaped again. A target that cannot report the position therefore always reshapes. That costs a
  few mm of filament and never skips a tip that is needed.
- **It is cleared at the job boundary:** `clear_job`, and `set_job` with a different job. The same
  job is kept, so a Pause and Resume inside one print keeps it, and so does an RB-14 hold, which
  never changes the job.

The `OPENACE_JOG` clear stays.

## What is left behind when the change stops after the tip

- **Head.** It still holds the outgoing filament (B1), with a shaped tip, above the melt zone. That is
  where tip shaping leaves it before every pull-back. The rollback assist that tip shaping arms has
  been switched off (the `finally` in `run_tip_shape`). The tip state has been restored
  (`restore_tip_state`).
- **Head record.** It is still in transit with the outgoing source, B1: the
  `mark_in_transit(..., outgoing=True)` written before the unload moved anything. It is NOT changed
  to empty, which the pull-back stop does. That is the only record that matches the filament.
  `_head_tool` is cleared by `abort` as on every stop. The paused record keeps `from_tool`, so a
  resumed purge uses the slicer's volume.
- **Tip memory.** `_tip_shaped[head] = (B1, reverse target, e_after)` stays. It is kept in memory
  only, as now. It is not written for a stop before the tip.
- **Slot records.** B1's slot is unchanged. Its filament is in the head and nothing about it has been
  pulled back. A3 has not moved: staging happens after the inlet clear, and the feed after the
  unload. No parked or rest record is written for either slot.
- **unload_status.** After the tip: `state: "tip_shaped"`, `phase: "clearing"`. Before the tip
  (the heat case): `state: "stopped_before_tip"`, `phase: "tip_shape"`. Both are new values, and in
  both there is no `reason` and no `failure_classes` **[R4]**. Neither is a failure.
- **Progress row.** The operation's result is `stopped`. **[R4]** The step was `tip_shape` from the
  moment the tip window opened. The `unload` phase is not marked done,
  because it did not finish. While the stop is held during the tip, `stopping` is `true`, and it is
  absent on the finished row, as now. The step stays `tip_shape`.
- **The print.** It is paused through the same `_pause(..., stopped=True)` as every other stop.

## Resume finishes the change

Resume retries the same tool, with the same outgoing source:

1. `_corroborate_persisted` reads the in-transit outgoing record against the head sensor.
   - **Sensor present** (the usual case). The head is taken as loaded with B1 and marked for recycle,
     so `old = B1` and the change unloads it.
   - **Sensor clear.** This happens when tip shaping alone carried the filament past the switch
     (seen live on 2026-11-27). The slot still grips it, so it is marked for reseat. `_reseat_stranded`
     feeds it forward to the inlet sensor only. That is a short move, and it stops at the sensor
     edge, which is well above the hot end, so it does not push the tip into the melt zone.
     `_reseat_stranded` does not clear `_tip_shaped`.
2. The unload heats to the unload temperature, as on every change.
3. `_automatic_unload` finds `_tip_shaped[head]` naming B1, sees that E has not moved forward since
   the tip, takes the frozen reverse target, and runs as a retry: **no tip shaping, only the reverse and the clearance.** No filament is wasted and
   the shaped tip is not pushed back into the hot end. That pick-up has been on the selection path
   since 2026-11-28, for a dropped link or a pause.
4. The feed of A3, the capture and the purge run as in any change.

**When the tip is shaped again.** In two cases, both harmless:

- **Klipper restarted while paused.** The memory is lost, and the tip is shaped again from the start.
  The shaping pushes the old tip back into the hot end first, which costs about the profile's net
  extrusion. That is a few mm of filament, purged with the change. A restart during a print is
  already ruled out (owner rule), so this case is rare.
- **Anything has pushed the filament forward on that head since the tip** (an `E+` jog, the
  screen's Extrude, a console `G1 E`, a prime line). The E check, or the jog's own clear, drops the
  memory, because the push undoes the shape. Shaping again is then correct, and the push itself
  already spent the filament.
- **A new job.** The memory is cleared at the job boundary.

A Resume after a stop before the tip shapes the tip normally, because nothing was shaped.

**RB-14 at start-up.** A change inside START_PRINT that is stopped at the tip ends in the RB-14 hold
with the pause wording, as any stopped start-up change does. The hold's Resume runs the same
selection again, inside the same job, so the remembered tip is picked up in the same way.

**RB-25 staging.** Staging the incoming slot (A3) at the hub runs only after the inlet clear, which
comes after the checkpoint. A stop at the tip therefore leaves A3 unstaged and unmoved, with its
records untouched, and the resumed change stages it as part of the pull-back.

**The purge.** The paused record keeps `from_tool` (`_pause`), and `resume()` puts it back as the
head's tool, so the resumed change purges the slicer's from-to volume and not a default.

## The stop lands just as shaping ends

Every decision is made on the reactor, so there is no in-between. Either `request_stop` runs while
the tip window is open, and the checkpoint takes the stop, or it runs after the checkpoint has passed,
which means it arrived during the pull-back window, and it is held until that pull-back ends. The
checkpoint and the change from the tip window to the pull-back window are one step with no yield
between them. No stop can be lost between the two windows, and none can be taken twice.

If the tip had cleared the inlet and the edge stop was rejected, the checkpoint reports that fault
first **[R2]**.

If tip shaping fails by itself while a stop is held, that is a real fault. The stop wording is
withdrawn and the attention reports the fault, which is the rule S2-11 already applies to a
pull-back that fails on its own.

## A second press

A second Pause or Stop while one is held, during the tip or the pull-back, raises the ordinary abort
at once (`request_stop` with a held stop). During the tip, that abort is seen between segments
(`_tip_stop`) and by the heat's `abort_check`. The segment that is running ends, the assist goes off,
the state is restored, and the change stops. The tip is then **partly shaped and not recorded**, so
Resume shapes it again from the start. That costs a few mm of filament, which is the price of the
immediate stop the person insisted on. The head record stays in transit with the outgoing source, as
it does after any immediate stop during the unload.

## Stop compared with Pause

They work the same way. Only the wording differs:

- Pause: "Paused during a filament change. Press Resume to finish the change and continue the print."
  This text does not change.
- Stop: "The filament change was stopped. Press Resume to continue the print."

A Stop followed by cancelling the print leaves the head loaded with the outgoing filament and a shaped
tip. **That is acceptable** (owner 2026-12-07). The head record is in transit with that source, so the
next change on that head corroborates it by the sensor and unloads it, without reshaping while the
memory lasts. An `OPENACE_UNLOAD` does the same.

## Contract and screen

- The `deferred` reply is unchanged. It is true whenever the stop is held, during the tip or the pull-back.
- `openace_progress.operation.stopping` is unchanged as a key. The status contract's sentence
  "present only while a requested stop is waiting for the pull-back to finish" becomes "...waiting
  for the tip or the pull-back to finish". The screen wording follows the row's current step: "Stopping
  after the tip" while the step is `tip_shape`, and "Stopping after the pull-back" otherwise. No new
  key is needed. **[R4]** The step is set to `tip_shape` the moment the tip window opens, so there is
  no stretch of the tip window in which the step still reads `unload`. WM+ is told about the wording
  through SendMessage.
- In `docs/contracts/openace-status-v1/README.md`, the Stop row's "Finish the pull-back first" text
  gains the tip rule, and says the head is left loaded, not empty, when the stop is taken at the tip.

## Tests

Coordinator tests are in a new `tests/coordinator/test_stop_after_tip.py`, on the shared simulator
rig. The stop is pressed from a hook on the first tip segment, on the tip heat, or on the first
reverse, and the simulator is given an `extruder_position` where the memory is involved.

1. A stop with `finish_unload` during a tip segment is held (`True`). Every segment runs. No extruder
   reverse, no ACE retract, no feed. The outcome is `stopped`, and `paused.reason` is the plain stop text.
2. The same with the pause intent: `paused.reason` is the unchanged pause text.
3. **[R1]** A stop during the tip heat: the heat's `abort_check` reads true as soon as the stop is
   held. No segment runs, `_tip_shaped` is not set, and `unload_status.state` is
   `"stopped_before_tip"`. The outcome is `stopped`.
4. The record after a stop at the tip: the head is in transit with the outgoing source,
   `_tip_shaped[head]` is set with an E position, and the slot records are unchanged.
   `unload_status.state` is `"tip_shaped"`, and there are no `failure_classes` and no `reason`
   **[R4]**. The unload phase is not done. `stopping` is absent on the finished row. Nothing is
   aborting and nothing is active.
5. **Resume finishes the change without re-shaping.** After test 1, `resume()` and select again. No tip
   segment runs, the reverse and the clearance run, the new filament is fed, and the head ends loaded
   with the new source.
6. Resume with the head sensor clear after the tip: reseat forward to the sensor, then the reverse
   only, with no tip shaping.
7. Resume after an `E+` jog: the tip is shaped again, because the memory was cleared.
8. A second request during the tip is immediate. The tip loop stops at the next segment boundary,
   `_tip_shaped` is not set, and Resume shapes again.
9. The boundary: a stop requested on the first reverse, just after the checkpoint, is held through the
   whole pull-back (S2-11). Every existing `test_stop_after_pull_back.py` test is unchanged and passes.
10. Tip shaping fails by itself while a stop is held: the fault wording, not the stop wording.
11. A retry with a valid remembered tip, and a held stop during that retry's reverse: the pull-back
    finishes. There is no tip window.
12. The standalone unload is still immediate.
13. **[R5]** Klipper layer (`tests/klipper/test_stop_after_pull_back.py`): with intent "pause" during
    the tip, the webhook replies `deferred: true` and `stopping` is published while the stop is held.
    The operation ends `stopped` with the pause text, and **no extruder reverse and no ACE retract
    were issued**.
14. **[R5a] The edge clears during the tip.** (i) The edge stop is confirmed and a stop is held:
    stopped after the tip, with no reverse or retract. (ii) The edge stop is rejected: the outcome is
    the `STOP_UNCONFIRMED` fault, the stop wording is withdrawn (`operator_stop` false), and the
    unresolved stop is reported.
15. **[R5b] RB-25 staging recipe:** a stop at the tip stages nothing (no feed of A3), and A3's slot
    and parked records are unchanged. Resume stages it and completes.
16. **[R5c] RB-14:** a stop at the tip inside START_PRINT (Klipper layer) ends in the hold with the
    pause wording. No reverse or retract runs before the hold, and the hold's Resume finishes the
    change without a second tip shape.
17. **[R5d] The purge after Resume** uses the slicer's from-to volume for `from_tool`.
18. **[R5e] A non-JOG forward extrude invalidates the memory:** the simulator's E advances by more
    than 1 mm (a `G1 E` or a prime line) between the stop and the Resume, and the tip is shaped again.
    E moving backward, or forward by less than 1 mm, keeps the memory. An unreadable position
    reshapes.
19. **Job boundary:** `clear_job`, and `set_job` with a different job, drop the memory. `set_job` with
    the same job keeps it.
20. The existing `_tip_shaped` tests in `test_unload_only.py` use the three-field record and a
    simulator position.

## Hardware check (after review and build, not part of this commit)

On the ZR-Ultra, during a print change with an outgoing ACE slot, press Pause in the first seconds
of "Shaping the tip". Expected: the tip finishes, nothing is pulled back, and the print pauses within
about the tip's remaining time. Resume: "Pulling ... back" with no second tip shaping, then the load,
and the print continues. Report the purges.
