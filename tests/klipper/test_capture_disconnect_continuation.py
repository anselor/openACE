"""Mid-capture lost connection also leaves stops unresolved until rebind.

Rule for the hand correction afterwards (owner, 2026-11-29, "Auto-check"): a stranded incoming source
whose slot still reads present stays on record through RECOVER; the next load carries on from it."""
from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer
from openace.transport.discovery import BindingNotFound


def test_capture_disconnect_no_stop_confirmation_then_rebind_correct_and_continue(rig, tmp_path, monkeypatch):
    r = rig()
    r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    sd = r.printer.lookup_object('virtual_sdcard')
    gcode = r.printer.lookup_object('gcode')
    runtime = r.obj.units['ace0']
    old = runtime.driver
    original = old.feed
    injected = []
    with monkeypatch.context() as missing:
        def absent(claimed=None, candidates=None):
            raise BindingNotFound('injected unplug during capture; still absent')
        def feed(slot, mm, timeout, op, **kwargs):
            result = original(slot, mm, timeout, op, **kwargs)
            if op.endswith(':capture:1:ace') and not injected:
                injected.append(op)
                missing.setattr(runtime, 'port_present', lambda: False)
                missing.setattr(runtime, 'bind', absent)
                old.close('injected unplug after capture submission')
            return result
        missing.setattr(old, 'feed', feed)
        sd.run_sd_line(gcode, 'T0')
        record = r.obj.resume_transaction.pending
        assert injected and pr.is_paused and record.required_tool == 0
        assert r.obj.store.loaded.get('h0').state == 'unknown'
        assert r.obj.coordinator.stop_pending.get('ace0')
        before = len(r.device.moves)
        r.run('RESUME')
        assert pr.is_paused and r.obj.resume_transaction.pending is record
        assert len(r.device.moves) == before, 'RESUME moved with unresolved lost-unit stops'
        assert 'vendor_resume' not in events
    # Reconnect is now possible; explicit manual correction removes the partial
    # strand from the head and leaves the original spool in its feeder. Its slot still reads
    # present, so RECOVER keeps the incoming source on record (owner 2026-11-29, "Auto-check": it
    # may still be in the shared path); RESUME's load of that same slot simply feeds it on.
    r.printer.lookup_object('filament_switch_sensor filament0').set(False)
    r.run('OPENACE_RECOVER HEAD=h0')
    assert runtime.driver is not old and runtime.driver.snapshot().connected
    load = r.obj.store.loaded.get('h0')
    assert load.moving and load.destination.unit == 'ace0' and load.destination.slot == 0, load
    assert not r.obj.coordinator.stop_pending.get('ace0')
    before = len(r.device.moves)
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert r.obj.store.loaded.get('h0').verified and len(r.device.moves) > before
    sd.run_sd_line(gcode, 'G1 X23 Y24')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [23., 24.]
