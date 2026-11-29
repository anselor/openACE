"""Composed direct refusal/PAUSE retirement; no physical printer."""
from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer


def test_an_unroutable_file_preheat_neither_pauses_nor_raises(rig, tmp_path, monkeypatch):
    r = rig(); r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.obj._current_tool = 0
    prev = gcode.register_command('M109', None)
    gcode.register_command('M109', r.obj.heater.make_wrapper('M109', prev))
    r.printer.lookup_object('gcode_macro PAUSE').on_call = lambda g: gcode.run_script_from_command('M109 T0 S230')
    replacement = []
    def heat_yields(*args, **kwargs):
        r.obj._job_generation += 1
        r.obj.job = dict(r.obj.job, file='replacement.gcode')
        r.printer.lookup_object('print_stats').set_current_file('replacement.gcode')
        r.obj.resume_transaction.pending = None
        replacement.append(r.obj.resume_transaction.retain(1))
    monkeypatch.setattr(r.obj.heater_primitive, 'heat_physical', heat_yields)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, 'M109 T7 S230')
    # Refusal audit 2026-11-28: an unroutable preheat from the file is skipped, so there is no
    # refusal, no PAUSE and nothing for a replacement job to inherit.
    assert not replacement and not pr.is_paused and r.obj.resume_transaction.pending is None


def test_retired_selection_pause_does_not_raise_old_selection_error(rig, tmp_path, monkeypatch):
    from types import SimpleNamespace
    r = rig(); r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.obj._current_tool = 0
    prev = gcode.register_command('M109', None)
    gcode.register_command('M109', r.obj.heater.make_wrapper('M109', prev))
    r.printer.lookup_object('gcode_macro PAUSE').on_call = lambda g: gcode.run_script_from_command('M109 T0 S230')
    monkeypatch.setattr(r.obj.routing, 'select', lambda *a: SimpleNamespace(ok=False, stage='feed', reason='OLD feed refused'))
    replacement = []
    def heat_yields(*args, **kwargs):
        r.obj._job_generation += 1
        r.obj.job = dict(r.obj.job, file='replacement.gcode')
        r.printer.lookup_object('print_stats').set_current_file('replacement.gcode')
        r.obj.resume_transaction.pending = None
        replacement.append(r.obj.resume_transaction.retain(1))
    monkeypatch.setattr(r.obj.heater_primitive, 'heat_physical', heat_yields)
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, 'T0')
    assert replacement and r.obj.resume_transaction.pending is replacement[0]
    assert not replacement[0].faults and replacement[0].replay is None
