"""DRY-01: fixes from the independent implementation review of 73f44ea.

1. The plan's unit identity comes from a real UnitSnapshot (`device.key`); a plan does not resume while
   the unit identity or the slots' presence is still unknown.
2. The print cap: a lower cap is applied whenever it falls below the last one attempted, also in a
   later print; the cap cache follows the slots' presence and materials and the unit identity.
3. A start refused with "dryer is active" while the unit reads stop is a fault, never a silent loop.
4. cmd_DRY: labels in its errors, and a timer that replaces a plan is not a print-time lowering.
"""
from types import SimpleNamespace

import pytest

from openace.interfaces.types import DeviceIdentity, OpResult, UnitSnapshot
from tests.klipper.test_dryer_restore import FakeDryer, settle
from tests.klipper.test_drying_plans import SimDriver, attach, clock, responses, saved_doc, tick  # noqa: F401
from tests.klipper.test_full_extra import rig, Rig  # noqa: F401
from tests.model.drying_sim import Dryer


# 1. identity and presence ---------------------------------------------------------------------------
def test_unit_identity_key_reads_the_real_snapshot(rig, monkeypatch):
    r = rig()
    snap = UnitSnapshot("ace0", 1, 1, True, [], None, DeviceIdentity("uid:abc"))
    monkeypatch.setitem(r.obj.units, "ace0", SimpleNamespace(driver=SimpleNamespace(snapshot=lambda: snap)))
    assert r.obj._unit_identity_key("ace0") == "uid:abc"


def test_a_new_plan_saves_the_unit_identity(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer(), key="uid:7")
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    assert r.obj._drying_plans["ace0"].unit_identity == "uid:7"
    assert saved_doc(r)["drying"]["plans"]["ace0"]["unit_identity"] == "uid:7"


@pytest.mark.parametrize("unknown", ["identity", "presence"])
def test_a_plan_is_not_started_while_the_unit_identity_or_presence_is_unknown(rig, monkeypatch, clock, unknown):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer(), key=None if unknown == "identity" else "uid:1")
    attach(r, monkeypatch, driver)
    if unknown == "presence":
        monkeypatch.setattr(r.obj, "_present_families", lambda unit_id: None)
    with pytest.raises(Exception) as err:
        r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    assert "ACE A has not been read yet" in str(err.value) and "ace0" not in str(err.value)
    assert "ace0" not in r.obj._drying_plans


def test_present_families_is_unknown_while_a_slot_presence_is_unknown(rig, monkeypatch):
    r = rig()
    presence = {"ace0:0": None, "ace0:1": True, "ace1:0": True}
    monkeypatch.setattr(r.obj, "_publication_presence", lambda: dict(presence))
    assert r.obj._present_families("ace0") is None
    presence["ace0:0"] = False
    assert r.obj._present_families("ace0") is not None


def test_a_resumed_plan_waits_for_the_unit_identity(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    tick(r, driver, 5)
    doc = saved_doc(r)
    r.obj._drying_plans.clear()
    r.obj.store.drying = doc["drying"]
    driver.dryer.stop()
    driver.key = None                                   # reconnected, not identified yet
    r.obj._start_drying()
    starts = len([c for c in driver.dryer.calls if c[0] == "start"])
    tick(r, driver, 2)
    plan = r.obj._drying_plans["ace0"]
    assert plan.active and len([c for c in driver.dryer.calls if c[0] == "start"]) == starts
    driver.key = "uid:other"
    tick(r, driver)
    assert plan.phase == "stopped" and plan.reason == "a different unit is connected"


# 2. the print cap -----------------------------------------------------------------------------------
def _cap_setup(r, monkeypatch, dryer, cap, presence):
    monkeypatch.setattr(r.obj, "_reconcile_print_state", lambda: None)
    monkeypatch.setattr(r.obj, "_dryer_driver", lambda unit_id: dryer if unit_id == "ace0" else None)
    monkeypatch.setattr(r.obj, "_dryer_policy", lambda unit_id, limits=None: {
        "feeding": r.obj.job_active, "feeding_limit": cap["v"], "limit": 55})
    monkeypatch.setattr(r.obj, "_feeding_units", lambda: {"ace0"} if r.obj.job_active else set())
    monkeypatch.setattr(r.obj, "_publication_presence", lambda: dict(presence))


def test_a_lower_cap_in_a_later_print_is_applied(rig, monkeypatch):
    """Print 1: a PETG unit, cap 55, dryer at 65 -> 55. Print 2: PLA in the unit (cap 40), dryer at 45."""
    r = rig()
    dryer, cap = FakeDryer(65, 120), {"v": 55}
    presence = {"ace0:0": True, "ace0:1": False}
    _cap_setup(r, monkeypatch, dryer, cap, presence)
    r.obj.job_active = True
    r.obj.derate_dryers_for_print(); settle(r)
    assert dryer.target == 55
    r.obj.job_active = False
    r.obj.derate_dryers_for_print()
    r.obj.restore_dryers_after_print(); settle(r)
    dryer.state, dryer.target, cap["v"] = "keeping", 45, 40
    r.obj.job_active = True
    r.obj.derate_dryers_for_print(); settle(r)
    assert dryer.target == 40, ("left above the cap", dryer.target, dryer.calls)


def test_a_cap_that_drops_mid_print_is_applied(rig, monkeypatch):
    """A PLA spool goes into another slot mid-print: the cap falls from 55 to 40."""
    r = rig()
    dryer, cap = FakeDryer(65, 120), {"v": 55}
    presence = {"ace0:0": True, "ace0:1": False}
    _cap_setup(r, monkeypatch, dryer, cap, presence)
    r.obj.job_active = True
    r.obj.derate_dryers_for_print(); settle(r)
    assert dryer.target == 55
    cap["v"], presence["ace0:1"] = 40, True
    r.obj.derate_dryers_for_print(); settle(r)
    assert dryer.target == 40, ("left above the cap", dryer.target, dryer.calls)
    assert r.obj.store.dryer_derated["ace0"] == {"nominal": 65, "cap": 40}   # the person's 65 comes back


def test_the_same_cap_is_not_attempted_twice_in_one_feeding_episode(rig, monkeypatch):
    r = rig()
    dryer, cap = FakeDryer(65, 120), {"v": 55}
    presence = {"ace0:0": True}
    _cap_setup(r, monkeypatch, dryer, cap, presence)
    r.obj.job_active = True
    r.obj.derate_dryers_for_print(); settle(r)
    dryer.target = 60                                   # a person raised it again during the print
    presence["ace0:1"] = False                          # and something else changed: the cache is stale
    r.obj.derate_dryers_for_print(); settle(r)
    assert dryer.calls.count((0, 0)) == 1, dryer.calls


def test_a_lowering_that_raises_is_recorded_first_and_not_repeated_every_poll(rig, monkeypatch):
    class Raising(FakeDryer):
        def set_dryer(self, temperature, minutes, on_done):
            self.calls.append((temperature, minutes))
            raise RuntimeError("link gone")
    r = rig()
    dryer, cap = Raising(65, 120), {"v": 55}
    _cap_setup(r, monkeypatch, dryer, cap, {"ace0:0": True})
    r.obj.job_active = True
    for _ in range(3):
        try:
            r.obj.derate_dryers_for_print()
        except RuntimeError:
            pass
    assert dryer.calls == [(0, 0)], dryer.calls
    said = [m for m in responses(r) if "lowered" in m]
    assert len(said) <= 1, said


# 3. a refusal is a fault ----------------------------------------------------------------------------
def test_an_active_refusal_with_the_dryer_stopped_stops_the_plan_and_never_ends_done(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    driver.dryer.refuse_start = "dryer is active, faulted, or its current status is incomplete"
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20 MINUTES=60")
    tick(r, driver, 90)
    plan = r.obj._drying_plans["ace0"]
    assert plan.phase == "stopped" and plan.reason == "dryer did not start"
    assert len([c for c in driver.dryer.calls if c[0] == "start"]) == 1
    assert saved_doc(r)["drying"]["plans"]["ace0"]["phase"] == "stopped"
    assert any("ACE A's dryer did not start" in m for m in responses(r))


# 4. cmd_DRY -----------------------------------------------------------------------------------------
def test_dry_says_the_unit_label_when_it_is_not_connected(rig, monkeypatch):
    r = rig()
    monkeypatch.setattr(r.obj, "_dryer_driver", lambda unit_id: None)
    monkeypatch.setattr(r.obj, "_dryer_policy", lambda unit_id, limits=None: None)
    with pytest.raises(Exception) as err:
        r.run("OPENACE_DRY UNIT=ace0 MINUTES=30 TEMP=40")
    assert "ACE A" in str(err.value) and "ace0" not in str(err.value)


def test_a_timer_replacing_a_plan_is_not_a_print_lowering(rig, monkeypatch, clock):
    class RefusesStarts(SimDriver):
        def set_dryer(self, temperature, minutes, on_done):
            if temperature and self.refuse:
                self.dryer.calls.append(("start", temperature, minutes))
                return OpResult(False, "dryer", "unit busy")
            return SimDriver.set_dryer(self, temperature, minutes, on_done)
        refuse = False
    r = rig()
    clock(r)
    driver = RefusesStarts(Dryer())
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    tick(r, driver, 2)
    driver.refuse = True
    r.run("OPENACE_DRY UNIT=ace0 MINUTES=30 TEMP=40")
    r.printer.get_reactor().advance(3.0)
    said = [m for m in responses(r) if "could not" in m]
    assert said and not any("for this print" in m for m in said), said
    assert any("ACE A's dryer could not be set to 40" in m or "ACE A dryer could not be set to 40" in m
               for m in said), said
    assert "ace0" not in r.obj._derate_attempts
    assert [c for c in driver.dryer.calls if c[0] == "start"][-1][1] == 40      # never retried hotter


# Re-review of 34e58c4 ----------------------------------------------------------------------------------
def test_a_lost_ack_reaches_the_plan_as_unanswered(rig, monkeypatch, clock):
    class LostAck(SimDriver):
        def set_dryer(self, temperature, minutes, on_done):
            if temperature:
                self.dryer.start(temperature, minutes)
                on_done({"state": "unknown", "reason": "dryer command was not acknowledged"})
                return OpResult(True, "dryer")
            return SimDriver.set_dryer(self, temperature, minutes, on_done)
    r = rig()
    clock(r)
    driver = LostAck(Dryer())
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    tick(r, driver, 3)
    plan = r.obj._drying_plans["ace0"]
    assert plan.active and plan._run["verified"]


def test_a_motion_fault_from_a_print_feed_is_not_a_dryer_fault(rig, monkeypatch):
    from openace.drivers.runtime import MOTION_AFTER_STOP_FAULT
    r = rig()
    snap = UnitSnapshot("ace0", 1, 1, True, [], MOTION_AFTER_STOP_FAULT, DeviceIdentity("uid:1"))
    driver = SimpleNamespace(snapshot=lambda: snap, set_dryer=None)
    monkeypatch.setattr(r.obj, "_dryer_driver", lambda unit_id: driver)
    assert r.obj._unit_fault("ace0") is None
    snap2 = UnitSnapshot("ace0", 1, 1, True, [], "status request refused: queue full", DeviceIdentity("uid:1"))
    driver.snapshot = lambda: snap2
    assert r.obj._unit_fault("ace0") == "status request refused: queue full"


def test_after_a_lowering_gives_up_the_policy_is_not_walked_every_poll(rig, monkeypatch):
    from tests.klipper.test_dryer_print_cap import SlowStopDryer, job_polls, poll_setup
    r = rig()
    dryer = SlowStopDryer(r.printer.get_reactor(), 65, 300, delay=1e9)    # never reports stop
    calls = []
    poll_setup(r, monkeypatch, dryer, cap=55, calls=calls)
    r.obj.job_active = True
    job_polls(r, 80)
    assert any("could not be lowered" in m for m in responses(r))
    r.obj.store.dryer_derated.clear()                   # the restore path walks it for its own record
    dryer.state, dryer.target, dryer.stop_at = "keeping", 65, None    # the stop was lost: still heating
    calls.clear()
    job_polls(r, 20)
    assert calls == [], calls


def test_the_fault_refusal_names_no_unit_id(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    driver.dryer.unit_fault = "cannot open ace0: no such device"
    gcmd = SimpleNamespace(error=lambda m: RuntimeError(m), get_int=lambda *a, **k: None)
    with pytest.raises(RuntimeError) as err:
        r.obj._start_drying_plan(gcmd, "ace0", "until_dry", 20, None, None)
    assert "ace0" not in str(err.value) and "ACE A" in str(err.value), str(err.value)


# 5. a run left behind by a disconnect (owner: the plan stops; the unit may keep its run) --------------
def _plan_then_disconnect(r, monkeypatch):
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    tick(r, driver, 20)
    driver.dryer.connected = False
    tick(r, driver, 5)
    plan = r.obj._drying_plans["ace0"]
    assert plan.phase == "stopped" and plan.reason == "unit disconnected"
    return driver, plan


def test_host_stops_the_run_left_behind_on_reconnect_and_says_so(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver, plan = _plan_then_disconnect(r, monkeypatch)
    starts = len([c for c in driver.dryer.calls if c[0] == "start"])
    driver.dryer.connected = True
    tick(r, driver, 2)
    assert driver.dryer.state == "stop"
    assert [c for c in driver.dryer.calls if c[0] == "stop"] == [("stop",)]
    assert len([c for c in driver.dryer.calls if c[0] == "start"]) == starts
    said = [m for m in responses(r) if "after it reconnected" in m]
    assert said == ["openace: ACE A dryer stopped after it reconnected (drying was stopped when it "
                    "disconnected)"], said
    assert saved_doc(r)["drying"]["plans"]["ace0"]["orphan_run"] is None


def test_host_a_timer_the_person_starts_after_the_disconnect_is_not_stopped(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver, plan = _plan_then_disconnect(r, monkeypatch)
    driver.dryer.connected = True
    driver.dryer.stop()                       # the person stops it and starts a timer at the same 45 C
    r.run("OPENACE_DRY UNIT=ace0 MINUTES=60 TEMP=45")
    assert plan.orphan_run is None
    stops = len([c for c in driver.dryer.calls if c[0] == "stop"])
    tick(r, driver, 3)
    assert driver.dryer.state in ("starting", "keeping")
    assert len([c for c in driver.dryer.calls if c[0] == "stop"]) == stops


def test_the_print_cap_leaves_a_run_left_behind_to_the_plan_which_stops_it(rig, monkeypatch, clock):
    """Re-review of 74114a9: after a reconnect the 2 s derate came before the 20 s drying tick, lowered
    the run left behind, the watch then took it for a person's dryer, and restore reheated it later."""
    r = rig()
    clock(r)
    driver, plan = _plan_then_disconnect(r, monkeypatch)
    monkeypatch.setattr(r.obj, "_feeding_units", lambda: {"ace0"} if r.obj.job_active else set())
    monkeypatch.setattr(r.obj, "_dryer_policy", lambda unit_id, limits=None: {
        "feeding": r.obj.job_active, "feeding_limit": 40, "limit": 45, "recommended": "PLA",
        "limited_by": None, "choices": []})
    driver.dryer.connected = True
    r.obj.job_active = True                             # a print feeds from the unit (cap 40 < 45)
    r.obj.derate_dryers_for_print()
    r.printer.get_reactor().advance(3.0)
    assert not any(c[0] == "start" and c[1] == 40 for c in driver.dryer.calls), driver.dryer.calls
    assert "ace0" not in r.obj.store.dryer_derated
    tick(r, driver, 2)
    assert driver.dryer.state == "stop"
    assert any("after it reconnected" in m for m in responses(r))
    r.obj.job_active = False
    r.obj.restore_dryers_after_print()
    r.printer.get_reactor().advance(3.0)
    assert driver.dryer.state == "stop"                 # nothing reheats it
