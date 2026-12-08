"""ACE 2 driver over a real pty, the real codec and the stateful simulated device.

Every assertion about openACE (correlation, identity refusal, bounded motion, acknowledgement is not
completion, assist stays off) is real. Every assertion about the DEVICE is about
`tests/emulator/ace2_device.py`'s simulation, which is not hardware evidence.
"""
import time

import pytest

from openace.drivers.ace2 import ASSIST_DEVICE_BOUNDED, Ace2Config, Ace2Driver
from openace.interfaces.types import EventKind
from openace.protocol.v2 import V2Framing
from openace.transport.serial_port import open_port
from openace.transport.session import SerialSession
from tests.emulator.ace2_device import Ace2Device
from tests.emulator.pty_link import PtyLink
from tests.transport.test_session_pty import Marshal


class Rig:
    def __init__(self, config=None, uid=(1, 2, 3), clock=None):
        """`clock`: one injectable `now` shared by the session (its write times) and the driver (RB-31
        S4/X5), so a stop guard compares a write time and the driver's time on the same clock."""
        self.device = Ace2Device(uid=uid)
        self.link = PtyLink(self.device)
        self.marshal = Marshal()
        self.events = []
        timing = {} if clock is None else {"now": clock}
        self.session = SerialSession("ace0", V2Framing(),
                                     lambda: open_port(self.link.path, "ace2"), self.marshal,
                                     tick_s=0.01, **timing)
        self.driver = Ace2Driver("ace0", self.session, config or Ace2Config(),
                                 usb_serial="ACE2SERIAL1", **timing)
        self.session._on_connection = self.driver.on_connection
        self.driver.subscribe(self.events.append)

    def open(self):
        reports = []
        self.driver.open(reports.append)
        assert self.marshal.wait(lambda: reports), "open never completed"
        return reports[0]

    def run(self, predicate, timeout=4.0, poll_every=0.05):
        """Drain the marshal and poll the driver, the way the reactor timer will."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.marshal.drain()
            if predicate():
                return True
            self.driver.poll()
            time.sleep(poll_every)
        self.marshal.drain()
        return predicate()

    def kinds(self, kind):
        return [e for e in self.events if e.kind == kind]

    def close(self):
        self.driver.close()
        self.marshal.drain()
        self.link.close()


@pytest.fixture
def rig():
    rigs = []

    def make(**kwargs):
        made = Rig(**kwargs)
        rigs.append(made)
        return made
    yield make
    for made in rigs:
        made.close()


def test_open_identifies_the_unit_and_reads_status_without_moving_anything(rig):
    r = rig()
    r.device.insert(1, material="PETG")
    report = r.open()
    assert report.ok and report.identity.firmware == Ace2Device.FIRMWARE
    assert report.identity.uid == (1, 2, 3)
    snapshot = r.driver.snapshot()
    assert snapshot.connected and snapshot.slots[1].present and not snapshot.slots[0].present
    assert all(not s.moving for s in snapshot.slots)
    from openace.protocol.v2 import Cmd
    # Tier 1 only, exactly: no SET_FEED_CHECK (which multiACE's _open_ace sends here), no other write,
    # no motion. "Read-only bring-up" has to be literally true or it is not worth claiming.
    assert {cmd for _seq, cmd in r.device.requests} == {Cmd.DISCOVER_DEVICE, Cmd.GET_INFO,
                                                        Cmd.GET_STATUS}
    assert Cmd.SET_FEED_CHECK not in {cmd for _seq, cmd in r.device.requests}


def test_the_capability_tiers_do_not_overlap_and_cover_the_codec(rig):
    """The tiers are the contract bring-up is held to, so they are data, not a comment."""
    from openace.drivers.ace2 import CONFIGURATION_METHODS, MOTION_METHODS, OBSERVATION_METHODS
    tiers = [set(OBSERVATION_METHODS), set(CONFIGURATION_METHODS), set(MOTION_METHODS)]
    assert not (tiers[0] & tiers[1]) and not (tiers[0] & tiers[2]) and not (tiers[1] & tiers[2])
    from openace.protocol.v2 import V2Framing
    from openace.protocol.common import ProtocolError, Request
    framing = V2Framing()
    for method in set().union(*tiers):
        framing.method_to_cmd(method, {})              # every tiered method is one the codec supports
    with pytest.raises(ProtocolError):
        framing.encode(Request("not_a_method", {}, 1))


def test_a_different_unit_on_the_same_port_is_refused_not_adopted(rig):
    r = rig()
    assert r.open().ok
    r.driver.close()
    r.marshal.drain()
    r.device.uid = (9, 9, 9)                  # the operator plugged a different ACE 2 into this port
    report = r.open()
    assert not report.ok and "refuses to adopt a different unit" in report.reason
    assert not r.driver.snapshot().connected


def test_a_unit_that_cannot_be_identified_is_not_bound(rig):
    r = rig(uid=(0, 0, 0))
    r.driver._usb_serial = None
    report = r.open()
    assert not report.ok and "identity cannot be verified" in report.reason


def test_a_bounded_feed_completes_only_after_the_ack_and_says_whether_motion_was_seen(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.feed(0, 200, 10.0, "op-1").ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_DONE))
    done = r.kinds(EventKind.MOTION_DONE)[0]
    assert done.op_id == "op-1" and done.data["slot"] == 0
    assert done.data["observed_moving"] is True
    assert "acknowledged" in done.data["evidence"]


def test_an_acknowledgement_alone_never_completes_a_move(rig):
    """The unit accepts the command and then never moves: a stall must reach the deadline, not 'done'."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.device.stall_next_move(0)
    assert r.driver.feed(0, 200, 0.5, "op-1").ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_FAULT))
    fault = r.kinds(EventKind.MOTION_FAULT)[0]
    assert fault.op_id == "op-1" and "did not finish within its bound" in fault.data["reason"]
    assert fault.data["stop_confirmed"] is False
    assert not r.kinds(EventKind.MOTION_DONE)


def test_a_device_reported_error_becomes_a_motion_fault(rig):
    r = rig()
    r.device.insert(2)
    assert r.open().ok
    r.device.fail_next_move(2, "stuck_error")
    assert r.driver.feed(2, 100, 10.0, "op-1").ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_FAULT))
    fault = r.kinds(EventKind.MOTION_FAULT)[0]
    assert fault.data["reason"] == "stuck_error" and fault.data["stop_confirmed"] is False
    assert r.driver.snapshot().slots[2].motion == "error"


def test_a_rejected_command_faults_immediately_without_waiting_for_the_deadline(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.driver._present[1] = True                # the driver believes slot 1 is loaded; the device knows better
    assert r.driver.feed(1, 100, 10.0, "op-1").ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_FAULT), timeout=2.0)
    assert "rejected" in r.kinds(EventKind.MOTION_FAULT)[0].data["reason"]


def test_stop_is_confirmed_by_a_status_sample_not_by_the_ack(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.device.stall_next_move(0)
    assert r.driver.feed(0, 400, 30.0, "op-1").ok
    assert r.run(lambda: r.driver.snapshot().slots[0].moving)
    assert r.driver.stop(0, "op-1:stop").ok
    assert not r.kinds(EventKind.MOTION_STOPPED)          # the ack has not been treated as evidence
    assert r.run(lambda: r.kinds(EventKind.MOTION_STOPPED))
    assert r.kinds(EventKind.MOTION_STOPPED)[0].op_id == "op-1:stop"
    assert not r.driver.snapshot().slots[0].moving


def test_assist_is_refused_until_its_capability_is_established(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    result = r.driver.assist(0, True, "op-1", purpose="regulated_pull")
    assert not result.ok and "feed assist is disabled" in result.reason
    assert r.driver.capabilities().assist.kind == 'none'
    assert r.driver.capabilities().stop_survives_disconnect is False


def test_device_bounded_assist_cannot_be_configured_into_existence(rig):
    """R21: ACE 2 has no wire mechanism that carries an assist bound, so the capability is not an option.

    `start_feed_assist` encodes the length field as zero whatever is asked for (asserted on the emitted
    bytes in tests/protocol/test_v2.py), and this capability tells the coordinator it may leave assist
    running without a host watchdog. A configuration switch here would be a claim about hardware that
    the wire contradicts.
    """
    claimed = rig(config=Ace2Config(assist_mode=ASSIST_DEVICE_BOUNDED))
    assert claimed.open().ok
    assert not claimed.driver.capabilities().assist.bounded
    assert not claimed.driver.assist_is_device_bounded()
    assert not hasattr(Ace2Config(), "assist_bound_verified")
    assert not hasattr(Ace2Config(), "assist_bound_mm")


def test_assist_can_still_be_driven_when_a_unit_enables_it(rig):
    """The mechanism works; what is refused is CLAIMING the device bounds it (R21)."""
    r = rig(config=Ace2Config(assist_mode=ASSIST_DEVICE_BOUNDED))
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.capabilities().assist.kind != 'none'
    assert r.driver.assist(0, True, "op-1", purpose="regulated_pull").ok
    assert r.run(lambda: r.driver.snapshot().slots[0].motion == "assisting")
    assert r.driver.assist(0, False, "op-1:off").ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_STOPPED))


def test_a_feed_beyond_the_configured_bound_is_refused_before_anything_is_sent(rig):
    r = rig(config=Ace2Config(max_feed_mm=500))
    r.device.insert(0)
    assert r.open().ok
    before = len(r.device.requests)
    result = r.driver.feed(0, 5000, 10.0, "op-1")
    assert not result.ok and "outside 1..500" in result.reason
    assert len(r.device.requests) == before


def test_insertion_and_removal_are_reported_while_idle(rig):
    r = rig()
    assert r.open().ok
    r.device.insert(3, material="ABS")
    assert r.run(lambda: r.kinds(EventKind.SLOT_INSERTED))
    assert r.kinds(EventKind.SLOT_INSERTED)[0].data["slot"] == 3
    r.device.remove(3)
    assert r.run(lambda: r.kinds(EventKind.SLOT_REMOVED))
    assert not r.driver.snapshot().slots[3].present


def test_a_disconnect_during_a_move_reports_an_uncertain_stop(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.device.stall_next_move(0)
    assert r.driver.feed(0, 400, 30.0, "op-1").ok
    assert r.run(lambda: r.driver.snapshot().slots[0].moving)
    r.link.disconnect()
    assert r.run(lambda: r.kinds(EventKind.CONNECTION_LOST))
    fault = r.kinds(EventKind.MOTION_FAULT)[0]
    assert fault.data["stop_confirmed"] is False and "may have moved" in fault.data["reason"]   # said plainly (owner, 2026-11-28)
    assert not r.driver.snapshot().connected


def test_a_second_move_on_a_busy_slot_is_refused(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.device.stall_next_move(0)
    assert r.driver.feed(0, 400, 30.0, "op-1").ok
    second = r.driver.feed(0, 100, 5.0, "op-2")
    assert not second.ok and "already moving under op-1" in second.reason


def test_the_unit_serializes_until_concurrency_is_verified(rig):
    r = rig()
    assert r.open().ok
    assert r.driver.capabilities().concurrent_slots is False


def test_the_heartbeat_is_slow_while_idle_and_fast_only_while_an_operation_is_in_flight(rig):
    """The 0.5 Hz ceiling governs background polling; an in-flight operation is not background work."""
    from openace.drivers.ace2 import ACTIVE_POLL_S, IDLE_POLL_S
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.next_poll_interval() == IDLE_POLL_S == 2.0
    r.device.stall_next_move(0)
    assert r.driver.feed(0, 400, 1.0, "op-1").ok
    assert r.driver.next_poll_interval() == ACTIVE_POLL_S == 0.2
    # The operation's own deadline ends the fast phase; nothing has to remember to slow it down.
    assert r.run(lambda: r.kinds(EventKind.MOTION_FAULT))
    assert r.driver.next_poll_interval() == IDLE_POLL_S


# ------------------------------------------------- Codex round-1 reproductions (R4, R10, R11)


def test_a_stop_is_not_confirmed_by_a_sample_that_predates_it(rig):
    """Reproduction: a status sample already in flight when the stop was sent confirmed the stop.

    Confirmation now needs a sample requested AFTER the stop's own completion barrier (R4), so a slot
    that merely looked idle beforehand proves nothing.
    """
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    # The device is idle and will answer the stop, but the driver must not accept the PRE-stop sample.
    from openace.drivers.ace2 import _Move
    before = r.driver._poll
    # The stop has its OWN record (R42); the feed's record is left superseded beside it.
    r.driver._moves[0] = _Move("op-1", "feeding", r.driver._now() + 30.0, slot=0, superseded=True)
    r.driver._stops[0] = _Move("op-1:stop", "stopping", r.driver._now() + 30.0, slot=0,
                               stopping=True, stop_op="op-1:stop")
    r.driver._settle_move(0, before)                  # a sample from before the barrier
    assert not r.kinds(EventKind.MOTION_STOPPED)      # barrier is -1: nothing may confirm
    r.driver._stops[0].stop_barrier = before
    r.driver._settle_move(0, before)                  # the same sample, still not after the barrier
    assert not r.kinds(EventKind.MOTION_STOPPED)
    r.driver._settle_move(0, before + 1)              # post-ACK alone no longer suffices
    assert not r.kinds(EventKind.MOTION_STOPPED)
    assert r.driver.stop(0, "real-stop").ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_STOPPED))


def test_an_unknown_slot_state_is_never_reported_as_idle(rig):
    """Reproduction: a slot the device did not describe was reported idle, so a stop was confirmed
    from silence. Unknown is now a state of its own (R4/R10)."""
    r = rig()
    assert r.open().ok
    r.driver._apply_status({"slots": [{"index": 0, "slot_status": "upgrading", "status": "ready", "filament_state": 2, "filament_word": "identified"}]},
                           poll_id=r.driver._poll + 1)
    snapshot = r.driver.snapshot()
    assert snapshot.slots[0].motion == "unknown"      # `upgrading` is not idle
    assert not snapshot.slots[0].known_idle and not snapshot.slots[0].moving
    assert snapshot.slots[1].motion == "unknown"      # not described at all
    assert not snapshot.slots[1].known_idle


def test_a_second_feed_is_refused_while_the_unit_serialises_motion(rig):
    """Reproduction: two slots fed at once although `concurrent_slots` is False. With concurrency
    unverified the WHOLE UNIT serialises (R11)."""
    r = rig()
    r.device.insert(0)
    r.device.insert(1)
    assert r.open().ok
    assert not r.driver.capabilities().concurrent_slots
    r.device.stall_next_move(0)
    assert r.driver.feed(0, 400, 30.0, "op-1").ok
    second = r.driver.feed(1, 400, 30.0, "op-2")
    assert not second.ok and "serialises motion" in second.reason
    assert r.driver.assist(1, True, "op-3", purpose="regulated_pull").ok is False        # assist is motion too


def test_motion_parameters_must_be_finite_and_positive(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    for length in (0, -5, float("inf"), float("nan"), "40", True):
        result = r.driver.feed(0, length, 10.0, "op-1")
        assert not result.ok, "length %r was accepted" % (length,)
        assert "finite positive number" in result.reason
    assert not r.driver.feed(0, 40, float("nan"), "op-1").ok        # the timeout is checked too
    assert r.driver.feed(0, 40, 10.0, "op-1").ok                    # and a valid call still works


def test_an_immediate_send_refusal_clears_the_operation(rig):
    """R11: a request that was never queued must not leave a move nothing will ever complete.

    Fix round 1 (I2): the earlier version of this test closed the session first, so `feed` was
    refused by `_usable` before `session.send` was ever reached -- it never exercised the `_moves.pop`
    at the refusal path. This refuses at the SEND layer, on a still-CONNECTED session, the way
    `test_a_refused_status_request_leaves_polling_alive` already does for polling.
    """
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    from openace.transport.session import ERR_QUEUE_FULL, Result
    assert r.driver.session.connected
    refused = []

    def refuse(*args, **kwargs):
        refused.append(args[0])
        return Result("ace0", r.driver.session.session, 0, args[0], kwargs.get("op_id"), None,
                     ERR_QUEUE_FULL)

    r.driver.session.send = refuse
    result = r.driver.feed(0, 100, 10.0, "op-1")
    assert refused == ["feed_filament"]                    # the send layer really was reached
    assert not result.ok and "the request was not sent" in result.reason
    assert r.driver._moves == {}


def test_a_pre_stop_status_reply_arriving_after_the_stop_never_confirms_it(rig):
    """R20: the sample was already on the wire when the stop was sent, so it says nothing about it."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.device.stall_next_move(0)
    assert r.driver.feed(0, 400, 30.0, "op-1").ok
    assert r.run(lambda: r.driver.snapshot().slots[0].moving)
    # A status sample requested BEFORE the stop, delivered after it: the driver holds a barrier, so the
    # sample's poll id is not greater than it and the stop stays unconfirmed.
    pre_stop_poll = r.driver._poll
    assert r.driver.stop(0, "op-1:stop").ok
    r.driver._moves[0].stop_barrier = pre_stop_poll
    r.driver._apply_status({"status": "ready",
                            "slots": [{"index": 0, "slot_status": "ready", "status": "ready", "filament_state": 2, "filament_word": "identified"}]},
                           poll_id=pre_stop_poll)
    assert not r.kinds(EventKind.MOTION_STOPPED)
    assert r.run(lambda: r.kinds(EventKind.MOTION_STOPPED))     # a post-barrier sample does confirm


def test_every_transport_failure_of_a_stop_leaves_it_unconfirmed(rig):
    """R20: cause does not matter -- none of them is evidence that the motor stopped."""
    from openace.transport.session import Result
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    for error in ("timeout", "disconnected: cable", "session_closed", "queue_full"):
        r.events[:] = []
        r.driver._moves.clear()
        r.driver._stops.clear()
        r.device.stall_next_move(0)
        assert r.driver.feed(0, 400, 30.0, "op-1").ok
        from openace.drivers.ace2 import _Move
        r.driver._stops[0] = _Move("op-1:stop", "stopping", r.driver._now() + 30.0, slot=0,
                                   stopping=True, stop_op="op-1:stop")
        r.driver._on_stop_ack(0, "op-1:stop", Result("ace0", 1, 5, "stop_feed_filament", "op-1:stop",
                                                     None, error))
        faults = r.kinds(EventKind.MOTION_FAULT)
        assert faults and faults[-1].data["stop_confirmed"] is False, error
        assert not r.kinds(EventKind.MOTION_STOPPED)


def test_a_refused_status_request_leaves_polling_alive(rig):
    """R19: a saturated queue is not a status sample, and not a reason to stop polling either."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    refusals = []
    real_send = r.driver.session.send

    def refuse_once(*args, **kwargs):
        if not refusals:
            refusals.append(args[0])
            from openace.transport.session import ERR_QUEUE_FULL, Result
            return Result("ace0", r.driver.session.session, 0, args[0], None, None, ERR_QUEUE_FULL)
        return real_send(*args, **kwargs)

    r.driver.session.send = refuse_once
    r.driver.poll()
    assert refusals == ["get_status"]
    assert r.driver._status_in_flight is False              # not wedged: the next tick may try again
    assert "refused" in (r.driver.snapshot().fault or "")
    assert r.run(lambda: r.driver.snapshot().fault is None)  # and the next poll recovers


def test_a_dropped_identification_reply_times_out_without_any_driver_polling(rig):
    """R19: identification happens before polling exists, so its deadline cannot depend on polling."""
    r = rig()
    r.link.faults.drop_next = 99                            # nothing is ever answered
    reports = []
    r.driver.config.request_timeout_s = 0.3
    r.driver.open(reports.append)
    deadline = time.time() + 5
    while not reports and time.time() < deadline:
        r.marshal.drain()
        r.session.tick()                                    # stands in for the reactor's own timer
        time.sleep(0.02)
    r.marshal.drain()
    assert reports and not reports[0].ok
    assert "discover_device failed" in reports[0].reason and "timeout" in reports[0].reason


# ------------------------------------------------- Fix round 1 (review I1, I3): pin what the mutation
# probes showed was unguarded. Each of these is written to fail under the exact mutation the review
# names.


def test_a_post_barrier_unknown_slot_never_confirms_a_stop(rig):
    """I1: join the two halves of R4 that were each tested separately but never together -- a stop's
    OWN post-barrier sample, in which the slot is unknown, absent or malformed, must not confirm it.

    Fails if `entry.known_idle` at the stop-confirmation gate is replaced by `not entry.moving`: none
    of "absent", "upgrading" or a malformed `slot_status` report `moving`, so that mutation would let
    all three confirm a stop nothing was ever observed to have actually stopped.
    """
    r = rig()
    assert r.open().ok
    from openace.drivers.ace2 import _Move
    barrier = r.driver._poll
    r.driver._stops[0] = _Move("op-1:stop", "stopping", r.driver._now() + 30.0, slot=0, stopping=True,
                               stop_op="op-1:stop", stop_barrier=barrier)
    for bad_status in (
        {"slots": []},                                                       # absent
        {"slots": [{"index": 0, "slot_status": "upgrading", "status": "ready", "filament_state": 2, "filament_word": "identified"}]},
        {"slots": [{"index": 0, "slot_status": 9, "status": "ready", "filament_state": 2, "filament_word": "identified"}]},      # malformed (not a string)
    ):
        r.driver._apply_status(bad_status, poll_id=barrier + 1)
        assert not r.kinds(EventKind.MOTION_STOPPED), bad_status
        assert 0 in r.driver._stops, bad_status


def test_busy_reason_blocks_on_a_stop_both_the_same_slot_and_unit_wide(rig):
    """I3: `_busy_reason` has two `_stops` clauses (the slot's own stop, and the whole-unit serialise
    while ANY slot has an unresolved stop) -- pin both, since either can be deleted without a test
    noticing."""
    r = rig()
    r.device.insert(0)
    r.device.insert(1)
    assert r.open().ok
    from openace.drivers.ace2 import _Move
    r.driver._stops[0] = _Move("op-1:stop", "stopping", r.driver._now() + 30.0, slot=0, stopping=True,
                               stop_op="op-1:stop")
    same_slot = r.driver.feed(0, 100, 5.0, "op-2")
    assert not same_slot.ok and "being stopped under op-1:stop" in same_slot.reason
    other_slot = r.driver.feed(1, 100, 5.0, "op-3")
    assert not other_slot.ok and "unresolved stop on slot 0" in other_slot.reason


def test_next_poll_interval_stays_fast_while_a_stop_is_unresolved(rig):
    """I3 / R47: an unresolved stop is in-flight work even with `_moves` empty."""
    from openace.drivers.ace2 import ACTIVE_POLL_S, IDLE_POLL_S, _Move
    r = rig()
    assert r.open().ok
    assert r.driver.next_poll_interval() == IDLE_POLL_S
    r.driver._stops[0] = _Move("op-1:stop", "stopping", r.driver._now() + 30.0, slot=0, stopping=True,
                               stop_op="op-1:stop")
    assert r.driver._moves == {}
    assert r.driver.next_poll_interval() == ACTIVE_POLL_S


def test_stop_cancels_the_superseded_moves_unsent_requests(rig):
    """I3 / R29: `stop()` must invalidate the feed's own unsent motion before the stop goes out, or a
    feed still sitting behind a blocked writer could be written after the stop and restart the unit."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.device.stall_next_move(0)
    assert r.driver.feed(0, 400, 30.0, "op-1").ok
    calls = []
    real_cancel = r.driver.session.cancel_operation

    def spy(op_id, reason="cancelled"):
        calls.append((op_id, reason))
        return real_cancel(op_id, reason)

    r.driver.session.cancel_operation = spy
    assert r.driver.stop(0, "op-1:stop").ok
    assert calls and calls[0][0] == "op-1"


def test_on_ack_pops_a_superseded_move_silently(rig):
    """I3 / R42: a superseded feed's late (successful) ack must be cleaned up quietly, never treated
    as evidence the feed acknowledged normally."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    from openace.drivers.ace2 import _Move
    from openace.protocol.common import Response
    from openace.transport.session import Result
    r.driver._moves[0] = _Move("op-1", "feeding", r.driver._now() + 30.0, slot=0, superseded=True)
    ok_result = Result("ace0", r.driver.session.session, 1, "feed_filament", "op-1",
                       Response(1, 0, "success", {}), "")
    r.driver._on_ack(0, "op-1", ok_result)
    assert r.driver._moves == {}
    assert not r.kinds(EventKind.MOTION_DONE) and not r.kinds(EventKind.MOTION_FAULT)


def test_on_stop_ack_ignores_a_reply_for_a_stop_it_did_not_send(rig):
    """I3: the stop record's own identity check -- a reply naming a DIFFERENT stop op than the one
    currently tracked for this slot must not be read as evidence about the live stop."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    from openace.drivers.ace2 import _Move
    from openace.protocol.common import Response
    from openace.transport.session import Result
    live = _Move("op-2:stop", "stopping", r.driver._now() + 30.0, slot=0, stopping=True,
                stop_op="op-2:stop")
    r.driver._stops[0] = live
    stale_result = Result("ace0", r.driver.session.session, 1, "stop_feed_filament", "op-1:stop",
                          Response(1, 0, "success", {}), "")
    r.driver._on_stop_ack(0, "op-1:stop", stale_result)
    assert live.stop_barrier == -1
    assert r.driver._stops[0] is live


def test_a_refused_stop_send_faults_immediately_instead_of_blocking_the_unit(rig):
    """N3, fix round 1: a stop's own `send` refused before it ever reached the wire must not leave a
    fail-closed `_stops` record with nothing watching it for up to `max_feed_s`. Mirrors what `feed`
    already does on the same kind of refusal."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    from openace.transport.session import ERR_QUEUE_FULL, Result
    real_send = r.driver.session.send

    def refuse_stop(method, *args, **kwargs):
        if method == "stop_feed_filament":
            return Result("ace0", r.driver.session.session, 0, method, kwargs.get("op_id"), None,
                         ERR_QUEUE_FULL)
        return real_send(method, *args, **kwargs)

    r.driver.session.send = refuse_stop
    result = r.driver.stop(0, "op-1:stop")
    assert not result.ok and "the stop was not sent" in result.reason
    assert 0 not in r.driver._stops                    # not left fail-closed for max_feed_s
    fault = r.kinds(EventKind.MOTION_FAULT)[0]
    assert fault.op_id == "op-1:stop" and fault.data["stop_confirmed"] is False
    assert "op-1:stop" not in r.driver.stop_request_ids


def test_stop_request_ids_is_pruned_once_the_stop_resolves(rig):
    """N2, fix round 1: nothing ever removed a resolved stop's delivery-tracking entry, so a unit that
    runs many tool changes over a long print would grow this dict without bound."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.device.stall_next_move(0)
    assert r.driver.feed(0, 400, 30.0, "op-1").ok
    assert r.run(lambda: r.driver.snapshot().slots[0].moving)
    assert r.driver.stop(0, "op-1:stop").ok
    assert "op-1:stop" in r.driver.stop_request_ids     # recorded while unresolved (R39/R48 need it)
    assert r.run(lambda: r.kinds(EventKind.MOTION_STOPPED))
    assert "op-1:stop" not in r.driver.stop_request_ids  # pruned once resolved


def test_assist_off_records_its_submission_handle_like_stop_does(rig):
    """N4, fix round 1: `stop()` records `stop_request_ids` for R39/R48 delivery tracking; assist-off
    did not, so a shutdown could not ask the transport whether those bytes reached the wire."""
    r = rig(config=Ace2Config(assist_mode=ASSIST_DEVICE_BOUNDED))
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.assist(0, True, "op-1", purpose="regulated_pull").ok
    assert r.run(lambda: r.driver.snapshot().slots[0].motion == "assisting")
    assert r.driver.assist(0, False, "op-1:off").ok
    assert "op-1:off" in r.driver.stop_request_ids


def test_on_connection_ignores_a_disconnect_from_an_obsolete_session(rig):
    """I3 / R41: a disconnect notice naming a session that is no longer the live one must be dropped,
    not applied to the current session's state."""
    r = rig()
    assert r.open().ok
    from openace.transport.session import ConnectionEvent
    stale = ConnectionEvent(r.driver.unit_id, r.driver.session.session - 1, False, "obsolete")
    r.driver.on_connection(stale)
    assert r.driver._connected is True
    assert not r.kinds(EventKind.CONNECTION_LOST)


# ------------------------------------------------- final-review fixes (I5, M4)


def test_a_malformed_identification_reply_is_a_named_refusal_not_an_exception(rig):
    """I5: identification runs inside a reactor callback, so it may never raise.

    A device answering `discover_device` with anything but an object, or with a UID that is not a
    number, is malformed device data -- a reason to refuse the unit by name, not to throw out of
    `reactor.register_async_callback` and into Klipper's reactor. The V1 codec passes `result` through
    unvalidated, so this shape really can arrive. The status path already answers "all unknown" to it.
    """
    from openace.interfaces.types import OpResult
    from openace.protocol.common import Response
    from openace.transport.session import Result

    class Session:
        """Answers every request immediately with one canned payload."""

        def __init__(self, payload):
            self.payload = payload
            self.closed = []
            self.session = 1

        def send(self, method, params, timeout, on_result=None, **kwargs):
            if on_result is not None:
                on_result(Result("ace0", 1, 1, method, None, Response(1, 0, "success", self.payload)))
            return OpResult(True, "req")

        def close(self, reason):
            self.closed.append(reason)

    def identify(payload):
        session = Session(payload)
        driver = Ace2Driver("ace0", session, Ace2Config())
        reports = []
        driver.profile.identity.identify(driver, reports.append)
        assert reports and not reports[0].ok
        assert session.closed                              # the unit is refused, not left half-open
        return reports[0].reason

    assert "answered discover_device with list" in identify(["not", "an", "object"])
    assert "firmware UID openACE cannot read" in identify({"uid1": "nope", "uid2": 0, "uid3": 0})


def test_a_second_assist_off_does_not_discard_the_first_stops_record(rig):
    """M4: the stop record carries the confirmation barrier and the op the outcome is reported under.

    Overwriting it would make `_on_stop_ack` ignore the first stop's acknowledgement, so its caller
    would hear neither a confirmation nor a fault and the slot's only evidence that motion ended would
    be the record that was thrown away.
    """
    r = rig(config=Ace2Config(assist_mode=ASSIST_DEVICE_BOUNDED))
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.assist(0, True, "op-1", purpose="regulated_pull").ok
    assert r.run(lambda: r.driver.snapshot().slots[0].motion == "assisting")
    assert r.driver.assist(0, False, "op-1:off").ok
    second = r.driver.assist(0, False, "op-2:off")
    assert not second.ok and "a stop is already in flight" in second.reason
    assert r.driver._stops[0].stop_op == "op-1:off"          # the first stop's record is intact


def test_a_reconnect_over_a_live_session_faults_the_move_it_was_carrying(rig):
    """I4, driver half: the disconnect names the session that ENDED.

    Comparing that against the transport's live counter dropped it, because `connect()` closes and
    then bumps the counter again before the marshalled notice runs. The move stayed on the books with
    nothing ever completing it, and the unit waited out its whole deadline for no reason.
    """
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.device.stall_next_move(0)
    assert r.driver.feed(0, 400, 30.0, "op-1").ok
    assert r.run(lambda: r.driver.snapshot().slots[0].moving)
    assert r.open().ok                                       # reopen over the live session
    r.marshal.drain()
    faults = r.kinds(EventKind.MOTION_FAULT)
    assert faults and faults[0].op_id == "op-1"
    assert faults[0].data["stop_confirmed"] is False
    assert r.kinds(EventKind.CONNECTION_LOST)
    assert 0 not in r.driver._moves                          # nothing is left waiting on a dead session


def test_slot_report_keeps_the_words_behind_the_presence_bools(rig):
    """D7: state 1 reports unidentified filament; absent evidence remains unknown."""
    r = rig()
    r.driver._apply_status({"status": "ready",
                            "slots": [{"index": 0, "slot_status": "ready", "status": "unknown", "filament_state": 1, "filament_word": "unknown"},
                                      {"index": 1, "slot_status": "ready", "status": "ready", "filament_state": 2, "filament_word": "identified"},
                                      {"index": 2, "slot_status": "ready", "status": "empty", "filament_state": 0, "filament_word": "empty"}]})
    report = r.driver.slot_report()
    assert [e["index"] for e in report] == [0, 1, 2, 3]
    assert report[0].pop("telemetry")["classification"] == "indeterminate"
    assert report[0] == {"index": 0, "present": True, "has_identity": False, "firmware_identified": False, "motion": "idle",
                         "slot_state": "ready", "filament": "unknown", "filament_state": 1}
    assert report[1]["present"] is True and report[1]["filament"] == "identified"
    assert report[2]["present"] is False and report[2]["filament"] == "empty"
    assert report[3]["present"] is None and report[3]["filament"] is None      # the device did not describe it
    assert r.driver.snapshot().slots[0].present is True
    assert r.driver.snapshot().slots[3].present is None


def test_buffer_assist_ack_idle_ownership_polling_and_confirmed_off(rig):
    from openace.drivers.ace2 import ASSIST_BUFFER
    r = rig(config=Ace2Config(assist_mode=ASSIST_BUFFER, max_feed_s=0.1))
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.assist(0, True, 'buffer-1:start', purpose="regulated_pull").ok
    assert r.run(lambda: r.kinds(EventKind.ASSIST_READY))
    assert r.kinds(EventKind.ASSIST_READY)[0].op_id == 'buffer-1:start'
    # A full regulated buffer may report idle. Idle is not assist disabled.
    r.device.slots[0].state = 'ready'
    assert r.run(lambda: r.driver.snapshot().slots[0].motion == 'idle')
    r.driver._now = lambda: 1000000000000.0
    r.driver._expire_moves()
    assert 0 in r.driver._moves and not r.kinds(EventKind.MOTION_DONE)
    assert r.driver.has_active_operation()
    assert not r.driver.feed(0, 5, 10, "conflict").ok
    assert r.driver.next_poll_interval() >= 2
    assert not r.driver.capabilities().assist.bounded
    assert not r.driver.capabilities().stop_survives_disconnect
    r.driver._now = time.monotonic  # restore a progressing clock for timed stop observations
    assert r.driver.assist(0, False, 'off').ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_STOPPED))
    assert not r.driver._moves and not r.device.slots[0].assist


def test_assist_off_is_available_even_when_start_is_disabled(rig):
    r = rig()
    assert r.open().ok
    assert not r.driver.assist(0, True, 'on', purpose="regulated_pull").ok
    assert r.driver.assist(0, False, 'off').ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_STOPPED))


def test_buffer_status_failure_faults_the_owner_without_stop_evidence(rig):
    from openace.drivers.ace2 import ASSIST_BUFFER
    from openace.transport.session import Result
    r = rig(config=Ace2Config(assist_mode=ASSIST_BUFFER))
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.assist(0, True, 'buffer:start', purpose="regulated_pull").ok
    assert r.run(lambda: r.kinds(EventKind.ASSIST_READY))
    # One or two failed polls are tolerated (live 2026-09-20: a single 3 s timeout ended a print);
    # the third consecutive failure faults the owner without stop evidence.
    for n in range(1, r.driver.STATUS_FAILURE_TOLERANCE):
        r.driver._on_status(100 + n, Result('ace0', r.session.session, 100 + n, 'get_status', None, error='USB timeout'))
        assert not r.kinds(EventKind.MOTION_FAULT), "faulted after %d failed poll(s)" % n
    r.driver._on_status(200, Result('ace0', r.session.session, 200, 'get_status', None, error='USB timeout'))
    fault = r.kinds(EventKind.MOTION_FAULT)[-1]
    assert fault.op_id == 'buffer:start' and fault.data['stop_confirmed'] is False


def test_repeated_status_admission_failure_faults_active_assist(rig, monkeypatch):
    from openace.drivers.ace2 import ASSIST_BUFFER
    from openace.transport.session import Result, ERR_NO_ID
    r = rig(config=Ace2Config(assist_mode=ASSIST_BUFFER))
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.assist(0, True, 'buffer:start', purpose="regulated_pull").ok
    assert r.run(lambda: r.kinds(EventKind.ASSIST_READY))
    send = r.session.send
    def unavailable(method, *args, **kwargs):
        if method == 'get_status':
            return Result('ace0', r.session.session, 0, method, None, error=ERR_NO_ID)
        return send(method, *args, **kwargs)
    monkeypatch.setattr(r.session, 'send', unavailable)
    r.driver._status_in_flight = False
    before = len(r.kinds(EventKind.MOTION_FAULT))
    for _ in range(r.driver.STATUS_FAILURE_TOLERANCE - 1):
        r.driver.poll()
        assert len(r.kinds(EventKind.MOTION_FAULT)) == before
    r.driver.poll()
    fault = r.kinds(EventKind.MOTION_FAULT)[-1]
    assert fault.op_id == 'buffer:start'
    assert fault.data['stop_confirmed'] is False
    assert ERR_NO_ID in fault.data['reason']


def test_the_units_own_preload_on_an_idle_slot_is_not_motion_after_a_stop(rig):
    """Operator (2026-09-20): a spool removed and re-inserted mid-print is pulled to its ready
    position by the ACE itself ('preloading'); that must not read as motion after openACE's stop."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.feed(0, 20, 10.0, "op-1").ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_DONE))
    assert r.driver.stop(0, "op-1:stop").ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_STOPPED))
    faults = len(r.kinds(EventKind.MOTION_FAULT))
    r.driver._apply_status({"status": "busy",
                            "slots": [{"index": 0, "slot_status": "preloading", "status": "ready", "filament_state": 2, "filament_word": "identified"}]},
                           poll_id=r.driver._poll + 1)
    r.driver._apply_status({"status": "ready",
                            "slots": [{"index": 0, "slot_status": "ready", "status": "ready", "filament_state": 2, "filament_word": "identified"}]},
                           poll_id=r.driver._poll + 2)
    assert len(r.kinds(EventKind.MOTION_FAULT)) == faults
    assert not r.driver.snapshot().fault and 0 not in r.driver._unexpected_motion
    r.driver._apply_status({"status": "busy",
                            "slots": [{"index": 0, "slot_status": "feeding", "status": "ready", "filament_state": 2, "filament_word": "identified"}]},
                           poll_id=r.driver._poll + 3)
    assert len(r.kinds(EventKind.MOTION_FAULT)) == faults + 1      # real motion after a stop still faults


def test_presence_becoming_unknown_is_reported_without_a_removal(rig):
    """Codex (2026-09-22): a valid -> unknown presence transition (an unreadable filament word) left
    published inventory stale because no event carried it. SLOT_PRESENCE_CHANGED is tri-state and
    informational; SLOT_REMOVED keeps its known-edge meaning."""
    r = rig()
    assert r.open().ok
    r.device.insert(2, material="PLA")
    assert r.run(lambda: r.kinds(EventKind.SLOT_INSERTED))
    assert any(e.data == {"slot": 2, "present": True} for e in r.kinds(EventKind.SLOT_PRESENCE_CHANGED))
    r.device.set_filament_state(2, 99)                          # a word the protocol does not know
    assert r.run(lambda: any(e.data == {"slot": 2, "present": None} for e in r.kinds(EventKind.SLOT_PRESENCE_CHANGED)))
    assert r.driver.snapshot().slots[2].present is None
    assert not r.kinds(EventKind.SLOT_REMOVED)
    r.device.set_filament_state(2, 1)
    assert r.run(lambda: [e for e in r.kinds(EventKind.SLOT_PRESENCE_CHANGED) if e.data["slot"] == 2][-1].data["present"] is True)
    assert r.driver.snapshot().slots[2].present is True and not r.kinds(EventKind.SLOT_REMOVED)


def test_a_new_session_announces_presence_again_even_when_it_matches_the_old_one(rig):
    """Codex (2026-09-22): the snapshot resets to unknown on reconnect, so the comparison state must
    too; otherwise a first sample equal to the old session's last word publishes nothing and the
    inventory stays unknown."""
    r = rig()
    assert r.open().ok
    r.device.insert(1, material="PLA")
    assert r.run(lambda: any(e.data == {"slot": 1, "present": True} for e in r.kinds(EventKind.SLOT_PRESENCE_CHANGED)))
    before = len(r.kinds(EventKind.SLOT_PRESENCE_CHANGED))
    r.driver.on_connection(type("Ev", (), {"connected": False, "session": r.driver._session_id, "reason": "test"})())
    r.driver.on_connection(type("Ev", (), {"connected": True, "session": r.driver._session_id + 1, "reason": "test"})())
    assert r.driver.snapshot().slots[1].present is None
    assert r.run(lambda: len(r.kinds(EventKind.SLOT_PRESENCE_CHANGED)) > before
                 and r.kinds(EventKind.SLOT_PRESENCE_CHANGED)[-1].data.get("present") is not None)
    assert r.driver.snapshot().slots[1].present is True


def test_a_feed_regardless_of_the_flag_is_tracked_motion_not_motion_after_a_stop(rig):
    """Hardware 2026-12-07 (OPENACE_UNIT_FEED, H0): the untracked feed was stopped as unexpected motion within
    about a second, under the slot's previous op id, and moved 7-27 of 300 mm. It is now a tracked move."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.feed(0, 20, 10.0, "op-1").ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_DONE))
    assert r.driver.stop(0, "op-1:stop").ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_STOPPED))
    faults = len(r.kinds(EventKind.MOTION_FAULT))
    done = len(r.kinds(EventKind.MOTION_DONE))
    assert r.driver.feed_regardless(0, 40, 30.0, "ace-feed-1").ok
    assert 0 in r.driver._moves and r.driver._moves[0].op_id == "ace-feed-1"
    r.driver._apply_status({"status": "busy",
                            "slots": [{"index": 0, "slot_status": "feeding", "status": "ready", "filament_state": 2,
                                       "filament_word": "identified"}]}, poll_id=r.driver._poll + 1)
    assert len(r.kinds(EventKind.MOTION_FAULT)) == faults
    assert 0 not in r.driver._unexpected_motion
    assert r.run(lambda: len(r.kinds(EventKind.MOTION_DONE)) > done)
    assert r.kinds(EventKind.MOTION_DONE)[-1].op_id == "ace-feed-1"
