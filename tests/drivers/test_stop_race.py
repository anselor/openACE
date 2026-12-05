"""Synthetic firmware scheduling races on real PTY/codec; not hardware qualification."""
import time

import pytest

from openace.drivers.ace2 import ASSIST_BUFFER, Ace2Config
from openace.interfaces.types import EventKind
from openace.protocol.v2 import Cmd, FEED_MODE_ROLLBACK_ASSIST
from tests.drivers.test_ace2_driver import rig  # noqa: F401


@pytest.mark.parametrize('race', ['dequeue_delay_s', 'setup_delay_s'])
def test_early_stop_is_immediate_but_waits_for_guarded_followup(rig, race):
    r = rig(config=Ace2Config(assist_mode=ASSIST_BUFFER))
    r.device.insert(0)
    setattr(r.device, race, .20)
    assert r.open().ok
    assert r.driver.assist(0, True, 'trial:start', direction='rollback', purpose="regulated_pull").ok
    assert r.run(lambda: r.kinds(EventKind.ASSIST_READY), poll_every=.01)
    started = r.session.delivery_time(r.driver._last_start[0])
    assert started is not None
    assert r.driver.stop(0, 'trial:stop').ok
    assert r.run(lambda: bool(r.device.stop_times), poll_every=.01)
    # The safety action was not held until the guard expired.
    assert r.device.stop_times[0] - started < .25
    assert not r.kinds(EventKind.MOTION_STOPPED)
    assert r.run(lambda: bool(r.kinds(EventKind.MOTION_STOPPED)), poll_every=.025)
    assert len(r.device.stop_times) == 2
    assert r.device.stop_times[1] - started >= .30
    assert r.driver.motion_diagnostics()['0']['stop']['idle_samples'] >= 2
    assert not r.device.slots[0].assist


def test_missing_write_time_cannot_confirm_even_idle_and_acknowledged(rig):
    # Missing write evidence, not PTY startup scheduling, is what this test exercises. Normal
    # request deadlines let discovery/ACKs complete before we expire the driver's own stop bound.
    r = rig(config=Ace2Config(assist_mode=ASSIST_BUFFER))
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.assist(0, True, 'trial:start', purpose="regulated_pull").ok
    assert r.run(lambda: r.kinds(EventKind.ASSIST_READY))
    r.session.delivery_time = lambda h: None
    assert r.driver.stop(0, 'trial:stop').ok
    assert r.run(lambda: 'unavailable' in r.driver.motion_diagnostics()['0']['stop']['state'])
    stop = r.driver._stops[0]
    assert stop.stop_barrier >= 0  # ACK is present; only the start's write boundary is unavailable.
    assert not r.kinds(EventKind.MOTION_STOPPED)
    stop.deadline = r.driver._now()
    r.driver.poll()
    faults = [event for event in r.kinds(EventKind.MOTION_FAULT) if event.op_id == 'trial:stop']
    assert faults and faults[-1].data['stop_confirmed'] is False
    assert 'never confirmed within its bound' in faults[-1].data['reason']
    assert not r.kinds(EventKind.MOTION_STOPPED)
    assert 'unavailable' in r.driver.motion_diagnostics()['0']['stop']['state']


def test_a_single_or_replayed_idle_sample_cannot_confirm(rig):
    r = rig()
    assert r.open().ok
    assert r.driver.stop(0, 's').ok
    assert r.run(lambda: r.driver._guards[0].required_stops_issued and r.driver._stops[0].stop_barrier >= 0)
    stop = r.driver._stops[0]
    poll = stop.stop_barrier + 1
    r.driver._settle_move(0, poll)
    time.sleep(.21)
    r.driver._settle_move(0, poll)  # same observation, not a second sample
    assert not r.kinds(EventKind.MOTION_STOPPED)
    r.driver._settle_move(0, poll + 1)
    assert r.kinds(EventKind.MOTION_STOPPED)


@pytest.mark.parametrize('word', ['feed_error', 'upgrading', None])
def test_non_idle_breaks_quiet_interval(rig, word):
    r = rig()
    assert r.open().ok
    assert r.driver.stop(0, 's').ok
    assert r.run(lambda: r.driver._guards[0].required_stops_issued and r.driver._stops[0].stop_barrier >= 0)
    p = r.driver._stops[0].stop_barrier + 1
    r.driver._settle_move(0, p)
    r.driver._apply_status({'slots': [{'index': 0, 'slot_status': word}]}, p + 1)
    assert r.driver._guards[0].samples == 0
    assert not r.kinds(EventKind.MOTION_STOPPED)


def test_motion_later_than_guard_is_fault_not_silently_unowned(rig):
    r = rig(config=Ace2Config(assist_mode=ASSIST_BUFFER))
    r.device.insert(0)
    r.device.dequeue_delay_s = .9  # deliberately beyond unproven qualification starting value
    assert r.open().ok
    assert r.driver.assist(0, True, 'trial:start', purpose="regulated_pull").ok
    assert r.run(lambda: r.kinds(EventKind.ASSIST_READY), poll_every=.01)
    assert r.driver.stop(0, 'trial:stop').ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_STOPPED), poll_every=.02)
    assert r.run(lambda: any(e.data.get('unexpected_motion') for e in r.kinds(EventKind.MOTION_FAULT)))
    assert not r.driver.feed(0, 5, 2, 'new').ok
    assert r.run(lambda: len(r.device.stop_times) >= 3)


def test_mode3_wire_armed_idle_and_no_direction_change_without_off(rig):
    r = rig(config=Ace2Config(assist_mode=ASSIST_BUFFER))
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.capabilities().assist.rollback
    assert r.driver.assist(0, True, 'reverse', direction='rollback', purpose="regulated_pull").ok
    assert r.run(lambda: r.kinds(EventKind.ASSIST_READY))
    assert r.device.moves[-1][2] == FEED_MODE_ROLLBACK_ASSIST
    assert r.device.moves[-1][1] == 0  # no claimed length bound
    r.device.slots[0].state = 'ready'
    assert r.run(lambda: r.driver.snapshot().slots[0].motion == 'idle')
    diag = r.driver.motion_diagnostics()['0']
    assert diag['armed'] and diag['direction'] == 'rollback'
    assert not r.driver.assist(0, True, 'forward', purpose="regulated_pull").ok
    assert not r.driver.feed(0, 5, 2, 'feed').ok
    assert not r.driver.retract(0, 5, 2, 'retract').ok
    assert r.driver.assist(0, False, 'off').ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_STOPPED))
    assert r.driver.assist(0, True, 'forward', purpose="regulated_pull").ok


def test_v1_rejects_reverse_assist_before_wire():
    from openace.drivers.ace1 import Ace1Driver
    class Session:
        session = 1
        connected = True
    driver = Ace1Driver('ace', Session())
    assert not driver.capabilities().assist.rollback
    out = driver.assist(0, True, 'r', direction='rollback', purpose="regulated_pull")
    assert not out.ok and 'unsupported on ACE V1' in out.reason


def test_reply_from_replaced_stop_with_same_op_cannot_ack_its_successor(rig):
    r = rig()
    assert r.open().ok
    assert r.driver.stop(0, 'recover:stop').ok
    old = r.driver._stops[0]
    assert r.driver.stop(0, 'recover:stop').ok
    new = r.driver._stops[0]
    from openace.transport.session import Result
    from openace.protocol.common import Response
    ack = Result('ace0', r.session.session, 77, 'stop_feed_filament', 'recover:stop',
                 Response(77, 0, 'success', {}))
    r.driver._stop_ack_for(0, old, ack)
    assert new.stop_barrier == -1


def test_failed_status_interrupts_the_idle_observation_interval(rig):
    r = rig()
    assert r.open().ok
    assert r.driver.stop(0, 's').ok
    assert r.run(lambda: r.driver._guards[0].required_stops_issued and r.driver._stops[0].stop_barrier >= 0)
    p = r.driver._stops[0].stop_barrier + 1
    r.driver._settle_move(0, p)
    from openace.transport.session import Result
    r.driver._on_status(p + 1, Result('ace0', r.session.session, 77, 'get_status', None, error='timeout'))
    assert r.driver._guards[0].samples == 0
    r.driver._settle_move(0, p + 2)
    assert not r.kinds(EventKind.MOTION_STOPPED)


def _followup_failed(r):
    """Drive a stop to the point where its follow-up was sent, then fail that follow-up's ack."""
    from types import SimpleNamespace
    assert r.open().ok
    assert r.driver.stop(0, 's').ok
    assert r.run(lambda: r.driver._guards[0].required_stops_issued and r.driver._stops[0].stop_barrier >= 0)
    stop, guard = r.driver._stops[0], r.driver._guards[0]
    handle = r.driver.stop_request_ids['s']
    assert r.run(lambda: r.session.delivery_state(handle) == 'written')
    r.driver._guard_ack(0, stop, guard, SimpleNamespace(ok=False, error='timeout', response=None,
                                                        handle=handle))
    return stop


def test_an_unacknowledged_followup_is_confirmed_by_fresh_idle_samples_not_faulted(rig):
    """Live 2026-09-26/27: only the duplicate stop's ack timed out; the slot was idle, yet the stop was
    recorded unconfirmed and a latched fault paused a healthy print."""
    r = rig()
    stop = _followup_failed(r)
    assert 0 in r.driver._stops                                   # still pending, not faulted
    assert not [e for e in r.kinds(EventKind.MOTION_FAULT) if e.op_id == 's']
    barrier = stop.stop_barrier
    r.driver._settle_move(0, barrier)                              # requested before the failure: ignored
    time.sleep(.21)
    r.driver._settle_move(0, barrier)
    assert not r.kinds(EventKind.MOTION_STOPPED)
    r.driver._settle_move(0, barrier + 1)
    time.sleep(.21)
    r.driver._settle_move(0, barrier + 2)
    assert r.kinds(EventKind.MOTION_STOPPED)
    assert 'followup_ack_failed' in r.driver.motion_diagnostics()['0']['stop']


def test_an_unacknowledged_followup_with_motion_still_faults_at_the_deadline(rig):
    r = rig()
    stop = _followup_failed(r)
    p = stop.stop_barrier + 1
    r.driver._apply_status({'slots': [{'index': 0, 'slot_status': 'feeding'}]}, p)
    r.driver._settle_move(0, p)
    assert not r.kinds(EventKind.MOTION_STOPPED)
    stop.deadline = r.driver._now()
    r.driver.poll()
    faults = [e for e in r.kinds(EventKind.MOTION_FAULT) if e.op_id == 's']
    assert faults and faults[-1].data['stop_confirmed'] is False


@pytest.mark.parametrize('error,written', [('timeout', False), ('disconnected', True)])
def test_a_followup_that_may_never_have_arrived_still_faults(rig, error, written):
    """Codex, 2026-09-27: only a WRITTEN duplicate whose ack timed out is tolerated."""
    from types import SimpleNamespace
    r = rig()
    assert r.open().ok
    assert r.driver.stop(0, 's').ok
    assert r.run(lambda: r.driver._guards[0].required_stops_issued and r.driver._stops[0].stop_barrier >= 0)
    stop, guard = r.driver._stops[0], r.driver._guards[0]
    handle = r.driver.stop_request_ids['s'] if written else 987654321   # unknown handle: never written
    r.driver._guard_ack(0, stop, guard, SimpleNamespace(ok=False, error=error, response=None, handle=handle))
    faults = [e for e in r.kinds(EventKind.MOTION_FAULT) if e.op_id == 's']
    assert faults and faults[-1].data['stop_confirmed'] is False
    assert 0 not in r.driver._stops


def _immediate_timed_out(r, written=True, error='timeout'):
    """A stop whose IMMEDIATE acknowledgement fails, after its setup guard has elapsed."""
    from types import SimpleNamespace
    assert r.open().ok
    assert r.driver.stop(0, 's').ok
    stop, guard = r.driver._stops[0], r.driver._guards[0]
    handle = r.driver.stop_request_ids['s']
    assert r.run(lambda: r.session.delivery_state(handle) == 'written')
    guard.created -= 1.0                               # the 3 s wait: the setup guard is long over
    stop.stop_barrier = -1                             # its acknowledgement never came
    r.driver._on_stop_ack(0, 's', SimpleNamespace(ok=False, error=error, response=None,
                                                  handle=handle if written else 987654321))
    return stop


def test_an_unacknowledged_immediate_stop_on_an_idle_slot_is_confirmed_not_faulted(rig):
    """Live 2026-09-28: `select-52:capture:2:ace:stop` -- written, never acknowledged, slot `ready`."""
    r = rig()
    _immediate_timed_out(r)
    assert not [e for e in r.kinds(EventKind.MOTION_FAULT) if e.op_id == 's']
    guard = r.driver._guards[0]
    assert guard.required_stops_issued and guard.generation == 1  # the duplicate WAS sent (Codex)
    assert r.run(lambda: bool(r.kinds(EventKind.MOTION_STOPPED)), poll_every=.025)
    assert len(r.device.stop_times) == 2                         # the immediate stop and its follow-up
    assert r.driver.motion_diagnostics()['0']['stop'].get('immediate_ack_failed') == 'timeout'


@pytest.mark.parametrize('written,error', [(False, 'timeout'), (True, 'disconnected')])
def test_an_immediate_stop_that_may_not_have_arrived_still_faults(rig, written, error):
    r = rig()
    _immediate_timed_out(r, written=written, error=error)
    faults = [e for e in r.kinds(EventKind.MOTION_FAULT) if e.op_id == 's']
    assert faults and faults[-1].data['stop_confirmed'] is False


def test_an_unacknowledged_immediate_stop_with_motion_faults_at_the_deadline(rig):
    r = rig()
    stop = _immediate_timed_out(r)
    assert r.run(lambda: stop.stop_barrier >= 0)                 # the follow-up was acknowledged
    p = stop.stop_barrier + 1
    r.driver._apply_status({'slots': [{'index': 0, 'slot_status': 'feeding'}]}, p)
    r.driver._settle_move(0, p)
    assert not r.kinds(EventKind.MOTION_STOPPED)
    stop.deadline = r.driver._now()
    r.driver.poll()
    faults = [e for e in r.kinds(EventKind.MOTION_FAULT) if e.op_id == 's']
    assert faults and faults[-1].data['stop_confirmed'] is False


def test_every_driver_stop_logs_its_op_slot_label_assist_and_caller(rig, caplog):
    """TIP-02 §6 step 1: the driver's own stop entry point names the slot as a person does, whether
    the stop ends an assist, and the calling function."""
    import logging
    r = rig(config=Ace2Config(assist_mode=ASSIST_BUFFER))
    r.device.insert(1)
    assert r.open().ok
    r.driver.slot_text = lambda slot: "ACE A slot %d" % (slot + 1)     # what the host passes at construction
    assert r.driver.assist(1, True, 'trial:start', direction='rollback', purpose="regulated_pull").ok
    assert r.run(lambda: r.kinds(EventKind.ASSIST_READY), poll_every=.01)
    caplog.set_level(logging.INFO)
    assert r.driver.stop(1, 'trial:stop').ok
    lines = [rec.getMessage() for rec in caplog.records
             if rec.levelno == logging.INFO and 'trial:stop' in rec.getMessage() and 'driver stop' in rec.getMessage()]
    assert lines, caplog.text
    assert 'ACE A slot 2' in lines[0] and 'slot index 1' in lines[0]
    assert 'ends the assist trial:start' in lines[0]
    assert 'test_every_driver_stop_logs_its_op_slot_label_assist_and_caller' in lines[0]


def test_a_driver_stop_with_no_assist_running_says_so(rig, caplog):
    import logging
    r = rig()
    assert r.open().ok
    caplog.set_level(logging.INFO)
    r.driver.stop(0, 's-plain')
    line = [rec.getMessage() for rec in caplog.records if 's-plain' in rec.getMessage()
            and 'driver stop' in rec.getMessage()][0]
    assert 'no assist running' in line and 'slot 1' in line
