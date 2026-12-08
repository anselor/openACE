"""Production adaptive helpers through the ACE2 codec/driver/PTY, synthetic device physics.

Explicit telemetry overrides are independent synthetic observations, not evidence that
hardware follows a requested distance. Only openACE's wire/ownership/correlation is tested.
"""
import time

import pytest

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
    c.operation_manager.ensure('wire-select','h0')
    c.operation_manager.reservations.acquire(['head:h0','printer:motion','unit:ace0'],'wire-select')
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
    out=c._adaptive_probe(d,'wire-select',0,time_s=4)   # one request on the wire at a time: an unanswered follow-up stop costs a wire wait
    assert not out['reason'],out
    assert out['arrived'] and out['travel_mm']==10
    assert dev.moves and all(move[2]==v2.FEED_MODE_FEED for move in dev.moves)
    assert dev.stop_times and dev.stop_times[0]-r['starts'][0]<.5
    # Immediate stop plus guarded follow-up, never acknowledgement-only confirmation.
    assert len(dev.stop_times)>=2
    commands=[cmd for _seq,cmd in dev.requests]
    assert v2.Cmd.GET_FEED_INFO in commands and v2.Cmd.STOP_FEED_OR_ROLLBACK in commands
    record=out['telemetry']
    # The driver vouches for attribution and write/read ordering (tests/drivers/test_ace2_contract.py).
    assert record['op_id'].startswith(out['sub']+':edge:') and record['detail']['kind']=='feeding'
    assert record['session']==r['session'].session and record['status']=='measured'
    assert not c.buffer_owners and not c.stop_pending.get('ace0')
    assert r['driver'].snapshot().slots[0].known_idle
    assert c.operation_manager.reservations.holder('unit:ace0')=='wire-select'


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
    assert backoff['telemetry']['detail']['direction']=='rollback'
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
    assert out['telemetry']['detail']['kind']=='assisting' and out['telemetry']['detail']['direction']=='feed'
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
    owner=c.buffer_owners.create(owner_id='buffer-wire',head=d.head,unit=d.unit,slot=d.slot,
               session=unit.snapshot().session,state='enabled',reason='',destination=d,
               abort_scope='wire-select')
    watch=dict(active=True,stopped=False,arrived=False,failure='',unit=unit,d=d,
               owner=owner,op='wire-select',sub=owner.owner_id+':start',
               printer_session=1,printer_seq=0,session=unit.snapshot().session)
    c._adaptive_watch=watch
    event=Event(EventKind.MOTION_FAULT,'ace0',watch['session'],unit.snapshot().seq+1,
                watch['sub'],{'reason':'simulated assist failure'})
    c._adaptive_event(event,unit)
    assert watch['failure']=='simulated assist failure' and watch['stopped']
    assert watch['owner'].edge_stop_issued is True
    assert calls==[('cancel',owner.owner_id),('stop',0,watch['sub']+':urgent-stop')]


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
    diag=driver.stop_status(0,out['sub']+':stop:retry').detail
    assert diag['state']=='confirmed by guarded idle observations' and diag['idle_samples']>=2
    assert out['telemetry']['status']=='measured' and out['telemetry']['op_id']==out['sub']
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
    c.operation_manager.reservations.release('wire-select');c.operation_manager.resolve('wire-select')
    r['printer'].set_sensor('h0',True)
    r['device'].slots[0].telemetry_override=(617,50,-50)
    printer,host,gcode,heaters=boot_with_heaters(tmp_path)
    host.coordinator=c
    host.routing=SimpleNamespace(refresh=lambda:None)
    before=list(r['printer'].calls)
    gcode.run('OPENACE_UNIT_RETRACT UNIT=ace0 SLOT=0 MM=50 CONFIRM=1')
    assert r['printer'].calls==before
    assert r['device'].moves[-1][2]==v2.FEED_MODE_ROLLBACK
    # RB-28 (R-f): the moved slot is not the head's recorded source, so the occupant's record stands
    # and the moved slot is out of rest for its next use to localize.
    from openace.model.topology import Destination
    assert c.loaded.get('h0').moving or c.loaded.parked(Destination('h0','ace0',0)) is not None
    assert host.operation is None and not c.operation_manager.reservations.all()


def _rb32_retract(runtime_rig,tmp_path,mm,telemetry):
    from types import SimpleNamespace
    from tests.klipper.test_temp_wrapper import boot_with_heaters
    r,d=ready(runtime_rig,arrival=False)
    c=r['coordinator']
    c.operation_manager.reservations.release('wire-select');c.operation_manager.resolve('wire-select')
    r['device'].slots[0].telemetry_override=telemetry
    printer,host,gcode,heaters=boot_with_heaters(tmp_path)
    host.coordinator=c
    host.routing=SimpleNamespace(refresh=lambda:None)
    return r,host,gcode,'OPENACE_UNIT_RETRACT UNIT=ace0 SLOT=0 MM=%d CONFIRM=1' % mm


def test_rb32_retract_command_answers_a_short_pull_back_without_error(runtime_rig,tmp_path):
    """RB-32 (hardware 2026-12-07): 289 of 300 mm answered with a G-code error. It now answers with the
    evidence only: commanded and observed, no 'stopped early' verdict (reverse counts under-read)."""
    r,host,gcode,cmd=_rb32_retract(runtime_rig,tmp_path,300,(3569,300,-289))
    gcode.run(cmd)
    said=gcode.responses[-1]
    # RB-34 (L3): both counts, and which one is credited
    assert said==('openace: A1 pull-back commanded 300 mm, observed 289 mm; stop confirmed '
                  '(encoder 289 mm, motor 300 mm; the smaller is credited)'), said
    assert host.operation is None and not r['coordinator'].operation_manager.reservations.all()


def test_rb32_retract_command_full_length_answers_the_same_way(runtime_rig,tmp_path):
    r,host,gcode,cmd=_rb32_retract(runtime_rig,tmp_path,50,(617,50,-50))
    gcode.run(cmd)
    said=gcode.responses[-1]
    assert said=='openace: A1 pull-back commanded 50 mm, observed 50 mm; stop confirmed (encoder 50 mm, motor 50 mm)', said


@pytest.mark.parametrize('mm,telemetry', [(50,(617,50,0)),(300,(3704,300,-3))])
def test_rb32_retract_command_without_progress_still_errors_in_labels(runtime_rig,tmp_path,mm,telemetry):
    # (a) 0 of 50 and 3 of 300 (under min(5 mm, 10 %)) are no progress: still an error, in labels.
    from tests.klipper.test_temp_wrapper import FakeCommandError
    r,host,gcode,cmd=_rb32_retract(runtime_rig,tmp_path,mm,telemetry)
    with pytest.raises(FakeCommandError) as err:
        gcode.run(cmd)
    text=str(err.value)
    assert 'A1 pull-back: no progress: observed %d of commanded %d mm' % (abs(telemetry[2]),mm) in text, text
    assert 'ace0' not in text, text


def test_operator_retract_unconfirmed_stop_keeps_only_unit_reservation(runtime_rig):
    r,d=ready(runtime_rig,arrival=False)
    c,driver=r['coordinator'],r['driver']
    c.operation_manager.reservations.release('wire-select');c.operation_manager.resolve('wire-select')
    c.config.stop_confirm_s=.3
    r['device'].slots[0].telemetry_override=(246,20,-18)
    driver._stop_sample=lambda *args:False
    out=c.ace_retract('ace0',0,20,confirm=True)
    assert not out['ok'] and c.stop_pending['ace0']
    assert c.operation_manager.reservations.all()
    assert all(key.startswith('unit:ace0') for key in c.operation_manager.reservations.all())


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
    assert [r['travel_mm'] for r in observations]==[-425,-475]
    assert len({r['op_id'] for r in observations})==2
    assert observations[0]['detail']['generation']<observations[1]['detail']['generation']
    assert all(r['status']=='measured' for r in observations)
    assert not c.stop_pending.get('ace0')


def test_assist_probe_trusts_the_fresh_reading_when_the_tip_relaxes_off_the_switch(runtime_rig):
    """Live 2026-09-28 (print gate, 31%): the assist carried the tip to the inlet switch point, the
    edge fired, and after the stop the tip relaxed off it, so the fresh post-stop reading was clear.
    That disagreement used to fail the probe and pause the print. The fresh reading is the authority:
    not arrived yet, no failure, and the load loop probes again within its budgets."""
    r,d=ready(runtime_rig,arrival=False)
    c,dev,driver=r['coordinator'],r['device'],r['driver']
    def flicker(event):
        if event.kind==EventKind.ASSIST_READY:
            r['printer'].set_sensor('h0',True)       # the edge fires while assist pushes
        elif event.kind==EventKind.MOTION_STOPPED:
            r['printer'].set_sensor('h0',False)      # and the tip relaxes off it after the stop
    driver.subscribe(flicker)
    out=c._adaptive_assist_probe(d,'wire-select',1,time_s=2)
    assert not out['reason'],out
    assert not out['arrived'] and out['inlet_disagreement']=={'event':True,'reading':False}
    assert out['travel_mm']==10 and not out['contact']
    assert not c.buffer_owners and not c.stop_pending.get('ace0')


def test_operator_feed_command_is_tracked_waited_for_and_measured(runtime_rig,tmp_path):
    """Hardware 2026-12-07 (H0): OPENACE_UNIT_FEED answered 'unit accepted a 300 mm feed', then the stop engine
    stopped it as unexpected motion under the slot's previous op id. It is now one tracked move, waited for,
    reported as commanded and observed."""
    from types import SimpleNamespace
    from tests.klipper.test_temp_wrapper import boot_with_heaters
    r,d=ready(runtime_rig,arrival=False)
    c=r['coordinator']
    c.operation_manager.reservations.release('wire-select');c.operation_manager.resolve('wire-select')
    r['device'].slots[0].telemetry_override=(617,50,50)
    printer,host,gcode,heaters=boot_with_heaters(tmp_path)
    host.coordinator=c
    host.routing=SimpleNamespace(refresh=lambda:None)
    host.units={}
    gcode.run('OPENACE_UNIT_FEED UNIT=ace0 SLOT=0 MM=50 CONFIRM=1')
    assert r['device'].moves[-1][2]==v2.FEED_MODE_FEED
    said=gcode.responses[-1]
    assert 'commanded 50 mm, observed 50 mm' in said and 'stopped early' not in said, said
    assert not r['driver']._unexpected_motion
    assert host.operation is None and not c.operation_manager.reservations.all()


def test_operator_feed_command_says_when_the_feed_stopped_early(runtime_rig,tmp_path):
    from types import SimpleNamespace
    from tests.klipper.test_temp_wrapper import boot_with_heaters
    r,d=ready(runtime_rig,arrival=False)
    c=r['coordinator']
    c.operation_manager.reservations.release('wire-select');c.operation_manager.resolve('wire-select')
    r['device'].slots[0].telemetry_override=(330,27,27)
    printer,host,gcode,heaters=boot_with_heaters(tmp_path)
    host.coordinator=c
    host.routing=SimpleNamespace(refresh=lambda:None)
    host.units={}
    gcode.run('OPENACE_UNIT_FEED UNIT=ace0 SLOT=0 MM=300 CONFIRM=1')
    said=gcode.responses[-1]
    assert 'commanded 300 mm, observed 27 mm' in said and 'stopped early' in said, said
