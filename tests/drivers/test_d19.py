"""Stop obligations outlive their pending requests; fresh confirmation alone resolves them."""
from openace.drivers.ace2 import Ace2Config
from openace.interfaces.types import EventKind
from tests.drivers.test_ace2_driver import rig  # noqa: F401


def test_expired_stop_stays_obligation_until_fresh_confirmed_stop(rig):
    # Keep identification's serial round trips out of scheduler-jitter territory; the resulting 1.5 s
    # stop deadline remains inside this test's two-second wait.
    r = rig(config=Ace2Config(request_timeout_s=.5, max_feed_s=.1))
    assert r.open().ok
    # Unknown start timing prevents follow-up confirmation despite idle wire samples.
    r.driver._last_start[2] = 123456
    assert r.driver.stop(2, 'old').ok
    assert r.run(lambda: any(e.op_id == 'old' for e in r.kinds(EventKind.MOTION_FAULT)), timeout=2)
    assert not r.driver._stops
    assert r.driver.stop_obligations() == (2,)
    assert r.driver.has_active_operation()
    assert not r.driver.feed(0, 1, 1, 'unsafe').ok
    r.driver._last_start.pop(2)
    assert r.driver.stop(2, 'recover').ok
    assert r.run(lambda: any(e.op_id == 'recover' for e in r.kinds(EventKind.MOTION_STOPPED)), timeout=2)
    assert r.driver.stop_obligations() == ()


def test_completed_followup_retains_delivery_handle_after_pending_cleanup(rig):
    r = rig()
    assert r.open().ok
    assert r.driver.stop(0, 'shutdown').ok
    assert r.run(lambda: r.kinds(EventKind.MOTION_STOPPED))
    assert not r.driver.stop_request_ids
    detail = r.driver.stop_status(0, 'shutdown').detail
    assert detail['followup_handle'] is not None
    assert detail['followup_delivery'] == 'written'
    assert 'confirmed' in detail['state']
    assert 'followup_handle' not in r.driver.stop_status(0, 'old-shutdown').detail


def test_superseded_stop_ack_cannot_clear_new_stop_obligation(rig):
    r = rig()
    assert r.open().ok
    assert r.driver.stop(0, 'same-label').ok
    old = r.driver._stops[0]
    assert r.driver.stop(0, 'same-label').ok
    new = r.driver._stops[0]
    from types import SimpleNamespace
    r.driver._stop_ack_for(0, old, SimpleNamespace(ok=True))
    assert r.driver._stops[0] is new
    assert new.stop_barrier == -1
    assert r.driver.stop_obligations() == (0,)


def test_followup_diagnostics_distinguish_ack_and_missing_start_time(rig):
    r = rig()
    assert r.open().ok
    r.driver._last_start[0] = 123456  # no known write boundary, cannot safely confirm
    assert r.driver.stop(0, 'diagnose').ok
    assert r.driver.stop_status(0, 'diagnose').detail['waiting_for'] == 'immediate stop acknowledgement'
    assert r.run(lambda: r.driver._stops[0].stop_barrier >= 0)
    detail = r.driver.stop_status(0, 'diagnose').detail
    assert detail['waiting_for'] == 'start write completion evidence'
    assert detail['followup_due_at'] is None
    assert r.driver.stop_obligations() == (0,)
    assert not r.kinds(EventKind.MOTION_STOPPED)
