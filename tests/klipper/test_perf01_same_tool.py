"""PERF-01 Part A through the binding (docs/design/2026-12-10-perf01-same-tool-and-status-cache.md).

int-24 (2026-12-10): WM+'s START_PRINT selects T{INITIAL_TOOL} (macros.cfg :192), heats to the first-layer
temperature (:213), runs the purge line (:219) and selects T{INITIAL_TOOL} again (:231). Today that second T sets the
heater back to the tool's temperature and waits for it. A same-tool T with nothing to do touches nothing."""
import logging

from openace.interfaces.faults import OpenACEFault, MOTION_UNRESOLVED, RETRY_AFTER_RECOVERY
from tests.klipper.klipper_helpers import booted
from tests.klipper.test_full_extra import rig  # noqa: F401  (fixture)
from tests.klipper.test_native_resume_request import install
from tests.klipper.test_pause_assist_off import printing_with_assist
from tests.klipper.test_start_boundary import vendor_printer

MOVING = ("select_head", "park", "set_temp", "finish_load", "extrude", "tip_heat")


def moving_since(r, start):
    return [c[0] for c in list(r.obj.printer_actions.calls)[start:] if c[0] in MOVING]


def heater_target(r, name="extruder"):
    return r.printer.lookup_object(name).get_heater().target


def test_1_in_a_print_a_same_tool_t_touches_nothing(rig, tmp_path, caplog):  # noqa: F811
    """Spec Part A test 1. The slicer set 220 after the load; T0 again: no tool change, no heater command, no
    progress record; the target stays 220; the usual console line; INFO "(already loaded)"."""
    r, pr, events = printing_with_assist(rig, tmp_path)
    r.printer.lookup_object("extruder").get_heater().set_temp(220)
    start, serial = len(r.obj.printer_actions.calls), r.obj.progress._serial
    gcode = r.printer.lookup_object("gcode")
    lines = len(gcode.responses)
    with caplog.at_level(logging.INFO):
        r.printer.lookup_object("virtual_sdcard").run_sd_line(gcode, "T0")
    assert moving_since(r, start) == [], list(r.obj.printer_actions.calls)[start:]
    assert heater_target(r) == 220
    assert r.obj.progress._serial == serial, "a progress record was begun"
    assert any("loaded into" in str(m) for m in gcode.responses[lines:]), gcode.responses[lines:]
    assert "(already loaded)" in caplog.text, caplog.text
    assert not pr.is_paused


def test_2_at_idle_a_same_tool_t_leaves_the_heater_and_skips_standby(rig):  # noqa: F811
    """Spec Part A test 2: no heat, no standby (which would set the head to 0)."""
    r = booted(rig)
    r.run("OPENACE_SELECT TOOL=0")
    r.printer.lookup_object("extruder").get_heater().set_temp(180)
    start, serial = len(r.obj.printer_actions.calls), r.obj.progress._serial
    r.run("OPENACE_SELECT TOOL=0")
    assert moving_since(r, start) == [], list(r.obj.printer_actions.calls)[start:]
    assert heater_target(r) == 180
    assert r.obj.progress._serial == serial


def test_5_a_latched_fault_still_pauses_a_same_tool_t(rig, tmp_path):  # noqa: F811
    """Spec Part A test 5 (C4): a fault latched before the T pauses the print; the T reports no success."""
    r, pr, events = printing_with_assist(rig, tmp_path)
    host = r.obj
    host._latch_fault(OpenACEFault(MOTION_UNRESOLVED, "status read failed: timeout (3 consecutive)",
                                   retry=RETRY_AFTER_RECOVERY, unit="ace0", slot=0))
    gcode = r.printer.lookup_object("gcode")
    lines = len(gcode.responses)
    r.printer.lookup_object("virtual_sdcard").run_sd_line(gcode, "T0")
    assert pr.is_paused
    assert not any("loaded into" in str(m) for m in gcode.responses[lines:]), gcode.responses[lines:]


def test_9_the_print_start_t_after_the_purge_line_keeps_the_first_layer_temperature(rig, tmp_path):  # noqa: F811
    """Spec Part A test 9, modelled on START_PRINT :192-:231: T0 (loads, starts the print's assist), M109 S215,
    the purge line, T0 again. The second T leaves the heater at 215 and commands nothing."""
    r = rig()
    r.setup_map()
    pr, events, name = vendor_printer(r, tmp_path)
    install(r, pr, events, "M24")
    gcode = r.printer.lookup_object("gcode")
    start_macro = r.printer.lookup_object("gcode_macro START_PRINT")
    marks = {}

    def body(g):
        tool = g.get_int("INITIAL_TOOL")
        gcode.run_script_from_command("T%d\nM109 S%s T%d\nG1 Y150 E20 F1000" % (tool, g.get("EXTRUDER"), tool))
        marks["before_second_t"] = len(r.obj.printer_actions.calls)
        gcode.run_script_from_command("T%d" % tool)
    start_macro.on_call = body
    (tmp_path / name).write_text("START_PRINT EXTRUDER=215 INITIAL_TOOL=0\nG1 X1 Y2\n")
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % name)
    r.printer.lookup_object("virtual_sdcard").run_sd_line(gcode, "START_PRINT EXTRUDER=215 INITIAL_TOOL=0")
    assert "before_second_t" in marks, events
    assert moving_since(r, marks["before_second_t"]) == [], list(r.obj.printer_actions.calls)[marks["before_second_t"]:]
    assert heater_target(r) == 215
    assert not pr.is_paused


# ----- code review M1 / M2 (2026-12-10): the no-op is the coordinator's, after validate, decided afresh -------------
def test_m1_a_same_tool_t_whose_slot_was_retagged_still_pauses_on_the_mismatch(rig, tmp_path):  # noqa: F811
    """M1: mid-print the slot is re-tagged PETG while T0 was sliced as PLA. The full path's validate pauses on the
    mismatch; the same-tool no-op must not answer "already loaded" past it."""
    from openace.model.expectations import ToolExpectation
    r, pr, events = printing_with_assist(rig, tmp_path)
    host = r.obj
    host.expectations.exps.set(ToolExpectation(0, material="PLA", temp=210))
    import dataclasses
    petg = dataclasses.replace(host.store.identities["ace0:0"], material="PETG", nozzle_temp=240)
    host.store.identities["ace0:0"] = petg
    if host.coordinator.identities is not host.store.identities:
        host.coordinator.identities["ace0:0"] = petg
    gcode = r.printer.lookup_object("gcode")
    lines = len(gcode.responses)
    r.printer.lookup_object("virtual_sdcard").run_sd_line(gcode, "T0")
    assert pr.is_paused, gcode.responses[lines:]
    assert not any("loaded into" in str(m) for m in gcode.responses[lines:]), gcode.responses[lines:]


def test_m2_a_no_op_decided_before_a_hold_is_decided_again_on_resume(rig, tmp_path, monkeypatch):  # noqa: F811
    """M2: the first attempt is held (RB-14); while held the head's record changes (now empty). The retry after
    Resume must take the full path, not reuse the no-op decided before the hold."""
    from openace.model.loaded import Evidence, HeadLoad
    r, pr, events = printing_with_assist(rig, tmp_path)
    host = r.obj
    real_select = host.routing.select
    calls = []

    def select(tool, d):
        calls.append("select")
        if len(calls) == 1:
            raise host.SelectionInterrupted("held for the test")
        return real_select(tool, d)
    monkeypatch.setattr(host.routing, "select", select)
    if hasattr(host.routing, "select_noop"):
        real_noop = host.routing.select_noop

        def select_noop(tool, d):
            calls.append("noop")
            if len(calls) == 1:
                raise host.SelectionInterrupted("held for the test")
            return real_noop(tool, d)
        monkeypatch.setattr(host.routing, "select_noop", select_noop)
    monkeypatch.setattr(host, "_hold_eligible", lambda exc: True)

    def hold_in_place(gcmd, exc, tool=None, destination=None):
        host.store.loaded.set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))     # something changed while held
    monkeypatch.setattr(host, "_hold_in_place", hold_in_place)
    gcode = r.printer.lookup_object("gcode")
    try:
        r.printer.lookup_object("virtual_sdcard").run_sd_line(gcode, "T0")
    except Exception:
        pass
    assert len(calls) >= 2, calls
    assert calls[1] == "select", calls                  # the retry goes through the coordinator's full check
    assert host.store.loaded.get("h0").state != "empty" or pr.is_paused, host.store.loaded.get("h0")
