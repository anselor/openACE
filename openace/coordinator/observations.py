"""What the units observed of the core's own moves (docs/design/2026-09-28-unit-contract.md).

Every completion a unit emits carries an `Observation` of the motion it ended, attributed to that
motion's operation. The core keeps the recent ones by (unit, session, op_id) and asks for the one it
needs by name, so a reading can never be credited to another move. Whether a reading is trustworthy is
the unit's verdict (`OBS_MEASURED`); the core adds only its own workflow bounds.
"""
import logging
import math
from collections import OrderedDict

from ..interfaces.types import EventKind, Observation, OBS_MEASURED

KEEP = 256      # far more moves than any one operation waits on at once
RATIO_REPORT_BAND = 0.10          # RB-34 §4: an encoder/motor ratio outside 1 +- this is reported (evidence only)
RATIO_REPORT_MIN_MM = 50.0        # ... on a move of at least this length


class ObservationMixin:
    def _init_observations(self):
        self._observations = OrderedDict()

    def _record_observation(self, ev) -> None:
        observation = ev.data.get("observation") if isinstance(ev.data, dict) else None
        if not isinstance(observation, Observation):
            return
        # Only a unit's own completion may file evidence, and only under its own name and session.
        if (ev.kind not in (EventKind.MOTION_DONE, EventKind.MOTION_STOPPED)
                or observation.unit != ev.source or observation.session != ev.session):
            return
        key = (observation.unit, observation.session, observation.op_id)
        self._observations.pop(key, None)
        self._observations[key] = observation
        while len(self._observations) > KEEP:
            self._observations.popitem(last=False)
        try:
            self._note_counts(observation)
        except Exception:
            logging.exception("openace: the count comparison of %s could not be reported", observation.op_id)

    def _note_counts(self, observation) -> None:
        """RB-34 §4: a measured move whose encoder and motor counts disagree by more than the report band is
        reported once per slot, direction and operation: evidence only (no verdict, no pause). Both counts
        are in the line, and which one was credited."""
        counts = move_counts(observation)
        if counts is None or counts.decoder is None or counts.motor is None:
            return
        decoder, motor = abs(counts.decoder), counts.motor
        if decoder <= 0 or motor <= 0 or max(decoder, motor) < RATIO_REPORT_MIN_MM:
            return
        ratio = decoder / motor
        if abs(ratio - 1.0) <= RATIO_REPORT_BAND:
            return
        direction = "reverse" if counts.decoder < 0 else "forward"
        manager = getattr(self, "operation_manager", None)
        owner = None
        if manager is not None:
            try:
                owner = manager.owner_for_scope(observation.op_id)
            except Exception:
                owner = None
        seen = self.__dict__.setdefault("_counts_reported", OrderedDict())
        mark = (owner or observation.op_id, observation.unit, observation.slot, direction)
        if mark in seen:
            return
        seen[mark] = True
        while len(seen) > KEEP:
            seen.popitem(last=False)
        commanded = getattr(observation, "commanded_mm", None)
        asked = (", commanded %.0f mm" % commanded) if isinstance(commanded, (int, float)) and \
            not isinstance(commanded, bool) and math.isfinite(commanded) else ""
        logging.info("openace: %s: %s encoder %.1f mm against motor %.1f mm (ratio %.2f)%s; credited by the smaller "
                     "count (%.1f mm); reported, not acted on", self._count_label(observation.unit, observation.slot),
                     direction, decoder, motor, ratio, asked, counts.lo)

    def _count_label(self, unit_id, slot) -> str:
        head = (getattr(getattr(self, "topology", None), "wiring", None) or {}).get((unit_id, slot))
        label = getattr(self, "_label", None)
        if label is not None:
            try:
                from ..model.topology import Destination
                return label(Destination(head, unit_id, slot))
            except Exception:
                pass
        return "%s:%d" % (unit_id, slot)

    def _observation(self, unit_id, session, op_id):
        return self._observations.get((unit_id, session, op_id))

    def _measured_travel(self, unit_id, session, op_id, decoder_only=False):
        """(travel_mm, why, observation): travel only when the unit measured THIS move. RB-34: the travel is
        the smaller usable count (`Observation.travel_mm`); `move_counts` gives both. `decoder_only` (capture:
        the extruder pulls while the ACE feeds, so the motor is evidence only) answers the decoder, and no
        travel when the decoder was unusable."""
        observation = self._observation(unit_id, session, op_id)
        if observation is None:
            return None, "no observation of this move", None
        if observation.status != OBS_MEASURED or observation.travel_mm is None:
            return None, "travel %s: %s" % (observation.status, observation.reason or "no reason given"), observation
        travel = observation.travel_mm
        if isinstance(travel, bool) or not isinstance(travel, (int, float)) or not math.isfinite(travel):
            return None, "travel measured but not a finite number: %r" % (travel,), observation
        if decoder_only:
            if "decoder" in (observation.unusable_counts or ()):
                return None, "travel measured but the encoder count was unusable", observation
            if _number(observation.decoder_mm) is not None:
                return float(observation.decoder_mm), "", observation
        return observation.travel_mm, "", observation

    @staticmethod
    def _observation_record(observation):
        """Plain data for results, status and the worksheet."""
        if observation is None:
            return None
        return {"unit": observation.unit, "session": observation.session, "op_id": observation.op_id,
                "status": observation.status, "travel_mm": observation.travel_mm,
                "reason": observation.reason, "detail": dict(observation.detail)}

    @staticmethod
    def _unit_identity(unit) -> str:
        """The stable key of the physical unit, or "" when the unit does not report one."""
        device = unit.snapshot().device
        return device.key if device is not None else ""


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


class MoveCounts(tuple):
    """RB-34 (lo, hi, decoder, motor, decoder_usable) of one measured move, as magnitudes (decoder signed).

    `lo` is the smaller usable count: the credit for progress, hub clearance and far-out ends. `hi` is the larger
    (with the unit's MOTION_DONE guard): near-rest ends and eject bounds only. `decoder_usable` False is a move
    with no filament evidence (a torn encoder count): `lo` 0, never contact or no-progress on a forward move."""
    __slots__ = ()

    def __new__(cls, lo, hi, decoder, motor, decoder_usable):
        return tuple.__new__(cls, (lo, hi, decoder, motor, decoder_usable))

    lo = property(lambda self: self[0])
    hi = property(lambda self: self[1])
    decoder = property(lambda self: self[2])
    motor = property(lambda self: self[3])
    decoder_usable = property(lambda self: self[4])


def move_counts(observation, decoder_only=False):
    """MoveCounts of a measured `observation`, or None when it measured nothing. A one-count unit gives
    lo = hi = |travel|."""
    if observation is None or getattr(observation, "status", None) != OBS_MEASURED:
        return None
    travel = _number(observation.travel_mm)
    if travel is None:
        return None
    decoder = _number(getattr(observation, "decoder_mm", None))
    motor = _number(getattr(observation, "motor_mm", None))
    usable = "decoder" not in (getattr(observation, "unusable_counts", None) or ())
    if decoder_only:
        if not usable:
            return None
        value = abs(decoder) if decoder is not None else abs(travel)
        return MoveCounts(value, value, decoder if decoder is not None else travel, motor, True)
    lo = abs(travel)
    high = _number(getattr(observation, "high_mm", None))
    hi = max(lo, abs(high)) if high is not None else lo
    return MoveCounts(lo, hi, decoder if decoder is not None else (travel if usable else None), motor, usable)
