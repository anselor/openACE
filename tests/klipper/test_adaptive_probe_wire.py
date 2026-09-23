"""Production adaptive helpers through the ACE2 codec/driver/PTY, synthetic device physics.

Explicit telemetry overrides are independent synthetic observations, not evidence that
hardware follows a requested distance. Only openACE's wire/ownership/correlation is tested.
"""
import time

from openace.interfaces.types import Event, EventKind, OpResult
from openace.model.topology import Destination
from openace.protocol import v2
from tests.klipper.test_runtime_reactor import runtime_rig  # noqa: F401


def ready(runtime_rig, arrival):
    r=runtime_rig()
    c=r['coordinator'];driver=r['driver'];device=r['device'];clock=c.clock
    # This older fixture used wall-clock transport with virtual reactor deadlines. Production
    # UnitRuntime supplies the SAME monotonic function to both; reproduce that here locally.
    driver._now=clock.now
    r['session']._now=clock.now
    c._begin_op('wire-select','h0')
    c.reservations.acquire(['head:h0','printer:motion','unit:ace0'],'wire-select')
    r['printer']._active='h0'
    r['printer'].at_park_result=(True,'')
    r['printer'].set_sensor('h0',False)
    device.slots[0].telemetry_override=(123,10,10)
    # Model a qualified inlet edge during the finite probe move.
    original=type(device)._start_move
    starts=[]
    def start(fields):
        starts.append(time.monotonic())
        return original(device,fields)
    device._start_move=start
    def arrival_edge(event):
        if arrival and event.kind==EventKind.MOTION_DONE and ':adaptive:' in event.op_id:
            r['printer'].set_sensor('h0',True)
    driver.subscribe(arrival_edge)
    r['starts']=starts
    return r,Destination('h0','ace0',0)


def test_real_wire_finite_probe_arrival_captures_correlated_telemetry(runtime_rig):
    r,d=ready(runtime_rig,arrival=True)
    c=r['coordinator'];dev=r['device']
    c.config.adaptive_probe_mode='feed'   # these two exercise the 50 mm checked-chunk probe explicitly
    out=c._adaptive_probe(d,'wire-select',0,time_s=1)
    assert not out['reason'],out
    assert out['arrived'] and out['travel_mm']==10
    assert dev.moves and all(move[2]==v2.FEED_MODE_FEED for move in dev.moves)
    assert dev.stop_times and dev.stop_times[0]-r['starts'][0]<.5
    # Immediate stop plus guarded follow-up, never acknowledgement-only confirmation.
    assert len(dev.stop_times)>=2
    commands=[cmd for _seq,cmd in dev.requests]
    assert v2.Cmd.GET_FEED_INFO in commands and v2.Cmd.STOP_FEED_OR_ROLLBACK in commands
    record=out['telemetry']
    assert record['op_id'].startswith(out['sub']+':edge:') and record['kind']=='feeding'
    assert record['session']==r['session'].session and record['valid']
    assert record['start_written_at']<=record['read_requested_at']<=record['received_at']
    assert not c.buffer_owners and not c.stop_pending.get('ace0')
    assert r['driver'].snapshot().slots[0].known_idle
    assert c.reservations.holder('unit:ace0')=='wire-select'


def test_real_wire_healthy_finite_probe_then_observed_backoff_has_no_owner_leak(runtime_rig):
    r,d=ready(runtime_rig,arrival=False)
    c=r['coordinator'];dev=r['device']
    c.config.adaptive_probe_mode='feed'   # these two exercise the 50 mm checked-chunk probe explicitly
    dev.slots[0].telemetry_override=(617,50,50)
    out=c._adaptive_probe(d,'wire-select',0,time_s=2)
    assert not out['reason'],out
    assert not out['arrived'] and not out['contact'] and out['travel_mm']==50
    assert not c.buffer_owners
    dev.slots[0].telemetry_override=(61,5,-5)
    backoff=c._adaptive_backoff(d,'wire-select',1,5)
    assert not backoff['reason'] and backoff['actual_mm']==5,backoff
    assert [m[2] for m in dev.moves]==[v2.FEED_MODE_FEED,v2.FEED_MODE_ROLLBACK]
    assert backoff['telemetry']['op_id']==backoff['sub']
    assert backoff['telemetry']['direction']=='rollback'
    assert sum(cmd==v2.Cmd.GET_FEED_INFO for _seq,cmd in dev.requests)>=2
    assert not c.buffer_owners and not c.stop_pending.get('ace0')


def test_assist_probe_deadline_stops_once_and_reports_observed_contact(runtime_rig):
    """The previously uncovered assist path owns its deadline, urgent stop and correlated telemetry."""
    r,d=ready(runtime_rig,arrival=False)
    c,dev=r['coordinator'],r['device']
    dev.slots[0].telemetry_override=(12,1,1)
    out=c._adaptive_assist_probe(d,'wire-select',1,time_s=.4)
    assert not out['reason'],out
    assert not out['arrived'] and out['contact'] and out['travel_mm']==1
    assert out['telemetry']['kind']=='assisting' and out['telemetry']['direction']=='feed'
    assert dev.moves[-1][2]==v2.FEED_MODE_ASSIST and dev.stop_times
    assert not c.buffer_owners and not c.stop_pending.get('ace0')


def test_assist_probe_inlet_event_stops_before_deadline_and_records_arrival(runtime_rig):
    r,d=ready(runtime_rig,arrival=False)
    c,dev,printer,reactor=r['coordinator'],r['device'],r['printer'],r['reactor']
    dev.slots[0].telemetry_override=(123,10,10)
    reactor.register_timer(lambda eventtime: (printer.set_sensor('h0',True),reactor.NEVER)[1],
                           reactor.monotonic()+.15)
    out=c._adaptive_assist_probe(d,'wire-select',2,time_s=1)
    assert not out['reason'],out
    assert out['arrived'] and not out['contact'] and out['travel_mm']==10
    assert dev.stop_times and dev.stop_times[0]-r['starts'][0]<1


def test_assist_probe_unit_fault_event_is_attributed_and_requests_urgent_stop(runtime_rig,monkeypatch):
    r,d=ready(runtime_rig,arrival=False)
    c,unit=r['coordinator'],r['driver']
    calls=[]
    monkeypatch.setattr(unit,'cancel_pending',lambda op:calls.append(('cancel',op)))
    monkeypatch.setattr(unit,'stop',lambda slot,op:(calls.append(('stop',slot,op)) or OpResult(True,op)))
    watch=dict(active=True,stopped=False,arrived=False,failure='',unit=unit,d=d,
               owner={'edge_stop':False},op='wire-select',sub='wire-select:adaptive:3:probe:start',
               printer_session=1,printer_seq=0,session=unit.snapshot().session)
    c._adaptive_watch=watch
    event=Event(EventKind.MOTION_FAULT,'ace0',watch['session'],unit.snapshot().seq+1,
                watch['sub'],{'reason':'simulated assist failure'})
    c._adaptive_event(event,unit)
    assert watch['failure']=='simulated assist failure' and watch['stopped']
    assert watch['owner']['edge_stop'] is True
    assert calls==[('cancel','wire-select'),('stop',0,watch['sub']+':urgent-stop')]


def test_completed_backoff_retries_guarded_stop_after_delayed_first_idle_sample(runtime_rig):
    r,d=ready(runtime_rig,arrival=False)
    c,driver,dev=r['coordinator'],r['driver'],r['device']
    c.config.stop_confirm_s=.6
    dev.slots[0].telemetry_override=(246,20,-20)
    original=driver._stop_sample
    first=[None]
    def delayed(slot,stop,entry,poll_id):
        if first[0] is None:
            first[0]=stop.stop_op
        if stop.stop_op==first[0]:
            return False  # first window has no usable idle sample; retry sees fresh normal samples
        return original(slot,stop,entry,poll_id)
    driver._stop_sample=delayed
    out=c._adaptive_backoff(d,'wire-select',3,20)
    assert not out['reason'] and out['actual_mm']==20,out
    assert len(dev.moves)==1  # retry is STOP only (it now lives in the shared confirmed stop)
    diag=driver.stop_delivery_diagnostics(0,out['sub']+':stop:retry')
    assert diag['state']=='confirmed by guarded idle observations' and diag['idle_samples']>=2
    assert out['telemetry']['received_at']<=diag['created_at']
    assert not c.stop_pending.get('ace0') and not driver.stop_obligations()


def test_missing_idle_samples_in_both_windows_fails_without_repeating_backoff(runtime_rig):
    r,d=ready(runtime_rig,arrival=False)
    c,driver,dev=r['coordinator'],r['driver'],r['device']
    c.config.stop_confirm_s=.6
    dev.slots[0].telemetry_override=(246,20,-18)
    driver._stop_sample=lambda *args:False
    out=c._adaptive_backoff(d,'wire-select',3,20)
    assert out['reason']=='backoff stop unconfirmed'
    assert out['stop_attempts']==2 and len(dev.moves)==1
    assert c.stop_pending['ace0'] and driver.stop_obligations()


def test_operator_retract_command_runs_real_ace_with_present_inlet(runtime_rig,tmp_path):
    from types import SimpleNamespace
    from tests.klipper.test_temp_wrapper import boot_with_heaters
    r,d=ready(runtime_rig,arrival=False)
    c=r['coordinator']
    c.reservations.release('wire-select');c._end_op('wire-select')
    r['printer'].set_sensor('h0',True)
    r['device'].slots[0].telemetry_override=(617,50,-50)
    printer,host,gcode,heaters=boot_with_heaters(tmp_path)
    host.coordinator=c
    host.routing=SimpleNamespace(refresh=lambda:None)
    before=list(r['printer'].calls)
    gcode.run('OPENACE_ACE_RETRACT UNIT=ace0 SLOT=0 MM=50 CONFIRM=1')
    assert r['printer'].calls==before
    assert r['device'].moves[-1][2]==v2.FEED_MODE_ROLLBACK
    assert c.loaded.get('h0').state=='unknown'
    assert host.operation is None and not c.reservations.all()


def test_operator_retract_unconfirmed_stop_keeps_only_unit_reservation(runtime_rig):
    r,d=ready(runtime_rig,arrival=False)
    c,driver=r['coordinator'],r['driver']
    c.reservations.release('wire-select');c._end_op('wire-select')
    c.config.stop_confirm_s=.3
    r['device'].slots[0].telemetry_override=(246,20,-18)
    driver._stop_sample=lambda *args:False
    out=c.ace_retract('ace0',0,20,confirm=True)
    assert not out['ok'] and c.stop_pending['ace0']
    assert c.reservations.all()
    assert all(key.startswith('unit:ace0') for key in c.reservations.all())


def test_real_wire_900_partial_425_catches_475_with_distinct_captures(runtime_rig):
    r,d=ready(runtime_rig,arrival=False)
    c,dev=r['coordinator'],r['device']
    original=dev._start_move
    readings=iter([(11114,900,-425),(5865,475,-475)])
    def start(fields):
        dev.slots[0].telemetry_override=next(readings)
        return original(fields)
    dev._start_move=start
    out=c._adaptive_backoff(d,'wire-select',0,900,rollback=True)
    assert not out['reason'] and out['actual_mm']==900,out
    assert [m[1] for m in dev.moves]==[900,475]
    observations=[a['telemetry'] for a in out['attempts']]
    assert [r['decoder_mm'] for r in observations]==[-425,-475]
    assert len({r['op_id'] for r in observations})==2
    assert observations[0]['generation']<observations[1]['generation']
    assert all(r['valid'] and not r['stale'] for r in observations)
    assert not c.stop_pending.get('ace0')
