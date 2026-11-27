"""Normal heater communication-loss paths; no runtime source mutation/proxy attacks.

Saved upstream heater loops and real GCodeDispatch execute. The heater adapter only
bridges emulator heater naming/check_busy signature to the native public API. WM+
M109 is rendered from the local macros.cfg reference, not an installed printer.
A reactor timer closes the actual PTY driver while heating; ordinary auto-reopen
and RECOVER handle correction. Temperature ramps remain an emulator model.
"""
import jinja2
import pytest
import time
from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer, START_LINE
from tests.klipper.fake_klippy import FakeGCodeMacro
from tests.klipper.macro_harness import load_macros, Status
from tests.klipper.test_native_wait_registration import install_native_dispatch, module

from pathlib import Path
WM=str(Path(__file__).parent/'fixtures'/'wm_heater_contract_20261012.cfg')


def setup(rig,tmp_path):
    r=rig();r.setup_map()
    gcode,upstream=install_native_dispatch(r)
    pr,events,path=vendor_printer(r,tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"'%path)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,START_LINE)
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.coordinator.buffer_status()['h0']['state']=='enabled'
    oldheaters=r.printer.lookup_object('heaters')
    oldheaters.ramp_c_per_s=1.
    # The native loop yields a full virtual second. Pace the modeled reactor in
    # small slices so PTY background IO gets wall time too; do not manufacture
    # communication timeouts by running the emulator clock ahead of its thread.
    reactor = r.printer.get_reactor()
    pause = reactor.pause
    def paced_pause(waketime):
        while reactor.monotonic() + .02 < waketime:
            pause(reactor.monotonic() + .02)
            time.sleep(.001)
        return pause(waketime)
    reactor.pause = paced_pause
    native_module=module('heaters')
    class Heater(native_module.Heater):
        def __init__(self,base):self.base=base;self.polls=[];self.printer=r.printer
        def set_temp(self,value):self.base.set_temp(value)
        def get_temp(self,time):
            value=self.base.get_status(time)
            return value['temperature'],value['target']
        def check_busy(self,time):
            self.polls.append(time)
            temperature,target=self.get_temp(time)
            return abs(target-temperature)>1.
    class NativeHeaters(native_module.PrinterHeaters):
        def heater(self,name):return oldheaters.heater(name)
        def set_temperature(self,heater,temp,wait=False):
            # FakeExtruder's equivalent M109 public API passes the heater name.
            if isinstance(heater,str):heater=self.heaters[heater]
            return super().set_temperature(heater,temp,wait)
    native=NativeHeaters.__new__(NativeHeaters)
    native.printer=r.printer;native.has_started=True
    native.heaters={name:Heater(heater) for name,heater in oldheaters.heaters.items()}
    native.gcode_id_to_sensor={'T':native.heaters['extruder']}
    r.printer.add_object('heaters',native)
    gcode.register_command('TEMPERATURE_WAIT',None)
    gcode.register_command('TEMPERATURE_WAIT',native.cmd_TEMPERATURE_WAIT)
    row=load_macros(WM)['M109']
    env=jinja2.Environment('{%','%}','{','}')
    template=env.from_string(row['gcode'])
    macro=FakeGCodeMacro('M109')
    def wm_body(gcmd):
        active=r.printer.lookup_object('toolhead').get_extruder().get_name()
        printer=Status({'toolhead':{'extruder':active},'save_variables':{'variables':
                       {'box_modify_t%d'%i:i for i in range(4)}}})
        rendered=template.render(printer=printer,params=gcmd.get_command_parameters())
        gcode.run_script_from_command(rendered)
    macro.on_call=wm_body
    r.printer.add_object('gcode_macro M109',macro)
    gcode.register_command('M109',None);gcode.register_command('M109',macro.cmd)
    # Native SET_HEATER_TEMPERATURE applies exactly the rendered physical name.
    gcode.register_command('SET_HEATER_TEMPERATURE',None)
    gcode.mux_commands.pop('SET_HEATER_TEMPERATURE',None)
    for name,heater in native.heaters.items():
        gcode.register_mux_command('SET_HEATER_TEMPERATURE','HEATER',name,heater.cmd_SET_HEATER_TEMPERATURE)
    r.obj.heater.install()
    # The shared rig leaves T ownership with the vendor; compose the actual routed
    # heater facade explicitly, as existing file-heater integration tests do.
    prev=gcode.register_command('M109',None)
    gcode.register_command('M109',r.obj.heater.make_wrapper('M109',prev))
    return r,pr,gcode,native,events


def lose_driver_during_wait(r):
    reactor=r.printer.get_reactor();old=r.obj.units['ace0'].driver
    def loss(time):
        old.close('ordinary communication loss during heat wait')
        return reactor.NEVER
    reactor.register_timer(loss,reactor.monotonic()+.2)
    return reactor.monotonic()


def test_addressed_native_m109_stops_waiting_promptly_on_communication_fault(rig,tmp_path):
    r,pr,gcode,native,events=setup(rig,tmp_path)
    start=lose_driver_during_wait(r)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,'M109 T0 S230')
    elapsed=r.printer.get_reactor().monotonic()-start
    assert pr.is_paused and r.obj.resume_transaction.pending is not None
    assert elapsed<=2., ('old native loop completed thermal wait before consuming communication fault',elapsed,native.heaters['extruder'].polls)
    r.run('OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0')
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert native.heaters['extruder'].base.target==230.
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2]==[7.,8.]


def test_plain_wm_m109_fault_remains_resumable_file_command(rig,tmp_path):
    r,pr,gcode,native,events=setup(rig,tmp_path)
    lose_driver_during_wait(r)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,'M109 S230')
    assert pr.is_paused and r.obj.resume_transaction.pending is not None
    assert r.obj.resume_transaction.pending.replay['macro']=='M109'
    assert r.obj.resume_transaction.pending.replay['raw']=='S230'
    r.run('OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0')
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert native.heaters['extruder'].base.target==230.
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2]==[7.,8.]


def test_wm_m109_inside_start_unwinds_then_corrected_resume_continues_file(rig,tmp_path):
    r,pr,gcode,native,events=setup(rig,tmp_path)
    def start_body(gcmd):gcode.run_script_from_command('T0\nM109 S230\nG1 E20')
    r.printer.lookup_object('gcode_macro START_PRINT').on_call=start_body
    lose_driver_during_wait(r)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,START_LINE)
    assert pr.is_paused and 'G1 E20' not in r.printer.lookup_object('gcode_move').log
    r.run('OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0')
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert native.heaters['extruder'].base.target==230.
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode,'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2]==[7.,8.]


def test_second_disconnect_during_heat_replay_stays_paused_then_continues(rig, tmp_path):
    r, pr, gcode, native, events = setup(rig, tmp_path)
    lose_driver_during_wait(r)
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(gcode, 'M109 S230')
    r.run('OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0')
    reactor = r.printer.get_reactor()
    old = r.obj.units['ace0'].driver
    losses = []
    def lose_on_replayed_heat(eventtime):
        if native.heaters['extruder'].base.target == 230.:
            losses.append(eventtime)
            old.close('second communication loss during replayed heat')
            return reactor.NEVER
        return eventtime + .1
    reactor.register_timer(lose_on_replayed_heat, reactor.monotonic() + .1)
    r.run('RESUME')
    assert len(losses) == 1
    assert pr.is_paused and r.obj.resume_transaction.pending is not None
    assert r.obj.resume_transaction.pending.replay['macro'] == 'M109'
    assert 'vendor_resume' not in events
    r.run('OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0')
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert native.heaters['extruder'].base.target == 230.
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


from tests.klipper.fake_klippy import FakeCommandError
from openace.interfaces.faults import OpenACEFault, UNIT_COMMUNICATION

@pytest.mark.parametrize('command, sample', [('M109 T0 S230', 'check_busy'), ('M109 S230', 'get_temp')])
def test_native_thermal_error_with_coincident_communication_fault(command, sample, rig, tmp_path):
    r, pr, gcode, native, events = setup(rig, tmp_path)
    error = FakeCommandError('native thermal safety failure at heater sample')
    def failing_sample(*args, **kwargs):
        r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, 'communication loss at heater sample', unit='ace0'))
        raise error
    setattr(native.heaters['extruder'], sample, failing_sample)
    with pytest.raises(FakeCommandError) as raised:
        r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, command)
    assert raised.value is error
    assert r.obj.resume_transaction.pending is not None
    assert r.obj.resume_transaction.pending.internal_error_id is None
    assert 'vendor_resume' not in events


def test_completed_heat_is_reestablished_after_later_filament_correction(rig, tmp_path):
    r, pr, gcode, native, events = setup(rig, tmp_path)
    lose_driver_during_wait(r)
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(gcode, 'M109 T0 S230')
    r.run('OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0')
    # Complete actual heat replay, but interrupt preparation before vendor release.
    r.obj._resuming = True
    try:
        assert r.obj._replay_interrupted_start(gcode.create_gcode_command('RESUME', 'RESUME', {}))
    finally:
        r.obj._resuming = False
    assert r.obj.resume_transaction.pending.replay['replayed']
    assert native.heaters['extruder'].base.target == 230.
    # The operator's correction uses ordinary loading heat. Completed heat is
    # repeatable readiness, unlike completed extrusion/wipe physical receipts.
    r.obj.heater_primitive.heat_physical(0, 210., True)
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert native.heaters['extruder'].base.target == 230.
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


def test_wm_wait_window_does_not_trigger_loading_heat_after_file_heat(rig, tmp_path):
    r, pr, gcode, native, events = setup(rig, tmp_path)
    lose_driver_during_wait(r)
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(gcode, 'M109 S230')
    r.run('OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0')
    macro = r.printer.lookup_object('gcode_macro M109')
    original = macro.on_call
    def heater_at_wm_window_edge(gcmd):
        # A real WM wait accepts S-2.5, whereas the core readiness band is 2.
        # Pin that ordinary thermal reading so the unsafe post-heat reselect
        # cannot disappear merely because another poll warmed it farther.
        if r.obj._resuming:
            base = native.heaters['extruder'].base
            base.owner.advance_to(r.printer.get_reactor().monotonic())
            base.current = 227.5
        original(gcmd)
    macro.on_call = heater_at_wm_window_edge
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert native.heaters['extruder'].base.target == 230.
    assert native.heaters['extruder'].base.current >= 228.
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


@pytest.mark.parametrize('native_error', [False, True])
def test_final_readiness_wait_handles_fault_without_releasing_file(native_error, rig, tmp_path):
    r, pr, gcode, native, events = setup(rig, tmp_path)
    lose_driver_during_wait(r)
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(gcode, 'M109 S230')
    r.run('OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0')
    macro = r.printer.lookup_object('gcode_macro M109')
    original = macro.on_call
    def window_edge(gcmd):
        if r.obj._resuming:
            base = native.heaters['extruder'].base
            base.owner.advance_to(r.printer.get_reactor().monotonic())
            base.current = 227.5
        original(gcmd)
    macro.on_call = window_edge
    heater = native.heaters['extruder']
    check_busy = heater.check_busy
    failures = []
    error = FakeCommandError('native safety error during final readiness wait')
    def fail_during_extra_wait(eventtime):
        busy = check_busy(eventtime)
        # Rendered WM M109 waits through get_temp. check_busy is the extra
        # native readiness wait, after its accepted temperature-window sample.
        if r.obj._resuming and heater.base.target == 230. and not failures:
            failures.append(eventtime)
            r.obj.units['ace0'].driver.close('communication loss during final readiness wait')
            if native_error:
                raise error
        return busy
    heater.check_busy = fail_during_extra_wait
    if native_error:
        with pytest.raises(FakeCommandError) as raised:
            r.run('RESUME')
        assert raised.value is error
    else:
        r.run('RESUME')
    assert len(failures) == 1
    assert pr.is_paused and r.obj.resume_transaction.pending is not None
    assert r.obj.resume_transaction.pending.internal_error_id is None
    assert 'vendor_resume' not in events
    if not native_error:
        r.run('OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0')
        r.run('RESUME')
        assert not pr.is_paused and r.obj.resume_transaction.pending is None
        assert heater.base.target == 230.
        sd.run_sd_line(gcode, 'G1 X7 Y8')
        assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]
