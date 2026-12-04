"""Transport tests over a real pty, through the real pyserial port and the real codecs."""
import threading
import time
import types

import pytest

from openace.protocol.v1 import V1Framing
from openace.protocol.v2 import Cmd, V2Framing
from openace.transport.serial_port import open_port
from openace.transport.session import (ERR_DISCONNECTED, ERR_NO_ID, ERR_NOT_CONNECTED,
                                       ERR_QUEUE_FULL, ERR_TIMEOUT, SerialSession)
from openace.interfaces.types import OpResult
from tests.emulator.ace_frames import EchoDevice
from tests.emulator.pty_link import PtyLink
from tests.klipper.loader import load_extra


class Marshal:
    """Stands in for `reactor.register_async_callback`: nothing runs until the test drains it."""

    def __init__(self):
        self._lock = threading.Lock()
        self._queue = []

    def __call__(self, fn):
        with self._lock:
            self._queue.append(fn)

    def drain(self):
        with self._lock:
            pending, self._queue = self._queue, []
        for fn in pending:
            fn()
        return len(pending)

    def wait(self, predicate, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.drain()
            if predicate():
                return True
            time.sleep(0.01)
        self.drain()
        return predicate()


@pytest.fixture
def link_factory():
    links = []

    def make(generation):
        link = PtyLink(EchoDevice(generation))
        links.append(link)
        return link
    yield make
    for link in links:
        link.close()


def make_session(link, generation, marshal, **kwargs):
    framing = V2Framing() if generation == "ace2" else V1Framing()
    events = []
    session = SerialSession("ace0", framing, lambda: open_port(link.path, generation), marshal,
                            on_connection=events.append, tick_s=0.01, **kwargs)
    return session, events


def connect(session, marshal):
    """`connect()` opens the port on the worker (R7), so a test waits for the outcome."""
    ready = []
    session.connect(lambda ok, reason: ready.append((ok, reason)))
    assert marshal.wait(lambda: ready), "the session never reported an open outcome"
    assert ready[0][0], ready[0][1]
    return session


@pytest.mark.parametrize("generation", ["ace2", "ace"])
def test_a_request_is_answered_through_the_real_codec(link_factory, generation):
    marshal = Marshal()
    link = link_factory(generation)
    session, events = make_session(link, generation, marshal)
    connect(session, marshal)
    try:
        results = []
        assert session.send("get_status", {}, 2.0, results.append, op_id="op-1").ok
        assert marshal.wait(lambda: results)
        assert results[0].ok and results[0].method == "get_status" and results[0].op_id == "op-1"
        assert results[0].session == session.session
        assert events[0].connected is True
    finally:
        session.close()
    marshal.drain()                       # the close event is marshalled like every other result
    assert events[-1].connected is False


@pytest.mark.parametrize("generation", ["ace2", "ace"])
def test_concurrent_requests_are_correlated_by_id(link_factory, generation):
    marshal = Marshal()
    link = link_factory(generation)
    session, _ = make_session(link, generation, marshal)
    connect(session, marshal)
    try:
        results = []
        methods = ["get_status", "get_info", "get_temp"] if generation == "ace2" else \
                  ["get_status", "get_info"]
        ids = [session.send(m, {}, 2.0, results.append).request_id for m in methods]
        assert marshal.wait(lambda: len(results) == len(methods))
        assert sorted(r.request_id for r in results) == sorted(ids)
        assert [r.response.id for r in results] == [r.request_id for r in results]
        assert len(set(ids)) == len(ids)                      # every in-flight request had its own id
    finally:
        session.close()


def test_leading_garbage_and_a_split_frame_do_not_break_decoding(link_factory):
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        link.faults.garbage_before = b"\x00\x01\xFF\xFF\xAA"   # noise ending in a false preamble start
        link.faults.split_next = 1
        link.faults.split_delay_s = 0.02
        results = []
        session.send("get_status", {}, 3.0, results.append)
        assert marshal.wait(lambda: results)
        assert results[0].ok
    finally:
        session.close()


def test_a_corrupt_crc_is_dropped_and_the_request_hits_its_deadline(link_factory):
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        link.faults.corrupt_crc_next = 1
        results = []
        session.send("get_status", {}, 0.3, results.append)
        assert marshal.wait(lambda: results)
        assert results[0].error == ERR_TIMEOUT and results[0].response is None
        assert link.device.seen                                # the device did answer; the CRC was wrong
    finally:
        session.close()


def test_a_truncated_frame_is_not_completed_by_the_next_one(link_factory):
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        link.faults.truncate_next = 1
        first, second = [], []
        session.send("get_status", {}, 0.4, first.append)
        assert marshal.wait(lambda: first)
        assert first[0].error == ERR_TIMEOUT
        session.send("get_info", {}, 2.0, second.append)
        assert marshal.wait(lambda: second)
        assert second[0].ok and second[0].method == "get_info"
    finally:
        session.close()


def test_a_dropped_response_expires_without_blocking_later_requests(link_factory):
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        link.faults.drop_next = 1
        lost, later = [], []
        session.send("get_status", {}, 0.2, lost.append)
        assert marshal.wait(lambda: lost)
        assert lost[0].error == ERR_TIMEOUT
        session.send("get_info", {}, 2.0, later.append)
        assert marshal.wait(lambda: later)
        assert later[0].ok
    finally:
        session.close()


def test_a_disconnect_mid_request_fails_it_and_closes_the_session(link_factory):
    marshal = Marshal()
    link = link_factory("ace2")
    session, events = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        link.faults.drop_next = 1
        results = []
        session.send("get_status", {}, 5.0, results.append)
        time.sleep(0.05)
        link.disconnect()
        assert marshal.wait(lambda: len(events) > 1)
        # The request's own failure is NOT delivered (R41): `_lose` bumps the session first, so that
        # result belongs to a session that is already past. What reaches the driver is the DISCONNECT,
        # once, and the driver fails its own outstanding work from that.
        assert results == []
        assert events[-1].connected is False and session.connected is False
        # A send after the loss is refused immediately rather than queued into a dead port.
        assert session.send("get_info", {}, 1.0).error == ERR_NOT_CONNECTED
    finally:
        session.close()


def test_a_reconnect_mints_a_new_session_and_the_old_ones_answer_cannot_complete_it(link_factory):
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    first = session.session
    stale = []
    link.faults.drop_next = 1
    session.send("get_status", {}, 5.0, stale.append)
    time.sleep(0.05)
    link.close()

    replacement = PtyLink(EchoDevice("ace2"))
    session._open_port = lambda: open_port(replacement.path, "ace2")
    try:
        connect(session, marshal)
        second = session.session
        assert second > first
        marshal.drain()
        assert stale == []                                     # the old session's result never lands
        fresh = []
        session.send("get_status", {}, 2.0, fresh.append)
        assert marshal.wait(lambda: fresh)
        assert fresh[0].session == second and fresh[0].ok
    finally:
        session.close()
        replacement.close()


def test_a_full_queue_is_refused_immediately_and_never_blocks(link_factory):
    """`send` is called from the Klipper reactor thread, so it may never wait on a worker."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal, max_outstanding=3)
    connect(session, marshal)
    try:
        link.faults.drop_next = 99                # nothing is ever answered, so nothing drains
        accepted = [session.send("get_status", {}, 30.0) for _ in range(4)]
        assert [bool(r.ok) for r in accepted] == [True, True, False, False]
        assert all(r.error == ERR_QUEUE_FULL for r in accepted[2:])
        # The reserved slot is what keeps a stop sendable on a saturated queue (R7).
        assert session.send("stop_feed_filament", {"index": 0}, 5.0, priority=True).ok
    finally:
        session.close()


def test_close_is_idempotent_and_leaves_no_thread_running(link_factory):
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    names = {"openace-ace0-rx-%d" % session.session, "openace-ace0-tx-%d" % session.session}
    session.close()
    session.close()                                   # idempotent
    marshal.drain()
    deadline = time.time() + 2
    while time.time() < deadline and [t for t in threading.enumerate() if t.name in names]:
        session.tick()                                # reaping is reactor-driven (R7)
        time.sleep(0.02)
    assert not [t for t in threading.enumerate() if t.name in names]


def test_v2_encodes_the_command_the_device_sees(link_factory):
    """The bytes on the wire are the production codec's, so the device sees the real command id."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        results = []
        session.send("feed_filament", {"index": 2, "length": 40, "speed": 30}, 2.0, results.append)
        assert marshal.wait(lambda: results)
        assert link.device.seen[-1][1] == Cmd.FEED_OR_ROLLBACK
    finally:
        session.close()


# --------------------------------------------------------------------------- the correlation contract


def test_ids_are_never_reused_within_a_session(link_factory):
    """R8-amended: retiring an id closes the window a quarantine would only have narrowed."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        seen = []
        for _ in range(6):
            results = []
            seen.append(session.send("get_status", {}, 2.0, results.append).request_id)
            assert marshal.wait(lambda: results)             # completes, so the id is free to "reuse"
        assert seen == sorted(seen) and len(set(seen)) == len(seen)
    finally:
        session.close()


def test_temporary_id_pool_saturation_keeps_a_reserve_for_stops(link_factory):
    """Only unavailable IDs cause admission failure; numeric rollover does not."""
    from openace.transport.session import IdAllocator
    marshal = Marshal()
    session, _ = make_session(link_factory("ace2"), "ace2", marshal)
    connect(session, marshal)
    try:
        session.ids = IdAllocator("ace0", max_id=5, stop_reserve=2)
        for _ in range(3):
            assert session.ids.allocate(owner=object()) is not None
        assert session.id_space_exhausted and session.ids_remaining() == 0
        refused = session.send("get_status", {}, 2.0)
        assert refused.error == ERR_NO_ID
        results = []
        stop = session.send("stop_feed_filament", {"index": 0}, 2.0, results.append, priority=True)
        assert stop.ok, stop.error
        assert marshal.wait(lambda: results)
        assert results[0].ok
    finally:
        session.close()


def test_ids_are_not_reset_by_a_reconnect_or_a_renewal(link_factory):
    """R16-amended: a fresh identification does not prove an old reply cannot still arrive, so the
    retired-id set outlives the session that issued them."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        first = session.send("get_status", {}, 2.0).request_id
        assert marshal.wait(lambda: True)
        session.renew()
        assert marshal.wait(lambda: session.connected, timeout=6.0)
        after = session.send("get_status", {}, 2.0).request_id
        assert after > first                             # the counter carried across the renewal
    finally:
        session.close()


def test_a_reply_from_before_a_renewal_is_dropped_after_the_new_identification(link_factory):
    """R16-amended's regression: the id is retired, so a delayed old reply matches nothing."""
    import os

    from openace.protocol.v2 import Cmd
    from tests.emulator.ace_frames import encode_v2_response

    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    unsolicited = []
    session._on_unsolicited = lambda sess, response: unsolicited.append(response)
    connect(session, marshal)
    try:
        link.faults.drop_next = 1
        stale = session.send("get_status", {}, 0.2, lambda r: None)
        assert marshal.wait(lambda: session.outstanding() == 0)
        session.renew()
        assert marshal.wait(lambda: session.connected, timeout=6.0)
        fresh = []
        assert session.send("get_info", {}, 2.0, fresh.append).ok      # the "identification" round-trip
        assert marshal.wait(lambda: fresh) and fresh[0].ok
        # Only NOW does the device's delayed answer to the pre-renewal request arrive.
        os.write(link._master, encode_v2_response(stale.request_id, Cmd.GET_STATUS, b""))
        assert marshal.wait(lambda: session.ids.status()["late_replies"] > 0)
        assert unsolicited == []  # a retired response is not fresh unsolicited telemetry
        assert session.outstanding() == 0
        assert len(fresh) == 1                                          # it completed nothing
    finally:
        session.close()


def test_a_reply_that_lands_after_the_deadline_completes_nothing(link_factory):
    """Clause 3: the request already timed out; its late answer must not produce a second result."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    unsolicited = []
    session._on_unsolicited = lambda sess, response: unsolicited.append(response)
    connect(session, marshal)
    try:
        results = []
        link.faults.drop_next = 1                            # the answer is withheld past the deadline
        request = session.send("get_status", {}, 0.2, results.append)
        assert marshal.wait(lambda: results)
        assert results[0].error == ERR_TIMEOUT
        from tests.emulator.ace_frames import encode_v2_response
        from openace.protocol.v2 import Cmd
        link.device.on_bytes(b"")                            # no-op; the late frame is injected directly
        import os
        os.write(link._master, encode_v2_response(request.request_id, Cmd.GET_STATUS, b""))
        assert marshal.wait(lambda: session.ids.status()["late_replies"] > 0)
        assert unsolicited == []
        assert len(results) == 1                             # still exactly one outcome for that request
    finally:
        session.close()


def test_a_reply_answering_another_command_does_not_complete_the_request(link_factory):
    """Clause 5: correlating by id alone would accept an answer to a different question."""
    marshal = Marshal()
    link = link_factory("ace2")

    class WrongCommandDevice:
        """Answers every request with a GET_TEMP frame carrying the right id."""

        def __init__(self):
            self.buffer = bytearray()
            self.seen = []

        def on_bytes(self, data):
            from tests.emulator.ace_frames import decode_v2_requests, encode_v2_response
            from openace.protocol.v2 import Cmd
            self.buffer.extend(data)
            out = []
            for seq, cmd, _payload in decode_v2_requests(self.buffer):
                self.seen.append((seq, cmd))
                out.append(encode_v2_response(seq, Cmd.GET_TEMP, b""))
            return out

    link.device = WrongCommandDevice()
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        results = []
        session.send("get_status", {}, 0.4, results.append)
        assert marshal.wait(lambda: results)
        assert results[0].error == ERR_TIMEOUT                # not completed by the wrong answer
        assert link.device.seen                                # the device did reply
    finally:
        session.close()


# ------------------------------------------------- Codex round-1 reproductions (R5, R6, R7, R8)


@pytest.mark.parametrize("generation", ["ace2", "ace"])
def test_an_encode_failure_completes_the_request_exactly_once(link_factory, generation):
    """Reproduction: a request that fails to encode was completed by the encode path AND left in the
    pending map, so the deadline sweep completed it a second time. One `_complete` path fixes it.

    Parametrised over both generations at a partner's (Codex's) request: the double-completion bug this
    reproduces is in the transport's shared `_encode`/`_complete` path (`session.py`), not in either
    codec, so nothing about it is generation-specific. V2 has a natural trigger -- an unknown method is
    refused inside `encode()` -- but V1's JSON `encode()` does not validate method names at all (only a
    colliding CRC makes it refuse, which is a different, already-covered regression), so ace's encode is
    forced to raise the same `ProtocolError` the transport's `_encode` already knows how to turn into
    `encode_failed`, exercising the identical completion path under both framings.
    """
    from openace.protocol.common import ProtocolError

    marshal = Marshal()
    link = link_factory(generation)
    session, _ = make_session(link, generation, marshal)
    connect(session, marshal)
    real_encode = session.framing.encode
    try:
        results = []
        if generation == "ace2":
            # V2 refuses a method it does not know, inside encode, after the request was admitted.
            accepted = session.send("not_a_real_method", {}, 0.3, results.append)
        else:
            def refuse(request):
                raise ProtocolError("forced encode failure for the test")
            session.framing.encode = refuse
            accepted = session.send("get_status", {}, 0.3, results.append)
        assert accepted.ok                                  # admitted; the failure happens on the writer
        assert marshal.wait(lambda: results)
        assert results[0].error.startswith("encode_failed")
        session.tick(now=time.monotonic() + 10)             # the sweep must find nothing left to do
        marshal.drain()
        assert len(results) == 1
        assert session.outstanding() == 0
    finally:
        session.framing.encode = real_encode
        session.close()


def test_a_v1_crc_collision_is_retried_with_a_fresh_id(link_factory):
    """R48 / global constraint 25: V1's `encode` refuses a colliding CRC without mutating the
    request's id; the transport -- the only id authority -- reallocates a fresh one and re-encodes.
    Delivery is tracked by the submission HANDLE, which survives the reallocation; the request id on
    the wire does not."""
    from openace.protocol.v1 import CrcCollision
    from tests.emulator.ace_frames import decode_v1_requests

    marshal = Marshal()
    link = link_factory("ace")
    session, _ = make_session(link, "ace", marshal)
    connect(session, marshal)
    real_encode = session.framing.encode
    try:
        calls = []

        def collide_once(request):
            calls.append(request.id)
            if len(calls) == 1:
                raise CrcCollision("forced collision for the test")
            return real_encode(request)

        session.framing.encode = collide_once
        results = []
        accepted = session.send("get_status", {}, 3.0, results.append)
        assert accepted.ok
        original_id = accepted.request_id
        assert marshal.wait(lambda: results)
        assert results[0].ok
        assert len(calls) == 2                              # one refusal, one retry
        assert calls[1] != original_id                       # a FRESH id was allocated for the retry
        assert results[0].request_id == calls[1]
        assert session.delivery_state(accepted.handle) == "written"
        assert session.delivery_time(accepted.handle) is not None

        seen = decode_v1_requests(bytearray(link.written))
        ids_on_wire = [obj.get("id") for obj in seen]
        assert original_id not in ids_on_wire                # the collided id never reached the device
        assert calls[1] in ids_on_wire
    finally:
        session.framing.encode = real_encode
        session.close()


def test_v1_crc_collision_retries_exhaust_and_report_encode_failed(link_factory):
    """The retry loop is bounded by MAX_ENCODE_RETRIES: a framing that collides every time must fail
    closed with a named error rather than looping forever or silently dropping the request."""
    from openace.protocol.v1 import CrcCollision
    from openace.transport.session import MAX_ENCODE_RETRIES

    marshal = Marshal()
    link = link_factory("ace")
    session, _ = make_session(link, "ace", marshal)
    connect(session, marshal)
    try:
        calls = []

        def always_collide(request):
            calls.append(request.id)
            raise CrcCollision("forced collision for the test")

        session.framing.encode = always_collide
        results = []
        session.send("get_status", {}, 2.0, results.append)
        assert marshal.wait(lambda: results)
        assert results[0].error == "encode_failed: %d id reallocations all collided" % MAX_ENCODE_RETRIES
        assert len(calls) == MAX_ENCODE_RETRIES
        assert len(set(calls)) == MAX_ENCODE_RETRIES        # a FRESH id was tried on every attempt
        assert session.outstanding() == 0
    finally:
        session.close()


def test_crc_collision_at_numeric_boundary_retries_after_rollover(link_factory):
    """A CRC collision keeps its handle/deadline and uses a distinct ID across wrap."""
    from openace.protocol.v1 import CrcCollision
    from openace.transport.session import MAX_ID, STOP_RESERVE
    marshal = Marshal()
    session, _ = make_session(link_factory("ace"), "ace", marshal)
    connect(session, marshal)
    try:
        session.ids._next = MAX_ID - STOP_RESERVE - 1
        calls = []
        encode = session.framing.encode
        def collide_once(request):
            calls.append(request.id)
            if len(calls) == 1:
                raise CrcCollision("forced first collision")
            return encode(request)
        session.framing.encode = collide_once
        results = []
        accepted = session.send("get_status", {}, 2.0, results.append)
        assert accepted.ok
        assert marshal.wait(lambda: results)
        assert results[0].ok
        assert results[0].handle == accepted.handle
        assert calls[1] < calls[0] and len(set(calls)) == len(calls)
        assert session.outstanding() == 0
    finally:
        session.close()


def test_a_response_arriving_after_the_deadline_is_not_a_success(link_factory):
    """Reproduction: a reply that arrived late but before the sweep completed the request as OK.

    Acceptance re-checks the deadline, so the request completes as a timeout and the response is
    dropped -- a late "ok" to a feed is exactly the evidence that must not be trusted.
    """
    import os

    from openace.protocol.v2 import Cmd
    from tests.emulator.ace_frames import encode_v2_response

    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        results = []
        link.faults.drop_next = 1                           # withhold the real answer
        request = session.send("get_status", {}, 0.15, results.append)
        time.sleep(0.25)                                    # the deadline passes with no sweep yet
        os.write(link._master, encode_v2_response(request.request_id, Cmd.GET_STATUS, b""))
        assert marshal.wait(lambda: results)
        assert results[0].error == ERR_TIMEOUT and results[0].response is None
        assert len(results) == 1
    finally:
        session.close()


def test_a_success_from_a_previous_session_is_dropped_at_delivery(link_factory):
    """Reproduction: a marshalled success produced before a reconnect was delivered after it, so an old
    session's answer completed work in the new one. Delivery re-checks the session (R5)."""
    from openace.protocol.common import Response
    from openace.transport.session import Result

    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        old_session = session.session
        delivered = []
        connect(session, marshal)                                 # the reconnect happens first
        assert session.session > old_session
        # A worker of the OLD session produced this before the reconnect; the reactor drains it after.
        # The check is made at delivery, not at submission, which is the whole point.
        stale = Result("ace0", old_session, 7, "get_status", "op-1",
                       Response(7, 0, "success", {}), "")
        session._deliver(old_session, delivered.append, stale)
        marshal.drain()
        assert delivered == []                                    # the stale success never ran
        # A FAILURE from the old session is dropped too (R41): a driver instance belongs to its
        # session, and a failure aimed at the previous one would reach the new driver as though its own
        # request had failed. The disconnect is what tells the old driver its work is over.
        failure = Result("ace0", old_session, 9, "get_status", "op-1", None, "disconnected: cable")
        session._deliver(old_session, delivered.append, failure)
        marshal.drain()
        assert delivered == []
        live = Result("ace0", session.session, 9, "get_status", "op-1", None, "timeout")
        session._deliver(session.session, delivered.append, live)
        marshal.drain()
        assert delivered == [live]                             # the CURRENT session's failure lands
        delivered.clear()
        fresh = Result("ace0", session.session, 8, "get_status", "op-2",
                       Response(8, 0, "success", {}), "")
        session._deliver(session.session, delivered.append, fresh)
        marshal.drain()
        assert delivered == [fresh]                               # the live one still does
    finally:
        session.close()


def test_a_cancelled_operations_unsent_requests_never_reach_the_device(link_factory):
    """R7: cancellation invalidates queued-but-unwritten requests of one operation."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        link.faults.drop_next = 99
        results = []
        session.send("get_status", {}, 30.0, results.append, op_id="op-1")
        session.send("get_info", {}, 30.0, results.append, op_id="op-1")
        cancelled = session.cancel_operation("op-1")
        marshal.drain()
        assert cancelled >= 1
        assert all(r.error == "cancelled" for r in results)
        assert session.outstanding() == 0
    finally:
        session.close()


def test_cancel_operation_matches_the_parent_op_by_equality(link_factory):
    """R46 (global constraint 23): a request's PARENT operation, not just its own op_id, is what
    `cancel_operation` matches -- and by EQUALITY, so "op-1" never takes a request parented on "op-10"."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        link.faults.drop_next = 99
        results = []
        # A sub-request of the parent operation "op-1", filed under its own op_id "op-1:sub".
        session.send("get_status", {}, 30.0, results.append, op_id="op-1:sub", parent_op="op-1")
        # A request that only LOOKS like it should match by prefix: parented on "op-10", which starts
        # with "op-1" but must never be taken by a cancel of "op-1" (that is exactly R46's example).
        decoy = []
        session.send("get_info", {}, 30.0, decoy.append, op_id="op-10:sub", parent_op="op-10")

        cancelled = session.cancel_operation("op-1")
        marshal.drain()

        assert cancelled == 1
        assert results and results[0].error == "cancelled"
        assert decoy == []                                # the decoy is untouched
        assert session.outstanding() == 1                 # only the decoy remains outstanding
    finally:
        session.close()


# ------------------------------------------------- R17 / R18 / R19: rounds-2 rulings


def test_a_cancelled_request_is_removed_from_the_queue_not_tombstoned(link_factory):
    """R18: 100 send/cancel cycles leave nothing stored, so the queue is bounded by LIVE work."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal, max_outstanding=4)
    connect(session, marshal)
    try:
        link.faults.drop_next = 999                      # nothing is answered, so nothing drains
        # Pin this queue-removal test to uncommitted work. The writer may
        # legitimately win after send() returns; committed requests cannot be
        # cancelled, and that race is covered separately.
        with session._lock:
            for i in range(100):
                assert session.send("get_status", {}, 30.0, op_id="op-%d" % i).ok
                assert session.cancel_operation("op-%d" % i) == 1
        marshal.drain()
        assert session.queued() == 0 and session.outstanding() == 0
        assert session.send("get_status", {}, 5.0).ok    # admission was never exhausted by corpses
    finally:
        session.close()


def test_a_cancelled_request_is_never_written(link_factory):
    """R18: cancellation and the commitment to write take one lock, so there is no window between them."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        session._worker.stop.set()                       # freeze the writer before it can commit
        time.sleep(0.05)
        request = session.send("feed_filament", {"index": 0, "length": 40}, 30.0, op_id="op-1")
        assert request.ok
        assert session.cancel_operation("op-1") == 1
        assert session.cancelled_before_write(request.handle)
        assert session.delivery_time(request.handle) is None
        session._worker.stop.clear()
        time.sleep(0.2)
        marshal.drain()
        from tests.emulator.ace_frames import decode_v2_requests
        seen = decode_v2_requests(bytearray(link.written))
        assert not [cmd for _seq, cmd, _payload in seen if cmd == Cmd.FEED_OR_ROLLBACK]
    finally:
        session.close()


def test_a_stop_is_written_ahead_of_requests_already_queued(link_factory):
    """R18: the reserved admission slot is half the guarantee; jumping the queue is the other half."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal, max_outstanding=8)
    connect(session, marshal)
    from tests.emulator.ace_frames import decode_v2_requests
    gate = threading.Event()
    worker = session._worker
    real_write = worker.port.write
    worker.port.write = lambda data: (gate.wait(3.0), real_write(data))[1]
    try:
        for _ in range(4):
            session.send("get_status", {}, 30.0)
        time.sleep(0.1)                                  # the first one is committed and blocked in write
        session.send("stop_feed_filament", {"index": 0}, 30.0, priority=True)
        gate.set()
        seen = []
        deadline = time.time() + 3
        while time.time() < deadline and len(seen) < 5:
            seen = [cmd for _s, cmd, _p in decode_v2_requests(bytearray(link.written))]
            time.sleep(0.02)
        # The request already being written finishes; the stop goes ahead of everything still queued.
        assert seen[0] == Cmd.GET_STATUS
        assert seen[1] == Cmd.STOP_FEED_OR_ROLLBACK
    finally:
        session.close()


def test_a_connect_after_shutdown_never_opens_a_port(link_factory):
    """R17: one owner, explicit cancellation -- a starter that was superseded exits."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    ready = []
    session.shutdown("klippy:shutdown")
    session.connect(lambda ok, reason: ready.append((ok, reason)))
    assert marshal.wait(lambda: ready, timeout=6.0)
    assert ready[0][0] is False and "superseded" in ready[0][1]
    assert not session.connected


def test_a_reconnect_is_refused_while_the_previous_worker_is_still_alive_past_the_join_deadline(
        link_factory):
    """R5: two workers must never hold one unit. `_start_session` waits up to JOIN_DEADLINE_S for the
    previous session's threads to reap; a reader that is genuinely still running past that bound (a
    hung read -- an RTS/CTS stall, a wedged driver) makes the new attempt refuse rather than open a
    second port, instead of the identity check at `_worker is worker` being the only thing standing
    between it and an overlap."""
    import openace.transport.session as session_module

    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    old_worker = session._worker
    # Block the reader thread inside `port.read` forever, and confirm it is ALREADY inside that call
    # before triggering the reconnect: the reader loop re-checks `worker.stop` before every read, so a
    # monkeypatch installed while the thread is between reads would just let it notice `stop` and exit
    # on its own next time around, proving nothing. This stands in for a read a closed port does not
    # interrupt (an RTS/CTS stall, a wedged driver).
    blocked = threading.Event()
    entered = threading.Event()
    real_read = old_worker.port.read

    def hung_read(n):
        entered.set()
        blocked.wait(30.0)
        return b""

    old_worker.port.read = hung_read
    assert entered.wait(2.0), "the reader thread never reached the hung read"

    opens = []
    real_open_port = session._open_port

    def counting_open_port():
        opens.append(1)
        return real_open_port()

    session._open_port = counting_open_port
    original_deadline = session_module.JOIN_DEADLINE_S
    session_module.JOIN_DEADLINE_S = 0.05
    try:
        ready = []
        session.connect(lambda ok, reason: ready.append((ok, reason)))
        assert marshal.wait(lambda: ready, timeout=4.0)
        ok, reason = ready[0]
        assert ok is False
        assert "refusing to open a second one" in reason
        assert opens == []                                  # the new attempt never got to open a port
    finally:
        session_module.JOIN_DEADLINE_S = original_deadline
        blocked.set()
        for t in old_worker.threads:
            t.join(2.0)
        old_worker.port.read = real_read
        session.close()


def test_a_disconnect_notice_from_an_old_session_does_not_reach_a_new_driver(link_factory):
    """R17: connection notifications are session-checked at delivery like every other result."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, events = make_session(link, "ace2", marshal)
    connect(session, marshal)
    old = session.session
    events[:] = []
    session._emit_connection(old - 5, True, "a connect notice from the distant past")
    marshal.drain()
    assert events == []                                   # a stale CONNECT is dropped
    session._emit_connection(old - 5, False, "the matching disconnect")
    marshal.drain()
    assert events and events[-1].connected is False       # a disconnect is always delivered
    session.close()


# ------------------------------------------------- round-3 rulings (R30, R31, R32, R35a)


def test_expired_requests_are_removed_from_the_queue_even_with_a_stalled_writer(link_factory):
    """R30: 100 send-and-expire cycles behind a writer that never drains leave nothing stored."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal, max_outstanding=4)
    connect(session, marshal)
    gate = threading.Event()
    session._worker.port.write = lambda data: gate.wait(30.0)
    try:
        for _ in range(100):
            assert session.send("get_status", {}, 0.01).ok
            time.sleep(0.015)                            # longer than the deadline it was given
            session.tick()
            marshal.drain()
        assert session.queued() == 0 and session.outstanding() == 0
    finally:
        gate.set()
        session.close()


def test_a_request_that_expires_after_commitment_is_never_written(link_factory):
    """R30: the deadline is re-checked immediately before the write, not only before the commit."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    results = []
    try:
        # Freeze the writer between commitment and write by making encode slow.
        real_encode = session.framing.encode
        session.framing.encode = lambda request: (time.sleep(0.4), real_encode(request))[1]
        session.send("feed_filament", {"index": 0, "length": 40}, 0.2, results.append)
        assert marshal.wait(lambda: results, timeout=4.0)
        assert results[0].error == ERR_TIMEOUT
        time.sleep(0.3)
        from tests.emulator.ace_frames import decode_v2_requests
        seen = [cmd for _s, cmd, _p in decode_v2_requests(bytearray(link.written))]
        assert Cmd.FEED_OR_ROLLBACK not in seen          # it expired; it never reached the device
    finally:
        session.framing.encode = real_encode
        session.close()


def test_a_physical_loss_bumps_the_session_before_anything_is_reported(link_factory):
    """R31: a result produced just before the loss belongs to a past session at delivery."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, events = make_session(link, "ace2", marshal)
    connect(session, marshal)
    before = session.session
    link.faults.drop_next = 1
    session.send("get_status", {}, 5.0, lambda r: None)
    time.sleep(0.05)
    link.disconnect()
    assert marshal.wait(lambda: session.connected is False, timeout=4.0)
    assert session.session > before                       # bumped by `_lose`, not by a later close
    delivered = []
    from openace.protocol.common import Response
    from openace.transport.session import Result
    session._deliver(before, delivered.append,
                     Result("ace0", before, 1, "get_status", None, Response(1, 0, "ok", {}), ""))
    marshal.drain()
    assert delivered == []                                # a success from the lost session is dropped
    session.close()


def test_housekeeping_is_armed_for_the_next_deadline_and_not_on_an_idle_tick(link_factory):
    """R32: an idle unit costs no timer at all, and the sweep is registered on the reactor thread."""
    marshal = Marshal()
    link = link_factory("ace2")
    scheduled = []
    framing = V2Framing()
    session = SerialSession("ace0", framing, lambda: open_port(link.path, "ace2"), marshal,
                            schedule=lambda delay, fn: scheduled.append(delay), tick_s=0.01)
    connect(session, marshal)
    try:
        marshal.drain()
        scheduled[:] = []
        assert session.send("get_status", {}, 7.0, lambda r: None).ok
        assert scheduled == []                            # not yet: registering crosses `marshal`
        marshal.drain()                                   # the schedule request is marshalled (R32)
        assert scheduled and 6.0 < scheduled[-1] <= 7.0   # armed for THIS deadline, not a fixed tick
        scheduled[:] = []
        session.send("get_info", {}, 30.0, lambda r: None)
        marshal.drain()
        assert scheduled == []                            # a later deadline does not re-arm anything
    finally:
        session.close()


def test_the_deadline_timer_is_armed_through_marshal_never_directly_by_the_caller(link_factory):
    """R32: `_arm_housekeeping` may be called from the reactor thread (`send`) or from a connect-path
    worker thread (`_open_and_read`'s own call to it), but `_schedule` must reach the reactor only by
    crossing `marshal` -- never as a direct call made on whichever thread is doing the arming."""
    marshal = Marshal()
    link = link_factory("ace2")
    scheduled = []
    threads_seen = []

    def schedule(delay, fn):
        scheduled.append(delay)
        threads_seen.append(threading.current_thread())

    framing = V2Framing()
    session = SerialSession("ace0", framing, lambda: open_port(link.path, "ace2"), marshal,
                            schedule=schedule, tick_s=0.01)
    connect(session, marshal)
    try:
        marshal.drain()
        scheduled[:] = []
        threads_seen[:] = []
        link.faults.drop_next = 1
        assert session.send("get_status", {}, 7.0, lambda r: None).ok
        assert scheduled == []                            # not yet: registering crosses `marshal`
        marshal.drain()
        assert scheduled and 6.0 < scheduled[-1] <= 7.0
        assert threads_seen[-1] is threading.current_thread()

        # Arm again from a WORKER thread, standing in for the connect path's own call to
        # `_arm_housekeeping` on the starter thread. Even called off-thread, `_schedule` must not fire
        # until something drains the marshal queue, and when it does, it fires on the DRAINING thread,
        # never on the worker that requested it.
        scheduled[:] = []
        threads_seen[:] = []
        session._housekeeping_at = None                   # force a re-arm; the deadline has not moved
        ran = threading.Event()

        def arm_from_worker():
            session._arm_housekeeping()
            ran.set()

        off_thread = threading.Thread(target=arm_from_worker, name="openace-test-off-thread")
        off_thread.start()
        off_thread.join(2.0)
        assert ran.is_set()
        assert scheduled == []                            # queued for the reactor, not fired here
        marshal.drain()
        assert scheduled
        assert threads_seen[-1] is threading.current_thread()
        assert threads_seen[-1].name != "openace-test-off-thread"
    finally:
        session.close()


def test_the_id_allocator_belongs_to_the_unit_not_to_a_session(link_factory):
    """R35a: it is handed in, so its retired set survives every session this unit ever opens."""
    from openace.transport.session import IdAllocator

    marshal = Marshal()
    link = link_factory("ace2")
    ids = IdAllocator("ace0")
    framing = V2Framing()
    session = SerialSession("ace0", framing, lambda: open_port(link.path, "ace2"), marshal,
                            tick_s=0.01, ids=ids)
    connect(session, marshal)
    try:
        first = session.send("get_status", {}, 2.0).request_id
        assert marshal.wait(lambda: True)
        session.close()
        connect(session, marshal)
        assert session.send("get_status", {}, 2.0).request_id > first
        assert session.ids is ids and ids.issued() >= 2
    finally:
        session.close()


def test_a_write_that_raises_reports_failed_not_pending(link_factory):
    """R48: an accepted request whose write fails has a terminal outcome, and it is `failed`."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        session._worker.port.write = lambda data: (_ for _ in ()).throw(OSError("cable yanked"))
        accepted = session.send("stop_feed_filament", {"index": 0}, 5.0, priority=True)
        deadline = time.time() + 3
        while session.delivery_state(accepted.handle) == "pending" and time.time() < deadline:
            time.sleep(0.02)
        assert session.delivery_state(accepted.handle) == "failed"
    finally:
        session.close()


class WallClockReactor:
    """A reactor whose clock is the wall clock and whose `pause` is a real step (R49).

    Klipper's reactor is a greenlet scheduler; what `_await_shutdown_delivery` needs from it is exactly
    this much -- a monotonic clock and a `pause` that yields and comes back later. Counting the steps is
    how the test can tell a responsive wait from a blocked one.
    """

    NEVER = 9e99

    def __init__(self):
        self.steps = 0

    def monotonic(self):
        return time.monotonic()

    def pause(self, waketime):
        self.steps += 1
        delay = waketime - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        return time.monotonic()


class _TransportStopDriver:
    """A unit whose one stop's delivery is exactly what the transport says about its handle: the
    mapping `StopGuardMixin._stop_delivery` makes, without a device behind it."""

    def __init__(self, session, handle):
        self.session, self.handle = session, handle

    def service_stops(self):
        pass

    def stop_status(self, slot, op_id):
        from openace.interfaces.types import (StopStatus, STOP_DELIVERY_UNKNOWN, STOP_FAILED, STOP_QUEUED,
                                              STOP_WRITTEN)
        state = self.session.delivery_state(self.handle)
        delivery = {"written": STOP_WRITTEN, "failed": STOP_FAILED, "pending": STOP_QUEUED}.get(
            state, STOP_DELIVERY_UNKNOWN)
        return StopStatus("ace0", self.session.session, slot, op_id, delivery)


class _ShutdownHost:
    """The collaborators `_await_shutdown_delivery` reads, and nothing else.

    The method under test is the production one, taken off the real class and run against this host, so
    the test exercises openACE's own bounded wait rather than a re-implementation of it.
    """

    def __init__(self, reactor, deadline, unit_id, driver):
        self.reactor = reactor
        self.config = types.SimpleNamespace(shutdown_stop_deadline=deadline)
        self.units = {unit_id: types.SimpleNamespace(driver=driver)}
        self.shutdown_stop_delivery = {}
        self.coordinator = None


@pytest.mark.parametrize("generation", ["ace2", "ace"])
def test_the_bounded_shutdown_wait_returns_on_a_real_clock_with_a_blocked_writer(link_factory, generation):
    """R49: the production wait, a wall-clock reactor and a writer that never completes.

    Three things are asserted, and they are the three that make the bound real: it RETURNS (the writer
    is still blocked when it does), the reactor kept stepping while it waited (so timers and callbacks
    would have run), and the stop it could not place on the wire is reported `timed out`.

    What this does not measure is the DEVICE: `written` would not have meant `stopped` either. That
    half stays pending hardware.

    Parametrised over both generations at a partner's (Codex's) request: `_await_shutdown_delivery`
    reads only the transport's delivery-state bookkeeping, which is generation-independent, and
    `stop_feed_filament` is a method both codecs encode.
    """
    extra = load_extra("openace")
    marshal = Marshal()
    link = link_factory(generation)
    session, _ = make_session(link, generation, marshal)
    connect(session, marshal)
    gate = threading.Event()
    try:
        session._worker.port.write = lambda data: gate.wait(30.0)
        accepted = session.send("stop_feed_filament", {"index": 0}, 10.0, priority=True)
        assert accepted.handle
        driver = _TransportStopDriver(session, accepted.handle)
        reactor = WallClockReactor()
        host = _ShutdownHost(reactor, 0.4, "ace0", driver)
        issued = [("ace0", 0, session, OpResult(True, "ace0:shutdown_stop:0"))]

        started = time.monotonic()
        extra.OpenACE._await_shutdown_delivery(host, issued, "klippy:shutdown")
        elapsed = time.monotonic() - started

        assert 0.4 <= elapsed < 3.0                     # bounded: it waited, and it came back
        assert reactor.steps >= 2                       # and it waited in reactor steps, not a block
        assert not gate.is_set()                        # the writer never completed
        assert host.shutdown_stop_delivery["ace0"] == {"ace0:shutdown_stop:0": "timed out"}
    finally:
        gate.set()
        session.close()


@pytest.mark.parametrize("generation", ["ace2", "ace"])
def test_a_write_that_fails_is_reported_failed_by_the_bounded_shutdown_wait(link_factory, generation):
    """R51's outcome over a real port: the transport's `failed` survives the bound, on real threads.

    Parametrised over both generations at a partner's (Codex's) request; see the sibling test above.
    """
    extra = load_extra("openace")
    marshal = Marshal()
    link = link_factory(generation)
    session, _ = make_session(link, generation, marshal)
    connect(session, marshal)
    try:
        session._worker.port.write = lambda data: (_ for _ in ()).throw(OSError("cable yanked"))
        accepted = session.send("stop_feed_filament", {"index": 0}, 5.0, priority=True)
        deadline = time.time() + 3
        while session.delivery_state(accepted.handle) == "pending" and time.time() < deadline:
            time.sleep(0.02)
        assert session.delivery_state(accepted.handle) == "failed"

        driver = _TransportStopDriver(session, accepted.handle)
        host = _ShutdownHost(WallClockReactor(), 0.4, "ace0", driver)
        extra.OpenACE._await_shutdown_delivery(
            host, [("ace0", 0, session, OpResult(True, "ace0:shutdown_stop:0"))], "klippy:shutdown")
        assert host.shutdown_stop_delivery["ace0"] == {"ace0:shutdown_stop:0": "failed"}
    finally:
        session.close()


@pytest.mark.parametrize("generation", ["ace2", "ace"])
def test_a_failed_write_still_reports_failed_with_a_zero_shutdown_deadline(link_factory, generation):
    """R51 (global constraint 27): `failed` wins even when the deadline leaves no time for a single
    pass through the wait loop. Without this, a zero (or already-expired) deadline could report
    `timed out` for a stop the transport had already given a terminal answer for.

    Parametrised over both generations at a partner's (Codex's) request; see the sibling tests above.
    """
    extra = load_extra("openace")
    marshal = Marshal()
    link = link_factory(generation)
    session, _ = make_session(link, generation, marshal)
    connect(session, marshal)
    try:
        session._worker.port.write = lambda data: (_ for _ in ()).throw(OSError("cable yanked"))
        accepted = session.send("stop_feed_filament", {"index": 0}, 5.0, priority=True)
        deadline = time.time() + 3
        while session.delivery_state(accepted.handle) == "pending" and time.time() < deadline:
            time.sleep(0.02)
        assert session.delivery_state(accepted.handle) == "failed"

        driver = _TransportStopDriver(session, accepted.handle)
        host = _ShutdownHost(WallClockReactor(), 0.0, "ace0", driver)   # no time for a single pass
        extra.OpenACE._await_shutdown_delivery(
            host, [("ace0", 0, session, OpResult(True, "ace0:shutdown_stop:0"))], "klippy:shutdown")
        assert host.shutdown_stop_delivery["ace0"] == {"ace0:shutdown_stop:0": "failed"}
    finally:
        session.close()


# ------------------------------------------------- final-review fixes (I4, I7)


def test_a_reconnect_over_a_live_session_still_delivers_the_disconnect(link_factory):
    """I4: `connect()` closes and then bumps the counter again.

    Stamping the disconnect with the counter's value at emit time made it obsolete before the
    marshalled notice ever ran, so a reconnect over a live session delivered two connects and no
    disconnect at all -- and the driver never failed the work that session was carrying.
    """
    marshal = Marshal()
    link = link_factory("ace2")
    session, events = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        link.faults.drop_next = 1
        session.send("get_status", {}, 5.0)          # something is in flight across the reconnect
        time.sleep(0.05)
        events[:] = []
        connect(session, marshal)                    # reconnect, without closing first
        marshal.drain()
        assert [e.connected for e in events] == [False, True], [e.reason for e in events]
        assert events[0].reason == "reconnect"
    finally:
        session.close()


def test_a_connection_attempt_superseded_while_opening_reports_back(link_factory):
    """I7: every other abandonment path calls `on_ready`; this one returned silently.

    `UnitRuntime.open` passes the callback that sets the unit's status, starts its poller and tells the
    extra the unit is ready, so a unit that lost this race sat at whatever status it held, with no
    poller and no error recorded.
    """
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    original = session._open_port

    def open_then_supersede():
        port = original()
        session.close("superseded while the port was opening")
        return port
    session._open_port = open_then_supersede
    ready = []
    try:
        session.connect(lambda ok, reason: ready.append((ok, reason)))
        assert marshal.wait(lambda: ready), "the superseded attempt never reported back"
        assert ready[0][0] is False and "superseded" in ready[0][1]
    finally:
        session.close()


# ----------------------------------------------------------------------------- REL-04 F6 counters

def test_a_reply_is_counted_with_its_reply_time(link_factory):
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        results = []
        for _ in range(3):
            session.send("get_info", {}, 2.0, results.append)
        assert marshal.wait(lambda: len(results) == 3)
        stats = session.stats.snapshot()
        assert stats["reply_count"] == 3 and stats["timeouts"] == 0
        assert 0 < stats["reply_rtt_ms_sum"] < 3 * 2000
    finally:
        session.close()


def test_a_timeout_and_a_late_reply_are_counted(link_factory):
    import os

    from openace.protocol.v2 import Cmd
    from openace.transport.session import ReplyStats
    from tests.emulator.ace_frames import encode_v2_response

    marshal = Marshal()
    link = link_factory("ace2")
    stats = ReplyStats()
    session, _ = make_session(link, "ace2", marshal, stats=stats)
    assert session.stats is stats                                   # the unit's, shared across sessions
    connect(session, marshal)
    try:
        results = []
        link.faults.drop_next = 1
        request = session.send("get_status", {}, 0.15, results.append)
        assert marshal.wait(lambda: results)
        assert results[0].error == ERR_TIMEOUT
        os.write(link._master, encode_v2_response(request.request_id, Cmd.GET_STATUS, b""))
        assert marshal.wait(lambda: session.ids.status()["late_replies"] == 1)
        assert stats.snapshot()["timeouts"] == 1 and stats.snapshot()["reply_count"] == 0
    finally:
        session.close()


def test_a_request_that_expires_before_it_is_written_is_not_a_timeout(link_factory):
    """`timeouts` is what the unit is answerable for: written requests. One that ran out of time in
    the queue, held behind an unanswered request, is `expired_unsent`."""
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        first, second = [], []
        link.faults.drop_next = 1                            # the first answer never comes
        session.send("get_status", {}, 0.4, first.append)
        session.send("get_info", {}, 0.1, second.append)     # held behind it, and runs out first
        assert marshal.wait(lambda: first and second)
        assert first[0].error == ERR_TIMEOUT and second[0].error == ERR_TIMEOUT
        stats = session.stats.snapshot()
        assert stats["timeouts"] == 1 and stats["expired_unsent"] == 1
    finally:
        session.close()


def test_a_reply_after_its_deadline_counts_as_a_timeout_not_a_reply(link_factory):
    import os

    from openace.protocol.v2 import Cmd
    from tests.emulator.ace_frames import encode_v2_response

    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        results = []
        link.faults.drop_next = 1
        request = session.send("get_status", {}, 0.15, results.append)
        time.sleep(0.25)
        os.write(link._master, encode_v2_response(request.request_id, Cmd.GET_STATUS, b""))
        assert marshal.wait(lambda: results)
        assert session.stats.snapshot()["timeouts"] == 1 and session.stats.snapshot()["reply_count"] == 0
    finally:
        session.close()


# ----------------------------------------------------------------------------- REL-04 F5

class TimedMarshal(Marshal):
    """Records when each result was handed to the reactor (the moment the transport finished it)."""

    def __init__(self):
        super().__init__()
        self.times = []

    def __call__(self, fn):
        self.times.append(time.monotonic())
        super().__call__(fn)


@pytest.mark.parametrize("generation", ["ace2", "ace"])
def test_a_round_trip_is_handed_over_when_the_reply_arrives(link_factory, generation):
    marshal = TimedMarshal()
    link = link_factory(generation)
    session, _ = make_session(link, generation, marshal)
    connect(session, marshal)
    try:
        trips = []
        for _ in range(10):
            results = []
            marshal.times = []
            sent = time.monotonic()
            session.send("get_status", {}, 2.0, results.append)
            assert marshal.wait(lambda: results)
            trips.append(marshal.times[0] - sent)
        trips.sort()
        assert trips[len(trips) // 2] < 0.020, trips           # it was ~100 ms: the read timeout
    finally:
        session.close()


def test_an_idle_writer_sleeps_until_there_is_work(link_factory):
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        time.sleep(0.1)
        before = session._writer_waits
        time.sleep(1.0)
        assert session._writer_waits == before                # no loop iterations while idle
        results = []
        session.send("get_info", {}, 2.0, results.append)       # and work still wakes it at once
        assert marshal.wait(lambda: results) and results[0].ok
    finally:
        session.close()


def test_a_request_held_behind_the_one_on_the_wire_does_not_spin_the_writer(link_factory):
    marshal = Marshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        time.sleep(0.05)
        link.faults.drop_next = 1                              # the first reply never comes
        first, second = [], []
        before = session._writer_waits
        session.send("get_status", {}, 1.0, first.append)
        session.send("get_info", {}, 2.0, second.append)
        assert marshal.wait(lambda: second, timeout=3.0)       # goes after WIRE_WAIT_S
        assert second[0].ok
        assert session._writer_waits - before <= 6             # a handful, not a spin
    finally:
        session.close()


def test_a_finished_request_wakes_the_writer_for_the_one_held_behind_it(link_factory):
    marshal = TimedMarshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    connect(session, marshal)
    try:
        results = []
        sent = time.monotonic()
        session.send("get_status", {}, 2.0, results.append)
        session.send("get_info", {}, 2.0, results.append)
        assert marshal.wait(lambda: len(results) == 2)
        assert all(r.ok for r in results)
        assert marshal.times[-1] - sent < SerialSession.WIRE_WAIT_S   # not held for the wire wait
    finally:
        session.close()


@pytest.mark.parametrize("generation", ["ace2", "ace"])
def test_a_reply_written_byte_by_byte_completes_its_request(link_factory, generation):
    """`read(1)` makes split frames the normal case: the decoders keep partial frames, the start
    marker split across reads included."""
    import os

    from openace.protocol.v2 import Cmd
    from tests.emulator.ace_frames import encode_v1_response, encode_v2_response

    marshal = Marshal()
    link = link_factory(generation)
    session, _ = make_session(link, generation, marshal)
    connect(session, marshal)
    try:
        results = []
        link.faults.drop_next = 1                              # the device's own answer is withheld
        request = session.send("get_status", {}, 3.0, results.append)
        time.sleep(0.05)
        frame = (encode_v2_response(request.request_id, Cmd.GET_STATUS, b"") if generation == "ace2"
                 else encode_v1_response(request.request_id, {"status": "ready"}))
        for byte in frame:
            os.write(link._master, bytes([byte]))
            time.sleep(0.003)
        assert marshal.wait(lambda: results)
        assert results[0].error == "" and results[0].response is not None
    finally:
        session.close()


def test_the_post_reply_gap_holds_the_next_ordinary_request(link_factory):
    marshal = TimedMarshal()
    link = link_factory("ace2")
    session, _ = make_session(link, "ace2", marshal)
    session.POST_REPLY_GAP_S = 0.2
    connect(session, marshal)
    try:
        first, second = [], []
        session.send("get_status", {}, 2.0, first.append)
        accepted = session.send("get_info", {}, 2.0, second.append)
        assert marshal.wait(lambda: first and second)
        replied = marshal.times[-2]
        written = session.delivery_time(accepted.handle)
        assert written is not None and written - replied >= 0.2 - 0.005
    finally:
        session.close()
