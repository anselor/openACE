"""Storage refusal in a running file must remain correctable without cancellation."""
from tests.klipper.klipper_helpers import remembered
from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer


def test_pre_motion_storage_refusal_repaired_then_resume_loads_and_continues(rig, tmp_path, caplog):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    saved = r.printer.lookup_object('save_variables')
    moves = len(r.device.moves)
    saved.fail_next = 'injected disk full'
    sd.run_sd_line(gcode, 'T0')
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.required_tool == 0
    assert len(r.device.moves) == moves, 'persistence refusal occurred after filament motion'
    assert 'fix persistence' in '\n'.join(gcode.responses)
    assert 'injected disk full' in caplog.text
    # The simulated storage fault is one-shot; persistence is writable again.
    r.run('OPENACE_RECOVER HEAD=h0')
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert r.obj.store.loaded.get('h0').verified
    assert len(r.device.moves) > moves
    sd.run_sd_line(gcode, 'G1 X9 Y10')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [9., 10.]


def test_final_save_warning_keeps_print_running_then_current_load_is_persisted(rig, tmp_path):
    from tests.klipper.test_loaded_persistence import saved_load
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    saved = r.printer.lookup_object('save_variables')
    park = r.printer.lookup_object('gcode_macro _OPENACE_ZRU_PURGE')   # after the in-transit write
    original = park.on_call
    def park_and_lose_storage(command):
        if original is not None:
            original(command)
        saved.fail_next = 'injected final load write failure'
    park.on_call = park_and_lose_storage
    # RB-25 learns the slot's head distance right after the commit, and that (successful) write carries
    # the current record; this test is about the failed write alone, so nothing else writes here.
    r.obj.coordinator.config.save_slot_distances = None
    sd.run_sd_line(gcode, 'T0')
    assert r.obj.store.loaded.get('h0').verified
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert 'could not be saved' in r.obj.last_error
    assert saved_load(r)['state'] != 'loaded', 'failed write reported fictitious persisted load'
    sd.run_sd_line(gcode, 'G1 X15 Y16')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [15., 16.]
    park.on_call = original
    # Recovery's explicit source attestation writes the CURRENT physical record,
    # not a stale pre-failure document. No mandatory pause is invented here.
    remembered(r.obj, 'h0', 'ace0', 0)
    r.run('OPENACE_RECOVER HEAD=h0')
    assert saved_load(r)['state'] == 'loaded'
    assert saved_load(r)['destination']['slot'] == 0
    sd.run_sd_line(gcode, 'T0')
    sd.run_sd_line(gcode, 'G1 X17 Y18')
    assert not pr.is_paused and r.obj.store.loaded.get('h0').verified
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [17., 18.]
