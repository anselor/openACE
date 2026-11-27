"""Cold OFF file+ACE loss+checkpoint replay; actual target and PTY recovery."""
from tests.klipper.test_full_extra import rig
from tests.klipper.test_wm_staged_resume_operational import actual_wm_resume


def test_cold_off_survives_fault_checkpoint_replay_without_loading_heat(rig, tmp_path):
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    r.run('RESUME')
    assert not pr.is_paused
    gcode.register_command('M104', None)
    gcode.register_command('M104', r.obj.heater.make_wrapper('M104', r.printer.lookup_object('extruder').cmd_M104))
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(gcode, 'M104 S0')
    assert native.heaters['extruder'].base.target == 0.
    native.heaters['extruder'].base.current = 40.
    before = r.printer.lookup_object('gcode_move').log.count('G1 E-2 F900')
    r.obj.units['ace0'].driver.close('ordinary ACE loss after cold file OFF')
    assert r.wait(lambda: r.obj._pending_fault is not None)
    sd.run_sd_line(gcode, 'OPENACE_CHECKPOINT')
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.print_intent['heaters']['extruder'] == 0.
    assert record.replay['macro'] == 'OPENACE_CHECKPOINT'
    r.run('OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0')
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert native.heaters['extruder'].base.target == 0.
    after = r.printer.lookup_object('gcode_move').log.count('G1 E-2 F900')
    assert after == before, 'checkpoint replay heated cold OFF head and enabled resume extrusion'
    sd.run_sd_line(gcode, 'M109 S220')
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]
