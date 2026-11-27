"""Freeze WM intent before PAUSE changes fans and its physical tool mapping."""
from types import SimpleNamespace

from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer


def original_settings(r, air=False):
    values = {'fan': .625, 'fan_generic auxiliary_fan': .2}
    if air:
        values['fan_generic air_fan'] = .125
    for name in values:
        r.printer.add_object(name, SimpleNamespace(
            get_status=lambda eventtime, name=name: {'speed': values[name]}))
    variables = {'box_modify_t%d' % i: v for i, v in enumerate([1, 0, 2, 3])}
    r.printer.add_object('save_variables', SimpleNamespace(
        get_status=lambda eventtime: {'variables': variables}))
    return values, variables


def test_zr_print_intent_keeps_pre_pause_fans_and_mapping(rig):
    r = rig()
    fans, variables = original_settings(r, air=True)
    original = r.obj.printer_actions.capture_print_intent()
    for name in fans:
        fans[name] = 0.
    for i in range(4):
        variables['box_modify_t%d' % i] = i
    assert original['wm_resume'] == {
        'fans': {'fan': .625, 'fan_generic auxiliary_fan': .2,
                 'fan_generic air_fan': .125},
        'mapping': [1, 0, 2, 3], 'unavailable': []}
    assert set(original['heaters']) == {'extruder', 'extruder1'}


def test_optional_air_fan_absence_is_captured_as_absence(rig):
    r = rig()
    original_settings(r)
    metadata = r.obj.printer_actions.capture_print_intent()['wm_resume']
    assert metadata['fans']['fan_generic air_fan'] is None
    assert metadata['unavailable'] == []


def test_unreadable_original_settings_are_not_guessed(rig):
    r = rig()
    fans, variables = original_settings(r)
    fans['fan'] = float('nan')
    variables['box_modify_t2'] = None
    metadata = r.obj.printer_actions.capture_print_intent()['wm_resume']
    assert metadata['fans']['fan'] is None
    assert metadata['mapping'][2] is None
    assert set(metadata['unavailable']) == {'fan', 'box_modify_t2'}


def test_pause_record_captures_settings_before_vendor_pause_changes_them(rig, tmp_path):
    r = rig()
    r.setup_map()
    fans, variables = original_settings(r, air=True)
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    pause = r.printer.lookup_object('gcode_macro PAUSE')
    original = pause.on_call
    def vendor_pause(gcmd):
        original(gcmd)
        for name in fans:
            fans[name] = 0.
        for i in range(4):
            variables['box_modify_t%d' % i] = i
    pause.on_call = vendor_pause
    gcode = r.printer.lookup_object('gcode')
    assert r.obj._verified_pause(gcode.create_gcode_command('PAUSE', 'PAUSE', {}))
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record is not None
    assert fans['fan'] == 0. and variables['box_modify_t0'] == 0
    assert record.print_intent['wm_resume']['fans']['fan'] == .625
    assert record.print_intent['wm_resume']['mapping'] == [1, 0, 2, 3]
