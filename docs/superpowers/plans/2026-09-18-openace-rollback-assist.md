# ACE 2 rollback assist and supervised path calibration — APPROVED for implementation by Claude 2026-09-18 (Codex proposal; implementation in the next worktree)

First input: [pinned firmware review](../../research/ace2-firmware-assist-review.md).
Base a4241c3, not yet deployed at the last operator report. Plan/cross-review before implementation;
Claude owns git/deployment. Python3.8 floor, no new runtime dependencies or firmware changes.

## 1. Stop semantics before new assist motion

Extend the PTY model with two independently controlled start races: ACK before dequeue, and motor
setup after a stop. Reproduce the existing premature-confirmation possibility with a transient idle
sample followed by delayed motion. Retain session, operation, submission and post-ACK poll barriers.

Track request delivery state/time using the stable transport handle, not when a G-code call began.
Cancel unsent starts atomically. A safety abort sends priority STOP immediately even inside the
suspected window; it must never wait 250 ms before attempting safety action. For an already-written
recent start, retain uncertainty and arrange a bounded follow-up stop after the setup guard, followed
by fresh ready samples and a quiet observation interval. A normal sensor stop is also immediate:
delaying it could push filament past the sensor. The timing rule governs follow-up/confirmation.

Proposed qualification starting values: 300 ms setup guard and at least two post-follow-up idle
samples at the existing active polling cadence; these are test parameters, NOT a proven bound.
If actual start timing or required observations cannot be established by the deadline, retain
stop_pending/reservations and require recovery. Never convert an error, unknown or one early idle
sample into stop evidence. Detect subsequent unexpected motion and fault/pause even after apparent
completion; don't erase the ability to attribute a recently stopped submission prematurely.
Shutdown stays reactor-responsive and bounded: immediate stop plus follow-up only if time remains;
write/acceptance/confirmed-stop remain separate facts. No claims of guaranteed USB-loss stopping.
Existing stop hardware acceptance must be extended before reverse assist is authorized.

## 2. Directional driver and ownership contract

Use assist(slot, on, op_id, direction="feed") to preserve existing positional callers. ACE2 maps
explicit feed/rollback starts separately; off uses the common stop opcode and the stop protocol above.
V1 rejects rollback assist by name. No fabricated finite length/speed capability. Unit capability
reports protocol support separately from per-source hardware qualification.

Persist host-side armed ownership/direction across ready/assisting status alternation. Direction
change = confirmed off, then new start; never two owners on a slot. Uncertain start, NAK, malformed
status, 0x83, disconnect or timeout keeps/faults the corresponding lease and demotes loaded evidence
as appropriate. Stop/abort/recovery, reserved admission and shutdown must cover both directions.
Expose requested direction, armed state, raw slot word, last start/stop timing and actionable failure.
No background motion or automatic restart on reconnect.

## 3. Supervised qualification, then automatic unload

Add reverse-assist trial stages with the existing trial ID, frozen source/session/printer state,
unknown head record, reservations, inlet evidence and operator confirmation contracts. Start only
with the strand verified held by the extruder; never begin on a free strand or clear-inlet hub entry.
Trial: arm reverse assist, command one bounded extruder retract (first 1 mm, then qualified <=5 mm
steps, below the reported device speed), observe take-up, stop and confirm. Every extruder move still
requires fresh mount/park/thermal checks and a completed barrier. No forward move while reverse assist
is owned. A fault never launches alternating pairs automatically; recover/reassess first.

Required rows: held-strand idle; reverse steps without skipping; inlet-clear stop and resulting hub
position; ordinary stop near startup; abort/shutdown; USB loss; opposite-direction refusal; several
minutes of feed-assist idle watching raw state/0x83. Report operator observations separately from
commands and inferred firmware behavior. Per-source rollback_assist:<unit>:<slot> qualification is
explicit and never auto-written. The feed-assist idle-policy decision remains unchanged unless new
hardware evidence calls for an operator decision.

Automatic mode selection is explicit per source, e.g. unload_mode=pairs (default) or rollback_assist.
Both require the existing tip-shaping and source-clearance qualification. Run the full operator tip
macro with assist OFF as previously qualified; it contains mixed moves, so reverse assist must not
span that macro. After it returns, arm reverse assist only for monotonic extruder retraction. Stop
on the fresh inlet-clear event or any fault, complete the extruder barrier, and confirm assist off
before any bounded mode-1 clearance command. Tip release from the gears makes free-strand behavior
possible: qualify this transition explicitly rather than calling buffer regulation a distance bound.
Use the existing reverse envelope, source-clearance reference/budget and no-new-source-feed-on-failure
rules. Alternating pairs remain a separately qualified selectable fallback, not an automatic error
recovery. Hardware that cannot meet the stopping contract stays on the manual/pair path.

## 4. Path measurement: separate supervised calibration

A proposed measure_path workflow reserves BOTH sources and their shared head, freezes topology,
identities/sessions and counts, and refuses printing or competing motion. Source B receives one
operator-authorized <=5 mm bounded feed at a time under a fixed cumulative budget; a motion_done is
not collision evidence. Stop at operator-observed compression, record the witness and uncertainty,
and refuse further collision pushes. Clear A through the already qualified/manual D16 route; do not
require the automatic clearance recipe being calibrated.

Before measuring B's travel to the inlet, establish a witnessed physical datum after releasing A:
buffer relaxation can move the strand without any new command. With no such datum, report only an
uncertain calibration estimate; do not save it as a measured distance. Step B to a qualified fresh
inlet edge, recording commanded total and resolution separately from observed travel. Operator
reviews margin and final clearance trial for EACH source before accepting configuration/tokens.
A shared head-side trunk can share an estimate only after geometry is confirmed. No automatic
propagation of per-source qualification or silent config writes. Restart/abort loses continuation;
retain an operator handoff and require recovery, never resume collision motion automatically.

Implement stop/directional support first. Keep measurement as a separate task after cross-review of
its physical datum and paired-source reservation model; avoid coupling this unqualified technique to
rollback-assist bring-up. If no defensible datum is available, support a direct physical measurement
plus supervised validation rather than presenting step counts as measurement.

## 5. Review and gate

Tests: real codec mode3 bytes; V1 refusal; admission/direction changes; armed-ready state; both stop
races, canceled unsent starts and late replies; abort inside guard; timing/deadline/shutdown limits;
unknown/error never idle; wrong source/session callbacks; lease cleanup and retained uncertainty;
reverse trial bounds/thermal/barrier behavior; no forward motion under reverse ownership; automatic
mode selection with default pairs and no implicit fallback; existing unload and feed-assist regressions.

Source/tests remain our implementation, not copied firmware. If upstream snippets become necessary,
record their exact origin and licence notices first. Update provenance/acceptance rows and sync the
correspondence manifest; make lint test on 3.8/3.9/3.11/default. Cross-review implementation before merge;
live motion waits for the operator's supervised session. No current hardware row is upgraded by this
plan or by simulator results.
