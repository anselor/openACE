"""AUD-05 D1 (batch-1 review): a resume target that was only derived from what the head is recorded
as holding is replaced by a selection a person makes while the print is paused. A tool the print
itself asked for is not.

Real selection, real driver and the vendor resume chain; only injected failures are stubbed.
"""
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_job_scoped_tool_intent import second_print_without_a_tool, spy_on_selection
from tests.klipper.test_pause_record_is_not_a_gate import paused_on_a_failed_file_change, settle_head


def load_slot_two(r):
    r.device.insert(1, material='PLA')
    assert r.wait(lambda: r.obj.units['ace0'].driver.snapshot().slots[1].present is True)
    # Setup only: a slot's filament cannot be edited while a print is active (existing rule).
    r.obj.store.identities['ace0:1'] = r.obj.store.identities['ace0:0']
    # The rig trips the head sensor for slot 0's feed only; slot 1's feed trips it the same way.
    sensor = r.printer.lookup_object("filament_switch_sensor filament0")
    device, original = r.device, r.device._start_move

    def start(fields):
        out = original(fields)
        if device.slots[1].state == "feeding":
            sensor.set(True)
        return out
    device._start_move = start


def test_d1_a_selection_while_paused_replaces_a_target_derived_from_the_head(rig, tmp_path, monkeypatch):
    r, pr, events, gcode, sd = second_print_without_a_tool(rig, tmp_path)
    load_slot_two(r)
    r.printer.lookup_object('extruder').get_heater().set_temp(210)
    r.run('PAUSE')
    record = r.obj.resume_transaction.pending
    assert record.required_tool == 0, 'derived from what Head 1 holds'
    # The person takes A1 out of the head (recovery records it empty), then loads A2.
    r.printer.lookup_object('filament_switch_sensor filament0').set(False)
    r.run('OPENACE_RECOVER HEAD=h0')
    r.run('OPENACE_SELECT TOOL=1')
    assert r.obj.store.loaded.get('h0').destination == r.obj.store.default_map.get(1)
    assert r.obj.store.loaded.get('h0').verified
    calls = spy_on_selection(r, monkeypatch)
    r.run('RESUME')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, '\n'.join(gcode.responses[-10:])
    assert set(calls) <= {1}, 'RESUME swapped back to the derived tool: %r' % calls
    assert r.obj.store.loaded.get('h0').destination == r.obj.store.default_map.get(1)


def test_d1_a_selection_while_paused_does_not_replace_the_tool_the_print_asked_for(rig, tmp_path, monkeypatch):
    r, pr, events, record = paused_on_a_failed_file_change(rig, tmp_path, monkeypatch)
    load_slot_two(r)
    settle_head(r)
    r.run('OPENACE_SELECT TOOL=1')                       # the person loads A2 instead
    assert record.required_tool == 0
    calls = spy_on_selection(r, monkeypatch)
    r.run('RESUME')
    gcode = r.printer.lookup_object('gcode')
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, '\n'.join(gcode.responses[-10:])
    assert calls and set(calls) == {0}, calls
    assert r.obj.store.loaded.get('h0').destination == r.obj.store.default_map.get(0)


def mount_on_change(r):
    """The rig's tool change mounts the head it is asked for, as on the machine."""
    def mount(command):
        index = command.get_int("T")
        r.printer.lookup_object("toolhead").set_extruder("extruder" + (str(index) if index else ""))
        for other in range(2):
            r.printer.lookup_object("filament_switch_sensor docked%d" % other).set(other != index)
    r.printer.lookup_object("gcode_macro _CHANGE_TOOL").on_call = mount


def test_d1_a_selection_on_another_head_does_not_replace_the_derived_target(rig, tmp_path, monkeypatch):
    """Review of batch 2: only a selection that resolves to the SAME head replaces the derived
    target. Loading a different head while paused says nothing about what this print prints with."""
    from openace.model.loaded import FilamentIdentity
    r, pr, events, gcode, sd = second_print_without_a_tool(rig, tmp_path)
    r.printer.lookup_object('extruder').get_heater().set_temp(210)
    r.run('PAUSE')
    record = r.obj.resume_transaction.pending
    assert record.required_tool == 0 and record.required_derived
    # Setup only: Head 2 is hand-fed and holds filament the person loaded.
    r.obj.store.identities['h1'] = FilamentIdentity('PLA', '#FFFFFF', 210, 60)
    r.printer.lookup_object('filament_switch_sensor filament1').set(True)
    r.printer.lookup_object('extruder1').get_heater().set_temp(210)
    mount_on_change(r)
    r.run('OPENACE_SELECT TOOL=2')                       # the person selects Head 2's hand-fed tool
    assert r.obj._print_tool == 2
    calls = spy_on_selection(r, monkeypatch)
    r.run('RESUME')
    assert calls and set(calls) == {0}, 'RESUME followed a selection on another head: %r' % calls
    assert not pr.is_paused and r.obj.resume_transaction.pending is None, '\n'.join(gcode.responses[-10:])
