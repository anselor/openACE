"""Replay intent and dispatch ordering; native-loop proofs are separate."""
from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer, START_LINE
from tests.klipper.fake_klippy import FakeGCodeMacro
from openace.interfaces.faults import OpenACEFault, UNIT_COMMUNICATION


def test_temperature_wait_replay_restores_frozen_target_before_waiting(rig,tmp_path):
    r=rig();r.setup_map()
    pr,events,path=vendor_printer(r,tmp_path)
    gcode=r.printer.lookup_object('gcode')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"'%path);r.run(START_LINE)
    r.obj.heater_primitive.heat_physical(0,230.,True)
    macro=FakeGCodeMacro('RESUME',variables={'resume_temperature0':230.,'resume_temperature1':0.})
    r.printer.add_object('gcode_macro RESUME',macro)
    def vendor_resume(gcmd):
        r.obj.heater_primitive.heat_physical(0,macro.variables['resume_temperature0'],True)
        gcode.run_script_from_command('RESTORE_GCODE_STATE NAME=PAUSE MOVE=1')
        pr.cmd_RESUME(gcmd)
    gcode.register_command('RESUME',None)
    gcode.register_command('RESUME',lambda gcmd:r.obj.resume_transaction.run(gcmd,vendor_resume))
    reads=[]
    class Sensor:
        def get_temp(self,eventtime):
            state=r.printer.lookup_object('extruder').get_heater().get_status(eventtime)
            reads.append((state['temperature'],state['target']))
            if len(reads)>10:
                raise RuntimeError('bounded proof: replay waits on loading target instead of print intent')
            return state['temperature'],state['target']
    def wait(gcmd):
        # A target must be restored before the original wait handler executes.
        current, target = Sensor().get_temp(r.printer.get_reactor().monotonic())
        assert target == 230., 'consumed wait was replayed against recovery loading heat'
        assert gcmd.get_float('MINIMUM') == 229.
        assert gcmd.get_float('MAXIMUM') == 231.
    gcode.register_command('TEMPERATURE_WAIT',None)
    gcode.register_command('TEMPERATURE_WAIT',wait)
    r.obj.heater.install()
    r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION,'fault before file wait',unit='ace0'))
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,'TEMPERATURE_WAIT SENSOR=extruder MINIMUM=229 MAXIMUM=231')
    record=r.obj.resume_transaction.pending
    assert pr.is_paused and record is not None
    assert record.print_intent['heaters']['extruder']==230.
    assert record.replay['macro']=='TEMPERATURE_WAIT'
    # A real correction may change the heater to the filament's loading target.
    r.obj.heater_primitive.heat_physical(0,210.,True)
    r.run('RESUME')
    assert not pr.is_paused, (r.printer.lookup_object('gcode').responses[-8:],reads)
    assert r.obj.resume_transaction.pending is None
    assert r.printer.lookup_object('extruder').get_heater().target==230.
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2]==[7.,8.]


def test_wait_target_port_preserves_explicit_zero(rig):
    r = rig()
    heater = r.printer.lookup_object('extruder').get_heater()
    heater.set_temp(210.)
    r.obj.printer_actions.restore_wait_target('extruder', {'heaters': {'extruder': 0.}})
    assert heater.target == 0.
    assert r.printer.lookup_object('heaters').calls[-1] == ('extruder', 0., False)


def test_nonheater_wait_does_not_invent_heat(rig):
    r = rig()
    heaters = r.printer.lookup_object('heaters')
    before = list(heaters.calls)
    r.obj.printer_actions.restore_wait_target('temperature_sensor chamber', {'heaters': {}})
    assert heaters.calls == before


import pytest


@pytest.mark.parametrize('intent', [None, {'heaters': {}}, {'heaters': {'extruder': float('nan')}},
                                   {'heaters': {'extruder': -1.}}])
def test_missing_or_invalid_original_target_refuses_before_heating(rig, intent):
    r = rig()
    heaters = r.printer.lookup_object('heaters')
    before = list(heaters.calls)
    with pytest.raises(ValueError, match='original print target'):
        r.obj.printer_actions.restore_wait_target('extruder', intent)
    assert heaters.calls == before


def test_invalid_replay_wait_is_validated_before_any_target_restore(rig):
    from tests.klipper.fake_klippy import FakeCommandError
    r = rig()
    gcode = r.printer.lookup_object('gcode')
    heater = r.printer.lookup_object('extruder').get_heater()
    heater.set_temp(210.)
    native = FakeCommandError('native range invalid')
    def validate(gcmd):
        assert heater.target == 210.
        assert gcmd.get_float('MAXIMUM') < gcmd.get_float('MINIMUM')
        raise native
    gcode.register_command('TEMPERATURE_WAIT', None)
    gcode.register_command('TEMPERATURE_WAIT', validate)
    r.obj.heater.install()
    with r.obj.heater.collect_replay_targets(wait_intent={'heaters': {'extruder': 230.}}):
        with pytest.raises(FakeCommandError) as raised:
            r.run('TEMPERATURE_WAIT SENSOR=extruder MINIMUM=250 MAXIMUM=200')
    assert raised.value is native and heater.target == 210.


def test_nested_replay_wait_keeps_newly_completed_heat_target(rig):
    r = rig()
    gcode = r.printer.lookup_object('gcode')
    heater = r.printer.lookup_object('extruder').get_heater()
    calls = []
    def wait(gcmd):
        calls.append(heater.target)
        assert heater.target == 230.
    gcode.register_command('TEMPERATURE_WAIT', None)
    gcode.register_command('TEMPERATURE_WAIT', wait)
    r.obj.heater.install()
    with r.obj.heater.collect_replay_targets():
        r.obj.heater_primitive.heat_physical(0, 230., False)
        r.run('TEMPERATURE_WAIT SENSOR=extruder MINIMUM=229 MAXIMUM=231')
    assert calls == [230.]
