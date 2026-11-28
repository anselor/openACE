"""Track 2 transaction regressions, using the composed extra and emulated ACE.

Selection is stubbed only where the property under test is transaction ordering, not filament
motion. Physical selection/replay coverage stays in test_start_boundary and test_full_extra.
"""
from types import SimpleNamespace

import pytest

from openace.interfaces.faults import OpenACEFault, UNIT_COMMUNICATION, RETRY_AFTER_FIX
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_start_boundary import vendor_printer


def paused_job(rig, tmp_path, validate_tool=False):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.obj._current_tool = 0
    gcode = r.printer.lookup_object("gcode")
    gcmd = gcode.create_gcode_command("PAUSE", "PAUSE", {})
    assert r.obj._verified_pause(gcmd, native_first=True)
    r.obj.coordinator.recover = lambda head=None: SimpleNamespace(ok=True, applied=[], questions=[])
    r.obj.routing.select = lambda tool, destination: SimpleNamespace(ok=True, stage="done", reason="")
    if not validate_tool:
        # Ordering tests isolate the final-evidence port. Dedicated validation tests below and
        # the real START_PRINT integration tests exercise the production port without this stub.
        r.obj.coordinator.resume_destination_problems = lambda destination, check_thermal=True: []
    return r, pr, events


def test_resolved_latch_allows_resume_and_continuation(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "link interruption",
                                  retry=RETRY_AFTER_FIX, unit="ace0"))
    r.run("RESUME")
    assert "vendor_resume" in events
    assert not pr.is_paused
    assert r.obj._pending_fault is None


def test_vendor_resume_failure_preserves_required_tool_and_pause(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    r.obj.coordinator.record_pause(1, r.obj.store.default_map.get(1), "feed", "original failure")
    gcode = r.printer.lookup_object("gcode")
    gcode.register_command("RESUME", None)
    def failing_vendor(gcmd):
        raise FakeCommandError("vendor resume failed")
    gcode.register_command("RESUME", failing_vendor)
    r.obj._install_lifecycle_hooks()
    try:
        r.run("RESUME")
    except FakeCommandError:
        pass
    assert pr.is_paused
    pause = r.obj.coordinator.paused
    assert pause is not None and pause["tool"] == 1


def test_resume_while_printing_does_not_select_or_handoff(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    pr.is_paused = pr.suspended = pr.pause_command_sent = False
    r.printer.lookup_object("print_stats").note_start()
    calls = []
    r.obj.routing.select = lambda *args: calls.append(args) or SimpleNamespace(ok=True, stage="done", reason="")
    r.run("RESUME")
    assert calls == []
    assert "vendor_resume" not in events


def test_new_fault_during_recovery_blocks_vendor_resume(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    def recover(head=None):
        r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "new interruption during recovery",
                                      retry=RETRY_AFTER_FIX, unit="ace0"))
        return SimpleNamespace(ok=True, applied=[], questions=[])
    r.obj.coordinator.recover = recover
    r.run("RESUME")
    assert "vendor_resume" not in events
    assert pr.is_paused
    assert r.obj._pending_fault is not None
    r.obj.coordinator.recover = lambda head=None: SimpleNamespace(ok=True, applied=[], questions=[])
    r.run("RESUME")
    assert events.count("vendor_resume") == 1
    assert not pr.is_paused
    assert r.obj._pending_fault is None


def test_duplicate_resume_during_recovery_does_not_open_another_transaction(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    calls = []
    def recover(head=None):
        calls.append(head)
        r.run("RESUME")  # simulate another callback while recovery yields
        return SimpleNamespace(ok=True, applied=[], questions=[])
    r.obj.coordinator.recover = recover
    r.run("RESUME")
    assert calls == ["h0"]
    assert events.count("vendor_resume") == 1
    assert not pr.is_paused


def test_another_fault_merged_into_the_latch_during_recovery_is_not_acknowledged(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "first interruption", unit="ace0"))
    first = r.obj._pending_fault
    def recover(head=None):
        r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "second interruption", unit="ace0"))
        return SimpleNamespace(ok=True, applied=[], questions=[])
    r.obj.coordinator.recover = recover
    r.run("RESUME")
    assert r.obj._pending_fault is first
    assert "vendor_resume" not in events
    assert pr.is_paused


def test_clear_pause_retains_the_tool_required_by_the_print(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    d = r.obj.store.default_map.get(1)
    gcode = r.printer.lookup_object("gcode")
    gcmd = gcode.create_gcode_command("T1", "T1", {})
    assert r.obj._pause_print_after_failure(gcmd, 1, d, "feed", "could not arrive")
    r.run("OPENACE_RECOVER CLEAR_PAUSE=1")
    calls = []
    r.obj.routing.select = lambda tool, destination: calls.append(tool) or SimpleNamespace(
        ok=True, stage="done", reason="")
    r.run("RESUME")
    assert calls == [1]
    assert events.count("vendor_resume") == 1


def test_failed_unload_during_pause_does_not_replace_the_required_tool(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    d = r.obj.store.default_map.get(1)
    gcmd = r.printer.lookup_object("gcode").create_gcode_command("T1", "T1", {})
    assert r.obj._pause_print_after_failure(gcmd, 1, d, "feed", "could not arrive")
    r.obj.coordinator.record_pause(None, d, "unload", "partial withdrawal")
    calls = []
    r.obj.routing.select = lambda tool, destination: calls.append(tool) or SimpleNamespace(
        ok=True, stage="done", reason="")
    r.run("RESUME")
    assert calls == [1]
    assert events.count("vendor_resume") == 1


def test_consumed_file_tool_command_is_replayed_once_then_the_file_continues(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    gcode = r.printer.lookup_object("gcode")
    sd = r.printer.lookup_object("virtual_sdcard")
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "replugged link", unit="ace0"))
    sd.run_sd_line(gcode, "T0")
    assert r.obj._interrupted_start["macro"] == "T0"
    calls = []
    r.obj.routing.select = lambda tool, destination: calls.append(tool) or SimpleNamespace(
        ok=True, stage="done", reason="")
    r.run("RESUME")
    assert calls == [0]
    assert events.count("vendor_resume") == 1
    assert not pr.is_paused
    sd.run_sd_line(gcode, "G1 X1 Y1")
    assert r.printer.lookup_object("gcode_move").log[-1] == "G1 X1 Y1"


def test_same_text_error_written_during_handoff_is_not_cleared(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    r.obj.last_error = "a repeated storage warning"
    def vendor(gcmd):
        r.obj.last_error = "a repeated storage warning"
        pr.cmd_RESUME(gcmd)
    gcmd = r.printer.lookup_object("gcode").create_gcode_command("RESUME", "RESUME", {})
    r.obj.resume_transaction.run(gcmd, vendor)
    assert r.obj.last_error == "a repeated storage warning"
    assert not pr.is_paused


def test_successful_resume_does_not_acknowledge_an_unrelated_storage_warning(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    r.obj.last_error = "loaded state could not be saved"
    r.run("RESUME")
    assert events.count("vendor_resume") == 1
    assert r.obj.last_error == "loaded state could not be saved"


def test_disconnected_unmapped_unit_does_not_block_resume(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    driver = SimpleNamespace(snapshot=lambda: SimpleNamespace(connected=False),
                             stop_obligations=lambda: ())
    monkeypatch.setitem(r.obj.units, "unused", SimpleNamespace(driver=driver, _auto_reopen_pending=False))
    reconnects = []
    r.obj._reconnect_units = lambda *args: reconnects.append(args)
    r.run("RESUME")
    assert reconnects == []
    assert events.count("vendor_resume") == 1


def test_unacknowledged_native_pause_escalates_without_another_gcode_command(rig, tmp_path, monkeypatch):
    from tests.klipper.test_loaded_persistence import _KlipperVSD, _KlipperPauseResume
    r, pr, events = paused_job(rig, tmp_path)
    sd = _KlipperVSD()
    native = _KlipperPauseResume(sd)
    requests, shutdowns = [], []
    native.send_pause_command = lambda: requests.append(True)
    monkeypatch.setitem(r.printer.objects, "virtual_sdcard", sd)
    monkeypatch.setitem(r.printer.objects, "pause_resume", native)
    monkeypatch.setattr(r.printer, "invoke_shutdown", lambda reason: shutdowns.append(reason))
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "link failed", unit="ace0"))
    assert requests == [True] and shutdowns == []
    r.printer.get_reactor().advance(0.01)
    assert requests == [True, True]
    assert len(shutdowns) == 1 and "suspension failed" in shutdowns[0]


def test_overlapping_fault_pauses_do_not_park_or_save_coordinates_again(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    before = events.count("vendor_pause")
    d = r.obj.store.default_map.get(1)
    gcmd = r.printer.lookup_object("gcode").create_gcode_command("T1", "T1", {})
    assert r.obj._pause_print_after_failure(gcmd, 1, d, "feed", "first failure")
    r.obj._pause_print_for_fault("another failure")
    assert events.count("vendor_pause") == before


def test_one_pause_record_owns_latch_replay_and_json_status(rig, tmp_path):
    import json
    r, pr, events = paused_job(rig, tmp_path)
    fault = OpenACEFault(UNIT_COMMUNICATION, "USB disconnected", unit="ace0")
    r.obj._latch_fault(fault)
    sd = r.printer.lookup_object("virtual_sdcard")
    sd.run_sd_line(r.printer.lookup_object("gcode"), "T1")
    status = r.obj.get_status(0)["recovery"]
    json.dumps(status)
    assert status["required_tool"] == 1
    assert status["replay"]["command"] == "T1"
    assert status["faults"][0]["category"] == UNIT_COMMUNICATION
    assert "_pending_fault" not in r.obj.__dict__
    assert "_interrupted_start" not in r.obj.__dict__
    assert "_fault_pause" not in r.obj.__dict__


def test_successful_selection_return_without_a_loaded_head_cannot_resume(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path, validate_tool=True)
    r.run("RESUME")
    assert "vendor_resume" not in events
    assert pr.is_paused
    assert r.obj.get_status(0)["recovery"] is not None


def test_successful_heater_replay_still_requires_the_prints_tool(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path, validate_tool=True)
    r.obj._interrupted_start = {"macro": "M104", "raw": "S210 T0", "tool": 0,
                                "job": r.obj._job_identity(), "reason": "heat was interrupted"}
    r.run("RESUME")
    assert "vendor_resume" not in events
    assert pr.is_paused
    assert r.obj._interrupted_start["replayed"]


def test_vendor_resume_that_moves_then_raises_is_suspended_with_original_coordinates(rig, tmp_path):
    from copy import deepcopy
    r, pr, events = paused_job(rig, tmp_path)
    gcode = r.printer.lookup_object("gcode")
    move = r.printer.lookup_object("gcode_move")
    saved = deepcopy(move.saved_states)
    def vendor(gcmd):
        pr.cmd_RESUME(gcmd)
        gcode.run_script_from_command("G1 X30")
        raise RuntimeError("vendor handoff interrupted after a move")
    gcmd = gcode.create_gcode_command("RESUME", "RESUME", {})
    try:
        r.obj.resume_transaction.run(gcmd, vendor)
    except RuntimeError:
        pass
    assert pr.is_paused
    assert r.printer.lookup_object("virtual_sdcard").must_pause_work
    assert move.saved_states == saved
    assert r.obj.get_status(0)["recovery"] is not None
    assert r.obj.coordinator.operation_statuses(), "unknown printer motion needs a recovery hold"


def test_fault_during_handoff_preparation_never_calls_vendor(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    def prepare(gcmd):
        r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "fault during target preparation", unit="ace0"))
        return True
    r.obj._resume_prepare_handoff = prepare
    r.run("RESUME")
    assert "vendor_resume" not in events
    assert pr.is_paused
    assert r.obj.resume_transaction.pending.latch is not None


@pytest.mark.parametrize("mutation", ["fault", "new_job", "cleared_job"])
def test_final_validation_cannot_acknowledge_changed_transaction(rig, tmp_path, mutation):
    from openace.binding.resume import PauseRecord
    r, pr, events = paused_job(rig, tmp_path)
    calls = []
    replacement = []
    def validate(gcmd):
        calls.append(True)
        if len(calls) == 2:
            if mutation == "fault":
                r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "fault during final validation", unit="ace0"))
            elif mutation == "new_job":
                r.obj._job_generation += 1
                record = PauseRecord(r.obj._job_generation, 1, None, None, None, 0, 0)
                r.obj.resume_transaction.pending = record
                replacement.append(record)
            else:
                r.obj.job_active = False
                r.obj.resume_transaction.clear()
        return True
    r.obj._resume_validate_tool = validate
    r.run("RESUME")
    assert events.count("vendor_resume") == 1
    if mutation == "fault":
        assert r.obj.resume_transaction.pending is not None
        assert r.obj.resume_transaction.pending.latch is not None
        assert pr.is_paused
    elif mutation == "new_job":
        assert r.obj.resume_transaction.pending is replacement[0]
    else:
        assert r.obj.resume_transaction.pending is None


def test_unclassified_klipper_error_during_recovery_propagates(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    def recover(head=None):
        raise FakeCommandError("heater safety failure")
    r.obj.coordinator.recover = recover
    with pytest.raises(FakeCommandError, match="heater safety failure"):
        r.run("RESUME")
    assert "vendor_resume" not in events
    assert pr.is_paused
    assert r.obj.resume_transaction.pending is not None


def test_unclassified_klipper_error_during_plain_replay_propagates(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    record = {"macro": "M104", "raw": "S210 T0", "tool": 0,
              "job": r.obj._job_identity(), "reason": "heat was interrupted"}
    r.obj._interrupted_start = record
    gcode = r.printer.lookup_object("gcode")
    original = gcode.run_script_from_command
    def script(command):
        if command == "M104 S210 T0":
            raise FakeCommandError("heater safety failure")
        return original(command)
    monkeypatch.setattr(gcode, "run_script_from_command", script)
    with pytest.raises(FakeCommandError, match="heater safety failure"):
        r.run("RESUME")
    assert "vendor_resume" not in events
    assert pr.is_paused
    assert r.obj._interrupted_start is record


def test_recovery_heat_does_not_replace_saved_print_temperature(rig, tmp_path, monkeypatch):
    from tests.klipper.fake_klippy import FakeGCodeMacro
    r, pr, events = paused_job(rig, tmp_path)
    macro = FakeGCodeMacro("RESUME")
    macro.variables["resume_temperature0"] = 240.0
    r.printer.add_object("gcode_macro RESUME", macro)
    r.printer.lookup_object("extruder").get_heater().set_temp(210)
    commands = []
    monkeypatch.setattr(r.printer.lookup_object("gcode"), "run_script_from_command", commands.append)
    r.obj.printer_actions.prepare_resume_handoff("h0")
    assert macro.variables["resume_temperature0"] == 240.0
    assert commands == []


def test_completed_start_replay_and_refresh_are_not_repeated(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    r.obj._interrupted_start = {"macro": "START_PRINT", "raw": "INITIAL_TOOL=0 EXTRUDER=210",
                                "tool": 0, "job": r.obj._job_identity(),
                                "reason": "start interrupted", "replayed": True,
                                "refresh_done": True}
    refreshes = []
    r.obj.printer_actions.after_start_replay = lambda: refreshes.append(True)
    r.run("RESUME")
    assert refreshes == []
    assert "start_macro_done" not in events
    assert events.count("vendor_resume") == 1


def test_failed_resume_metadata_restore_survives_motion_recovery(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    calls = []
    native_restore = r.obj.printer_actions.restore_resume_state
    def restore(saved):
        if calls:  # fail containment restoration after the vendor has actually begun
            raise RuntimeError("saved coordinates unavailable")
        return native_restore(saved)
    monkeypatch.setattr(r.obj.printer_actions, "restore_resume_state", restore)
    def vendor(gcmd):
        calls.append(True)
        pr.cmd_RESUME(gcmd)
        raise RuntimeError("partial vendor handoff")
    gcmd = r.printer.lookup_object("gcode").create_gcode_command("RESUME", "RESUME", {})
    r.obj.resume_transaction.run(gcmd, vendor)
    record = r.obj.resume_transaction.pending
    assert pr.is_paused
    # Stop/motion recovery is successful but does not establish saved-coordinate integrity.
    r.obj.resume_transaction.run(gcmd, vendor)
    assert calls == [True]
    assert r.obj.resume_transaction.pending is record
    assert record.handoff_hold
    assert "resume_state_error" in r.obj.get_status(0)["recovery"]


def test_opaque_partial_vendor_handoff_is_not_extruded_again_after_recover(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    extruded = []
    def vendor(gcmd):
        extruded.append(10)
        pr.cmd_RESUME(gcmd)
        raise RuntimeError("interrupted after extrusion")
    gcmd = r.printer.lookup_object("gcode").create_gcode_command("RESUME", "RESUME", {})
    for _ in range(3):
        r.obj.resume_transaction.run(gcmd, vendor)
    assert extruded == [10]
    assert pr.is_paused
    assert r.obj.resume_transaction.pending is not None
    assert r.obj.get_status(0)["recovery"]["handoff"]["restartable"] is False


@pytest.mark.parametrize("map_command", ["DEFAULT=1", 'MAP="[[0,0]]"'])
def test_explicit_map_adopts_restart_replay_then_real_load_continues_file(rig, tmp_path, map_command):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.obj._mark_unestablished("printing")  # restart observation: no old map may be guessed
    sd = r.printer.lookup_object("virtual_sdcard")
    gcode = r.printer.lookup_object("gcode")
    sd.run_sd_line(gcode, "T0")
    before = r.obj.resume_transaction.pending
    assert before.replay["macro"] == "T0" and pr.is_paused
    generation = r.obj._job_generation
    r.run("OPENACE_JOB_MAP " + map_command)
    assert r.obj._job_generation > generation
    assert r.obj.resume_transaction.pending is before
    assert before.generation == r.obj._job_generation
    assert before.replay["job"] == r.obj._job_identity()
    r.run("RESUME")
    assert events.count("vendor_resume") == 1
    assert r.obj.store.loaded.get("h0").verified
    assert r.obj.get_status(0)["assist"]["h0"]["state"] == "enabled"
    assert not pr.is_paused
    sd.run_sd_line(gcode, "G1 X1 Y1")
    assert r.printer.lookup_object("gcode_move").log[-1] == "G1 X1 Y1"


def test_console_checkpoint_preserves_new_latch_when_completed_replay_exists(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    r.obj._interrupted_start = {"macro": "START_PRINT", "raw": "INITIAL_TOOL=0 EXTRUDER=210",
                                "tool": 0, "job": r.obj._job_identity(), "reason": "old fault",
                                "replayed": True, "refresh_done": True}
    replay = r.obj._interrupted_start
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "new unresolved link", unit="ace0"))
    latch = r.obj._pending_fault
    with pytest.raises(FakeCommandError, match="new unresolved link"):
        r.run("OPENACE_CHECKPOINT")
    assert r.obj._pending_fault is latch
    assert r.obj._interrupted_start is replay


def test_boundary_interruption_retains_fault_policy_and_initial_tool(rig, tmp_path):
    from openace.interfaces.faults import RETRY_NEVER
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    def start(gcmd):
        r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "operation cannot be restarted",
                                      unit="ace0", retry=RETRY_NEVER))
        r.printer.lookup_object("gcode").run_script_from_command("OPENACE_CHECKPOINT")
    r.printer.lookup_object("gcode_macro START_PRINT").on_call = start
    sd = r.printer.lookup_object("virtual_sdcard")
    sd.run_sd_line(r.printer.lookup_object("gcode"), "START_PRINT INITIAL_TOOL=0 EXTRUDER=210")
    record = r.obj._interrupted_start
    assert record["retry"] == RETRY_NEVER
    assert record["fault"].retry == RETRY_NEVER
    assert record["tool"] == 0
    r.run("RESUME")
    assert "vendor_resume" not in events
    assert pr.is_paused


@pytest.mark.parametrize("replacement", [True, False])
def test_recovery_cannot_mutate_replacement_record_or_select_after_job_clear(rig, tmp_path, replacement):
    from openace.binding.resume import PauseRecord
    r, pr, events = paused_job(rig, tmp_path)
    new_records, selections = [], []
    def recover(head=None):
        if replacement:
            r.obj._job_generation += 1
            record = PauseRecord(r.obj._job_generation, 1, None, None, None, 0, 0,
                                 handoff_hold=True)
            r.obj.resume_transaction.pending = record
            new_records.append(record)
        else:
            r.obj.job_active = False
            r.obj.resume_transaction.clear()
        return SimpleNamespace(ok=True, applied=[], questions=[])
    r.obj.coordinator.recover = recover
    r.obj._select = lambda *args, **kwargs: selections.append(True) or True
    r.run("RESUME")
    assert selections == []
    assert "vendor_resume" not in events
    if replacement:
        assert r.obj.resume_transaction.pending is new_records[0]
        assert new_records[0].handoff_hold


def test_recovery_report_does_not_resolve_fault_before_required_load_evidence(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path, validate_tool=True)
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "link interrupted", unit="ace0"))
    r.run("RESUME")
    assert "vendor_resume" not in events
    assert r.obj.resume_transaction.pending.faults
    assert not any(entry.resolved for entry in r.obj.resume_transaction.pending.faults)


def test_coordinator_pause_is_a_view_of_the_same_print_record(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    destination = r.obj.store.default_map.get(1)
    r.obj.coordinator.record_pause(1, destination, "feed", "arrived short")
    record = r.obj.resume_transaction.pending
    assert "paused" not in r.obj.coordinator.__dict__
    assert r.obj.coordinator.paused is record.admission_pause
    original = dict(record.pause)
    r.obj.coordinator.resume()
    assert r.obj.coordinator.paused is None
    assert record.pause == original  # admission clear cannot erase continuation evidence
    assert record.required_tool == 1


@pytest.mark.parametrize("phase", ["tool", "tool_exception", "refresh"])
@pytest.mark.parametrize("replace", [True, False])
def test_replay_yield_cannot_restore_old_work_into_new_or_cleared_job(rig, tmp_path, phase, replace):
    r, pr, events = paused_job(rig, tmp_path)
    record = {"macro": "START_PRINT" if phase == "refresh" else "T0", "raw": "",
              "tool": 0, "job": r.obj._job_identity(), "reason": "old interruption"}
    if phase == "refresh":
        record["replayed"] = True
    r.obj._interrupted_start = record
    replacement = []
    def mutate():
        r.obj.resume_transaction.clear()
        if replace:
            r.obj._job_generation += 1
            r.obj.job["file"] = "replacement.gcode"
            replacement.append(r.obj.resume_transaction.retain(1))
        else:
            r.obj.job_active = False
    def selection(*args, **kwargs):
        mutate()
        if phase == "tool_exception":
            raise RuntimeError("old replay failed after cancellation")
        return True
    r.obj._select = selection
    r.obj.printer_actions.after_start_replay = mutate
    gcmd = r.printer.lookup_object("gcode").create_gcode_command("RESUME", "RESUME", {})
    assert r.obj._replay_interrupted_start(gcmd) is False
    if replace:
        assert r.obj.resume_transaction.pending is replacement[0]
        assert replacement[0].replay is None
        assert replacement[0].required_tool == 1
    else:
        assert r.obj.resume_transaction.pending is None


def test_new_unestablished_job_does_not_expose_previous_pause(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    r.obj.coordinator.record_pause(0, r.obj.store.default_map.get(0), "feed", "old job")
    old = r.obj.resume_transaction.pending
    r.obj._mark_unestablished("printing", detail="a different file was observed")
    assert r.obj.coordinator.paused is None
    gcode = r.printer.lookup_object("gcode")
    r.printer.lookup_object("virtual_sdcard").run_sd_line(gcode, "T1")
    current = r.obj.resume_transaction.pending
    assert current is not old
    assert current.required_tool == 1
    r.run('OPENACE_JOB_MAP MAP="[[1,0]]"')
    assert r.obj.resume_transaction.pending is current
    assert current.generation == r.obj._job_generation
    assert current.replay["job"] == r.obj._job_identity()


def test_never_retry_fault_remains_binding_beside_completed_start_replay(rig, tmp_path):
    from openace.interfaces.faults import RETRY_NEVER
    r, pr, events = paused_job(rig, tmp_path)
    r.obj._interrupted_start = {"macro": "START_PRINT", "raw": "INITIAL_TOOL=0 EXTRUDER=210",
                                "tool": 0, "job": r.obj._job_identity(), "reason": "old interruption",
                                "replayed": True, "refresh_done": True}
    def start(gcmd):
        r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "no safe restart for this fault",
                                      unit="ace0", retry=RETRY_NEVER))
        r.printer.lookup_object("gcode").run_script_from_command("OPENACE_CHECKPOINT")
    r.printer.lookup_object("gcode_macro START_PRINT").on_call = start
    r.printer.lookup_object("virtual_sdcard").run_sd_line(
        r.printer.lookup_object("gcode"), "START_PRINT INITIAL_TOOL=0 EXTRUDER=210")
    r.run("RESUME")
    assert "vendor_resume" not in events
    assert pr.is_paused
    assert any(entry.retry == RETRY_NEVER and not entry.resolved
               for entry in r.obj.resume_transaction.pending.faults)


def test_required_unit_without_current_driver_blocks_before_selection(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    r.obj.units["ace0"].driver = None
    selections = []
    r.obj.routing.select = lambda *args: selections.append(True) or SimpleNamespace(ok=True)
    r.run("RESUME")
    assert selections == []
    assert "vendor_resume" not in events
    assert pr.is_paused


@pytest.mark.parametrize("safety_error", [False, True])
def test_vendor_wait_fault_is_contained_but_coincident_klipper_error_propagates(rig, tmp_path, safety_error):
    from tests.klipper.fake_klippy import FakeGCodeMacro
    r, pr, events = paused_job(rig, tmp_path)
    gcode = r.printer.lookup_object("gcode")
    fault = OpenACEFault(UNIT_COMMUNICATION, "link lost during vendor heater wait", unit="ace0")
    def wait(gcmd):
        r.obj._latch_fault(fault)
        if safety_error:
            raise FakeCommandError("unclassified heater safety failure")
    gcode.register_command("TEMPERATURE_WAIT", wait)
    r.obj.heater.install()
    vendor = FakeGCodeMacro("RESUME")
    def body(gcmd):
        gcode.run_script_from_command("TEMPERATURE_WAIT SENSOR=extruder MINIMUM=200")
        events.append("unsafe_vendor_remainder")
        pr.cmd_RESUME(gcmd)
    vendor.on_call = body
    r.printer.add_object("gcode_macro RESUME", vendor)
    command = gcode.create_gcode_command("RESUME", "RESUME", {})
    if safety_error:
        with pytest.raises(FakeCommandError, match="unclassified heater safety failure"):
            r.obj.resume_transaction.run(command, vendor.cmd)
    else:
        r.obj.resume_transaction.run(command, vendor.cmd)
    assert "unsafe_vendor_remainder" not in events
    assert pr.is_paused
    assert r.obj.resume_transaction.pending is not None
    assert any(entry.reason == fault.reason and not entry.resolved
               for entry in r.obj.resume_transaction.pending.faults)


@pytest.mark.parametrize("command", ["M104", "M109"])
def test_file_heater_unassigned_frozen_tool_pauses_without_inventing_a_route(rig, tmp_path, command):
    from tests.klipper.test_start_boundary import START_LINE
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode = r.printer.lookup_object("gcode")
    original = gcode.register_command(command, None)
    gcode.register_command(command, r.obj.heater.make_wrapper(command, original))
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    assert r.obj._current_tool == 0 and r.obj.store.loaded.get("h0").verified
    assert r.obj.resume_transaction.pending is None
    with pytest.raises(FakeCommandError, match="T7 is unassigned"):
        r.run(command + " S220 T7")  # a console refusal does not create a print pause
    assert r.obj.resume_transaction.pending is None
    assert not pr.is_paused
    sd = r.printer.lookup_object("virtual_sdcard")
    sd.run_sd_line(gcode, command + " S220 T7")
    assert pr.is_paused
    assert r.printer.lookup_object("print_stats").get_status(0)["state"] == "paused"
    replay = r.obj._interrupted_start
    assert replay["macro"] == command and replay["raw"] == "S220 T7"
    from openace.interfaces.faults import RETRY_NEVER
    from openace.model.maps import resolve
    assert replay["retry"] == RETRY_NEVER
    assert r.obj.resume_transaction.pending.required_tool == 0
    r.run("RESUME")  # no correction yet: no vendor continuation
    assert "vendor_resume" not in events
    with pytest.raises(FakeCommandError, match="job"):
        r.run("OPENACE_MAP_TOOL TOOL=7 HEAD=h0 UNIT=ace0 SLOT=0")
    assert r.obj.store.default_map.get(7) is None
    assert resolve(7, r.obj._job_map, r.obj.store.default_map) is None
    r.run("RESUME")
    assert "vendor_resume" not in events
    assert pr.is_paused
    assert r.obj.resume_transaction.pending is not None
    assert r.obj.resume_transaction.pending.required_tool == 0
    assert "tool map is frozen" in replay["reason"]


def test_deferred_filament_pause_does_not_pause_a_replacement_job(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    pr.cmd_RESUME(r.printer.lookup_object("gcode").create_gcode_command("RESUME", "RESUME", {}))
    callbacks = []
    r.printer.get_reactor().register_async_callback = lambda callback: callbacks.append(callback)
    r.obj._assist_fault("old job's buffer failed")
    assert len(callbacks) == 1
    r.obj._job_generation += 1
    r.obj.resume_transaction.clear()
    r.obj.last_error = None
    callbacks[0](r.printer.get_reactor().monotonic())
    assert not pr.is_paused
    assert r.obj.resume_transaction.pending is None
    assert r.obj.last_error is None


def test_deferred_filament_pause_rechecks_job_after_buffer_stop_yields(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    pr.cmd_RESUME(r.printer.lookup_object("gcode").create_gcode_command("RESUME", "RESUME", {}))
    callbacks = []
    r.printer.get_reactor().register_async_callback = lambda callback: callbacks.append(callback)
    r.obj._assist_fault("old job's buffer failed")
    def replace_job(reason):
        r.obj._job_generation += 1
        r.obj.resume_transaction.clear()
        r.obj.last_error = None
    monkeypatch.setattr(r.obj.coordinator, "stop_buffers", replace_job)
    callbacks[0](r.printer.get_reactor().monotonic())
    assert not pr.is_paused
    assert r.obj.resume_transaction.pending is None
    assert r.obj.last_error is None


def test_native_pause_saves_print_position_before_vendor_parks(rig, tmp_path):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    gcode = r.printer.lookup_object("gcode")
    move = r.printer.lookup_object("gcode_move")
    original = gcode.register_command("SAVE_GCODE_STATE", None)
    def save(gcmd):
        original(gcmd)
        # Native Klipper stores last_position; the basic modal fake does not.
        move.saved_states[gcmd.get("NAME")]["last_position"] = tuple(move.gcode_position)
    gcode.register_command("SAVE_GCODE_STATE", save)
    r.run("G1 X20 Y30 Z5")
    gcmd = gcode.create_gcode_command("PAUSE", "PAUSE", {})
    assert r.obj._verified_pause(gcmd)
    assert tuple(move.gcode_position[:3]) == (20, 30, 10)  # vendor park happened
    assert move.saved_states["PAUSE_STATE"]["last_position"][:3] == (20, 30, 5)


def test_original_pause_state_is_captured_before_operator_recovery_changes_it(rig, tmp_path):
    from copy import deepcopy
    r, pr, events = paused_job(rig, tmp_path)
    record = r.obj.resume_transaction.pending
    move = r.printer.lookup_object("gcode_move")
    original = deepcopy(move.saved_states)
    assert record.resume_states == original
    move.saved_states["PAUSE"]["speed_factor"] = 99
    assert record.resume_states == original


def test_declared_start_refresh_replaces_the_retained_snapshot_before_failed_handoff(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    record = r.obj.resume_transaction.pending
    move = r.printer.lookup_object("gcode_move")
    r.obj._interrupted_start = {"macro": "START_PRINT", "raw": "INITIAL_TOOL=0 EXTRUDER=210",
                                "tool": 0, "job": r.obj._job_identity(), "reason": "startup interrupted"}
    after = r.obj.printer_actions.after_start_replay
    def refresh():
        after()
        move.saved_states["PAUSE"]["speed_factor"] = 2
    r.obj.printer_actions.after_start_replay = refresh
    def failed_handoff(gcmd):
        move.saved_states["PAUSE"]["speed_factor"] = 99
        raise RuntimeError("vendor continuation failed")
    gcmd = r.printer.lookup_object("gcode").create_gcode_command("RESUME", "RESUME", {})
    r.obj.resume_transaction.run(gcmd, failed_handoff)
    assert pr.is_paused
    assert record.replay["replayed"] and record.replay["refresh_done"]
    assert record.resume_states["PAUSE"]["speed_factor"] == 2
    assert move.saved_states["PAUSE"]["speed_factor"] == 2


def test_failed_vendor_park_does_not_freeze_previous_pause_coordinates(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    gcode = r.printer.lookup_object("gcode")
    command = gcode.create_gcode_command("RESUME", "RESUME", {})
    pr.cmd_RESUME(command)
    r.obj.resume_transaction.clear()
    move = r.printer.lookup_object("gcode_move")
    move.saved_states["PAUSE"]["last_position"] = (0, 0, 99, 0)
    move.saved_states["PAUSEPARK"]["last_position"] = (0, 0, 100, 0)
    def failed_park(gcmd):
        raise RuntimeError("park failed before saving this pause's return state")
    r.printer.lookup_object("gcode_macro PAUSE").on_call = failed_park
    pause = gcode.create_gcode_command("PAUSE", "PAUSE", {})
    assert r.obj._verified_pause(pause)  # native suspension is still valid
    record = r.obj.resume_transaction.pending
    assert record.resume_states is None
    assert record.resume_state_error is not None
    r.run("RESUME")
    assert "vendor_resume" not in events
    assert pr.is_paused


def test_job_replaced_during_native_pause_never_receives_old_vendor_park(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    gcode = r.printer.lookup_object("gcode")
    command = gcode.create_gcode_command("RESUME", "RESUME", {})
    pr.cmd_RESUME(command)
    r.obj.resume_transaction.clear()
    before = events.count("vendor_pause")
    native = pr.cmd_PAUSE
    def replaced(gcmd):
        native(gcmd)
        r.obj._job_generation += 1
        r.obj.resume_transaction.clear()
        pr.cmd_RESUME(command)
    pr.cmd_PAUSE = replaced
    pause = gcode.create_gcode_command("PAUSE", "PAUSE", {})
    assert not r.obj._verified_pause(pause)
    assert events.count("vendor_pause") == before
    assert r.obj.resume_transaction.pending is None
    assert not pr.is_paused


def test_printing_assist_crosses_wire_id_wrap_with_fresh_heartbeat(rig, tmp_path):
    from openace.transport.session import MAX_ID, STOP_RESERVE
    from tests.klipper.test_start_boundary import START_LINE
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    driver = r.obj.units["ace0"].driver
    owner = r.obj.coordinator.buffer_owners["h0"]
    assert owner.state == "enabled"
    sequence = driver.snapshot().seq
    driver.session.ids._next = MAX_ID - STOP_RESERVE
    assert r.wait(lambda: driver.snapshot().seq > sequence
                  and driver.session.ids._next < MAX_ID - STOP_RESERVE)
    assert driver.session.ids._next < MAX_ID - STOP_RESERVE
    assert driver.snapshot().fault is None
    assert r.obj.coordinator.buffer_owners["h0"] is owner and owner.state == "enabled"
    assert r.obj._pending_fault is None and not pr.is_paused and not pr.suspended
    r.printer.lookup_object("virtual_sdcard").run_sd_line(
        r.printer.lookup_object("gcode"), "G1 X1 Y1")
    assert r.printer.lookup_object("gcode_move").log[-1] == "G1 X1 Y1"


def test_status_admission_failure_pauses_then_real_recovery_continues_file(rig, tmp_path, monkeypatch):
    """True admission loss is a communication fault; numerical rollover above is not.

    Keep the real driver, stop engine, recovery, selection and final-evidence checks. Only
    inject the transport's pre-submission refusal, then restore it as the operator correction.
    """
    from openace.transport.session import Result, ERR_NO_ID
    from tests.klipper.test_start_boundary import START_LINE
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    driver = r.obj.units["ace0"].driver
    assert r.obj.coordinator.buffer_owners["h0"].state == "enabled"
    send = driver.session.send
    def saturated(method, *args, **kwargs):
        if method == "get_status":
            return Result("ace0", driver.session.session, 0, method, None, error=ERR_NO_ID)
        return send(method, *args, **kwargs)
    monkeypatch.setattr(driver.session, "send", saturated)
    driver._status_in_flight = False
    for _ in range(driver.STATUS_FAILURE_TOLERANCE):
        driver.poll()
    assert r.wait(lambda: pr.is_paused)
    assert pr.suspended
    assert r.printer.lookup_object("print_stats").state == "paused"
    assert events.count("vendor_resume") == 0
    assert r.obj.resume_transaction.pending is not None
    # Admission resumes once eligible IDs are available; no firmware restart is required.
    monkeypatch.setattr(driver.session, "send", send)
    sequence = driver.snapshot().seq
    assert r.wait(lambda: driver.snapshot().seq > sequence)
    r.run("RESUME")
    # Returning communication cannot identify the strand after the uncertain assist.
    # The first RESUME establishes stops but correctly asks for source confirmation.
    assert events.count("vendor_resume") == 0 and pr.is_paused
    assert any("filament present but source unverified" in line
               for line in r.printer.lookup_object("gcode").responses)
    r.run("OPENACE_RECOVER HEAD=h0 UNIT=ace0 SLOT=0 CONFIRM=1")
    r.run("RESUME")
    assert events.count("vendor_resume") == 1, "\n".join(r.printer.lookup_object("gcode").responses[-8:])
    assert not pr.is_paused and not pr.suspended
    assert r.obj.resume_transaction.pending is None
    r.printer.lookup_object("virtual_sdcard").run_sd_line(
        r.printer.lookup_object("gcode"), "G1 X2 Y2")
    assert r.printer.lookup_object("gcode_move").log[-1] == "G1 X2 Y2"


def test_native_only_suspend_can_resume_after_operator_moves_without_losing_print_position(rig, tmp_path):
    from tests.klipper.test_start_boundary import START_LINE
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    gcode = r.printer.lookup_object("gcode")
    move = r.printer.lookup_object("gcode_move")
    save_native, restore_native = move.cmd_SAVE_GCODE_STATE, move.cmd_RESTORE_GCODE_STATE
    def save(gcmd):
        save_native(gcmd)
        move.saved_states[gcmd.get("NAME")]["last_position"] = tuple(move.gcode_position)
    def restore(gcmd):
        restore_native(gcmd)
        if gcmd.get_int("MOVE", 0):
            move.gcode_position[:3] = move.saved_states[gcmd.get("NAME")]["last_position"][:3]
    move.cmd_SAVE_GCODE_STATE = save
    gcode.register_command("SAVE_GCODE_STATE", None)
    gcode.register_command("SAVE_GCODE_STATE", save)
    gcode.register_command("RESTORE_GCODE_STATE", None)
    gcode.register_command("RESTORE_GCODE_STATE", restore)
    sd = r.printer.lookup_object("virtual_sdcard")
    sd.run_sd_line(gcode, "G1 X20 Y30 Z5")
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "transient link fault", unit="ace0"))
    assert r.printer.lookup_object("virtual_sdcard").must_pause_work
    assert not pr.is_paused  # send_pause_command is suspension, not formal PAUSE
    r.run("G1 X40 Y50 Z8")  # possible operator correction before formally pausing
    r.run("RESUME")
    assert events.count("vendor_resume") == 1, "\n".join(gcode.responses[-8:])
    assert not pr.is_paused and not r.printer.lookup_object("virtual_sdcard").must_pause_work
    assert tuple(move.gcode_position[:3]) == (20, 30, 5)
    assert events.count("vendor_pause") == 1
    r.printer.lookup_object("virtual_sdcard").run_sd_line(gcode, "G1 X21 Y31")
    assert tuple(move.gcode_position[:3]) == (21, 31, 5)


def test_frozen_physical_heater_targets_keep_zero_and_bed_target_not_temperature(rig, tmp_path):
    from tests.klipper.fake_klippy import FakeGCodeMacro
    r = rig()
    r.setup_map()
    target = r.obj.printer_actions
    r.printer.lookup_object("extruder").get_heater().set_temp(220)
    r.printer.lookup_object("extruder1").get_heater().set_temp(0)
    r.printer.add_object("heater_bed", SimpleNamespace(
        get_status=lambda eventtime: {"target": 55.0, "temperature": 30.0}))
    intent = target.capture_print_intent()
    macro = FakeGCodeMacro("RESUME")
    macro.variables.update(resume_temperature0=0.0, resume_temperature1=240.0, resume_bed=30.0)
    r.printer.add_object("gcode_macro RESUME", macro)
    r.printer.lookup_object("extruder").get_heater().set_temp(210)  # recovery temperature
    target.prepare_resume_handoff("h0", intent)
    assert macro.variables["resume_temperature0"] == 220.0
    assert macro.variables["resume_temperature1"] == 0.0
    assert macro.variables["resume_bed"] == 55.0


def test_missing_saved_print_heat_cannot_be_replaced_with_recovery_heat(rig, tmp_path):
    from tests.klipper.fake_klippy import FakeGCodeMacro
    r = rig()
    r.setup_map()
    macro = FakeGCodeMacro("RESUME")
    macro.variables["resume_temperature0"] = 0.0
    r.printer.add_object("gcode_macro RESUME", macro)
    r.printer.lookup_object("extruder").get_heater().set_temp(210)
    with pytest.raises(RuntimeError, match="print temperature.*not established"):
        r.obj.printer_actions.prepare_resume_handoff("h0")
    assert macro.variables["resume_temperature0"] == 0.0


def test_failed_stream_selection_keeps_preoperation_position_and_heat(rig, tmp_path):
    from tests.klipper.test_start_boundary import START_LINE
    r = rig()
    r.setup_map()
    r.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=1 MATERIAL=PLA TEMP=230")
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    r.printer.lookup_object("extruder").get_heater().set_temp(220)
    gcode = r.printer.lookup_object("gcode")
    sd = r.printer.lookup_object("virtual_sdcard")
    sd.run_sd_line(gcode, "G1 X20 Y30 Z5")
    def failed_selection(tool, destination):
        r.printer.lookup_object("extruder").get_heater().set_temp(210)
        gcode.run_script_from_command("G1 X100 Y100 Z15")
        return SimpleNamespace(ok=False, stage="capture", reason="injected action failure")
    r.obj.routing.select = failed_selection
    sd.run_sd_line(gcode, "T1")
    record = r.obj.resume_transaction.pending
    assert record.required_tool == 1 and pr.is_paused
    assert record.resume_states["PAUSE"]["last_position"][:3] == (20, 30, 5)
    assert record.print_intent["heaters"]["extruder"] == 220.0
    assert record.print_intent["selection_heaters"]["extruder"] == 230.0
    assert r.obj._selection_pause_evidence is None


def test_declared_selection_heat_goal_is_distinct_from_an_inactive_heads_old_zero(rig):
    from tests.klipper.fake_klippy import FakeGCodeMacro
    r = rig()
    r.setup_map()
    target = r.obj.printer_actions
    r.printer.lookup_object("extruder1").get_heater().set_temp(0)
    intent = target.capture_print_intent()
    intent["selection_heaters"] = {"extruder1": 230.0}
    macro = FakeGCodeMacro("RESUME")
    macro.variables.update(resume_temperature0=220, resume_temperature1=0)
    r.printer.add_object("gcode_macro RESUME", macro)
    target.prepare_resume_handoff("h1", intent)
    assert intent["heaters"]["extruder1"] == 0.0  # observed state remains truthful
    assert macro.variables["resume_temperature1"] == 230.0  # original T command's goal, not recovery heat


@pytest.mark.parametrize("command", ["M104", "M109"])
@pytest.mark.parametrize("addressed", [False, True])
def test_completed_file_heat_replay_replaces_older_resume_target(rig, tmp_path, monkeypatch, command, addressed):
    from tests.klipper.fake_klippy import FakeGCodeMacro
    from tests.klipper.test_start_boundary import START_LINE
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode = r.printer.lookup_object("gcode")
    # FakeGCodeMacro intentionally does not render Jinja. Execute the shipped
    # fixture's raw-parameter forwarding body for the unaddressed native path.
    native_name = "M99104" if command == "M104" else "M99109"
    r.printer.lookup_object("gcode_macro " + command).on_call = lambda gcmd: gcode.run_script_from_command(
        native_name + " " + gcmd.get_raw_command_parameters())
    previous = gcode.register_command(command, None)
    gcode.register_command(command, r.obj.heater.make_wrapper(command, previous))
    macro = FakeGCodeMacro("RESUME")
    macro.variables.update(resume_temperature0=220.0, resume_temperature1=0.0)
    r.printer.add_object("gcode_macro RESUME", macro)
    # The shared start fixture's minimal RESUME only restores coordinates. Here
    # execute WM's temperature-metadata step as well, so the final physical target
    # is proved rather than mistaking the re-selection's loading heat for it.
    def vendor_resume(gcmd):
        events.append("vendor_resume")
        r.obj.heater_primitive.heat_physical(0, macro.variables["resume_temperature0"], True)
        gcode.run_script_from_command("RESTORE_GCODE_STATE NAME=PAUSE MOVE=1")
        pr.cmd_RESUME(gcmd)
    gcode.register_command("RESUME", None)
    gcode.register_command("RESUME", lambda gcmd: r.obj.resume_transaction.run(gcmd, vendor_resume))
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    heater = r.printer.lookup_object("extruder").get_heater()
    heater.set_temp(220)
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "fault before the next heater command", unit="ace0"))
    sd = r.printer.lookup_object("virtual_sdcard")
    sd.run_sd_line(gcode, command + " S230" + (" T0" if addressed else ""))
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.print_intent["heaters"]["extruder"] == 220
    assert record.replay["macro"] == command
    receipts = []
    completed_target = r.obj.heater._completed_replay_target
    def observe(targets, head):
        completed_target(targets, head)
        if targets is not None:
            receipts.append((head, dict(targets)))
    monkeypatch.setattr(r.obj.heater, '_completed_replay_target', observe)
    r.run("RESUME")
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert macro.variables["resume_temperature0"] == 230, receipts
    assert heater.target == 230
    sd.run_sd_line(gcode, "G1 X7 Y8")
    assert r.printer.lookup_object("gcode_move").gcode_position[:2] == [7., 8.]


def test_same_virtual_tool_new_frozen_source_retains_its_selection_heat_goal(rig, tmp_path):
    from tests.klipper.test_start_boundary import START_LINE
    r = rig(extra="[openace_path ace0:0]\npath_clear_mm: 50\n")
    r.setup_map()
    r.device.insert(1, material="PLA")
    assert r.wait(lambda: r.obj.units["ace0"].driver.snapshot().slots[1].present is True)
    r.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=1 MATERIAL=PLA TEMP=230")
    from openace.model.loaded import HeadLoad, Evidence
    old = r.obj.store.default_map.get(0)
    r.obj.store.loaded.set("h0", HeadLoad.loaded(old, r.obj.store.identities.get("ace0:0"), Evidence.TOOLHEAD_SENSOR))
    r.printer.lookup_object("filament_switch_sensor filament0").set(True)
    r.obj._current_tool = 0
    assert r.obj.store.loaded.get("h0").destination.slot == 0
    assert r.obj._current_tool == 0
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s" OPENACE_MAP="[[0,1]]"' % path)
    r.printer.lookup_object("extruder").get_heater().set_temp(220)
    # Isolate thermal routing over a known old load, not the physical swap. The
    # simulated failure port represents interruption after the new loading heat.
    def failed_selection(tool, destination):
        r.printer.lookup_object("extruder").get_heater().set_temp(210)
        return SimpleNamespace(ok=False, stage="capture", reason="injected action failure")
    r.obj.routing.select = failed_selection
    r.run(START_LINE)
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.required_tool == 0
    assert record.print_intent["heaters"]["extruder"] == 220
    assert record.print_intent["selection_heaters"]["extruder"] == 230


@pytest.mark.parametrize("change", ["failed_wait", "fault", "record", "generation"])
def test_heater_replay_receipts_are_discarded_when_completion_changes(rig, tmp_path, monkeypatch, change):
    from copy import deepcopy
    r, pr, events = paused_job(rig, tmp_path)
    gcode = r.printer.lookup_object("gcode")
    previous = gcode.register_command("M109", None)
    gcode.register_command("M109", r.obj.heater.make_wrapper("M109", previous))
    replay = {"macro": "M109", "raw": "S230 T0", "tool": 0,
              "job": r.obj._job_identity(), "reason": "initial interruption"}
    r.obj._interrupted_start = replay
    record = r.obj.resume_transaction.pending
    record.print_intent = {"heaters": {"extruder": 220, "extruder1": 0},
                           "selection_heaters": {"extruder": 225}}
    before = deepcopy(record.print_intent)
    physical_heat = r.obj.heater_primitive.heat_physical
    replacements = []
    def heat(index, target, wait):
        physical_heat(index, target, wait)
        if change == "failed_wait":
            raise RuntimeError("wait implementation failed")
        if change == "fault":
            r.obj._fault_sequence += 1
        elif change == "record":
            r.obj.resume_transaction.clear()
            replacements.append(r.obj.resume_transaction.retain(0))
            replacements[0].print_intent = {"heaters": {"extruder": 240}}
        else:
            r.obj._job_generation += 1
    monkeypatch.setattr(r.obj.heater_primitive, 'heat_physical', heat)
    assert r.obj._replay_interrupted_start(gcode._make_command("RESUME")) is False
    assert record.print_intent == before
    assert r.obj.heater._replay_targets is None
    assert "vendor_resume" not in events and pr.is_paused
    if replacements:
        assert replacements[0].print_intent == {"heaters": {"extruder": 240}}


def test_unclassified_klipper_error_from_target_action_keeps_its_exception_identity(rig):
    r = rig()
    r.setup_map()
    heater = r.printer.lookup_object("extruder").get_heater()
    heater.set_temp(210)
    heater.current = 210
    error = FakeCommandError("injected Klipper heater safety error")
    def fail(gcmd):
        raise error
    r.printer.lookup_object("gcode_macro _OPENACE_ZRU_PURGE").on_call = fail
    with pytest.raises(FakeCommandError) as raised:
        r.obj.printer_actions.finish_load("h0", 0, "safety:purge")
    assert raised.value is error
    assert not r.printer.lookup_object("gcode_macro WIPE_NOZZLE").calls


def test_safety_error_survives_failure_event_subscriber_error(rig, caplog):
    from tests.klipper.loader import load_extra
    module = load_extra("openace_printer_base")
    r = rig()
    target = r.obj.printer_actions
    error = FakeCommandError("original heater safety error")
    def broken_subscriber(event):
        raise RuntimeError("failure event subscriber broke")
    target.subscribe(broken_subscriber)
    with pytest.raises(FakeCommandError) as raised:
        target._report_script_failure(module.ScriptFailure("safety error", "unknown", cause=error),
                                      "safety:test", "purge", "h0")
    assert raised.value is error
    assert "failure event subscriber broke" in caplog.text


def test_save_safety_error_survives_failure_event_subscriber_error(rig, monkeypatch):
    r = rig()
    target = r.obj.printer_actions
    error = FakeCommandError("original state-save safety error")
    commands = []
    def broken_save(line):
        commands.append(line)
        raise error
    def broken_subscriber(event):
        raise RuntimeError("failure event subscriber broke")
    target.subscribe(broken_subscriber)
    monkeypatch.setattr(target.gcode, "run_script_from_command", broken_save)
    with pytest.raises(FakeCommandError) as raised:
        target._run_bracketed("SHOULD_NOT_RUN", "purge", "h0", "safety:save")
    assert raised.value is error
    assert len(commands) == 1 and commands[0].startswith("SAVE_GCODE_STATE ")


def test_secondary_safety_error_takes_precedence_over_internal_error(rig):
    from tests.klipper.loader import load_extra
    module = load_extra("openace_printer_base")
    r = rig()
    target = r.obj.printer_actions
    original = RuntimeError("original implementation error")
    safety = FakeCommandError("new safety error during failure publication")
    def broken_subscriber(event):
        raise safety
    target.subscribe(broken_subscriber)
    with pytest.raises(FakeCommandError) as raised:
        target._report_script_failure(module.ScriptFailure("internal error", "unknown", cause=original),
                                      "safety:test", "purge", "h0")
    assert raised.value is safety
    assert raised.value.__cause__ is original


def test_a_printer_command_error_during_an_in_print_change_pauses_the_print(rig, tmp_path):
    """2026-11-27: a printer macro failing part-way through a change ended a real print. Nothing a
    filament change does may kill a print: it pauses, and RESUME retries the change."""
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    error = FakeCommandError("injected printer macro error")
    def fail(tool, destination):
        raise error
    r.obj.routing.select = fail
    r.printer.lookup_object("virtual_sdcard").run_sd_line(r.printer.lookup_object("gcode"), "T0")
    assert pr.is_paused
    assert r.obj.operation is None
    assert r.obj.coordinator.paused["stage"] == "printer"
    assert "injected printer macro error" in r.obj.coordinator.paused["reason"]


def test_a_printer_command_error_outside_a_print_is_raised_unchanged(rig):
    r = rig()
    r.setup_map()
    error = FakeCommandError("injected printer macro error")
    def fail(tool, destination):
        raise error
    r.obj.routing.select = fail
    with pytest.raises(FakeCommandError) as raised:
        r.run("OPENACE_SELECT TOOL=0")
    assert raised.value is error and r.obj.operation is None


def test_internal_selection_error_gets_only_one_automatic_reattempt_after_recovery(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    pr.is_paused = pr.pause_command_sent = pr.suspended = False
    r.printer.lookup_object("print_stats").note_start()
    r.printer.lookup_object("virtual_sdcard").do_resume()
    r.obj.resume_transaction.clear()
    calls = []
    def fail(tool, destination):
        calls.append(tool)
        raise RuntimeError("injected openACE implementation bug")
    r.obj.routing.select = fail
    r.printer.lookup_object("virtual_sdcard").run_sd_line(r.printer.lookup_object("gcode"), "T0")
    assert calls == [0] and pr.is_paused
    r.run("RESUME")
    assert calls == [0, 0] and pr.is_paused
    r.run("RESUME")
    assert calls == [0, 0], "a second automatic retry repeated the same internal failure"
    assert events.count("vendor_resume") == 0
    assert "INTERNAL_ERROR_HOLD" in r.obj.get_status(0)["recovery"]["blocking_flags"]


def test_corrected_internal_selection_fault_retries_real_load_and_continues_file(rig, tmp_path):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.printer.lookup_object("extruder").get_heater().set_temp(220)
    select = r.obj.routing.select
    def fail(tool, destination):
        raise RuntimeError("injected routing implementation failure before motion")
    r.obj.routing.select = fail
    sd, gcode = r.printer.lookup_object("virtual_sdcard"), r.printer.lookup_object("gcode")
    sd.run_sd_line(gcode, "T0")
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.internal_error_id is not None and not record.internal_retry_used
    r.obj.routing.select = select  # correction; recovery/selection/validation are all production
    r.run("RESUME")
    assert events.count("vendor_resume") == 1, "\n".join(gcode.responses[-8:])
    assert not pr.is_paused and record.internal_retry_used and record.internal_resolved
    assert r.obj.coordinator.buffer_owners["h0"].state == "enabled"
    assert r.obj.resume_transaction.pending is None
    sd.run_sd_line(gcode, "G1 X3 Y3")
    assert r.printer.lookup_object("gcode_move").log[-1] == "G1 X3 Y3"


def test_unreadable_original_position_suspends_without_parking_or_resuming(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    pr.is_paused = pr.pause_command_sent = pr.suspended = False
    r.printer.lookup_object("print_stats").note_start()
    r.printer.lookup_object("virtual_sdcard").do_resume()
    r.obj.resume_transaction.clear()
    r.printer.lookup_object("gcode_move").gcode_position[0] = float("nan")
    before = events.count("vendor_pause")
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, "link fault with unreadable native position", unit="ace0"))
    assert r.printer.lookup_object("virtual_sdcard").must_pause_work
    r.run("RESUME")
    assert events.count("vendor_pause") == before, "unsafe parking was issued without usable position evidence"
    assert events.count("vendor_resume") == 0 and pr.is_paused
    status = r.obj.get_status(0)["recovery"]
    assert "position" in status["pause_evidence_error"]


def test_second_synchronous_refusal_keeps_stricter_fault_beside_original_replay(rig, tmp_path):
    from openace.interfaces.faults import MOTION_UNRESOLVED, RETRY_NEVER
    r, pr, events = paused_job(rig, tmp_path)
    gcmd = r.printer.lookup_object("gcode")._make_command("T0")
    r.obj._record_for_replay(gcmd, OpenACEFault(MOTION_UNRESOLVED, "first stop refusal"))
    replay = r.obj._interrupted_start
    r.obj._record_for_replay(gcmd, OpenACEFault(MOTION_UNRESOLVED, "later unsafe route", retry=RETRY_NEVER))
    record = r.obj.resume_transaction.pending
    assert r.obj._interrupted_start is replay
    assert [fault.reason for fault in record.faults] == ["first stop refusal", "later unsafe route"]
    r.run("RESUME")
    assert pr.is_paused and "vendor_resume" not in events


def test_consuming_latched_fault_records_replay_without_creating_another_fault(rig, tmp_path):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    fault = OpenACEFault(UNIT_COMMUNICATION, "one physical link fault", unit="ace0")
    r.obj._latch_fault(fault)
    sequence = r.obj._fault_sequence
    record = r.obj.resume_transaction.pending
    assert len(record.faults) == 1
    r.printer.lookup_object("virtual_sdcard").run_sd_line(r.printer.lookup_object("gcode"), "T0")
    assert pr.is_paused and record.replay['macro'] == 'T0'
    assert r.obj._fault_sequence == sequence and len(record.faults) == 1


@pytest.mark.parametrize('already_replayed', [False, True])
def test_restartable_start_refresh_can_replace_missing_original_pause_evidence(rig, tmp_path, already_replayed):
    r, pr, events = paused_job(rig, tmp_path)
    record = r.obj.resume_transaction.pending
    if already_replayed:
        r.run('START_PRINT INITIAL_TOOL=0 EXTRUDER=210 BED=55')
    before = events.count('start_macro_done')
    record.interruption_state_error = 'original native state unavailable'
    record.resume_state_error = 'original return states unavailable'
    record.resume_states = None
    record.print_intent = None
    r.obj._interrupted_start = {
        'macro': 'START_PRINT', 'raw': 'INITIAL_TOOL=0 EXTRUDER=210 BED=55',
        'tool': 0, 'job': r.obj._job_identity(), 'reason': 'startup interrupted',
        'replayed': already_replayed, 'refresh_done': False,
    }
    r.run('RESUME')
    assert events.count('vendor_resume') == 1, '\n'.join(r.printer.lookup_object('gcode').responses[-8:])
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert record.interruption_state_error is None and record.resume_state_error is None
    assert record.resume_states and record.print_intent
    assert events.count('start_macro_done') == before + int(not already_replayed)


def test_missing_pause_evidence_does_not_authorize_plain_command_replay(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    record = r.obj.resume_transaction.pending
    record.interruption_state_error = 'original native state unavailable'
    r.obj._interrupted_start = {
        'macro': 'T0', 'raw': '', 'tool': 0,
        'job': r.obj._job_identity(), 'reason': 'selection interrupted',
    }
    calls = []
    r.obj.routing.select = lambda *args: calls.append(args)
    r.run('RESUME')
    assert pr.is_paused and r.obj.resume_transaction.pending is record
    assert calls == [] and 'vendor_resume' not in events


def test_missing_evidence_refresh_failure_keeps_completed_start_without_repeating_purge(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    record = r.obj.resume_transaction.pending
    record.interruption_state_error = 'original native state unavailable'
    record.resume_state_error = 'original return states unavailable'
    record.resume_states = None
    r.obj._interrupted_start = {
        'macro': 'START_PRINT', 'raw': 'INITIAL_TOOL=0 EXTRUDER=210 BED=55',
        'tool': 0, 'job': r.obj._job_identity(), 'reason': 'startup interrupted',
    }
    refresh = r.obj.printer_actions.after_start_replay
    calls = []
    def fail_once():
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError('native state refresh failed')
        return refresh()
    monkeypatch.setattr(r.obj.printer_actions, 'after_start_replay', fail_once)
    r.run('RESUME')
    assert pr.is_paused and 'vendor_resume' not in events
    assert record.replay['replayed'] and not record.replay.get('refresh_done')
    assert record.interruption_state_error and record.resume_state_error
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert len(calls) == 2 and events.count('start_macro_done') == 1
    assert events.count('vendor_resume') == 1


def test_heater_implementation_error_reaches_internal_error_hold(rig, tmp_path, monkeypatch):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    primitive = r.obj.heater_primitive
    real_heat = primitive.heat_physical
    original = RuntimeError('heater implementation bug')
    def broken_heat(*args, **kwargs): raise original
    monkeypatch.setattr(primitive, 'heat_physical', broken_heat)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(gcode, 'T0')
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.internal_error_id is not None
    assert not record.internal_retry_used
    assert record.required_tool == 0 and 'heater implementation bug' in r.obj.last_error
    assert r.obj.last_error.startswith('openACE paused after a failed internal:')
    monkeypatch.setattr(primitive, 'heat_physical', real_heat)
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.get_status(0)['assist']['h0']['state'] == 'enabled'
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


@pytest.mark.parametrize('kind', [RuntimeError, FakeCommandError])
def test_heater_primitive_unknown_and_safety_exceptions_keep_their_identity(rig, monkeypatch, kind):
    r = rig()
    r.setup_map()
    original = kind('primitive exception identity')
    def fail(*args, **kwargs): raise original
    monkeypatch.setattr(r.obj.heater_primitive, 'heat_physical', fail)
    with pytest.raises(kind) as raised:
        r.obj.printer_actions.set_temp('h0', 210., 'heater-contract')
    assert raised.value is original
    assert 'h0' not in r.obj.printer_actions._heat_watch


def test_heater_primitive_owned_interruption_remains_a_known_refusal(rig, monkeypatch):
    r = rig()
    r.setup_map()
    original = r.obj.printer_actions.ActionInterrupted('known openACE interruption')
    def fail(*args, **kwargs): raise original
    monkeypatch.setattr(r.obj.heater_primitive, 'heat_physical', fail)
    result = r.obj.printer_actions.set_temp('h0', 210., 'heater-contract')
    assert not result.ok and 'known openACE interruption' in result.reason
    assert 'h0' not in r.obj.printer_actions._heat_watch
