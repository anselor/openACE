"""Operation lifecycle and reservation policy.

Workflows use :class:`Operation` handles; the manager is the only lifecycle and reservation writer.
"""
from dataclasses import dataclass
import logging
from typing import Callable, Iterable, Optional, Set, Tuple

from .operation_state import (OP_ABORTING, OP_HELD, OP_RESOLVED, MotionHold,
                              OperationRecord, OperationRecords, PrinterSubmission)
from .reservations import Reservations


@dataclass(frozen=True)
class Commit:
    note: str = ""


@dataclass(frozen=True)
class Abort:
    reason: str
    unresolved_units: Tuple[str, ...] = ()
    motion_reason: str = ""


@dataclass(frozen=True)
class HoldForOperator:
    reason: str
    unresolved_units: Tuple[str, ...] = ()
    motion_reason: str = ""


@dataclass(frozen=True)
class AbortPlan:
    op_id: str
    head: Optional[str]
    slots: Tuple[Tuple[str, int], ...]
    reason: str


@dataclass(frozen=True)
class OperationStatus:
    op_id: str
    head: Optional[str]
    kind: str
    state: str
    slots: Tuple[Tuple[str, int], ...]
    unresolved_units: Tuple[str, ...]
    reservation_keys: Tuple[str, ...]


@dataclass(frozen=True)
class RecoveryObligation:
    op_id: str
    head: Optional[str]
    slots: Tuple[Tuple[str, int], ...]
    unresolved_units: Tuple[str, ...]
    motion_reason: str
    held: bool


class Operation:
    """Opaque command handle for one live record."""
    def __init__(self, manager: "OperationManager", op_id: str) -> None:
        self._manager = manager
        self.op_id = op_id

    def _record(self) -> OperationRecord:
        record = self._manager.records.get(self.op_id)
        if record is None:
            raise RuntimeError("operation %s is no longer active" % self.op_id)
        return record

    @property
    def head(self): return self._record().head
    @property
    def kind(self): return self._record().kind
    def track_slot(self, unit_id: str, slot: int) -> None:
        self._record()
        self._manager.track_slot(self.op_id, unit_id, slot)
    def register_submission(self, submission_id: str, session: int) -> int:
        self._record()
        return self._manager.register_submission(self.op_id, submission_id, session)
    def hold_motion(self, submission_id: str, reason: str) -> None:
        self._record()
        self._manager.hold_motion(self.op_id, submission_id, reason)
    def set_guard(self, guard: Optional[Callable[[], str]]) -> None:
        self._record().guard = guard
    def quiet_sensor(self, head: str) -> str:
        self._record()
        return self._manager.quiet_sensor(self.op_id, head)
    def begin_printer(self, seconds: float) -> None:
        self._record()
        self._manager.begin_printer(self.op_id, seconds)
    def abort_requested(self) -> str:
        return self._manager.abort_reason(self.op_id)
    def finish(self, decision, after_release=None) -> str:
        return self._manager.finish(self.op_id, decision, after_release=after_release)
    def finish_supervised(self, reason: str = "") -> str:
        return self._manager.finish_supervised(self.op_id, reason)
    def run(self, body, on_exception: Callable[[Exception], object]):
        """Run a workflow body and guarantee one terminal decision if it raises."""
        try:
            return body()
        except Exception as exc:
            self.finish(on_exception(exc))
            raise


class OperationManager:
    """The sole writer of operation records and the reservation table."""
    def __init__(self, printer=None) -> None:
        self.records = OperationRecords()
        self.reservations = Reservations(self._reservation_changed)
        self.printer = printer
        self._abort_reason = ""
        self._abort_scopes = set()  # type: Set[str]
        # Operations that reached a terminal decision (I4). A later `ensure()` of the same id (a stop
        # obligation, a submission) must not make a finished workflow look open again.
        self._finished = set()  # type: Set[str]

    def _reservation_changed(self, action: str, op_id: str, keys) -> None:
        if action == "acquire":
            record = self.records.ensure(op_id)
            record.reservation_keys.update(keys)
            if record.lease_owner_id is None:
                record.lease_owner_id = op_id
        else:
            record = self.records.get(op_id)
            if record is None:
                return
            record.reservation_keys.difference_update(keys)

    def open(self, op_id: str, head: Optional[str], kind: Optional[str], keys: Iterable[str] = (),
             guard: Optional[Callable[[], str]] = None,
             lease_owner_id: Optional[str] = None) -> Optional[Operation]:
        if self.records.get(op_id) is not None:
            raise RuntimeError("operation %s already exists" % op_id)
        keys = tuple(keys)
        owner = lease_owner_id or op_id
        if keys and not self.reservations.acquire(keys, owner):
            return None
        self._finished.discard(op_id)
        record = self.records.ensure(op_id, head, kind)
        # Reservation acquisition creates a provisional record through the callback before this
        # line. Only open(), which owns creation, may replace that provisional op-id-derived kind.
        if kind is not None:
            record.kind = kind
        record.lease_owner_id = owner
        record.guard = guard
        if owner != op_id:
            record.reservation_keys.update(self.reservations.held_by(owner))
        return Operation(self, op_id)

    def open_trial(self, op_id: str, head: str, kind: str,
                   keys: Iterable[str]) -> Optional[Operation]:
        # The trial owns a long-lived lease, not an in-flight workflow. Child stages carry the head
        # while they execute; keeping it off the trial preserves the distinction in active status.
        return self.open(op_id, None, kind, keys)

    def open_stage(self, op_id: str, head: str, kind: str, trial_op: str,
                   guard: Optional[Callable[[], str]] = None) -> Operation:
        if self.records.get(trial_op) is None:
            raise RuntimeError("trial operation %s is not active" % trial_op)
        operation = self.open(op_id, head, kind, guard=guard, lease_owner_id=trial_op)
        if operation is None:
            raise AssertionError("a child stage does not acquire an independent lease")
        return operation

    def ensure(self, op_id: str, head: Optional[str] = None,
               kind: Optional[str] = None) -> Operation:
        self.records.ensure(op_id, head, kind)
        return Operation(self, op_id)

    def handle(self, op_id: str) -> Optional[Operation]:
        return Operation(self, op_id) if self.records.get(op_id) is not None else None

    def track_slot(self, op_id: str, unit_id: str, slot: int) -> None:
        record = self.records.ensure(op_id)
        pair = (unit_id, slot)
        if pair not in record.slots:
            record.slots.append(pair)

    def register_submission(self, op_id: str, sub: str, session: int) -> int:
        record = self.records.ensure(op_id)
        index = record.next_submission_index
        record.next_submission_index += 1
        record.submissions[sub] = PrinterSubmission(sub, session, index)
        return index

    def hold_motion(self, op_id: str, sub: str, reason: str) -> None:
        self.records.ensure(op_id).motion_hold = MotionHold(sub, reason)

    def add_unresolved(self, op_id: str, unit_id: str) -> None:
        record = self.records.ensure(op_id)
        record.unresolved_units.add(unit_id)
        record.unresolved_versions[unit_id] = record.unresolved_versions.get(unit_id, 0) + 1

    def has_unresolved_unit(self, unit_id: str) -> bool:
        return any(unit_id in record.unresolved_units for record in self.records.values())

    def has_unresolved(self) -> bool:
        return any(record.unresolved_units for record in self.records.values())

    def abort_scope_ids(self) -> Set[str]:
        """Workflow scopes reached by an external abort; persistent assist owners follow their
        creating workflow/head through BufferAssistMixin and are not independent abort roots."""
        return {record.op_id for record in self.records.values()
                if record.kind != "assist" and not record.kind.endswith("-trial")
                and (record.head is not None or record.slots)}

    def has_workflows(self, excluding_scope: Optional[str] = None) -> bool:
        return any(not (record.state == OP_HELD and record.head is None)
                   and record.kind != "assist"
                   and not record.kind.endswith("-trial")
                   and (record.head is not None or record.slots)
                   and not (excluding_scope is not None and
                            (record.op_id == excluding_scope
                             or record.op_id.startswith(excluding_scope + ":")))
                   for record in self.records.values())

    def blocks_submission(self, excluding_scope: Optional[str] = None) -> bool:
        """Whether unresolved operation or printer-motion state makes a new job unsafe."""
        holder = self.reservations.holder("printer:motion")
        return (self.has_workflows(excluding_scope) or bool(self.motion_holds())
                or (holder is not None and holder != excluding_scope))

    def is_held(self, op_id: str) -> bool:
        record = self.records.get(op_id)
        return record is not None and record.state == OP_HELD

    def has_obligations(self, op_id: str) -> bool:
        record = self.records.get(op_id)
        return (record is not None
                and (bool(record.unresolved_units) or record.motion_hold is not None))

    def head_in_flight(self, head: str) -> bool:
        return any(record.kind != "assist" and record.head == head
                   for record in self.records.values())

    def holder(self, key: str) -> Optional[str]:
        return self.reservations.holder(key)

    def reservation_keys(self) -> Tuple[str, ...]:
        return tuple(self.reservations.all())

    def active_statuses(self) -> Tuple[OperationStatus, ...]:
        return tuple(status for status in self.statuses() if status.head is not None)

    def tracked_slots(self) -> Tuple[Tuple[str, int], ...]:
        return tuple(sorted({slot for record in self.records.values() for slot in record.slots}))

    def scope_closed(self, scope: str) -> bool:
        """Track 1, I4: whether the workflow that owns `scope` (an op id or one of its `op:...`
        sub-ids) can no longer issue work: no record of it is live, or a record on its prefix chain
        reached a terminal decision or is held for recovery. An abort that ran inside an event
        callback finishes the operation and clears its own abort flag, so `abort_reason` alone does
        not tell the workflow loop that it has to stop."""
        parts = scope.split(":")
        live = False
        for n in range(1, len(parts) + 1):
            prefix = ":".join(parts[:n])
            if prefix in self._finished:
                return True
            record = self.records.get(prefix)
            if record is None:
                continue
            if (record.terminal_decision is not None
                    or record.state in (OP_HELD, OP_RESOLVED)):
                return True
            live = True
        return not live

    def scope_finished(self, scope: str) -> bool:
        """I4 at the executor: positive evidence only -- an operation on `scope`'s prefix chain reached
        a terminal decision or was resolved. Unlike `scope_closed`, an id with no record at all is not
        finished here: recovery and other un-opened scopes submit through the same executor."""
        parts = scope.split(":")
        for n in range(1, len(parts) + 1):
            prefix = ":".join(parts[:n])
            if prefix in self._finished:
                return True
            record = self.records.get(prefix)
            if record is not None and (record.terminal_decision is not None
                                       or record.state == OP_RESOLVED):
                return True
        return False

    def terminal_decided(self, op_id: str) -> bool:
        record = self.records.get(op_id)
        return record is not None and record.terminal_decision is not None

    def submission_stopped(self, submission_id: str) -> bool:
        _record, submission = self._find_submission(submission_id)
        return submission is not None and submission.stopped

    def submission_owner(self, submission_id: str) -> Optional[str]:
        record, submission = self._find_submission(submission_id)
        return record.op_id if submission is not None else None

    def _find_submission(self, submission_id: str):
        for record in self.records.values():
            submission = record.submissions.get(submission_id)
            if submission is not None:
                return record, submission
        return None, None

    def motion_holds(self, prefix: Optional[str] = None):
        return tuple((record.op_id, record.motion_hold.reason)
                     for record in self.records.values()
                     if record.motion_hold is not None
                     and (prefix is None or record.op_id == prefix
                          or record.op_id.startswith(prefix + ":")))

    def motion_hold_reasons(self):
        """Immutable-by-copy diagnostic view for status and tests."""
        return dict(self.motion_holds())

    def unresolved_status(self):
        return {record.op_id: set(record.unresolved_units) for record in self.records.values()
                if record.unresolved_units}

    def heads_status(self):
        return {record.op_id: record.head for record in self.records.values()
                if record.head is not None}

    def assist_tokens_status(self):
        return {token: record.op_id for record in self.records.values()
                for token in record.assist_tokens}

    def submissions_status(self):
        return {sub.submission_id: (record.op_id, sub.session, sub.index)
                for record in self.records.values() for sub in record.submissions.values()}

    def motion_submission_status(self):
        return {record.op_id: record.motion_hold.submission_id
                for record in self.records.values() if record.motion_hold is not None}

    def stopped_submissions(self):
        return {sub.submission_id for record in self.records.values()
                for sub in record.submissions.values() if sub.stopped}

    def quieted_status(self):
        return {record.op_id: record.quieted_head for record in self.records.values()
                if record.quieted_head is not None}

    def slots(self, op_id: str) -> Tuple[Tuple[str, int], ...]:
        record = self.records.get(op_id)
        return tuple(record.slots) if record is not None else ()

    def head(self, op_id: str) -> Optional[str]:
        record = self.records.get(op_id)
        return record.head if record is not None else None

    def operations_for_slot(self, unit_id: str, slot: int) -> Tuple[str, ...]:
        return tuple(record.op_id for record in self.records.values()
                     if (unit_id, slot) in record.slots and record.kind != "assist")

    def operations_for_unit(self, unit_id: str) -> Tuple[str, ...]:
        return tuple(record.op_id for record in self.records.values()
                    if any(unit == unit_id for unit, _slot in record.slots))

    def survives_unit_loss(self, operation_id: str, unit_id: str) -> bool:
        """A wait owned by `operation_id` survives `unit_id` dropping its link only if some operation
        owns it and nothing on its operation chain (a trial and its stages, an operation and its
        sub-steps) has moved a slot on the unit or reserved it."""
        def uses(record):
            return (any(unit == unit_id for unit, _slot in record.slots)
                    or any(key == "unit:%s" % unit_id or key.startswith("unit:%s:" % unit_id)
                           for key in record.reservation_keys))
        chain = [record for op, record in self.records.items()
                 if operation_id == op or operation_id.startswith(op + ":")]
        return bool(chain) and not any(uses(record) for record in chain)

    def operations_pending_unit(self, unit_id: str) -> Tuple[str, ...]:
        return tuple(record.op_id for record in self.records.values()
                     if unit_id in record.unresolved_units)

    def pending_unit_versions(self, unit_id: str):
        """Snapshot the exact unit-obligation generations a recovery pass is proving."""
        return {record.op_id: record.unresolved_versions.get(unit_id, 0)
                for record in self.records.values() if unit_id in record.unresolved_units}

    def pending_units(self) -> Set[str]:
        return {unit for record in self.records.values() for unit in record.unresolved_units}

    def unit_pending(self, unit_id: str, excluding_scope: Optional[str] = None) -> bool:
        return any(unit_id in record.unresolved_units
                   and not (excluding_scope is not None and
                            (record.op_id == excluding_scope
                             or record.op_id.startswith(excluding_scope + ":")))
                   for record in self.records.values())

    def owner_for_scope(self, scope: str) -> Optional[str]:
        owners = [record.op_id for record in self.records.values()
                  if scope == record.op_id or scope.startswith(record.op_id + ":")]
        return max(owners, key=len) if owners else None

    def clear_unit(self, unit_id: str) -> None:
        for record in self.records.values():
            record.unresolved_units.discard(unit_id)
            record.unresolved_versions.pop(unit_id, None)

    def clear_unit_evidence(self, unit_id: str, versions) -> Tuple[str, ...]:
        """Clear only obligations whose generation is unchanged since confirmation began."""
        cleared = []
        for op_id, version in versions.items():
            record = self.records.get(op_id)
            if record is None or unit_id not in record.unresolved_units:
                continue
            if record.unresolved_versions.get(unit_id, 0) != version:
                continue
            record.unresolved_units.discard(unit_id)
            record.unresolved_versions.pop(unit_id, None)
            cleared.append(op_id)
        return tuple(cleared)

    def set_assist_token(self, unit_id: str, slot: int, op_id: str) -> None:
        self.records.ensure(op_id).assist_tokens.add((unit_id, slot))

    def pop_assist_token(self, unit_id: str, slot: int) -> Optional[str]:
        key = (unit_id, slot)
        for record in self.records.values():
            if key in record.assist_tokens:
                record.assist_tokens.remove(key)
                return record.op_id
        return None

    def assist_token_owner(self, unit_id: str, slot: int) -> Optional[str]:
        key = (unit_id, slot)
        for record in self.records.values():
            if key in record.assist_tokens:
                return record.op_id
        return None

    def clear_assist_tokens(self, op_id: str) -> None:
        record = self.records.get(op_id)
        if record is not None:
            record.assist_tokens.clear()

    def set_assist_failure(self, op_id: str, reason: str) -> None:
        self.records.ensure(op_id).assist_failure = reason

    def assist_failure(self, op_id: str) -> Optional[str]:
        record = self.records.get(op_id)
        return record.assist_failure if record is not None else None

    def recovery_obligations(self) -> Tuple[RecoveryObligation, ...]:
        return tuple(RecoveryObligation(
            record.op_id, record.head, tuple(record.slots),
            tuple(sorted(record.unresolved_units)),
            record.motion_hold.reason if record.motion_hold is not None else "",
            record.state == OP_HELD)
            for record in self.records.values()
            if record.unresolved_units or record.motion_hold is not None or record.state == OP_HELD)

    def ready_to_resolve(self, op_id: str) -> bool:
        record = self.records.get(op_id)
        return (record is not None and record.state == OP_HELD
                and not record.unresolved_units and record.motion_hold is None)

    def ensure_lease(self, op_id: str, keys: Iterable[str]) -> bool:
        """Ensure an existing operation owns ``keys`` without exposing Reservations."""
        record = self.records.ensure(op_id)
        owner = record.lease_owner_id or op_id
        record.lease_owner_id = owner
        return self.reservations.acquire(tuple(keys), owner)

    def note_printer_event(self, ev, done_kind: str, failed_kind: str) -> Optional[str]:
        record, submission = self._find_submission(ev.op_id)
        if submission is None or ev.source != "printer" or ev.kind not in (done_kind, failed_kind):
            return None
        if ev.session != submission.session:
            return None
        data = ev.data or {}
        motion = data.get("motion", "stopped" if ev.kind == done_kind else None)
        if motion is None or ev.seq <= submission.highest_seq:
            return None
        submission.highest_seq = ev.seq
        if submission.index < record.latest_motion_index:
            return None
        record.latest_motion_index = submission.index
        if motion == "unknown":
            self.hold_motion(record.op_id, ev.op_id,
                             data.get("reason", "the motion barrier did not complete"))
            return "held"
        if submission.stopped:
            return None
        submission.stopped = True
        if record.motion_hold is not None and record.motion_hold.submission_id == ev.op_id:
            record.motion_hold = None
            return "cleared"
        return None

    def guard_reason(self, op_id: str) -> str:
        record = self.records.get(op_id)
        if record is None or record.guard is None:
            return ""
        reason = record.guard() or ""
        record.guard_reason = reason
        return reason

    def request_abort(self, reason: str, scopes: Iterable[str]) -> bool:
        scopes = set(scopes)
        if not scopes:
            self._abort_reason = ""
            self._abort_scopes.clear()
            return False
        self._abort_reason = reason or "abort requested"
        self._abort_scopes = scopes
        for op_id in scopes:
            record = self.records.get(op_id)
            if record is not None and record.state != OP_HELD:
                record.state = OP_ABORTING
        return True

    def abort_reason(self, op_id: Optional[str] = None) -> str:
        if not self._abort_reason:
            return ""
        if op_id is None:
            return self._abort_reason
        return self._abort_reason if any(op_id == scope or op_id.startswith(scope + ":")
                                         for scope in self._abort_scopes) else ""

    def aborting_operations(self) -> Tuple[str, ...]:
        return tuple(self._abort_scopes)

    def finish_abort(self, op_id: str) -> None:
        self._abort_scopes.discard(op_id)
        if not self._abort_scopes:
            self._abort_reason = ""

    def quiet_sensor(self, op_id: str, head: str) -> str:
        record = self.records.ensure(op_id)
        record.quieted_head = head
        quiet = getattr(self.printer, "quiet_sensor", None)
        if quiet is None:
            return ""
        ok, reason = quiet(head)
        return "" if ok else "could not quiet the runout sensor of head %s: %s" % (head, reason)

    def restore_quieted(self, op_id: str) -> str:
        record = self.records.get(op_id)
        if record is None or record.quieted_head is None:
            return ""
        head, record.quieted_head = record.quieted_head, None
        restore = getattr(self.printer, "restore_sensor", None)
        if restore is None:
            return ""
        try:
            ok, reason = restore(head)
        except Exception as exc:
            ok, reason = False, "%s: %s" % (type(exc).__name__, exc)
        return "" if ok else "runout sensor of head %s was not restored: %s" % (head, reason)

    def mark_aborting(self, op_id: str, head: Optional[str] = None) -> AbortPlan:
        record = self.records.get(op_id)
        if record is None:
            return AbortPlan(op_id, head, (), "")
        if record.terminal_decision is None and record.state != OP_HELD:
            record.state = OP_ABORTING
        return AbortPlan(op_id, record.head, tuple(record.slots), "")

    def hold(self, op_id: str, unresolved=(), motion: Optional[MotionHold] = None) -> None:
        record = self.records.ensure(op_id)
        for unit_id in unresolved:
            if unit_id not in record.unresolved_units:
                self.add_unresolved(op_id, unit_id)
        if motion is not None:
            record.motion_hold = motion
        record.state = OP_HELD

    def hold_failed_cleanup(self, op_id: str, reason: str) -> None:
        """Retain existing evidence and leases when exception cleanup itself fails.

        Never recreate a completed operation. Commit the hold before any printer callback so a
        second cleanup exception cannot leave the operation active or release uncertain resources.
        """
        record = self.records.get(op_id)
        if record is None:
            return
        for unit_id, _slot in record.slots:
            if unit_id not in record.unresolved_units:
                self.add_unresolved(op_id, unit_id)
        if record.motion_hold is None:
            record.motion_hold = MotionHold("", reason)
        record.state = OP_HELD
        record.terminal_decision = "HoldForOperator"
        self._finished.add(op_id)
        self.end_printer(op_id)

    def cleanup_exception(self, op_id: str, original: Exception,
                          abort: Callable[[], object], workflow: str,
                          completed_cleanup: Optional[Callable[[], object]] = None) -> Optional[Exception]:
        """Clean up one existing workflow without masking a native safety error.

        The workflow supplies its physical abort; this service owns the fallback
        hold and error precedence. None lets the caller use a bare raise, retaining
        the original traceback. A newer native error wins over an ordinary original.
        A completed operation cannot acquire a new hold or abort a successor.
        Its optional cleanup may stop only its still-unhanded independent owners.
        """
        if self.records.get(op_id) is None:
            if completed_cleanup is None:
                return None
            abort = completed_cleanup
        try:
            abort()
        except Exception as cleanup:
            logging.exception("openace: %s abort failed; preserving original exception", workflow)
            secondary = [cleanup]
            try:
                self.hold_failed_cleanup(op_id, "%s cleanup failed: %s" % (workflow, cleanup))
            except Exception as hold_error:
                secondary.append(hold_error)
                logging.exception("openace: %s cleanup hold callback failed", workflow)
            is_safety = getattr(self.printer, "is_safety_exception", lambda exc: False)
            if not is_safety(original):
                return next((exc for exc in secondary if is_safety(exc)), None)
        return None

    def finish(self, op_id: str, decision, after_release=None) -> str:
        record = self.records.get(op_id)
        if record is None:
            return ""
        if record.terminal_decision is not None:
            # Unit callbacks can repeat terminal evidence (for example SLOT_REMOVED while the
            # operator is clearing a held jam). Finishing is idempotent; it must not raise through a
            # driver callback or mask an exception from the first terminal path.
            return ""
        if isinstance(decision, (Abort, HoldForOperator)):
            for unit_id in decision.unresolved_units:
                if unit_id not in record.unresolved_units:
                    self.add_unresolved(op_id, unit_id)
            if decision.motion_reason and record.motion_hold is None:
                record.motion_hold = MotionHold("", decision.motion_reason)
        if not isinstance(decision, HoldForOperator) \
                and (record.unresolved_units or record.motion_hold is not None):
            reason = getattr(decision, "reason", "") or getattr(decision, "note", "")
            motion = record.motion_hold.reason if record.motion_hold is not None else ""
            decision = HoldForOperator(reason, tuple(sorted(record.unresolved_units)), motion)
        record.terminal_decision = type(decision).__name__
        self._finished.add(op_id)
        restore_note = self.restore_quieted(op_id)
        if isinstance(decision, HoldForOperator):
            record.state = OP_HELD
            self.end_printer(op_id)
            return decision.reason + (("; " + restore_note) if restore_note else "")
        owner = record.lease_owner_id or op_id
        if owner == op_id:
            self.reservations.release(owner)
        try:
            if after_release is not None:
                after_release()
        finally:
            # The operation has already released its lease. Keep cleanup balanced even when the
            # post-release handoff raises, and let that original exception propagate unchanged.
            self.end_printer(op_id)
            record.state = OP_RESOLVED
            self.records.remove(op_id)
        reason = getattr(decision, "reason", "") or getattr(decision, "note", "")
        return reason + (("; " + restore_note) if restore_note else "")

    def finish_supervised(self, op_id: str, reason: str = "") -> str:
        """End one supervised stage while retaining its trial's lease.

        Evidence obligations keep the stage for recovery.  A clean stage is removed; neither path
        releases the parent trial lease.
        """
        record = self.records.get(op_id)
        if record is None:
            return reason
        if record.unresolved_units or record.motion_hold is not None:
            motion = record.motion_hold.reason if record.motion_hold is not None else ""
            return self.finish(op_id, HoldForOperator(reason, tuple(record.unresolved_units), motion))
        owner = record.lease_owner_id
        if owner is not None and owner != op_id:
            parent = self.records.get(owner)
            if parent is not None:
                # Correlated completion evidence outlives the active stage. Recovery and late printer
                # events still need it while the supervised trial keeps its lease.
                archived_latest = -1
                for submission in sorted(record.submissions.values(), key=lambda item: item.index):
                    submission.index = parent.next_submission_index
                    parent.next_submission_index += 1
                    parent.submissions[submission.submission_id] = submission
                    archived_latest = submission.index
                parent.latest_motion_index = max(parent.latest_motion_index, archived_latest)
        return self.finish(op_id, Commit(reason))

    def resolve(self, op_id: str, note: str = "", after_release=None) -> str:
        """Resolve either a live operation or a previously held operation.

        A held record already has a terminal HoldForOperator decision, so recovery and persistent
        assist shutdown cannot call :meth:`finish` a second time.  Resolution is still centralized:
        release its lease, balance the printer scope and remove the record exactly once.
        """
        record = self.records.get(op_id)
        if record is None:
            return note
        owner = record.lease_owner_id or op_id
        if owner == op_id:
            self.reservations.release(owner)
        self._finished.add(op_id)
        if after_release is not None:
            after_release()
        self.end_printer(op_id)
        record.state = OP_RESOLVED
        self.records.remove(op_id)
        return note

    def resolve_unit_stop(self, op_id: str, unit_id: str) -> bool:
        record = self.records.get(op_id)
        if record is None:
            return False
        record.unresolved_units.discard(unit_id)
        record.unresolved_versions.pop(unit_id, None)
        return not record.unresolved_units and record.motion_hold is None

    def resolve_motion_hold(self, op_id: str, submission_id: Optional[str] = None) -> bool:
        record = self.records.get(op_id)
        if record is None or record.motion_hold is None:
            return False
        if submission_id is not None and record.motion_hold.submission_id != submission_id:
            return False
        record.motion_hold = None
        return not record.unresolved_units

    def adopt_hold(self, op_id: str, head: Optional[str], slots=(), unresolved=(), reason="") -> Operation:
        record = self.records.ensure(op_id, head, "unexpected")
        for unit_id, slot in slots:
            self.track_slot(op_id, unit_id, slot)
        for unit_id in unresolved:
            self.add_unresolved(op_id, unit_id)
        record.state = OP_HELD
        if reason:
            record.motion_hold = MotionHold("", reason)
        return Operation(self, op_id)

    def borrow_lease(self, owner_id: str) -> None:
        """Yield-free half of an assist lease transfer into a workflow."""
        self.reservations.release(owner_id)

    def restore_lease(self, owner_id: str, keys: Iterable[str]) -> None:
        """Yield-free half of an assist lease transfer back to its persistent owner."""
        if not self.reservations.acquire(keys, owner_id):
            raise AssertionError("assist lease transfer must be atomic")

    def begin_printer(self, op_id: str, seconds: float) -> None:
        record = self.records.ensure(op_id)
        if record.printer_operation_active:
            return
        begin = getattr(self.printer, "begin_operation", None)
        if begin is not None:
            begin(seconds)
        record.printer_operation_active = True

    def end_printer(self, op_id: str) -> None:
        record = self.records.get(op_id)
        if record is None or not record.printer_operation_active:
            return
        end = getattr(self.printer, "end_operation", None)
        if end is not None:
            end()
        record.printer_operation_active = False

    def statuses(self):
        return tuple(OperationStatus(r.op_id, r.head, r.kind, r.state, tuple(r.slots),
                                     tuple(sorted(r.unresolved_units)),
                                     tuple(sorted(self.reservations.held_by(r.lease_owner_id or r.op_id))))
                     for r in self.records.values())
