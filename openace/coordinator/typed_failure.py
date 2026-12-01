"""Typed failure outcomes (recovery tracks 00-evidence.md §5), shared by the unload and load paths.

A failed step returns its operator reason text carrying the SET of classes that apply. Retry and
continuation decisions read `classes` only, never the text (track 1, I3)."""
from ..interfaces.types import FailureClass, slot_presence_refusal


class OutcomeClass:
    """Failure classes (00-evidence.md §5), plus the local stop conditions §5 leaves to the workflow."""
    OPERATOR_ABORT = "operator_abort"
    STOP_UNCONFIRMED = "stop_unconfirmed"
    SESSION_OR_DEVICE_CHANGED = "session_or_device_changed"
    POSSIBLY_EXECUTED = FailureClass.POSSIBLY_EXECUTED
    SENSOR_UNREADABLE = "sensor_unreadable"
    DEVICE_ERROR = "device_error"
    TARGET_ACTION_FAILED = "target_action_failed"
    INTERNAL_ERROR = "internal_error"
    NOT_SUBMITTED = FailureClass.NOT_SUBMITTED
    # Measured: the unit's own telemetry showed (almost) no travel for the command(s).
    NO_PROGRESS = "no_progress"
    # The envelope was fed and the inlet never tripped.
    NO_ARRIVAL = "no_arrival"
    # Evidence contradicts the recipe (stuck inlet, inlet back after clearing, slot empty): the
    # operator has to look before anything moves.
    INSPECT = "operator_inspection"
    # RB-28 P2: the pull-back ended with the head sensor still reading filament -- a broken strand, a
    # runout tail or a replaced unit's old filament that no slot pulls back. The runout purge handles
    # it; it is never a question.
    RETAINED = "filament_retained"
    # A time/command budget is spent; §1.6: positive progress never overrides that. A command limit
    # or command budget running out is NOT physical contact: the commands it did issue moved.
    BUDGET_EXHAUSTED = "budget_exhausted"
    # An absolute host deadline expired with the motion still unfinished.
    DEADLINE_EXPIRED = "deadline_expired"


C = OutcomeClass

# A measured feed that simply did not get there: the filament stopped (NO_PROGRESS), its command
# allowance ran out (BUDGET_EXHAUSTED) or its envelope ended (NO_ARRIVAL). Every other class is a
# failure of the machinery or of the evidence and ends the load.
FEED_SHORTFALL = frozenset((C.NO_PROGRESS, C.BUDGET_EXHAUSTED, C.NO_ARRIVAL))


class TypedFailure(str):
    """A failed step: the operator's reason text plus the SET of classes that apply. A plain string
    is never trusted for a decision (`classes_of` reads it as an internal error)."""
    def __new__(cls, classes, reason, detail=None):
        classes = frozenset(classes)
        self = str.__new__(cls, reason or ",".join(sorted(classes)) or "failed")
        self.classes = classes
        self.detail = dict(detail or {})
        return self

    def __reduce__(self):
        return (type(self), (self.classes, str(self), self.detail))

    def eligible(self, allowed):
        """True when every class is in `allowed` (00 §5: every blocking condition applies)."""
        return bool(self.classes) and self.classes <= frozenset(allowed)

    def amended(self, reason, *extra):
        return type(self)(self.classes | set(extra), reason, self.detail)


def classes_of(reason):
    """The class set of a step's reason: empty for success, INTERNAL_ERROR for an untyped failure."""
    if not reason:
        return frozenset()
    return getattr(reason, "classes", None) or frozenset((C.INTERNAL_ERROR,))


def typed(reason, *classes):
    """`reason` as a TypedFailure: a typed one keeps its classes (plus `classes`), a plain one gets
    `classes` (INTERNAL_ERROR when none are given). Empty stays empty."""
    if not reason:
        return reason
    if isinstance(reason, TypedFailure):
        return reason.amended(str(reason), *classes) if classes else reason
    return TypedFailure(set(classes) or {C.INTERNAL_ERROR}, reason)


def shortfall(classes):
    """The outcome is only a measured shortfall (see FEED_SHORTFALL)."""
    return bool(classes) and frozenset(classes) <= FEED_SHORTFALL


def slot_presence_failure(unit, slot, slots):
    """`slot_presence_refusal` typed from the snapshot itself: empty -> INSPECT, unknown -> unreadable."""
    why = slot_presence_refusal(unit, slot, slots)
    if not why:
        return ""
    entry = next((s for s in slots if s.index == slot), None)
    return TypedFailure({C.INSPECT if entry is not None and entry.present is False else C.SENSOR_UNREADABLE}, why)


# Operator (2026-10-04, 00-evidence.md §9): an anomalous reading is reported, never diagnosed. The
# message states what was observed (commanded and measured travel, the readings) and the possible
# causes, naming every sensor or counter that could be at fault. Only the text: the classes decide.
SLOT_EMPTY_CAUSES = "spool removed, filament end, or the ACE slot sensor"
SLOT_UNREADABLE_CAUSES = "the ACE status link, or the ACE slot sensor"
TELEMETRY_CAUSES = ("slipping or blocked filament, a reading attributed to the wrong move, or the ACE motor "
                    "or filament-encoder counters")
DEVICE_ERROR_CAUSES = "a jam or motor fault inside the ACE, or an ACE sensor"


def no_arrival_text(head, fed_mm, detail=""):
    """The full arrival envelope was fed with no resistance and the head sensor never tripped."""
    return ("filament did not reach the head sensor on %s after %.0f mm without resistance%s: check the "
            "route/tube or the head sensor" % (head, fed_mm, " (%s)" % detail if detail else ""))


def telemetry_values(observation):
    """The raw counters of one move's telemetry, from an Observation, its record dict or a capture
    record: "commanded 50 mm, ACE motor 49 mm (605 steps), encoder -1 mm"; "" when none are known."""
    if observation is None:
        return ""
    detail = observation if isinstance(observation, dict) else getattr(observation, "detail", None) or {}
    if isinstance(detail.get("detail"), dict):
        detail = detail["detail"]
    parts = []
    if detail.get("requested_mm") is not None:
        parts.append("commanded %s mm" % detail["requested_mm"])
    if detail.get("motor_length_mm") is not None:
        parts.append("ACE motor %s mm%s" % (detail["motor_length_mm"],
                                           " (%s steps)" % detail["motor_steps"]
                                           if detail.get("motor_steps") is not None else ""))
    if detail.get("decoder_mm") is not None:
        parts.append("encoder %s mm" % detail["decoder_mm"])
    return ", ".join(parts)


def slot_reading(entry):
    """The raw slot fields behind a presence verdict, for the operator."""
    if entry is None:
        return "slot not reported"
    return "present=%r, filament state %r/%r, motion %r" % (
        entry.present, entry.filament_state, entry.filament_word, entry.motion)
