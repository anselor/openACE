# TIP-02: the rollback assist ends during tip shaping's slow pull

Status: design proposal, revision 5 (2026-12-05: scope reduced to §3 and the stop-caller logging; §2 and its tests dropped); revision 4a: Head 4 evidence, §1.4b; revision 4: review 3 changes, see §8; revision 3a: H-T2e result in §1; revision 3.1: review 2 changes and the B1 stop trace, see §8). Revision 2: 7387add;
revision 1: c794a06. Docs only. Base: `wip/int-3` at 8886f9a. Choices not made by the owner are marked
**Lead default (2026-12-05; the owner may override)**. User-facing text follows the label rules: "ACE
A slot 2" or "A2", "Head 2"; never unit:slot ids, 0-based numbers or raw device words.

**Cause A holds on Head 2, not for every ACE 2 unload** (§1.4, §1.4b). On Head 2 the ACE 2 ended the
assist by itself, as `assist_error`, during the 0.42 mm/s pull, with no host stop, on two spools. On
Head 4 the same recipe's slow pull kept the assist running (traced 2026-12-05), and 21 earlier Head 4
swaps all completed. So the ending depends on Head 2's path (tube, hub, extruder grip or slack), not on
the recipe in general, and not on the build.

**Scope (revision 5, lead decision offered to the owner, who said Head 2's path looks normal):**
TIP-02 is **§3, the automatic clear of a rollback assist's `assist_error` during tip shaping (already
built), plus the stop-caller logging of §6 step 1**. Option (b) (§2) and the stepped tests H-T2a/b/c
are **Dropped (2026-12-05), revisit only if drop-outs recur after §3.** H-T2d is the acceptance test for §3. §1 stays as the evidence record.

- The 03:11 `ready` with a host stop (cause B, §1.3) stays a separate open item.

## 1. Defect, evidence and causes

### 1.1 What runs

The built-in PLA profile (`openace/recipes/tip_shaping.json`, class `pla`) is `20@400, 10@1500,
-35@3000, -5@50, 25@1000, 15@1500, M400, -35@3300, -5@25, -100@1500` (E mm @ F mm/min). `segments()`
(`openace/domain/tip_recipe.py`) arms the ACE 2 rollback assist at the `M400`, so one armed segment
holds `-35@3300` (55 mm/s, 0.6 s), `-5@25` (**0.42 mm/s, 12 s**) and `-100@1500` (25 mm/s, 4 s).
`armed_span_problems` counts only forward moves and dwells as "not pulling" (budget 4 s), so it passes.

### 1.2 Evidence (ZR-Ultra, Head 2, A2, eSUN/ELEGOO PLA)

**The evidence for an ACE ending is the two `assist_error` events, and H-T2e (§1.4), which caught one with no host stop.**

- **16:02 and 22:24 on 2026-12-04** (no trace): the slot reported `assist_error` during the swap's tip
  shaping. openACE raised the CRITICAL "cannot stop the feed assist ... power the unit off" alert and
  paused. The stop could be confirmed only after `OPENACE_RECOVER` cleared the error with a 1 mm
  rollback. A host stop cannot produce `assist_error`, so these are endings by the unit.
- Firmware research (ace2-pro-firmware-research docs/08, quoted in `unload.py`): the ACE 2 raises
  `assist_error` about 1 s after the extruder stops pulling while an assist runs.
- Not observed anywhere: any pull at a known speed keeping the assist running. Nothing pulled at
  25 mm/s while assisted in the traces we have. A1 (other spool, same head) unloaded cleanly earlier;
  no trace.

**The 03:11 run on 2026-12-05 (`diag1.log`) is NOT evidence of an ACE ending.** The trace polls the
driver's per-slot `motion_diagnostics` for slot 2: `armed`/`dir` are the driver's assist move record
(`runtime.py:348-349`), not the coordinator owner; `stop` is the driver's stop diagnostics. Samples
every 0.3-0.5 s; none between 63.70 s and 65.20 s.

- 65.20-66.71 s: `rollback_assisting`, 0.2-1.7 s into the slow pull.
- **67.21 s: `ready`, driver still armed, stop state `follow-up stop requested`.** That state is
  written only by `DelayedDuplicateStops.service` (`stop_engine.py:72-97`), which services a record
  made by the driver's `stop()` (`stop_engine.py:192-225`). So **the host stopped the assist** at about
  67.0-67.2 s. A `ready` alone sends nothing (`runtime.py` `_settle_move` returns silently for an idle
  buffer assist). Whether the unit read `ready` before the stop, or because of it, cannot be told
  from the trace.
- 67.73 s: stop confirmed; the driver drops its assist record. The `-100@1500` ran unassisted; the
  unload completed.
- The live `openace.unload` status on the printer belongs to the deferred clearance run that followed
  (`slot_distances.py:1301` re-enters `_automatic_unload` with `clearance_only=True`; `unload.py:415`
  replaces the whole status), so its `inlet_clear_edge_phase: None` says nothing about tip shaping.

### 1.3 Which host path stopped it (traced from code; not settled)

Every host stop reaches the driver through `MotionExecutor.begin_stop` (`motion_executor.py:344`,
`unit.assist(slot, False)` or `unit.stop` at :351), or the driver's own `stop()` calls
(`stop_engine.py:406` shutdown stops, `:534` `_watch_stopped`). Ruled out:

- `rollback_assist_off` and every other tip-thread path: the tip thread was blocked in segment 1's
  `M400` (`openace_printer_base.py:1121`) until about 81 s.
- `_watch_stopped` (`stop_engine.py:518-534`): runs only for a slot with no live move record
  (`_settle_move`), and the driver still held the assist record.
- Shutdown stops: no shutdown.
- `_assist_expire` (`select.py:2883`): feed assists only, 180 s.
- The pause poll (`openace_lifecycle.py:150`), pause assist-off (`openace.py:6371`), job clear
  (`openace_lifecycle.py:302`), operator stop (`openace.py:6476`), `resume.py:469`,
  `_cleanup_unhanded_assist` (`assist.py:430`): no print, no job, no pause, no operator command, and
  the complete klippy.log for 03:11-03:17 has none of their INFO lines.
- The adaptive watch's urgent stop (`adaptive.py:117-129`): fires only on an inlet arrival or a fault on
  the adaptive move it watches, during a load's adaptive step.

**Most likely: the inlet-edge stop** in `clear_edge` (`unload.py:452-480`, op
`<op>:rollback:edge-stop`). It runs on the printer's event callback, so it does not wait for the
blocked tip thread; it needs no pause, job or command; and neither it, `begin_stop`, nor the sensor
hook (`openace_printer_base.py:550-555`) writes an INFO line. It fires on any `SENSOR_CHANGED` with
`present=False` for Head 2 while the tip-shaping owner exists. It also fits what followed: the driver
disarmed at 67.73 s through the edge ticket, and `rollback_assist_off` returned early because
`edge_stop_issued` was set.

**But a real clear edge there is physically implausible.** Head 2's sensor is `capture_mm` 35 mm above
the gear nip, which is `load_mm` 100 mm above the nozzle: about 135 mm. At 67 s the filament had been
pulled back about 41 mm. A `present=False` then means the switch changed state with filament under it
(a lever bounce from the fast pull, or a sensor fault), or an event source this trace did not see.
This is **not settled**; H-T2e did not catch a `ready` ending (§1.4). A cross-check the lead can run now: klippy.log lines from
Klipper's own `filament_switch_sensor filament1` around 03:12 (Klipper logs runout and insert events
only in some states, so absence proves nothing).

### 1.4 H-T2e result (04:10-04:13 printer time, 2026-12-05): cause A confirmed

Unload of **A4** (ACE A slot 4, Snapmaker PLA Matte, a different spool from A2) from Head 2 with today's
PLA segments, on the deployed build (8886f9a). **The stop-caller logging of §6 step 1 was not in it**
(it is not built yet). Trace `ht2e-a.log` from `assistwatch2.sh`, which checks about every 0.05 s and
prints a line only when a non-motion field changes (a failed check prints nothing); its columns add the
per-slot stop record's op_id, the head sensor `filament1` and the tip keys. klippy.log copied as
`ht2e-klippy.log`, both in the deploy-prep scratchpad.

| t (s) | Extruder | Slot word | Driver armed | Last stop (op) | Head sensor |
|---|---|---|---|---|---|
| 65.98 | still, e -55.00 | `ready` | yes, rollback (tip armed, segment 1) | confirmed (`select-27:assist_off_before_unload`) | filament |
| 66.90 | -0.42 mm/s, e -90.09 | `rollback_assisting` | yes | same, confirmed | filament |
| 72.92 | -0.42 mm/s, e -92.59 | **`assist_error`** | **no** | **same, confirmed: no new host stop** | filament |
| 83.85 | still, e -195.00 | `assist_error` | no | `buffer-off-29` follow-up requested | filament |

- **The unit ended the assist by itself.** At 72.92 s the word was `assist_error` and the driver had
  dropped its record. "No host stop" rests on the **driver's per-slot stop record**: its op_id was still
  `select-27:assist_off_before_unload`, confirmed before tip shaping, so no newer stop had been made on
  the slot. No clear edge either (edge None, sensor reading filament throughout).
- **When.** 72.92 s is the first check that saw `assist_error` (the script prints on any change), so the
  ending came **about 6 s and 2.5 mm into the 0.42 mm/s pull**, give or take one check interval (wider
  only if checks failed). The extruder positions agree: -90.09 + 6.0 x 0.42 = -92.6. That does not fit
  the firmware note's "about 1 s", and differs from A2's ~2.2 s at 03:11 (which ended as `ready`, with a
  host stop). An idle timer in seconds is therefore the less likely model; a shortfall (mm) or a
  spool-dependent limit fits better. H-T2a tests it (§6).
- **Then today's path, as at 16:02 and 22:24**: the `-100@1500` ran with the slot in error; the first
  host stop was `rollback_assist_off`'s (`buffer-off-29`) at 83.85 s against a slot already in error, then
  `select-27:abort_stop` and its retry, the CRITICAL alert and the pause. `OPENACE_RECOVER` cleared the
  error with a 1 mm rollback. This is the exact path §3 replaces, including the error-while-stopping case
  of §3.3.
- The head sensor still read filament at 83.85 s, after about 140 mm of net pull. The sensor sits about
  135 mm above the nozzle (`capture_mm` 35 + `load_mm` 100, both estimates), so 140 mm is within that
  estimate's error and is **not an anomaly**. A slip on the `-100` against the errored slot is still
  worth measuring: H-T2d's slip check records when the sensor clears against the commanded travel.

**Cause B stays open.** The 03:11 `ready` came with a host stop whose requester is not identified
(§1.3: the inlet-edge stop is the most likely path, not settled). The stop-caller and sensor logging of
§6 step 1 stays in every build until a run catches it. If it is the edge stop, ticket TIP-03 below applies.

**Proposed separate ticket TIP-03: a head-sensor clear edge during tip shaping that the pulled
distance cannot explain.** Under "trust the head sensor", openACE does not second-guess one reading;
it infers a sensor problem from a sequence that should not happen and reports the readings. Here the
sequence is: a clear edge while the filament has been pulled back less than the sensor-to-nozzle
distance (`capture_mm` + `load_mm`), and (expected) present again soon after. What openACE should
then do (stop the assist anyway, as today; or keep it and report) is an owner decision with the H-T2e
data in hand; this spec does not decide it. §2.5 handles a clear edge that is real.

### 1.4b Head 4 does not show it (2026-12-05, 05:56-05:59 printer time, build int-5)

A traced swap on **Head 4**: A3 (ACE A slot 3) unloaded with today's PLA recipe, then B1 loaded. Trace
`ht4-a.log` (deploy-prep scratchpad; the script prints on any non-motion change).

| t (s) | Extruder | Slot word | Driver armed | Last stop (op) |
|---|---|---|---|---|
| 83.29 | still | `ready` | yes, rollback (tip armed) | confirmed (`select-1:assist_off_before_unload`) |
| 84.04 | -55 mm/s (the `-35@3300`) | `rollback_assisting` | yes | same |
| (no change printed through the `-5@25` and the `-100@1500`) | | | | |
| 100.61 | still, after the `-100` | `ready` | yes | `buffer-off-7` follow-up requested (`rollback_assist_off`) |
| 101.36 | still | `ready` | yes | `buffer-off-7` confirmed |

- The assist held through the whole 12 s slow pull and the `-100`. The next change was the host's
  normal `rollback_assist_off` stop; no `assist_error`. Whether `ready` at 100.61 s came just before the
  stop (an idle buffer after the last pull) or because of it is not resolved; it is after the last pull
  either way. This is also the first trace in which the assist was **observed** running at 25 and
  55 mm/s.
- **History.** 21 swaps on Head 4 on 2026-12-01/02 (A3 and B1 alternating) on TIP-01 code all completed;
  tip-shaping code has not changed since 2026-11-30. Every failure was on Head 2: A2 twice (16:02,
  22:24), A4 once (H-T2e); A1 passed once on Head 2 (10:55 on 12-04).
- **What this changes.** The slow pull is not, by itself, "not pulling" to the ACE 2. Something on Head 2's
  path makes the unit see too little pull, or too much slack, during it. Candidates for the
  investigation (not decided): a longer or looser tube or more hub slack on Head 2 (more slack for the
  unit to wind in before it feels the pull), a weaker or slipping extruder grip on Head 2 (the pull the
  unit feels is less than commanded), or a hub/merger difference. The owner has been asked what
  differs.

### 1.5 Cause A, stated (confirmed on Head 2 by H-T2e)

On Head 2's path, a slow pull (0.42 mm/s here) reads to the ACE 2 as not pulling, so it ends the
assist with `assist_error`
(and perhaps `ready`; §2.6). Which limit the unit applies is not known. Hypotheses for H-T2a, most
likely first: (1) a **shortfall** limit, mm the unit winds in beyond what the extruder pays out (A4: about
2.5 mm before ending); (2) a **spool-dependent** limit (drag decides when it trips, and whether the word
is `ready` or `assist_error`); (3) an idle **timer** in seconds, the least likely (A4 ran about 6 s, A2
about 2 s, the firmware note says about 1 s), and Head 4 held for 12 s. Head 4 favours (1) or a
path-dependent version of it: a shortfall limit that Head 2's slack reaches and Head 4's does not. The
recipe's armed span holds about 12 s of such slow pulling, and the
check missed it because it treats any pull, however slow, as pulling.

### 1.6 The other built-ins (from `segments()` today; only PLA has been seen failing)

| Class | Slow pulls / idle inside the armed span | Idle time |
|---|---|---|
| pla | `-5@25` (0.42 mm/s) | 12 s |
| abs | `-5@50` (0.83 mm/s) | 6 s |
| soft | `-5.5@40` (0.67 mm/s) | 8.3 s |
| petg | cooling moves `±10@300/240/150` (2.5-5 mm/s), stamp `35@1590` | 18.3 s |

**Interim limits.** Lead default (2026-12-05; the owner may override), all to be replaced by H-T2a/b: a
pull slower than **20 mm/s** counts as not pulling; idle allowed inside an armed run **1.5 s**, of which
**0.5 s** is reserved for arm-to-motion latency (§2.3); held unassisted pull at an arm point **6 mm**
(§2.2). For the built-ins any threshold from 5 to 25 mm/s gives the same segments.

## 2. Design (cause A): assist only the fast pulls

**Dropped (2026-12-05), revisit only if drop-outs recur after §3.** Kept below as the worked design if it is needed.

Options (a) arm after the slow pull for PLA only, (c) change the shared recipe, and (d) tolerate the
ending as the fix are rejected as before (stopgap; untested change to tip quality in a file shared
with WM+; relying on an avoidable fault). (d) survives as recovery (§3).

### 2.1 The rule

1. The **tail** is the moves after the later of the recipe's arm marker and the last forward move.
   Nothing before the tail is assisted (a forward move after an assisted pull needs slack the ACE has
   already wound in).
2. In the tail, consecutive pulls at or above the threshold form an **armed run**: barrier, arm, the
   run, barrier, disarm. Slow pulls run with the assist off.
3. Idle inside a run plus the reserved latency may not exceed the idle allowance; the built-ins have
   none inside a run.
4. A profile whose **last pull is slow** runs it after the last disarm; the unload's assisted reverse
   that follows arms after it. It counts toward the held limit.

| Class | Unassisted before the first arm (deepest) | Armed runs | Held at each arm point after the first |
|---|---|---|---|
| pla | 40 mm, back to 0 by the re-plunge | `-35@3300` ; `-100@1500` | 5 mm |
| abs | 40 mm, back to 0 | `-35@3300` ; `-47@1500` | 5 mm |
| soft | none | `-27@2700` ; `-29.5@1500` | 5.5 mm |
| petg | 40 mm (`-40@3600` + cooling moves), 5 mm left after the stamp | `-35@3600, -27@1500` (one run) | 5 mm at its only arm |

### 2.2 Limits on unassisted pulls

One counter: starts at 0 at the start of tip shaping and at each disarm; an unassisted pull adds its
length, a forward move subtracts (not below 0). Then:

- `UNASSISTED_PULL_MAX_MM` (40 mm): the counter's deepest value before the first arm. Unchanged in
  meaning; the built-ins pla, abs and petg sit exactly at it.
- New **`HELD_PULL_MAX_MM`** (lead default 6 mm, **not qualified** until H-T2b, which watches the hub and
  the tangle switch): the counter's value at each arm point and at the end of the tip shape, the pull
  held against an idle ACE 2 (`holds_filament_when_idle`). petg: 5 mm at its arm (40 - 35 after the
  stamp); soft 5.5 mm, the closest to the limit.
- A profile breaking either limit is refused with a plain reason (T3).
- **If H-T2b qualifies less than 5.5 mm** (or less than 40 mm deepest), a built-in would be refused at
  unload. That must not ship: the result goes back to the owner (Q6) before implementation continues.
  A built-in profile is never refused at unload by a limit this spec adds.

### 2.3 Latency, stalls and the tip

- An armed run starts at `ASSIST_READY`. That event is emitted on the start command's
  **acknowledgement** (`runtime.py:769`), not when the slot first reads `rollback_assisting`; H-T2b times
  both. Then the segment is submitted and passes Klipper's lookahead before the extruder moves. That
  latency is idle time; 0.5 s of the allowance is reserved for it. The run ends with a barrier, then
  the stop: the same pattern as today's end of tip shaping.
- **The disarm stall sits at the most sensitive moment.** Today `-35@3300` and `-5@25` run back to back
  in one segment; under (b) a confirmed stop (bounded by `stop_confirm_s`, 3 s) separates them, with
  the strand just drawn out of the melt. The re-arm after `-5@25` is bounded the same way. The screen's
  own tip shaping (WM+) runs the two back to back with the assist on: openACE's tips will differ from
  the screen's from here on.
- **Pass criterion (H-T2b)**, against three tips made with today's build on the same spool: no tip
  thicker than the filament (max diameter at most 1.80 mm by caliper), no string longer than 5 mm, and
  every following load reaches the head sensor first time. Lead default (2026-12-05; the owner may
  override).
- **Fallback if it fails**: keep the first run armed through `-5@25` only when H-T2a shows 0.42 mm/s
  holds (it did not on A2), otherwise move the first arm after `-5@25` (revision 1's placement) and
  qualify its 40 mm held pull in H-T2b with the hub and tangle-switch watch. If neither passes, the
  owner decides (Q6).
- A slow arm (no `ASSIST_READY` within `stop_confirm_s`) keeps today's behaviour: tip shaping stops
  rather than pulling unassisted, and the swap **pauses**; Resume continues.
- **Cost, recorded per swap in the unload status** beside the stall times: one extra assist start and
  one extra stop per swap (two armed runs instead of one); added time at most about 6 s (two stalls of
  at most 3 s), expected well under 1 s each.

### 2.4 Where the limits come from

The threshold, idle allowance, latency reserve and held limit are ACE 2 behaviour, so they are unit
capabilities (driver-boundary decision 2026-09-28): new `AssistCaps` fields set by the ACE 2 profile
only. A source without them (ACE 1, hand-fed) gets today's segments exactly.

- `choose_tip(old, material)` reads the **source unit's** limits, computes the segments once,
  `shape_problems` checks those segments, and they are frozen in `recipe["tip"]["segments"]`;
  `run_tip_shape` runs exactly that object (T8).
- `OPENACE_TIP_PROFILE_SET` has no source unit: it checks against each kind of configured unit and
  reports per-kind problems as notes, not a refusal, because adding a unit by command can change the
  answer. The binding check is at unload, and an unload-time refusal **pauses** with the profile name
  and reason, never cancels.

### 2.5 The head sensor clearing during tip shaping

Today a clear edge while the assist is armed sends an immediate stop from the sensor callback
(`unload.py:452-480`), stores the ticket in `_edge_stops`, and sets `owner.edge_stop_issued`;
`rollback_assist_off` then returns early and the owner lives on until the reverse's `_stop_buffer`
confirms the ticket. Under per-run arming:

- **At that run's disarm**, `rollback_assist_off` calls `_stop_buffer` even when `edge_stop_issued`:
  `_stop_buffer` pops the edge ticket and confirms it with `finish_stop` (no competing stop is sent),
  so the owner is resolved before the next run.
- **No later run arms once the head sensor reads clear** (as `_auto_assisted_reverse` declines to arm a
  free strand). The remaining pulls run unassisted; with the tip above the sensor the extruder no
  longer holds the filament, so nothing is pushed against the unit.
- **`_start_buffer` outcomes.** With the owner always resolved at disarm, the next arm finds no owner.
  If it still finds one, the two existing outcomes are both wrong here: returning "" for an ENABLED
  owner with the same destination and direction would believe the assist is on while the next run pulls
  unassisted; "assist owner is unresolved" would stop tip shaping. Both become a **pause** with the
  evidence (the owner's state, the edge, the sensor), never a silent continue (T7).
- **Clear precondition 4 in this case**: the clear (§3) is allowed when the head sensor reads filament,
  or when a clear edge was recorded during this tip shape (the strand is free and a 1 mm rollback moves
  only what the reverse would move anyway). A sensor reading clear with no edge seen is an anomaly:
  pause and report the readings.

### 2.6 A `ready` ending is invisible today

The runtime emits no event when an assisting slot reads idle (`_settle_move`, buffer mode). So whether
`ready` under an armed rollback assist means "assist ended" or "buffer idle, assist still on" is not
known, and openACE cannot see it.

- H-T2a decides it: after a `ready`, resume pulling and see whether the word returns to
  `rollback_assisting` without a new start.
- **Only if `ready` means ended**: add a driver event (`ASSIST_ENDED`, rollback assists only; a feed
  assist's idle buffer is normal) for the `rollback_assisting` -> `ready` transition, handled like
  `ASSIST_DROPPED` (§3) but needing no clear, only the stop confirmation at disarm.
- Until then a silent ending inside a run leaves the rest of that run unassisted: up to 100 mm for PLA,
  far over the held limit, with one completed unload (03:11) as the only evidence it is survivable. (b)
  removes idle from inside runs, so the ending should not occur; H-T2b watches for it.

## 3. Clearing a known `assist_error` (recovery, not the fix)

**Why the alert was CRITICAL.** The slot's `assist_error` arrives as a `MOTION_FAULT` on the assist's
start op. `_on_buffer_event` calls `_buffer_fault` synchronously: the owner becomes `ASSIST_UNCERTAIN`,
the head uncertain, the head's tool dropped, `request_abort` raised, the operation finished with
`HoldForOperator`. The ACE 2 ignores a stop on a slot in `assist_error`, so the stop never confirms, and
`assist_alerts` shows every uncertain owner as CRITICAL "power the unit off or unplug it now". That text
is for the 2026-09-19 **feed** assist pushing without bound; it is wrong for a rollback assist whose
slot reports an error.

### 3.1 The mechanism

- **In the event callback** (`_on_buffer_event`): for a rollback owner armed by tip shaping, a
  `MOTION_FAULT` whose reason is `assist_error`, with the preconditions (3.2) met, sets a new owner state
  **`ASSIST_DROPPED`** and records the evidence (slot word, time, extruder position, head sensor).
  No `_buffer_fault`, no `request_abort`, no head marked uncertain, no tool dropped, no hold; the head's
  load record is untouched. `assist_alerts` does not list `ASSIST_DROPPED` (no CRITICAL); the screen
  keeps "Shaping the tip".
- **In the tip-shaping thread**, in `rollback_assist_off` (run after every armed run's barrier): for an
  `ASSIST_DROPPED` owner, `recover_error` (`_clear_error`, a 1 mm rollback), wait for its
  `MOTION_DONE`, then confirm a fresh stop on the now-`ready` slot. The owner resolves; tip shaping
  continues; the next run arms a new owner.
- **No overlap with a queued pull.** The clear runs only after the barrier, with the extruder still.
  The rest of the run already queued completes unassisted first. The 1 mm unwind never runs while the
  extruder moves.

### 3.2 Preconditions (all; checked when the error arrives and again before the clear)

1. the owner is a rollback assist armed by tip shaping, and the error arrived inside an armed run
   (between `ASSIST_READY` and that run's disarm) or during its disarm (3.3). Assisted reverse
   (`_auto_assisted_reverse`) is out of scope and keeps today's path;
2. the unit is connected and its latest status reports this slot as `assist_error` (never
   `motor_error`);
3. the slot still reports filament (retract bound rule; an empty slot is the `_spool_spent` path);
4. the head sensor shows filament, or a clear edge was recorded during this tip shape (§2.5);
5. `_clear_error`'s own gates pass (nothing else moving, captured or being stopped on the unit).

**If a precondition fails or the clear fails**: one attempt per owner (lead default 2026-12-05; the
owner may override); then the existing fault path, except that for a **rollback** owner whose slot
reports an error or idle state the alert is a **warning** and the swap **pauses** with what was seen,
for example: "ACE A slot 2 stopped helping during tip shaping (the unit reported an error). openACE
tried to clear it; the clearing move did not finish. Head 2 still reads filament. Press Resume to try
again." The raw word stays in the evidence fields, not the message. Resume retries the clear. The
CRITICAL "power the unit off" alert is unchanged for feed assists and for any assist whose slot reports
neither an error nor idle.

### 3.3 Lifecycle of `ASSIST_DROPPED`

- **Error while stopping.** `assist_error` can land while `_stop_buffer` has the owner in
  `ASSIST_STOPPING` (the disarm); today the stop times out, `_complete_buffer_stop` fails and calls
  `_buffer_fault` (CRITICAL). New: in `_complete_buffer_stop`'s failure path, a tip-shaping rollback
  owner whose slot reports `assist_error` (preconditions met) goes to `ASSIST_DROPPED`, and
  `rollback_assist_off` (the caller, in the tip-shaping thread) runs the clear. The disarm's stop is
  still in the driver's `_stops`: `_clear_error` retires it through `_supersede_acknowledged_stop` only
  once it is acknowledged (`stop_barrier >= 0`); an unacknowledged one makes `_clear_error` refuse
  ("try again"), and `rollback_assist_off` retries once after `request_timeout_s`. The stop obligation
  stays until the fresh stop after the clear confirms.
- **Abort (operator stop or a fault elsewhere).** `run_tip_shape`'s `finally` calls
  `rollback_assist_off`; with an abort pending, the 1 mm clear does **not** run (a stop means no new
  motion). The owner goes to the fault path with the rollback warning (no CRITICAL); the pause's Resume
  runs recovery, which clears it (below).
- **Shutdown.** The `finally` skips `rollback_assist_off` and `stop_buffers(uncertain=True)`
  (`openace.py:784`) faults every owner, `ASSIST_DROPPED` included, with the head uncertain, as for any
  owner at shutdown. No clear runs during a shutdown.
- **Recovery.** `recovery.py` step 0 (~361-385) clears every slot the unit reports in error, owner or
  not. Then line ~396 stops owners in `uncertain` state; today it stops **only** those. **Build
  requirement:** that condition also takes `ASSIST_DROPPED` owners (test T12). Line ~427 drops
  every owner that is not `enabled` once the unit's stops confirm, which covers `ASSIST_DROPPED`.
- **Selection** (`select.py` ~1246, ~1459, ~1518) only accepts an `enabled` **feed** owner, so an
  `ASSIST_DROPPED` (rollback) owner is never taken as a usable assist: no change.
- **Klipper restart.** Owners are in memory and are gone; the slot stays latched in `assist_error`. The
  unit's reconciliation (`_reconcile_buffer_unit`) cannot confirm a stop on it and holds; recovery
  step 0 clears the latch on the next recovery pass (Resume, or the recovery the next operation runs),
  with no power cycle. T10 pins it.

### 3.4 Labels

- The CRITICAL and `stop_unconfirmed` texts (`assist.py` ~110 and ~121) and recovery's "power-cycle the
  unit" line print `ace0:3`-style ids with 0-based slots. They are **relabelled downstream**: the screen
  and pause texts pass through `user_text` (`openace/binding/ui_status.py:56`, used at ui_status.py:338
  and :392 and openace.py:2005, :4632, :4642), which turns `ace0:3` into "A4". That is why the log at
  04:12:07 read "A4". So the message keeps the internal id and `user_text` stays the one place that
  relabels (no second `slot_label` in the message, which `user_text` would not re-match but which would
  split the convention). The build checks every path that shows these texts goes through `user_text`;
  T9 asserts on the displayed text.
- The CRITICAL text and the `_stop_buffer` failure reason say "feed assist" for every owner, so the log
  read "cannot stop the feed assist on A4" for a rollback assist. Both use the owner's direction: "the
  feed assist" or "the rollback assist" (T9).

## 4. ACE 1

Unaffected. `rollback_assist_on` is inert for a unit with no rollback assist that lets go when idle,
and for hand-fed heads; the extruder pulls unaided. With no assist limits in its capabilities, an ACE 1
source gets today's segments exactly (T5).

## 5. Unit tests

`tests/domain/test_tip_recipe.py`, `tests/coordinator/test_tip_shaping.py`, assist and recovery tests.

- **T1** (dropped with §2) each shipped class with ACE 2 limits: armed runs, deepest unassisted pull and held pulls match
  §2.1; no problems.
- **T2** (dropped with §2) each shipped class under today's segmenting, checked with the new rule: "not qualified".
- **T3** (dropped with §2) refusals: deepest unassisted pull over 40 mm; a held pull over `HELD_PULL_MAX_MM`; with
  `HELD_PULL_MAX_MM` set below 5.5 mm, the test documents that soft is refused (the Q6 trigger).
- **T4** (dropped with §2) threshold edge: a pull at the threshold is fast; just below is slow.
- **T5** (dropped with §2) ACE 1 and hand-fed sources: `segments()` identical to today's for all four classes.
- **T6** (dropped with §2) a profile whose last pull is slow: it runs after the last disarm; refused over the held limit.
- **T7** `ASSIST_DROPPED` and the edge. Each case asserts no CRITICAL while the clear runs, head not
  marked uncertain, no `request_abort`, load record unchanged:
  - error mid-run; during the arm barrier (before the first pull); inside `rollback_assist_off` while
    the owner is `ASSIST_STOPPING`, with the disarm stop acknowledged and not yet acknowledged;
  - a clear edge during an armed run: the ticket is confirmed at that run's disarm, no later run arms,
    tip shaping completes; `_start_buffer` finding a leftover owner pauses with evidence;
  - abort with a `ASSIST_DROPPED` owner: no clear motion, warning pause, Resume clears; shutdown with
    one: faulted like any owner;
  - failures (clear fails, stop unconfirmed, `motor_error`, slot empty, head sensor clear with no edge,
    unit disconnected, error outside an armed run): warning pause naming "ACE A slot 2", no raw word in
    the message, Resume retries; a feed owner with an unconfirmed stop still gets the CRITICAL alert.
- **T8** (dropped with §2) `choose_tip` and `run_tip_shape` use the same segments for the same source; a profile valid
  for an ACE 1 source and not for an ACE 2 source pauses at unload with the reason.
- **T9** alert and recovery texts, as displayed, read "A2"/"ACE A slot 2", never `ace0:1`, with the
  label applied once; a rollback owner's texts say "rollback assist", a feed owner's "feed assist".
- **T12** recovery stops an `ASSIST_DROPPED` owner at the ~396 step, as it does an `uncertain` one, and
  drops it at ~427 once the unit's stops confirm.
- **T10** restart with a slot latched in `assist_error` and no owner: the next recovery pass clears it
  and confirms the stop; no power-cycle message.
- **T11** (dropped with §2) (only if §2.6's event is added) `rollback_assisting` -> `ready` on an armed rollback assist
  emits `ASSIST_ENDED`; the same on a feed assist does not.

## 6. Hardware checks

ZR-Ultra, Head 2, printer idle. Every trace states its real sample interval and records the stop
diagnostics' `op_id`, the head sensor, and the unload status's tip keys. Stop criteria for every
run (M4): stop at once if the tangle switch trips, the hub sensor changes, or the camera shows the tube
bowing or the head's intake fitting lifting; at most three runs per step without the owner.

1. **H-T2e, diagnose**: done 2026-12-05 on the deployed build 8886f9a, **without** the instrumentation
   below; cause A confirmed from the per-slot stop record (§1.4). **The instrumentation is not built
   yet.** It is a logging-only change, built before H-T2d and kept in every later hardware build: one INFO line per host stop at `MotionExecutor.begin_stop`
   and in the driver's `stop()` (`stop_engine.py:192`), giving the op_id, the slot as "ACE A slot 2",
   whether it is an assist-off, and the caller (the calling function's name, from the stack); one INFO
   line per head-sensor change in `_note_sensor` (`openace_printer_base.py:550`) with the head, the new
   reading and the source; one INFO line when `clear_edge` issues the edge stop, with the unload phase
   and the extruder travel since the tip shape began. Logging only; no behaviour change.
2. **H-T2d, the clear.**
   - **Entry conditions:** the step 1 stop-caller and sensor logging is built and deployed with §3.
   - **§3 ships on its own** (revision 5). Review 3 noted that this repeats the unassisted `-100` pull
     against an errored slot whenever the drop-out happens; the scope decision accepts that. Every clear
     raises a warning notice ("ACE A slot 2 stopped helping during tip shaping; openACE cleared it"), so
     recurrences are visible and can trigger the revisit of §2. Lead default (2026-12-05; the owner may
     override).
   - **Runs:** today's segments, **A4 out of Head 2, watched** (it reproduced on its first try at
     H-T2e); A2 if A4 does not drop out. At most three swaps per spool without the owner.
   - **Pass, for a run that ends in `assist_error`:**
     - the stop-caller log shows no host stop on the slot before the ending;
     - a `MOTION_FAULT` on `<owner>:start` whose reason is exactly `assist_error` (the text §3.1
       matches);
     - the owner goes to `ASSIST_DROPPED`; no CRITICAL alert at any point;
     - extruder speed 0 throughout the 1 mm clear;
     - a fresh stop confirmed after the clear, then `_auto_assisted_reverse` arming and running;
     - the swap completes and the next load passes verification on the first attempt;
     - slip check on the `-100`: the extruder travel when the head sensor clears, against the
       commanded travel (in H-T2e it still read filament after about 140 mm, within the sensor
       estimate);
     - no tangle-switch or hub trip; the camera checks of the stop criteria above.
   - A run with no `assist_error` records the same trace (an **A1 trace** of the same swap included).
   - The `-100@1500` runs unassisted here, 16x the held limit, so the stop criteria above apply.
3. **H-T2a, H-T2b, H-T2c** (stepped speed test, swaps with (b), PETG/ABS): **Dropped (2026-12-05), revisit only if drop-outs recur after §3.**

## 7. Open questions for the owner

Q1, Q2, Q5 and Q6 (all about option (b)) were removed in revision 5 with §2.

3. **openACE clears `assist_error` itself** on a tip-shaping rollback assist, one attempt, then pause
   with Resume retrying? Recommended: yes. The same for a feed assist? Recommended: not yet; there is no
   trace of a feed-assist `assist_error`.
4. **WM+**: its tip shaping arms at the same `M400` and may see the same drop-out on Head 2. Tell the
   WM+ session? Recommended: yes, as a Head 2 observation with this evidence.

## 8. Review changes

### Revision 5 (scope reduced, 2026-12-05)

| Item | Handled in |
|---|---|
| §2 and its tests dropped, revisit only if drop-outs recur after §3 | scope paragraph; §2 heading; T1-T6, T8, T11; §6 step 3 |
| Q1, Q2, Q5, Q6 removed; Q3 kept | §7 |
| H-T2d is the acceptance test for §3 (A4 out of Head 2, watched) | §6 step 2 |

### Head 4 evidence (revision 4a)

| Item | Handled in |
|---|---|
| Head 4 traced swap (A3) held the assist through the slow pull; 21 earlier Head 4 swaps completed; all failures on Head 2 | gate paragraph; §1.4b; §1.5 |
| Cause A holds for Head 2, not every ACE 2 unload | gate paragraph; §1.5 |
| Q1, Q2, Q5, Q6 (option b) on hold pending a Head 2 path investigation | §7 |
| §3 and the logging stand | gate paragraph (unchanged §3, §6 step 1) |
| Head 2 vs Head 4 in H-T2a/b | §6 steps 3 and 4 |

### Review 3 (a277461, YES WITH CHANGES)

| # | Review item | Handled in |
|---|---|---|
| 1 | H-T2e timing: ~6 s / 2.5 mm into the slow pull (first check that saw it); idle timer less likely | §1.4 "When"; §1.5 hypotheses; H-T2a |
| 2 | H-T2e ran on 8886f9a without the logging; "no host stop" rests on the per-slot stop record | §1.4 intro and first bullet; §6 step 1 (instrumentation not built yet) |
| 3 | Logging built before H-T2d | §6 step 2 entry conditions |
| 4 | §3-only build: H-T2d only, supervised, no prints; warning notice if left deployed | §6 step 2 |
| 5 | H-T2d pass list | §6 step 2 pass list |
| 6 | Run count vs "until one ends"; add A4 | §6 step 2 runs: at most three per spool; A2, A4, A1 |
| 7 | Review 2 heading lists B1, B2, H1, H2, H3 | heading below |
| 8 | recovery.py ~396 must stop `ASSIST_DROPPED` owners | §3.3 build requirement; T12 |
| L1 | "feed assist" wording for a rollback owner | §3.4; T9 |
| L2 | Where `ace0:3` becomes "A4" | §3.4: `user_text` relabels downstream; message keeps the internal id; T9 |
| L3 | 140 mm vs ~135 mm sensor is within the estimate | §1.4 last bullet |

### Review 2 (7387add, NO until B1, B2, H1, H2 and H3 were fixed)

| # | Review item | Handled in |
|---|---|---|
| B1 | Who requested the 67 s stop; restate evidence and cause | §1.2 (status is the clearance run's; stop is openACE's, requester unknown), §1.3 causes A and B with the code paths checked, §1.4 and H-T2e gate the design |
| H-T2e (rev 3a) | Fold the H-T2e result into §1; Q1 unconditional; cause B a separate open item | Gate paragraph; §1.2; §1.4 (result table, timing (corrected in review 3), cause B open, logging kept); Q1; §6 step 1 |
| B1 addendum | Trace the stop path from code; instrument; §1 not to cite 03:11 as an ACE ending; propose a fix or ticket for a wrong host stop | §1.2 (03:11 is a host stop; the `assist_error` events are the evidence), §1.3 (paths ruled out; most likely the inlet-edge stop, `unload.py:452-480`, not settled), §1.4 TIP-03 proposed; §6 step 1 instrumentation, carried into H-T2d |
| B2 | Head sensor clearing under per-run arming | §2.5 (ticket confirmed at disarm, no later arm on a clear sensor, both `_start_buffer` outcomes pause, precondition 4); §3.2 item 4; T7 |
| H1 | `ready` emits no driver event | §2.6 (conditional `ASSIST_ENDED`, decided by H-T2a; the 100 mm exposure stated); T11 |
| H2 | `ASSIST_DROPPED` lifecycle | §3.3 (error while stopping and `_supersede_acknowledged_stop`, abort, shutdown, recovery ~396/~427, select, restart); T7, T10 |
| H3 | Disarm stall at the molten strand | §2.3 pass criterion, fallback, WM+ difference; Q6 |
| M1 | Narrow margins; petg held definition | §2.2 one counter (petg 5 mm), what happens below 5.5 mm; T3; Q6 |
| M2 | Added time and commands | §2.3 cost bullet; H-T2b |
| M3 | `ASSIST_READY` is the ack | §2.3; H-T2b times ack and first `rollback_assisting` |
| M4 | H-T2d unassisted -100 | §6 stop criteria and H-T2d note |
| L1 | No raw device word in pause messages | §3.2 message; T7 |
| L2 | More T7 variants | T7 |

### Review 1 (c794a06, YES WITH CHANGES)

| # | Review item | Handled in |
|---|---|---|
| H1 | 40 mm held pull against an idle ACE 2 | §2.1-§2.2: assist off only around slow pulls; held limit |
| H2 | Clear cannot be awaited in the event callback | §3.1: `ASSIST_DROPPED` in the callback, clear in `rollback_assist_off` |
| 1 | Own limit for the held pull; watch hub and tangle switch | §2.2; H-T2b |
| 2 | §3 mechanics | §3.1 |
| 3 | Preconditions; assisted reverse out; rollback-only CRITICAL change | §3.2 |
| 4 | Evidence restated; A1 trace; time-to-drop | §1.2; H-T2d; H-T2a |
| 5 | Latency in the budget; stalls; slow arm | §1.6 interim limits; §2.3 |
| 6 | Last pull slow | §2.1 rule 4; T6 |
| 7 | Source unit's limits through `choose_tip`/`run_tip_shape`; pause not cancel | §2.4; T8 |
| 8 | T6/T7 variants; clear hardware test; refeed | T7; H-T2d; H-T2a |
| 9 | User-facing labels | header; §3.4; T9 |
