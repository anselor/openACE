"""RB-34 (docs/design/2026-12-08-rb34-count-disagreement.md): the hub-side and eject-side bounds that the first
round of RB-34 tests left unpinned (spec tests 2, 11/20, 14, 22, 23, 24, 27, 29).

Two hazards, one per side of every position:
  * hub jam: a far-out end that is too short lets the next slot be fed into a tail still in the hub;
  * eject: a near-rest end that is too far out lets a pull-back take filament out of its unit.
The far end adds the forward's larger count and takes off the reverse's smaller; the near end the opposite.
"""
import pytest

from openace.coordinator.hub_check import tip_walk
from openace.coordinator.pair_bounds import START_CLEAR
from openace.coordinator.slot_distances import NEAR
from openace.model.loaded import HeadLoad
from tests.coordinator.test_adaptive_select import setup as adaptive_setup
from tests.coordinator.test_rb25c_rev10 import assert_clean, extend, int15
from tests.coordinator.test_slot_distances import A, B, load_a, seed, tube_rig

SPM = 12.34855
F = 0.90                                   # rest_withdraw_fraction (defaults.py:40)


def seed_hi(c, store, d, hub=None, head=None, head_hi=None):
    candidate = store.slot_distance_candidate(d, c._slot_fingerprint(d), hub_mm=hub, head_mm=head, head_hi_mm=head_hi)
    store.apply_slot_distances(candidate)


def over_read_feeds(tube, ratio, slots=(0, 1)):
    """Forward chunks of `slots` whose encoder reads `ratio` x the real travel; the motor counts the real travel."""
    base = tube.u.travel_script

    def script(kind, slot, op, commanded):
        out = base(kind, slot, op, commanded)
        if kind == "feeding" and slot in slots and isinstance(out, (int, float)):
            real = float(out)
            return {"travel_mm": real * ratio, "detail": {"decoder_mm": real * ratio, "motor_length_mm": real,
                                                          "motor_steps": int(round(real * SPM))}}
        return out
    tube.u.travel_script = script


# ----- 2: the incoming slot waits for the occupant's smaller count ------------------------------------------
@pytest.mark.parametrize("ratio", [1.2, 1.3])
def test_2_incoming_not_fed_until_occupant_clear_by_the_smaller_count(rig, ratio):
    """Spec test 2 (hub jam). int-15's swap pair (test_rb25c_rev10.int15): the occupant A1 (slot 0) is stepped
    back until its withdrawal reaches its clear point (A1 clears A2's merge at W = 1500); its encoder over-reads
    `ratio` x (the motor counts the real travel). A2 (slot 1) reaches the head only after A1's motor-count sum has
    reached 1500 and A1's real tip is behind its merge. Credited by the encoder, A1 is called clear after only
    1500 / ratio mm of real travel (1250 at 1.2), its tail still in the hub, and A2 is fed into it (on the base,
    the pair then fails against A1's tail). U is raised to 2400 so the eject bound (by the larger count) is not what
    ends the steps.

    (A plain clear-plan withdrawal, as in rev10's `swap_rig`, is commanded in fixed steps whatever the counts read,
    so an encoder over-read cannot shorten it; the pair's occupant steps are counted, which is where it can.)"""
    c, u, p, tube, store = int15(rig, u=2400)
    tube.rev[0] = [(ratio, "motor")]               # A1: decoder ratio x motor; the motor is the real travel
    a_motor = []
    at_arrival = []                                # (A1's real tip, A1's motor sum) when A2 first reaches the head
    base = tube.u.travel_script

    def watch(kind, slot, op, commanded):
        out = base(kind, slot, op, commanded)
        if kind == "retracting" and slot == 0:
            a_motor.append(abs(float(commanded or 0.0)))
        if kind == "feeding" and slot == 1 and 1 in tube.arrived and not at_arrival:
            at_arrival.append((tube.pos[0], sum(a_motor)))
        return out
    tube.u.travel_script = watch
    out = c.unload_head("h0")
    assert_clean(tube)
    assert out.ok, out.reason
    assert at_arrival, c.adaptive_status
    tip, motor_sum = at_arrival[0]
    assert tip <= tube.hub_at[0] + 0.5, ("A1's tail still in the hub when A2 reached the head", tip, motor_sum)
    assert motor_sum >= 1500 - 1, ("A2 reached the head before A1's motor-count sum reached its clear point",
                                   motor_sum, tip)


# ----- 11/20: plans read the side they protect ---------------------------------------------------------------
def test_11_hub_plan_reads_head_hi_and_rest_plan_reads_head_mm(rig):
    """Spec tests 11/20 (hub jam / eject). With `head_mm` 1400 and `head_hi_mm` 1600 learned: the swap's hub plan
    withdraws head_hi - hub + margin (it must clear the hub); an Unload's rest plan withdraws by `head_mm` (it must
    not pass rest)."""
    c, u, p, tube, store = tube_rig(rig)
    seed_hi(c, store, A, hub=1000, head=1400, head_hi=1600)
    assert c._head_hi(A) == 1600 and c._distances(A) == (1000, 1400)
    swap = {"source": A}
    c._plan_withdrawal(swap, A, "swap")
    assert swap["rb25"]["plan"] == "hub", swap
    assert swap["path_clear_mm"] == 1600 - 1000 + int(c.config.hub_margin_mm), swap
    seed_hi(c, store, A, head=1400, head_hi=1600)               # no hub: an Unload homes it
    rest = {"source": A}
    c._plan_withdrawal(rest, A, "rest")
    assert rest["rb25"]["plan"] == "rest", rest
    assert rest["path_clear_mm"] == c._to_rest_mm(1400) and rest["path_clear_mm"] != c._to_rest_mm(1600), rest


def test_20_incoming_retreat_required_uses_the_forward_larger_count(rig):
    """Spec test 20 (hub jam). An adaptive swap's incoming slot met contact after a forward of 100 by the smaller
    count and 130 by the larger. It must be back past its approach by the far-out reading: required = 130 + spring;
    its 130 mm retreat (credited 130) is short of 160, so a further back-off is made before the occupant moves.
    Judged by the smaller forward (100 + 30 = 130) no further back-off would be made."""
    c, u, p, calls, probes = adaptive_setup(rig)
    probes[:] = [(True, 10)]
    assert c.select_tool(0).ok
    u.observed_reverse = None                       # each reverse measures what was commanded
    calls.clear()
    plan = [dict(arrived=False, travel_mm=100.0, high_mm=130.0, contact=True),
            dict(arrived=True, travel_mm=10.0, high_mm=10.0, contact=False)]

    def probe(d, op, serial, time_s, frozen, **kw):
        step = plan.pop(0)
        calls.append(("probe", d.slot))
        p.set_sensor("h0", step["arrived"])
        return dict(step, reason="")
    c._adaptive_probe = probe
    out = c.select_tool(1)
    spring = int(c.config.hub_spring_mm)
    retreat = int(max(float(c.config.preclear_mm), 100.0) + spring)
    backs = [call for call in calls if call[0] == "back" and call[1] == 1]
    assert backs[:1] == [("back", 1, retreat)], (calls, out.reason)
    assert ("back", 1, int(130 + spring - retreat + spring)) in backs, (calls, out.reason)


# ----- 14: locate and stranded back-offs ---------------------------------------------------------------------
def test_14_locate_contact_back_off_far_by_lo_near_by_hi(rig):
    """Spec test 14 (#30-#33; hub jam and eject). B, bounded 940..960 near its hub, is localized while A fills the
    shared tube: it meets A at the hub and backs off; its encoder over-reads the back-off 1.3x. The record's far
    end takes off the smaller count (the motor, the real travel) and its near end max(larger, smaller / f); the
    real position lies between them."""
    c, u, p, tube, store = tube_rig(rig, under_read=1.0)
    extend(tube)
    tube.check_occupant = False
    tube.rev[1] = [(1.3, "motor")]
    seed(c, store, B, hub=980)                      # as learned: its stall (merge + spring, 1030) less the margin
    tube.pos[0] = 1300.0                            # A past its hub: B's tube is blocked at the merge
    tube.pos[1] = 950.0
    c.loaded.set_parked(B, 960.0, exact=False, low_mm=940.0)
    p._active = "h0"
    p.set_sensor("h0", False)
    c.operation_manager.ensure("op", "h0", "test")
    why = c._localize(B, "op", 940.0, 960.0)
    assert not why, why
    assert c.localize_status["result"] == "contact", c.localize_status
    backs = [b for b in tube.b_reverse]
    assert backs, tube.b_reverse
    lo = sum(m for _asked, _dec, m in backs)
    hi = sum(dec for _asked, dec, _m in backs)
    assert hi == pytest.approx(1.3 * lo)
    record = c.loaded.parked(B)
    out, low = record["out_mm"], record.get("low_mm")
    assert out is not None and low is not None, record
    assert out - low == pytest.approx(max(hi, lo / F) - lo, abs=1.0), (record, lo, hi)
    assert low - 1.0 <= tube.pos[1] <= out + 1.0, (record, tube.pos)


def test_14_stranded_back_off_takes_the_near_side_off_what_is_fed(rig):
    """Spec test 14 (#34; eject). A slot found at the sensor while B is stranded: B backs off by what its load fed,
    and its encoder over-reads (decoder 1.3 x motor). What is still fed is a near-rest quantity: fed less
    max(larger, smaller / f), never less only the smaller."""
    c, u, p, tube, store = tube_rig(rig)
    assert c.loaded.mark_in_transit("h0", B, c.identities["ace0:1"]) is not False
    c.loaded.set_fed("h0", B, 200.0)
    moves = []

    def once(d, op, index, mm, frozen, require_clear=True, rollback=False, timeout_s=None):
        moves.append(mm)
        motor = float(mm)
        return {"actual_mm": motor, "high_mm": motor * 1.3, "decoder_mm": motor * 1.3, "motor_mm": motor,
                "decoder_usable": True, "reason": "", "telemetry": None}
    c._adaptive_backoff_once = once
    c._adaptive_freeze = lambda d: {}
    c._pull_back_counts = lambda *a, **k: (0.0, 0.0, "stopped for the test")
    c._withdraw_found_in_tube(A, B, "op", 0.0)
    assert moves, moves
    lo = float(sum(moves))
    hi = lo * 1.3
    fed = c.loaded.get("h0").fed_mm
    assert fed == pytest.approx(max(0.0, 200.0 - max(hi, lo / F)), abs=0.5), (fed, lo, hi)


# ----- 22: reach and run are eject bounds from the smaller count ---------------------------------------------
def test_22_reach_is_learned_from_the_forward_smaller_count(rig):
    """Spec test 22 (N1; eject). A load from behind its merge (a CLEAR start) learns its route's reach; with the
    encoder over-reading 1.05, the reach is the motor's (the real run, 1650 - 332 = 1318), not the encoder's."""
    head_at, hub_at = {0: 1650.0, 1: 1400.0}, {0: 412.0, 1: 380.0}
    c, u, p, tube, store = tube_rig(rig, head_at=head_at, hub_at=hub_at, under_read=1.0)
    over_read_feeds(tube, 1.05, slots=(0,))
    tube.pos[0] = hub_at[0] - 80.0
    c.loaded.set_parked(A, None, clear=True)
    out = c.select_tool(0)
    assert out.ok, out.reason
    reach = c._routes(A)[1]
    assert reach is not None and reach == pytest.approx(1318, abs=3), reach
    assert c.loaded.get("h0").run_mm == pytest.approx(1318, abs=3)


def test_22_reach_consumers_read_the_stored_lo_value(rig):
    """Spec test 22 (N1; eject). An "as today" guard: with reach 1200 stored (the smaller count), every eject-side
    reader bounds by it: `_retract_bound`, `_slot_bound`'s start source, `_found_withdrawal_mm`, and
    `_reseat_through_pair`'s caps. Today's readers already read the stored value; the fix is in learning, which
    test_22_reach_is_learned_from_the_forward_smaller_count pins."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    load = c.loaded.get("h0")
    c.loaded.set("h0", HeadLoad.loaded(load.destination, load.identity, load.evidence))   # no run of its own
    seed(c, store, A)                                       # no head_mm: no rest-anchored source
    c._write_routes(A, 1500, 1200, "test: reach")
    assert c._routes(A) == (1500, 1200)
    assert c._retract_bound(A) == (1200.0, False)
    assert c._slot_bound(A, c._retract_bound(A)) == (1200.0, "start")
    # RB-34 rev 3d (B2): the found withdrawal returns (mm, its bound on the larger count); the bound is U, here
    # the start source, the stored lo reach
    assert c._found_withdrawal_mm(A) == (1500.0, 1200.0)
    seen = []

    def arrive(stranded, x, recipe, sources, op):
        seen.append(dict(recipe))
        return "stub stop"
    c._adaptive_arrive = arrive
    c._reseat_through_pair("h0", B, ("h0", A, 300.0, B, 390.0), "op")
    assert seen and seen[0]["rb25c_cap"] == 1200.0 and seen[0]["rb25c_step_cap"] == 1200.0, seen


# ----- 23: the mixed net case ---------------------------------------------------------------------------------
def test_23_mixed_net_at_tip_walk(rig):
    """Spec test 23 (hub jam / eject). Forward over-read (decoder 390, motor 300), then a reverse under-read
    (decoder 276, motor 300): the far walk reaches 390 (forward larger); the near walk ends at 300 - 300 = 0
    (forward smaller less reverse larger); never the decoder's 390 - 276."""
    rows = [{"probe": {"travel_mm": 300.0, "high_mm": 390.0}},
            {"backoff": {"actual_mm": 276.0, "high_mm": 300.0}}]
    far, near = tip_walk(rows)
    assert far == pytest.approx(390.0)
    assert near == pytest.approx(0.0)


def test_23_mixed_net_at_pair_record_b(rig):
    """Spec test 23 (#29; hub jam). B's pair forward over-read (300 / 390), its reverses under-read. With reverse
    276 / 300 B is not behind its start by the far count (276 - 390 < 0): no record is written. With reverse
    460 / 500 it is: behind by the reverse smaller less the forward larger (70), and the record's larger count by
    the reverse larger less the forward smaller (200)."""
    c, u, p, tube, store = tube_rig(rig)
    c._rb25c_start = (B, START_CLEAR, 100.0, 130.0)
    pb = {"_b": B, "forward": 300.0, "forward_hi": 390.0, "rev_min": 276.0, "rev_max": 300.0}
    c._pair_record_b(pb)
    assert "_b_back" not in pb, pb
    pb = {"_b": B, "forward": 300.0, "forward_hi": 390.0, "rev_min": 460.0, "rev_max": 500.0}
    c._pair_record_b(pb)
    assert pb["_b_back"] == pytest.approx(170.0), pb
    record = c.loaded.parked(B)
    assert record.get("clear") and record["back_mm"] == pytest.approx(170.0), record
    assert record["back_hi_mm"] == pytest.approx(130.0 + 200.0), record


# ----- 24: torn forward chunks are not resistance ------------------------------------------------------------
def test_24_torn_forward_chunks_never_run_the_hub_check(rig):
    """Spec test 24 (N4, F2; hub jam rule's evidence). B's load from rest while A is in the head: every forward
    chunk has a torn encoder count. Nothing measured says the filament stopped, so no chunk is contact and the hub
    check (`_hub_stall`) never finds a stall to judge."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    base = tube.u.travel_script

    def torn(kind, slot, op, commanded):
        out = base(kind, slot, op, commanded)
        if kind == "feeding" and slot == 1 and isinstance(out, (int, float)):
            return {"travel_mm": 100000.0, "detail": {"decoder_mm": 100000.0, "motor_length_mm": float(out),
                                                       "motor_steps": int(round(float(out) * SPM))}}
        return out
    tube.u.travel_script = torn
    stalls = []
    real = c._hub_stall

    def spy(d, result):
        found = real(d, result)
        stalls.append(found)
        return found
    c._hub_stall = spy
    out = c.select_tool(1)
    assert not out.ok
    assert all(s is None for s in stalls), stalls
    for row in c._feed_rows():
        for key in ("fast_leg", "probe", "nudge"):
            part = row.get(key)
            assert not (isinstance(part, dict) and part.get("contact")), row
    assert_clean_out(tube)


def assert_clean_out(tube):
    assert not tube.out_of_unit, (tube.out_of_unit, tube.lowest)


# ----- 27: the pair's eject bound from real larger-count sums ------------------------------------------------
def test_27_pair_begin_uses_the_booked_larger_count(rig):
    """Spec test 27 (N8; eject). The occupant's withdrawal booked 400 by the smaller count and 450 by the larger;
    the slot's highest ratio is 1.3. W_max starts at the real larger sum (450), not 400 x 1.3 = 520 (which could
    stop the pair early) nor 400 (which could let it pass U)."""
    c, u, p, tube, store = tube_rig(rig)
    c._note_reverse(A, 100, 130.0, 100.0)
    assert c._r_max(A) == pytest.approx(1.3)
    recipe = {"source": A, "clearance_observed_mm": 400.0, "clearance_high_mm": 450.0}
    c._pair_begin(B, A, recipe, {}, "swap")
    assert recipe["rb25c_w_max"] == pytest.approx(450.0), recipe
    recipe = {"source": A, "clearance_observed_mm": 400.0}           # nothing booked: the ratio's bound
    c._pair_begin(B, A, recipe, {}, "swap")
    assert recipe["rb25c_w_max"] == pytest.approx(520.0), recipe


def test_27_reseat_uses_the_found_records_larger_count(rig):
    """Spec test 27 (N8; eject). A slot found in the tube came back 300 by the smaller count and 390 by the larger:
    the reseat pair's W_max and booked larger count start at 390, not 300 x r_max."""
    c, u, p, tube, store = tube_rig(rig)
    c._note_reverse(A, 100, 150.0, 100.0)                             # ratio 1.5 seen
    seen = []

    def arrive(stranded, x, recipe, sources, op):
        seen.append(dict(recipe))
        return "stub stop"
    c._adaptive_arrive = arrive
    c._reseat_through_pair("h0", B, ("h0", A, 300.0, B, 390.0), "op")
    assert seen, seen
    assert seen[0]["rb25c_w_max"] == pytest.approx(390.0), seen[0]
    assert seen[0]["clearance_high_mm"] == pytest.approx(390.0), seen[0]
    assert seen[0]["clearance_observed_mm"] == pytest.approx(300.0), seen[0]


# ----- 29: head_hi_mm only under head_mm's gate --------------------------------------------------------------
def test_29_wide_arrival_range_does_not_raise_head_hi(rig):
    """Spec test 29 (F1; hub jam). An arrival known only to within 400 mm (wider than 2 x margin) learns nothing:
    neither `head_mm` nor `head_hi_mm` moves. A narrow range (80 mm) does raise `head_hi_mm` to its upper side."""
    c, u, p, tube, store = tube_rig(rig)
    seed_hi(c, store, A, head=1400, head_hi=1500)
    c._rb25_pending_head = (A, 1300.0, 1700.0, NEAR, None)
    c._distances_save_success(A)
    assert c._distances(A)[1] == 1400 and c._head_hi(A) == 1500
    c._rb25_pending_head = (A, 1440.0, 1520.0, NEAR, None)
    c._distances_save_success(A)
    assert c._head_hi(A) == 1520
