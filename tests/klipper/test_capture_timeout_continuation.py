"""Real PTY capture timeout followed by correction and continued file."""
import pytest
from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer


@pytest.mark.parametrize('failure', ['stalled_move', 'lost_move_ack'])
def test_capture_timeout_stopped_corrected_then_real_resume(rig, tmp_path, monkeypatch, failure):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    sd = r.printer.lookup_object('virtual_sdcard')
    gcode = r.printer.lookup_object('gcode')
    driver = r.obj.units['ace0'].driver
    original = driver.feed
    injected = []
    def feed(slot, mm, timeout, op, **kwargs):
        if op.endswith(':capture:1:ace') and not injected:
            injected.append(op)
            if failure == 'stalled_move':
                r.device.stall_next_move(slot)
            else:
                r.device.silent_moves = 1
        return original(slot, mm, timeout, op, **kwargs)
    monkeypatch.setattr(driver, 'feed', feed)
    sd.run_sd_line(gcode, 'T0')
    record = r.obj.resume_transaction.pending
    assert injected and pr.is_paused and record.required_tool == 0
    assert r.obj.store.loaded.get('h0').state == 'unknown'
    expected = 'did not finish within its bound' if failure == 'stalled_move' else 'timeout'
    assert expected in '\n'.join(gcode.responses)
    assert not driver.stop_obligations(), 'the failed bounded command was never confirmed stopped'
    monkeypatch.setattr(driver, 'feed', original)
    r.device.stall_next_move(0, False)
    # Manual removal of the interrupted strand establishes clear, not a guessed park.
    r.printer.lookup_object('filament_switch_sensor filament0').set(False)
    r.run('OPENACE_RECOVER HEAD=h0')
    before = len(r.device.moves)
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert r.obj.store.loaded.get('h0').verified and len(r.device.moves) > before
    sd.run_sd_line(gcode, 'G1 X21 Y22')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [21., 22.]
