"""Failure families through real composed workflows and PTY hardware ports."""
import json
import pytest
from openace.interfaces.types import OpResult, EventKind
from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer
from tests.klipper.fake_klippy import FakeCommandError


@pytest.mark.parametrize('failure', ['capture_rejection', 'extruder_rejection', 'purge_rejection', 'purge_failure'])
def test_load_failure_corrected_then_real_reload_and_next_file_command(rig, tmp_path, monkeypatch, failure):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    driver = r.obj.units['ace0'].driver
    real_feed = driver.feed
    rejected = []
    def feed(slot, mm, timeout, op, **kwargs):
        if failure == 'capture_rejection' and op.endswith(':capture:1:ace'):
            rejected.append(op)
            return OpResult(False, op, 'injected capture command rejection')
        return real_feed(slot, mm, timeout, op, **kwargs)
    monkeypatch.setattr(driver, 'feed', feed)
    actions = r.obj.printer_actions
    real_finish = actions.finish_load
    real_extrude = actions.extrude
    def finish(head, purge, op):
        if failure.startswith('purge_'):
            rejected.append(op)
            if failure == 'purge_rejection':
                return OpResult(False, op, 'injected purge refusal')
            actions._emit(EventKind.ACTION_FAILED, op,
                          {'op': 'finish_load', 'head': head,
                           'reason': 'injected partial purge failure', 'motion': 'stopped'})
            return OpResult(True, op)
        return real_finish(head, purge, op)
    def extrude(head, mm, op):
        if failure == 'extruder_rejection' and op.endswith(':capture:1:ext'):
            rejected.append(op)
            return OpResult(False, op, 'injected extruder refusal')
        return real_extrude(head, mm, op)
    monkeypatch.setattr(actions, 'finish_load', finish)
    monkeypatch.setattr(actions, 'extrude', extrude)
    sd.run_sd_line(gcode, 'T0')
    record = r.obj.resume_transaction.pending
    assert rejected and pr.is_paused and record.required_tool == 0
    assert r.obj.store.loaded.get('h0').state == 'unknown'
    json.dumps(r.obj.get_status(r.printer.get_reactor().monotonic()))
    r.run('RESUME')
    assert pr.is_paused and r.obj.resume_transaction.pending is record
    assert 'vendor_resume' not in events
    monkeypatch.setattr(driver, 'feed', real_feed)
    monkeypatch.setattr(actions, 'finish_load', real_finish)
    monkeypatch.setattr(actions, 'extrude', real_extrude)
    # Explicit simulated manual correction: remove the partial strand from the
    # head and leave the configured source in its feeder. No parked distance is
    # inferred from a stop or credited as an automatic treatment.
    r.printer.lookup_object('filament_switch_sensor filament0').set(False)
    r.run('OPENACE_RECOVER HEAD=h0')
    # A clear head sensor does not say the tube is empty: the source stays on record until it is
    # loaded or unloaded (2026-11-27), and RESUME feeds it on.
    assert not r.obj.store.loaded.get('h0').verified
    before = len(r.device.moves)
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert r.obj.store.loaded.get('h0').verified
    assert r.obj.store.loaded.get('h0').destination == r.obj.store.default_map.get(0)
    assert len(r.device.moves) > before, 'correction bypassed the real load workflow'
    sd.run_sd_line(gcode, 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]


def test_public_paused_unload_failure_keeps_required_tool_and_resume_reloads(rig, tmp_path, monkeypatch):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(gcode, 'T0')
    assert r.obj.store.loaded.get('h0').verified
    r.obj.lifecycle._install_pause_entries()
    r.run('PAUSE')
    assert pr.is_paused
    record = r.obj.resume_transaction.pending
    assert record.required_tool == 0
    actions = r.obj.printer_actions
    # The stock fixture's park is a no-op; compose the configured physical XY
    # move so unload's real fresh park verification can reach tip shaping.
    park = r.printer.lookup_object('gcode_macro _OPENACE_ZRU_PARK')
    park.on_call = lambda command: gcode.run_script_from_command('G1 X-13 Y80')
    original = actions.unload_prep
    monkeypatch.setattr(actions, 'unload_prep', lambda head, material, op:
                        OpResult(False, op, 'injected tip-shape refusal'))
    with pytest.raises(FakeCommandError, match='injected tip-shape refusal'):
        r.run('OPENACE_UNLOAD HEAD=h0')
    assert pr.is_paused and r.obj.resume_transaction.pending.required_tool == 0
    assert r.obj.store.loaded.get('h0').state == 'unknown'
    monkeypatch.setattr(actions, 'unload_prep', original)
    # Person removes the interrupted strand; no inferred automatic park.
    r.printer.lookup_object('filament_switch_sensor filament0').set(False)
    r.run('OPENACE_RECOVER HEAD=h0')
    # A clear head sensor does not say the tube is empty: the source stays on record until it is
    # loaded or unloaded (2026-11-27), and RESUME feeds it on.
    assert not r.obj.store.loaded.get('h0').verified
    before = len(r.device.moves)
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert r.obj.store.loaded.get('h0').destination == r.obj.store.default_map.get(0)
    assert r.obj.store.loaded.get('h0').verified and len(r.device.moves) > before
    sd.run_sd_line(gcode, 'G1 X11 Y12')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [11., 12.]


def test_active_ace_error_recovered_confirmed_then_resume_continues(rig, tmp_path):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(gcode, 'T0')
    assert r.obj.store.loaded.get('h0').verified
    driver = r.obj.units['ace0'].driver
    r.device.latch_error(0)
    assert r.wait(lambda: driver.snapshot().slots[0].motion == 'error')
    sd.run_sd_line(gcode, 'OPENACE_CHECKPOINT')
    assert pr.is_paused and r.obj.resume_transaction.pending.required_tool == 0
    before = len(r.device.moves)
    with pytest.raises(FakeCommandError, match='source unverified'):
        r.run('OPENACE_RECOVER HEAD=h0')
    assert pr.is_paused
    assert driver.snapshot().slots[0].motion == 'idle'
    assert len(r.device.moves) > before, 'recovery bypassed the error-clearing driver operation'
    # A stopped unit does not identify head contents: person explicitly confirms
    # the original continuous strand after inspecting the fault.
    r.run('OPENACE_RECOVER HEAD=h0 UNIT=ace0 SLOT=0 CONFIRM=1')
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert r.obj.store.loaded.get('h0').verified
    assert not driver.stop_obligations()
    sd.run_sd_line(gcode, 'G1 X13 Y14')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [13., 14.]
