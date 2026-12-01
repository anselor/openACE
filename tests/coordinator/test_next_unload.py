import pytest
from openace.interfaces.types import OpResult


def loaded(rig):
    c = rig['coord']
    assert c.select_tool(0).ok
    rig['unit'].moves.clear()
    rig['printer'].retracts.clear()
    return c


def test_automatic_reverse_then_frozen_clearance_before_new_feed(rig):
    c = loaded(rig)
    c.config.path_clear_mm['ace0:0'] = 125
    out = c.select_tool(1)
    assert out.ok, out
    retracts = [x[2] for x in rig['unit'].moves if x[0] == 'retract']
    assert retracts == [5, 125]   # the hub clearance is one command
    assert [x[1] for x in rig['printer'].retracts] == [5]
    assert c.unload_status['state'] == 'recipe_complete'
    assert all(a['outcome'] == 'done' for a in c.unload_status['attempts'])
    assert 'slot arrival not established' in c.unload_status['evidence']
    assert rig['loaded'].get('h0').destination.slot == 1


@pytest.mark.parametrize('missing', ['distance', 'sensor', 'adapter'])
def test_missing_unload_contract_refuses_before_heating_or_motion(rig, missing):
    c = loaded(rig)
    p = rig['printer']
    if missing == 'distance':
        c.config.path_clear_mm.clear()
    elif missing == 'sensor':
        from dataclasses import replace
        p._caps.heads['h0'] = replace(p._caps.heads['h0'], toolhead_sensor=False)
    else:
        p.auto_unload_recipe = None
    p.calls.clear()
    out = c.select_tool(1)
    assert not out.ok and out.stage == 'preflight', out
    assert not p.calls and not rig['unit'].moves


@pytest.mark.parametrize('case', ['tip_timeout', 'tip_raise', 'tip_silent_fail', 'barrier_raise'])
def test_tip_or_barrier_uncertainty_holds_printer_and_never_feeds_new_source(rig, case):
    c = loaded(rig)
    p = rig['printer']
    if case == 'tip_timeout':
        c.config.action_timeout_s = 2
        p.run_tip_segment = lambda h, m, op: OpResult(True, op)       # accepted, never completes
    elif case == 'tip_raise':
        def fail(*a):
            raise RuntimeError('submitted then lost')
        p.run_tip_segment = fail
    elif case == 'tip_silent_fail':
        p.fail_next('tip_segment')
    else:
        def fail():
            raise RuntimeError('barrier broke')
        p.settle_motion = fail
    try:
        out = c.select_tool(1)
        assert not out.ok
    except RuntimeError:
        assert case in ('tip_raise', 'barrier_raise')
    assert c.operation_manager.reservations.holder('printer:motion')
    assert rig['loaded'].get('h0').state == 'unknown'
    assert not any(x[0] == 'feed' for x in rig['unit'].moves)


@pytest.mark.parametrize('failure', ['present', 'unavailable', 'disconnect', 'fault', 'timeout'])
def test_clearance_failure_never_feeds_new_source(rig, failure):
    c = loaded(rig)
    u, p = rig['unit'], rig['printer']
    real = u.retract
    def retract(slot, mm, timeout, op):
        r = real(slot, mm, timeout, op)
        if ':path:' in op:
            def mutate():
                if failure == 'disconnect':
                    u.disconnect()
                elif failure == 'fault':
                    u._fault(slot, op, u.snapshot().session, 'jam')
                elif failure in ('present', 'unavailable'):
                    p.set_sensor('h0', True if failure == 'present' else None)
            # Past the simulator's half-second 50mm completion but before the guard returns.
            if failure in ('present', 'unavailable'):
                original_stop = u.stop
                def stop(*args):
                    result = original_stop(*args)
                    mutate()
                    return result
                u.stop = stop
            elif failure == 'timeout':
                c.config.retract_timeout_s = .01
                # Deadline was already frozen: force actual time beyond it while waiting.
                rig['clock'].advance(61)
            else:
                rig['clock'].schedule(rig['clock'].now()+.1, mutate)
        return r
    u.retract = retract
    out = c.select_tool(1)
    assert not out.ok, out
    assert rig['loaded'].get('h0').state == 'unknown'
    assert not any(x[0] == 'feed' for x in u.moves)


def test_tip_clear_edge_skips_pairs_and_does_not_require_heat_for_ace_clearance(rig):
    c = loaded(rig)
    p = rig['printer']
    real = p.restore_tip_state
    def tip(*args):
        r = real(*args)
        p.set_sensor('h0', False)
        def idle():
            p._temps['h0'][:] = [25, 0]
            p._heat_start.pop('h0', None)
        rig['clock'].schedule(rig['clock'].now()+1.01, idle)
        return r
    p.restore_tip_state = tip
    out = c.select_tool(1)
    assert out.ok, out
    assert not p.retracts



def test_stuck_inlet_sensor_stops_paired_reverse_before_rollback_or_feed(rig):
    """Live incident 2026-09-19: the h0 inlet switch stayed engaged; the paired reverse kept stepping
    and the long rollback and a load followed. Now: after 2x inlet-to-nip (50 mm) of paired reverse
    with the sensor still present, stop and name the sensor; no clearance retract, no feed."""
    c = loaded(rig)
    c.config.path_clear_mm['ace0:0'] = 125
    p, u = rig['printer'], rig['unit']
    real = p.set_sensor
    p.set_sensor = lambda head, value: real(head, True if head == 'h0' else value)   # switch stuck present
    out = c.select_tool(1)
    assert not out.ok, out
    assert 'sensor still reads present' in out.reason and 'sensor stuck' in out.reason
    # Track 1 (I3/U4): "inspect the head before any further motion" is not retryable -- no re-seat.
    assert not c.unload_status.get('retries')
    assert c.paused and c.paused['stage'] == 'retained' and c.paused['tool'] == 1   # RB-28 P2's alert
    assert not any(x[0] == 'feed' and x[1] == 1 for x in u.moves)     # the new source never fed
    assert not any(x[0] == 'retract' and x[2] >= 100 for x in u.moves)  # no hub clearance retract
    assert rig['loaded'].get('h0').state == 'unknown'
    # The record of that failure is not a gate: a further selection is attempted, and with the
    # switch still stuck it is refused again for the same physical reason (never for "paused").
    again = c.select_tool(1)
    assert not again.ok and again.stage != 'paused'
    assert 'paused after a failed' not in again.reason
    assert not any(x[0] == 'feed' and x[1] == 1 for x in u.moves)     # still nothing fed past the jam
    assert c.resume() == 1 and c.paused is None


def test_rollback_assist_hook_is_inert_outside_an_unload(rig):
    """`_OPENACE_ROLLBACK_ASSIST_ON` from the vendor tip macro: no openACE unload in progress -> says so, arms nothing."""
    c = loaded(rig)
    why = c.rollback_assist_on()
    assert 'no openACE unload in progress' in why
    assert not c.buffer_owners
