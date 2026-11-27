"""A file may deliberately turn off the active nozzle before its next heat or EOF."""
from tests.klipper.test_full_extra import rig
from tests.klipper.test_wm_staged_resume_operational import actual_wm_resume
import pytest


@pytest.mark.parametrize('cold', [False, True])
def test_file_off_then_pause_can_continue_to_next_native_heat(rig, tmp_path, cold):
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    # Compose the modeled upstream extruder setter explicitly, just as this
    # fixture composes native M109. Keep the production routing/checkpoint wrapper.
    gcode.register_command('M104', None)
    gcode.register_command('M104', r.obj.heater.make_wrapper(
        'M104', r.printer.lookup_object('extruder').cmd_M104))
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(gcode, 'M104 S0')
    assert native.heaters['extruder'].base.target == 0., (
        r.printer.lookup_object('toolhead').get_status(r.printer.get_reactor().monotonic()),
        gcode.responses[-4:])
    if cold:
        native.heaters['extruder'].base.current = 40.
    assert r.obj._verified_pause(gcode.create_gcode_command('PAUSE', 'PAUSE', {}))
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.print_intent['heaters']['extruder'] == 0.
    # The general readiness rule remains strict. Only the captured target's
    # declared off-safe continuation gets the narrower exception.
    destination = r.obj.store.default_map.get(0)
    assert r.obj.coordinator.resume_destination_problems(destination)
    before = r.printer.lookup_object('gcode_move').log.count('G1 E-2 F900')
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, '\n'.join(gcode.responses[-6:])
    assert native.heaters['extruder'].base.target == 0., 'RESUME replaced intentional OFF with recovery heat'
    after = r.printer.lookup_object('gcode_move').log.count('G1 E-2 F900')
    assert after == before + (0 if cold else 1), 'cold target did not preserve native guarded E semantics'
    sd.run_sd_line(gcode, 'M109 S220')
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert native.heaters['extruder'].base.target == 220.
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]
