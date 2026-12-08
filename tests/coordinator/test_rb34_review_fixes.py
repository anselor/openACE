"""RB-34 code review findings (docs/design/2026-12-08-rb34-count-disagreement.md), pinned before the fixes.

H1: a forward chunk whose encoder count was unusable is a shortfall with no evidence, never contact (hub jam:
    a phantom contact learns a false hub or ends a localization). EdgeFeedResult carries `decoder_usable`.
H2: the pair's retreat comes back by its two counts; the near track takes the larger off (eject: a run or head
    distance inflated by the counts' disagreement lets a later pull-back pass rest).
H3: a route whose two forward counts disagree is still learned (a slot like A4 never learned its route).
M1: the hub short retreat is sized from the larger forward (hub jam: too short a retreat leaves it in the hub).
M2: load records learned on the encoder alone lose their run and start-back on load (eject).
Plus a guard: a callback abort during an assisted-load probe issues nothing further.
"""
import math

import pytest

from openace.model.loaded import Evidence, HeadLoad
from openace.model.persistence import from_document, to_document
from openace.model.topology import Destination
from tests.coordinator.rig_helpers import observed_unit
from tests.coordinator.test_rb25c_rev10 import target
from tests.coordinator.test_slot_distances import A, B, distances, load_a, seed, store_for, tube_rig

SPM = 12.34855
TORN = 100000.0                     # an encoder count far past the torn-read limit (2 x 50 + 50)


# ----- H1 -------------------------------------------------------------------------------------------------
def test_h1_probe_chunk_with_a_torn_encoder_is_not_contact(rig):
    """H1 (hub jam). `_probe_chunk` (localize, RB-26 hub check) on a chunk whose encoder count is torn (decoder
    1000, motor 50): nothing measured says the filament stopped, so it is not contact. Today the edge feed's travel
    is 0 (no credit) and `_probe_chunk` reads that as contact: a phantom contact."""
    c, u, p = rig["coord"], rig["unit"], rig["printer"]
    observed_unit(u, rig["clock"])
    u.observed_feed = dict(decoder_mm=1000, motor_length_mm=50, motor_steps=617)
    u.filament_reaches_head_at_mm[0] = 10000
    c.config.path_clear_mm.clear()
    p.set_sensor("h0", False)
    p._active = "h0"
    c.operation_manager.ensure("op", "h0", "test")
    d = Destination("h0", "ace0", 0)
    out = c._probe_chunk(d, "op", 1, 50)
    assert out[3] == "", out
    assert out[2] is False, ("a torn chunk was read as contact", out)


def test_h1_edge_feed_result_reports_the_missing_evidence(rig):
    """H1. The edge feed says when a chunk had no usable encoder count (`decoder_usable` False), so its callers
    can tell a shortfall with no evidence from a stall."""
    c, u, p = rig["coord"], rig["unit"], rig["printer"]
    observed_unit(u, rig["clock"])
    u.observed_feed = dict(decoder_mm=1000, motor_length_mm=50, motor_steps=617)
    u.filament_reaches_head_at_mm[0] = 10000
    c.operation_manager.track_slot("edge-torn", "ace0", 0)
    result = c._edge_feed(Destination("h0", "ace0", 0), "edge-torn", total_override=50, tail_override=0,
                          command_limit=1)
    assert getattr(result, "decoder_usable", None) is False, result


def test_h1_staging_never_learns_a_hub_from_torn_chunks(rig):
    """H1 (hub jam). B is staged toward A in the shared tube to learn its hub; at the merge its chunks come back
    with a torn encoder count. That is no evidence of a stall: staging must not call it one and must not learn
    a hub there (a false hub_mm later decides what is "behind the hub")."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    base = tube.u.travel_script

    def torn_at_the_merge(kind, slot, op, commanded):
        out = base(kind, slot, op, commanded)
        if (kind == "feeding" and slot == 1 and ":stage:" in op and isinstance(out, (int, float))
                and float(out) < abs(float(commanded or 0.0)) - 0.5):
            return {"travel_mm": TORN, "detail": {"decoder_mm": TORN, "motor_length_mm": float(out),
                                                  "motor_steps": int(round(float(out) * SPM))}}
        return out
    tube.u.travel_script = torn_at_the_merge
    c.select_tool(1)
    assert c.stage_status.get("result") != "hub", c.stage_status
    assert distances(c, store, B)[0] is None, distances(c, store, B)
    assert not tube.out_of_unit


# ----- H2 / M1: the adaptive flow's retreat ------------------------------------------------------------------
class LoHi(float):
    """A retreat answer readable both ways: as the smaller count (a float, today's `(lo, why)`) and as the pair
    `(lo, hi)` the fixed `_pair_retreat` returns."""
    def __new__(cls, lo, hi):
        value = float.__new__(cls, lo)
        value.hi = float(hi)
        return value

    def __iter__(self):
        return iter((float(self), self.hi))


def flow_rig(rig, fast=(1000.0, 1000.0), retreat=(770.0, 1000.0), plan="clear"):
    """`_adaptive_arrive_flow` for B (target) past A (occupant) on a two-slot RB-25 head, its motion stubbed: a fast
    leg of `fast` (smaller, larger) that meets contact, a pair retreat of `retreat` (smaller, larger), then a probe
    that arrives after 50 mm. Returns (c, seen): what the flow handed on."""
    c, u, p, tube, store = tube_rig(rig)
    target(p, e=1500, u=3000)                      # the occupant's E and U are known: its steps may go on
    p._active = "h0"                               # the head is picked up, as a selection leaves it
    tube.pos[0] = 1400.0                           # A in the shared tube (its plan withdrawal done)
    seen = {"arrived": [], "retreat_noted": [], "retreat_request": []}
    lo, hi = fast

    legs = []

    def fast_leg(d, op, serial, frozen):
        # The first leg meets contact. Once B is back at its start (the near track 0) the flow may run the fast
        # leg again: that one is skipped (0 mm, no contact), so the probe that follows arrives.
        legs.append(d)
        if len(legs) > 1:
            return 0.0, False, False, ""
        c.adaptive_status.setdefault("attempts", []).append(
            {"source": str(d), "fast_leg": {"travel_mm": lo, "high_mm": hi, "command_count": 1}})
        return lo, False, True, ""
    c._fast_leg = fast_leg
    probes = [dict(reason="", arrived=True, travel_mm=50.0, high_mm=50.0, contact=False, command_count=1)]
    c._adaptive_probe = lambda d, op, serial, **kw: dict(probes.pop(0))

    def pair_retreat(pb, op, timeout_s, frozen, rows, request=None, contact=True):
        seen["retreat_request"].append(request)
        pb["_actual_hi"] = pb.get("_actual_hi", 0.0) + retreat[1]
        return LoHi(*retreat), ""
    c._pair_retreat = pair_retreat
    c._adaptive_check = lambda *a, **k: ""
    c._slot_reads_empty = lambda d: False
    c._adaptive_remember_forward = lambda *a, **k: None
    real_note = c._note_target_retreat

    def note(d, mm):
        seen["retreat_noted"].append(mm)
        return real_note(d, mm)
    c._note_target_retreat = note
    c._adaptive_arrived = lambda target, occupied, recipe, rb, forward, saved, extended: \
        seen["arrived"].append(forward)
    recipe = {"source": A, "clearance_observed_mm": 1300.0, "clearance_known": True, "path_clear_mm": 1300,
              "rb25": {"plan": plan, "hub_mm": None, "head_mm": None, "purpose": "swap"}}
    return c, recipe, seen


def test_h2_pair_retreat_takes_the_larger_count_off_the_near_track(rig):
    """H2 (eject). A 1000 mm fast leg meets contact; the pair retreat comes back 1000 by the larger count and 770
    by the smaller. The near track (forward smaller less reverse larger) is then 0, so the arrival 50 mm later is
    handed on as 50 by the smaller count: the 230 mm the two counts disagree by must not inflate the learned run
    or head distance (an eject bound). The retreat is judged on its larger count."""
    c, recipe, seen = flow_rig(rig)
    c.operation_manager.ensure("op", "h0", "test")
    why = c._adaptive_arrive_flow(B, A, recipe, [B, A], "op")
    assert not why, why
    assert seen["arrived"], seen
    forward = seen["arrived"][0]
    near = forward[0] if isinstance(forward, (tuple, list)) else forward
    assert near == pytest.approx(50.0), ("the near track kept the counts' 230 mm disagreement", forward)
    assert seen["retreat_noted"] == [pytest.approx(1000.0)], seen["retreat_noted"]


def test_m1_hub_short_retreat_is_sized_from_the_larger_forward(rig):
    """M1 (hub jam). Plan "hub", blocked at its hub: the short retreat brings B back clear of the hub point. B's
    forward read 1000 by the smaller count and 1300 by the larger (an encoder over-read 1.3); where B may be is
    the larger, so the retreat is sized from it: min(max(preclear, 1300 - (hub - margin)), max(preclear, 1300))
    + spring, not from the smaller (which here gives only preclear + spring)."""
    c, recipe, seen = flow_rig(rig, fast=(1000.0, 1300.0), plan="hub")
    hub_point = 1100.0
    c._hub_point = lambda d: hub_point
    c._blocked_at_hub = lambda d, approach: True
    c._start_out = lambda d: 0.0
    c.operation_manager.ensure("op", "h0", "test")
    c._adaptive_arrive_flow(B, A, recipe, [B, A], "op")
    pre, spring, margin = float(c.config.preclear_mm), float(c.config.hub_spring_mm), float(c.config.hub_margin_mm)
    expected = int(math.ceil(min(max(pre, 1300.0 - (hub_point - margin)), max(pre, 1300.0)) + spring))
    smaller = int(math.ceil(min(max(pre, 1000.0 - (hub_point - margin)), max(pre, 1000.0)) + spring))
    assert expected != smaller
    assert seen["retreat_request"] and seen["retreat_request"][0] == expected, (seen["retreat_request"], expected)


# ----- H3: a route whose counts disagree is learned ----------------------------------------------------------
@pytest.mark.parametrize("ratio", [1.0, 1.05, 1.10, 1.30])
def test_h3_route_is_learned_whatever_the_forward_counts_disagree_by(rig, ratio):
    """H3 (A4 never learned its route). From a clean rest, a load whose encoder reads `ratio` x the motor: exactness
    is judged on the start's uncertainty only, so `head_mm` is learned at every ratio as the smaller count's run
    (the real 1650), and `head_hi_mm` as the larger's (1650 x ratio)."""
    c, u, p, tube, store = tube_rig(rig)
    base = tube.u.travel_script

    def over_read(kind, slot, op, commanded):
        out = base(kind, slot, op, commanded)
        if kind == "feeding" and slot == 0 and isinstance(out, (int, float)) and ratio != 1.0:
            real = float(out)
            return {"travel_mm": real * ratio, "detail": {"decoder_mm": real * ratio, "motor_length_mm": real,
                                                          "motor_steps": int(round(real * SPM))}}
        return out
    tube.u.travel_script = over_read
    load_a(c, tube)
    assert distances(c, store, A)[1] == pytest.approx(1650, abs=2), distances(c, store, A)
    assert c._head_hi(A) == pytest.approx(1650 * ratio, abs=3 + 2 * ratio), c._head_hi(A)


# ----- M2: load records learned on the encoder alone ---------------------------------------------------------
def _store_with_load(rig, marked):
    store = store_for(rig)
    ident = rig["coord"].identities.get("ace0:0")
    store.loaded.set("h0", HeadLoad.loaded(A, ident, Evidence.BOTH, run_mm=1650.0, start_back_mm=40.0))
    doc = to_document(store.snapshot())
    entry = doc["loads"]["h0"]
    if marked:
        entry["counts"] = 2
    else:
        entry.pop("counts", None)
    return from_document(doc).loads["h0"]


def test_m2_unmarked_load_record_drops_its_run_and_start_back(rig):
    """M2 (eject). A load record written before RB-34 (no "counts": 2) learned `run_mm` and `start_back_mm` from the
    encoder alone: on load it keeps its state but drops both (an over-read run would let U pass rest)."""
    load = _store_with_load(rig, marked=False)
    assert load.state == "loaded" and load.destination == A
    assert load.run_mm is None and load.start_back_mm is None, load


def test_m2_marked_load_record_keeps_its_run_and_start_back(rig):
    """M2. A record written by RB-34 code ("counts": 2) keeps them."""
    load = _store_with_load(rig, marked=True)
    assert load.run_mm == 1650.0 and load.start_back_mm == 40.0, load


def test_m2_new_load_records_are_marked(rig):
    """M2. Every load record RB-34 writes carries the marker."""
    store = store_for(rig)
    ident = rig["coord"].identities.get("ace0:0")
    store.loaded.set("h0", HeadLoad.loaded(A, ident, Evidence.BOTH, run_mm=1650.0))
    assert to_document(store.snapshot())["loads"]["h0"].get("counts") == 2


# ----- the closed-operation check after an assisted-load probe -----------------------------------------------
def test_closed_operation_after_assist_probe_issues_nothing_further(rig):
    """Guard (select._assist_load, `if self._closed(op): return self._closed(op)` right after the probe). A callback
    abort finishes the operation while the probe runs; the probe itself came back with a short contact (2 mm), the
    exact case that otherwise goes on to the nudge edge feed. With the check, `_assist_load` returns the closed
    reason and issues nothing more; without it, the next lines read the probe's travel and contact and call
    `_edge_feed` for the nudge, which this test sees. (Hazard: motion after the operation ended.)"""
    c, u, p, tube, store = tube_rig(rig)
    closed = {"why": ""}
    c._closed = lambda op: closed["why"]
    c._aborting = lambda op: ""
    c._fast_leg = lambda d, op, serial, frozen: (0.0, False, False, "")

    def probe(d, op, serial, **kw):
        closed["why"] = "operation finished by an abort"
        return dict(reason="", arrived=False, travel_mm=2.0, high_mm=2.0, contact=True, command_count=1)
    c._adaptive_probe = probe
    feeds = []
    c._edge_feed = lambda *a, **k: feeds.append((a, k))
    c.operation_manager.ensure("op", "h0", "test")
    why = c._assist_load(B, "op")
    assert why == "operation finished by an abort", why
    assert feeds == [], feeds
