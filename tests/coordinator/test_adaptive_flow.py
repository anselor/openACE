"""Production selection decision sequences with explicit observed primitive outcomes."""
import pytest
from openace.coordinator.typed_failure import OutcomeClass, TypedFailure
from openace.model.topology import Destination


def stalled_reason(text='ace0:0 retract: 5 consecutive no-progress moves; observed 0 / target 50 mm'):
    """What `_adaptive_backoff` returns for a measured stall (track 1: typed, the text is free)."""
    return TypedFailure({OutcomeClass.NO_PROGRESS}, text)


def flow(rig, known=True):
    c = rig['coord']
    c.operation_manager.ensure('swap', 'h0')   # a live operation owns the flow (track 1, I4)
    a, b = Destination('h0', 'ace0', 0), Destination('h0', 'ace0', 1)
    rig['printer'].set_sensor('h0', False)
    calls = []
    c._adaptive_pending = None
    c._adaptive_freeze = lambda d: dict(session=rig['unit'].snapshot().session,
                                       unit_identity=c._unit_identity(rig['unit']))
    probes = []
    def probe(d, op, serial, time_s, frozen, **kw):
        calls.append(('probe', d.slot))
        outcome = dict(probes.pop(0))
        if outcome.get('arrived'):
            rig['printer'].set_sensor('h0', True)
        return outcome
    def backoff(d, op, serial, mm, frozen, require_clear=True, **kwargs):
        assert not require_clear or rig['printer']._sensors['h0'] is False
        calls.append(('back', d.slot, mm))
        rig['printer'].set_sensor('h0', False)
        return {'reason': '', 'actual_mm': mm}
    c._adaptive_probe = probe
    c._adaptive_backoff = backoff
    recipe = {'clearance_observed_mm': 0.0} if known else None
    return c, a, b, calls, probes, recipe


def short():
    return {'reason': '', 'travel_mm': 0, 'arrived': False, 'contact': True}


def arrived():
    return {'reason': '', 'travel_mm': 8, 'arrived': True, 'contact': False}


def test_known_source_short_target_backoff_then_two_source_clearance_steps(rig):
    c, a, b, calls, probes, recipe = flow(rig)
    probes[:] = [short(), arrived()]
    assert not c._adaptive_arrive(b, a, recipe, [a,b], 'swap')
    assert calls == [('back',0,900)] + [('probe',1),('back',1,80), ('back',0,100), ('probe',1)]
    assert c._adaptive_pending == (a,1000)
    assert c.adaptive_status['state'] == 'arrived'
    assert c.adaptive_status['learned'] is None  # save only after load succeeds


def test_unknown_sources_alternate_and_establish_other_at_inlet_before_clearing(rig):
    c, a, b, calls, probes, recipe = flow(rig, known=False)
    probes[:] = [short(), arrived(), short(), arrived()]
    assert not c._adaptive_arrive(b, None, recipe, [a,b], 'swap')
    assert calls == [('back',0,50),('back',1,50)] + [('probe',1),('back',1,80), ('probe',0)] + [('back',0,900)] + [
                     ('probe',1),('back',1,80), ('back',0,100), ('probe',1)]
    assert c._adaptive_pending == (a,1000)


def test_short_reverse_observation_stops_without_probe_or_credit(rig):
    c, a, b, calls, probes, recipe = flow(rig)
    probes[:] = [short()]
    original = c._adaptive_backoff
    def slip(d, op, serial, mm, frozen, require_clear=True, **kwargs):
        if d == a and mm == 900:
            calls.append(('back', d.slot, mm))
            return {'reason': 'observed -41 for commanded 900; reverse slip', 'actual_mm':41}
        return original(d, op, serial, mm, frozen, require_clear=require_clear, **kwargs)
    c._adaptive_backoff = slip
    assert c._adaptive_arrive(b,a,recipe,[a,b],'swap') == (
        'observed -41 for commanded 900; reverse slip')
    assert calls[-1] == ('back',0,900)
    assert recipe['clearance_observed_mm'] == 41
    assert c._adaptive_pending is None


def test_zero_clearance_motion_names_source_command_and_observation(rig):
    c, a, b, calls, probes, recipe = flow(rig)
    probes[:] = [short()]
    original = c._adaptive_backoff
    def stalled(d, op, serial, mm, frozen, require_clear=True, **kwargs):
        if d == a and mm == 900:
            calls.append(('back', d.slot, mm))
            return {'reason': 'observed backoff outside envelope', 'actual_mm': 0}
        return original(d, op, serial, mm, frozen, require_clear=require_clear, **kwargs)
    c._adaptive_backoff = stalled
    assert c._adaptive_arrive(b,a,recipe,[a,b],'swap') == (
        'observed backoff outside envelope')


def test_correction_limit_does_not_issue_another_source_clearance(rig):
    c, a, b, calls, probes, recipe = flow(rig)
    c.config.adaptive_corrections = 1
    probes[:] = [short(),short()]
    assert 'retry limit' in c._adaptive_arrive(b,a,recipe,[a,b],'swap')
    assert [x for x in calls if x[:2] == ('back',0)] == [('back',0,900)] + [('back',0,100)]
    assert c._adaptive_pending is None


@pytest.mark.parametrize('kind', ['abort','session'])
def test_changed_operation_state_after_target_probe_blocks_source_motion(rig,kind):
    c, a, b, calls, probes, recipe = flow(rig)
    probe = c._adaptive_probe
    probes[:] = [short()]
    def change(*args,**kw):
        out = probe(*args,**kw)
        if kind == 'abort':
            c._aborting = lambda op: 'operator abort'
        else:
            # Frozen source session is compared again before another primitive.
            original = rig['unit'].snapshot
            from dataclasses import replace
            rig['unit'].snapshot = lambda: replace(original(),session=999)
        return out
    c._adaptive_probe = change
    why = c._adaptive_arrive(b,a,recipe,[a,b],'swap')
    assert why
    assert calls == [('back',0,900)] + [('probe',1)]
    assert c._adaptive_pending is None


def test_attempt_budget_applies_to_each_primitive_not_only_probe(rig):
    c, a, b, calls, probes, recipe = flow(rig)
    c.config.adaptive_attempts = 2
    probes[:] = [short()]
    why = c._adaptive_arrive(b,a,recipe,[a,b],'swap')
    assert why
    assert len(calls) <= 2
    assert c._adaptive_pending is None


def test_known_source_missing_from_candidates_refuses_before_probe(rig):
    c,a,b,calls,probes,recipe=flow(rig)
    probes[:]=[short()]
    why=c._adaptive_arrive(b,a,recipe,[b],'swap')
    assert why
    assert not calls


def test_retries_track_each_slot_once_for_bounded_abort_work(rig):
    c = rig['coord']
    for _ in range(80):
        c.operation_manager.track_slot('swap', 'ace0', 0)
        c.operation_manager.track_slot('swap', 'ace0', 1)
    assert c.operation_manager.slots('swap') == (('ace0', 0), ('ace0', 1))


def test_discovery_follows_progressing_source_without_repeating_stalled_peer(rig):
    c, a, b, calls, probes, recipe = flow(rig, known=False)
    probes[:] = [short(), {'reason': '', 'travel_mm': 50, 'arrived': False, 'contact': False},
                 {'reason': '', 'travel_mm': 50, 'arrived': False, 'contact': False}, arrived(), arrived()]
    assert not c._adaptive_arrive(b, None, recipe, [a, b], 'swap')
    assert calls == [('back',0,50),('back',1,50)] + [('probe',1),('back',1,80), ('probe', 0), ('probe', 0),
                     ('probe', 0)] + [('back',0,900)] + [('probe', 1)]
    assert [entry['probe']['travel_mm'] for entry in c.adaptive_status['attempts'] if 'probe' in entry] == [0, 50, 50, 8, 8]


def test_live_long_route_fits_default_discovery_and_clearance_budgets(rig):
    c, a, b, calls, probes, recipe = flow(rig, known=False)
    # Peer B initially stalls; A is >1 m from the inlet. Then B remains obstructed
    # for twelve 100 mm clearance corrections before it can arrive.
    probes[:] = [short()] + [{'reason': '', 'travel_mm': 50, 'arrived': False,
                             'contact': False}] * 21
    probes += [arrived()] + [short()] * 12 + [arrived()]
    original = c._adaptive_probe
    def timed_probe(*args, **kwargs):
        rig["clock"].advance(kwargs["time_s"])
        return original(*args, **kwargs)
    c._adaptive_probe = timed_probe
    assert not c._adaptive_arrive(b, None, recipe, [a, b], 'swap')
    assert c._adaptive_pending == (a, 2100)
    assert len(calls) < c.config.adaptive_attempts


def test_all_sources_stall_only_after_each_is_backed_off_without_diagnosing_contact(rig):
    c, a, b, calls, probes, recipe = flow(rig, known=False)
    probes[:] = [short(), short()]
    why = c._adaptive_arrive(b, None, recipe, [a, b], 'swap')
    assert 'all candidate sources stalled' in why
    assert 'no occupant or shared-path contact established' in why
    assert 'ace0:0' in why and 'ace0:1' in why
    assert calls == [('back',0,50),('back',1,50)] + [('probe',1),('back',1,80),
                     ('probe',0),('back',0,80)]
    assert c.adaptive_status['attempts'][-1]['backoff']['actual_mm'] == 80


def test_partial_progress_then_failure_does_not_probe_target(rig):
    c,a,b,calls,probes,recipe=flow(rig)
    def rollback(*args,**kw):
        return dict(reason='consecutive no-progress moves',actual_mm=425,
                    commanded_mm=1800,command_count=3)
    c._adaptive_backoff=rollback
    why=c._adaptive_arrive(b,a,recipe,[a,b],'swap')
    assert 'consecutive no-progress' in why
    assert recipe['clearance_observed_mm']==425
    assert not calls and c._adaptive_pending is None


def test_terminal_partial_followed_by_arrival_credits_actual_not_command(rig):
    c,a,b,calls,probes,recipe=flow(rig)
    probes[:]=[short(),arrived()]
    values=iter([877,10])
    def rollback(*args,**kw):
        if args[3] in (50, 80):   # pre-clear / target retreat
            return dict(reason='',actual_mm=args[3])
        actual=next(values)
        return dict(reason='',actual_mm=actual,endpoint=actual==10)
    c._adaptive_backoff=rollback
    assert not c._adaptive_arrive(b,a,recipe,[a,b],'swap')
    assert c._adaptive_pending==(a,887)


def test_learned_clearance_already_executed_is_not_rolled_back_twice(rig):
    c,a,b,calls,probes,recipe=flow(rig)
    recipe['clearance_observed_mm']=889
    probes[:]=[arrived()]
    assert not c._adaptive_arrive(b,a,recipe,[a,b],'swap')
    assert calls==[('probe',1)]
    assert c._adaptive_pending is None  # do not shrink/rewrite saved clearance on every swap
    assert c.adaptive_status['path']=='saved_clearance'


@pytest.mark.parametrize('actual', [None, float('nan')])
def test_unknown_preclear_without_measured_travel_refuses_before_any_feed(rig, actual):
    c,a,b,calls,probes,recipe=flow(rig, known=False)
    def backoff(d,op,serial,mm,**kw):
        calls.append(('back',d.slot,mm))
        return dict(reason='',actual_mm=actual)
    c._adaptive_backoff=backoff
    why=c._adaptive_arrive(b,None,recipe,[a,b],'swap')
    assert 'no measured reverse travel' in why
    assert calls==[('back',0,50)]
    assert c._adaptive_pending is None


def test_unknown_preclear_source_that_does_not_move_pauses_naming_the_slot(rig):
    """Track 1 / operator decision D3 (2026-10-02), catalogue L6. Live 2026-09-19 green, rolled back
    to its ACE park, could not pre-clear 50 mm; it used to be assumed "at its retract limit" while the
    next source moved through the same hub. It may be held IN the hub: the pre-clear ends and the
    swap pauses naming the slot, with zero commands to any other source afterwards."""
    c,a,b,calls,probes,recipe=flow(rig, known=False)
    def backoff(d,op,serial,mm,**kw):
        calls.append(('back',d.slot,mm))
        if d.slot==0:
            return dict(reason=stalled_reason(), actual_mm=0.0, commanded_mm=250, command_count=5)
        return dict(reason='',actual_mm=48.0)
    c._adaptive_backoff=backoff
    probes[:]=[short()]*6
    why = c._adaptive_arrive(b,None,recipe,[a,b],'swap')
    assert calls==[('back',0,50)]                 # nothing after it: not b's pre-clear, no probe
    assert 'slot ace0:0 did not retract' in why and 'check the hub' in why
    assert OutcomeClass.INSPECT in why.classes and OutcomeClass.NO_PROGRESS in why.classes
    assert c.adaptive_status['state'] == 'preclear_stuck'


def test_stalled_source_retreats_before_peer_advances(rig):
    """Operator rule: the filament that just made contact retreats clear of the hub (its approach
    plus the 30 mm spring travel, never under 50) before any other source moves."""
    c,a,b,calls,probes,recipe=flow(rig,known=False)
    probes[:]=[short(), short()]
    c._adaptive_arrive(b,None,recipe,[a,b],'swap')
    assert calls[:4]==[('back',0,50),('back',1,50),('probe',1),('back',1,80)]
    assert calls[4]==('probe',0)


def test_known_saved_clearance_stall_pulls_the_occupant_further_before_each_retry(rig):
    """Operator, 2026-09-26: a saved clearance can be short for this branch into the hub (live: pink
    stopped 24 mm short and green hit it). The target retreats first (hub-jam rule), then the occupant
    is pulled back 100 mm more, then the load is retried -- up to load_retries -- never discovery."""
    c,a,b,calls,probes,recipe=flow(rig)
    recipe.update(path_clear_mm=900,clearance_observed_mm=889)
    probes[:]=[short()]*5                        # one stall per attempt: 1 + load_retries (4)
    why=c._adaptive_arrive(b,a,recipe,[a,b],'swap')
    assert 'saved hub clearance and 4 longer retracts' in why
    assert calls==[('probe',1),('back',1,80),('back',0,100)]*4 + [('probe',1),('back',1,80)]
    assert c._adaptive_pending is None


def test_a_longer_retract_that_lets_the_target_through_is_recorded(rig):
    c,a,b,calls,probes,recipe=flow(rig)
    recipe.update(path_clear_mm=900,clearance_observed_mm=889)
    probes[:]=[short(), arrived()]
    assert not c._adaptive_arrive(b,a,recipe,[a,b],'swap')
    assert calls==[('probe',1),('back',1,80),('back',0,100),('probe',1)]
    assert c._adaptive_pending==(a,989)          # the saved 889 was short; 989 got the target through


def test_an_overfeed_past_the_saved_clearance_pulls_the_occupant_further_and_retries(rig):
    """Live 2026-09-26: green fed 1595 mm without the inlet tripping because pink sat in the hub; the
    swap used to stop there. Now the target is pulled back, the occupant goes back 100 mm more, and
    the load is retried; success records the longer total."""
    c,a,b,calls,probes,recipe=flow(rig)
    recipe.update(path_clear_mm=900,clearance_observed_mm=889)
    long_miss={'reason':'','travel_mm':1500,'arrived':False,'contact':False}
    overfeeds=[]
    c._overfeed_retract=lambda d,op,serial,mm,frozen,**kw: overfeeds.append((d.slot,mm)) or \
        {'reason':'','withdrawn_mm':mm,'remaining_mm':0.0,'command_count':1}
    probes[:]=[long_miss, arrived()]
    assert not c._adaptive_arrive(b,a,recipe,[a,b],'swap')
    assert overfeeds==[(1,1500)]                  # the incoming filament comes back first
    assert calls==[('probe',1),('back',0,100),('probe',1)]
    assert c._adaptive_pending==(a,989)


def test_an_incoming_filament_not_proven_out_of_the_hub_stops_before_the_occupant_moves(rig):
    """Codex, 2026-09-26: a failed or partial withdrawal leaves the incoming filament in the shared
    path; pulling the occupant then is the hub jam the rule exists to prevent."""
    c,a,b,calls,probes,recipe=flow(rig)
    recipe.update(path_clear_mm=900,clearance_observed_mm=889)
    c._overfeed_retract=lambda d,op,serial,mm,frozen,**kw: {'reason':'','withdrawn_mm':1300.0,
                                                       'remaining_mm':200.0,'command_count':3}
    probes[:]=[{'reason':'','travel_mm':1500,'arrived':False,'contact':False}]
    why=c._adaptive_arrive(b,a,recipe,[a,b],'swap')
    assert 'without the h0 inlet tripping' in why and 'only 1300 mm came back' in why and 'may still be in the hub' in why
    assert ('back',0,100) not in calls                   # the occupant never moved


def test_a_short_contact_retreat_is_finished_before_the_occupant_moves(rig):
    """MotionProgress may credit a retreat up to its tolerance short; the rest is pulled back first."""
    c,a,b,calls,probes,recipe=flow(rig)
    recipe.update(path_clear_mm=900,clearance_observed_mm=889)
    probes[:]=[{'reason':'','travel_mm':400,'arrived':False,'contact':True}, arrived()]
    original=c._adaptive_backoff
    def backoff(d,op,serial,mm,frozen,require_clear=True,**kw):
        out=original(d,op,serial,mm,frozen,require_clear=require_clear,**kw)
        if d==b and mm==430:
            out['actual_mm']=370.0                       # 30 mm short of the 400 it went forward
        return out
    c._adaptive_backoff=backoff
    assert not c._adaptive_arrive(b,a,recipe,[a,b],'swap')
    i=calls.index(('back',1,430))
    assert calls[i+1]==('back',1,90)                     # back to 400 + 30 spring (60 short), plus 30 margin
    assert calls[i+2]==('back',0,100)                    # only then the occupant


def test_a_saved_clearance_is_never_lowered(rig):
    """One clearance per head serves every branch into its hub, so it must cover the longest."""
    c,a,b,calls,probes,recipe=flow(rig)
    saved=[]
    c.config.read_learned_path=lambda *args: 1130
    c.config.save_learned_path=lambda src,mm,fp: saved.append(mm)
    c.adaptive_status={'learned':None}
    c._adaptive_pending=(a,1094)
    c._adaptive_save_success()
    assert saved==[]
    c._adaptive_pending=(a,1190)
    c._adaptive_save_success()
    assert saved==[1190]


def test_unknown_requested_source_arrival_skips_peer_discovery_and_rollback(rig):
    c,a,b,calls,probes,recipe=flow(rig,known=False)
    probes[:]=[arrived()]
    assert not c._adaptive_arrive(b,None,recipe,[a,b],'swap')
    assert calls==[('back',0,50),('back',1,50),('probe',1)]
    assert c._adaptive_pending is None  # no inlet-referenced A distance measured


def test_abort_during_preclear_prevents_remaining_sources_and_all_feeds(rig):
    c,a,b,calls,probes,recipe=flow(rig,known=False)
    original=c._adaptive_backoff
    def backoff(*args,**kw):
        result=original(*args,**kw)
        c._aborting=lambda op: 'operator abort'
        return result
    c._adaptive_backoff=backoff
    assert 'operator abort' in c._adaptive_arrive(b,None,recipe,[a,b],'swap')
    assert calls==[('back',0,50)]


@pytest.mark.parametrize('origin', ['saved','session'])
def test_reference_does_not_promote_partial_motion_to_endpoint(rig,origin):
    c,a,b,calls,probes,recipe=flow(rig)
    if origin=='saved':
        c.config.read_learned_path=lambda *args:973
    else:
        c._adaptive_remember_forward(a,c._adaptive_freeze(a),973)
    c._adaptive_backoff=lambda *args,**kw:dict(reason='consecutive no-progress moves',actual_mm=525)
    why=c._adaptive_arrive(b,a,recipe,[a,b],'swap')
    assert 'consecutive no-progress' in why
    assert not calls


def test_forward_inlet_reference_is_retained_only_for_its_session_and_route(rig):
    c,a,b,calls,probes,recipe=flow(rig,known=False)
    probes[:]=[dict(reason='',travel_mm=50,arrived=False,contact=False)]*19+[dict(
        reason='',travel_mm=23,arrived=True,contact=False)]
    assert not c._adaptive_arrive(b,None,recipe,[a,b],'swap')
    frozen=c._adaptive_freeze(b)
    assert c._adaptive_rollback_reference(b,frozen)==973
    assert c._adaptive_rollback_reference(b,dict(frozen,session=999))==50
    # The former global config fingerprint included every head and unit, so changing h2 invalidated
    # h0.  Route geometry is now explicit and head-scoped; mutate h0's capture geometry itself.
    import dataclasses
    caps = dict(rig['printer']._caps.heads)
    caps['h0'] = dataclasses.replace(caps['h0'], capture_mm=caps['h0'].capture_mm + 1)
    rig['printer']._caps = dataclasses.replace(rig['printer']._caps, heads=caps)
    assert c._adaptive_rollback_reference(b,frozen)==50


def test_failed_correction_keeps_observed_travel_but_never_reprobes(rig):
    c,a,b,calls,probes,recipe=flow(rig)
    probes[:]=[short()]
    original=c._adaptive_backoff
    def back(*args,**kw):
        if args[3]==100:
            return dict(reason='consecutive no-progress moves',actual_mm=70)
        return original(*args,**kw)
    c._adaptive_backoff=back
    why=c._adaptive_arrive(b,a,recipe,[a,b],'swap')
    assert 'consecutive no-progress' in why
    assert recipe['clearance_observed_mm']==970
    assert calls.count(('probe',1))==1


def _flow_with_inlet_present(rig, occupant_slot):
    """Unknown positions, inlet reading present at entry (interrupted load / restart). The fake
    backoff clears the inlet only when `occupant_slot` retracts."""
    c, a, b, calls, probes, recipe = flow(rig, known=False)
    rig['printer'].set_sensor('h0', True)
    def backoff(d, op, serial, mm, frozen, require_clear=True, **kwargs):
        calls.append(('back', d.slot, mm))
        if d.slot == occupant_slot:
            rig['printer'].set_sensor('h0', False)
        return {'reason': '', 'actual_mm': mm}
    c._adaptive_backoff = backoff
    return c, a, b, calls, probes, recipe


@pytest.mark.parametrize('occupant_slot', [0, 1, 99])
def test_unknown_positions_with_inlet_present_pause_before_any_source_moves(rig, occupant_slot):
    """Operator decision D3 (2026-10-03, "pause for now"; supersedes the 2026-09-20 identifying
    pre-clear): whichever source occupies the head -- another candidate, the target itself, or none
    of them -- nothing is retracted to guess. The flow refuses, naming the head and the operator's
    CONFIRM / FORGET / manual-removal-then-RECOVER options."""
    c, a, b, calls, probes, recipe = _flow_with_inlet_present(rig, occupant_slot=occupant_slot)
    probes[:] = [arrived()]
    why = c._adaptive_arrive(b, None, recipe, [a, b], 'swap')
    assert 'head h0' in why and 'not attributed' in why, why
    # Operator decision 2026-10-04: a head emptied by hand is settled by a plain RECOVER (sensor clear).
    assert all(option in why for option in ('CONFIRM=1', 'FORGET=1', 'by hand and run OPENACE_RECOVER HEAD=h0;')), why
    assert calls == []


def test_unknown_positions_with_an_unreadable_inlet_pause_before_any_source_moves(rig):
    """I5 with D3: an unreadable inlet is not a clear one; nothing is retracted to find out."""
    c, a, b, calls, probes, recipe = _flow_with_inlet_present(rig, occupant_slot=0)
    rig['printer']._sensors['h0'] = None
    why = c._adaptive_arrive(b, None, recipe, [a, b], 'swap')
    assert 'unreadable' in why and 'not attributed' in why, why
    assert calls == []
    assert c.loaded.get('h0').state != 'loaded'


def test_a_sensor_level_change_without_a_correlated_event_does_not_attribute(rig):
    """Codex second pass 2026-09-20: a level that merely reads clear afterwards attributes nothing.
    Since D3 ("pause for now") no retract is made to attribute at all: the flow refuses first."""
    c, a, b, calls, probes, recipe = flow(rig, known=False)
    rig['printer'].set_sensor('h0', True)
    def backoff(d, op, serial, mm, frozen, require_clear=True, **kwargs):
        calls.append(('back', d.slot, mm))
        if d.slot == 0:
            rig['printer']._sensors['h0'] = False          # level flips with NO event
        return {'reason': '', 'actual_mm': mm}
    c._adaptive_backoff = backoff
    probes[:] = [arrived()]
    why = c._adaptive_arrive(b, None, recipe, [a, b], 'swap')
    assert 'not attributed' in why, why
    assert calls == []                                # nothing retracted, so nothing to attribute
    assert not any(e.get('note', '').startswith('inlet cleared') for e in c.adaptive_status['attempts'])
