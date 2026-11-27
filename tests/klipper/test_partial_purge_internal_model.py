"""Modeled target D4 cleanup and error-generation tests.

FakeGCode lets a helper RuntimeError reach the target. Real GCodeDispatch would
invoke shutdown for such an unknown helper exception, which MUST remain safety
handling. These tests do not qualify recoverable native macro exceptions; the
native external-barrier continuation test supplies the operational proof.
"""
import pytest
from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer


@pytest.mark.parametrize('barrier_unknown, storage_warning', [(False, False), (True, False), (False, True)])
def test_partial_purge_internal_failure_corrected_then_real_resume(rig, tmp_path, barrier_unknown, storage_warning):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    actions = r.obj.printer_actions
    purge = r.printer.lookup_object('gcode_macro ' + actions.macros['purge'])
    original = purge.on_call
    issued = []
    toolhead = r.printer.lookup_object('toolhead')
    wait_moves = toolhead.wait_moves
    blocked = [False]
    def barrier():
        if blocked[0]:
            raise RuntimeError('injected motion completion unavailable')
        return wait_moves()
    toolhead.wait_moves = barrier
    def partial(command):
        gcode.run_script_from_command('G1 E2 F120')
        blocked[0] = barrier_unknown
        issued.append('partial')
        raise RuntimeError('injected purge implementation fault after motion')
    purge.on_call = partial
    sd.run_sd_line(gcode, 'T0')
    record = r.obj.resume_transaction.pending
    assert issued == ['partial'] and pr.is_paused
    assert record.required_tool == 0 and record.internal_error_id is not None
    assert r.obj.store.loaded.get('h0').state == 'unknown'
    assert not r.obj.units['ace0'].driver.stop_obligations()
    if barrier_unknown:
        assert r.obj.coordinator.operation_manager.motion_hold_reasons()
        moves = len(r.device.moves)
        r.run('RESUME')
        assert pr.is_paused and r.obj.resume_transaction.pending is record
        assert len(r.device.moves) == moves
        assert r.obj.coordinator.operation_manager.motion_hold_reasons()
        assert not record.internal_retry_used
    blocked[0] = False
    toolhead.wait_moves = wait_moves
    purge.on_call = original
    r.printer.lookup_object('filament_switch_sensor filament0').set(False)
    r.run('OPENACE_RECOVER HEAD=h0')
    if storage_warning:
        park = r.printer.lookup_object('gcode_macro ' + actions.macros['purge'])   # after the in-transit write
        original_park = park.on_call
        def failed_final_write(command):
            if original_park is not None:
                original_park(command)
            r.printer.lookup_object('save_variables').fail_next = 'injected unrelated storage warning'
        park.on_call = failed_final_write
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert record.internal_retry_used and record.internal_resolved
    assert r.obj.store.loaded.get('h0').verified
    sd.run_sd_line(gcode, 'G1 X19 Y20')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [19., 20.]

    if storage_warning:
        assert 'injected unrelated storage warning' in r.obj.last_error
    else:
        assert r.obj.last_error is None, 'resolved purge fault remained as a stale label'
