"""RB-31: the runout tail advance belongs to the assist it replaces; a tail openACE left held is released.

The ACE 2 driver over the pty rig. Status is INJECTED (`_apply_status`) and never polled from the
emulator: the emulator's `feed_assist_count` only ever grows, so a real poll would contradict the count
a test sets. Acks and replies are delivered with `marshal.drain()`/`wait()`, which never poll. Time is
one shift clock shared by the session (write times) and the driver, advanced by the test.
"""
import dataclasses
import logging
import threading
import time

import pytest

from openace.drivers.ace2 import Ace2Config
from openace.drivers.runtime import ASSIST_BUFFER, _Move
from openace.interfaces.types import EventKind, OpResult, STOP_CONFIRMED
from openace.transport.session import ConnectionEvent
from tests.drivers.test_ace2_driver import Rig


class ShiftClock:
    """Real monotonic time plus an offset the test moves forward. Never frozen: the transport's own
    threads wait on it."""

    def __init__(self):
        self.offset = 0.0

    def __call__(self):
        return time.monotonic() + self.offset

    def advance(self, seconds):
        self.offset += seconds


@pytest.fixture
def rig():
    made = []

    def make(**config):
        clock = ShiftClock()
        r = Rig(config=Ace2Config(assist_mode=ASSIST_BUFFER, **config), clock=clock)
        r.clock = clock
        r.device.insert(0)
        r.device.insert(1)
        made.append(r)
        assert r.open().ok
        r.marshal.drain()
        return r
    yield make
    for r in made:
        r.close()


def inject(r, word="ready", count=0, present0=False, word1="ready"):
    """One status sample: slot 0 as `word` (empty unless `present0`), slot 1 present and `word1`."""
    r.driver._poll += 1
    slots = [{"index": 0, "slot_status": word, "status": "ready", "filament_state": 2 if present0 else 0},
             {"index": 1, "slot_status": word1, "status": "ready", "filament_state": 2},
             {"index": 2, "slot_status": "ready", "status": "ready", "filament_state": 0},
             {"index": 3, "slot_status": "ready", "status": "ready", "filament_state": 0}]
    r.driver._apply_status({"status": "ready", "slots": slots, "feed_assist_count": count,
                            "cont_assist_time": 0.0}, poll_id=r.driver._poll)


def spy_sends(r):
    sent = []
    real = r.driver.session.send

    def send(method, params, timeout_s, on_result=None, op_id=None, priority=False, parent_op=None):
        accepted = real(method, params, timeout_s, on_result, op_id=op_id, priority=priority, parent_op=parent_op)
        sent.append((method, dict(params or {}), op_id, parent_op, getattr(accepted, "handle", None)))
        return accepted
    r.driver.session.send = send
    return sent


def feeds(sent, slot=0):
    return [s for s in sent if s[0] == "feed_filament" and s[1].get("index") == slot]


def armed(r):
    """The print's buffer assist on slot 0, its spool ran out, the watch armed and engaged."""
    assert r.driver.assist(0, True, "own:start", purpose="regulated_pull").ok
    assert r.marshal.wait(lambda: any(e.kind == EventKind.ASSIST_READY for e in r.events))
    inject(r, "assisting", 1, present0=True)
    inject(r, "assisting", 1)                         # the slot sensor clears: SLOT_REMOVED
    r.driver.watch_spent_slot(0)
    inject(r, "assisting", 1)
    assert r.driver._tail_watch is not None and r.driver._tail_watch["engaged"]


def confirm_stop(r, slot=0, count=1):
    """Drive the ACE 2 stop to confirmation: immediate ack, the delayed duplicate, two quiet idle samples."""
    stop = r.driver._stops[slot]
    assert r.marshal.wait(lambda: stop.stop_barrier >= 0)
    r.clock.advance(0.5)
    r.driver.service_stops()
    guard = r.driver._guards[slot]
    assert r.marshal.wait(lambda: guard.required_stops_issued and stop.stop_barrier >= 0)
    for _ in range(3):
        inject(r, "ready", count)
        r.clock.advance(0.3)
        if slot not in r.driver._stops:
            break
    assert slot not in r.driver._stops
    assert r.driver._stop_verdicts[stop.stop_op][2] == STOP_CONFIRMED
    assert r.marshal.wait(lambda: slot not in r.driver._captures)      # the stop's travel read


def unexpected(r):
    return [e for e in r.events if e.kind == EventKind.MOTION_FAULT and e.data.get("unexpected_motion")]


def test_ordering_b_a_confirmed_stop_then_the_count_drops_sends_no_advance(rig, caplog):
    r = rig()
    armed(r)
    sent = spy_sends(r)
    with caplog.at_level(logging.INFO):
        assert r.driver.stop(0, "own:off").ok
        confirm_stop(r)                                   # count still 1 through the confirmation
        inject(r, "ready", 0)                             # ... then the count drops
        inject(r, "ready", 0)                             # (ab44abd sends the advance here: its motion
                                                          # would then be judged motion after the stop)
    r.marshal.drain()
    assert not feeds(sent)
    assert not unexpected(r) and 0 not in r.driver._unexpected_motion
    assert r.driver.snapshot().fault is None
    assert r.driver._tail_watch is None
    assert r.driver.holds_tail(0)
    assert "before the unit let go; the tail was not advanced" in caplog.text
    assert "(stopped by openACE)" in caplog.text


def test_ordering_a_the_count_drops_while_the_stop_is_pending(rig):
    r = rig()
    armed(r)
    sent = spy_sends(r)
    assert r.driver.stop(0, "own:off").ok
    assert r.marshal.wait(lambda: r.driver._stops[0].stop_barrier >= 0)
    inject(r, "ready", 0)                                 # disarmed at the stop, before confirmation
    confirm_stop(r, count=0)
    r.marshal.drain()
    assert not feeds(sent)
    assert not unexpected(r)
    assert r.driver.holds_tail(0)


def test_a_normal_runout_advances_once_under_the_assist_token_and_logs_nothing_false(rig, caplog):
    r = rig()
    armed(r)
    sent = spy_sends(r)
    inject(r, "ready", 1)                                 # between bursts: still engaged
    assert not feeds(sent)
    inject(r, "ready", 0)                                 # the unit lets go
    advance = feeds(sent)
    assert len(advance) == 1
    assert advance[0][1]["length"] == 100
    assert advance[0][2] == "own:tail-advance" and advance[0][3] == "own"
    inject(r, "ready", 0)
    assert len(feeds(sent)) == 1                          # once
    assert r.marshal.wait(lambda: r.driver._tail_watch is not None
                          and r.driver._tail_watch.get("reply_poll") is not None)
    inject(r, "feeding", 0)
    assert not [e for e in r.events if e.kind == EventKind.MOTION_FAULT]
    assert r.driver._moves[0].kind == "assisting"          # its samples land under the live assist
    inject(r, "ready", 0)                                 # the advance is known done: the watch ends
    assert r.driver._tail_watch is None
    with caplog.at_level(logging.INFO):
        assert r.driver.stop(0, "own:off").ok             # the head-sensor pause stops the assist
    assert "the tail was not advanced" not in caplog.text
    assert not r.driver.holds_tail(0)


def test_a_spool_put_back_ends_the_watch(rig):
    r = rig()
    armed(r)
    inject(r, "ready", 1, present0=True)
    inject(r, "ready", 1, present0=True)                  # the watch reads the level the sample before set
    assert r.driver._tail_watch is None


def test_the_unit_ends_the_assist_with_an_error_then_lets_go(rig):
    r = rig()
    armed(r)
    sent = spy_sends(r)
    inject(r, "assist_error", 1)                          # the record is dropped, fault under own:start
    assert 0 not in r.driver._moves
    inject(r, "ready", 0)
    assert len(feeds(sent)) == 1
    inject(r, "feeding", 0)
    assert not unexpected(r)


@pytest.mark.parametrize("how", ["stop", "abort"])
def test_a_stop_or_an_abort_cancels_an_unwritten_advance_and_the_tail_is_noted_held(rig, how):
    """The advance waits behind a request blocked in the writer; a stop of the assist (its own
    `_end_tail_watch` cancel) or the coordinator's abort (`cancel_pending` of the assist's token) drops
    it before it is written."""
    r = rig()
    armed(r)
    gate, entered = threading.Event(), threading.Event()
    worker = r.driver.session._worker
    real_write = worker.port.write

    def blocked(data):
        entered.set()
        assert gate.wait(5)
        return real_write(data)
    worker.port.write = blocked
    try:
        r.driver.session.send("get_status", {}, 30.0)     # committed, blocked in the write
        assert entered.wait(2)
        inject(r, "ready", 0)                             # the advance queues behind it
        assert r.driver._tail_watch["advanced"]
        if how == "abort":
            assert r.driver.cancel_pending("own") >= 1
        assert r.driver.stop(0, "own:off").ok
    finally:
        gate.set()
    assert r.marshal.wait(lambda: r.driver._stops[0].stop_barrier >= 0)
    time.sleep(0.2)
    r.marshal.drain()
    assert not [m for m in r.device.moves if m[0] == 0 and m[1] == 100]
    assert r.driver.holds_tail(0)


def test_a_stop_after_the_ack_but_before_the_advance_is_known_done_notes_it_held(rig):
    r = rig()
    armed(r)
    inject(r, "ready", 0)
    assert r.marshal.wait(lambda: r.driver._tail_watch.get("reply_poll") is not None)
    inject(r, "feeding", 0)                               # running, not yet seen to finish
    assert r.driver.stop(0, "own:off").ok
    assert r.driver.holds_tail(0)


def test_a_stop_in_the_same_poll_waits_out_the_advance_setup_window(rig):
    """S2: the advance is the slot's start, so the ACE 2 duplicate stop is not due inside its 300 ms."""
    r = rig()
    armed(r)
    sent = spy_sends(r)
    inject(r, "ready", 0)
    handle = next(s[4] for s in sent if s[2] == "own:tail-advance")
    assert r.driver._last_start[0] == handle               # the advance is the slot's start
    assert r.marshal.wait(lambda: r.driver.session.delivery_time(handle) is not None)
    written = r.driver.session.delivery_time(handle)
    at = lambda t: setattr(r.clock, "offset", written + t - time.monotonic())   # now == write time + t
    at(0.1)
    assert r.driver.stop(0, "own:off").ok
    assert r.marshal.wait(lambda: r.driver._stops[0].stop_barrier >= 0)
    at(0.1)
    r.driver.service_stops()
    at(0.25)
    r.driver.service_stops()
    assert not r.driver._guards[0].required_stops_issued
    at(0.35)
    r.driver.service_stops()
    assert r.driver._guards[0].required_stops_issued
    assert r.driver.holds_tail(0)                          # cut short in its setup window


@pytest.mark.parametrize("busy", ["stop", "obligation", "unexpected", "move", "capture"])
def test_another_slot_with_work_in_flight_defers_the_advance(rig, busy):
    r = rig()
    armed(r)
    sent = spy_sends(r)
    d = r.driver
    if busy == "stop":
        d._stops[1] = _Move("other:stop", "stopping", time.monotonic() + 99, slot=1, stopping=True)
    elif busy == "obligation":
        d._stop_obligations.add(1)
    elif busy == "unexpected":
        d._unexpected_motion.add(1)
    elif busy == "move":
        d._moves[1] = _Move("other:feed", "feeding", time.monotonic() + 99, slot=1)
    else:
        d._captures[1] = ("x", "y", "other:feed")
    inject(r, "ready", 0)
    assert not feeds(sent) and d._tail_watch is not None
    d._stops.pop(1, None)
    d._stop_obligations.discard(1)
    d._unexpected_motion.discard(1)
    d._moves.pop(1, None)
    d._captures.pop(1, None)
    inject(r, "ready", 0)
    assert len(feeds(sent)) == 1


def test_a_later_move_on_the_slot_ends_the_watch_without_noting_it_held(rig):
    r = rig()
    armed(r)
    sent = spy_sends(r)
    inject(r, "assist_error", 1)                          # the assist record is gone
    assert r.driver.feed_regardless(0, 20, 10.0, "person:feed").ok
    assert r.driver._tail_watch is None
    inject(r, "ready", 0)
    assert [s for s in feeds(sent) if s[2] != "person:feed"] == []
    assert not r.driver.holds_tail(0)


def test_clearing_an_error_keeps_a_held_tail(rig):
    """S3: a 1 mm unwind does not free a gripped tail; recovery's error clear must not forget it."""
    r = rig()
    held(r)
    inject(r, "assist_error", 0)                          # an error after the stop: a stop goes out
    assert r.marshal.wait(lambda: 0 not in r.driver._stops or r.driver._stops[0].stop_barrier >= 0)
    assert r.driver.recover_error(0, "rec:clear").ok
    assert r.driver.holds_tail(0)


def test_another_tracked_move_takes_the_slot_over_and_drops_a_held_tail(rig):
    """An unload's pull-back, or a person's OPENACE_UNIT_FEED: openACE is handling the slot itself."""
    r = rig()
    held(r)
    assert r.driver.feed_regardless(0, 20, 10.0, "person:feed").ok
    assert not r.driver.holds_tail(0) and 0 not in r.driver._held_tails


def test_clearing_an_error_ends_the_watch_without_noting_it_held(rig):
    r = rig()
    armed(r)
    inject(r, "assist_error", 1)
    assert r.driver.recover_error(0, "rec:clear").ok
    assert r.driver._tail_watch is None
    assert not r.driver.holds_tail(0)


def test_a_disconnect_or_a_new_session_ends_the_watch_and_any_note(rig):
    r = rig()
    armed(r)
    sent = spy_sends(r)
    session = r.driver._session_id
    r.driver.on_connection(ConnectionEvent("ace0", session, False, "unplugged"))
    assert r.driver._tail_watch is None and not r.driver._held_tails
    r.driver.on_connection(ConnectionEvent("ace0", session + 1, True, "reconnected"))
    inject(r, "ready", 0)
    assert not feeds(sent)


def test_a_disconnect_forgets_a_held_tail(rig):
    r = rig()
    held(r)
    r.driver.on_connection(ConnectionEvent("ace0", r.driver._session_id, False, "unplugged"))
    assert not r.driver._held_tails and not r.driver.holds_tail(0)


def test_a_stop_from_before_the_watch_counts_as_openace_holding_the_slot(rig):
    """A3: a confirmed stop already on record for the slot when the unit lets go (no `stop()` call ended
    the watch) is openACE's, so nothing is advanced and the tail is noted held."""
    r = rig()
    armed(r)
    sent = spy_sends(r)
    r.driver._recent_stops[0] = ("earlier:stop", r.driver.session.session)
    inject(r, "ready", 0)
    assert not feeds(sent)
    assert r.driver._tail_watch is None and r.driver.holds_tail(0)


def test_a_watch_from_an_older_session_ends_at_the_next_sample(rig):
    r = rig()
    armed(r)
    sent = spy_sends(r)
    r.driver._session_id += 1
    inject(r, "ready", 0)
    assert r.driver._tail_watch is None and not feeds(sent)


def test_a_second_spent_slot_ends_the_first_watch_without_noting_it_held(rig, caplog):
    r = rig()
    armed(r)
    with caplog.at_level(logging.INFO):
        r.driver.watch_spent_slot(1)
    assert "(another slot ran out)" in caplog.text
    assert r.driver._tail_watch["slot"] == 1
    assert not r.driver.holds_tail(0)


def test_a_unit_that_cannot_feed_an_empty_slot_only_logs(rig):
    r = rig()
    r.driver.profile = dataclasses.replace(r.driver.profile, feeds_unflagged=False)
    armed(r)
    sent = spy_sends(r)
    inject(r, "ready", 0)
    assert not feeds(sent) and r.driver._tail_watch is None


def held(r):
    armed(r)
    assert r.driver.stop(0, "own:off").ok
    confirm_stop(r)
    assert r.driver.holds_tail(0)


def test_no_feed_counters_are_read_for_the_watch(rig):
    r = rig()
    sent = spy_sends(r)
    held(r)
    # The only read is the confirmed stop's own travel read; the watch reads nothing.
    assert [s[2] for s in sent if s[0] == "get_feed_info"] in ([], ["own:off"])


def test_the_release_is_one_tracked_worst_case_feed_and_a_confirmed_stop_after_it_drops_the_note(rig):
    r = rig()
    held(r)
    sent = spy_sends(r)
    assert r.driver.release_held_tail(0, 30.0, "sel:release-tail").ok
    release = feeds(sent)
    assert len(release) == 1 and release[0][1]["length"] == r.driver.TAIL_WORST_MM == 90
    assert release[0][3] == "sel"
    assert r.driver._moves[0].kind == "feeding"
    assert r.marshal.wait(lambda: r.driver._moves[0].acked)
    inject(r, "feeding", 0)
    inject(r, "ready", 0)
    assert r.marshal.wait(lambda: any(e.kind == EventKind.MOTION_DONE and e.op_id == "sel:release-tail"
                                      for e in r.events))
    assert r.driver._held_tails[0].done and 0 not in r.driver._moves
    assert r.driver.stop(0, "sel:release-tail:stop").ok          # origin None: the record is gone
    confirm_stop(r, count=0)
    assert not r.driver.holds_tail(0) and 0 not in r.driver._held_tails


def test_a_stop_still_confirming_keeps_the_note(rig):
    r = rig()
    held(r)
    assert r.driver.release_held_tail(0, 30.0, "sel:release-tail").ok
    assert r.marshal.wait(lambda: r.driver._moves[0].acked)
    inject(r, "feeding", 0)
    inject(r, "ready", 0)
    assert r.marshal.wait(lambda: r.driver._held_tails[0].done and 0 not in r.driver._captures)
    assert r.driver.stop(0, "sel:release-tail:stop").ok
    assert r.marshal.wait(lambda: r.driver._stops[0].stop_barrier >= 0)
    inject(r, "ready", 0)                                          # one sample: not yet confirmed
    assert 0 in r.driver._stops
    assert r.driver.holds_tail(0) and r.driver._held_tails[0].done


def test_an_unconfirmed_stop_after_the_release_keeps_the_note(rig):
    r = rig()
    held(r)
    assert r.driver.release_held_tail(0, 30.0, "sel:release-tail").ok
    assert r.marshal.wait(lambda: r.driver._moves[0].acked)
    inject(r, "feeding", 0)
    inject(r, "ready", 0)
    assert r.marshal.wait(lambda: r.driver._held_tails[0].done and 0 not in r.driver._captures)
    assert r.driver.stop(0, "sel:release-tail:stop").ok
    r.clock.advance(10_000)
    r.driver._expire_moves()                                       # the stop is never confirmed
    assert r.driver.holds_tail(0) and not r.driver._held_tails[0].done


def test_a_second_release_clears_done(rig):
    r = rig()
    held(r)
    assert r.driver.release_held_tail(0, 30.0, "sel:release-tail").ok
    assert r.marshal.wait(lambda: r.driver._moves[0].acked)
    inject(r, "feeding", 0)
    inject(r, "ready", 0)
    assert r.marshal.wait(lambda: r.driver._held_tails[0].done and 0 not in r.driver._captures)
    assert r.driver.release_held_tail(0, 30.0, "sel2:release-tail").ok
    assert not r.driver._held_tails[0].done


def test_a_faulted_release_keeps_the_note(rig):
    r = rig()
    held(r)
    assert r.driver.release_held_tail(0, 30.0, "sel:release-tail").ok
    assert r.marshal.wait(lambda: r.driver._moves[0].acked)
    inject(r, "feed_error", 0)
    assert r.driver.holds_tail(0) and not r.driver._held_tails[0].done


def test_a_refused_release_keeps_the_note(rig):
    r = rig()
    held(r)
    r.driver._stop_obligations.add(1)                              # the unit may not move
    out = r.driver.release_held_tail(0, 30.0, "sel:release-tail")
    assert not out.ok
    assert r.driver.holds_tail(0)


def test_the_note_is_for_its_session_and_its_spool(rig):
    r = rig()
    held(r)
    r.driver._session_id += 1
    assert not r.driver.holds_tail(0)
    r.driver._session_id -= 1
    assert r.driver.holds_tail(0)
    inject(r, "ready", 0, present0=True)                          # a new spool
    assert not r.driver.holds_tail(0)


def test_nothing_held_refuses_the_release_and_sends_nothing(rig):
    r = rig()
    sent = spy_sends(r)
    out = r.driver.release_held_tail(0, 30.0, "sel:release-tail")
    assert isinstance(out, OpResult) and not out.ok
    assert not feeds(sent)
