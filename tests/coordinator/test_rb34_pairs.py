"""RB-34 (docs/design/2026-12-08-rb34-count-disagreement.md): the swap pair's reverse accounts.

The pair's sized reverses read each move's raw encoder and motor counts (the ratio table) and credit the smaller
for progress and B's far end, the larger for its near end; no-progress stops after 2 in a row and quotes both
counts. Rig: test_rb25c_rev10's int-15 tube (h0 fed by ace0 slots 0 and 1); B = slot 1.
"""
import pytest

from openace.coordinator.pair_bounds import START_CLEAR, reverse_counts
from tests.coordinator.test_rb25c_rev10 import int15
from tests.coordinator.test_slot_distances import B, seed


def move(lo, hi, decoder, motor, reason=""):
    """One back-off result in both forms (the RB-34 fields and the base's `telemetry.detail`)."""
    return {"actual_mm": lo, "high_mm": hi, "decoder_mm": decoder, "motor_mm": motor, "decoder_usable": True,
            "reason": reason, "telemetry": {"detail": {"motor_length_mm": motor}}}


def stub_moves(c, moves):
    sent = []

    def once(d, op, index, mm, frozen, require_clear=True, rollback=False, timeout_s=None):
        sent.append(mm)
        return dict(moves.pop(0) if len(moves) > 1 else moves[0])
    c._adaptive_backoff_once = once
    c._adaptive_freeze = lambda d: {}
    return sent


def run_sized(c, remaining_mm, rows=None):
    counts = {"n": 0}

    def account(*_args):
        counts["n"] += 1
    return c._sized_reverse(B, "op", "test", lambda: remaining_mm, account, require_clear=False,
                            rows=rows, row_key="retreat") if rows is not None else \
        c._sized_reverse(B, "op", "test", lambda: remaining_mm, account, require_clear=False)


def test_5_no_progress_stop_quotes_both_counts(rig):
    """Spec test 5 (M3): two reverses with decoder 0 / motor 100 stop as no progress; the text quotes the
    encoder and the motor."""
    c, u, p, tube, store = int15(rig)
    sent = stub_moves(c, [move(0.0, 100.0, 0.0, 100.0)])
    why = run_sized(c, 300.0)
    assert why and len(sent) == 2, (why, sent)
    text = str(why)
    assert "motor" in text and "100" in text, text
    assert "encoder" in text, text


def test_6_dead_motor_is_no_progress_and_quotes_both(rig):
    """Spec test 6 (M3): motor 0 / decoder 100 is no progress by the smaller count (hub-correct); the text shows
    both numbers."""
    c, u, p, tube, store = int15(rig)
    sent = stub_moves(c, [move(0.0, 100.0, 100.0, 0.0)])
    why = run_sized(c, 300.0)
    assert why and len(sent) == 2, (why, sent)
    text = str(why)
    assert "100" in text and "motor" in text and "encoder" in text, text


def test_8_slot_empty_mid_reverse_stops_before_the_next_command(rig):
    """Spec test 8 (regression): the slot-empty flag is checked before every command."""
    c, u, p, tube, store = int15(rig)
    sent = stub_moves(c, [move(40.0, 40.0, 40.0, 40.0)])
    reads = {"n": 0}

    def empty(d):
        reads["n"] += 1
        return reads["n"] > 1
    c._slot_reads_empty = empty
    why = run_sized(c, 300.0)
    assert why and len(sent) == 1, (why, sent)


def test_12_reverse_counts_reads_the_raw_counts_not_the_credit():
    """Spec test 12: `reverse_counts` returns the encoder and the motor of the move (here 389 / 298), never the
    credited smaller count twice, so the ratio table sees 1.30."""
    decoder, motor = reverse_counts(move(298.0, 389.0, 389.0, 298.0), 300)
    assert decoder == pytest.approx(389) and motor == pytest.approx(298)
    assert decoder / motor == pytest.approx(1.305, abs=0.01)


def test_12_pair_rows_carry_lo_and_hi(rig):
    """Spec test 12: the pair's rows give `actual_mm` = lo and `high_mm` = hi (one meaning of `actual_mm`)."""
    c, u, p, tube, store = int15(rig)
    stub_moves(c, [move(298.0, 389.0, 389.0, 298.0)])
    rows = []
    c._sized_reverse(B, "op", "test", (lambda left=[300.0]: left.pop() if left else 0.0),
                     lambda *a: None, require_clear=False, rows=rows, row_key="retreat")
    assert rows, rows
    row = rows[0]["retreat"]
    assert row["actual_mm"] == pytest.approx(298) and row["high_mm"] == pytest.approx(389), row


def test_13_pair_record_b_uses_net_far(rig):
    """Spec test 13 (#29): B's record after a pair with an over-reading decoder: behind its start by the reverse's
    smaller count less the forward's larger (250 - 130 = 120), not by the decoder (325 - 100 = 225)."""
    c, u, p, tube, store = int15(rig)
    c._rb25c_start = (B, START_CLEAR, 100.0)
    pb = {"_b": B, "forward": 100.0, "forward_lo": 100.0, "forward_hi": 130.0, "rev_min": 250.0,
          "rev_max": 325.0, "rev_dec": 325.0, "_actual": 325.0, "_reported": set(), "anomalies": []}
    c._pair_record_b(pb)
    assert pb["_b_back"] == pytest.approx(220.0), pb


def test_27_pair_floor_uses_the_records_larger_count(rig):
    """Spec test 27 (N8): F = min(80, U_B - back_hi_mm) from the record's larger count; no ratio is needed when
    the record has it (the base needed a measured ratio and gave 0)."""
    c, u, p, tube, store = int15(rig)
    seed(c, store, B, hub=161, head=1400)
    c.loaded.set_parked(B, None, clear=True, back_mm=100.0, back_hi_mm=130.0)
    c._rb25c_start = (B, START_CLEAR, 100.0, 130.0)
    assert c._r_max(B) is None
    assert c._pair_floor(B) == pytest.approx(80.0)
