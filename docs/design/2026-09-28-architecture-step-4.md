# Architecture migration step 4: motion execution

**Status: approved with changes (Claude review, 2026-09-28).** Step 3 made `OperationManager` the sole owner
of operation lifecycle, reservations and recovery holds. Step 4 extracts hardware submission,
correlation and waiting from the coordinator mixins into one `MotionExecutor`. It is a
behavior-preserving move: command order, timeouts, retry counts, stop evidence, refusal text and
workflow policy remain unchanged.

The stop path is moved only after characterization tests pin it. The two most recent live failures
were caused by alternative stop and sensor-edge wait paths, so this step must reduce the number of
implementations without simplifying their evidence rules.

## Responsibility and boundary

`openace/coordinator/motion_executor.py` owns:

- submission of one unit motion or one printer action;
- arming event correlation before submission;
- settling a waiter while honoring the owning `Operation`'s abort and guard;
- printer-event correlation and submission registration;
- heater readiness waits;
- issuing and confirming unit stops, including assist-off;
- conversion of replies, events, driver verdicts, cancellation and timeout into typed results.

It does **not** decide how far to move, whether contact means arrival, how much clearance is safe,
which heater target to use, whether a workflow commits, or what loaded fact to persist. Those remain
workflow policy. It also does not own observations: the unit supplies an `Observation`, and the
existing observation ledger remains the diagnostic/history view. A completed motion result carries
the correlated observation needed by its caller so a workflow does not perform a second lookup to
decide the command it just issued.

The executor is constructed from explicit ports, not a coordinator reference:

- `Scheduler`, clock and reactor `pump`;
- the printer port;
- a unit resolver (`unit_id -> FilamentUnit`);
- `OperationManager` only for late printer evidence and recovery-resolution services that cannot be
  expressed by a stale operation handle;
- immutable timeout/config values needed by execution, grouped as `MotionTimeouts`;
- the observation reader used to attach the driver's correlated observation.

Normal calls receive an active `Operation`. The executor never creates, finishes or releases one.
`Operation` gains only the narrow methods execution needs: `guard_reason()`,
`resolve_unit_stop(unit_id)` and its existing abort, submission and hold methods. A workflow cannot
reach executor waiters, the scheduler or driver stop records.

## Results and evidence

The service returns values rather than writing coordinator fields. The frozen DTOs live beside the
executor and contain JSON-safe or immutable values:

```python
@dataclass(frozen=True)
class ExecutionEvidence:
    kind: str                 # event, driver_verdict, verified_snapshot, refusal, timeout, abort
    session: Optional[int]
    sequence: Optional[int]
    submission_id: str
    detail: Mapping[str, object]

@dataclass(frozen=True)
class MotionResult:
    ok: bool
    reason: str
    event: Optional[Event]
    evidence: ExecutionEvidence
    observation: Optional[Observation]
    issued: bool

@dataclass(frozen=True)
class ActionResult:
    ok: bool
    reason: str
    event: Optional[Event]
    evidence: ExecutionEvidence
    data: Mapping[str, object]
    issued: bool

@dataclass(frozen=True)
class StopResult:
    confirmed: bool
    reason: str
    event: Optional[Event]
    evidence: ExecutionEvidence
    token: str
    session: int
    attempts: int
```

`reason` is always populated on failure and is empty on success unless the device supplied useful
non-failure detail. `issued=False` distinguishes a pre-submission refusal from an uncertain command.
`event` is the exact accepted event, never the most recent event of the same kind. `evidence.kind`
states why the result was accepted; callers do not infer success from snapshots or strings.
`ActionResult.data` is a frozen copy of the accepted event data. This replaces
`last_action_data` as well as the two requested reason side channels.

The result types deliberately do not carry a terminal `Commit`, `Abort` or `HoldForOperator`.
Execution reports evidence; the workflow applies policy and finishes its `Operation`.

## Correlation and waiting

The executor has one internal settle loop. Before each pump it checks `operation.abort_requested()`;
for `WaitPurpose.NORMAL` it also checks `operation.guard_reason()`. STOP and RECOVERY waits remain
exempt from the workflow guard. The purpose is selected by the executor method, never supplied by a
workflow.

`motion()` snapshots the unit session, arms for that unit/session/op id and DONE or FAULT, then
submits. `action()` snapshots the printer, arms for printer/session/sequence/op id and the named
action, registers the submission on the operation, then submits. `printer_event()` uses the same
correlator for target operations such as select/mount whose success kind is not ACTION_DONE.
`heater_ready()` preserves the current dual evidence path: an already-ready verified snapshot or a
correlated HEATER_READY event, with fresh temperature verification after the wait. It does not turn
the heater off on abort.

Some workflows wait for either a unit completion or a fresh inlet edge. They pass a typed immutable
`EventMatch` describing the additional printer event. The executor still owns session/sequence/op-id
correlation and returns which event won; it does not interpret the sensor edge. Arbitrary predicates
and scheduler waiters are not exposed.

Late ACTION_DONE/ACTION_FAILED evidence continues through `OperationManager.note_printer_event`
before scheduler delivery. This preserves the current rule that late matching evidence can clear
only its own submission's motion hold.

## Stop contract: moved intact

There is one public blocking call:

```python
stop(operation, unit, slot, token, assist=False) -> StopResult
```

It preserves today's algorithm exactly:

1. snapshot the connected session and arm for MOTION_STOPPED or MOTION_FAULT **before** sending stop
   (or assist-off);
2. settle the first confirmation window;
3. if the driver reports `STOP_CONFIRMING` for the exact `(session, slot, token)`, arm once more for
   `stop_confirm_s + 4 s`, checking for a retained `STOP_CONFIRMED` verdict both before and after;
4. accept only a correlated MOTION_STOPPED or the driver's exact retained `STOP_CONFIRMED` verdict;
5. on a terminal fault/refusal, allow the existing one fresh retry token; never replace a stop that
   the driver still reports as confirming;
6. after confirmation, resolve the operation's unit stop only when the unit has no remaining stop
   obligations; otherwise return an unconfirmed result whose caller holds the operation.

The inlet-clear path requires a split phase because its callback must arm before sending the urgent
stop, while the macro may return before the acknowledgement. `begin_stop()` therefore returns an
opaque `StopTicket`; `finish_stop(operation, ticket)` returns `StopResult`. The ticket owns the waiter,
token, session and slot and is never published or stored in an assist-status DTO. Cancellation of an
assist owner cancels its ticket through the executor. `stop()` is implemented as begin plus finish.
No workflow may construct, inspect or settle a stop waiter.

Urgent fire-and-forget stops remain permitted only where waiting is impossible at callback time.
Every such call must first create a `StopTicket`, and the owning workflow must later call
`finish_stop`; an architecture test rejects direct `unit.stop()`/`unit.assist(..., False, ...)` in
coordinator modules outside `MotionExecutor`.

### Stop characterization before extraction

Characterization tests pin these cases against the current implementation before production code
moves:

- immediate acknowledgement and correlated MOTION_STOPPED;
- immediate STOP timeout while the ACE2 stop engine sends its delayed duplicate and confirms idle;
- follow-up STOP timeout retained as confirming, including the extended wait;
- MOTION_FAULT waking the waiter immediately and permitting only the current fresh retry;
- retained confirmed verdict after the event misses the window;
- refusal, disconnect, session change, wrong token and stale sequence never confirming;
- assist-off using the same evidence rules;
- inlet-edge stop acknowledged before and after the macro returns, repeated clear edges issuing one
  stop, owner removal cancelling the ticket, and no double stop;
- guard failure never cancelling STOP or RECOVERY waits;
- unresolved results retaining the lease and exact recovery obligation.

The tests assert command count and order, tokens, wait purposes, driver verdict lookups and operation
footprints. The extraction is rejected if any expectation changes.

## Removal of result side channels

`last_motion_reason`, `last_action_reason` and `last_action_data` are deleted. Every production reader
is migrated to the local result from the command it issued:

| Current reader | Replacement |
| --- | --- |
| `select.py` park, length feed and capture extrude | local `ActionResult` or `MotionResult` |
| `unload.py` ACE reverse, paired extruder reverse and tip-shape data/reason | local result; tip recipe reads `ActionResult.data` |
| `unload_only.py` park | local `ActionResult` |
| `adaptive.py` bounded retract | local `MotionResult` |
| `measure.py` first combined sensor/motion wait and later bounded moves | local `MotionResult`; winning `event` identifies arrival versus completion |
| `qualify.py` park, feed, retract, assisted action and refusal-vs-uncertain wording | local results and `issued` |
| `recovery.py` error-clear motion | local `MotionResult` |
| `edge_feed.py` capture failure | local `MotionResult` |

The initializers in `recovery.py` disappear. Tests may no longer set or inspect these fields; focused
tests assert result values. An AST architecture test forbids the three names in production.

## Edge feed and capture feed

Neither helper receives the coordinator. Their public inputs are explicit:

```python
edge_feed(executor, operation, destination, unit, plan, guard, inlet, hooks) -> EdgeFeedResult
capture_feed(executor, operation, destination, unit, plan, guard) -> CaptureFeedResult
```

`EdgeFeedPlan` contains the immutable total, tail, chunk, speed, deadline and command limit.
`CaptureFeedPlan` contains target distance, chunk and deadline. `guard()` is assembled by the caller
from frozen route/source/printer facts and returns a reason; `inlet()` reads the qualified sensor.
`hooks` contains the existing accounting callbacks. Status publication is updated by the owning
workflow from each returned attempt DTO rather than by the helper mutating `coord.edge_feed_status`.

The executor supplies correlated motion, stop and observation results. `edge_feed` retains contact,
progress and fresh-edge policy; `capture_feed` retains catch-up policy and its single bounded command
for an unmeasured unit. Neither helper can reserve resources, finish an operation, inspect another
workflow, or call a coordinator private method. Direct helper tests use a real executor fixture and
operation handle rather than a coordinator-shaped fake.

## Staged implementation

Each stage ends green and may keep only forwarding wrappers that return the new result unchanged.
No stage may maintain both a typed result and a side-channel reason.

1. **Characterize stops and results.** Add the stop matrix above and result-contract tests around the
   current code. No production behavior changes.
2. **Add DTOs and executor shell.** Introduce `MotionExecutor`, `EventMatch`, result DTOs and the
   executor-owned settle/correlation utility. Existing coordinator primitives delegate to it; callers
   still use wrappers temporarily.
3. **Move stops first.** Move `_confirmed_stop`, `_stop_confirmed`, `_arm_stop`, verdict matching and
   the inlet-edge split path together. Delete the old implementations in the same change. Add the AST
   guard against alternate stop waits and direct blocking stops.
4. **Move motion and printer actions.** Convert select/unload/unload-only, then adaptive/recovery,
   then qualify/measure. Each caller consumes its local typed result. Delete the reason/data side
   channels when the final reader moves.
5. **Move heater and target event waits.** Convert select, adaptive discovery and unload-only to
   executor methods. Retain target verification after every accepted event.
6. **Narrow sensor-guided helpers.** Convert `edge_feed` and `capture_feed` to executor + operation +
   explicit plans/ports, then migrate select, adaptive, measure and qualify callers. Remove
   coordinator-shaped test fakes and helper access to coordinator state.
7. **Delete wrappers and harden boundaries.** Remove `_motion`, `_action`, `_printer_event`,
   `_heater_ready`, `_confirmed_stop`, `_stop_confirmed` and `_arm_stop` from coordinator mixins.
   Architecture tests forbid scheduler waits, printer/unit submission correlation and driver stop
   verdict reads outside the executor (driver internals remain exempt).

## Gates and acceptance

Focused gates run at every stage: stop engine/driver contracts, executor/result tests, operation
cleanup architecture tests, then coordinator and Klipper tests. Every stage finishes with the full
upstream-emulator suite.

Hardware gates are deliberately concentrated where evidence handling changes:

- after stage 3, run the T0/T1 swap check and deliberately exercise a written STOP acknowledgement
  timeout; confirmation must come through the delayed duplicate/idle evidence with no unresolved
  obligation;
- after stage 6, run the monitored Cube_PLA print with all hub swaps, including unload tip shaping,
  edge feed, capture, assist-off and pause/resume;
- any stop or sensor-edge failure blocks stage 7. A log-only discrepancy also blocks deletion of the
  old path until explained.

Acceptance requires:

- one implementation of event correlation, abort/guard settling, heater waiting and confirmed stop;
- no result side channels and no coordinator-shaped dependency in edge/capture helpers;
- no alternate stop-and-wait loop anywhere in `openace/coordinator`;
- byte-identical public status and unchanged operator messages unless a separately reviewed wording
  change is made;
- unchanged operation footprints, terminal decisions, reservation ownership and printer begin/end
  balance;
- all characterization, architecture, coordinator, Klipper and full-suite gates green, followed by
  both hardware gates.

## Non-goals

- This step does not extract complete select/unload/measure workflow classes from the coordinator
  MRO; that is a later architecture step.
- It does not change the ACE stop engine, driver retry policy, travel validation, adaptive policy,
  capture distances or heater policy.
- It does not redesign scheduler/reactor integration or make execution asynchronous.
- It does not change public commands, persistence or status schemas.

## Review changes (Claude)

1. **Acknowledgement timeouts cannot be forced on hardware.** Stage 3's hardware gate cannot
   "deliberately" produce an ACE2 stop-ack timeout. It happens naturally: 3 in the 18-swap run of
   2026-09-28. The gate therefore requires log evidence that at least one tolerated timeout occurred
   during the swap check or the print and was confirmed with no unresolved obligation. If none occurs,
   the stage-6 print gate carries the check.
2. **Order against step 3.** Stage 1 (characterisation, tests only) may start at once. Stages 2+ start
   only after step 3's full-print gate on 6c4500e passes and the independent review of step 3 is
   dispositioned.

## Decision pending (from stage-3 review)

Rule 5 says "never replace a stop that the driver still reports as confirming". HEAD 96e14de, the code
that ran the clean 18-swap print, did send one `:retry` stop when the extended confirming window
ended with the stop still unconfirmed. Stage 3 keeps that exactly: behaviour-preserving comes first.
Whether a still-confirming ACE2 stop should instead be left to the driver's own duplicate-stop
strategy is a separate decision, to be made with hardware evidence, not inside a refactor.
