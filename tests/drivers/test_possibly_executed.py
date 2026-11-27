"""Track 1, I1/I2 at the driver boundary: a possibly-executed move leaves a stop obligation.

A motion command the unit may have accepted, whose completion was never positively observed, must
leave a stop obligation BEFORE any caller hears of the failure, so admission refuses further motion
until a confirmed stop resolves it (docs/design/2026-09-29-recovery-tracks/01-track1.md, I1/I2, U5).
A command the unit explicitly rejected, or one never written, did not move anything and must not
block the unit.
"""
import time

from openace.drivers.ace2 import Ace2Config
from openace.interfaces.types import EventKind, FailureClass, STOP_CONFIRMING
from openace.transport.session import ERR_CANCELLED, ERR_TIMEOUT, Result
from tests.drivers.test_ace2_driver import rig  # noqa: F401  (fixture)


def _watch_obligations(r):
    """Record the driver's obligations at the moment each MOTION_FAULT reaches a subscriber."""
    seen = []
    r.driver.subscribe(lambda ev: seen.append((ev.op_id, r.driver.stop_obligations()))
                       if ev.kind == EventKind.MOTION_FAULT else None)
    return seen


def _fault(r, op_id):
    return next(e for e in r.kinds(EventKind.MOTION_FAULT) if e.op_id == op_id)


def test_ack_timeout_after_write_leaves_an_obligation_and_refuses_the_next_feed(rig):
    r = rig(config=Ace2Config(request_timeout_s=0.3))
    r.device.insert(0)
    assert r.open().ok
    seen = _watch_obligations(r)
    r.device.silent_moves = 1                     # written and run, never acknowledged
    assert r.driver.feed(0, 200, 10.0, "op-1").ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_FAULT))
    fault = _fault(r, "op-1")
    assert fault.data["stop_confirmed"] is False
    assert fault.data["failure_class"] == FailureClass.POSSIBLY_EXECUTED
    assert seen[0] == ("op-1", (0,))              # held before any subscriber saw the failure
    assert r.driver.stop_obligations() == (0,)
    before = len(r.device.moves)
    second = r.driver.feed(0, 5, 2.0, "op-2")
    assert not second.ok and "unresolved stop obligations" in second.reason
    assert not r.driver.retract(0, 5, 2.0, "op-3").ok
    assert len(r.device.moves) == before          # nothing further reached the wire


def test_codex_reproduction_injected_ack_timeout_now_leaves_an_obligation(rig):
    """The Codex review's reproduction (§2.1), inverted: an unknown-delivery timeout is possibly executed."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.feed(0, 200, 10, "original").ok
    r.driver._on_ack(0, "original", Result("ace0", r.session.session, 0, "feed_filament", "original",
                                           error=ERR_TIMEOUT))
    assert r.driver.stop_obligations() == (0,)
    assert not r.driver.feed(0, 5, 2, "next").ok


def test_an_explicit_unit_rejection_leaves_no_obligation_and_admits_the_next_feed(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.driver._present[1] = True                   # the driver believes slot 1 is loaded; the device knows better
    assert r.driver.feed(1, 100, 10.0, "op-1").ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_FAULT), timeout=2.0)
    fault = _fault(r, "op-1")
    assert "rejected" in fault.data["reason"]
    assert fault.data["failure_class"] == FailureClass.NOT_SUBMITTED
    assert r.driver.stop_obligations() == ()
    assert r.driver.feed(0, 50, 5.0, "op-2").ok


def test_a_request_cancelled_before_write_leaves_no_obligation(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.feed(0, 200, 10, "op-1").ok
    handle = 987654
    r.session.cancelled_before_write = lambda h: h == handle
    r.driver._on_ack(0, "op-1", Result("ace0", r.session.session, 0, "feed_filament", "op-1",
                                       error=ERR_CANCELLED, handle=handle))
    assert _fault(r, "op-1").data["failure_class"] == FailureClass.NOT_SUBMITTED
    assert r.driver.stop_obligations() == ()


def test_bound_expiry_leaves_an_obligation(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    seen = _watch_obligations(r)
    r.device.stall_next_move(0)
    assert r.driver.feed(0, 200, 0.5, "op-1").ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_FAULT))
    fault = _fault(r, "op-1")
    assert "did not finish within its bound" in fault.data["reason"]
    assert fault.data["failure_class"] == FailureClass.POSSIBLY_EXECUTED
    assert seen[0] == ("op-1", (0,))
    assert not r.driver.feed(0, 5, 2.0, "op-2").ok


def test_transport_loss_mid_move_leaves_an_obligation_that_survives_the_reconnect(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    seen = _watch_obligations(r)
    r.device.stall_next_move(0)
    assert r.driver.feed(0, 400, 30.0, "op-1").ok
    assert r.run(lambda: r.driver.snapshot().slots[0].moving)
    assert r.open().ok                            # reopen over the live session: the old one is lost
    r.marshal.drain()
    fault = _fault(r, "op-1")
    assert fault.data["stop_confirmed"] is False
    assert fault.data["failure_class"] == FailureClass.POSSIBLY_EXECUTED
    assert seen[0] == ("op-1", (0,))
    assert r.driver.snapshot().connected
    assert r.driver.stop_obligations() == (0,)    # the new session does not erase it
    assert not r.driver.feed(0, 5, 2.0, "op-2").ok
    # A confirmed stop on the new session is what resolves it.
    assert r.driver.stop(0, "recover:0").ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_STOPPED))
    assert r.driver.stop_obligations() == ()


def test_a_second_fault_while_the_first_stop_is_confirming_keeps_both_obligations(rig):
    r = rig(config=Ace2Config(request_timeout_s=0.3, concurrent_slots=True))
    r.device.insert(0)
    r.device.insert(1)
    assert r.open().ok
    offset = [0.0]
    r.driver._now = lambda: time.monotonic() + offset[0]
    r.device.stall_next_move(1)
    assert r.driver.feed(1, 400, 5.0, "op-b").ok
    assert r.run(lambda: r.driver.snapshot().slots[1].moving)
    r.device.silent_moves = 1
    assert r.driver.feed(0, 200, 30.0, "op-a").ok
    assert r.run(lambda: any(e.op_id == "op-a" for e in r.kinds(EventKind.MOTION_FAULT)))
    assert r.driver.stop_obligations() == (0,)
    assert r.driver.stop(0, "op-a:stop").ok        # the recovery stop for the first fault
    assert r.driver.stop_status(0, "op-a:stop").confirmation == STOP_CONFIRMING
    offset[0] += 10.0                              # slot 1's bound expires meanwhile
    r.driver._expire_moves()
    assert _fault(r, "op-b").data["failure_class"] == FailureClass.POSSIBLY_EXECUTED
    assert r.driver.stop_status(0, "op-a:stop").confirmation == STOP_CONFIRMING
    assert r.driver.stop_obligations() == (0, 1)
    assert r.run(lambda: r.kinds(EventKind.MOTION_STOPPED))
    assert r.driver.stop_obligations() == (1,)     # the first stop resolves only its own slot
    assert not r.driver.feed(0, 5, 2.0, "op-c").ok
