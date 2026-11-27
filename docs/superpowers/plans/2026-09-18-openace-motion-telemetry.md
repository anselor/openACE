# ACE 2 per-move telemetry — approved

Sections 1–5 approved before implementation; schema-driven conservative refinement below.

## 1. Scope and evidence

Add read-only GET_FEED_INFO capture to ACE 2, published per slot. No calibration,
collision detection, new motion command, SET_FEED_CHECK change, runtime dependency,
or hardware qualification claim. ACE 1 remains unchanged/unsupported for this surface.
Python 3.8 remains the floor. Macro bodies do not change.

Primary evidence: Simon-CR/ace2-pro-firmware-research at
`87c6c3bb172c815d798bf6c1ba9b4bc6473b44e3`,
[docs/08-motion-and-preload.md](https://github.com/Simon-CR/ace2-pro-firmware-research/blob/87c6c3bb172c815d798bf6c1ba9b4bc6473b44e3/docs/08-motion-and-preload.md),
sections 1, 3 and 4. It reports per-operation counter resets, motor-side steps and
length, filament-side decoder already in mm, approximately 1.2342 mm encoder
quantization, motor steps' +6 offset, and possible torn counter reads. These are
source-reported firmware properties, pending our own marked-filament checks.
Reference evidence only; no upstream code vendoring.

## 2. Decode and record contract

Audit the existing cmd 76 decoder against the pinned schema/handler evidence before
changing it. Preserve lane positions and all three siblings: `steps`, `length`,
`decoder`; expose explicit units (decoder_mm, motor_length_mm, motor_steps) without
applying the encoder scale a second time. Preserve field validity/absence, rejecting
wrong wire types, duplicates, non-finite values and truncated nested messages as
unavailable, never silently shifting lanes or fabricating a valid all-zero sample.
Apply omitted scalar zero defaults only where the pinned schema establishes them
inside a valid lane message; an absent lane is unavailable. Record unresolved schema
questions conservatively instead of guessing. Test positive, negative and zero values.

Each slot retains bounded state: current capture and last completed record, not an
unbounded history. Record unit/session, firmware identity, a driver-owned monotonic
move generation, operation id, direction/kind, requested distance where finite,
start-write time when available, read request/receipt times, completion cause,
raw decoded siblings, validity/reason, and classification. Requested distance is
commanded distance, not travel. Historical records are explicitly stale on disconnect
or reconnect; stale callbacks cannot replace a newer record. Use copied status data.

## 3. Capture ordering and safety

For a finite move, take one read after the existing normal-completion observation,
or after its existing confirmed stop when interrupted. For assist, capture at
confirmed stop only; label it an assist-session observation with no finite requested
travel and no whole-session displacement guarantee (firmware may restart counters).
Do not add periodic telemetry polling or reads merely because a client requests status.

Install capture bookkeeping BEFORE submitting the read (including synchronous test
callbacks). While capture is pending, prevent a subsequent same-slot counter-resetting
motion from being admitted. The normal completion notification is delivered after
capture succeeds or fails; default unit serialization also covers this pending window.
Read deadline is at most 0.5 s and never extends the original operation/stop deadline.
If no budget remains, publish indeterminate and deliver the existing result immediately.
A read refusal, unsupported command, malformed result or timeout never changes a
successful motion/stop result into a motion failure. No telemetry retries in this round.

Safety STOP, abort, shutdown and disconnect never wait for a telemetry read. Stop
confirmation bookkeeping remains based solely on existing guarded status evidence.
If a safety path interrupts a pending capture, invalidate its callback and publish
indeterminate; do not delay safety event delivery or shutdown for diagnostics. Suppress
duplicate completion delivery under natural-completion/stop/cancel races. Read requests
use ordinary transport admission, never the reserved stop slot, and have bounded
housekeeping even if status polling is idle. Test completion handlers that immediately
submit the next move, not just sequential test calls.

No sample on a failed/unconfirmed move is promoted to stop or displacement evidence.
Unexpected autonomous motion/status, session changes, or known intervening starts
invalidate attribution. Request correlation proves which read was answered, not which
physical movement produced counters: retain this limitation in status/docs.

## 4. Interpretation and status

Add `devices.units.<id>.slots[].telemetry` without replacing existing slot fields.
Expose only `motion_observed`, `insufficient_movement`, or `indeterminate`:

- A valid, attributable finite-move sample with absolute decoder displacement at least
  one source-reported encoder quantum: motion_observed (at the ACE encoder only).
- A valid attributable finite move requesting at least two quanta, but showing less
  than one quantum: insufficient_movement (insufficient encoder movement observed).
- Missing/invalid/stale/implausible samples, smaller ambiguous moves, assist-session
  samples, or unverified attribution: indeterminate with a reason.

These initial observational bins are not a calibrated slip detector. Preserve signed
values and commanded/motor/encoder differences for inspection; do not silently clip,
repair counter glitches, infer force, or infer hub blocked/clear. Gross inconsistency
with a finite commanded envelope is indeterminate, not automatically a collision.
The exact conservative plausibility envelope will be explicit and regression-tested;
raw values remain visible for hardware assessment. No coordinator decision consumes
these bins, and no thresholds are added to motion safety or filament identity logic.

## 5. Tests and supervised row

Codec fixtures plus real-codec PTY cases cover four lanes, signed/zero/omitted fields,
malformed/duplicate/unknown inputs, and independent motor versus filament displacement.
Driver regressions cover capture before the next move, stop-interrupted moves, assist
stop, read failure/timeout/refusal, deadline exhaustion, immediate safety stop while a
read is pending, stale/out-of-order callbacks, reconnect, bounded storage, and unchanged
V1. Full-extra status test verifies published provenance and observational labels.
Emulator counters are explicitly synthetic and reset per move; tests cannot qualify
physical metrology. Preserve all existing stop-race and shutdown gates.

Add a supervised telemetry worksheet/acceptance row: all hardware results PENDING.
With the operator present, record marked-filament free travel in both directions,
buffer take-up, and an operator-observed obstruction using separately authorized short
finite moves. Record wire values, sign/reset behavior, request timing, repeated physical
measurements, quantization/error and buffer position. Do not introduce an automatic
obstruction probe or continue repeated slipping; use the existing stop/abort procedure.
No new action is authorized by merely enabling observation. Confirm counters are captured
before the next move, and specifically check whether stop changes or resets them.
Existing physical path-clearance worksheet remains the fallback.

Run sync_plan_correspondence.py, make lint test on all four installed interpreters,
and git diff --check. Report changed/new paths, gate counts, deviations and pending
hardware questions in `.superpowers/telemetry/report.md`. Codex edits only; Claude
reviews, commits and deploys with a real Klipper process restart.

## Implementation refinement from schema audit

The pinned schema uses signed int32 millimetres, not floating-point millimetres.
Consequently ±1 mm is indeterminate rather than insufficient: integer encoding can
round a physical encoder quantum. Only zero decoder on a >=2-quantum command enters
insufficient_movement. `valid` describes decoded/plausible sample values, not proof of
attribution; assist stays indeterminate even with valid values. No safety policy changes.
