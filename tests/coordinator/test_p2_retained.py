"""RB-28 T-P2: filament the slot does not pull back is purged, never asked about.

A pull-back that ends with the head sensor still reading filament (a broken strand, a runout tail, a
replaced unit's old filament) gets the runout purge, watching the sensor: it clears -> one more purge,
the head is empty and the change carries on; it does not -> an alert ("broken filament ... or the
sensor may be faulty"). For a broken strand the slot that still grips the spool-side piece is found
forward and taken home before any other slot moves.
"""
import pytest

from openace.model.loaded import Evidence, HeadLoad
from openace.model.topology import Destination

D0, D1 = Destination('h0', 'ace0', 0), Destination('h0', 'ace0', 1)


def stuck_strand(rig, clear_after_mm=None, measuring=True):
    """The head sensor stays present through the pull-back (a broken piece sits in the head); it clears
    only after `clear_after_mm` of purge (None: never). Returns the purge ledger."""
    printer = rig['printer']
    if measuring:
        rig['unit'].declare(measures_travel=True)     # an ACE 2 measures its moves
    real_set, real_extrude = printer.set_sensor, printer.extrude
    state = {'purged': 0, 'cleared': False, 'order': []}

    def set_sensor(head, present):
        if head == 'h0' and present is False and not state['cleared']:
            return                                       # the broken piece still trips the sensor
        real_set(head, present)

    def extrude(head, mm, op_id):
        if ':tail:' in op_id:
            state['purged'] += mm
            state['order'].append(('purge', mm))
            if clear_after_mm is not None and state['purged'] >= clear_after_mm and not state['cleared']:
                state['cleared'] = True
                real_set(head, False)
        return real_extrude(head, mm, op_id)
    printer.set_sensor, printer.extrude = set_sensor, extrude
    unit = rig['unit']
    real_feed = unit.feed

    def feed(slot, *a, **k):
        state['order'].append(('feed', slot))
        return real_feed(slot, *a, **k)
    unit.feed = feed
    return state


def measuring_rig(rig, fixed=False):
    """A measuring ACE 2 (the RB-25 tube rig), A loaded into h0. `fixed`: both routes have a configured
    path_clear_mm, so they are fixed-path routes rather than RB-25 ones."""
    from tests.coordinator.test_slot_distances import tube_rig, load_a, seed
    c, u, p, tube, store = tube_rig(rig)
    if fixed:
        # A's route is fixed-path. A fixed-path swap bounds the incoming arrival by the occupant's
        # withdrawal, the same as a normal fixed-path unload leaves it; B waits near its hub.
        c.config.path_clear_mm.update({'ace0:0': 450})
        tube.pos[1] = 750.0
    load_a(c, tube)
    return c, u, tube


def test_p2a_the_purge_clears_the_head_then_one_more_purge_and_the_change_carries_on(rig):
    c, u, tube = measuring_rig(rig)
    state = stuck_strand(rig, clear_after_mm=60)
    out = c.select_tool(1)
    assert out.ok, out
    total = int(c.config.runout_purge_mm)
    assert state['purged'] == 60 + total, state
    assert rig['loaded'].get('h0').destination == D1 and rig['loaded'].get('h0').verified


def test_p2b_a_sensor_still_present_after_the_purge_is_an_alert(rig):
    c, u, tube = measuring_rig(rig)
    state = stuck_strand(rig, clear_after_mm=None)
    out = c.select_tool(1)
    assert not out.ok
    assert 'broken filament' in out.reason and 'sensor may be faulty' in out.reason, out.reason
    assert 'CONFIRM' not in out.reason and 'OPENACE_' not in out.reason
    assert c.paused['stage'] == 'retained'                 # what a screen keys on, never the words
    assert state['purged'] <= 2 * int(c.config.runout_purge_mm)
    assert not any(kind == 'feed' and slot == 1 for kind, slot in state['order']), 'the incoming slot moved'


def test_p2c_the_gripping_slot_is_found_forward_and_home_before_the_incoming_slot_moves(rig):
    """RB-25 tube rig: A's strand breaks in the head; after the purge clears it, A (still gripping the
    spool-side piece) is fed forward to the empty head's sensor and taken home before B feeds."""
    from tests.coordinator.test_slot_distances import tube_rig, load_a
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    state = stuck_strand(rig, clear_after_mm=30)
    u.moves.clear()
    out = c.select_tool(1)
    assert out.ok, out
    order = state['order']
    last_purge = max(i for i, step in enumerate(order) if step[0] == 'purge')
    after = [slot for kind, slot in order[last_purge + 1:] if kind == 'feed']
    assert after and after[0] == 0, ('slot 0 (the gripping slot) is found forward first', order)
    assert 1 in after and after.index(1) > after.index(0)
    assert c._position(D0)[0] == 'rest', c.loaded.parked(D0)
    assert c.loaded.get('h0').destination == D1


def test_p2_a_standalone_unload_purges_and_ends_empty(rig):
    c, u, tube = measuring_rig(rig)
    stuck_strand(rig, clear_after_mm=40)
    out = c.unload_head('h0')
    assert out.ok, out
    assert rig['loaded'].get('h0').verified_empty


def test_p2_runout_tail_a_slot_reading_empty_is_purged_without_a_pull_back_search(rig):
    """The spool ran out or was taken out: its tail is in the head and nothing grips it. The purge
    clears it and the change carries on; the empty slot is not searched for."""
    c = rig['coord']
    assert c.select_tool(0).ok
    rig['unit'].remove(0)
    state = stuck_strand(rig, clear_after_mm=20, measuring=False)
    out = c.select_tool(1)
    assert out.ok, out
    assert not any(kind == 'feed' and slot == 0 for kind, slot in state['order'])
    assert rig['loaded'].get('h0').destination == D1


def test_p2_runout_tail_on_a_standalone_unload(rig):
    c = rig['coord']
    assert c.select_tool(0).ok
    rig['unit'].remove(0)
    stuck_strand(rig, clear_after_mm=20, measuring=False)
    out = c.unload_head('h0')
    assert out.ok, out
    assert rig['loaded'].get('h0').verified_empty


def test_p2c_on_a_fixed_path_route_the_gripping_slot_is_localized_not_rolled_back_blind(rig):
    """Review (deviation 4): with path_clear_mm configured the incoming load's initial rollback used to
    pull the spool-side piece back the full retract_mm, blind. It is found forward instead, taken home,
    and never pulled out of its unit."""
    c, u, tube = measuring_rig(rig, fixed=True)
    assert not c._rb25(D0)
    c.config.path_clear_mm['ace0:1'] = 450                                 # a fixed-path route
    state = stuck_strand(rig, clear_after_mm=30)
    out = c.select_tool(1)
    assert out.ok, out
    order = state['order']
    last_purge = max(i for i, step in enumerate(order) if step[0] == 'purge')
    after = [slot for kind, slot in order[last_purge + 1:] if kind == 'feed']
    assert after and after[0] == 0, ('slot 0 is found forward first', order)
    assert 0 not in tube.out_of_unit and tube.lowest[0] > -100, tube.lowest
    assert c.loaded.get('h0').destination == D1

def test_p2c_a_unit_that_cannot_measure_ends_in_the_broken_strand_alert(rig):
    c = rig['coord']
    assert c.select_tool(0).ok
    state = stuck_strand(rig, clear_after_mm=30, measuring=False)
    out = c.select_tool(1)
    assert not out.ok and 'broken filament' in out.reason and "head h0's tube" in out.reason, out.reason
    assert not any(kind == 'feed' and slot == 1 for kind, slot in state['order']), 'the incoming slot moved'
