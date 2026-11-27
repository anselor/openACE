from openace.interfaces.types import ASSIST_BOUNDED, AssistCaps
from openace.interfaces.types import EventKind, UnitCapabilities, PrinterCapabilities, HeadCapabilities
from openace.model.loaded import FilamentIdentity
from tests.emulator.clock import FakeClock
from tests.emulator.unit_sim import UnitSim
from tests.emulator.printer_sim import PrinterSim

CAPS = UnitCapabilities(True, True, 3000, 120.0, False, False, assist=AssistCaps(kind=ASSIST_BOUNDED, bounded=True))
PCAPS = PrinterCapabilities({"h0": HeadCapabilities(True, True, True, 0.4)})


def test_feed_completes_on_clock_and_emits_motion_done():
    clock = FakeClock()
    u = UnitSim("ace0", clock, CAPS, feed_rate_mm_s=100)
    u.insert(1, FilamentIdentity("PLA"))
    got = []
    u.subscribe(got.append)
    r = u.feed(1, 200, 10.0, "op1")
    assert r.ok
    assert u.snapshot().slots[1].motion == "feeding"
    clock.advance(1.9)
    assert got == []
    clock.advance(0.2)
    assert got[-1].kind == EventKind.MOTION_DONE and got[-1].op_id == "op1"
    assert u.snapshot().slots[1].motion == "idle"


def test_linked_printer_sensor_triggers_before_bound():
    clock = FakeClock()
    p = PrinterSim(clock, PCAPS, ["h0"])
    u = UnitSim("ace0", clock, CAPS, feed_rate_mm_s=100)
    u.filament_reaches_head_at_mm[0] = 150
    u.link_printer(p, {0: "h0"})
    pev = []
    p.subscribe(pev.append)
    u.insert(0, FilamentIdentity("PLA"))
    u.feed(0, 1000, 30.0, "op2")
    clock.advance(1.5)
    assert p.snapshot().sensors["h0"] is True
    assert pev[-1].kind == EventKind.SENSOR_CHANGED and pev[-1].data == {"head": "h0", "present": True}
    assert u.snapshot().slots[0].motion == "feeding"   # still feeding until stopped
    got = []
    u.subscribe(got.append)
    assert u.stop(0, "op2").ok and u.snapshot().slots[0].motion == "idle"
    assert got[-1].kind == EventKind.MOTION_STOPPED and got[-1].op_id == "op2"
    assert ("feed", 0, "op2") in u.calls and ("stop", 0, "op2") in u.calls


def test_disconnect_rejects_commands_and_bumps_session():
    clock = FakeClock()
    u = UnitSim("ace0", clock, CAPS)
    got = []
    u.subscribe(got.append)
    s1 = u.snapshot().session
    u.disconnect()
    assert got[-1].kind == EventKind.CONNECTION_LOST
    assert not u.feed(0, 10, 1.0, "op3").ok
    u.reconnect()
    assert got[-1].kind == EventKind.CONNECTION_RESTORED and u.snapshot().session == s1 + 1


def test_fault_emits_motion_fault():
    clock = FakeClock()
    u = UnitSim("ace0", clock, CAPS)
    got = []
    u.subscribe(got.append)
    u.insert(2, FilamentIdentity("PLA"))
    u.set_fault(2, "stuck_error")
    u.feed(2, 100, 5.0, "op4")
    clock.advance(0.5)
    assert got[-1].kind == EventKind.MOTION_FAULT and got[-1].data["reason"] == "stuck_error"
    assert u.snapshot().slots[2].motion == "error"


def test_printer_heating_and_selection():
    clock = FakeClock()
    p = PrinterSim(clock, PCAPS, ["h0", "h1"], heat_rate_c_s=10.0, select_s=5.0)
    got = []
    p.subscribe(got.append)
    assert p.set_temp("h1", 125.0, "heat1").ok        # from 25 -> 125 at 10 C/s = 10 s
    assert p.select_head("h1", "sel1").ok
    clock.advance(5.0)
    assert got[-1].kind == EventKind.HEAD_SELECTED and p.snapshot().active_head == "h1"
    clock.advance(5.0)
    assert got[-1].kind == EventKind.HEATER_READY and got[-1].op_id == "heat1"
    assert p.snapshot().temps["h1"][0] == 125.0


def test_printer_fail_next():
    clock = FakeClock()
    p = PrinterSim(clock, PCAPS, ["h0"])
    got = []
    p.subscribe(got.append)
    p.fail_next("finish_load")
    p.finish_load("h0", 50.0, "fl1")
    clock.advance(1.0)
    assert got[-1].kind == EventKind.ACTION_FAILED and got[-1].op_id == "fl1"


def test_stale_fault_does_not_hit_a_newer_op():
    clock = FakeClock()
    u = UnitSim("ace0", clock, CAPS)
    u.insert(0, FilamentIdentity("PLA"))
    u.set_fault(0, "stuck_error")
    u.feed(0, 100, 5.0, "opA")
    assert u.stop(0, "opA").ok
    u._faults.pop(0)
    got = []
    u.subscribe(got.append)
    u.feed(0, 100, 5.0, "opB")
    clock.advance(0.5)
    assert not any(ev.kind == EventKind.MOTION_FAULT and ev.op_id == "opA" for ev in got)
    assert u.snapshot().slots[0].motion == "feeding"


def test_insert_and_remove_emit_slot_events():
    clock = FakeClock()
    u = UnitSim("ace0", clock, CAPS)
    got = []
    u.subscribe(got.append)
    u.insert(2, FilamentIdentity("PLA"))
    assert got[-1].kind == EventKind.SLOT_INSERTED and got[-1].data == {"slot": 2}
    assert u.snapshot().slots[2].present
    u.remove(2)
    assert got[-1].kind == EventKind.SLOT_REMOVED and got[-1].data == {"slot": 2}
    assert not u.snapshot().slots[2].present
    seqs = [ev.seq for ev in got]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
