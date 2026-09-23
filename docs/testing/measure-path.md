> Normal swaps now use the adaptive `OPENACE_SELECT` loop. This document describes optional diagnostic trials, not a required user workflow. The new automatic loop still awaits its hardware acceptance row.

# Supervised two-source path measurement

Status: **PENDING hardware qualification**. This worksheet accompanies
[the approved measurement plan](../superpowers/plans/2026-09-18-openace-measure-path.md).
The [reference/withdrawal fix plan](../superpowers/plans/2026-09-18-openace-measure-fixes.md)
updates the budgets and evidence rules below; its hardware rechecks remain pending.
It does not replace [physical measurement and validation](path-clearance-measurement.md).
No stage automatically writes `path_clear_mm`, a qualification token, or a verified
empty/loaded record. No autonomous search or automatic swap is authorized here.

## Evidence and prerequisites

Record printer, deployed revision and process ID, ACE UID/firmware, source A and probe
source B, shared head, routing, feed speeds, material, and physical access/abort method.
Both distinct sources and their units, the head and printer motion must remain reserved
for the trial. Begin requires no print, assist, other operation or unresolved stop;
head unknown, qualified inlet freshly clear, head mounted/parked, printer motion settled.
These ACE-only stages do not require heat. Stop/abort remain escape paths if a guard fails.

D19 admission must be corrected and its regression checked before this procedure. The
reported restart follow-up timeout is an unresolved-stop observation, not proof of either
continued motion or successful cessation. Complete recovery before starting any trial.

Source A's bounded reference (and B only when using explicit MODE=feed) needs an operator-recorded
`probe_arrival:<unit>:<slot>:<head>:<feed_speed>` token, in addition to the qualified
inlet sensor. Record actual sensor-to-stop travel and independently verify the tip remains
short of the nip. `capture_mm` includes a margin and is not a measured safety gap.
The three earlier stop-race aborts do not establish this source/head arrival envelope.
For bounded feed, if this cannot be established, use the physical worksheet. Assist has
the explicit supervised first-arrival qualification below; never infer remaining clearance
from the configured capture margin alone.

| Prerequisite | Recorded evidence |
| --- | --- |
| Source A arrival/stop envelope at configured speed | PENDING |
| Source B arrival/stop envelope for the selected mode (assist first-run exception below) | PENDING |
| Inlet-to-nip physical gap and remaining clearance | PENDING |
| Repeatable A reverse sensor edge and post-stop overshoot bound | PENDING |
| Margin covering datum overshoot and repeatability | PENDING |
| Both source positions independently observable | PENDING |

## One supervised command at a time

The following is stage grammar, not a script to run unattended. Replace symbols with
reviewed values. Read status after every command. Every post-begin stage names its
returned `TRIAL=n`; a restart discards the trial and bracket, not physical uncertainty.

1. Confirm B is withdrawn clear of the merger, and establish access to observe both
   paths. Begin with
   `OPENACE_QUALIFY STAGE=measure_begin UNIT=A SLOT=a PROBE_UNIT=B PROBE_SLOT=b CONFIRM=1 ACE_LIMIT=1000 REFERENCE_LIMIT=<A envelope> PROBE_LIMIT=<short bound> GRANULARITY=5 MARGIN=<explicit mm>`.
   Choose A's reference envelope independently of B's stress-limited probe bound.
   `REFERENCE_LIMIT` defaults to configured `feed_to_sensor_mm` and is limited to
   1..that envelope. Its finite forward and reverse allowances are separate; neither
   consumes the subsequent `ACE_LIMIT` search allowance. The inlet-to-hub
   `path_clear_mm` is not an ACE-to-inlet reference distance. Read all frozen budgets
   from status. `ACE_LIMIT` covers absolute A search travel; B retains separate
   4000 mm cumulative feed/withdrawal ceilings and at most 20 probes. MARGIN is
   explicitly 1..200 mm. None of these budgets can be replenished within the trial.
2. `STAGE=measure_reference TRIAL=n CONFIRM=1` establishes the datum inside the trial:
   bounded A feed to a fresh inlet edge, bounded reverse to a fresh clear edge, confirmed
   stops. Observe physical compliance and post-stop overshoot; a previously clear inlet
   by itself is not a reference. The forward envelope permits only the existing D18
   single continuation; reference submissions are separately accounted even when an
   edge stops them early. A failed reference stops the trial; no re-reference/reset.
   Do not continue if the reference is not repeatable.
3. `STAGE=measure_retract TRIAL=n MM=<1..50> CONFIRM=1` retracts A once. Record the
   commanded coordinate q and actual observations separately. B must be confirmed clear.
4. `STAGE=measure_probe TRIAL=n CONFIRM=1 MODE=feed` feeds B within one finite envelope/deadline.
   Each segment must have fresh, matching move/session/identity telemetry with plausible
   forward encoder travel before the D18 continuation is permitted. `MODE=feed` is now explicit; omitted
   MODE selects assist, subject to the separate qualifications below. Motor movement
   without reliable encoder advance, including the reported 0/1 mm cases, stops the
   trial as `probe source not advancing at the ACE`. Missing, torn, outlier or otherwise
   un-attributed evidence also halts it before another segment; no credit, automatic
   reverse, blocked boundary or result follows. Only a fresh qualified inlet arrival
   consistent with reliable movement evidence is positive. No arrival is otherwise an
   unsuccessful probe, never automatic proof of obstruction at the merger.
5. Inspect the completed probe's segment evidence and remaining withdrawal credit before
   `STAGE=measure_withdraw TRIAL=n MM=<1..200>`. The command must fit BOTH its remaining
   per-probe credit and the global withdrawal budget; an oversized request emits no move.
   Credit is `sum(floor(max(0, decoder_mm - 3)))` over the positively observed feed
   segments. The 3 mm per-segment allowance is conservative admission policy, not a
   measured physical error bound. Never substitute motor or commanded feed distance.
   Each submitted withdrawal is debited before motion and never refunded for a short
   rollback or failure. Its own correlated reverse telemetry must be valid; charge at
   least requested MM, or observed reverse magnitude plus 3 mm if larger. Bad telemetry
   or travel beyond the allowance halts the trial, with no corrective extra move.
   If credit cannot clear B, stop/abort/recover and use a separately supervised clearing
   procedure. Do not keep issuing 200 mm withdrawals, override the cap, or add a margin.
6. Physically confirm B is clear of the merger, then
   `STAGE=measure_confirm_withdraw TRIAL=n CONFIRM=1 RESULT=arrived|blocked|indeterminate`.
   Choose one literal result: `arrived` requires the recorded fresh sensor arrival;
   `blocked` requires an independently observed obstruction at the merger and A motion
   compliance. Otherwise use `indeterminate`. A clear inlet alone does not establish B
   parking. An actual arrival cannot be relabelled blocked.
7. With independently observed blocked and arrived coordinates, optionally refine using
   `STAGE=measure_advance TRIAL=n MM=<1..50> CONFIRM=1`, or another bounded retract, to
   a coordinate strictly inside the bracket. Re-probe and independently confirm B's
   withdrawal before every subsequent A move. Otherwise continue supervised coarse
   retraction, if budgets and evidence permit.
8. `STAGE=measure_result TRIAL=n CONFIRM=1` publishes the arrived upper coordinate plus
   the explicit margin, with observations and limitations. It requires confirmed B
   withdrawal and no uncertainty. The head remains unknown until normal resolve/recovery.

Stop/abort and recovery use the existing qualification exits. A failed or uncertain move
is not an unsuccessful probe outcome: hold/recover as directed, with obligations for BOTH
units resolved before release. Do not resume a bracket after session, routing or identity
changes. No successful probe is automatically handed to a load; withdraw B under observation
or abort/recover and use the explicit load/recovery procedure.

## Bisection and accounting

Bisection narrows an **observed commanded-coordinate bracket**, not a physical metrology
claim. For example, after an observed obstruction at q=50 and inlet arrival at q=100,
confirmed withdrawal of B permits a 25 mm A advance to q=75. This is only meaningful if
physical motion is repeatable. Advancing by half a chunk is not valid without both
observed boundaries. The requested integer granularity (1..50 mm) is a command grid,
not encoder or tip-position accuracy.

After the separately budgeted reference, every A advance and retract consumes the same
absolute search-travel budget. Reversing direction
never replenishes it. Every attempted B motion consumes the applicable frozen feed or
withdrawal budget, including timed-out/faulted submissions. Probe count is finite. No
stage resets budgets or silently increases a short unsuccessful probe's envelope.
Contradictory observations or indeterminate travel stop the trial and invalidate the bracket.
Per-probe credit resets only at an admitted new probe after confirmed B withdrawal;
global budgets never reset. No credit or bracket survives a restart.

| Trial / step | q (commanded) | A absolute used / remaining | B feed / withdrawal used; credit initial / remaining | Probe count | Fresh inlet result | Telemetry with move/session | Independent observation / B clear confirmation |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Pending | | | | | | | |

Record candidate upper q, observed overshoot bound, explicit margin, total candidate,
uncertainty and routing. Validate it with a separate supervised unload before configuring
`path_clear_mm` or recording a token. Reverse source roles and repeat independently before
applying a result to another source; even sources sharing a head retain source-specific
qualification.

## Hardware rows

| Case | Required observation | Status |
| --- | --- | --- |
| D19 admission after unresolved restart stop | Begin and every motion stage refuse before motion; recovery uses fresh confirmation. | PENDING recheck |
| Separate reference budget | Full A reference with a smaller B probe bound, no search-budget consumption or re-reference reset. | PENDING fix recheck |
| Probe segment admission | Torn/zero/one-mm or un-attributed feed evidence stops before D18 continuation and before any withdrawal. | PENDING fix recheck |
| Withdrawal credit | Cumulative cap, pre-submission debit, reverse telemetry/overrun refusal; no extra corrective move. | PENDING fix recheck |
| A reference and arrival envelope | Fresh feed/clear edges, physical stopping short of gears, repeatable bounded post-stop datum. | PENDING |
| B arrival envelope | Actual stopping travel remains short of nip for this source/head/speed. | PENDING |
| Unsuccessful probe | No arrival remains unsuccessful; buffer take-up/slip/short move never becomes automatic blocked evidence. | PENDING |
| Positive probe and withdrawal | Fresh inlet arrival; bounded B withdrawal followed by independent merger-clear confirmation. | PENDING |
| Observed bracket and refinement | Both physical boundaries, repeatable A motion, confirmed B withdrawal each time, non-resetting budgets. | PENDING |
| Fault / abort / recovery | Both units' obligations retained, no next movement or restored bracket from stale evidence. | PENDING |
| Candidate validation | Separate supervised unload establishes the source recipe with margin; no auto config write. | PENDING |


## Restarting after the reported failed search

The 2026-09-18 session on revision 154aaf4 / process 1827603 ended with the trial aborted,
h0 unknown and green reported approximately 300 mm above the inlet. Those historical
commands do not establish current coordinates. Inspect and recover before a new trial.
Blue was most recently reported about 200 mm short of the hub; its engagement and actual
position are not established. Motor motion with zero encoder motion suggests a feed
problem, not its location. Subsequent operator inspection found the blue spool jammed
against the ACE lid, superseding the earlier suspected filament-damage explanation.
The same telemetry pattern can arise from a hub obstruction; it does not identify the
lid as the cause on another occasion. Clear the observed spool interference and recover
under supervision before establishing a new reference.
See the acceptance log for raw observations. The fixes and this revised procedure are
**hardware pending**, and neither the failed search nor the software tests qualify a
clearance candidate.


## Assist probe option — hardware pending

[Assist-probe plan](../superpowers/plans/2026-09-18-openace-assist-probe.md):
`OPENACE_QUALIFY STAGE=measure_probe TRIAL=n CONFIRM=1 MODE=assist PROBE_TIME_S=20`.
Omitting MODE selects assist; missing qualifications refuse without falling back to feed.
Use explicit `MODE=feed` for the bounded procedure above (no PROBE_TIME_S for feed).

Assist requires ACE 2 buffer mode, the source's `assist_buffer:<unit>:<slot>` qualification,
`stop_race:<unit>`, and a distinct `probe_assist_arrival:<unit>:<slot>:<head>` token.
A bounded-feed arrival token does not qualify fixed-speed assist. To observe the first
assist arrival when that token is absent, the operator may explicitly add
`QUALIFY_ASSIST_ARRIVAL=1` **once per trial**. This exception only enables that supervised
arrival check, not other missing prerequisites or telemetry credit. The operator must
record the arrival token afterwards; the command never writes it.

Observe actual stopping at the inlet and verify the tip did not reach the gears. Neither
capture_mm nor the prior three aborts establishes this arrival envelope. The initial
qualification attempt still consumes its time/travel/count budgets; it is not a retry loop.

PROBE_TIME_S is a finite 1..60 second **host intervention deadline**, including ACK latency,
not a wire duration or guaranteed physical bound. One invocation arms one assist session;
there is no D18 continuation or automatic restart. The trial's cumulative assist allowance
is 60 seconds, and 100 mm/s times the selected seconds is reserved against cumulative B
travel accounting before submission. This accounting ceiling is not a physical guarantee.
PROBE_LIMIT is only a post-stop observation acceptance cap in assist mode; it cannot stop
the device at that distance. Record those budgets separately from observed displacement.

A fresh inlet edge, deadline, abort, guard failure or fault requests immediate stop with
the existing stop-race confirmation. Ready status or elapsed time does not prove disarmed.
Every exit confirms off or retains unresolved stop obligations and reservations. Counter
capture occurs after confirmed stop before another B move; no periodic telemetry polling.
A timeout without arrival is not evidence that the buffer settled or an obstruction exists.

Without `probe_assist_telemetry:<unit>:<slot>`, confirmed-off assist with valid positive,
correlated telemetry now stays in `measure_probed`: automatic credit remains **zero**,
while status exposes a separate operator-authorizable allowance of
`floor(max(0, decoder_mm - 3))` with source/session/operation provenance. For example,
the reported decoder 96 mm yields 93 mm authorizable, not automatic, allowance.

Each `STAGE=measure_withdraw TRIAL=n MM=<bounded mm> CONFIRM=1` explicitly authorizes
one withdrawal from that allowance. CONFIRM must be literal 1; omission refuses before
motion. Each submitted attempt is debited provisionally, and confirmed reverse travel
is charged at least the request or observed magnitude plus 3 mm when larger. Repeated
confirmation never replenishes allowance; the global ceiling also applies. Only definite
non-submission refunds a debit. A failed stage invalidates the remaining allowance.
If the cap cannot clear B, stop/abort/recover rather than trying a force override.

This supervised permission does not qualify counter accuracy: the separate operator-written
telemetry token still needs marked-filament evidence over multiple refill/hold cycles and
stopping, including reset/sign/attribution behavior. Existing assist-buffer observations
do not qualify it. Missing ACK, unavailable/torn/wrong-sign/stale/non-advancing/implausible
telemetry or inconsistent inlet evidence remains a failure even with CONFIRM=1. Session
changes, interrupted motion and unresolved stops remain guarded; nothing restores allowance
across restart. Merger contact and B withdrawal clearance remain independent operator
observations. Qualified assist and explicit MODE=feed retain their existing credit paths.
Safety stops never wait for capture. The one-per-trial arrival exemption does not write
either token and does not bypass these evidence checks.

| Assist hardware row | Required observation | Status |
| --- | --- | --- |
| Buffer hold / free advance | Marked filament, buffer and raw state; no claim that assist prevents all grinding. | PENDING |
| First assist arrival / stop | Explicit one-time qualification entry; fresh inlet edge, actual stop short of gears, operator records arrival token afterwards. | PENDING |
| Multiple refill/hold cycles and stop counters | Reset/sign/attribution and conservative forward-credit usability established independently; operator records telemetry token only on success. | PENDING |
| D25 supervised allowance | Valid unqualified assist remains measure_probed with zero automatic credit; confirmed withdrawals respect cumulative debit and observed reverse travel. | PENDING fix recheck |
| Marked withdrawal credit | Observed forward/reverse travel and conservative capped withdrawal; no guessed parking. | PENDING |
| Operator-observed obstruction | Separate physical observation, no location inferred from low counters or time expiry. | PENDING |
| Fault / abort / confirmed off | Immediate stop, guarded confirmation, retained obligations on uncertainty; no owner/timer leak or automatic rearm. | PENDING |

No firmware state is changed to imitate insertion or invoke preload. No SET_FEED_CHECK,
RFID or printer-status changes, and no automatic configuration/token writes are part of
this procedure. The physical worksheet remains the fallback.

D25 changes counter qualification only. The once-per-trial arrival exemption is unchanged:
without the arrival token, a second assist probe still refuses even after confirmed manual
withdrawal. A no-arrival observation cannot establish the inlet stopping qualification.
