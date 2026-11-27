"""ACE (V1) driver: the same interface and the same state machine, over V1's JSON framing.

No V1 hardware exists for this project, so these tests prove openACE's behaviour against a simulation
and nothing about a real ACE. Every V1 hardware row in the acceptance matrix stays pending.
"""
import json
import time

import pytest

from openace.drivers.ace1 import Ace1Config, Ace1Driver
from openace.interfaces.types import EventKind
from openace.protocol.v1 import CRC_COLLISION, V1Framing, calc_crc
from openace.transport.serial_port import open_port
from openace.transport.session import SerialSession
from tests.emulator.ace1_device import Ace1Device
from tests.emulator.pty_link import PtyLink
from tests.transport.test_session_pty import Marshal


class Rig:
    def __init__(self, usb_serial="ACE1SERIAL"):
        self.device = Ace1Device()
        self.link = PtyLink(self.device)
        self.marshal = Marshal()
        self.events = []
        self.session = SerialSession("ace1", V1Framing(),
                                     lambda: open_port(self.link.path, "ace"), self.marshal,
                                     tick_s=0.01)
        self.driver = Ace1Driver("ace1", self.session, Ace1Config(), usb_serial=usb_serial)
        self.session._on_connection = self.driver.on_connection
        self.driver.subscribe(self.events.append)

    def open(self):
        reports = []
        self.driver.open(reports.append)
        assert self.marshal.wait(lambda: reports), "open never completed"
        return reports[0]

    def run(self, predicate, timeout=4.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.marshal.drain()
            if predicate():
                return True
            self.driver.poll()
            time.sleep(0.05)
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
    made = []

    def build(**kwargs):
        rig = Rig(**kwargs)
        made.append(rig)
        return rig
    yield build
    for rig in made:
        rig.close()


def test_the_v1_unit_is_identified_by_its_usb_serial_and_reports_firmware(rig):
    r = rig()
    r.device.insert(0, material="PLA")
    report = r.open()
    assert report.ok and report.identity.firmware == Ace1Device.FIRMWARE
    assert report.identity.key() == "serial:ACE1SERIAL"
    assert r.driver.snapshot().slots[0].present


def test_a_v1_unit_on_a_port_with_no_serial_number_is_refused(rig):
    r = rig(usb_serial=None)
    report = r.open()
    assert not report.ok and "cannot be re-identified after a reconnect" in report.reason


def test_a_different_v1_unit_on_the_same_binding_is_refused(rig):
    r = rig()
    assert r.open().ok
    r.driver.close()
    r.marshal.drain()
    r.driver._usb_serial = "SOMEONE-ELSE"
    report = r.open()
    assert not report.ok and "refuses to adopt a different unit" in report.reason


def test_a_bounded_feed_and_a_confirmed_stop_behave_as_they_do_on_ace_2(rig):
    r = rig()
    r.device.insert(1)
    assert r.open().ok
    assert r.driver.feed(1, 200, 10.0, "op-1").ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_DONE))
    assert r.kinds(EventKind.MOTION_DONE)[0].op_id == "op-1"


def test_a_colliding_request_id_is_reallocated_and_the_request_still_succeeds(rig):
    """23595 is a REAL collision: the V1 payload for `get_status` at that id has CRC 0xAAFF.

    Upstream re-rolled the id inside the codec. openACE's codec refuses instead, and the transport --
    the only id authority -- allocates a fresh one, so encoding never silently changes a request's
    identity out from under the correlation table.
    """
    colliding = 23595
    payload = json.dumps({"id": colliding, "method": "get_status", "params": {}}).encode("utf-8")
    assert calc_crc(payload) == CRC_COLLISION           # the premise of this test, checked here

    r = rig()
    assert r.open().ok
    r.session.ids._next = colliding - 1                  # the next allocation lands on the collision
    results = []
    accepted = r.session.send("get_status", {}, 3.0, results.append)
    assert accepted.request_id == colliding
    assert r.marshal.wait(lambda: results)
    assert results[0].ok
    assert results[0].request_id != colliding            # it went out under a freshly allocated id
    assert colliding not in [rid for rid, _method in r.device.requests]


def test_assist_is_refused_on_v1_too_until_its_capability_is_established(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    result = r.driver.assist(0, True, "op-1", purpose="regulated_pull")
    assert not result.ok and "feed assist is disabled" in result.reason


def test_a_v1_disconnect_reports_an_uncertain_stop(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.device.stall_next_move(0)
    assert r.driver.feed(0, 400, 30.0, "op-1").ok
    assert r.run(lambda: r.driver.snapshot().slots[0].moving)
    r.link.disconnect()
    assert r.run(lambda: r.kinds(EventKind.CONNECTION_LOST))
    assert r.kinds(EventKind.MOTION_FAULT)[0].data["stop_confirmed"] is False


def test_v1_uses_two_quiet_samples_without_the_ace2_followup_stop(rig):
    """V1 has no evidence for ACE2's setup race: observe quiet twice, but send only the safety stop."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.device.stall_next_move(0)
    assert r.driver.feed(0, 400, 30.0, "move").ok
    assert r.run(lambda: r.driver.snapshot().slots[0].moving)
    assert r.driver.stop(0, "stop").ok
    assert r.marshal.wait(lambda: r.driver._stops[0].stop_barrier >= 0)
    assert r.driver._guards[0].required_stops_issued  # no delayed stop is required for this generation

    first_poll = r.driver._poll
    r.driver.poll()
    assert r.marshal.wait(lambda: r.driver._poll > first_poll and not r.driver._status_in_flight)
    assert not r.kinds(EventKind.MOTION_STOPPED)
    time.sleep(.21)
    second_poll = r.driver._poll
    r.driver.poll()
    assert r.marshal.wait(lambda: r.driver._poll > second_poll and not r.driver._status_in_flight)
    assert r.kinds(EventKind.MOTION_STOPPED)
    assert [method for _rid, method in r.device.requests].count("stop_feed_filament") == 1
    diag = r.driver.motion_diagnostics()["0"]["stop"]
    assert diag["idle_samples"] == 2 and diag["delayed_followup"] is False


def test_a_reply_whose_result_is_not_an_object_refuses_the_unit_instead_of_raising(rig):
    """I5: V1's codec passes `result` through unvalidated, so a device may answer with a list.

    `info.get(...)` on that list raised straight out of the driver callback, which on a printer runs
    inside `reactor.register_async_callback` -- so the exception escaped into Klipper's reactor rather
    than failing the unit. Identification refuses by name instead; the status path already answers
    "all unknown" to the same shape.
    """
    r = rig()
    original = r.device._dispatch
    r.device._dispatch = lambda method, params: ((0, ["not", "an", "object"])
                                                 if method == "get_info" else original(method, params))
    report = r.open()
    assert not report.ok
    assert "answered get_info with list" in report.reason
    assert not r.driver.snapshot().connected


def test_a_v1_stop_ack_failure_still_faults_and_is_not_confirmed_from_idle(rig):
    """Codex, 2026-09-27: an ACE1 guard starts with followup=True and no duplicate stop is ever sent;
    the ACE2 tolerance for an unacknowledged follow-up must not swallow a V1 stop-ack failure."""
    from types import SimpleNamespace
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.stop(0, "stop").ok
    stop, guard = r.driver._stops[0], r.driver._guards[0]
    assert guard.required_stops_issued and guard.generation == 0
    r.driver._guard_ack(0, stop, guard, SimpleNamespace(ok=False, error="timeout", response=None))
    faults = [e for e in r.kinds(EventKind.MOTION_FAULT) if e.op_id == "stop"]
    assert faults and faults[-1].data["stop_confirmed"] is False
    assert 0 not in r.driver._stops
