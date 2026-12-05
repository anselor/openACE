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


def test_a_previous_aces_unconfirmed_stop_is_released_by_the_resume_after_its_alert(rig, tmp_path):
    """Review of AUD-05 A1: another ACE answers as ace0 while the previous one never confirmed a stop.
    The first RESUME stays paused with the critical alert in labels; the next RESUME is the person's
    word that the previous ACE is off, and the print continues. No restart, no command."""
    r = rig()
    r.setup_map()
    pr, events, path = start(r, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    r.run(START_LINE)
    sd.run_sd_line(gcode, 'G1 X20 Y30 Z5')
    r.printer.lookup_object('extruder').get_heater().set_temp(210)
    r.run('PAUSE')
    unit = r.obj.units['ace0']
    unit.session.close('cable unplugged')
    assert r.wait(lambda: not unit.driver.snapshot().connected)
    r.obj.coordinator._mark_stop_pending('ace0', 'feed:lost', 0)
    unit.record.device = 'a-different-unit'
    before = len(gcode.responses)
    r.run('RESUME')
    said = gcode.responses[before:]
    assert pr.is_paused and 'vendor_resume' not in events, said
    assert any('may still be feeding' in m and 'ACE A' in m for m in said), said
    critical = [a for a in r.obj._alerts() if a['severity'] == 'critical']
    assert critical and 'ACE A' in critical[0]['message'] and 'ace0' not in critical[0]['message']
    r.run('RESUME')
    assert not pr.is_paused and events.count('vendor_resume') == 1, '\n'.join(gcode.responses[-10:])
    assert not r.obj.coordinator.stop_pending['ace0']
    assert not [a for a in r.obj._alerts() if a['severity'] == 'critical']


def test_the_runout_automatic_resume_never_releases_a_replaced_units_held_stop(rig, tmp_path):
    """Only a person's press may show the alert or release the hold. The runout's own RESUME (a
    replacement already in the slot) leaves both as they are, and the print stays paused."""
    from tests.klipper.test_job_scoped_tool_intent import second_print_without_a_tool
    r, pr, events, gcode, sd = second_print_without_a_tool(rig, tmp_path)
    c = r.obj.coordinator
    c._mark_stop_pending('ace0', 'feed:lost', 0)
    c.hold_stops_of_replaced_unit('ace0', 'device a-different-unit')
    r.printer.lookup_object('filament_switch_sensor filament0').set(False)   # the runout tail passed
    r.run('PAUSE')
    assert (c.paused or {}).get('stage') == 'runout'
    assert not r.wait(lambda: not pr.is_paused, timeout=4.0), 'the automatic resume continued the print'
    assert not r.obj.resume_transaction.running
    assert c.stop_pending['ace0'] and c.replaced_unit_stops(), 'the automatic resume released the hold'
    assert not c._replaced_unit_stops['ace0']['shown'], 'the automatic resume counted as the press'
    assert not c.automatic_press
    assert [a for a in r.obj._alerts() if a['severity'] == 'critical']
