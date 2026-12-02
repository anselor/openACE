"""RB-14 core: the start-up hold's state machine, release rules, lend allowlist and nozzle timer."""
import json

import pytest

from openace.binding import hold as H


def make(now=100.0, timeout=600.0):
    return H.StartHold("oa-1", now, "START_PRINT", 0, "Head 1", "A1", "A1 did not reach Head 1", timeout)


def test_resume_is_accepted_once_and_a_second_press_is_a_no_op():
    h = make()
    assert h.request(H.RESUME) == (True, "")
    h.begin_resume()
    assert h.request(H.RESUME) == (True, "already resuming")
    assert h.release == H.RESUME


def test_a_release_for_another_hold_is_refused():
    h = make()
    ok, why = h.request(H.RESUME, op_id="oa-2")
    assert not ok and "oa-2" in why and h.release is None


def test_the_first_stop_wins_and_cancel_beats_a_pending_resume():
    h = make()
    h.request(H.RESUME)
    h.begin_resume()
    assert h.request(H.STOP) == (True, "")
    assert h.request(H.CANCEL) == (True, "already stopping")
    assert h.release == H.STOP
    ok, _ = h.request(H.RESUME)
    assert not ok


def test_rehold_clears_the_release_and_restarts_the_timer():
    h = make(now=0.0)
    h.request(H.RESUME)
    h.begin_resume()
    h.begin_retry()
    h.rehold("again", 50.0)
    assert h.state == H.HOLDING and h.release is None and h.reason == "again" and h.holds == 2
    assert not h.nozzle_due(600.0) and h.nozzle_due(650.0)


def test_the_nozzle_timer_fires_once_and_the_restore_skips_a_target_the_person_set():
    h = make(now=0.0, timeout=600.0)
    assert not h.nozzle_due(599.0) and h.nozzle_due(600.0)
    h.note_nozzles_off(600.0, {"extruder": 220.0, "extruder1": 0.0})
    assert not h.nozzle_due(5000.0)
    assert h.lowered == {"extruder": 220.0}
    assert h.restore_plan({"extruder": 0.0}) == {"extruder": 220.0}
    assert h.restore_plan({"extruder": 190.0}) == {}          # N3: the person's value stands


def test_status_is_json_with_finite_times_only():
    h = make(now=10.0, timeout=float("inf"))
    s = h.status(20.0)
    assert s["since"] == 10.0 and s["nozzle_off_at"] is None
    json.dumps(s, allow_nan=False)
    h2 = make(now=10.0)
    assert h2.status(11.0)["nozzle_off_at"] == 610.0


@pytest.mark.parametrize("script,expected", [
    ("RESUME", H.RESUME), (" resume ", H.RESUME), ("M24", H.RESUME), ("RESUME VELOCITY=50", H.RESUME),
    ("CANCEL_PRINT", H.CANCEL), ("RESUME\nG28", None), ("G28", None), ("RESUME X=1", None),
    ("CANCEL_PRINT ; now", None), ("", None),
])
def test_only_an_exact_resume_or_cancel_line_is_recognised(script, expected):
    assert H.script_release(script) == expected


def test_lending_allows_the_listed_commands_with_safe_parameters_only():
    assert H.lend_line("openace_jog", {"head": "h0", "MM": "10"}) == "OPENACE_JOG HEAD=h0 MM=10"
    assert H.lend_line("SET_HEATER_TEMPERATURE", {"HEATER": "extruder", "TARGET": "200"}) == \
        "SET_HEATER_TEMPERATURE HEATER=extruder TARGET=200"
    for name in ("T0", "OPENACE_SELECT", "M84", "G28", "CANCEL_PRINT", "START_PRINT", ""):
        with pytest.raises(ValueError):
            H.lend_line(name, {})
    with pytest.raises(ValueError):
        H.lend_line("OPENACE_JOG", {"MM": "10\nM84"})
    with pytest.raises(ValueError):
        H.lend_line("OPENACE_JOG", {"MM X": "10"})


def test_a_targets_own_resume_command_is_recognised_by_name():
    assert H.script_release("WMP_RECOVERY_RETRY_TOOL TOOL=1", ("WMP_RECOVERY_RETRY_TOOL",)) == H.RESUME
    assert H.script_release("WMP_RECOVERY_RETRY_TOOL") is None
    assert H.script_release("WMP_RECOVERY_RETRY_TOOL\nG28", ("WMP_RECOVERY_RETRY_TOOL",)) is None
