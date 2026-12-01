"""Klipper layer, real codec: a head left in transit with ANOTHER slot's incoming filament (a Stop
pressed during its feed, live 2026-11-29) has that slot brought back to the sensor and pulled clear of
the hub before the requested slot feeds. Coordinator detail: tests/coordinator/test_stranded_incoming.py."""
from openace.model.loaded import FilamentIdentity
from openace.model.topology import Destination
from openace.protocol.v2 import FEED_MODE_FEED, FEED_MODE_ROLLBACK
from tests.klipper.test_full_extra import Rig, rig  # noqa: F401
from tests.klipper.klipper_helpers import booted


def test_another_slots_stranded_feed_is_withdrawn_before_the_requested_slot_feeds(rig):
    r = booted(rig, extra='[openace_path ace0:0]\npath_clear_mm: 75\n[openace_path ace0:1]\npath_clear_mm: 75\n',
               verified=Rig.VERIFIED + ', tip_shape:h0:pla, unload_reverse:h0:5, path_clear:ace0:0, '
                                       'path_clear:ace0:1')
    r.device.insert(1, material='PLA')
    assert r.wait(lambda: r.obj.coordinator.units['ace0'].snapshot().slots[1].present is True)
    r.run('OPENACE_SET_FILAMENT HEAD=h0 UNIT=ace0 SLOT=1 MATERIAL=PLA TEMP=210')
    sensor = r.printer.lookup_object('filament_switch_sensor filament0')
    original = r.device._start_move

    def motion(fields):
        out = original(fields)
        if any(r.device.slots[i].state == 'rollback' for i in (0, 1)):
            sensor.set(False)
        if r.device.slots[1].state == 'feeding':
            sensor.set(True)
        return out
    r.device._start_move = motion
    # What a Stop during slot 2's feed leaves on disk: slot 2 incoming, sensor clear.
    r.obj.store.loaded.mark_in_transit('h0', Destination('h0', 'ace0', 1),
                                       FilamentIdentity('PLA', '', 210, 60))
    sensor.set(False)
    count = len(r.device.moves)
    r.run('OPENACE_SELECT TOOL=0')
    moves = r.device.moves[count:]
    first_slot0 = next(i for i, m in enumerate(moves) if m[0] == 0)
    before = moves[:first_slot0]
    assert any(m[0] == 1 and m[2] == FEED_MODE_FEED for m in before), moves      # brought to the sensor
    assert any(m[0] == 1 and m[2] == FEED_MODE_ROLLBACK and m[1] == 75 for m in before), moves  # clear of the hub
    load = r.obj.coordinator.loaded.get('h0')
    assert load.verified and load.destination == Destination('h0', 'ace0', 0)


