import pytest

from openace.interfaces.types import Event, EventKind, OpResult
from openace.coordinator.operation_state import OP_HELD, MotionHold, OperationRecords
from openace.coordinator.operations import (Abort, HoldForOperator, OperationManager)
from openace.coordinator.scheduler import WaitPurpose


def test_records_store_one_typed_operation_and_finalization_removes_it():
    records = OperationRecords()
    record = records.ensure("select-1", "h0", "select")
    record.slots.append(("ace0", 0))
    record.unresolved_units.add("ace0")
    record.motion_hold = MotionHold("select-1:park", "barrier unknown")
    record.state = OP_HELD
    assert record.head == "h0" and record.slots == [("ace0", 0)]
    assert record.unresolved_units == {"ace0"} and record.state == OP_HELD
    assert record.motion_hold == MotionHold("select-1:park", "barrier unknown")
    records.remove("select-1")
    assert records.get("select-1") is None


def test_submission_and_assist_state_are_fields_of_the_operation():
    records = OperationRecords()
    record = records.ensure("select-1")
    from openace.coordinator.operation_state import PrinterSubmission
    record.submissions["select-1:park"] = PrinterSubmission(
        "select-1:park", 7, 0, highest_seq=12, stopped=True)
    record.assist_tokens.add(("ace0", 0))
    record.assist_failure = "assist expired"
    record.quieted_head = "h0"
    submission = record.submissions["select-1:park"]
    assert (submission.session, submission.index, submission.highest_seq, submission.stopped) == (7, 0, 12, True)
    assert record.assist_tokens == {("ace0", 0)}
    assert record.assist_failure == "assist expired" and record.quieted_head == "h0"


class _Printer:
    def __init__(self): self.begin = self.end = 0
    def begin_operation(self, _seconds): self.begin += 1
    def end_operation(self): self.end += 1


def test_manager_open_is_atomic_and_reservation_changes_share_the_record():
    manager = OperationManager()
    first = manager.open("one", "h0", "select", ["head:h0", "unit:ace0"])
    assert first is not None
    assert manager.records.get("one").reservation_keys == {"head:h0", "unit:ace0"}
    assert manager.open("two", "h0", "select", ["head:h0"]) is None
    assert manager.records.get("two") is None
    first.finish(Abort("done"))
    assert manager.reservations.all() == {} and manager.records.get("one") is None


@pytest.mark.parametrize("held", [False, True])
def test_raising_body_finishes_once_and_balances_printer_and_lease(held):
    printer = _Printer()
    manager = OperationManager(printer)
    op = manager.open("raise", "h0", "select", ["head:h0"])
    manager.begin_printer(op.op_id, 30)
    decision = (lambda _exc: HoldForOperator("held", ("ace0",))) if held \
        else (lambda _exc: Abort("failed"))
    with pytest.raises(ValueError):
        op.run(lambda: (_ for _ in ()).throw(ValueError("boom")), decision)
    assert (printer.begin, printer.end) == (1, 1)
    if held:
        assert manager.reservations.holder("head:h0") == "raise"
        assert manager.records.get("raise").state == OP_HELD
    else:
        assert manager.reservations.holder("head:h0") is None
        assert manager.records.get("raise") is None


def test_stop_and_recovery_primitives_assign_wait_purpose_centrally(rig, monkeypatch):
    coord, unit = rig["coord"], rig["unit"]
    seen = []
    real_arm = coord._arm
    def arm(*args, **kwargs):
        seen.append(kwargs.get("purpose", WaitPurpose.NORMAL))
        return real_arm(*args, **kwargs)
    monkeypatch.setattr(coord, "_arm", arm)
    snap = unit.snapshot()
    waiter = coord.motion_executor.arm_stop(unit, "stop-purpose", snap, 0.1)
    waiter.cancel()
    assert seen == [WaitPurpose.STOP]

    called = []
    def motion(_unit, _slot, _sub, _issue, _timeout, wait_purpose=WaitPurpose.NORMAL):
        called.append(wait_purpose)
        return True
    monkeypatch.setattr(coord, "_motion", motion)
    assert coord._recovery_motion(unit, 0, "recover-purpose",
                                  lambda op: OpResult(True, op), 1)
    assert called == [WaitPurpose.RECOVERY]


def test_operation_guard_cancels_normal_wait_but_never_stop_wait(rig):
    coord, clock = rig["coord"], rig["clock"]
    coord.operation_manager.ensure("guarded").set_guard(lambda: "configuration changed")
    normal = coord._arm(lambda _e: False, 1, "normal", operation_id="guarded")
    coord._settle(normal)
    assert normal.result == "cancelled"

    stop = coord._arm(lambda e: e.op_id == "stop", 1, "stop", operation_id="guarded",
                      purpose=WaitPurpose.STOP)
    clock.schedule(clock.now() + 0.01,
                   lambda: coord.scheduler.deliver(Event(EventKind.MOTION_STOPPED, "ace0", 1, 1,
                                                          "stop", {})))
    coord._settle(stop)
    assert stop.result == "event"
