import json

import pytest

from openace.interfaces.filament_unit import FilamentUnit
from openace.interfaces.types import (
    AssistCaps, OBS_MEASURED, OBS_UNMEASURED, ParkCaps, SpeedCaps,
    POSITION_PARKED,
    STOP_CONFIRMED, STOP_CONFIRMATION_UNKNOWN, STOP_DELIVERY_UNKNOWN,
    STOP_STATUS_RETAIN_S, STOP_WRITTEN, UNSUPPORTED, UnitCapabilities,
)
from openace.model.loaded import FilamentIdentity

from .clock import FakeClock
from .unit_sim import UnitSim


def caps(**changes):
    values = dict(rfid=False, dryer=False, max_feed_mm=1500,
                  max_feed_s=60.0, concurrent_slots=False,
                  stop_survives_disconnect=False,
                  slots=2, assist=AssistCaps(), speeds=None, park=ParkCaps())
    values.update(changes)
    return UnitCapabilities(**values)


def inserted(unit):
    unit.insert(0, FilamentIdentity("PLA", "#112233", 220, 60))
    return unit


def completion(unit, clock, move):
    events = []
    unit.subscribe(events.append)
    assert move().ok
    clock.advance(10)
    return events[-1]


@pytest.mark.parametrize("measures,status,travel", [
    (True, OBS_MEASURED, 25.0),
    (False, OBS_UNMEASURED, None),
])
def test_motion_completion_carries_correlated_observation(measures, status, travel):
    clock = FakeClock()
    unit = inserted(UnitSim("sim0", clock, caps(), measures_travel=measures))
    event = completion(unit, clock, lambda: unit.feed(0, 25, 5, "feed-1"))

    observation = event.data["observation"]
    assert (observation.unit, observation.session, observation.slot, observation.op_id) == (
        "sim0", 1, 0, "feed-1")
    assert observation.status == status
    assert observation.travel_mm == travel
    assert unit.capabilities().measures_travel is measures


def test_retract_observation_is_negative_and_speed_support_is_declared():
    clock = FakeClock()
    unit = inserted(UnitSim("sim0", clock, caps(speeds=SpeedCaps(2, 80, 40)),
                            measures_travel=True))
    event = completion(unit, clock, lambda: unit.retract(0, 18, 5, "back", speed_mm_s=20))
    assert event.data["observation"].travel_mm == -18.0
    assert unit.feed(0, 5, 1, "slow", speed_mm_s=1).reason == "range"

    unsupported = inserted(UnitSim("sim1", FakeClock(), caps()))
    assert unsupported.feed(0, 5, 1, "speed", speed_mm_s=20).reason == UNSUPPORTED


def test_stop_observation_names_the_motion_and_stop_status_expires():
    clock = FakeClock()
    unit = inserted(UnitSim("sim0", clock, caps(), measures_travel=True))
    events = []
    unit.subscribe(events.append)
    assert unit.feed(0, 100, 10, "motion").ok
    assert unit.stop(0, "stop-motion").ok

    event = events[-1]
    assert event.op_id == "stop-motion"
    assert event.data["stop_op_id"] == "stop-motion"
    assert event.data["observation"].op_id == "motion"
    status = unit.stop_status(0, "stop-motion")
    assert status.delivery == STOP_WRITTEN and status.confirmation == STOP_CONFIRMED

    clock.advance(STOP_STATUS_RETAIN_S + .01)
    expired = unit.stop_status(0, "stop-motion")
    assert expired.delivery == STOP_DELIVERY_UNKNOWN
    assert expired.confirmation == STOP_CONFIRMATION_UNKNOWN


def test_stop_status_never_crosses_a_session():
    clock = FakeClock()
    unit = inserted(UnitSim("sim0", clock, caps()))
    assert unit.stop(0, "old-stop").ok
    assert unit.stop_status(0, "old-stop").confirmation == STOP_CONFIRMED
    unit.disconnect()
    unit.reconnect()
    stale = unit.stop_status(0, "old-stop")
    assert stale.session == 2
    assert stale.confirmation == STOP_CONFIRMATION_UNKNOWN


def test_emergency_stop_submission_is_immediate_and_queryable():
    clock = FakeClock()
    unit = inserted(UnitSim("sim0", clock, caps()))
    started = clock.now()
    operations = unit.begin_emergency_stops([0, 1])

    assert clock.now() == started
    assert set(operations) == {0, 1}
    assert all(unit.stop_status(slot, op).delivery == STOP_WRITTEN
               for slot, op in operations.items())


def test_capability_gated_methods_exist_and_refuse_when_unsupported():
    unit = UnitSim("sim0", FakeClock(), caps())
    assert unit.recover_error(0, "recover").reason == UNSUPPORTED
    assert unit.unload_to_park(0, "park").reason == UNSUPPORTED

    # The simulator exposes every member of the structural protocol even when a capability is absent.
    for name in FilamentUnit.__dict__:
        if not name.startswith("_"):
            assert hasattr(unit, name), name
    json.dumps(unit.diagnostics())


def test_declared_error_recovery_and_native_park_are_implemented():
    unit = inserted(UnitSim("sim0", FakeClock(),
                            caps(recovers_errors=True,
                                 park=ParkCaps(native_unload=True, reports_parked=True))))
    unit.set_fault(0, "jam")
    assert unit.recover_error(0, "recover").ok
    assert unit.unload_to_park(0, "park").ok
    assert unit.snapshot().slots[0].position == POSITION_PARKED


def test_assist_stop_observation_is_attributed_to_original_assist():
    unit = inserted(UnitSim("sim0", FakeClock(), caps(), measures_travel=False))
    events = []
    unit.subscribe(events.append)
    assert unit.assist(0, True, "assist", purpose="regulated_pull").ok
    assert unit.assist(0, False, "assist-stop").ok

    event = events[-1]
    assert event.op_id == "assist-stop"
    assert event.data["stop_op_id"] == "assist-stop"
    observation = event.data["observation"]
    assert observation.op_id == "assist"
    assert observation.status == OBS_UNMEASURED and observation.travel_mm is None
