"""A file command that asked for a tool another way than `T<n>` is redone by RESUME as that tool's
selection; a file command openACE cannot redo no longer holds the print for ever (audit item A2).

Real selection and assist through the real RESUME transaction.
"""
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_start_boundary import vendor_printer, START_LINE
from tests.klipper.test_native_resume_request import install
from openace.interfaces.faults import OpenACEFault, UNIT_COMMUNICATION, MOTION_UNRESOLVED, RETRY_AFTER_FIX


def started(rig, tmp_path):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    install(r, pr, events, 'M24')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    return r, pr, events


def spy_on_selection(r, monkeypatch):
    calls = []
    real = r.obj.routing.select
    def select(tool, destination, **kwargs):
        calls.append(tool)
        return real(tool, destination, **kwargs)
    monkeypatch.setattr(r.obj.routing, 'select', select)
    return calls


def test_a_refused_openace_select_from_the_file_is_redone_by_resume(rig, tmp_path, monkeypatch):
    r, pr, events = started(rig, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    r.obj.operation = 'select T9'                      # a refusal before anything moved
    sd.run_sd_line(gcode, 'OPENACE_SELECT TOOL=0')
    r.obj.operation = None
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.replay['macro'] == 'OPENACE_SELECT' and record.replay['tool'] == 0
    assert record.required_tool == 0
    calls = spy_on_selection(r, monkeypatch)
    r.run('RESUME')
    responses = '\n'.join(gcode.responses)
    assert 'no declared replay contract' not in responses, responses
    assert calls and set(calls) == {0}
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, '\n'.join(gcode.responses[-10:])
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.store.loaded.get('h0').destination == r.obj.store.default_map.get(0)
    assert events.count('vendor_resume') == 1
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


def test_an_openace_select_stopped_by_an_earlier_fault_keeps_its_own_tool(rig, tmp_path, monkeypatch):
    """The fault that stopped it names no tool (a link interruption): the command does. RESUME must
    load the tool the file asked for, not skip the command and not fall back to the tool the print
    was on before."""
    r, pr, events = started(rig, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    r.obj._current_tool = 1                            # the print was on T1 until this line
    r.printer.lookup_object('extruder').get_heater().set_temp(210)   # the file's own print temperature
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, 'link interruption', retry=RETRY_AFTER_FIX, unit='ace0'))
    sd.run_sd_line(gcode, 'OPENACE_SELECT TOOL=0')
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.replay['macro'] == 'OPENACE_SELECT'
    assert record.replay['tool'] == 0 and record.required_tool == 0
    calls = spy_on_selection(r, monkeypatch)
    r.run('RESUME')
    assert calls and set(calls) == {0}, calls
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, '\n'.join(gcode.responses[-10:])
    assert r.obj.store.loaded.get('h0').destination == r.obj.store.default_map.get(0)
    assert r.obj._current_tool == 0


def test_a_file_command_that_cannot_be_redone_is_said_once_and_the_print_continues(rig, tmp_path, monkeypatch):
    r, pr, events = started(rig, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    r.run(START_LINE)
    sd.run_sd_line(gcode, 'G1 X20 Y30 Z5')
    r.run('PAUSE')
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.required_tool == 0
    r.obj._record_for_replay(gcode.create_gcode_command('SOME_FILE_COMMAND', 'SOME_FILE_COMMAND A=1', {'A': '1'}),
                             OpenACEFault(MOTION_UNRESOLVED, 'a fault that names no tool', unit='ace0'))
    assert record.replay['macro'] == 'SOME_FILE_COMMAND' and record.replay['tool'] is None
    before = len(gcode.responses)
    r.run('RESUME')
    said = gcode.responses[before:]
    assert not any('no declared replay contract' in m for m in said), said
    assert sum('SOME_FILE_COMMAND' in m for m in said) == 1, said
    assert not any(m.startswith('!!') for m in said if 'SOME_FILE_COMMAND' in m)
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, '\n'.join(said)
    assert r.obj.store.loaded.get('h0').verified       # the print's own tool was still established
    assert events.count('vendor_resume') == 1
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


def test_the_tool_an_openace_select_names_wins_over_the_tool_its_fault_names(rig, tmp_path, monkeypatch):
    """A fault left by an earlier change names that change's tool. The command that was stopped
    names its own, and that is the one RESUME redoes."""
    r, pr, events = started(rig, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    r.printer.lookup_object('extruder').get_heater().set_temp(210)
    fault = OpenACEFault(MOTION_UNRESOLVED, 'left by an earlier change', retry=RETRY_AFTER_FIX, unit='ace0')
    fault.tool = 1
    r.obj._latch_fault(fault)
    sd.run_sd_line(gcode, 'OPENACE_SELECT TOOL=0')
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.replay['macro'] == 'OPENACE_SELECT'
    assert record.replay['tool'] == 0 and record.required_tool == 0
    calls = spy_on_selection(r, monkeypatch)
    r.run('RESUME')
    assert calls and set(calls) == {0}, calls
    assert r.obj.store.loaded.get('h0').destination == r.obj.store.default_map.get(0)
