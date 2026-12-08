"""Synthetic per-move observations, not physical odometry qualification."""
import copy
import time
from types import SimpleNamespace

import pytest

from openace.drivers.ace2 import Ace2Config, ASSIST_BUFFER
from openace.interfaces.types import EventKind, OBS_MEASURED, OBS_REJECTED, OBS_UNMEASURED
from openace.protocol.v2 import Cmd
from openace.drivers.telemetry import TelemetryMixin
from tests.drivers.test_ace2_driver import rig  # noqa: F401


def sample(r):
    return r.driver.slot_report()[0]['telemetry']


@pytest.mark.parametrize('method,direction,sign', [('feed','feed',1), ('retract','rollback',-1)])
def test_real_codec_captures_before_reentrant_next_move(rig, method, direction, sign):
    r = rig(); r.device.insert(0); assert r.open().ok
    seen = []
    def next_move(event):
        if event.kind == EventKind.MOTION_DONE and event.op_id == 'one':
            seen.append(sample(r))
            assert r.driver.feed(0, 3, 2, 'two').ok
    r.driver.subscribe(next_move)
    assert getattr(r.driver, method)(0, 10, 2, 'one').ok
    assert r.run(lambda: len(r.kinds(EventKind.MOTION_DONE)) == 2)
    assert seen[0]['decoder_mm'] == sign * 10
    assert seen[0]['direction'] == direction
    assert seen[0]['classification'] == 'motion_observed'
    assert sample(r)['op_id'] == 'two' and sample(r)['decoder_mm'] == 3
    commands = [cmd for _, cmd in r.device.requests]
    moves = [i for i, cmd in enumerate(commands) if cmd == Cmd.FEED_OR_ROLLBACK]
    assert Cmd.GET_FEED_INFO in commands[moves[0]+1:moves[1]]
    assert Cmd.SET_FEED_CHECK not in commands
    before = len(r.device.requests)
    for _ in range(10):
        r.driver.slot_report()
    assert len(r.device.requests) == before


@pytest.mark.parametrize('values,length,expected', [
    ((129,10,1),10,'indeterminate'), ((129,10,0),10,'insufficient_movement'), ((129,10,2),10,'motion_observed'),
    ((18,1,0),1,'indeterminate'), ((129,10,65535),10,'indeterminate'),
])
def test_independent_encoder_and_motor_values(rig, values, length, expected):
    r=rig(); r.device.insert(0); r.device.slots[0].telemetry_override=values
    assert r.open().ok
    assert r.driver.feed(0,length,2,'p').ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_DONE))
    assert sample(r)['classification']==expected
    assert sample(r)['decoder_mm']==values[2]
    external=sample(r); external['decoder_mm']=999
    assert sample(r)['decoder_mm']==values[2]


def hold_reads(r):
    original=r.session.send
    pending=[]
    def send(method, params, timeout, callback, **kw):
        if method=='get_feed_info':
            pending.append((callback, timeout, kw))
            return SimpleNamespace(ok=True, handle=999)
        return original(method,params,timeout,callback,**kw)
    r.session.send=send
    return pending


def test_pending_capture_blocks_new_start_but_not_safety_stop(rig):
    r=rig(); r.device.insert(0); assert r.open().ok
    pending=hold_reads(r)
    assert r.driver.feed(0,5,2,'p').ok
    assert r.run(lambda: bool(pending))
    assert not r.driver.feed(0,5,2,'new').ok
    assert not r.kinds(EventKind.MOTION_DONE)
    assert 0 < pending[0][1] <= .5
    assert r.driver.stop(0,'s').ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_STOPPED))
    assert r.device.stop_times
    pending[0][0](SimpleNamespace(ok=False, error='late',session=r.session.session))
    assert not r.kinds(EventKind.MOTION_DONE)
    assert sample(r)['classification']=='indeterminate'


def test_timeout_does_not_change_completion_into_motion_fault(rig):
    r=rig(); r.device.insert(0); assert r.open().ok
    # Device drops telemetry only; real transport timer / poll expires it.
    original=r.device.on_bytes
    from tests.emulator.ace_frames import decode_v2_requests
    def without_telemetry(data):
        requests=decode_v2_requests(bytearray(data))
        if requests and requests[0][1]==Cmd.GET_FEED_INFO:
            return []
        return original(data)
    r.device.on_bytes=without_telemetry
    assert r.driver.feed(0,5,2,'p').ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_DONE))
    assert not r.kinds(EventKind.MOTION_FAULT)
    assert sample(r)['classification']=='indeterminate'
    assert 'timeout' in sample(r)['reason']


def test_stop_captures_assist_only_after_confirmation(rig):
    r=rig(config=Ace2Config(assist_mode=ASSIST_BUFFER)); r.device.insert(0); assert r.open().ok
    assert r.driver.assist(0,True,'a',direction='rollback', purpose="unloaded_probe").ok
    assert r.run(lambda:r.kinds(EventKind.ASSIST_READY))
    assert not any(cmd==Cmd.GET_FEED_INFO for _,cmd in r.device.requests)
    assert r.driver.stop(0,'s').ok
    assert r.run(lambda:r.kinds(EventKind.MOTION_STOPPED))
    t=sample(r)
    assert t['kind']=='assisting' and t['direction']=='rollback'
    assert t['classification']=='indeterminate' and t['requested_mm'] is None
    commands=[cmd for _,cmd in r.device.requests]
    assert commands.index(Cmd.GET_FEED_INFO)>max(i for i,c in enumerate(commands) if c==Cmd.STOP_FEED_OR_ROLLBACK)


def _assist_observation(r, purpose):
    ready_before = len(r.kinds(EventKind.ASSIST_READY))
    stopped_before = len(r.kinds(EventKind.MOTION_STOPPED))
    assert r.driver.assist(0, True, "assist-purpose", purpose=purpose).ok
    assert r.run(lambda: len(r.kinds(EventKind.ASSIST_READY)) > ready_before)
    assert r.driver.stop(0, "assist-purpose:stop").ok
    assert r.run(lambda: len(r.kinds(EventKind.MOTION_STOPPED)) > stopped_before)
    return r.kinds(EventKind.MOTION_STOPPED)[-1].data["observation"]


def test_assist_requires_an_explicit_physical_purpose(rig):
    r = rig(config=Ace2Config(assist_mode=ASSIST_BUFFER)); r.device.insert(0); assert r.open().ok
    before = list(r.device.requests)
    refused = r.driver.assist(0, True, "missing-purpose")
    assert not refused.ok and "purpose" in refused.reason
    assert r.device.requests == before


def test_qualified_unloaded_probe_is_measured_but_regulated_assist_is_rejected(rig):
    r = rig(config=Ace2Config(assist_mode=ASSIST_BUFFER)); r.device.insert(0); assert r.open().ok
    unloaded = _assist_observation(r, "unloaded_probe")
    assert unloaded.status == OBS_MEASURED and unloaded.travel_mm is not None
    regulated = _assist_observation(r, "regulated_pull")
    assert regulated.status == OBS_REJECTED and regulated.travel_mm is None
    assert "burst-local" in regulated.reason


def test_unqualified_new_firmware_degrades_probe_counters_to_unmeasured(rig, caplog):
    r = rig(config=Ace2Config(assist_mode=ASSIST_BUFFER)); r.device.FIRMWARE = "V1.1.32-style"
    r.device.insert(0); assert r.open().ok
    assert r.driver.capabilities().measures_travel is True
    assert r.driver.capabilities().assist_probe_travel is False
    status = r.driver.diagnostics()["probe_counters"]
    assert not status["qualified"] and status["firmware"] == "V1.1.32-style"
    assert "requalify" in status["reason"] and "requalify" in caplog.text
    observation = _assist_observation(r, "unloaded_probe")
    assert observation.status == OBS_UNMEASURED and observation.travel_mm is None
    assert "not qualified" in observation.reason
    before = len(r.kinds(EventKind.MOTION_DONE))
    assert r.driver.feed(0, 5, 2, "finite-after-update").ok
    assert r.run(lambda: len(r.kinds(EventKind.MOTION_DONE)) > before)
    finite = r.kinds(EventKind.MOTION_DONE)[-1].data["observation"]
    assert finite.status == OBS_MEASURED and finite.travel_mm is not None


def test_disconnect_discards_pending_capture_and_late_result(rig):
    r=rig(); r.device.insert(0); assert r.open().ok
    pending=hold_reads(r)
    assert r.driver.feed(0,5,2,'p').ok
    assert r.run(lambda:bool(pending))
    old=r.session.session
    r.driver.close(); r.marshal.drain()
    assert sample(r)['stale']
    pending[0][0](SimpleNamespace(ok=False,error='late',session=old))
    assert not r.kinds(EventKind.MOTION_DONE)
    assert not r.driver._captures


@pytest.mark.parametrize('row', [None, {}, {'steps':1,'length':2,'decoder':float('nan')},
                                   {'steps':1,'length':2,'decoder':0,'valid':False}])
def test_invalid_fields_never_classified_as_insufficient(row):
    record={'classification':'indeterminate','valid':False,'requested_mm':10}
    TelemetryMixin._telemetry_values(record,{'feed_info':[row]},0)
    assert record['classification']=='indeterminate' and not record['valid']


def test_normal_completion_then_coordinator_confirmed_stop_preserves_sample(rig):
    r=rig(); r.device.insert(0); assert r.open().ok
    assert r.driver.feed(0,5,2,'p').ok
    assert r.run(lambda:r.kinds(EventKind.MOTION_DONE))
    before=sample(r)
    assert r.driver.stop(0,'p:stop').ok
    assert r.run(lambda:r.kinds(EventKind.MOTION_STOPPED))
    assert sample(r)==before
    assert sample(r)['classification']=='motion_observed'


def test_completed_stop_before_any_move_needs_no_telemetry(rig):
    r=rig(); assert r.open().ok
    assert r.driver.stop(0,'s').ok
    assert r.run(lambda:r.kinds(EventKind.MOTION_STOPPED))
    assert not any(cmd==Cmd.GET_FEED_INFO for _,cmd in r.device.requests)


@pytest.mark.parametrize('assist',[False,True])
def test_synchronous_start_failure_keeps_diagnostics_without_keyerror(rig,assist):
    r=rig(config=Ace2Config(assist_mode=ASSIST_BUFFER)); r.device.insert(0); assert r.open().ok
    original=r.session.send
    def synchronous(method,params,timeout,callback,**kw):
        if method in ('feed_filament','start_feed_assist'):
            callback(SimpleNamespace(ok=False,error='rejected',response=None,session=r.session.session))
            return SimpleNamespace(ok=True,handle=88)
        return original(method,params,timeout,callback,**kw)
    r.session.send=synchronous
    if assist:
        assert r.driver.assist(0,True,'sync', purpose="unloaded_probe").ok
    else:
        assert r.driver.feed(0,5,2,'sync').ok
    assert r.kinds(EventKind.MOTION_FAULT)
    assert sample(r)['classification']=='indeterminate'
    assert sample(r)['attribution_failed']
    assert not r.driver._moves


def test_motor_steps_outlier_is_not_silently_ignored():
    record={'classification':'indeterminate','valid':False,'requested_mm':5,'start_written_at':1}
    TelemetryMixin._telemetry_values(record,{'feed_info':[{'steps':65535,'length':5,'decoder':5}]},0)
    assert record['classification']=='indeterminate'
    assert record['motor_steps']==65535


def test_rejected_read_and_synchronous_completion_leave_no_pending_capture(rig):
    r=rig(); r.device.insert(0); assert r.open().ok
    original=r.session.send
    def refusing(method,params,timeout,callback,**kw):
        if method=='get_feed_info':
            return SimpleNamespace(ok=False,error='queue_full')
        return original(method,params,timeout,callback,**kw)
    r.session.send=refusing
    assert r.driver.feed(0,5,2,'p').ok
    assert r.run(lambda:r.kinds(EventKind.MOTION_DONE))
    assert 'queue_full' in sample(r)['reason']
    assert not r.driver._captures


def test_expired_motion_budget_never_waits_for_telemetry(rig):
    r=rig(); r.device.insert(0); assert r.open().ok
    assert r.driver.feed(0,5,2,'p').ok
    r.driver._complete_motion(EventKind.MOTION_DONE,'p',{'slot':0},r.driver._now()-1)
    assert r.kinds(EventKind.MOTION_DONE)
    assert sample(r)['reason']=='no diagnostic time remains'
    assert not any(cmd==Cmd.GET_FEED_INFO for _,cmd in r.device.requests)


def test_unexpected_motion_during_capture_faults_and_never_publishes_done(rig):
    r=rig(); r.device.insert(0); assert r.open().ok
    pending=hold_reads(r)
    assert r.driver.feed(0,5,2,'p').ok
    assert r.run(lambda:bool(pending))
    r.driver._apply_status({'slots':[{'index':0,'slot_status':'feeding','filament_state':1}]},999)
    assert r.kinds(EventKind.MOTION_FAULT)
    assert not r.kinds(EventKind.MOTION_DONE)
    assert not r.driver.feed(0,5,2,'another').ok


def test_immediate_refusal_is_terminal_diagnostic(rig):
    r=rig(); r.device.insert(0); assert r.open().ok
    r.session.send=lambda *a,**kw:SimpleNamespace(ok=False,error='queue_full')
    assert not r.driver.feed(0,5,2,'rejected').ok
    assert sample(r)['completion']=='not_submitted'
    assert 'queue_full' in sample(r)['reason']


def test_same_label_reentrant_start_does_not_overwrite_new_generation_handle(rig):
    r=rig(); r.device.insert(0); assert r.open().ok
    count=[0]
    def send(method,params,timeout,callback,**kw):
        count[0]+=1
        handle=count[0]
        if handle==1:
            # An explicit unit rejection (a reply with a non-success code): nothing ran, so no stop
            # obligation blocks the re-entrant retry (track 1: NOT_SUBMITTED).
            callback(SimpleNamespace(ok=False,error='',response=SimpleNamespace(ok=False,msg='rejected'),
                                     session=r.session.session))
        return SimpleNamespace(ok=True,handle=handle)
    r.session.send=send
    def retry(event):
        if event.kind==EventKind.MOTION_FAULT and count[0]==1:
            assert r.driver.feed(0,7,2,'same').ok
    r.driver.subscribe(retry)
    assert r.driver.feed(0,5,2,'same').ok
    assert sample(r)['generation']==2
    assert sample(r)['start_handle']==2 and r.driver._last_start[0]==2
    assert sample(r)['requested_mm']==7


def test_live_195mm_motor_1mm_encoder_pattern_is_observation_not_obstruction():
    record = {"classification": "indeterminate", "valid": False,
              "requested_mm": 200, "start_written_at": 1}
    TelemetryMixin._telemetry_values(record, {"feed_info": [
        {"steps": 2414, "length": 195, "decoder": 1}]}, 0)
    assert record["classification"] == "indeterminate"
    assert record["motor_encoder_pattern"] == "motor_advance_with_little_encoder_advance"
    assert record["decoder_mm"] == 1 and record["motor_length_mm"] == 195


def test_gross_counter_outlier_is_not_promoted_to_disagreement_pattern():
    record = {"classification": "indeterminate", "valid": False,
              "requested_mm": 5, "start_written_at": 1}
    TelemetryMixin._telemetry_values(record, {"feed_info": [
        {"steps": 2414, "length": 195, "decoder": 1}]}, 0)
    assert "motor_encoder_pattern" not in record
    # RB-34: no envelope verdict; the torn counts are evidence and are not credited (combine_counts)
    assert record["valid"] and record["classification"] == "indeterminate"
    assert record["envelope_exceeded"] == ["motor_length", "motor_steps"]
