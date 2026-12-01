from tests.coordinator.rig_helpers import pairs_unload
from openace.interfaces.types import ASSIST_BUFFER, AssistCaps
"""Adaptive decisions are integrated into real select/capture/load, not a separate trial."""
from types import SimpleNamespace
from openace.model.loaded import HeadLoad, Evidence
from tests.coordinator.rig_helpers import observed_unit


def setup(rig):
    c,u,p = rig['coord'],rig['unit'],rig['printer']
    observed_unit(u,rig['clock'])
    u.observed_reverse=dict(decoder_mm=-5,motor_length_mm=5,motor_steps=60)
    u.observed_feed=dict(decoder_mm=5,motor_length_mm=5,motor_steps=60)
    u.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True, rollback=True))
    # An ACE 2 pays filament out for the tip-shape pulls (rollback assist); the reverse after the
    # tip shape keeps the paired steps these fixtures model.
    pairs_unload(c)
    calls,probes = [],[]
    def probe(d,op,serial,time_s,frozen,**kw):
        calls.append(('probe',d.slot))
        arrived,travel = probes.pop(0)
        p.set_sensor('h0',arrived)
        return {'reason':'','arrived':arrived,'travel_mm':travel,
                'contact':not arrived and travel==0}
    def backoff(d,op,serial,mm,frozen,require_clear=True, **kwargs):
        assert not require_clear or p._sensors['h0'] is False
        calls.append(('back',d.slot,mm))
        p.set_sensor('h0',False)
        return {'reason':'','actual_mm':mm}
    c._adaptive_probe=probe
    c._adaptive_backoff=backoff
    return c,u,p,calls,probes


def saved_path_observations(unit):
    """Explicit plausible observations for the 5/50/25 mm recipe commands below."""
    retract=unit.retract
    samples={5: (5,-5),50: (50,-50),25: (25,-25),175: (175,-175)}   # hub clearance is one command
    def issue(slot,mm,timeout,op):
        motor,decoder=samples[mm]
        unit.observed_reverse=dict(motor_length_mm=motor,decoder_mm=decoder,motor_steps=12)
        return retract(slot,mm,timeout,op)
    unit.retract=issue


def test_persisted_loaded_corroborated_by_the_inlet_is_unloaded_through_the_recipe(rig):
    """Operator (2026-09-20): a restart must not turn into a refusal. A remembered load with the
    inlet present is exactly what OPENACE_RECOVER would verify, so the swap verifies it itself and
    runs the normal unload; nothing pulls against an unknown occupant."""
    c,u,p,calls,probes=setup(rig)
    from openace.model.topology import Destination
    d=Destination('h0','ace0',0)
    c.loaded.set('h0',HeadLoad.loaded(d,c.identities['ace0:0'],Evidence.PERSISTED))
    p.set_sensor('h0',True)
    p.retracts.clear()
    probes[:]=[(True,10)]*3
    out=c.select_tool(1)
    load=c.loaded.get('h0')
    # the record was verified before anything moved; whatever happened next went through the
    # unload recipe (extruder retracts), never a discovery pre-clear
    assert load.verified or load.state!='loaded'
    assert not any(call[0]=='back' and call[2]==50 for call in calls)


def test_unknown_clear_discovers_then_real_capture_and_finish_load(rig):
    c,u,p,calls,probes=setup(rig)
    c.loaded.mark_unknown('h0')
    p.set_sensor('h0',False)
    probes[:]=[(False,0),(True,5),(True,10)]
    out=c.select_tool(1)
    assert out.ok,out
    assert calls==[('back',0,50),('back',1,50)]+[('probe',1),('back',1,80),
                   ('probe',0)] + [('back',0,900)] + [('probe',1)]
    assert c.loaded.get('h0').verified and c.loaded.get('h0').destination.slot==1
    assert any(x[0]=='feed' and x[1]==1 for x in u.moves)  # real capture
    assert c.buffer_owners['h0']['slot']==1


def test_known_swap_without_clearance_learns_only_after_real_finish(rig):
    """RB-25: with no distances known for the departing slot, its normal rollback (retract_mm) runs
    INSIDE the unload, in measured steps, before the incoming one is probed; the learning path's
    corrections are unchanged. Only the slot's own distances are learned, after the commit; the old
    per-head clearance is no longer written."""
    c,u,p,calls,probes=setup(rig)
    probes[:]=[(True,10)]
    assert c.select_tool(0).ok
    c.config.path_clear_mm.pop('ace0:0')
    u.observed_reverse=None                     # each reverse measures what was commanded
    probes[:]=[(False,0),(True,10)]
    calls.clear()
    saves,learned=[],[]
    c.config.save_learned_path=lambda *args: saves.append(args)
    def save(d,fingerprint,hub,head):
        assert c.loaded.get('h0').state=='loaded'
        assert c.loaded.get('h0').destination.slot==1
        learned.append((d.slot,hub,head))
    c.config.read_slot_distances=lambda d,fingerprint:(None,None)
    c.config.save_slot_distances=save
    out=c.select_tool(1)
    assert out.ok,out
    recipe=c._selection_unload_recipe
    assert recipe['rb25']['plan']=='fallback' and recipe['path_clear_mm']==900
    assert [m[2] for m in u.moves if m[0]=='retract' and m[1]==0 and ':path:' in m[3]]==[300,300,300]
    assert calls==[('probe',1),('back',1,80),('back',0,100),('probe',1)]
    assert saves==[]
    assert learned==[]                          # B fed from rest 10 mm: below any plausible route


def test_arrival_does_not_persist_if_finish_load_fails(rig):
    c,u,p,calls,probes=setup(rig)
    probes[:]=[(True,10)]
    assert c.select_tool(0).ok
    c.config.path_clear_mm.pop('ace0:0')
    u.observed_reverse=None
    probes[:]=[(False,0),(True,10)]
    saves=[]
    c.config.save_learned_path=lambda *args:saves.append(args)
    c.config.read_slot_distances=lambda d,fingerprint:(None,None)
    c.config.save_slot_distances=lambda *args:saves.append(args)
    p.fail_next('finish_load')
    out=c.select_tool(1)
    assert not out.ok and out.stage=='finish_load'
    assert not saves
    assert c.loaded.get('h0').state=='unknown'


def test_configured_distance_swap_uses_recipe_without_normal_long_rollback(rig):
    c,u,p,calls,probes=setup(rig)
    probes[:]=[(True,10)]
    assert c.select_tool(0).ok
    saved_path_observations(u)
    calls.clear()
    probes[:]=[(True,10)]
    out=c.select_tool(1)
    assert out.ok,out
    assert c._selection_unload_recipe['path_clear_mm']==50
    assert c._selection_unload_recipe['clearance_known']
    assert c._selection_unload_recipe['clearance_observed_mm']>0
    assert calls==[('probe',1)]
    assert c.adaptive_status['path']=='saved_clearance'


def test_saved_distance_load_stall_backs_target_off_but_does_not_relearn(rig):
    c,u,p,calls,probes=setup(rig)
    probes[:]=[(True,10)]
    assert c.select_tool(0).ok
    saved_path_observations(u)
    calls.clear()
    probes[:]=[(False,0)]*5                      # one stall per attempt: 1 + load_retries (4)
    out=c.select_tool(1)
    assert not out.ok and 'saved hub clearance and 4 longer retracts' in out.reason
    # each attempt: probe, pull the target back to the start, then (before a retry) the occupant 100 mm more
    assert [x for x in calls if x[0] in ('probe','back')][:3]==[('probe',1),('back',1,80),('back',0,100)]
    assert sum(1 for x in calls if x==('probe',1))==5
    assert c.loaded.get('h0').state=='unknown'
    assert c.paused and c.paused['stage']=='feed' and c.paused['tool']==1
    assert c.adaptive_status['state']=='failed'


def test_hub_geometry_options_drive_the_pre_clear_and_the_retreat(rig):
    """Separation batch C (2026-09-21): the identifying pre-clear per source is `preclear_mm` and a
    contact retreat is max(preclear, advanced) + `hub_spring_mm`; the former literals 50 and 30 are
    the defaults (pinned by the tests above), not the only values."""
    c,u,p,calls,probes=setup(rig)
    c.config.preclear_mm=70
    c.config.hub_spring_mm=40
    c.loaded.mark_unknown('h0')
    p.set_sensor('h0',False)
    probes[:]=[(False,0),(True,5),(True,10)]
    out=c.select_tool(1)
    assert out.ok,out
    assert calls[:2]==[('back',0,70),('back',1,70)]
    assert ('back',1,110) in calls                       # contact after a 0 mm probe: max(70, 0) + 40


def test_the_print_start_check_accepts_a_hub_head_without_a_configured_path_clear(rig):
    """Live 2026-09-27: the pre-print check built the departing unload WITHOUT the hub flag, demanded a
    configured per-slot path_clear_mm, and refused a print whose swaps work (they unload with the
    head's learned clearance)."""
    from openace.model.topology import Destination
    c,u,p,calls,probes=setup(rig)
    probes[:]=[(True,10)]
    assert c.select_tool(0).ok
    assert c._adaptive_sources(Destination('h0','ace0',0))       # h0 is fed through a hub
    c.config.path_clear_mm.pop('ace0:0', None)                   # nothing configured per slot
    problems=c.preflight_destination(Destination('h0','ace0',1), 210)
    assert not any('path_clear_mm must be measured' in x for x in problems), problems


def test_unknown_head_with_present_inlet_pauses_for_attribution_before_anything_moves(rig):
    """Operator decision D3 ("pause for now"): hub sources do not license identifying the head's
    filament by retracting candidates. The selection pauses before park, naming the head and the
    operator's options, and the record stays unknown."""
    c,u,p,calls,probes=setup(rig)
    c.loaded.mark_unknown('h0',interrupted=True)
    p.set_sensor('h0',True)
    p.calls.clear()
    out=c.select_tool(1)
    assert not out.ok and out.stage=='attribution',out
    # Operator decision 2026-10-04: a head emptied by hand is settled by a plain RECOVER (sensor clear).
    assert all(x in out.reason for x in ('head h0','CONFIRM=1','FORGET=1','by hand and run OPENACE_RECOVER HEAD=h0;')),out
    assert calls==[]
    assert not [name for name,_,_ in p.calls if name in ('park','tip_heat','tip_segment','extrude','finish_load')],p.calls
    assert c.paused and c.paused['stage']=='attribution' and c.paused['tool']==1
    assert c.loaded.get('h0').state=='unknown'
    assert c.adaptive_status['state']=='unattributed'
