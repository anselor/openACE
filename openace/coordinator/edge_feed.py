"""Sensor-guided feed with one reserved continuation and one absolute deadline."""
import math
from dataclasses import dataclass
from typing import List, Dict
from types import SimpleNamespace

from ..interfaces.types import EventKind, slot_presence_refusal
from ..model.lane_data import identity_key


class MotionProgress:
    """Observed-distance target; ten catch-ups and twice-target command ceiling.

    Quantized counters (+/-1 mm, ~5 % under-read on retracts) cannot resolve small
    remainders: a target is met once the shortfall is within 10 mm (over is accepted), no catch-up is
    smaller than min(MIN_COMMAND_MM, chunk), and commands under 5 mm are not judged for
    progress (progress = observed >= min(5 mm, 10 % of that command)). No length ratio
    establishes a slot endpoint.
    """
    MIN_COMMAND_MM = 10
    # Worn (ground) filament sections slip in the ACE gear at fixed positions and need several
    # attempts to push through; only this many consecutive no-progress commands mean a real stop.
    STALL_MOVES = 5
    def __init__(self, target, chunk, command_budget=None, command_limit=None):
        self.target = target
        self.chunk = chunk
        self.observed = 0.0
        self.commanded = 0
        self.commands = 0
        self.no_progress = 0
        # Commanded-travel ceiling: twice the target, but always enough commands for a worn
        # section to get its STALL_MOVES attempts (each at most one chunk).
        ceiling = max(2 * target, (self.STALL_MOVES + 1) * min(chunk, target))
        self.budget = min(ceiling, command_budget) if command_budget is not None else ceiling
        nominal = int(math.ceil(target / chunk)) + 10
        self.limit = min(nominal, command_limit) if command_limit is not None else nominal

    @property
    def tolerance(self):
        # Operator rule (2026-09-20): a further move is made only when the observed distance falls
        # short by MORE than 10 mm; going over is accepted as is. Capped at half the target so a
        # short step (5 mm nip pairs) is never "done" before it moves.
        return min(10.0, 0.5 * self.target)

    @property
    def done(self):
        return self.commands > 0 and self.observed >= self.target - self.tolerance

    def next_mm(self):
        if self.done or self.no_progress >= self.STALL_MOVES:
            return 0
        if self.commands >= self.limit or self.commanded >= self.budget:
            return 0
        remaining = int(math.ceil(self.target - self.observed))
        if self.commands and self.chunk >= self.MIN_COMMAND_MM:
            remaining = max(remaining, self.MIN_COMMAND_MM)  # no sub-resolution catch-ups (capture's 5 mm pairs stay exact)
        mm = min(self.chunk, remaining, int(self.budget - self.commanded))
        if mm > 0:
            self.commands += 1
            self.commanded += mm
        return mm

    def record(self, requested, observed):
        self.observed += observed
        if requested < 5:
            return  # below the counters' resolution: neither progress nor its absence
        self.no_progress = (self.no_progress + 1 if observed < min(5.0, requested * .1) else 0)

    def refusal(self, source):
        why = ("%d consecutive no-progress moves" % self.no_progress if self.no_progress >= self.STALL_MOVES
               else "catch-up budget exhausted")
        return ("%s: %s; observed %g / target %g mm, commanded %g mm; "
                "inspect spool/rewind or filament path; obstruction location not established"
                % (source, why, self.observed, self.target, self.commanded))


@dataclass
class EdgeFeedResult:
    ok: bool
    reason: str
    attempts: List[Dict]
    contact: bool = False
    travel_mm: float = None


def edge_feed(coord, destination, op, on_attempt=None, on_done=None, on_rejected=None,
              total_override=None, tail_override=None, timeout_override=None, command_limit=None,
              chunk_mm=None, speed=None):
    """Caller owns reservations and failure handling; helper owns successful stops.

    on_attempt(sub, mm) runs BEFORE feed and returns an optional accounting token;
    on_done(token) runs after completion AND stop; on_rejected(token) runs only for
    a definite pre-submission refusal. Exceptions retain uncertain attempts.
    coord.edge_feed_status exposes bounds/reasons, never inferred travelled distance.
    """
    d = destination
    unit = coord.units[d.unit]
    caps = coord.printer.capabilities().heads[d.head]
    total = coord.config.feed_to_sensor_mm if total_override is None else total_override
    tail = getattr(coord.config, "feed_retry_mm", 200) if tail_override is None else tail_override
    attempts = []
    coord.edge_feed_status = {"op_id": op, "destination": str(d), "attempts": attempts}
    observed_forward = [0.0]

    def result(ok, reason, contact=False):
        coord.edge_feed_status.update(ok=ok, reason=reason, contact=contact,
                                      travel_mm=observed_forward[0])
        return EdgeFeedResult(ok, reason, attempts, contact, observed_forward[0])

    if not coord._whole(total) or total <= 0 or not coord._whole(tail) or tail < 0 or tail >= total:
        return result(False, "feed_retry_mm must be zero or a whole number less than feed_to_sensor_mm")
    if not caps.toolhead_sensor:
        return result(False, "head %s has no qualified inlet sensor" % d.head)
    usnap = unit.snapshot()
    psnap = coord.printer.snapshot()
    source = next((s for s in usnap.slots if s.index == d.slot), None)
    configured_identity = coord.identities.get(identity_key(d))
    source_identity = source.identity if source is not None else None
    telemetry = bool(getattr(unit, "supports_motion_telemetry", False))
    telemetry_context = SimpleNamespace(telemetry_generations={(d.unit, d.slot): 0})
    telemetry_identity = getattr(getattr(unit, "identity", None), "uid", None)
    timeout = coord.config.feed_timeout_s if timeout_override is None else timeout_override
    deadline = coord.clock.now() + timeout

    def guard():
        if coord._aborting(op):
            return "aborted: " + coord._aborting(op)
        if coord.clock.now() >= deadline:
            return "edge feed absolute deadline expired"
        current = unit.snapshot()
        if coord.units.get(d.unit) is not unit or not current.connected or current.session != usnap.session:
            return "unit connection/session changed during edge feed"
        if current.fault:
            return "unit fault: %s" % current.fault
        if telemetry and getattr(getattr(unit, "identity", None), "uid", None) != telemetry_identity:
            return "device identity changed during edge feed"
        if coord.printer.snapshot().session != psnap.session:
            return "printer session changed during edge feed"
        if not coord.printer.capabilities().heads[d.head].toolhead_sensor:
            return "inlet sensor is no longer qualified"
        presence_error = slot_presence_refusal(d.unit, d.slot, current.slots)
        if presence_error:
            return presence_error
        slot = next(s for s in current.slots if s.index == d.slot)
        if slot.motion == "error":
            return "source slot reports a motion fault"
        if slot.identity != source_identity or coord.identities.get(identity_key(d)) != configured_identity:
            return "source identity changed during edge feed"
        if coord.stop_pending.get(d.unit):
            return "unit has an unresolved stop"
        return ""

    def inlet():
        return coord._presence(d.head, coord.printer.capabilities().heads[d.head])

    def stopped(sub):
        """Confirmed stop after a chunk. The driver's MOTION_STOPPED sample occasionally misses the
        confirmation window after an already-completed move (live 2026-09-19), so one fresh stop
        and window are tried before recording an unresolved stop. No filament motion is issued."""
        for attempt in range(2):
            remaining = deadline - coord.clock.now()
            if remaining <= 0:
                coord.stop_pending[d.unit] = True
                return False
            snap = unit.snapshot()
            token = sub if attempt == 0 else sub + ":retry"
            waiter = coord._arm(lambda e, token=token: e.source == d.unit and e.session == usnap.session
                                and e.seq > snap.seq and e.kind == EventKind.MOTION_STOPPED
                                and e.op_id == token,
                                min(coord.config.stop_confirm_s, remaining), token)
            try:
                reply = unit.stop(d.slot, token)
                if not reply.ok:
                    waiter.cancel()
                    coord.stop_pending[d.unit] = True
                    return False
                coord._settle(waiter)
                ok = (waiter.result == "event" and unit.snapshot().connected
                      and unit.snapshot().session == usnap.session and coord.clock.now() < deadline)
            except Exception:
                waiter.cancel()
                coord.stop_pending[d.unit] = True
                raise
            if ok:
                return True
            if not unit.snapshot().connected or unit.snapshot().session != usnap.session:
                break
        coord.stop_pending[d.unit] = True
        return False

    try:
        why = guard()
        if why:
            return result(False, why)
        first_presence = inlet()
        if first_presence is not False:
            return result(False, "head %s inlet %s with no known filament" %
                          (d.head, "sensor already triggered" if first_presence is True else "reading unavailable"))
        envelopes = [total - tail, tail] if tail else [total]
        # Telemetry is per finite motion, so it cannot prevent an 860mm command grinding for
        # 860mm. Inspect <=50mm at a time instead. Natural completion of a 50mm chunk is NOT
        # exhaustion of the first D18 envelope: spend its entire bounded allowance, then the
        # reserved continuation, never inferring travelled distance from motor completion.
        chunk = int(chunk_mm) if chunk_mm else 50
        progress = MotionProgress(total, chunk, command_limit=command_limit) if telemetry else None
        def moves():
            if progress is None:
                yield from enumerate(envelopes)
            elif on_attempt is not None:
                # Supervised qualification stages own explicit commanded budgets and debit
                # callbacks. Do not silently add catch-up motion to those stage contracts.
                lengths = [part for bound in envelopes for part in
                           ([50] * (bound // 50) + ([bound % 50] if bound % 50 else []))]
                yield from enumerate(lengths)
            else:
                while not progress.done:
                    length = progress.next_mm()
                    if not length:
                        break
                    yield progress.commands - 1, length
        for index, length in moves():
            why = guard()
            if why:
                return result(False, why)
            reading = inlet()
            if reading is not False:
                return result(index > 0 and reading is True,
                              "fresh inlet arrival after confirmed stop" if reading is True else "inlet reading unavailable")
            sub = "%s:edge:%d" % (op, index)
            pre = inlet()
            if pre is not False:
                return result(False, "inlet %s before chunk %d with no arrival edge; sensor stuck or filament "
                              "already present; inspect the head" %
                              ("reads present" if pre is True else "reading unavailable", index))
            p0, u0 = coord.printer.snapshot(), unit.snapshot()
            waiter = coord._arm(
                lambda e, sub=sub, p0=p0, u0=u0:
                (e.source == "printer" and e.session == psnap.session and e.seq > p0.seq
                 and e.kind == EventKind.SENSOR_CHANGED and e.data.get("head") == d.head
                 and e.data.get("present") is True)
                or (e.source == d.unit and e.session == usnap.session and e.seq > u0.seq
                    and e.op_id == sub and e.kind in (EventKind.MOTION_DONE, EventKind.MOTION_FAULT)),
                deadline - coord.clock.now(), op)
            entry = {"op_id": sub, "length_mm": length, "outcome": "uncertain", "reason": "submitted"}
            observation = {"id": sub, "mm": length}
            if telemetry:
                coord._measure_telemetry_before(telemetry_context, observation, unit, d.slot)
            attempts.append(entry)
            token = None
            try:
                token = on_attempt(sub, length) if on_attempt is not None else None
                if speed:
                    try:
                        reply = unit.feed(d.slot, length, deadline - coord.clock.now(), sub, speed=int(speed))
                    except TypeError:          # a unit without a per-move speed
                        reply = unit.feed(d.slot, length, deadline - coord.clock.now(), sub)
                else:
                    reply = unit.feed(d.slot, length, deadline - coord.clock.now(), sub)
                if not getattr(reply, "ok", False):
                    waiter.cancel()
                    entry.update(outcome="rejected", reason=getattr(reply, "reason", "rejected"))
                    if on_rejected is not None:
                        on_rejected(token)
                    return result(False, "edge feed rejected: %s" % entry["reason"])
                coord._settle(waiter)
            except Exception:
                waiter.cancel()
                entry["reason"] = "exception during feed submission/wait"
                raise
            why = guard()
            # Preserve the correlated device diagnostic even when its fault has also changed
            # the slot snapshot. Either condition refuses continuation; neither hides the other.
            if waiter.result == "event" and waiter.event.kind == EventKind.MOTION_FAULT:
                fault = str(waiter.event.data.get("reason", waiter.event.kind))
                entry["reason"] = fault
                return result(False, "edge feed failed: %s%s" % (fault, "; " + why if why else ""))
            if why:
                entry["reason"] = why
                return result(False, why)
            if waiter.result != "event":
                entry["reason"] = (str(waiter.event.data.get("reason", waiter.event.kind))
                                   if waiter.event else str(waiter.result))
                return result(False, "edge feed failed: %s" % entry["reason"])
            entry["reason"] = waiter.event.kind
            if not stopped(sub + ":stop"):
                return result(False, "could not confirm edge feed stopped within its deadline")
            why = guard()
            if why:
                return result(False, why)
            entry["outcome"] = "done"
            if on_done is not None:
                on_done(token)
            decoder = motor = None
            if telemetry:
                # Capture every finite chunk, including one that reaches the inlet. Sensor arrival
                # remains authoritative, but the operator still gets correlated motion telemetry.
                coord._measure_telemetry(observation, unit, d.slot)
                entry["telemetry"] = observation.get("telemetry")
                try:
                    record = coord._measure_validate_telemetry(
                        telemetry_context, observation, unit, d.slot, forward=True)
                except Exception as exc:
                    entry["reason"] = "feed telemetry invalid: %s; operator inspection required" % exc
                    return result(False, entry["reason"])
                decoder, motor = record["decoder_mm"], record["motor_length_mm"]
                observed_forward[0] += decoder
                progress.record(length, decoder)
            reading = inlet()
            if reading is True:
                # `pre` was False for this chunk, so this is a fresh clear->present edge.
                return result(True, "fresh qualified inlet arrival; feed stopped")
            if reading is not False:
                return result(False, "inlet reading unavailable after edge feed")
            if waiter.event.kind != EventKind.MOTION_DONE:
                return result(False, "inlet edge no longer reads present after stop")
            if telemetry and progress.no_progress >= progress.STALL_MOVES:
                entry["reason"] = progress.refusal("%s:%d feed" % (d.unit, d.slot))
                return result(False, entry["reason"], contact=True)
        if telemetry and on_attempt is None and not progress.done:
            return result(False, progress.refusal("%s:%d feed" % (d.unit, d.slot)))
        return result(False, "edge feed ended before the inlet sensor saw filament; distance budget exhausted")
    except Exception as exc:
        return result(False, "edge feed exception: %s" % exc)


def capture_feed(coord, unit, d, sub, mm):
    """Finish one ACE capture target before the paired extruder command is submitted."""
    progress = MotionProgress(mm, mm)
    context = SimpleNamespace(telemetry_generations={})
    session, identity = unit.snapshot().session, coord._unit_identity(unit)
    deadline = coord.clock.now() + coord.config.capture_step_timeout_s + 1
    while not progress.done:
        amount = progress.next_mm()
        if not amount:
            return progress.refusal("%s:%d capture feed" % (d.unit, d.slot))
        snap = unit.snapshot()
        if (coord._aborting(sub) or not snap.connected or snap.session != session or snap.fault
                or coord._unit_identity(unit) != identity or coord._unit_stop_refusal(d.unit)):
            return "capture aborted or unit/session/stop state changed"
        why = slot_presence_refusal(d.unit, d.slot, snap.slots)
        if why:
            return why
        left = deadline - coord.clock.now()
        if left <= 0:
            return "capture absolute deadline expired"
        part = sub if progress.commands == 1 else sub + ":catchup:%d" % progress.commands
        observation = {"id": part, "mm": amount}
        coord._measure_telemetry_before(context, observation, unit, d.slot)
        if not coord._motion(unit, d.slot, part, lambda token: unit.feed(d.slot, amount, left, token), left):
            return "ACE capture feed failed: " + str(coord.last_motion_reason)
        if not coord._confirmed_stop(unit, d.slot, part + ":stop"):
            return "ACE capture stop unconfirmed"
        coord._measure_telemetry(observation, unit, d.slot)
        try:
            record = coord._measure_validate_telemetry(context, observation, unit, d.slot, forward=True)
        except Exception as exc:
            return "capture telemetry invalid: " + str(exc)
        progress.record(amount, record["decoder_mm"])
    return ""
