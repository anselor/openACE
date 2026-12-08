"""Sensor-guided feed with one reserved continuation and one absolute deadline."""
import math
from dataclasses import dataclass
from typing import Callable, List, Dict, Optional

from ..interfaces.types import EventKind, FailureClass
from .typed_failure import (OutcomeClass as C, TypedFailure, slot_presence_failure, no_arrival_text,
                            telemetry_values, slot_reading, SLOT_EMPTY_CAUSES, SLOT_UNREADABLE_CAUSES,
                            TELEMETRY_CAUSES, DEVICE_ERROR_CAUSES)
from .unit_caps import accepts_speed, measures_travel
from .observations import move_counts

# I5: an unreadable slot flag or configured inlet, read when nothing is moving, gets ONE re-read after
# this bounded settle (track 1 decision table: <= 1 s). Motion never continues on the None itself.
UNREADABLE_SETTLE_S = 1.0


class MotionProgress:
    """Observed-distance target; ten catch-ups and twice-target command ceiling.

    Quantized counters (+/-1 mm) cannot resolve small remainders, and the ACE's encoder and motor counts can
    disagree in either direction (reverse under-reads to about 0.92 and over-reads to about 1.3 measured, A4
    2026-12-08; forward readings from one start varied by about 150 mm). RB-34: `observed` is the smaller
    usable count (`lo`, progress and the far end); `observed_high` the larger (near/eject side only); the
    encoder and motor sums are kept for the evidence text. A move with no filament evidence (a torn encoder
    count) is recorded with `evidence=False`: neither progress nor its absence. Small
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
        self.observed_high = 0.0
        self.decoder_sum = 0.0          # None once a move lacked an encoder count
        self.motor_sum = 0.0            # None once a move lacked a motor count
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

    def record(self, requested, observed, high=None, decoder=None, motor=None, evidence=True):
        """One move: `observed` its smaller usable count (lo), `high` its larger (hi; lo when None), `decoder`
        and `motor` its raw magnitudes for the evidence text (None when not reported). `evidence` False (a torn
        encoder count, RB-34 F2): the move counts against the budget only, never as progress or no-progress."""
        self.observed += observed
        self.observed_high += max(observed, high) if high is not None else observed
        if decoder is None and evidence:
            decoder = observed          # a plain reading (a one-count unit, or a caller passing only the credit)
        self.decoder_sum = None if self.decoder_sum is None or decoder is None else self.decoder_sum + abs(decoder)
        self.motor_sum = None if self.motor_sum is None or motor is None else self.motor_sum + abs(motor)
        if not evidence:
            return
        if requested < 5:
            return  # below the counters' resolution: neither progress nor its absence
        self.no_progress = (self.no_progress + 1 if observed < min(5.0, requested * .1) else 0)

    def refusal_classes(self):
        """Why `next_mm` refused (track 1, I3): STALL_MOVES measured no-progress moves are NO_PROGRESS;
        otherwise the command limit or commanded-travel budget ran out, which is BUDGET_EXHAUSTED and
        not contact -- plus NO_PROGRESS only when its last command itself measured no progress."""
        if self.no_progress >= self.STALL_MOVES:
            return frozenset((C.NO_PROGRESS,))
        return frozenset((C.BUDGET_EXHAUSTED,) + ((C.NO_PROGRESS,) if self.no_progress else ()))

    def counts_text(self):
        """RB-34 (M3): what the encoder and the motor each counted, for every no-progress text."""
        encoder = self.decoder_sum if self.decoder_sum is not None else self.observed
        text = "the ACE motor was commanded %g mm and its filament encoder measured %g mm" % (self.commanded, encoder)
        if self.motor_sum is not None:
            text += ", its motor %g mm" % self.motor_sum
        return text

    def refusal(self, source):
        why = ("%d consecutive no-progress moves" % self.no_progress if self.no_progress >= self.STALL_MOVES
               else "catch-up budget exhausted")
        return TypedFailure(self.refusal_classes(),
                            "%s: %s; observed %g / target %g mm, commanded %g mm; "
                            "inspect spool/rewind or filament path; obstruction location not established "
                            "(%s; possible causes: %s)"
                            % (source, why, self.observed, self.target, self.commanded,
                               self.counts_text(), TELEMETRY_CAUSES))


def _who(d, ports):
    """The slot as a person names it (RB-34 L3: labels in user text, never the ace0:N id)."""
    label = getattr(ports, "label", None)
    if label is not None:
        try:
            return str(label())
        except Exception:
            pass
    return "%s:%d" % (d.unit, d.slot)


@dataclass
class EdgeFeedResult:
    ok: bool
    reason: str
    attempts: List["FeedAttempt"]
    contact: bool = False
    travel_mm: float = None
    travel_high_mm: float = None       # RB-34: the larger count's sum (near/eject side); travel_mm is the smaller
    decoder_usable: bool = True        # RB-34 (N4/F2): False when any chunk had no usable encoder count

    @property
    def classes(self):
        """The failure's typed classes (00 §5); empty on success, INTERNAL_ERROR when untyped."""
        if self.ok:
            return frozenset()
        return getattr(self.reason, "classes", None) or frozenset((C.INTERNAL_ERROR,))


@dataclass
class FeedAttempt:
    op_id: str
    length_mm: int
    outcome: str = "uncertain"
    reason: str = "submitted"
    telemetry: object = None

    def status(self):
        row = {"op_id": self.op_id, "length_mm": self.length_mm,
               "outcome": self.outcome, "reason": self.reason,
               "telemetry": self.telemetry}
        return row


@dataclass(frozen=True)
class EdgeFeedPlan:
    op_id: str
    total_mm: int
    tail_mm: int
    chunk_mm: int
    speed_mm_s: Optional[int]
    timeout_s: float
    stop_timeout_s: float
    command_limit: Optional[int] = None


@dataclass(frozen=True)
class EdgeFeedPorts:
    now: Callable[[], float]
    current_unit: Callable[[], object]
    abort_reason: Callable[[], str]
    unit_identity: Callable[[], str]
    configured_identity: Callable[[], object]
    inlet_qualified: Callable[[], bool]
    inlet: Callable[[], Optional[bool]]
    stop_pending: Callable[[], bool]
    measured_travel: Callable[[int, str], tuple]
    observation_record: Callable[[object], object]
    label: Optional[Callable[[], str]] = None      # the slot's label for user text (A1); never the ace0:N id


@dataclass(frozen=True)
class CaptureFeedPlan:
    target_mm: int
    timeout_s: float
    command_timeout_s: float
    stop_timeout_s: float


@dataclass(frozen=True)
class CaptureFeedPorts:
    now: Callable[[], float]
    abort_reason: Callable[[], str]
    unit_identity: Callable[[], str]
    stop_refusal: Callable[[], str]
    measured_travel: Callable[[int, str], tuple]
    label: Optional[Callable[[], str]] = None      # the slot's label for user text (A1); never the ace0:N id


@dataclass(frozen=True)
class CaptureAttempt:
    op_id: str
    requested_mm: int
    motion: object
    stop: object = None
    observed_mm: Optional[float] = None


@dataclass(frozen=True)
class CaptureFeedResult:
    ok: bool
    reason: str
    attempts: tuple


def edge_feed(executor, operation, destination, unit, plan, ports,
              on_attempt=None, on_done=None, on_rejected=None, on_status=None):
    """Caller owns reservations and failure handling; helper owns successful stops.

    on_attempt(sub, mm) runs BEFORE feed and returns an optional accounting token;
    on_done(token) runs after completion AND stop; on_rejected(token) runs only for
    a definite pre-submission refusal. Exceptions retain uncertain attempts.
    Returned attempts expose bounds/reasons; the owning workflow publishes status.
    """
    d = destination
    op = plan.op_id
    operation.track_slot(d.unit, d.slot)
    caps = executor.printer.capabilities().heads[d.head]
    total, tail = plan.total_mm, plan.tail_mm
    attempts = []
    observed_forward = [0.0]       # RB-34: the smaller usable count (lo): progress, far ends
    observed_high = [0.0]          # the larger (hi): near/eject side only
    encoder_motor = [0.0, 0.0]     # the raw encoder and motor sums, for the evidence text (None once missing)
    evidence = [True]              # False once a chunk had no usable encoder count (no filament evidence)

    def fed():
        """What this feed has done so far, for the operator: commanded, and measured when measured."""
        # Commanded counts every command the unit may have accepted (everything but a definite
        # pre-submission rejection); completed counts only finished ones. Unfinished motion is never
        # credited as completed or measured (track 1, 00-evidence 9).
        commanded = sum(a.length_mm for a in attempts if a.outcome != "rejected")
        completed = sum(a.length_mm for a in attempts if a.outcome == "done")
        measured = ""
        if telemetry:
            encoder = encoder_motor[0] if encoder_motor[0] is not None else observed_forward[0]
            measured = ", %.0f mm measured by the ACE encoder" % encoder
            if encoder_motor[1] is not None and abs(encoder_motor[1] - encoder) >= 1:
                measured += " and %.0f mm by its motor" % encoder_motor[1]
        return "%d mm commanded, %d mm completed%s" % (commanded, completed, measured)

    def publish():
        if on_status is not None:
            on_status(attempts)

    def result(ok, reason, contact=False):
        publish()
        return EdgeFeedResult(ok, reason, attempts, contact, observed_forward[0], observed_high[0], evidence[0])

    def fail(classes, reason, contact=False):
        return result(False, TypedFailure(classes, reason), contact)

    whole = lambda value: isinstance(value, int) and not isinstance(value, bool)
    if not whole(total) or total <= 0 or not whole(tail) or tail < 0 or tail >= total:
        return fail({C.INTERNAL_ERROR}, "feed_retry_mm must be zero or a whole number less than feed_to_sensor_mm")
    if not caps.toolhead_sensor:
        return fail({C.INTERNAL_ERROR}, "head %s has no qualified inlet sensor" % d.head)
    usnap = unit.snapshot()
    psnap = executor.printer.snapshot()
    source = next((s for s in usnap.slots if s.index == d.slot), None)
    configured_identity = ports.configured_identity()
    source_identity = source.identity if source is not None else None
    telemetry = measures_travel(unit)
    device_identity = ports.unit_identity()
    deadline = ports.now() + plan.timeout_s

    def guard():
        if ports.abort_reason():
            return TypedFailure({C.OPERATOR_ABORT}, "aborted: " + ports.abort_reason())
        if ports.now() >= deadline:
            return TypedFailure({C.DEADLINE_EXPIRED}, "edge feed absolute deadline expired")
        current = unit.snapshot()
        if ports.current_unit() is not unit or not current.connected or current.session != usnap.session:
            return TypedFailure({C.SESSION_OR_DEVICE_CHANGED}, "unit connection/session changed during edge feed")
        if current.fault:
            return TypedFailure({C.DEVICE_ERROR}, "unit fault: %s (ACE %s reported it during the feed to %s "
                                "after %s; possible causes: %s)"
                                % (current.fault, d.unit, d.head, fed(), DEVICE_ERROR_CAUSES))
        if ports.unit_identity() != device_identity:
            return TypedFailure({C.SESSION_OR_DEVICE_CHANGED}, "device identity changed during edge feed")
        if executor.printer.snapshot().session != psnap.session:
            return TypedFailure({C.SESSION_OR_DEVICE_CHANGED}, "printer session changed during edge feed")
        if not ports.inlet_qualified():
            return TypedFailure({C.SENSOR_UNREADABLE}, "inlet sensor is no longer qualified")
        presence_error = slot_presence_failure(d.unit, d.slot, current.slots)
        if presence_error:
            entry = next((s for s in current.slots if s.index == d.slot), None)
            return presence_error.amended("%s mid-feed after %s (%s); possible causes: %s" % (
                presence_error, fed(), slot_reading(entry),
                SLOT_EMPTY_CAUSES if entry is not None and entry.present is False else SLOT_UNREADABLE_CAUSES))
        slot = next(s for s in current.slots if s.index == d.slot)
        if slot.motion == "error":
            return TypedFailure({C.DEVICE_ERROR}, "source slot reports a motion fault (%s:%d after %s; %s); "
                                "possible causes: %s" % (d.unit, d.slot, fed(), slot_reading(slot),
                                                         DEVICE_ERROR_CAUSES))
        if slot.identity != source_identity or ports.configured_identity() != configured_identity:
            return TypedFailure({C.SESSION_OR_DEVICE_CHANGED}, "source identity changed during edge feed")
        if ports.stop_pending():
            return TypedFailure({C.STOP_UNCONFIRMED}, "unit has an unresolved stop")
        return ""

    def issued(why, *extra):
        """A guard that refused after a feed was submitted: that feed may still be running."""
        return TypedFailure(why.classes | {C.POSSIBLY_EXECUTED} | set(extra), why)

    inlet = ports.inlet

    try:
        why = guard()
        if why:
            return result(False, why)
        first_presence = inlet()
        if first_presence is not False:
            return fail({C.INSPECT if first_presence is True else C.SENSOR_UNREADABLE},
                        "head %s inlet %s with no known filament" %
                          (d.head, "sensor already triggered" if first_presence is True else "reading unavailable"))
        envelopes = [total - tail, tail] if tail else [total]
        # Telemetry is per finite motion, so it cannot prevent an 860mm command grinding for
        # 860mm. Inspect <=50mm at a time instead. Natural completion of a 50mm chunk is NOT
        # exhaustion of the first D18 envelope: spend its entire bounded allowance, then the
        # reserved continuation, never inferring travelled distance from motor completion.
        chunk = int(plan.chunk_mm)
        # The unit's own ceiling bounds every command toward the sensor (the unit contract).
        device_chunk = unit.capabilities().max_feed_chunk_mm
        if device_chunk:
            chunk = min(chunk, int(device_chunk))
        progress = MotionProgress(total, chunk, command_limit=plan.command_limit) if telemetry else None
        def moves():
            if progress is None:
                if not device_chunk:
                    yield from enumerate(envelopes)
                    return
                # Unmeasured: the same envelopes, cut to the unit's ceiling. Completing one says
                # the unit finished it, never how far the filament went.
                yield from enumerate(part for bound in envelopes for part in
                                     ([device_chunk] * (bound // device_chunk)
                                      + ([bound % device_chunk] if bound % device_chunk else [])))
            elif on_attempt is not None:
                # A caller that accounts each attempt owns explicit commanded budgets. Do not
                # silently add catch-up motion to that contract.
                step = min(50, int(device_chunk)) if device_chunk else 50
                lengths = [part for bound in envelopes for part in
                           ([step] * (bound // step) + ([bound % step] if bound % step else []))]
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
            if reading is True and index > 0:
                return result(True, "fresh inlet arrival after confirmed stop")
            if reading is not False:
                return fail({C.INSPECT if reading is True else C.SENSOR_UNREADABLE},
                            "fresh inlet arrival after confirmed stop" if reading is True else "inlet reading unavailable")
            sub = "%s:edge:%d" % (op, index)
            pre = inlet()
            if pre is not False:
                return fail({C.INSPECT if pre is True else C.SENSOR_UNREADABLE}, "inlet %s before chunk %d with no arrival edge; sensor stuck or filament "
                              "already present; inspect the head (head sensor on %s %s after %s; possible causes: "
                              "filament already at the head, or the head sensor)" %
                              ("reads present" if pre is True else "reading unavailable", index, d.head,
                               "reads present" if pre is True else "unreadable", fed()))
            p0, u0 = executor.printer.snapshot(), unit.snapshot()
            waiter = executor.arm(
                lambda e, sub=sub, p0=p0, u0=u0:
                (e.source == "printer" and e.session == psnap.session and e.seq > p0.seq
                 and e.kind == EventKind.SENSOR_CHANGED and e.data.get("head") == d.head
                 and e.data.get("present") is True)
                or (e.source == d.unit and e.session == usnap.session and e.seq > u0.seq
                    and e.op_id == sub and e.kind in (EventKind.MOTION_DONE, EventKind.MOTION_FAULT)),
                deadline - ports.now(), op)
            entry = FeedAttempt(sub, length)
            attempts.append(entry)
            token = None
            try:
                token = on_attempt(sub, length) if on_attempt is not None else None
                if plan.speed_mm_s and accepts_speed(unit):
                    reply = unit.feed(d.slot, length, deadline - ports.now(), sub,
                                      speed_mm_s=int(plan.speed_mm_s))
                else:
                    reply = unit.feed(d.slot, length, deadline - ports.now(), sub)
                if not getattr(reply, "ok", False):
                    waiter.cancel()
                    entry.outcome = "rejected"
                    entry.reason = getattr(reply, "reason", "rejected")
                    if on_rejected is not None:
                        on_rejected(token)
                    return fail({C.NOT_SUBMITTED}, "edge feed rejected: %s" % entry.reason)
                executor.settle(waiter)
            except Exception:
                waiter.cancel()
                entry.reason = "exception during feed submission/wait"
                raise
            why = guard()
            # Preserve the correlated device diagnostic even when its fault has also changed
            # the slot snapshot. Either condition refuses continuation; neither hides the other.
            if waiter.result == "event" and waiter.event.kind == EventKind.MOTION_FAULT:
                fault = str(waiter.event.data.get("reason", waiter.event.kind))
                entry.reason = fault
                kind = waiter.event.data.get("failure_class")
                classes = {C.NOT_SUBMITTED if kind == FailureClass.NOT_SUBMITTED
                           else C.DEVICE_ERROR if kind is None else C.POSSIBLY_EXECUTED}
                if why:
                    classes |= why.classes
                return fail(classes, "edge feed failed: %s%s" % (fault, "; " + why if why else ""))
            if why:
                entry.reason = str(why)
                return result(False, issued(why))
            if waiter.result != "event":
                entry.reason = (str(waiter.event.data.get("reason", waiter.event.kind))
                                if waiter.event else str(waiter.result))
                return fail({C.POSSIBLY_EXECUTED}, "edge feed failed: %s" % entry.reason)
            entry.reason = waiter.event.kind
            if not executor.stop(unit, d.slot, sub + ":stop",
                                 timeout_s=plan.stop_timeout_s).confirmed:
                return fail({C.STOP_UNCONFIRMED, C.POSSIBLY_EXECUTED},
                            "could not confirm edge feed stopped within its deadline")
            why = guard()
            if why:
                return result(False, why)
            entry.outcome = "done"
            if on_done is not None:
                on_done(token)
            if telemetry:
                # Capture every finite chunk, including one that reaches the inlet. Sensor arrival
                # remains authoritative, but the operator still gets the unit's observation.
                decoder, why, seen = ports.measured_travel(usnap.session, sub)
                entry.telemetry = ports.observation_record(seen)
                if not why and decoder < 0:
                    why = "wrong encoder direction (encoder %g mm)" % decoder
                if why:
                    values = telemetry_values(seen) or "no counters reported"
                    entry.reason = ("feed telemetry invalid: %s; operator inspection required (%s, %s; "
                                    "possible causes: %s)" % (why, _who(d, ports), values, TELEMETRY_CAUSES))
                    return fail({C.INSPECT}, entry.reason)
                # RB-34: credit the smaller usable count; a chunk with an unusable encoder count (no filament
                # evidence) is neither progress nor no-progress (F2): the loop ends on its budget, never contact
                counts = move_counts(seen)
                lo = counts.lo if counts is not None else abs(decoder)
                hi = counts.hi if counts is not None else lo
                usable = counts.decoder_usable if counts is not None else True
                dec = counts.decoder if counts is not None and counts.decoder is not None else (decoder if usable else None)
                motor = counts.motor if counts is not None else None
                observed_forward[0] += lo
                observed_high[0] += hi
                encoder_motor[0] = None if encoder_motor[0] is None or dec is None else encoder_motor[0] + abs(dec)
                encoder_motor[1] = None if encoder_motor[1] is None or motor is None else encoder_motor[1] + motor
                if not usable:
                    evidence[0] = False
                progress.record(length, lo, hi, dec, motor, evidence=usable)
            publish()
            reading = inlet()
            if reading is None:
                # I5 (review F8): the chunk's stop is confirmed, so nothing moves while the inlet gets
                # its one bounded re-read; everything the wait yielded across is checked again first.
                executor.settle(executor.arm(lambda _e: False, max(0.0, min(
                    UNREADABLE_SETTLE_S, deadline - ports.now())), sub + ":inlet_reread"))
                why = guard()
                if why:
                    return result(False, why)
                reading = inlet()
            if reading is True:
                # `pre` was False for this chunk, so this is a fresh clear->present edge.
                return result(True, "fresh qualified inlet arrival; feed stopped")
            if reading is not False:
                return fail({C.SENSOR_UNREADABLE}, "inlet reading unavailable after edge feed")
            if waiter.event.kind != EventKind.MOTION_DONE:
                return fail({C.INSPECT}, "inlet edge no longer reads present after stop: head sensor reading "
                            "unstable on %s (arrival edge seen, then clear after the stop, %s; possible "
                            "causes: the filament tip at the switch point, or the head sensor)" % (d.head, fed()))
            if telemetry and progress.no_progress >= progress.STALL_MOVES:
                entry.reason = progress.refusal("%s feed" % _who(d, ports))
                return result(False, entry.reason, contact=True)
        if telemetry and on_attempt is None and not progress.done:
            return result(False, progress.refusal("%s feed" % _who(d, ports)))
        return fail({C.NO_ARRIVAL}, "edge feed ended before the inlet sensor saw filament; distance budget "
                    "exhausted; %s" % no_arrival_text(
                        d.head, observed_forward[0] if telemetry
                        else sum(a.length_mm for a in attempts if a.outcome == "done"), fed()))
    except Exception as exc:
        uncertain = any(a.outcome == "uncertain" for a in attempts)
        return fail({C.INTERNAL_ERROR} | ({C.POSSIBLY_EXECUTED} if uncertain else set()),
                    "edge feed exception: %s" % exc)


def capture_feed(executor, operation, unit, d, sub, plan, ports):
    """Finish one ACE capture target before the paired extruder command is submitted.

    A unit that measures travel carries any shortfall forward in catch-up moves. One that cannot gets a
    single bounded command: its completion says the unit finished the move, never that `mm` of
    filament was delivered (docs/design/2026-09-28-unit-contract.md)."""
    measured = measures_travel(unit)
    mm = plan.target_mm
    progress = MotionProgress(mm, mm) if measured else None
    operation.track_slot(d.unit, d.slot)
    session, identity = unit.snapshot().session, ports.unit_identity()
    deadline = ports.now() + plan.timeout_s
    commands = 0
    attempts = []
    def result(ok, reason):
        return CaptureFeedResult(ok, reason, tuple(attempts))
    while (not progress.done) if measured else commands == 0:
        amount = progress.next_mm() if measured else mm
        if not amount:
            return result(False, progress.refusal("%s capture feed" % _who(d, ports)))
        commands += 1
        snap = unit.snapshot()
        if (ports.abort_reason() or not snap.connected or snap.session != session or snap.fault
                or ports.unit_identity() != identity or ports.stop_refusal()):
            return result(False, "capture aborted or unit/session/stop state changed")
        why = slot_presence_failure(d.unit, d.slot, snap.slots)
        if why:
            return result(False, why)
        left = deadline - ports.now()
        if left <= 0:
            return result(False, "capture absolute deadline expired")
        part = sub if commands == 1 else sub + ":catchup:%d" % commands
        bound = min(left, plan.command_timeout_s)
        motion = executor.motion(
            unit, d.slot, part, lambda token: unit.feed(d.slot, amount, bound, token), left)
        if not motion.ok:
            attempts.append(CaptureAttempt(part, amount, motion))
            return result(False, "ACE capture feed failed: " + str(motion.reason))
        stopped = executor.stop(unit, d.slot, part + ":stop",
                                timeout_s=plan.stop_timeout_s)
        if not stopped.confirmed:
            attempts.append(CaptureAttempt(part, amount, motion, stopped))
            return result(False, "ACE capture stop unconfirmed")
        if not measured:
            attempts.append(CaptureAttempt(part, amount, motion, stopped))
            break
        travel, why, seen = ports.measured_travel(session, part)
        if not why:
            # RB-34 F3: capture is decoder-only (the extruder pulls while the ACE feeds, so the motor count is
            # evidence only); an unusable encoder count is no measurement
            counts = move_counts(seen, decoder_only=True) if seen is not None else None
            if seen is not None and counts is None:
                why = "the encoder count was unusable"
            elif counts is not None:
                travel = counts.decoder
        if not why and travel < 0:
            why = "wrong encoder direction"
        if why:
            attempts.append(CaptureAttempt(part, amount, motion, stopped))
            return result(False, "capture telemetry invalid: " + why)
        attempts.append(CaptureAttempt(part, amount, motion, stopped, travel))
        progress.record(amount, travel)
    return result(True, "")
