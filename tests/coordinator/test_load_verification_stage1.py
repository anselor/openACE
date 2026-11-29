"""Behavioural pins before verified-load observations and retries are connected."""
import json

from openace.coordinator.load_verification import (
    FAIL_RETRYABLE_FEED, FAIL_SAFETY, LoadVerification, RetryableFeedFailure,
    SafetyLoadFailure, VERIFY_DISABLED, VERIFY_FAILED, VERIFY_PASSED,
    VERIFY_UNSUPPORTED, VERIFY_UNVERIFIED, classify_load_verification)
from openace.interfaces.types import (ASSIST_BUFFER, AssistCaps, AssistUse, BurstWindowResult,
                                      CounterSamplingCaps, EventKind, FinishLoadReport)
from openace.model.loaded import Evidence
from openace.model.topology import Destination
from tests.coordinator.test_measure_path import assist_probe, assist_ready


def test_contract_values_and_dtos_are_plain_dormant_data():
    assert (AssistUse.UNLOADED_PROBE, AssistUse.REGULATED_PULL) == (
        "unloaded_probe", "regulated_pull")
    assert FinishLoadReport(12.5, True, "target-counter") == FinishLoadReport(
        extruded_mm=12.5, complete=True, source="target-counter")
    verification = LoadVerification(2, 5, VERIFY_FAILED, 80.0, 24.0, 3.0,
                                    "activity", 1, 0, "below threshold")
    assert verification.status() == {
        "attempt": 2, "of": 5, "verdict": "failed", "extruded_mm": 80.0,
        "required_mm": 24.0, "ace_lower_bound_mm": 3.0,
        "sampler_verdict": "activity", "gaps": 1, "reset_epochs": 0,
        "reason": "below threshold",
    }
    retry = RetryableFeedFailure("arrival", "no progress")
    safety = SafetyLoadFailure("stop", "unconfirmed")
    assert retry.kind == FAIL_RETRYABLE_FEED and retry.retryable
    assert safety.kind == FAIL_SAFETY and not safety.retryable


def test_current_adaptive_probe_observation_shape_is_pinned(rig):
    coordinator, _printer, _unit = assist_ready(rig)
    destination = Destination("h0", "ace0", 1)
    trial = coordinator.current_trial()
    result = coordinator._adaptive_assist_probe(
        destination, trial.op, 0, time_s=.1,
        frozen=coordinator._adaptive_freeze(destination), require_park=False)
    assert set(result) == {"arrived", "contact", "travel_mm", "reason", "sub", "telemetry"}
    assert result["reason"] == "" and result["travel_mm"] == 10.0
    observation = result["telemetry"]
    assert {k: observation[k] for k in ("unit", "session", "op_id", "status", "travel_mm")} == {
        "unit": "ace0", "session": 1, "op_id": result["sub"],
        "status": "measured", "travel_mm": 10.0,
    }


def test_current_measure_probe_observation_shape_is_pinned(rig):
    coordinator, _printer, _unit = assist_ready(rig)
    outcome = assist_probe(coordinator, probe_time_s=1)
    assert outcome.ok, outcome.reason
    assist = coordinator.current_trial().assist_observation
    observation = assist["telemetry"]
    assert observation["status"] == "measured"
    assert observation["travel_mm"] == 10.0
    assert observation["unit"] == "ace0" and observation["op_id"] == assist["op_id"]


def test_finish_load_event_and_public_status_shape_are_unchanged(rig):
    printer = rig["printer"]
    events = []
    printer.subscribe(events.append)
    reply = printer.finish_load("h0", 42.0, "stage1:finish_load")
    assert reply.ok
    rig["clock"].advance(1.1)
    event = [e for e in events if e.op_id == "stage1:finish_load"][-1]
    assert event.kind == EventKind.ACTION_DONE
    # PrinterSim is intentionally a target without extrusion evidence until its target contract is
    # implemented; its old event remains the compatibility shape used by non-ZR targets.
    assert json.dumps(event.data, sort_keys=True, separators=(",", ":")) == \
        '{"head":"h0","op":"finish_load"}'
    assert "load_verify" not in rig["coord"].adaptive_status
    assert "load_verify" not in rig["coord"].buffer_status()


def test_successful_load_hands_assist_owner_off_from_selection(rig):
    coordinator, unit = rig["coord"], rig["unit"]
    from openace.interfaces.types import ASSIST_BUFFER, AssistCaps
    unit.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True))
    coordinator.config.print_active = lambda: True
    outcome = coordinator.select_tool(0)
    assert outcome.ok, outcome.reason
    owner = coordinator.buffer_owners["h0"]
    assert owner.abort_scope is None
    assert owner.state == "enabled" and owner.destination == Destination("h0", "ace0", 0)
    status = owner.status().as_dict()
    assert status["id"] == owner.owner_id and status["head"] == "h0"
    assert status["unit"] == "ace0" and status["slot"] == 0


def test_failed_finish_load_cleans_operation_and_resume_preserves_current_contract(rig):
    coordinator, printer = rig["coord"], rig["printer"]
    printer.fail_next("finish_load")
    outcome = coordinator.select_tool(0)
    assert not outcome.ok and outcome.stage == "finish_load"
    assert coordinator.loaded.get("h0").state == "unknown"
    assert not coordinator.operation_manager.statuses()
    assert not coordinator.operation_manager.reservations.all()
    assert not coordinator.buffer_owners

    # A file-originated caller records the pause after the failed selection. RESUME consumes exactly
    # that frozen retry and starts with no leaked owner, record or lease.
    destination = Destination("h0", "ace0", 0)
    coordinator.record_pause(0, destination, outcome.stage, outcome.reason)
    assert coordinator.resume() == 0
    assert coordinator.paused is None


def _burst(lower=30, verdict="verified", gaps=0, reason=""):
    return BurstWindowResult("ace0", "ace0", 1, 0, "buffer-1:start", "window", "feed",
                             0.0, 1.0, .2, 30.0, lower, lower, lower * 12, verdict,
                             (), 0, gaps, reason)


def test_single_attempt_classifier_has_all_five_public_verdicts():
    target = FinishLoadReport(100.0, True, "purge_macro")
    assert classify_load_verification(1, 5, .3, target, _burst(30)).verdict == VERIFY_PASSED
    assert classify_load_verification(1, 5, .3, target, _burst(4, "activity", 1)).verdict == VERIFY_FAILED
    assert classify_load_verification(1, 5, 0, target, None).verdict == VERIFY_DISABLED
    assert classify_load_verification(1, 5, .3, None, None).verdict == VERIFY_UNSUPPORTED
    assert classify_load_verification(1, 5, .3, target, None, "baseline timed out").verdict == VERIFY_UNVERIFIED


def test_failed_single_attempt_verification_is_published_and_fails_the_load(rig, caplog):
    caplog.set_level("INFO")
    coordinator, unit, printer = rig["coord"], rig["unit"], rig["printer"]
    unit.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True),
                 counter_sampling=CounterSamplingCaps(assist_bursts=True))
    unit.queue_assist_counter_samples(0, [(0, 0, 0), (50, 5, 5)])
    printer.finish_load_report = {"extruded_mm": 100.0, "complete": True, "source": "target"}
    coordinator.config.print_active = lambda: True
    outcome = coordinator.select_tool(0)
    # 2026-11-26: a purge the unit did not feed is a failed feed, not a committed load.
    assert not outcome.ok and outcome.stage == "finish_load" and "30 mm" in outcome.reason, outcome
    assert coordinator.load_verify == {
        "attempt": 1, "of": 1, "verdict": "failed", "extruded_mm": 100.0,
        "required_mm": 30.0, "ace_lower_bound_mm": 5.0,
        "sampler_verdict": "activity", "gaps": 0, "reset_epochs": 0,
        "reason": "ACE movement was below the verification threshold",
    }
    load = coordinator.loaded.get("h0")
    assert load.state == "unknown" and load.evidence == Evidence.IN_TRANSIT
    assert "load verification samples" in caplog.text


def test_a_feed_slice_ends_once_the_filament_has_stood_still(rig):
    """Owner, 2026-11-27: "A whole minute standing still with no movement is quite a long wait".
    The slice used to run out its full time against a stopped filament; now the unit's own reading
    holding still for `feed_stall_s` ends it, and that counts as contact."""
    coordinator, _printer, unit = assist_ready(rig)
    destination = Destination("h0", "ace0", 1)
    trial = coordinator.current_trial()
    coordinator.config.feed_stall_s = 3.0
    unit.progress_reading = 412.0                      # never changes: the filament is not moving
    started = coordinator.clock.now()
    result = coordinator._adaptive_assist_probe(
        destination, trial.op, 0, time_s=30,
        frozen=coordinator._adaptive_freeze(destination), require_park=False)
    assert result["reason"] == "" and result.get("stalled") is True and result["contact"] is True
    assert coordinator.clock.now() - started < 10      # not the 30 s slice


def test_a_moving_filament_is_not_cut_short(rig):
    coordinator, _printer, unit = assist_ready(rig)
    destination = Destination("h0", "ace0", 1)
    trial = coordinator.current_trial()
    coordinator.config.feed_stall_s = 3.0
    readings = iter(range(1, 10000))
    type(unit).progress_reading = property(lambda self: float(next(readings)))
    try:
        started = coordinator.clock.now()
        result = coordinator._adaptive_assist_probe(
            destination, trial.op, 0, time_s=8,
            frozen=coordinator._adaptive_freeze(destination), require_park=False)
    finally:
        del type(unit).progress_reading
    assert "stalled" not in result and coordinator.clock.now() - started >= 8


def test_a_pull_back_is_allowed_at_an_alternate_feed_position(rig):
    """Live 2026-11-27: at the right-side feed position every pull-back was refused with "head not
    verified at purge position", so 1.7 m stayed out and the load ended."""
    coordinator, printer, _unit = assist_ready(rig)
    destination = Destination("h0", "ace0", 1)
    frozen = coordinator._adaptive_freeze(destination)
    trial = coordinator.current_trial()
    printer.at_park = lambda head: (False, "away")
    assert "purge position" in str(coordinator._adaptive_guard(destination, trial.op, frozen, require_park=True))
    coordinator._feed_at = {"h0": 1}
    assert not coordinator._adaptive_guard(destination, trial.op, frozen, require_park=True)


def test_travel_watched_during_a_slice_is_used_when_the_stop_time_count_restarted(rig):
    """Live 2026-11-28: the ACE restarted its counter during a 30 s feed, the stop-time count said
    5 mm for about 1.4 m, and the next pull-back and arrival sums were built on it."""
    coordinator, _printer, unit = assist_ready(rig)
    destination = Destination("h0", "ace0", 1)
    trial = coordinator.current_trial()
    coordinator.config.feed_stall_s = 30.0
    readings = iter([100.0, 400.0, 800.0, 1200.0, 3.0, 5.0] + [5.0] * 1000)   # climbs, restarts, ends at 5
    type(unit).progress_reading = property(lambda self: next(readings))
    try:
        result = coordinator._adaptive_assist_probe(
            destination, trial.op, 0, time_s=6,
            frozen=coordinator._adaptive_freeze(destination), require_park=False)
    finally:
        del type(unit).progress_reading
    assert result["reason"] == ""
    assert result["travel_mm"] >= 1100 and result["stop_travel_mm"] == 10.0   # the sim's stop-time count
