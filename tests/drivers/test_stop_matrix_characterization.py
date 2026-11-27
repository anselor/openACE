"""Driver half of the step-4 confirmed-stop characterization matrix."""
import time
from types import SimpleNamespace

import pytest

from openace.interfaces.types import (
    EventKind, STOP_CONFIRMED, STOP_DISCONNECTED, STOP_FAULTED,
)
from tests.drivers.test_ace2_driver import rig  # noqa: F401


def _written_timeout(r, followup):
    assert r.open().ok
    assert r.driver.stop(0, "matrix-stop").ok
    stop, guard = r.driver._stops[0], r.driver._guards[0]
    if followup:
        assert r.run(lambda: guard.required_stops_issued and stop.stop_barrier >= 0)
        handle = r.driver.stop_request_ids["matrix-stop"]
        r.driver._guard_ack(0, stop, guard, SimpleNamespace(
            ok=False, error="timeout", response=None, handle=handle))
    else:
        handle = r.driver.stop_request_ids["matrix-stop"]
        assert r.run(lambda: r.session.delivery_state(handle) == "written")
        guard.created -= 1.0
        stop.stop_barrier = -1
        r.driver._on_stop_ack(0, "matrix-stop", SimpleNamespace(
            ok=False, error="timeout", response=None, handle=handle))
    return stop, guard


def _two_fresh_idle_samples(r, stop):
    barrier = stop.stop_barrier
    r.driver._settle_move(0, barrier + 1)
    time.sleep(.21)
    r.driver._settle_move(0, barrier + 2)


@pytest.mark.parametrize("followup", [False, True], ids=["immediate", "followup"])
def test_written_ack_timeout_remains_pending_until_fresh_idle_evidence(rig, followup):
    r = rig()
    stop, guard = _written_timeout(r, followup)
    assert 0 in r.driver._stops
    assert not [e for e in r.kinds(EventKind.MOTION_FAULT) if e.op_id == "matrix-stop"]
    if not followup:
        assert guard.generation == 1 and guard.required_stops_issued
        assert r.run(lambda: stop.stop_barrier >= 0)
        assert len(r.device.stop_times) == 2
    _two_fresh_idle_samples(r, stop)
    assert r.driver.stop_status(0, "matrix-stop").confirmation == STOP_CONFIRMED


@pytest.mark.parametrize("error,written", [("timeout", False), ("disconnected", True)])
def test_ack_failure_is_terminal_unless_it_is_a_written_timeout(rig, error, written):
    r = rig()
    assert r.open().ok and r.driver.stop(0, "matrix-stop").ok
    stop = r.driver._stops[0]
    handle = r.driver.stop_request_ids["matrix-stop"] if written else 987654321
    r.driver._on_stop_ack(0, "matrix-stop", SimpleNamespace(
        ok=False, error=error, response=None, handle=handle))
    assert r.driver.stop_status(0, "matrix-stop").confirmation == STOP_FAULTED
    assert 0 not in r.driver._stops


def test_motion_after_written_timeout_never_confirms_and_faults_at_deadline(rig):
    r = rig()
    stop, _guard = _written_timeout(r, False)
    assert r.run(lambda: stop.stop_barrier >= 0)
    poll = stop.stop_barrier + 1
    r.driver._apply_status({"slots": [{"index": 0, "slot_status": "feeding"}]}, poll)
    r.driver._settle_move(0, poll)
    stop.deadline = r.driver._now()
    r.driver.poll()
    assert r.driver.stop_status(0, "matrix-stop").confirmation == STOP_FAULTED
    assert not [e for e in r.kinds(EventKind.MOTION_STOPPED) if e.op_id == "matrix-stop"]


def test_disconnect_retains_the_stop_verdict_under_the_session_that_owned_it(rig):
    r = rig()
    assert r.open().ok
    session = r.session.session
    r.device.silent_stops = 4
    assert r.driver.stop(0, "matrix-stop").ok
    r.link.disconnect()
    assert r.run(lambda: r.driver.stop_status(0, "matrix-stop").confirmation
                 == STOP_DISCONNECTED)
    status = r.driver.stop_status(0, "matrix-stop")
    assert status.session == session

