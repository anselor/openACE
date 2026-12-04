import pytest

from openace.drivers.ace1 import Ace1Config
from openace.drivers.ace2 import Ace2Config
from openace.interfaces.types import (BURST_ACTIVITY, BURST_NO_OBSERVATION, BURST_VERIFIED,
                                     CounterSamplingCaps)
from openace.protocol.v2 import Cmd
from openace.transport.session import ConnectionEvent
from openace.drivers.runtime import IDLE_POLL_S

from tests.drivers.test_ace2_driver import Rig


@pytest.fixture
def driver_rig():
    made = []
    def build(**kwargs):
        kwargs.setdefault("config", Ace2Config(assist_mode="buffer"))
        value = Rig(**kwargs)
        made.append(value)
        return value
    yield build
    for value in made:
        value.close()


def _started(r, direction="feed"):
    r.device.insert(0)
    assert r.open().ok
    op = "assist-1"
    assert r.driver.assist(0, True, op, direction=direction, purpose="regulated_pull").ok
    assert r.run(lambda: any(e.op_id == op and e.kind == "assist_ready" for e in r.events))
    return op


def test_capability_is_declared_only_by_ace2(driver_rig):
    r = driver_rig()
    assert r.driver.capabilities().counter_sampling == CounterSamplingCaps(assist_bursts=True)
    # The profile declaration is the generation fact; ACE1's methods exist but refuse by capability.
    from tests.drivers.test_ace1_driver import Rig as Ace1Rig
    one = Ace1Rig()
    try:
        assert not one.driver.capabilities().counter_sampling.assist_bursts
    finally:
        one.close()


def test_burst_resets_form_a_conservative_lower_bound_and_verify(driver_rig):
    r = driver_rig()
    op = _started(r)
    r.device.queue_assist_counter_samples(0, [
        (0, 0, 0),       # baseline
        (49, 4, 4),      # first burst: +4
        (25, 2, 2),      # coherent reset: +2
        (74, 6, 6),      # same burst: +4
        (74, 6, 6),      # final
    ])
    ready = []
    assert r.driver.begin_assist_window(0, op, "window-1", "feed", .2,
                                        lambda ok, why: ready.append((ok, why))).ok
    assert r.run(lambda: ready)
    assert ready == [(True, "")]
    assert r.run(lambda: sum(cmd == Cmd.GET_FEED_INFO for _seq, cmd in r.device.requests) >= 4)
    done = []
    assert r.driver.finish_assist_window("window-1", 0, 8, done.append).ok
    assert r.run(lambda: done)
    result = done[0]
    assert result.verdict == BURST_VERIFIED
    assert result.decoder_lower_bound_mm == 10
    assert result.reset_epochs == 1 and result.gaps == 0
    assert [sample.decoder for sample in result.samples[:4]] == [0, 4, 2, 6]


def test_ambiguous_drop_is_not_counted_and_reports_activity(driver_rig):
    r = driver_rig()
    op = _started(r)
    # Decoder drops, while motor counters do not: do not assume a reset and do not add 2.
    r.device.queue_assist_counter_samples(0, [(0, 0, 0), (49, 4, 4), (60, 5, 2), (72, 6, 3)])
    ready, done = [], []
    assert r.driver.begin_assist_window(0, op, "window-2", "feed", .2,
                                        lambda ok, why: ready.append(ok)).ok
    assert r.run(lambda: ready)
    assert r.run(lambda: sum(cmd == Cmd.GET_FEED_INFO for _seq, cmd in r.device.requests) >= 3)
    assert r.driver.finish_assist_window("window-2", 0, 20, done.append).ok
    assert r.run(lambda: done)
    assert done[0].verdict == BURST_ACTIVITY
    # The value at the ambiguous boundary is discarded; a later +1 within that epoch is safe.
    assert done[0].decoder_lower_bound_mm == 5
    assert done[0].gaps == 1 and any(s.ambiguous_reset for s in done[0].samples)


def test_rollback_decoder_is_normalized_to_a_positive_lower_bound(driver_rig):
    r = driver_rig()
    op = _started(r, "rollback")
    r.device.queue_assist_counter_samples(0, [(0, 0, 0), (49, 4, -4), (25, 2, -2)])
    ready, done = [], []
    assert r.driver.begin_assist_window(0, op, "window-r", "rollback", .2,
                                        lambda ok, why: ready.append(ok)).ok
    assert r.run(lambda: ready)
    assert r.run(lambda: sum(cmd == Cmd.GET_FEED_INFO for _seq, cmd in r.device.requests) >= 3)
    assert r.driver.finish_assist_window("window-r", 0, 5, done.append).ok
    assert r.run(lambda: done)
    assert done[0].verdict == BURST_VERIFIED and done[0].decoder_lower_bound_mm == 6


def test_stop_suspends_sampling_and_finish_takes_only_the_final_read(driver_rig):
    r = driver_rig()
    op = _started(r)
    r.device.queue_assist_counter_samples(0, [(0, 0, 0), (49, 4, 4), (49, 4, 4)])
    ready, done = [], []
    assert r.driver.begin_assist_window(0, op, "window-stop", "feed", .2,
                                        lambda ok, why: ready.append(ok)).ok
    assert r.run(lambda: ready)
    before = sum(cmd == Cmd.GET_FEED_INFO for _seq, cmd in r.device.requests)
    assert r.driver.stop(0, "assist-stop").ok
    assert r.run(lambda: r.driver.stop_status(0, "assist-stop").confirmation == "confirmed")
    stopped = sum(cmd == Cmd.GET_FEED_INFO for _seq, cmd in r.device.requests)
    assert stopped == before
    assert r.driver.finish_assist_window("window-stop", 0, 10, done.append).ok
    assert r.run(lambda: done)
    # One sampler final read; the stop's existing telemetry capture may add its own independent read.
    assert len(done[0].samples) == 2
    assert stopped + 1 <= sum(cmd == Cmd.GET_FEED_INFO for _seq, cmd in r.device.requests) <= stopped + 2


def test_wrong_direction_is_rejected_and_never_proves_activity(driver_rig):
    r = driver_rig()
    op = _started(r)
    r.device.queue_assist_counter_samples(0, [(0, 0, 0), (20, 2, -2)])
    ready, done = [], []
    assert r.driver.begin_assist_window(0, op, "window-wrong", "feed", .2,
                                        lambda ok, why: ready.append(ok)).ok
    assert r.run(lambda: ready)
    assert r.run(lambda: sum(cmd == Cmd.GET_FEED_INFO for _seq, cmd in r.device.requests) >= 2)
    assert r.driver.finish_assist_window("window-wrong", 0, 1, done.append).ok
    assert r.run(lambda: done)
    assert done[0].verdict == BURST_NO_OBSERVATION
    assert done[0].decoder_lower_bound_mm == 0 and done[0].gaps
    assert any(sample.reason == "wrong counter direction" for sample in done[0].samples)


def test_window_is_single_flight_and_correlated_to_the_assist_owner(driver_rig):
    r = driver_rig()
    op = _started(r)
    r.device.queue_assist_counter_samples(0, [(0, 0, 0)])
    ready = []
    assert r.driver.begin_assist_window(0, op, "window-one", "feed", .2,
                                        lambda ok, why: ready.append(ok)).ok
    assert not r.driver.begin_assist_window(0, op, "window-two", "feed", .2, None).ok
    assert not r.driver.begin_assist_window(0, "another-owner", "window-three", "feed", .2, None).ok
    assert r.run(lambda: ready)
    r.driver.cancel_assist_window("window-one", "test complete")


def test_session_change_cancels_the_window_and_prevents_more_reads(driver_rig):
    r = driver_rig()
    op = _started(r)
    r.device.queue_assist_counter_samples(0, [(0, 0, 0), (20, 2, 2)])
    ready = []
    assert r.driver.begin_assist_window(0, op, "window-session", "feed", .2,
                                        lambda ok, why: ready.append(ok)).ok
    assert r.run(lambda: ready)
    before = sum(cmd == Cmd.GET_FEED_INFO for _seq, cmd in r.device.requests)
    r.driver.on_connection(ConnectionEvent("ace0", r.session.session, False, "test disconnect"))
    assert not r.driver.finish_assist_window("window-session", 0, 1, lambda _result: None).ok
    r.run(lambda: False, timeout=.5)
    assert sum(cmd == Cmd.GET_FEED_INFO for _seq, cmd in r.device.requests) == before


def test_result_is_json_safe_and_reports_actual_sampling_interval(driver_rig):
    import json
    r = driver_rig()
    op = _started(r)
    r.device.queue_assist_counter_samples(0, [(0, 0, 0), (20, 2, 2)])
    ready, done = [], []
    assert r.driver.begin_assist_window(0, op, "window-json", "feed", .2,
                                        lambda ok, why: ready.append(ok)).ok
    assert r.run(lambda: ready)
    assert r.run(lambda: sum(cmd == Cmd.GET_FEED_INFO for _seq, cmd in r.device.requests) >= 2)
    assert r.driver.finish_assist_window("window-json", 0, 1, done.append).ok
    assert r.run(lambda: done)
    status = done[0].status()
    assert status["baseline_at"] is not None and status["actual_interval_s"] is not None
    json.dumps(status)


def test_wrong_sign_baseline_is_refused_instead_of_overcounting_a_reset(driver_rig):
    r = driver_rig()
    op = _started(r)
    # Live counters may retain the prior reverse sign.  Treating -40 as a feed baseline would make a
    # reset to +10 look like 50 mm of forward travel.
    r.device.queue_assist_counter_samples(0, [(100, 40, -40), (100, 12, 10)])
    ready = []
    assert r.driver.begin_assist_window(0, op, "window-baseline-sign", "feed", .2,
                                        lambda ok, why: ready.append((ok, why))).ok
    assert r.run(lambda: ready)
    assert ready[0][0] is False
    assert "wrong counter direction" in ready[0][1]
    done = []
    assert r.driver.finish_assist_window("window-baseline-sign", 0, 1, done.append).ok
    assert r.run(lambda: done)
    assert done[0].verdict == BURST_NO_OBSERVATION
    assert done[0].gaps and done[0].samples[0].reason == "wrong counter direction"


def test_gap_never_produces_verified_even_when_lower_bound_crosses_threshold(driver_rig):
    r = driver_rig()
    op = _started(r)
    r.device.queue_assist_counter_samples(0, [(0, 0, 0), (120, 10, 10),
                                               (130, 11, -2), (140, 12, 1)])
    ready, done = [], []
    assert r.driver.begin_assist_window(0, op, "window-gap", "feed", .2,
                                        lambda ok, why: ready.append(ok)).ok
    assert r.run(lambda: ready)
    assert r.run(lambda: sum(cmd == Cmd.GET_FEED_INFO for _seq, cmd in r.device.requests) >= 3)
    assert r.driver.finish_assist_window("window-gap", 0, 5, done.append).ok
    assert r.run(lambda: done)
    assert done[0].decoder_lower_bound_mm >= 5
    assert done[0].gaps and done[0].verdict == BURST_ACTIVITY


def test_unfinished_window_expires_and_polling_returns_to_idle(driver_rig):
    r = driver_rig()
    op = _started(r)
    r.device.queue_assist_counter_samples(0, [(0, 0, 0)])
    ready = []
    assert r.driver.begin_assist_window(0, op, "window-expire", "feed", .2,
                                        lambda ok, why: ready.append(ok)).ok
    assert r.run(lambda: ready)
    r.driver._burst_windows["window-expire"].opened_at -= 601
    r.driver.poll()
    assert not r.driver._burst_windows
    assert r.driver.next_poll_interval() == IDLE_POLL_S


def test_a_post_stop_window_closes_only_after_the_counters_held_still_for_two_intervals(driver_rig):
    """REL-04 F5: replies are handed over when they arrive (near zero latency on the pty), so two
    unchanged samples alone could close the window a reply-latency or two after the last movement.
    The window closes only once the counters have also held still for 2 x interval_s."""
    import time
    r = driver_rig()
    op = _started(r)
    r.device.queue_assist_counter_samples(0, [(0, 0, 0), (49, 4, 4)] + [(49, 4, 4)] * 20)
    ready, done = [], []
    interval = .2
    assert r.driver.begin_assist_window(0, op, "window-still", "feed", interval,
                                        lambda ok, why: ready.append(ok)).ok
    assert r.run(lambda: ready)
    window = r.driver._burst_windows["window-still"]
    assert r.run(lambda: len(window.samples) >= 2, poll_every=0.005)       # the moving sample is in
    moved_at = window.samples[-1].received_at
    assert r.driver.finish_assist_window("window-still", 0.9, 1, done.append).ok
    assert r.run(lambda: done, poll_every=0.005)
    result = done[0]
    assert result.verdict == BURST_VERIFIED and result.decoder_lower_bound_mm == 4
    closed_at = result.samples[-1].received_at
    assert closed_at - moved_at >= 2 * interval - 0.01                      # held still for 2 intervals
    assert closed_at - moved_at < 0.9                                       # and closed before the deadline
    assert time.monotonic() >= closed_at
