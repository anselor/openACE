"""Composed host ingress proof; emulator only, no printer or physical qualification."""
import pytest
from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer, START_LINE
from tests.klipper.fake_klippy import FakeCommandError, FakeGCodeMacro
from tests.klipper.test_recovery_track2 import paused_job

@pytest.mark.parametrize('command', ['M104', 'M109'])
def test_file_heater_unknown_primitive_failure_is_resumably_contained(rig, tmp_path, monkeypatch, command):
    r = rig(); r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    original_handler = gcode.register_command(command, None)
    gcode.register_command(command, r.obj.heater.make_wrapper(command, original_handler))
    # The shared fixture resumes coordinates only. Include WM+'s physical-temperature
    # metadata step here, so successful continuation proves the replayed sliced target.
    resume_macro = FakeGCodeMacro('RESUME', variables={'resume_temperature0': 220., 'resume_temperature1': 0.})
    r.printer.add_object('gcode_macro RESUME', resume_macro)
    def vendor_resume(gcmd):
        events.append('vendor_resume')
        r.obj.heater_primitive.heat_physical(0, resume_macro.variables['resume_temperature0'], True)
        gcode.run_script_from_command('RESTORE_GCODE_STATE NAME=PAUSE MOVE=1')
        pr.cmd_RESUME(gcmd)
    gcode.register_command('RESUME', None)
    gcode.register_command('RESUME', lambda gcmd: r.obj.resume_transaction.run(gcmd, vendor_resume))
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    original = RuntimeError('routed heater implementation bug')
    original_heat = r.obj.heater_primitive.heat_physical
    def broken(*args, **kwargs): raise original
    monkeypatch.setattr(r.obj.heater_primitive, 'heat_physical', broken)
    sd = r.printer.lookup_object('virtual_sdcard')
    try:
        sd.run_sd_line(gcode, command + ' T0 S230')
    except RuntimeError as exc:
        assert exc is original
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record is not None and record.internal_error_id is not None
    assert record.required_tool == 0
    assert record.replay['macro'] == command and record.replay['raw'] == 'T0 S230'
    assert not record.internal_retry_used
    monkeypatch.setattr(r.obj.heater_primitive, 'heat_physical', original_heat)
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert events.count('vendor_resume') == 1
    assert resume_macro.variables['resume_temperature0'] == 230
    assert r.printer.lookup_object('extruder').get_status(0)['target'] == 230
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


@pytest.mark.parametrize('command', ['M104', 'M109'])
def test_file_heater_native_safety_error_is_not_reclassified(rig, tmp_path, monkeypatch, command):
    r = rig(); r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    original_handler = gcode.register_command(command, None)
    gcode.register_command(command, r.obj.heater.make_wrapper(command, original_handler))
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    safety = FakeCommandError('native heater safety error')
    def broken(*args, **kwargs): raise safety
    monkeypatch.setattr(r.obj.heater_primitive, 'heat_physical', broken)
    with pytest.raises(FakeCommandError) as raised:
        r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, command + ' T0 S230')
    assert raised.value is safety
    assert r.obj.resume_transaction.pending is None and not pr.is_paused


@pytest.mark.parametrize('command', ['M104', 'M109'])
def test_uncorrected_file_heater_internal_error_can_be_resumed_again_and_pauses_again(rig, tmp_path, monkeypatch, command):
    r = rig(); r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    original_handler = gcode.register_command(command, None)
    gcode.register_command(command, r.obj.heater.make_wrapper(command, original_handler))
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    calls = []
    def broken(*args, **kwargs):
        calls.append(args)
        raise RuntimeError('not corrected yet')
    monkeypatch.setattr(r.obj.heater_primitive, 'heat_physical', broken)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, command + ' T0 S230')
    record = r.obj.resume_transaction.pending
    r.run('RESUME')
    assert pr.is_paused and record is r.obj.resume_transaction.pending
    assert record.internal_retry_used and len(calls) == 2
    # Refusal audit 2026-11-28: every RESUME is the operator's decision. A second one tries again
    # (and pauses again while the fault is still there); it is never answered with "repair the
    # implementation", which was a lost print.
    r.run('RESUME')
    assert len(calls) == 3 and pr.is_paused and 'vendor_resume' not in events
    assert record.replay['macro'] == command


@pytest.mark.parametrize('macro', [False, True])
@pytest.mark.parametrize('failure', [None, RuntimeError, FakeCommandError])
def test_old_heater_yield_cannot_pause_replacement_or_continue_old_macro(rig, tmp_path, monkeypatch, macro, failure):
    r = rig(); r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    previous = gcode.register_command('M109', None)
    gcode.register_command('M109', r.obj.heater.make_wrapper('M109', previous))
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    replacements = []
    original = failure('old heater failed after replacement') if failure is not None else None
    def old_heat(*args, **kwargs):
        r.obj._job_generation += 1
        r.obj.job = dict(r.obj.job, file='replacement.gcode')
        r.obj.resume_transaction.pending = None
        replacements.append(r.obj.resume_transaction.retain(0))
        if original is not None:
            raise original
    monkeypatch.setattr(r.obj.heater_primitive, 'heat_physical', old_heat)
    if macro:
        r.printer.lookup_object('gcode_macro START_PRINT').on_call = lambda g: gcode.run_script_from_command(
            'M109 T0 S230\nG1 X99 E3')
    sd = r.printer.lookup_object('virtual_sdcard')
    command = START_LINE if macro else 'M109 T0 S230'
    if failure is FakeCommandError:
        with pytest.raises(FakeCommandError) as raised:
            sd.run_sd_line(gcode, command)
        assert raised.value is original
    else:
        sd.run_sd_line(gcode, command)
    record = replacements[0]
    assert r.obj.resume_transaction.pending is record
    assert not record.faults and record.replay is None and record.internal_error_id is None
    assert not pr.is_paused
    assert 'G1 X99 E3' not in r.printer.lookup_object('gcode_move').log


@pytest.mark.parametrize('command', ['M109 T0 S230', 'M109 S230', 'TEMPERATURE_WAIT SENSOR=extruder MINIMUM=230'])
def test_retired_heat_wait_unwinds_vendor_resume_before_old_motion_tail(rig, tmp_path, monkeypatch, command):
    # Selection is isolated here; this test proves the supported vendor-handoff
    # port's command scope, not qualification of the installed WM+ macro sources.
    r, pr, events = paused_job(rig, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    replacements, seen = [], []
    def yielded(*args, **kwargs):
        r.obj._job_generation += 1
        r.obj.job = dict(r.obj.job, file='replacement.gcode')
        r.obj.resume_transaction.pending = None
        replacements.append(r.obj.resume_transaction.retain(0))
    if command.startswith('TEMPERATURE_WAIT'):
        gcode.register_command('TEMPERATURE_WAIT', None)
        gcode.register_command('TEMPERATURE_WAIT', yielded)
        r.obj.heater.install()
    elif ' T0 ' in command:
        prev = gcode.register_command('M109', None)
        gcode.register_command('M109', r.obj.heater.make_wrapper('M109', prev))
        monkeypatch.setattr(r.obj.heater_primitive, 'heat_physical', yielded)
    else:
        gcode.register_command('M109', None)
        gcode.register_command('M109', r.obj.heater.make_wrapper('M109', yielded))
    def vendor(gcmd):
        gcode.run_script_from_command(command)
        gcode.run_script_from_command('G1 X9 Y9')
        seen.append('old vendor motion tail ran')
    r.obj.resume_transaction.run(gcode.create_gcode_command('RESUME', 'RESUME', {}), vendor)
    assert not seen
    assert 'G1 X9 Y9' not in r.printer.lookup_object('gcode_move').log
    assert r.obj.resume_transaction.pending is replacements[0]
    assert not replacements[0].faults and replacements[0].internal_error_id is None
def test_old_start_pause_failure_cannot_clear_replacement_replay(rig, tmp_path, monkeypatch):
    from openace.interfaces.faults import OpenACEFault, SELECTION_FAILED
    from tests.klipper.test_start_boundary import vendor_printer, START_LINE
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    prev = gcode.register_command('M109', None)
    gcode.register_command('M109', r.obj.heater.make_wrapper('M109', prev))
    def start_failure(gcmd):
        exc = r.obj.SelectionInterrupted('known START refusal')
        exc.fault = OpenACEFault(SELECTION_FAILED, 'known START refusal')
        exc.fault.tool = 0
        raise exc
    r.printer.lookup_object('gcode_macro START_PRINT').on_call = start_failure
    r.printer.lookup_object('gcode_macro PAUSE').on_call = lambda g: gcode.run_script_from_command('M109 T0 S230')
    replacement = []
    expected = {'macro': 'T1', 'raw': '', 'tool': 1, 'reason': 'new work'}
    def heat_yields(*args, **kwargs):
        r.obj._job_generation += 1
        r.obj.job = dict(r.obj.job, file='replacement.gcode')
        r.obj.resume_transaction.pending = None
        replacement.append(r.obj.resume_transaction.retain(1, replay=dict(expected)))
    monkeypatch.setattr(r.obj.heater_primitive, 'heat_physical', heat_yields)
    r.run(START_LINE)
    assert replacement and r.obj.resume_transaction.pending is replacement[0]
    assert replacement[0].replay == expected
    assert not replacement[0].faults and replacement[0].internal_error_id is None

