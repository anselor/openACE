"""Focused acceptance tests for the hardware-neutral FilamentUnit surface."""
import copy
import time
from types import SimpleNamespace

import pytest

from openace.drivers.ace2 import ASSIST_BUFFER, Ace2Config
from openace.interfaces.types import (
    ASSIST_BUFFER as CONTRACT_ASSIST_BUFFER,
    EventKind,
    OBS_MEASURED,
    OBS_REJECTED,
    OBS_UNMEASURED,
    STOP_CONFIRMATION_UNKNOWN,
    STOP_CONFIRMED,
    STOP_CONFIRMING,
    STOP_DISCONNECTED,
    STOP_FAULTED,
    STOP_NOT_ADMITTED,
    STOP_QUEUED,
    STOP_STATUS_RETAIN_S,
    STOP_SUPERSEDED,
    STOP_WRITTEN,
    UNSUPPORTED,
)
from tests.drivers.test_ace1_driver import Rig as Ace1Rig
from tests.drivers.test_ace2_driver import rig  # noqa: F401


def test_long_lived_assist_start_and_stop_delivery_survive_recent_cache_eviction(rig):
    r = rig(config=Ace2Config(assist_mode=ASSIST_BUFFER))
    r.device.insert(0)
    assert r.open().ok
    r.session._delivery.recent_limit = 2
    assert r.driver.assist(0, True, "long:start", purpose="regulated_pull").ok
    assert r.run(lambda: any(e.kind == EventKind.ASSIST_READY for e in r.events))
    start = r.driver._last_start[0]
    for _ in range(12):
        replies = []
        assert r.session.send("get_status", {}, 2, replies.append).ok
        assert r.marshal.wait(lambda: replies)
    assert r.session.delivery_time(start) is not None
    assert r.driver.stop(0, "long:stop").ok
    assert r.run(lambda: any(e.kind == EventKind.MOTION_STOPPED and e.op_id == "long:stop"
                            for e in r.events))
    handles = tuple(r.driver._stop_handles["long:stop"])
    assert len(handles) == 2
    for _ in range(12):
        replies = []
        assert r.session.send("get_status", {}, 2, replies.append).ok
        assert r.marshal.wait(lambda: replies)
    verdict = r.driver.stop_status(0, "long:stop")
    assert verdict.confirmation == STOP_CONFIRMED and verdict.delivery == STOP_WRITTEN
    assert len(r.session._delivery.records) <= 2 + 1 + len(handles)
    real_now = r.driver._now
    r.driver._now = lambda: real_now() + STOP_STATUS_RETAIN_S + 1
    r.driver.service_stops()
    assert "long:stop" not in r.driver._stop_verdicts
    assert all(r.session.delivery_state(h) == "unknown" for h in handles)
    assert r.session.delivery_time(start) is not None
    r.driver._now = real_now


def test_reused_stop_token_does_not_expire_the_new_live_delivery_claim(rig):
    r = rig()
    assert r.open().ok
    assert r.driver.stop(0, "recover:stop").ok
    assert r.run(lambda: r.driver.stop_status(0, "recover:stop").confirmation == STOP_CONFIRMED)
    now = r.driver._now
    r.driver._now = lambda: now() + STOP_STATUS_RETAIN_S + 1
    try:
        assert r.driver.stop(0, "recover:stop").ok
        new_handle = r.driver.stop_request_ids["recover:stop"]
        r.driver.service_stops()
        assert new_handle in r.driver._stop_handles.get("recover:stop", ())
    finally:
        r.driver._now = now


def _event(r, kind, op_id=None):
    return next(e for e in r.events if e.kind == kind and (op_id is None or e.op_id == op_id))


def test_completion_exposes_a_correlated_measured_observation(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.feed(0, 20, 2, "feed-20").ok
    assert r.run(lambda: any(e.kind == EventKind.MOTION_DONE for e in r.events))

    event = _event(r, EventKind.MOTION_DONE, "feed-20")
    observation = event.data["observation"]
    assert observation.status == OBS_MEASURED
    assert observation.travel_mm == 20.0
    assert (observation.unit, observation.session, observation.slot, observation.op_id) == (
        "ace0", event.session, 0, "feed-20")
    assert "stop_op_id" not in event.data


def test_missing_telemetry_is_rejected_instead_of_becoming_zero_travel(rig):
    from openace.protocol.v2 import Cmd
    from tests.emulator.ace_frames import decode_v2_requests

    r = rig()
    r.device.insert(0)
    assert r.open().ok
    original = r.device.on_bytes

    def drop_feed_info(data):
        requests = decode_v2_requests(bytearray(data))
        if requests and requests[0][1] == Cmd.GET_FEED_INFO:
            return []
        return original(data)

    r.device.on_bytes = drop_feed_info
    assert r.driver.feed(0, 5, 2, "no-telemetry").ok
    assert r.run(lambda: any(e.kind == EventKind.MOTION_DONE for e in r.events))
    observation = _event(r, EventKind.MOTION_DONE, "no-telemetry").data["observation"]
    assert observation.status == OBS_REJECTED
    assert observation.travel_mm is None
    assert observation.reason


@pytest.mark.parametrize("patch", [
    {"unit": "other"}, {"session": 999}, {"identity": [9]},
    {"valid": False}, {"stale": True}, {"attribution_failed": True}, {"padded": True},
    {"completion": None}, {"kind": "other"}, {"direction": "rollback"},
    {"requested_mm": None}, {"start_handle": None}, {"start_written_at": None},
    {"read_requested_at": float("nan")}, {"received_at": float("inf")},
    {"submitted_at": 10**20},
    {"fields_valid": {"steps": True, "length": True, "decoder": False}},
    {"decoder_mm": float("nan")}, {"motor_length_mm": -1},
    {"motor_steps": float("inf")},
    {"decoder_mm": 80883, "motor_length_mm": 80883, "motor_steps": 80883 * 13},
])
def test_driver_rejects_every_migrated_record_integrity_failure(rig, patch):
    """Integrity checks formerly duplicated in coordinator validators belong to the unit verdict."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.feed(0, 20, 2, "feed").ok
    assert r.run(lambda: any(e.kind == EventKind.MOTION_DONE and e.op_id == "feed" for e in r.events))
    record = copy.deepcopy(r.driver.slot_report()[0]["telemetry"])
    record.update(patch)
    assert r.driver._observation(0, "feed", record).status == OBS_REJECTED


def test_v1_completion_is_explicitly_unmeasured():
    r = Ace1Rig()
    try:
        r.device.insert(0)
        assert r.open().ok
        assert r.driver.feed(0, 20, 2, "v1-feed").ok
        assert r.run(lambda: r.kinds(EventKind.MOTION_DONE))
        observation = _event(r, EventKind.MOTION_DONE, "v1-feed").data["observation"]
        assert observation.status == OBS_UNMEASURED
        assert observation.travel_mm is None
        assert observation.op_id == "v1-feed"
    finally:
        r.close()


def test_stop_completion_attributes_travel_to_the_move_and_names_the_stop(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.feed(0, 200, 30, "move").ok
    assert r.run(lambda: r.driver.snapshot().slots[0].moving)
    assert r.driver.stop(0, "move:stop").ok
    assert r.run(lambda: any(e.kind == EventKind.MOTION_STOPPED for e in r.events))

    event = _event(r, EventKind.MOTION_STOPPED, "move:stop")
    observation = event.data["observation"]
    assert observation.op_id == "move"
    assert event.data["stop_op_id"] == "move:stop"


def test_stop_status_tracks_confirming_confirmation_and_retention(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.feed(0, 200, 30, "move").ok
    assert r.run(lambda: r.driver.snapshot().slots[0].moving)
    assert r.driver.stop(0, "stop").ok
    assert r.driver.stop_status(0, "stop").confirmation == STOP_CONFIRMING
    assert r.run(lambda: r.driver.stop_status(0, "stop").confirmation == STOP_CONFIRMED)
    final = r.driver.stop_status(0, "stop")
    assert final.delivery == STOP_WRITTEN

    slot, session, confirmation, ended, refused = r.driver._stop_verdicts["stop"]
    r.driver._stop_verdicts["stop"] = (
        slot, session, confirmation, ended - STOP_STATUS_RETAIN_S - 1, refused)
    assert r.driver.stop_status(0, "stop").confirmation == STOP_CONFIRMATION_UNKNOWN


def test_stop_status_records_refusal_supersession_and_disconnect(rig):
    refused = rig()
    refused.device.insert(0)
    assert refused.open().ok
    original_send = refused.session.send

    def refuse(method, *args, **kwargs):
        if method == "stop_feed_filament":
            return SimpleNamespace(ok=False, error="queue full")
        return original_send(method, *args, **kwargs)

    refused.session.send = refuse
    assert not refused.driver.stop(0, "refused").ok
    status = refused.driver.stop_status(0, "refused")
    assert (status.delivery, status.confirmation) == (STOP_NOT_ADMITTED, STOP_FAULTED)

    superseded = rig()
    superseded.device.insert(0)
    assert superseded.open().ok
    superseded.device.silent_stops = 4
    assert superseded.driver.stop(0, "first").ok
    assert superseded.driver.stop(0, "second").ok
    assert superseded.driver.stop_status(0, "first").confirmation == STOP_SUPERSEDED

    disconnected = rig()
    disconnected.device.insert(0)
    assert disconnected.open().ok
    disconnected.device.silent_stops = 4
    assert disconnected.driver.stop(0, "lost").ok
    disconnected.link.disconnect()
    # The transport reports the link down before the driver's marshalled disconnect runs: wait for the
    # driver's own verdict, not the snapshot.
    assert disconnected.run(lambda: disconnected.driver.stop_status(0, "lost").confirmation
                            == STOP_DISCONNECTED)


def test_failed_stop_acknowledgement_is_a_retained_fault(rig):
    from openace.transport.session import Result

    r = rig()
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.stop(0, "ack-failed").ok
    stop = r.driver._stops[0]
    result = Result("ace0", r.session.session, 0, "stop_feed_filament", "ack-failed",
                    error="disconnected", handle=r.driver.stop_request_ids["ack-failed"])
    r.driver._stop_ack_for(0, stop, result)
    assert r.driver.stop_status(0, "ack-failed").confirmation == STOP_FAULTED


def test_followup_delivery_is_aggregated_and_emergency_submission_does_not_wait(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    before = time.monotonic()
    issued = r.driver.begin_emergency_stops([0])
    elapsed = time.monotonic() - before
    op_id = issued[0]
    assert elapsed < 0.1
    assert r.driver.stop_status(0, op_id).delivery == STOP_QUEUED
    assert r.run(lambda: r.driver.stop_status(0, op_id).confirmation == STOP_CONFIRMED)
    assert r.driver.stop_status(0, op_id).delivery == STOP_WRITTEN
    assert len(r.driver._stop_handles[op_id]) == 2


def test_stop_expiry_is_faulted_and_session_change_hides_old_verdict(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.device.silent_stops = 4
    assert r.driver.stop(0, "expires").ok
    r.driver._stops[0].deadline = r.driver._now() - 1
    r.driver._expire_moves()
    assert r.driver.stop_status(0, "expires").confirmation == STOP_FAULTED

    r.driver.close()
    r.marshal.drain()
    assert r.open().ok
    assert r.driver.stop_status(0, "expires").confirmation == STOP_CONFIRMATION_UNKNOWN


def test_capabilities_identity_and_optional_operations(rig):
    r = rig(config=Ace2Config(assist_mode=ASSIST_BUFFER))
    r.device.insert(0)
    assert r.open().ok
    caps = r.driver.capabilities()
    assert caps.measures_travel is True
    assert caps.assist.kind == CONTRACT_ASSIST_BUFFER
    assert caps.assist.rollback and caps.assist.required_while_loading
    assert caps.speeds.min_mm_s == 1 and caps.speeds.max_mm_s == 100
    assert caps.recovers_errors is True and caps.experimental is False
    assert caps.park.native_unload is False
    assert r.driver.unload_to_park(0, "park").reason == UNSUPPORTED
    identity = r.driver.snapshot().device
    assert identity.key.startswith("uid:")
    assert identity.model == "ACE 2" and identity.firmware
    assert r.driver.diagnostics()["slots"]


def test_declared_error_recovery_completes_with_an_explicit_observation(rig):
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.device.latch_error(0, "assist_error")
    assert r.run(lambda: r.driver.snapshot().slots[0].motion == "error")
    assert r.driver.recover_error(0, "clear-error").ok
    assert r.run(lambda: any(e.kind == EventKind.MOTION_DONE and e.op_id == "clear-error"
                             for e in r.events))
    observation = _event(r, EventKind.MOTION_DONE, "clear-error").data["observation"]
    # Error recovery predates per-move telemetry capture.  It must still publish the contract shape,
    # but cannot manufacture a measured zero (which the core would interpret as contact).
    assert observation.op_id == "clear-error"
    assert observation.status == OBS_REJECTED and observation.travel_mm is None


def test_v1_declares_experimental_unmeasured_optional_surface():
    r = Ace1Rig()
    try:
        r.device.insert(0)
        assert r.open().ok
        caps = r.driver.capabilities()
        assert caps.measures_travel is False and caps.experimental is True
        assert caps.recovers_errors is False
        assert r.driver.recover_error(0, "recover").reason == UNSUPPORTED
        assert r.driver.unload_to_park(0, "park").reason == UNSUPPORTED
    finally:
        r.close()


def test_per_move_speed_is_held_to_the_declared_range(rig):
    """Codex review of 593d655: the declared 1..100 mm/s is enforced, and an out-of-range override is
    refused, never quietly replaced by the configured default (a feed at 0 used to run at default)."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    speeds = r.driver.capabilities().speeds
    assert (speeds.min_mm_s, speeds.max_mm_s) == (1, 100)
    for bad in (0, 101, True, float("nan"), -5):
        reply = r.driver.feed(0, 5, 2, "bad-feed", speed_mm_s=bad)
        assert not reply.ok and "speed must be 1..100" in reply.reason, (bad, reply)
        reply = r.driver.retract(0, 5, 2, "bad-retract", speed_mm_s=bad)
        assert not reply.ok and "speed must be 1..100" in reply.reason, (bad, reply)
    assert r.driver.feed(0, 5, 2, "fast", speed_mm_s=100).ok


def test_disconnect_verdict_belongs_to_the_session_that_ended(rig):
    """Codex review of 593d655: in the reconnect race the transport is already on the next session
    when the old one's disconnect lands. The lost stop's verdict must stay with the old session."""
    from openace.transport.session import ConnectionEvent
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.device.silent_stops = 4
    assert r.driver.stop(0, "lost").ok
    ended = r.driver.snapshot().session

    class NextSession:                      # the transport has already moved on
        def __init__(self, real):
            self._real = real
        session = ended + 1
        def __getattr__(self, name):
            return getattr(self._real, name)

    r.driver.session = NextSession(r.driver.session)
    r.driver.on_connection(ConnectionEvent("ace0", ended, False, "link lost"))
    status = r.driver.stop_status(0, "lost")
    assert (status.session, status.confirmation) == (ended, STOP_DISCONNECTED)


def test_a_retry_stop_inherits_the_motion_the_first_stop_was_ending(rig):
    """Codex review of ea354d6: when the move's late ACK has already dropped its record, a retry stop
    that replaces the first must still attribute its observation to the move."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.device.silent_stops = 4
    assert r.driver.feed(0, 20, 2, "the-feed").ok
    assert r.driver.stop(0, "first-stop").ok
    r.driver._moves.pop(0, None)                  # what the superseded move's late ACK does
    assert r.driver.stop(0, "retry-stop").ok
    assert r.driver._stops[0].origin == "the-feed"


def test_the_snapshot_names_a_latched_error_by_the_units_own_word(rig):
    """TIP-02 §3.2 precondition 2: the core tells `assist_error` from `motor_error` by the slot's
    status, not only by the fault event (an error landing during a stop raises no fault event)."""
    r = rig()
    r.device.insert(0)
    assert r.open().ok
    r.device.latch_error(0, "assist_error")
    assert r.run(lambda: r.driver.snapshot().slots[0].motion == "error")
    assert r.driver.snapshot().slots[0].motion_word == "assist_error"
