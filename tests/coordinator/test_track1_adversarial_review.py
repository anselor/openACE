"""Independent track-1 review: assertions describe the approved safety contract."""
from dataclasses import replace
import pytest
from openace.interfaces.types import EventKind
from openace.model.topology import Destination
from openace.model.loaded import HeadLoad
from tests.coordinator.test_finished_operation import during_print, reseat_spool
from tests.coordinator.test_adaptive_probe import ready
from tests.coordinator.test_adaptive_select import setup as adaptive_setup


def test_callback_abort_at_last_capture_action_cannot_purge_or_commit(rig):
    c, p, u = rig['coord'], rig['printer'], rig['unit']
    during_print(c)
    fired = {}

    def abort_on_last_capture(ev):
        if (not fired and ev.kind == EventKind.ACTION_DONE
                and ev.op_id and ev.op_id.endswith(':capture:4:ext')):
            reseat_spool(rig, 0)
            fired['calls'] = len(p.calls)
            fired['unit_calls'] = len(u.calls)
    p.subscribe(abort_on_last_capture)
    out = c.select_tool(0)
    assert fired, 'did not reach the final capture action'
    assert not out.ok, (out, p.calls[fired['calls']:])
    assert p.calls[fired['calls']:] == [], 'closed selection issued further printer work'
    assert not rig['loaded'].get('h0').verified


def test_callback_abort_at_purge_completion_cannot_commit_verified(rig):
    c, p = rig['coord'], rig['printer']
    during_print(c)
    fired = []

    def abort_at_purge(ev):
        if not fired and ev.kind == EventKind.ACTION_DONE and ev.data.get('op') == 'finish_load':
            fired.append(True)
            reseat_spool(rig, 0)
    p.subscribe(abort_at_purge)
    out = c.select_tool(0)
    assert fired
    assert not out.ok, out
    assert not rig['loaded'].get('h0').verified


def test_restart_loaded_clear_is_recorded_empty_without_promoting_history(rig):
    # Operator decision 2026-10-04 (supersedes this test's F3 form): the head sensor is trusted, so a
    # restored load whose sensor reads clear is recorded empty. The old source is not kept as history
    # that a later presence could promote back into a load.
    c, p, loaded = rig['coord'], rig['printer'], rig['loaded']
    assert c.select_tool(0).ok
    p.set_sensor('h0', False)
    loaded.demote_to_persisted()  # StateStore uses this on every restored load.
    report = c.recover('h0')
    assert report.ok, report
    assert loaded.get('h0').verified_empty and loaded.get('h0').destination is None
    p.set_sensor('h0', True)
    report = c.recover('h0')
    assert report.ok, report                              # AUD-05 A12: noted; P1 identifies it later
    assert loaded.get('h0').state == 'unknown' and not loaded.get('h0').verified


def test_transient_unreadable_inlet_gets_one_reread_after_stop(rig):
    c, p, u, d = ready(rig)
    real = p.read_presence
    state = {}

    def read(head):
        if head == 'h0' and any(k == 'feed' for k, _, _ in u.calls):
            state.setdefault('start', rig['clock'].now())
            if rig['clock'].now() < state['start'] + .2:
                return None
        return real(head)
    p.read_presence = read
    out = c._adaptive_probe(d, 'select-test', 0, time_s=3)
    assert state
    assert out['reason'] == '', out
    assert not out['arrived']
    assert out['travel_mm'] == 50


def test_unknown_present_head_moves_candidates_only_to_identify_them(rig):
    """RB-28 P1 supersedes D3: identification pushes and pulls each candidate; no other motion (no
    long rollback, no assist) runs before the occupant is identified."""
    c, u, p, _, probes = adaptive_setup(rig)
    del c._adaptive_backoff  # observe real UnitSim commands, not the flow-test stub
    c.loaded.mark_unknown('h0', interrupted=True)
    p.set_sensor('h0', True)
    probes[:] = [(True, 10)] * 10
    u.calls.clear()
    out = c.select_tool(1)
    assert not out.ok and out.stage == 'identify', out
    moved = [call for call in u.calls if call[0] in ('retract', 'feed', 'assist_on', 'rollback_assist_on')]
    assert all(':push:' in call[2] or ':pull:' in call[2] for call in moved), moved


def test_plain_load_finite_probe_catchups_share_the_outer_command_budget(rig):
    c, p, u, d = ready(rig)
    c.config.adaptive_attempts = 2
    u.observed_feed = {'decoder_mm': 6, 'motor_length_mm': 50, 'motor_steps': 617}
    u.calls.clear()
    reason = c._assist_load(d, 'select-test')
    assert reason
    feeds = [call for call in u.calls if call[0] == 'feed']
    assert len(feeds) <= 2, feeds


def test_budget_only_fast_leg_with_measured_progress_is_not_contact(rig):
    c, p, u, d = ready(rig)
    u.declare(max_feed_chunk_mm=None)
    c.config.fast_load_speed, c.config.fast_load_fraction = 100, .8
    u.observed_feed = {'decoder_mm': 6, 'motor_length_mm': 800, 'motor_steps': 1}
    frozen = c._adaptive_freeze(d)
    c._adaptive_forward_references = {d: (c._adaptive_reference_key(d, frozen), 1000.)}
    c.adaptive_status = {'attempts': []}
    travel, arrived, contact, reason = c._fast_leg(d, 'select-test', 1, frozen)
    assert travel == 6 and not arrived and not reason
    row = c.adaptive_status['attempts'][-1]['fast_leg']
    assert row['classes'] == ['budget_exhausted'], row
    assert not contact, 'budget exhaustion alone turned positive progress into contact'


def test_session_change_during_slot_reread_cannot_issue_extruder_reverse(rig):
    c, p, u, clock = rig['coord'], rig['printer'], rig['unit'], rig['clock']
    assert c.select_tool(0).ok
    p.calls.clear()
    real = u.snapshot
    state = {}

    def disconnect_and_reconnect():
        u.disconnect()
        u.reconnect()
        state['changed'] = True

    def snapshot():
        snap = real()
        if (not state and any(name == 'park' for name, _, _ in p.calls)):
            state['start'] = clock.now()
            state['retracts'] = len(p.retracts)
            clock.schedule(clock.now() + .2, disconnect_and_reconnect)
        if state and not state.get('changed'):
            slots = list(snap.slots)
            slots[0] = replace(slots[0], present=None)
            return replace(snap, slots=slots)
        return snap

    u.snapshot = snapshot
    out = c.select_tool(1)
    assert state.get('changed'), state
    assert not out.ok
    assert len(p.retracts) == state['retracts'], p.retracts
    assert not any(name in ('tip_heat', 'tip_segment') for name, _, _ in p.calls), p.calls




