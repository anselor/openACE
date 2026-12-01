"""Deferred formal pause must serialize with G-code and belong to a live pause episode."""
import pytest
from tests.klipper.test_recovery_track2 import paused_job
from tests.klipper.test_full_extra import rig  # noqa: F401


@pytest.mark.parametrize('phase', ['native_pause', 'assist_off'])
def test_deferred_pause_does_not_swallow_native_safety_in_helpers(rig, tmp_path, monkeypatch, phase):
    from tests.klipper.fake_klippy import FakeCommandError
    r, pr, events = paused_job(rig, tmp_path)
    pr.cmd_RESUME(r.printer.lookup_object('gcode')._make_command('RESUME'))
    safety = FakeCommandError('native safety during ' + phase)
    def fail(*args, **kwargs): raise safety
    callbacks = []
    monkeypatch.setattr(r.printer.get_reactor(), 'register_async_callback', callbacks.append)
    r.obj._assist_fault('original filament notification')
    if phase == 'native_pause':
        monkeypatch.setattr(pr, 'cmd_PAUSE', fail)
    else:
        monkeypatch.setattr(r.obj.coordinator, 'stop_buffers', fail)
    with pytest.raises(FakeCommandError) as raised:
        callbacks[-1](r.printer.get_reactor().monotonic())
    assert raised.value is safety
    assert r.printer.lookup_object('virtual_sdcard').must_pause_work
    assert r.obj.resume_transaction.pending is not None
    assert r.obj._assist_pause_pending is None


@pytest.mark.parametrize('hold_fails', [False, True])
def test_deferred_vendor_pause_safety_error_propagates_after_native_suspend(rig, tmp_path, monkeypatch, hold_fails):
    from tests.klipper.fake_klippy import FakeCommandError
    from tests.klipper.test_start_boundary import vendor_printer, START_LINE
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    safety = FakeCommandError('native motion safety error during vendor park')
    def broken_park(gcmd): raise safety
    monkeypatch.setattr(r.printer.lookup_object('gcode_macro PAUSE'), 'on_call', broken_park)
    if hold_fails:
        def broken_hold(*args): raise RuntimeError('motion hold bookkeeping failed')
        monkeypatch.setattr(r.obj.coordinator, 'hold_external_printer_motion', broken_hold)
    callbacks = []
    reactor = r.printer.get_reactor()
    real_register = reactor.register_async_callback
    monkeypatch.setattr(reactor, 'register_async_callback', callbacks.append)
    r.obj._assist_fault('original filament notification')
    monkeypatch.setattr(reactor, 'register_async_callback', real_register)
    with pytest.raises(FakeCommandError) as raised:
        callbacks[-1](reactor.monotonic())
    assert raised.value is safety
    record = r.obj.resume_transaction.pending
    sd = r.printer.lookup_object('virtual_sdcard')
    assert pr.is_paused and (sd.must_pause_work or not sd.is_active())
    assert 'vendor PAUSE failed' in record.resume_state_error
    assert not record.pause_in_progress and r.obj._assist_pause_pending is None
    if not hold_fails:
        assert r.obj.coordinator.operation_manager.motion_holds()


def test_deferred_pause_cannot_park_during_shutdown_delivery_yield(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    pr.cmd_RESUME(r.printer.lookup_object('gcode')._make_command('RESUME'))
    callbacks, parks = [], []
    monkeypatch.setattr(r.printer.get_reactor(), 'register_async_callback', callbacks.append)
    r.obj._assist_fault('fault queued before disconnect')
    monkeypatch.setattr(r.obj, '_pause_print_for_fault', lambda *args: parks.append(args))
    # Shutdown delivery yields before devices are closed. A previously queued
    # formal-pause actor must already have lost permission to dispatch G-code.
    monkeypatch.setattr(r.obj, '_on_shutdown_abort',
                        lambda reason: callbacks[-1](r.printer.get_reactor().monotonic()))
    r.obj._shut_down_background('klippy:disconnect')
    assert parks == []
    assert r.obj._assist_pause_pending is None


def test_successful_same_job_resume_invalidates_original_deferred_pause(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    pr.cmd_RESUME(gcode._make_command('RESUME'))
    callbacks = []
    monkeypatch.setattr(r.printer.get_reactor(), 'register_async_callback', callbacks.append)
    r.obj._assist_fault('one filament fault')
    assert len(callbacks) == 1
    r.obj._pause_print_for_fault('one filament fault')  # synchronous checkpoint completed pause
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    before = list(events)
    callbacks[0](r.printer.get_reactor().monotonic())
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert events == before


def test_deferred_pause_never_dispatches_or_waits_while_gcode_mutex_is_busy(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    pr.cmd_RESUME(gcode._make_command('RESUME'))
    callbacks, stopped = [], []
    monkeypatch.setattr(r.printer.get_reactor(), 'register_async_callback', callbacks.append)
    monkeypatch.setattr(r.obj.coordinator, 'stop_buffers', lambda reason, **kwargs: stopped.append(reason))
    class Mutex:
        busy = True
        acquisitions = 0
        def test(self): return self.busy
        def __enter__(self):
            assert not self.busy, 'callback waited for a held mutex'
            self.acquisitions += 1
        def __exit__(self, *args): pass
    mutex = Mutex()
    monkeypatch.setattr(gcode, 'get_mutex', lambda: mutex, raising=False)
    r.obj._assist_fault('one filament fault')
    callbacks[0](r.printer.get_reactor().monotonic())
    assert stopped == [] and mutex.acquisitions == 0 and not pr.is_paused
    assert r.printer.lookup_object('virtual_sdcard').must_pause_work
    mutex.busy = False
    reactor = r.printer.get_reactor()
    reactor.pause(reactor.monotonic() + 0.3)
    assert pr.is_paused and stopped and mutex.acquisitions == 1


def test_fault_observed_after_external_pause_does_not_freeze_parked_position_or_off_heater(rig, tmp_path):
    r, pr, events = paused_job(rig, tmp_path)
    r.obj.resume_transaction.clear()  # external/native PAUSE can precede any openACE fault record
    r.printer.lookup_object('gcode').run_script_from_command('G1 X100 Y100 Z15')
    r.printer.lookup_object('extruder').get_heater().set_temp(0)
    r.obj._assist_fault('fault reported while already paused')
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.print_intent is None and record.interruption_state is None


def test_unknown_deferred_pause_error_is_contained_then_corrected_print_resumes(rig, tmp_path, monkeypatch):
    from tests.klipper.test_start_boundary import vendor_printer, START_LINE
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(gcode, 'G1 X20 Y30 Z5')
    callbacks = []
    real_register = r.printer.get_reactor().register_async_callback
    monkeypatch.setattr(r.printer.get_reactor(), 'register_async_callback', callbacks.append)
    r.obj._assist_fault('injected notification while printing')
    real_reconcile = r.obj._reconcile_print_state
    def broken_reconcile(): raise RuntimeError('formal pause implementation bug')
    monkeypatch.setattr(r.obj, '_reconcile_print_state', broken_reconcile)
    monkeypatch.setattr(r.printer.get_reactor(), 'register_async_callback', real_register)
    callbacks[-1](r.printer.get_reactor().monotonic())  # a reactor callback must not leak this error
    record = r.obj.resume_transaction.pending
    assert sd.must_pause_work and not r.printer.is_shutdown()
    assert record.internal_error_id is not None and not record.internal_retry_used
    assert r.obj.coordinator.operation_manager.motion_holds()
    assert 'formal pause implementation bug' in r.obj.last_error
    monkeypatch.setattr(r.obj, '_reconcile_print_state', real_reconcile)
    r.run('RESUME')
    assert not pr.is_paused and not sd.must_pause_work, '\n'.join(gcode.responses[-12:])
    assert r.obj.resume_transaction.pending is None
    assert not r.obj.coordinator.operation_manager.motion_holds()
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.get_status(0)['assist']['h0']['state'] == 'enabled'
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


@pytest.mark.parametrize('phase', ['lookup', 'test'])
def test_deferred_pause_mutex_implementation_errors_are_contained(rig, tmp_path, monkeypatch, phase):
    r, pr, events = paused_job(rig, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    pr.cmd_RESUME(gcode._make_command('RESUME'))
    callbacks = []
    monkeypatch.setattr(r.printer.get_reactor(), 'register_async_callback', callbacks.append)
    r.obj._assist_fault('original filament notification')
    def fail(): raise RuntimeError('mutex implementation bug')
    class BrokenMutex:
        test = staticmethod(fail)
    monkeypatch.setattr(gcode, 'get_mutex', fail if phase == 'lookup' else lambda: BrokenMutex())
    callbacks[-1](r.printer.get_reactor().monotonic())
    record = r.obj.resume_transaction.pending
    assert record.internal_error_id is not None
    assert r.printer.lookup_object('virtual_sdcard').must_pause_work
    assert r.obj.coordinator.operation_manager.motion_holds()
    assert r.obj._assist_pause_pending is None
    assert not r.printer.is_shutdown()


def test_shutdown_revokes_queued_native_suspend_retry(rig, tmp_path, monkeypatch):
    r, pr, events = paused_job(rig, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    pr.cmd_RESUME(gcode._make_command('RESUME'))
    sd.must_pause_work = False
    callbacks = []
    monkeypatch.setattr(r.printer.get_reactor(), 'register_async_callback', callbacks.append)
    monkeypatch.setattr(sd, 'is_cmd_from_sd', lambda: True)
    monkeypatch.setattr(pr, 'send_pause_command', lambda: None)
    assert not r.obj.native_suspension.request('native request failed before disconnect')
    assert len(callbacks) == 1
    assert r.obj.native_suspension.ticket is not None
    # The emergency-delivery yield must not run an obsolete suspension retry.
    monkeypatch.setattr(r.obj, '_on_shutdown_abort',
                        lambda reason: callbacks[0](r.printer.get_reactor().monotonic()))
    r.obj._shut_down_background('klippy:disconnect')
    assert r.obj.native_suspension.ticket is None
    assert not r.printer.is_shutdown()
