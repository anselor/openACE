"""Step-4 characterization of the execution primitives before extraction.

These tests pin the typed execution contract and its operator-visible reasons.
"""
from dataclasses import replace

import pytest

from openace.interfaces.types import (
    Event, EventKind, OpResult, StopStatus, STOP_CONFIRMED,
    STOP_CONFIRMATION_UNKNOWN, STOP_CONFIRMING, STOP_WRITTEN,
)
from openace.coordinator.scheduler import WaitPurpose


def _open_operation(coord, op_id="characterize"):
    operation = coord.operation_manager.ensure(op_id, "h0", "characterization")
    operation.track_slot("ace0", 0)
    return operation


def test_motion_success_fault_refusal_and_abort_result_contract(rig, monkeypatch):
    coord, unit = rig["coord"], rig["unit"]

    result = coord._motion(unit, 0, "motion:ok", lambda op: unit.feed(0, 5, 2, op), 3)
    assert result.ok and result.event.kind == EventKind.MOTION_DONE

    unit.set_fault(0, "simulated jam")
    result = coord._motion(unit, 0, "motion:fault", lambda op: unit.feed(0, 5, 2, op), 3)
    assert not result.ok and result.reason == "simulated jam"
    unit._faults.clear()

    result = coord._motion(unit, 0, "motion:refused",
                           lambda op: OpResult(False, op, "admission refused"), 3)
    assert not result.ok and result.reason == "admission refused" and not result.issued

    operation = _open_operation(coord, "motion-abort")
    coord.operation_manager.request_abort("operator abort", [operation.op_id])
    issued = []
    result = coord._motion(unit, 0, "motion-abort:feed",
                           lambda op: issued.append(op) or OpResult(True, op), 3)
    assert not result.ok and issued == [] and result.reason == "aborted"


def test_action_success_failure_refusal_and_timeout_result_contract(rig):
    coord, printer = rig["coord"], rig["printer"]
    _open_operation(coord, "action")

    result = coord._action("park", "h0", "action", lambda sub: printer.park("h0", sub))
    assert result.ok and result.reason == ""
    assert result.data["op"] == "park" and result.data["head"] == "h0"

    printer.fail_next("park", reason="park blocked", motion="stopped")
    result = coord._action("park", "h0", "action",
                           lambda sub: printer.park("h0", sub), sub="action:failed")
    assert not result.ok and result.reason == "park blocked" and result.data["motion"] == "stopped"

    result = coord._action("park", "h0", "action",
                           lambda sub: OpResult(False, sub, "target refused"), sub="action:refused")
    assert not result.ok and result.reason == "target refused" and result.data == {}

    result = coord._action("park", "h0", "action",
                           lambda sub: OpResult(True, sub), sub="action:timeout", timeout_s=.1)
    assert not result.ok and result.reason == "timeout" and result.data == {}


def test_printer_event_requires_exact_session_sequence_op_and_post_verify(rig):
    coord, printer, clock = rig["coord"], rig["printer"], rig["clock"]
    _open_operation(coord, "printer-event")
    snap = printer.snapshot()

    def issue(op_id):
        # All three near misses must be ignored.  Only the fourth event is evidence for this request.
        clock.schedule(clock.now() + .01, lambda: coord.on_printer_event(
            Event(EventKind.HEAD_SELECTED, "printer", snap.session + 1, snap.seq + 1, op_id, {})))
        clock.schedule(clock.now() + .02, lambda: coord.on_printer_event(
            Event(EventKind.HEAD_SELECTED, "printer", snap.session, snap.seq, op_id, {})))
        clock.schedule(clock.now() + .03, lambda: coord.on_printer_event(
            Event(EventKind.HEAD_SELECTED, "printer", snap.session, snap.seq + 2, op_id + ":old", {})))
        clock.schedule(clock.now() + .04, lambda: coord.on_printer_event(
            Event(EventKind.HEAD_SELECTED, "printer", snap.session, snap.seq + 3, op_id, {})))
        return OpResult(True, op_id)

    verified = []
    assert coord.motion_executor.printer_event(EventKind.HEAD_SELECTED, "printer-event:select", 1, issue,
                                lambda: verified.append(True) or True, operation_id="printer-event").ok
    assert verified == [True]

    assert not coord.motion_executor.printer_event(EventKind.HEAD_SELECTED, "printer-event:verify", .1,
                                    lambda op: issue(op), lambda: False, operation_id="printer-event").ok


def test_heater_wait_accepts_verified_snapshot_or_correlated_ready_event(rig):
    coord, printer = rig["coord"], rig["printer"]
    _open_operation(coord, "heater")

    printer._temps["h0"][:] = [210.0, 210.0]
    before = len(printer.calls)
    assert coord.motion_executor.heater_ready("h0", 210, "heater:already-ready", coord.config.heat_timeout_s, coord.config.ready_band_c).ok
    assert len(printer.calls) == before

    printer._temps["h0"][:] = [25.0, 0.0]
    assert coord.motion_executor.heater_ready("h0", 210, "heater:event", coord.config.heat_timeout_s, coord.config.ready_band_c).ok
    assert ("set_temp", "h0", "heater:event") in printer.calls
    assert printer.snapshot().temps["h0"] == (210, 210)


def test_stop_immediate_event_and_assist_off_share_confirmation_contract(rig):
    coord, unit = rig["coord"], rig["unit"]
    _open_operation(coord, "stop-now")
    assert coord._confirmed_stop(unit, 0, "stop-now:plain")
    assert coord._confirmed_stop(unit, 0, "stop-now:assist", assist=True)
    assert not coord.stop_pending.get("ace0")
    assert ("stop", 0, "stop-now:plain") in unit.calls
    assert ("assist_off", 0, "stop-now:assist") in unit.calls


def test_stop_confirming_gets_one_extended_wait_and_exact_retained_verdict(rig):
    coord, unit, clock = rig["coord"], rig["unit"], rig["clock"]
    _open_operation(coord, "slow-stop")
    coord.config.stop_confirm_s = .1
    session = unit.snapshot().session
    states = {}

    def stop(slot, op_id):
        states[op_id] = STOP_CONFIRMING
        if not op_id.endswith(":retry"):
            # Later than the first window, inside the one extended window.
            clock.schedule(clock.now() + .2, lambda: states.__setitem__(op_id, STOP_CONFIRMED))
        return OpResult(True, op_id)

    def status(slot, op_id):
        return StopStatus("ace0", session, slot, op_id, STOP_WRITTEN,
                          states.get(op_id, STOP_CONFIRMATION_UNKNOWN))

    unit.stop, unit.stop_status = stop, status
    assert coord._confirmed_stop(unit, 0, "slow-stop:stop")
    assert list(states) == ["slow-stop:stop"]  # confirming was waited on, never replaced


def test_stop_fault_wakes_immediately_then_uses_the_single_fresh_retry(rig):
    coord, unit, clock = rig["coord"], rig["unit"], rig["clock"]
    _open_operation(coord, "fault-stop")
    real_stop = unit.stop
    calls = []

    def stop(slot, op_id):
        calls.append(op_id)
        if len(calls) == 1:
            clock.schedule(clock.now() + .01, lambda: unit._emit(
                EventKind.MOTION_FAULT, op_id,
                {"slot": slot, "reason": "first stop fault", "stop_confirmed": False}))
            return OpResult(True, op_id)
        return real_stop(slot, op_id)

    unit.stop = stop
    assert coord._confirmed_stop(unit, 0, "fault-stop:stop")
    assert calls == ["fault-stop:stop", "fault-stop:stop:retry"]


@pytest.mark.parametrize("mismatch", ["session", "slot", "token", "disconnected"])
def test_stop_retained_verdict_rejects_wrong_correlation_or_dead_session(rig, mismatch):
    coord, unit = rig["coord"], rig["unit"]
    _open_operation(coord, "bad-stop")
    coord.config.stop_confirm_s = .05
    real_snapshot = unit.snapshot
    session = real_snapshot().session
    unit.stop = lambda slot, op: OpResult(True, op)

    def status(slot, op_id):
        return StopStatus("ace0", session + (mismatch == "session"),
                          slot + (mismatch == "slot"),
                          op_id + (":other" if mismatch == "token" else ""),
                          STOP_WRITTEN, STOP_CONFIRMED)

    unit.stop_status = status
    if mismatch == "disconnected":
        unit.snapshot = lambda: replace(real_snapshot(), connected=False)
    assert not coord._confirmed_stop(unit, 0, "bad-stop:stop")
    assert coord.stop_pending.get("ace0")


def test_unconfirmed_stop_retains_exact_operation_lease_and_recovery_obligation(rig):
    coord, unit = rig["coord"], rig["unit"]
    operation = _open_operation(coord, "held-stop")
    coord.config.stop_confirm_s = .05
    unit.stop = lambda slot, op: OpResult(True, op)
    unit.stop_status = lambda slot, op: StopStatus(
        "ace0", unit.snapshot().session, slot, op, STOP_WRITTEN, STOP_CONFIRMATION_UNKNOWN)

    assert not coord._confirmed_stop(unit, 0, "held-stop:stop")
    obligations = {item.op_id: item for item in coord.operation_manager.recovery_obligations()}
    assert obligations[operation.op_id].unresolved_units == ("ace0",)
    assert coord.operation_manager.reservations.holder("unit:ace0") == operation.op_id


def test_stop_wait_is_not_cancelled_by_an_operation_guard(rig):
    coord, unit = rig["coord"], rig["unit"]
    operation = _open_operation(coord, "guarded-stop")
    operation.set_guard(lambda: "route changed")
    purposes = []
    real_arm = coord._arm

    def arm(*args, **kwargs):
        purposes.append(kwargs.get("purpose", WaitPurpose.NORMAL))
        return real_arm(*args, **kwargs)

    coord._arm = arm
    assert coord._confirmed_stop(unit, 0, "guarded-stop:stop")
    assert purposes and set(purposes) == {WaitPurpose.STOP}
