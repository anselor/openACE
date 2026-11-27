"""Real composed park/mount outcome, protocol feed and corrected continuation."""
from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer


def test_park_loses_mount_after_invalidation_then_corrected_resume_loads_and_continues(rig,tmp_path):
    r=rig();r.setup_map()
    pr,events,path=vendor_printer(r,tmp_path)
    gcode=r.printer.lookup_object('gcode')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"'%path)
    park=r.printer.lookup_object('gcode_macro _OPENACE_ZRU_PARK')
    dock=r.printer.lookup_object('filament_switch_sensor docked0')
    park.on_call=lambda gcmd:dock.set(True)
    before=len(r.device.moves)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,'T0')
    record=r.obj.resume_transaction.pending
    assert pr.is_paused and record is not None and record.required_tool==0
    assert r.obj.store.loaded.get('h0').state=='unknown'
    assert not r.device.moves[before:]
    r.run('RESUME')
    assert pr.is_paused and r.obj.resume_transaction.pending is record
    assert 'vendor_resume' not in events
    park.on_call=None;dock.set(False)
    r.run('OPENACE_RECOVER HEAD=h0')
    assert r.obj.store.loaded.get('h0').verified_empty
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.store.loaded.get('h0').destination==r.obj.store.default_map.get(0)
    assert r.device.moves[before:]
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2]==[7.,8.]
