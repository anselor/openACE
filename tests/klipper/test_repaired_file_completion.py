"""A file-reader port reaches EOF only after a corrected fault and resumed dispatch.

This models the SD reader's line/EOF lifecycle, not native motion scheduling.
Each line uses the composed host dispatcher and real ACE emulator; completion
is emitted only on an actual empty read after all lines were consumed.
"""
from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer
from openace.interfaces.types import OpResult


def test_repaired_capture_failure_reaches_file_eof_without_error_or_holds(rig, tmp_path, monkeypatch):
    r = rig()
    r.setup_map()
    pr, events, name = vendor_printer(r, tmp_path)
    path = tmp_path / name
    commands = ['T0'] + ['G1 X%d Y%d' % (i, i + 1) for i in range(1, 11)]
    path.write_text('\n'.join(commands) + '\n')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % name)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    # The start fixture selects the file but leaves reader scheduling to the
    # test port; native virtual_sdcard would start its work timer here.
    sd.do_resume()
    stats = r.printer.lookup_object('print_stats')
    driver = r.obj.units['ace0'].driver
    original = driver.feed
    def refuse(slot, mm, timeout, op, **kwargs):
        if op.endswith(':capture:1:ace'):
            return OpResult(False, op, 'injected capture refusal')
        return original(slot, mm, timeout, op, **kwargs)
    monkeypatch.setattr(driver, 'feed', refuse)
    consumed = []
    with path.open() as source:
        def dispatch_until_suspended_or_eof():
            while sd.is_active() and not sd.must_pause_work:
                line = source.readline()
                if not line:
                    sd.work_timer = None
                    stats.note_complete()  # SD reader EOF contract, never on pause.
                    return
                sd.run_sd_line(gcode, line.strip())
                consumed.append(line.strip())
        dispatch_until_suspended_or_eof()
        assert pr.is_paused and stats.state == 'paused'
        assert consumed == ['T0'] and source.tell() < path.stat().st_size
        position = source.tell()
        r.run('RESUME')
        dispatch_until_suspended_or_eof()
        assert pr.is_paused and source.tell() == position
        monkeypatch.setattr(driver, 'feed', original)
        r.printer.lookup_object('filament_switch_sensor filament0').set(False)
        r.run('OPENACE_RECOVER HEAD=h0')
        r.run('RESUME')
        assert not pr.is_paused
        dispatch_until_suspended_or_eof()
        assert source.tell() == path.stat().st_size
    assert consumed == commands and stats.state == 'complete'
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [10., 11.]
    assert r.wait(lambda: not r.obj.job_active), 'terminal reconciliation did not close the completed job'
    assert r.obj.resume_transaction.pending is None
    assert not r.obj.coordinator.operation_manager.statuses()
    assert not r.obj.coordinator.operation_manager.reservations.all()
    assert not driver.stop_obligations()
