"""Track 1 stage 3: I3 on the load side (spec 01-track1.md I3, catalogue L7 and L6, decision D3).

Every load/selection continuation decision -- fast leg, probe, nudge, backoff, pre-clear and the
edge feed itself -- reads typed failure classes (00-evidence.md §5), never reason text. A spent command
limit/budget is not contact; a pre-clear source that does not move pauses naming its slot."""
import itertools

import pytest

from openace.coordinator.adaptive import AdaptiveSwapMixin
from openace.coordinator.edge_feed import MotionProgress
from openace.coordinator.typed_failure import OutcomeClass as C, TypedFailure
from openace.interfaces.types import EventKind, OpResult
from openace.model.topology import Destination
from tests.conftest import build_rig
from tests.coordinator.test_adaptive_probe import ready
from tests.coordinator.test_adaptive_select import setup as select_setup
from tests.coordinator.test_edge_feed_slip import setup as edge_setup

D0 = Destination('h0', 'ace0', 0)


def motion(u):
    """The command trace: every move (kind, slot, mm) and every stop, in order."""
    return [(m[0], m[1], m[2]) for m in u.moves], [call[1] for call in u.calls if call[0] == 'stop']


# --- MotionProgress: budget is not contact ---------------------------------------------------

def test_motion_progress_refusal_classes_separate_budget_from_measured_no_progress():
    stall = MotionProgress(100, 50)
    for _ in range(MotionProgress.STALL_MOVES):
        stall.record(stall.next_mm(), 0)
    assert not stall.next_mm() and stall.refusal('x').classes == {C.NO_PROGRESS}
    budget = MotionProgress(100, 50, command_limit=2)
    for _ in range(2):
        budget.record(budget.next_mm(), 6)            # each command progressed
    assert not budget.next_mm() and budget.refusal('x').classes == {C.BUDGET_EXHAUSTED}
    last_stalled = MotionProgress(100, 50, command_limit=1)
    last_stalled.record(last_stalled.next_mm(), 0)
    assert not last_stalled.next_mm()
    assert last_stalled.refusal('x').classes == {C.BUDGET_EXHAUSTED, C.NO_PROGRESS}


def test_a_probe_whose_command_limit_runs_out_while_progressing_is_not_contact(rig):
    """Budget vs contact: two 6 mm advances then the command limit. That used to be read as contact
    (the "catch-up budget" wording) and retreated; now the travel is credited and nothing retreats."""
    c, p, u, d = ready(rig)
    u.observed_feed = {'decoder_mm': 6, 'motor_length_mm': 50, 'motor_steps': 617}
    out = c._adaptive_probe(d, 'select-test', 0, time_s=3, command_limit=2)
    assert out['reason'] == '' and not out['contact'] and not out['arrived'], out
    assert out['travel_mm'] == 12 and out['classes'] == [C.BUDGET_EXHAUSTED]
    assert [m[0] for m in u.moves[-2:]] == ['feed', 'feed']


def test_a_probe_whose_last_command_measured_no_progress_is_still_contact(rig):
    c, p, u, d = ready(rig)
    u.observed_feed = {'decoder_mm': 0, 'motor_length_mm': 50, 'motor_steps': 617}
    out = c._adaptive_probe(d, 'select-test', 0, time_s=3, command_limit=1)
    assert out['reason'] == '' and out['contact'], out
    assert set(out['classes']) == {C.BUDGET_EXHAUSTED, C.NO_PROGRESS}


def test_an_unload_retract_whose_budget_runs_out_is_not_retryable_no_progress(rig):
    """The same refusal on the unload side keeps its BUDGET_EXHAUSTED class (stage 2 had typed every
    MotionProgress refusal NO_PROGRESS, which made a spent budget retryable)."""
    from openace.coordinator.unload import UnloadFailure
    progress = MotionProgress(100, 50, command_limit=1)
    progress.record(progress.next_mm(), 30)
    refusal = progress.refusal('ace0:0 retract')
    assert not UnloadFailure(refusal.classes, refusal).retryable


# --- backoff: an unconfirmed stop is never masked ---------------------------------------------

def test_backoff_stop_unconfirmed_is_kept_when_an_earlier_reason_exists(rig):
    """`why or 'backoff stop unconfirmed'` let the motion fault mask the unconfirmed stop."""
    c, p, u, d = ready(rig)
    c.config.stop_confirm_s = .2
    u.set_fault(1, 'unit reported a motion error')     # the reverse ends in MOTION_FAULT
    u.moves.clear()
    u.stop = lambda slot, op: (u.calls.append(('stop', slot, op)), OpResult(True, op))[1]   # never confirmed
    out = c._adaptive_backoff(d, 'select-test', 0, 5)
    assert out['reason'].startswith('backoff stop unconfirmed'), out['reason']
    assert 'backoff motion did not complete' in out['reason']
    assert C.STOP_UNCONFIRMED in out['classes'] and C.DEVICE_ERROR in out['classes']
    assert len([m for m in u.moves if m[0] == 'retract']) == 1


# --- L6 / D3: a pre-clear source that does not move pauses ------------------------------------

def test_a_preclear_source_that_does_not_move_pauses_and_nothing_else_moves(rig):
    """Catalogue L6, decision D3 (2026-10-02): slot 0 measures no reverse travel in its pre-clear.
    It is no longer assumed to be at its retract limit: the swap pauses naming slot 0, and no other
    source receives any command afterwards."""
    c, u, p, calls, probes = select_setup(rig)
    del c._adaptive_backoff                     # the real backoff: the unit measures the stall
    c.loaded.mark_unknown('h0')
    p.set_sensor('h0', False)
    u.observed_reverse = dict(decoder_mm=0, motor_length_mm=50, motor_steps=600)
    probes[:] = [(True, 10)] * 3
    out = c.select_tool(1)
    assert not out.ok
    assert c.paused and c.paused['stage'] == 'feed'
    assert 'slot ace0:0 did not retract' in c.paused['reason'] and 'check the hub' in c.paused['reason']
    first = next(i for i, m in enumerate(u.moves) if m[0] == 'retract' and m[1] == 0)
    after = u.moves[first:]
    assert after and all(m[1] == 0 and m[0] == 'retract' for m in after), after
    assert len(after) == MotionProgress.STALL_MOVES
    assert calls == []                          # no probe of anything
    assert C.INSPECT in c.adaptive_status['failure_classes']
    assert c.adaptive_status['state'] == 'failed'


# --- L7 mutation: decisions survive rewording every reason ------------------------------------

def _edge_stall(rig):
    c, u, p = edge_setup(rig, decoder_mm=0)
    c.config.feed_to_sensor_mm = 860
    def run():
        r = c._edge_feed(D0, 'edge-slip')
        return r.ok, r.contact, sorted(r.classes), r.travel_mm
    return u, run


def _edge_budget(rig):
    c, u, p = edge_setup(rig, decoder_mm=6)
    def run():
        r = c._edge_feed(D0, 'edge-slip', command_limit=2)
        return r.ok, r.contact, sorted(r.classes), r.travel_mm
    return u, run


def _edge_no_arrival(rig):
    c, u, p = edge_setup(rig)
    c.config.feed_to_sensor_mm, c.config.feed_retry_mm = 123, 53
    u.observed_feed = [dict(decoder_mm=mm, motor_length_mm=mm, motor_steps=1) for mm in (50, 20, 50, 3)]
    def run():
        r = c._edge_feed(D0, 'edge-slip')
        return r.ok, r.contact, sorted(r.classes), r.travel_mm
    return u, run


def _probe(observation, limit):
    def scenario(rig):
        c, p, u, d = ready(rig)
        u.observed_feed = observation
        def run():
            out = c._adaptive_probe(d, 'select-test', 0, time_s=3, command_limit=limit)
            return bool(out['reason']), out['contact'], out['arrived'], out['travel_mm'], out['classes']
        return u, run
    return scenario


def _backoff(observation):
    def scenario(rig):
        c, p, u, d = ready(rig)
        u.observed_reverse = observation
        def run():
            out = c._adaptive_backoff(d, 'select-test', 0, 50)
            return bool(out['reason']), out['classes'], out['actual_mm'], out['command_count']
        return u, run
    return scenario


def _fast_leg(decoder):
    def scenario(rig):
        c, p, u, d = ready(rig)
        u.declare(max_feed_chunk_mm=None)
        c.config.fast_load_speed, c.config.fast_load_fraction = 100, .8
        u.observed_feed = {'decoder_mm': decoder, 'motor_length_mm': 800, 'motor_steps': 1}
        frozen = c._adaptive_freeze(d)
        c._adaptive_forward_references = {d: (c._adaptive_reference_key(d, frozen), 1000.0)}
        c.adaptive_status = {'attempts': []}
        def run():
            travel, arrived, contact, why = c._fast_leg(d, 'select-test', 1, frozen)
            return travel, arrived, contact, bool(why)
        return u, run
    return scenario


def _nudge(rig):
    """The assist probe meets contact; the real nudge (two plain feeds) measures no progress; the
    load pulls back and pauses with its retries spent."""
    c, p, u, d = ready(rig)
    u.declare(assist_probe_travel=True)
    c.config.adaptive_probe_mode = 'assist'
    u.observed_feed = {'decoder_mm': 0, 'motor_length_mm': 50, 'motor_steps': 617}
    u.observed_reverse = {'decoder_mm': -1, 'motor_length_mm': 1, 'motor_steps': 12}
    c._adaptive_assist_probe = lambda *a, **k: {'reason': '', 'travel_mm': 0, 'arrived': False, 'contact': True}
    def run():
        why = c._assist_load(d, 'select-test', retries=0)
        nudge = next(a['nudge'] for a in c.adaptive_status['attempts'] if 'nudge' in a)
        return bool(why), nudge['arrived'], nudge['classes'], c.adaptive_status.get('nudged')
    return u, run


def _preclear(rig):
    c, u, p, calls, probes = select_setup(rig)
    del c._adaptive_backoff
    c.loaded.mark_unknown('h0')
    p.set_sensor('h0', False)
    u.observed_reverse = dict(decoder_mm=0, motor_length_mm=50, motor_steps=600)
    probes[:] = [(True, 10)] * 3
    def run():
        out = c.select_tool(1)
        return out.ok, bool(c.paused), tuple(calls), c.adaptive_status['failure_classes']
    return u, run


SCENARIOS = {
    'edge_stall': _edge_stall, 'edge_budget': _edge_budget, 'edge_no_arrival': _edge_no_arrival,
    'probe_budget': _probe({'decoder_mm': 6, 'motor_length_mm': 50, 'motor_steps': 1}, 2),
    'probe_stall': _probe({'decoder_mm': 0, 'motor_length_mm': 50, 'motor_steps': 1}, None),
    'probe_telemetry': _probe({'decoder_mm': -5}, None),
    'backoff_stall': _backoff({'decoder_mm': 0, 'motor_length_mm': 50, 'motor_steps': 1}),
    'backoff_wrong_sign': _backoff({'decoder_mm': 9, 'motor_length_mm': 50, 'motor_steps': 1}),
    'fast_leg_contact': _fast_leg(3), 'fast_leg_short': _fast_leg(700),
    'nudge': _nudge, 'preclear': _preclear,
}


def _run(scenario, monkeypatch, reword):
    rig = build_rig()
    u, run = SCENARIOS[scenario](rig)
    u.moves.clear()
    u.calls.clear()
    if reword is not None:
        original = TypedFailure.__new__
        counter = itertools.count()

        def reworded(cls, classes, reason, detail=None):
            return original(cls, classes, reword(next(counter)), detail)
        monkeypatch.setattr(TypedFailure, '__new__', staticmethod(reworded))
    try:
        decision = run()
    finally:
        monkeypatch.undo()
    return decision, motion(u)


@pytest.mark.parametrize('scenario', sorted(SCENARIOS))
def test_load_decisions_survive_rewording_every_reason(scenario, monkeypatch):
    """Mutation test (L7): every load-side reason replaced by random text, or by text stuffed with
    every keyword the old substring tests matched, leaves the decisions and the command trace unchanged."""
    baseline = _run(scenario, monkeypatch, None)
    assert baseline[1][0], baseline              # every scenario commands motion
    stuffed = ("no-progress catch-up budget distance budget exhausted consecutive no-progress moves "
               "inspect spool already at its retract limit #%d")
    assert _run(scenario, monkeypatch, lambda n: "zq%x" % (n * 7919)) == baseline
    assert _run(scenario, monkeypatch, lambda n: stuffed % n) == baseline


def test_the_scenarios_cover_contact_budget_and_failure_decisions(monkeypatch):
    """The mutation scenarios really do exercise distinct decisions (not all trivially equal)."""
    probe_budget = _run('probe_budget', monkeypatch, None)[0]
    probe_stall = _run('probe_stall', monkeypatch, None)[0]
    probe_bad = _run('probe_telemetry', monkeypatch, None)[0]
    assert probe_budget[:2] == (False, False) and probe_stall[:2] == (False, True) and probe_bad[0] is True
    assert _run('fast_leg_contact', monkeypatch, None)[0][2] is True
    assert _run('fast_leg_short', monkeypatch, None)[0][1:] == (False, False, False)
    assert _run('backoff_stall', monkeypatch, None)[0][1] == [C.NO_PROGRESS]
    assert C.INSPECT in _run('backoff_wrong_sign', monkeypatch, None)[0][1]
    assert _run('edge_stall', monkeypatch, None)[0][:3] == (False, True, [C.NO_PROGRESS])
    assert _run('edge_budget', monkeypatch, None)[0][:3] == (False, False, [C.BUDGET_EXHAUSTED])
    assert _run('edge_no_arrival', monkeypatch, None)[0][2] == [C.NO_ARRIVAL]
    nudge = _run('nudge', monkeypatch, None)[0]
    assert nudge[0] is True and set(nudge[2]) <= {C.NO_PROGRESS, C.BUDGET_EXHAUSTED}
    preclear = _run('preclear', monkeypatch, None)[0]
    assert preclear[:3] == (False, True, ()) and C.INSPECT in preclear[3]
