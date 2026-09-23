# Supervised two-source path measurement — approved

Approved by Claude/user before implementation. This round adds supervised measurement only, not an
automatic swap/search loop or automatic configuration edits. Existing path_clear_mm
and the physical worksheet remain the operational fallback.

## 0. D19 prerequisite

Record the field report: config RESTART logged shutdown follow-up delivery timeout;
next unload_begin and first reverse pair were accepted, second pair refused an earlier
unconfirmed stop; recovery cleared it. Reproduce before changing code. Trace coordinator
stop_pending, driver stop obligations and shutdown delivery separately (timed-out delivery
is not confirmation of motion or its cessation). Fix admission so begin and every motion
stage check unresolved obligations on ALL involved units before any action. Test the
reported command sequence, late callbacks and recovery clearing only fresh confirmed
obligations. Diagnose the follow-up deadline within the bounded, reactor-responsive
shutdown path; do not erase obligations or extend the shutdown bound merely to hide a
timeout. D19 must pass its regression before two-source measurement is enabled.

## 1. Evidence and meaning

Record the reported hardware stop-race pass (ACE2, three aborts 8/108/309 ms after
feeding, operator observed ~5 mm travel, idle within 0.5 s) and the first telemetry
observations separately from calibration qualification. Those timings do not establish
a universal stopping-distance bound or validate encoder odometry.

A qualified fresh inlet transition while only B feeds is positive evidence that B
traversed the merger. No transition is an unsuccessful probe, never automatically
"blocked at the merger." Commanded travel is not physical displacement. The result is
a commanded-clearance candidate for A on this routing, with evidence and margin, not
a geometric measurement or a qualification token. Bisection is conditional on an
operator-observed blocked boundary and repeatable physical motion; it cannot manufacture
that boundary from a failed feed.

## 2. One trial, two sources, explicit datum

Extend OPENACE_QUALIFY with measure_* stages; put the state machine in a separate
coordinator module rather than further expanding qualify.py. Use the existing trial
lifecycle/abort/recovery mechanisms. Every stage after begin requires TRIAL=n.

`measure_begin UNIT=A SLOT=a PROBE_UNIT=B PROBE_SLOT=b CONFIRM=1 ACE_LIMIT=1000
PROBE_LIMIT=<head envelope> GRANULARITY=5 MARGIN=<explicit mm>` freezes both distinct
wired sources, their shared head, identities/sessions, bounds and routing revision.
Require idle/established configuration (no print), motion_enabled, no assist, no other
operation or stop obligation, head unknown with qualified clear inlet, mounted/parked
head and settled printer motion. Reserve the head, printer:motion, and BOTH sources
and units atomically before any motion; same-unit sources share one reservation.
No heat requirement for these ACE-only stages. Sensor quiet/restore is scoped as in
existing qualification. Escape stop/abort remains available regardless of move guards.

A's reference must be an observed inlet-clear edge, not merely a clear reading at
an arbitrary tip position. Establish it inside the trial: with B operator-confirmed
withdrawn, `measure_reference CONFIRM=1` performs a bounded sensor-terminated A feed to
the inlet and then bounded reverse to a fresh clear edge, with confirmed stops. Record
the post-stop datum and its uncertainty; the operator confirms reference/physical
compliance before any search step. No gear engagement is allowed.

Reference and probe arrivals require a separately supervised arrival/stop qualification
for this source speed and this head: verified toolhead sensor plus a new per-source/head
`probe_arrival:<unit>:<slot>:<head>:<feed_speed>` token. It attests that the actual
stopping envelope remains short of the nip; capture_mm (which includes margin) is NOT
used as a measured safety gap. Token absent -> refusal, not an automatic trial into
gears. Token registration and the supervised worksheet are part of this change.
A reference reverse must establish that its post-stop overshoot is repeatable/bounded;
if not, the operator uses the physical worksheet instead. MARGIN must include the
observed datum-overshoot bound and repeatability allowance; q measured from a post-stop
position alone would underestimate an inlet-edge-referenced clearance. No claim of exact zero.

## 3. Stage transitions (one operator command per action)

| Stage | Preconditions and action | Result |
| --- | --- | --- |
| measure_retract MM=1..50 CONFIRM=1 | B withdrawn/confirmed; A reference established; bounded A rollback + confirmed stop; inlet stays clear | Increase A commanded coordinate q; await probe |
| measure_probe CONFIRM=1 | A stationary, inlet freshly clear; bounded B feed to fresh inlet edge, using the existing D18 single continuation within ONE total envelope/deadline; confirmed stop | arrival, or unsuccessful; store raw telemetry observations |
| measure_withdraw MM=1..200 | B probe ended/stopped; bounded B rollback + confirmed stop, repeat only within its frozen cumulative withdrawal budget | Withdrawal attempted; inlet must be clear, but hub clearance NOT inferred |
| measure_confirm_withdraw CONFIRM=1 RESULT=arrived\|blocked\|indeterminate | B stationary, fresh inlet clear; operator physically confirms B clear of merger; blocked additionally attests an independently observed merger obstruction and A motion compliance | Record positive/negative/indeterminate observation at q; permit next A step |
| measure_advance MM=1..50 CONFIRM=1 | Optional refinement only: B withdrawal confirmed, valid observed bracket, proposed q lies strictly inside it and above reference; bounded A feed + confirmed stop, inlet stays clear | Decrease q; await probe |
| measure_result CONFIRM=1 | B withdrawal confirmed, at least one observed arrival and no uncertainty | Publish candidate upper q + explicit margin, observations and limits; head remains unknown pending normal resolve/recover |

An actual sensor arrival cannot be relabelled blocked. An unsuccessful probe can only
be called blocked through the explicit operator observation; otherwise it is indeterminate
and does not update a bracket. B withdrawal MM is an operator-selected bound, never
computed as "fed amount" = actual location. Firmware remembered-length behavior means
command completion is not parking evidence. An unexpectedly present inlet on A-only
stages triggers stop/uncertainty; no automatic re-reference or traversal into the gears.

## 4. Optional bisection and budgets

Start with supervised coarse A retractions (e.g. 50 mm). Maintain observations at signed
commanded coordinates from the same reference: an independently observed blocked q_low
and an arrived q_high. Once both exist, suggest an integer midpoint; operator explicitly
commands the corresponding bounded advance/retract and another probe. Advancing A by
half the last chunk is allowed only when that position is inside this observed bracket.
GRANULARITY is integer mm, 1..50; stop suggesting refinements once bracket width is at
most that value. This resolution is a command-grid choice, not achieved physical accuracy.

Every A advance AND retract consumes the same frozen absolute-travel ACE_LIMIT (1..1000),
not a replenishable net budget. Freeze a finite probe count and total B feed/withdrawal
budgets at begin (bounded config constants with visible remaining amounts); every attempted
move counts, including a timed-out or faulted one. Each probe uses the explicit finite per-probe
PROBE_LIMIT and existing D18 one-continuation limit. The head envelope is only a maximum,
not evidence that pushing that whole distance against an obstruction is gentle: the
operator must choose a short stress-limited probe budget, and abort on observed slipping.
An insufficient probe budget leaves the result indeterminate; it never licenses a
longer automatic retry. No autonomous loops or budget reset.
Indeterminate travel, contradictory observations, session/routing/identity changes or
loss of mount/sensor qualification invalidates the bracket and stops the trial; no
continuation by assuming the requested distance happened. Results stay source-specific;
reverse source roles/repeat independently before generalizing to other routes.

## 5. Safety, completion and validation

Use existing provisional-attempt accounting, waiter-before-command correlation,
confirmed stops and printer barriers. A fault holds the trial and required reservations;
stop/abort attempts stops on both involved sources without serializing a safety stop
behind another source's diagnostic read. Recovery resolves obligations for both units
before releasing anything, never resumes probing. Restart discards the trial/bracket;
unknown filament locations require operator assessment, not a restored measurement.
An unsuccessful bounded probe is a measurement outcome ONLY when motion completed and
stop is confirmed; rejection/timeout/disconnect/uncertainty remains a failure.

Do not persist path_clear_mm, tokens, or a verified empty/loaded state automatically.
The operator validates the candidate in a supervised unload before configuring it. This
round does not hand a successful B probe directly into loading; doing that safely belongs
to the later automatic-swap design. Withdraw B with observation, or abort/recover and use
the existing explicit load/recovery procedure.

Tests: two-source atomic reservations/edit guards; reference not inferred from clear
reading; qualified arrival stopping prerequisite; positive arrival vs unsuccessful/
operator-observed blocked; D18 single continuation; independent B parking confirmation;
conditional bisection and contradictory observations; absolute non-resetting budgets;
no heat on ACE-only stages; stale session/trial/late callbacks; sensor restore; abort and
recovery obligations for both units; full-extra command grammar/status; mocked slip and
remembered-length short moves never becoming automatic parking/clearance evidence.
Hardware rows remain pending. Record the reported stop-race/telemetry observations with
scope and provenance. Sync correspondence, run make lint test on all four environments,
and provide `.superpowers/measure-path/report.md`; edits only, no deployment/commits.
