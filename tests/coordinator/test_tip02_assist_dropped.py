"""TIP-02 §3 (spec 2026-12-05): a rollback assist armed by tip shaping that the ACE 2 ends with
`assist_error` is marked ASSIST_DROPPED in the event callback and cleared (1 mm rollback, then a
fresh confirmed stop) by the tip-shaping thread after the run's barrier. T7, T9, T10, T12."""
import logging

import pytest

from openace.binding.ui_status import user_text
from openace.coordinator.assist_state import ASSIST_DROPPED
from tests.coordinator.test_rollback_unload import configured, edge_on_retract

LETTERS = {"ace0": "A"}


def shown(rig, text):
    """What a person reads: the text as the screen and console relabel it."""
    return user_text(text, rig["topo"].units, rig["topo"].heads, LETTERS)


def critical(c):
    return [a for a in c.assist_alerts() if a["severity"] == "critical"]


def on_armed_pull(p, fn, before=True):
    """Call `fn()` as the armed tip segment (the one holding the -100 pull) is issued."""
    real = p.run_tip_segment
    def segment(head, moves, op):
        armed = any(m[0] == -100 for m in moves)
        if armed and before:
            fn()
        result = real(head, moves, op)
        if armed and not before:
            fn()
        return result
    p.run_tip_segment = segment


def watch_clear(c, u, seen):
    """Record the coordinator's state at the moment the 1 mm clear is sent."""
    real = u.recover_error
    def recover_error(slot, op):
        owner = c.buffer_owners.get("h0")
        seen.setdefault("clears", []).append(op)
        seen.setdefault("during", []).append({
            "critical": critical(c), "load": c.loaded.get("h0").state, "abort": c._aborting(),
            "owner_state": owner.state if owner is not None else None,
            "extruder_still": not c.printer.snapshot().active_head or True})
        return real(slot, op)
    u.recover_error = recover_error


@pytest.fixture
def tip(rig):
    c, u, p = configured(rig)
    edge_on_retract(rig, p)                       # the reverse that follows ends at the inlet edge
    u.declare(recovers_errors=True)
    rig["notices"] = []
    c.config.console = rig["notices"].append
    return c, u, p


# ------------------------------------------------------------------------------------------ T7: clears
def test_t7_an_assist_error_mid_run_is_dropped_then_cleared_after_the_barrier(rig, tip):
    c, u, p = tip
    seen = {}

    def latch():
        seen["load_before_error"] = c.loaded.get("h0")
        u.latch_assist_error(0)
        owner = c.buffer_owners.get("h0")
        seen["state_after_error"] = owner.state if owner else None
        seen["critical_after_error"] = critical(c)
        seen["abort_after_error"] = c._aborting()
        seen["load_after_error"] = c.loaded.get("h0")
    on_armed_pull(p, latch)
    watch_clear(c, u, seen)
    out = c.select_tool(1)
    assert out.ok, out
    assert seen["state_after_error"] == ASSIST_DROPPED
    assert seen["critical_after_error"] == [] and seen["abort_after_error"] == ""
    assert seen["load_after_error"] == seen["load_before_error"]     # load record untouched
    assert len(seen["clears"]) == 1                                   # one 1 mm clear
    during = seen["during"][0]
    assert during["critical"] == [] and during["abort"] == "" and during["owner_state"] == ASSIST_DROPPED
    assert during["load"] != "uncertain"
    # the clear ran after the segment's barrier, then a fresh stop confirmed on the now-ready slot
    names = [x[0] for x in u.calls]
    clear_at = names.index("recover_error")
    assert any(x[0] == "stop" and i > clear_at for i, x in enumerate(u.calls))
    assert c.unload_status["tip_assist_dropped"]["word"] == "assist_error"
    assert c.unload_status.get("tip_assist_cleared") is True
    # the reverse that follows arms its own assist and runs
    assert len([x for x in u.calls if x[0] == "rollback_assist_on"]) == 2


def test_t7_each_clear_raises_a_warning_notice_naming_the_slot(rig, tip):
    """§6 step 2, lead default: a §3-only build never clears silently."""
    c, u, p = tip
    on_armed_pull(p, lambda: u.latch_assist_error(0))
    assert c.select_tool(1).ok
    said = [shown(rig, n) for n in rig["notices"]]
    assert any("A1 stopped helping during tip shaping" in n and "openACE cleared it" in n for n in said), said
    assert not any("ace0" in n or "assist_error" in n for n in said)


def test_t7_an_assist_error_during_the_arm_barrier_is_cleared_and_rearmed_before_the_pull(rig, tip):
    """Review M3: the error lands after ASSIST_READY, before the first pull, with the extruder still.
    It is cleared at once and the assist armed again, so the run's pulls are assisted."""
    c, u, p = tip
    real = u.assist
    state = {}
    def assist(slot, on, op, direction="feed", purpose=None):
        result = real(slot, on, op, direction, purpose=purpose)
        if on and direction == "rollback" and not state:
            state["latched"] = True
            u.latch_assist_error(slot)
        return result
    u.assist = assist
    order = []
    real_segment = p.run_tip_segment
    def segment(head, moves, op):
        if any(m[0] == -100 for m in moves):
            owner = c.buffer_owners.get("h0")
            order.append(("armed_pull", owner.state if owner else None))
        return real_segment(head, moves, op)
    p.run_tip_segment = segment
    seen = {}
    watch_clear(c, u, seen)
    out = c.select_tool(1)
    assert out.ok, out
    assert len(seen["clears"]) == 1 and seen["during"][0]["owner_state"] == ASSIST_DROPPED
    assert seen["during"][0]["critical"] == []
    assert order == [("armed_pull", "enabled")]              # re-armed before the pull, not unassisted
    rollback_arms = [x for x in u.calls if x[0] == "rollback_assist_on"]
    assert len(rollback_arms) == 3                           # the arm, the re-arm, then the reverse's


def test_t7_a_second_drop_at_the_arm_barrier_pauses_rather_than_pulling_unassisted(rig, tip):
    c, u, p = tip
    real = u.assist
    def assist(slot, on, op, direction="feed", purpose=None):
        result = real(slot, on, op, direction, purpose=purpose)
        if on and direction == "rollback":
            u.latch_assist_error(slot)                       # every arm ends at once
        return result
    u.assist = assist
    pulls = []
    real_segment = p.run_tip_segment
    def segment(head, moves, op):
        if any(m[0] == -100 for m in moves):
            pulls.append(moves)
        return real_segment(head, moves, op)
    p.run_tip_segment = segment
    out = c.select_tool(1)
    assert not out.ok and not pulls                          # the armed pulls never ran
    reason = shown(rig, out.reason)
    assert "A1" in reason and "assist_error" not in reason and "again" in reason, reason
    assert critical(c) == []
    assert len([x for x in u.calls if x[0] == "recover_error"]) == 1     # one clear, then the pause


@pytest.mark.parametrize("acknowledged", [True, False])
def test_t7_an_assist_error_while_the_disarm_stops_it_is_dropped_and_cleared(rig, tip, acknowledged):
    """§3.3: the error lands while `_stop_buffer` has the owner STOPPING; the ACE ignores that stop.
    An unacknowledged disarm stop makes the clear refuse once ("try again"); it is retried once."""
    c, u, p = tip
    on_armed_pull(p, lambda: u.latch_on_stop.add(0), before=False)
    if not acknowledged:
        u.clear_refusals.append("the stop on ace0:0 has not been acknowledged yet; try again")
    seen = {}
    watch_clear(c, u, seen)
    out = c.select_tool(1)
    assert out.ok, out
    assert len(seen["clears"]) == (1 if acknowledged else 2)
    assert all(d["critical"] == [] and d["abort"] == "" for d in seen["during"])
    assert all(d["owner_state"] == ASSIST_DROPPED for d in seen["during"])


def test_t7_an_assist_error_after_a_clear_edge_is_cleared(rig, tip):
    """§2.5 precondition 4: a clear edge recorded during this tip shape allows the clear."""
    c, u, p = tip
    def error_then_edge():
        u.latch_assist_error(0)
        p.set_sensor("h0", False)                 # its edge stop goes to a slot that ignores it
    on_armed_pull(p, error_then_edge)
    seen = {}
    watch_clear(c, u, seen)
    out = c.select_tool(1)
    assert out.ok, out
    assert len(seen["clears"]) == 1
    owner = c.buffer_owners.get("h0")
    assert owner is None or not owner.tip_shaping     # the new tool's feed assist may own h0 now


def test_review_m1_a_segment_that_fails_without_its_barrier_is_not_cleared(rig, tip):
    """Review M1: the armed segment failed with no motion barrier (the extruder may still move); the
    1 mm unwind must not run. Warning pause; recovery clears the slot on Resume."""
    c, u, p = tip
    def latch_then_fail():
        u.latch_assist_error(0)
        p.fail_next("tip_segment", reason="extruder error")
    on_armed_pull(p, latch_then_fail)
    seen = {}
    watch_clear(c, u, seen)
    out = c.select_tool(1)
    assert not out.ok
    assert "clears" not in seen
    assert c.operation_manager.motion_holds()
    assert critical(c) == []
    warnings = [a for a in c.assist_alerts() if a["kind"] == "rollback_assist_dropped"]
    assert warnings and "did not try to clear it" in warnings[0]["message"]


def test_review_m2_a_pause_stop_during_the_clear_leaves_the_owner_to_the_clear(rig, tip):
    """Review M2: a pause on a fault elsewhere on the unit switches off that unit's owners from a
    callback; it must not stop into the slot or settle the owner the clear is settling."""
    c, u, p = tip
    on_armed_pull(p, lambda: u.latch_assist_error(0))
    real = u.recover_error
    during = {}
    def recover_error(slot, op):
        before = len(u.calls)
        c.stop_buffers("paused for a fault on ace0", owner_ids=c.pause_assist_ids("ace0"))
        during["stops"] = [x for x in u.calls[before:] if x[0] in ("stop", "assist_off")]
        owner = c.buffer_owners.get("h0")
        during["state"] = owner.state if owner else None
        return real(slot, op)
    u.recover_error = recover_error
    out = c.select_tool(1)
    assert out.ok, out
    assert during == {"stops": [], "state": ASSIST_DROPPED}
    assert critical(c) == []


def test_review_l1_a_stop_still_owed_after_the_clear_is_not_reported_cleared(rig, tip):
    c, u, p = tip
    on_armed_pull(p, lambda: u.latch_assist_error(0))
    real = u.recover_error
    def recover_error(slot, op):
        result = real(slot, op)
        u.owed_stops.add(slot)                          # the driver still owes a stop on the slot
        return result
    u.recover_error = recover_error
    out = c.select_tool(1)
    assert not out.ok
    assert not any("openACE cleared it" in n for n in rig["notices"])
    assert "still owes a stop" in shown(rig, out.reason)


def test_review_l3_a_fault_that_is_not_assist_error_keeps_todays_critical_path_once(rig, tip):
    """Review L3: a fault with the slot still assisting is not a dropped assist: no warning text, the
    CRITICAL alert names the slot once and gives one instruction."""
    c, u, p = tip
    def fault():
        u.ignore_stops.add(0)                          # its stop never confirms: the owner stays
        u.fault_assist(0, "buffer assist motion status unavailable")
    on_armed_pull(p, fault)
    out = c.select_tool(1)
    assert not out.ok
    owner = c.buffer_owners.get("h0")
    assert owner is not None and owner.warning == ""
    alert, = [a for a in c.assist_alerts() if a["head"] == "h0"]
    assert alert["severity"] == "critical"
    assert "stopped helping" not in alert["message"] and "Press Resume" not in alert["message"]


# ------------------------------------------------------------------------------------- T7: abort, shutdown
def test_t7_an_abort_with_a_dropped_owner_runs_no_clear_and_pauses_with_a_warning(rig, tip):
    c, u, p = tip
    def latch_then_stop():
        u.latch_assist_error(0)
        c.request_abort("stopped by the operator")
        p.fail_next("tip_segment", reason="openace: stopped", motion="stopped", submitted=True)
    on_armed_pull(p, latch_then_stop)
    seen = {}
    watch_clear(c, u, seen)
    out = c.select_tool(1)
    assert not out.ok
    assert "clears" not in seen                                       # a stop means no new motion
    assert critical(c) == []
    warnings = [a for a in c.assist_alerts() if a["kind"] == "rollback_assist_dropped"]
    assert warnings and warnings[0]["severity"] == "warning" and warnings[0]["resume"] is True
    assert "stopped helping during tip shaping" in warnings[0]["message"]
    assert "assist_error" not in warnings[0]["message"]
    # Resume: recovery clears the latched error and resolves the owner
    report = c.recover()
    assert "h0" not in c.buffer_owners
    assert any("recover:clear_error:ace0:0" in x[-1] for x in u.calls if x[0] == "recover_error")
    assert not any("power-cycle" in w for w in report.waiting)


def test_t7_a_shutdown_faults_a_dropped_owner_like_any_owner(rig, tip):
    c, u, p = tip
    def latch_then_shutdown():
        u.latch_assist_error(0)
        c.stop_buffers("printer shutdown", uncertain=True)
        p.shut_down = True
        p.fail_next("tip_segment", reason="shutdown", motion="unknown")
    on_armed_pull(p, latch_then_shutdown)
    seen = {}
    watch_clear(c, u, seen)
    out = c.select_tool(1)
    assert not out.ok
    assert "clears" not in seen
    owner = c.buffer_owners.get("h0")
    assert owner is not None and owner.state == "uncertain"
    assert c.loaded.get("h0").state in ("uncertain", "unknown")      # not "loaded": as for any owner
    assert critical(c) == []                       # a rollback owner whose slot reports an error


# ------------------------------------------------------------------------------------------ T7: failures
def _failure_checks(rig, c, u, out, phrase):
    assert not out.ok
    reason = shown(rig, out.reason)
    assert "A1" in reason and "ace0" not in reason, reason
    assert phrase in reason, reason
    for word in ("assist_error", "motor_error"):
        assert word not in reason
    assert "Press Resume to try again" in reason
    assert critical(c) == [], c.assist_alerts()
    alerts = [a for a in c.assist_alerts() if a["head"] == "h0"]
    assert alerts and all(a["severity"] == "warning" for a in alerts)
    for alert in alerts:
        assert "assist_error" not in alert["message"]


def _resume_clears(c, u):
    u.clear_failures = 0
    u.ignore_stops.clear()
    c.recover()
    assert "h0" not in c.buffer_owners
    assert u.snapshot().slots[0].motion != "error"


def test_t7_a_clear_that_fails_pauses_with_a_warning_and_resume_retries(rig, tip):
    c, u, p = tip
    on_armed_pull(p, lambda: u.latch_assist_error(0))
    u.clear_failures = 1
    out = c.select_tool(1)
    _failure_checks(rig, c, u, out, "the clearing move did not finish")
    assert "Head 1 still reads filament" in shown(rig, out.reason)
    assert len([x for x in u.calls if x[0] == "recover_error"]) == 1   # one attempt per owner
    _resume_clears(c, u)


def test_t7_a_stop_unconfirmed_after_the_clear_pauses_with_a_warning(rig, tip):
    c, u, p = tip
    on_armed_pull(p, lambda: u.latch_assist_error(0))
    real = u.recover_error
    def recover_error(slot, op):
        result = real(slot, op)
        u.ignore_stops.add(slot)                    # the stop after the clear is never confirmed
        return result
    u.recover_error = recover_error
    out = c.select_tool(1)
    _failure_checks(rig, c, u, out, "its stop after the clear was not confirmed")
    u.recover_error = real
    _resume_clears(c, u)


def test_t7_a_motor_error_is_not_cleared_and_pauses_with_a_warning(rig, tip):
    c, u, p = tip
    on_armed_pull(p, lambda: u.latch_assist_error(0, word="motor_error"))
    seen = {}
    watch_clear(c, u, seen)
    out = c.select_tool(1)
    assert "clears" not in seen
    _failure_checks(rig, c, u, out, "openACE did not try to clear it")


def test_t7_an_empty_slot_is_not_cleared_and_pauses_with_a_warning(rig, tip):
    c, u, p = tip
    def empty_then_error():
        u._present[0] = None                          # the slot flag reads empty; no removal event
        u.latch_assist_error(0)
    on_armed_pull(p, empty_then_error)
    seen = {}
    watch_clear(c, u, seen)
    out = c.select_tool(1)
    assert "clears" not in seen
    _failure_checks(rig, c, u, out, "the slot reads empty")


def test_t7_a_head_sensor_clear_with_no_edge_is_not_cleared_and_pauses_with_the_readings(rig, tip):
    c, u, p = tip
    real = p.read_presence
    def error_with_silent_clear():
        p.read_presence = lambda head: False if head == "h0" else real(head)
        u.latch_assist_error(0)
    on_armed_pull(p, error_with_silent_clear)
    seen = {}
    watch_clear(c, u, seen)
    out = c.select_tool(1)
    assert "clears" not in seen
    _failure_checks(rig, c, u, out, "Head 1 reads clear but no clear edge was seen")
    p.read_presence = real


def test_t7_a_disconnected_unit_is_not_cleared_and_pauses_with_a_warning(rig, tip):
    c, u, p = tip
    def error_then_unplug():
        u.latch_assist_error(0)
        u.disconnect()
    on_armed_pull(p, error_then_unplug)
    seen = {}
    watch_clear(c, u, seen)
    out = c.select_tool(1)
    assert "clears" not in seen
    _failure_checks(rig, c, u, out, "the unit is disconnected")


def test_t7_an_error_before_the_assist_started_is_not_cleared_and_pauses_with_a_warning(rig, tip):
    """Outside an armed run: the unit faults the start itself, before ASSIST_READY."""
    c, u, p = tip
    u.fail_assist_start.add(0)
    seen = {}
    watch_clear(c, u, seen)
    out = c.select_tool(1)
    assert "clears" not in seen
    _failure_checks(rig, c, u, out, "before the assist had started")
    assert not [x for x in p.tip_log if x[0] == "segment" and x[3][0][0] == -35] if hasattr(p, "tip_log") else True


def test_t7_a_feed_owner_with_an_unconfirmed_stop_still_gets_the_critical_alert(rig):
    c = rig["coord"]
    from openace.model.topology import Destination
    owner = c.buffer_owners.create(owner_id="buffer-x", head="h0", unit="ace0", slot=1, session=1,
                                   state="uncertain", reason="stop timed out",
                                   destination=Destination("h0", "ace0", 1), direction="feed")
    rig["unit"]._motion[1] = "assisting"
    alerts = critical(c)
    assert alerts and "feed assist" in alerts[0]["message"]
    assert owner.state == "uncertain"


# ---------------------------------------------------------------------------------------------- T9
@pytest.mark.parametrize("direction,tip_shaping,motion,severity,words", [
    ("feed", False, "assisting", "critical", "feed assist"),
    ("rollback", True, "assisting", "critical", "rollback assist"),
    ("rollback", True, "error", "warning", "rollback assist"),
    ("rollback", True, "idle", "warning", "rollback assist"),
    # review L4: the assisted reverse's rollback owner keeps today's path (§3.2 item 1)
    ("rollback", False, "error", "critical", "rollback assist"),
])
def test_t9_alert_texts_name_the_slot_once_and_the_assist_by_its_direction(rig, direction, tip_shaping,
                                                                          motion, severity, words):
    c, u = rig["coord"], rig["unit"]
    from openace.model.topology import Destination
    c.buffer_owners.create(owner_id="buffer-y", head="h0", unit="ace0", slot=1, session=1,
                           state="uncertain", reason="stop timed out",
                           destination=Destination("h0", "ace0", 1), direction=direction,
                           tip_shaping=tip_shaping)
    u._motion[1] = motion
    alert, = [a for a in c.assist_alerts() if a["head"] == "h0"]
    assert alert["severity"] == severity
    text = shown(rig, alert["message"])
    assert words in text and ("feed assist" if direction == "rollback" else "rollback assist") not in text
    assert "A2" in text and "ace0" not in text and "A2 slot" not in text and "slot 2 slot" not in text


def test_t9_the_stop_failure_reason_names_the_assist_by_its_direction(rig, tip):
    c, u, p = tip
    def refuse_tip_off():
        u.ignore_stops.add(0)
    on_armed_pull(p, refuse_tip_off, before=False)
    out = c.select_tool(1)
    assert not out.ok
    owner = c.buffer_owners.get("h0")
    assert owner is not None and "rollback assist" in owner.reason and "feed assist" not in owner.reason


def test_t9_the_recovery_power_cycle_line_shows_the_label_once(rig):
    c, u = rig["coord"], rig["unit"]
    u.declare(recovers_errors=True)
    u.latch_error(1, "motor_error")
    u.clear_failures = 5
    report = c.recover()
    lines = [shown(rig, w) for w in report.waiting if "could not be cleared" in w]
    assert lines and "A2 error could not be cleared" in lines[0] and "ace0" not in lines[0]


# --------------------------------------------------------------------------------------------- T10
def test_t10_a_restart_with_a_latched_assist_error_and_no_owner_is_cleared_by_recovery(rig):
    c, u = rig["coord"], rig["unit"]
    u.declare(recovers_errors=True)
    u.latch_error(0, "assist_error")
    assert not c.buffer_owners
    report = c.recover()
    assert any(x[0] == "recover_error" for x in u.calls)
    assert u.snapshot().slots[0].motion == "idle"
    assert any(x[0] == "stop" and x[1] == 0 and x[2].startswith("recover:stop:ace0") for x in u.calls)
    assert not any("power-cycle" in w for w in report.waiting)


# --------------------------------------------------------------------------------------------- T12
def test_t12_recovery_stops_and_drops_a_dropped_owner_as_it_does_an_uncertain_one(rig):
    c, u = rig["coord"], rig["unit"]
    from openace.model.topology import Destination
    u.declare(recovers_errors=True)
    u.latch_error(0, "assist_error")
    c.buffer_owners.create(owner_id="buffer-z", head="h0", unit="ace0", slot=0, session=1,
                           state=ASSIST_DROPPED, reason="", destination=Destination("h0", "ace0", 0),
                           direction="rollback")
    u.calls.clear()
    c.recover()
    clear_at = next(i for i, x in enumerate(u.calls) if x[0] == "recover_error")
    owner_stop = [i for i, x in enumerate(u.calls)
                  if x[0] in ("stop", "assist_off") and x[2].startswith("buffer-off")]
    assert owner_stop and owner_stop[0] > clear_at                  # stopped at the ~396 step
    assert "h0" not in c.buffer_owners                               # and dropped


# ----------------------------------------------------------------------------------------- logging
def test_the_drop_and_the_clear_are_logged_with_the_evidence(rig, tip, caplog):
    c, u, p = tip
    on_armed_pull(p, lambda: u.latch_assist_error(0))
    caplog.set_level(logging.INFO)
    assert c.select_tool(1).ok
    text = caplog.text
    assert "stopped helping during tip shaping" in text and "assist_error" in text   # logs keep the word
    assert "cleared" in text
