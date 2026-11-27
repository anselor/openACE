"""Render the captured WM+ contract before replacing its opaque handoff.

Thermal/native commands below are instantaneous recording ports. These tests
establish template order and modal semantics, not motion completion or hardware.
"""
from pathlib import Path
import hashlib
import ast
import shlex

import pytest

from tests.klipper.macro_harness import MacroHarness, default_printer, load_macros
from tests.klipper.macro_harness import MacroError, Status


FIXTURE = Path(__file__).parent / 'fixtures' / 'wm_resume_contract_20261012.cfg'
HASHES = {
    'RESUME': 'f9576944ca8ef9572f5650bca06712ffe2f4d251acb874fcd393a6f81d4b7ad3',
    'E_axis_move': '0ce073e297d0667343180e4d176df4cfa616794107b0f31900ece92383e1483c',
    'WIPE_NOZZLE': '64e99bf2845613dc9595b8c20e14013d38e3fda0a55837ee079b44130ee25613',
    'M106': 'cc28211e30b0ee6013efe24134328b8f69cd63b8bfacaf9bd20504e7d74d93a3',
    'M24': '3e4d45749da66f8f5c77d86f6abd5e0df2a177a9eadf6f40af64cd2db2b90422',
    'M190': '2085a4d0b675fb982ff7df78959a6d65cf6ee2938792ec54b71a753213503bf9',
}


class ResumeHarness(MacroHarness):
    PORTS = {'M118', 'M140', 'SET_HEATER_TEMPERATURE', 'TEMPERATURE_WAIT',
             'SAVE_VARIABLE', 'SET_IDLE_TIMEOUT', 'M99106', 'SET_FAN_SPEED',
             'CLEAR_PAUSE', 'M9924'}

    def _run_macro(self, name, params, rawparams):
        macro = self.macros[name]
        context = dict(macro['variables'])
        def emergency(reason):
            self.lines.append('EMERGENCY: ' + reason)
            raise MacroError(reason)
        context.update(printer=Status(self.printer), params=params, rawparams=rawparams,
                       action_emergency_stop=emergency,
                       action_raise_error=lambda reason: emergency(reason),
                       action_respond_info=lambda reason: '')
        self.script(self.env.from_string(macro['gcode']).render(context))

    def run(self, line):
        line = line.strip()
        command = line.split(None, 1)[0] if line.strip() else ''
        if command in ('M106', 'M190', 'M24'):
            # Klipper's traditional command parser accepts S128/P2 without '=';
            # the generic macro harness's extended-param parser does not.
            self.lines.append(line)
            self._run_macro(command, self._params(line.split()[1:]), line.partition(' ')[2])
            return
        if command not in self.PORTS:
            return super().run(line)
        self.lines.append(line)
        params = self._params(shlex.split(line)[1:])
        if command == 'SET_HEATER_TEMPERATURE':
            self.printer[params['HEATER']]['target'] = float(params['TARGET'])
        elif command == 'TEMPERATURE_WAIT':
            # The dedicated binding/reactor tests own wait and interruption evidence.
            self.printer[params['SENSOR']]['temperature'] = self.printer[params['SENSOR']]['target']
        elif command == 'SAVE_VARIABLE':
            self.printer['save_variables']['variables'][params['VARIABLE']] = ast.literal_eval(params['VALUE'])
        elif command == 'M140':
            self.printer['heater_bed']['target'] = float(params['S'])


def harness():
    printer = default_printer()
    printer['print_stats']['state'] = 'paused'
    printer['print_stats']['filename'] = 'model.gcode'
    printer['gcode_macro _WMP_RECOVERY_BEGIN'] = {'active': False}
    printer['bed_mesh'] = {'profile_name': 'wmp_print'}
    printer['heater_bed'] = {'temperature': 55., 'target': 55.}
    printer['extruder1'] = {'temperature': 210., 'target': 210.}
    printer['fan_generic air_fan'] = {'speed': 0.}
    printer['configfile']['settings']['idle_timeout'] = {'timeout': 600}
    printer['save_variables']['variables'].update(
        thr_number=2, wipe_position=[-13., 240.],
        **{'box_modify_t%d_backup' % i: value for i, value in enumerate([1, 0, 2, 3])})
    result = ResumeHarness({name.upper(): row for name, row in load_macros(FIXTURE).items()}, printer)
    result.script('G90\nM82\nSAVE_GCODE_STATE NAME=PAUSE')
    return result


def test_captured_sources_match_reviewed_contract_without_repo_dependency():
    for name, row in load_macros(FIXTURE).items():
        source = '\n'.join(line.strip() for line in row['gcode'].splitlines() if line.strip())
        assert hashlib.sha256(source.encode()).hexdigest() == HASHES[name]


@pytest.mark.parametrize('parameter,expected', [('', -2.), (' E=2.9', -2.), (' E=0', 0.), (' E=bad', 0.)])
def test_resume_integer_retract_and_modal_return(parameter, expected):
    h = harness()
    h.script('G91\nM82')  # correction changed modes while paused
    h.run('RESUME' + parameter)
    assert h.e_moves() == [expected]
    extrusion = next(move for move in h.moves if 'E' in move)
    assert not extrusion['absolute_extrude']
    xy = [move for move in h.moves if 'X' in move or 'Y' in move]
    assert all(move['absolute_coordinates'] for move in xy)
    assert xy[-1]['Y'] == 200.
    assert h.absolute_coord and h.absolute_extrude  # original PAUSE state restored
    assert h.lines[-4:] == ['RESTORE_GCODE_STATE NAME=PAUSE MOVE=1 MOVE_SPEED=60', 'CLEAR_PAUSE', 'M24', 'M9924']


def test_heat_mapping_and_fan_order_match_physical_tail():
    h = harness()
    h.macros['RESUME']['variables'].update(fan=128.9, afan=64.9, airfan=32.9)
    h.run('RESUME')
    e = h.lines.index('G1 E-2 F900')
    assert h.lines.index('TEMPERATURE_WAIT SENSOR=extruder1 MINIMUM=237.5 MAXIMUM=242.5') < e
    assert h.lines.index('SAVE_VARIABLE VARIABLE=box_modify_t3 VALUE=3') < e
    assert h.lines.index('M99106 S128') > h.lines.index('G0 Y200 F12000')
    assert 'SET_FAN_SPEED FAN=auxiliary_fan SPEED=0.25098039215686274' in h.lines
    assert 'SET_FAN_SPEED FAN=air_fan SPEED=0.12549019607843137' in h.lines
    assert 'G28 X Y' not in h.lines
    assert len([move for move in h.moves if move.get('Y') == 275.]) == 4


def test_e_macro_cold_noop_still_establishes_its_modal_postconditions():
    h = harness()
    h.printer['extruder']['temperature'] = 100.
    h.script('G91\nM82')
    h.run('E_axis_move L=-2 S=900')
    assert h.e_moves() == []
    assert h.absolute_coord and not h.absolute_extrude


def test_release_persists_current_mapping_in_matching_wm_print_context():
    h = harness()
    variables = h.printer['save_variables']['variables']
    variables['wmp_print_context'] = {'version': 2, 'file_hex': 'model.gcode'.encode().hex(),
                                     'mapping': [0, 1, 2, 3], 'other': 'retained'}
    h.run('RESUME')
    assert variables['wmp_print_context']['mapping'] == [1, 0, 2, 3]
    assert variables['wmp_print_context']['other'] == 'retained'
    assert h.lines[-1] == 'M9924'


def test_release_recovery_mismatch_preserves_emergency_stop_instead_of_native_sd_release():
    h = harness()
    h.printer['gcode_macro _WMP_RECOVERY_BEGIN']['active'] = True
    h.printer['save_variables']['variables'].update(
        probe_tool=0, wmp_print_context={'version': 2, 'file_hex': 'wrong-file',
                                        'tool': 0, 'mapping': [0, 1, 2, 3]})
    with pytest.raises(MacroError, match='Recovery blocked'):
        h.run('M24')
    assert not any(line.startswith('M9924') for line in h.lines)


def test_wm_bed_wait_retains_one_degree_window_and_zero_skips_wait():
    h = harness()
    h.run('M190 S60')
    assert h.lines[-2:] == ['M140 S60', 'TEMPERATURE_WAIT SENSOR=heater_bed MINIMUM=59.0 MAXIMUM=61.0']
    before = len(h.lines)
    h.run('M190 S0')
    assert h.lines[before:] == ['M190 S0', 'M140 S0']

