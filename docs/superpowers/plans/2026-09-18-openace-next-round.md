# Post-swap fixes and automatic unload — APPROVED 2026-09-18

Base: ab7ccae. Edits only; Claude reviews, commits and deploys. Implement D17, D18, the already
approved D10 contract, D14, and a qualification-gated automatic unload. No printer actions here.

## 1. Thermal guards (D17)

Thermal readiness is required immediately before EXTRUDER motion, not ACE-only motion. Remove it
from reverse entry, unload_finish and unload_more; retain lifecycle, settled printer motion,
mount/park, qualified inlet, wiring, unit session/identity, abort and stop guards. TEMP remains a
frozen valid extruder target for trials that may later retract the extruder. ACE-only commands never
heat or reset idle_timeout. Pair/cleanup/assist_pull retain a fresh thermal check before each
extruder submission. Test idle_timeout changing target to zero between manual retracts: next
unload_more works; an extruder move refuses without silently reheating.

## 2. One edge-feed continuation (D18)

Share the edge-feed implementation between ordinary selection and qualification begin. At most two
submissions, unique correlated ids, one total commanded-distance budget feed_to_sensor_mm and one
absolute feed_timeout_s deadline (including intermediate stop confirmation). Reserve a configurable
feed_retry_mm tail, default 200, for submission two; first submission is total minus tail. Require
0 < tail < total; zero disables continuation and preserves the single full-bound feed. Publish both
attempted lengths/reasons. No budget is inferred from an early motor completion.

Continuation is allowed ONLY after successful MOTION_DONE, fresh confirmed stop, fresh inlet False,
slot present is True, unchanged printer/unit sessions and source identity, and all operation/abort
checks. If the inlet became True, accept arrival only with fresh qualified sensor evidence and stop;
never feed again into a triggered inlet. Missing sensor/presence, fault, rejection, timeout, shutdown,
disconnect or abort never retries. The second command uses only the reserved distance and remaining
time; failure ends through existing unknown/stop/reservation handling. Tests cover each refusal,
synchronous edges, stale events, the successful second edge and exact two-command distance/deadline
bounds. This is a bounded workaround, not proof of the firmware's remembered-endpoint mechanism.

## 3. Qualification resume (D10)

Implement docs/superpowers/plans/2026-09-18-openace-d10-resume.md unchanged in scope: typed thermal
refusals; pair_pending only after ACE completion AND stop confirmation but before extruder submission;
STAGE=resume TRIAL=n (no MM) submits only the frozen pending extruder half with a fresh id. Thermal
refusal before either half preserves the prior stage; other failures remain stopped. Repeated thermal
refusal does not move anything. Stop/abort discard continuation; no cleanup/assist/general resume,
no automatic reheat. Preserve accounting, uncertainty, reservations, replay and recovery contracts.

## 4. Explicit assist stop (D14)

OPENACE_ASSIST_OFF HEAD=<head> stops that head's persistent buffer owner using existing correlated
assist-off/stop confirmation. Reconcile lifecycle first; refuse active/unestablished print or another
operation/open qualification (those retain their own escape commands). Never require motion_enabled,
heater readiness or mounted state just to stop. Already off is idempotent only if no outstanding stop
exists. Confirmed stop releases ONLY this assist owner's reservations; failure retains obligations
and asks for recovery. Keep the loaded filament record, but report assist off and printing unsuitable
until a successful selection re-establishes assist. Same-loaded SELECT must restart assist. Do not
weaken unit-wide serialization or let this command erase another operation's holds. Tests cover
editing after confirmed stop, failed stop, repeated command, disconnect and same-loaded restart.

## 5. Automatic unload: qualify each physical contract first

Existing unload_prep performs tip shaping AND one long extruder-only nip-clearing retract. Split
those: the adapter calls the operator's full _TIP_SHAPE_RETRACT MATERIAL= (including its M109), waits
for the barrier, reads the fresh class/result and returns nominal net and effective unload target;
it must NOT call the old long _UNLOAD_CLEAR. Preserve bracket restoration, original errors, abort
and motion-uncertainty semantics. Validate all material classes, macros and bounds before motion.

The tip macro's own mixed forward/reverse moves are NOT qualified by the observed reverse pairs.
Require a separate tip_shape:<head>:<class> verified_actions token and a supervised acceptance row
with the ACE in the exact assist-off state used here. If those moves cannot comply physically, refuse
automatic unload; do not invent an assist direction or rewrite the operator's tuned moves silently.
Reverse pairing likewise requires unload_reverse:<head>:<step> (step <= qualified step, maximum 5mm).
Today's h0 observations support proposing that token to the operator, not writing it automatically.

After tip shaping, alternate extruder retract d then ACE retract d, each with unique operation ids,
barrier / confirmed stop and provisional-attempt accounting. Recheck the actual unload target and
thermal readiness before each extruder move; do not restore the normal printing temperature early.
Maximum paired envelope = configured load_mm + capture_mm + 10 minus nominal class net, validated
positive/bounded before tip shaping for every possible class. Nominal net supplies a maximum recipe,
NOT credit for actual filament movement. Stop pairing at the first fresh qualified inlet-clear edge,
after completing the current bounded pair; if no clear edge within the envelope, fail unknown.
Arm the edge observation before tip shaping too: if it clears during shaping, retain that fresh
observation, but grant no nominal post-edge travel credit. Unavailable input refuses. No blind
900mm finish is added. Quiet/restore the inlet for the whole change, including partial failures.

Per-source static configuration: [openace_path <unit>:<slot>] with path_clear_mm integer 1..1000;
no default distance, no path_sensor option in this patch. Reject unknown/duplicate sources, freeze
configuration for the selection, expose it in status. Require path_clear:<unit>:<slot> qualification
for that recipe/configuration, checked before any unload begins. The operator measures/qualifies
clearance FROM THE TOOLHEAD INLET-CLEAR EDGE to the shared junction; old finish=900 plus extra=250
commanded is not a distance measurement. Missing config/token refuses before heating/selection.

After inlet clear and pair stop, retract the old ACE source alone for path_clear_mm in explicit
bounded chunks <=50mm (last remainder allowed), each deadline-bounded with one confirmed stop;
cap total commanded distance at path_clear_mm and use one absolute retract_timeout_s deadline
for this clearance phase, including its stop confirmations (no per-chunk deadline reset). Charge the full chunk
on early MOTION_DONE; never infer motion or silently extend/retry the clearance budget. Before/after
each chunk require fresh clear inlet, unchanged source/session and normal operation guards. No heat
requirement for this ACE-only phase. There are no usable hub sensors: completed commands mean the
qualified recipe completed, not measured travel, hub detection or slot arrival. If hardware stops
at its remembered endpoint and clearance is not repeatable, this recipe stays unqualified and manual
D16 remains the path. Fresh inlet plus the qualified source recipe permits head empty; only then
feed the destination. Any failure leaves unknown and uses the existing stop/barrier holds.

Qualification dependencies are deliberately explicit: the manual reverse + subsequent successful
load do not qualify automatic tip shaping or a calibrated inlet-edge-to-hub recipe. Add separate
pending hardware rows; never label automatic same-head swapping passed on those observations alone.

## 6. Evidence, implementation order and gate

Rows: D17 idle-timeout thermal refusal; D18 third observed first-feed stop, second SELECT success;
manual reverse trial + automatic ace0:3 load on h0 completed (41s), slot-3 assist directly observed;
operator now confirms blue Polymaker extruded at the h0 nozzle during the load push. Same-head swap
PASSED end to end as MANUAL reverse unload + automatic load + nozzle colour confirmation, not yet
as a fully automatic swap. Preserve the unknown firmware-endpoint explanation
and failed path-sensor observation. Record software tests separately from hardware qualification.

Implement in reviewable blocks: D17 and rows; D18 helper/tests; D10 typed resume; D14 stop command;
source config + unload adapter/coordinator + fault tests. Regression tests through the full extra,
real-codec simulator and rendered macros (Klipper comment preprocessing) cover temperature changes,
cancel/disconnect/shutdown, late events, source isolation, no new-source feed after failed clearance,
reservation cleanup/retention and unchanged vendor material-temperature behavior. Keep Python3.8,
no new runtime dependencies. Sync plan correspondence; make lint test under 3.8/3.9/3.11/default;
write .superpowers/next-round/report.md and request cross-review before commit/deployment.

## Implementation clarifications

The operator may record tip_shape:h0:pla from the already-observed clean full PLA+ tip-shaping
macro at 250 C with assist stopped (the failed D15 part was the later long clearing retract).
No fresh tip-shaping row is mandatory for that specific observation. Other class/head tokens remain
independent. The complete automatic sequence and measured source clearance still await qualification.

Conservative implementation: validate every nominal paired envelope as 1..200 mm before heating or
selection; fractional envelopes are floored, never rounded up. Abort rather than continue if metadata
differs from the frozen recipe. A barrier exception holds printer motion just like a returned failure.
Trials now freeze printer session as well as unit session, including across a pending resume.

Correspondence now includes non-ignored untracked files as well as tracked files, so newly added
source/tests cannot disappear from the edit-only gate before Claude registers them. Ignored nested
worktrees/venvs remain excluded. Regression covers that distinction.
