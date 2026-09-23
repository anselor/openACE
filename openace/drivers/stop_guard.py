"""Confirmed-stop observations shared by both ACE generations.

Only the reactor calls these methods. Every generation needs two distinct post-ACK idle samples
separated by a quiet interval. ACE2 additionally needs a second stop after the recent start's write
completion plus its hardware-observed setup guard. Unknown delivery timing cannot confirm a stop.
"""
from dataclasses import dataclass
from typing import Optional

from ..interfaces.types import EventKind

SETUP_GUARD_S = 0.300
QUIET_S = 0.200


@dataclass
class StopGuard:
    created: float
    start_handle: Optional[int]
    followup: bool = False
    generation: int = 0
    first_idle: Optional[float] = None
    last_poll: int = -1
    samples: int = 0


class StopGuardMixin:
    delayed_stop_guard = True

    def _init_stop_guard(self):
        self.activity_callback = lambda: None
        self._last_start = {}         # slot -> stable handle; survives normal completion
        self._guards = {}             # slot -> live stop guard
        self._recent_stops = {}       # bounded by slot count; cleared by a new start/session
        self._stop_diagnostics = {}
        self._unexpected_motion = set()
        self._stop_obligations = set()  # slot indices; survive timeout/disconnect until fresh confirmation

    def stop_obligations(self):
        """Unconfirmed requested stops, independent of request or callback lifetime."""
        return tuple(sorted(self._stop_obligations | set(self._stops) | self._unexpected_motion))

    def _track_start(self, slot, accepted):
        self._last_start[slot] = accepted.handle
        self._recent_stops.pop(slot, None)
        self.activity_callback()

    def _prepare_stop_guard(self, slot):
        self._guards[slot] = StopGuard(self._now(), self._last_start.get(slot),
                                      followup=not self.delayed_stop_guard)
        self._stop_diagnostics[slot] = {"state": "immediate stop requested",
                                       "delayed_followup": self.delayed_stop_guard,
                                       "quiet_s": QUIET_S,
                                       "op_id": self._stops[slot].stop_op,
                                       "created_at": self._now()}
        if self.delayed_stop_guard:
            self._stop_diagnostics[slot]["setup_guard_s"] = SETUP_GUARD_S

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
        if not self.delayed_stop_guard:
            return
        for slot, stop in list(self._stops.items()):
            guard = self._guards.get(slot)
            if guard is None or guard.followup or stop.stop_barrier < 0:
                continue
            due = self._guard_due(guard)
            if due is None:
                self._stop_diagnostics[slot]["state"] = "start delivery time unavailable; recover"
                continue
            if self._now() < due or self._now() >= stop.deadline:
                continue
            guard.followup = True
            guard.generation += 1
            stop.stop_barrier = -1
            accepted = self.session.send(
                "stop_feed_filament", {"index": slot}, self.config.request_timeout_s,
                lambda r, s=slot, o=stop, g=guard: self._guard_ack(s, o, g, r),
                op_id=stop.stop_op, parent_op=self.parent_of(stop.stop_op), priority=True)
            if not accepted.ok:
                self._refuse_stop(slot, stop.stop_op, accepted.error)
                continue
            self.stop_request_ids[stop.stop_op] = accepted.handle
            self._stop_diagnostics[slot].update(state="follow-up stop requested", followup_at=self._now(),
                                               followup_handle=accepted.handle)

    def stop_delivery_diagnostics(self, slot, op_id):
        """Retain the follow-up submission handle even after confirmed-stop cleanup.

        A shutdown's delivery report must not turn a completed request into `timed out` merely
        because the normal driver callback already removed its in-flight bookkeeping.
        """
        detail = dict(self._stop_diagnostics.get(slot, {}))
        if detail.get("op_id") != op_id:
            return {"state": "stop was superseded; confirmation not established"}
        guard, stop = self._guards.get(slot), self._stops.get(slot)
        if guard is not None and stop is not None and self.delayed_stop_guard:
            due = self._guard_due(guard)
            detail["followup_due_at"] = due
            detail["immediate_acknowledged"] = stop.stop_barrier >= 0 or guard.followup
            if not guard.followup:
                if stop.stop_barrier < 0:
                    detail["waiting_for"] = "immediate stop acknowledgement"
                elif due is None:
                    detail["waiting_for"] = "start write completion evidence"
                else:
                    detail["waiting_for"] = "setup guard deadline"
        handle = detail.get("followup_handle")
        if handle is not None:
            detail["followup_delivery"] = self.session.delivery_state(handle)
        return detail

    def _guard_ack(self, slot, stop, guard, result):
        if self._guards.get(slot) is guard and self._stops.get(slot) is stop:
            self._on_stop_ack(slot, stop.stop_op, result)

    def _stop_sample(self, slot, stop, entry, poll_id):
        guard = self._guards.get(slot)
        if guard is None or (self.delayed_stop_guard and not guard.followup) \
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
