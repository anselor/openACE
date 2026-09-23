# D16 additional ACE retract — approved 2026-09-18 (sensor extension below deferred after failed hardware observation)

Scope: supervised `unload_more`, clear-inlet reverse entry, tests and acceptance rows. No automatic
unload rewrite, firmware-endpoint reset, D10/D14 changes, or inferred hub/slot arrival.

## Evidence and deployment handoff

Operator/Claude report, 2026-09-18, 7996f80 / PID 1721789: h0/ace0:0, trial 1,
TEMP=220, LIMIT=145; 3 x 1 mm then 6 x 5 mm coordinated pairs. Operator observed reverse compliance,
no extruder skipping and ACE taking up each step. Inlet cleared at 33 mm per motor. unload_finish
commanded another 900 mm ACE retract (21 s); inlet remained clear but green filament still occupied
h0's hub. Reverse compliance PASSED; shared-path clearance FAILED D16; slot-3 feed not authorized.
The remembered rollback endpoint is the operator's explanation, not yet an independently verified
firmware mechanism. Repeated retract might produce no physical movement; never loop automatically.

Deployment discards the in-memory cleaned trial and its reservations. Preserve the above physical
record; do not treat the restart as clearing filament or proving stops. Recover outstanding obligations
as necessary. **Existing OPENACE_RECOVER may record empty from a clear qualified inlet**, despite hub
occupancy: after recovery assessment, run `OPENACE_RECOVER HEAD=h0 FORGET=1` to explicitly restore
unknown, then use the new entry below. No global recovery semantics change belongs to this patch.

## API, states and budgets

- `unload_begin UNIT=... SLOT=... TEMP=... LIMIT=... CONFIRM=1 [ACE_LIMIT=200]`: keep all existing
  reverse entry guards, source assessment, resource reservation, assist-off confirmation and frozen
  session/identity/wiring/temperature. Require head unknown and a qualified fresh inlet observation.
  Present -> reverse_ready, unchanged. Clear -> cleaned, NO filament/head motion: CONFIRM=1 attests
  this source's filament occupies the hub/tube. Unavailable -> refusal. Check inlet again after
  settling/assist-off; changed observation refuses rather than silently choosing another branch.
- `ACE_LIMIT` is an independent integer 1..1000, default 200, frozen at entry. It bounds ONLY additional
  `unload_more` submissions. The pair LIMIT (today 145), completed pair totals and finish's configured
  900 mm remain separate counters with no physical-distance subtraction or nominal credit.
- `unload_more TRIAL=n MM=d`: accepted only for a reverse trial in cleaned; integer 1..200 AND
  d <= remaining ACE_LIMIT. One explicit command authorizes exactly one bounded ACE retract. No
  loops, automatic retries, extruder moves, heating or repositioning. First supervised attempt should
  be small (1–5 mm) to establish whether another command actually moves the filament.
- Success -> cleaned, allowing another individually authorized unload_more or existing resolve/abort.
  No unload_pair, forward cleanup or second unload_finish from cleaned. Existing stop semantics remain
  unchanged (abort is its escape). `ACE_LIMIT` is rejected on all subsequent stages; finish, refusal,
  stop/recovery cannot refill or refund consumed attempts. A closed/restarted trial has no resumable
  budget; starting a new trial requires a new operator assessment, never an automatic budget rollover.

## Motion and evidence contract

Before submission: existing motion/lifecycle/unit-session/identity/wiring/mount/park/thermal guards,
settled printer motion and FRESH qualified clear inlet. Sensor quiet/restore is stage-scoped with
partial-failure restoration. Repeat guards and clear read after any yielding setup, immediately
before the ACE command. Use the existing tracked, deadline-bounded retract primitive and exactly ONE
confirmed stop on its successful path. Additional failure stop attempts remain necessary when uncertain.

Append a reverse_more attempt BEFORE invoking the primitive, counting MM against ACE_LIMIT; use unique
trial/stage ids and existing session correlation. Remove only on definite non-submission; exceptions,
timeouts, disconnects and ambiguous completion retain the attempted budget and uncertainty/reservations.
After completion AND confirmed stop, read inlet fresh: false -> cleaned, true/unavailable -> stopped
with head unknown, no further unload_more; abort/recover resolves obligations and closes the trial.
A post-command observation failure never refunds its completed commanded distance. Sensor restoration
failure also stops the trial. All existing motion-uncertainty/barrier rules remain in force.

Status: entry inlet observation, pair totals, finish commanded total, ACE_LIMIT, additional attempted /
completed mm, remaining budget, last fresh inlet and allowed stages. Distinguish command completion
from observed hub clearance: only the operator can assess the shared route/slot. `resolve ...
RESULT=clear CONFIRM=1` retains the fresh-inlet veto and explicitly asks the operator to assess that
the source no longer obstructs the shared path before releasing. No automatic empty inference.

## Tests, review and operator check

Coordinator and full-extra/real-codec tests: clear entry without motion; present entry unchanged;
unavailable/changed inlet; unknown-head requirement; frozen ACE_LIMIT and integer bounds; exact
one command + one successful stop; per-command and cumulative limit; no budget reset by finish or
refusal; stop/exception/disconnect/timeout accounting; stale trial/session and late events; sensor
quiet/restore; post-command present/unavailable retains resources; resolve and restart/FORGET entry.
Reuse existing retract macro unchanged. Sync correspondence and run make lint test on all four
interpreters; teammate review before deployment. Record D16 and pending hardware checks separately.

Operator: after documented restart/recovery/FORGET, enter source 0 with clear inlet and explicit
hub-occupancy assessment. Issue one small unload_more; inspect whether filament actually moved.
If it did not, abort/recover and investigate the ACE's own controls/protocol—do not spend the whole
budget blindly. If it moved, authorize bounded increments and inspect the hub before resolve.


## Hub-path sensor extension — deferred, observation-only/unqualified design

New evidence: per-source hub switches `filament_switch_sensor path_0..3`, pause_on_runout enabled.
All currently read present, including path_2 with slot 2 empty: wiring/polarity/retained filament not
verified. Never infer source mapping from the sensor number. Operator supplies mapping and distance.

Proposed source config is `[openace_path <unit>:<slot>]` with `path_sensor` (registered switch name)
and positive integer `path_clear_mm` (1..200); omitted section keeps explicit bounded fallback.
Reject missing units/slots, duplicate source/sensor use and motion-sensor objects. Freeze source sensor,
distance and token state into a trial; expose them as source diagnostics, not head capabilities.
Qualification token: `path_sensor:<unit>:<slot>`, checked against the source configuration. No tokens
are automatically written. Static per-source config is the initial surface; future API editing is
outside this hardware patch.

To avoid a qualification deadlock: configured but UNQUALIFIED sensors are observation-only during
bounded manual unload_more. Never use their edge to stop or to authorize an extra retract. Operator
observes physical clearance and records the token, then reloads and re-enters after recovery/FORGET.
A qualified configured sensor selects sensor-terminated mode; no silent fallback if its read/hook fails.

MM caps the sensor-seeking command. Before submission, reserve its full MM plus path_clear_mm within
the remaining ACE_LIMIT; reject insufficient budget. Arm a source/printer-session/sequence-correlated
clear-edge waiter BEFORE issuing the ACE retract. The motor completion without a fresh clear reading
stops with a named refusal; it does not count as clearance. Clear edge -> confirmed ACE stop; then
revalidate inlet + path clear, mount/park/temperature/unit/session and abort, and issue ONE bounded
path_clear_mm retract with its own attempt and confirmed stop. Both lengths count at their submitted
bounds (no inferred actual travel), with separate seek/clear counters. A sensor initially clear skips
seek but still requires explicit command authorization for the margin; never repeat a successful
margin automatically. Record path_clear completion in the trial and refuse another automatic margin.
Clearance is qualified sensor evidence plus commanded margin, NOT slot arrival or guaranteed grip.

Quiet/restore BOTH the existing inlet and mapped path switch in the stage scope; preserve their
original enable states, chain callback ownership safely, cancel only known delayed runout actions,
and restore every partial/failure exit. Fresh reads before/after each subcommand; path/inlet present
or unavailable after margin leaves stopped/unknown. Stop/abort/recovery obligations remain unchanged.

Needed tests: mapped source isolation, qualification bootstrap, edge before write/completion,
late/wrong-source/session edges, bound reached before clear, initially clear, margin accounting and
single execution, low remaining budget, two-sensor quiet/restore and scheduled runout behavior,
post-margin sensor reversal, configuration rejection, full extra + real codec path. No hardware
clearance claim until operator observes the correct switch and measures the margin.


Disposition (2026-09-18): during a 75 s operator insertion/removal test at side inlet 0, none of
path_0..3 changed from present. Claude ruled these sensors unusable as evidence on this machine;
keep the extension as design only, no implementation now. Manual unload_more ships independently.
The operator authorized observed MM=50 steps with ACE_LIMIT=1000 after restart/recovery/FORGET.
