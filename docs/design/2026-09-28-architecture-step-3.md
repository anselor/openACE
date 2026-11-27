# Architecture migration step 3: operation lifecycle and policy

**Status: approved with additions (Claude review, 2026-09-28).** Step 2 established typed `AssistOwner` and `OperationRecord` storage without
changing control flow. Step 3 makes `OperationManager` the sole owner of operation lifecycle and
reservations. Workflows stop assembling cleanup from dictionaries and instead act through an
`Operation` handle. Motion execution remains in the coordinator until step 4.

This is a behavior-preserving extraction. Stop ordering, refusal text, load-state changes, assist
handoff, supervised trials, recovery questions and all hardware timeouts remain unchanged.

## Ownership and types

`openace/coordinator/operations.py` contains the following application types:

- `OperationManager`: owns `OperationRecords`, `Reservations`, abort requests, held obligations,
  printer-operation balance and terminal cleanup. No workflow writes an `OperationRecord` or a
  reservation directly.
- `Operation`: an opaque handle for one record. It exposes the operation id and read-only head/kind,
  plus commands such as `track_slot`, `register_submission`, `hold_motion`, `quiet_sensor`,
  `begin_printer`, `finish`, and `abort_requested`. A stale handle fails closed after its record is
  resolved.
- `Commit`, `Abort` and `HoldForOperator`: frozen terminal decisions. `Commit` means all owned work is
  proved stopped and normal cleanup may run. `Abort` carries the reason and the stop/motion evidence
  obtained by the abort executor. `HoldForOperator` carries the reason and explicit unresolved unit or
  printer-motion obligations. These decisions are internal; existing `Outcome` and
  `QualifyOutcome` values remain the public workflow results.
- `AbortPlan`: an immutable snapshot of the affected head, tracked slots and assist abort scope. The
  manager creates it; the existing coordinator stop primitives execute it in this step and return the
  evidence used to construct `Abort` or `HoldForOperator`. Step 4 moves that execution to
  `MotionExecutor` without changing the manager contract.
- `WaitPurpose`: `NORMAL`, `STOP`, or `RECOVERY`. It replaces conclusions drawn from substrings in an
  operation id.

`OperationRecord` remains internal storage. Its reservation keys become a field owned by the manager,
so the record and lease cannot disagree. Trial-stage records may name a separate `lease_owner_id`: a
qualification or measurement trial owns the long-lived lease while each stage owns its submissions,
holds and terminal state. Persistent assist operations continue to own their own records and leases.

## Lifecycle and reservation policy

Opening is all-or-nothing:

1. `manager.open(op_id, head, kind, keys, guard=None, lease_owner_id=None)` checks every key.
2. It acquires the complete lease and creates the record without yielding.
3. Failure creates no record and changes no reservation.

Where current code must perform non-moving preflight before acquiring a lease, it does so first.
Select's assist borrowing uses explicit manager operations `borrow_assist` and `restore_assist`; the
yield-free release/acquire ordering from step 2a is retained. Qualification and measurement use
`open_trial` for the long-lived lease and `open_stage` for child operation records. Unexpected-motion
and shutdown obligations use `adopt_hold`; they do not bypass the manager by manufacturing records.

An operation ends exactly once through `Operation.finish(decision)`:

- `Commit` restores any quieted sensor, ends the printer operation once, releases the operation's
  lease, marks the record resolved and removes it.
- `Abort` performs the same cleanup only when the decision contains no unresolved stop and no motion
  hold. Load-state invalidation remains a workflow decision because the manager does not own loaded
  facts.
- `HoldForOperator` restores what can safely be restored, ends the printer operation once, retains the
  lease, and leaves the record in `held_for_recovery` with its exact obligations.
- a supervised stage ends with `Commit` for the stage record while the trial lease remains. A stopped
  trial is represented by the trial object and lease, not by a leaked active stage.

`begin_printer` is idempotent for one handle but records whether it actually called the printer. Every
terminal path calls the matching `end_operation` exactly once if and only if begin succeeded. No
workflow calls the printer's begin/end methods directly.

Abort scope is manager policy. `request_abort(op_id)` marks that record aborting. A head-scoped abort
selects active operations on that head and assist owners still in that workflow's establishment scope;
it does not touch an unrelated head. The manager creates the immutable `AbortPlan`, and the current
coordinator executes stops in the existing order. `complete_abort(plan, evidence)` chooses `Abort` or
`HoldForOperator`; workflows do not release reservations based on local tests.

Recovery asks the manager for held operations and resolves obligations through named methods:
`resolve_unit_stop`, `resolve_motion_hold`, and `resolve_assist_hold`. A record is released only when
all obligations are clear. A failed recovery mutates no unrelated obligation and retains the same
question and lease. `stop_pending` is derived from held records rather than maintained independently.

## Submission correlation and operation guard

Submission registration, sequence acceptance, motion holds and late-evidence resolution move intact
from `RecoveryMixin` to `OperationManager`. `on_printer_event` delegates evidence recording to the
manager before delivering the event to the scheduler, preserving the current late-event rule.

The typed terminal decisions belong in **step 3**, because terminal cleanup cannot have one owner while
workflows still decide independently whether to release. The per-operation guard also belongs in
**step 3**, rather than waiting for workflow extraction in step 6. It is lifecycle policy and removes
the current safety-sensitive MRO override immediately.

`Scheduler.Waiter` gains separate `correlation_id`, `operation_id`, and `purpose`. An `Operation` may
install a guard callable that returns an empty string while its frozen assumptions remain valid, or a
reason otherwise. The common settle loop:

1. checks the operation's abort request;
2. for `NORMAL` waits, checks its guard before each pump;
3. exempts `STOP` and `RECOVERY` waits by `WaitPurpose`, never by matching `"stop"` in an id;
4. cancels the waiter and records the guard reason on failure.

Measurement installs `_measure_live_guard` on each stage operation. `MeasureMixin._settle` is deleted.
Its existing source/session/routing/printer checks remain unchanged, but their invocation no longer
depends on `Coordinator` base-class order or `MeasureTrial.owns(op_id)` string relationships. Step 6
later moves the guard implementation into `MeasureWorkflow`; it does not change this contract.

## Compatibility deletion and public facade

All step-2 compatibility views are deleted: `_head_for_op`, `_op_slots`, `_unresolved`,
`_motion_uncertain`, `_motion_sub`, `_held_after_abort`, `_printer_subs`, `_sub_index`, `_motion_at`,
`_sub_seq_seen`, `_sub_stopped`, `_assist_tokens`, `_assist_failed`, and `_quieted`. Production code
uses `Operation` methods or manager queries. Tests use immutable operation-footprint DTOs.

The four remaining binding-to-coordinator private reaches are removed in the same step. The
`Coordinator` facade exposes named public methods for pause handling, unit-stop refusal, route
fingerprinting and current head/tool provenance; `openace.py` and `RoutingAdapter` use those methods.
These facade methods do not expose `OperationRecord` or mutable collections.

## Caller migration, staged

The implementation is staged so every intermediate commit has one lifecycle authority:

1. **Foundation — `operation_state.py`, `operations.py`, `reservations.py`, `scheduler.py`,
   `recovery.py`.** Add the manager and handle, move record/submission/hold mutation behind it, add
   waiter purpose and guard support, and keep thin coordinator delegates temporarily. No workflow
   changes yet.
2. **Selection — `select.py`, `unload.py`, `unload_only.py`.** Replace manual acquire/begin/end/release,
   slot tracking, quieting and printer begin/end with handles. `_fail` produces a terminal decision.
   Assist borrowing and handoff use manager methods.
3. **Adaptive and assist — `adaptive.py`, `adaptive_flow.py`, `assist.py`, `edge_feed.py`.** Track
   slots, assist timers, unexpected motion, persistent-owner failures and abort scope through handles.
   `AssistOwners` remains assist-session authority; `OperationManager` owns only its operation and
   lease.
4. **Supervised workflows — `qualify.py`, `measure.py`.** Model trial lease versus stage operations,
   convert halt/close/recovery paths, install the measurement guard, delete the `_settle` override,
   and retain the step-2 rule that a measure stop clears candidate and credit.
5. **Recovery — `recovery.py`.** Convert abort execution and recovery resolution to plans and typed
   decisions, derive `stop_pending`, and delete the old lifecycle helpers and compatibility views.
6. **Host adapters — `klipper/extras/openace.py`, `openace_runtime.py` and architecture tests.** Remove
   the four remaining private reaches, use operation DTOs for status/shutdown, and reduce the ratchet
   baseline to zero coordinator-private reaches.

At each stage, old delegates may call the manager, but no compatibility mapping may be restored and
no second reservation owner may exist. Once a workflow is converted, an architecture test forbids it
from reading `OperationRecord`, `OperationRecords`, `Reservations`, or another workflow's lifecycle
state directly.

## Non-goals

- Step 3 does not move `_motion`, `_action`, `_printer_event`, heater waits or confirmed-stop mechanics;
  that is step 4's `MotionExecutor`.
- It does not extract workflow classes from the coordinator MRO; step 6 consumes the manager contract.
- It does not move loaded-record or assist-session ownership.
- It does not alter public commands, status schema, refusal text, timing or physical policy.

## Acceptance and gates

- Every operation and held recovery obligation is owned by `OperationManager`; reservations have no
  independent mutation path.
- Every operation reaches exactly one typed terminal decision. Printer begin/end counts balance on
  success, refusal, raised exception, external abort, supervised stop and failed recovery.
- Recovery cannot partially release a held operation, and late matching evidence clears only the
  operation and submission that own it.
- Measurement guard tests prove invalidation during a normal wait and prove stop/recovery waits remain
  possible. No op-id substring controls safety behavior.
- The step-0 cleanup matrix and status snapshots remain green; the operation footprint is unchanged
  except for its typed state representation.
- Compatibility views are gone. The private-reach ratchet reports zero host-to-coordinator private
  reaches and has negative tests for handle/record bypasses.
- Focused gates run after each caller group, followed by architecture, coordinator and the full
  upstream-emulator suite. Because reservation and abort policy change, deployment requires the same
  monitored full-print gate used after step 2b.

## Review additions (Claude)

1. **STOP is set centrally, and tested.** `WaitPurpose.STOP` is set inside the one stop-wait primitive
   (`_arm_stop`, used by `_confirmed_stop` and the edge and urgent stop paths). It is never passed ad hoc
   by callers, and recovery waits likewise get `RECOVERY` from the recovery primitive. A test walks
   every stop and recovery path in the cleanup matrix and asserts that each waiter it creates carries
   the right purpose. A guard failure must never cancel a stop wait, since "invalid source state must
   never prevent stop" is the invariant the old override protected.
2. **Commit and hardware cadence.** Each of the six caller stages is its own commit after the full
   suite. After stage 2 (selection, unload), deploy and run the T0/T1 swap check. After stage 6, the
   monitored full print. Stages 3–5 need no hardware in between unless they change a stop path's
   behaviour.
3. **Exception paths.** The terminal-decision tests include a workflow body that raises: the
   manager's `finish` must still run exactly once (context-manager or `try/finally` in the handle),
   with printer end balanced and the lease released or held according to the evidence.
