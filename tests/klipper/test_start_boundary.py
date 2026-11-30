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
    """klippy/extras/pause_resume.py as it runs on the ZR-Ultra (read 2026-09-25). The native suspend,
    `send_pause_command`, only stops the reader and sets `pause_command_sent`; it never sets
    `is_paused` -- only PAUSE does, and PAUSE is a no-op while `is_paused` is set. The earlier fake set
    `is_paused` from the suspend, which hid the latch-to-checkpoint transition (Codex, 2026-09-25)."""
    def __init__(self, printer):
        self.printer = printer
        self.is_paused = False
        self.pause_command_sent = False
        self.suspended = False           # the reader stopped (virtual_sdcard do_pause)
        self.pauses = 0

    def send_pause_command(self):
        if not self.pause_command_sent:
            self.suspended = True
            self.pause_command_sent = True
            self.printer.lookup_object("virtual_sdcard").do_pause()

    def cmd_PAUSE(self, gcmd):
        if self.is_paused:
            gcmd.respond_info("Print already paused")
            return
        self.send_pause_command()
        self.printer.lookup_object("gcode").run_script_from_command("SAVE_GCODE_STATE NAME=PAUSE_STATE")
        self.is_paused = True
        self.pauses += 1
        self.printer.lookup_object("print_stats").note_pause()

    def cmd_RESUME(self, gcmd):
        if not self.is_paused:
            gcmd.respond_info("Print is not paused, resume aborted")
            return
        self.printer.lookup_object("gcode").run_script_from_command("RESTORE_GCODE_STATE NAME=PAUSE_STATE MOVE=1")
        self.suspended = False
        self.pause_command_sent = False
        self.is_paused = False
        self.printer.lookup_object("virtual_sdcard").do_resume()
        self.printer.lookup_object("print_stats").note_start()

    def cmd_CLEAR_PAUSE(self, gcmd):
        self.is_paused = self.pause_command_sent = False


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
        return r.obj.resume_transaction.run(g, vendor_resume)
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
    # 2026-09-24: a tool IS the route. Defining T5 is all it takes to say slot 2 reaches h1; T2 (h1 by
    # hand) stays alongside it, since one head may offer both kinds of source.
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

    # The adapter object is cached per process, so this mutation leaks into every later test unless it
    # is put back. It did, and it quietly made an unrelated test order-dependent.
    original = r.obj.adapter.VENDOR_START_MACROS
    r.obj.adapter.VENDOR_START_MACROS = ("START_PRINT", "START_OUTER", "START_INNER")
    try:
        r.obj._install_start_macro_boundaries()
        r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % name)
        r.device.remove(0)                                      # the failure arrives AFTER submission
        assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is False)
        try:
            r.run("START_OUTER")
        except FakeCommandError:
            pass
        assert "outer_begin" in events
        assert "outer_continued" not in events, "the inner boundary swallowed the interruption"
        assert not extrusions(r), "the outer macro purged after a refused selection"
    finally:
        r.obj.adapter.VENDOR_START_MACROS = original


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
    # T0 is already in h0, so the start macro's selection moves nothing. Otherwise a real load through
    # the emulated ACE runs here, and its assist handshake occasionally times out under load -- a
    # pause this test would misread as the stale fault being applied (flaky, traced 2026-09-25).
    from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
    from openace.model.topology import Destination
    r.obj.store.loaded.set("h0", HeadLoad.loaded(Destination("h0", "ace0", 0),
                                                 r.obj.store.identities.get("ace0:0", FilamentIdentity()),
                                                 Evidence.TOOLHEAD_SENSOR))
    r.printer.lookup_object("filament_switch_sensor filament0").set(True)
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


def test_a_pause_at_start_boundary_entry_still_replays_the_macro(rig, tmp_path):
    """Codex's final pass: at boundary ENTRY the macro's own in_script is still false, so the decision
    is a plain pause rather than an unwind -- and the macro has not run. Without a replay record RESUME
    carries on past the skipped SD line and start-up never happens at all."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "the ACE stopped responding",
                                    retry=RETRY_AFTER_FIX, unit="ace0"))
    vsd = r.printer.lookup_object("virtual_sdcard")
    try:
        vsd.run_sd_line(r.printer.lookup_object("gcode"), START_LINE)
    except FakeCommandError:
        pass
    assert "start_macro" not in [e[0] if isinstance(e, tuple) else e for e in events], \
        "the start macro body ran despite a latched fault"
    record = r.obj._interrupted_start
    assert record is not None, "nothing was recorded, so RESUME would skip start-up entirely"
    assert record["macro"] == "START_PRINT"
    assert record["retry"] == RETRY_AFTER_FIX, "the retry policy was not carried into the record"


def test_an_in_flight_destination_counts_as_concerning_the_print(rig, tmp_path):
    """Codex: `reservations.all()` maps resource key to op id, not objects, so reading .unit/.slot off
    its values matched nothing and a destination the operation in flight was using looked unrelated."""
    r = rig()
    r.setup_map()
    vendor_printer(r, tmp_path)
    from openace.interfaces.types import EventKind

    class Ev:
        def __init__(self, kind, source, data):
            self.kind, self.source, self.data = kind, source, data

    idle = ("ace0", 3)
    assert r.obj._fault_concerns_print(Ev(EventKind.MOTION_FAULT, idle[0], {"slot": idle[1]})) is False
    r.obj.coordinator.operation_manager.track_slot("op-1", idle[0], idle[1])
    assert r.obj._operation_sources() == {idle}
    assert r.obj._fault_concerns_print(Ev(EventKind.MOTION_FAULT, idle[0], {"slot": idle[1]})) is True
    assert r.obj._fault_concerns_print(Ev(EventKind.CONNECTION_LOST, idle[0], {})) is True


def test_escalation_replaces_the_weaker_recovery_instruction(rig, tmp_path):
    """Codex: a connection-loss 'reconnect, then RESUME' survived escalation to unresolved motion,
    and also suppressed describe()'s stricter default, so the operator was told to do the lesser thing."""
    r = rig()
    r.setup_map()
    vendor_printer(r, tmp_path)
    from openace.interfaces.faults import MOTION_UNRESOLVED, RETRY_AFTER_RECOVERY
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "the ACE stopped responding",
                                    retry=RETRY_AFTER_FIX, unit="ace0",
                                    recovery="Reconnect the unit, then RESUME"))
    r.obj._latch_fault(OpenACEFault(MOTION_UNRESOLVED, "a stop was never confirmed",
                                    retry=RETRY_AFTER_RECOVERY, unit="ace0"))
    held = r.obj._pending_fault["fault"]
    assert "Reconnect" not in held.describe(), "the weaker instruction survived escalation"
    # The stricter default is still what is said, in the owner's words (2026-11-28): Resume runs the
    # recovery, so the person is told to press Resume, not to type a command first.
    assert "Press Resume" in held.describe() and "checks the unit" in held.describe(), "the stricter default was suppressed"


def test_a_latched_fault_is_consumed_at_a_yielding_wait_not_only_at_a_tool_change(rig, tmp_path):
    """Live 2026-09-23: the vendor start macro waits for its probe temperature with TEMPERATURE_WAIT,
    which openACE did not own, so a latched fault survived a full home and bed mesh before the tool
    change finally consumed it. Nothing unsafe happened, but the machine did three and a half minutes
    of work it did not need to. The wait is a yield, so it is a checkpoint."""
    r = rig()
    r.setup_map()
    vendor_printer(r, tmp_path)
    gcode = r.printer.lookup_object("gcode")
    waited = []
    gcode.register_command("TEMPERATURE_WAIT", None)
    gcode.register_command("TEMPERATURE_WAIT", lambda g: waited.append(True))
    r.obj.heater.install()

    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "the ACE stopped responding",
                                    retry=RETRY_AFTER_FIX, unit="ace0"))
    vsd = r.printer.lookup_object("virtual_sdcard")
    try:
        vsd.run_sd_line(gcode, "TEMPERATURE_WAIT SENSOR=extruder MINIMUM=137")
    except FakeCommandError:
        pass
    assert waited == [], "the wait ran despite a fault latched before it"
    assert r.obj._pending_fault is None, "the wait did not consume the latch"


def test_pause_is_not_called_recursively(rig, tmp_path):
    """Live 2026-09-23: a latched fault suspended the stream, then the refusal that consumed it ran
    PAUSE while the vendor's PAUSE was already executing. Klipper's re-entry guard rejected it, so the
    vendor park never finished."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    pause_macro = r.printer.lookup_object("gcode_macro PAUSE")
    pause_macro.in_script = True                       # as it is while the vendor PAUSE runs
    before = len([e for e in events if e == "vendor_pause"])
    r.obj._verified_pause(r.printer.lookup_object("gcode").create_gcode_command("PAUSE", "PAUSE", {}))
    after = len([e for e in events if e == "vendor_pause"])
    assert after == before, "PAUSE was invoked while it was already running"
    assert pr.is_paused, "the native pause did not take, so nothing held the print"


def test_an_operator_checkpoint_does_not_lose_the_fault_it_cannot_record(rig, tmp_path):
    """Codex: `_checkpoint` cleared the latch before refusing. Typed at the console the refusal RAISES,
    so no resumable record is made -- and the latch was simply gone, leaving a print that would sail on."""
    r = rig()
    r.setup_map()
    vendor_printer(r, tmp_path)
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "the ACE stopped responding",
                                    retry=RETRY_AFTER_FIX, unit="ace0"))
    assert r.obj._pending_fault is not None
    try:
        r.run("OPENACE_CHECKPOINT")            # operator origin: this raises
    except FakeCommandError:
        pass
    assert r.obj._pending_fault is not None, "an operator checkpoint consumed the fault and lost it"


def test_a_checkpoint_inside_the_pause_macro_lets_the_park_finish(rig, tmp_path):
    """Codex: if a checkpoint fires while the vendor PAUSE is running, unwinding abandons the park and
    leaves the head over the print. The pause already holds the stream, so the latch waits for RESUME."""
    r = rig()
    r.setup_map()
    vendor_printer(r, tmp_path)
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "the ACE stopped responding",
                                    retry=RETRY_AFTER_FIX, unit="ace0"))
    r.printer.lookup_object("gcode_macro PAUSE").in_script = True
    gcmd = r.printer.lookup_object("gcode").create_gcode_command("M109", "M109 S220", {})
    assert r.obj._checkpoint(gcmd) is False, "the checkpoint acted while the park was in flight"
    assert r.obj._pending_fault is not None, "the latch was dropped instead of kept for RESUME"


def _undeclared_macro(r, events, name="MY_CHANGE", body="T0\nG1 X5 E1 F600"):
    """A macro nobody declared, of the kind a slicer profile or a user adds: it selects a tool and then
    does something that must not happen if the selection failed."""
    gcode = r.printer.lookup_object("gcode")
    macro = FakeGCodeMacro(name)
    def run(g):
        events.append("%s_begin" % name)
        gcode.run_script_from_command(body)
        events.append("%s_done" % name)
    macro.on_call = run
    r.printer.add_object("gcode_macro %s" % name, macro)
    gcode.register_command(name, macro.cmd)
    configfile = r.printer.lookup_object("configfile", None)
    settings = getattr(configfile, "status_settings", None)
    if not isinstance(settings, dict):
        settings = {}
        configfile.status_settings = settings
    settings["gcode_macro %s" % name.lower()] = {"gcode": body}
    r.obj._install_guard_boundaries()
    return macro


def test_a_fault_inside_an_undeclared_macro_pauses_the_print_and_resume_retries_the_selection(rig, tmp_path):
    """Owner, 2026-11-28: every reasonably addressable way a print can be lost. A selection refused
    inside a macro the target never declared used to pause and then unwind with nothing to catch it,
    so the print ended. Now every macro that can reach an openACE command is guarded: the print
    pauses, the rest of that macro is abandoned, and RESUME retries the selection before the file
    continues."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode, vsd = r.printer.lookup_object("gcode"), r.printer.lookup_object("virtual_sdcard")
    _undeclared_macro(r, events)
    assert "MY_CHANGE" in r.obj._guarded_macros and "START_PRINT" not in r.obj._guarded_macros
    assert "RESUME" not in r.obj._guarded_macros and "PAUSE" not in r.obj._guarded_macros
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    r.device.remove(0)
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is False)
    vsd.run_sd_line(gcode, "MY_CHANGE")                           # from the file: no error reaches the stream
    assert "MY_CHANGE_begin" in events and "MY_CHANGE_done" not in events
    assert extrusions(r) == []                                    # the macro's remainder did not run
    assert pr.is_paused and r.printer.lookup_object("print_stats").state == "paused"
    record = r.obj._interrupted_start
    assert record["macro"] == "T0" and record["tool"] == 0        # the selection is what RESUME retries
    assert any("MY_CHANGE was interrupted" in m and "T0 is retried" in m for m in gcode.responses)
    r.run("RESUME")                                               # cause still there: stays paused
    assert pr.is_paused and "vendor_resume" not in events
    r.device.insert(0, material="PLA")
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is True)
    r.run("RESUME")
    assert events[-1] == "vendor_resume" and not pr.is_paused
    assert r.obj._interrupted_start is None
    assert r.obj.store.loaded.get("h0").state == "loaded"
    assert extrusions(r) == []                                    # the abandoned remainder is never replayed


def test_a_person_running_a_guarded_macro_gets_an_ordinary_error_and_no_pause(rig, tmp_path):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    _undeclared_macro(r, events)
    r.device.remove(0)
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is False)
    with pytest.raises(FakeCommandError):
        r.run("MY_CHANGE")                                        # typed, no print: an error, nothing paused
    assert not pr.is_paused and r.obj._interrupted_start is None


def test_the_replay_of_a_start_macro_says_it_is_a_replay_and_a_macro_error_keeps_the_print_paused(rig, tmp_path):
    """The macro's owner decides what a re-run may skip (WM+ skips homing and a mesh still loaded);
    openACE only adds OPENACE_REPLAY=1. If the macro refuses the re-run, the print stays paused with
    the replay still owed, so the next RESUME tries again."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode = r.printer.lookup_object("gcode")
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    r.device.remove(0)
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is False)
    r.run(START_LINE)
    first = [e for e in events if isinstance(e, tuple) and e[0] == "start_macro"]
    assert len(first) == 1 and "OPENACE_REPLAY" not in first[0][1]
    r.device.insert(0, material="PLA")
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is True)
    start = r.printer.lookup_object("gcode_macro START_PRINT")
    body = start.on_call
    def refusing(g):
        events.append(("start_macro", dict(g.get_command_parameters()), pr.is_paused))
        raise FakeCommandError("Startup stopped during the purge line. Clear the purge line, then press Resume.")
    start.on_call = refusing
    seen = list(gcode.responses)
    try:
        r.run("RESUME")
    except FakeCommandError as exc:
        seen.append(str(exc))                                     # an error to the Resume caller is fine too
    seen += gcode.responses
    assert any("Clear the purge line" in m for m in seen)         # the person is told why, in the macro's words
    assert pr.is_paused and r.obj._interrupted_start is not None and "vendor_resume" not in events
    start.on_call = body
    r.run("RESUME")
    replays = [e for e in events if isinstance(e, tuple) and e[0] == "start_macro"]
    assert [e[1].get("OPENACE_REPLAY") for e in replays] == [None, "1", "1"]
    assert events[-1] == "vendor_resume" and not pr.is_paused and r.obj._interrupted_start is None


def test_an_accepted_resume_is_published_as_filament_then_printer_then_nothing(rig, tmp_path):
    """Owner, 2026-11-28: after Resume was pressed the screen showed 'paused' with Resume enabled for
    35 s. openace_ui.job.resuming says where the accepted RESUME is."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode, vsd = r.printer.lookup_object("gcode"), r.printer.lookup_object("virtual_sdcard")
    _undeclared_macro(r, events)
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    r.device.remove(0)
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is False)
    vsd.run_sd_line(gcode, "MY_CHANGE")
    assert pr.is_paused
    seen = []
    tx = r.obj.resume_transaction
    original = tx._stage
    tx._stage = lambda stage: (seen.append(stage), original(stage))[1]
    r.run("RESUME")                                               # cause still there: the resume fails
    assert seen == ["filament", None] and tx.stage is None
    r.device.insert(0, material="PLA")
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is True)
    del seen[:]
    r.run("RESUME")
    assert seen == ["filament", "printer", None] and not pr.is_paused


def _fail_slot0(r):
    r.device.remove(0)
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is False)


def test_a_lower_case_macro_name_is_guarded_like_any_other(rig, tmp_path):
    """Independent review, 2026-11-28: the running-macro set kept config case, the guarded set was
    upper-case, so [gcode_macro my_change] was treated as unprotected and the print ended."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode, vsd = r.printer.lookup_object("gcode"), r.printer.lookup_object("virtual_sdcard")
    macro = FakeGCodeMacro("my_change")
    macro.on_call = lambda g: gcode.run_script_from_command("T0\nG1 X5 E1 F600")
    r.printer.add_object("gcode_macro my_change", macro)
    gcode.register_command("MY_CHANGE", macro.cmd)
    settings = r.printer.lookup_object("configfile").status_settings if isinstance(
        getattr(r.printer.lookup_object("configfile"), "status_settings", None), dict) else {}
    r.printer.lookup_object("configfile").status_settings = settings
    settings["gcode_macro my_change"] = {"gcode": "T0\nG1 X5 E1 F600"}
    r.obj._install_guard_boundaries()
    assert "MY_CHANGE" in r.obj._guarded_macros
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    _fail_slot0(r)
    vsd.run_sd_line(gcode, "MY_CHANGE")                           # no error reaches the stream
    assert pr.is_paused and r.obj._interrupted_start["macro"] == "T0" and extrusions(r) == []


def test_a_guard_records_the_selection_when_the_macro_used_another_way_to_select(rig, tmp_path):
    """OPENACE_SELECT TOOL=0 inside a guarded macro: RESUME has no way to redo 'OPENACE_SELECT', so
    the record must be the selection itself, or every RESUME would refuse."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode, vsd = r.printer.lookup_object("gcode"), r.printer.lookup_object("virtual_sdcard")
    _undeclared_macro(r, events, body="OPENACE_SELECT TOOL=0\nG1 X5 E1 F600")
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    _fail_slot0(r)
    vsd.run_sd_line(gcode, "MY_CHANGE")
    assert pr.is_paused and r.obj._interrupted_start["macro"] == "T0"
    r.device.insert(0, material="PLA")
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is True)
    r.run("RESUME")
    assert not pr.is_paused and r.obj._interrupted_start is None and extrusions(r) == []


def test_a_guard_under_a_macro_with_no_boundary_does_not_let_that_macro_continue(rig, tmp_path):
    """A guarded macro called from a macro that has no boundary of its own (a helper openACE itself
    invoked, a macro defined after start-up): returning normally would let the outer macro's remaining
    lines run after a failed swap. The unwind must carry on up."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode, vsd = r.printer.lookup_object("gcode"), r.printer.lookup_object("virtual_sdcard")
    _undeclared_macro(r, events, name="INNER_CHANGE")
    outer = FakeGCodeMacro("OUTER_UNGUARDED")
    def outer_body(g):
        gcode.run_script_from_command("INNER_CHANGE")
        events.append("outer_continued")
        gcode.run_script_from_command("G1 X9 E2 F600")
    outer.on_call = outer_body
    r.printer.add_object("gcode_macro OUTER_UNGUARDED", outer)   # not in configfile: never guarded
    gcode.register_command("OUTER_UNGUARDED", outer.cmd)
    assert "OUTER_UNGUARDED" not in r.obj._guarded_macros
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    _fail_slot0(r)
    try:
        vsd.run_sd_line(gcode, "OUTER_UNGUARDED")
    except FakeCommandError:
        pass
    assert "outer_continued" not in events and extrusions(r) == []


def test_a_person_running_a_guarded_macro_during_a_print_does_not_arm_the_guard(rig, tmp_path):
    """The boundary acts for commands from the print file. Typed by a person while a print is active,
    a failed swap inside a guarded macro takes the ordinary path (as it did before guards existed),
    not an abandon-and-replay record made on the file's behalf."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    _undeclared_macro(r, events)
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    _fail_slot0(r)
    try:
        r.run("MY_CHANGE")                                        # typed: not from the file
    except FakeCommandError:
        pass
    assert not any("MY_CHANGE was interrupted" in m for m in r.printer.lookup_object("gcode").responses)


def test_the_replay_flag_goes_before_a_trailing_comment_and_a_redefined_heat_command_is_not_guarded(rig, tmp_path):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode = r.printer.lookup_object("gcode")
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    _fail_slot0(r)
    r.run(START_LINE)
    r.obj._interrupted_start["raw"] = "EXTRUDER=220 BED=55 INITIAL_TOOL=0 ; start of print"
    r.device.insert(0, material="PLA")
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[0].present is True)
    r.run("RESUME")
    replay = [e for e in events if isinstance(e, tuple) and e[0] == "start_macro"][-1][1]
    assert replay.get("OPENACE_REPLAY") == "1" and replay.get("INITIAL_TOOL") == "0"
    settings = r.printer.lookup_object("configfile").status_settings if isinstance(
        getattr(r.printer.lookup_object("configfile"), "status_settings", None), dict) else {}
    r.printer.lookup_object("configfile").status_settings = settings
    settings["gcode_macro m104"] = {"gcode": "M104.1 {rawparams}\nT0"}
    r.obj._install_guard_boundaries()
    assert "M104" not in r.obj._guarded_macros


def test_a_swap_stopped_by_the_operator_pauses_without_fault_wording(rig, tmp_path):
    """Owner on hardware, 2026-11-28: Stop pressed during a swap printed rollback-assist errors and
    "selecting T2 failed at unload ... fix the cause". A stop is not a failure."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode = r.printer.lookup_object("gcode")
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,0]]"' % path)
    from openace.model.topology import Destination
    d = Destination("h0", "ace0", 0)
    before = len(gcode.responses)
    cmd = gcode.create_gcode_command("T0", "T0", {})
    assert r.obj._pause_print_after_failure(cmd, 0, d, "stopped",
                                            "The filament change was stopped. Press Resume to continue the print.",
                                            operator_stop=True) is True
    said = gcode.responses[before:]
    assert pr.is_paused
    assert any("stopped while loading A1 into Head 1; the print is paused" in m for m in said), said[-5:]
    assert not any(m.startswith("!!") or "failed" in m or "fix the cause" in m for m in said)
    paused = r.obj.coordinator.paused
    assert paused["stage"] == "stopped" and "was stopped" in paused["reason"]


def test_any_requested_abort_of_a_running_operation_marks_it_stopped_and_the_next_operation_starts_clean(rig, tmp_path):
    """WM+ review, 2026-11-28: the screen's print Stop calls the unscoped abort, not the one that takes
    an operation id, and CANCEL_PRINT does too. Both are requests, so both read as a stop."""
    r = rig()
    r.setup_map()
    r.obj.operation = "select T0"
    r.obj.abort_operation("stop from the screen")
    assert r.obj.__dict__.get("_stopped_by_operator") is True
    r.obj.operation = None
    r.obj.__dict__.pop("_stopped_by_operator", None)
    r.obj.abort_operation("nothing is running")
    assert not r.obj.__dict__.get("_stopped_by_operator")          # no operation: nothing to mark
    r.obj._stopped_by_operator = True                              # left over from an earlier stop
    r.run("OPENACE_SELECT TOOL=0")                                 # a new operation starts clean
    assert not r.obj.__dict__.get("_stopped_by_operator")
