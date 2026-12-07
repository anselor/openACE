from openace.interfaces.types import Event, EventKind
from openace.coordinator.scheduler import Scheduler, WaitPurpose
from tests.emulator.clock import FakeClock


def ev(kind, op_id=None, seq=1, session=1, **data):
    return Event(kind, "ace0", session, seq, op_id, data)


def test_wait_resolves_on_matching_event():
    clock = FakeClock(); s = Scheduler(clock)
    w = s.wait_for(lambda e: e.kind == EventKind.MOTION_DONE and e.op_id == "op1", 5.0, "op1")
    s.deliver(ev(EventKind.SLOT_INSERTED))
    assert w.result is None
    s.deliver(ev(EventKind.MOTION_DONE, op_id="op1", seq=2))
    assert w.result == "event" and w.event.seq == 2


def test_wait_times_out_on_clock():
    clock = FakeClock(); s = Scheduler(clock)
    w = s.wait_for(lambda e: False, 3.0, "op1")
    clock.advance(2.9)
    assert w.result is None
    clock.advance(0.2)
    assert w.result == "timeout"


def test_event_before_wait_is_not_seen():
    clock = FakeClock(); s = Scheduler(clock)
    s.deliver(ev(EventKind.MOTION_DONE, op_id="op1"))
    w = s.wait_for(lambda e: e.op_id == "op1", 1.0, "op1")
    assert w.result is None


def test_cancel_all():
    clock = FakeClock(); s = Scheduler(clock)
    w = s.wait_for(lambda e: True, 10.0, "op1")
    s.cancel_all("print cancelled")
    assert w.result == "cancelled"
    s.deliver(ev(EventKind.MOTION_DONE, op_id="op1"))
    assert w.event is None


def test_waiter_keeps_correlation_operation_and_purpose_separate():
    clock = FakeClock()
    scheduler = Scheduler(clock)
    waiter = scheduler.wait_for(lambda _e: False, 3, "select-1:stop", "select-1",
                                WaitPurpose.STOP)
    assert waiter.correlation_id == "select-1:stop"
    assert waiter.operation_id == "select-1"
    assert not hasattr(waiter, "op_id")        # RB-29: no pre-release alias of correlation_id
    assert waiter.purpose == WaitPurpose.STOP


def test_cancelled_waiters_do_not_leak_past_their_deadline():
    """Item 5: individually cancelled waiters (not via cancel_all) must be removed from
    Scheduler._waiters, not just left for a timeout callback that then also fails to evict them."""
    clock = FakeClock(); s = Scheduler(clock)
    waiters = [s.wait_for(lambda e: False, float(i % 5) + 1.0, "op%d" % i) for i in range(100)]
    for w in waiters:
        w.cancel()
    clock.advance(10.0)   # past every deadline
    assert len(s._waiters) == 0
