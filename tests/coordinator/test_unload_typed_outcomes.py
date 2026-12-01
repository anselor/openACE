"""Track 1 stage 2: the unload path (spec 01-track1.md I1 workflow half / U5, I3 for unload, I8, U4).

Retry decisions read typed failure classes (00-evidence.md §5), never reason text; an ACE reverse
that fails is followed by a confirmed stop and never by another reverse; the temperature guard holds
on every attempt."""
import itertools

import pytest

from openace.coordinator.unload import UnloadClass, UnloadFailure
from openace.interfaces.types import EventKind, FailureClass, OpResult
from tests.conftest import build_rig
from tests.coordinator.rig_helpers import observed_unit
from tests.coordinator.test_next_unload import loaded

MOTION = ('retract', 'feed')


def adaptive_unload(rig, path_observations=None):
    """OPENACE_UNLOAD of h0 with an adaptive (telemetry-observed) 125 mm hub clearance."""
    c, u = loaded(rig), rig['unit']
    u.calls.clear()
    observed_unit(u, rig['clock'])
    c._adaptive_sources = lambda d: [d]
    c.config.path_clear_mm['ace0:0'] = 125
    nip = dict(decoder_mm=-5, motor_length_mm=5, motor_steps=60)
    u.observed_reverse = [nip] + (path_observations or
                                  [dict(decoder_mm=-125, motor_length_mm=125, motor_steps=1543)])
    return c, u, rig['printer']


def inject_reverse_fault(rig, failure_class=FailureClass.POSSIBLY_EXECUTED, stop_times_out=False):
    """The first hub-clearance retract is acknowledged, then the driver reports it possibly executed
    (ack timeout after write, as runtime.py `_possibly_executed` does)."""
    u, clock = rig['unit'], rig['clock']
    real_retract, real_stop = u.retract, u.stop
    faulted = []

    def retract(slot, mm, timeout, op):
        r = real_retract(slot, mm, timeout, op)
        if ':path:' in op and not faulted:
            faulted.append(op)
            clock.schedule(clock.now() + .05, lambda: u._emit(
                EventKind.MOTION_FAULT, op,
                {'slot': slot, 'reason': 'the unit did not acknowledge retracting: timeout',
                 'stop_confirmed': False, 'failure_class': failure_class}))
        return r

    def stop(slot, op):
        if stop_times_out and faulted:      # the unit stops answering stops once the reverse faulted
            u.calls.append(('stop', slot, op))
            return OpResult(True, op)        # written, never confirmed: no event, no driver verdict
        return real_stop(slot, op)
    u.retract, u.stop = retract, stop
    return faulted


def after_first_path_retract(u):
    calls = [(kind, op) for kind, _slot, op in u.calls if kind in MOTION + ('stop',)]
    first = next(i for i, (kind, op) in enumerate(calls) if kind == 'retract' and ':path:' in op)
    return calls[first:]


def test_reverse_fault_in_adaptive_clearance_is_stopped_never_retracted_again(rig):
    """U5: `retract, retract, stop` becomes `retract, stop, ...` -- and nothing after it moves."""
    c, u, p = adaptive_unload(rig)
    inject_reverse_fault(rig)
    out = c.unload_head('h0')
    assert not out.ok, out
    tail = after_first_path_retract(u)
    assert tail[0][0] == 'retract' and tail[1] == ('stop', tail[0][1] + ':stop'), tail
    assert not [call for call in tail[1:] if call[0] in MOTION], tail
    assert c._selection_unload_recipe['adaptive']
    assert not c.unload_status.get('retries')
    assert FailureClass.POSSIBLY_EXECUTED in c.unload_status['failure_classes']
    assert UnloadClass.STOP_UNCONFIRMED not in c.unload_status['failure_classes']
    # the confirmed-stop outcome carries what is known about the travel, and the position is unknown
    attempt = next(a for a in c.unload_status['attempts'] if ':path:' in a['id'])
    assert attempt['stop_confirmed'] is True and attempt['commanded_mm'] == 125
    assert attempt['position'] == 'unknown'
    assert c.paused and c.paused['stage'] == 'unload'


def test_stop_timeout_after_a_reverse_fault_leaves_stop_pending_and_no_motion(rig):
    """The stop that follows a possibly-executed reverse times out: STOP_UNCONFIRMED, zero motion."""
    c, u, p = adaptive_unload(rig)
    c.config.stop_confirm_s = .2
    inject_reverse_fault(rig, stop_times_out=True)
    out = c.unload_head('h0')
    assert not out.ok, out
    tail = after_first_path_retract(u)
    assert not [call for call in tail[1:] if call[0] in MOTION], tail
    assert tail[1][0] == 'stop'
    assert all(':reverse:' in op for _head, _mm, op in p.retracts)   # no extruder motion after it either
    assert UnloadClass.STOP_UNCONFIRMED in c.unload_status['failure_classes']
    assert not c.unload_status.get('retries')
    assert c.operation_manager.unit_pending('ace0') or c.stop_pending.get('ace0')


def test_a_unit_rejection_after_issue_is_stopped_then_retried_as_not_submitted(rig):
    """NOT_SUBMITTED keeps today's retry (from where the filament is), after a confirmed stop."""
    c, u, p = adaptive_unload(rig, [dict(decoder_mm=-125, motor_length_mm=125, motor_steps=1543)] * 2)
    inject_reverse_fault(rig, failure_class=FailureClass.NOT_SUBMITTED)
    out = c.unload_head('h0')
    assert out.ok, out
    tail = after_first_path_retract(u)
    assert tail[1][0] == 'stop' and tail[2][0] == 'retract', tail
    assert len(c.unload_status['retries']) == 1


def stuck_sensor(rig, limit=None):
    c = loaded(rig)
    c.config.path_clear_mm['ace0:0'] = 125
    if limit is not None:
        c.config.inlet_clear_limit_mm = limit
    p = rig['printer']
    real = p.set_sensor
    p.set_sensor = lambda head, value: real(head, True if head == 'h0' else value)
    return c, rig['unit'], p


def test_stuck_inlet_after_50mm_is_not_retried(rig):
    """U4, as RB-28 P2: a stuck-present inlet after 50 mm is not retried; it is filament the slot does not
    pull back, purged, and (the sensor never clearing) an alert that names the broken strand or sensor."""
    c, u, p = stuck_sensor(rig)
    out = c.select_tool(1)
    assert not out.ok and 'broken filament' in out.reason and 'sensor may be faulty' in out.reason
    assert not c.unload_status.get('retries')
    assert UnloadClass.RETAINED in c.unload_status['failure_classes']


def test_the_retried_pull_does_not_look_at_the_nozzle_temperature(rig):
    """Owner on hardware, 2026-11-28: "Pullback and feed should not care about the temperature." A
    retried pull was refused with "heater target is 220, not the frozen 250" on filament that only
    needed pulling. openACE no longer puts a temperature condition on the pull; the short extruder
    retract that goes with it is limited only by Klipper's own cold-extrude rule, which the simulated
    printer does not model."""
    c, u, p = stuck_sensor(rig, limit=200)      # the reverse envelope ends: a retryable no-clear
    real = c._reseat_for_unload
    seen = {}

    def reseat(*args):
        seen['retracts'] = len(p.retracts)
        p._temps['h0'][:] = [25.0, 0.0]         # nozzle target changed before the retried pull
        return real(*args)
    c._reseat_for_unload = reseat
    out = c.select_tool(1)
    assert not out.ok                           # the sensor is stuck, so it still ends in a pause
    assert 'retracts' in seen                   # a retry happened
    assert len(p.retracts) > seen['retracts']   # and it pulled, whatever the nozzle target was
    assert len(c.unload_status['retries']) >= 1
    assert UnloadClass.TARGET_ACTION_FAILED not in c.unload_status['failure_classes']


# --- L7 / I3: decisions do not depend on reason text ------------------------------------------

def _clearance_stall(rig):
    zero = dict(decoder_mm=0, motor_length_mm=0, motor_steps=0)
    c, u, p = adaptive_unload(rig, [zero] * 40)
    return c, u, p, lambda: c.unload_head('h0')


def _clearance_then_present(rig):
    c, u, p, run = _clearance_stall(rig)
    real = c._automatic_unload

    def again(recipe, op, retry=False, clearance_only=False):
        if clearance_only:
            p.set_sensor('h0', True)            # inlet reads present again after the stall
        return real(recipe, op, retry=retry, clearance_only=clearance_only)
    c._automatic_unload = again
    return c, u, p, run


def _reverse_fault(rig):
    c, u, p = adaptive_unload(rig)
    inject_reverse_fault(rig)
    return c, u, p, lambda: c.unload_head('h0')


def _stuck_50(rig):
    c, u, p = stuck_sensor(rig)
    return c, u, p, lambda: c.select_tool(1)


def _envelope(rig):
    c, u, p = stuck_sensor(rig, limit=200)
    return c, u, p, lambda: c.select_tool(1)


SCENARIOS = {'clearance_stall': (_clearance_stall, True), 'clearance_then_present': (_clearance_then_present, 1),
             'reverse_fault': (_reverse_fault, 0), 'stuck_50': (_stuck_50, 0), 'envelope': (_envelope, True)}


def _run(scenario, monkeypatch, reword):
    if reword is not None:
        original = UnloadFailure.__new__
        counter = itertools.count()

        def reworded(cls, classes, reason, detail=None):
            return original(cls, classes, reword(next(counter)), detail)
        monkeypatch.setattr(UnloadFailure, '__new__', staticmethod(reworded))
    rig = build_rig()
    c, u, p, run = SCENARIOS[scenario][0](rig)
    out = run()
    if reword is not None:
        monkeypatch.undo()
    trace = [kind for kind, _slot, _op in u.calls if kind in MOTION + ('stop',)]
    return out.ok, len(c.unload_status.get('retries', [])), trace, len(p.retracts)


@pytest.mark.parametrize('scenario', sorted(SCENARIOS))
def test_retry_decisions_survive_rewording_every_reason(scenario, monkeypatch):
    """Mutation test: every unload reason replaced by random text, or by text stuffed with every
    keyword the old substring classifier matched, leaves the retry decisions and commands unchanged."""
    baseline = _run(scenario, monkeypatch, None)
    expected = SCENARIOS[scenario][1]
    retries = baseline[1]
    assert (retries > 0) if expected is True else retries == expected, baseline
    stuffed = ("stalled no-progress still reads present fresh clear edge ACE reverse failed "
               "catch-up budget did not clear #%d")
    assert _run(scenario, monkeypatch, lambda n: "zq%x" % (n * 7919)) == baseline
    assert _run(scenario, monkeypatch, lambda n: stuffed % n) == baseline


def test_an_untyped_reason_is_never_retryable(rig):
    c = rig['coord']
    assert not c._unload_retryable("ace0:0 retract: 2 consecutive no-progress moves")
    assert c._unload_retryable(UnloadFailure({UnloadClass.NO_PROGRESS}, "x"))
    assert not c._unload_retryable(UnloadFailure({UnloadClass.NO_PROGRESS, UnloadClass.STOP_UNCONFIRMED}, "x"))
