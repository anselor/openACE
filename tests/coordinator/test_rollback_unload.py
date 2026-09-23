"""Rollback assist stays an explicit qualified recipe; never an automatic fallback."""
from dataclasses import replace
from types import SimpleNamespace
import pytest
from openace.interfaces.types import OpResult


def configured(rig):
    c, u = rig['coord'], rig['unit']
    u.requires_buffer_assist = True
    u.config = SimpleNamespace(assist_mode='buffer')
    u._caps = replace(u.capabilities(), rollback_assist=True)
    c.config.unload_modes['ace0:0'] = 'rollback_assist'
    assert c.select_tool(0).ok
    u.moves.clear()
    return c, u, rig['printer']


def edge_on_retract(rig, p):
    real = p.retract
    def retract(*args):
        result = real(*args)
        rig['clock'].schedule(rig['clock'].now() + .1, lambda: p.set_sensor('h0', False))
        return result
    p.retract = retract


def test_explicit_reverse_arms_after_tip_stops_on_edge_before_clearance(rig):
    c, u, p = configured(rig)
    edge_on_retract(rig, p)
    real_tip = p.unload_prep
    def tip(*args):
        assert not c.buffer_owners
        return real_tip(*args)
    p.unload_prep = tip
    real_retract = u.retract
    def clearance(slot, mm, timeout, op):
        assert ':path:' in op  # no paired ACE retracts
        assert not c.buffer_owners
        assert any(':rollback:edge-stop' in call[-1] for call in u.calls)
        return real_retract(slot, mm, timeout, op)
    u.retract = clearance
    out = c.select_tool(1)
    assert out.ok, out
    assert c.unload_status['mode'] == 'rollback_assist'
    assert len(p.retracts) == 1
    assert len([x for x in u.calls if x[0] == 'rollback_assist_on']) == 1


@pytest.mark.parametrize('missing', ['capability'])
def test_reverse_qualification_missing_refuses_without_motion(rig, missing):
    c, u, p = configured(rig)
    if missing == 'capability':
        u._caps = replace(u.capabilities(), rollback_assist=False)
    else:
        prefix = 'rollback_assist:' if missing == 'token' else 'stop_race:'
    p.calls.clear()
    out = c.select_tool(1)
    assert not out.ok and out.stage == 'preflight'
    assert not p.calls and not u.moves


def test_reverse_fault_never_falls_back_or_feeds_new_source(rig):
    c, u, p = configured(rig)
    real = u.assist
    def reject(slot, on, op, direction='feed'):
        if on and direction == 'rollback':
            return OpResult(False, op, 'NAK')
        return real(slot, on, op, direction)
    u.assist = reject
    out = c.select_tool(1)
    assert not out.ok
    assert not u.moves
    assert not p.retracts


def test_reverse_stop_failure_prevents_clearance_and_keeps_unknown(rig):
    c, u, p = configured(rig)
    edge_on_retract(rig, p)
    real = u.stop
    def stop(slot, op):
        if ':rollback:edge-stop' in op or op.startswith('buffer-off'):
            return OpResult(False, op, 'NAK')
        return real(slot, op)
    u.stop = stop
    # assist(False) is the confirmed-off primitive, and must fail too.
    assist = u.assist
    def refuse_off(slot, on, op, direction='feed'):
        if not on and p.retracts:
            return OpResult(False, op, 'NAK')
        return assist(slot, on, op, direction)
    u.assist = refuse_off
    out = c.select_tool(1)
    assert not out.ok
    assert not u.moves
    assert rig['loaded'].get('h0').state == 'unknown'


def test_tip_clear_then_present_refuses_before_reverse_arm(rig):
    c, u, p = configured(rig)
    real = p.unload_prep
    def tip(*args):
        result = real(*args)
        p.set_sensor('h0', False)
        p.set_sensor('h0', True)
        return result
    p.unload_prep = tip
    out = c.select_tool(1)
    assert not out.ok and 'changed back' in out.reason
    assert not any(x[0] == 'rollback_assist_on' for x in u.calls)
    assert not u.moves


def test_inlet_edge_during_assist_start_never_commands_extruder(rig):
    c, u, p = configured(rig)
    assist = u.assist
    def clear_while_arming(slot, on, op, direction='feed'):
        result = assist(slot, on, op, direction)
        if on and direction == 'rollback':
            p.set_sensor('h0', False)
        return result
    u.assist = clear_while_arming
    out = c.select_tool(1)
    assert out.ok, out
    assert not p.retracts
    assert any(':rollback:edge-stop' in x[-1] for x in u.calls)
    assert [x[2] for x in u.moves if x[0] == 'retract'] == [50]
