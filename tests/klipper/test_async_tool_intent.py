"""Consumed file selection owns recovery intent, including declared startup defaults."""
from types import SimpleNamespace

import pytest
from tests.klipper.test_full_extra import rig, replay_start_policy  # noqa: F401
from tests.klipper.test_start_boundary import vendor_printer
from openace.interfaces.faults import OpenACEFault, MOTION_UNRESOLVED, RETRY_AFTER_RECOVERY


def test_async_fault_during_t1_keeps_t1_as_required_tool(rig,tmp_path,monkeypatch):
    r=rig();r.setup_map();pr,events,path=vendor_printer(r,tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"'%path)
    host=r.obj;host._current_tool=0
    def select(tool,d):
        assert tool==1
        host._latch_fault(OpenACEFault(MOTION_UNRESOLVED,'status read failed: timeout (3 consecutive)',retry=RETRY_AFTER_RECOVERY,unit='ace0',slot=0))
        host._assist_fault('status read failed: timeout (3 consecutive)')
        return SimpleNamespace(ok=True,stage='done',reason='')
    monkeypatch.setattr(host.routing,'select',select)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(r.printer.lookup_object('gcode'),'T1')
    record=host.resume_transaction.pending
    assert pr.is_paused
    assert record.replay['macro']=='T1'
    assert record.last_good_tool==0
    assert record.required_tool==1


def test_async_fault_replays_requested_tool_without_reloading_previous_tool(rig, tmp_path, monkeypatch):
    """Selection/stop mechanics have separate tests; this pins the resume intent port."""
    from openace.model.loaded import HeadLoad, Evidence
    r = rig()
    r.setup_map()
    r.run('OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=1 MATERIAL=PLA TEMP=210')
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    host = r.obj
    host._current_tool = 0
    d0 = host.store.default_map.get(0)
    host.store.loaded.set('h0', HeadLoad.loaded(d0, host.store.identities['ace0:0'], Evidence.BOTH))
    sensor = r.printer.lookup_object('filament_switch_sensor filament0')
    sensor.set(True)
    calls = []
    def select(tool, destination):
        calls.append(tool)
        if len(calls) == 1:
            host._latch_fault(OpenACEFault(MOTION_UNRESOLVED, 'status read failed: timeout (3 consecutive)',
                                          retry=RETRY_AFTER_RECOVERY, unit='ace0', slot=0))
            host._assist_fault('status read failed: timeout (3 consecutive)')
        host.store.loaded.set('h0', HeadLoad.loaded(destination,
                              host.store.identities['%s:%d' % (destination.unit, destination.slot)],
                              Evidence.BOTH))
        r.printer.lookup_object('extruder').get_heater().set_temp(210)
        return SimpleNamespace(ok=True, stage='done', reason='')
    monkeypatch.setattr(host.routing, 'select', select)
    monkeypatch.setattr(host.coordinator, 'recover',
                        lambda head=None: SimpleNamespace(ok=True, applied=[], waiting=[]))
    monkeypatch.setattr(host.coordinator, 'resume_destination_problems',
                        lambda d, **kwargs: ([] if host.store.loaded.get(d.head).destination == d
                                              else ['wrong filament source']))
    sd = r.printer.lookup_object('virtual_sdcard')
    gcode = r.printer.lookup_object('gcode')
    sd.run_sd_line(gcode, 'T1')
    assert pr.is_paused and host._current_tool == 1
    r.run('RESUME')
    assert not pr.is_paused and host.resume_transaction.pending is None
    assert calls == [1, 1], 'RESUME undid the consumed T1 by reselecting T0'
    assert host.store.loaded.get('h0').destination == host.store.default_map.get(1)
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


def test_async_fault_during_initial_tool_uses_start_command_intent(rig,tmp_path,monkeypatch):
    r=rig();r.setup_map()
    r.device.insert(1,material="PLA")
    assert r.wait(lambda:r.obj.coordinator.units["ace0"].snapshot().slots[1].present is True)
    r.run("OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=1 MATERIAL=PLA TEMP=220")
    pr,events,path=vendor_printer(r,tmp_path,initial_tool=1)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"'%path)
    host=r.obj;host._current_tool=0
    def select(tool,d):
        assert tool==1
        host._latch_fault(OpenACEFault(MOTION_UNRESOLVED,'status timeout',retry=RETRY_AFTER_RECOVERY,unit='ace0',slot=0))
        host._assist_fault('status timeout')
        return SimpleNamespace(ok=True,stage='done',reason='')
    monkeypatch.setattr(host.routing,'select',select)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(r.printer.lookup_object('gcode'),'START_PRINT EXTRUDER=220 BED=55 INITIAL_TOOL=1')
    record=host.resume_transaction.pending
    assert pr.is_paused and record.replay['macro']=='START_PRINT'
    assert record.replay['tool']==1 and record.last_good_tool==0
    assert record.required_tool==1


def test_later_file_tool_cannot_replace_an_earlier_owned_replay(rig, tmp_path):
    from tests.klipper.test_recovery_track2 import paused_job
    r, pr, events = paused_job(rig, tmp_path)
    host = r.obj
    gcode = r.printer.lookup_object('gcode')
    host.resume_transaction.retain(0)
    host._record_for_replay(gcode.create_gcode_command('T1', 'T1', {}),
                            OpenACEFault(MOTION_UNRESOLVED, 'first fault', unit='ace0'))
    record = host.resume_transaction.pending
    original = record.replay
    assert record.required_tool == 1
    host._record_for_replay(gcode.create_gcode_command('T0', 'T0', {}),
                            OpenACEFault(MOTION_UNRESOLVED, 'later fault', unit='ace0'))
    assert record.replay is original and record.required_tool == 1
    assert len(record.faults) == 2


def test_addressed_heater_is_not_a_new_print_tool_intent(rig, tmp_path):
    from tests.klipper.test_recovery_track2 import paused_job
    r, pr, events = paused_job(rig, tmp_path)
    host = r.obj
    host.resume_transaction.retain(0)
    gcmd = r.printer.lookup_object('gcode').create_gcode_command(
        'M109', 'M109 S220 T1', {'S': '220', 'T': '1'})
    host._record_for_replay(gcmd, OpenACEFault(MOTION_UNRESOLVED, 'heat fault', unit='ace0'))
    assert host.resume_transaction.pending.replay['macro'] == 'M109'
    assert host.resume_transaction.pending.required_tool == 0


@pytest.mark.parametrize('refresh_failure', [False, True])
def test_start_default_is_established_by_completion_not_previous_tool(
        rig, tmp_path, monkeypatch, refresh_failure):
    from openace.model.loaded import HeadLoad, Evidence
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    host = r.obj
    host._current_tool = 1
    gcode = r.printer.lookup_object('gcode')
    starts = []
    def start(gcmd):
        starts.append(True)
        # The target supplies its default; the file deliberately has no INITIAL_TOOL.
        gcode.run_script_from_command('T0\nM109 S220 T0')
    r.printer.lookup_object('gcode_macro START_PRINT').on_call = start
    calls = []
    def select(tool, d):
        assert tool == 0
        calls.append(tool)
        if len(calls) == 1:
            host._latch_fault(OpenACEFault(MOTION_UNRESOLVED, 'status timeout',
                                          retry=RETRY_AFTER_RECOVERY, unit='ace0', slot=0))
            host._assist_fault('status timeout')
        host.store.loaded.set('h0', HeadLoad.loaded(d, host.store.identities['ace0:0'], Evidence.BOTH))
        r.printer.lookup_object('filament_switch_sensor filament0').set(True)
        r.printer.lookup_object('extruder').get_heater().set_temp(220)
        return SimpleNamespace(ok=True, stage='done', reason='')
    monkeypatch.setattr(host.routing, 'select', select)
    monkeypatch.setattr(host.coordinator, 'recover',
                        lambda head=None: SimpleNamespace(ok=True, applied=[], waiting=[]))
    monkeypatch.setattr(host.coordinator, 'resume_destination_problems',
                        lambda d, **kwargs: ([] if host.store.loaded.get(d.head).destination == d
                                              else ['wrong filament source']))
    refreshes = []
    real_refresh = host.printer_actions.after_start_replay
    def refresh():
        refreshes.append(True)
        if refresh_failure and len(refreshes) == 1:
            raise RuntimeError('injected state refresh failure')
        return real_refresh()
    monkeypatch.setattr(host.printer_actions, 'after_start_replay', refresh)
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(gcode, 'START_PRINT EXTRUDER=220 BED=55')
    record = host.resume_transaction.pending
    assert pr.is_paused and record.required_tool is None, 'default tool must not be guessed from history'
    r.run('RESUME')
    if refresh_failure:
        assert pr.is_paused and record.required_tool == 0 and record.replay['replayed']
        # An intervening repair selection does not change the completed START's intent.
        host._current_tool = 1
        other = host.store.default_map.get(1)
        host.store.loaded.set('h0', HeadLoad.loaded(other, host.store.identities['ace0:0'], Evidence.BOTH))
        r.run('RESUME')
    assert not pr.is_paused and host.resume_transaction.pending is None
    assert starts == [True, True], 'refresh retry repeated the completed startup'
    assert calls == ([0, 0, 0] if refresh_failure else [0, 0])
    assert host._current_tool == 0
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


def test_a_stopped_file_selection_owns_the_tool_resume_must_establish(rig, tmp_path, monkeypatch):
    """Hardware, 2026-11-28: a stop landing in the tip shaping of a change to T2 made an asynchronous
    pause record first, holding the tool still printing (T1); the change's own pause did not replace
    it, and Resume re-selected T1: the print would have carried on in the wrong filament."""
    r = rig(); r.setup_map(); pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    host = r.obj; host._current_tool = 0

    def select(tool, d):
        assert tool == 1
        host._assist_fault('rollback assist stopped')            # the early, asynchronous record
        assert host.resume_transaction.pending.required_tool == 0
        return SimpleNamespace(ok=False, stage='unload', reason='stopped part-way')
    monkeypatch.setattr(host.routing, 'select', select)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(r.printer.lookup_object('gcode'), 'T1')
    record = host.resume_transaction.pending
    assert pr.is_paused
    assert record.required_tool == 1 and record.last_good_tool == 0


def test_a_tool_typed_while_paused_does_not_change_what_resume_establishes(rig, tmp_path, monkeypatch):
    """Independent review of 2ca40c6: every T command passed stream=True, so a T<n> sent by a person
    or a screen button while the print was paused, and failing, replaced the tool Resume must
    establish."""
    r = rig(); r.setup_map(); pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    host = r.obj; host._current_tool = 0
    host.pause_print(SimpleNamespace(respond_info=lambda *a, **k: None, respond_raw=lambda *a, **k: None,
                                     error=RuntimeError, get_command_parameters=lambda: {}), "test")
    assert host.resume_transaction.pending.required_tool == 0
    monkeypatch.setattr(host.routing, 'select',
                        lambda tool, d: SimpleNamespace(ok=False, stage='feed', reason='typed and failed'))
    try:
        r.run('T1')                                            # typed at the console, not from the file
    except Exception:
        pass
    assert host.resume_transaction.pending.required_tool == 0


@pytest.fixture(autouse=True)
def _replay_policy(replay_start_policy):
    """RB-14: these tests cover the start-macro replay path; the hold is in test_start_hold.py."""
