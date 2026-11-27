# Recovery-first load and unload retries

**Status: SUPERSEDED (2026-09-29) by [recovery-tracks](2026-09-29-recovery-tracks/00-README.md).** Formerly approved with changes. This is stage 5 of
[`2026-09-29-load-verification-impl.md`](2026-09-29-load-verification-impl.md), expanded after the first
hardware verification and the physical hub stall on the same day. It supersedes the older inner
`load_retries` / `unload_retries` behavior. It does not change the stop engine, target action contracts,
or the stage-4 verification classifier.

## Hardware evidence and governing rule

The first real purge verification passed: the target reported 100 mm, while the ACE sampler proved a
118 mm conservative lower bound over six counter-reset epochs. That validates the multi-burst window.
The preceding swap exposed a different problem. Green stopped around 450 mm; recovery extended pink
four times by 100 mm, and every incoming retreat commanded its accumulated forward distance plus a
margin. Both tips ended almost outside their ACE feeders. Removing and reseating the spools then erased
the configured identities, so RESUME could not load either one.

The invariant for this design is:

> Every recoverable load or unload failure runs one bounded, evidence-driven recovery protocol. If
> recovery cannot restore a known retry position, openACE pauses with the actual positions and explicit
> instructions. It never responds to a filament-path failure by pulling either source out of its feeder.

A swap failure is not a reason to end a print. Native Klipper machine-safety failures may still shut the
printer down; openACE must not turn those into a recoverable filament pause or conceal them.

## 1. Physical coordinate ledger and safe floors

The retry code needs positions, not accumulated command totals. Each selection freezes a
`SourcePosition` for every source it may move:

```text
SourcePosition {
  destination,
  session, device_identity, configured_filament_identity,
  origin,                       # measured coordinate at operation entry
  forward_mm, reverse_mm,       # measured, never commanded, totals
  coordinate_mm,               # forward from origin; may be negative
  feeder_to_inlet_mm?,          # best qualified route-length evidence
  max_reverse_from_inlet_mm?,
  floor_evidence,               # session_reference | configured_route | learned_plus_cap
}
```

The ledger consumes only driver-accepted finite-move observations. A command, timeout, or requested
length never changes the coordinate. The existing `source_forward[source] = 0` resets in
`adaptive_flow.py:384,458` are replaced by measured coordinates.

### Safe floor

For each source, `max_reverse_from_inlet_mm` is frozen before motion:

1. Prefer the session-correlated forward-arrival reference already maintained by selection. The reverse
   floor is `feeder_to_inlet_mm - feeder_hold_mm`.
2. Otherwise use an explicitly configured feeder-to-inlet route length with the same hold margin.
3. If neither exists, permit no more than `baseline_clearance_mm + max_clearance_extension_mm` from the
   inlet. This fallback is deliberately relative: it may solve a branch that is slightly longer than
   the learned hub clearance, but cannot walk backward by four fresh 100 mm extensions.

`feeder_hold_mm` is an installation fact: the length that must remain downstream of the ACE drive so
its gears still own the filament. It belongs under `[openace_path <unit>:<slot>]`, with a conservative
system default documented for ACE hardware. `feeder_to_inlet_mm`, when configured, is also per source.
The fallback `max_clearance_extension_mm` defaults to **100 mm total per selection**, not per retry.
No default may claim more physical knowledge than these bounds provide.

Before every reverse command, the executor clamps its requested amount to the remaining distance above
that source's floor. A request that would cross the floor is not partially improvised: it parks at the
floor if positive measured travel can do so, records `floor_reached`, and ends that recovery branch.
Crossing or losing the floor evidence is a safety-class failure and pauses without another reverse.

### Occupant extension

Today's `_extend_occupant_clearance` (`adaptive_flow.py:494`) appends another fixed 100 mm each time.
It becomes an absolute target:

```text
extension_target = min(
    baseline_clearance + max_clearance_extension_mm,
    max_reverse_from_inlet_mm,
)
extension_remaining = extension_target - measured_occupant_clearance
```

The occupant may approach this target in smaller observed chunks, but all retries share the same target
and cumulative budget. Reaching it without clearing the target path exhausts occupant recovery. A
successful swap may save the larger measured clearance, as today, but never a value beyond the frozen
safe floor.

### Incoming backoff without drift

The incoming source gets one `incoming_park_coordinate` at attempt entry, normally its measured
coordinate before entering the shared path. Contact recovery returns to that coordinate. It does **not**
command `forward + hub_spring_mm` on every retry.

`hub_spring_mm` is used once to define a shared-path-clear target when the attempt origin is not already
proved outside the merger. Subsequent commands request only the measured shortfall to that same target.
Encoder overshoot updates the coordinate; it is never discarded by resetting `source_forward` to zero.
Thus a 30 mm over-read on four attempts does not become 120 mm of hidden reverse drift.

## 2. Defined pause parking

Every exhausted retry path runs `park_failed_swap()` before pausing. It is a typed recovery plan under
the selection operation and shares its cumulative motion, time, and command budgets.

The desired terminal positions are:

- **Incoming:** at its frozen `incoming_park_coordinate`, or at the closest proven point on the
  feeder side of the merger, never below its feeder floor.
- **Occupant:** at its original post-unload clearance baseline. If recovery extended it, restore only
  the measured extension by a finite forward move, and only after the incoming source is confirmed
  outside the merger. It remains behind the hub and still held by its feeder.
- **Head:** sensor clear. The loaded registry remains durable unknown.
- **Assist:** off with a confirmed stop. Any unconfirmed stop becomes a recovery obligation and no
  additional filament motion is attempted.

Restoring the occupant is a movement toward the hub, so it is optional, not wishful. It runs only with
an unchanged session/device/identity, a positively present slot, a clear inlet, no device fault, and a
known incoming park. If any prerequisite or move fails, openACE leaves both sources at their last
measured coordinates and records that exact degraded park.

The pause record gains a plain `retry_park` DTO:

```text
{
  incoming: {source, coordinate_mm, target_mm, floor_mm, state},
  occupant: {source, clearance_mm, baseline_mm, floor_mm, state},
  inlet: clear | present | unreadable,
  assist: stopped | unresolved,
  action: "reseat <unit>:<slot>, check the hub and head tube, then RESUME"
}
```

Messages name the specific source and whether it is `parked`, `at_safe_floor`, or `position_uncertain`.
RESUME validates this DTO against the same session, unit identity, routing, filament identity, slot
presence, and sensors. A valid park begins a fresh outer attempt set from those coordinates. An invalid
park first runs recovery; it never assumes that either source returned to its original position.

## 3. Filament identity survives removal

Configured identity describes the operator's slot assignment, not the momentary presence switch.
`SLOT_REMOVED` must therefore stop deleting a non-RFID identity. The current job-only exception in
`recovery.py:230-239` becomes the general rule:

- A user/config/slicer identity remains assigned across removal, power loss, reconnect, and reinsertion.
- Presence changes independently among `present`, `empty`, and `unknown`; an empty slot is never treated
  as loadable merely because it retains an identity.
- A new RFID tag with a distinguishable identity replaces the retained assignment through the existing
  RFID precedence rule. An RFID mismatch while a retry is paused invalidates that retry and asks the
  operator to confirm the new spool.
- An explicit operator edit, `FORGET`, reset, or tool/source deletion removes the assignment.
- A non-RFID reinsertion keeps the assignment. This includes a spool reseated while openACE is paused,
  so RESUME does not require re-entering material and temperature.

For auditability, status distinguishes `identity_retained_while_empty` from a presently detected RFID
identity. Persistence continues to store the configured identity; no new identity is inferred from a
presence edge.

## 4. Successful selection clears its stale fault

The binding currently has one broad `last_error`, written by persistence, connection, assist, and
selection paths. A successful selection must clear the stale pause/failure that it just recovered from,
but must not erase an unrelated disk or configuration warning.

Add origin and generation to errors (or split `last_fault` from durable warnings). A paused selection
records its error id in the pause record. Successful terminal `Commit` clears:

- that selection's pause record;
- its pending typed fault/latch;
- `last_error` only when the error's origin/generation is the completed selection or its RESUME.

It does not clear persistence failure, unsupported-target warnings, unit-replacement refusal, or a
newer asynchronous fault. Tests cover ordinary retry success, RESUME success, and a newer error arriving
while the selection yields.

## 5. Complete recovery classification

Every terminal condition is classified from typed motion/action/stop/evidence objects. Message text is
never the classifier. All filament failures end in one of: `retry`, `park_then_retry`,
`recover_then_pause`, or `park_then_pause`.

### Load paths

| Failure | Programmed recovery | Terminal behavior |
|---|---|---|
| Source absent or presence unknown | Re-read after bounded settle; if reconnect is pending, wait/reopen once | Pause, retain identity, ask to reseat, RESUME |
| Missing material/temperature identity | No motion; preserve slot assignment | Refuse before start or pause with exact field; never halt |
| Park, mount, heater, or sensor-quiet failure | Confirm printer motion barrier; restore sensor mode; stop assist | Pause; RECOVER if motion evidence is held |
| Finite feed shortfall/no progress | Measured pull-back to attempt park | Retry within `load_attempts` |
| Adaptive contact or hub obstruction | Incoming to absolute park; one bounded occupant extension | Retry; then park both and pause |
| Arrival envelope exhausted / inlet never trips | Incoming to absolute park | Retry only when pull-back is complete; otherwise pause |
| Capture shortfall or failed extruder step | Stop assist, run material-aware unload recipe for attempted filament, confirm clear inlet | Retry; uncertain target motion pauses |
| Assist start rejected before acceptance | Confirm no owner/motion; finite-feed fallback only when supported by the load mode | Retry or pause without movement |
| Assist accepted but stop/start state uncertain | Confirm stop through executor; retain stop obligation on failure | RECOVER then pause; never another filament move |
| `finish_load` target action fails | Preserve partial target report, confirm barrier/assist, unload attempted filament when safe | Retry only after complete cleanup; otherwise pause |
| Verification `failed` | Stop owner, material-aware unload of attempted filament, park source | Retry within `load_attempts` |
| Verification `unsupported`, `unverified`, or `disabled` | No retry (absence of evidence is not negative evidence) | Commit as approved in stage 4 |
| Disconnect/session/device/route/identity change | Cancel pending work, reopen/recover stops, revalidate frozen selection | Pause and RESUME after recovery |
| Device error | Driver `recover_error` when declared, then confirmed stop and revalidation | Pause if recovery does not establish idle |
| Persistence failure before first motion | No recovery motion | Refuse the selection; print never starts |
| Persistence failure after motion | Keep live state and durable unknown; do not claim success on disk | Pause with persistence repair instruction |

### Unload paths

| Failure | Programmed recovery | Terminal behavior |
|---|---|---|
| Inlet not present before tip shaping | Re-seat through bounded arrival using the same source | Retry within `unload_attempts`; then pause |
| Feed/rollback assist cannot be confirmed off | Executor stop/retry and recovery obligation | RECOVER then pause; no tip shaping |
| Heater/mount/park prerequisite changes | Barrier, restore sensor state, stop assists | Pause |
| Tip-shape or unload-prep action rejects before motion | Revalidate and retry action | Retry within `unload_attempts` |
| Tip-shape action raises or barrier is uncertain | Stop rollback assist; retain printer-motion hold | Pause; do not guess the molten tip position |
| Inlet does not clear during paired/assisted reverse | Re-seat to present, then repeat the complete unload attempt | Retry within `unload_attempts` |
| Partial ACE or extruder reverse | Credit measured/completed travel and command only the remaining amount | Retry remaining envelope; never replay the full distance |
| Hub-clearance retract stalls | Continue measured remainder within the source floor and shared budget | Retry; then leave source at safe floor and pause |
| Slot becomes empty during reverse | Stop immediately; position is uncertain but identity remains configured | Pause, ask to reseat, RESUME |
| Sensor edge disagrees with fresh level | Bounded settle and one fresh observation; never invent an edge | Pause if still inconsistent |
| Stop timeout, disconnect, device fault, identity/session change | Executor/driver recovery, no further filament movement | Pause with held obligation |

No swapping condition in these tables intentionally raises through virtual SD or cancels a print. A
protected macro is unwound into the existing pause boundary. The only propagation outside this policy
is a native Klipper safety/shutdown condition (MCU shutdown, heater safety, impossible kinematics,
printer command infrastructure unavailable). Corrupt startup configuration is refused before a print;
it is not a mid-print halt.

## 6. Outer attempt loops

### Load

`load_attempts` counts complete attempts, including the first. One attempt is:

1. validate the frozen source and physical ledger;
2. arrive at the inlet;
3. capture;
4. establish regulated assist;
5. run `finish_load` and classify verification;
6. either commit, or cleanly unload and park the attempted filament.

The old `_assist_load` retry and `adaptive_flow.py:469-489` correction loops become progress inside the
current attempt with one shared correction/extension cap. They do not refresh budgets. A verification
failure consumes exactly one outer attempt. Cleanup is one material-aware unload, not an invocation of
the ordinary `unload_attempts` loop.

All outer attempts share explicit parent budgets:

- one absolute selection deadline;
- cumulative forward and reverse travel per source;
- cumulative occupant extension;
- total command count;
- the frozen feeder floors.

Per-attempt progress state resets only after cleanup reaches its defined park. Learned clearance is
saved only after the terminal successful attempt. After `load_attempts` retryable failures,
`park_failed_swap()` runs and the print pauses with the attempt table and parking DTO. RESUME starts a
fresh set of attempts but does not reset physical coordinates or cross a feeder floor.

### Unload

`unload_attempts` counts full unload attempts for the original occupant. Re-seat-and-repeat consumes an
attempt. A clearance continuation that merely commands an observed remainder remains within the same
attempt. The load loop never repeats the departing filament's unload: once the old source is confirmed
clear, all later retries concern only the incoming source.

### Retry result record

Each attempt produces a compact DTO:

```text
{attempt, stage, classification, source, measured_position,
 verification?, cleanup, park, reason}
```

The public status keeps compact records; detailed motion/stop evidence stays in bounded logs. The pause
message summarizes the attempts without duplicating the full diagnostics.

## 7. Staging and acceptance

1. **Characterize coordinates.** Pin the current live stall sequence, overshoot accumulation, removal
   identity behavior, and pause/RESUME status before changing motion.
2. **Coordinate ledger and floors.** Introduce the per-source ledger and absolute reverse targets.
   Replace cumulative occupant extensions and relative incoming retreats. No retry-count change yet.
3. **Parking plan.** Implement and test incoming park, occupant restoration, degraded park, and pause
   DTO. Hardware gate: induce one bounded contact without a print and confirm both tips remain feeder-held.
4. **Identity retention and error ownership.** Preserve configured identities across removal and clear
   only the recovered selection error on success. No hardware motion change.
5. **Typed recovery matrix.** Replace reason-string retry decisions in select/unload with typed outcomes.
   Independent review is required for stop, recovery, and macro-unwind paths.
6. **Outer loops.** Enable `load_attempts` and `unload_attempts`, remove the legacy inner counters, and
   consume stage-4 verification `failed` as retryable negative evidence.
7. **Cleanup.** Remove legacy message classifiers and fields; add AST guards against reason-text motion
   classification and command-distance position accounting.

Required tests include:

- measured overshoot across repeated contacts never moves the incoming source below its one frozen park;
- four extension requests cannot exceed the single cumulative extension cap;
- every pause outcome either has both sources parked or explicitly says which position is uncertain;
- removal/reinsert retains a non-RFID identity while idle, printing, and paused; different RFID wins;
- a successful RESUME clears its own stale error but not a newer or persistence error;
- every row of both failure tables exercises its recovery and terminal decision;
- `n-1` failed verifications then pass; `n` failures park and pause; RESUME gets a fresh outer count;
- no inner probe/correction/unload loop multiplies the configured outer attempts;
- persistence and loaded state remain unknown from first motion through cleanup or terminal commit;
- no recoverable load/unload fault escapes to virtual SD as a print-ending error.

Hardware gates, in order: safe-floor contact test, one failed-verification cleanup/reload, standalone
five-attempt exhaustion with manual reseat and RESUME, then the monitored multi-swap print. Each gate
records measured coordinates, floor headroom, stop obligations, retained identities, verification, and
the final assist-owner state.

## Review changes (Claude, 2026-09-29) — binding

1. **Identity retention scope.** The operator decided on 2026-09-20 that outside a print a removed
   spool's identity is dropped. Keep that default, but widen the retention predicate from "a print
   exists" to "a print exists **or** a failed-swap pause/park record is open for that slot". The live
   stall was a standalone swap, and the operator must be able to reseat and RESUME it without
   re-declaring material. Section 3's "always retain" is narrowed to this; RFID precedence is unchanged.
2. **Persistence failure before first motion mid-print** must not raise through virtual SD. Before a
   print it refuses; during a print it pauses with the repair instruction (no motion was made, so both
   sources are trivially parked). No row in either table may end a print.
3. **Standalone (no print) terminal behavior.** Where the tables say "pause", a standalone command
   parks identically, records the same `retry_park` DTO, and reports a G-code error; RESUME's
   equivalent is re-issuing the command (or `OPENACE_RECOVER`), which validates the DTO exactly as
   RESUME does.
4. **Ordering in contact recovery (hub jam rule).** Within one contact recovery the incoming source
   reaches its park (outside the merger, confirmed by measured travel) **before** any occupant
   extension moves, and the occupant restoration in `park_failed_swap()` likewise waits for that
   confirmation. State this as an invariant with a test.
5. **Concrete defaults.** The implementation must name numbers: `feeder_hold_mm` default
   (conservative; propose a value from the ACE geometry and document it), and
   `max_clearance_extension_mm` = 100 total per selection. `load_attempts` = 5 and
   `unload_attempts` = 5 stay as parsed in stage 1.
6. **Invalid park on RESUME.** "First runs recovery" means: treat any source whose slot saw a
   removal/insert edge, or whose coordinate is `position_uncertain`, as unknown position; discard its
   session floor reference (fall back to the relative floor); and re-establish position only by a
   fresh forward arrival to the inlet. Never reverse a source of unknown position.
7. **Status note.** `load_verify.of` must reflect the live `load_attempts` only once stage 6 enables
   the outer loop; until then it reports 1.
8. **Process.** Each stage is test-first and lands as its own commit. Stages 2, 3, 5 and 6 need an
   independent (non-implementer) review before deploy. The stage-3 hardware gate is run with the
   operator present.
