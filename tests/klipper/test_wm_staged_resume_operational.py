"""Operational captured WM+ RESUME through native dispatch and real PTY loss.

Captured template bodies execute through saved native GCodeDispatch and its native
heater loops; ACE communication loss closes the real PTY driver. Motion/SD/fans,
persistence and reactor are emulator ports. The stock WM macro has only a combined
post-wipe M400 barrier, so baseline physical-phase tests expose that combined
barrier, not independently proved E-only completion. No fake qualified stage plan,
no successful selection/recovery workflow stub, no source mutation guard tests.
"""
import ast
from pathlib import Path
from types import SimpleNamespace
import jinja2
import pytest
from tests.klipper.test_full_extra import rig
from tests.klipper.test_m190_continuation import setup_bed
from tests.klipper.fake_klippy import FakeGCodeMacro, FakeCommandError
from tests.klipper.macro_harness import load_macros, Status

SOURCE = Path(__file__).parent / 'fixtures' / 'wm_resume_contract_20261012.cfg'


def actual_wm_resume(rig, tmp_path):
    r, pr, gcode, native, events, bed = setup_bed(rig, tmp_path)
    rows = load_macros(SOURCE)
    env = jinja2.Environment('{%', '%}', '{', '}')
    variables = {'thr_number': 2, 'wipe_position': [-13., 240.], 'probe_tool': 0}
    variables.update({'box_modify_t%d'%i: i for i in range(4)})
    variables.update({'box_modify_t%d_backup'%i: i for i in range(4)})
    saved = r.printer.lookup_object('save_variables')
    saved.allVariables.update(variables)
    # Add the status API absent in FakeSaveVariables, preserving its real
    # file-backed command/persistence rather than replacing that workflow.
    saved.get_status = lambda t: {'variables': dict(saved.allVariables)}
    fans = {'fan': .5, 'fan_generic auxiliary_fan': .25}
    for name in fans:
        r.printer.add_object(name, SimpleNamespace(get_status=lambda t, name=name: {'speed': fans[name]}))
    config = r.printer.lookup_object('configfile')._settings
    config.setdefault('idle_timeout', {})['timeout'] = 600.
    config.setdefault('extruder', {})['min_extrude_temp'] = 170.
    config['gcode_macro m190'] = {'gcode': rows['M190']['gcode']}
    r.printer.add_object('gcode_macro _WMP_RECOVERY_BEGIN', SimpleNamespace(
        get_status=lambda t: {'active': False}))
    macros = {}
    def status():
        now = r.printer.get_reactor().monotonic()
        values = {'save_variables': {'variables': dict(saved.allVariables)},
                  'configfile': {'settings': config},
                  'toolhead': r.printer.lookup_object('toolhead').get_status(now),
                  'print_stats': r.printer.lookup_object('print_stats').get_status(now),
                  'bed_mesh': {'profile_name': 'wmp_print'},
                  'gcode_macro _WMP_RECOVERY_BEGIN': {'active': False}}
        values.update({name: h.base.get_status(now) for name, h in native.heaters.items()})
        values.update({name: {'speed': speed} for name, speed in fans.items()})
        values.update({'gcode_macro '+name: macro.variables for name, macro in macros.items()})
        return Status(values)
    def fail(message):
        raise FakeCommandError(message)
    for name in ('RESUME', 'E_axis_move', 'WIPE_NOZZLE', 'M106', 'M24'):
        row = rows[name]
        macro = FakeGCodeMacro(name, row['gcode'], row['variables'])
        template = env.from_string(row['gcode'])
        def body(gcmd, macro=macro, template=template):
            context = dict(macro.variables)
            context.update(printer=status(), params=gcmd.get_command_parameters(),
                           rawparams=gcmd.get_raw_command_parameters(),
                           action_emergency_stop=fail, action_raise_error=fail)
            gcode.run_script_from_command(template.render(context))
        macro.on_call = body
        macros[name] = macro
        r.printer.add_object('gcode_macro '+name, macro)
        config['gcode_macro '+name.lower()] = {'gcode': row['gcode']}
        if name != 'RESUME':
            gcode.register_command(name.upper(), None)
            gcode.register_command(name.upper(), macro.cmd)
    # These are individual emulator device/persistence ports, not successful
    # selection/recovery workflow replacements. Native waits remain unchanged.
    def save(gcmd):
        saved.cmd_SAVE_VARIABLE(gcmd)
    def fan(gcmd):
        fans['fan'] = gcmd.get_float('S', 0.) / 255.
    def generic_fan(gcmd):
        fans['fan_generic '+gcmd.get('FAN')] = gcmd.get_float('SPEED')
    def native_m24(gcmd):
        r.printer.lookup_object('virtual_sdcard').do_resume()
        r.printer.lookup_object('print_stats').note_start()
    for name, handler in [('SAVE_VARIABLE', save), ('M99106', fan),
                          ('SET_FAN_SPEED', generic_fan), ('M9924', native_m24),
                          ('CLEAR_PAUSE', pr.cmd_CLEAR_PAUSE),
                          ('M118', lambda g: g.respond_info(g.get_raw_command_parameters())),
                          ('SET_IDLE_TIMEOUT', lambda g: g.get_float('TIMEOUT'))]:
        gcode.register_command(name, None)
        gcode.register_command(name, handler)
    previous = gcode.register_command('M24', None)
    gcode.register_command('M24', r.obj.lifecycle._make_m24_wrapper(previous))
    gcode.register_command('RESUME', None)
    gcode.register_command('RESUME', lambda g: r.obj.resume_transaction.run(g, macros['RESUME'].cmd))
    # Establish sliced220 through actual rendered M109/native wait before
    # first-pause capture (initial shared START heater port leaves load210).
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, 'M109 S220')
    # Establish an ordinary paused print with exact first-interruption intent.
    bed.set_temp(55.); bed.current = 55.
    macros['RESUME'].variables.update(resume_temperature0=220., resume_temperature1=0.,
                                     resume_bed=55., fan=127.5, afan=63.75, airfan=0.)
    assert r.obj._verified_pause(gcode.create_gcode_command('PAUSE', 'PAUSE', {}))
    r.printer.lookup_object('gcode_move').log.clear()
    return r, pr, gcode, native, events


def tail_counts(r):
    log = r.printer.lookup_object('gcode_move').log
    return log.count('G1 E-2 F900'), log.count('G0 Y275.0 F12000')


def complete_after_correction(r, pr, gcode):
    r.run('OPENACE_RECOVER HEAD=h0 CONFIRM=1 UNIT=ace0 SLOT=0')
    r.run('RESUME')
    record = r.obj.resume_transaction.pending
    assert not pr.is_paused and record is None, (
        'corrected RESUME remains held', gcode.responses[-12:],
        record.continuation.status() if record and record.continuation else None)
    assert tail_counts(r) == (1, 4)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


def test_actual_wm_resume_heat_loss_then_corrected_continuation(rig, tmp_path):
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    # Ordinary correction heat differs from frozen original220. Ensure the
    # real native vendor wait yields instead of starting already at220.
    native.set_temperature(native.heaters['extruder'], 210., True)
    old = r.obj.units['ace0'].driver
    reactor = r.printer.get_reactor(); losses = []
    def lose_in_vendor_heat(now):
        # Preparation's loading heat is210; frozen WM resume heat is220.
        if r.obj.resume_transaction.handoff_boundary is not None and native.heaters['extruder'].base.target == 220.:
            losses.append(now); old.close('ACE loss during actual WM RESUME heat')
            return reactor.NEVER
        return now + .1
    reactor.register_timer(lose_in_vendor_heat, reactor.monotonic() + .1)
    r.run('RESUME')
    assert len(losses) == 1 and pr.is_paused, (losses, pr.is_paused, native.heaters['extruder'].base.target, gcode.responses[-12:])
    assert tail_counts(r) == (0, 0)
    complete_after_correction(r, pr, gcode)


def test_actual_wm_completed_physical_tail_barrier_loss_then_skip_once(rig, tmp_path):
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    toolhead = r.printer.lookup_object('toolhead')
    original = toolhead.wait_moves; losses = []
    def physical_barrier():
        original()
        if tail_counts(r) == (1, 4) and not losses:
            losses.append(r.printer.get_reactor().monotonic())
            r.obj.units['ace0'].driver.close('ACE loss at completed WM E/wipe barrier')
            r.printer.get_reactor().pause(r.printer.get_reactor().monotonic() + .05)
    toolhead.wait_moves = physical_barrier
    r.run('RESUME')
    assert losses and pr.is_paused
    assert tail_counts(r) == (1, 4)
    complete_after_correction(r, pr, gcode)


def test_actual_wm_barrier_native_safety_preserves_identity(rig, tmp_path):
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    toolhead = r.printer.lookup_object('toolhead'); original = toolhead.wait_moves
    error = FakeCommandError('native motion barrier safety failure')
    def physical_barrier():
        original()
        if tail_counts(r) == (1, 4):
            r.obj.units['ace0'].driver.close('coincident ACE loss at failed physical barrier')
            raise error
    toolhead.wait_moves = physical_barrier
    with pytest.raises(FakeCommandError) as raised:
        r.run('RESUME')
    assert raised.value is error
    assert pr.is_paused and r.obj.resume_transaction.pending is not None


@pytest.mark.parametrize('safety', [False, True])
def test_stage_uses_shared_action_exception_priority(rig, tmp_path, safety):
    from klipper.extras.openace_printer_base import ScriptFailure
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    target = r.obj.printer_actions
    command = gcode.create_gcode_command('RESUME', 'RESUME', {})
    stage = next(s for s in target.resume_continuation_plan({}, 'h0').stages
                 if s.name == 'retract')
    internal = RuntimeError('unexpected physical helper error')
    barrier = FakeCommandError('independent native barrier safety') if safety else None
    target._run_script_outcome = lambda *a: ScriptFailure(
        'physical helper failed', 'unknown', internal, barrier, submitted=True)
    record = r.obj.resume_transaction.pending
    with pytest.raises(type(barrier or internal)) as raised:
        target.run_resume_stage(stage, command, 'h0', record.print_intent, record.resume_states)
    assert raised.value is (barrier or internal)


def test_a_configured_external_recovery_owner_keeps_the_resume_opaque_while_its_recovery_runs(rig, tmp_path):
    """GEN-02 (owner, 2026-11-29: no screen product names in openACE): which component owns power-loss
    recovery is the `[openace] external_recovery_macro` setting. While that macro reads active, the
    printer's resume is not split; with no owner configured, nothing is consulted."""
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    target = r.obj.printer_actions
    assert target.resume_continuation_plan({}, 'h0') is not None
    r.obj.config.external_recovery_macro = '_OTHER_RECOVERY'
    r.printer.add_object('gcode_macro _other_recovery', SimpleNamespace(get_status=lambda t: {'active': True}))
    assert target.resume_continuation_plan({}, 'h0') is None
