"""Regressions found by the independent review of architecture step 3."""
import pytest

from openace.coordinator.operations import Abort, Commit, OperationManager
from openace.interfaces.types import ASSIST_BUFFER, AssistCaps, Event, EventKind, OpResult
from openace.model.topology import Destination
from tests.conftest import build_rig


def _footprint(coord):
    return tuple(coord.operation_statuses()), dict(coord.operation_manager.reservations.all())


def _held_after_disconnect():
    rig = build_rig()
    coord, unit, clock = rig["coord"], rig["unit"], rig["clock"]
    clock.schedule(clock.now() + 4.0, unit.disconnect)
    coord.select_tool(0)
    unit.reconnect()
    return rig


def test_driver_stop_obligation_recovery_releases_every_record_and_lease(monkeypatch):
    rig = build_rig()
    coord, unit = rig["coord"], rig["unit"]
    assert coord.select_tool(0).ok
    obligations = [0]
    monkeypatch.setattr(unit, "stop_obligations", lambda: list(obligations))
    assert "unresolved stop" in coord._unit_stop_refusal("ace0")
    obligations.clear()
    assert coord.recover("h0").ok
    assert _footprint(coord) == ((), {})
    assert coord.select_tool(0).ok


def test_failed_then_successful_recover_stop_releases_every_record_and_lease(monkeypatch):
    rig = _held_after_disconnect()
    coord, unit = rig["coord"], rig["unit"]
    real_stop = unit.stop
    monkeypatch.setattr(unit, "stop", lambda slot, op: OpResult(False, op, "nak"))
    assert not coord.recover("h0").ok
    monkeypatch.setattr(unit, "stop", real_stop)
    coord.recover("h0")
    assert _footprint(coord) == ((), {})
    assert coord.select_tool(0).ok


def test_device_error_recovery_releases_every_record_and_lease():
    rig = build_rig()
    coord, unit = rig["coord"], rig["unit"]
    unit.declare(recovers_errors=True)
    unit._motion[1] = "error"
    coord.recover()
    assert _footprint(coord) == ((), {})
    assert coord.select_tool(0).ok


def test_unexpected_motion_recovery_releases_every_record_and_lease():
    rig = build_rig()
    coord, unit = rig["coord"], rig["unit"]
    snap = unit.snapshot()
    coord.on_unit_event(Event(
        EventKind.MOTION_FAULT, "ace0", snap.session, snap.seq + 1, "unexpected",
        {"slot": 2, "reason": "unexpected motion", "unexpected_motion": True}))
    coord.recover()
    assert _footprint(coord) == ((), {})


def test_slot_removed_on_a_finished_held_operation_is_callback_safe():
    rig = _held_after_disconnect()
    coord, unit = rig["coord"], rig["unit"]
    snap = unit.snapshot()
    coord.on_unit_event(Event(
        EventKind.SLOT_REMOVED, "ace0", snap.session, snap.seq + 1, None, {"slot": 0}))
    assert _footprint(coord) == ((), {})


def test_abort_scope_never_cancels_a_recovery_stop_wait(monkeypatch):
    rig = _held_after_disconnect()
    coord, unit, clock = rig["coord"], rig["unit"], rig["clock"]
    real_stop = unit.stop
    monkeypatch.setattr(unit, "stop", lambda slot, op: OpResult(False, op, "nak"))
    assert not coord.recover("h0").ok

    def delayed(slot, op):
        clock.schedule(clock.now() + .3, lambda: real_stop(slot, op))
        return OpResult(True, op)

    monkeypatch.setattr(unit, "stop", delayed)
    coord.request_abort("print cancelled")
    assert coord.recover("h0").ok
    assert _footprint(coord) == ((), {})


def test_headless_recovery_hold_is_not_an_active_workflow_on_other_heads():
    rig = build_rig()
    coord, unit = rig["coord"], rig["unit"]
    snap = unit.snapshot()
    coord.on_unit_event(Event(
        EventKind.MOTION_FAULT, "ace0", snap.session, snap.seq + 1, "unexpected",
        {"slot": 2, "reason": "unexpected motion", "unexpected_motion": True}))
    assert not coord.operation_manager.has_workflows()
    assert "operation or qualification trial" not in coord.assist_off("h0")
    assert "operation or qualification trial" not in coord.forget_head("h0")


def test_sub_token_wait_uses_its_owning_operation_guard(rig):
    coord = rig["coord"]
    operation = coord.operation_manager.open("measure-1:stage", "h0", "measure-stage")
    operation.set_guard(lambda: "measurement assumptions changed")
    waiter = coord._arm(lambda _event: False, .1, "measure-1:stage:source1")
    coord._settle(waiter)
    assert waiter.result == "cancelled"
    assert coord.operation_manager.records.get(operation.op_id).guard_reason \
        == "measurement assumptions changed"


@pytest.mark.parametrize("decision", [Commit("done"), Abort("failed")])
def test_finish_cannot_release_a_record_with_its_own_obligations(decision):
    manager = OperationManager()
    operation = manager.open("held", "h0", "select", ["head:h0", "unit:ace0"])
    manager.add_unresolved(operation.op_id, "ace0")
    operation.finish(decision)
    record = manager.records.get(operation.op_id)
    assert record is not None and record.state == "held_for_recovery"
    assert manager.reservations.holder("unit:ace0") == operation.op_id


def test_open_records_the_explicit_kind_even_when_reservation_callback_created_record_first():
    manager = OperationManager()
    operation = manager.open("opaque-id", "h0", "measure-stage", ["head:h0"])
    assert operation.kind == "measure-stage"


def test_attaching_stop_pending_never_retypes_its_existing_workflow_owner():
    rig = build_rig()
    coord = rig["coord"]
    operation = coord.operation_manager.open("select-kind", "h0", "select", ["head:h0"])
    coord._mark_stop_pending("ace0", "select-kind:feed:stop", 0)
    assert operation.kind == "select"


def test_obligation_created_during_recovery_survives_with_lease_then_later_releases(monkeypatch):
    rig = build_rig()
    coord, unit = rig["coord"], rig["unit"]
    coord._mark_stop_pending("ace0", "initial-stop", 0)
    real_stop = unit.stop
    injected = []

    def stop(slot, op_id):
        result = real_stop(slot, op_id)
        if not injected:
            injected.append(True)
            snap = unit.snapshot()
            coord.on_unit_event(Event(
                EventKind.MOTION_FAULT, "ace0", snap.session, snap.seq + 1, "late-unexpected",
                {"slot": 2, "reason": "unexpected during recovery", "unexpected_motion": True}))
        return result

    monkeypatch.setattr(unit, "stop", stop)
    coord.recover("h0")
    late = coord.operation_manager.records.get("unexpected:ace0:2")
    assert late is not None and late.unresolved_units == {"ace0"}
    assert coord.operation_manager.reservations.holder("unit:ace0") == late.op_id

    monkeypatch.setattr(unit, "stop", real_stop)
    coord.recover("h0")
    assert coord.operation_manager.records.get(late.op_id) is None
    assert coord.operation_manager.reservations.holder("unit:ace0") is None


def test_second_finish_is_noop_and_cannot_mask_after_release_error():
    manager = OperationManager()
    operation = manager.open("finish", "h0", "select", ["head:h0"])

    def original_failure():
        raise ValueError("original after-release failure")

    with pytest.raises(ValueError, match="original after-release failure"):
        operation.finish(Commit(), after_release=original_failure)
    assert operation.finish(Abort("event callback repeated finish")) == ""


def test_stale_handle_writes_fail_closed_without_recreating_a_record():
    manager = OperationManager()
    operation = manager.open("stale", "h0", "select")
    operation.finish(Commit())
    with pytest.raises(RuntimeError, match="no longer active"):
        operation.track_slot("ace0", 0)
    assert manager.records.get("stale") is None


def test_held_select_and_motion_hold_block_submission_preflight():
    rig = build_rig(second_unit=True)
    coord, printer = rig["coord"], rig["printer"]
    printer.fail_next("park", reason="barrier lost", motion="unknown")
    assert not coord.select_tool(0).ok

    problems = coord.preflight_destination(Destination("h1", "ace1", 0), 240)
    assert any("an operation is in progress" in problem for problem in problems)


def test_commit_converted_to_hold_is_reported_as_failed_and_assist_is_not_orphaned(monkeypatch):
    rig = build_rig()
    coord = rig["coord"]
    rig["unit"].declare(assist=AssistCaps(
        kind=ASSIST_BUFFER, required_while_loading=True))
    coord.config.print_active = lambda: True
    start_buffer = coord._start_buffer

    def late_stop(destination, op_id):
        reason = start_buffer(destination, op_id)
        coord.operation_manager.add_unresolved(op_id, "ace0")
        return reason

    monkeypatch.setattr(coord, "_start_buffer", late_stop)
    outcome = coord.select_tool(0)
    assert not outcome.ok and outcome.stage == "held"
    owner = coord.buffer_owners.get("h0")
    assert owner is None or coord.operation_manager.holder("unit:ace0") == owner.owner_id


def test_slot_removed_resolves_held_workflow_when_its_last_obligation_confirms():
    rig = _held_after_disconnect()
    coord, unit = rig["coord"], rig["unit"]
    snap = unit.snapshot()
    coord.on_unit_event(Event(
        EventKind.SLOT_REMOVED, "ace0", snap.session, snap.seq + 1, None, {"slot": 0}))
    assert _footprint(coord) == ((), {})


def test_slot_removed_on_headless_stop_hold_does_not_cancel_other_unit_workflow():
    rig = build_rig(second_unit=True)
    coord, clock = rig["coord"], rig["clock"]
    def fault_other_unit():
        coord._mark_stop_pending("ace1", slot=0)
        rig["units"]["ace1"].remove(0)
    clock.schedule(clock.now() + 3.0, fault_other_unit)
    outcome = coord.select_tool(0)
    assert outcome.ok
    hold = coord.operation_manager.records.get("stop:ace1")
    assert hold is not None and hold.unresolved_units == {"ace1"}


def test_slot_removed_aborts_live_headless_ace_retract(monkeypatch):
    rig = build_rig()
    coord, unit = rig["coord"], rig["unit"]
    operation = coord.operation_manager.open(
        "ace-retract-live", None, "ace-retract", ["unit:ace0", "unit:ace0:slot:2"])
    operation.track_slot("ace0", 2)
    aborted = []
    monkeypatch.setattr(
        coord, "abort", lambda op_id, reason, head=None: aborted.append((op_id, reason, head)) or reason)

    snap = unit.snapshot()
    coord.on_unit_event(Event(
        EventKind.SLOT_REMOVED, "ace0", snap.session, snap.seq + 1, None, {"slot": 2}))
    assert aborted and aborted[0][0] == operation.op_id
