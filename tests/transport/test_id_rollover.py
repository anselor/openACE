"""Request-ID wrap is ordinary communication, not a lifetime exhaustion fault."""
import pytest

from openace.transport.session import MAX_ID, STOP_RESERVE, IdAllocator, SerialSession, _Pending
from openace.protocol.common import Request, Response
from tests.transport.test_session_pty import Marshal, make_session, connect, link_factory  # noqa: F401


@pytest.mark.parametrize("generation", ["ace", "ace2"])
def test_wire_id_rollover_keeps_requests_completing(link_factory, generation):
    marshal = Marshal()
    link = link_factory(generation)
    session, _ = make_session(link, generation, marshal)
    connect(session, marshal)
    try:
        session.ids._next = MAX_ID - STOP_RESERVE - 1
        replies = []
        first = session.send("get_status", {}, 2.0, replies.append)
        assert first.ok
        assert marshal.wait(lambda: len(replies) == 1)
        assert replies[0].ok
        second = session.send("get_status", {}, 2.0, replies.append)
        assert second.ok, "reaching the numeric boundary must roll over, not exhaust the runtime"
        assert marshal.wait(lambda: len(replies) == 2)
        assert replies[1].ok
        assert second.request_id < first.request_id
        assert second.handle > first.handle  # stable submission handles never wrap with wire IDs
        assert session.connected and session.outstanding() == 0
    finally:
        session.close()


def test_pool_skips_live_and_retired_ids_and_keeps_stop_capacity():
    now = [0.0]
    pool = IdAllocator("ace0", max_id=5, stop_reserve=2, now=lambda: now[0], quarantine_s=10)
    owners = [object() for _ in range(5)]
    ids = [pool.allocate(owner=owner) for owner in owners[:3]]
    assert ids == [1, 2, 3]
    assert pool.allocate(owner=object()) is None
    assert pool.allocate(True, owners[3]) == 4
    assert pool.retire(2, owners[1])
    now[0] = 9
    assert pool.allocate(owner=object()) is None
    now[0] = 10
    assert pool.allocate(owner=owners[4]) == 2


def test_timed_out_writer_keeps_id_pinned_and_guard_starts_after_write_ends():
    now = [0.0]
    pool = IdAllocator("ace0", max_id=2, stop_reserve=1, now=lambda: now[0], quarantine_s=10)
    owner = object()
    assert pool.allocate(owner=owner) == 1
    assert pool.pin(1, owner)
    assert pool.retire(1, owner)
    now[0] = 100
    assert pool.allocate(owner=object()) is None
    assert not pool.unpin(1, object())  # another session cannot release this writer
    assert pool.unpin(1, owner)
    now[0] = 109
    assert pool.allocate(owner=object()) is None
    now[0] = 110
    assert pool.allocate(owner=object()) == 1


def test_completion_of_old_pending_object_cannot_pop_replacement_with_same_integer_id():
    from types import SimpleNamespace
    delivered = []
    session = SerialSession("ace0", None, None, delivered.append)
    session._session = 1
    session._worker = SimpleNamespace(queue=[])
    old = _Pending(Request("get_status", {}, 7), "get_status", "old", 1, 1,
                   lambda result: None, 1)
    replacement = _Pending(Request("get_status", {}, 7), "get_status", "new", 100, 1,
                           lambda result: None, 1)
    session._pending[7] = replacement
    assert not session._complete(7, Response(7, 0, "OK", {}), "", entry=old)
    assert session._pending[7] is replacement
    assert delivered == []


@pytest.mark.parametrize("generation", ["ace", "ace2"])
def test_tiny_pool_repeatedly_wraps_through_real_codec(link_factory, generation):
    now = [0.0]
    pool = IdAllocator("ace0", max_id=5, stop_reserve=1, now=lambda: now[0], quarantine_s=0)
    marshal = Marshal()
    session, _ = make_session(link_factory(generation), generation, marshal,
                              ids=pool, now=lambda: now[0])
    connect(session, marshal)
    ids, handles = [], []
    try:
        for _ in range(20):
            replies = []
            accepted = session.send("get_status", {}, 2, replies.append)
            assert accepted.ok
            assert marshal.wait(lambda: replies and pool.status()["active"] == 0)
            assert replies[0].ok
            ids.append(replies[0].request_id)
            handles.append(replies[0].handle)
            now[0] += 3  # this tiny test pool's request/late-response guard has elapsed
        assert set(ids) <= {1, 2, 3, 4}
        assert len(ids) > len(set(ids))
        assert handles == sorted(set(handles))
    finally:
        session.close()


def test_reader_lookup_then_timeout_and_reuse_does_not_accept_old_response():
    from openace.protocol.v2 import V2Framing
    from openace.transport.session import _Worker, ERR_TIMEOUT
    seen = []
    session = SerialSession("ace0", V2Framing(), None, lambda fn: fn(), now=lambda: 0)
    worker = _Worker(session=1)
    session._worker, session._session, session._connected = worker, 1, True
    old = _Pending(Request("get_status", {}, 1), "get_status", "old", 10, 10,
                   lambda result: seen.append(("old", result.error)), 1, expect_command=1)
    new = _Pending(Request("get_status", {}, 1), "get_status", "new", 10, 10,
                   lambda result: seen.append(("new", result.error)), 1, expect_command=1)
    session._pending[1] = old
    raced = []
    def timeout_and_reuse():
        if not raced:
            raced.append(True)
            session._complete(1, None, ERR_TIMEOUT, entry=old)
            session._pending[1] = new
        return 1
    session._now = timeout_and_reuse
    session._accept(worker, Response(1, 0, "old OK", {}, command=1))
    assert seen == [("old", ERR_TIMEOUT)]
    assert session._pending[1] is new


def test_late_retired_reply_extends_quarantine_without_becoming_telemetry():
    from openace.protocol.v2 import V2Framing
    from openace.transport.session import _Worker
    now = [0.0]
    pool = IdAllocator("ace0", max_id=2, stop_reserve=1, now=lambda: now[0], quarantine_s=10)
    owner = object()
    assert pool.allocate(owner=owner) == 1
    assert pool.retire(1, owner)
    unsolicited = []
    session = SerialSession("ace0", V2Framing(), None, lambda fn: fn(),
                            on_unsolicited=lambda *args: unsolicited.append(args), ids=pool,
                            now=lambda: now[0])
    session._session = 2  # a new connection still shares the same retirement pool
    worker = _Worker(session=2)
    session._worker = worker
    now[0] = 9
    session._accept(worker, Response(1, 0, "old status", {}, command=1))
    assert unsolicited == []
    assert pool.status()["late_replies"] == 1
    now[0] = 10
    assert pool.allocate(owner=object()) is None
    now[0] = 19
    assert pool.allocate(owner=object()) == 1


def test_blocked_real_writer_timeout_does_not_release_its_wire_id(link_factory):
    import threading
    import time
    from openace.transport.session import ERR_TIMEOUT
    pool = IdAllocator("ace0", max_id=2, stop_reserve=1, quarantine_s=0.15)
    marshal = Marshal()
    session, _ = make_session(link_factory("ace2"), "ace2", marshal, ids=pool)
    connect(session, marshal)
    gate, entered = threading.Event(), threading.Event()
    write = session._worker.port.write
    def blocked(data):
        entered.set()
        assert gate.wait(3)
        return write(data)
    session._worker.port.write = blocked
    try:
        replies = []
        first = session.send("get_status", {}, 0.1, replies.append)
        assert first.ok and entered.wait(1)
        assert marshal.wait(lambda: replies)
        assert replies[0].error == ERR_TIMEOUT
        time.sleep(0.2)  # even after the response guard, this writer still owns the ID
        assert pool.allocate(owner=object()) is None
        gate.set()
        assert marshal.wait(lambda: pool.status()["active"] == 0)
        assert session.delivery_state(first.handle) == "written"
        assert pool.allocate(owner=object()) is None
        assert marshal.wait(lambda: pool.remaining() == 1)
        fresh = []
        second = session.send("get_status", {}, 2, fresh.append)
        assert second.ok and second.request_id == first.request_id
        assert marshal.wait(lambda: fresh)
        assert fresh[0].ok and fresh[0].handle != first.handle
        assert len(replies) == 1
    finally:
        gate.set()
        session.close()
