"""The final release of a resumed print never refuses a nozzle that is merely a little short of its
print temperature: it waits (bounded, commanding nothing). Only a physical problem keeps the print
paused, and the message names the head, never a tool number (GEN-04 follow-up, 2026-11-30)."""
import json

import pytest

from tests.klipper.test_full_extra import rig
from tests.klipper.test_wm_resume_operational import actual_wm_resume


def _after_printer_resume(r, change):
    """Run `change(heater)` once the printer's own RESUME has returned (its wait and M24 are done),
    just before openACE's final release check."""
    target = r.obj.printer_actions
    settle = target.settle_motion
    seen = []
    def hooked(*args, **kwargs):
        result = settle(*args, **kwargs)
        if not seen:
            seen.append(True)
            change(r.printer.lookup_object('extruder').get_heater())
        return result
    target.settle_motion = hooked
    return seen


def _no_tool_numbers(lines):
    return not any(' T0' in line or 'T0 ' in line or ' h0' in line or 'ace0' in line for line in lines)


def test_nozzle_2_3_degrees_short_at_m24_waits_then_releases(rig, tmp_path):
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    readings = []
    def short(heater):
        heater.current = heater.target - 2.3
        readings.append((heater.current, heater.target))
    seen = _after_printer_resume(r, short)
    r.run('RESUME')
    assert seen and readings[0][1] - readings[0][0] > r.obj.config.ready_band_c
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, gcode.responses[-8:]
    heater = r.printer.lookup_object('extruder').get_heater()
    assert abs(heater.current - heater.target) <= r.obj.config.ready_band_c
    assert not any('not ready to resume' in line for line in gcode.responses)
    # The wait is announced on the console and as a progress row the screen shows.
    assert any('openace: Waiting for Head 1 to reach 220 °C' in line for line in gcode.responses)
    op = r.obj.progress.operation
    assert op['kind'] == 'resume' and op['result'] == 'complete' and op['head'] == 'h0'


def test_heater_off_at_release_is_heated_back_to_the_print_temperature(rig, tmp_path):
    """Review round 2: a head found off (not by the print) is heated to its print temperature,
    announced, instead of refusing on every press."""
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    def off(heater):
        heater.target = 0.
    _after_printer_resume(r, off)
    start = len(gcode.responses)
    r.run('RESUME')
    said = gcode.responses[start:]
    assert not pr.is_paused, [line for line in said if line.startswith('!!')]
    assert any('openace: Heating Head 1 to 220 °C' in line for line in said), said
    assert native.heaters['extruder'].base.target == 220.


def test_timeout_pauses_plainly_and_the_next_resume_tries_again(rig, tmp_path):
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    r.obj.RESUME_HEAT_TIMEOUT_S = 1.0
    def far(heater):
        heater.current = heater.target - 40.
    _after_printer_resume(r, far)
    start = len(gcode.responses)
    r.run('RESUME')
    assert pr.is_paused and r.obj.resume_transaction.pending is not None
    said = gcode.responses[start:]
    assert any('Head 1 did not reach 220 °C' in line and 'Press Resume to try again.' in line
               for line in said), said
    assert _no_tool_numbers([line for line in said if line.startswith('!!')]), said
    del r.obj.RESUME_HEAT_TIMEOUT_S              # the default bound: the nozzle can now get there
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, gcode.responses[-8:]


def test_a_wait_is_skipped_when_another_problem_is_reported_at_once(rig, tmp_path):
    """Only temperature waits: any other readiness problem is reported straight away."""
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    coordinator = r.obj.coordinator
    readiness = coordinator.resume_destination_problems
    def short_and_unmounted(heater):
        heater.current = heater.target - 30.
        coordinator.resume_destination_problems = lambda d, check_thermal=True: (
            readiness(d, check_thermal) + ["head h0 is not verified mounted and selected"])
    _after_printer_resume(r, short_and_unmounted)
    reactor = r.printer.get_reactor()
    start, began = len(gcode.responses), reactor.monotonic()
    r.run('RESUME')
    assert pr.is_paused
    said = gcode.responses[start:]
    assert not any('Waiting for' in line for line in said), said
    assert any('is not ready to resume' in line for line in said), said
    assert reactor.monotonic() - began < r.obj.RESUME_HEAT_TIMEOUT_S


def _file_off_then_pause(rig, tmp_path, cold):
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    gcode.register_command('M104', None)
    gcode.register_command('M104', r.obj.heater.make_wrapper(
        'M104', r.printer.lookup_object('extruder').cmd_M104))
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(gcode, 'M104 S0')
    if cold:
        native.heaters['extruder'].base.current = 40.
    assert r.obj._verified_pause(gcode.create_gcode_command('PAUSE', 'PAUSE', {}))
    assert r.obj.resume_transaction.pending.print_intent['heaters']['extruder'] == 0.
    return r, pr, gcode, native


@pytest.mark.parametrize('cold', [False, True])
def test_file_off_active_head_then_pause_can_resume(rig, tmp_path, cold):
    """Review 2026-11-30: a file that turned its active head off (M104 S0) and then paused could
    never resume: the head was refused as "off", and the printer's resume set it back to the
    captured 0 on every press. The print's own OFF is not a readiness problem."""
    r, pr, gcode, native = _file_off_then_pause(rig, tmp_path, cold)
    r.obj.RESUME_HEAT_TIMEOUT_S = 2.0
    start = len(gcode.responses)
    r.run('RESUME')
    said = [line for line in gcode.responses[start:] if line.startswith('!!')]
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, said
    assert not any('heater is off' in line or 'Heat it' in line for line in gcode.responses[start:])
    assert native.heaters['extruder'].base.target == 0., 'the print\'s own OFF was not restored'
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(gcode, 'M109 S220')
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert native.heaters['extruder'].base.target == 220.
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


def test_heater_turned_off_during_the_pause_still_resumes(rig, tmp_path):
    """An idle timeout during a long pause turns the heater off; the print's intent is 220 °C, so
    the resume heats it again and continues."""
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    heater = native.heaters['extruder'].base
    assert r.obj.resume_transaction.pending.print_intent['heaters']['extruder'] == 220.
    heater.target, heater.current = 0., 40.
    start = len(gcode.responses)
    r.run('RESUME')
    said = [line for line in gcode.responses[start:] if line.startswith('!!')]
    assert not pr.is_paused, said


def test_a_fault_during_the_heat_wait_ends_it_promptly(rig, tmp_path):
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    reactor = r.printer.get_reactor()
    timing = {}
    def far_then_lose(heater):
        heater.current = heater.target - 40.
        def lose(now):
            r.obj.units['ace0'].driver.close('ACE loss during the resume heat wait')
            return reactor.NEVER
        reactor.register_timer(lose, reactor.monotonic() + 1.0)
        timing['start'] = reactor.monotonic()
    _after_printer_resume(r, far_then_lose)
    r.run('RESUME')
    assert reactor.monotonic() - timing['start'] < 10
    assert pr.is_paused
    json.dumps(r.obj.get_status(reactor.monotonic()))


def _failed_change_capture(r):
    """As after a T change to this head failed: the capture read the idle head's 0 and the print's
    last good tool is another one."""
    record = r.obj.resume_transaction.pending
    record.print_intent['heaters']['extruder'] = 0.
    record.print_intent.pop('selection_heaters', None)
    record.last_good_tool = 1
    return record


def test_a_stale_zero_from_a_failed_change_is_not_honoured_and_the_head_is_heated(rig, tmp_path):
    """Review round 2: a captured 0 is the print's choice only for the active printing head. After a
    failed change the resume heats the head to the best known temperature (here what this print
    last heated it to, M109 S220) instead of handing the printer's resume a 0 and releasing onto a
    cold nozzle."""
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    _failed_change_capture(r)
    start = len(gcode.responses)
    r.run('RESUME')
    said = gcode.responses[start:]
    assert not pr.is_paused, [line for line in said if line.startswith('!!')]
    heater = native.heaters['extruder'].base
    assert heater.target == 220., heater.target
    assert any('resume_temperature0 = 220' in line for line in said), said


def test_a_stale_zero_with_no_known_temperature_names_what_to_set(rig, tmp_path):
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    _failed_change_capture(r)
    # Nothing known: no filament temperature, slicer temperature or earlier target for this head.
    r.obj._resume_heat_goal = lambda d, tool: None
    heater = native.heaters['extruder'].base
    _after_printer_resume(r, lambda h: setattr(h, 'target', 0.))
    start = len(gcode.responses)
    r.run('RESUME')
    said = [line for line in gcode.responses[start:] if line.startswith('!!')]
    assert pr.is_paused, said
    assert any('Head 1 is off and no print temperature is known for it. Set the nozzle temperature '
               'of its filament, then press Resume.' in line for line in said), said
    assert heater.target == 0.


def test_stop_during_the_heat_wait_keeps_the_print_paused_and_the_next_resume_goes_on(rig, tmp_path):
    """Review round 2: the screen's Stop/Pause on the running "resume" row ends the wait."""
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    reactor = r.printer.get_reactor()
    pressed = {}
    def far_then_press(heater):
        heater.current = heater.target - 30.
        def press(now):
            op = r.obj.progress.operation
            pressed['answer'] = r.obj.stop_operation(op['id'], 'Pause pressed', 'pause')
            pressed['at'] = now
            return reactor.NEVER
        reactor.register_timer(press, reactor.monotonic() + 1.0)
    _after_printer_resume(r, far_then_press)
    start = len(gcode.responses)
    r.run('RESUME')
    assert pressed['answer']['accepted'], pressed
    assert reactor.monotonic() - pressed['at'] < 5
    assert pr.is_paused
    said = [line for line in gcode.responses[start:] if line.startswith('!!')]
    assert any('Resume stopped. Press Resume to continue.' in line for line in said), said
    op = r.obj.progress.operation
    assert op['kind'] == 'resume' and op['result'] == 'stopped'
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, gcode.responses[-8:]


def test_the_heat_goal_prefers_what_this_print_used_and_skips_non_printing_values(rig, tmp_path):
    """Review round 3: captured target, then this print's last printing temperature, then the
    slicer's, then the slot record; anything below min_extrude_temp is not a print temperature."""
    import dataclasses
    from types import SimpleNamespace
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    record = _failed_change_capture(r)
    d = r.obj.store.default_map.get(0)
    heater = r.obj.heater
    heater._job_heat.clear()
    assert heater.min_extrude_temp('h0') == 170.             # this fixture's [extruder] min_extrude_temp
    assert r.obj._resume_heat_goal(d, 0) == 210.             # only the slot record is known
    r.obj.expectations.exps.get = lambda tool: SimpleNamespace(temp=215.)
    assert r.obj._resume_heat_goal(d, 0) == 215.             # the slicer's before the slot record
    heater.note_print_target('h0', 230, True)
    assert r.obj._resume_heat_goal(d, 0) == 230.             # what this print used before both
    record.print_intent['heaters']['extruder'] = 225.
    assert r.obj._resume_heat_goal(d, 0) == 225.             # the captured target first
    record.print_intent['heaters']['extruder'] = 150.        # below min_extrude_temp: skipped
    assert r.obj._resume_heat_goal(d, 0) == 230.
    heater._job_heat.clear()
    del r.obj.expectations.exps.get
    identities = r.obj.store.identities
    identities['ace0:0'] = dataclasses.replace(identities['ace0:0'], nozzle_temp=160.)
    assert r.obj._resume_heat_goal(d, 0) is None             # 150 and 160 are not print temperatures


def test_only_printing_temperatures_are_remembered(rig, tmp_path):
    """An idle/standby preheat (Orca's "M104 T1 S150") is not what the print prints at; an M109 is,
    and so is an M104 at or above min_extrude_temp."""
    r, pr, gcode, native, events = actual_wm_resume(rig, tmp_path)
    heater = r.obj.heater
    heater._job_heat.clear()
    heater.note_print_target('h0', 150, False)
    assert heater.last_print_target('h0') is None
    heater.note_print_target('h0', 160, True)                # waited for: the print uses it
    assert heater.last_print_target('h0') == 160.
    heater.note_print_target('h0', 215, False)
    assert heater.last_print_target('h0') == 215.
    heater.note_print_target('h0', 0, True)                  # off is never a print temperature
    assert heater.last_print_target('h0') == 215.
    # Through the real wrapper: a standby M104 below min_extrude_temp leaves the record alone.
    gcode.register_command('M104', None)
    gcode.register_command('M104', heater.make_wrapper('M104', r.printer.lookup_object('extruder').cmd_M104))
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, 'M104 S150')
    assert heater.last_print_target('h0') == 215.
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, 'M104 S225')
    assert heater.last_print_target('h0') == 225.
