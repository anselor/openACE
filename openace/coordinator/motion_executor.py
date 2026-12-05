"""Typed execution results and the shared correlation/waiting service.

The coordinator wrappers remain temporarily while workflows migrate, but submission, correlation,
abort/guard settling and heater waits already have one implementation here.  Stop confirmation is
deliberately excluded until the step-3 hardware gate approves moving that path intact.
"""
import logging
import os
import sys
from dataclasses import dataclass
from types import MappingProxyType
from typing import Callable, Mapping, Optional, Tuple

from ..interfaces.types import (Event, EventKind, Observation, STOP_CONFIRMED,
                                STOP_CONFIRMATION_UNKNOWN, STOP_CONFIRMING)
from .scheduler import Scheduler, WaitPurpose, Waiter


def _frozen(values=None):
    return MappingProxyType(dict(values or {}))


# Frames that only forward a stop: the caller named in the log is the first frame outside these.
_FORWARDERS = {"motion_executor.py"}
_FORWARDING_FUNCTIONS = {"_confirmed_stop"}


def stop_caller(depth: int = 3) -> str:
    """Who asked for this stop (TIP-02 §6 step 1): the first `depth` calling functions outside the
    executor, innermost first, for a hardware trace. Logging only."""
    names = []
    frame = sys._getframe(1)
    while frame is not None and len(names) < depth:
        code = frame.f_code
        if (os.path.basename(code.co_filename) not in _FORWARDERS
                and code.co_name not in _FORWARDING_FUNCTIONS):
            names.append("%s:%d" % (code.co_name, frame.f_lineno))
        frame = frame.f_back
    return " <- ".join(names) or "unknown"


def default_slot_text(unit_id: str, slot: int) -> str:
    """A slot as a log line names it when no label provider is configured: 1-based."""
    return "%s slot %d" % (unit_id, int(slot) + 1)


@dataclass(frozen=True)
class ExecutionEvidence:
    kind: str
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


@dataclass(frozen=True)
class StopTicket:
    """Opaque split-phase stop: armed before submission, settled later outside callbacks."""
    unit: object
    slot: int
    token: str
    session: int
    waiter: Waiter
    accepted: bool
    reason: str
    assist: bool
    failure_kind: str = ""

    def cancel(self) -> None:
        self.waiter.cancel()


@dataclass(frozen=True)
class EventMatch:
    source: str
    session: int
    after_sequence: int
    kinds: Tuple[str, ...]
    operation_id: Optional[str] = None

    def accepts(self, event: Event) -> bool:
        return (event.source == self.source and event.session == self.session
                and event.seq > self.after_sequence and event.kind in self.kinds
                and (self.operation_id is None or event.op_id == self.operation_id))


@dataclass(frozen=True)
class MotionTimeouts:
    action_s: float
    heat_s: float
    stop_s: float
    ready_band_c: float


class MotionExecutor:
    """Submit hardware work and turn its correlated evidence into immutable results."""
    def __init__(self, scheduler: Scheduler, pump: Callable[[], None], printer,
                 operations, timeouts: MotionTimeouts,
                 observation_reader: Callable[[str, int, str], Optional[Observation]],
                 mark_stop_pending: Optional[Callable[[str, str, int], None]] = None,
                 stop_arm: Optional[Callable[..., Waiter]] = None,
                 slot_text: Optional[Callable[[str, int], str]] = None) -> None:
        self.scheduler = scheduler
        self.pump = pump
        self.printer = printer
        self.operations = operations
        self.timeouts = timeouts
        self.observation_reader = observation_reader
        self.mark_stop_pending = mark_stop_pending
        self.stop_arm = stop_arm
        # (unit id, 0-based slot) -> what a person calls it ("ACE A slot 2"), for the stop log lines.
        self.slot_text = slot_text or default_slot_text
        # Accepted stop tickets not yet finished or cancelled: token -> (unit_id, slot, session).
        # Only what `owned_stop_slots` needs to tell an operation's own in-flight stop from any
        # other driver obligation (R2). Plain values; never published.
        self._open_stops = {}

    def arm(self, predicate, timeout_s: float, correlation_id: str,
            operation_id: Optional[str] = None,
            purpose: str = WaitPurpose.NORMAL) -> Waiter:
        owner = operation_id or self.operations.owner_for_scope(correlation_id) or correlation_id
        return self.scheduler.wait_for(predicate, timeout_s, correlation_id, owner, purpose)

    def settle(self, waiter: Waiter) -> Waiter:
        while waiter.result is None:
            if waiter.purpose == WaitPurpose.NORMAL:
                if self.operations.abort_reason(waiter.operation_id):
                    waiter.cancel()
                    break
                if self.operations.guard_reason(waiter.operation_id):
                    waiter.cancel()
                    break
            self.pump()
        return waiter

    def _refusal(self, scope: str) -> str:
        """Why nothing may be submitted for `scope`: its abort is pending, or (I4) its operation
        already finished. A callback abort finishes the operation and clears its own flag, so the abort
        reason alone does not show that the workflow is over."""
        return self.operations.abort_reason(scope) or (
            "aborted" if self.operations.scope_finished(scope) else "")

    @staticmethod
    def _evidence(kind: str, submission_id: str, event=None, detail=None, session=None):
        return ExecutionEvidence(
            kind, event.session if event is not None else session,
            event.seq if event is not None else None, submission_id, _frozen(detail))

    def motion(self, unit, slot: int, submission_id: str, issue, timeout_s: float,
               purpose: str = WaitPurpose.NORMAL) -> MotionResult:
        if self._refusal(submission_id):
            return MotionResult(False, "aborted", None,
                                self._evidence("abort", submission_id), None, False)
        session = unit.snapshot().session
        match = EventMatch(unit.unit_id, session, -1,
                           (EventKind.MOTION_DONE, EventKind.MOTION_FAULT), submission_id)
        waiter = self.arm(match.accepts, timeout_s, submission_id, purpose=purpose)
        reply = issue(submission_id)
        if not getattr(reply, "ok", False):
            waiter.cancel()
            reason = getattr(reply, "reason", "") or "rejected"
            return MotionResult(False, reason, None,
                                self._evidence("refusal", submission_id, detail={"reason": reason},
                                               session=session), None, False)
        self.settle(waiter)
        event = waiter.event if waiter.result == "event" else None
        observation = self.observation_reader(unit.unit_id, session, submission_id)
        ok = event is not None and event.kind == EventKind.MOTION_DONE
        reason = "" if ok else (str(event.data.get("reason", event.kind)) if event is not None
                                 else str(waiter.result or "timeout"))
        if event is not None:
            kind = "event"
        elif self.operations.abort_reason(waiter.operation_id):
            kind = "abort"
        else:
            live = unit.snapshot()
            kind = ("disconnect" if not live.connected else
                    "session_changed" if live.session != session else
                    str(waiter.result or "timeout"))
        return MotionResult(ok, reason, event, self._evidence(kind, submission_id, event,
                            event.data if event is not None else None, session), observation, True)

    def action(self, name: str, head: str, operation_id: str, issue,
               submission_id: Optional[str] = None, timeout_s: Optional[float] = None) -> ActionResult:
        submission_id = submission_id or operation_id + ":" + name
        if self._refusal(operation_id) or self._refusal(submission_id):
            return ActionResult(False, "aborted", None,
                                self._evidence("abort", submission_id), _frozen(), False)
        snap = self.printer.snapshot()
        match = EventMatch("printer", snap.session, snap.seq,
                           (EventKind.ACTION_DONE, EventKind.ACTION_FAILED), submission_id)
        waiter = self.arm(
            lambda event: match.accepts(event) and event.data.get("op") == name,
            self.timeouts.action_s if timeout_s is None else timeout_s,
            submission_id, operation_id)
        self.operations.register_submission(operation_id, submission_id, snap.session)
        reply = issue(submission_id)
        if not getattr(reply, "ok", False):
            waiter.cancel()
            reason = getattr(reply, "reason", "") or "rejected"
            return ActionResult(False, reason, None,
                                self._evidence("refusal", submission_id, detail={"reason": reason},
                                               session=snap.session), _frozen(), False)
        self.settle(waiter)
        event = waiter.event if waiter.result == "event" else None
        data = _frozen(event.data if event is not None else None)
        # I4: an abort that ran inside this action's own completion callback finished the operation
        # and cleared its flag; the action still counts as aborted, so its caller issues nothing more.
        aborted = bool(self._refusal(operation_id))
        ok = event is not None and event.kind == EventKind.ACTION_DONE and not aborted
        reason = (str(event.data.get("reason", "") or "") if event is not None
                  else str(waiter.result or "timeout"))
        if aborted and not reason:
            reason = "aborted"
        kind = "event" if event is not None else ("abort" if aborted else str(waiter.result or "timeout"))
        return ActionResult(ok, reason, event,
                            self._evidence(kind, submission_id, event, data, snap.session),
                            data, True)

    def printer_event(self, kind: str, submission_id: str, timeout_s: float, issue,
                      verify: Callable[[], bool], operation_id: Optional[str] = None) -> ActionResult:
        operation_id = operation_id or submission_id
        if self._refusal(submission_id):
            return ActionResult(False, "aborted", None,
                                self._evidence("abort", submission_id), _frozen(), False)
        snap = self.printer.snapshot()
        match = EventMatch("printer", snap.session, snap.seq,
                           (kind, EventKind.ACTION_FAILED), submission_id)
        waiter = self.arm(match.accepts, timeout_s, submission_id)
        self.operations.register_submission(operation_id, submission_id, snap.session)
        reply = issue(submission_id)
        if not getattr(reply, "ok", False):
            waiter.cancel()
            reason = getattr(reply, "reason", "") or "rejected"
            return ActionResult(False, reason, None,
                                self._evidence("refusal", submission_id, detail={"reason": reason},
                                               session=snap.session), _frozen(), False)
        self.settle(waiter)
        event = waiter.event if waiter.result == "event" else None
        verified = event is not None and event.kind == kind and verify()
        reason = "" if verified else (str(event.data.get("reason", event.kind)) if event is not None
                                       else str(waiter.result or "timeout"))
        data = _frozen(event.data if event is not None else None)
        return ActionResult(verified, reason, event,
                            self._evidence("event" if event is not None else str(waiter.result or "timeout"),
                                           submission_id, event, data, snap.session), data, True)

    OVERSHOOT_READY_C = 6.0

    def heater_ready(self, head: str, target: float, submission_id: str,
                     timeout_s: Optional[float] = None,
                     ready_band_c: Optional[float] = None) -> ActionResult:
        """Wait for observed readiness while honoring aborts (R45).

        The heater remains at its requested target after an abort; temperature policy belongs to the
        printer lifecycle.  The caller receives a failed result and ends its workflow at stage
        ``heat`` rather than waiting out the full heater timeout.
        """
        if self._refusal(submission_id):
            return ActionResult(False, "aborted", None,
                                self._evidence("abort", submission_id), _frozen(), False)
        band = self.timeouts.ready_band_c if ready_band_c is None else ready_band_c
        snap = self.printer.snapshot()
        current, commanded = snap.temps[head]
        if abs(current - target) < band and abs(commanded - target) < band:
            return ActionResult(True, "", None,
                                self._evidence("verified_snapshot", submission_id, session=snap.session),
                                _frozen(), False)
        match = EventMatch("printer", snap.session, snap.seq, (EventKind.HEATER_READY,))
        waiter = self.arm(
            lambda event: match.accepts(event) and event.data.get("head") == head
            and abs(event.data.get("target", -1) - target) < 1.0,
            self.timeouts.heat_s if timeout_s is None else timeout_s, submission_id)
        issued = False
        if abs(current - target) >= band or abs(commanded - target) >= 1.0:
            reply = self.printer.set_temp(head, target, submission_id)
            issued = True
            if not reply.ok:
                waiter.cancel()
                reason = getattr(reply, "reason", "") or "rejected"
                return ActionResult(False, reason, None,
                                    self._evidence("refusal", submission_id, detail={"reason": reason},
                                                   session=snap.session), _frozen(), False)
        while waiter.result is None:
            if self.operations.abort_reason(submission_id):
                waiter.cancel()
                return ActionResult(False, "aborted", None,
                                    self._evidence("abort", submission_id, session=snap.session),
                                    _frozen(), issued)
            self.pump()
            if waiter.result == "cancelled":
                return ActionResult(False, "cancelled", None,
                                    self._evidence("abort", submission_id, session=snap.session),
                                    _frozen(), issued)
            current, commanded = self.printer.snapshot().temps[head]
            if abs(current - target) < band and abs(commanded - target) < band:
                waiter.cancel()
                ok = not self.operations.abort_reason(submission_id)
                return ActionResult(ok, "" if ok else "aborted", None,
                                    self._evidence("verified_snapshot" if ok else "abort", submission_id,
                                                   session=snap.session), _frozen(), issued)
        event = waiter.event if waiter.result == "event" else None
        current, commanded = self.printer.snapshot().temps[head]
        if (event is not None and abs(commanded - target) < band and abs(current - target) >= band
                and not self.operations.abort_reason(submission_id)):
            # The target said "ready" while this reading is outside the band. A reheat overshoots by
            # a few degrees and failing on that stopped loads that could have run (operator,
            # 2026-10-29; live again 2026-11-27): a head just above the target is ready, and anything
            # else is read again until it is inside the band or the heat deadline passes.
            if target <= current < target + self.OVERSHOOT_READY_C:
                return ActionResult(True, "", event,
                                    self._evidence("event", submission_id, event, None, snap.session),
                                    _frozen(event.data), issued)
            deadline = self.arm(lambda e: False, self.timeouts.heat_s if timeout_s is None else timeout_s,
                                submission_id + ":settle")
            while deadline.result is None and not self.operations.abort_reason(submission_id):
                self.pump()
                current, commanded = self.printer.snapshot().temps[head]
                if abs(commanded - target) >= band or target - band < current < target + self.OVERSHOOT_READY_C:
                    break
            deadline.cancel()
            current, commanded = self.printer.snapshot().temps[head]
            if (abs(commanded - target) < band and target - band < current < target + self.OVERSHOOT_READY_C
                    and not self.operations.abort_reason(submission_id)):
                return ActionResult(True, "", event,
                                    self._evidence("event", submission_id, event, None, snap.session),
                                    _frozen(event.data), issued)
        if (event is None and waiter.result != "cancelled" and current >= target - band
                and abs(commanded - target) < band and not self.operations.abort_reason(submission_id)):
            # Still cooling toward a LOWERED target when the wait ran out (operator, 2026-11-26: a
            # PETG-to-PLA change goes 280 -> 220): hotter than asked is no reason to fail a change.
            return ActionResult(True, "", None,
                                self._evidence("above_target_at_deadline", submission_id, session=snap.session),
                                _frozen(), issued)
        ok = (event is not None and not self.operations.abort_reason(submission_id)
              and abs(current - target) < band and abs(commanded - target) < band)
        reason = "" if ok else (str(waiter.result or "timeout") if event is None else "heater not ready")
        data = _frozen(event.data if event is not None else None)
        return ActionResult(ok, reason, event,
                            self._evidence("event" if event is not None else str(waiter.result or "timeout"),
                                           submission_id, event, data, snap.session), data, issued)

    def begin_stop(self, unit, slot: int, token: str, assist: bool = False,
                   timeout_s: Optional[float] = None) -> StopTicket:
        """Arm before issuing a stop; safe for callbacks because it never waits."""
        self._log_stop(unit, slot, token, assist)
        snap = unit.snapshot()
        timeout = self.timeouts.stop_s if timeout_s is None else timeout_s
        waiter = self.arm_stop(unit, token, snap, timeout)
        try:
            reply = unit.assist(slot, False, token) if assist else unit.stop(slot, token)
            accepted = bool(getattr(reply, "ok", False))
            reason = "" if accepted else (getattr(reply, "reason", "") or "rejected")
        except Exception as exc:
            accepted, reason = False, "%s: %s" % (type(exc).__name__, exc)
            failure_kind = "raised"
        else:
            failure_kind = "" if accepted else "rejected"
        if not accepted:
            waiter.cancel()
        else:
            self._open_stops[token] = (unit.unit_id, slot, snap.session)
        return StopTicket(unit, slot, token, snap.session, waiter, accepted, reason, assist,
                          failure_kind)

    def _log_stop(self, unit, slot: int, token: str, assist: bool) -> None:
        """TIP-02 §6 step 1: one INFO line per host stop, naming who asked for it. Never raises."""
        try:
            try:
                label = self.slot_text(unit.unit_id, slot)
            except Exception:
                label = default_slot_text(unit.unit_id, slot)
            logging.info("openace: host %s %s on %s (%s:%d), from %s",
                         "assist-off" if assist else "stop", token, label, unit.unit_id, slot,
                         stop_caller())
        except Exception:
            logging.exception("openace: logging a stop failed")

    def owned_stop_slots(self, unit, operation_id: str) -> frozenset:
        """Slots of `unit` whose driver obligation is explained by a stop `operation_id` itself has in
        flight: a ticket this executor issued under that operation's scope, not yet finished, which the
        driver still reports as that exact stop being confirmed in the same session. Anything else the
        driver lists -- a timed-out or faulted stop, possibly-executed motion, another operation's
        stop -- is not explained by this, and stays an obligation for the caller to refuse on."""
        try:
            live = unit.snapshot()
        except Exception:
            return frozenset()
        owned = set()
        for token, (unit_id, slot, session) in list(self._open_stops.items()):
            if unit_id != unit.unit_id:
                continue
            if not live.connected or live.session != session:
                self._open_stops.pop(token, None)       # this session's stops only
                continue
            if token != operation_id and not token.startswith(operation_id + ":"):
                continue
            try:
                status = unit.stop_status(slot, token)
            except Exception:
                continue
            if ((status.session, status.slot, status.op_id) == (session, slot, token)
                    and status.confirmation == STOP_CONFIRMING):
                owned.add(slot)
        return frozenset(owned)

    def arm_stop(self, unit, token: str, snap, timeout_s: float) -> Waiter:
        match = EventMatch(unit.unit_id, snap.session, snap.seq,
                           (EventKind.MOTION_STOPPED, EventKind.MOTION_FAULT), token)
        if self.stop_arm is not None:
            return self.stop_arm(match.accepts, timeout_s, token, WaitPurpose.STOP)
        return self.arm(match.accepts, timeout_s, token, purpose=WaitPurpose.STOP)

    def finish_stop(self, ticket: StopTicket, attempts: int = 1,
                    timeout_s: Optional[float] = None,
                    allow_retry: bool = True) -> StopResult:
        """Finish ``ticket``; one fresh stop follows only a terminal unconfirmed result."""
        try:
            return self._finish_stop(ticket, attempts, timeout_s, allow_retry)
        finally:
            self._open_stops.pop(ticket.token, None)

    def _finish_stop(self, ticket: StopTicket, attempts: int,
                     timeout_s: Optional[float], allow_retry: bool) -> StopResult:
        if not ticket.accepted:
            return StopResult(False, ticket.reason, None,
                              self._evidence("refusal", ticket.token,
                                             detail={"reason": ticket.reason}, session=ticket.session),
                              ticket.token, ticket.session, attempts)
        self.settle(ticket.waiter)
        event = ticket.waiter.event if ticket.waiter.result == "event" else None
        if event is not None:
            confirmed = event.kind == EventKind.MOTION_STOPPED
            if confirmed:
                self._note_stop_confirmed(ticket.unit, ticket.token)
            result = StopResult(
                confirmed, "" if confirmed else str(event.data.get("reason", event.kind)), event,
                self._evidence("event", ticket.token, event, event.data, ticket.session),
                ticket.token, ticket.session, attempts)
            return self._retry_stop(ticket, result, attempts, timeout_s, allow_retry)
        verdict = self._stop_verdict(ticket)
        if verdict == STOP_CONFIRMING:
            snap = ticket.unit.snapshot()
            timeout = (self.timeouts.stop_s if timeout_s is None else timeout_s) + 4.0
            again = self.arm_stop(ticket.unit, ticket.token, snap, timeout)
            if self._stop_verdict(ticket) == STOP_CONFIRMED:
                again.cancel()
                self._note_stop_confirmed(ticket.unit, ticket.token)
                return StopResult(True, "", None,
                                  self._evidence("driver_verdict", ticket.token,
                                                 session=ticket.session),
                                  ticket.token, ticket.session, attempts)
            self.settle(again)
            event = again.event if again.result == "event" else None
            if event is not None:
                confirmed = event.kind == EventKind.MOTION_STOPPED
                if confirmed:
                    self._note_stop_confirmed(ticket.unit, ticket.token)
                result = StopResult(
                    confirmed, "" if confirmed else str(event.data.get("reason", event.kind)), event,
                    self._evidence("event", ticket.token, event, event.data, ticket.session),
                    ticket.token, ticket.session, attempts)
                return self._retry_stop(ticket, result, attempts, timeout_s, allow_retry)
            confirmed = self._stop_verdict(ticket) == STOP_CONFIRMED
            if confirmed:
                self._note_stop_confirmed(ticket.unit, ticket.token)
            result = StopResult(
                confirmed, "" if confirmed else str(again.result or "stop unconfirmed"), None,
                self._evidence("driver_verdict" if confirmed else "confirming_timeout", ticket.token,
                               session=ticket.session),
                ticket.token, ticket.session, attempts)
            return self._retry_stop(ticket, result, attempts, timeout_s, allow_retry)
        confirmed = verdict == STOP_CONFIRMED
        if confirmed:
            self._note_stop_confirmed(ticket.unit, ticket.token)
        reason = "" if confirmed else str(ticket.waiter.result or "stop unconfirmed")
        result = StopResult(
            confirmed, reason, None,
            self._evidence("driver_verdict" if confirmed else "timeout", ticket.token,
                           session=ticket.session),
            ticket.token, ticket.session, attempts)
        return self._retry_stop(ticket, result, attempts, timeout_s, allow_retry)

    def _retry_stop(self, ticket: StopTicket, result: StopResult, attempts: int,
                    timeout_s: Optional[float], allow_retry: bool) -> StopResult:
        if result.confirmed or not allow_retry or not ticket.accepted:
            return result
        live = ticket.unit.snapshot()
        if not live.connected or live.session != ticket.session:
            return result
        retry = self.begin_stop(ticket.unit, ticket.slot, ticket.token + ":retry",
                                ticket.assist, timeout_s)
        return self.finish_stop(retry, attempts + 1, timeout_s, allow_retry=False)

    def stop(self, unit, slot: int, token: str, assist: bool = False,
             timeout_s: Optional[float] = None) -> StopResult:
        """The one blocking stop path, preserving the characterized one-retry policy."""
        session = unit.snapshot().session
        snap = unit.snapshot()
        if not snap.connected:
            result = None
        else:
            ticket = self.begin_stop(unit, slot, token, assist, timeout_s)
            result = self.finish_stop(ticket, 1, timeout_s)
        if result is not None and result.confirmed:
            return result
        pending_token = result.token if result is not None else token
        if self.mark_stop_pending is not None:
            self.mark_stop_pending(unit.unit_id, pending_token, slot)
        if result is not None:
            return result
        return StopResult(False, "unit disconnected or session changed", None,
                          self._evidence("disconnect", pending_token, session=session),
                          pending_token, session, 0)

    @staticmethod
    def begin_emergency_stops(unit, slots):
        """The one nonblocking emergency-stop entry point used during host shutdown."""
        return unit.begin_emergency_stops(slots)

    def cancel_stop(self, ticket: StopTicket) -> None:
        self._open_stops.pop(ticket.token, None)
        ticket.cancel()

    def _note_stop_confirmed(self, unit, token: str) -> None:
        owner = self.operations.owner_for_scope(token)
        if owner is not None and not unit.stop_obligations():
            self.operations.resolve_unit_stop(owner, unit.unit_id)

    @staticmethod
    def _stop_verdict(ticket: StopTicket) -> str:
        try:
            live = ticket.unit.snapshot()
            if not live.connected or live.session != ticket.session:
                return STOP_CONFIRMATION_UNKNOWN
            status = ticket.unit.stop_status(ticket.slot, ticket.token)
        except Exception:
            return STOP_CONFIRMATION_UNKNOWN
        if ((status.session, status.slot, status.op_id)
                != (ticket.session, ticket.slot, ticket.token)):
            return STOP_CONFIRMATION_UNKNOWN
        return status.confirmation
