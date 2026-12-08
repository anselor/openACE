"""Automatic probing observes arrival and local motion; it never infers a blockage location."""
import pytest
from openace.coordinator.adaptive import AdaptiveSwapMixin
from openace.model.topology import Destination
from tests.coordinator.rig_helpers import assist_ready


def live(c):
    """The primitive runs inside a live operation (track 1, I4: a finished one issues nothing)."""
    c.operation_manager.ensure('select-live','h0')
    return c


def ready(rig):
    c,p,u=assist_ready(rig)
    c.config.adaptive_probe_mode='feed'   # this module exercises the 50 mm checked-chunk probe
    if not isinstance(c,AdaptiveSwapMixin):
        c.__class__=type('AdaptiveTestCoordinator',(AdaptiveSwapMixin,type(c)),{})
    c.operation_manager.ensure('select-test','h0')
    c.operation_manager.reservations.acquire(['head:h0','printer:motion','unit:ace0'],'select-test')
    d=Destination('h0','ace0',1)
    u.observed_feed={'decoder_mm':50,'motor_length_mm':50,'motor_steps':617}
    return c,p,u,d


def test_probe_is_one_bounded_telemetry_validated_feed_chunk(rig):
    c,p,u,d=ready(rig)
    before=list(u.moves)
    out=c._adaptive_probe(d,'select-test',0,time_s=1)
    assert out['reason']=='',out
    assert out['arrived'] is False and not out['contact'] and out['travel_mm']==50
    assert u.moves[-1][0:3]==('feed',1,50) and len(u.moves)==len(before)+1
    assert not c.scheduler._waiters
    assert c.operation_manager.reservations.holder('unit:ace0')=='select-test'


def test_probe_fresh_inlet_edge_stops_immediately(rig):
    c,p,u,d=ready(rig)
    rig['clock'].schedule(rig['clock'].now()+.2,lambda:p.set_sensor('h0',True))
    start=rig['clock'].now()
    out=c._adaptive_probe(d,'select-test',0,time_s=2)
    assert not out['reason'] and out['arrived'],out
    assert rig['clock'].now()-start<.3 and not c.buffer_owners


def test_probe_does_not_require_assist_or_measure_tokens(rig):
    c,p,u,d=ready(rig)
    out=c._adaptive_probe(d,'select-test',0,time_s=1)
    assert out['reason']=='',out
    assert not c._adaptive_probe(d,'select-test',1,time_s=1)['reason']


@pytest.mark.parametrize('decoder',[0,1])
def test_motor_advance_without_decoder_advance_is_contact_observation(rig,decoder):
    c,p,u,d=ready(rig)
    u.observed_feed['decoder_mm']=decoder
    out=c._adaptive_probe(d,'select-test',0,time_s=3)
    assert out['reason']=='' and out['travel_mm']==2*decoder and out['contact'] and not out['arrived']


@pytest.mark.parametrize('observation',[
    {'status':'rejected','reason':'driver rejected torn or unattributed telemetry'},
    {'decoder_mm':-5},
])
def test_rejected_or_wrong_direction_probe_never_supplies_progress(rig,observation):
    c,p,u,d=ready(rig)
    u.observed_feed=observation
    out=c._adaptive_probe(d,'select-test',0,time_s=1)
    assert out['reason'] and out['travel_mm'] is None
    assert not c.buffer_owners


def test_probe_abort_keeps_original_parent_and_stops(rig):
    c,p,u,d=ready(rig)
    rig['clock'].schedule(rig['clock'].now()+.2,lambda:c.request_abort('operator'))
    out=c._adaptive_probe(d,'select-test',0,time_s=2)
    assert 'abort' in out['reason'] and not c.buffer_owners
    assert out['sub'].startswith('select-test:')
    assert c.operation_manager.slots('select-test')


def test_consecutive_healthy_probes_each_issue_one_finite_chunk(rig):
    c,p,u,d=ready(rig)
    assert not c._adaptive_probe(d,'select-test',0,time_s=2)['reason']
    out=c._adaptive_probe(d,'select-test',1,time_s=2)
    assert not out['reason'] and not out['contact']
    assert [move[2] for move in u.moves if move[0]=='feed'][-2:]==[50,50]


def test_backoff_tracks_actual_reverse_and_original_parent(rig):
    c,p,u,d=ready(rig)
    u.observed_reverse={'decoder_mm':-5,'motor_length_mm':5,'motor_steps':61}
    out=c._adaptive_backoff(d,'select-test',0,5)
    assert out['reason']=='' and out['actual_mm']==5,out
    assert u.moves[-1][0:3]==('retract',1,5)
    assert out['sub'].startswith('select-test:')


def test_completed_backoff_uses_shared_guarded_idle_stop_confirmation(rig):
    """A finite rollback ends with MOTION_DONE; it need not produce another motion transition.

    The shared stop primitive owns the ACE 2 stop-race guard and confirms the already-idle lane
    from fresh samples.  Adaptive code must not replace it with a waiter that requires a second,
    adaptive-specific MOTION_STOPPED transition.
    """
    c,p,u,d=ready(rig)
    u.observed_reverse={'decoder_mm':-50,'motor_length_mm':48,'motor_steps':593}
    calls=[]
    original=c._confirmed_stop
    def confirmed(unit,slot,sub,assist=False):
        calls.append((unit.unit_id,slot,sub,assist))
        return original(unit,slot,sub,assist=assist)
    c._confirmed_stop=confirmed
    out=live(c)._adaptive_backoff(d,'select-live',0,50)
    # RB-34: credited by the smaller count (motor 48); the larger (decoder 50) is kept for the eject side
    assert out['reason']=='' and out['actual_mm']==48 and out['high_mm']==50,out
    assert calls==[('ace0',1,'select-live:adaptive:0:backoff:stop',False)]
    assert not c.stop_pending.get('ace0')


@pytest.mark.parametrize('decoder',[0,5,80883])   # -9 for a 5 mm request is movement, accepted
def test_short_oversized_wrong_sign_reverse_refuses(rig,decoder):
    c,p,u,d=ready(rig)
    u.observed_reverse={'decoder_mm':decoder,'motor_length_mm':5,'motor_steps':61}
    out=c._adaptive_backoff(d,'select-test',0,5)
    assert out['reason'],out


def test_changed_frozen_session_refuses_before_any_new_motion(rig):
    c,p,u,d=ready(rig)
    frozen=c._adaptive_freeze(d)
    u._session+=1
    before=list(u.calls)
    assert c._adaptive_probe(d,'select-test',0,time_s=1,frozen=frozen)['reason']
    assert c._adaptive_backoff(d,'select-test',1,5,frozen=frozen)['reason']
    assert u.calls==before


def test_probe_stop_failure_retains_owned_assist_and_reservations(rig):
    from openace.interfaces.types import OpResult
    c,p,u,d=ready(rig)
    u.stop=lambda slot,op:OpResult(True,op)
    out=c._adaptive_probe(d,'select-test',0,time_s=1)
    assert out['reason'] and c.stop_pending['ace0']
    assert not c.buffer_owners and c.operation_manager.reservations.all()


def test_reference_backoff_can_start_at_inlet_only_when_explicit(rig):
    c,p,u,d=ready(rig)
    p.set_sensor('h0',True)
    u.observed_reverse={'decoder_mm':-5,'motor_length_mm':5,'motor_steps':61}
    assert c._adaptive_backoff(d,'select-test',0,5)['reason']
    out=c._adaptive_backoff(d,'select-test',1,5,require_clear=False)
    assert out['reason']=='' and out['actual_mm']==5,out
    assert [v for v in u.calls if v[0]=='stop'][-1][2]=='select-test:adaptive:1:backoff:stop'


def test_inlet_edge_and_motion_completion_in_same_pump_is_arrival(rig):
    c,p,u,d=ready(rig)
    u.filament_reaches_head_at_mm[1]=49
    out=c._adaptive_probe(d,'select-test',0,time_s=1)
    assert not out['reason'] and out['arrived'],out


def test_abort_during_backoff_can_still_confirm_its_safety_stop(rig):
    c,p,u,d=ready(rig)
    rig['clock'].schedule(rig['clock'].now()+.02,lambda:c.request_abort('operator'))
    out=c._adaptive_backoff(d,'select-test',0,50)
    assert 'abort' in out['reason']
    assert not c.stop_pending.get('ace0')
    assert any(v[0]=='stop' and v[2]=='select-test:adaptive:0:backoff:stop' for v in u.calls)


def test_backoff_accepts_live_firmware_magnitudes_and_catches_shortfall(rig):
    c,p,u,d=ready(rig)
    u.observed_reverse=[reverse(4,3)]
    before=len(u.moves)
    out=live(c)._adaptive_backoff(d,'select-live',0,5)
    # 3 of 5 is within the 2 mm counter tolerance: no sub-resolution catch-up (live: ten 2 mm
    # catch-ups on a 5 mm unload pair each needed a stop and one missed its window).
    assert not out['reason'] and out['actual_mm']==3,out
    assert [m[2] for m in u.moves[before:]]==[5]


def test_backoff_rejects_positive_decoder_on_reverse(rig):
    c,p,u,d=ready(rig)
    u.observed_reverse={'decoder_mm':3,'motor_length_mm':4,'motor_steps':51}
    out=live(c)._adaptive_backoff(d,'select-live',0,5)
    assert out['reason']=='wrong telemetry direction',out


@pytest.mark.parametrize('actual', [29, 0])
def test_partial_then_two_zeros_is_not_an_endpoint(rig, actual):
    c,p,u,d=ready(rig)
    u.observed_reverse=[reverse(150,actual),reverse(150-actual,0),reverse(actual,0)]
    out=c._adaptive_backoff(d,'select-test',0,150,rollback=True,allow_endpoint=True)
    assert out['reason'] and not out['endpoint']
    assert out['actual_mm']==actual
    assert 'observed %g / target 150' % actual in out['reason']
    assert u.snapshot().slots[d.slot].present is True


def test_short_first_normal_rollback_is_progress_then_catches_up(rig):
    c,p,u,d=ready(rig)
    u.observed_reverse=[reverse(150,41),reverse(109,109)]
    out=c._adaptive_backoff(d,'select-test',0,150,rollback=True)
    assert not out['reason'] and out['actual_mm']==150 and not out['endpoint']


def test_empty_slot_during_normal_rollback_is_not_park(rig):
    from dataclasses import replace
    c,p,u,d=ready(rig)
    original=u.snapshot
    start=rig['clock'].now()
    def snapshot():
        snap=original()
        if rig['clock'].now()>start+.05:
            slots=list(snap.slots)
            slots[d.slot]=replace(slots[d.slot],present=False,filament_state=0)
            return replace(snap,slots=slots)
        return snap
    u.snapshot=snapshot
    u.observed_reverse={'decoder_mm':-41,'motor_length_mm':148,'motor_steps':1828}
    out=c._adaptive_backoff(d,'select-test',0,150,rollback=True,allow_endpoint=True)
    assert out['reason'] and not out['endpoint']


@pytest.mark.parametrize('observation', [
    {'status':'rejected','reason':'driver rejected invalid telemetry'},
    {'decoder_mm':5},
])
def test_endpoint_never_overrides_invalid_reverse_observation(rig, observation):
    c,p,u,d=ready(rig)
    u.observed_reverse=observation
    out=c._adaptive_backoff(d,'select-test',0,150,rollback=True,allow_endpoint=True)
    assert out['reason'] and not out['endpoint']


def test_single_normal_rollback_uses_real_observed_primitives_before_first_target_probe(rig):
    c,p,u,target=ready(rig)
    from openace.model.topology import Destination
    occupant=Destination('h0','ace0',0)
    # One completed 900 mm command; 877 observed is short by more than 10 mm, so one catch-up
    # (operator rule 2026-09-20); no other command or probe in between.
    u.observed_reverse=[reverse(900,877),reverse(23,23)]
    before=len(u.moves)
    def arrival(*args,**kwargs):
        reverse=u.moves[before:]
        assert [m[:3] for m in reverse]==[('retract',0,900),('retract',0,23)]
        p.set_sensor('h0',True)
        return dict(reason='',arrived=True,contact=False,travel_mm=10)
    c._adaptive_probe=arrival
    recipe=dict(clearance_observed_mm=0)
    why=c._adaptive_arrive(target,occupant,recipe,[occupant,target],'select-test')
    assert not why,why
    assert c.adaptive_status['rollback_mm']==900


@pytest.mark.parametrize('condition', ['unfinished','abort','session','disconnected','moving','peer-stop'])
def test_stop_retry_is_only_for_healthy_completed_idle_move(rig, condition):
    from dataclasses import replace
    c,p,u,d=ready(rig)
    snap=u.snapshot()
    calls=[]
    def failed_stop(*args,**kw):
        calls.append(args[2])
        c._mark_stop_pending(d.unit)
        return False
    c._confirmed_stop=failed_stop
    if condition=='abort':
        c.request_abort('operator')
    elif condition=='session':
        u.snapshot=lambda:replace(snap,session=snap.session+1)
    elif condition=='disconnected':
        u.snapshot=lambda:replace(snap,connected=False)
    elif condition=='moving':
        slots=list(snap.slots)
        slots[d.slot]=replace(slots[d.slot],motion='retracting')
        u.snapshot=lambda:replace(snap,slots=slots)
    elif condition=='peer-stop':
        u.stop_obligations=lambda:(0,)
    result={}
    assert not c._adaptive_stop_completed(u,d.slot,'select-test:stop','select-test',
                                         snap.session,condition!='unfinished',result)
    assert calls==['select-test:stop'] and result['stop_attempts']==1
    assert c.stop_pending[d.unit]


def test_successful_stop_retry_preserves_new_peer_obligation(rig):
    c,p,u,d=ready(rig)
    calls=[]
    def stop(*args,**kw):
        calls.append(args[2])
        if len(calls)==1:
            c._mark_stop_pending(d.unit, 'select-test')
            return False
        u.stop_obligations=lambda:(0,)
        return True
    c._confirmed_stop=stop
    result={}
    assert not c._adaptive_stop_completed(u,d.slot,'select-test:stop','select-test',
                                         u.snapshot().session,True,result)
    assert result['stop_attempts']==2 and c.stop_pending[d.unit]


@pytest.mark.parametrize('present', [True, False, None])
def test_operator_ace_retract_ignores_head_inlet_and_moves_no_printer(rig, present):
    c,p,u,d=ready(rig)
    c.operation_manager.reservations.release('select-test');c.operation_manager.resolve('select-test')
    p.set_sensor('h0',present)
    u.observed_reverse=[reverse(50,46),reverse(4,4)]
    before=list(p.calls)
    out=c.ace_retract('ace0',1,50,confirm=True)
    assert out['ok'] and out['actual_mm']==46,out   # 4 mm shortfall is within counter tolerance: no catch-up
    assert p.calls==before
    assert u.moves[-1][:3]==('retract',1,50)
    assert c.loaded.get('h0').state=='unknown'
    assert not c.operation_manager.reservations.all()


def test_operator_retract_slip_stops_and_reports_source(rig):
    c,p,u,d=ready(rig)
    c.operation_manager.reservations.release('select-test');c.operation_manager.resolve('select-test')
    u.observed_reverse=dict(decoder_mm=0,motor_length_mm=49,motor_steps=605)
    out=c.ace_retract('ace0',1,50,confirm=True)
    assert not out['ok'] and 'ace0:1 pull-back: no progress: observed 0 of commanded 50 mm' in out['reason']
    assert c.loaded.get('h0').state=='unknown'


def test_rb32_operator_retract_short_of_its_command_is_progress_not_failure(rig):
    """RB-32 (hardware 2026-12-07): MM=300 moved 289 mm and errored 'catch-up budget exhausted'. A short
    maintenance pull-back is progress: it succeeds and makes no catch-up move. No 'stopped early' verdict:
    the reverse encoder under-reads about 5 %, so a shortfall is evidence, not a diagnosis (review)."""
    c,p,u,d=ready(rig)
    c.operation_manager.reservations.release('select-test');c.operation_manager.resolve('select-test')
    u.observed_reverse=[reverse(300,289)]
    before=len(u.moves)
    out=c.ace_retract('ace0',1,300,confirm=True)
    assert out['ok'] and out['actual_mm']==289 and 'stopped_early' not in out,out
    assert [m[2] for m in u.moves[before:]]==[300]
    assert not c.operation_manager.reservations.all()
    # (c) a success sets no error, and the head's record stays moved/uncertain, never back at rest.
    assert not c.last_error
    assert c.loaded.get('h0').state=='unknown'


def test_rb32_operator_retract_full_length_is_not_stopped_early(rig):
    c,p,u,d=ready(rig)
    c.operation_manager.reservations.release('select-test');c.operation_manager.resolve('select-test')
    u.observed_reverse=[reverse(300,300)]
    out=c.ace_retract('ace0',1,300,confirm=True)
    assert out['ok'] and out['actual_mm']==300,out


def test_rb32_operator_retract_without_progress_still_fails(rig):
    c,p,u,d=ready(rig)
    c.operation_manager.reservations.release('select-test');c.operation_manager.resolve('select-test')
    u.observed_reverse=[reverse(300,3)]       # under min(5 mm, 10 %): no progress
    out=c.ace_retract('ace0',1,300,confirm=True)
    assert not out['ok'] and 'no progress: observed 3 of commanded 300 mm' in out['reason'],out


@pytest.mark.parametrize('observed,ok', [(0,False),(1,True)])
def test_rb32_operator_retract_under_five_mm_counts_any_reading(rig,observed,ok):
    # (b) under 5 mm the counters cannot judge progress: any non-zero reading counts, zero fails.
    c,p,u,d=ready(rig)
    c.operation_manager.reservations.release('select-test');c.operation_manager.resolve('select-test')
    u.observed_reverse=[reverse(3,observed)]
    before=len(u.moves)
    out=c.ace_retract('ace0',1,3,confirm=True)
    assert out['ok'] is ok and out['actual_mm']==observed,out
    assert [m[2] for m in u.moves[before:]]==[3]
    if not ok:
        assert 'no progress: observed 0 of commanded 3 mm' in out['reason'],out


@pytest.mark.parametrize('mm,confirm', [(0,True),(3001,True),(1,False),(1.5,True)])   # cap is the unit's max_feed_mm (3000 in the fake)
def test_operator_retract_requires_bounded_explicit_authorization(rig,mm,confirm):
    c,p,u,d=ready(rig)
    c.operation_manager.reservations.release('select-test');c.operation_manager.resolve('select-test')
    before=list(u.calls)
    assert not c.ace_retract('ace0',1,mm,confirm=confirm)['ok']
    assert u.calls==before


def test_operator_retract_refuses_existing_operation(rig):
    c,p,u,d=ready(rig)
    before=list(u.calls)
    assert not c.ace_retract('ace0',1,20,confirm=True)['ok']
    assert u.calls==before


@pytest.mark.parametrize('actual', [30,41,105,119,120])
def test_partial_reverse_progress_requests_only_remaining_target(rig,actual):
    c,p,u,d=ready(rig)
    u.observed_reverse=[reverse(150,actual),reverse(150-actual,150-actual)]
    before=len(u.moves)
    out=c._adaptive_backoff(d,'select-test',0,150,rollback=True,allow_endpoint=True)
    assert not out['reason'] and not out['endpoint'] and out['actual_mm']==150
    assert [m[2] for m in u.moves[before:]]==[150,150-actual]


def test_commanded_catchup_budget_is_finite_even_with_progress(rig):
    c,p,u,d=ready(rig)
    # The back-off passes its own commanded-travel budget (3x the request = 450 mm); every
    # command makes real (10 mm) progress, so that ceiling, not the stall rule, ends it.
    u.observed_reverse=[reverse(150,10),reverse(140,10),reverse(130,10),reverse(30,10)]
    out=c._adaptive_backoff(d,'select-test',0,150,rollback=True)
    assert 'catch-up budget exhausted' in out['reason']
    assert out['commanded_mm']==450 and out['actual_mm']==40


def test_initial_900_observed_425_requests_475_before_target_probe(rig):
    c,p,u,target=ready(rig)
    occupant=Destination('h0','ace0',0)
    u.observed_reverse=[reverse(900,425),reverse(475,475)]
    before=len(u.moves)
    def probe(*args,**kw):
        assert [m[:3] for m in u.moves[before:]]==[('retract',0,900),('retract',0,475)]
        p.set_sensor('h0',True)
        return dict(reason='',arrived=True,contact=False,travel_mm=10)
    c._adaptive_probe=probe
    recipe=dict(clearance_observed_mm=0)
    assert not c._adaptive_arrive(target,occupant,recipe,[occupant,target],'select-test')
    assert recipe['clearance_observed_mm']==900


def test_small_correction_carries_shortfall_after_initial_900(rig):
    c,p,u,target=ready(rig)
    occupant=Destination('h0','ace0',0)
    u.observed_reverse=[reverse(m,d) for m,d in [(900,900),(80,80),(100,70),(30,30)]]
    before=len(u.moves)
    probes=iter([False,True])
    def probe(*args,**kw):
        arrived=next(probes)
        p.set_sensor('h0',arrived)
        return dict(reason='',arrived=arrived,contact=not arrived,travel_mm=0)
    c._adaptive_probe=probe
    recipe=dict(clearance_observed_mm=0)
    assert not c._adaptive_arrive(target,occupant,recipe,[occupant,target],'select-test')
    assert [m[:3] for m in u.moves[before:]]==[
        ('retract',0,900),('retract',1,80),('retract',0,100),('retract',0,30)]   # target retreat 80 = 50 floor + 30 spring
    assert recipe['clearance_observed_mm']==1000


def test_ace_retract_completed_move_retries_stop_confirmation_not_the_move(rig):
    from openace.interfaces.types import OpResult
    c,p,u,d=ready(rig)
    c.operation_manager.reservations.release('select-test');c.operation_manager.resolve('select-test')
    u.observed_reverse=reverse(50,50)
    original=u.stop
    before=len(u.moves)
    stops=[]
    def stop(slot,op):
        stops.append(op)
        if len(stops)==1:
            # First confirmation window has no fresh idle/stop evidence.
            return OpResult(True,op)
        return original(slot,op)
    u.stop=stop
    out=c.ace_retract('ace0',1,50,confirm=True)
    assert out['ok'],out   # the retry lives in the shared confirmed stop: two stop commands below, one move
    assert stops==[stops[0],stops[0]+':retry']
    assert [m[:3] for m in u.moves[before:]]==[('retract',1,50)]
    assert not c.stop_pending.get('ace0') and not c.operation_manager.reservations.all()


def reverse(command, observed):
    return dict(decoder_mm=-observed, motor_length_mm=command, motor_steps=int(command*12.34855))


def test_two_zero_retracts_stop_before_any_probe(rig):
    c,p,u,d=ready(rig)
    u.observed_reverse=reverse(900,0)
    before=len(u.moves)
    out=c._adaptive_backoff(d,'select-test',0,900,rollback=True)
    assert 'consecutive no-progress' in out['reason']
    assert out['commanded_mm']==1800 and out['actual_mm']==0
    assert [m[2] for m in u.moves[before:]]==[900,900]


def test_probe_partial_then_progress_is_not_contact(rig):
    c,p,u,d=ready(rig)
    u.observed_feed=[dict(decoder_mm=n,motor_length_mm=m,motor_steps=int(m*12.34855))
                     for m,n in [(50,23),(27,27)]]
    before=len(u.moves)
    out=c._adaptive_probe(d,'select-test',0,time_s=3)
    assert not out['reason'] and not out['contact'] and out['travel_mm']==50
    assert [m[2] for m in u.moves[before:]]==[50,27]


def test_probe_partial_then_two_zeros_is_contact(rig):
    c,p,u,d=ready(rig)
    u.observed_feed=[dict(decoder_mm=n,motor_length_mm=m,motor_steps=int(m*12.34855))
                     for m,n in [(50,23),(27,0),(23,0)]]
    out=c._adaptive_probe(d,'select-test',0,time_s=3)
    assert not out['reason'] and out['contact'] and out['travel_mm']==23


def test_abort_after_partial_retract_prevents_catchup(rig):
    c,p,u,d=ready(rig)
    u.observed_reverse=reverse(50,25)
    original=c._adaptive_backoff_once
    def once(*args,**kw):
        out=original(*args,**kw)
        c.request_abort('operator')
        return out
    c._adaptive_backoff_once=once
    before=len(u.moves)
    out=c._adaptive_backoff(d,'select-test',0,50)
    assert 'abort' in out['reason']
    assert len(u.moves)==before+1


def test_backoff_accepts_small_encoder_overshoot_on_long_rollback(rig):
    """Live 2026-09-19: 900 mm rollback read motor 896 / decoder -906 and was refused as implausible."""
    c,p,u,d=ready(rig)
    u.observed_reverse=dict(decoder_mm=-906,motor_length_mm=896,motor_steps=11073)
    out=live(c)._adaptive_backoff(d,'select-live',0,900,rollback=True)
    # RB-34: accepted, credited by the smaller count (motor 896), the larger kept as high_mm
    assert out['reason']=='' and out['actual_mm']==896 and out['high_mm']==906,out


def test_fast_leg_feeds_most_of_the_remembered_route_in_one_command_then_hands_over(rig):
    """Operator, 2026-09-20: known route + retracted start -> one fast bounded feed for 85 % of the
    remembered arrival distance, then the auto-advance finishes to the sensor."""
    c,p,u,d=ready(rig)
    c.config.adaptive_probe_mode='assist'
    frozen=c._adaptive_freeze(d)
    c._adaptive_forward_references={d:(c._adaptive_reference_key(d,frozen),1000.0)}
    u.observed_feed=[dict(decoder_mm=848,motor_length_mm=850,motor_steps=int(850*12.34855))]
    before=len(u.moves)
    travel,arrived,contact,why=c._fast_leg(d,'select-test',1,frozen)
    assert not why and not arrived and not contact, (travel,arrived,contact,why)
    feeds=[m for m in u.moves[before:] if m[0]=='feed']
    assert feeds and feeds[0][2]==850, feeds            # 0.85 x 1000, one command
    assert travel==848
    assert c.adaptive_status['attempts'][-1]['fast_leg']['speed']==c.config.fast_load_speed


def test_fast_leg_is_skipped_without_a_remembered_route(rig):
    c,p,u,d=ready(rig)
    frozen=c._adaptive_freeze(d)
    c._adaptive_forward_references={}
    before=len(u.moves)
    assert c._fast_leg(d,'select-test',1,frozen)==(0.0,False,False,'')
    assert len(u.moves)==before


def test_plain_load_reserves_the_pull_back_command_inside_the_shared_budget(rig):
    """Review F7: forward legs (probe and its catch-ups) are charged their actual commands and may not
    spend the command the contact pull-back needs; that retreat is still issued, inside the budget."""
    c,p,u,d=ready(rig)
    c.config.adaptive_attempts=4
    c.config.load_retries=0
    seen={'decoder_mm':6,'motor_length_mm':50,'motor_steps':617}
    none={'decoder_mm':0,'motor_length_mm':50,'motor_steps':617}
    u.observed_feed=[seen,none,none]
    u.observed_reverse={'decoder_mm':-6,'motor_length_mm':6,'motor_steps':74}
    u.calls.clear()
    reason=c._assist_load(d,'select-test')
    assert reason
    motion=[call[0] for call in u.calls if call[0] in ('feed','retract')]
    assert motion==['feed','feed','feed','retract'],u.calls     # 3 forward + the reserved pull-back
    assert len(motion)<=c.config.adaptive_attempts


# ----- OPENACE_UNIT_FEED (hardware 2026-12-07, H0: an untracked feed stopped as unexpected motion) ---------------
def feed_ready(rig):
    c,p,u,d=ready(rig)
    u.declare(feeds_unflagged=True)
    c.operation_manager.reservations.release('select-test');c.operation_manager.resolve('select-test')
    return c,p,u,d


def test_operator_ace_feed_is_one_tracked_measured_move(rig):
    c,p,u,d=feed_ready(rig)
    u.observed_feed={'decoder_mm':298,'motor_length_mm':300,'motor_steps':3700}
    out=c.ace_feed('ace0',1,300,confirm=True)
    assert out['ok'] and out['actual_mm']==298 and out['commanded_mm']==300 and not out['stopped_early'],out
    assert u.moves[-1][:3]==('feed',1,300)
    assert not c.operation_manager.reservations.all()


def test_operator_ace_feed_works_on_a_slot_that_reads_empty(rig):
    c,p,u,d=feed_ready(rig)
    u.remove(1)
    u.observed_feed={'decoder_mm':40,'motor_length_mm':40,'motor_steps':490}
    out=c.ace_feed('ace0',1,40,confirm=True)
    assert out['ok'] and out['actual_mm']==40,out


def test_operator_ace_feed_that_stops_short_says_so(rig):
    c,p,u,d=feed_ready(rig)
    u.observed_feed={'decoder_mm':27,'motor_length_mm':27,'motor_steps':330}
    out=c.ace_feed('ace0',1,300,confirm=True)
    assert out['ok'] and out['actual_mm']==27 and out['stopped_early'],out


def test_operator_ace_feed_moves_a_parked_slot_out_of_its_record(rig):
    """A slot fed forward is no longer where its record says (hub-jam rule): it is found again at its next use."""
    c,p,u,d=feed_ready(rig)
    c.loaded.set_parked(d,None,clear=True)
    out=c.ace_feed('ace0',1,50,confirm=True)
    assert out['ok'],out
    record=c.loaded.parked(d) or {}
    assert not record.get('clear') and record.get('out_mm') is None,record


@pytest.mark.parametrize('mm,confirm', [(0,True),(301,True),(1,False),(1.5,True)])
def test_operator_ace_feed_requires_bounded_explicit_authorization(rig,mm,confirm):
    c,p,u,d=feed_ready(rig)
    before=list(u.moves)
    assert not c.ace_feed('ace0',1,mm,confirm=confirm)['ok']
    assert u.moves==before


def test_operator_ace_feed_failing_record_change_still_ends_the_operation(rig):
    """Code review: the record change runs inside the operation's try; an exception there aborts it."""
    c,p,u,d=feed_ready(rig)
    def broken(*a,**k):
        raise RuntimeError("disk")
    c.loaded.set_parked=broken
    out=c.ace_feed('ace0',1,50,confirm=True)
    assert not out['ok'] and 'disk' in out['reason'],out
    assert not c.operation_manager.reservations.all()
    assert not c.operation_manager.has_workflows()


def test_operator_ace_feed_is_refused_by_a_unit_that_does_not_declare_it(rig):
    c,p,u,d=feed_ready(rig)
    u.declare(feeds_unflagged=False)
    before=list(u.moves)
    out=c.ace_feed('ace0',1,50,confirm=True)
    assert not out['ok'] and 'cannot feed a slot regardless' in out['reason'],out
    assert u.moves==before
