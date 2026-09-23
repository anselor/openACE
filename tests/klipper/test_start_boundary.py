"""The vendor start-macro boundary and the job-submission preflight (2026-09-22).

Live incident: START_PRINT issued T0, openACE refused the selection (slot 2 not usable), our pause could
not stop the macro's remaining lines, and START_PRINT heated and purged a cold, wrong extruder: the
print died with "Extrude below minimum temp". Two defences now:
  * a refused selection at print SUBMISSION refuses the start, listing every problem, before the vendor
    start handler runs;
  * a refused selection INSIDE the wrapped start macro unwinds the rest of the macro, pauses the print
    (native first) and RESUME re-runs the macro whole after the fix.
"""
import os

import pytest

from openace.interfaces.faults import OpenACEFault, UNIT_COMMUNICATION, RETRY_AFTER_FIX
from tests.klipper.fake_klippy import FakeCommandError, FakeGCodeMacro
from tests.klipper.test_full_extra import rig  # noqa: F401

START_LINE = "START_PRINT EXTRUDER=220 BED=55 INITIAL_TOOL=0"


class FakePauseResume:
    """klippy/extras/pause_resume.py as openACE relies on it: PAUSE saves PAUSE_STATE, suspends the
    stream (print_stats paused) and sets is_paused; RESUME restores the state with MOVE=1."""
    def __init__(self, printer):
        self.printer = printer
        self.is_paused = False
        self.pauses = 0

    def send_pause_command(self):
        """Upstream's native suspend: no vendor macro, just stop dispatching file lines."""
        if not self.is_paused:
            self.is_paused = True
            self.pauses += 1
            self.printer.lookup_object("print_stats").note_pause()

    def cmd_PAUSE(self, gcmd):
        if self.is_paused:
            gcmd.respond_info("Print already paused")
            return
        self.printer.lookup_object("gcode").run_script_from_command("SAVE_GCODE_STATE NAME=PAUSE_STATE")
        self.is_paused = True
        self.pauses += 1
        self.printer.lookup_object("print_stats").note_pause()

    def cmd_RESUME(self, gcmd):
        if not self.is_paused:
            gcmd.respond_info("Print is not paused, resume aborted")
            return
        self.printer.lookup_object("gcode").run_script_from_command("RESTORE_GCODE_STATE NAME=PAUSE_STATE MOVE=1")
        self.is_paused = False
        self.printer.lookup_object("print_stats").note_start()


def vendor_printer(r, tmp_path, initial_tool=0):
    """The vendor's start chain on the fake: SDCARD_PRINT_FILE (selects + starts), the captured
    START_PRINT shape (T{INITIAL_TOOL}, M109, purge), PAUSE/RESUME macros, and pause_resume."""
    printer, gcode = r.printer, r.printer.lookup_object("gcode")
    ps, vsd = printer.lookup_object("print_stats"), printer.lookup_object("virtual_sdcard")
    pr = FakePauseResume(printer)
    printer.add_object("pause_resume", pr)
    events = []

    def sdcard(g):
        vsd.select(g.get("FILENAME")); ps.set_current_file(g.get("FILENAME")); ps.note_start()
        events.append("sdcard_start")
    gcode.register_command("SDCARD_PRINT_FILE", r.obj.lifecycle._make_start_wrapper("SDCARD_PRINT_FILE", sdcard))
    for n in (0, 1):                                              # the rig leaves T<n> with the vendor; own them here
        gcode.register_command("T%d" % n, None)
        gcode.register_command("T%d" % n, r.obj._make_T(n))

    start = FakeGCodeMacro("START_PRINT")
    def start_body(g):
        events.append(("start_macro", dict(g.get_command_parameters()), pr.is_paused))
        gcode.run_script_from_command("T%d\nM109 S%s T%d\nG1 Y150 E20 F1000"
                                      % (g.get_int("INITIAL_TOOL"), g.get("EXTRUDER"), g.get_int("INITIAL_TOOL")))
        events.append("start_macro_done")
    start.on_call = start_body
    printer.add_object("gcode_macro START_PRINT", start)
    gcode.register_command("START_PRINT", start.cmd)
    r.obj._install_start_macro_boundaries()

    pause = FakeGCodeMacro("PAUSE")
    pause.on_call = lambda g: (events.append("vendor_pause"),
                               gcode.run_script_from_command("SAVE_GCODE_STATE NAME=PAUSE\nG1 Z10 F900\nSAVE_GCODE_STATE NAME=PAUSEPARK"))
    printer.add_object("gcode_macro PAUSE", pause)
    gcode.register_command("PAUSE", pause.cmd)

    def vendor_resume(g):
        events.append("vendor_resume")
        gcode.run_script_from_command("RESTORE_GCODE_STATE NAME=PAUSE MOVE=1")
        pr.cmd_RESUME(g)
    def resume(g):                                    # the openACE RESUME wrapper, as _install_lifecycle_hooks builds it
        if not r.obj._prepare_resume(g):
            return
        return vendor_resume(g)
    gcode.register_command("RESUME", resume)
    path = tmp_path / "model.gcode"
    path.write_text("; sliced\n%s\nG1 X1 Y1\n" % START_LINE.replace("INITIAL_TOOL=0", "INITIAL_TOOL=%d" % initial_tool))
    vsd.sdcard_dirname = str(tmp_path)                             # the SD root, as [virtual_sdcard] path: sets it
    return pr, events, "model.gcode"


def extrusions(r):
    return [line for line in r.printer.lookup_object("gcode_move").log if line.startswith("G1 ") and " E" in line]


def test_a_refused_selection_inside_start_print_pauses_without_the_purge_and_resume_replays_it(rig, tmp_path):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    responses = r.printer.lookup_object("gcode").responses
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)   # submission preflight passes: slot 0 present
    assert r.obj.job_active and r.obj.job["source"] == "override"
    r.device.remove(0)                                            # the failure arrives AFTER submission
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is False)
    r.run(START_LINE)                                             # the file's start macro: T0 is refused inside it
    # unwound: no heating, no purge; paused, not errored; the record carries START_PRINT's own arguments
    assert extrusions(r) == []
    assert events[-2][0] == "start_macro" and "start_macro_done" not in events
    assert events[-1] == "vendor_pause"                           # the vendor PAUSE ran AFTER the macro unwound
    assert pr.is_paused and r.printer.lookup_object("print_stats").state == "paused"
    assert r.obj._interrupted_start["macro"] == "START_PRINT"
    assert r.obj._interrupted_start["raw"].strip() == "EXTRUDER=220 BED=55 INITIAL_TOOL=0"
    assert r.obj._interrupted_start["tool"] == 0
    assert any("START_PRINT was interrupted" in m for m in responses)
    # RESUME with the cause still there: START_PRINT is replayed, refused again, stays paused, vendor RESUME never runs
    r.run("RESUME")
    assert "vendor_resume" not in events
    assert pr.is_paused and r.obj._interrupted_start is not None
    assert extrusions(r) == []
    replays = [e for e in events if isinstance(e, tuple) and e[0] == "start_macro"]
    assert len(replays) == 2 and replays[1][1]["INITIAL_TOOL"] == "0" and replays[1][2] is True   # SD suspended during replay
    # fix the cause; RESUME replays START_PRINT whole (select, heat, purge), refreshes the pause states, then resumes
    r.device.insert(0, material="PLA")
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is True)
    r.run("RESUME")
    assert "start_macro_done" in events and events[-1] == "vendor_resume"
    assert extrusions(r) == ["G1 Y150 E20 F1000"]
    assert r.obj._interrupted_start is None and not pr.is_paused
    assert r.printer.lookup_object("print_stats").state == "printing"
    log = r.printer.lookup_object("gcode_move").log
    purge = log.index("G1 Y150 E20 F1000")
    assert log.index("SAVE_GCODE_STATE NAME=PAUSE_STATE", purge) > purge       # re-saved AFTER the replayed start-up
    assert log.index("SAVE_GCODE_STATE NAME=PAUSE", purge) > purge
    assert log.index("RESTORE_GCODE_STATE NAME=PAUSE_STATE MOVE=1") > log.index("SAVE_GCODE_STATE NAME=PAUSE_STATE", purge)


def test_submission_preflight_refuses_a_start_whose_mapped_tool_cannot_be_selected(rig, tmp_path):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.device.remove(0)
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is False)
    with pytest.raises(FakeCommandError) as excinfo:
        r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    assert "cannot start" in str(excinfo.value) and "T0 -> h0<-ace0:0" in str(excinfo.value)
    assert "empty" in str(excinfo.value)
    assert events == [] and not r.obj.job_active                  # the vendor start never ran; nothing staged
    r.device.insert(0, material="PLA")
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is True)
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    assert events == ["sdcard_start"]
    assert any("start preflight: tools T0 checked" in m for m in r.printer.lookup_object("gcode").responses)


def test_submission_preflight_reads_the_files_initial_tool_and_says_what_it_did_not_check(rig, tmp_path):
    """A default-map start (no OPENACE_MAP) still checks the tool the file's START_PRINT line names,
    and an unreadable file is said so rather than silently unchecked."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path, initial_tool=1)   # T1 -> h0<-ace0:1: slot 1 is empty in the rig
    with pytest.raises(FakeCommandError) as excinfo:
        r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    assert "T1 -> h0<-ace0:1" in str(excinfo.value)
    r.run('SDCARD_PRINT_FILE FILENAME="nowhere.gcode" OPENACE_MAP="[[0,0]]"')
    assert any("could not be read" in m for m in r.printer.lookup_object("gcode").responses)


def test_an_m24_preflight_refusal_keeps_the_m23_stage_for_the_retry(rig, tmp_path):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode, vsd, ps = r.printer.lookup_object("gcode"), r.printer.lookup_object("virtual_sdcard"), r.printer.lookup_object("print_stats")
    def m23(g):
        name = g.get_raw_command_parameters().strip(); vsd.select(name); ps.set_current_file(name)
    def m24(g):
        events.append("m24"); ps.note_start()
    gcode.register_command("M23", r.obj.lifecycle._make_m23_wrapper(m23))
    gcode.register_command("M24", r.obj.lifecycle._make_m24_wrapper(m24))
    r.run('M23 %s OPENACE_MAP="[[0,0]]"' % path)
    assert r.obj._staged is not None and r.obj._staged.pairs == [[0, 0]]
    r.device.remove(0)
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is False)
    with pytest.raises(FakeCommandError, match="cannot start"):
        r.run("M24")
    assert events == [] and r.obj._staged is not None and r.obj._staged.pairs == [[0, 0]]   # the stage survives
    r.device.insert(0, material="PLA")
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is True)
    r.run("M24")
    assert events == ["m24"] and r.obj.job["source"] == "override" and r.obj.job["pairs"] == [[0, 0]]


def test_a_failed_post_replay_state_refresh_keeps_the_print_paused_and_the_record(rig, tmp_path):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    r.device.remove(0)
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is False)
    r.run(START_LINE)
    r.device.insert(0, material="PLA")
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is True)
    calls = []
    def refresh_fails():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("state save failed")
    r.obj.printer_actions.after_start_replay = refresh_fails
    r.run("RESUME")
    assert "vendor_resume" not in events and pr.is_paused
    assert r.obj._interrupted_start is not None and r.obj._interrupted_start.get("replayed") is True
    r.run("RESUME")                                               # only the refresh is retried, not the whole start-up
    assert calls == [1, 1] and events[-1] == "vendor_resume" and r.obj._interrupted_start is None
    assert len([e for e in events if isinstance(e, tuple) and e[0] == "start_macro"]) == 2


def test_submission_preflight_refuses_an_operation_in_flight_a_missing_sensor_object_and_a_stale_load(rig, tmp_path):
    """Codex on 323126b: the promised admission checks, explicitly."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.obj.operation = "select T9"
    with pytest.raises(FakeCommandError, match="in progress"):
        r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    r.obj.operation = None
    sensor = r.printer.objects.pop("filament_switch_sensor filament0")     # the object vanishes (a config edit)
    with pytest.raises(FakeCommandError, match="presence sensor"):
        r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    r.printer.objects["filament_switch_sensor filament0"] = sensor
    from openace.model.loaded import Evidence, HeadLoad
    from openace.model.topology import Destination
    r.obj.store.loaded.set("h0", HeadLoad.loaded(Destination("h0", "ace0", 1), r.obj.store.identities["ace0:0"], Evidence.BOTH))
    with pytest.raises(FakeCommandError, match="loaded-from h0<-ace0:1"):     # recorded loaded from an empty slot
        r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    assert events == []


def test_status_publishes_the_tool_to_extruder_lookup_a_vendor_macro_needs(rig, tmp_path):
    """2026-09-23: the vendor START_PRINT picked its probe head from box_modify and meshed with the
    wrong nozzle twice. A macro must be able to ask, in one line, which physical extruder a sliced tool
    will actually print with, resolved through the FROZEN job map while a print runs."""
    from openace.model.maps import JobMap
    r = rig()
    r.setup_map()
    r.run("OPENACE_WIRE HEAD=h1 UNIT=ace0 SLOTS=2")
    r.run("OPENACE_MAP_TOOL TOOL=5 HEAD=h1 UNIT=ace0 SLOT=2")
    st = r.obj.get_status(0.0)
    assert (st["tool_extruder_index"]["0"], st["tool_head"]["0"]) == (0, "h0")      # default map: T0 is h0
    assert (st["tool_extruder_index"]["5"], st["tool_head"]["5"]) == (1, "h1")      # h1 is extruder1
    # A job that sends sliced T0 to the tool on the OTHER head: the lookup follows the frozen map,
    # while default_tool_map keeps reporting the printer's own configuration.
    r.obj._job_map = JobMap.from_pairs([[0, 5]], r.obj.store.default_map)
    st = r.obj.get_status(0.0)
    assert (st["tool_extruder_index"]["0"], st["tool_head"]["0"]) == (1, "h1")
    assert st["default_tool_map"]["0"]["head"] == "h0"
    r.obj._job_map = None
    assert r.obj.get_status(0.0)["tool_extruder_index"]["0"] == 0


# ------------------------------------------------------- Codex cross-review of b044862 (2026-09-23)


def test_a_nested_protected_macro_does_not_let_the_outer_one_continue(rig, tmp_path):
    """Codex, cross-reviewing b044862: protected macro A calls protected macro B. B's wrapper used to
    CATCH the interruption and return normally, so A's remaining body -- the heating and the purge --
    ran anyway. That is the defect the boundary exists to prevent, reached one level further in. Only
    the outermost boundary may convert an interruption into a pause."""
    r = rig()
    r.setup_map()
    pr, events, name = vendor_printer(r, tmp_path)
    gcode = r.printer.lookup_object("gcode")

    inner = FakeGCodeMacro("START_INNER")
    inner.on_call = lambda g: gcode.run_script_from_command("T0")
    r.printer.add_object("gcode_macro START_INNER", inner)
    gcode.register_command("START_INNER", inner.cmd)

    outer = FakeGCodeMacro("START_OUTER")
    def outer_body(g):
        events.append("outer_begin")
        gcode.run_script_from_command("START_INNER")
        events.append("outer_continued")          # must NOT happen: the nest unwinds instead
        gcode.run_script_from_command("G1 Y150 E20 F1000")
    outer.on_call = outer_body
    r.printer.add_object("gcode_macro START_OUTER", outer)
    gcode.register_command("START_OUTER", outer.cmd)

    r.obj.adapter.VENDOR_START_MACROS = ("START_PRINT", "START_OUTER", "START_INNER")
    r.obj._install_start_macro_boundaries()

    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % name)
    r.device.remove(0)                                          # the failure arrives AFTER submission
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is False)
    try:
        r.run("START_OUTER")
    except FakeCommandError:
        pass
    assert "outer_begin" in events
    assert "outer_continued" not in events, "the inner boundary swallowed the interruption"
    assert not extrusions(r), "the outer macro purged after a refused selection"


def test_the_startup_scan_reads_real_macro_sources_and_follows_calls(rig, tmp_path):
    """Codex, same review: the scan read `template.template`, which is Klipper's COMPILED Jinja object,
    not the source -- so it matched nothing, and on a real printer a regex over a non-string would have
    raised during ready. Sources come from configfile settings, calls are followed transitively, and a
    dynamically built command name is reported separately rather than silently passing."""
    r = rig()
    r.setup_map()
    configfile = r.printer.lookup_object("configfile", None)
    settings = getattr(configfile, "status_settings", None)
    if not isinstance(settings, dict):
        settings = {}
        configfile.status_settings = settings
    settings["gcode_macro helper_that_selects"] = {"gcode": "T1\nG1 X1"}
    settings["gcode_macro calls_the_helper"] = {"gcode": "HELPER_THAT_SELECTS\nG1 X2"}
    settings["gcode_macro builds_the_name"] = {"gcode": "T{INITIAL_TOOL}\nG1 X3"}
    settings["gcode_macro harmless"] = {"gcode": "G1 X4\nM117 hi"}

    sources = r.obj._macro_sources()
    assert sources["HELPER_THAT_SELECTS"].startswith("T1")       # read as TEXT, from configfile
    assert "CALLS_THE_HELPER" in sources

    warnings = []
    import logging as _logging
    handler = type("H", (_logging.Handler,), {"emit": lambda s, rec: warnings.append(rec.getMessage())})()
    _logging.getLogger().addHandler(handler)
    try:
        r.obj._warn_about_unprotected_macros()
    finally:
        _logging.getLogger().removeHandler(handler)

    reach = " ".join(w for w in warnings if "reach a command openACE owns" in w)
    assert "HELPER_THAT_SELECTS" in reach                        # direct
    assert "CALLS_THE_HELPER" in reach                           # transitive, through the call graph
    assert "HARMLESS" not in reach
    dynamic = " ".join(w for w in warnings if "dynamically" in w)
    assert "BUILDS_THE_NAME" in dynamic                          # reported honestly, not passed silently


def test_an_async_fault_during_the_start_macro_stops_it_before_the_purge(rig, tmp_path):
    """C4: a fault arriving ASYNCHRONOUSLY while START_PRINT runs used to pause the SD stream without
    stopping the macro, so its remaining body -- the heat and the purge -- ran anyway. That is the shape
    of the 2026-09-22 cold purge. The fault is now latched (never raised from the callback, which would
    unwind the wrong greenlet) and consumed at the next synchronous checkpoint."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    assert r.obj.job_active

    fault = OpenACEFault(UNIT_COMMUNICATION, "the ACE stopped responding during the print",
                         retry=RETRY_AFTER_FIX, unit="ace0")
    assert r.obj._latch_fault(fault) is True
    assert r.obj._latch_fault(fault) is False, "first fault wins; a later one describes a consequence"

    vsd = r.printer.lookup_object("virtual_sdcard")
    try:
        vsd.run_sd_line(r.printer.lookup_object("gcode"), START_LINE)
    except FakeCommandError:
        pass
    assert extrusions(r) == [], "the start macro purged after an asynchronous fault"
    assert "start_macro_done" not in events, "the start macro ran to completion after a fault"
    assert pr.is_paused, "the print was not paused"
    assert r.obj._pending_fault is None, "the latch was not consumed"


def test_a_latched_fault_from_a_finished_job_is_discarded_not_applied(rig, tmp_path):
    """The latch carries the job generation it belongs to. A fault from the print that just ended must
    never pause the next one: it is logged and dropped at the checkpoint instead."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "stale", retry=RETRY_AFTER_FIX, unit="ace0"))
    r.obj._job_generation += 1                       # as a new activation would
    pr.is_paused = False                             # the latch's own suspend belonged to the old job
    r.printer.lookup_object("virtual_sdcard").run_sd_line(r.printer.lookup_object("gcode"), START_LINE)
    assert r.obj._pending_fault is None, "the stale fault was not discarded"
    assert not pr.is_paused, "a stale fault paused a later print"
    assert "start_macro_done" in events, "a stale fault interrupted a later print"


def test_a_later_fault_raises_the_recovery_obligation_but_not_the_cause(rig, tmp_path):
    """Codex attacking C4: a lost link latched first, then unresolved motion. Keeping the first fault as
    the CAUSE is right, but keeping its weaker retry policy meant a resume could happen while something
    might still be moving. The cause and message survive; the obligation only ever escalates."""
    r = rig()
    r.setup_map()
    vendor_printer(r, tmp_path)
    first = OpenACEFault(UNIT_COMMUNICATION, "the ACE stopped responding", retry=RETRY_AFTER_FIX, unit="ace0")
    assert r.obj._latch_fault(first) is True
    from openace.interfaces.faults import MOTION_UNRESOLVED, RETRY_AFTER_RECOVERY
    assert r.obj._latch_fault(OpenACEFault(MOTION_UNRESOLVED, "a stop was never confirmed",
                                           retry=RETRY_AFTER_RECOVERY, unit="ace0")) is False
    held = r.obj._pending_fault["fault"]
    assert "stopped responding" in held.reason, "the cause was replaced by a consequence"
    assert held.retry == RETRY_AFTER_RECOVERY, "the stricter recovery obligation was lost"


def test_a_fault_on_a_slot_the_print_is_not_using_does_not_pause_it(rig, tmp_path):
    """The standing rule is that an inactive slot changing stays silent. A motion fault on a spool no
    head is loaded from, and no operation has reserved, must not stop a job printing from another slot.
    A LOST LINK is deliberately different: once the unit stops answering, nothing about the slot being
    printed from can be established either."""
    r = rig()
    r.setup_map()
    vendor_printer(r, tmp_path)
    from openace.interfaces.types import EventKind

    class Ev:
        def __init__(self, kind, source, data):
            self.kind, self.source, self.data = kind, source, data

    r.run("T0")                                   # establish a real load to contrast against
    loaded = r.obj.store.loaded.all()
    used = next((l.destination for l in loaded.values() if l.destination is not None), None)
    assert used is not None, "T0 should have left a loaded head"
    idle_slot = next(s for s in range(4) if s != used.slot)

    assert r.obj._fault_concerns_print(Ev(EventKind.MOTION_FAULT, used.unit, {"slot": used.slot})) is True
    assert r.obj._fault_concerns_print(Ev(EventKind.MOTION_FAULT, used.unit, {"slot": idle_slot})) is False
    # a lost link is unit-wide by design
    assert r.obj._fault_concerns_print(Ev(EventKind.CONNECTION_LOST, used.unit, {})) is True
