# ACE2 buffer assist and invalidating an incorrect loaded record

Status: APPROVED by Claude, including the supervised clearing addition below.
Base: `7880d71`, worktree/branch `assist`. Python 3.8; no new runtime dependencies.

## Problem and evidence

ZR-Ultra, ACE2 V1.1.31, operator/Claude reports dated 2026-09-18:

- Capture trial 3 passed on h0: T2 -> T0, park, target 220 C, inlet edge and confirmed stop;
  five 5 mm advances; buffer movement about 1–2 mm at 25 mm; pair at 30 mm extended the buffer
  about 5 mm on the ACE half and retracted it on the extruder half. Cleanup left the inlet clear;
  operator resolved clear. `capture:h0:5` was recorded.
- The following `OPENACE_SELECT TOOL=0` completed in 65 s and recorded verified loaded(BOTH),
  but **no material emerged during the 100 mm push**, the extruder clicked/skipped and the buffer
  did not move. D9: the idle ACE holds filament; the capture pair's supplied slack was not enough
  for the unassisted load. The nozzle-load acceptance row is FAILED/unqualified, not passed.
- D8: after Klipper restart its active extruder defaults to `extruder` even with a different head
  mounted. The existing mount guard refused correctly; vendor `T<mounted>` reconciled it. Record
  this defect; changing the adapter's head authority is a separate reviewed fix.
- Trials 1–2 closed through recovery. One long ACE feed stopped at its remembered path length
  short of the inlet; another feed reached it. Do not add blind automatic feed retries here.

Buffer regulation is the requested operating principle, not a proven length limit or USB-loss stop.
The operator wants assist whenever the selected head is loaded, including idle/paused time.

## Contracts

### 1. Correct a wrong loaded record without guessing

`OPENACE_RECOVER HEAD=h0 FORGET=1` is an explicit invalidation path, separate from ordinary recovery.
Require a named existing head and literal `FORGET=1`; reject CONFIRM/UNIT/SLOT combinations and active
jobs, active qualification trials or in-flight operations. It never reopens units, moves the printer,
reads an inlet-clear state into `empty`, or immediately re-confirms the old identity. Mark the head
UNKNOWN and clear its logical purge provenance even if a subsequent assist-stop attempt fails.
If this head owns assist, request its confirmed stop; preserve all unresolved stop/motion reservations
on failure. An already-unresolved obligation is never erased by FORGET. Report the head as unknown.
This command works with motion disabled, making today's incorrect h0 record correctable first.

### 2. Capability and qualification are explicit

Add ACE2-only `assist_mode: buffer`; default stays `disabled`. Expose the mode and its limitation in
status: **device buffer regulated; no finite length/time bound; USB-loss behavior not established**.
Keep `assist_device_bounded=False` and `stop_survives_disconnect=False` unless independent evidence
actually establishes those properties. Do not rename buffer regulation into either guarantee.
V1 behavior stays unchanged. Mode selection and `motion_enabled` authorize supervised qualification;
a separate per-source `assist_buffer:<unit>:<slot>` verified-actions token authorizes normal loads.
That token is earned only after the hardware rows below and operator acceptance of the USB-loss
outcome. A firmware/device change invalidates the applicability of that evidence.

Buffer-required ACE2 loads refuse before selection/unload when mode or source qualification is absent;
never silently fall back to unassisted `finish_load`. Direct filament and other generation policies
retain their existing behavior. Merely registering a token never detects a stall or proves nozzle flow.

### 3. Assist has an owner beyond a selection's lifetime

Start destination assist **after successful capture and before finish_load**, and wait for a correlated
successful device ACK before any further extruder push. Queuing bytes is not successful activation.
The start request has a bounded deadline; NAK, timeout, disconnect or abort fail the load, demote the
head and retain any unresolved stop obligations. No `loaded` success on a failed assist start.

After a successful load, keep a session-bound assist owner for `(head, unit, slot)` independent of the
selection operation and its `_end_op` cleanup. Persistent buffer assist is not a bounded feed: no
120 s driver move expiry or 180 s selection timer may silently turn it off while extrusion continues.
Keep request/stop deadlines; report the assist owner, session, mode, qualification and fault state.
Steady assist uses the normal <=0.5 Hz device status cadence; bounded start/stop confirmation may use
existing active polling. Track ownership and faults even when the buffer is full and motor is idle;
a ready/nonmoving sample alone must not discard an enabled-assist owner.

Policy is **active loaded head**, consistent with the requested stop-before-select-away rule:
- Stop the previous head's assist with confirmed stop BEFORE selecting another physical head.
- Restart assist on returning to an already-verified loaded ACE2 head before selection succeeds.
- Same destination selection is idempotent: do not duplicate a live assist start.
- Stop and confirm before unload preparation/retraction; unload physics remains separately unqualified.
- Pause and normal print completion do not stop a healthy active-loaded assist. Abort/cancel do.
- Assist owns its unit resource (unit-wide until concurrent-slot capability is qualified); editing
  affected wiring/identity is refused while owned. It does not hold printer:motion while printing.
  A selection preflights first, then stops/transfers the prior assist owner before taking the needed
  operation reservation. No overlapping feed/retract/assist on an unqualified unit.

Abort, cancellation, FORGET and disconnect must address persistent owners even without a running
selection. An assist fault/link loss demotes affected heads, records unresolved stops, and schedules
an existing vendor PAUSE for an active print from the reactor (never from a transport thread).
Pause remains subject to the documented G-code mutex limitation; do not claim instantaneous extrusion
stop. Report the fault even when pause cannot run. Never auto-resume assist or the print.
Shutdown issues assist-off plus the reserved stop path directly (no G-code mutex), using the existing
bounded delivery wait; written != accepted != confirmed. Stop commands remain callable even when
starting assist is disabled. On restart/reconnect, loaded state remains unverified and assist never
auto-starts; recovery confirms assist-off/stop obligations before allowing a new owner or motion.
Unconfirmed stops retain ownership/reservations and block reuse. Existing correlated stop evidence,
operation cancellation and printer-motion uncertainty rules remain in force.

### 4. Supervised qualification without granting its result in advance

Extend `OPENACE_QUALIFY` rather than create an unreserved raw-motion command:

| From | Stage | Action / result |
| --- | --- | --- |
| paired | `assist_begin` | Require buffer mode, motion opt-in, existing capture qualification for this head, and all frozen trial/mount/park/session guards. Start assist and await ACK; retain trial reservations; enter `assisting`. Does not require the new assist token. |
| assisting | `assist_pull MM=100` | Revalidate barrier, mount, park and observed temperature immediately before a bracketed extruder-only move. Positive bounded MM, within existing extrude-only limit; use existing provisional attempt and printer-motion uncertainty handling. Remain assisting. |
| assisting | `assist_end` | Confirm assist-off/stop, restore sensor scope; enter stopped, keep head unknown and reservations held. |

Existing stop/abort must also stop assist; they cannot be blocked by move guards. The webhook abort
works throughout. Track assist-pull extrusion separately from capture distances; never let it authorize
more capture. After an assist trial, disable automatic capture cleanup (its retract limit is 40 mm,
not an unloading strategy for a 100 mm hotend load). The exit is confirmed stop -> abort -> recovery,
with explicit operator filament assessment/manual clearing as necessary. No automatic retraction,
empty inference, loaded inference or qualification token is produced by these new stages.

### 5. Hardware rows and remaining limits

Run only with the operator at the printer, from a held qualification trial at the nip:
1. Assist enabled, extruder idle for 60 s: observe buffer/motor, no creep or accumulating filament;
   record raw status while regulated/idle. A host timer is not the physical limit.
2. Pull 100 mm at the tested load rate with the nozzle at 220 C: buffer regulates, no skipped gears,
   and record actual nozzle extrusion. This is required to qualify the load push, not just command
   completion. Record chosen load_mm separately from inlet-to-nip capture distance.
3. USB unplug while assist is enabled: observe what the ACE actually does, including whether it
   remains buffer-regulated or stops; check openACE disconnect, unknown loaded state and retained
   obligations. Stop/clear physically as required before reconnect; no blind resumed motion.
4. Reconnect/recover: no auto-start; confirm assist-off and idle before releasing obligations.
5. Normal assisted load, idle, select-away/back, abort and shutdown: check ownership and stopping.

Idle-buffer observations do not prove response to a broken/stuck buffer. If USB loss leaves assist
running, keep `stop_survives_disconnect=False`; record that result and obtain operator acceptance
before the production token/unattended printing. No stall or nozzle-flow sensor is invented: software
success still proves commanded motion and existing sensors, not measured nozzle extrusion.

## Implementation order and checks

1. FORGET command/core behavior and tests, independently usable before assist qualification.
2. Driver/config/status for buffer mode, bounded ACK/stop and long-lived assist tracking; emulator
   support for regulated-idle status, refusals, timeouts and disconnects.
3. Coordinator ownership and select/unload/abort/recovery integration; normal loads fail without
   qualified assist. Keep changes to existing assist plumbing where possible; separate owner lifetime
   from existing transient bounded-assist timers.
4. Qualification stages and full-extra command-path tests; rendered extrusion macro and trial exits.
5. Acceptance rows: trial 3 capture PASSED; D9 load commands complete but nozzle loading FAILED /
   load_mm UNQUALIFIED; D8 recorded with workaround; assist rows pending until actually exercised.
6. Sync correspondence (`SECTION_FOR` if new files), `make lint test` across four configured venvs;
   report changed files, counts and deviations. Claude reviews/commits/deploys. No git writes by Codex.

Regressions must cover no push before assist ACK; failed start never marks loaded; no fixed timer
expiry during >180 s enabled assist; steady polling budget; select-away stops before vendor motion;
reselection restarts; same destination idempotence; same-unit resource conflicts; abort/cancel with no
selection; shutdown bounded delivery and uncertainty; stale-session/timer callbacks; disconnect and
recovery; FORGET retaining obligations without re-confirmation; qualification failure/timeout exits;
100 mm trial pull cannot enter capture cleanup; state-unknown handling after an extruder failure.

Approval covers the new capability semantics, active-loaded policy, production token and three
supervised qualification stages. Implementation starts only after Claude's review response.

## Approved addition: clear today's unknown, inlet-present path

`OPENACE_QUALIFY UNIT=ace0 SLOT=0 STAGE=clear CONFIRM=1 MM=40` opens a held trial only
from UNKNOWN with fresh qualified inlet presence. MM is an explicit integer 1..40; there is no
assumed insertion distance. The operator first establishes the correct mounted head, purge position,
and identity temperature. The command never selects/repositions/heats from this uncertain path:
it settles motion and rechecks mount/park/session/observed temperature before the extruder retract,
then revalidates before the bounded ACE retract. Both use existing provisional attempt accounting,
correlated completion/stop, sensor quiet/restore and motion-uncertainty handling. It records the
fresh inlet result but leaves the head UNKNOWN and reservations held. Only the existing explicit
resolve/recover exits can assess downstream filament. Failures leave a stopped trial and holds.
This is not a general hotend-unload operation or proof that the downstream path is clear.
