"""DRY-01 rig tests for the plan controller (§6: T1-T10, T16, T18, T20, T25, T26, T30-T41)."""
import json
import re

import pytest

from openace.drivers.profiles import HumidityReading
from openace.model import humidity as hum
from openace.model import drying_plan
from openace.model.drying_plan import (DAY_S, KEEP_CAP_S, MAX_REFUSALS, Plan, REACH_S, RUN_MIN,
                                       SettleTracker, TICK_S, plan_record_from)
from tests.model.drying_sim import FINE, WHOLE, Dryer, Rig, new_plan, settled_tracker

ROOM_AH = hum.ah(22.0, 50.0)


def wet(rise_min=40, peak=14.0, fall_per_h=3.0, floor=3.0):
    """A wet spool: AH rises while the spool warms, peaks, then falls to `floor`."""
    def ah(t):
        m = t / 60.0
        if m <= rise_min:
            return ROOM_AH + (peak - ROOM_AH) * m / rise_min
        return max(floor, peak - fall_per_h * (m - rise_min) / 60.0)
    return ah


def rig_for(plan, dryer=None, tracker=None, **kw):
    return Rig(plan, dryer or Dryer(), tracker=tracker or settled_tracker(), **kw)


# T1 -------------------------------------------------------------------------------------------------
def test_t1_below_the_ceiling_for_the_settle_window_stops_once_and_is_done():
    p = new_plan()
    r = rig_for(p, Dryer(ah=wet()))
    r.run(720, until=lambda r: p.phase == "done")
    assert p.phase == "done" and p.reason == ""
    assert len(r.stops()) == 1                       # the single end-of-plan stop
    assert p.room_temp_c == pytest.approx(22.0)
    assert r.dryer.state == "stop"


def test_t1_heating_alone_never_stops_it_and_humidity_room_does_not_move():
    p = new_plan(min_min=600, max_min=1200)
    r = rig_for(p, Dryer())                          # AH flat at the room's: raw RH falls as it heats
    seen = set()
    for _ in range(int(300 * 60 / TICK_S)):
        r.tick()
        if p._ah_now is not None:
            seen.add(p.status()["humidity_room"])
        r.dryer.advance(TICK_S)
        r.bt += TICK_S
        r.t += TICK_S
    assert p.phase in ("drying",) and not r.stops()
    assert seen == {50}
    assert r.dryer.rh(r.t) < 17


def test_t1_a_reading_above_the_ceiling_restarts_the_window():
    base = wet()
    bump = {"on": False}
    p = new_plan()
    r = rig_for(p, Dryer(ah=lambda t: 8.0 if bump["on"] else base(t)))
    r.run(720, until=lambda r: p._window is not None and r.plan.now(r.bt) - p._window > 15 * 60)
    bump["on"] = True
    r.run(2)
    assert p._window is None and p.phase == "drying"
    bump["on"] = False
    r.run(720, until=lambda r: p.phase == "done")
    assert p.phase == "done"


# T2 -------------------------------------------------------------------------------------------------
def test_t2_no_settle_window_before_the_peak_has_passed():
    p = new_plan()
    r = rig_for(p, Dryer(ah=wet(rise_min=40)))
    phases = []
    for _ in range(int(60 * 60 / TICK_S)):
        r.tick()
        phases.append((r.t, p.phase, p._falling))
        r.dryer.advance(TICK_S)
        r.bt += TICK_S
        r.t += TICK_S
    assert all(ph == "drying" and not falling for t, ph, falling in phases if t <= 40 * 60)


def test_t2_a_dry_spool_with_no_rise_resolves_and_may_stop():
    p = new_plan()
    r = rig_for(p, Dryer(ah=lambda t: 3.0))
    assert r.run(300, until=lambda r: p.phase == "done")
    assert p.peak_seen


def test_t2_a_vent_inside_the_window_restarts_it():
    step = hum.ah(45.0, 0.1)
    base = wet()
    vent = {"at": None}
    def ah(t):
        v = base(t)
        if vent["at"] is not None and t >= vent["at"]:
            v -= 5 * step
        return v
    p = new_plan()
    r = rig_for(p, Dryer(ah=ah))
    r.run(720, until=lambda r: p._window is not None and p.now(r.bt) - p._window > 10 * 60)
    before = p._window
    vent["at"] = r.t
    r.run(1)
    assert p._window is not None and p._window > before


# T3 -------------------------------------------------------------------------------------------------
def test_t3_maximum_time_with_its_reason():
    p = new_plan(min_min=60, max_min=120)
    r = rig_for(p, Dryer(ah=lambda t: 14.0 - t / 3600.0))       # still falling, never below the ceiling
    r.run(200, until=lambda r: p._pending == "end" or p.phase == "done")
    assert p._finish_after == ("other", "maximum time reached") or p.reason == "maximum time reached"
    assert p.now(r.bt) <= 120 * 60 + 3 * TICK_S
    r.run(20, until=lambda r: p.phase == "done")
    assert p.phase == "done" and p.reason == "maximum time reached"


def test_t3_a_maintenance_hour_that_escalated_counts_toward_the_maximum():
    p = new_plan(min_min=60, max_min=120)
    start = hum.ah(22.0, 24.0)
    r = rig_for(p, Dryer(ah=lambda t: start - t / 36000.0), tracker=settled_tracker(rh=24.0))
    r.run(1)
    assert p.kind == "maintenance"
    r.run(70)
    assert p.kind == "full"
    r.run(200, until=lambda r: p.phase == "done")
    assert p.reason == "maximum time reached" and p.now(r.bt) <= 125 * 60


# T4 -------------------------------------------------------------------------------------------------
def test_t4_levelled_off_above_the_level_stops_after_min_min_only():
    p = new_plan(min_min=180, max_min=360)
    r = rig_for(p, Dryer())                                       # flat at the room's AH, above the ceiling
    r.run(170)
    assert p.phase == "drying"
    r.run(200, until=lambda r: p.phase == "done")
    assert p.reason == "levelled off above the selected level"
    assert any("The room is at 50 %; without a desiccant ACE B may not get below 20 %" in a for a in r.alerts)


# T5 / T6 (owner rule: no drying with a fault; a missing or stuck reading stops the plan) ---------------
def test_t5_a_missing_reading_stops_the_plan_with_one_alert_and_no_time_only_heating():
    p = new_plan(min_min=180, max_min=360)
    r = rig_for(p, Dryer())
    r.run(10)
    r.dryer.humidity_missing = True
    r.run(30, until=lambda r: not p.active)
    assert p.phase == "stopped" and p.reason == "no humidity reading"
    assert len(r.starts()) == 1 and len(r.stops()) == 1          # it read running: one stop
    said = [a for a in r.alerts if "humidity reading is missing" in a]
    assert len(said) == 1 and "ACE B" in said[0] and "time only" not in said[0], r.alerts
    assert r.saves
    r.run(60)
    assert len(r.starts()) == 1                                    # stays stopped


def test_t5_a_plan_with_no_reading_from_its_start_never_heats_by_time():
    p = new_plan(min_min=180, max_min=360)
    d = Dryer()
    d.humidity_missing = True
    r = rig_for(p, d)
    r.run(400, until=lambda r: not p.active)
    assert p.phase == "stopped" and p.reason == "no humidity reading"
    assert p.now(r.bt) <= 7 * 60


def test_t5_a_real_low_reading_is_not_missing():
    p = new_plan()
    d = Dryer()
    d.rh_override = 2.0
    r = rig_for(p, d)
    r.run(3)
    assert p._missing_since is None and p.reason != "no humidity reading"


def test_t5_keep_dry_stops_when_the_reading_goes_missing_while_keeping():
    p, r = keep_rig(lambda t: 3.0)
    r.run(300, until=lambda r: p.phase == "keeping")
    r.dryer.humidity_missing = True
    r.run(10)
    assert p.phase == "stopped" and p.reason == "no humidity reading"


def test_t6_rh_unchanged_across_the_first_heat_is_stuck_and_stops_the_plan():
    p = new_plan()
    d = Dryer()
    d.rh_override = 50.0
    r = rig_for(p, d)
    r.run(20)
    assert p.phase == "stopped" and p.reason == "humidity reading not changing"
    said = [a for a in r.alerts if "not changing" in a]
    assert len(said) == 1 and "time only" not in said[0]
    assert len(r.stops()) == 1 and len(r.starts()) == 1


def test_t6_a_steady_reading_during_a_steady_run_is_not_stuck():
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(30)
    r.dryer.rh_override = r.dryer.rh(r.t)
    r.run(60)
    assert p.active and p.reason != "humidity reading not changing"


# T7 -------------------------------------------------------------------------------------------------
def test_t7_a_full_dry_chains_unit_timers_with_no_explicit_stop():
    p = new_plan(min_min=360, max_min=720, reading=None)          # H1 not passed: time fallback
    r = rig_for(p, Dryer())
    r.run(400, until=lambda r: p.phase == "done")
    assert [c[1:] for c in r.starts()] == [(45, 120), (45, 120), (45, 120)]
    assert r.stops() == []
    assert p.reason == "humidity too coarse to judge; dried for the set time"
    assert r.saves >= len(r.starts())


def test_t7_saved_before_each_start():
    p = new_plan(reading=None)
    r = rig_for(p, Dryer())
    acts = [a for a in p.tick(r.observe()) if a[0] != "alert"]
    assert acts[0] == ("save",) and acts[1][0] == "start"


# T8 (owner decision 7: a failed start verification stops the plan, no restart) ----------------------
def test_t8_a_start_that_is_ignored_stops_the_plan_with_no_restart():
    p = new_plan()
    d = Dryer()
    d.ignore_start = True
    r = rig_for(p, d)
    r.run(10)
    assert len(r.starts()) == 1
    assert p.phase == "stopped" and p.reason == "dryer did not start"
    assert any("ACE B's dryer did not start" in a and "power cycle" in a for a in r.alerts)


def test_t8_a_refused_start_stops_the_plan():
    p = new_plan()
    d = Dryer()
    d.refuse_start = "unit busy"
    r = rig_for(p, d)
    r.run(2)
    assert p.phase == "stopped" and p.reason == "dryer did not start" and len(r.starts()) == 1


def test_t8_no_warming_in_15_minutes_stops_the_plan_and_a_near_target_box_is_exempt():
    p = new_plan()
    d = Dryer()
    d.heat_rate = 0.0
    r = rig_for(p, d)
    r.run(40)
    assert p.phase == "stopped" and p.reason == "dryer did not heat" and len(r.starts()) == 1
    assert r.stops()                                               # it read running: one stop
    assert any("did not heat (22 °C after 15 minutes)" in a for a in r.alerts), r.alerts
    p2 = new_plan()
    d2 = Dryer(temp=42.0)
    d2.heat_rate = 0.0
    r2 = rig_for(p2, d2, tracker=SettleTracker())
    r2.run(40)
    assert p2.active


def test_t8_an_early_stop_stops_the_plan_with_no_restart():
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(20)
    r.dryer.stop()                                                 # the unit stopped before its time
    r.dryer.calls.pop()
    r.run(3)
    assert p.phase == "stopped" and p.reason == "dryer stopped early" and len(r.starts()) == 1
    said = [a for a in r.alerts if "stopped before its time" in a]
    assert len(said) == 1 and "ACE B" in said[0]
    r.run(30)
    assert len(r.starts()) == 1


def test_t8_a_dryer_that_never_reaches_its_target_stops_the_plan():
    """A weak heater: it warms 5 C (the heat check passes) but never comes within 8 C of the target."""
    p = new_plan()
    d = Dryer()
    orig = d.advance
    def weak(seconds):
        orig(seconds)
        d.temp = min(d.temp, 33.0)
    d.advance = weak
    r = rig_for(p, d)
    r.run(120, until=lambda r: not p.active)
    assert p.phase == "stopped" and p.reason == "dryer not reaching its temperature"
    assert p.now(r.bt) <= REACH_S + 2 * TICK_S
    assert len(r.starts()) == 1 and len(r.stops()) == 1
    assert any("ACE B's dryer is not reaching its temperature" in a for a in r.alerts), r.alerts


def test_t8_the_heating_episode_opens_only_when_the_start_is_verified():
    p = new_plan()
    d = Dryer()
    d.ignore_start = True
    r = rig_for(p, d)
    r.run(1)
    assert p._open is None
    r.run(5)
    assert p.phase == "stopped" and p.heat_episodes == []
    p2 = new_plan()
    r2 = rig_for(p2, Dryer())
    r2.run(2)
    assert p2._open is not None and p2._open[0] == 0


ACTIVE = "dryer is active, faulted, or its current status is incomplete"


def test_t8_an_active_refusal_while_the_unit_reads_stop_stops_the_plan_without_heating():
    """The driver's refusal for an incomplete status also says "dryer is active": it is not a race the
    plan may retry silently, and the plan never ends "done" without having heated."""
    p = new_plan(min_min=60, max_min=120, reading=None)
    d = Dryer()
    d.refuse_start = ACTIVE
    r = rig_for(p, d)
    r.run(200, until=lambda r: not p.active)
    assert p.phase == "stopped" and p.reason == "dryer did not start"
    assert len(r.starts()) == 1
    assert p.heat_episodes == []
    assert any("ACE B's dryer did not start" in a for a in r.alerts)


def test_t8_an_active_refusal_with_the_unit_running_at_the_target_is_adopted():
    p = new_plan()
    d = Dryer()
    real_start = d.start
    def racing(temp, minutes):
        d.calls.append(("start", temp, minutes))
        if len([c for c in d.calls if c[0] == "start"]) == 1:
            d.state, d.target, d.duration, d.remaining = "keeping", temp, minutes, float(minutes)
            return False, ACTIVE                                   # someone else started it first
        d.calls.pop()
        return real_start(temp, minutes)
    d.start = racing
    r = rig_for(p, d)
    r.run(5)
    assert p.active and len(r.starts()) == 1 and not r.stops()
    assert p._run is not None and p._run["verified"]


def test_t8_active_refusals_are_bounded_per_run():
    """A unit that keeps reading running at another target and refusing every start ends the plan."""
    p = new_plan()
    d = Dryer()
    def refusing(temp, minutes):
        d.calls.append(("start", temp, minutes))
        d.state, d.target, d.duration, d.remaining = "keeping", temp + 5, 120, 120.0
        return False, ACTIVE
    d.start = refusing
    r = rig_for(p, d)
    r.run(60, until=lambda r: not p.active)
    assert p.phase == "stopped" and p.reason == "dryer did not start"
    assert len(r.starts()) == MAX_REFUSALS


# Disconnect, identity and presence (owner rule; review of 73f44ea) ------------------------------------
def test_a_disconnect_mid_plan_stops_it_with_one_alert_and_it_stays_stopped():
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(10)
    r.dryer.connected = False
    r.run(2)
    assert drying_plan.DISCONNECT_STOPS_PLAN is True
    assert p.phase == "stopped" and p.reason == "unit disconnected"
    said = [a for a in r.alerts if "lost its connection" in a]
    assert len(said) == 1 and "ACE B" in said[0]
    assert r.saves
    r.dryer.connected = True
    r.run(10)
    assert len(r.starts()) == 1


def test_with_the_switch_off_a_disconnect_pauses_and_resumes_on_reconnect(monkeypatch):
    monkeypatch.setattr(drying_plan, "DISCONNECT_STOPS_PLAN", False)
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(10)
    r.dryer.connected = False
    r.run(2)
    assert p.active and p.reason == "unit disconnected"
    r.dryer.connected = True
    r.run(2)
    assert p.active and p.reason != "unit disconnected"


def test_a_resumed_plan_whose_unit_is_not_connected_yet_waits_and_is_not_stopped():
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(10)
    q = Plan.from_record(p.record(r.bt), "boot2", 5.0)
    q.reading = FINE
    d = Dryer()
    d.connected = False
    r2 = rig_for(q, d, bt=5.0)
    r2.run(3)
    assert q.active and not r2.starts()
    d.connected = True
    r2.run(1)
    assert q.active and r2.starts()


@pytest.mark.parametrize("unknown", ["identity", "families"])
def test_a_resume_waits_while_the_unit_identity_or_slot_presence_is_unknown(unknown):
    p = new_plan(temp=65, families=("PETG",))
    r = rig_for(p, Dryer())
    r.run(10)
    q = Plan.from_record(p.record(r.bt), "boot2", 5.0)
    q.reading = FINE
    r2 = rig_for(q, Dryer(), bt=5.0, families=("PETG",))
    if unknown == "identity":
        r2.identity = None
    else:
        r2.families = None
    r2.run(2)
    assert q.active and not r2.starts()
    if unknown == "identity":
        r2.identity = "uid:2"                                      # a different unit, now known
        r2.run(1)
        assert q.phase == "stopped" and q.reason == "a different unit is connected"
    else:
        r2.families = ["PETG", "PLA"]                              # a cooler spool, now known
        r2.run(1)
        assert q.phase == "stopped" and q.reason == "a cooler spool was added"
    assert not r2.starts()


# T9 -------------------------------------------------------------------------------------------------
def test_t9_a_lost_cut_short_stop_is_retried_never_a_start():
    p = new_plan(temp=65, families=("PETG",))
    r = rig_for(p, Dryer())
    r.run(10)
    r.dryer.ignore_stop = 2
    r.allowed = 55
    r.run(1.4)
    assert len(r.stops()) == 2                                     # the stop, then once more at 60 s
    assert len(r.starts()) == 1
    r.run(1.4)
    assert len(r.stops()) == 3                                     # still not stopped: a mismatch, stop again
    assert len(r.starts()) == 1 and r.dryer.state == "stop"
    r.run(2)
    assert r.starts()[-1][1] == 55


# T10 ------------------------------------------------------------------------------------------------
def test_t10_a_fault_ends_the_plan_with_no_restart():
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(5)
    r.dryer.fault = "ptc_error"
    r.run(5)
    assert p.phase == "stopped" and p.reason == "dryer fault"
    assert len(r.starts()) == 1
    assert any("heater fault; it needs a power cycle" in a for a in r.alerts)


# T16 ------------------------------------------------------------------------------------------------
def test_t16_plan_clock():
    p = new_plan(bt=1000.0)
    assert p.now(1600.0) == 600
    rec = p.record(1600.0)
    assert rec["elapsed_s"] == 600 and rec["saved_boottime"] == 1600.0
    # Same boot, Klipper down 3 minutes: those minutes count (the unit kept heating).
    same = Plan.from_record(rec, "boot1", 1780.0)
    assert same.now(1780.0) == 780
    # New boot after 8 h powered off: continues from the saved value; downtime not counted.
    other = Plan.from_record(rec, "boot2", 50.0)
    assert other.now(50.0) == 600 and other.now(110.0) == 660
    # Wall clock never enters: the plan has no wall-clock input at all.
    assert "time.time" not in open(__import__("openace.model.drying_plan", fromlist=["x"]).__file__).read()


# T18 ------------------------------------------------------------------------------------------------
def test_t18_a_cooler_spool_cuts_the_run_short_and_the_next_is_lower():
    p = new_plan(temp=65, families=("PETG",))
    r = rig_for(p, Dryer())
    r.run(10)
    r.allowed = 45
    r.run(3)
    assert r.stops() and r.starts()[-1][1] == 45 and r.dryer.target == 45


# T19 (plan half) ------------------------------------------------------------------------------------
def test_t19_print_cap_then_the_next_run_at_plan_temperature_with_no_early_restart():
    p = new_plan(temp=65, families=("PETG",))
    r = rig_for(p, Dryer())
    r.run(10)
    r.allowed = 55
    r.run(3)
    assert r.dryer.target == 55 and p.status()["commanded_temp"] == 55
    assert p.reason == "capped while printing"
    starts = len(r.starts())
    r.allowed = 65
    r.run(30)
    assert len(r.starts()) == starts                               # nothing cut on the way up
    r.run(120)
    assert r.starts()[-1][1] == 65


# T20 ------------------------------------------------------------------------------------------------
def saved(p, r):
    return p.record(r.bt)


def test_t20_adopt_a_run_with_little_left_and_cut_back_a_long_timer():
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(30)
    rec = saved(p, r)
    q = Plan.from_record(rec, "boot1", r.bt)
    q.reading, q.label = FINE, "ACE B"
    r.plan = q
    r.run(2)
    assert len(r.starts()) == 1 and not r.stops()
    # A 1440-minute timer someone left on: cut back.
    d = Dryer()
    d.start(45, 1440)
    d.advance(60)
    q2 = Plan.from_record(rec, "boot1", r.bt)
    q2.reading = FINE
    r2 = rig_for(q2, d)
    r2.run(2)
    assert len(r2.stops()) == 1 and r2.starts()[-1][1:] == (45, 120)


# T25 / T26 ------------------------------------------------------------------------------------------
def test_t25_coarse_staircase_at_65_c_stops_at_min_min_with_the_coarse_reason():
    p = new_plan(temp=65, min_min=240, max_min=480, reading=WHOLE, families=("ABS",))
    d = Dryer(ah=lambda t: 25.0 - 2.0 * t / 3600.0)
    d.whole = True
    r = rig_for(p, d)
    r.run(500, until=lambda r: p.phase == "done")
    assert p.reason == "humidity too coarse to judge; dried for the set time"
    assert p.now(r.bt) <= 240 * 60 + 3 * TICK_S


def test_t26_gate_closed_runs_only_the_coarse_fallback():
    p = new_plan(reading=None)
    r = rig_for(p, Dryer(ah=lambda t: 3.0))                        # would satisfy the ceiling
    r.run(400, until=lambda r: p.phase == "done")
    assert p.reason == "humidity too coarse to judge; dried for the set time"


def test_t26_whole_percent_data_uses_the_ceiling_at_45_c_not_at_65_c():
    # DRY-02 §2: the gate counts one temperature step too. Whole-% RH with a fine temperature keeps
    # the 45 C ceiling; WHOLE (whole C as well, the default) is one more step of AH and gates it.
    whole_rh = HumidityReading("status", 1.0, 10, resolution_c=0.1)
    p45 = new_plan(temp=45, reading=whole_rh)
    p45.room_temp_c = 25.0
    assert p45._ceiling() is not None
    p45_whole_c = new_plan(temp=45, reading=WHOLE)
    p45_whole_c.room_temp_c = 25.0
    assert p45_whole_c._ceiling() is None
    p65 = new_plan(temp=65, reading=WHOLE)
    p65.room_temp_c = 25.0
    assert p65._ceiling() is None
    pfine = new_plan(temp=65, reading=FINE)
    pfine.room_temp_c = 25.0
    assert pfine._ceiling() is not None


# T30 / T31 ------------------------------------------------------------------------------------------
def test_t30_sag_stops_the_plan_with_no_restart():
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(40)
    orig = r.dryer.advance
    def cold(seconds):
        orig(seconds)
        r.dryer.temp = 35.0
    r.dryer.advance = cold
    r.dryer.temp = 35.0
    r.run(15)
    assert p.phase == "stopped" and p.reason == "dryer not holding its temperature"
    assert len(r.starts()) == 1 and r.stops()
    assert any("not holding its temperature" in a for a in r.alerts)


def test_t31_a_spurious_stop_is_adopted_and_not_counted():
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(10)
    r.dryer.drop_block_reads = 1
    r.run(2)
    assert p._mismatches == 0 and p.active
    assert r.dryer.state == "keeping"


# T32 / T39 ------------------------------------------------------------------------------------------
def keep_rig(ah, level=20, rh_settled=60.0):
    p = new_plan(mode="keep_dry", level=level, min_min=60, max_min=120)
    return p, rig_for(p, Dryer(ah=ah), tracker=settled_tracker(rh=rh_settled))


def test_t32_keep_dry_cooling_does_not_trigger_a_settled_reading_does():
    p, r = keep_rig(lambda t: 3.0)
    r.run(300, until=lambda r: p.phase == "keeping")
    assert p.phase == "keeping" and p.reference_rh == 20
    starts = len(r.starts())
    r.run(50)                                                      # cooling: not settled yet
    assert len(r.starts()) == starts
    r.dryer.ah = lambda t: hum.ah(22.0, 40.0)                      # the box takes up water again
    r.run(200, until=lambda r: len(r.starts()) > starts)
    assert len(r.starts()) == starts + 1


def test_t32_heating_is_capped_at_8_hours_per_24_and_episodes_are_integer_pairs():
    p = new_plan(mode="keep_dry", min_min=600, max_min=1200)
    r = rig_for(p, Dryer(ah=lambda t: 14.0 - t / 36000.0))
    r.run(9 * 60, until=lambda r: p.phase == "keeping")
    assert p.phase == "keeping" and p.reason == "daily heating limit reached"
    assert p._heat_used(p.now(r.bt)) <= KEEP_CAP_S + 5 * 60          # plus the stop's confirmation
    rec = p.record(r.bt)
    assert all(isinstance(a, int) and isinstance(b, int) for a, b in rec["heat_episodes"])
    assert plan_record_from(rec) is not None


def test_t32_keep_dry_has_no_lifetime():
    p, r = keep_rig(lambda t: 3.0)
    r.run(300, until=lambda r: p.phase == "keeping")
    r.run(120)
    starts = len(r.starts())
    for day in range(30):
        r.bt += DAY_S
        r.tick()
    assert p.active and p.phase == "keeping" and len(r.starts()) == starts
    r.dryer.ah = lambda t: hum.ah(22.0, 40.0)
    r.run(30)
    assert len(r.starts()) == starts + 1


def test_t39_unreachable_level_reference_is_first_settled_reading_plus_5():
    p, r = keep_rig(lambda t: ROOM_AH)                             # the box never gets below the room
    r.run(300, until=lambda r: p.phase == "keeping")
    assert p.reason == "levelled off above the selected level"
    r.run(130)                                                     # cools, then settles
    assert p.reference_rh == 55
    starts = len(r.starts())
    r.run(30)
    assert len(r.starts()) == starts                               # the room's own humidity: no re-dry
    r.dryer.ah = lambda t: hum.ah(22.0, 56.0)
    r.run(30)
    assert len(r.starts()) == starts + 1


def test_t39_cap_reached_three_days_running_alerts_once():
    p = new_plan(mode="keep_dry", level=20, min_min=600, max_min=1200)
    p.label = "ACE B"
    alerts = []
    for day in range(5):
        p.cap_days = p.cap_days
        class O:
            now = day * DAY_S + 100
        alerts += p._note_cap_day(O)
    assert len(alerts) == 1
    assert alerts[0][1] == ("ACE B can't get below 20 % in this room; a desiccant in the box helps. Keep dry "
                            "is heating 8 hours a day.")


# T33 ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("families,ends", [(["PLA"], False), ([], False), (["PLA", "PETG"], False),
                                           (["PLA", "TPU"], False)])
def test_t33_slot_families_that_do_not_end_the_plan(families, ends):
    p = new_plan(temp=45)
    r = rig_for(p, Dryer())
    r.run(5)
    q = Plan.from_record(p.record(r.bt), "boot1", r.bt)
    q.reading = FINE
    r.plan, r.families = q, families
    r.run(1)
    assert q.active


def test_t33_a_new_cooler_family_ends_the_plan():
    p = new_plan(temp=65, families=("PETG",))
    r = rig_for(p, Dryer())
    r.run(5)
    q = Plan.from_record(p.record(r.bt), "boot1", r.bt)
    q.reading = FINE
    r.plan, r.families = q, ["PETG", "PLA"]
    r.run(1)
    assert q.phase == "stopped" and q.reason == "a cooler spool was added"


def test_t15_a_different_unit_ends_the_plan():
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(5)
    q = Plan.from_record(p.record(r.bt), "boot2", 5.0)
    q.reading = FINE
    r.plan, r.identity = q, "uid:2"
    r.run(1)
    assert q.reason == "a different unit is connected"


# T35 / T36 ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("rh,kind", [(25.0, "maintenance"), (26.0, "full"), (12.0, "maintenance")])
def test_t35_classification_at_5_points(rh, kind):
    p = new_plan(level=20)
    r = rig_for(p, Dryer(room_rh=rh), tracker=settled_tracker(rh=rh))
    r.run(1)
    assert p.kind == kind
    assert r.starts()[0][2] == (60 if kind == "maintenance" else 120)


def test_t36_maintenance_hour_below_the_level_is_done():
    p = new_plan(level=20)
    r = rig_for(p, Dryer(ah=lambda t: 3.0 if t > 0 else hum.ah(22.0, 18.0)), tracker=settled_tracker(rh=18.0))
    r.run(70, until=lambda r: p.phase == "done")
    assert p.phase == "done" and len(r.starts()) == 1


def test_t36_maintenance_hour_above_the_level_becomes_a_full_dry_without_a_pause():
    p = new_plan(level=20)
    r = rig_for(p, Dryer(room_rh=24.0, ah=lambda t: hum.ah(22.0, 24.0)), tracker=settled_tracker(rh=24.0))
    r.run(62)
    assert p.kind == "full" and len(r.starts()) == 2 and r.starts()[1][2] == 120


# T37 ------------------------------------------------------------------------------------------------
def test_t37_resume_after_a_reboot_starts_the_next_run():
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(30)
    rec = p.record(r.bt)
    d = Dryer()                                                    # power loss: the unit is off
    q = Plan.from_record(rec, "boot2", 30.0)
    q.reading = FINE
    r2 = rig_for(q, d, bt=30.0)
    r2.run(1)
    assert r2.starts() and q.reason == "resumed after the printer restarted"
    assert q.room_temp_c == pytest.approx(22.0) and q.level_rh == 20


def test_t37_a_plan_past_max_ends_instead():
    p = new_plan(min_min=60, max_min=120)
    rec = p.record(1000.0)
    rec["elapsed_s"] = 130 * 60
    q = Plan.from_record(rec, "boot2", 30.0)
    q.reading = FINE
    r = rig_for(q, Dryer(), bt=30.0)
    r.run(1)
    assert q.phase == "done" and q.reason == "maximum time reached" and not r.starts()


# T38 ------------------------------------------------------------------------------------------------
def test_t38_a_warm_start_has_no_room_temperature():
    p = new_plan()
    r = rig_for(p, Dryer(temp=35.0), tracker=SettleTracker())
    r.run(2)
    assert p.room_temp_c is None and p.kind == "full"
    assert p.status()["humidity_room"] is None and p.status()["room_temp"] is None
    assert p._ceiling() is None


def test_t38_settled_tracker_keeps_the_lowest_and_a_fresh_start_is_not_settled():
    t = SettleTracker()
    t.observe(0.0, "stop", 25.0, 50.0)
    assert not t.settled
    clock = 0.0
    for temp in [24.0] * 200:
        clock += TICK_S
        t.observe(clock, "stop", temp, 50.0)
    assert t.settled and t.room == 24.0
    for temp in [23.0] * 60:
        clock += TICK_S
        t.observe(clock, "stop", temp, 50.0)
    assert t.room == 23.0
    for temp in [23.5] * 60:
        clock += TICK_S
        t.observe(clock, "stop", temp, 50.0)
    assert t.room == 23.0
    t.observe(clock + TICK_S, "keeping", 30.0, 30.0)
    assert not t.settled and t.room is None


# T40 ------------------------------------------------------------------------------------------------
def test_t40_an_unconfirmed_end_stop_is_retried_then_done_with_an_alert_and_no_start():
    p = new_plan()
    d = Dryer(ah=wet())
    r = rig_for(p, d)
    r.run(720, until=lambda r: p._pending == "end")
    r.dryer.ignore_stop = 5                    # every stop lost: the unit keeps heating
    d.state, d.target, d.duration, d.remaining = "keeping", 45, 120, 60.0
    starts = len(r.starts())
    r.run(30, until=lambda r: p.phase == "done")
    assert p.phase == "done"
    assert len(r.stops()) == 2
    assert len(r.starts()) == starts
    assert any("did not confirm it stopped; it switches itself off within" in a for a in r.alerts)


def test_t40_two_stop_reads_and_a_falling_temperature_confirm():
    p = new_plan()
    r = rig_for(p, Dryer(ah=wet()))
    r.run(720, until=lambda r: p.phase == "done")
    assert p.phase == "done" and len(r.stops()) == 1
    assert not any("did not confirm" in a for a in r.alerts)


# T41 ------------------------------------------------------------------------------------------------
def test_t41_open_episode_saved_and_unchanged_save_skipped():
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(30)
    rec = p.record(r.bt)
    assert rec["heat_episodes"][-1][1] == rec["elapsed_s"]
    p.saved(r.bt)
    assert not p.save_due(r.bt + 1)
    assert p.save_due(r.bt + 601)


def test_t41_adopt_after_a_host_only_reboot_counts_the_unit_heating():
    p = new_plan()
    rec = p.record(1000.0)
    rec["elapsed_s"] = 3600
    d = Dryer()
    d.start(45, 120)
    d.state = "keeping"
    d.remaining = 80.0                                             # it ran 40 min while the host was down
    q = Plan.from_record(rec, "boot2", 30.0)
    q.reading = FINE
    r = rig_for(q, d, bt=30.0)
    r.run(1)
    assert not r.stops() and q._open is not None
    assert q._heat_used(q.now(r.bt)) >= 40 * 60


# T22 (plan half) ------------------------------------------------------------------------------------
@pytest.mark.parametrize("phase", ["drying", "settling", "keeping", "done", "stopped"])
def test_t22_status_is_json_safe_whole_numbers(phase):
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(5)
    p.phase = phase
    p._status = None
    st = p.status()
    assert json.loads(json.dumps(st)) == st
    assert not any(isinstance(v, float) for v in st.values())
    assert p.status() is st                                        # unchanged between ticks


def test_t24_two_units_run_independent_plans():
    a, b = new_plan(), new_plan(temp=65, families=("PETG",))
    ra, rb = rig_for(a, Dryer()), rig_for(b, Dryer())
    ra.run(5)
    rb.run(5)
    rb.dryer.fault = "ntc_error"
    rb.run(1)
    ra.run(1)
    assert a.active and not b.active


# T42 (owner decision 7: no drying with a fault) ----------------------------------------------------
@pytest.mark.parametrize("what,reason,stopped", [
    ("abnormal", "dryer status not recognised", True), ("unit", "unit error", True),
    ("fault", "dryer fault", False)])
def test_t42_a_fault_signal_stops_the_plan_and_it_stays_stopped(what, reason, stopped):
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(10)
    if what == "abnormal":
        r.dryer.abnormal = True
    elif what == "unit":
        r.dryer.unit_fault = "status read failed"
    else:
        r.dryer.fault = "ntc_error"
    r.run(1)
    assert p.phase == "stopped" and p.reason == reason
    assert bool(r.stops()) is stopped
    assert r.alerts and not any(re.search(r"\bace\d", a) for a in r.alerts)
    # Cleared signal, restart, new boot: it stays stopped and nothing starts.
    r.dryer.abnormal, r.dryer.unit_fault, r.dryer.fault = False, None, None
    q = Plan.from_record(p.record(r.bt), "boot2", 5.0)
    q.reading = FINE
    r2 = rig_for(q, Dryer(), bt=5.0)
    r2.run(5)
    assert not q.active and not r2.starts()


def test_t42_a_resume_with_a_fault_present_does_not_start():
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(10)
    q = Plan.from_record(p.record(r.bt), "boot2", 5.0)
    q.reading = FINE
    d = Dryer()
    d.unit_fault = "identify failed"
    r2 = rig_for(q, d, bt=5.0)
    r2.run(2)
    assert q.phase == "stopped" and q.reason == "unit error" and not r2.starts()


def test_t42_keep_dry_stops_on_a_fault_while_keeping():
    p, r = keep_rig(lambda t: 3.0)
    r.run(300, until=lambda r: p.phase == "keeping")
    r.dryer.abnormal = True
    r.run(1)
    assert p.phase == "stopped" and p.reason == "dryer status not recognised"


# Re-review of 34e58c4 ----------------------------------------------------------------------------------
LOST_ACK = "dryer command was not acknowledged"


def test_t8_a_start_whose_ack_is_lost_is_verified_by_reading_the_unit():
    p = new_plan()
    d = Dryer()
    real = d.start
    def lost_ack(temp, minutes):
        real(temp, minutes)                                        # the unit took it
        return False, LOST_ACK, "unknown"
    d.start = lost_ack
    r = rig_for(p, d)
    r.run(5)
    assert p.active and p._run is not None and p._run["verified"] and not r.stops()


def test_t8_a_start_whose_ack_is_lost_and_that_did_not_start_stops_the_plan_and_sends_a_stop():
    p = new_plan()
    d = Dryer()
    def lost(temp, minutes):
        d.calls.append(("start", temp, minutes))
        return False, LOST_ACK, "unknown"
    d.start = lost
    r = rig_for(p, d)
    r.run(5, until=lambda r: not p.active)
    assert p.phase == "stopped" and p.reason == "dryer did not start"
    assert len(r.stops()) == 1                                     # harmless to a stopped dryer
    assert p.now(r.bt) >= drying_plan.START_ACK_S


def test_t8_a_failure_after_a_start_was_sent_always_sends_a_stop():
    """The reviewer's case: the unit started, but the answer said otherwise. Never left heating."""
    p = new_plan()
    d = Dryer()
    real = d.start
    def said_no(temp, minutes):
        real(temp, minutes)
        return False, LOST_ACK
    d.start = said_no
    r = rig_for(p, d)
    r.run(5, until=lambda r: not p.active)
    assert not (p.phase == "stopped" and d.state in ("starting", "keeping")), (d.state, r.stops())
    assert r.stops()


@pytest.mark.parametrize("what", ["abnormal", "unit"])
def test_one_transient_fault_read_does_not_stop_drying_and_two_do(what):
    """A fault signal counts when it is read on 2 of the last 3 ticks (FAULT_READS of FAULT_WINDOW)."""
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(10)
    def set_(on):
        if what == "abnormal":
            r.dryer.abnormal = on
        else:
            r.dryer.unit_fault = "status request refused: queue full" if on else None
    for on in (True, False, False, True):           # one read in any 3 ticks: transport noise
        set_(on)
        r.tick()
    assert p.active
    set_(True)
    r.tick()
    assert p.phase == "stopped"


@pytest.mark.parametrize("what", ["abnormal", "unit"])
def test_an_alternating_fault_signal_still_stops_drying(what):
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(10)
    for on in (True, False, True):
        if what == "abnormal":
            r.dryer.abnormal = on
        else:
            r.dryer.unit_fault = "status request refused: queue full" if on else None
        r.tick()
    assert p.phase == "stopped"


def test_reviewer_case_end_stop_lost_then_a_disconnect_before_it_is_confirmed():
    """Re-review of 74114a9 (fixed in f82b1ba): every stop lost, the link drops inside the
    confirmation window; on reconnect the unit is still heating and is stopped."""
    p = new_plan()
    d = Dryer(ah=wet())
    d.ignore_stop = 5
    r = rig_for(p, d)
    r.run(720, until=lambda r: p._pending == "end")
    assert p._pending == "end" and d.state in ("starting", "keeping")
    d.connected = False
    r.run(1)
    assert p.orphan_run is not None
    d.ignore_stop = 0
    d.connected = True
    r.run(3)
    assert d.state == "stop" and LEFT_BEHIND in r.alerts


def test_a_heater_fault_still_stops_at_once():
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(10)
    r.dryer.fault = "ptc_error"
    r.tick()
    assert p.phase == "stopped" and p.reason == "dryer fault"


@pytest.mark.parametrize("running", [False, True])
def test_a_resume_that_cannot_read_the_unit_for_10_minutes_stops(running):
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(10)
    q = Plan.from_record(p.record(r.bt), "boot2", 5.0)
    q.reading = FINE
    q.label = "ACE B"
    d = Dryer()
    if running:
        d.start(45, 120)
        d.calls.clear()
    r2 = rig_for(q, d, bt=5.0)
    r2.identity = None
    r2.run(9)
    assert q.active and not r2.stops()
    r2.run(3)
    assert q.phase == "stopped" and q.reason == "unit could not be read"
    assert any("ACE B could not be read" in a for a in r2.alerts)
    assert bool(r2.stops()) is running and not r2.starts()


# A run left behind by a disconnect (owner 2026-12-01: "Once USB disconnects you can't communicate
# with the ACE any more", so the plan stops; the unit may still run what it was given for up to 2 h) ---
LEFT_BEHIND = "ACE B dryer stopped after it reconnected (drying was stopped when it disconnected)"


def _disconnected_mid_run():
    p = new_plan()
    r = rig_for(p, Dryer())
    r.run(20)
    r.dryer.connected = False
    r.run(10)                                       # the unit keeps heating meanwhile
    assert p.phase == "stopped" and p.reason == "unit disconnected"
    assert r.dryer.state == "keeping"
    return p, r


def test_a_run_left_behind_is_stopped_once_on_reconnect_with_two_reads_never_a_start():
    p, r = _disconnected_mid_run()
    starts = len(r.starts())
    r.dryer.connected = True
    r.run(2)
    assert len(r.stops()) == 1 and len(r.starts()) == starts and r.dryer.state == "stop"
    assert [a for a in r.alerts if a == LEFT_BEHIND] == [LEFT_BEHIND]
    assert p.orphan_run is None and p.phase == "stopped"
    assert p.record(r.bt)["orphan_run"] is None
    r.run(30)
    assert len(r.stops()) == 1 and len(r.starts()) == starts


def test_one_stop_read_is_not_enough_to_confirm_it():
    p, r = _disconnected_mid_run()
    r.dryer.connected = True
    r.tick()                                        # the stop is sent; the unit reads stop at once
    assert len(r.stops()) == 1 and p.orphan_run is not None
    assert LEFT_BEHIND not in r.alerts
    r.tick()
    r.tick()
    assert LEFT_BEHIND in r.alerts and p.orphan_run is None


def test_a_unit_that_reconnects_stopped_is_left_alone():
    p, r = _disconnected_mid_run()
    r.dryer.stop()
    r.dryer.calls.pop()
    r.dryer.connected = True
    r.run(5)
    assert not r.stops() and p.orphan_run is None and LEFT_BEHIND not in r.alerts


@pytest.mark.parametrize("how", ["other_target", "longer_timer", "after_it_stopped"])
def test_a_dryer_a_person_started_by_hand_is_not_stopped(how):
    p, r = _disconnected_mid_run()
    d = r.dryer
    if how == "other_target":
        d.state, d.target, d.duration, d.remaining = "keeping", 55, 240, 240.0
    elif how == "longer_timer":
        d.state, d.target, d.duration, d.remaining = "keeping", 45, 600, 600.0
    else:
        d.connected = True
        d.stop()
        d.calls.pop()
        r.run(1)                                    # it reconnects stopped: nothing left behind
        d.state, d.target, d.duration, d.remaining = "keeping", 45, 60, 60.0
    d.connected = True
    r.run(5)
    assert not r.stops() and d.state == "keeping" and LEFT_BEHIND not in r.alerts


def test_a_stop_that_is_not_confirmed_is_sent_once_more_then_said_never_a_start():
    p, r = _disconnected_mid_run()
    starts = len(r.starts())
    r.dryer.ignore_stop = 5
    r.dryer.connected = True
    r.run(25)
    assert len(r.stops()) == 2 and len(r.starts()) == starts
    assert any("did not confirm it stopped" in a for a in r.alerts) and LEFT_BEHIND not in r.alerts
    assert p.orphan_run is None


def test_the_run_left_behind_survives_a_restart():
    p, r = _disconnected_mid_run()
    rec = p.record(r.bt)
    assert rec["orphan_run"] is not None
    q = Plan.from_record(plan_record_from(rec), "boot1", r.bt)
    q.label = "ACE B"
    r.plan = q
    r.dryer.connected = True
    r.run(2)
    assert len(r.stops()) == 1 and LEFT_BEHIND in r.alerts and not q.active


def test_a_different_unit_at_that_id_is_not_stopped():
    p, r = _disconnected_mid_run()
    r.identity = "uid:2"
    r.dryer.connected = True
    r.run(3)
    assert not r.stops() and p.orphan_run is None


@pytest.mark.parametrize("stop", ["cut", "end"])
def test_a_disconnect_while_a_stop_is_in_flight_still_stops_the_run_on_reconnect(stop):
    """The stop was lost and the link dropped before it was confirmed: the run's target and end are
    kept until then, so the run left behind is still matched and stopped on reconnect."""
    if stop == "cut":
        p = new_plan(temp=65, families=("PETG",))
        r = rig_for(p, Dryer())
        r.run(20)
        r.dryer.ignore_stop = 1
        r.allowed = 55                                  # a print cap: the run is cut short
        r.run(0.4)
        assert p._pending == "cut"
        target = 65
    else:
        p = new_plan()
        r = rig_for(p, Dryer(ah=wet()))
        r.run(720, until=lambda r: p._pending == "end" or not p.active)
        assert p._pending == "end"
        r.dryer.state, r.dryer.target, r.dryer.duration, r.dryer.remaining = "keeping", 45, 120, 60.0
        target = 45
    assert r.dryer.state == "keeping" and r.dryer.target == target
    r.dryer.connected = False
    r.run(2)
    assert p.phase == "stopped" and p.reason == "unit disconnected" and p.orphan_run is not None
    assert p.orphan_run[0] == target
    stops = len(r.stops())
    r.dryer.connected = True
    r.run(2)
    assert len(r.stops()) == stops + 1 and r.dryer.state == "stop"
    assert LEFT_BEHIND in r.alerts and p.orphan_run is None


def test_a_confirmed_stop_leaves_nothing_behind():
    p = new_plan(temp=65, families=("PETG",))
    r = rig_for(p, Dryer())
    r.run(20)
    r.allowed = 55
    r.run(2)                                            # cut confirmed, the next run at 55 started
    r.dryer.connected = False
    r.run(2)
    assert p.orphan_run is not None and p.orphan_run[0] == 55


# DRY-02 §2: resolution_c, the combined step and the once-per-plan gate --------------------------------
def test_the_step_is_one_rh_step_plus_one_temperature_step():
    p = new_plan(reading=HumidityReading("status", 0.1, 10, resolution_c=0.5))
    base = hum.ah(40.0, 20.0)
    expected = (hum.ah(40.0, 20.1) - base) + (hum.ah(40.5, 20.0) - base)
    assert p._step_ah(40.0, 20.0) == pytest.approx(expected)
    assert new_plan(reading=None)._step_ah(40.0, 20.0) == pytest.approx(
        (hum.ah(40.0, 21.0) - base) + (hum.ah(41.0, 20.0) - base))


def test_the_vent_rule_and_trend_guard_use_the_combined_step(monkeypatch):
    p = new_plan(reading=HumidityReading("status", 0.1, 10, resolution_c=1.0))
    seen = {}
    real_vent, real_trend = hum.vent, hum.trend
    monkeypatch.setattr(hum, "vent", lambda samples, step, steps, *a: (seen.setdefault("vent", step),
                                                                       real_vent(samples, step, steps, *a))[1])
    monkeypatch.setattr(hum, "trend", lambda samples, n, smax, step=None: (seen.setdefault("trend", step),
                                                                            real_trend(samples, n, smax, step))[1])
    r = rig_for(p, Dryer())
    r.run(30)
    assert seen, "the plan never judged a reading"
    # Whole C at the box's temperature is far more than one 0.1 % RH step alone.
    assert seen["vent"] > 2 * hum.ah(45.0, 0.1) and seen["trend"] == seen["vent"]


def test_whole_c_with_fine_rh_gates_a_high_level_at_65_c_and_not_at_45_c():
    fine_rh = HumidityReading("status", 0.1, 10, resolution_c=1.0)
    p45 = new_plan(temp=45, level=50, reading=fine_rh)
    p45.room_temp_c = 20.0
    p65 = new_plan(temp=65, level=50, reading=fine_rh)
    p65.room_temp_c = 20.0
    assert not p45._gated() and p65._gated()
    assert not new_plan(temp=65, level=50, reading=FINE)._gated()         # fine in both: never gated


def test_the_gate_is_computed_once_per_plan_without_a_reading_and_ignores_the_box_ah(monkeypatch):
    fine_rh = HumidityReading("status", 0.1, 10, resolution_c=1.0)
    p = new_plan(temp=65, level=50, reading=fine_rh)
    p.room_temp_c = 20.0
    assert p._ah_now is None and p._gated()                    # no reading needed
    calls = []
    real = p._gate_at_ceiling
    monkeypatch.setattr(p, "_gate_at_ceiling", lambda: (calls.append(1), real())[1])
    for ah_now in (2.0, 10.0, 40.0):
        p._ah_now = ah_now
        p._samples = [(0, ah_now)]
        assert p._gated()
    assert calls == []                                          # cached: the box AH never re-evaluates it
    p.room_temp_c = 25.0                                        # a new settled room temperature does
    p._gated()
    assert calls == [1]


def test_a_print_cap_does_not_move_the_gate():
    fine_rh = HumidityReading("status", 0.1, 10, resolution_c=1.0)
    p = new_plan(temp=65, level=50, reading=fine_rh)
    p.room_temp_c = 20.0
    before = p._gated()
    p._commanded = 45
    assert p._gated() == before


def test_a_settle_window_is_not_reset_by_the_gate_as_the_box_dries():
    """The gate is fixed for the plan, so a plan whose gate is open keeps its window as AH moves."""
    fine_rh = HumidityReading("status", 0.1, 10, resolution_c=1.0)
    p = new_plan(temp=45, level=50, reading=fine_rh)
    p.room_temp_c = 20.0
    results = set()
    for ah_now in (30.0, 20.0, 10.0, 5.0):
        p._ah_now = ah_now
        results.add(p._gated())
    assert results == {False} and p._ceiling() is not None
