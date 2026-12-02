"""All ordinary pause/release entries share the print's continuation transaction.

Real emulated selection/assist; the relevant WM PAUSE/RESUME command shape is
executed explicitly because FakeGCodeMacro does not render vendor Jinja.
"""
import pytest

from tests.klipper.test_full_extra import rig, replay_start_policy  # noqa: F401
from tests.klipper.test_start_boundary import vendor_printer, START_LINE
from tests.klipper.fake_klippy import FakeGCodeMacro


def install_ports(r, pr, events, release):
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    ps = r.printer.lookup_object('print_stats')
    gcode.register_command('M24', lambda g: (sd.do_resume(), ps.note_start()))
    gcode.register_command('M25', lambda g: (sd.do_pause(), ps.note_pause()))
    gcode.register_command('BASE_RESUME', pr.cmd_RESUME)
    gcode.register_command('BASE_PAUSE', pr.cmd_PAUSE)
    gcode.register_command('CLEAR_PAUSE', pr.cmd_CLEAR_PAUSE)
    # These declarations are how Klipper exposes the renamed native handlers.
    settings = r.printer.lookup_object('configfile')._settings
    settings['gcode_macro resume'] = {'rename_existing': 'BASE_RESUME'}
    settings['gcode_macro pause'] = {'rename_existing': 'BASE_PAUSE'}
    for command, native in [('M104', 'M99104'), ('M109', 'M99109')]:
        r.printer.lookup_object('gcode_macro ' + command).on_call = lambda gcmd, native=native: gcode.run_script_from_command(
            native + ' ' + gcmd.get_raw_command_parameters())
    resume = FakeGCodeMacro('RESUME')
    resume.variables.update(resume_temperature0=220., resume_temperature1=0.)
    r.printer.add_object('gcode_macro RESUME', resume)
    def vendor_resume(gcmd):
        events.append('vendor_resume')
        r.obj.heater_primitive.heat_physical(0, resume.variables['resume_temperature0'], True)
        gcode.run_script_from_command('RESTORE_GCODE_STATE NAME=PAUSE MOVE=1')
        if release == 'M24':
            gcode.run_script_from_command('CLEAR_PAUSE\nM24')
        else:
            gcode.run_script_from_command('BASE_RESUME')
    gcode.register_command('RESUME', None)
    gcode.register_command('RESUME', vendor_resume)
    r.obj._install_lifecycle_hooks()


@pytest.mark.parametrize('entry', ['M24', 'BASE_RESUME'])
def test_native_release_cannot_skip_absent_source_and_start_replay(rig, tmp_path, entry):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    install_ports(r, pr, events, entry)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.device.remove(0)
    assert r.wait(lambda: r.obj.units['ace0'].driver.snapshot().slots[0].present is False)
    sd.run_sd_line(gcode, START_LINE)
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.replay and 'start_macro_done' not in events
    r.run(entry)
    assert pr.is_paused and (not sd.is_active() or sd.must_pause_work)
    assert r.obj.resume_transaction.pending is record and not record.replay.get('replayed')
    assert 'vendor_resume' not in events
    r.run('RESUME')  # still absent: the real transaction cannot continue either
    assert pr.is_paused and 'vendor_resume' not in events
    r.device.insert(0, material='PLA')
    assert r.wait(lambda: r.obj.units['ace0'].driver.snapshot().slots[0].present is True)
    r.run('OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=0 MATERIAL=PLA TEMP=210')
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, ('\n'.join(gcode.responses[-10:]), r.obj.coordinator.buffer_status())
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.get_status(0)['assist']['h0']['state'] == 'enabled'
    assert events.count('vendor_resume') == 1
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


@pytest.mark.parametrize('entry', ['PAUSE', 'M25', 'BASE_PAUSE'])
def test_external_pause_captures_current_return_and_heat_not_prior_pause(rig, tmp_path, monkeypatch, entry):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    install_ports(r, pr, events, 'M24')
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    heater = r.printer.lookup_object('extruder').get_heater()
    def wm_pause(gcmd):
        events.append('vendor_pause')
        # Actual WM PAUSE never calls BASE_PAUSE. Its M25 is an internal
        # suspension call, not permission to park or capture a second time.
        gcode.run_script_from_command('SAVE_GCODE_STATE NAME=PAUSE\nM25\nG1 Z15\nSAVE_GCODE_STATE NAME=PAUSEPARK')
        heater.set_temp(0)
    r.printer.lookup_object('gcode_macro PAUSE').on_call = wm_pause
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    sd.run_sd_line(gcode, 'G1 X20 Y30 Z5')
    r.run('PAUSE')
    assert pr.is_paused and (sd.must_pause_work or not sd.is_active())
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, '\n'.join(gcode.responses[-10:])
    assert r.printer.lookup_object('gcode_move').gcode_position[:3] == [20., 30., 5.]
    sd.run_sd_line(gcode, 'G1 X40 Y50 Z6')
    before = events.count('vendor_pause')
    r.run(entry)
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.required_tool == 0
    assert record.resume_states['PAUSE']['last_position'][:3] == (40., 50., 6.)
    assert record.print_intent['heaters']['extruder'] == 220.
    assert events.count('vendor_pause') == before + 1
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert heater.target == 220.
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.get_status(0)['assist']['h0']['state'] == 'enabled'
    assert r.printer.lookup_object('gcode_move').gcode_position[:3] == [40., 50., 6.]
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


@pytest.mark.parametrize('scope_loss', ['replacement', 'cancel'])
def test_old_pause_dispatch_unwinds_without_touching_replacement(rig, tmp_path, scope_loss):
    from openace.binding.resume import PauseRecord
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    install_ports(r, pr, events, 'M24')
    gcode = r.printer.lookup_object('gcode')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    position = list(r.printer.lookup_object('gcode_move').gcode_position)
    seen = {}
    def old_pause(gcmd):
        old = r.obj.resume_transaction.pending
        assert old.pause_in_progress
        seen['old'] = old
        if scope_loss == 'replacement':
            new = PauseRecord(old.generation, 0, None, None, None,
                              r.obj._fault_sequence, r.obj.error_revision)
            new.job_identity = r.obj._job_identity()
            r.obj.resume_transaction.pending = new
            seen['new'] = new
        else:
            r.obj._clear_job('test cancellation')
        gcode.run_script_from_command('M25')
        seen['tail'] = True
        gcode.run_script_from_command('G1 X91 Y92')
    r.printer.lookup_object('gcode_macro PAUSE').on_call = old_pause
    r.run('PAUSE')
    assert 'tail' not in seen, 'old PAUSE must unwind at its native command after scope loss'
    assert r.printer.lookup_object('gcode_move').gcode_position == position
    assert not seen['old'].pause_in_progress
    if scope_loss == 'replacement':
        new = seen['new']
        assert r.obj.resume_transaction.pending is new
        assert not new.vendor_pause_attempted
        assert new.interruption_state is None and new.resume_state_error is None
    else:
        assert r.obj.resume_transaction.pending is None


@pytest.mark.parametrize('entry', ['M24', 'BASE_RESUME'])
@pytest.mark.parametrize('loss', ['replacement', 'cancel', 'fault'])
def test_native_release_unwinds_old_scope_before_reconciling(rig, tmp_path, entry, loss):
    from tests.klipper.test_recovery_track2 import paused_job
    from openace.binding.resume import PauseRecord
    from openace.interfaces.faults import OpenACEFault, UNIT_COMMUNICATION
    # This test isolates handoff scope. Real loading/replay is tested above.
    r, pr, events = paused_job(rig, tmp_path)
    install_ports(r, pr, events, entry)
    gcode = r.printer.lookup_object('gcode')
    seen = {}
    def vendor(gcmd):
        old = r.obj.resume_transaction.pending
        seen['old'] = old
        if loss == 'replacement':
            new = PauseRecord(old.generation, 0, None, None, None,
                              r.obj._fault_sequence, r.obj.error_revision)
            new.job_identity = r.obj._job_identity()
            r.obj.resume_transaction.pending = new
            seen['new'] = new
        elif loss == 'cancel':
            # Cancellation cleanup may yield before print_stats catches up.
            r.obj._clear_job('test cancellation')
            assert not r.obj.job_active and r.obj.resume_transaction.pending is None
        else:
            r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION,
                               'new fault before native release', unit='ace0'))
        gcode.run_script_from_command(entry)
        seen['tail'] = True
    gcode.register_command('RESUME', None)
    gcode.register_command('RESUME', lambda gcmd: r.obj.resume_transaction.run(gcmd, vendor))
    r.run('RESUME')
    assert 'tail' not in seen
    assert not r.obj.resume_transaction.running
    if loss == 'replacement':
        assert r.obj.resume_transaction.pending is seen['new']
        assert not seen['new'].handoff_hold
    elif loss == 'fault':
        assert r.obj.resume_transaction.pending is seen['old']
        assert r.obj._pending_fault is not None and pr.is_paused
    else:
        assert not r.obj.job_active, 'old release must not adopt the cancelled job'
        assert r.obj.resume_transaction.pending is None


@pytest.mark.parametrize('homed', ['', 'xy', None])
def test_missing_return_axis_reference_stays_paused_then_corrected_resume_continues(rig, tmp_path, monkeypatch, homed):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    install_ports(r, pr, events, 'M24')
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    sd.run_sd_line(gcode, 'G1 X20 Y30 Z5')
    r.run('PAUSE')
    record = r.obj.resume_transaction.pending
    reads = []
    toolhead = r.printer.lookup_object('toolhead')
    def status(eventtime):
        reads.append(eventtime)
        return {'homed_axes': homed, 'extruder': 'extruder'}
    monkeypatch.setattr(toolhead, 'get_status', status, raising=False)
    r.run('RESUME')
    assert reads, 'fresh homing evidence is required before vendor physical actions'
    assert pr.is_paused and r.obj.resume_transaction.pending is record
    assert 'vendor_resume' not in events and not record.handoff_interrupted
    assert 'hom' in record.resume_state_error.lower()
    assert r.obj.coordinator.buffer_status() == {}
    assert not r.obj.units['ace0'].driver.stop_obligations()
    # Model externally restored target reference, not an automatic home.
    monkeypatch.setattr(toolhead, 'get_status', lambda t: {'homed_axes': 'xyz', 'extruder': 'extruder'})
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.get_status(0)['assist']['h0']['state'] == 'enabled'
    assert events.count('vendor_resume') == 1
    assert r.printer.lookup_object('gcode_move').gcode_position[:3] == [20., 30., 5.]
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


def test_failed_return_metadata_stops_restored_assist_before_command_returns(rig, tmp_path):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    install_ports(r, pr, events, 'M24')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    r.run('PAUSE')
    record = r.obj.resume_transaction.pending
    value = record.resume_states['PAUSE_STATE'].pop('base_position')
    r.run('RESUME')
    assert pr.is_paused and r.obj.resume_transaction.pending is record
    assert 'vendor_resume' not in events
    assert r.obj.coordinator.buffer_status() == {}
    assert not r.obj.units['ace0'].driver.stop_obligations()
    record.resume_states['PAUSE_STATE']['base_position'] = value
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert r.obj.store.loaded.get('h0').verified
    assert events.count('vendor_resume') == 1
    r.printer.lookup_object('virtual_sdcard').run_sd_line(r.printer.lookup_object('gcode'), 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


def test_native_homing_read_safety_error_survives_and_stops_prepared_assist(rig, tmp_path, monkeypatch):
    from tests.klipper.fake_klippy import FakeCommandError
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    install_ports(r, pr, events, 'M24')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    r.run('PAUSE')
    record = r.obj.resume_transaction.pending
    safety = FakeCommandError('native safety reading return reference')
    def fail(t):
        raise safety
    monkeypatch.setattr(r.printer.lookup_object('toolhead'), 'get_status', fail)
    with pytest.raises(FakeCommandError) as raised:
        r.run('RESUME')
    assert raised.value is safety
    assert pr.is_paused and r.obj.resume_transaction.pending is record
    assert 'vendor_resume' not in events
    assert r.obj.coordinator.buffer_status() == {}
    assert not r.obj.resume_transaction.running


@pytest.mark.parametrize('failure', ['stop_refused', 'cleanup_internal', 'cleanup_safety'])
def test_failed_preparation_retains_stop_failure_then_corrected_resume_continues(rig, tmp_path, monkeypatch, failure):
    from openace.interfaces.types import OpResult
    from tests.klipper.fake_klippy import FakeCommandError
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    install_ports(r, pr, events, 'M24')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    r.run('PAUSE')
    record = r.obj.resume_transaction.pending
    value = record.resume_states['PAUSE_STATE'].pop('base_position')
    coordinator = r.obj.coordinator
    driver = r.obj.units['ace0'].driver
    real_stop, real_stop_buffers = driver.stop, coordinator.stop_buffers
    safety = FakeCommandError('native safety during prepared-assist cleanup')
    if failure == 'stop_refused':
        monkeypatch.setattr(driver, 'stop', lambda slot, op, **kw: OpResult(False, op, 'injected stop refusal'))
    else:
        def fail(reason, **kwargs):
            if kwargs.get('owner_ids') is not None:
                raise safety if failure == 'cleanup_safety' else RuntimeError('injected cleanup error')
            return real_stop_buffers(reason, **kwargs)
        monkeypatch.setattr(coordinator, 'stop_buffers', fail)
    if failure == 'cleanup_safety':
        with pytest.raises(FakeCommandError) as raised:
            r.run('RESUME')
        assert raised.value is safety
    else:
        r.run('RESUME')
    assert pr.is_paused and r.obj.resume_transaction.pending is record
    assert 'vendor_resume' not in events and not r.obj.resume_transaction.running
    owner = coordinator.buffer_status()['h0']
    assert owner['state'] == 'uncertain'
    assert coordinator.stop_pending['ace0']
    assert 'STOP_UNCONFIRMED' in r.obj.get_status(0)['recovery']['blocking_flags']
    monkeypatch.setattr(driver, 'stop', real_stop)
    monkeypatch.setattr(coordinator, 'stop_buffers', real_stop_buffers)
    record.resume_states['PAUSE_STATE']['base_position'] = value
    # RB-28 (Invariant S): the uncertain assist kept its slot as the head's source, so recovery settles
    # the head by its sensor; nobody is asked what is in it.
    r.run('OPENACE_RECOVER HEAD=h0')
    assert not coordinator.stop_pending.get('ace0')
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, '\n'.join(r.printer.lookup_object('gcode').responses[-8:])
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.get_status(0)['assist']['h0']['state'] == 'enabled'
    assert events.count('vendor_resume') == 1
    r.printer.lookup_object('virtual_sdcard').run_sd_line(r.printer.lookup_object('gcode'), 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


@pytest.mark.parametrize('cleanup_safety', [False, True])
def test_original_homing_safety_error_survives_cleanup_failure(rig, tmp_path, monkeypatch, cleanup_safety):
    from tests.klipper.fake_klippy import FakeCommandError
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    install_ports(r, pr, events, 'M24')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    r.run('PAUSE')
    original = FakeCommandError('original homing read safety')
    secondary = FakeCommandError('secondary cleanup safety') if cleanup_safety else RuntimeError('secondary cleanup internal')
    def read(t):
        raise original
    monkeypatch.setattr(r.printer.lookup_object('toolhead'), 'get_status', read)
    real_stop = r.obj.coordinator.stop_buffers
    def fail(reason, **kwargs):
        if kwargs.get('owner_ids') is not None:
            raise secondary
        return real_stop(reason, **kwargs)
    monkeypatch.setattr(r.obj.coordinator, 'stop_buffers', fail)
    with pytest.raises(FakeCommandError) as raised:
        r.run('RESUME')
    assert raised.value is original
    assert pr.is_paused and not r.obj.resume_transaction.running
    assert 'vendor_resume' not in events
    assert r.obj.coordinator.buffer_status()['h0']['state'] == 'uncertain'
    assert r.obj.coordinator.stop_pending['ace0']


def test_native_safety_from_inner_assist_stop_is_not_swallowed(rig, tmp_path, monkeypatch):
    from tests.klipper.fake_klippy import FakeCommandError
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    install_ports(r, pr, events, 'M24')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    r.run('PAUSE')
    record = r.obj.resume_transaction.pending
    record.resume_states['PAUSE_STATE'].pop('base_position')
    c = r.obj.coordinator
    real = c._confirmed_stop
    safety = FakeCommandError('native safety in assist stop wait')
    def confirmed(unit, slot, op, *args, **kwargs):
        if op.startswith('buffer-off'):
            raise safety
        return real(unit, slot, op, *args, **kwargs)
    monkeypatch.setattr(c, '_confirmed_stop', confirmed)
    with pytest.raises(FakeCommandError) as raised:
        r.run('RESUME')
    assert raised.value is safety
    assert pr.is_paused and r.obj.resume_transaction.pending is record
    assert c.buffer_status()['h0']['state'] == 'uncertain'
    assert c.stop_pending['ace0'] and 'vendor_resume' not in events
    assert not r.obj.resume_transaction.running


@pytest.fixture(autouse=True)
def _replay_policy(replay_start_policy):
    """RB-14: these tests cover the start-macro replay path; the hold is in test_start_hold.py."""
