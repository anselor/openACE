"""AUD-05 A6: an assist fault during a print keeps what the printing head holds as history, as a
lost connection does, and RESUME continues with nothing to type. Real driver, selection and the
vendor resume chain; the fault is the coordinator's own fault path."""
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_job_scoped_tool_intent import start
from tests.klipper.test_start_boundary import START_LINE


def test_an_assist_fault_keeps_the_heads_source_and_resume_continues(rig, tmp_path):
    r = rig()
    r.setup_map()
    pr, events, path = start(r, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    sd.run_sd_line(gcode, 'G1 X20 Y30 Z5')
    c = r.obj.coordinator
    d = r.obj.store.default_map.get(0)
    assert r.obj.store.loaded.get('h0').destination == d and 'h0' in c.buffer_owners
    provenance = c._head_tool.get('h0')
    c._buffer_fault(c.buffer_owners['h0'], 'assist fault: motor stalled')
    assert r.wait(lambda: pr.is_paused), '\n'.join(gcode.responses[-8:])
    load = r.obj.store.loaded.get('h0')
    assert load.destination == d, 'the source is kept as history'
    assert c._head_tool.get('h0') == provenance, 'purge provenance stays, as for a lost connection'
    r.printer.lookup_object('extruder').get_heater().set_temp(210)
    r.run('RESUME')
    said = gcode.responses
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, '\n'.join(said[-10:])
    assert r.obj.store.loaded.get('h0').verified and r.obj.store.loaded.get('h0').destination == d
    assert r.obj.get_status(0)['assist']['h0']['state'] == 'enabled'
    assert not any('CONFIRM' in m or 'OPENACE_RECOVER' in m for m in said), said[-10:]
