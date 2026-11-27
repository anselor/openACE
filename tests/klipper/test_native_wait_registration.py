"""Saved upstream registration+wait characterization, not installed-fork qualification.

Registration, extended parsing, mux selection, commands, and wait body are executed
from saved upstream files. The fixture bridges native CommandError to FakeCommandError
so composed OpenACE carriers share the dispatcher's error base, as in real Klipper.
Motion, temperature sensors, reactor, and SD ingress remain emulator ports.
No arbitrary lambda wraps the native wait: register_command receives its bound method;
register_mux_command receives the same method as its SENSOR leaf.
"""
import importlib.util
from pathlib import Path
import pytest
from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer, START_LINE
from tests.klipper.fake_klippy import FakeCommandError
from openace.interfaces.faults import OpenACEFault, UNIT_COMMUNICATION

SOURCE = Path(__file__).parent / 'fixtures' / 'native_wait_20261012'

def module(name):
    spec = importlib.util.spec_from_file_location('review_native_'+name, SOURCE/(name+'.py'))
    result = importlib.util.module_from_spec(spec); spec.loader.exec_module(result)
    return result


def install_native_dispatch(r):
    upstream = module('gcode')
    upstream.GCodeCommand.error = FakeCommandError
    upstream.GCodeDispatch.error = FakeCommandError
    old = r.printer.lookup_object('gcode')
    dispatch = upstream.GCodeDispatch.__new__(upstream.GCodeDispatch)
    dispatch.printer = r.printer
    dispatch.is_fileinput = False; dispatch.is_printer_ready = True
    dispatch.mutex = old.get_mutex()
    dispatch.output_callbacks = [old.responses.append]
    dispatch.base_gcode_handlers = {}
    dispatch.ready_gcode_handlers = dict(old._handlers)
    dispatch.gcode_handlers = dispatch.ready_gcode_handlers
    dispatch.mux_commands = {}; dispatch.gcode_help = dict(old.help); dispatch.status_commands = {}
    dispatch.responses = old.responses
    dispatch.run = dispatch.run_script
    # Existing preconstructed emulator primitive closures share the same command
    # table. The START/body/wait paths below use the real native dispatcher/parser.
    old._handlers = dispatch.ready_gcode_handlers
    r.printer.add_object('gcode', dispatch)
    r.obj.gcode = dispatch; r.obj.printer_actions.gcode = dispatch
    return dispatch, upstream


def native_case(rig,tmp_path,chain,sensor):
    r=rig(); r.setup_map()
    dispatch, upstream = install_native_dispatch(r)
    pr,events,path=vendor_printer(r,tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"'%path)
    heaters = module('heaters')
    native = heaters.PrinterHeaters.__new__(heaters.PrinterHeaters)
    native.printer=r.printer; native.heaters={'extruder':sensor}; native._get_temp=lambda t:'T:200/230'
    r.printer.add_object('heaters',native)
    dispatch.register_command('TEMPERATURE_WAIT',None)
    if chain=='direct':
        dispatch.register_command('TEMPERATURE_WAIT',native.cmd_TEMPERATURE_WAIT)
    else:
        dispatch.register_mux_command('TEMPERATURE_WAIT','SENSOR','extruder',native.cmd_TEMPERATURE_WAIT)
    # Verify real native registration's closure retains the exact method/owner.
    registered=dispatch.ready_gcode_handlers['TEMPERATURE_WAIT']
    assert registered.__code__.co_filename == str(SOURCE/'gcode.py')
    if chain=='direct':
        bound = dict(zip(registered.__code__.co_freevars,[c.cell_contents for c in registered.__closure__]))['origfunc']
    else:
        bound = dispatch.mux_commands['TEMPERATURE_WAIT'][1]['extruder']
    assert bound.__self__ is native and bound.__func__ is heaters.PrinterHeaters.cmd_TEMPERATURE_WAIT
    r.obj.heater.install()
    def body(gcmd):
        dispatch.run_script_from_command('TEMPERATURE_WAIT SENSOR=extruder MINIMUM=229 MAXIMUM=231')
        dispatch.run_script_from_command('G1 E20')
    r.printer.lookup_object('gcode_macro START_PRINT').on_call=body
    return r,pr,dispatch,native,events


@pytest.mark.parametrize('chain',['direct','mux'])
def test_real_native_registration_completes_valid_wait(chain,rig,tmp_path):
    class Sensor:
        def get_temp(self,t):return 230.,230.
    r,pr,gcode,native,events=native_case(rig,tmp_path,chain,Sensor())
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,START_LINE)
    assert 'G1 E20' in r.printer.lookup_object('gcode_move').log


@pytest.mark.parametrize('chain',['direct','mux'])
def test_fault_inside_real_native_wait_unwinds_before_old_extrusion(chain,rig,tmp_path):
    reads=[]; host=[]
    class Sensor:
        def get_temp(self,t):
            reads.append(t)
            if len(reads)==2:
                host[0]._latch_fault(OpenACEFault(UNIT_COMMUNICATION,'fault inside qualified native chain',unit='ace0'))
            if len(reads)>5:raise RuntimeError('bounded proof: qualified native chain ignored filament fault')
            return 200.,230.
    r,pr,gcode,native,events=native_case(rig,tmp_path,chain,Sensor());host.append(r.obj)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,START_LINE)
    assert pr.is_paused and r.obj.resume_transaction.pending is not None
    assert 'G1 E20' not in r.printer.lookup_object('gcode_move').log
    assert len(reads)<=5


@pytest.mark.parametrize('chain',['direct','mux'])
def test_native_sensor_error_keeps_identity_with_coincident_latch(chain,rig,tmp_path):
    error=FakeCommandError('native sensor safety'); host=[]; reads=[]
    class Sensor:
        def get_temp(self,t):
            reads.append(t)
            if len(reads)==2:
                host[0]._latch_fault(OpenACEFault(UNIT_COMMUNICATION,'coincident own fault',unit='ace0'))
                raise error
            return 200.,230.
    r,pr,gcode,native,events=native_case(rig,tmp_path,chain,Sensor());host.append(r.obj)
    with pytest.raises(FakeCommandError) as raised:r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,START_LINE)
    assert raised.value is error
    assert 'G1 E20' not in r.printer.lookup_object('gcode_move').log


@pytest.mark.parametrize('kind',['invalid_sensor','custom_leaf'])
def test_native_mux_rejects_invalid_or_runs_custom_leaf_unchanged(kind,rig,tmp_path):
    reads=[]
    class Sensor:
        def get_temp(self,t):reads.append(t);return 230.,230.
    r,pr,gcode,native,events=native_case(rig,tmp_path,'mux',Sensor())
    error=FakeCommandError('custom leaf refusal'); calls=[]
    if kind=='custom_leaf':
        def custom(gcmd):calls.append(gcmd.get('SENSOR'));raise error
        gcode.register_mux_command('TEMPERATURE_WAIT','SENSOR','custom',custom)
    def body(gcmd):
        gcode.run_script_from_command('TEMPERATURE_WAIT SENSOR=custom MINIMUM=229 MAXIMUM=231')
        gcode.run_script_from_command('G1 E20')
    r.printer.lookup_object('gcode_macro START_PRINT').on_call=body
    with pytest.raises(FakeCommandError) as raised:r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,START_LINE)
    if kind=='custom_leaf':assert raised.value is error and calls==['custom']
    else:assert "not valid for SENSOR" in str(raised.value)
    assert reads==[] and 'G1 E20' not in r.printer.lookup_object('gcode_move').log


def test_custom_wrapper_stays_opaque_and_is_not_bypassed(rig,tmp_path):
    class Sensor:
        def get_temp(self,t):return 230.,230.
    r,pr,gcode,native,events=native_case(rig,tmp_path,'direct',Sensor())
    calls=[]
    def opaque(gcmd):
        calls.append('opaque wrapper called')
        return native.cmd_TEMPERATURE_WAIT(gcmd)
    gcode.register_command('TEMPERATURE_WAIT',None)
    gcode.register_command('TEMPERATURE_WAIT',opaque)
    captured=gcode.ready_gcode_handlers['TEMPERATURE_WAIT']
    command=gcode.create_gcode_command('TEMPERATURE_WAIT',
        'TEMPERATURE_WAIT SENSOR=extruder MINIMUM=229 MAXIMUM=231', {'SENSOR':'extruder'})
    assert r.obj.printer_actions._native_temperature_wait_owner(captured,command) is None
    r.obj.heater.install()
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,START_LINE)
    assert calls==['opaque wrapper called']

