"""Step-4 stage-2 typed execution contract."""
import pytest

from openace.coordinator.motion_executor import ActionResult, MotionResult
from openace.interfaces.types import EventKind, OpResult
from openace.interfaces.types import (STOP_CONFIRMING, STOP_FAULTED, STOP_WRITTEN,
                                     StopStatus)


def _operation(coord, op_id):
    return coord.operation_manager.open(op_id, "h0", "executor-test", ["head:h0"])


def test_motion_result_carries_exact_event_observation_and_immutable_evidence(rig):
    coord, unit = rig["coord"], rig["unit"]
    _operation(coord, "executor-motion")
    result = coord.motion_executor.motion(
        unit, 0, "executor-motion:feed", lambda token: unit.feed(0, 5, 2, token), 3)
    assert isinstance(result, MotionResult) and result.ok and result.issued
    assert result.reason == "" and result.event.kind == EventKind.MOTION_DONE
    assert result.evidence.kind == "event"
    assert result.evidence.submission_id == "executor-motion:feed"
    assert result.observation is not None and result.observation.op_id == "executor-motion:feed"
    with pytest.raises(TypeError):
        result.evidence.detail["changed"] = True


def test_motion_result_distinguishes_refusal_from_an_issued_fault(rig):
    coord, unit = rig["coord"], rig["unit"]
    _operation(coord, "executor-refusal")
    refused = coord.motion_executor.motion(
        unit, 0, "executor-refusal:feed", lambda token: OpResult(False, token, "no"), 3)
    assert not refused.ok and not refused.issued
    assert refused.reason == "no" and refused.evidence.kind == "refusal"

    unit.set_fault(0, "jam")
    fault = coord.motion_executor.motion(
        unit, 0, "executor-refusal:fault", lambda token: unit.feed(0, 5, 2, token), 3)
    assert not fault.ok and fault.issued
    assert fault.reason == "jam" and fault.event.kind == EventKind.MOTION_FAULT


@pytest.mark.parametrize("change,kind", [("disconnect", "disconnect"),
                                          ("session", "session_changed")])
def test_motion_result_preserves_connection_safety_evidence(rig, change, kind):
    coord, unit = rig["coord"], rig["unit"]
    _operation(coord, "executor-connection")
    # Suppress the completion so correlation ends through the connection evidence.
    unit.feed = lambda slot, mm, timeout, token: (
        setattr(unit, "_connected", False) or OpResult(True, token)) if change == "disconnect" else (
        setattr(unit, "_session", unit._session + 1) or OpResult(True, token))
    result = coord.motion_executor.motion(unit, 0, "executor-connection:feed",
                                          lambda token: unit.feed(0, 5, 2, token), .01)
    assert not result.ok and result.issued and result.evidence.kind == kind


def test_action_result_carries_frozen_event_data_and_refusal(rig):
    coord, printer = rig["coord"], rig["printer"]
    _operation(coord, "executor-action")
    result = coord.motion_executor.action(
        "park", "h0", "executor-action", lambda token: printer.park("h0", token))
    assert isinstance(result, ActionResult) and result.ok and result.issued
    assert result.data["op"] == "park" and result.evidence.kind == "event"
    with pytest.raises(TypeError):
        result.data["op"] = "changed"

    refused = coord.motion_executor.action(
        "park", "h0", "executor-action", lambda token: OpResult(False, token, "blocked"),
        submission_id="executor-action:refused")
    assert not refused.ok and not refused.issued and refused.reason == "blocked"


def test_heater_result_names_verified_snapshot_without_issuing(rig):
    coord, printer = rig["coord"], rig["printer"]
    _operation(coord, "executor-heater")
    printer._temps["h0"][:] = [210.0, 210.0]
    before = list(printer.calls)
    result = coord.motion_executor.heater_ready("h0", 210, "executor-heater:ready")
    assert result.ok and not result.issued
    assert result.evidence.kind == "verified_snapshot"
    assert printer.calls == before


def test_terminal_ticket_gets_exactly_one_fresh_retry(rig):
    coord, unit = rig["coord"], rig["unit"]
    calls = []
    real = unit.stop
    def stop(slot, token):
        calls.append(token)
        if len(calls) == 1:
            return OpResult(True, token)
        return real(slot, token)
    unit.stop = stop
    ticket = coord.motion_executor.begin_stop(unit, 0, "ticket-stop", timeout_s=.01)
    result = coord.motion_executor.finish_stop(ticket, timeout_s=.01)
    assert result.confirmed and result.attempts == 2
    assert calls == ["ticket-stop", "ticket-stop:retry"]


@pytest.mark.parametrize("mode", ["fault", "window_end"])
def test_confirming_ticket_gets_one_fresh_retry_after_extended_window(rig, mode):
    coord, unit, clock = rig["coord"], rig["unit"], rig["clock"]
    coord.config.stop_confirm_s = .01
    session, calls, states = unit.snapshot().session, [], {}
    real = unit.stop
    def stop(slot, token):
        calls.append(token)
        if token.endswith(":retry"):
            return real(slot, token)
        states[token] = STOP_CONFIRMING
        if mode == "fault":
            def fault():
                states[token] = STOP_FAULTED
                unit._emit(EventKind.MOTION_FAULT, token,
                           {"slot": slot, "reason": "confirmation bound expired",
                            "stop_confirmed": False})
            clock.schedule(clock.now() + 1, fault)
        return OpResult(True, token)
    original = unit.stop_status
    def status(slot, token):
        if token in states:
            return StopStatus(unit.unit_id, session, slot, token,
                              STOP_WRITTEN, states[token], {})
        return original(slot, token)
    unit.stop, unit.stop_status = stop, status
    assert coord._confirmed_stop(unit, 0, "x-stop")
    assert calls == ["x-stop", "x-stop:retry"]


def test_retry_is_not_sent_after_disconnect_or_session_change(rig):
    coord, unit = rig["coord"], rig["unit"]
    calls = []
    def stop(slot, token):
        calls.append(token)
        unit.disconnect()
        return OpResult(True, token)
    unit.stop = stop
    ticket = coord.motion_executor.begin_stop(unit, 0, "disconnect-stop", timeout_s=.01)
    result = coord.motion_executor.finish_stop(ticket, timeout_s=.01)
    assert not result.confirmed and calls == ["disconnect-stop"]


def test_owned_stop_slots_excuse_only_this_operations_in_flight_stops(rig):
    """R2 (track 1 re-review): a driver obligation is excused only by a stop the asking operation has in
    flight -- issued under its scope, not yet finished, and still `confirming` at the driver. Another
    operation's stop, a finished or cancelled ticket, and an obligation with no ticket are not."""
    coord, unit = rig["coord"], rig["unit"]
    session, confirming = unit.snapshot().session, set()
    unit.stop = lambda slot, token: (confirming.add(token), OpResult(True, token))[1]
    original = unit.stop_status
    def status(slot, token):
        if token in confirming:
            return StopStatus(unit.unit_id, session, slot, token, STOP_WRITTEN, STOP_CONFIRMING, {})
        return original(slot, token)
    unit.stop_status = status
    ex = coord.motion_executor
    own = ex.begin_stop(unit, 0, "select-7:rollback:edge-stop")
    other = ex.begin_stop(unit, 1, "select-70:edge-stop")
    assert ex.owned_stop_slots(unit, "select-7") == {0}
    assert ex.owned_stop_slots(unit, "select-70") == {1}
    confirming.discard("select-7:rollback:edge-stop")     # the driver no longer owns it as confirming
    assert ex.owned_stop_slots(unit, "select-7") == set()
    confirming.add("select-7:rollback:edge-stop")
    ex.cancel_stop(own)                                  # an abandoned ticket explains nothing
    assert ex.owned_stop_slots(unit, "select-7") == set()
    ex.cancel_stop(other)
    assert ex.owned_stop_slots(unit, "select-70") == set()
