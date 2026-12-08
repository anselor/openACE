"""RB-34 (docs/design/2026-12-08-rb34-count-disagreement.md): positions, learned distances and records.

Far ends (hub safety) add the forward's larger count and subtract the reverse's smaller; near ends and eject
bounds the opposite; progress uses the smaller. `head_mm` keeps meaning the smaller-count route and `head_hi_mm`
(optional) the larger, read only by far-side uses. Rig: test_slot_distances' tube (h0 fed by ace0 slots 0 and 1).
"""
import inspect

import pytest

from openace.coordinator.hub_check import tip_walk
from openace.interfaces.types import Observation, OBS_MEASURED
from openace.model.loaded import route_key
from tests.coordinator.rig_helpers import observed_unit
from tests.coordinator.test_slot_distances import A, B, distances, load_a, seed, tube_rig

SPM = 12.34855
F = 0.90                                   # rest_withdraw_fraction (defaults.py:40)


def wire_head_hi(c, store):
    """The binding's `head_hi_mm` callbacks, kept beside the store (`hi[route]`)."""
    hi = {}
    save = c.config.save_slot_distances

    def save_hi(d, fingerprint, hub_mm, head_mm, head_hi_mm=None):
        save(d, fingerprint, hub_mm, head_mm)
        if head_hi_mm is not None:
            hi[route_key(d.head, d.unit, d.slot)] = head_hi_mm
    c.config.save_slot_distances = save_hi

    def read_hi(d, fingerprint):
        if store.read_slot_distances(d, fingerprint)[1] is None:
            return None
        return hi.get(route_key(d.head, d.unit, d.slot))
    c.config.read_slot_head_hi = read_hi
    return hi


def over_read_feeds(tube, ratio):
    """Forward chunks whose encoder reads `ratio` x the real travel; the motor counts the real travel."""
    base = tube.u.travel_script

    def script(kind, slot, op, commanded):
        out = base(kind, slot, op, commanded)
        if kind == "feeding" and isinstance(out, (int, float)):
            real = float(out)
            return {"travel_mm": real * ratio,
                    "detail": {"decoder_mm": real * ratio, "motor_length_mm": real,
                               "motor_steps": int(round(real * SPM))}}
        return out
    tube.u.travel_script = script


# ----- learned routes (§3.2) ---------------------------------------------------------------------------------
def test_11_forward_over_read_learns_head_lo_and_head_hi(rig):
    """Spec test 11: a load from rest whose encoder over-reads 1.05 learns `head_mm` from the smaller count (the
    real 1650) and `head_hi_mm` from the larger (~1732)."""
    c, u, p, tube, store = tube_rig(rig)
    hi = wire_head_hi(c, store)
    over_read_feeds(tube, 1.05)
    load_a(c, tube)
    assert distances(c, store, A)[1] == pytest.approx(1650, abs=2)
    assert hi.get(route_key("h0", "ace0", 0)) == pytest.approx(1650 * 1.05, abs=5), hi


def test_22_run_and_reach_are_eject_bounds_from_the_smaller_count(rig):
    """Spec test 22 (N1): after the same over-reading load, the head record's `run_mm` and the route's `reach_mm`
    (and so U) use the smaller forward count, never the encoder's."""
    c, u, p, tube, store = tube_rig(rig)
    wire_head_hi(c, store)
    over_read_feeds(tube, 1.05)
    load_a(c, tube)
    load = c.loaded.get("h0")
    assert load.run_mm == pytest.approx(1650, abs=2), load
    reach = c._routes(A)[1]
    assert reach is None or reach <= 1652, reach         # (this rig learns no reach on a plain load)
    bound, _source = c._slot_bound(A, c._retract_bound(A))
    assert bound is not None and bound <= 1652, bound


# ----- reverse-derived positions (#31-#35) -------------------------------------------------------------------
def test_14_position_after_a_reverse_far_by_lo_near_by_hi(rig):
    """Spec test 14 (#35): from 1000 out, a reverse read 300 (smaller) / 390 (larger): the record's far end is
    1000 - 300; its near end 1000 - max(390, 300 / f)."""
    c, u, p, tube, store = tube_rig(rig)
    assert c._set_parked_from_reverse(B, 1000.0, 300.0, back_hi=390.0) is not False
    record = c.loaded.parked(B)
    assert record["out_mm"] == pytest.approx(700.0), record
    assert record["low_mm"] == pytest.approx(1000.0 - max(390.0, 300.0 / F)), record


# ----- tip_walk (#55) ----------------------------------------------------------------------------------------
def test_15_tip_walk_gives_far_hi_and_net_near():
    """Spec test 15: forward 300 (smaller) / 390 (larger), then a back-off 276 / 300: the farthest tip by the
    far-side counts is 390; the net by the near-side counts is 300 - 300 = 0."""
    rows = [{"probe": {"travel_mm": 300.0, "high_mm": 390.0}},
            {"backoff": {"actual_mm": 276.0, "high_mm": 300.0}}]
    far, near = tip_walk(rows)
    assert far == pytest.approx(390.0)
    assert near == pytest.approx(0.0)


def test_20_forward_under_read_far_end_takes_the_motor():
    """Spec test 20: a forward probe whose encoder under-reads (276) against its motor (300): the far end of the
    walk adds 300."""
    far, _near = tip_walk([{"probe": {"travel_mm": 276.0, "high_mm": 300.0}}])
    assert far == pytest.approx(300.0)


def test_23_mixed_net_after_a_pull_back(rig):
    """Spec test 23: forward over-read (300 / 390) then reverse under-read (276 / 300), from a known rest start:
    the next start's far end is 390 - 276 x f; its near end 300 - max(300, 276 / f). (Assumes the rev 3b
    interface: `_rb27_after_pull_back` takes (lo, hi) pairs.)"""
    c, u, p, tube, store = tube_rig(rig)
    c._rb25_attempt = (B, 0.0, 0.0)
    c._rb27_after_pull_back(B, (300.0, 390.0), (276.0, 300.0))
    nxt = c._rb27_next_start
    assert nxt is not None and nxt[0] == B, nxt
    assert nxt[2] == pytest.approx(390.0 - 276.0 * F, abs=0.5), nxt
    assert nxt[1] <= max(0.0, 300.0 - max(300.0, 276.0 / F)) + 0.5, nxt


# ----- _fallback_floor (N7) ----------------------------------------------------------------------------------
def test_28_fallback_floor_far_stretch_capped_by_own_route(rig):
    """Spec test 28 (N7): the other slot's far stretch (head_hi 1650 - hub 1000 + margin 50 = 700) is capped by
    B's own `head_mm` 600."""
    c, u, p, tube, store = tube_rig(rig)
    hi = wire_head_hi(c, store)
    c.config.retract_mm = 100
    seed(c, store, A, hub=1000, head=1400)
    hi[route_key("h0", "ace0", 0)] = 1650
    seed(c, store, B, head=600)
    assert c._fallback_floor(B) == 600


# ----- F1: localize arrives at the sensor --------------------------------------------------------------------
def test_29_localize_at_the_sensor_homes_by_head_mm_with_the_hi_on_the_record(rig):
    """Spec test 29 (F1): an unknown B probed forward reaches the empty head's sensor; with head_hi - head = 300 it
    homes by `head_mm` directly; the rest record is from_mm = head_mm, from_hi_mm = head_hi_mm."""
    c, u, p, tube, store = tube_rig(rig)
    hi = wire_head_hi(c, store)
    seed(c, store, B, hub=1000, head=1400)
    hi[route_key("h0", "ace0", 1)] = 1700
    tube.pos[1] = 1300.0
    c.loaded.set_parked(B, None)
    p.set_sensor("h0", False)
    p._active = "h0"                                   # the head is picked up (as a selection leaves it)
    c.operation_manager.ensure("op", "h0", "test")
    why = c._localize(B, "op", 0.0, None, home=True)
    assert not why, why
    record = c.loaded.parked(B)
    assert record is not None and record.get("exact") and record.get("out_mm") == 0.0, record
    assert record.get("from_mm") == pytest.approx(1400.0), record
    assert record.get("from_hi_mm") == pytest.approx(1700.0), record
    assert tube.lowest[1] > -100 and not tube.out_of_unit


# ----- persistence (N3, M1) ----------------------------------------------------------------------------------
def test_18_fingerprint_is_v2(rig):
    """Spec test 18, superseded by rev 3c (§6): the fingerprint is the route's geometry again (`slot-distances-v1`);
    the counting rule is the record's own "counts" marker (test_rb34_rev3c tests 1-2)."""
    c = rig["coord"]
    source = inspect.getsource(type(c)._slot_fingerprint)
    assert "slot-distances-v1" in source and "slot-distances-v2" not in source


def test_18_unmarked_parked_records_by_kind():
    """Spec test 18 (N3): unmarked reverse-derived records (exact+approx, bounded, near-rest with back_mm) load as
    unknown; an unmarked clear record is kept without `back_mm`; clean rest, forward-only exact and zero records
    are kept; a record marked `counts: 2` is kept as written."""
    from openace.model.persistence import _parked_from

    def rec(slot, **kw):
        out = {"head": "h0", "unit": "ace0", "slot": slot}
        out.update(kw)
        return out
    records = {
        "h0<-ace0:0": rec(0, out_mm=700.0, exact=True, approx=True, low_mm=600.0),
        "h0<-ace0:1": rec(1, out_mm=700.0, exact=False, low_mm=600.0),
        "h0<-ace0:2": rec(2, out_mm=0.0, exact=True, back_mm=900.0, from_mm=1000.0),
        "h0<-ace0:3": rec(3, out_mm=None, exact=False, clear=True, back_mm=120.0),
        "h1<-ace0:0": rec(0, out_mm=0.0, exact=True, clean=True),
        "h1<-ace0:1": rec(1, out_mm=500.0, exact=True),
        "h1<-ace0:2": rec(2, out_mm=0.0, exact=True),
        "h1<-ace0:3": rec(3, out_mm=700.0, exact=True, approx=True, low_mm=600.0, counts=2),
    }
    for key in ("h1<-ace0:0", "h1<-ace0:1", "h1<-ace0:2", "h1<-ace0:3"):
        records[key]["head"] = "h1"
    got = _parked_from(records)
    for key in ("h0<-ace0:0", "h0<-ace0:1", "h0<-ace0:2"):
        assert got[key]["out_mm"] is None and not got[key].get("exact"), (key, got[key])
        assert "low_mm" not in got[key] and "back_mm" not in got[key], (key, got[key])
    assert got["h0<-ace0:3"].get("clear") is True and "back_mm" not in got["h0<-ace0:3"], got["h0<-ace0:3"]
    assert got["h1<-ace0:0"].get("clean") is True and got["h1<-ace0:0"]["out_mm"] == 0.0
    assert got["h1<-ace0:1"]["out_mm"] == 500.0 and got["h1<-ace0:1"]["exact"] is True
    assert got["h1<-ace0:2"]["out_mm"] == 0.0 and got["h1<-ace0:2"]["exact"] is True
    assert got["h1<-ace0:3"]["out_mm"] == 700.0 and got["h1<-ace0:3"]["low_mm"] == 600.0


# ----- F2: a torn encoder on a forward edge feed -------------------------------------------------------------
def test_24_torn_forward_chunks_end_on_budget_never_contact(rig):
    """Spec test 24 (N4, F2): an edge feed whose every chunk has a torn encoder count (motor 50 per chunk) records
    neither progress nor no progress: it ends BUDGET_EXHAUSTED, never contact, crediting nothing."""
    from openace.coordinator.typed_failure import OutcomeClass as C
    from openace.model.topology import Destination
    c, u, p = rig["coord"], rig["unit"], rig["printer"]
    observed_unit(u, rig["clock"])
    u.observed_feed = dict(decoder_mm=1000, motor_length_mm=50, motor_steps=617)
    u.filament_reaches_head_at_mm[0] = 10000
    c.config.feed_to_sensor_mm = 300
    c.operation_manager.track_slot("edge-torn", "ace0", 0)
    result = c._edge_feed(Destination("h0", "ace0", 0), "edge-torn")
    assert not result.ok
    assert len(result.attempts) >= 5, result.attempts
    assert not result.contact, result.reason
    assert C.BUDGET_EXHAUSTED in result.classes and C.NO_PROGRESS not in result.classes, result.classes
    assert not result.travel_mm


# ----- F3: capture is decoder-only ---------------------------------------------------------------------------
def test_30_capture_credits_the_decoder_only(rig):
    """Spec test 30 (F3): a capture move (the extruder pulls while the ACE feeds) credits the encoder; the motor is
    evidence only. Decoder 60 / motor 40: the capture's travel is 60, where any other feed credits 40."""
    c, u = rig["coord"], rig["unit"]
    session = u.snapshot().session
    obs = Observation("ace0", session, 0, "cap-1", OBS_MEASURED, travel_mm=40.0, high_mm=60.0, decoder_mm=60.0,
                      motor_mm=40.0)
    c._observations[("ace0", session, "cap-1")] = obs
    assert c._measured_travel("ace0", session, "cap-1")[0] == 40.0
    assert c._measured_travel("ace0", session, "cap-1", decoder_only=True)[0] == 60.0
    source = inspect.getsource(type(c)._capture_feed)
    assert "decoder_only=True" in source, source
