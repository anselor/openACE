"""The stop-strategy table, independently of the generation-inheritance refactor that follows."""
from types import SimpleNamespace

from openace.drivers.stop_engine import DelayedDuplicateStops, QuietStops
from openace.interfaces.types import (STOP_CONFIRMED, STOP_DISCONNECTED,
                                      STOP_FAULTED, STOP_NOT_ADMITTED, STOP_QUEUED,
                                      STOP_SUPERSEDED, STOP_WRITTEN)
from openace.transport.session import Result
from tests.drivers.test_ace1_driver import rig as ace1_rig  # noqa: F401
from tests.drivers.test_ace2_driver import rig as ace2_rig  # noqa: F401


def test_prepare_and_submission_are_generation_strategy(ace1_rig, ace2_rig):
    one, two = ace1_rig(), ace2_rig()
    assert one.open().ok and two.open().ok
    assert isinstance(one.driver._stop_strategy, QuietStops)
    assert isinstance(two.driver._stop_strategy, DelayedDuplicateStops)
    assert one.driver.stop(0, "one").ok and two.driver.stop(0, "two").ok
    assert one.driver._guards[0].required_stops_issued
    assert "immediate_handle" not in one.driver._stop_diagnostics[0]
    assert not two.driver._guards[0].required_stops_issued
    assert two.driver._stop_diagnostics[0]["immediate_handle"]


def test_send_refusal_and_ack_failure_are_terminal_for_both_strategies(ace1_rig, ace2_rig):
    for made in (ace1_rig(), ace2_rig()):
        assert made.open().ok
        real = made.session.send
        made.session.send = lambda method, *a, **kw: (SimpleNamespace(ok=False, error="queue full")
                                                       if method == "stop_feed_filament"
                                                       else real(method, *a, **kw))
        assert not made.driver.stop(0, "refused").ok
        status = made.driver.stop_status(0, "refused")
        assert (status.delivery, status.confirmation) == (STOP_NOT_ADMITTED, STOP_FAULTED)

    one = ace1_rig()
    assert one.open().ok and one.driver.stop(0, "ack-failed").ok
    stop = one.driver._stops[0]
    one.driver._stop_ack_for(0, stop, Result(
        "ace1", one.session.session, 0, "stop_feed_filament", "ack-failed",
        error="timeout", handle=one.driver.stop_request_ids["ack-failed"]))
    assert one.driver.stop_status(0, "ack-failed").confirmation == STOP_FAULTED


def test_delayed_strategy_sends_and_aggregates_duplicate_before_confirmation(ace2_rig):
    made = ace2_rig()
    assert made.open().ok
    issued = made.driver.begin_emergency_stops([0])
    op_id = issued[0]
    assert made.driver.stop_status(0, op_id).delivery == STOP_QUEUED
    assert made.run(lambda: made.driver.stop_status(0, op_id).confirmation == STOP_CONFIRMED)
    assert made.driver.stop_status(0, op_id).delivery == STOP_WRITTEN
    assert len(made.driver._stop_handles[op_id]) == 2


def test_only_delayed_strategy_tolerates_a_written_timeout(ace2_rig):
    from tests.drivers.test_stop_race import _immediate_timed_out

    made = ace2_rig()
    _immediate_timed_out(made)
    guard = made.driver._guards[0]
    assert guard.required_stops_issued and guard.generation == 1
    assert made.run(lambda: made.driver.stop_status(0, "s").confirmation == STOP_CONFIRMED)


def test_supersede_disconnect_expiry_and_retained_status_are_engine_transitions(ace2_rig):
    superseded = ace2_rig()
    assert superseded.open().ok
    superseded.device.silent_stops = 4
    assert superseded.driver.stop(0, "first").ok
    assert superseded.driver.stop(0, "second").ok
    assert superseded.driver.stop_status(0, "first").confirmation == STOP_SUPERSEDED

    disconnected = ace2_rig()
    assert disconnected.open().ok
    disconnected.device.silent_stops = 4
    assert disconnected.driver.stop(0, "lost").ok
    disconnected.link.disconnect()
    assert disconnected.run(lambda: disconnected.driver.stop_status(0, "lost").confirmation
                            == STOP_DISCONNECTED)

    expired = ace2_rig()
    assert expired.open().ok
    expired.device.silent_stops = 4
    assert expired.driver.stop(0, "expired").ok
    expired.driver._stops[0].deadline = expired.driver._now() - 1
    expired.driver._expire_moves()
    assert expired.driver.stop_status(0, "expired").confirmation == STOP_FAULTED
