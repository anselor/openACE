from openace.interfaces.types import ASSIST_BUFFER, AssistCaps
"""Supervised mode3 qualification: commands never qualify their own hardware tokens."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from openace.interfaces.types import Event, EventKind, OpResult
from tests.coordinator.test_qualify import reverse_ready, stage, held


def ready(rig, limit=133):
    u, c = rig['unit'], rig['coord']
    u.declare(assist=AssistCaps(kind=ASSIST_BUFFER, rollback=True, required_while_loading=True))
    reverse_ready(rig, limit)


def arm(rig):
    result = stage(rig, 'rollback_begin', confirm=True)
    assert result.ok, result
    assert result.state == 'rollback_assisting'


def test_rollback_trial_first_one_then_five_stops_after_each_bounded_pull(rig):
    ready(rig)
    arm(rig)
    assert not stage(rig, 'rollback_pull', mm=5, confirm=True).ok
    out = stage(rig, 'rollback_pull', mm=1, confirm=True)
    assert out.ok and out.state == 'reverse_ready', out
    assert 'h0' not in rig['coord'].buffer_owners
    arm(rig)
    assert stage(rig, 'rollback_pull', mm=5, confirm=True).ok
    assert rig['coord'].qualification_status()['rollback_mm'] == 6
    assert [n for h, n, op in rig['printer'].retracts] == [1, 5]
    assert not rig['unit'].moves  # never a bounded ACE retract as an implicit fallback
    assert held(rig)


@pytest.mark.parametrize('missing', ['capability', 'confirmation', 'inlet'])
def test_reverse_start_requires_independent_stop_qualification_held_strand(rig, missing):
    ready(rig)
    if missing == 'capability':
        rig['unit']._caps = replace(rig['unit'].capabilities(), assist=replace(rig['unit'].capabilities().assist, rollback=False))
    if missing == 'inlet':
        rig['printer'].set_sensor('h0', False)
    result = stage(rig, 'rollback_begin', confirm=missing != 'confirmation')
    assert not result.ok
    assert not any(x[0] == 'rollback_assist_on' for x in rig['unit'].calls)


@pytest.mark.parametrize('mm', [0, 6, 1.1, True])
def test_reverse_pull_bounds_leave_assist_under_explicit_owner(rig, mm):
    ready(rig)
    arm(rig)
    assert not stage(rig, 'rollback_pull', mm=mm, confirm=True).ok
    assert not rig['printer'].retracts
    assert stage(rig, 'rollback_end').ok
    assert held(rig)


def test_reverse_envelope_and_opposite_direction_never_fallback(rig):
    ready(rig, 1)
    arm(rig)
    for name in ('assist_begin', 'assist_pull', 'pair', 'advance', 'unload_pair'):
        assert not stage(rig, name, mm=1, confirm=True).ok
    assert stage(rig, 'rollback_pull', mm=1, confirm=True).ok
    assert not stage(rig, 'unload_pair', mm=1).ok
    arm(rig)
    assert not stage(rig, 'rollback_pull', mm=1, confirm=True).ok
    assert stage(rig, 'abort').ok
    rig['coord'].recover()
    assert not held(rig)


def test_sensor_edge_stops_immediately_before_extruder_completion(rig):
    ready(rig)
    arm(rig)
    p, u = rig['printer'], rig['unit']
    real = p.retract
    def retract(head, mm, op):
        p.set_sensor(head, False)
        assert any('rollback-edge' in call[2] for call in u.calls if call[0] == 'stop')
        return real(head, mm, op)
    p.retract = retract
    result = stage(rig, 'rollback_pull', mm=1, confirm=True)
    assert result.ok and result.state == 'cleaned', result
    assert rig['coord'].qualification_status()['rollback_inlet_clear']
    assert not rig['coord'].buffer_owners
    assert held(rig)  # inlet clearance is not slot/hub arrival


def test_stale_sensor_edge_does_not_stop_owned_reverse(rig):
    ready(rig)
    arm(rig)
    c, p, u = rig['coord'], rig['printer'], rig['unit']
    snap = p.snapshot()
    before = list(u.calls)
    c._rollback_sensor_event(Event(EventKind.SENSOR_CHANGED, 'printer', snap.session - 1,
                                  snap.seq + 20, None, {'head': 'h0', 'present': False}))
    assert u.calls == before
    assert not c.current_trial().rollback_edge


@pytest.mark.parametrize('failure', ['temperature', 'mount', 'barrier', 'disconnect'])
def test_reverse_revalidation_stops_without_extruder_or_pair_fallback(rig, failure):
    ready(rig)
    arm(rig)
    p = rig['printer']
    if failure == 'temperature':
        p._temps['h0'] = [25, 0]
    if failure == 'mount':
        p.mounted_override['h0'] = False
    if failure == 'barrier':
        p.settle_motion = lambda: (False, "barrier unavailable")
    if failure == 'disconnect':
        rig['unit'].disconnect()
    result = stage(rig, 'rollback_pull', mm=1, confirm=True)
    assert not result.ok
    assert not p.retracts and not rig['unit'].moves
    assert held(rig)
    assert stage(rig, 'abort').state == 'aborted'


def test_reverse_extruder_failure_keeps_uncertain_attempt_and_motion_hold(rig):
    ready(rig)
    arm(rig)
    def broken(head, mm, op):
        raise RuntimeError('after extruder submission')
    rig['printer'].retract = broken
    with pytest.raises(RuntimeError):
        stage(rig, 'rollback_pull', mm=1, confirm=True)
    trial = rig['coord'].current_trial()
    assert trial.state == 'stopped' and trial.uncertain
    assert rig['coord'].operation_manager.motion_hold_reasons()
    assert not rig['coord'].buffer_owners
    assert held(rig)
