"""RB-34 rev 3c (docs/design/2026-12-08-rb34-count-disagreement.md §6 rev 3c, §6.1, §6.2): which persisted distances
survive the counting-rule change, and the RB-25C fallback order.

Live int-20 (2026-12-09, Head 2): the slot-distances-v2 fingerprint bump made A4's `clear_mm` 1456 unreadable, the
unload fell back to the 900 mm `retract_mm` floor, and A4's tail stayed in the shared tube (hub jam). Rev 3c: the
fingerprint describes geometry only again (v1); the counting rule is a per-record marker (`"counts": 2`); an
unmarked record keeps its hub-side `clear_mm` (re-applied as `clear_mm / f`) and drops its forward-learned
`hub_mm`, `head_mm` and `reach_mm`; a route with nothing measured falls back to the target's E before
`retract_mm`.

Rev 3d (§6.3-§6.5, review B1-B4): the /f lives in the store (an unmarked `clear_mm` reads as ceil(W / 0.90) and
is stored so when the record is next written); U on the larger count stops every withdrawal; the found-at-the-
sensor withdrawal is bounded; an Unload keeps plan "clear" while the hub is unknown.

Rig: test_slot_distances' tube (h0 fed by ace0 slots 0 and 1, labelled A1 / A2). The printer's Head 2 records
(`h1<-ace0:3` for A4) are written here on this rig's routes; the records' shape is what matters.
"""
import hashlib
import math

import pytest

from openace.model.loaded import Evidence, HeadLoad, route_key
from openace.model.persistence import from_document, to_document
from tests.coordinator.test_rb25c_rev10 import extend, labelled, swap_rig, target
from tests.coordinator.test_slot_distances import A, B, load_a, seed, store_for, tube_rig

F = 0.90                                   # rest_withdraw_fraction (defaults.py:40)
A4_CLEAR = int(math.ceil(1456 / F))        # 1618: the unmarked clear_mm 1456 as the store reads it (B3)
U_A4 = 1525.0                              # route_mm 1625 - FEEDER_GRIP_MARGIN_MM 100


def v1_fingerprint(c, d):
    """The route's geometry fingerprint as it was before RB-34 (and is again under rev 3c)."""
    key = "%s:%d" % (d.unit, d.slot)
    settings = (c.config.source_settings or {}).get(key, {}) or {}
    geometry = sorted((name, value) for name, value in settings.items()
                      if name in ("feeder_hold_mm", "feeder_to_inlet_mm"))
    unit = c.units.get(d.unit)
    value = ("slot-distances-v1", (d.unit, int(d.slot), d.head), repr(c.topology.heads.get(d.head)),
             repr(c.topology.units.get(d.unit)), c._unit_identity(unit) if unit is not None else "",
             tuple(geometry))
    return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()


def a4_record(d, fingerprint, marked=False, **over):
    """The printer's A4 route record (`h1<-ace0:3`, int-20), on the rig's route `d`."""
    record = {"head": d.head, "unit": d.unit, "slot": d.slot, "hub_mm": 161, "head_mm": None,
              "fingerprint": fingerprint, "clear_mm": 1456, "reach_mm": 1649}
    record.update(over)
    if marked:
        record["counts"] = 2
    return record


def load_records(store, records):
    """Load slot-distance `records` (route key -> raw entry) as a document from disk would bring them."""
    doc = to_document(store.snapshot())
    doc.setdefault("slot_distances", {}).update(records)
    store.load_document(doc)


# ----- 1: the printer's unmarked A4 record --------------------------------------------------------------------
def test_1_unmarked_record_keeps_clear_and_drops_forward_learned_fields(rig):
    """Spec test 1 (hub jam: the clear survives; eject / hub: forward-learned fields are not trusted). The printer's
    unmarked A4 record loads with `clear_mm` kept, read as ceil(1456 / 0.90) = 1618 (rev 3d B3: the /f lives in the
    store), and `hub_mm`, `head_mm`, `reach_mm` None."""
    c, u, p, tube, store = tube_rig(rig)
    fp = c._slot_fingerprint(B)
    load_records(store, {route_key(B.head, B.unit, B.slot): a4_record(B, fp)})
    assert store.read_slot_distances(B, fp) == (None, None)
    assert store.read_slot_routes(B, fp) == (A4_CLEAR, None)


def test_1_marked_record_keeps_every_field(rig):
    """Spec test 1. An "as today" guard (hub jam / eject): a record written under the rule (`"counts": 2`) is read
    as written."""
    c, u, p, tube, store = tube_rig(rig)
    fp = c._slot_fingerprint(B)
    load_records(store, {route_key(B.head, B.unit, B.slot): a4_record(B, fp, marked=True, head_mm=1700,
                                                                       reach_mm=1649)})
    assert store.read_slot_distances(B, fp) == (161, 1700)
    assert store.read_slot_routes(B, fp) == (1456, 1649)


def test_1_a_rewrite_carries_the_marker(rig):
    """Spec test 1 / B3 (hub jam). The next write of the record carries `"counts": 2`, the clear as the store reads
    it (1618, so it is not divided again), and only the fields it then holds."""
    c, u, p, tube, store = tube_rig(rig)
    fp = c._slot_fingerprint(B)
    key = route_key(B.head, B.unit, B.slot)
    load_records(store, {key: a4_record(B, fp)})
    store.apply_slot_distances(store.slot_distance_candidate(B, fp, hub_mm=None, head_mm=1300))
    entry = to_document(store.snapshot())["slot_distances"][key]
    assert entry.get("counts") == 2, entry
    assert entry.get("clear_mm") == A4_CLEAR and entry.get("head_mm") == 1300, entry
    assert entry.get("hub_mm") is None and entry.get("reach_mm") is None, entry


# ----- 2: the fingerprint is geometry only again --------------------------------------------------------------
def test_2_fingerprint_is_v1_and_a_v1_record_is_read(rig):
    """Spec test 2 (hub jam). The fingerprint string is "slot-distances-v1" again, so a record learned before RB-34
    on an unchanged route is read: its clear comes back as the store reads it (1618), its reach does not."""
    c, u, p, tube, store = tube_rig(rig)
    assert c._slot_fingerprint(B) == v1_fingerprint(c, B)
    load_records(store, {route_key(B.head, B.unit, B.slot): a4_record(B, v1_fingerprint(c, B))})
    assert c._routes(B) == (A4_CLEAR, None), c._routes(B)


# ----- 3: hub-safety table ------------------------------------------------------------------------------------
LEARN = [0.92, 1.0, 1.3]
APPLY = [1.0, 1.3]


@pytest.mark.parametrize("r_apply", APPLY)
@pytest.mark.parametrize("r_learn", LEARN)
def test_3_reapplied_clear_never_withdraws_less_than_cleared(rig, r_learn, r_apply):
    """Spec test 3 (hub jam). An unmarked `clear_mm` W = 1300 was the encoder sum when the passage proved the slot
    clear; it had really moved R = W / r_learn. Re-applied with the encoder reading r_apply x the motor (the
    motor is the true travel), the true withdrawal is never less than R: the unmarked clear is applied as W / f.
    (r_learn 1.0 and 1.3 are "as today" guards: the face value already covers them; 0.92 needs the / f.)"""
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1650.0, 1: 1400.0}, hub_at={0: 412.0, 1: 380.0}, b_pos=300.0)
    seed(c, store, B, hub=380)
    key = route_key(A.head, A.unit, A.slot)
    entry = dict(store.slot_distances.get(key) or {"head": A.head, "unit": A.unit, "slot": A.slot,
                                                   "fingerprint": c._slot_fingerprint(A)})
    entry.update(clear_mm=1300, hub_mm=None, head_mm=None)
    entry.pop("counts", None)
    entry.pop("reach_mm", None)
    load_records(store, {key: entry})
    tube.rev[0] = [(r_apply, "motor")]
    true_back = []
    base = tube.u.travel_script

    def watch(kind, slot, op, commanded):
        if kind == "retracting" and slot == 0 and ":path:" in op:
            true_back.append(abs(float(commanded or 0.0)))      # the motor (true travel) = the command here
        return base(kind, slot, op, commanded)
    tube.u.travel_script = watch
    c.select_tool(1)
    cleared = 1300.0 / r_learn
    assert sum(true_back) >= cleared - 5.0, (sum(true_back), cleared, c._selection_unload_recipe.get("path_clear_mm"))
    assert not tube.out_of_unit


# ----- 4 / 8: plan "clear" from an unmarked clear_mm, stopped by U on the larger count --------------------
def plan_clear_rig(rig, clear_entry, ratio=1.28):
    """A swap A1 -> A2 on swap_rig; A1's route record is `clear_entry` (written over the rig's own); A1's reverse
    encoder reads `ratio` x its motor, the motor being the true travel; U = route_mm 1625 - 100 = 1525. Returns the
    rig and the per-command (true, larger) counts of A1's plan withdrawal."""
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1650.0, 1: 1400.0}, hub_at={0: 412.0, 1: 380.0}, b_pos=300.0)
    labelled(c)
    target(p, routes={"A1": 1625})
    seed(c, store, B, hub=380)
    key = route_key(A.head, A.unit, A.slot)
    entry = {"head": A.head, "unit": A.unit, "slot": A.slot, "fingerprint": c._slot_fingerprint(A)}
    entry.update(clear_entry)
    load_records(store, {key: entry})
    tube.rev[0] = [(ratio, "motor")]
    moves = []
    base = tube.u.travel_script

    def watch(kind, slot, op, commanded):
        if kind == "retracting" and slot == 0 and ":path:" in op:
            true = abs(float(commanded or 0.0))
            moves.append((true, true * ratio))
        return base(kind, slot, op, commanded)
    tube.u.travel_script = watch
    planned = []
    plan = c._plan_withdrawal

    def spy(recipe, a, purpose):
        out = plan(recipe, a, purpose)
        if a == A:
            planned.append((recipe.get("rb25", {}).get("plan"), recipe.get("path_clear_mm")))
        return out
    c._plan_withdrawal = spy
    c.planned = planned
    return c, tube, moves


def test_4_unmarked_clear_target_by_lo_stops_at_u_on_the_larger_count(rig):
    """Spec test 4 (hub jam / eject). Plan "clear" from A1's unmarked `clear_mm` 1456: the target is 1618 by the
    smaller count. A1's encoder over-reads 1.28, so U = 1525 on the larger count binds first: the true withdrawal
    is about 1525 / 1.28 = 1191, never 1525 (B1), and A1 never leaves its unit."""
    c, tube, moves = plan_clear_rig(rig, {"clear_mm": 1456})
    start = tube.pos[0]
    c.select_tool(1)
    assert c.planned and c.planned[0] == ("clear", A4_CLEAR), c.planned
    true = sum(m[0] for m in moves)
    larger = sum(m[1] for m in moves)
    assert larger <= U_A4 + 0.5, (larger, moves)
    assert true == pytest.approx(U_A4 / 1.28, abs=8.0), (true, moves, start)
    assert not tube.out_of_unit, tube.lowest


def test_8_plan_clear_stops_when_the_larger_count_reaches_u(rig):
    """Spec test 8 (B1; eject). A marked `clear_mm` 1700 (past U) at a 1.28 encoder over-read: the plan withdrawal
    stops when the larger count's sum reaches U 1525 (commands sized from the larger room / r_max), so the true
    withdrawal is about 1191, never 1525 by the smaller count."""
    c, tube, moves = plan_clear_rig(rig, {"clear_mm": 1700, "counts": 2})
    c.select_tool(1)
    true = sum(m[0] for m in moves)
    larger = sum(m[1] for m in moves)
    assert larger <= U_A4 + 0.5, (larger, moves)
    assert true == pytest.approx(U_A4 / 1.28, abs=8.0), (true, moves)
    w_max = (c._selection_unload_recipe or {}).get("rb25c_w_max")
    assert w_max is not None and w_max <= U_A4 + 0.5, w_max
    assert not tube.out_of_unit


def test_8_adaptive_clearance_step_is_sized_from_the_larger_room(rig):
    """Spec test 8 (B1; eject), at the adaptive flow's clearance step (adaptive_flow.py ~253-262). The occupant A1
    has been withdrawn 1300 by the smaller count and 1500 by the larger (U 1525, r_max 1.28): a correction step
    is at most (1525 - 1500) / 1.28 = 19 mm, so the larger count never passes U; today the step is sized from the
    smaller count's room (1525 - 1300 = 225)."""
    c, u, p, tube, store = tube_rig(rig)
    c.config.path_clear_mm["ace0:1"] = 50          # A2 not an RB-25 route: no pair, the plain clearance steps
    c._note_reverse(A, 100, 128.0, 100.0)
    assert c._r_max(A) == pytest.approx(1.28)
    recipe = {"source": A, "clearance_observed_mm": 1300.0, "clearance_high_mm": 1500.0, "rb25c_w_max": 1500.0,
              "rb25c_cap": U_A4, "rb25c_step_cap": U_A4, "clearance_known": True, "path_clear_mm": 1300,
              "rb25": {"plan": "clear", "hub_mm": None, "head_mm": None, "purpose": "swap"}}
    steps = []
    probes = [dict(arrived=False, travel_mm=0.0, high_mm=0.0, contact=True)] * 6 + \
        [dict(arrived=True, travel_mm=10.0, high_mm=10.0, contact=False)]

    def probe(d, op, serial, time_s=None, frozen=None, **kw):
        step = probes.pop(0) if len(probes) > 1 else probes[0]
        p.set_sensor("h0", step["arrived"])
        return dict(step, reason="")
    c._adaptive_probe = probe

    def backoff(d, op, serial, mm, frozen=None, require_clear=True, **kw):
        p.set_sensor("h0", False)
        if d == A:
            steps.append(mm)
            return {"reason": "", "actual_mm": float(mm), "high_mm": mm * 1.28, "decoder_mm": mm * 1.28,
                    "motor_mm": float(mm), "decoder_usable": True, "commanded_mm": mm, "command_count": 1}
        return {"reason": "", "actual_mm": float(mm), "high_mm": float(mm), "commanded_mm": mm, "command_count": 1}
    c._adaptive_backoff = backoff
    c._adaptive_check = lambda *a, **k: ""
    c._slot_reads_empty = lambda d: False
    p._active = "h0"
    c.operation_manager.ensure("op", "h0", "test")
    c._adaptive_arrive_flow(B, A, recipe, [B, A], "op")
    assert steps, (steps, c.adaptive_status)
    assert all(mm <= (U_A4 - 1500.0) / 1.28 + 0.5 for mm in steps[:1]), steps
    assert 1500.0 + sum(mm * 1.28 for mm in steps) <= U_A4 + 0.5, steps


# ----- 5: fallback order --------------------------------------------------------------------------------------
def test_5_no_route_known_falls_back_to_the_targets_e(rig):
    """Spec test 5 (hub jam). No `clear_mm` and no shared stretch on the head, target E 1500: plan "expected",
    1500 by the smaller count, capped by U (route 1625 - 100 = 1525)."""
    c, u, p, tube, store = tube_rig(rig)
    labelled(c)
    target(p, e=1500, routes={"A1": 1625})
    recipe = {"source": A}
    c._plan_withdrawal(recipe, A, "swap")
    assert recipe["rb25"]["plan"] == "expected", recipe
    assert recipe["path_clear_mm"] == 1500, recipe
    assert c._rb25c_cap(recipe)[0] == pytest.approx(1525.0), recipe


def test_5_a_target_without_e_falls_to_retract_mm(rig):
    """Spec test 5. An "as today" guard (hub jam): a target that ships no E: `retract_mm` 900."""
    c, u, p, tube, store = tube_rig(rig)
    target(p)
    recipe = {"source": A}
    c._plan_withdrawal(recipe, A, "swap")
    assert recipe["rb25"]["plan"] == "fallback", recipe
    assert recipe["path_clear_mm"] == int(c.config.retract_mm) == 900, recipe


def test_5_another_slots_stretch_wins_over_e(rig):
    """Spec test 5. An "as today" guard (hub jam): another slot's measured stretch (head 1500 - hub 300 + margin
    = 1250) still wins over the target's E."""
    c, u, p, tube, store = tube_rig(rig)
    target(p, e=1500)
    seed(c, store, B, hub=300, head=1500)
    recipe = {"source": A}
    c._plan_withdrawal(recipe, A, "swap")
    assert recipe["rb25"]["plan"] == "fallback", recipe
    assert recipe["path_clear_mm"] == 1500 - 300 + int(c.config.hub_margin_mm), recipe


# ----- 6: an in-transit load record's fed_mm ------------------------------------------------------------------
def _in_transit(rig, marked, fed=350.0):
    store = store_for(rig)
    ident = rig["coord"].identities.get("ace0:0")
    assert store.loaded.mark_in_transit("h0", A, ident) is not False
    store.loaded.set_fed("h0", A, fed)
    doc = to_document(store.snapshot())
    entry = doc["loads"]["h0"]
    assert entry.get("fed_mm") == fed, entry
    if marked:
        entry["counts"] = 2
    else:
        entry.pop("counts", None)
    return from_document(doc).loads["h0"]


def test_6_unmarked_in_transit_record_drops_fed_mm(rig):
    """Spec test 6 (eject). `fed_mm` is forward-learned "how far it is out" and sizes a pull-back: on an unmarked
    record it is dropped; the record (in transit, A1) stands."""
    load = _in_transit(rig, marked=False)
    assert load.moving and load.destination == A, load
    assert load.fed_mm is None, load


def test_6_marked_in_transit_record_keeps_fed_mm(rig):
    """Spec test 6. An "as today" guard (eject): a marked record keeps its `fed_mm`."""
    load = _in_transit(rig, marked=True)
    assert load.fed_mm == 350.0, load


# ----- 7: the int-20 replay -----------------------------------------------------------------------------------
def test_7_int20_replay_withdraws_a4_under_clear_to_u_before_a1_is_fed(rig):
    """Spec test 7 (hub jam / eject). The printer's state after int-20, on this rig: A4 (slot 1, labelled A2 here)
    parked unknown with back 892 / 1142 (marked), its unmarked v1 route record (clear 1456, hub 161, reach 1649),
    its tip ~892 mm back from the sensor, still in the shared tube; the head's record in transit for A1 (slot 0),
    fed 0, marked. T1 (select A1): A4 is located, the selection re-plans as a swap from A4, and A4 is withdrawn
    under plan "clear" (1456 / f by the smaller count) up to U (route 1625 - 100 = 1525 on the larger; its encoder
    over-reads 1.28) before A1 is fed. A1 is never fed while A4 is short of both its target and U; A4 never leaves
    its unit. (Staging feeds, which learn A1's hub by stalling against A4 by design, are not "A1 fed".) (The rig's shared stretch, merge to sensor, is 1140 mm: what cleared at int-19, 1456 / 1.28.)"""
    head_at, hub_at = {0: 1600.0, 1: 1300.0}, {0: 460.0, 1: 160.0}
    c, u, p, tube, store = tube_rig(rig, head_at=head_at, hub_at=hub_at, under_read=1.0)
    extend(tube, occupant=1)
    tube.check_occupant = False
    tube.rev[1] = [(1.28, "motor")]
    labelled(c)
    target(p, e=1500, routes={"A2": 1625})
    load_records(store, {route_key(B.head, B.unit, B.slot): a4_record(B, v1_fingerprint(c, B))})
    tube.pos[0] = 0.0
    tube.pos[1] = head_at[1] - 892.0
    c.loaded.set_parked(B, None, back_mm=892.0, back_hi_mm=1142.0)
    assert c.loaded.mark_in_transit("h0", A, c.identities["ace0:0"]) is not False
    c.loaded.set_fed("h0", A, 0.0)
    p.set_sensor("h0", False)
    b_lo, b_hi = [], []
    at_first_a_feed = []
    base = tube.u.travel_script

    def watch(kind, slot, op, commanded):
        if kind == "feeding" and slot == 0 and ":stage:" not in op and not at_first_a_feed:
            at_first_a_feed.append((tube.pos[1], sum(b_lo), sum(b_hi)))
        if kind == "retracting" and slot == 1:
            asked = abs(float(commanded or 0.0))
            b_lo.append(asked)
            b_hi.append(asked * 1.28)
        return base(kind, slot, op, commanded)
    tube.u.travel_script = watch
    out = c.select_tool(0)
    assert not tube.out_of_unit, (tube.out_of_unit, tube.lowest)
    recipe = c._selection_unload_recipe or {}
    assert (recipe.get("rb25") or {}).get("plan") == "clear", (recipe, out.reason)
    assert at_first_a_feed, (out.reason, c.adaptive_status)
    b_pos, lo, hi = at_first_a_feed[0]
    assert lo >= 1456 / F - 10 or hi >= 1525 - 10, ("A1 fed while A4 was short of its target and U", lo, hi)
    assert b_pos <= hub_at[1] + 0.5, ("A4's tail still in the hub when A1 was fed", b_pos)
    assert out.ok, out.reason


# ----- 9: the found-at-the-sensor withdrawal is bounded (B2) --------------------------------------------------
def found_rig(rig, routes):
    """The int-20 Unload state on this rig: A4 (slot 1, labelled A2) parked unknown, its tip 892 back from the
    sensor in the shared tube, its unmarked route record (clear 1456, hub 161, reach 1649) on its current
    fingerprint; the head's record in transit for A1 (slot 0), fed 0. A4's reverse encoder reads 1.28 x its motor
    (the true travel)."""
    head_at, hub_at = {0: 1600.0, 1: 1300.0}, {0: 460.0, 1: 160.0}
    c, u, p, tube, store = tube_rig(rig, head_at=head_at, hub_at=hub_at, under_read=1.0)
    extend(tube, occupant=1)
    tube.check_occupant = False
    tube.rev[1] = [(1.28, "motor")]
    labelled(c)
    target(p, routes=routes)
    load_records(store, {route_key(B.head, B.unit, B.slot): a4_record(B, c._slot_fingerprint(B))})
    tube.pos[0] = 0.0
    tube.pos[1] = head_at[1] - 892.0
    c.loaded.set_parked(B, None, back_mm=892.0, back_hi_mm=1142.0)
    assert c.loaded.mark_in_transit("h0", A, c.identities["ace0:0"]) is not False
    c.loaded.set_fed("h0", A, 0.0)
    p.set_sensor("h0", False)
    p._active = "h0"
    moves = []
    base = tube.u.travel_script

    def watch(kind, slot, op, commanded):
        if kind == "retracting" and slot == 1:
            true = abs(float(commanded or 0.0))
            moves.append((op, true, true * 1.28))
        return base(kind, slot, op, commanded)
    tube.u.travel_script = watch
    return c, tube, moves


def test_9_unload_found_at_sensor_withdraws_only_to_u_on_the_larger_count(rig):
    """Spec test 9 (B2; eject). An Unload in the int-20 state: A4 is located at the sensor while A1 is stranded,
    and is withdrawn by `_found_withdrawal_mm` (its clear, 1618, with no reach). That withdrawal stops when the
    larger count reaches U (route 1625 - 100 = 1525): about 1191 true, never the whole clear by the smaller count
    (which would take A4 out of its 1300 mm route). Rev 3e S1: each command is sized min(step, (U - larger sum) /
    r_max), floored at 5 mm, the first (no ratio seen yet) at most 50 / 1.3, so at 1.28 the larger count ends at
    most U + 5."""
    # A1's route is shipped as on the printer (route_mm A1 1600): its own withdrawal after the swap is then bounded
    # by its U. Without it, A1's fallback is A4's adjusted clear (1618) past A1's 1600 mm route: the pre-existing
    # RB-25C stretch fallback with no U, recorded as an open item in the spec (§6.5).
    c, tube, moves = found_rig(rig, routes={"A1": 1600, "A2": 1625})
    c.unload_head("h0")
    found = [m for m in moves if ":found" in m[0]]
    assert found, moves
    assert found[0][1] <= 50.0 / 1.3 + 0.5, found
    assert sum(m[2] for m in found) <= U_A4 + 5.0, found
    assert not tube.out_of_unit, (tube.out_of_unit, tube.lowest)


def test_9_found_at_sensor_with_no_bound_withdraws_retract_mm_to_an_unknown_record(rig):
    """Spec test 9 (B2; eject). With no bound of any kind (no U, no marked reach or head), the found-at-the-sensor
    withdrawal is `retract_mm` (900) only, never the full clear, and A4 is recorded at an unknown point."""
    c, tube, moves = found_rig(rig, routes={})
    c.unload_head("h0")
    found = [m for m in moves if ":found" in m[0]]
    assert found, moves
    assert sum(m[1] for m in found) == pytest.approx(float(c.config.retract_mm), abs=10.0), found
    record = c.loaded.parked(B)
    assert record is not None and record.get("out_mm") is None and not record.get("clear"), record
    assert not tube.out_of_unit


# ----- 10: the /f is stored once (B3) ------------------------------------------------------------------------
def test_10_rewrite_for_another_field_stores_the_adjusted_clear(rig):
    """Spec test 10 (B3; hub jam). Learning A4's hub re-writes its unmarked record: the clear is stored as the store
    reads it, 1618, under `"counts": 2` (so it is never divided again, nor stored back at 1456)."""
    c, u, p, tube, store = tube_rig(rig)
    key = route_key(B.head, B.unit, B.slot)
    load_records(store, {key: a4_record(B, c._slot_fingerprint(B), head_mm=1700, reach_mm=None)})
    c._write_distances(B, 900, 1700, "test: hub learned")
    entry = to_document(store.snapshot())["slot_distances"][key]
    assert entry.get("counts") == 2 and entry.get("clear_mm") == A4_CLEAR, entry


def test_10_a_passage_of_1600_does_not_raise_the_adjusted_clear(rig):
    """Spec test 10 (B3; hub jam). A passage that proves A4 clear after 1600 (+ nothing: known) is compared with the
    adjusted 1618, not the raw 1456: it does not raise (or lower) A4's clear."""
    c, u, p, tube, store = tube_rig(rig)
    load_records(store, {route_key(B.head, B.unit, B.slot): a4_record(B, c._slot_fingerprint(B))})
    c._rb25c_start = c._rb25c_forward = None
    c._rb25c_pending_clear = (B, 1600.0, True, True, 2048.0)
    c._rb25c_after_commit(A)
    assert c._routes(B)[0] == A4_CLEAR, c._routes(B)


# ----- 11: an Unload keeps plan "clear" while the hub is unknown (B4) ----------------------------------------
def test_11_unload_with_clear_and_head_known_and_hub_unknown_plans_clear(rig):
    """Spec test 11 (B4; hub jam). An Unload of a slot whose `clear_mm` and `head_mm` are known and whose `hub_mm`
    is not plans "clear" (parked behind the hub by the proven clearance), not "rest" (which can leave it ~310 mm
    out and call it behind an unknown hub)."""
    c, u, p, tube, store = tube_rig(rig)
    load_records(store, {route_key(B.head, B.unit, B.slot): {
        "head": B.head, "unit": B.unit, "slot": B.slot, "hub_mm": None, "head_mm": 1400, "clear_mm": 1200,
        "fingerprint": c._slot_fingerprint(B), "counts": 2}})
    assert c._distances(B) == (None, 1400) and c._routes(B)[0] == 1200
    recipe = {"source": B}
    c._plan_withdrawal(recipe, B, "rest")
    assert recipe["rb25"]["plan"] == "clear", recipe
    assert recipe["path_clear_mm"] == 1200, recipe


# ----- 12: the rev 3b fingerprint is not read ----------------------------------------------------------------
def test_12_a_v2_fingerprint_record_is_not_read(rig):
    """Spec test 12 (hub jam / eject). A record written by the rev 3b build (fingerprint "slot-distances-v2") is
    not read: rev 3c/3d's fingerprint is v1 (geometry only), and a v2 record's fields were never under the
    counting rule's marker."""
    c, u, p, tube, store = tube_rig(rig)
    v2 = v1_fingerprint(c, B)
    key = "%s:%d" % (B.unit, B.slot)
    settings = (c.config.source_settings or {}).get(key, {}) or {}
    geometry = sorted((name, value) for name, value in settings.items()
                      if name in ("feeder_hold_mm", "feeder_to_inlet_mm"))
    unit = c.units.get(B.unit)
    value = ("slot-distances-v2", (B.unit, int(B.slot), B.head), repr(c.topology.heads.get(B.head)),
             repr(c.topology.units.get(B.unit)), c._unit_identity(unit) if unit is not None else "",
             tuple(geometry))
    v2 = hashlib.sha256(repr(value).encode("utf-8")).hexdigest()
    load_records(store, {route_key(B.head, B.unit, B.slot): a4_record(B, v2, marked=True, head_mm=1700)})
    assert c._distances(B) == (None, None), c._distances(B)
    assert c._routes(B) == (None, None), c._routes(B)


# ----- 13: plan "expected" records its counts; a passage makes it CLEAR --------------------------------------
def test_13_plan_expected_then_passage_makes_it_clear_and_learns_clear_mm(rig):
    """Spec test 13 (hub jam). A1 with no route known (its distances dropped) leaves for A2 under plan "expected"
    (target E 1500 by the smaller count, capped by U 1525): it is first recorded at an unknown point with both
    counts (`back_mm` smaller, `back_hi_mm` larger); A2's arrival at the sensor is the passage, which makes A1
    CLEAR and learns its `clear_mm`."""
    c, u, p, tube, store = tube_rig(rig, under_read=1.0)
    labelled(c)
    target(p, e=1500, routes={"A1": 1625})
    load_a(c, tube)
    store.slot_distances.pop(route_key(A.head, A.unit, A.slot), None)
    load = c.loaded.get("h0")
    c.loaded.set("h0", HeadLoad.loaded(load.destination, load.identity, load.evidence))
    seed(c, store, B, hub=980)
    writes = []
    real = c._set_parked

    def spy(d, out_mm, *args, **kw):
        if d == A:
            writes.append((out_mm, dict(kw)))
        return real(d, out_mm, *args, **kw)
    c._set_parked = spy
    out = c.select_tool(1)
    recipe = c._selection_unload_recipe
    assert recipe["rb25"]["plan"] == "expected", recipe
    unknown = [w for w in writes if w[0] is None and w[1].get("back_mm") and w[1].get("back_hi_mm")]
    assert unknown, writes
    assert out.ok, out.reason
    record = c.loaded.parked(A)
    assert record is not None and record.get("clear"), record
    assert c._routes(A)[0] is not None, c._routes(A)


# ----- 14: a U stop completes the withdrawal (S2) ------------------------------------------------------------
def test_14_t1_completes_a4s_unload_at_u_then_feeds_a1_under_the_pair(rig):
    """Spec test 14 (S2; hub jam / eject). T1 from the §6.2 printer state (test 7's rig): A4's plan "clear"
    withdrawal (1618 by the smaller count) is stopped by U 1525 on the larger count. That is a completed withdrawal,
    not a failure: the unload ends `recipe_complete` with `rb25c_bound_hit`, A4 recorded unproven, no clearance
    retry and no pause; then A1 is fed under the swap pair (a pair begins), whose 80 mm rule protects it until a
    passage proves A4 clear. (Staging feeds, which learn A1's hub against A4 by design, do not count as A1's
    load.)"""
    head_at, hub_at = {0: 1600.0, 1: 1300.0}, {0: 460.0, 1: 160.0}
    c, u, p, tube, store = tube_rig(rig, head_at=head_at, hub_at=hub_at, under_read=1.0)
    extend(tube, occupant=1)
    tube.check_occupant = False
    tube.rev[1] = [(1.28, "motor")]
    labelled(c)
    target(p, e=1500, routes={"A2": 1625})
    load_records(store, {route_key(B.head, B.unit, B.slot): a4_record(B, v1_fingerprint(c, B))})
    tube.pos[0] = 0.0
    tube.pos[1] = head_at[1] - 892.0
    c.loaded.set_parked(B, None, back_mm=892.0, back_hi_mm=1142.0)
    assert c.loaded.mark_in_transit("h0", A, c.identities["ace0:0"]) is not False
    c.loaded.set_fed("h0", A, 0.0)
    p.set_sensor("h0", False)
    at_first_a_feed = []
    base = tube.u.travel_script

    def watch(kind, slot, op, commanded):
        if kind == "feeding" and slot == 0 and ":stage:" not in op and not at_first_a_feed:
            recipe = dict(getattr(c, "_selection_unload_recipe", None) or {})
            at_first_a_feed.append((dict(getattr(c, "unload_status", None) or {}), recipe,
                                    c.loaded.parked(B), dict((getattr(c, "adaptive_status", None) or {}))))
        return base(kind, slot, op, commanded)
    tube.u.travel_script = watch
    out = c.select_tool(0)
    assert not tube.out_of_unit, (tube.out_of_unit, tube.lowest)
    assert at_first_a_feed, (out.reason, c.unload_status)
    unload_status, recipe, record_b, adaptive = at_first_a_feed[0]
    assert unload_status.get("state") == "recipe_complete", unload_status
    assert recipe.get("rb25c_bound_hit") is True, recipe
    assert not recipe.get("clearance_tries"), recipe
    assert record_b is not None and record_b.get("unproven"), record_b
    assert c.adaptive_status.get("pair"), c.adaptive_status
    assert "pause" not in str(out.reason or "").lower(), out.reason


# ----- code review S-a: the unproven sibling's step is bounded on the larger count ---------------------------
def test_sa_unproven_sibling_step_never_passes_u_on_the_larger_count(rig):
    """Code review S-a (eject). A load meets resistance and a sibling parked unproven (CLEAR, back 1490 / 1500 by
    the larger count) is stepped back one hub_backoff_step_mm (25). Its U is 1525 (route 1625 - 100). At an encoder
    over-read of 1.3 a 25 mm command reads 32.5 by the larger count: the step must be sized so the larger count
    never passes U (its record's back_hi_mm <= 1525)."""
    c, u, p, tube, store = tube_rig(rig, head_at={0: 1600.0, 1: 1600.0}, hub_at={0: 300.0, 1: 300.0},
                                    under_read=1.0)
    extend(tube, occupant=1)
    tube.check_occupant = False
    tube.rev[1] = [(1.3, "motor")]
    labelled(c)
    target(p, routes={"A2": 1625})
    p._active = "h0"
    tube.pos[1] = 200.0
    step = float(c.config.hub_backoff_step_mm)
    c.loaded.set_parked(B, None, clear=True, back_mm=1525.0 - step - 10.0, back_hi_mm=1525.0 - step,
                        unproven=True)                     # exactly one step of room left on the larger count
    c.operation_manager.ensure("op", "h0", "test")
    assert c._slot_bound(B)[0] == pytest.approx(1525.0)
    assert c._rb25c_step_unproven(A, "op")
    record = c.loaded.parked(B) or {}
    assert record.get("back_hi_mm") is not None and float(record["back_hi_mm"]) <= 1525.0 + 0.5, record
    assert not tube.out_of_unit
