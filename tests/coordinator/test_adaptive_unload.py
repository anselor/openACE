"""Adaptive clearance requires actual attributed reverse observations, never MOTION_DONE alone."""
import pytest
from tests.coordinator.rig_helpers import observed_unit


def recipe(rig, distance=0):
    c, u, p = rig['coord'], rig['unit'], rig['printer']
    assert c.select_tool(0).ok
    observed_unit(u, rig['clock'])
    c.config.path_clear_mm['ace0:0'] = distance
    if distance == 0:
        c.config.path_clear_mm.pop('ace0:0')
    load = c.loaded.get('h0')
    result, errors = c._unload_recipe(load.destination, load, adaptive=True)
    assert not errors
    c.unload_status = {'attempts': []}
    p.set_sensor('h0', False)
    for op in ('adaptive-1', 'adaptive-2', 'adaptive-3', 'a', 'cached'):
        c.operation_manager.ensure(op, 'h0', 'test')
    return c, u, p, result


def test_adaptive_recipe_uses_a_configured_clearance_and_zero_without_one(rig):
    """Operator 2026-09-22: a configured [openace_path] distance is the qualification; no token."""
    c, u, p, r = recipe(rig)
    assert r['adaptive'] and r['path_clear_mm'] == 0
    c.config.path_clear_mm['ace0:0'] = 99
    load = c.loaded.get('h0')
    r, errors = c._unload_recipe(load.destination, load, adaptive=True)
    assert not errors and r['path_clear_mm'] == 99
    c.config.path_clear_mm.clear()
    r, errors = c._unload_recipe(load.destination, load, adaptive=True)
    assert not errors and r['path_clear_mm'] == 0
def test_adaptive_reverse_credits_decoder_only_after_confirmed_stop(rig):
    c, u, p, r = recipe(rig)
    u.observed_reverse = [dict(decoder_mm=-18,motor_length_mm=20,motor_steps=240),
                          dict(decoder_mm=-2,motor_length_mm=2,motor_steps=24)]
    assert not c._adaptive_retract_source(r, 'adaptive-1', 'adaptive-1:source:0', 20)
    assert r['clearance_observed_mm'] == 18   # 2 mm shortfall is within counter tolerance: credited as observed, no catch-up
    assert [a['telemetry']['travel_mm'] for a in c.unload_status['attempts']]==[-18]
    assert any(call[0] == 'stop' for call in u.calls)


@pytest.mark.parametrize('observation', [
    {'status': 'measured', 'travel_mm': float('nan')},
    {'status': 'rejected', 'reason': 'driver rejected invalid telemetry'},
    {'decoder_mm': 20},
])
def test_invalid_or_wrong_direction_reverse_refuses_credit(rig, observation):
    c, u, p, r = recipe(rig)
    u.observed_reverse = observation
    why = c._adaptive_retract_source(r, 'adaptive-1', 'adaptive-1:source:0', 20)
    assert why
    assert r['clearance_observed_mm'] == 0


def test_missing_telemetry_support_refuses_before_motion(rig):
    c, u, p, r = recipe(rig)
    u.declare(measures_travel=False)
    u.moves.clear()
    assert c._adaptive_retract_source(r, 'a', 'a:0', 20)
    assert not u.moves


def test_adaptive_unload_initial_zero_ends_at_clear_edge_without_hub_claim(rig):
    c, u, p, r = recipe(rig)
    p.set_sensor('h0', True)
    u.observed_reverse=dict(decoder_mm=-5,motor_length_mm=5,motor_steps=60)
    assert not c._automatic_unload(r, 'a')
    assert c.unload_status['state'] == 'recipe_complete'
    assert 'hub clearance not established' in c.unload_status['evidence']
    assert r['clearance_observed_mm'] == 0


def test_adaptive_configured_clearance_observed_in_chunks(rig):
    c, u, p, r = recipe(rig, 60)
    p.set_sensor('h0', True)
    # First reverse is paired to clear nip; only post-edge path observations are credited.
    u.observed_reverse = [dict(decoder_mm=-5,motor_length_mm=5,motor_steps=60),
                          dict(decoder_mm=-49,motor_length_mm=50,motor_steps=600),
                          dict(decoder_mm=-1,motor_length_mm=1,motor_steps=12),
                          dict(decoder_mm=-10,motor_length_mm=10,motor_steps=120)]
    assert not c._automatic_unload(r, 'a')
    assert r['clearance_observed_mm'] == 50   # 49 + 1 catch-up: shortfall 10 is within the 10 mm tolerance


@pytest.mark.parametrize('observation', [
    dict(decoder_mm=0,motor_length_mm=5,motor_steps=60),
    dict(status='rejected', reason='driver rejected invalid telemetry'),
])
def test_paired_nip_reverse_also_validates_telemetry_before_continuing(rig,observation):
    c,u,p,r=recipe(rig)
    p.set_sensor('h0',True)
    u.observed_reverse=observation
    why=c._automatic_unload(r,'a')
    assert why and ('observation' in why or 'consecutive no-progress' in why)
    assert len([m for m in u.moves if m[0]=='retract']) == (2 if observation.get('decoder_mm')==0 else 1)
    assert r['clearance_observed_mm']==0


def test_valid_nip_reverse_is_measured_but_never_clearance_credited(rig):
    c,u,p,r=recipe(rig)
    p.set_sensor('h0',True)
    u.observed_reverse=dict(decoder_mm=-5,motor_length_mm=5,motor_steps=60)
    assert not c._automatic_unload(r,'a')
    assert r['last_reverse_observation']['actual_mm']==5
    assert r['clearance_observed_mm']==0
    assert c.unload_status['attempts'][-1]['telemetry']['travel_mm']==-5


def test_cached_adaptive_clearance_uses_configured_adaptive_deadline(rig):
    c, u, p, r = recipe(rig, 60)
    p.set_sensor('h0', True)
    c.config.retract_timeout_s = .1
    c.config.adaptive_timeout_s = 120
    u.observed_reverse = [dict(decoder_mm=-5, motor_length_mm=5, motor_steps=60),
                          dict(decoder_mm=-49, motor_length_mm=50, motor_steps=600),
                          dict(decoder_mm=-1,motor_length_mm=1,motor_steps=12),
                          dict(decoder_mm=-10, motor_length_mm=10, motor_steps=120)]
    assert not c._automatic_unload(r, 'cached')
    assert r['clearance_observed_mm'] == 50   # shortfall 10 is within the 10 mm tolerance


def test_reverse_over_read_is_accepted_and_credited(rig):
    """Live 2026-09-20: a 1094 mm clearance read a few mm over, a 3 mm band rejected it, nothing was
    credited and the retry re-ran the whole clearance, pulling the filament out of the ACE. Operator
    rule: over is accepted; only a shortfall of more than 10 mm earns a further move. RB-34: the hub clearance
    is credited by the smaller count, the larger is kept for the eject side (clearance_high_mm, rb25c_w_max)."""
    c, u, p, r = recipe(rig)
    u.observed_reverse = dict(decoder_mm=-24, motor_length_mm=20, motor_steps=240)
    assert not c._adaptive_retract_source(r, 'adaptive-1', 'adaptive-1:source:0', 20)
    assert r['clearance_observed_mm'] == 20 and r['clearance_high_mm'] == 24
    c, u, p, r = recipe(rig)
    u.observed_reverse = dict(decoder_mm=-35, motor_length_mm=20, motor_steps=240)
    assert not c._adaptive_retract_source(r, 'adaptive-2', 'adaptive-2:source:0', 20)
    assert r['clearance_observed_mm'] == 20 and r['clearance_high_mm'] == 35


def test_source_slot_reporting_empty_stops_every_further_retract(rig, monkeypatch):
    """Operator rule (2026-09-20): the ACE's slot flag going empty means the filament left the gear."""
    from openace.interfaces.types import SlotSnapshot, UnitSnapshot
    c, u, p, r = recipe(rig)
    real = u.snapshot
    def snapshot():
        snap = real()
        slots = list(snap.slots); s = slots[0]
        slots[0] = SlotSnapshot(s.index, False, s.has_identity, s.motion, s.identity,
                                s.firmware_identified, s.filament_state, s.filament_word, s.position)
        return UnitSnapshot(snap.unit, snap.session, snap.seq, snap.connected, slots, snap.fault,
                            snap.device)
    monkeypatch.setattr(u, 'snapshot', snapshot)
    moves = len(u.moves)
    why = c._adaptive_retract_source(r, 'adaptive-3', 'adaptive-3:source:0', 20)
    assert 'reports no filament' in why and 'reload' in why
    assert len(u.moves) == moves                        # nothing was commanded
    assert not c._unload_retryable(why)


def test_failed_catch_up_keeps_the_travel_the_first_command_observed(rig):
    """Codex review 2026-09-20: 100 mm requested, 70 observed, then the catch-up fails: the 70 must be
    credited under the parent submission so a retry continues from where the filament is."""
    c, u, p, r = recipe(rig)
    u.observed_reverse = [dict(decoder_mm=-70, motor_length_mm=70, motor_steps=864),
                          dict(status='rejected', reason='driver rejected invalid telemetry')]
    why = c._adaptive_retract_source(r, 'adaptive-1', 'adaptive-1:source:0', 100)
    assert why
    assert r['clearance_observed_mm'] == 70


def test_budget_exhaustion_after_partial_travel_still_credits_it(rig):
    """Codex second pass 2026-09-20: 100 requested, 70 observed, then zero-travel catch-ups until the
    budget refuses: the 70 must still be credited under the parent submission."""
    c, u, p, r = recipe(rig)
    u.observed_reverse = [dict(decoder_mm=-70, motor_length_mm=70, motor_steps=864)] + \
                         [dict(decoder_mm=0, motor_length_mm=30, motor_steps=370)] * 12
    why = c._adaptive_retract_source(r, 'adaptive-1', 'adaptive-1:source:0', 100)
    assert why and ('no-progress' in why or 'budget' in why)
    assert r['clearance_observed_mm'] == 70
