"""A dryer openACE lowered for a print is set back to what the person had chosen once no print feeds
from that unit (hardware 2026-12-01: ACE B stayed at the lowered 40 C after CANCEL_PRINT).

Restored within one print-state poll after the print completes, is cancelled or fails, or after its feed
moves to another unit; never when the person changed or stopped the dryer in the meantime.
"""
from types import SimpleNamespace

import pytest

from openace.interfaces.types import OpResult
from tests.klipper.test_full_extra import rig, Rig  # noqa: F401


class FakeDryer:
    def __init__(self, target, minutes):
        self.state, self.target, self.left = "keeping", target, minutes
        self.calls = []

    def dryer_status(self):
        return {"state": self.state, "target_c": self.target if self.state != "stop" else None,
                "remaining_minutes": self.left}

    def set_dryer(self, temperature, minutes, on_done):
        self.calls.append((temperature, minutes))
        if temperature == 0:
            self.state, self.target = "stop", None
        else:
            self.state, self.target, self.left = "keeping", temperature, minutes
        return OpResult(True, "dryer")


def drying(r, monkeypatch, target=45, cap=40, minutes=120):
    dryer = FakeDryer(target, minutes)
    feeding = {"ace0": True}
    # The rig runs no real print: the job state is the test's to set, not print_stats'.
    monkeypatch.setattr(r.obj, "_reconcile_print_state", lambda: None)
    monkeypatch.setattr(r.obj, "_dryer_driver", lambda unit_id: dryer if unit_id == "ace0" else None)
    monkeypatch.setattr(r.obj, "_dryer_policy", lambda unit_id, limits=None: {
        "feeding": feeding["ace0"] and r.obj.job_active, "feeding_limit": cap, "limit": 55})
    monkeypatch.setattr(r.obj, "_feeding_units",
                        lambda: {"ace0"} if feeding["ace0"] and r.obj.job_active else set())
    return dryer, feeding


def settle(r):
    r.printer.get_reactor().advance(3.0)


def lowered(r, monkeypatch, **kw):
    dryer, feeding = drying(r, monkeypatch, **kw)
    r.obj.job_active = True
    r.obj.derate_dryers_for_print()
    settle(r)
    assert dryer.state == "keeping" and dryer.target == 40, dryer.calls
    return dryer, feeding


@pytest.mark.parametrize("end", ["complete", "cancelled", "error"])
def test_the_persons_temperature_comes_back_within_one_poll_after_the_print_ends(rig, monkeypatch, end):
    r = rig()
    dryer, _ = lowered(r, monkeypatch)
    r.obj._clear_job("print %s" % end)
    r.obj.job_active = False
    r.obj.lifecycle._poll_print_state(r.printer.get_reactor().monotonic())
    settle(r)
    assert dryer.state == "keeping" and dryer.target == 45, dryer.calls
    assert any("dryer back to 45 C" in m for m in r.printer.lookup_object("gcode").responses)


def test_it_comes_back_when_the_feed_moves_to_another_unit(rig, monkeypatch):
    r = rig()
    dryer, feeding = lowered(r, monkeypatch)
    feeding["ace0"] = False                       # the print now feeds from another unit
    r.obj.restore_dryers_after_print()
    settle(r)
    assert dryer.target == 45


def test_a_dryer_the_person_changed_since_is_left_alone(rig, monkeypatch):
    r = rig()
    dryer, _ = lowered(r, monkeypatch)
    dryer.set_dryer(50, 60, None)                 # the person set it themselves
    r.obj.job_active = False
    r.obj.restore_dryers_after_print()
    settle(r)
    assert dryer.target == 50
    assert dryer.calls[-1] == (50, 60)


def test_a_dryer_the_person_stopped_stays_stopped(rig, monkeypatch):
    r = rig()
    dryer, _ = lowered(r, monkeypatch)
    dryer.set_dryer(0, 0, None)
    r.obj.job_active = False
    r.obj.restore_dryers_after_print()
    settle(r)
    assert dryer.state == "stop"


def test_nothing_is_restored_while_the_print_still_feeds_from_it(rig, monkeypatch):
    r = rig()
    dryer, _ = lowered(r, monkeypatch)
    r.obj.restore_dryers_after_print()
    settle(r)
    assert dryer.target == 40


class RefusingDryer(FakeDryer):
    """Refuses (or raises on) a start at one temperature."""
    def __init__(self, target, minutes, refuse, raises=False):
        FakeDryer.__init__(self, target, minutes)
        self.refuse, self.raises = refuse, raises

    def set_dryer(self, temperature, minutes, on_done):
        if temperature == self.refuse:
            self.calls.append((temperature, minutes))
            if self.raises:
                raise RuntimeError("link dropped")
            return OpResult(False, "dryer", "unit busy")
        return FakeDryer.set_dryer(self, temperature, minutes, on_done)


@pytest.mark.parametrize("raises", [False, True])
def test_a_refused_restore_goes_back_to_the_lowered_target_and_says_so(rig, monkeypatch, raises):
    r = rig()
    dryer, _ = lowered(r, monkeypatch)
    bad = RefusingDryer(dryer.target, dryer.left, refuse=45, raises=raises)
    monkeypatch.setattr(r.obj, "_dryer_driver", lambda unit_id: bad if unit_id == "ace0" else None)
    r.obj.job_active = False
    r.obj.restore_dryers_after_print()
    settle(r)
    assert bad.state == "keeping" and bad.target == 40, bad.calls
    said = [m for m in r.printer.lookup_object("gcode").responses if "could not be set to 45 C" in m]
    assert said and "left at 40 C" in said[-1] and "ACE A" in said[-1] and "ace0" not in said[-1], said


class CountingRefuser(FakeDryer):
    """Refuses (or raises on) the first `times` starts at `refuse`."""
    def __init__(self, target, minutes, refuse, times, raises=False):
        FakeDryer.__init__(self, target, minutes)
        self.refuse, self.times, self.raises = refuse, times, raises

    def set_dryer(self, temperature, minutes, on_done):
        if temperature == self.refuse and self.times > 0:
            self.times -= 1
            self.calls.append((temperature, minutes))
            if self.raises:
                raise RuntimeError("link dropped")
            return OpResult(False, "dryer", "unit busy")
        return FakeDryer.set_dryer(self, temperature, minutes, on_done)


def derating(r, monkeypatch, dryer, cap=40):
    monkeypatch.setattr(r.obj, "_reconcile_print_state", lambda: None)
    monkeypatch.setattr(r.obj, "_dryer_driver", lambda unit_id: dryer if unit_id == "ace0" else None)
    monkeypatch.setattr(r.obj, "_dryer_policy", lambda unit_id, limits=None: {
        "feeding": r.obj.job_active, "feeding_limit": cap, "limit": 55})
    monkeypatch.setattr(r.obj, "_feeding_units", lambda: {"ace0"} if r.obj.job_active else set())
    r.obj.job_active = True


@pytest.mark.parametrize("raises", [False, True])
def test_a_refused_lowering_never_commands_a_target_above_the_cap(rig, monkeypatch, raises):
    r = rig()
    dryer = CountingRefuser(45, 120, refuse=40, times=1, raises=raises)
    derating(r, monkeypatch, dryer)
    r.obj.derate_dryers_for_print()
    settle(r)
    assert all(t <= 40 for t, _ in dryer.calls), dryer.calls
    assert dryer.state == "keeping" and dryer.target == 40, dryer.calls


@pytest.mark.parametrize("raises", [False, True])
def test_a_double_refused_lowering_leaves_the_dryer_off_with_one_labelled_message(rig, monkeypatch, raises):
    r = rig()
    dryer = CountingRefuser(45, 120, refuse=40, times=99, raises=raises)
    derating(r, monkeypatch, dryer)
    r.obj.derate_dryers_for_print()
    settle(r)
    assert all(t <= 40 for t, _ in dryer.calls), dryer.calls
    assert [t for t, _ in dryer.calls].count(40) == 2, dryer.calls
    assert dryer.state == "stop"
    said = [m for m in r.printer.lookup_object("gcode").responses if "could not" in m]
    assert len(said) == 1, said
    assert "ACE A's dryer could not be set to 40 °C for this print, so it is off." in said[0], said
    assert "ace0" not in said[0]


def test_a_restore_poll_during_an_in_flight_lowering_issues_no_second_stop(rig, monkeypatch):
    r = rig()
    dryer, feeding = drying(r, monkeypatch)
    r.obj.job_active = True
    r.obj.derate_dryers_for_print()                       # stop sent; restart a moment later
    r.obj.job_active = False                              # the print ends before the restart
    r.obj.restore_dryers_after_print()
    r.obj.restore_dryers_after_print()
    assert dryer.calls.count((0, 0)) == 1, dryer.calls
    settle(r)
    r.obj.restore_dryers_after_print()                    # a poll once the lowering landed restores
    settle(r)
    # The second stop comes only after the lowering landed: never two stops back to back.
    assert dryer.calls == [(0, 0), (40, 120), (0, 0), (45, 120)], dryer.calls


def test_a_lowering_during_an_in_flight_restore_issues_no_second_stop(rig, monkeypatch):
    r = rig()
    dryer, _ = lowered(r, monkeypatch)
    r.obj.job_active = False
    r.obj.restore_dryers_after_print()                    # stop sent; restart at 45 C a moment later
    stops = dryer.calls.count((0, 0))
    # A status read that still shows a target above the cap (the stop not yet taken), and a print
    # feeding again: a derate now would stop it a second time.
    dryer.state, dryer.target = "keeping", 45
    r.obj.job_active = True
    r.obj.derate_dryers_for_print()
    r.obj.derate_dryers_for_print()
    assert dryer.calls.count((0, 0)) == stops, dryer.calls


@pytest.mark.parametrize("where", ["stop", "status"])
def test_the_in_flight_guard_clears_after_an_exception(rig, monkeypatch, where):
    r = rig()
    dryer, _ = drying(r, monkeypatch)
    real_set, real_status = dryer.set_dryer, dryer.dryer_status
    broken = {"on": True}
    if where == "stop":
        def set_dryer(temperature, minutes, on_done):
            if broken["on"] and temperature == 0:
                raise RuntimeError("link dropped")
            return real_set(temperature, minutes, on_done)
        dryer.set_dryer = set_dryer
    else:
        def dryer_status():
            if broken["on"] and dryer.state == "stop":
                raise RuntimeError("link dropped")
            return real_status()
        dryer.dryer_status = dryer_status
    r.obj.job_active = True
    try:
        r.obj.derate_dryers_for_print()
    except RuntimeError:
        pass
    settle(r)
    assert "ace0" not in r.obj._dryer_retargeting
    broken["on"] = False
    dryer.state, dryer.target = "keeping", 45
    r.obj.job_active = False                              # that feeding episode ends ...
    r.obj.derate_dryers_for_print()
    r.obj.job_active = True                               # ... and the next one may lower it again
    r.obj.derate_dryers_for_print()
    settle(r)
    assert dryer.target == 40, dryer.calls


def test_the_in_flight_guard_clears_when_the_restart_timer_itself_raises(rig, monkeypatch):
    r = rig()
    dryer, _ = lowered(r, monkeypatch)
    real_policy = r.obj._dryer_policy
    broken = {"on": False}

    def policy(unit_id, limits=None):
        if broken["on"]:
            raise RuntimeError("policy read failed")
        return real_policy(unit_id, limits)
    monkeypatch.setattr(r.obj, "_dryer_policy", policy)
    r.obj.job_active = False
    r.obj.restore_dryers_after_print()                    # stop sent; the timer reads the policy
    broken["on"] = True
    settle(r)
    assert "ace0" not in r.obj._dryer_retargeting
    broken["on"] = False
    dryer.state, dryer.target = "keeping", 45             # running hot again, a print feeding
    r.obj.job_active = True
    r.obj.derate_dryers_for_print()                       # not skipped: the flag was cleared
    settle(r)
    assert dryer.target == 40, dryer.calls


def test_a_print_feeding_again_before_the_restart_keeps_the_lowered_target(rig, monkeypatch):
    r = rig()
    dryer, feeding = lowered(r, monkeypatch)
    r.obj.job_active = False
    r.obj.restore_dryers_after_print()                    # stops it, to restart at 45 C a moment later
    r.obj.job_active = True                               # ...but a print feeds from it again first
    settle(r)
    assert dryer.target == 40, dryer.calls
    assert r.obj.store.dryer_derated["ace0"] == {"nominal": 45, "cap": 40}


def test_the_record_survives_a_restart(rig, monkeypatch, tmp_path):
    from openace.model.persistence import from_document, to_document
    r = rig()
    lowered(r, monkeypatch)
    doc = to_document(r.obj.store.snapshot())
    assert doc["dryer_derated"] == {"ace0": {"nominal": 45, "cap": 40}}
    assert from_document(doc).dryer_derated == {"ace0": {"nominal": 45, "cap": 40}}
    saved = r.printer.lookup_object("save_variables").allVariables
    assert any("dryer_derated" in str(v) and "'nominal': 45" in str(v) for v in saved.values()), saved
