"""Live protocol/PTY driver replacement followed by corrected print continuation."""
from tests.klipper.klipper_helpers import remembered
import json

from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer, START_LINE


def test_lost_assist_driver_obligations_survive_reopen_and_corrected_resume(rig, tmp_path, monkeypatch):
    from openace.transport.discovery import BindingNotFound
    r = rig()
    r.setup_map()
    r.run('OPENACE_SELECT TOOL=0')
    runtime = r.obj.units['ace0']
    old = runtime.driver
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    assert r.obj.coordinator.buffer_status()['h0']['state'] == 'enabled'
    # The real driver/transport close generates the loss and cancels pending
    # requests. No injected successful coordinator/recovery/selection outcome.
    with monkeypatch.context() as missing:
        # Discovery reports no port until the explicit correction. Serial,
        # stop, recovery and selection behavior all remain production code.
        missing.setattr(runtime, 'port_present', lambda: False)
        def absent(claimed=None, candidates=None):
            raise BindingNotFound('test cable is still absent')
        missing.setattr(runtime, 'bind', absent)
        old.close('test link interruption while printing')
        assert r.wait(lambda: pr.is_paused), 'loss never established a formal pause'
        record = r.obj.resume_transaction.pending
        assert record is not None and record.required_tool == 0
        assert r.obj.coordinator.stop_pending.get('ace0')
        json.dumps(r.obj.get_status(r.printer.get_reactor().monotonic()))
        r.run('RESUME')
        assert pr.is_paused and r.obj.resume_transaction.pending is record
        assert 'vendor_resume' not in events
        assert r.obj.coordinator.stop_pending.get('ace0')
    # Reopen may already have happened through the production auto-reconnect
    # timer; the explicit recovery command handles either case and proves the
    # fresh session's stops before the operator confirms the same source.
    remembered(r.obj, 'h0', 'ace0', 0)
    r.run('OPENACE_RECOVER HEAD=h0')
    assert runtime.driver is not old and runtime.driver.snapshot().connected
    assert r.obj.coordinator.units['ace0'].driver is runtime.driver
    assert not r.obj.coordinator.stop_pending.get('ace0')
    assert not runtime.driver.stop_obligations()
    assert r.obj.resume_transaction.pending is record and pr.is_paused
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None
    assert events.count('vendor_resume') == 1
    assert r.obj.store.loaded.get('h0').destination == r.obj.store.default_map.get(0)
    sd = r.printer.lookup_object('virtual_sdcard')
    sd.run_sd_line(r.printer.lookup_object('gcode'), 'G1 X7 Y8')
    assert r.printer.lookup_object('gcode_move').gcode_position[:2] == [7., 8.]
    assert not r.obj.last_error
    json.dumps(r.obj.get_status(r.printer.get_reactor().monotonic()))

