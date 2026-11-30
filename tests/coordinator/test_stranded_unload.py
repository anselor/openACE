"""A change cut short after the outgoing filament left the head sensor leaves it in the tube.

Live 2026-11-27: Green's unload was interrupted after tip shaping, the clear sensor recorded the head
empty, and Teal was then fed into the tube Green still occupied. The record now says which way the
filament was moving: an OUTGOING one with a clear sensor is brought back to the sensor and unloaded
properly. Since 2026-11-29 an INCOMING one is treated the same way (it may sit past the hub, in the
way of every other slot of the head); only selecting that same source simply feeds it on."""
from openace.model.loaded import Evidence, FilamentIdentity
from openace.model.topology import Destination
from tests.coordinator.test_next_unload import loaded

D0 = Destination("h0", "ace0", 0)


def _strand(rig, outgoing):
    c = loaded(rig)
    c.config.path_clear_mm['ace0:0'] = 125
    ident = rig['loaded'].get('h0').identity or FilamentIdentity()
    rig['loaded'].mark_in_transit('h0', D0, ident, outgoing=outgoing)
    rig['printer'].set_sensor('h0', False)
    return c


def test_outgoing_filament_with_a_clear_sensor_is_not_an_empty_head(rig):
    c = _strand(rig, outgoing=True)
    report = c.recover('h0')
    load = rig['loaded'].get('h0')
    assert load.evidence is Evidence.IN_TRANSIT_OUT and load.destination == D0
    assert any('in the tube' in line for line in report.applied), report


def test_unload_brings_stranded_filament_back_to_the_sensor_first(rig):
    c = _strand(rig, outgoing=True)
    before = len(rig['unit'].moves)
    out = c.unload_head('h0')
    assert out.ok, out
    kinds = [m[0] for m in rig['unit'].moves[before:]]
    assert 'retract' in kinds
    first_retract = kinds.index('retract')
    assert any(k != 'retract' for k in kinds[:first_retract]), kinds   # it was fed forward first
    assert rig['loaded'].get('h0').verified_empty


def test_incoming_filament_with_a_clear_sensor_is_withdrawn_not_recorded_empty(rig):
    """Changed 2026-11-29 (owner and coordinator: never lose track of filament in a shared path).
    This used to say an INCOMING filament with a clear sensor never reached the head, so the head was
    empty and OPENACE_UNLOAD did nothing. On hardware that left A2 past the hub, and the next load
    jammed against it. The clear sensor speaks for the head, not the tube: the incoming filament is
    brought to the sensor and unloaded, exactly as an outgoing one is."""
    c = _strand(rig, outgoing=False)
    before = len(rig['unit'].moves)
    out = c.unload_head('h0')
    assert out.ok and 'already empty' not in out.reason, out
    kinds = [m[0] for m in rig['unit'].moves[before:]]
    assert 'retract' in kinds and kinds.index('retract') > 0, kinds   # fed forward first
    assert rig['loaded'].get('h0').verified_empty


def test_stranded_filament_whose_slot_lost_it_is_refused_and_kept(rig):
    """Changed 2026-11-29 (owner: never lose track of filament in a shared path). This used to record
    the head empty. Nothing can pull the strand back, so nothing moves, the record stays, and the
    person is told to clear it by hand; RECOVER (or the next press, 2026-11-29 "no recovery
    ceremony") then records empty, since the slot no longer grips."""
    c = _strand(rig, outgoing=True)
    rig['unit']._present[0] = None
    before = len(rig['unit'].moves)
    out = c.unload_head('h0')
    assert not out.ok and "ace0:0's filament may still be in head h0's path" in out.reason, out
    assert len(rig['unit'].moves) == before
    load = rig['loaded'].get('h0')
    assert load.moving and load.destination == D0
    c.recover('h0')
    assert rig['loaded'].get('h0').verified_empty


def test_selecting_the_stranded_source_feeds_it_on_without_an_unload(rig):
    c = _strand(rig, outgoing=True)
    before = len(rig['unit'].moves)
    out = c.select_tool(0)
    assert out.ok, out
    assert 'retract' not in [m[0] for m in rig['unit'].moves[before:]]
    assert rig['loaded'].get('h0').verified and rig['loaded'].get('h0').destination == D0


def test_loading_into_a_head_whose_sensor_reads_clear_moves_only_the_requested_spool(rig):
    """Live 2026-11-27, RESUME after a runout: every spool on the head's hub was pulled back 50 mm
    per attempt, ejecting the freshly inserted one and winding a bystander out of its slot."""
    from openace.model.loaded import HeadLoad
    c = rig['coord']
    other = Destination("h0", "ace0", 1)
    c._adaptive_sources = lambda d: [D0, other]            # two slots share this head's hub
    rig['printer'].set_sensor('h0', False)
    rig['loaded'].set('h0', HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    before = len(rig['unit'].moves)
    out = c.select_tool(0)
    assert out.ok, out
    assert c._selection_adaptive_sources == []
    moves = rig['unit'].moves[before:]
    assert moves and all(m[1] == 0 for m in moves), moves   # slot 0 only
    assert 'retract' not in [m[0] for m in moves]


def test_a_hand_fed_head_with_filament_at_its_sensor_is_loaded_without_a_confirmation(rig):
    """Owner, 2026-11-27: the two external heads published as unknown with blank filament."""
    c, topo = rig['coord'], rig['topo']
    direct = [h for h in topo.heads
              if [d for d in topo.destinations() if d.head == h] and all(d.is_direct for d in topo.destinations() if d.head == h)]
    if not direct:
        import pytest
        pytest.skip("this rig has no hand-fed head")
    head = direct[0]
    rig['printer'].set_sensor(head, True)
    assert c.settle_direct_heads() == [head]
    load = rig['loaded'].get(head)
    assert load.state == 'loaded' and load.destination.is_direct and load.verified
    assert c.settle_direct_heads() == []
