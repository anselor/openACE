# UNLOAD-01: measure the clearing reverse, don't repeat it blind

Status: spec revision 5c (case (b) uses the largest single try; case (a) search margin; slack floor; re-check F1, F2, nits; case (a) bound corrected per the owner). The review is applied and the owner has decided OD1 and OD2 (§Owner decisions).
Nothing is built yet. Tracker: UNLOAD-01 (EP-02, R1). Base: `wip/preload` 3bf47bb.

## 1. What happened, and why the code did it

Head 4 failed to unload twice on 2026-12-05. The first failure was a B1 swap; the second was an
`OPENACE_UNLOAD` of B2. Both runs took the same path:

1. Tip shaping finished. The rollback assist it uses was switched off.
2. `_auto_assisted_reverse` (`openace/coordinator/unload.py:939`) armed rollback assist and reversed the
   extruder by the tip recipe's remainder: 35 mm, in steps of 25 + 10.
3. The head sensor still read filament, so the reverse returned `NO_PROGRESS` (`unload.py:583`).
4. The retry loop treats `NO_PROGRESS` as retryable. The loop is at `unload_only.py:153` for an unload and
   at `select.py:1811` for a swap. The re-seat does nothing while the sensor reads filament, so the same
   35 mm reverse ran four more times (`unload_retries` = `unload_attempts` − 1 = 4).
5. The last failure carries `detail={"retained": True}`, so `_is_retained` (`select.py:691`) sent it to
   the RB-28 P2 purge, `_purge_retained` (`select.py:723`). That purge pushes up to `runout_purge_mm`
   (100 mm) forward while watching for the sensor to clear.
6. The sensor never cleared, so `_retained_text` paused with "broken filament ... or faulty sensor".

The defects:

- **D1 (reporting).** `_automatic_unload_steps` replaces `unload_status` on every try (`unload.py:418`).
  `_unload_travel` (`unload.py:201`) therefore reports only the last try: "extruder 35 mm, ACE 0 mm".
- **D2 (no measurement).** In rollback assist the ACE is given no length, so "ACE 0 mm" is a commanded
  figure, not a measurement. Nothing samples the ACE encoder during the clearing reverse. As a result,
  "the filament is held" and "the filament is moving but the sensor still reads it" look the same.
- **D3 (blind repeat).** A try that moved nothing is repeated unchanged. The unload then purges forward
  into a path that has just refused to move backward.

## 2. Behaviour

### 2.1 Measure every assisted clearing reverse

`_auto_assisted_reverse` samples the ACE encoder through the driver's rollback-direction assist counter
window. This is the same mechanism load verification uses (`begin_assist_window` / `finish_assist_window`,
`openace/drivers/burst_sampling.py:47,73`). The driver already decodes the rollback sign
(`burst_sampling.py:247`, tested at `tests/drivers/test_burst_sampling.py:97`). New rollback-only helpers
in `unload.py` do this work; `select.py`'s load-verification code is not touched.

The order within one try is fixed:

1. `_start_buffer(direction="rollback")`.
2. Open the window and wait for its baseline. If the baseline is not accepted, the try still runs, and its
   verdict is `unknown`.
3. The extruder reverse steps, as today.
4. `_stop_buffer`, with its confirmed stop.
5. Finish the window. The driver takes its final post-stop sample, which waits for the counters to settle.

On every early exit (a guard failure, an inlet-edge stop, an abort, an exception), the existing `finally`
runs `_stop_buffer` and then finishes or cancels the window. A window is never left open on the driver.

A result is used only when its window id, slot, unit session and device all match the open. Anything else
makes the try `unknown`.

Each try also reads, before and after the reverse:

- the head sensor, and whether a clear edge was seen during the reverse;
- the source slot's `present`, `motion`, `motion_word` and `filament_word`. These go to the log (§3).

### 2.2 The verdict of one try

| verdict | when |
|---|---|
| `moved` | the encoder lower bound is at least `UNLOAD_PROGRESS_MM`, or the head sensor changed |
| `none` | the window is correlated, its baseline was accepted and it has no gaps; the encoder reads below `UNLOAD_PROGRESS_MM`; and the head sensor read filament before and after, with no clear edge |
| `unknown` | anything else: the window was refused, its baseline was rejected, it has gaps, or it is not correlated |

`UNLOAD_PROGRESS_MM = 5`, which is about 4 encoder quanta. It is a dev-time constant, not a setting, and
the hardware check (§5) qualifies it. `unknown` is never treated as `none`, because the sampler can miss
whole bursts between reads (`docs/reference/ace-hardware-observed.md`, "Sampled regulated-assist windows").

### 2.3 Retries keep a running total; the per-try fields start fresh

`unload_status` is created once per operation. A retry whose `op` matches keeps it, and a new press starts
fresh.

- **Carried across tries:** `attempts` (each entry tagged with its `try` number), `tries` and `totals`.
- **Reset at the start of every try:** `state`, `phase`, `reverse_limit_mm`, `inlet_clear_edge_phase`,
  `tip_rollback_assist_armed`, `assist_off_before_unload`, `failure_classes`, and the current try's sensor
  and window fields.

So no try reports an edge or a flag that belongs to an earlier one. `_unload_travel` reports totals across
every try of the operation, which fixes D1. Every existing message that embeds `_unload_travel()` gets the
totals.

### 2.4 Early stop (owner decision OD2)

The retry loop stops after **two `none` tries in a row**: the first reverse and one retry. A `moved` try
resets the count. `unknown` tries keep today's cap, `unload_retries`. A retry still never reshapes the tip
and never adds a long retract. The first reverse is bounded by the chosen tip shape's remainder; a retry
is bounded by the largest remainder the recipe declares, at most 200 mm (`unload.py:494-497`). The printer
recipe returned for an unload declares only the chosen shape's remainder
(`openace_printer_zr_ultra.py:664`), so on the ZR-Ultra the two are equal. A target that declared
several could give a retry a larger bound. This spec does not change
either bound.

### 2.5 After a retained ending: purge or pause (owner decision OD1)

A retained ending is one where the head sensor never cleared. Exactly one of three cases applies, checked
in this order.

**(a) The slot reads empty: the runout tail.** This is today's `released` (`unload.py:165`). The unload
purges forward until the head sensor reads clear, then pushes `runout_purge_mm` (100 mm) more past the
clear point. This replaces today's fixed 100 mm search. There is no 500 mm cap in (a); the owner gave
one only for (b). The search is bounded by the slot's own distance to this head plus `runout_purge_mm`,
and never by less than the 400 mm fallback. The extra 100 mm is there because the tail can be longer than
the distance: the RB-25 head distance is measured from the ACE's resting position, which sits well past
the feeder grip, and `path_clear_mm` is a clearance withdrawal, not rest-to-head. After the clear point,
the usual `runout_purge_mm` follows. Where the distance comes from:

- **RB-25 slots:** the learned head distance (`_distances(d)[1]`, `slot_distances.py:122`).
- **Fixed-path slots:** the configured `path_clear_mm` for the slot.
- **Neither known:** the search falls back to (b)'s `RETAINED_PURGE_MAX_MM` − `runout_purge_mm`, which
  is 400 mm.

A tail of 1.1 m or more on the ZR-Ultra therefore clears in one go. If the head still reads filament when
the bound is reached, the unload pauses with the evidence and the amount pushed.

**(b) The encoder says the strand end should have cleared the head.** The test is
`totals.ace_encoder_max_mm ≥ loose_mm + UNLOAD_SLACK_MM`, with the head sensor still reading filament.
The test uses the largest reading of any single try, never the sum across tries. Buffer slack is taken up
again on every try against a held strand, so a sum could pass the threshold with the strand never moving.
`ace_encoder_mm`, the total, is kept for the report. Three tries of 25 mm against a held strand are case (c).

- `loose_mm` is the recipe's own remainder for this head and tip shape:
  `recipe["recipe"]["remainders"][profile]`, which is `load_mm + capture_mm + margin_mm − net tip
  retract` (`openace/domain/tip_recipe.py:371`). By construction it is what the extruder still retracts
  to take the shaped tip past the gear nip: `load_mm` is nip-to-nozzle (`openace_printer_base.py:1663`),
  plus `capture_mm` and the 10 mm margin. It reaches past the head sensor only through `capture_mm`. It
  serves here because a normal reverse clears the head sensor within this same bound. It is the bound of
  the first reverse; a retry's bound is the largest declared remainder (§2.4).
- If an intact strand came back that far at the ACE, its end has passed the head sensor. A sensor that
  still reads filament then means a piece was left in the head, most likely a broken strand. The other
  possibility is the head sensor itself, which is named, not diagnosed.
- Slack is the risk in this test. Tube and buffer slack taken up at the ACE before the tip moves makes
  the encoder read MORE than the tip moved. An over-read is exactly what could make a held strand pass the
  test and be purged. The amounts are close: `loose_mm` is about 35 mm, and the ACE buffer spring travel
  is about 30 mm. The ACE's roughly 5% under-read on reverse removes only about 1.5 mm. So the test adds
  `UNLOAD_SLACK_MM`, a dev-time constant equal to max(30, the gap measured on hardware check 1). The
  30 mm floor is the buffer spring travel. Hardware check 1 can only raise the constant, never lower it.
  On a good unload the strand moves as one piece, so the gap there will be near zero, or even negative
  because of the under-read. A good unload never shows a held strand taking up the spring.
- If a broken strand turns out not to make rollback assist wind at all, (b) never fires and the case
  falls into (c), which pauses with nothing pushed. Hardware check 2 shows which of the two happens.

The unload then purges forward until the head reads clear, then `runout_purge_mm` more, within the same
bound. If the bound is reached with the head still reading filament, it pauses with the evidence. After a
successful purge, today's broken-strand handling still runs: the spool-side piece is found forward and
taken home (`select.py:752-772`).

**(c) Anything else: pause with the evidence before any forward motion.** That covers every try being
`none` or `unknown`, and an encoder total below `loose_mm + UNLOAD_SLACK_MM`. The pause uses the new stage `held` (§3). The
head keeps its record (loaded, in transit, as today).

In every case, Resume or pressing Unload again runs the unload once more. `_tip_shaped` (`unload.py:396`)
skips the second tip shaping, so only the measured reverse runs. If the person has freed the filament, the
unload simply completes.

**Why there is no purge in (c).** With no measured pull-back and a sensor that never changed, there is no
evidence of a loose piece. The evidence points to a held strand: at the nozzle (a blob or swollen tip), in
the tube, or slipping at the extruder. A purge would do three kinds of harm:

1. It pushes the spool's own strand forward with the assist off. A hold in the tube means the extruder
   grinds. A hold at the nozzle means the strand melts through, stays continuous, and the sensor still
   reads filament.
2. It ends with a pause that names the wrong cause. Both 2026-12-05 runs said "broken filament or faulty
   sensor", and neither was broken.
3. It reshapes the tip that the owner's planned hand pull, made while the head is hot, needs to inspect.

**Bound for (b).** `RETAINED_PURGE_MAX_MM = 500` covers everything pushed in one purge, the past-clear 100 mm
included. The search for the clear edge therefore stops at 500 − `runout_purge_mm` = 400 mm, and the
past-clear push follows. The value ships as a dev-time constant and is qualified on the hardware check
(§5).

**Purge spot and report.** The forward purge runs only at the target's purge position. Before the first
extrude, the existing `at_park(head)` check (`unload.py:181`) must pass. If it does not, the head is
parked first through `_park`.

- **If the park fails,** nothing is extruded. The unload pauses at stage `retained` with: "Head 4 still
  reads filament and could not reach the purge spot, so nothing was pushed forward" plus the evidence.
- **During the purge,** `_purge_tail` (`select.py:668`) checks `at_park` before every 10 mm step, not
  only before the first. A purge of up to 500 mm takes minutes, and the check is cheap. If the head has
  left the purge spot, the purge stops and the unload pauses the same way, stating how much was pushed. The amount purged is
reported in three places:

- `unload_status["purge"]` = `{"case": "a" | "b", "purged_mm": N, "cleared_at_mm": M | null}`;
- the operation note: "Head 4: purged 230 mm of B2's filament";
- the pause text, when the purge ends in a pause.

## Owner decisions

Decided by the owner on 2026-12-06, through the lead.

- **OD1, the forward purge when the head sensor never clears.** Case (a): the slot reads empty, so purge
  to clear plus 100 mm, bounded by the slot's known distance to the head plus 100 mm. Case (b): the encoder pull-back is at least `loose_mm` plus the slack allowance, so purge to clear
  plus 100 mm, capped at 500 mm in total. Case (c): anything else pauses before any forward motion. The
  purge happens only at the purge spot and reports the amount. The 500 mm cap ships as the default and is
  qualified on hardware. Details are in §2.5.
- **OD2, the early stop.** Stop after two no-progress tries in a row (§2.4).

## 3. Evidence, status and texts

**`unload_status` keeps a lean set**, as plain JSON. `tries` is bounded by `unload_attempts`, which is at
most 20.

```
"tries":  [ { "try": 1, "verdict": "none", "ext_mm": 35, "ace_encoder_mm": 0.0,   # null when unknown
              "sensor": "present" } ],
"totals": { "tries": 2, "ext_commanded_mm": 70, "ext_completed_mm": 70,
            "ace_encoder_mm": 0.0, "unmeasured_tries": 0, "loose_mm": 35, "slack_mm": 30 },
"held": true,                                   # set in case (c)
"purge": { "case": "b", "purged_mm": 230, "cleared_at_mm": 130 }   # set in cases (a) and (b)
```

**The log** gets one line per try. It records the motor length lower bound, the sampler verdict, gaps,
sample count and reason, the clear-edge flag, and the slot's words before and after. Raw samples are
capped at 64, as in load verification (`select.py:1696`).

**`_unload_travel()`** keeps commanded, completed and measured travel apart:

> the extruder pulled back 70 mm over 2 tries (70 mm commanded); B2's ACE helped without a set length,
> and its encoder measured 0 mm coming back

When some tries had no reading, it adds "(no reading on 1 try)".

**Texts.** All are written with `head %s` and `_label()`; `user_text` turns those into "Head 4" and "B2"
(`openace/binding/ui_status.py:58`). All end with `retry_words()`.

- **(c), held** (stage `held`):

  > Head 4 could not unload B2: the filament did not come back. The extruder pulled back 70 mm over 2
  > tries, B2's encoder measured 0 mm, and Head 4's filament sensor read filament the whole time.
  > Possible causes: filament held at the nozzle (a blob or swollen tip), filament held in the tube
  > between B2 and Head 4, the extruder slipping on the filament, or Head 4's filament sensor. Nothing was
  > pushed forward. Check Head 4 and B2's tube, then «retry_words()».

  When some tries had no reading, "B2's encoder measured 0 mm" becomes "B2's encoder gave no reading on
  N tries".

- **(a) or (b), bound reached** (stage `retained`, today's P2 stage). This text is built through
  `_retained_failure`, as today. The screen's retained branch (`ui_status.py:384-388`) splits on
  " (what openACE saw: ": it shows the alert and puts the evidence in `detail`.

  > Head 4 still reads filament after purging 400 mm at the purge spot. B2's encoder measured 180 mm
  > coming back (65 mm would have cleared the head, allowing for slack). Possible causes: a broken piece of filament in
  > Head 4 that the purge did not push out, or Head 4's filament sensor. Check Head 4, then
  > «retry_words()».

  For case (a), the first sentence names the bound ("after purging 1150 mm, B2's full distance to
  Head 4, at the purge spot"), and the second is "B2 reads empty: its spool has run out or let go."

**Stage wiring.**

- `_unload_pause_stage` (`select.py:705`) returns `held` when the failure carries `detail["held"]`.
- `ATTENTION_CODES` (`ui_status.py:31`) maps `held` to `unload_stuck`, so screens need no change.
- The `unload_stuck` branch (`ui_status.py:387`) passes the text through for `held`, as it does for
  `sensor_unreadable`. Today it substitutes the generic "check that its spool can turn".

## 4. Where each change lives

| change | file:line |
|---|---|
| Rollback window helpers `_open_rollback_window` / `_finish_rollback_window`, with correlation | new, in `openace/coordinator/unload.py` next to `_auto_assisted_reverse` |
| Window order, per-try reads, try record, verdict, log line | `unload.py:939` `_auto_assisted_reverse` |
| Status kept across tries; per-try fields reset | `unload.py:415-423` `_automatic_unload_steps` |
| Totals text | `unload.py:201` `_unload_travel` |
| `NO_PROGRESS` detail carries the try's verdict | `unload.py:583-592` |
| `UNLOAD_PROGRESS_MM`, `UNLOAD_SLACK_MM`, `RETAINED_PURGE_MAX_MM` | `unload.py:26` |
| OD2 stop through one helper, `_unload_stalled()` | `openace/coordinator/unload_only.py:153`, `select.py:1811` |
| OD1 case choice `_retained_case()`, giving `a` / `b` / `c` with `loose_mm` from the recipe | `unload_only.py:168`, `select.py:~1828` |
| Purge to clear then 100 mm; bound (a) = slot's head distance + 100, (b) = 500; `at_park` checked every step; amount reported | `select.py:723` `_purge_retained`, `select.py:668` `_purge_tail` |
| Texts `_held_text()`, plus the cap text replacing `_retained_text` | `select.py:716` |
| Stage `held` | `select.py:705`; `openace/binding/ui_status.py:31,387` |

## 5. Tests and hardware check

Add to `tests/coordinator/test_rollback_unload.py`, `test_p2_retained.py` and `test_unload_only.py`, to
the swap tests that cover `select.py:1811`, and to the `ui_status` tests.

1. With 3 tries, the message and `totals` say 105 mm, not 35.
2. A clear edge seen on try 1 appears in neither try 2's record nor its flags.
3. The window opens and its baseline is accepted before the first extruder step; it finishes after the
   confirmed `_stop_buffer`. A mismatched window id, slot, session or device gives `unknown`.
4. The window is closed or cancelled on every exit: a guard failure, an abort, an exception, an
   inlet-edge stop.
5. OD2: two `none` tries stop the loop. `moved`, `none`, `none` stops after the third try. `unknown`
   retries to the cap.
6. Case (c): clean zero windows with the sensor present. There are no extrude calls. The stage is `held`
   with code `unload_stuck`, and the screen shows the held text: labels, totals, no ids, and the
   `retry_words()` ending.
7. Case (c) by threshold: an encoder total of 55 mm with `loose_mm` 35 and `UNLOAD_SLACK_MM` 30 pauses `held` without purging.
8. Case (b): an encoder total of 70 mm with `loose_mm` 35, `UNLOAD_SLACK_MM` 30, and the sensor present. It purges until clear at
   130 mm, then 100 more, reports `purged_mm` 230, records the head empty, and runs broken-strand
   localization.
9. Case (a): the slot reads empty. It purges to clear plus 100 mm, as in (b), without localization.
10. Bound: in (b), the sensor never clears. It pushes exactly 400 mm, so the total never exceeds 500,
    then pauses at stage `retained` with the bound text and the amount. In (a), with a learned head
    distance of 1100 mm, a tail that clears at 1050 mm is followed by 100 mm more and ends empty, with no
    pause. A tail that never clears stops at 1200 mm (1100 + 100) and pauses. A distance of 50 mm still
    searches the 400 mm fallback. With no known distance, (a) uses the
    400 mm search.
11. Purge spot: if `at_park` fails before the purge, the head parks first. If the park fails, nothing is
    extruded and the unload pauses at stage `retained` with the "could not reach the purge spot" text. If
    `at_park` fails between steps, the purge stops at once and pauses, reporting the amount pushed.
12. A swap during a print in case (c): the print pauses and is not cancelled. Resume runs the reverse
    without reshaping the tip, and succeeds once the hold is cleared.
13. `json.dumps(unload_status)` succeeds in every case above.

**Hardware check before shipping** (per "walk every deploy"):

1. One supervised normal Head 4 unload, with no print. It must show that the rollback window's baseline
   is accepted, that the encoder reads non-zero travel on a good unload (this qualifies
   `UNLOAD_PROGRESS_MM`), and that the window closes cleanly after the stop. It also records the
   encoder-minus-extruder gap on that good unload. `UNLOAD_SLACK_MM` = max(30, that gap); the check may
   raise the constant but never lower it below 30.
2. One supervised forward purge at the purge spot, from a deliberately cut strand in a head. It shows how
   far the purge goes to reach clear (this qualifies the 500 mm cap) and whether the encoder total
   exceeds `loose_mm + UNLOAD_SLACK_MM` (this qualifies case (b); if it does not, (b) never fires and
   the case falls into (c)).

Purges happen only at the purge spot and are reported before handover.

## 6. Out of scope

- Pairs mode (`unload.py:536`). Its finite ACE moves are already measured, and it keeps today's
  behaviour.
- Finding the cause of the Head 4 holds (a hot-end blob after cancel and reheat, or B2's tube or hub
  fitting). The owner's hand pull at the next occurrence covers it.
- Measuring the tip-shaping phase. The hub-clearance phase is already measured
  (`_adaptive_retract_source`).
- Any sensor-health state or diagnosis.
- Changing `unload_attempts`, the reverse bound or `runout_purge_mm`.
- Hand-fed heads (`free_hand_filament`), ACE 1 (no rollback assist), and the print-time runout purge
  `purge_runout_tail` (`select.py:829`).
- `select.py`'s load-verification window code.
