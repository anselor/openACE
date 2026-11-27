"""What the units observed of the core's own moves (docs/design/2026-09-28-unit-contract.md).

Every completion a unit emits carries an `Observation` of the motion it ended, attributed to that
motion's operation. The core keeps the recent ones by (unit, session, op_id) and asks for the one it
needs by name, so a reading can never be credited to another move. Whether a reading is trustworthy is
the unit's verdict (`OBS_MEASURED`); the core adds only its own workflow bounds.
"""
import math
from collections import OrderedDict

from ..interfaces.types import EventKind, Observation, OBS_MEASURED

KEEP = 256      # far more moves than any one operation waits on at once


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

    def _observation(self, unit_id, session, op_id):
        return self._observations.get((unit_id, session, op_id))

    def _measured_travel(self, unit_id, session, op_id):
        """(travel_mm, why, observation): travel only when the unit measured THIS move."""
        observation = self._observation(unit_id, session, op_id)
        if observation is None:
            return None, "no observation of this move", None
        if observation.status != OBS_MEASURED or observation.travel_mm is None:
            return None, "travel %s: %s" % (observation.status, observation.reason or "no reason given"), observation
        travel = observation.travel_mm
        if isinstance(travel, bool) or not isinstance(travel, (int, float)) or not math.isfinite(travel):
            return None, "travel measured but not a finite number: %r" % (travel,), observation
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
