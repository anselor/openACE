"""RB-34 (docs/design/2026-12-08-rb34-count-disagreement.md): the ACE 2 driver's two counts.

Hardware int-19 (2026-12-08): A4's 300 mm pull-back read motor 298 mm (3692 steps) and encoder -389 mm; a 25 %
envelope rejected the move and the swap stopped. The unit contract now carries both counts: `travel_mm` the
smaller usable count (signed), `high_mm` the larger; a torn count is reported, never credited.
"""
import copy

import pytest

from openace.drivers.telemetry import TelemetryMixin
from openace.interfaces.types import EventKind, OBS_MEASURED, OBS_REJECTED
from tests.drivers.test_ace2_driver import rig  # noqa: F401

SPM = 12.34855


def _record(r, **patch):
    """A real completed feed's telemetry record, patched (as test_ace2_contract does)."""
    r.device.insert(0)
    assert r.open().ok
    assert r.driver.feed(0, 20, 2, "feed").ok
    assert r.run(lambda: any(e.kind == EventKind.MOTION_DONE and e.op_id == "feed" for e in r.events))
    record = copy.deepcopy(r.driver.slot_report()[0]["telemetry"])
    record.update(patch)
    return record


def _a4_reverse(**over):
    patch = dict(kind="rollback", direction="rollback", requested_mm=300, decoder_mm=-389, motor_length_mm=298,
                 motor_steps=3692)
    patch.update(over)
    return patch


def test_1_a4_over_read_is_measured_with_both_counts(rig):
    """Spec test 1 (driver half): reverse 300, motor 298 (3692 steps), decoder -389 is MEASURED: travel -298 (the
    smaller), decoder -389, motor 298, high >= 389; nothing rejects it."""
    r = rig()
    obs = r.driver._observation(0, "feed", _record(r, **_a4_reverse()))
    assert obs.status == OBS_MEASURED, obs.reason
    assert obs.travel_mm == pytest.approx(-298, abs=0.5)
    assert obs.decoder_mm == -389
    assert obs.motor_mm == pytest.approx(298, abs=0.5)
    assert obs.high_mm >= 389
    assert tuple(obs.unusable_counts) == ()


def test_1_envelope_is_evidence_only_and_a_list():
    """Spec test 1 / §1 / L2: the 25 % envelope no longer invalidates the record; the counts outside it are a list
    of str (status JSON)."""
    record = {"classification": "indeterminate", "valid": False, "requested_mm": 300, "start_written_at": 1}
    TelemetryMixin._telemetry_values(record, {"feed_info": [{"steps": 3692, "length": 298, "decoder": -389}]}, 0)
    assert record["valid"] is True
    assert record["envelope_exceeded"] == ["decoder"]
    assert isinstance(record["envelope_exceeded"], list)


def test_9_refusal_passes_the_specific_reason_up(rig):
    """Spec test 9: attribution failures are still rejected, and the refusal says why (the driver's own reason
    when it marked the record invalid), not only a generic wrapper."""
    r = rig()
    obs = r.driver._observation(0, "feed", _record(r, session=999))
    assert obs.status == OBS_REJECTED
    assert obs.reason == "telemetry unit/session/identity attribution mismatch"
    r2 = rig()
    obs = r2.driver._observation(0, "feed", _record(r2, valid=False, reason="lane unavailable"))
    assert obs.status == OBS_REJECTED
    assert "lane unavailable" in obs.reason, obs.reason


def test_7_torn_decoder_credits_nothing_but_keeps_the_motor_for_hi():
    """Spec test 7 / §2.3 (H4): decoder past 2x+50 with motor 300: lo = 0 (travel 0), hi = the motor, the decoder
    reported unusable; the move is not rejected."""
    from openace.drivers.counts import combine_counts
    out = combine_counts(-80883, 300, int(300 * SPM), requested=300)
    assert out["usable"] is True
    assert out["travel_mm"] == 0.0
    assert out["high_mm"] == pytest.approx(300, abs=0.5)
    assert out["decoder_mm"] is None
    assert out["unusable_counts"] == ["decoder"]


def test_7_neither_count_usable_is_rejected():
    from openace.drivers.counts import combine_counts
    out = combine_counts(-80883, 80883, 80883 * 13, requested=300)
    assert out["usable"] is False


def test_16_motor_length_and_steps_disagree():
    """Spec test 16 (L4): length 300 against steps worth 280 mm: reported, and the motor is the larger."""
    from openace.drivers.counts import combine_counts
    out = combine_counts(290, 300, int(280 * SPM), requested=300)
    assert out["motor_counts_disagree"] is True
    assert out["motor_mm"] == pytest.approx(300, abs=0.01)


def test_17_assist_slice_is_decoder_only():
    """Spec test 17 (M4): an assist slice (requested None) credits the decoder for both lo and hi; the motor is
    evidence only."""
    from openace.drivers.counts import combine_counts
    out = combine_counts(50, 80, int(80 * SPM), requested=None)
    assert out["travel_mm"] == 50 and out["high_mm"] == 50
    assert out["motor_mm"] == pytest.approx(80, abs=0.1)


def test_25_torn_decoder_of_the_wrong_sign_is_torn_not_wrong_direction(rig):
    """Spec test 25 (N9): the per-count torn test runs before the direction test."""
    r = rig()
    obs = r.driver._observation(0, "feed", _record(r, **_a4_reverse(decoder_mm=80883, motor_length_mm=300,
                                                                     motor_steps=int(300 * SPM))))
    assert obs.status == OBS_MEASURED, obs.reason
    assert tuple(obs.unusable_counts) == ("decoder",)
    assert obs.travel_mm == 0.0
    assert obs.high_mm >= 300


def test_25_a_usable_decoder_of_the_wrong_sign_is_still_wrong_direction(rig):
    """§7.1: wrong direction still stops (a usable decoder signed against the move)."""
    r = rig()
    obs = r.driver._observation(0, "feed", _record(r, **_a4_reverse(decoder_mm=5, motor_length_mm=5,
                                                                     motor_steps=62)))
    assert obs.status == OBS_REJECTED and obs.reason == "wrong telemetry direction"


def test_26_motion_done_guard_raises_hi_to_the_command_only():
    """Spec test 26 (N5): a joint counter restart on a move the ACE reported done: hi = the command; lo unchanged.
    A stopped move gets no such guard."""
    from openace.drivers.counts import combine_counts
    done = combine_counts(-118, 120, int(120 * SPM), requested=300, done=True)
    assert done["travel_mm"] == -118
    assert done["high_mm"] == 300
    stopped = combine_counts(-118, 120, int(120 * SPM), requested=300, done=False)
    assert stopped["high_mm"] == pytest.approx(120, abs=0.5)
