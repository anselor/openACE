# Architecture migration step 2: typed assist and operation state

**Status: approved with additions (Claude review, 2026-09-28).** This step replaces two scattered state representations behind compatibility
adapters. It does not yet move operation policy out of `Coordinator`; that is step 3. The purpose here
is to give every piece of state one typed owner, remove the JSON/status hazard of live dictionaries,
and make the recovery-held state explicit before lifecycle policy is extracted.

The implementation is split and gated in order: **2a `AssistOwner`**, then **2b
`OperationRecord`**. Each part must keep the existing stop protocol, waiter correlation, reservation
ordering, abort behavior and hardware-tested messages.

## 2a. `AssistOwner`

### Model and identity

Add `openace/coordinator/assist_state.py` with these application types:

- `AssistOwner`: mutable internal state for one assist session. Its fields are `owner_id`, `head`,
  `destination`, `unit`, `slot`, `session`, `state`, `direction`, `qualification`, `reason`, `mode`,
  `regulation`, and `edge_stop_issued`. State and direction use constrained string constants during
  this compatibility step (`starting/enabled/stopping/uncertain`, `feed/rollback`) so no behavior is
  hidden in enum conversion.
- `AssistOwnerStatus`: a frozen, JSON-safe DTO containing only the public scalar fields currently
  emitted by `buffer_status()`. It intentionally excludes `Destination`, waiters, callbacks, unit
  objects and operation records. It has an explicit `as_dict()` projection preserving the existing
  status keys and values.
- `AssistOwners`: the head-keyed registry. It owns lookup, insertion, removal, event matching and DTO
  snapshots. It never exposes its backing dictionary through status.

Every assist gets its **own operation identity** from `_op("buffer")`, including adaptive and measure
assist probes. That id is the transport parent for assist start/cancel, the reservation holder after
handoff, the key for unresolved-stop evidence, and the id used by recovery. It is never the selection,
measure-stage or adaptive operation id. `AssistOwner` therefore has no persistent `parent` field.

There is a short-lived abort-scope association while an owner is being established. The registry maps
the creating workflow operation to the new owner until start either fails or reaches its handoff point.
It is control state, not ancestry and not published status. Abort stops an owner when it is still in
that scope, or when the abort concerns the same head, preserving today's rule. Successful handoff
removes the scope association; a persistent assist then survives the completed selection independently.
Shutdown still cancels pending transport work by `owner_id`, which is the assist start's real parent.

### Lease lifecycle

An assist lease is always held under `owner.owner_id`:

1. A workflow owns the relevant head/unit resources when it starts assist.
2. Before a yield-free handoff, those resources are transferred atomically from the workflow id to the
   owner id. The existing select preparation borrow is the inverse: release the owner lease, acquire the
   workflow lease without yielding, then restore the owner lease under `owner_id` on exit.
3. A confirmed assist stop removes the owner, cancels any edge waiter, clears the owner's stop
   obligation and releases only the owner's lease.
4. An unconfirmed stop changes the owner to `uncertain`, retains/reacquires its unit lease, and keeps an
   unresolved stop under `owner_id` until recovery. It never keeps the completed selection alive.

The registry provides small compatibility methods (`get`, `contains_head`, `owners`, `status`) while
call sites are converted. `Coordinator.buffer_owners` may temporarily be a read-only mapping view for
tests and binding code, but production code must stop indexing or mutating owner dictionaries. There is
one constructor path for owners and one removal path, so edge-waiter cancellation cannot be skipped.

### Edge stops and live-tested behavior

Waiters remain out of `AssistOwner`. The existing private edge-stop correlation remains keyed by
`owner_id` and stores `(waiter, stop_op, session)` until step 4 introduces typed motion results. The
following behavior is pinned unchanged:

- an inlet edge sends one stop, and assist-off confirms that same stop without sending another;
- a delayed acknowledgement may arrive after the printer macro returns;
- start failure, slot removal, link loss and motion fault make the owner uncertain and retain recovery
  obligations;
- lost-link preservation of the historical loaded record remains unchanged;
- shutdown cancels an unsent assist start before sending priority stops;
- rollback-assist hooks, adaptive probes and measure probes use the same owner lifecycle;
- an enabled owner can be borrowed atomically by a selection or purge and restored afterwards;
- confirmed stop releases only that owner; failed stop never releases its lease.

`buffer_status()` becomes `AssistOwners.status()`. It constructs `AssistOwnerStatus` DTOs; `_plain`
filtering is deleted. The host's top-level JSON sanitizer remains a last-resort bug barrier, not the
normal serialization mechanism.

### 2a acceptance

All six current producer/consumer modules (`assist`, `adaptive`, `unload`, `measure`, `select`,
`recovery`) use attributes or registry methods, not dict keys. Tests cover construction, every state
transition, abort scope, atomic borrow/handoff, edge-waiter cleanup, recovery and JSON serialization.
The step-0 strict xfail for a successful swap **flips to passing in 2a**: the persistent owner has an id
different from both selections, has no selection parent, holds its own lease, and both selection
footprints are empty.

## 2b. `OperationRecord`

### Record and registry

Add `openace/coordinator/operation_state.py` with:

- `OperationRecord`, keyed by `op_id`, with `head: Optional[str]`, `kind`, `state`, tracked unit/slot
  pairs, unresolved units, an optional `MotionHold`, printer submissions and their correlation state,
  timed-assist tokens, assist-expiry failure, quieted head, and whether the printer operation was begun.
- `OperationState` constants for `active`, `aborting`, `held_for_recovery`, `supervised_stopped` and
  `resolved`. These are observable facts in this step, not a new workflow engine.
- `PrinterSubmission`, containing sub id, printer session, submission index, highest accepted sequence
  and whether stopped evidence was consumed. The record also owns `next_submission_index`,
  `latest_motion_index` and the submission responsible for a motion hold.
- `MotionHold`, containing the submission id and reason.
- `OperationRecords`, the sole registry and writer of records.

This replaces, without shadow copies:

| Existing state | `OperationRecord` field |
|---|---|
| `_head_for_op` | `head` |
| `_op_slots` | `slots` |
| `_unresolved` | `unresolved_units` |
| `_motion_uncertain` + `_motion_sub` | `motion_hold` |
| `_held_after_abort` | `state == held_for_recovery` |
| `_printer_subs`, `_sub_index`, `_motion_at`, `_sub_seq_seen`, `_sub_stopped` | `submissions` and correlation fields |
| `_assist_tokens` | `assist_tokens` |
| `_assist_failed` | `assist_failure` |
| `_quieted` | `quieted_head` |

`stop_pending` remains a per-unit derived/cache value in this step because its ownership moves with
stop policy in step 3. Reservations also remain in `Reservations`; a record does not duplicate their
keys. Persistent assist owners are records of kind `assist` when they have unresolved stop evidence,
but `AssistOwner` remains the authority for the assist session itself. Synthetic unexpected-motion
owners get records with no head, so they use the same recovery lifecycle instead of recreating the old
maps.

### Compatibility adapters

Existing coordinator methods keep their signatures: `_begin_op`, `_end_op`, `_track_slot`,
`_register_submission`, `_raise_motion_hold`, `_restore_quieted`, abort and recovery delegate to
`OperationRecords`. Event correlation reads and updates the matching record. `_end_op` calls one
registry finalizer that removes the complete record only after it is resolved.

For a short migration window, the old private attributes are mapping/set views backed by the registry,
not dictionaries containing duplicate state. They support the exact reads and writes still made by
workflow mixins and the binding. A mutation through a view updates the record. Architecture tests ratchet
these accesses down; step 3 deletes the views after callers move to `OperationManager`. New production
code may not use the compatibility views.

`active_operations()` and an operation-footprint DTO are added as read APIs for the host and tests.
Neither exposes a mutable `OperationRecord`. Binding shutdown/abort code may continue through its
adapter until step 3, but status and diagnostics consume DTOs.

### Recovery-held state from the first version

Abort transitions the record to `aborting`. After all requested stops:

- no unresolved unit and no motion hold: release existing reservations, restore the sensor, balance the
  printer operation and resolve/remove the record;
- unresolved unit or motion hold: transition to `held_for_recovery`, retain reservations and all
  correlation evidence;
- late matching printer evidence may clear only its record's matching `MotionHold`; it resolves the
  record only if unit obligations are also empty;
- recovery removes obligations individually and resolves the record only when all are gone;
- failed recovery leaves the same record, lease and operator question intact, with no partial release.

This is representation centralization, but it fixes ambiguity that the old set-plus-dictionaries made
possible: `held_for_recovery` is a first-class terminal-intermediate state, never inferred from which
maps happen to contain the id.

Supervised qualification/measurement stages transition their short-lived stage record to resolved while
the trial lease remains deliberately held under the trial id. The trial is not disguised as a leaked
active operation.

### Measurement stop

A supervised measure stop invalidates evidence that belonged to the stopped probe. Before resolving the
stage record it clears `candidate`, `probe_credit_initial` and `probe_credit_remaining`; it retains the
trial and its supervised lease. Reusing withdrawal credit after the supervising stage has stopped would
authorize later motion from evidence whose operation has ended, so retaining it is unsafe rather than a
compatibility requirement.

The step-0 strict xfail for measure stop **flips to passing in 2b**. It does not wait for step 3.

### 2b acceptance

- There is one `OperationRecord` for every active or recovery-held id and no duplicated per-op state.
- The full step-0 cleanup matrix passes, including printer begin/end balance, failed recovery,
  persistent-assist failure and late motion evidence.
- Operation and assist status are built from immutable DTOs and are JSON serializable by construction.
- The production private-reach baseline shrinks; negative ratchet tests remain green.
- Existing method signatures, refusal text, stop ordering, reservations and hardware behavior do not
  change except for the two characterized defect fixes above.

## Implementation order and gates

1. Add `AssistOwner`, DTO and registry with characterization tests; convert `assist.py` first.
2. Convert adaptive, unload, measure, select and recovery; remove owner dict mutation and `_plain`.
3. Run coordinator, Klipper/status and architecture suites; flip the assist-owner xfail.
4. Add `OperationRecord`, registry and compatibility views. Route initialization and the existing
   operation helper methods through them.
5. Convert event correlation, abort/recovery, sensor quieting and assist timer bookkeeping one state
   group at a time, running their focused suites after each group.
6. Clear measure evidence on supervised stop and flip its xfail.
7. Run architecture tests, coordinator tests, then the full upstream-emulator suite.

Step 3 subsequently moves lifecycle and reservation policy into `OperationManager` and deletes the
compatibility views. Step 2 must not anticipate that move by changing workflow admission, operation-id
generation or stop policy.

## Review additions (Claude)

1. **Hardware gates.** Assist is live-tested stop behaviour, and 2a changes the owner identity that the
   transport's cancel parent, the edge stop and recovery all key on. After 2a is committed, deploy and
   run the standalone T1/T0 swap check (tip-shape rollback assist, then load assist). After 2b, run a
   full monitored Cube_PLA print. Step 3 does not start until both pass.
2. **Transport parent.** A test asserts that every assist start's transport `parent_op` is the owner's
   `owner_id`, for select, adaptive probe, measure probe and the rollback hooks, so
   `cancel_pending(owner_id)` still withdraws an unsent start at abort and at shutdown.
3. **Abort scope, pinned both ways.** Tests cover: aborting the creating workflow before handoff stops
   the owner; aborting a later, unrelated operation on another head does not; an abort on the same head
   does, as today.
