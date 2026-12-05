"""The complete confirmed-stop lifecycle shared by both ACE generations.

Only the reactor calls these methods. Every generation needs two distinct post-ACK idle samples
separated by a quiet interval. ACE2 additionally needs a second stop after the recent start's write
completion plus its hardware-observed setup guard. Unknown delivery timing cannot confirm a stop.
"""
import logging
import os
import sys
from dataclasses import dataclass
from typing import Optional

from ..interfaces.types import (EventKind, OpResult, StopStatus, STOP_CONFIRMATION_UNKNOWN, STOP_CONFIRMED,
                                STOP_CONFIRMING, STOP_DELIVERY_UNKNOWN, STOP_DISCONNECTED, STOP_FAILED,
                                STOP_FAULTED, STOP_NOT_ADMITTED, STOP_QUEUED, STOP_STATUS_RETAIN_S,
                                STOP_SUPERSEDED, STOP_WRITTEN)
from ..transport.session import ERR_TIMEOUT

SETUP_GUARD_S = 0.300
QUIET_S = 0.200


@dataclass
class StopGuard:
    created: float
    start_handle: Optional[int]
    required_stops_issued: bool = False
    generation: int = 0
    first_idle: Optional[float] = None
    last_poll: int = -1
    samples: int = 0


class QuietStops:
    """ACE 1: one stop write, then the common post-ack quiet confirmation."""

    def prepare(self, engine, slot, stop):
        guard = StopGuard(engine._now(), engine._last_start.get(slot), required_stops_issued=True)
        engine._stop_diagnostics[slot] = {
            "state": "immediate stop requested", "delayed_followup": False,
            "quiet_s": QUIET_S, "op_id": stop.stop_op, "created_at": engine._now()}
        return guard

    def submitted(self, engine, slot, stop, handle):
        return None

    def service(self, engine):
        return None

    def ack_failed(self, engine, slot, stop, result):
        return False

    def pending_writes(self, engine, slot, op_id):
        return False

    def detail(self, engine, slot, op_id, detail):
        return None


class DelayedDuplicateStops:
    """ACE 2: wait past the start setup window, send a duplicate, then confirm quiet."""

    def prepare(self, engine, slot, stop):
        guard = StopGuard(engine._now(), engine._last_start.get(slot))
        engine._stop_diagnostics[slot] = {
            "state": "immediate stop requested", "delayed_followup": True,
            "quiet_s": QUIET_S, "op_id": stop.stop_op, "created_at": engine._now(),
            "setup_guard_s": SETUP_GUARD_S}
        return guard

    def submitted(self, engine, slot, stop, handle):
        engine._stop_diagnostics[slot]["immediate_handle"] = handle

    def service(self, engine):
        for slot, stop in list(engine._stops.items()):
            guard = engine._guards.get(slot)
            if guard is None or guard.required_stops_issued or stop.stop_barrier < 0:
                continue
            due = engine._guard_due(guard)
            if due is None:
                engine._stop_diagnostics[slot]["state"] = "start delivery time unavailable; recover"
                continue
            if engine._now() < due or engine._now() >= stop.deadline:
                continue
            guard.required_stops_issued = True
            guard.generation += 1
            stop.stop_barrier = -1
            accepted = engine.session.send(
                "stop_feed_filament", {"index": slot}, engine.config.request_timeout_s,
                lambda r, s=slot, o=stop, g=guard: engine._guard_ack(s, o, g, r),
                op_id=stop.stop_op, parent_op=engine.parent_of(stop.stop_op), priority=True)
            if not accepted.ok:
                engine._refuse_stop(slot, stop.stop_op, accepted.error)
                continue
            engine.stop_request_ids[stop.stop_op] = accepted.handle
            engine._stop_handles.setdefault(stop.stop_op, []).append(accepted.handle)
            engine._retain_stop_delivery(stop.stop_op)
            engine._stop_diagnostics[slot].update(
                state="follow-up stop requested", followup_at=engine._now(),
                followup_handle=accepted.handle)

    def ack_failed(self, engine, slot, stop, result):
        guard = engine._guards.get(slot)
        written_timeout = (getattr(result, "error", "") == ERR_TIMEOUT
                           and engine.session.delivery_state(getattr(result, "handle", 0)) == "written")
        if guard is None or not written_timeout:
            return False
        if guard.generation > 0:
            engine._log_stop_ack_failure(slot, stop, result,
                                         "follow-up (tolerated; confirming from idle)")
            engine._restart_idle_confirmation(stop, guard)
            engine._stop_diagnostics.setdefault(slot, {}).update(
                followup_ack_failed=result.error,
                state="follow-up stop unacknowledged; confirming from fresh idle observations")
            return True
        due = engine._guard_due(guard)
        if due is not None and engine._now() >= due:
            engine._log_stop_ack_failure(slot, stop, result,
                                         "immediate (tolerated; sending the follow-up)")
            engine._restart_idle_confirmation(stop, guard)
            engine._stop_diagnostics.setdefault(slot, {}).update(
                immediate_ack_failed=result.error,
                state="immediate stop unacknowledged; follow-up stop due")
            engine.service_stops()
            return True
        return False

    def pending_writes(self, engine, slot, op_id):
        stop, guard = engine._stops.get(slot), engine._guards.get(slot)
        return (stop is not None and stop.stop_op == op_id and guard is not None
                and not guard.required_stops_issued)

    def detail(self, engine, slot, op_id, detail):
        guard, stop = engine._guards.get(slot), engine._stops.get(slot)
        if guard is None or stop is None or stop.stop_op != op_id:
            return
        due = engine._guard_due(guard)
        detail["followup_due_at"] = due
        detail["immediate_acknowledged"] = stop.stop_barrier >= 0 or guard.required_stops_issued
        if not guard.required_stops_issued:
            if stop.stop_barrier < 0:
                detail["waiting_for"] = "immediate stop acknowledgement"
            elif due is None:
                detail["waiting_for"] = "start write completion evidence"
            else:
                detail["waiting_for"] = "setup guard deadline"


def _driver_caller(depth=3):
    """The first `depth` calling functions outside this file, innermost first (TIP-02 §6 step 1)."""
    names = []
    frame = sys._getframe(1)
    here = os.path.basename(__file__)
    while frame is not None and len(names) < depth:
        if os.path.basename(frame.f_code.co_filename) != here:
            names.append("%s:%d" % (frame.f_code.co_name, frame.f_lineno))
        frame = frame.f_back
    return " <- ".join(names) or "unknown"


class StopEngine:
    """Every stop transition, for both generations; the per-generation part is `stop_strategy`.

    The runtime supplies two hooks (`_stop_runtime_prepare`, `_new_stop_record`) and the shared
    `_complete_motion`/`_emit`; ordinary moves and telemetry stay in the runtime."""

    # 0-based slot -> what a person calls it ("ACE A slot 2"), set by the host for the log lines.
    slot_text = None

    def _log_driver_stop(self, slot, op_id):
        """One INFO line per stop this driver is asked to send. Logging only; never raises."""
        try:
            label = None
            if self.slot_text is not None:
                try:
                    label = self.slot_text(slot)
                except Exception:
                    label = None
            move = getattr(self, "_moves", {}).get(slot)
            assisting = move is not None and getattr(move, "kind", None) == "assisting"
            logging.info("openace: %s: driver stop %s on %s (slot index %d), %s, from %s", self.unit_id,
                         op_id, label or "%s slot %d" % (self.unit_id, slot + 1), slot,
                         ("ends the assist %s" % move.op_id) if assisting else "no assist running",
                         _driver_caller())
        except Exception:
            logging.exception("openace: logging a driver stop failed")

    def _init_stop_engine(self):
        self.activity_callback = lambda: None
        self._last_start = {}         # slot -> stable handle; survives normal completion
        self._guards = {}             # slot -> live stop guard
        self._recent_stops = {}       # bounded by slot count; cleared by a new start/session
        self._stop_diagnostics = {}
        self._unexpected_motion = set()
        self._stop_obligations = set()  # slot indices; survive timeout/disconnect until fresh confirmation
        self._stop_handles = {}       # stop op_id -> [submission handles]: the immediate stop, its follow-up
        self._stop_verdicts = {}      # stop op_id -> (slot, session, confirmation, final_at, refused)
        self._stop_strategy = self.profile.stop_strategy()
        self._delivery_owners = set()

    def _retain_delivery(self, key, handles):
        owner = (self, key)
        self._delivery_owners.add(owner)
        self.session.retain_delivery_handles(owner, handles)

    def _retain_stop_delivery(self, op_id):
        self._retain_delivery(("stop", op_id), self._stop_handles.get(op_id, ()))

    def _prune_stop_verdicts(self):
        now = self._now()
        for old, verdict in list(self._stop_verdicts.items()):
            if now - verdict[3] > STOP_STATUS_RETAIN_S:
                self._stop_verdicts.pop(old, None)
                self._stop_handles.pop(old, None)
                owner = (self, ("stop", old))
                self.session.release_delivery_owner(owner)
                self._delivery_owners.discard(owner)

    # Runtime hooks: the stop engine owns the transition; the runtime owns ordinary move and
    # telemetry records and constructs their common record type.
    def _stop_runtime_prepare(self, slot):
        raise NotImplementedError

    def _new_stop_record(self, slot, op_id, origin):
        raise NotImplementedError

    def stop(self, slot, op_id):
        """Issue a stop. Confirmation comes later, from a status sample taken AFTER this command's
        completion barrier (R4) -- never from the ack, and never from a sample that was already in
        flight when the stop was sent. A stop uses the transport's reserved admission slot, so a
        saturated queue can never be the reason it was not sent (R7)."""
        self._log_driver_stop(slot, op_id)
        if not self._usable(slot):
            return OpResult(False, op_id, self._unusable_reason(slot))
        live_origin = self._stop_runtime_prepare(slot)
        previous = self._stops.get(slot)
        # The motion this stop ends: the live move, else whatever a stop it replaces was ending (a
        # retry after the move's late ACK dropped its record; Codex review of ea354d6).
        origin = live_origin if live_origin is not None else (previous.origin if previous is not None else None)
        stop = self._new_stop_record(slot, op_id, origin)
        self._stop_obligations.add(slot)
        if previous is not None and previous.stop_op != op_id:
            self._stop_final(slot, previous.stop_op, STOP_SUPERSEDED)
        self._stops[slot] = stop
        # The token may be reused by recovery. Its previous verdict must not
        # expire the new stop's delivery claims while the new stop is live.
        self._stop_verdicts.pop(op_id, None)
        self._stop_handles[op_id] = []
        self._retain_stop_delivery(op_id)
        self._prepare_stop_guard(slot)
        accepted = self.session.send(
            "stop_feed_filament", {"index": slot}, self.config.request_timeout_s,
            lambda r: self._stop_ack_for(slot, stop, r), op_id=op_id,
            parent_op=self.parent_of(op_id), priority=True)
        if not accepted.ok:
            return self._refuse_stop(slot, op_id, accepted.error)
        # Remember the submission HANDLE this stop went out under, so a shutdown can ask the transport
        # whether its bytes reached the wire (R39, R48). The handle survives V1's collision retry, which
        # replaces the request id. `OpResult` is a contract type and stays as it is.
        self.stop_request_ids[op_id] = accepted.handle
        self._stop_handles.setdefault(op_id, []).append(accepted.handle)
        self._retain_stop_delivery(op_id)
        self._stop_strategy.submitted(self, slot, stop, accepted.handle)
        self.activity_callback()
        return OpResult(True, op_id)

    def _refuse_stop(self, slot, op_id, error):
        """A stop's `send` was refused before it ever reached the wire.

        `_move` pops its tracking and returns on the same kind of refusal; a stop left its `_stops`
        record in place instead, fail-closed for up to `max_feed_s` with no event to explain why --
        `_busy_reason` would block the whole unit and `next_poll_interval` would stay fast for that
        whole window with nothing watching it. Faulting immediately, like a feed does, still leaves the
        coordinator with `stop_confirmed: False` (nothing here claims the motor stopped), but it stops
        pretending a request that never left the driver is still in flight.
        """
        self._stops.pop(slot, None)
        self.stop_request_ids.pop(op_id, None)
        self._stop_diagnostics.setdefault(slot, {})["failure_reason"] = "stop send refused: %s" % error
        self._stop_final(slot, op_id, STOP_FAULTED, refused=True)
        self._emit(EventKind.MOTION_FAULT, op_id,
                   {"slot": slot, "reason": "the stop was not sent: %s" % error,
                    "stop_confirmed": False})
        return OpResult(False, op_id, "the stop was not sent: %s" % error)

    def _stop_ack_for(self, slot, stop, result):
        if self._stops.get(slot) is stop:
            self._on_stop_ack(slot, stop.stop_op, result)

    def _on_stop_ack(self, slot, op_id, result):
        """The completion barrier for a stop (R4, R20). Success sets the barrier from which idle samples
        may confirm; any failure is decided in ONE place, `_stop_ack_failed`."""
        stop = self._stops.get(slot)
        if stop is None or stop.stop_op != op_id:
            return
        if result.ok:
            stop.stop_barrier = self._poll           # only samples requested after this may confirm
            return
        self._stop_ack_failed(slot, stop, result)

    def _settle_stop(self, slot, entry, poll_id):
        """Consume the stop half of a status sample. True means a stop owned this slot.

        A stop is confirmed by a KNOWN non-moving state in a sample requested after the stop was
        acknowledged (R4). Unknown, absent, malformed and `upgrading` fail both halves of that and leave
        the stop unresolved, which is what the coordinator turns into stop_pending."""
        stop = self._stops.get(slot)
        if stop is None:
            return False
        if self._stop_sample(slot, stop, entry, poll_id):
            self._stop_obligations.discard(slot)
            self._stops.pop(slot, None)
            self._moves.pop(slot, None)
            self.stop_request_ids.pop(stop.stop_op, None)   # N2, fix round 1: resolved, done with it
            self._complete_motion(
                EventKind.MOTION_STOPPED, stop.stop_op,
                {"slot": slot, "evidence": "post-barrier sample reported %s" % entry.motion_word},
                stop.deadline, origin=stop.origin)
        return True

    def _reset_stop_session(self):
        """A new session: nothing observed or retained on the old one is evidence here."""
        for owner in self._delivery_owners:
            self.session.release_delivery_owner(owner)
        self._delivery_owners.clear()
        self._last_start.clear()
        self._guards.clear()
        self._recent_stops.clear()
        self._stop_verdicts.clear()
        self._stop_handles.clear()
        self._unexpected_motion.clear()

    def _stop_status_failed(self):
        """A missing status sample breaks the required quiet interval."""
        for guard in self._guards.values():
            guard.samples, guard.first_idle = 0, None

    def _disconnect_stops(self, session):
        for slot, stop in list(self._stops.items()):
            self._stops.pop(slot, None)
            self._stop_final(slot, stop.stop_op, STOP_DISCONNECTED, session=session)
            self._emit(EventKind.MOTION_FAULT, stop.stop_op,
                       {"slot": slot, "reason": "the connection was lost before the stop was confirmed",
                        "stop_confirmed": False})

    def _supersede_acknowledged_stop(self, slot, replacement_op):
        """Retire a stop which cannot confirm in a latched device error.

        Returns a refusal while its write can still land after the replacement motion starts.
        """
        stale = self._stops.get(slot)
        if stale is not None and stale.stop_barrier < 0:     # -1 until the stop's acknowledgement lands
            # Its request may still be queued or on the wire; landing after the retract starts, it would
            # stop THAT and leave a new unresolved operation (Codex, 2026-09-26). Wait for it to settle.
            return "the stop on %s:%d has not been acknowledged yet; try again" % (self.unit_id, slot)
        stale = self._stops.pop(slot, None)     # acknowledged, but it can never resolve while in error
        if stale is not None:
            self.stop_request_ids.pop(stale.stop_op, None)
            self._stop_diagnostics.setdefault(slot, {})["superseded_by"] = replacement_op
            self._stop_final(slot, stale.stop_op, STOP_SUPERSEDED)
        return ""

    def _expire_stops(self, now):
        for slot, stop in list(self._stops.items()):
            if stop.deadline <= now:
                self._stops.pop(slot, None)
                self.stop_request_ids.pop(stop.stop_op, None)
                self._stop_final(slot, stop.stop_op, STOP_FAULTED)
                self._emit(EventKind.MOTION_FAULT, stop.stop_op,
                           {"slot": slot, "reason": "the stop was never confirmed within its bound",
                            "stop_confirmed": False})

    def stop_obligations(self):
        """Unconfirmed requested stops, independent of request or callback lifetime."""
        return tuple(sorted(self._stop_obligations | set(self._stops) | self._unexpected_motion))

    def _track_start(self, slot, accepted):
        self._last_start[slot] = accepted.handle
        self._retain_delivery(("start", slot), [accepted.handle])
        self._recent_stops.pop(slot, None)
        self.activity_callback()

    def _prepare_stop_guard(self, slot):
        self._guards[slot] = self._stop_strategy.prepare(self, slot, self._stops[slot])

    def _guard_due(self, guard):
        if guard.start_handle is None:
            return guard.created + SETUP_GUARD_S
        delivery = getattr(self.session, "delivery_time", lambda h: None)(guard.start_handle)
        if delivery is not None:
            return max(guard.created, delivery + SETUP_GUARD_S)
        if getattr(self.session, "cancelled_before_write", lambda h: False)(guard.start_handle):
            return guard.created + SETUP_GUARD_S
        return None                 # committed/unknown timing: never guess a start boundary

    def service_stops(self):
        """Advance follow-ups without G-code, also usable during bounded shutdown delivery."""
        self._prune_stop_verdicts()
        self._stop_strategy.service(self)

    # ------------------------------------------------------------------ the unit contract's StopStatus
    def stop_status(self, slot, op_id):
        """This driver's verdict on stop `op_id` (the unit contract). `confirming` is authoritative: the
        driver still owns that exact stop and will emit its terminal event. A final verdict is kept for
        STOP_STATUS_RETAIN_S and until the next session is established; after that it is unknown.
        `StopStatus.session` is the session the stop belonged to: callers compare it with their own."""
        self._prune_stop_verdicts()
        session = self.session.session
        stop = self._stops.get(slot)
        if stop is not None and stop.stop_op == op_id:
            return StopStatus(self.unit_id, session, slot, op_id, self._stop_delivery(slot, op_id), STOP_CONFIRMING,
                              self._stop_detail(slot, op_id))
        verdict = self._stop_verdicts.get(op_id)
        if verdict is None or verdict[0] != slot or self._now() - verdict[3] > STOP_STATUS_RETAIN_S:
            return StopStatus(self.unit_id, session, slot, op_id, STOP_DELIVERY_UNKNOWN, STOP_CONFIRMATION_UNKNOWN)
        # Reported under the session the stop BELONGED to, which the caller matches against its own:
        # a disconnect's verdict stays readable until the next session is established.
        delivery = STOP_NOT_ADMITTED if verdict[4] else self._stop_delivery(slot, op_id)
        return StopStatus(self.unit_id, verdict[1], slot, op_id, delivery, verdict[2],
                          self._stop_detail(slot, op_id))

    def _stop_delivery(self, slot, op_id):
        """Every write this stop's strategy intends, as one answer: `written` only once all of them are
        (the ACE2 follow-up included), `failed` if any failed, `queued` while any is still to go."""
        states = [self.session.delivery_state(h) for h in self._stop_handles.get(op_id, ())]
        if "failed" in states:
            return STOP_FAILED
        if "pending" in states or (self._stop_strategy.pending_writes(self, slot, op_id) and states):
            return STOP_QUEUED
        if states and all(state == "written" for state in states):
            return STOP_WRITTEN
        return STOP_DELIVERY_UNKNOWN

    def begin_emergency_stops(self, slots):
        """Submit a stop on each slot and return at once, {slot: op_id} (the unit contract). The caller
        advances delivery with `service_stops` and reads each outcome from `stop_status`; nothing here
        waits, because a wait on the reactor thread would stall the very writes it waits for. A shutdown
        stop may supersede a pending stop: it must always go out immediately."""
        issued = {}
        for slot in slots:
            op_id = "%s:shutdown_stop:%d" % (self.unit_id, slot)
            self.stop(slot, op_id)
            issued[slot] = op_id
        return issued

    def _stop_detail(self, slot, op_id):
        """Plain diagnostics for `StopStatus.detail`: what this stop is waiting for, and the handles it
        went out under. They survive confirmed-stop cleanup, so a late reporter still reads them."""
        detail = dict(self._stop_diagnostics.get(slot, {}))
        if detail.get("op_id") != op_id:
            return {}
        self._stop_strategy.detail(self, slot, op_id, detail)
        handle = detail.get("followup_handle")
        if handle is not None:
            detail["followup_delivery"] = self.session.delivery_state(handle)
        return dict((k, v) for k, v in detail.items() if isinstance(v, (str, int, float, bool, type(None))))

    def _stop_final(self, slot, op_id, confirmation, refused=False, session=None):
        """Record the verdict `stop_status` reports once the driver no longer owns stop `op_id`.
        `session` is the one the stop belonged to, when the transport may already be on the next."""
        now = self._now()
        self._prune_stop_verdicts()
        self._stop_verdicts[op_id] = (slot, self.session.session if session is None else session,
                                      confirmation, now, refused)

    def _guard_ack(self, slot, stop, guard, result):
        """The follow-up stop's acknowledgement: the same barrier and the same failure policy."""
        if self._guards.get(slot) is not guard or self._stops.get(slot) is not stop:
            return
        if result.ok:
            self._on_stop_ack(slot, stop.stop_op, result)
            return
        self._stop_ack_failed(slot, stop, result)

    # ------------------------------------------------------------------ the one failure policy
    def _stop_ack_failed(self, slot, stop, result):
        """What a failed stop acknowledgement means -- decided HERE, for the immediate stop and the
        ACE2 follow-up alike (operator, 2026-09-28: one standard way, not handling scattered about).

        Live 2026-09-26..28: the ACE2 carries out a stop but sometimes never acknowledges it, most
        often when the slot had already finished moving (it reads `ready`). Treating that as an
        unconfirmed stop paused healthy prints four times. The policy:

          * ACE2, stop WRITTEN, acknowledgement TIMED OUT, immediate stop, setup guard elapsed:
                send the delayed duplicate now; its acknowledgement (or this rule, below) sets the
                barrier. Elapsed time alone does not prove no start is still queued (Codex).
          * ACE2, stop WRITTEN, acknowledgement TIMED OUT, follow-up stop:
                confirm from fresh idle observations requested after this point; a late start shows
                as motion, and the stop still faults at its deadline if idle never comes.
          * anything else -- never written, rejected, disconnected, cancelled, or an ACE1 stop:
                the stop is unconfirmed and faults, as it always has.
        """
        guard = self._guards.get(slot)
        if self._stop_strategy.ack_failed(self, slot, stop, result):
            return
        self._log_stop_ack_failure(slot, stop, result,
                                   "follow-up" if getattr(guard, "generation", 0) else "immediate")
        self._stops.pop(slot, None)
        self.stop_request_ids.pop(stop.stop_op, None)
        reason = result.error or (result.response.msg if result.response else "rejected")
        self._stop_diagnostics.setdefault(slot, {})["failure_reason"] = "stop acknowledgement failed: %s" % reason
        self._stop_final(slot, stop.stop_op, STOP_FAULTED)
        self._emit(EventKind.MOTION_FAULT, stop.stop_op,
                   {"slot": slot, "reason": "the stop was not acknowledged: %s" % reason,
                    "stop_confirmed": False})

    def _restart_idle_confirmation(self, stop, guard):
        """Only observations requested after this point may confirm the stop."""
        stop.stop_barrier = self._poll
        guard.samples, guard.first_idle = 0, None
        guard.last_poll = max(guard.last_poll, self._poll)

    def _log_stop_ack_failure(self, slot, stop, result, which):
        """Everything needed to tell WHY a stop's acknowledgement failed."""
        try:
            handle = getattr(result, "handle", 0)
            sent = getattr(self.session, "delivery_time", lambda h: None)(handle)
            entry = self._status.slot(slot)
            logging.warning(
                "openace: %s: %s stop %s on slot %d not acknowledged: %s; delivery=%s, %s after write; "
                "slot reported %s (poll %d)", self.unit_id, which, stop.stop_op, slot,
                result.error or (result.response.msg if result.response else "rejected"),
                self.session.delivery_state(handle) if handle else "unknown",
                ("%.2fs" % (self._now() - sent)) if sent is not None else "no write time",
                entry.motion_word, self._poll)
        except Exception:
            logging.exception("openace: logging a stop acknowledgement failure failed")

    def _stop_sample(self, slot, stop, entry, poll_id):
        guard = self._guards.get(slot)
        if guard is None or not guard.required_stops_issued \
                or stop.stop_barrier < 0 or poll_id <= stop.stop_barrier:
            return False
        if not entry.known_idle:
            guard.samples, guard.first_idle = 0, None
            guard.last_poll = max(guard.last_poll, poll_id)
            return False
        if poll_id <= guard.last_poll:
            return False
        guard.last_poll = poll_id
        guard.samples += 1
        if guard.first_idle is None:
            guard.first_idle = self._now()
        if guard.samples < 2 or self._now() - guard.first_idle < QUIET_S:
            return False
        self._recent_stops[slot] = (stop.stop_op, self.session.session)
        self._unexpected_motion.discard(slot)
        self._guards.pop(slot, None)
        self._stop_diagnostics[slot].update(state="confirmed by guarded idle observations",
                                          confirmed_at=self._now(), idle_samples=guard.samples)
        self._stop_final(slot, stop.stop_op, STOP_CONFIRMED)
        return True

    def _watch_stopped(self, slot, entry):
        recent = self._recent_stops.get(slot)
        if recent is None or recent[1] != self.session.session or slot in self._unexpected_motion:
            return
        if entry.motion_word == "preloading":
            # The ACE's own spool handling: a slot re-fed by hand is pulled to its ready position by
            # the unit itself. Nothing openACE stopped is moving again; a print must not pause for
            # a spool being put back (operator, 2026-09-20).
            return
        if entry.moving or entry.motion == "error":
            self._unexpected_motion.add(slot)
            reason = "motion/error observed after confirmed stop; recovery required"
            self._fault = reason
            self._stop_diagnostics[slot]["state"] = reason
            # Do not synchronously wait in a driver callback. Priority stop is sent immediately;
            # the coordinator retains a recovery obligation and pauses the print separately.
            self.stop(slot, recent[0] + ":unexpected")
            self._emit(EventKind.MOTION_FAULT, recent[0],
                       {"slot": slot, "reason": reason, "stop_confirmed": False,
                        "unexpected_motion": True})
