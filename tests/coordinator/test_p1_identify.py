"""RB-28 T-P1: identify filament openACE did not load, at a head with two or more ACE routes.

Each route gets a slow measured push then pull. The slot whose filament is in the head stalls both ways
(held at the cold nozzle or by the extruder); a free slot moves both ways; a slot wedged at the hub by
the occupant stalls forward and moves back. Exactly one occupant -> recorded and unloaded normally;
anything else -> an alert, nothing else moves, and the next press runs it again.
"""
import pytest

from openace.model.loaded import Evidence, HeadLoad
from openace.model.topology import Destination
from tests.coordinator.rig_helpers import observed_unit

A, B = Destination('h0', 'ace0', 0), Destination('h0', 'ace0', 1)


def sourceless(rig, behaviour, occupant=None):
    """h0 reads filament openACE did not load. `behaviour[slot]` = (push_fraction, pull_fraction) of
    each identification step that the unit delivers (1 free, 0 held). `occupant`: run on the RB-25
    tube rig with that slot's filament physically at the head, so the change that follows is real."""
    u = rig['unit']
    previous = None
    if occupant is not None:
        from tests.coordinator.test_slot_distances import tube_rig
        _c, _u, _p, tube, _store = tube_rig(rig)
        tube.pos[occupant] = tube.head_at[occupant]
        previous = u.travel_script
    else:
        observed_unit(u, rig['clock'])
    rig['loaded'].set('h0', HeadLoad.unknown())
    rig['printer'].set_sensor('h0', True)
    printer, coord = rig['printer'], rig['coord']
    real_set = printer.set_sensor

    def set_sensor(head, present):
        # Pulling a bystander back never clears the head: the occupant is still there.
        if head == 'h0' and present is False and \
                getattr(coord, 'identify_status', {}).get('state') == 'identifying':
            return
        real_set(head, present)
    printer.set_sensor = set_sensor
    log = []

    def script(kind, slot, op_id, commanded):
        if ':push:' not in op_id and ':pull:' not in op_id:
            return previous(kind, slot, op_id, commanded) if previous is not None else None
        push, pull = behaviour.get(slot, (1, 1))
        fraction = push if kind == 'feeding' else pull
        travel = abs(float(commanded or 0)) * fraction
        log.append((':push:' in op_id and 'push' or 'pull', slot, travel))
        return travel if kind == 'feeding' else -travel
    u.travel_script = script
    return log


def test_p1a_the_slot_held_both_ways_is_the_occupant_and_the_change_carries_on(rig):
    c = rig['coord']
    log = sourceless(rig, {0: (0, 0), 1: (1, 1)}, occupant=0)
    out = c.select_tool(1)
    assert out.ok, out
    assert c.identify_status['occupant'] == str(A)
    assert rig['loaded'].get('h0').destination == B and rig['loaded'].get('h0').verified
    free = [t for kind, slot, t in log if slot == 1]
    assert sum(t for kind, slot, t in log if slot == 1 and kind == 'push') == \
        sum(t for kind, slot, t in log if slot == 1 and kind == 'pull'), 'B ends where it started'


def test_p1b_a_wedged_bystander_is_cleared_before_the_occupant_unloads(rig):
    c = rig['coord']
    log = sourceless(rig, {0: (0, 1), 1: (0, 0)}, occupant=1)
    out = c.select_tool(0)
    assert out.ok, out
    assert c.identify_status['occupant'] == str(B)
    pulled_a = sum(t for kind, slot, t in log if slot == 0 and kind == 'pull')
    assert pulled_a == float(c.config.tip_identify_push_mm)
    parked = rig['loaded'].parked(A)
    assert parked is None or parked.get('p1_net_back', 0) <= float(c.config.tip_identify_push_mm)


def test_p1c_the_pull_does_not_depend_on_how_far_the_push_went(rig):
    c = rig['coord']
    log = sourceless(rig, {0: (0, 1), 1: (0, 0)})
    c.identify_occupant('h0')
    pulls = [t for kind, slot, t in log if slot == 0 and kind == 'pull']
    assert sum(pulls) == float(c.config.tip_identify_push_mm)


@pytest.mark.parametrize('behaviour,phrase', [
    ({0: (1, 1), 1: (1, 1)}, 'moved freely'),                     # nobody holds it
    ({0: (0, 0), 1: (0, 0)}, 'would not move either way'),        # two occupants
    ({0: (0, 0), 1: (0.5, 1)}, 'forward'),                        # a partial stall
])
def test_p1e_anything_but_exactly_one_occupant_is_an_alert_and_nothing_else_moves(rig, behaviour, phrase):
    c = rig['coord']
    sourceless(rig, behaviour)
    moves_before = None
    out = c.select_tool(1)
    assert not out.ok and out.stage == 'identify'
    assert 'did not load and could not match' in out.reason and phrase in out.reason, out.reason
    assert 'CONFIRM' not in out.reason and 'OPENACE_' not in out.reason
    kinds = [m[0] for m in rig['unit'].moves]
    assert all(':push:' in m[3] or ':pull:' in m[3] for m in rig['unit'].moves), rig['unit'].moves
    assert rig['printer'].extrudes == [] and not rig['printer'].retracts


def test_p1e_a_disconnected_route_is_an_alert(rig2):
    rig2['default'].assign(6, Destination('h0', 'ace1', 1), rig2['topo'])
    c = rig2['coord']
    sourceless(rig2, {0: (0, 0), 1: (1, 1)})
    rig2['units']['ace1'].disconnect()
    found, text = c.identify_occupant('h0')
    assert not found and 'disconnected' in text


def test_p1h_repeated_presses_never_leave_a_slot_more_than_one_push_behind(rig):
    c = rig['coord']
    log = sourceless(rig, {0: (0, 1), 1: (1, 1)})       # A blocked forward every time; nobody stalls both ways
    push = float(c.config.tip_identify_push_mm)
    for _ in range(4):
        found, _text = c.identify_occupant('h0')
        assert not found
    net = sum(-t if kind == 'push' else t for kind, slot, t in log if slot == 0)
    assert net <= push + 1e-6, log
    assert rig['loaded'].parked(A)['p1_net_back'] == push
    pulls = [t for kind, slot, t in log if slot == 0 and kind == 'pull']
    assert sum(pulls) == push, 'the first run pulls the push length, later runs nothing'


def test_p1h_net_back_survives_a_restart_and_resets_on_the_next_forward_move(rig):
    from openace.model.persistence import validated_parked
    c = rig['coord']
    sourceless(rig, {0: (0, 1), 1: (1, 1)})
    c.identify_occupant('h0')
    record = rig['loaded'].parked(A)
    key = 'h0<-ace0:0'
    assert validated_parked(key, record)['p1_net_back'] == record['p1_net_back']
    rig['loaded'].set_parked(A, 30.0, exact=True)          # any other move rewrites the record
    assert 'p1_net_back' not in rig['loaded'].parked(A)


def test_p1d_identification_runs_before_the_selection_heats(rig):
    c = rig['coord']
    sourceless(rig, {0: (0, 0), 1: (1, 1)}, occupant=0)
    calls = rig['printer'].calls
    order = []
    real_feed = rig['unit'].feed

    def feed(slot, *a, **k):
        order.append(('feed', len([x for x in rig['printer'].calls if x[0] == 'set_temp'])))
        return real_feed(slot, *a, **k)
    rig['unit'].feed = feed
    assert c.select_tool(1).ok
    first_identify = order[0]
    assert first_identify[1] == 0, 'no heat command before identification'


def test_t_p1g_push_shorter_than_threshold_plus_ten_is_a_config_error():
    from openace.binding.config_model import ConfigError, parse_config
    heads = {"h0": {"extruder": "extruder", "toolhead_sensor": "filament_switch_sensor filament0"}}
    with pytest.raises(ConfigError, match='tip_identify_push_mm'):
        parse_config({"printer_adapter": "zr_ultra", "tip_identify_push_mm": "14",
                      "tip_identify_moved_mm": "5"}, heads, {})


def test_p1f_a_route_parked_behind_its_hub_is_not_pushed_and_counts_as_free(rig):
    from tests.coordinator.test_slot_distances import seed
    c = rig['coord']
    log = sourceless(rig, {0: (1, 1), 1: (0, 0)}, occupant=1)
    store = rig['store']
    seed(c, store, A, hub=600.0, head=1650.0)
    push, margin = float(c.config.tip_identify_push_mm), float(c.config.hub_margin_mm)
    rig['loaded'].set_parked(A, 600.0 - push - margin - 10, exact=True)
    found, text = c.identify_occupant('h0')
    assert found, text
    assert not [entry for entry in log if entry[1] == 0], 'the staged route was moved'
    assert c.identify_status['routes'][str(A)]['result'] == 'staged'
