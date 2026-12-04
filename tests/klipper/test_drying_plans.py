"""DRY-01 host tests: the Klipper side of humidity drying (T11, T12, T15, T17, T22, T23, T29, T37)."""
import ast
import json
from types import SimpleNamespace

import pytest

from openace.drivers.profiles import HumidityReading
from openace.interfaces.types import DeviceIdentity, OpResult, UnitSnapshot
from openace.model import drying_plan
from tests.klipper.test_full_extra import rig, Rig  # noqa: F401
from tests.model.drying_sim import Dryer, settled_tracker

FINE = HumidityReading("status", 0.1, 10, resolution_c=0.1)


class SimDriver:
    """The driver surface the host uses, over the scripted dryer."""

    def __init__(self, dryer, humidity=True, reading=FINE, key="uid:1"):
        self.dryer = dryer
        self.humidity, self.reading = humidity, reading
        self.key = key
        self.t = 0.0

    def dryer_status(self):
        d = self.dryer
        running = d.state in ("starting", "keeping")
        return {"supported": True, "connected": d.connected, "state": d.fault or d.state,
                "target_c": d.target if running else None, "remaining_minutes": d.remaining,
                "duration_minutes": d.duration, "temperature_c": d.temp, "humidity_percent": d.rh(self.t),
                "limits": {"minimum_c": 15, "maximum_c": 65, "maximum_minutes": 1440},
                "abnormal": d.abnormal,
                "humidity_supported": self.humidity,
                "humidity_reading": None if self.reading is None else {
                    "source": self.reading.source, "resolution_rh": self.reading.resolution_rh,
                    "min_samples": self.reading.min_samples,
                    "resolution_c": self.reading.resolution_c}}

    def set_dryer(self, temperature, minutes, on_done):
        ok, why = self.dryer.stop() if temperature == 0 else self.dryer.start(temperature, minutes)
        on_done({"state": "acknowledged" if ok else "refused", "reason": why})
        return OpResult(True, "dryer")

    def snapshot(self):
        # A real UnitSnapshot: the unit's identity is `device` (DeviceIdentity), None until identified.
        slots = [SimpleNamespace(index=0, motion="error", motion_word="motor_error")] if self.slot_error else []
        return UnitSnapshot("ace0", 1, 1, self.dryer.connected, slots, self.dryer.unit_fault,
                            DeviceIdentity(self.key) if self.key is not None else None)

    slot_error = False


def attach(r, monkeypatch, driver, families=("PLA",), feeding=False, limit=45, feeding_limit=40):
    monkeypatch.setattr(r.obj, "_reconcile_print_state", lambda: None)
    monkeypatch.setattr(r.obj, "_dryer_driver", lambda unit_id: driver if unit_id == "ace0" else None)
    state = {"feeding": feeding}
    monkeypatch.setattr(r.obj, "_dryer_policy", lambda unit_id, limits=None: {
        "feeding": state["feeding"], "feeding_limit": feeding_limit, "limit": limit, "recommended": "PLA",
        "limited_by": None, "choices": [{"material": "PLA", "temp": 45, "effective": 45, "minutes": 480}]})
    monkeypatch.setattr(r.obj, "_present_families", lambda unit_id: list(families))
    r.obj._settle_trackers["ace0"] = settled_tracker()
    return state


def tick(r, driver, minutes=1.0):
    """Advance the dryer and the plan clock together, ticking the host as the timer would."""
    steps = int(minutes * 60 / drying_plan.TICK_S)
    for _ in range(max(1, steps)):
        r.obj._drying_pass()
        driver.dryer.advance(drying_plan.TICK_S)
        driver.t += drying_plan.TICK_S
        r.obj._boottime_offset += drying_plan.TICK_S


@pytest.fixture
def clock(monkeypatch):
    def install(r):
        r.obj._boottime_offset = 1000.0
        monkeypatch.setattr(r.obj, "_boottime", lambda: r.obj._boottime_offset)
    return install


def responses(r):
    return r.printer.lookup_object("gcode").responses


def saved_doc(r):
    vars_ = r.printer.lookup_object("save_variables").allVariables
    for value in vars_.values():
        doc = value if isinstance(value, dict) else (ast.literal_eval(value) if isinstance(value, str) else None)
        if isinstance(doc, dict) and "drying" in doc:
            return doc
    return None


def test_t17_the_command_starts_a_plan_and_a_second_one_replaces_it(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    plan = r.obj._drying_plans["ace0"]
    assert plan.mode == "until_dry" and plan.level_rh == 20 and plan.temp_c == 45
    assert plan.min_min == 360 and plan.max_min == 720
    tick(r, driver)
    assert driver.dryer.state in ("starting", "keeping") and driver.dryer.target == 45
    r.run("OPENACE_DRY UNIT=ace0 MODE=keep_dry HUMIDITY=25")
    assert plan.phase == "stopped" and plan.reason == "replaced"
    assert r.obj._drying_plans["ace0"].mode == "keep_dry"
    assert any("ACE A drying" in m for m in responses(r))
    assert not any("ace0" in m for m in responses(r) if "drying" in m)


def test_t17_stop_ends_the_plan_and_stops_the_dryer(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    tick(r, driver, 2)
    r.run("OPENACE_DRY_STOP UNIT=ace0")
    plan = r.obj._drying_plans["ace0"]
    assert plan.phase == "stopped" and plan.reason == "stopped" and driver.dryer.state == "stop"
    tick(r, driver, 5)
    assert driver.dryer.state == "stop"


def test_t17_a_timer_replaces_a_plan(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    tick(r, driver, 2)
    r.run("OPENACE_DRY UNIT=ace0 MINUTES=30 TEMP=40")
    r.printer.get_reactor().advance(3.0)
    assert r.obj._drying_plans["ace0"].reason == "replaced"
    assert driver.dryer.target == 40 and driver.dryer.duration == 30


def test_t23_ace1_humidity_modes_are_refused_in_words_and_timer_is_unaffected(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer(), humidity=False)
    attach(r, monkeypatch, driver)
    with pytest.raises(Exception) as err:
        r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    assert ("ACE A does not report humidity, so it can only dry for a set time. Choose a time on the "
            "Duration button, or use MINUTES=.") in str(err.value)
    assert "ace0" not in str(err.value)
    assert "ace0" not in r.obj._drying_plans
    r.run("OPENACE_DRY UNIT=ace0 MINUTES=60")
    assert driver.dryer.target == 45


def test_t22_published_plan_is_json_safe(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    content = r.obj._dryer_content()
    assert content["units"]["ace0"]["plan"] is None
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    tick(r, driver, 3)
    content = r.obj._dryer_content()
    plan = content["units"]["ace0"]["plan"]
    assert json.loads(json.dumps(content)) == content
    assert plan["mode"] == "until_dry" and plan["phase"] == "drying" and plan["level"] == 20
    assert set(plan) == {"mode", "kind", "phase", "level", "humidity_room", "room_temp", "target_temp",
                         "commanded_temp", "humidity_trend", "elapsed_min", "min_min", "max_min",
                         "run_min", "reason"}
    for choice in content["units"]["ace0"]["policy"]["choices"]:
        json.dumps(choice)


def test_t11_an_exception_in_the_plan_tick_ends_it_stops_and_alerts(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    tick(r, driver, 2)
    plan = r.obj._drying_plans["ace0"]
    monkeypatch.setattr(plan, "tick", lambda o: 1 / 0)
    tick(r, driver)
    assert plan.phase == "stopped" and plan.reason == "internal error"
    assert driver.dryer.state == "stop"
    said = [m for m in responses(r) if "internal error" in m]
    assert said == ["openace: openACE stopped ACE A's drying after an internal error; the dryer may run "
                    "until its current run ends."]
    assert "ace0" not in r.obj._dryer_retargeting


def test_t12_a_failed_save_warns_once_and_the_plan_goes_on(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    monkeypatch.setattr(r.obj, "_persist_candidate", lambda literal, revision: 1 / 0)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    tick(r, driver, 30)
    assert r.obj._drying_plans["ace0"].active
    warned = [m for m in responses(r) if "could not be saved" in m]
    assert len(warned) == 1


def test_t29_a_shutdown_stops_every_plan_saves_it_and_a_restart_leaves_it_stopped(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    tick(r, driver, 5)
    starts = [c for c in driver.dryer.calls if c[0] == "start"]
    r.obj._drying_on_shutdown()
    plan = r.obj._drying_plans["ace0"]
    assert plan.phase == "stopped" and plan.reason == "printer shutdown"
    doc = saved_doc(r)
    assert doc["drying"]["plans"]["ace0"]["phase"] == "stopped"
    # A restart (same boot, or a new boot id): the plan stays stopped and nothing is started.
    for boot in ("same", "new"):
        q = drying_plan.Plan.from_record(doc["drying"]["plans"]["ace0"],
                                         r.obj._drying_boot_id if boot == "same" else "other", 5000.0)
        assert not q.active and q.tick(drying_plan.Observation(now=0, connected=True, state="stop")) == []
    assert [c for c in driver.dryer.calls if c[0] == "start"] == starts
    # The person starts it again as a new plan.
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    assert r.obj._drying_plans["ace0"].active


def test_t29_the_shutdown_handler_marks_plans_before_anything_else(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    order = []
    real = r.obj._drying_on_shutdown
    monkeypatch.setattr(r.obj, "_drying_on_shutdown", lambda: (order.append("drying"), real())[1])
    monkeypatch.setattr(r.obj, "_shut_down_background", lambda reason: order.append("background"))
    r.obj._on_shutdown()
    assert order == ["drying", "background"]


def test_t37_a_saved_plan_resumes_after_a_restart(rig, monkeypatch, clock, tmp_path):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    tick(r, driver, 30)
    doc = saved_doc(r)
    assert doc["features"] == 10 and doc["drying"]["plans"]["ace0"]["phase"] == "drying"
    # A fresh host loading that record: the plan resumes on its first tick.
    r.obj._drying_plans.clear()
    r.obj.store.drying = doc["drying"]
    driver.dryer.stop()                                 # power loss: the unit is off
    r.obj._drying_boot_id = "another-boot"
    r.obj._start_drying()
    plan = r.obj._drying_plans["ace0"]
    tick(r, driver)
    assert plan.reason == "resumed after the printer restarted" and driver.dryer.state != "stop"


def test_t15_a_different_unit_at_that_id_ends_the_plan(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    tick(r, driver, 5)
    doc = saved_doc(r)
    r.obj._drying_plans.clear()
    r.obj.store.drying = doc["drying"]
    driver.key = "uid:other"
    r.obj._start_drying()
    tick(r, driver)
    assert r.obj._drying_plans["ace0"].reason == "a different unit is connected"


def test_dry_profile_commands_save_and_reset(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    r.run("OPENACE_DRY_PROFILE_SET MATERIAL=PLA TEMP=40 HUMIDITY=15 MIN_HOURS=2 MAX_HOURS=4")
    assert r.obj.store.drying["profiles"]["PLA"] == {"temp_c": 40, "level_rh": 15, "min_min": 120,
                                                     "max_min": 240}
    assert saved_doc(r)["drying"]["profiles"]["PLA"]["temp_c"] == 40
    with pytest.raises(Exception) as err:
        r.run("OPENACE_DRY_PROFILE_SET MATERIAL=PLA TEMP=60")
    assert "45" in str(err.value)
    r.run("OPENACE_DRY_PROFILE_RESET MATERIAL=PLA")
    assert "PLA" not in r.obj.store.drying["profiles"]


def test_a_user_profile_sets_the_plan(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY_PROFILE_SET MATERIAL=PLA TEMP=40 HUMIDITY=15 MIN_HOURS=2 MAX_HOURS=4")
    r.run("OPENACE_DRY UNIT=ace0 MODE=until_dry MATERIAL=PLA")
    plan = r.obj._drying_plans["ace0"]
    assert (plan.temp_c, plan.level_rh, plan.min_min, plan.max_min) == (40, 15, 120, 240)


@pytest.mark.parametrize("what,words", [
    ("fault", "ACE A's dryer reports a heater fault; it needs a power cycle"),
    ("abnormal", "ACE A's dryer reports a status openACE does not recognise"),
    ("unit", "ACE A reports an error (status read failed)")])
def test_t43_a_humidity_request_is_refused_while_a_fault_is_present(rig, monkeypatch, clock, what, words):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    if what == "fault":
        driver.dryer.fault = "ptc_error"
    elif what == "abnormal":
        driver.dryer.abnormal = True
    else:
        driver.dryer.unit_fault = "status read failed"
    with pytest.raises(Exception) as err:
        r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    assert words in str(err.value) and "ace0" not in str(err.value)
    assert "ace0" not in r.obj._drying_plans


def test_t42_host_a_unit_fault_mid_plan_stops_it(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    tick(r, driver, 5)
    driver.dryer.unit_fault = "status read failed"
    tick(r, driver)
    plan = r.obj._drying_plans["ace0"]
    assert plan.phase == "stopped" and plan.reason == "unit error" and driver.dryer.state == "stop"
    assert any("ACE A reports an error (status read failed), so drying has stopped" in m for m in responses(r))


def test_t44_slot_errors_and_other_attention_items_do_not_stop_drying(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    tick(r, driver, 5)
    driver.slot_error = True                               # a slot's motor_error, unrelated to the dryer
    monkeypatch.setattr(r.obj, "_alerts", lambda: [{"kind": "assist_runaway", "unit": "ace0", "slot": 0,
                                                    "severity": "critical", "message": "x"}])
    r.obj.job_active = True                                # and a print (pause or not) in progress
    tick(r, driver, 10)
    assert r.obj._drying_plans["ace0"].active


def test_a_humidity_reading_without_resolution_c_is_read_as_whole_degrees():
    """DRY-02 §2: an H1 outcome that omits the temperature step is whole C, the conservative reading."""
    from tests.klipper.loader import load_extra
    host = load_extra().OpenACE
    old = host._humidity_reading({"humidity_reading": {"source": "status", "resolution_rh": 0.1,
                                                       "min_samples": 10}})
    assert old == HumidityReading("status", 0.1, 10, 1.0)
    new = host._humidity_reading({"humidity_reading": {"source": "status", "resolution_rh": 0.1,
                                                       "min_samples": 10, "resolution_c": 0.1}})
    assert new.resolution_c == 0.1
    assert host._humidity_reading({"humidity_reading": None}) is None
