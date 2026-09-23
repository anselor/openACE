import pytest
from tests.klipper.test_full_extra import Rig, rig  # noqa: F401
from tests.klipper.test_qualify import booted, heat_h0, qstatus
from tests.klipper.fake_klippy import FakeCommandError
from openace.protocol.v2 import FEED_MODE_FEED, FEED_MODE_ROLLBACK
from openace.interfaces.types import EventKind


def assist_arrival(r, sensor):
    def accepted(event):
        if event.kind == EventKind.ASSIST_READY and ":adaptive:" in event.op_id:
            reactor = r.printer.get_reactor()
            reactor.register_timer(lambda et: (sensor.set(True), reactor.NEVER)[1],
                                   reactor.monotonic() + 0.05)
    r.obj.coordinator.units["ace0"].subscribe(accepted)


def test_pending_resume_through_command_and_status_without_duplicate_ace(rig):
    r = booted(rig)
    r.run('OPENACE_QUALIFY UNIT=ace0 SLOT=0 STAGE=begin')
    heat_h0(r)
    r.run('OPENACE_QUALIFY TRIAL=1 STAGE=advance MM=5')
    unit = r.obj.coordinator.units['ace0']
    feed = unit.feed
    heater = r.printer.lookup_object('heaters').heater('extruder')
    def overshoot(*args):
        out = feed(*args)
        heater.target = 205
        return out
    unit.feed = overshoot
    with pytest.raises(FakeCommandError, match='thermal readiness'):
        r.run('OPENACE_QUALIFY TRIAL=1 STAGE=pair MM=5')
    unit.feed = feed
    assert qstatus(r)['stage'] == 'pair_pending'
    assert qstatus(r)['pending_half']['mm'] == 5
    before = list(r.device.moves)
    with pytest.raises(FakeCommandError, match='no MM'):
        r.run('OPENACE_QUALIFY TRIAL=1 STAGE=resume MM=5')
    with pytest.raises(FakeCommandError, match='thermal readiness'):
        r.run('OPENACE_QUALIFY TRIAL=1 STAGE=resume')
    heater.current = heater.target = 210
    r.run('OPENACE_QUALIFY TRIAL=1 STAGE=resume')
    assert qstatus(r)['stage'] == 'paired'
    assert r.device.moves == before
    with pytest.raises(FakeCommandError, match='accepted from pair_pending'):
        r.run('OPENACE_QUALIFY TRIAL=1 STAGE=resume')


def test_auto_unload_real_codec_source_config_and_barriers(rig):
    r = booted(rig, extra='[openace_path ace0:0]\npath_clear_mm: 75\n',
               verified=Rig.VERIFIED + ', tip_shape:h0:pla, unload_reverse:h0:5, path_clear:ace0:0')
    r.device.insert(1, material='PLA')
    assert r.wait(lambda: r.obj.coordinator.units['ace0'].snapshot().slots[1].present is True)
    r.run('OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=1 MATERIAL=PLA TEMP=210')
    r.obj.coordinator.config.print_active = lambda: True   # the persistent assist owner exists only during an active print
    sensor = r.printer.lookup_object('filament_switch_sensor filament0')
    assist_arrival(r, sensor)
    original = r.device._start_move
    def motion(fields):
        out = original(fields)
        if r.device.slots[0].state == 'rollback':
            sensor.set(False)
        if r.device.slots[1].state == 'feeding':
            sensor.set(True)
        return out
    r.device._start_move = motion
    tip = r.printer.lookup_object('gcode_macro _TIP_SHAPE_RETRACT')
    prep = r.printer.lookup_object('gcode_macro _OPENACE_ZRU_UNLOAD_PREP')
    def tip_call(gcmd):
        tip.variables['result'] = 'pla'
        h = r.printer.lookup_object('heaters').heater('extruder')
        h.current = h.target = 250
    prep.on_call = tip_call
    r.run('OPENACE_SELECT TOOL=0')
    count = len(r.device.moves)
    r.run('OPENACE_SELECT TOOL=1')
    moves = r.device.moves[count:]
    assert [x[1] for x in moves if x[2] == FEED_MODE_ROLLBACK] == [5, 75]   # hub clearance is one command
    assert any(x[0] == 1 and x[2] == FEED_MODE_FEED for x in moves)
    assert not r.printer.lookup_object('gcode_macro _OPENACE_ZRU_UNLOAD_CLEAR').calls
    status = r.obj.get_status(0)
    assert status['unload']['state'] == 'recipe_complete'
    assert status['path_clear_mm'] == {'ace0:0': 75}
    assert r.obj.coordinator.loaded.get('h0').destination.slot == 1


def test_source_unload_mode_reaches_runtime_and_status(rig):
    r = booted(rig, extra='[openace_path ace0:0]\npath_clear_mm: 75\nunload_mode: rollback_assist\n')
    assert r.obj.coordinator.config.unload_modes == {'ace0:0': 'rollback_assist'}
    assert r.obj.get_status(0)['unload_modes'] == {'ace0:0': 'rollback_assist'}


def test_rollback_assist_inlet_edge_confirms_raw_stop_before_real_clearance(rig):
    from openace.protocol.v2 import FEED_MODE_ROLLBACK_ASSIST
    r = booted(rig, extra='[openace_path ace0:0]\npath_clear_mm: 75\nunload_mode: rollback_assist\n',
               verified=Rig.VERIFIED + ', tip_shape:h0:pla, path_clear:ace0:0, '
               'stop_race:ace0, rollback_assist:ace0:0')
    r.device.insert(1, material='PLA')
    assert r.wait(lambda: r.obj.coordinator.units['ace0'].snapshot().slots[1].present is True)
    r.run('OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=1 MATERIAL=PLA TEMP=210')
    r.obj.coordinator.config.print_active = lambda: True   # the persistent assist owner exists only during an active print
    sensor = r.printer.lookup_object('filament_switch_sensor filament0')
    assist_arrival(r, sensor)
    original = r.device._start_move
    def motion(fields):
        out = original(fields)
        if r.device.slots[1].state == 'feeding':
            sensor.set(True)
        return out
    r.device._start_move = motion
    tip = r.printer.lookup_object('gcode_macro _TIP_SHAPE_RETRACT')
    prep = r.printer.lookup_object('gcode_macro _OPENACE_ZRU_UNLOAD_PREP')
    def tip_call(gcmd):
        tip.variables['result'] = 'pla'
        heater = r.printer.lookup_object('heaters').heater('extruder')
        heater.current = heater.target = 250
    prep.on_call = tip_call
    retract = r.printer.lookup_object('gcode_macro _OPENACE_ZRU_RETRACT')
    retract.on_call = lambda gcmd: sensor.set(False)
    r.run('OPENACE_SELECT TOOL=0')
    count = len(r.device.moves)
    r.run('OPENACE_SELECT TOOL=1')
    moves = r.device.moves[count:]
    assert [m[1] for m in moves if m[2] == FEED_MODE_ROLLBACK] == [75]   # hub clearance is one command
    assert len([m for m in moves if m[2] == FEED_MODE_ROLLBACK_ASSIST]) == 1
    assert r.obj.get_status(0)['unload']['state'] == 'recipe_complete'
    assert r.obj.coordinator.buffer_owners['h0']['slot'] == 1
