"""Partial purge with target-owned barrier failure, outside native macro dispatch."""
from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer
from tests.klipper.test_native_wait_registration import install_native_dispatch


def test_native_partial_purge_unknown_barrier_corrected_then_continues(rig, tmp_path):
    r = rig()
    r.setup_map()
    gcode, upstream = install_native_dispatch(r)
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    sd = r.printer.lookup_object('virtual_sdcard')
    actions = r.obj.printer_actions
    purge = r.printer.lookup_object('gcode_macro ' + actions.macros['purge'])
    original = purge.on_call
    toolhead = r.printer.lookup_object('toolhead')
    wait_moves = toolhead.wait_moves
    blocked = [False]
    issued = []
    def partial(command):
        gcode.run_script_from_command('G1 E2 F120')
        issued.append('partial')
        blocked[0] = True
        # Return normally through real GCodeDispatch. The failure occurs only
        # in the target's completion barrier, not inside a native helper body.
    def barrier():
        if blocked[0]:
            raise RuntimeError('injected target motion completion unavailable')
        return wait_moves()
    toolhead.wait_moves = barrier
    purge.on_call = partial
    sd.run_sd_line(gcode, 'T0')
    record = r.obj.resume_transaction.pending
    assert issued == ['partial'] and pr.is_paused
    assert not r.printer.is_shutdown()
    assert record.required_tool == 0 and record.internal_error_id is not None
    assert r.obj.coordinator.operation_manager.motion_hold_reasons()
    moves = len(r.device.moves)
    r.run('RESUME')
    assert pr.is_paused and r.obj.resume_transaction.pending is record
    assert len(r.device.moves) == moves and not record.internal_retry_used
    assert not r.printer.is_shutdown()
    blocked[0] = False
    toolhead.wait_moves = wait_moves
    purge.on_call = original
    r.printer.lookup_object('filament_switch_sensor filament0').set(False)
    r.run('OPENACE_RECOVER HEAD=h0')
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert record.internal_retry_used and record.internal_resolved
    assert r.obj.store.loaded.get('h0').verified
    assert not r.obj.coordinator.operation_manager.motion_hold_reasons()
    assert r.obj.last_error is None and not r.printer.is_shutdown()
    sd.run_sd_line(gcode, 'G1 X25 Y26')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [25., 26.]
