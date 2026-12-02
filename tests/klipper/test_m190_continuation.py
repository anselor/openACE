"""Captured WM+ M190 bed wait + actual PTY communication loss.

Saved native registration/parser and TEMPERATURE_WAIT loop run unchanged. Bed
sensor/ramp, M140 setter, reactor pacing, SD ingress and pause macro are emulator
ports; WM template is a captured local reference, not installed qualification.
No runtime source/handler mutation attacks.
"""
from tests.klipper.klipper_helpers import remembered
from pathlib import Path
import jinja2
from tests.klipper.test_full_extra import rig, replay_start_policy  # noqa: F401
from tests.klipper.test_m109_continuation import setup, lose_driver_during_wait
from tests.klipper.fake_klippy import FakeGCodeMacro
from tests.klipper.macro_harness import load_macros

WM = Path(__file__).parent / 'fixtures' / 'wm_resume_20261012.cfg'

def setup_bed(rig, tmp_path):
    r, pr, gcode, native, events = setup(rig, tmp_path)
    # Independent bed heater uses the same normal emulator thermal owner/ramp;
    # native lookup and native sensor wait receive a distinct heater object.
    base = native.heaters['extruder'].base.owner.heater('heater_bed')
    native.heaters['heater_bed'] = type(native.heaters['extruder'])(base)
    r.printer.add_object('heater_bed', base)
    gcode.register_mux_command('SET_HEATER_TEMPERATURE', 'HEATER', 'heater_bed',
                              native.heaters['heater_bed'].cmd_SET_HEATER_TEMPERATURE)
    def m140(gcmd):
        native.set_temperature(native.heaters['heater_bed'], gcmd.get_float('S', 0.), False)
    gcode.register_command('M140', None)
    gcode.register_command('M140', m140)
    template = jinja2.Environment('{%', '%}', '{', '}').from_string(load_macros(str(WM))['M190']['gcode'])
    macro = FakeGCodeMacro('M190')
    def body(gcmd):
        gcode.run_script_from_command(template.render(params=gcmd.get_command_parameters()))
    macro.on_call = body
    r.printer.add_object('gcode_macro M190', macro)
    gcode.register_command('M190', None)
    gcode.register_command('M190', macro.cmd)
    r.obj.heater.install()
    return r, pr, gcode, native, events, base


def test_standalone_file_wm_m190_disconnect_is_resumable(rig, tmp_path):
    r, pr, gcode, native, events, base = setup_bed(rig, tmp_path)
    start = lose_driver_during_wait(r)
    # Desired normal file behavior: return paused; do not send command_error to
    # virtual_sdcard, which native SD processing treats as a terminal print error.
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, 'M190 S60')
    assert pr.is_paused and r.obj.resume_transaction.pending is not None
    assert r.printer.get_reactor().monotonic() - start <= 2.
    assert r.obj.resume_transaction.pending.replay['macro'] == 'M190'
    remembered(r.obj, 'h0', 'ace0', 0)
    r.run('OPENACE_RECOVER HEAD=h0')
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert base.target == 60.
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


import pytest
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_start_boundary import START_LINE
from openace.interfaces.faults import OpenACEFault, UNIT_COMMUNICATION


@pytest.mark.parametrize('target', [0., 60.])
def test_fault_before_bed_macro_retains_completed_bed_intent_only(rig, tmp_path, target):
    r, pr, gcode, native, events, base = setup_bed(rig, tmp_path)
    r.obj.units['ace0'].driver.close('communication loss before bed command')
    assert r.wait(lambda: r.obj._pending_fault is not None)
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(gcode, 'M190 S%s' % target)
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.required_tool == 0
    assert record.replay['macro'] == 'M190'
    assert record.print_intent['heaters']['heater_bed'] == 0.
    original_nozzle = record.print_intent['heaters']['extruder']
    assert base.target == 0., 'the refused command heated before replay'
    remembered(r.obj, 'h0', 'ace0', 0)
    r.run('OPENACE_RECOVER HEAD=h0')
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert base.target == target
    assert record.print_intent['heaters']['heater_bed'] == target
    assert record.print_intent['heaters']['extruder'] == original_nozzle
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


def test_bed_wait_inside_start_retains_start_replay_and_no_purge_until_corrected(rig, tmp_path):
    r, pr, gcode, native, events, base = setup_bed(rig, tmp_path)
    macro = r.printer.lookup_object('gcode_macro START_PRINT')
    macro.on_call = lambda g: gcode.run_script_from_command('T0\nM190 S60\nM109 S230\nG1 E20')
    old = r.obj.units['ace0'].driver
    reactor = r.printer.get_reactor()
    losses = []
    def loss_in_bed_wait(eventtime):
        if base.target == 60.:
            losses.append(eventtime)
            old.close('communication loss inside startup bed wait')
            return reactor.NEVER
        return eventtime + .1
    reactor.register_timer(loss_in_bed_wait, reactor.monotonic() + .1)
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(gcode, START_LINE)
    assert losses and pr.is_paused
    assert r.obj.resume_transaction.pending.replay['macro'] == 'START_PRINT'
    assert 'G1 E20' not in r.printer.lookup_object('gcode_move').log
    remembered(r.obj, 'h0', 'ace0', 0)
    r.run('OPENACE_RECOVER HEAD=h0')
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert base.target == 60.
    assert native.heaters['extruder'].base.target == 230.
    assert r.printer.lookup_object('gcode_move').log.count('G1 E20') == 1
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


def test_native_bed_error_is_not_converted_to_recoverable_filament_fault(rig, tmp_path):
    r, pr, gcode, native, events, base = setup_bed(rig, tmp_path)
    error = FakeCommandError('native bed temperature safety failure')
    def failure(eventtime):
        r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, 'ACE loss at bed sample', unit='ace0'))
        raise error
    native.heaters['heater_bed'].get_temp = failure
    with pytest.raises(FakeCommandError) as raised:
        r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, 'M190 S60')
    assert raised.value is error
    assert r.obj.resume_transaction.pending is not None
    assert r.obj.resume_transaction.pending.internal_error_id is None
    assert 'vendor_resume' not in events


@pytest.fixture(autouse=True)
def _replay_policy(replay_start_policy):
    """RB-14: these tests cover the start-macro replay path; the hold is in test_start_hold.py."""
