"""DRY-01 §2: one owner per unit, and the print cap in the job poll (T13, T19, T21, T27, T28, T34)."""
import pytest

from openace.interfaces.types import OpResult
from tests.klipper.test_dryer_restore import FakeDryer, settle
from tests.klipper.test_drying_plans import SimDriver, attach, clock, tick  # noqa: F401
from tests.klipper.test_full_extra import rig, Rig  # noqa: F401
from tests.model.drying_sim import Dryer


class SlowStopDryer(FakeDryer):
    """Takes `delay` seconds of reactor time to report stop after a stop."""
    def __init__(self, reactor, target, minutes, delay=20.0):
        FakeDryer.__init__(self, target, minutes)
        self.reactor, self.delay, self.stop_at = reactor, delay, None

    def dryer_status(self):
        if self.stop_at is not None and self.reactor.monotonic() >= self.stop_at:
            self.state, self.target, self.stop_at = "stop", None, None
        return FakeDryer.dryer_status(self)

    def set_dryer(self, temperature, minutes, on_done):
        self.calls.append((temperature, minutes))
        if temperature == 0:
            self.state = "stopping"
            self.stop_at = self.reactor.monotonic() + self.delay
            return OpResult(True, "dryer")
        if self.state != "stop":
            return OpResult(False, "dryer", "dryer is active")
        self.state, self.target, self.left = "keeping", temperature, minutes
        return OpResult(True, "dryer")


def poll_setup(r, monkeypatch, dryer, cap=40, calls=None):
    monkeypatch.setattr(r.obj, "_reconcile_print_state", lambda: None)
    monkeypatch.setattr(r.obj, "_dryer_driver", lambda unit_id: dryer if unit_id == "ace0" else None)

    def policy(unit_id, limits=None):
        if calls is not None:
            calls.append(unit_id)
        return {"feeding": r.obj.job_active, "feeding_limit": cap, "limit": 55}
    monkeypatch.setattr(r.obj, "_dryer_policy", policy)
    monkeypatch.setattr(r.obj, "_feeding_units", lambda: {"ace0"} if r.obj.job_active else set())


def job_polls(r, seconds, every=2.0):
    reactor = r.printer.get_reactor()
    for _ in range(int(seconds / every)):
        r.obj.lifecycle._poll_print_state(reactor.monotonic())
        reactor.advance(every)


def test_t19_a_print_that_starts_already_loaded_is_capped_within_one_job_poll(rig, monkeypatch):
    r = rig()
    dryer = FakeDryer(45, 300)
    poll_setup(r, monkeypatch, dryer)
    r.obj.job_active = True                       # no operation ran: the filament was already loaded
    job_polls(r, 4)
    assert dryer.state == "keeping" and dryer.target == 40, dryer.calls


def test_t27_a_slow_stop_under_a_2s_job_poll_gives_exactly_one_stop_and_one_start(rig, monkeypatch):
    r = rig()
    dryer = SlowStopDryer(r.printer.get_reactor(), 45, 300, delay=20.0)
    poll_setup(r, monkeypatch, dryer)
    r.obj.job_active = True
    job_polls(r, 40)
    assert dryer.calls == [(0, 0), (40, 300)], dryer.calls


def test_t27_a_30s_give_up_alerts_once_and_is_not_retried_this_episode(rig, monkeypatch):
    r = rig()
    dryer = SlowStopDryer(r.printer.get_reactor(), 65, 300, delay=1e9)    # never reports stop
    poll_setup(r, monkeypatch, dryer, cap=55)
    r.obj.job_active = True
    job_polls(r, 80)
    assert dryer.calls == [(0, 0)], dryer.calls
    said = [m for m in r.printer.lookup_object("gcode").responses if "could not be lowered" in m]
    assert said == ["openace: ACE A's dryer could not be lowered for the print; it is still at 65 °C. "
                    "Stop drying on the screen if this spool is printing."], said
    # A new feeding episode may try again.
    dryer.state, dryer.target, dryer.stop_at = "keeping", 65, None
    r.obj.job_active = False
    job_polls(r, 4)
    r.obj.job_active = True
    job_polls(r, 4)
    assert dryer.calls.count((0, 0)) == 2


def test_t27_a_refused_start_at_the_cap_is_retried_once_then_off_never_hot(rig, monkeypatch):
    from tests.klipper.test_dryer_restore import CountingRefuser
    r = rig()
    dryer = CountingRefuser(45, 120, refuse=40, times=99)
    poll_setup(r, monkeypatch, dryer)
    r.obj.job_active = True
    job_polls(r, 20)
    assert all(t <= 40 for t, _ in dryer.calls), dryer.calls
    assert [t for t, _ in dryer.calls].count(40) == 2 and dryer.state == "stop"
    said = [m for m in r.printer.lookup_object("gcode").responses if "so it is off" in m]
    assert len(said) == 1


def test_t28_the_policy_is_not_walked_when_the_cached_row_is_at_or_below_the_cap(rig, monkeypatch):
    r = rig()
    dryer = FakeDryer(45, 300)
    calls = []
    poll_setup(r, monkeypatch, dryer, calls=calls)
    r.obj.job_active = True
    job_polls(r, 4)
    assert dryer.target == 40
    # The restore path reads the policy for a derated unit; without that record, the derate's own
    # check stops at the cached row on every poll.
    r.obj.store.dryer_derated.clear()
    calls.clear()
    job_polls(r, 20)
    assert calls == [], calls
    dryer.state, dryer.target = "stop", None
    job_polls(r, 10)
    assert calls == []


def test_t13_derate_and_restore_skip_a_planned_unit_and_a_plan_start_drops_the_record(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    attach(r, monkeypatch, driver)
    monkeypatch.setattr(r.obj, "_feeding_units", lambda: {"ace0"} if r.obj.job_active else set())
    r.obj.store.dryer_derated["ace0"] = {"nominal": 45, "cap": 40}
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    assert "ace0" not in r.obj.store.dryer_derated
    tick(r, driver, 2)
    calls = list(driver.dryer.calls)
    r.obj.job_active = True
    r.obj.derate_dryers_for_print()
    r.obj.store.dryer_derated["ace0"] = {"nominal": 45, "cap": 40}
    r.obj.job_active = False
    r.obj.restore_dryers_after_print()
    r.printer.get_reactor().advance(3.0)
    assert driver.dryer.calls == calls                    # neither touched the planned unit
    assert "ace0" not in r.obj.store.dryer_derated


def test_t19_with_a_plan_the_print_cap_lands_on_the_next_tick(rig, monkeypatch, clock):
    r = rig()
    clock(r)
    driver = SimDriver(Dryer())
    state = attach(r, monkeypatch, driver, limit=45, feeding_limit=40)
    monkeypatch.setattr(r.obj, "_feeding_units", lambda: {"ace0"} if r.obj.job_active else set())
    r.run("OPENACE_DRY UNIT=ace0 HUMIDITY=20")
    tick(r, driver, 5)
    assert driver.dryer.target == 45
    r.obj.job_active = True
    state["feeding"] = True
    r.obj.derate_dryers_for_print()                       # the job poll brings the plan's tick forward
    tick(r, driver, 2)
    assert driver.dryer.target == 40
    assert r.obj._drying_plans["ace0"].status()["commanded_temp"] == 40


def test_t21_every_line_names_the_unit_by_its_label_even_with_no_letter_yet(rig, monkeypatch):
    r = rig()
    dryer = FakeDryer(45, 300)
    poll_setup(r, monkeypatch, dryer)
    r.obj.store.unit_letters = {}                         # not assigned yet
    r.obj.job_active = True
    job_polls(r, 4)
    r.obj.job_active = False
    job_polls(r, 4)
    lines = [m for m in r.printer.lookup_object("gcode").responses if "dryer" in m]
    assert any("ACE A dryer lowered from 45 C to 40 C" in m for m in lines), lines
    assert any("ACE A dryer back to 45 C" in m for m in lines), lines
    assert not any("ace0" in m for m in lines), lines
