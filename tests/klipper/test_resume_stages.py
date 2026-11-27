"""Real transaction and native dispatch; selection is isolated, not a hardware qualification."""
from types import SimpleNamespace
from dataclasses import replace
import pytest
from openace.interfaces.continuation import StageResult
from openace.interfaces.faults import OpenACEFault, UNIT_COMMUNICATION
from tests.binding.test_continuation import plan
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_recovery_track2 import paused_job


def install_stage_port(r, pr, monkeypatch, execute):
    # A test-qualified plan; source/target qualification has its own target tests.
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    ps = r.printer.lookup_object('print_stats')
    gcode.register_command('M24', r.obj.lifecycle._make_m24_wrapper(
        lambda gcmd: (sd.do_resume(), ps.note_start())))
    monkeypatch.setattr(r.obj.printer_actions, 'resume_continuation_plan', lambda params, head: plan(), raising=False)
    monkeypatch.setattr(r.obj.printer_actions, 'run_resume_stage', execute, raising=False)


def test_completed_stage_survives_fault_and_next_resume_continues_without_retract_repeat(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    calls, injected = [], [False]
    def execute(stage, gcmd, head, intent, states):
        calls.append(stage.name)
        if stage.name == 'retract':
            r.printer.lookup_object('gcode').run_script_from_command('M83\nG1 E-2 F900\nM400')
            if not injected[0]:
                injected[0] = True
                r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, 'fault after completed retract'))
        if stage.name == 'return':
            r.printer.lookup_object('gcode').run_script_from_command('RESTORE_GCODE_STATE NAME=PAUSE_STATE MOVE=1\nM400')
        if stage.name == 'release':
            pr.cmd_CLEAR_PAUSE(gcmd)
            r.run('M24')
        return StageResult(True, submitted=True, completed=True)
    install_stage_port(r, pr, monkeypatch, execute)
    r.run('RESUME')
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record is not None
    assert calls == ['heat', 'retract']
    assert record.continuation.status()['stages']['retract']['state'] == 'completed'
    r.run('RESUME')
    assert calls == ['heat', 'retract', 'heat', 'wipe', 'return', 'release']
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert 'vendor_resume' not in events
    assert r.printer.lookup_object('gcode_move').log.count('G1 E-2 F900') == 1
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(r.printer.lookup_object('gcode'), 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


def test_uncertain_stage_is_not_blindly_replayed_by_recover_or_resume(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    calls = []
    def execute(stage, gcmd, head, intent, states):
        calls.append(stage.name)
        return StageResult(False, 'partial retract; quantity unknown', submitted=True) if stage.name == 'retract' else StageResult(True, completed=True)
    install_stage_port(r, pr, monkeypatch, execute)
    r.run('RESUME')
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record is not None and calls == ['heat', 'retract']
    r.run('RESUME')
    assert r.obj.resume_transaction.pending is record and pr.is_paused
    assert calls == ['heat', 'retract', 'heat']
    assert record.continuation.status()['stages']['retract']['travel_unknown']
    assert 'vendor_resume' not in events


def test_start_replay_establishes_required_tool_before_qualifying_continuation(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    record = r.obj.resume_transaction.pending
    record.required_tool = None
    r.obj._current_tool = None
    calls = []
    def prepare(gcmd):
        # A declared startup replay can first establish its tool during preparation.
        record.required_tool = 0
        r.obj._current_tool = 0
        return True
    monkeypatch.setattr(r.obj, '_prepare_resume', prepare)
    def execute(stage, gcmd, head, intent, states):
        calls.append((stage.name, head))
        if stage.name == 'release':
            pr.cmd_CLEAR_PAUSE(gcmd)
            r.run('M24')
        return StageResult(True, submitted=True, completed=True)
    install_stage_port(r, pr, monkeypatch, execute)
    r.run('RESUME')
    assert [name for name, head in calls] == ['heat', 'retract', 'wipe', 'return', 'release']
    assert all(head == 'h0' for name, head in calls)
    assert 'vendor_resume' not in events
    assert not pr.is_paused and r.obj.resume_transaction.pending is None


def test_retained_contract_is_rechecked_after_yielding_preparation(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    calls, source = [], [plan()]
    def execute(stage, gcmd, head, intent, states):
        calls.append(stage.name)
        return StageResult(False, 'partial retract', submitted=True) if stage.name == 'retract' else StageResult(True, completed=True)
    install_stage_port(r, pr, monkeypatch, execute)
    monkeypatch.setattr(r.obj.printer_actions, 'resume_continuation_plan', lambda params, head: source[0])
    r.run('RESUME')
    record = r.obj.resume_transaction.pending
    assert calls == ['heat', 'retract']
    original_prepare = r.obj._prepare_resume
    def changed_prepare(gcmd):
        outcome = original_prepare(gcmd)
        source[0] = replace(source[0], fingerprint='changed-during-preparation')
        return outcome
    monkeypatch.setattr(r.obj, '_prepare_resume', changed_prepare)
    r.run('RESUME')
    assert calls == ['heat', 'retract']
    assert pr.is_paused and r.obj.resume_transaction.pending is record
    assert record.continuation.status()['stages']['retract']['travel_unknown']
    assert 'vendor_resume' not in events


def test_fault_during_contract_query_prevents_dispatch(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    calls = []
    install_stage_port(r, pr, monkeypatch,
                       lambda stage, *args: calls.append(stage.name) or StageResult(True, completed=True))
    def changed_query(params, head):
        r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, 'fault during qualification'))
        return plan()
    monkeypatch.setattr(r.obj.printer_actions, 'resume_continuation_plan', changed_query)
    r.run('RESUME')
    assert not calls and 'vendor_resume' not in events
    assert pr.is_paused and r.obj.resume_transaction.pending.continuation is None


def test_changed_contract_during_heat_blocks_next_physical_stage(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    source, calls = [plan()], []
    def execute(stage, gcmd, head, intent, states):
        calls.append(stage.name)
        if stage.name == 'heat':
            source[0] = replace(source[0], fingerprint='changed-after-heat-yield')
        if stage.name == 'release':
            pr.cmd_CLEAR_PAUSE(gcmd)
            r.run('M24')
        return StageResult(True, submitted=True, completed=True)
    install_stage_port(r, pr, monkeypatch, execute)
    monkeypatch.setattr(r.obj.printer_actions, 'resume_continuation_plan', lambda params, head: source[0])
    r.run('RESUME')
    assert calls == ['heat'], 'modified continuation contract dispatched physical work'
    assert pr.is_paused and r.obj.resume_transaction.pending is not None
    assert 'vendor_resume' not in events


@pytest.mark.parametrize('wrong_stage', ['heat', 'return'])
def test_native_release_is_forbidden_outside_this_attempts_terminal_stage(rig, tmp_path, monkeypatch, wrong_stage):
    r, pr, events = paused_job(rig, tmp_path)
    calls, native_calls = [], []
    def execute(stage, gcmd, head, intent, states):
        calls.append(stage.name)
        if stage.name == wrong_stage:
            pr.cmd_CLEAR_PAUSE(gcmd)
            r.run('M24')
        return StageResult(True, submitted=True, completed=True)
    install_stage_port(r, pr, monkeypatch, execute)
    sd = r.printer.lookup_object('virtual_sdcard')
    def native(gcmd):
        native_calls.append('M24')
        sd.do_resume()
    r.printer.lookup_object('gcode').register_command('M24', None)
    r.printer.lookup_object('gcode').register_command('M24', r.obj.lifecycle._make_m24_wrapper(native))
    r.run('RESUME')
    assert native_calls == [], 'a non-release stage borrowed the reader release privilege'
    assert pr.is_paused and not sd.is_active()
    assert 'release' not in calls
    assert r.obj.resume_transaction.pending is not None
