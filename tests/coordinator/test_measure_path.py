"""Measurement observations never imply filament parking, physical travel or calibration."""
from types import SimpleNamespace
import pytest
from openace.model.loaded import FilamentIdentity


def observed_unit(unit, clock):
    """Explicit test observations, not a production estimate from commanded distance.

    Defaults describe +10mm free advance and -1mm reverse independently of requests.
    Tests replace these observations to model slip, short rollback, and bad captures.
    """
    import copy
    unit.supports_motion_telemetry = True
    unit.identity = SimpleNamespace(uid=(1, 2, 3), key=lambda: 'test-device')
    unit.observed_feed = {'decoder_mm': 10, 'motor_length_mm': 10, 'motor_steps': 123}
    unit.observed_reverse = {'decoder_mm': -1, 'motor_length_mm': 1, 'motor_steps': 12}
    unit.telemetry_rows = {}
    unit.telemetry_generation = 0
    for method, forward in (('feed', True), ('retract', False)):
        original = getattr(unit, method)
        def issue(slot, mm, timeout, op, original=original, forward=forward):
            result = original(slot, mm, timeout, op)
            unit.telemetry_generation += 1
            record = dict(unit=unit.unit_id, session=unit.snapshot().session,
                          identity=[1, 2, 3], generation=unit.telemetry_generation, op_id=op,
                          kind='feeding' if forward else 'rollback', direction='feed' if forward else 'rollback',
                          requested_mm=mm, start_handle=unit.telemetry_generation,
                          start_written_at=clock.now(), read_requested_at=clock.now(), received_at=clock.now(),
                          completion='motion_done', stale=False, valid=True, classification='motion_observed',
                          fields_valid={'steps':True,'length':True,'decoder':True}, padded=False)
            observation = unit.observed_feed if forward else unit.observed_reverse
            if isinstance(observation, list):
                observation = observation.pop(0)
            record.update(copy.deepcopy(observation))
            unit.telemetry_rows[slot] = record
            return result
        setattr(unit, method, issue)
    unit.slot_report = lambda: [dict(index=i,telemetry=copy.deepcopy(unit.telemetry_rows.get(i,{}))) for i in range(4)]


def setup(rig):
    c, p, u = rig['coord'], rig['printer'], rig['unit']
    u.config = SimpleNamespace(feed_speed=50)
    observed_unit(u, rig["clock"])
    c.loaded.mark_unknown('h0')
    p._active = 'h0'
    u.filament_reaches_head_at_mm[0] = 5
    u.filament_reaches_head_at_mm[1] = 5
    return c, p, u


def begin(rig, **kw):
    defaults = dict(unit='ace0',slot=0,probe_unit='ace0',probe_slot=1,confirm=True,
                    probe_limit=20,margin=10,ace_limit=200)
    defaults.update(kw)
    out = rig['coord'].measure('measure_begin', **defaults)
    assert out.ok, out
    return out


def stage(c, name, **kw):
    args = dict(trial=1,confirm=True)
    if name=='probe':
        args['mode']='feed'
    args.update(kw)
    return c.measure('measure_'+name, **args)


def reference(rig):
    c, p, u = setup(rig)
    begin(rig)
    o=stage(c,'reference')
    assert o.ok,o
    u.filament_reaches_head_at_mm[0]=10000
    return c,p,u


def probe_at(c, q, result, u):
    current=c.current_trial().coordinate
    o=stage(c,'retract' if q>current else 'advance',mm=abs(q-current))
    assert o.ok,o
    u.filament_reaches_head_at_mm[1]=5 if result=='arrived' else 1000
    o=stage(c,'probe'); assert o.ok,o
    o=stage(c,'withdraw',mm=1); assert o.ok,o
    o=stage(c,'confirm_withdraw',result=result); assert o.ok,o


def test_entry_reserves_both_sources_no_reference_or_heat(rig):
    c,p,u=setup(rig); begin(rig)
    assert not c.current_trial().referenced and u.moves==[]
    assert c.reservations.holder('unit:ace0:slot:1')=='qualify#1'
    assert c.reservations.holder('printer:motion')=='qualify#1'
    assert not any(x[0]=='set_temp' for x in p.calls)
    assert not stage(c,'probe').ok


def test_positive_negative_bisection_candidate_no_store_or_head_change(rig):
    c,p,u=reference(rig)
    probe_at(c,50,'blocked',u)
    probe_at(c,100,'arrived',u)
    assert c.qualification_status()['bracket']['suggested_q_mm']==75
    probe_at(c,75,'arrived',u)
    out=stage(c,'result'); assert out.ok,out
    assert c.qualification_status()['candidate']['path_clear_mm']==85
    assert c.loaded.get('h0').state=='unknown'
    assert c.config.path_clear_mm['ace0:0']==50
    assert c.qualification_status()['budgets']['a_remaining_mm']==75


def test_failed_probe_not_blocked_and_withdrawal_not_automatic(rig):
    c,p,u=reference(rig)
    assert stage(c,'retract',mm=5).ok
    u.filament_reaches_head_at_mm[1]=1000
    out=stage(c,'probe'); assert out.ok and 'unsuccessful' in out.reason
    assert not stage(c,'retract',mm=5).ok
    assert stage(c,'withdraw',mm=1).ok
    assert not c.current_trial().withdrawn
    assert stage(c,'confirm_withdraw',result='indeterminate').ok
    assert c.qualification_status()['bracket']['low_mm'] is None
    assert not stage(c,'result').ok


def test_positive_arrival_cannot_be_relabelled_blocked(rig):
    c,p,u=reference(rig)
    assert stage(c,'retract',mm=10).ok
    assert stage(c,'probe').ok
    assert stage(c,'withdraw',mm=1).ok
    assert not stage(c,'confirm_withdraw',result='blocked').ok


def test_advance_requires_observed_bracket_and_no_reference_reset(rig):
    c,p,u=reference(rig)
    assert stage(c,'retract',mm=50).ok
    assert not stage(c,'advance',mm=25).ok
    assert not stage(c,'reference').ok


def test_absolute_budget_not_replenished_by_advance(rig):
    c,p,u=reference(rig)
    probe_at(c,50,'blocked',u); probe_at(c,100,'arrived',u)
    probe_at(c,75,'arrived',u)
    assert not stage(c,'retract',mm=50).ok
    # All directional travel, not net coordinate, appears in the ledger.
    used=sum(a['mm'] for a in c.current_trial().attempted if a['kind']=='a_travel')
    assert used>=125


@pytest.mark.parametrize('what', ['session','identity','routing'])
def test_changes_stop_trial_before_source_move(rig,what):
    c,p,u=reference(rig)
    before=len(u.moves)
    if what=='session': u._session+=1
    elif what=='identity': c.identities['ace0:1']=FilamentIdentity('PETG','#112233',240,60)
    elif what=='routing': c.configuration_revision=1
    else: c.configuration_revision=2
    out=stage(c,'retract',mm=5)
    assert not out.ok and c.current_trial().state=='stopped'
    assert len(u.moves)==before
    assert c.reservations.holder('unit:ace0')


def test_abort_stops_both_sources_and_recover_closes(rig):
    c,p,u=reference(rig)
    u.calls.clear()
    out=c.qualify('abort',trial=1)
    assert out.ok,out
    assert {v[1] for v in u.calls if v[0]=='stop'}=={0,1}
    c.recover()
    assert c.current_trial() is None and not c.reservations.all()


def test_reference_requires_fresh_clear_edge_not_clear_reading(rig):
    c,p,u=setup(rig); begin(rig)
    u.filament_reaches_head_at_mm[0]=1000
    out=stage(c,'reference')
    assert not out.ok and not c.current_trial().referenced
    assert c.current_trial().state=='stopped'
    assert not p.quieted.get('h0')


def test_sensor_quiet_restores_after_every_stage(rig):
    c,p,u=reference(rig)
    assert not p.quieted.get('h0')
    assert stage(c,'retract',mm=10).ok
    assert not p.quieted.get('h0')


def test_two_source_atomic_reservation_failure_leaves_other_keys_free(rig):
    c,p,u=setup(rig)
    c.reservations.acquire(['unit:ace0:slot:1'],'other')
    out=c.measure('measure_begin',unit='ace0',slot=0,probe_unit='ace0',probe_slot=1,
                  confirm=True,probe_limit=20,margin=10)
    assert not out.ok and c.reservations.all()=={'unit:ace0:slot:1':'other'}


def test_reference_envelopes_are_independent_of_search_budget(rig):
    c,p,u=setup(rig); begin(rig,ace_limit=1,reference_limit=20)
    assert stage(c,'reference').ok
    assert c.qualification_status()['budgets']['a_remaining_mm']==1


def test_status_is_detached_from_measurement_evidence(rig):
    c,p,u=reference(rig)
    probe_at(c,50,'arrived',u)
    assert stage(c,'result').ok
    st=c.qualification_status()
    st['observations'][0]['q_mm']=999
    st['reference']['post_stop_clear']=False
    st['candidate']['path_clear_mm']=999
    assert c.qualification_status()['observations'][0]['q_mm']==50
    assert c.qualification_status()['reference']['post_stop_clear'] is True
    assert c.qualification_status()['candidate']['path_clear_mm']==60


def test_peer_identity_change_during_reference_stops_before_reverse(rig):
    c,p,u=setup(rig);begin(rig)
    rig['clock'].schedule(rig['clock'].now()+.025,
                          lambda: c.identities.__setitem__('ace0:1',FilamentIdentity('PETG','#000000',240,60)))
    out=stage(c,'reference')
    assert not out.ok
    assert not any(m[0]=='retract' for m in u.moves)
    assert c.current_trial().state=='stopped' and c.reservations.all()


def test_inlet_arrival_during_a_advance_stops_before_bound(rig):
    c,p,u=reference(rig)
    probe_at(c,50,'blocked',u); probe_at(c,100,'arrived',u)
    u.filament_reaches_head_at_mm[0]=1
    start=rig['clock'].now()
    out=stage(c,'advance',mm=25)
    assert not out.ok and rig['clock'].now()-start < .25
    assert c.current_trial().uncertain


def test_second_unit_disconnect_keeps_trial_until_both_recover(rig2):
    rig=rig2
    c,p,u=setup(rig)
    other=rig['units']['ace1'];other.config=SimpleNamespace(feed_speed=50)
    observed_unit(other, rig['clock'])
    rig['topo'].unwire('h1','ace1');rig['topo'].wire('h0','ace1',[0])
    other.link_printer(p,{0:'h0'})
    begin(rig,probe_unit='ace1',probe_slot=0)
    other.disconnect()
    assert not c.qualify('abort',trial=1).ok
    c.recover()
    assert c.current_trial() is not None and c.reservations.holder('unit:ace0')
    other.reconnect()
    c.recover()
    assert c.current_trial() is None and not c.reservations.all()


def test_completed_candidate_b_driver_only_stop_refuses_resolve_and_recovery_release(rig2):
    rig=rig2
    c,p,u=setup(rig)
    other=rig['units']['ace1'];other.config=SimpleNamespace(feed_speed=50)
    observed_unit(other, rig['clock'])
    rig['topo'].unwire('h1','ace1');rig['topo'].wire('h0','ace1',[0])
    other.link_printer(p,{0:'h0'})
    other.filament_reaches_head_at_mm[0]=5
    begin(rig,probe_unit='ace1',probe_slot=0)
    assert stage(c,'reference').ok
    assert stage(c,'retract',mm=5).ok
    assert stage(c,'probe').ok
    assert stage(c,'withdraw',mm=1).ok
    assert stage(c,'confirm_withdraw',result='arrived').ok
    assert stage(c,'result').ok
    assert c.qualification_status()['candidate']
    pending=[0]
    other.stop_obligations=lambda: tuple(pending)
    assert not c.qualification_status()['bracket_valid']
    out=c.qualify('resolve',trial=1,confirm=True,result='clear')
    assert not out.ok and 'ace1' in out.reason
    assert c.current_trial() and c.reservations.holder('unit:ace0')
    assert c.qualification_status()['candidate'] is None
    c.qualify('abort',trial=1)
    c.recover()
    assert c.current_trial() and c.reservations.holder('unit:ace1')
    pending.clear()
    c.recover()
    assert c.current_trial() is None and not c.reservations.all()


@pytest.mark.parametrize('generic', ['advance','pair','cleanup','begin','clear','unload_begin',
                                      'unload_pair','unload_more','unload_finish','assist_begin',
                                      'assist_pull','rollback_begin','rollback_pull','resume'])
def test_generic_qualification_motion_cannot_bypass_measurement_contracts(rig,generic):
    c,p,u=reference(rig)
    c.qualify('stop',trial=1)
    before=list(u.moves),list(p.calls)
    out=c.qualify(generic,trial=1,unit='ace0',slot=0,mm=5,confirm=True)
    assert not out.ok and 'measurement' in out.reason
    assert (u.moves,p.calls)==before
    assert c.current_trial().state=='stopped'


@pytest.mark.parametrize('probe_limit', [250, 450])
def test_reference_890mm_uses_configured_reference_not_probe_or_search(rig,probe_limit):
    c,p,u=setup(rig)
    # This one scenario explicitly models a freely advancing 890mm path across finite
    # chunks. UnitSim's generic reach knob is per command, so translate remaining path
    # to that knob locally; no production inference or global simulator change.
    u.observed_feed={'decoder_mm':50,'motor_length_mm':50,'motor_steps':617}
    original=u.feed
    travelled=[0]
    def free_path(slot,mm,timeout,op):
        if slot==0:
            u.filament_reaches_head_at_mm[0]=890-travelled[0]
        reply=original(slot,mm,timeout,op)
        if slot==0 and reply.ok:
            travelled[0]+=mm
        return reply
    u.feed=free_path
    begin(rig,probe_limit=probe_limit,ace_limit=300)
    out=stage(c,'reference')
    assert out.ok,out
    assert c.qualification_status()['budgets']['a_remaining_mm']==300
    feeds=[m[2] for m in u.moves if m[0]=='feed']
    assert feeds==[50]*18  # 900 commanded; inlet reached at observed890, then confirmed stop
    assert sum(feeds)>probe_limit and sum(feeds)>300
    assert c.current_trial().probe_limit==probe_limit


def test_probe_without_correlated_telemetry_cannot_withdraw_commanded_200(rig):
    c,p,u=setup(rig);begin(rig,probe_limit=200,ace_limit=1000)
    assert stage(c,'reference').ok
    assert stage(c,'retract',mm=1).ok
    u.slot_report=lambda: [{'index':i,'telemetry':{'valid':True,'decoder_mm':0,'motor_length_mm':199}} for i in range(4)]
    u.filament_reaches_head_at_mm[1]=10000
    before=len(u.moves)
    out=stage(c,'probe')
    assert not out.ok and c.current_trial().state=='stopped'
    assert len(u.moves)==before+1
    before=len(u.moves)
    assert not stage(c,'withdraw',mm=200).ok
    assert len(u.moves)==before


def probe_ready(rig,limit=400):
    c,p,u=setup(rig); begin(rig,probe_limit=limit)
    assert stage(c,'reference').ok
    assert stage(c,'retract',mm=1).ok
    u.filament_reaches_head_at_mm[1]=10000
    return c,p,u


@pytest.mark.parametrize('decoder',[0,1,80883])
def test_live_motor_49_decoder_zero_one_or_torn_halts_before_continuation(rig,decoder):
    c,p,u=probe_ready(rig)
    u.observed_feed={'decoder_mm':decoder,'motor_length_mm':49,'motor_steps':605,
                     'classification':'indeterminate' if decoder==1 else 'motion_observed'}
    before=len(u.moves)
    out=stage(c,'probe')
    assert not out.ok and c.current_trial().state=='stopped'
    assert len(u.moves)==before+1
    assert c.current_trial().probe_credit_remaining==0
    assert ('probe source not advancing at the ACE' if decoder<2 else 'outside commanded envelope') in out.reason
    assert not stage(c,'withdraw',mm=200).ok
    assert not stage(c,'probe').ok and not stage(c,'result').ok
    assert c.qualification_status()['allowed_stages']==('stop','abort')
    assert len(u.moves)==before+1


@pytest.mark.parametrize('patch', [
    {'valid':False}, {'stale':True}, {'unit':'ace9'}, {'session':999}, {'identity':[7,8,9]},
    {'op_id':'old'}, {'generation':1}, {'completion':'motion_fault'}, {'completion':None},
    {'kind':'assisting'}, {'direction':'rollback'}, {'requested_mm':None}, {'start_handle':None},
    {'start_written_at':None}, {'read_requested_at':float('nan')}, {'received_at':float('inf')},
    {'start_written_at':-5}, {'read_requested_at':-5}, {'received_at':1e20},
    {'fields_valid':{'steps':True,'length':True,'decoder':False}}, {'attribution_failed':True},
    {'decoder_mm':-30}, {'motor_length_mm':-30}, {'motor_steps':float('nan')}, {'padded':True},
])
def test_correlated_feed_contract_cannot_be_replaced_by_valid_boolean(rig,patch):
    c,p,u=probe_ready(rig)
    u.observed_feed=dict(decoder_mm=50,motor_length_mm=50,motor_steps=617,**{})
    u.observed_feed.update(patch)
    before=len(u.moves)
    out=stage(c,'probe')
    assert not out.ok and 'invalid probe telemetry' in out.reason
    assert len(u.moves)==before+1 and c.current_trial().probe_credit_remaining==0


def test_valid_multisegment_credit_and_repeated_reverse_debit(rig):
    c,p,u=probe_ready(rig,limit=200)
    u.observed_feed={'decoder_mm':50,'motor_length_mm':50,'motor_steps':617}
    assert stage(c,'probe').ok
    t=c.current_trial()
    assert t.probe_credit_initial==188 and len(t.probe_segments)==4  # 4 * (50-3), no command credit
    u.observed_reverse={'decoder_mm':-50,'motor_length_mm':50,'motor_steps':618}
    assert stage(c,'withdraw',mm=50).ok
    assert t.probe_credit_remaining==135
    assert stage(c,'withdraw',mm=50).ok
    assert t.probe_credit_remaining==82 and t.probe_debit_commanded==100
    before=len(u.moves)
    assert not stage(c,'withdraw',mm=83).ok and len(u.moves)==before
    report=c.qualification_status()['probe_withdrawal']
    assert report['reverse_observations'][0]['charged_mm']==53


@pytest.mark.parametrize('decoder',[-204,-205])
def test_reverse_observed_overshoot_not_truncated_to_command(rig,decoder):
    c,p,u=probe_ready(rig,limit=200)
    u.observed_feed={'decoder_mm':54,'motor_length_mm':54,'motor_steps':667}
    assert stage(c,'probe').ok
    assert c.current_trial().probe_credit_remaining==204  # 4 * floor(54-3)
    u.observed_reverse={'decoder_mm':decoder,'motor_length_mm':abs(decoder),'motor_steps':abs(decoder)*12}
    out=stage(c,'withdraw',mm=200)
    assert not out.ok and 'exceeds remaining' in out.reason
    assert c.current_trial().probe_debit_commanded==200
    obs=c.qualification_status()['probe_withdrawal']['reverse_observations'][0]
    assert obs['charged_mm']==abs(decoder)+3
    assert not stage(c,'withdraw',mm=1).ok


@pytest.mark.parametrize('patch',[{'decoder_mm':5},{'valid':False},{'op_id':'old'}, {'generation':1}, {'decoder_mm':80883}])
def test_bad_reverse_telemetry_stops_with_provisional_debit_held(rig,patch):
    c,p,u=probe_ready(rig)
    u.observed_feed={'decoder_mm':50,'motor_length_mm':50,'motor_steps':617}
    assert stage(c,'probe').ok
    u.observed_reverse=dict(decoder_mm=-10,motor_length_mm=10,motor_steps=123)
    u.observed_reverse.update(patch)
    out=stage(c,'withdraw',mm=10)
    assert not out.ok and c.current_trial().probe_debit_commanded==10
    assert c.current_trial().state=='stopped' and c.reservations.all()


def test_valid_segment_cannot_launder_later_invalid_segment(rig):
    c,p,u=probe_ready(rig)
    u.observed_feed=[{'decoder_mm':50,'motor_length_mm':50,'motor_steps':617},
                     {'decoder_mm':0,'motor_length_mm':49,'motor_steps':605}]
    out=stage(c,'probe')
    assert not out.ok and c.current_trial().probe_credit_initial==47
    assert c.current_trial().probe_credit_remaining==0
    assert not stage(c,'withdraw',mm=1).ok


def test_unsupported_telemetry_refuses_before_b_feed(rig):
    c,p,u=probe_ready(rig);u.supports_motion_telemetry=False
    before=len(u.moves)
    assert not stage(c,'probe').ok and len(u.moves)==before


def test_reverse_submission_exception_keeps_command_debit(rig):
    c,p,u=probe_ready(rig)
    u.observed_feed={'decoder_mm':50,'motor_length_mm':50,'motor_steps':617}
    assert stage(c,'probe').ok
    original=u.retract
    def raises(*args):
        original(*args)
        raise RuntimeError('submitted then raised')
    u.retract=raises
    with pytest.raises(RuntimeError):
        stage(c,'withdraw',mm=20)
    t=c.current_trial()
    assert t.probe_debit_commanded==20 and t.attempted[-1]['outcome']=='uncertain'
    assert t.state=='stopped' and c.reservations.all()


@pytest.mark.parametrize('change',['identity','stop_obligation'])
def test_peer_changes_during_first_b_stop_blocks_d18_continuation(rig,change):
    c,p,u=probe_ready(rig)
    u.observed_feed={'decoder_mm':50,'motor_length_mm':50,'motor_steps':617}
    original=u.stop
    triggered=[]
    def stop(slot, op):
        reply=original(slot,op)
        if slot==1 and ':edge:0:stop' in op and not triggered:
            triggered.append(True)
            if change=='identity':
                c.identities['ace0:0']=FilamentIdentity('PETG','#000000',240,60)
            else:
                u.stop_obligations=lambda: (0,)
        return reply
    u.stop=stop
    before=len(u.moves)
    out=stage(c,'probe')
    assert not out.ok and triggered
    assert len(u.moves)==before+1
    assert c.current_trial().probe_credit_remaining==0
    assert c.reservations.all()


def assist_ready(rig, telemetry=True, arrival=True):
    c,p,u=probe_ready(rig)
    u.config.assist_mode='buffer'
    u.requires_buffer_assist=True
    original_assist=u.assist
    original_stop=u.stop
    u.observed_assist={'decoder_mm':10,'motor_length_mm':10,'motor_steps':123}
    def assist(slot,on,op,direction='feed'):
        if on:
            u.telemetry_generation+=1
            now=rig['clock'].now()
            u.telemetry_rows[slot]=dict(unit=u.unit_id,session=u.snapshot().session,identity=[1,2,3],
                generation=u.telemetry_generation,op_id=op,kind='assisting',direction=direction,
                requested_mm=None,start_handle=u.telemetry_generation,start_written_at=now,
                read_requested_at=now,received_at=now,completion=None,valid=True,stale=False,
                fields_valid={'steps':True,'length':True,'decoder':True},classification='indeterminate',
                **u.observed_assist)
        return original_assist(slot,on,op,direction=direction)
    def stop(slot,op):
        record=u.telemetry_rows.get(slot,{})
        if record.get('kind')=='assisting':
            record.update(completion='motion_stopped',read_requested_at=rig['clock'].now(),received_at=rig['clock'].now())
        return original_stop(slot,op)
    u.assist=assist;u.stop=stop
    return c,p,u


def assist_probe(c, **kw):
    return c.measure('measure_probe',trial=1,confirm=True,**kw)


def test_assist_is_default_one_session_deadline_off_credit(rig):
    c,p,u=assist_ready(rig)
    before=len(u.moves)
    out=assist_probe(c,probe_time_s=1)
    assert out.ok,out
    assert len(u.moves)==before
    assert not c.buffer_owners and not u.snapshot().slots[1].moving
    assert c.current_trial().probe_credit_remaining==7
    st=c.qualification_status()['assist_probe']
    assert st['mode']=='assist' and st['observation']['outcome']=='no_inlet_arrival'
    assert st['observation']['stop_requested_after_s']<=1.05
    assert c.qualification_status()['budgets']['b_feed_remaining_mm']==3900


def test_assist_inlet_triggers_immediate_stop_and_positive_arrival(rig):
    c,p,u=assist_ready(rig)
    rig['clock'].schedule(rig['clock'].now()+.2,lambda:p.set_sensor('h0',True))
    out=assist_probe(c,probe_time_s=2)
    assert out.ok,out
    obs=c.current_trial().assist_observation
    assert obs['outcome']=='inlet_arrival' and obs['stop_requested_after_s']<.3
    assert not c.buffer_owners


@pytest.mark.parametrize('seconds',[0,61,float('nan'),float('inf'),True])
def test_bad_assist_time_refuses_without_consuming_trial_budget(rig,seconds):
    c,p,u=assist_ready(rig)
    before=list(u.calls)
    assert not assist_probe(c,probe_time_s=seconds).ok
    assert u.calls==before and c.current_trial().assist_time_used_s==0


def test_feed_explicit_rejects_assist_parameters(rig):
    c,p,u=assist_ready(rig)
    assert not assist_probe(c,mode='feed',probe_time_s=1).ok


@pytest.mark.parametrize('decoder',[0,1,80883])
def test_invalid_or_nonadvancing_assist_no_credit(rig,decoder):
    c,p,u=assist_ready(rig)
    u.observed_assist['decoder_mm']=decoder
    out=assist_probe(c,probe_time_s=1)
    assert not out.ok and c.current_trial().state=='stopped'
    assert c.current_trial().probe_credit_remaining==0 and not c.buffer_owners


def test_assist_abort_and_old_deadline_never_restart_or_affect_later_trial(rig):
    c,p,u=assist_ready(rig)
    rig['clock'].schedule(rig['clock'].now()+.2,lambda:c.request_abort('operator'))
    out=assist_probe(c,probe_time_s=2)
    assert not out.ok and not c.buffer_owners
    calls=list(u.calls)
    rig['clock'].advance(3)
    assert u.calls==calls


def test_assist_stop_failure_retains_ownership_and_reservations(rig):
    from openace.interfaces.types import OpResult
    c,p,u=assist_ready(rig)
    u.stop=lambda slot,op: OpResult(True,op)
    out=assist_probe(c,probe_time_s=1)
    assert not out.ok and c.stop_pending['ace0']
    assert c.buffer_owners and c.reservations.all()


def test_synchronous_inlet_during_assist_submission_is_stopped_without_waiting(rig):
    c,p,u=assist_ready(rig)
    original=u.assist
    def sync_edge(slot,on,op,direction='feed'):
        result=original(slot,on,op,direction)
        if on:
            p.set_sensor('h0',True)
        return result
    u.assist=sync_edge
    before=rig['clock'].now()
    out=assist_probe(c,probe_time_s=2)
    # A +10mm report in zero elapsed time is within the garbage-only envelope (any movement counts),
    # and the synchronous arrival still stops the assist immediately.
    assert out.ok and 'arrival' in out.reason
    assert rig['clock'].now()-before<.1
    assert not c.buffer_owners and not c.scheduler._waiters
    assert c.current_trial().assist_observation['stop_reason']=='inlet_arrival'


def test_assist_missing_ack_never_credits_early_arrival(rig):
    c,p,u=assist_ready(rig)
    original=u.assist
    emit=u._emit
    def no_ack(kind,op,data):
        from openace.interfaces.types import EventKind
        if kind!=EventKind.ASSIST_READY:
            return emit(kind,op,data)
    u._emit=no_ack
    rig['clock'].schedule(rig['clock'].now()+.2,lambda:p.set_sensor('h0',True))
    out=assist_probe(c,probe_time_s=2)
    assert not out.ok and 'acknowledgement unavailable' in out.reason
    assert c.current_trial().probe_credit_remaining==0 and not c.buffer_owners


def test_assist_unseen_present_read_after_stop_is_indeterminate(rig):
    c,p,u=assist_ready(rig)
    old=u.stop
    def stop_without_edge(slot,op):
        result=old(slot,op)
        if slot==1:
            p._sensors['h0']=True
        return result
    u.stop=stop_without_edge
    out=assist_probe(c,probe_time_s=1)
    assert not out.ok and 'inconsistent' in out.reason
    assert c.current_trial().assist_observation['outcome']=='indeterminate'


def test_assist_peer_stop_obligation_during_wait_stops_promptly(rig):
    c,p,u=assist_ready(rig)
    rig['clock'].schedule(rig['clock'].now()+.2,lambda:setattr(u,'stop_obligations',lambda:(0,)))
    start=rig['clock'].now()
    out=assist_probe(c,probe_time_s=2)
    assert not out.ok and rig['clock'].now()-start<.4
    assert c.current_trial().probe_credit_remaining==0 and c.reservations.all()


def test_transient_inlet_edge_during_final_sensor_read_cannot_start_after_stop(rig):
    c,p,u=assist_ready(rig)
    original=c._measure_clear
    injected=[]
    def transient(trial):
        watch=getattr(c,'_measure_assist_watch',None)
        if watch and not injected:
            injected.append(True)
            p.set_sensor('h0',True)
            p.set_sensor('h0',False)
        return original(trial)
    c._measure_clear=transient
    before=[v for v in u.calls if v[0]=='assist']
    out=assist_probe(c,probe_time_s=1)
    assert not out.ok and 'not submitted' in out.reason and injected
    assert [v for v in u.calls if v[0]=='assist']==before
    assert not c.buffer_owners and c.reservations.all()


def test_peer_obligation_after_confirmed_assist_off_cannot_grant_credit(rig):
    c,p,u=assist_ready(rig)
    original=u.stop
    def stop(slot,op):
        reply=original(slot,op)
        if slot==1 and 'buffer-off' in op:
            u.stop_obligations=lambda:(0,)
        return reply
    u.stop=stop
    out=assist_probe(c,probe_time_s=1)
    assert not out.ok and c.current_trial().probe_credit_remaining==0
    assert c.current_trial().state=='stopped' and c.reservations.all()


def test_start_exception_cannot_republish_previous_assist_observation(rig):
    c,p,u=assist_ready(rig)
    c.current_trial().assist_observation={'op_id':'old-probe','outcome':'inlet_arrival','confirmed_off':True}
    def raising(slot,on,op,direction='feed'):
        raise RuntimeError('start exception')
    u.assist=raising
    with pytest.raises(RuntimeError):
        assist_probe(c,probe_time_s=1)
    obs=c.current_trial().assist_observation
    assert obs['op_id']!='old-probe' and obs['op_id'].endswith(':assist:start')
    assert obs['outcome']=='indeterminate' and obs['stop_reason']=='exit'
    assert obs['confirmed_off'] is True and 'start exception' in obs['reason']


@pytest.mark.parametrize('decoder',[0,1,80883,-10])
def test_operator_confirmation_cannot_override_invalid_assist_observation(rig,decoder):
    c,p,u=assist_ready(rig,telemetry=False)
    u.observed_assist['decoder_mm']=decoder
    assert not assist_probe(c,probe_time_s=1).ok
    before=list(u.calls)
    assert not stage(c,'withdraw',mm=1).ok
    assert u.calls==before and c.current_trial().probe_credit_remaining==0


