"""Polling-loop contract tests; native registration qualification is tested separately."""
from types import SimpleNamespace
import pytest
from tests.klipper.test_full_extra import rig
from tests.klipper.test_start_boundary import vendor_printer, START_LINE
from tests.klipper.fake_klippy import FakeCommandError
from openace.interfaces.faults import OpenACEFault, UNIT_COMMUNICATION


def test_checked_wait_fault_unwinds_start_before_purge(rig, tmp_path, monkeypatch):
    r = rig(); r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    gcode = r.printer.lookup_object('gcode')
    reads = []
    class Sensor:
        def get_temp(self, eventtime):
            reads.append(eventtime)
            if len(reads) == 2:
                r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, 'lost during native wait', unit='ace0'))
            if len(reads) > 5:
                raise RuntimeError('bounded proof: wait ignored fault')
            return 200., 230.
    native = SimpleNamespace(heaters={'extruder': Sensor()}, _get_temp=lambda eventtime: 'T:200 /230')
    target = r.obj.printer_actions
    # This isolates the loop; real native registration/source tests qualify the port separately.
    monkeypatch.setattr(target, '_native_temperature_wait_owner', lambda prev, gcmd: native, raising=False)
    def original(gcmd):
        while True:
            native.heaters['extruder'].get_temp(r.printer.get_reactor().monotonic())
            r.printer.get_reactor().pause(r.printer.get_reactor().monotonic() + 1.)
    gcode.register_command('TEMPERATURE_WAIT', None)
    gcode.register_command('TEMPERATURE_WAIT', original)
    r.obj.heater.install()
    def body(gcmd):
        gcode.run_script_from_command('TEMPERATURE_WAIT SENSOR=extruder MINIMUM=229 MAXIMUM=231')
        gcode.run_script_from_command('G1 E20')
    r.printer.lookup_object('gcode_macro START_PRINT').on_call = body
    r.printer.lookup_object('virtual_sdcard').run_sd_line(gcode, START_LINE)
    assert pr.is_paused and r.obj.resume_transaction.pending is not None
    assert len(reads) == 2
    assert 'G1 E20' not in r.printer.lookup_object('gcode_move').log


@pytest.mark.parametrize('failure', [RuntimeError, FakeCommandError])
def test_native_sample_error_wins_over_coincident_filament_latch(rig, tmp_path, monkeypatch, failure):
    r = rig(); r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    gcode = r.printer.lookup_object('gcode')
    error = failure('native sensor failed')
    class Sensor:
        def get_temp(self, eventtime):
            r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, 'coincident filament fault', unit='ace0'))
            raise error
    native = SimpleNamespace(heaters={'extruder': Sensor()}, _get_temp=lambda eventtime: 'T:pending')
    monkeypatch.setattr(r.obj.printer_actions, '_native_temperature_wait_owner', lambda prev, gcmd: native)
    gcode.register_command('TEMPERATURE_WAIT', None)
    gcode.register_command('TEMPERATURE_WAIT', lambda gcmd: pytest.fail('qualified native leaf fell through'))
    r.obj.heater.install()
    with pytest.raises(failure) as raised:
        r.printer.lookup_object('virtual_sdcard').run_sd_line(
            gcode, 'TEMPERATURE_WAIT SENSOR=extruder MINIMUM=229 MAXIMUM=231')
    assert raised.value is error
    assert r.obj._pending_fault is not None
    record = r.obj.resume_transaction.pending
    # Async evidence is retained at latch time. The native exception must not
    # manufacture a resumable command or consume/reclassify that distinct fault.
    assert record is not None and record.replay is None
    assert record.internal_error_id is None
    assert record.faults[-1].reason == 'coincident filament fault'


def test_fault_on_in_range_sample_is_consumed_before_accepting_arrival(rig, tmp_path, monkeypatch):
    r = rig(); r.setup_map()
    pr, events, path = vendor_printer(r, tmp_path)
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    gcode = r.printer.lookup_object('gcode')
    class Sensor:
        def get_temp(self, eventtime):
            r.obj._latch_fault(OpenACEFault(UNIT_COMMUNICATION, 'fault at arrival', unit='ace0'))
            return 230., 230.
    native = SimpleNamespace(heaters={'extruder': Sensor()}, _get_temp=lambda eventtime: 'T:230 /230')
    monkeypatch.setattr(r.obj.printer_actions, '_native_temperature_wait_owner', lambda prev, gcmd: native)
    gcode.register_command('TEMPERATURE_WAIT', None)
    gcode.register_command('TEMPERATURE_WAIT', lambda gcmd: pytest.fail('qualified native leaf fell through'))
    r.obj.heater.install()
    r.printer.lookup_object('virtual_sdcard').run_sd_line(
        gcode, 'TEMPERATURE_WAIT SENSOR=extruder MINIMUM=229 MAXIMUM=231')
    assert pr.is_paused and r.obj.resume_transaction.pending is not None
    assert r.obj.resume_transaction.pending.replay['macro'] == 'TEMPERATURE_WAIT'
