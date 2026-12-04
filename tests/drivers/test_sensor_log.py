"""DRY-02 §1.2: the unit's sensor log, over a real pty, the real codec and the simulated ACE 2.

The driver runs on a simulated clock (`now`), so a sample is due when the test says so; the transport's
request deadlines stay on wall time. What the device sends is `tests/emulator/ace2_device.py`'s
fiction (S5), not hardware evidence: these tests prove what openACE records and when it asks.
"""
import json
import time

import pytest

from openace.drivers.ace2 import Ace2Config, Ace2Driver
from openace.drivers.profiles import ACE1, OpenReport
from openace.protocol.v2 import Cmd, V2Framing
from openace.transport.serial_port import open_port
from openace.transport.session import SerialSession
from tests.emulator.ace2_device import Ace2Device
from tests.emulator.pty_link import PtyLink
from tests.transport.test_session_pty import Marshal


class Rig:
    def __init__(self):
        self.device = Ace2Device(uid=(1, 2, 3))
        self.link = PtyLink(self.device)
        self.marshal = Marshal()
        self.t = 1000.0
        self.session = SerialSession("ace1", V2Framing(), lambda: open_port(self.link.path, "ace2"),
                                     self.marshal, tick_s=0.01)
        self.driver = Ace2Driver("ace1", self.session, Ace2Config(request_timeout_s=0.4),
                                 usb_serial="SN", now=lambda: self.t)
        self.session._on_connection = self.driver.on_connection
        self.records, self.ends = [], []
        self.fail_sink_at = None
        reports = []
        self.driver.open(reports.append)
        assert self.marshal.wait(lambda: reports) and reports[0].ok

    def sink(self, record):
        if self.fail_sink_at is not None and len(self.records) >= self.fail_sink_at:
            raise OSError("disk full")
        json.dumps(record, allow_nan=False)           # every record is strict JSON
        self.records.append(record)

    def start(self, interval=10, minutes=1, label="ACE B"):
        return self.driver.start_sensor_log(label, interval, minutes, self.sink,
                                            lambda reason, n: self.ends.append((reason, n)),
                                            wall=lambda: 1764842400.0 + self.t)

    def settle(self, timeout=3.0):
        """Let every reply in flight land."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.marshal.drain()
            log = self.driver._sensor_log
            if not self.driver._status_in_flight and (log is None or log._pending is None) \
                    and not self.session.outstanding():
                return
            time.sleep(0.005)
        self.marshal.drain()

    def advance(self, seconds, step=2.0):
        """The reactor's poll cadence on the simulated clock: a status poll every `step` s."""
        end = self.t + seconds
        while self.t < end - 1e-9:
            self.t = min(end, self.t + step)
            self.driver.poll()
            self.settle()
            self.driver.poll()                        # a due sample sends after a fresh status
            self.settle()

    def temp_requests(self):
        return sum(1 for _seq, cmd in self.device.requests if cmd == Cmd.GET_TEMP)

    def samples(self):
        return [r for r in self.records if r["kind"] == "sample"]

    def end_records(self):
        return [r for r in self.records if r["kind"] == "end"]

    def close(self):
        self.driver.close()
        self.marshal.drain()
        self.link.close()


@pytest.fixture
def rig():
    made = []

    def build():
        made.append(Rig())
        return made[-1]
    yield build
    for r in made:
        r.close()


def test_samples_record_the_wire_types_sent_and_one_get_temp_per_interval(rig):
    r = rig()
    r.device.set_sensor("status", 3, "fixed32", [24.5])
    r.device.set_sensor("status", 4, "varint", [41])
    r.device.set_sensor("temp", 6, "fixed32", [40.25])
    r.device.set_sensor("temp", 1, "fixed32_int", [275])
    r.advance(30)
    assert r.temp_requests() == 0                     # no log, no GET_TEMP
    assert r.start().ok
    start = r.records[0]
    assert start["kind"] == "start" and start["unit"] == "ACE B" and start["firmware"] == "V1.1.31"
    assert start["interval_s"] == 10 and start["minutes"] == 1
    r.advance(35)
    samples = r.samples()
    assert [s["n"] for s in samples] == [1, 2, 3]
    assert r.temp_requests() == 3
    first = samples[0]
    assert first["status"]["fields"]["3"][0][:2] == [5, 24.5]
    assert first["status"]["fields"]["4"] == [[0, 41]]
    assert "9" not in first["status"]["fields"]                 # the slot rows are not sensor data
    assert first["status"]["dryer"]["state"] == "stop"
    # The sim's dryer block, decoded the same way (it sends its zeros explicitly).
    assert first["status"]["dryer_fields"] == {"1": [[0, 0]], "2": [[0, 0]], "3": [[0, 0]], "4": [[0, 0]]}
    assert first["temp"]["fields"]["6"][0][:2] == [5, 40.25]
    assert first["temp"]["fields"]["1"][0][2] == (275).to_bytes(4, "little").hex()
    assert first["temp"]["hex"] and first["status"]["hex"]
    assert 0 <= first["status"]["age_s"] <= 2.0 and first["elapsed_s"] == pytest.approx(10.0)
    assert first["wall"].startswith("20")


def test_a_due_sample_while_the_unit_feeds_holds_the_status_only(rig):
    r = rig()
    r.device.insert(0)
    r.advance(2)
    assert r.start().ok
    r.device.stall_next_move(0)
    assert r.driver.feed(0, 100, 60, "op-1").ok
    r.advance(12)
    assert r.samples() and all(s["temp"] == {"skipped": "unit busy"} for s in r.samples())
    assert r.temp_requests() == 0


def test_a_refused_status_admission_is_not_passed_to_the_log(rig):
    r = rig()
    assert r.start().ok
    seen = []
    r.driver._sensor_log.on_status = lambda response, now: seen.append(response)
    original = r.session.send

    def refuse(method, *args, **kwargs):
        if method == "get_status":
            from openace.transport.session import Result
            return Result("ace1", r.session.session, 0, method, None, None, "queue full")
        return original(method, *args, **kwargs)
    r.session.send = refuse
    r.driver.poll()
    r.settle()
    assert seen == []
    r.session.send = original
    r.advance(2)
    assert seen                                        # a real reply is passed on


def test_the_log_ends_on_time_while_a_status_read_is_in_flight(rig):
    r = rig()
    assert r.start(minutes=1).ok
    r.driver._status_in_flight = True
    r.t += 61
    r.driver.poll()
    assert r.ends == [("time up", 0)] and r.end_records() == [{"kind": "end", "reason": "time up",
                                                                "samples": 0}]
    r.driver._status_in_flight = False


def test_a_get_temp_timeout_is_recorded_and_does_not_fault_the_unit(rig):
    r = rig()
    r.device.temp_silent = 1
    assert r.start().ok
    r.advance(12)
    sample = r.samples()[0]
    assert "error" in sample["temp"]
    assert r.driver.snapshot().connected and r.driver._fault is None
    assert getattr(r.driver, "_status_failures", 0) == 0
    r.advance(10)
    assert "fields" in r.samples()[1]["temp"]


def _ends_once(r, reason):
    assert r.ends == [(reason, len(r.samples()))]
    assert r.end_records() == [{"kind": "end", "reason": reason, "samples": len(r.samples())}]


def test_end_on_stop(rig):
    r = rig()
    assert r.start().ok
    r.advance(12)
    assert r.driver.stop_sensor_log()
    assert not r.driver.stop_sensor_log()             # nothing runs any more
    _ends_once(r, "stopped")


def test_end_at_the_deadline(rig):
    r = rig()
    assert r.start(minutes=1).ok
    r.advance(70)
    _ends_once(r, "time up")
    assert len(r.samples()) == 5                      # 10..50 s; the one due at 60 s is the end


def test_end_on_disconnect(rig):
    r = rig()
    assert r.start().ok
    r.advance(12)
    r.session.close("port vanished")
    r.marshal.drain()
    _ends_once(r, "unit disconnected")


def test_end_on_a_renewal_and_the_log_never_restarts(rig):
    r = rig()
    assert r.start().ok
    r.advance(12)
    r.session.renew()
    assert r.marshal.wait(lambda: r.session.connected)
    r.marshal.drain()
    _ends_once(r, "session changed")
    count = len(r.records)
    r.advance(30)
    assert len(r.records) == count and not r.driver.sensor_log_running()


def test_end_on_a_driver_renewal_close(rig):
    r = rig()
    assert r.start().ok
    r.driver.close("renewal")
    r.marshal.drain()
    _ends_once(r, "session changed")


def test_end_when_identification_fails(rig):
    r = rig()
    assert r.start().ok
    r.driver._finish_open(lambda report: None, OpenReport(False, "different unit"))
    r.marshal.drain()
    _ends_once(r, "unit closed: identification failed")


def test_shutdown_then_close_gives_one_end_record(rig):
    r = rig()
    assert r.start().ok
    r.advance(12)
    r.driver.stop_sensor_log("Klipper stopped")       # the binding, before _stop_units
    r.driver.close("klippy:shutdown")
    r.marshal.drain()
    _ends_once(r, "Klipper stopped")


def test_a_failing_sink_ends_the_log_once_and_the_unit_carries_on(rig):
    r = rig()
    r.fail_sink_at = 2                                # the start record and one sample are written
    assert r.start().ok
    r.advance(25)
    assert r.ends == [("write failed", 1)]
    assert r.end_records() == []                      # the sink failed: no end record is attempted
    assert not r.driver.sensor_log_running()
    polls = sum(1 for _seq, cmd in r.device.requests if cmd == Cmd.GET_STATUS)
    r.advance(6)
    assert sum(1 for _seq, cmd in r.device.requests if cmd == Cmd.GET_STATUS) > polls
    assert r.driver.snapshot().connected and r.driver._fault is None


def test_refusals_name_the_unit_by_its_label(rig):
    r = rig()
    assert r.start().ok
    second = r.start()
    assert not second.ok and second.reason == "ACE B is already recording its sensors"
    r.driver.stop_sensor_log()
    bad = r.start(interval=5)
    assert not bad.ok and "INTERVAL" in bad.reason
    r.driver.profile = ACE1
    refused = r.driver.start_sensor_log("ACE A", 20, 110, r.sink, lambda *a: None, wall=time.time)
    assert not refused.ok and refused.reason == "ACE A reports no humidity"
    assert "ace" not in refused.reason.replace("ACE", "")
