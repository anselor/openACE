"""Fresh host restart cannot borrow an old in-memory continuation record."""
from tests.klipper.klipper_helpers import remembered
from pathlib import Path
from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer


def test_fresh_paused_host_requires_mapping_tool_and_original_evidence(rig, tmp_path):
    first = rig()
    first.setup_map()
    pr, events, path = vendor_printer(first, tmp_path)
    first.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    first.printer.lookup_object('virtual_sdcard').run_sd_line(first.printer.lookup_object('gcode'), 'T0')
    first.obj.lifecycle._install_pause_entries()
    first.run('PAUSE')
    original_record = first.obj.resume_transaction.pending
    assert original_record.required_tool == 0 and pr.is_paused
    saved_path = first.printer.lookup_object('save_variables').path
    identity = first.obj.store.identities['ace0:0']
    first.close()
    assert Path(saved_path).exists()
    fresh = rig()
    assert fresh.printer.lookup_object('save_variables').path == saved_path
    assert fresh.obj.store.identities['ace0:0'] == identity
    assert fresh.obj.store.default_map.get(0) == first.obj.store.default_map.get(0)
    pr2, events2, path2 = vendor_printer(fresh, tmp_path)
    assert fresh.obj.resume_transaction.pending is None
    stats = fresh.printer.lookup_object('print_stats')
    stats.set_current_file(path2)
    stats.note_pause()
    sd = fresh.printer.lookup_object('virtual_sdcard')
    sd.select(path2)
    # Vendor/power-loss port reports paused, but does NOT import the previous
    # Python record, its selected tool, targets or saved gcode coordinates.
    pr2.is_paused = pr2.pause_command_sent = pr2.suspended = True
    fresh.run('RESUME')
    # AUD-05 A5: the print is on the current default map at once (nothing to type). Without the
    # original pause evidence (audit item 8, open) the printer's resume still does not run.
    assert fresh.obj._job_established
    assert fresh.obj.get_status(0)['job']['restored_from'] == 'default_map'
    assert pr2.is_paused and 'vendor_resume' not in events2
    fresh.run('RESUME')
    assert pr2.is_paused and 'vendor_resume' not in events2
    responses = '\n'.join(fresh.printer.lookup_object('gcode').responses)
    assert 'required tool' in responses or 'original' in responses, responses
    assert fresh.obj.resume_transaction.pending is not original_record

    fresh.printer.lookup_object('filament_switch_sensor filament0').set(True)
    remembered(fresh.obj, 'h0', 'ace0', 0)
    fresh.run('OPENACE_RECOVER HEAD=h0')
    fresh.run('OPENACE_SELECT TOOL=0')
    assert fresh.obj.store.loaded.get('h0').verified
    assert fresh.obj._current_tool == 0
    moves = len(fresh.device.moves)
    fresh.run('RESUME')
    assert pr2.is_paused and 'vendor_resume' not in events2
    assert all(move[1] == 0 for move in fresh.device.moves[moves:]), 'missing metadata issued finite feed/retract'
    assert not fresh.obj.coordinator.buffer_owners, 'failed continuation left persistent assist running'
    final = '\n'.join(fresh.printer.lookup_object('gcode').responses[-5:])
    assert 'required tool is not established; select the intended tool' not in final, final
    assert 'original' in final or 'coordinate' in final, final
