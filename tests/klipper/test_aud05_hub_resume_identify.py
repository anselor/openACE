"""Review of AUD-05 batch 2 (A12 with D2): a paused print with no tool target whose active head is a
hub head holding filament openACE did not load is not handed to the printer on unidentified
filament. RB-28 P1 identifies it first; if it cannot, the print stays paused with a notice in labels.
"""
from openace.model.loaded import Evidence, HeadLoad
from openace.model.topology import Destination
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_job_scoped_tool_intent import attention, spy_on_selection, start


def paused_print_on_unidentified_filament(rig, tmp_path):
    r = rig()
    r.setup_map()
    pr, events, path = start(r, tmp_path)
    gcode = r.printer.lookup_object('gcode')
    sd = r.printer.lookup_object('virtual_sdcard')
    r.run('SDCARD_PRINT_FILE FILENAME="%s"' % path)
    sd.run_sd_line(gcode, 'G1 X20 Y30 Z5')
    r.printer.lookup_object('extruder').get_heater().set_temp(210)
    r.run('PAUSE')
    record = r.obj.resume_transaction.pending
    assert pr.is_paused and record.required_tool is None
    # Filament openACE did not load reaches Head 1 (two ACE routes) while the print is paused.
    r.obj.store.loaded.set('h0', HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    r.printer.lookup_object('filament_switch_sensor filament0').set(True)
    return r, pr, events, gcode


def test_unidentified_filament_at_a_hub_head_is_not_resumed_on(rig, tmp_path, monkeypatch):
    r, pr, events, gcode = paused_print_on_unidentified_filament(rig, tmp_path)
    ran = []
    monkeypatch.setattr(r.obj.coordinator, 'identify_occupant',
                        lambda head: (ran.append(head), (False, "head h0 has filament openACE did not "
                                      "load and could not match to a spool: ace0:0 moved freely. Remove "
                                      "the filament from head h0, or check those spools, then press "
                                      "Resume"))[1])
    r.run('RESUME')
    assert ran == ['h0'], 'P1 must run before the printer resumes'
    assert pr.is_paused and 'vendor_resume' not in events
    shown = attention(r)
    assert shown['code'] == 'unknown_filament' and shown['resume'] is True, shown
    assert 'Head 1' in shown['message'] and 'A1' in shown['message'], shown
    assert 'h0' not in shown['message'] and 'ace0' not in shown['message'], shown


def test_identified_filament_at_a_hub_head_is_what_the_print_resumes_with(rig, tmp_path, monkeypatch):
    r, pr, events, gcode = paused_print_on_unidentified_filament(rig, tmp_path)
    occupant = Destination('h0', 'ace0', 0)

    def identify(head):
        r.obj.store.loaded.mark_in_transit(head, occupant, r.obj.store.identities['ace0:0'])
        return True, ""
    monkeypatch.setattr(r.obj.coordinator, 'identify_occupant', identify)
    # As on the machine: the park macro reaches its target and the extruder's pull-back takes the tip
    # off the sensor, so the identified filament is pulled back and loaded again.
    sensor = r.printer.lookup_object('filament_switch_sensor filament0')
    r.printer.lookup_object("gcode_macro _OPENACE_ZRU_PARK").on_call = \
        lambda gcmd: (gcode.run("G90"), gcode.run("G0 X-13 Y285 F6000"))
    r.printer.lookup_object('gcode_macro _OPENACE_ZRU_RETRACT').on_call = lambda gcmd: sensor.set(False)
    calls = spy_on_selection(r, monkeypatch)
    r.run('RESUME')
    assert calls and set(calls) == {0}, calls
    assert not pr.is_paused and events.count('vendor_resume') == 1, '\n'.join(gcode.responses[-10:])
    assert r.obj.store.loaded.get('h0').verified and r.obj.store.loaded.get('h0').destination == occupant
