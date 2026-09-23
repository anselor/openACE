"""D18: a single, distance/deadline-budgeted continuation through the real helper."""
from dataclasses import replace

import pytest

from openace.coordinator.edge_feed import edge_feed
from openace.interfaces.types import Event, EventKind, OpResult
from openace.model.loaded import FilamentIdentity
from openace.model.topology import Destination

D = Destination("h0", "ace0", 0)


def run(rig, **hooks):
    c = rig["coord"]
    c._track_slot("edge-test", "ace0", 0)
    return edge_feed(c, D, "edge-test", **hooks)


def first_short(rig, after=None):
    unit, clock = rig["unit"], rig["clock"]
    original = unit.feed
    lengths = []

    def feed(slot, mm, timeout, sub):
        lengths.append((mm, timeout, sub))
        if len(lengths) == 1:
            # Model the observed early successful completion without inventing travelled distance.
            def done():
                unit._emit(EventKind.MOTION_DONE, sub, {"slot": slot})
                if after:
                    after()
            clock.schedule(clock.now() + .1, done)
            return OpResult(True, sub)
        unit.filament_reaches_head_at_mm[slot] = 50
        return original(slot, mm, timeout, sub)
    unit.feed = feed
    return lengths


def test_second_edge_uses_only_reserved_tail_with_unique_ids_and_one_stop_each(rig):
    lengths = first_short(rig)
    events = []
    result = run(rig, on_attempt=lambda sub, mm: events.append((sub, mm)) or sub,
                 on_done=lambda token: events.append((token, "done")))
    assert result.ok, result.reason
    assert [x[0] for x in lengths] == [1000, 200]
    assert lengths[1][1] < lengths[0][1]
    assert lengths[0][2] != lengths[1][2]
    assert len([c for c in rig["unit"].calls if c[0] == "stop"]) == 2
    assert [a["outcome"] for a in result.attempts] == ["done", "done"]
    assert len(events) == 4


def test_first_arrival_needs_no_continuation(rig):
    result = run(rig)
    assert result.ok
    assert [a["length_mm"] for a in result.attempts] == [1000]


def test_zero_retry_preserves_one_full_bound(rig):
    rig["coord"].config.feed_retry_mm = 0
    assert run(rig).ok
    assert rig["unit"].moves[0][2] == 1200


@pytest.mark.parametrize("tail", [-1, 1200, 1201, 1.5, True])
def test_invalid_tail_refuses_before_motion(rig, tail):
    rig["coord"].config.feed_retry_mm = tail
    assert not run(rig).ok
    assert not rig["unit"].moves


@pytest.mark.parametrize("change", ["remove", "identity", "configured_identity", "disconnect", "reconnect",
                                    "printer_session", "unknown_inlet", "unknown_presence", "abort"])
def test_continuation_requires_all_fresh_contracts(rig, change):
    unit, printer, coord = rig["unit"], rig["printer"], rig["coord"]
    original_snapshot = unit.snapshot

    def changed():
        if change == "remove":
            unit.remove(0)
        elif change == "identity":
            unit.insert(0, FilamentIdentity("PETG", "#000000", 240, 80))
        elif change == "configured_identity":
            coord.identities["ace0:0"] = FilamentIdentity("PETG", "#000000", 240, 80)
        elif change == "disconnect":
            unit.disconnect()
        elif change == "reconnect":
            unit.reconnect()
        elif change == "printer_session":
            printer._session += 1
        elif change == "unknown_inlet":
            printer.read_presence = lambda head: None
        elif change == "unknown_presence":
            def snapshot():
                snap = original_snapshot()
                return replace(snap, slots=[replace(s, present=None) if s.index == 0 else s for s in snap.slots])
            unit.snapshot = snapshot
        elif change == "abort":
            coord.request_abort("operator")
    lengths = first_short(rig, changed)
    result = run(rig)
    assert not result.ok, result.reason
    assert len(lengths) == 1


def test_arrival_during_stop_never_feeds_again(rig):
    lengths = first_short(rig)
    stop = rig["unit"].stop
    def stop_and_arrive(slot, sub):
        rig["printer"].set_sensor("h0", True)
        return stop(slot, sub)
    rig["unit"].stop = stop_and_arrive
    assert run(rig).ok
    assert len(lengths) == 1


@pytest.mark.parametrize("failure", ["rejected", "fault", "exception", "timeout", "stop_rejected"])
def test_motion_failure_never_retries_and_accounts_uncertainty(rig, failure):
    unit, coord = rig["unit"], rig["coord"]
    done, rejected = [], []
    if failure == "rejected":
        unit.feed = lambda slot, mm, timeout, sub: OpResult(False, sub, "NAK")
    elif failure == "fault":
        unit.set_fault(0, "stall")
    elif failure == "exception":
        def feed(*args):
            raise RuntimeError("transport")
        unit.feed = feed
    elif failure == "timeout":
        unit.feed = lambda slot, mm, timeout, sub: OpResult(True, sub)
        coord.config.feed_timeout_s = .2
    else:
        first_short(rig)
        unit.stop = lambda slot, sub: OpResult(False, sub, "NAK")
    result = run(rig, on_attempt=lambda sub, mm: sub, on_done=done.append,
                 on_rejected=rejected.append)
    assert not result.ok
    assert len(result.attempts) == 1
    assert not done
    assert bool(rejected) is (failure == "rejected")
    assert result.attempts[0]["outcome"] == ("rejected" if failure == "rejected" else "uncertain")


def test_stop_confirmation_cannot_extend_absolute_deadline(rig):
    c, unit, clock = rig["coord"], rig["unit"], rig["clock"]
    c.config.feed_timeout_s = .3
    lengths = first_short(rig)
    unit.stop = lambda slot, sub: OpResult(True, sub)  # accepted; never confirms
    start = clock.now()
    assert not run(rig).ok
    assert clock.now() - start <= .35
    assert len(lengths) == 1
    assert c.stop_pending["ace0"]


def test_two_done_without_sensor_exhausts_distance_not_third_attempt(rig):
    unit = rig["unit"]
    calls = []
    def feed(slot, mm, timeout, sub):
        calls.append(mm)
        unit._emit(EventKind.MOTION_DONE, sub, {"slot": slot})
        return OpResult(True, sub)
    unit.feed = feed
    result = run(rig)
    assert not result.ok and "budget exhausted" in result.reason
    assert calls == [1000, 200]
    assert sum(calls) == rig["coord"].config.feed_to_sensor_mm


def test_synchronous_sensor_edge_is_armed_before_feed(rig):
    def feed(slot, mm, timeout, sub):
        rig["printer"].set_sensor("h0", True)
        return OpResult(True, sub)
    rig["unit"].feed = feed
    assert run(rig).ok


def test_old_session_or_old_sequence_events_do_not_complete_feed(rig):
    c, unit, printer = rig["coord"], rig["unit"], rig["printer"]
    c.config.feed_timeout_s = .2
    def feed(slot, mm, timeout, sub):
        u, p = unit.snapshot(), printer.snapshot()
        c.scheduler.deliver(Event(EventKind.MOTION_DONE, unit.unit_id, u.session - 1, u.seq + 1, sub))
        c.scheduler.deliver(Event(EventKind.MOTION_DONE, unit.unit_id, u.session, u.seq, sub))
        c.scheduler.deliver(Event(EventKind.SENSOR_CHANGED, "printer", p.session - 1, p.seq + 1, None,
                                  {"head": "h0", "present": True}))
        return OpResult(True, sub)
    unit.feed = feed
    assert not run(rig).ok
    assert len(c.edge_feed_status["attempts"]) == 1


def test_second_attempt_gets_remaining_time_after_delayed_confirmed_stop(rig):
    unit, c, clock = rig["unit"], rig["coord"], rig["clock"]
    c.config.feed_timeout_s = 1.0
    lengths = first_short(rig)
    stop = unit.stop
    count = []
    def delayed(slot, sub):
        count.append(sub)
        if len(count) == 1:
            clock.schedule(clock.now() + .3, lambda: stop(slot, sub))
            return OpResult(True, sub)
        return stop(slot, sub)
    unit.stop = delayed
    assert run(rig).ok
    assert len(lengths) == 2
    assert .5 <= lengths[1][1] <= .61
    assert clock.now() <= 1.0


def test_second_attempt_timeout_is_not_a_new_full_window(rig):
    unit, c, clock = rig["unit"], rig["coord"], rig["clock"]
    c.config.feed_timeout_s = .5
    original = first_short(rig)
    feed = unit.feed
    def second_hangs(slot, mm, timeout, sub):
        if original:
            original.append((mm, timeout, sub))
            return OpResult(True, sub)
        return feed(slot, mm, timeout, sub)
    unit.feed = second_hangs
    assert not run(rig).ok
    assert len(original) == 2
    assert clock.now() <= .55


def test_unknown_or_unqualified_inlet_refuses_before_feed(rig):
    rig["printer"].read_presence = lambda head: None
    assert not run(rig).ok
    assert rig["unit"].moves == []
    rig["printer"].read_presence = lambda head: False
    caps = rig["printer"].capabilities()
    rig["printer"].capabilities = lambda: replace(caps, heads=dict(caps.heads, h0=replace(caps.heads["h0"], toolhead_sensor=False)))
    assert not run(rig).ok
    assert rig["unit"].moves == []


def test_source_motion_fault_after_stop_blocks_continuation(rig):
    lengths = first_short(rig)
    original = rig["unit"].stop
    def failed_after_stop(slot, sub):
        reply = original(slot, sub)
        rig["unit"]._motion[slot] = "error"
        return reply
    rig["unit"].stop = failed_after_stop
    assert not run(rig).ok
    assert len(lengths) == 1
