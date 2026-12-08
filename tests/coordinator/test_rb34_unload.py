"""RB-34 (docs/design/2026-12-08-rb34-count-disagreement.md): the unload's ACE pull-back credits each bound by
the right count.

Hardware int-19 (2026-12-08): A4's 300 mm pull-back read motor 298 mm and encoder -389 mm; the 25 % envelope
rejected it ("adaptive reverse observation unavailable") and the swap held. Hub clearance and progress are
credited by the smaller count (`clearance_observed_mm`, `actual_mm`); the eject bound by the larger
(`high_mm`, `rb25c_w_max`).
"""
import json

import pytest

from openace.model.labels import slot_label
from tests.coordinator.test_adaptive_unload import recipe

SPM = 12.34855


def rev(decoder, motor):
    return dict(decoder_mm=-abs(decoder), motor_length_mm=motor, motor_steps=int(round(motor * SPM)))


def labelled(c):
    c.config.source_label = lambda d: slot_label({"ace0": "A"}, d.unit, d.slot)


def test_1_a4_pull_back_is_accepted_and_credited_by_the_smaller_count(rig, caplog):
    """Spec test 1: reverse 300 with motor 298 / decoder -389: no failure; 298 credited; the larger kept for the
    eject side; the 1.30 ratio reported."""
    import logging
    c, u, p, r = recipe(rig)
    u.observed_reverse = rev(389, 298)
    with caplog.at_level(logging.INFO):
        why = c._adaptive_retract_source(r, "adaptive-1", "adaptive-1:source:0", 300)
    assert not why, why
    assert r["clearance_observed_mm"] == pytest.approx(298, abs=0.5)
    assert r["last_reverse_observation"]["high_mm"] >= 389
    assert "1.3" in caplog.text and "389" in caplog.text, caplog.text


def test_2_hub_clearance_is_credited_by_the_smaller_count(rig):
    """Spec test 2: an over-reading encoder never credits more clearance than the motor counted. 400 asked:
    decoder 389 / motor 298, then a catch-up the motor counts at 100: clearance 398, not 519 (the decoder sum)."""
    c, u, p, r = recipe(rig)
    u.observed_reverse = [rev(389, 298), rev(130, 100)]
    why = c._adaptive_retract_source(r, "adaptive-1", "adaptive-1:source:0", 400)
    assert not why, why
    assert r["clearance_observed_mm"] == pytest.approx(398, abs=1)
    assert len([m for m in u.moves if m[0] == "retract"]) == 2


def test_3_eject_bound_sums_the_larger_count_across_commands(rig):
    """Spec test 3 (H1): through `_auto_ace_retract` with a catch-up. 400 asked: decoder 360 / motor 400, then
    decoder 52 / motor 40. The aggregate publishes the larger-count sum (452) and `rb25c_w_max` grows by it, not by
    the decoder sum (412)."""
    c, u, p, r = recipe(rig)
    u.observed_reverse = [rev(360, 400), rev(52, 40)]
    why = c._adaptive_retract_source(r, "adaptive-1", "adaptive-1:source:0", 400)
    assert not why, why
    assert len([m for m in u.moves if m[0] == "retract"]) == 2
    assert r["clearance_observed_mm"] == pytest.approx(400, abs=1)
    assert r["last_reverse_observation"]["high_mm"] == pytest.approx(452, abs=1)
    assert r["rb25c_w_max"] == pytest.approx(452, abs=1)


def test_4_wrong_direction_still_stops(rig):
    """Spec test 4 (regression): a usable decoder signed against the reverse stops, crediting nothing."""
    c, u, p, r = recipe(rig)
    u.observed_reverse = dict(decoder_mm=20, motor_length_mm=20, motor_steps=247)
    why = c._adaptive_retract_source(r, "adaptive-1", "adaptive-1:source:0", 20)
    assert why
    assert r["clearance_observed_mm"] == 0


def test_7_torn_decoder_credits_no_clearance_but_the_motor_reaches_the_eject_side(rig):
    """Spec test 7 (H4): decoder past 2x+50 with motor 300: no clearance or progress is credited; the larger count
    (the motor) still reaches the eject side."""
    c, u, p, r = recipe(rig)
    u.observed_reverse = [dict(decoder_mm=-80883, motor_length_mm=300, motor_steps=int(300 * SPM))] * 12
    why = c._adaptive_retract_source(r, "adaptive-1", "adaptive-1:source:0", 300)
    assert why                                               # no progress (evidence quoted), never success
    assert r["clearance_observed_mm"] == 0
    assert float(r.get("rb25c_w_max") or 0.0) >= 300


def test_10_under_read_regression(rig):
    """Spec test 10 (regression): decoder 0.92 x motor credits the decoder for clearance and sizes the catch-up
    from it, as at 949fa9b (300 asked: 276 read, a 24 mm catch-up read 22)."""
    c, u, p, r = recipe(rig)
    u.observed_reverse = [rev(276, 300), rev(22, 24)]
    why = c._adaptive_retract_source(r, "adaptive-1", "adaptive-1:source:0", 300)
    assert not why, why
    assert [m[2] for m in u.moves if m[0] == "retract"] == [300, 24]
    assert r["clearance_observed_mm"] == pytest.approx(298, abs=0.5)


def test_21_reverse_under_read_puts_the_motor_on_the_eject_side(rig):
    """Spec test 21: decoder 291 / motor 300 (an under-read within the 10 mm tolerance, one command): clearance
    291 (lo); `high_mm` and `rb25c_w_max` take 300 (hi), read from the aggregate, not the decoder."""
    c, u, p, r = recipe(rig)
    u.observed_reverse = rev(291, 300)
    why = c._adaptive_retract_source(r, "adaptive-1", "adaptive-1:source:0", 300)
    assert not why, why
    assert r["clearance_observed_mm"] == pytest.approx(291, abs=0.5)
    assert r["last_reverse_observation"]["high_mm"] == pytest.approx(300, abs=0.5)
    assert r["rb25c_w_max"] == pytest.approx(300, abs=0.5)


def test_19_user_text_uses_labels_and_status_is_json(rig):
    """Spec test 19: a refused pull-back names the slot by its label (no `ace0:`), and the unload status
    (with the new count fields) serializes as JSON."""
    c, u, p, r = recipe(rig)
    labelled(c)
    u.observed_reverse = dict(decoder_mm=-80883, motor_length_mm=80883, motor_steps=80883 * 13)
    why = c._adaptive_retract_source(r, "adaptive-1", "adaptive-1:source:0", 300)
    assert why
    assert "ace0:" not in str(why), str(why)
    json.dumps(c.unload_status)
    json.dumps(r.get("last_reverse_observation"))


def test_1_the_disagreement_report_names_the_commanded_length(rig, caplog):
    """Spec §4 (code review): the count-disagreement line carries the move's commanded length beside both counts."""
    import logging
    c, u, p, r = recipe(rig)
    u.observed_reverse = rev(389, 298)
    with caplog.at_level(logging.INFO):
        why = c._adaptive_retract_source(r, "adaptive-1", "adaptive-1:source:0", 300)
    assert not why, why
    line = [m for m in caplog.messages if "against motor" in m]
    assert line and "commanded 300 mm" in line[0], line
