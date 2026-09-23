# Capture qualification: a staged, operator-driven workflow

Status: APPROVED by Codex 2026-09-18 (v4). Software plan; the hardware qualification row stays pending. Follows the round-2 plan (`2026-09-18-openace-phase3-hw-fixes-2.md`, R-D6): the
`capture:<head>:<step>` token gates every load, and the supervised qualification that earns it needs a
way to command single bounded steps. openACE has none today; `OPENACE_SELECT` is the only ACE motion
path and it is gated on that token.

Machine facts this relies on (ZR-Ultra, 2026-09-18): h0 inlet switch to gear nip measured at 25 mm by
the operator (sensor LED); `capture_mm: 35`, `capture_step_mm: 5` configured; the ACE 2 has a
spring-loaded filament buffer of about 14 mm travel and, on spool insertion, feeds on its own until the
buffer compresses and then retracts (operator observation). openACE cannot read the buffer: the ACE 2
status carries no buffer field, and a bounded feed reports done whether the length was fed or the
feeder rested on the buffer. So a person supervises every step, and every stage reports what it
COMMANDED, never what happened physically.

## Command grammar

```
OPENACE_QUALIFY UNIT=<unit> SLOT=<slot> STAGE=begin
OPENACE_QUALIFY TRIAL=<n> STAGE=advance MM=<mm>
OPENACE_QUALIFY TRIAL=<n> STAGE=pair MM=<mm>
OPENACE_QUALIFY TRIAL=<n> STAGE=stop
OPENACE_QUALIFY TRIAL=<n> STAGE=cleanup CONFIRM=1
OPENACE_QUALIFY TRIAL=<n> STAGE=resolve CONFIRM=1 RESULT=<clear|filament>
OPENACE_QUALIFY TRIAL=<n> STAGE=abort
```

- `begin` names the SOURCE `(unit, slot)`, which must be a wired destination; the head is derived from
  the wiring. `HEAD=` is not accepted. `begin` allocates a trial id `n`, monotonic within the Klipper
  session, and reports it. The trial FREEZES: the destination (unit, slot, head), the unit's session
  and identity key, the filament identity for the slot as it was at `begin` (material, nozzle
  temperature), and the head's `capture_mm`/`capture_step_mm`.
- Every later stage requires `TRIAL=n` equal to the OPEN trial's id; a stale or unknown id is refused
  even when unit and slot match a newer trial.
- Nothing in this command writes `verified_actions`, records a head as `loaded`, or declares success.
  The operator writes `capture:<head>:<step>` into `[openace]` by hand after assessing.

## Guards, split by what they protect

**G-move** (blocks NEW filament motion: `begin`, `advance`, `pair`, `cleanup`): `motion_enabled` true;
no active or unestablished print (lifecycle guard); the frozen unit connected with the same session and
identity key as at `begin`; no unresolved stop on the unit; no `_motion_uncertain` entry for this
trial; no other operation in flight (for `begin`: no operation and no open trial at all).

**G-escape** (`stop`, `abort`): NEVER blocked by G-move. They must work when a print has started,
`motion_enabled` was turned off, the mount was lost, the unit reconnected, or a stop is unresolved.
`stop`/`abort` issue the ACE stop and confirm it if the unit answers; if it does not, the unit's stop
stays pending under the existing rules and the report says so.

**G-assess** (`resolve`): nothing moves, so no motion guard; refused while the unit has an unresolved
stop or the trial has a `_motion_uncertain` entry -- `resolve` records the operator's assessment, it
never releases unresolved ACE stops or printer-motion uncertainty. Those go through `OPENACE_RECOVER`.

**C1 revalidation** (before the first move of `advance`, `pair`, `cleanup`; and before `begin`'s
FEED, after its own select and park): read fresh and refuse on any change, naming it: destination still
wired to the frozen head; the frozen identity unchanged (same material and nozzle temperature in the
identity store); the active extruder is the head's; `mounted(head)` true by the full predicate; the
toolhead within 0.5 mm of the park macro's target in the same offset frame (as built: the configured
park macro must declare `park_x`/`park_y`, the G90 target it moves to, read back against
`gcode_move.gcode_position`; an operator's own park macro without them is refused at `begin` by name);
and, before any extruder
move (`pair`, `cleanup`), the head's CURRENT temperature within `ready_band_c` of the frozen target
and its TARGET equal to the frozen target -- an OBSERVATION-ONLY check, `temp_observed_ready()`, that
never calls `set_temp`. A revalidation refusal does not reposition, reheat or continue: it reports
what changed and moves the trial to `stopped` (reservations held), issuing the ACE stop first if the
refusal came mid-stage.

**Edit guards.** The trial holds reservations under `qualify#<n>` on `head:<h>`, the unit slot keys and
`printer:motion`; `busy_resources()` reports them, so `OPENACE_WIRE`/`UNWIRE`/`UNMAP`/`SET_FILAMENT`
on that head or slot and `OPENACE_RESET_STATE` are refused while the trial is open, through the
existing Editor guards.

## The one transition table

| From | Stage | Guards | Commands (op ids `qualify#<n>:<stage>:<k>:ace|ext`, `k` never reused) | To |
|---|---|---|---|---|
| none | `begin` | G-move (no operation, no open trial); Q-preflight (below); head VERIFIED EMPTY | reserve; `operation = "qualify #n"`; select head (mount evidence); park (post-park mount check); quiet the head's sensor; `set_temp(frozen target)` non-blocking; C1; feed to the inlet edge (bounded `feed_to_sensor_mm`, sensor-terminated, confirmed stop) | `staged` |
| `staged`, `positioned` | `advance MM` | G-move; C1; `MM` whole in 1..`capture_step_mm`; `ace_positioning_mm + MM <= capture_mm` counting uncertain attempts | one bounded ACE feed of `MM`, confirmed stop | `positioned` |
| `positioned` | `pair MM` | G-move; C1 incl. `temp_observed_ready`; `MM` and bound as above | ACE feed `MM`, confirmed stop, then `printer.extrude(head, MM)` (the capture pair exactly as the load performs it) | `paired` |
| `staged`, `positioned`, `paired`, `stopped` | `stop` | G-escape | ACE stop (confirmed if possible); restore the head's sensor. Idempotent from `stopped`: re-issues the stop attempt, never erases pending obligations, the attempted-motion list or `_motion_uncertain` | `stopped` |
| `stopped` (no uncertainty) | `cleanup CONFIRM=1` | G-move; C1 incl. `temp_observed_ready` (only if `extruder_mm > 0`); no uncertain attempt and no `_motion_uncertain` entry (a trial with either goes to recovery, which closes it) | quiet the sensor (own scope); extruder retract `extruder_mm + 5` via `_OPENACE_ZRU_RETRACT MM=` (bracketed, 1..40) only if `extruder_mm > 0`; ACE bounded retract (`retract_mm`, the unload retract), confirmed stop; fresh inlet read; restore the sensor | `cleaned` |
| `cleaned` | `resolve CONFIRM=1 RESULT=` | G-assess | nothing moves. A FRESH inlet read first: `RESULT=clear` is REJECTED when the qualified inlet reads present (contradictory sensor evidence beats the operator's word), and when the read is unavailable the head stays `unknown` and the report names the limitation; `RESULT=clear` with a clear fresh read -> head `empty` with `Evidence.USER_CONFIRMED` (the operator supplies the DOWNSTREAM assessment the sensor cannot); `RESULT=filament` -> head `unknown` with the trial note | `closed`: reservations released, `operation` cleared |
| any open (`staged`..`cleaned`, `stopped`) | `abort` | G-escape | as `stop` (if not already stopped); restore sensor | `aborted`: head `unknown`; reservations released ONLY by `OPENACE_RECOVER` |
| any failed half-step | -- | -- | the qualification OWNS its terminal behaviour: it calls the shared stop/uncertainty bookkeeping (`_confirmed_stop`, `_motion_uncertain`, the unit's `stop_pending`) but NOT `_fail`'s release-and-end path -- reservations and `operation` stay held whatever the stop confirmation says; the submitted length is recorded as an `uncertain` attempt | `stopped` (reservations held) |

Head loaded state during a trial: `unknown` from `begin` until `resolve`, always. Cleanup's fresh inlet
reading is stored in the trial (`inlet_after_cleanup: true|false|null`) and reported; it is never
turned into a head state by the command.

**Recovery, one outcome.** `OPENACE_RECOVER` reports an open trial (`staged`..`cleaned`) as a
question naming the stages that can follow and changes nothing about it. For a trial that is
`stopped` with uncertainty (an `uncertain` attempt or a `_motion_uncertain` entry), `aborted`, or
dropped by a Klipper restart, recovery resolves the motion obligations exactly as for a failed
selection -- confirm the unit's pending stops, run the motion barrier for `_motion_uncertain` -- and
then CLOSES the trial: reservations released, `operation` cleared, head `unknown`, filament position
left to recovery's normal head assessment (`OPENACE_RECOVER HEAD=... CONFIRM=1` or the sensor). There
is no continuation of a recovered trial into `cleanup`: a trial recovery touched is over, and the
operator starts a new one if needed. A `stopped` trial WITHOUT uncertainty is not recovery's business;
it continues through `cleanup`/`resolve` or ends through `abort` -> recovery. Tests prove every exit
without a restart: `paired -> stop -> cleanup -> resolve`; `staged -> abort -> recover` (closed);
`stopped (uncertain) -> recover` (closed, obligations resolved first); `cleanup fails -> stopped ->
abort -> recover`; `restart -> recover asks and closes`; `stop` from `stopped` leaves the attempted
list and obligations intact; `resolve RESULT=clear` rejected with the inlet present, `unknown` with
the read unavailable.

**Q-preflight** (`begin` only, the actions the qualification actually performs, nothing else):
`change_tool` and `park` verified; `toolhead_sensor:<head>` verified (the edge feed ends on it) and the
head verified empty by a fresh `OPENACE_RECOVER`; adapter `extrude` and `retract` available;
`_OPENACE_ZRU_EXTRUDE` and `_OPENACE_ZRU_RETRACT` registered; frozen nozzle temperature finite and
`>= min_extrude_temp`; `capture_mm` whole > 0 and `capture_step_mm` whole in 1..10; the unit connected
with no pending stop. NOT required: `purge`, `wipe`, `purge_units`, the capture token. No token is
granted to get through preflight.

**C4 accounting.** Status `openace.qualification` = `{trial, open, stage, unit, slot, head,
frozen: {material, nozzle_temp, capture_mm, capture_step_mm, unit_session}, edge_feed_bound_mm,
ace_positioning_mm, extruder_mm, attempted: [{id, motor, mm, outcome: done|uncertain, kind:
edge|step|retract}], inlet_after_cleanup, note}`. `kind` (added in the build) tells the edge feed and the
cleanup retracts apart from the positioning half-steps; only `step` entries add to the two totals. A half-step submitted and then timed out, faulted or disconnected is an
`uncertain` attempt: its length counts toward the bound, and only `stop` and `abort` are accepted afterwards; the way out is `OPENACE_RECOVER`, which closes the trial.

**C2 sensor quiet.** `begin` quiets the head's sensor; `stop`/`abort` restore it; `cleanup` quiets and
restores within its own scope; a partial failure restores what was recorded and reports it.

## What the operator does (acceptance row `capture qualification`, h0)

1. Add `toolhead_sensor:h0`, `change_tool`, `park` to `verified_actions` and set
   `motion_enabled: true` (each its own row). Restart Klipper's config; run `OPENACE_RECOVER` so h0 is
   verified empty.
2. `OPENACE_QUALIFY UNIT=ace0 SLOT=0 STAGE=begin`. Note the trial id it reports. Watch the head select,
   move to the purge position, heat, and the ACE feed until the inlet LED lights.
3. `STAGE=advance MM=5`, repeated, watching the ACE buffer and the inlet. Five commanded advances equal
   the measured 25 mm but do NOT establish that the tip is at the nip: the ACE may have rested on its
   buffer during any of them. The operator establishes the staging condition themselves (the buffer
   compressing on an advance and staying compressed is the usual sign) and records it as an
   observation before authorising `pair`; the total is bounded by `capture_mm` regardless.
4. `STAGE=pair MM=5` once. Watch whether the buffer relaxes and the filament moves at the inlet. Both
   are observations, neither is guaranteed. Record them.
5. `STAGE=stop`. Assess. `STAGE=cleanup CONFIRM=1` authorises the retract attempt; read its report
   (commanded retracts, fresh inlet reading, "downstream not established"). Check the inlet LED and the
   ACE slot yourself, then `STAGE=resolve CONFIRM=1 RESULT=clear` or `RESULT=filament`, or
   `OPENACE_RECOVER` if anything is doubtful.
6. If step 4 was acceptable: add `capture:h0:5` to `verified_actions`, restart, `OPENACE_RECOVER`.
   The first load (`OPENACE_SELECT TOOL=0`) may then run, operator present.

## Implementation notes

- `openace/coordinator/qualify.py` (new mixin on the Coordinator): the transition table above, reusing
  `select_head`/`park`/quiet via the helpers `_change_filament` uses, `_motion`, `_confirmed_stop`,
  `_action("extrude")`/`("retract")` and the shared stop/uncertainty bookkeeping -- never `_fail`'s
  release-and-end path (the qualification owns its terminal behaviour); `temp_observed_ready(head,
  target)` is new and observation-only. Trial ids from a per-coordinator counter.
- Binding: `OPENACE_QUALIFY` in `klipper/extras/openace.py`: parse, `motion_enabled` gate for the
  G-move stages only (never for `stop`/`abort`/`resolve`), lifecycle guard likewise, then the
  coordinator. `busy_resources()` includes the trial. Status object as above.
- Adapter: `retract(head, mm, op_id)` (optional protocol method) running `_OPENACE_ZRU_RETRACT MM=`
  bracketed; the macro mirrors `_OPENACE_ZRU_EXTRUDE` with a negative move and a 1..40 bound.
- Tests: coordinator (each row of the table: guards, C1 refusals per changed condition -- rewired
  destination, identity edited, unit session change, active head change, mount lost, toolhead moved,
  temperature or target drifted -- without any `set_temp` call; TRIAL id binding incl. stale id after
  a newer trial; C4 uncertain attempt bounding and stage refusal; every exit listed; edit guards),
  full extra (registration, gates split by stage, status object), rendered macro test for
  `_OPENACE_ZRU_RETRACT`. Plan correspondence re-synced.
- Docs: acceptance step 3.3 rewritten to this workflow; the row records the step size qualified.
