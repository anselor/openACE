"""Operator grammar/lifecycle for rollback qualification through the real extra and PTY."""
from tests.klipper.test_full_extra import rig  # noqa: F401
from tests.klipper.test_qualify import reverse_booted, refused, qstatus


def test_reverse_assist_stage_grammar_and_direction_over_real_transport(rig):
    r = reverse_booted(rig)
    refused(r, 'OPENACE_QUALIFY STAGE=rollback_begin TRIAL=1', 'literal CONFIRM=1')
    refused(r, 'OPENACE_QUALIFY STAGE=rollback_begin TRIAL=1 CONFIRM=1 MM=1', 'does not accept MM')
    r.run('OPENACE_QUALIFY STAGE=rollback_begin TRIAL=1 CONFIRM=1')
    assert qstatus(r)['stage'] == 'rollback_assisting'
    assert r.obj.coordinator.buffer_owners['h0']['direction'] == 'rollback'
    refused(r, 'OPENACE_QUALIFY STAGE=rollback_pull TRIAL=1 MM=1 CONFIRM=2', 'literal CONFIRM=1')
    r.run('OPENACE_QUALIFY STAGE=rollback_pull TRIAL=1 MM=1 CONFIRM=1')
    assert qstatus(r)['rollback_mm'] == 1
    assert qstatus(r)['stage'] == 'reverse_ready'
    assert not r.obj.coordinator.buffer_owners
    assert r.obj.operation == 'qualify #1'


def test_reverse_assist_ending_bypasses_motion_and_print_guards(rig):
    r = reverse_booted(rig)
    r.run('OPENACE_QUALIFY STAGE=rollback_begin TRIAL=1 CONFIRM=1')
    r.printer.lookup_object('print_stats').note_start()
    refused(r, 'OPENACE_QUALIFY STAGE=rollback_pull TRIAL=1 MM=1 CONFIRM=1', 'job mapping not established')
    r.run('OPENACE_QUALIFY STAGE=rollback_end TRIAL=1')
    assert qstatus(r)['stage'] == 'stopped'
    assert not r.obj.coordinator.buffer_owners


def test_reverse_inlet_edge_during_extruder_confirms_raw_stop_on_real_driver(rig):
    r = reverse_booted(rig)
    r.run('OPENACE_QUALIFY STAGE=rollback_begin TRIAL=1 CONFIRM=1')
    driver = r.obj.units['ace0'].driver
    original_stop = driver.stop
    stops = []
    def stop(slot, op):
        stops.append(op)
        return original_stop(slot, op)
    driver.stop = stop
    macro = r.printer.lookup_object('gcode_macro _OPENACE_ZRU_RETRACT')
    def edge(gcmd):
        r.printer.lookup_object('filament_switch_sensor filament0').set(False)
        assert any('rollback-edge' in op for op in stops)
    macro.on_call = edge
    r.run('OPENACE_QUALIFY STAGE=rollback_pull TRIAL=1 MM=1 CONFIRM=1')
    assert qstatus(r)['stage'] == 'cleaned'
    assert qstatus(r)['rollback_inlet_clear']
    assert not r.obj.coordinator.buffer_owners
    assert not r.obj.coordinator.stop_pending.get('ace0')
    assert not driver._stops
    assert len(stops) == 1  # the callback's StopTicket is confirmed later; never send over it
    assert r.obj.operation == 'qualify #1'
