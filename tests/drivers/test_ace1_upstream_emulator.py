"""The V1 BASELINE: openACE's transport and codec against the upstream ACEResearch emulator.

What this file is for, and what it is not: the upstream emulator returns fixed status replies and
simulates no state, so these tests establish that openACE speaks V1 to an implementation openACE did not
write -- framing, CRC, correlation, and surviving the emulator's own watchdog restart. Slot behaviour,
motion and faults are NOT tested here; those live in `test_ace1_driver.py` against openACE's own
simulation, and the two bodies of evidence stay separate in the acceptance matrix.

Skipped, with a reason, when the upstream tree is not vendored.
"""
import time

import pytest

from openace.drivers.ace1 import Ace1Config, Ace1Driver
from openace.protocol.v1 import V1Framing
from openace.transport.serial_port import open_port
from openace.transport.session import SerialSession
from tests.emulator import aceresearch
from tests.transport.test_session_pty import Marshal

if not aceresearch.available() and aceresearch.required():
    # The gate sets OPENACE_REQUIRE_UPSTREAM_EMULATOR, so after task 3 has vendored the emulator its
    # absence fails the run instead of quietly skipping the only independent V1 evidence (R14).
    raise RuntimeError("openACE gate: " + aceresearch.skip_reason())

pytestmark = pytest.mark.skipif(not aceresearch.available(), reason=aceresearch.skip_reason())


@pytest.fixture
def upstream(tmp_path):
    with aceresearch.UpstreamEmulator(tmp_path / "runtime") as emulator:
        yield emulator


def make_session(path, marshal):
    return SerialSession("ace1", V1Framing(), lambda: open_port(path, "ace"), marshal, tick_s=0.01)


def connect(session, marshal):
    """`connect()` opens the port on the worker (R7): wait for the marshalled outcome, as
    `tests/transport/test_session_pty.py`'s helper of the same name does, rather than treating the
    bare `bool` `connect()` returns (an "attempt started", not a session id) as anything more."""
    ready = []
    session.connect(lambda ok, reason: ready.append((ok, reason)))
    assert marshal.wait(lambda: ready), "the session never reported an open outcome"
    assert ready[0][0], ready[0][1]
    return session.session


def test_the_upstream_emulator_answers_our_real_v1_frames(upstream):
    marshal = Marshal()
    session = make_session(upstream.path, marshal)
    connect(session, marshal)
    try:
        results = []
        assert session.send("get_status", {}, 3.0, results.append).ok
        assert marshal.wait(lambda: results), "the upstream emulator did not answer get_status"
        assert results[0].ok and results[0].response.id == results[0].request_id
    finally:
        session.close()


def test_the_driver_identifies_against_the_upstream_emulator(upstream):
    """Identification is read-only, so it is safe against a fixed-reply device."""
    marshal = Marshal()
    session = make_session(upstream.path, marshal)
    driver = Ace1Driver("ace1", session, Ace1Config(), usb_serial="UPSTREAM-FIXTURE")
    reports = []
    driver.open(reports.append)
    try:
        assert marshal.wait(lambda: reports)
        assert reports[0].ok, reports[0].reason
        assert reports[0].identity.key() == "serial:UPSTREAM-FIXTURE"
    finally:
        driver.close()
        marshal.drain()


def test_an_endpoint_restart_invalidates_the_session_rather_than_completing_stale_work(upstream):
    """The emulator's watchdog can re-create the endpoint; a reconnect must mint a new session."""
    marshal = Marshal()
    session = make_session(upstream.path, marshal)
    first = connect(session, marshal)
    try:
        stale = []
        session.send("get_status", {}, 5.0, stale.append)
        session.close("simulated endpoint restart")
        marshal.drain()
        # R41 (established by `tests/transport/test_session_pty.py`'s own
        # `test_a_reconnect_mints_a_new_session_and_the_old_ones_answer_cannot_complete_it`): `close`
        # bumps the session BEFORE failing outstanding requests, so that failure belongs to a session
        # already past and is dropped at delivery -- it never reaches this callback. What the reconnect
        # below proves is that a FRESH request on the new session completes normally.
        assert stale == []
        time.sleep(0.1)
        session._open_port = lambda: open_port(upstream.path, "ace")   # re-resolved, not cached
        second = connect(session, marshal)
        assert second > first
        fresh = []
        session.send("get_status", {}, 3.0, fresh.append)
        assert marshal.wait(lambda: fresh)
        assert fresh[0].session == second
    finally:
        session.close()
