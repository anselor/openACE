from openace.interfaces.types import ASSIST_BUFFER, AssistCaps
"""Rollback assist stays an explicit qualified recipe; never an automatic fallback."""
from dataclasses import replace
from types import SimpleNamespace
import pytest
from openace.interfaces.types import OpResult


def configured(rig):
    c, u = rig['coord'], rig['unit']
    u.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True))
    u._caps = replace(u.capabilities(), assist=replace(u.capabilities().assist, rollback=True))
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
        u._caps = replace(u.capabilities(), assist=replace(u.capabilities().assist, rollback=False))
    else:
        prefix = 'rollback_assist:' if missing == 'token' else 'stop_race:'
    p.calls.clear()
    out = c.select_tool(1)
    assert not out.ok and out.stage == 'preflight'
    assert not p.calls and not u.moves


def test_reverse_fault_never_falls_back_or_feeds_new_source(rig):
    c, u, p = configured(rig)
    real = u.assist
    def reject(slot, on, op, direction='feed', purpose=None):
        if on and direction == 'rollback':
            return OpResult(False, op, 'NAK')
        return real(slot, on, op, direction, purpose=purpose)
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
    def refuse_off(slot, on, op, direction='feed', purpose=None):
        if not on and p.retracts:
            return OpResult(False, op, 'NAK')
        return assist(slot, on, op, direction, purpose=purpose)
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
    def clear_while_arming(slot, on, op, direction='feed', purpose=None):
        result = assist(slot, on, op, direction, purpose=purpose)
        if on and direction == 'rollback':
            p.set_sensor('h0', False)
        return result
    u.assist = clear_while_arming
    out = c.select_tool(1)
    assert out.ok, out
    assert not p.retracts
    assert any(':rollback:edge-stop' in x[-1] for x in u.calls)
    assert [x[2] for x in u.moves if x[0] == 'retract'] == [50]


def test_the_macro_ends_the_pull_assist_before_its_cooling_pause(rig):
    """Live 2026-09-26: the assist armed for the tip-shape pulls ran on through the macro's cooling
    pause and wipe; the ACE 2 errors about 1 s after the extruder stops pulling while an assist runs,
    and h2's slot latched assist_error. The macro's OFF hook ends it after the last pull; the reverse
    that follows arms its own."""
    c, u, p = configured(rig)
    edge_on_retract(rig, p)
    real_tip = p.unload_prep
    seen = {}
    def tip(*args):
        assert c.rollback_assist_on() == ""                   # hook before the fast pulls
        seen['armed_during_pulls'] = bool(c.buffer_owners)
        assert c.rollback_assist_off() == ""                  # hook after the last pull
        seen['armed_after_pulls'] = bool(c.buffer_owners)
        return real_tip(*args)
    p.unload_prep = tip
    out = c.select_tool(1)
    assert out.ok, out
    assert seen == {'armed_during_pulls': True, 'armed_after_pulls': False}
    assert c.unload_status.get('rollback_assist_off_from_macro') is True
    assert len([x for x in u.calls if x[0] == 'rollback_assist_on']) == 2   # the pulls, then the reverse


def test_the_off_hook_does_nothing_outside_an_unload_it_armed(rig):
    c, u, p = configured(rig)
    assert c.rollback_assist_off() == ""
    assert not any(x[0] == 'assist_off' for x in u.calls if 'buffer-off' in x[-1])


def test_an_inlet_edge_during_the_pulls_is_not_stopped_twice_by_the_off_hook(rig):
    """Codex, 2026-09-26: the inlet can clear during the pulls; its callback sends an immediate stop.
    The OFF hook must not send a second stop over it before that one is acknowledged."""
    c, u, p = configured(rig)
    real_tip = p.unload_prep
    seen = {}
    def tip(*args):
        assert c.rollback_assist_on() == ""
        p.set_sensor('h0', False)                               # the edge arrives mid-pull
        p.set_sensor('h0', False)                               # repeated clear is not another stop
        owner = next(iter(c.buffer_owners.values()), None)
        seen['edge_stop'] = bool(owner and owner.get('edge_stop'))
        stops_before = len([x for x in u.calls if x[0] in ('stop', 'assist_off')])
        assert c.rollback_assist_off() == ""
        seen['extra_stops'] = len([x for x in u.calls if x[0] in ('stop', 'assist_off')]) - stops_before
        return real_tip(*args)
    p.unload_prep = tip
    out = c.select_tool(1)
    assert out.ok, out
    assert seen == {'edge_stop': True, 'extra_stops': 0}
    assert len([x for x in u.calls if x[0] == 'stop'
                and x[-1].endswith(':rollback:edge-stop')]) == 1


def test_a_slow_inlet_edge_stop_is_waited_for_not_stopped_over(rig):
    """Codex, 2026-09-26: with the edge stop still unacknowledged after the macro, the assist-off that
    follows used to send a second stop over it. It now waits for the first one's confirmation."""
    from openace.interfaces.types import EventKind
    c, u, p = configured(rig)
    real_stop = u.stop
    pending = []
    def stop(slot, op_id):
        if op_id.endswith(':rollback:edge-stop'):
            u.calls.append(('stop', slot, op_id))
            pending.append((slot, op_id))
            u._motion[slot] = 'idle'
            # the acknowledgement lands later, after the macro has returned
            rig['clock'].schedule(rig['clock'].now() + 1.0,
                                  lambda: u._emit(EventKind.MOTION_STOPPED, op_id, {'slot': slot}))
            return OpResult(True, op_id)
        return real_stop(slot, op_id)
    u.stop = stop
    real_tip = p.unload_prep
    def tip(*args):
        import json
        assert c.rollback_assist_on() == ""
        p.set_sensor('h0', False)                               # edge mid-pull: slow stop goes out
        # Live 2026-09-27: this is exactly when a Waiter sat on the published owner record and
        # Klipper's status JSON encoding shut the printer down mid-print.
        json.dumps(c.buffer_status())
        assert c.rollback_assist_off() == ""
        json.dumps(c.buffer_status())
        return real_tip(*args)
    p.unload_prep = tip
    out = c.select_tool(1)
    assert out.ok, out
    assert len(pending) == 1
    edge_at = next(i for i, x in enumerate(u.calls) if x[-1].endswith(':rollback:edge-stop'))
    later = [x for x in u.calls[edge_at + 1:]
             if x[0] in ('stop', 'assist_off') and x[1] == 0 and 'buffer-off' in x[-1]]
    assert later == []                                          # nothing was sent over the edge stop
    assert all(o['slot'] != 0 for o in c.buffer_owners.values())  # the old slot's assist is released


def test_removing_an_owner_cancels_its_edge_stop_ticket(rig):
    c, u, p = configured(rig)
    old = next(iter(c.buffer_owners.values()))
    real = u.stop
    u.stop = lambda slot, op: OpResult(True, op)
    ticket = c.motion_executor.begin_stop(u, old.slot, "edge-owned", timeout_s=10)
    c._edge_stops = {}
    c._edge_stops[old.owner_id] = ticket
    c._drop_buffer_owner(old.head)
    assert ticket.waiter.result == "cancelled"
    assert old.owner_id not in c._edge_stops
    u.stop = real


def test_published_buffer_status_is_plain_data_whatever_an_owner_carries(rig):
    """Status goes through Klipper's JSON encoder; anything else there is a SHUTDOWN."""
    import json
    c, u, p = configured(rig)
    c.buffer_owners['h0'] = {'id': 'x', 'unit': 'ace0', 'slot': 0, 'head': 'h0', 'state': 'enabled',
                             'destination': object(), 'waiter': object(), 'nested': {'ok': 1, 'bad': object()}}
    out = c.buffer_status()
    json.dumps(out)
    assert out['h0']['state'] == 'enabled' and 'waiter' not in out['h0'] and 'nested' not in out['h0']


def test_the_hooks_are_inert_again_once_the_openace_unload_is_over(rig):
    """Codex, 2026-09-27: the unload marker outlived the unload, so a later vendor-only tip shape
    looked like an openACE one to the hooks."""
    c, u, p = configured(rig)
    edge_on_retract(rig, p)
    real_tip = p.unload_prep
    def tip(*args):
        assert c._unload_in_progress                       # inside the macro: the hooks are live
        return real_tip(*args)
    p.unload_prep = tip
    assert c.select_tool(1).ok
    assert not c._unload_in_progress
    assert c.rollback_assist_on() == "no openACE unload in progress; rollback assist not armed"
    assert c.rollback_assist_off() == ""


@pytest.mark.parametrize('mode', ['pairs', 'rollback_assist'])
def test_the_unload_status_records_the_tip_phase_and_its_inlet_edge_in_both_modes(rig, mode):
    """Track 1 U12: the tip macro's rollback-assist hook is mode-independent (unchanged); the unload
    status says which phase runs, whether the tip-phase assist was armed, and in which phase the inlet
    clear edge arrived -- in pairs mode as well as rollback_assist mode."""
    import json
    c, u, p = configured(rig)
    c.config.unload_modes['ace0:0'] = mode
    real_tip = p.unload_prep
    seen = {}
    def tip(*args):
        seen['before'] = dict(c.unload_status)
        assert c.rollback_assist_on() == ""
        seen['armed'] = c.unload_status['tip_rollback_assist_armed']
        p.set_sensor('h0', False)                               # the edge arrives mid-pull
        seen['edge_phase'] = c.unload_status['inlet_clear_edge_phase']
        assert c.rollback_assist_off() == ""
        return real_tip(*args)
    p.unload_prep = tip
    out = c.select_tool(1)
    assert out.ok, out
    assert seen['before']['phase'] == 'tip_shape'
    assert seen['before']['tip_rollback_assist_armed'] is False
    assert seen['before']['inlet_clear_edge_phase'] is None
    assert seen['armed'] is True and seen['edge_phase'] == 'tip_shape'
    status = c.unload_status
    assert status['mode'] == mode and status['phase'] == 'clearing'
    assert status['tip_rollback_assist_armed'] is True
    assert status['inlet_clear_edge_phase'] == 'tip_shape'      # a later phase does not overwrite it
    assert json.loads(json.dumps(status))['phase'] == 'clearing'
    # The hook armed the tip assist in both modes, exactly once (no reverse assist: the edge came first).
    assert len([x for x in u.calls if x[0] == 'rollback_assist_on']) == 1


def test_an_inlet_edge_after_the_tip_macro_is_recorded_as_the_clearing_phase(rig):
    c, u, p = configured(rig)
    edge_on_retract(rig, p)
    out = c.select_tool(1)
    assert out.ok, out
    assert c.unload_status['phase'] == 'clearing'
    assert c.unload_status['tip_rollback_assist_armed'] is False
    assert c.unload_status['inlet_clear_edge_phase'] == 'clearing'
