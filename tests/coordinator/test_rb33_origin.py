"""RB-33 (docs/design/2026-12-08-rb33-withdrawal-origin.md rev 2): where a withdrawal starts.

Measured on int-21 (Head 2, A1): `_withdrawal_origin` put the tip at head + capture - before = head - 100 when the
ACE withdrawal began, against the real head - 38. As a near (lower) bound that is right (eject side); as a far
estimate it is ~62 mm too near rest, the unsafe side for every far-end record and hub point built on it (hub jam).
Rev 2 splits it: `origin_near = head_mm + capture - before` (eject side, `before` including THIS filament's tip
shaping net, restored on a retry), `origin_far = head_hi_mm` (else head_mm / f) (hub side).

Rig: test_slot_distances' tube (h0 fed by ace0 slots 0 and 1); A = slot 0. Replay numbers: tip shaping net 110, one
extruder unload try of 25, capture 35, head_mm = head_hi_mm 1577, W_lo 1473, real tip 1539.
"""
import dataclasses

import pytest

from openace.coordinator.slot_distances import NEAR
from tests.coordinator.test_slot_distances import A, B, tube_rig

F = 0.90                                   # rest_withdraw_fraction (defaults.py:40); asserted equal to c._fraction()
NET, TRY, CAPTURE, HEAD, REAL_TIP = 110.0, 25.0, 35.0, 1577, 1539.0
NEAR_ORIGIN = HEAD + CAPTURE - (NET + TRY)          # 1477
W_LO = 1300.0                                       # a withdrawal by the smaller count (rev 2c tests)


def seed_hi(c, store, d, hub=None, head=None, head_hi=None):
    candidate = store.slot_distance_candidate(d, c._slot_fingerprint(d), hub_mm=hub, head_mm=head, head_hi_mm=head_hi)
    store.apply_slot_distances(candidate)


def replay(rig, head=HEAD, head_hi=HEAD, net=NET):
    """The int-21 state at the start of A's withdrawal: A's route head_mm / head_hi_mm learned, the capture 35,
    the tip shaping's net `net` (None: not in the recipe), and one 25 mm extruder unload try done."""
    c, u, p, tube, store = tube_rig(rig)
    caps = p.capabilities().heads
    caps["h0"] = dataclasses.replace(caps["h0"], capture_mm=CAPTURE)
    seed_hi(c, store, A, head=head, head_hi=head_hi)
    assert c._fraction() == pytest.approx(F)
    c.unload_status = {"attempts": [{"motor": "ext", "mm": TRY, "outcome": "done"}]}
    recipe = {"source": A}
    if net is not None:
        recipe["tip_net_mm"] = net
    return c, p, tube, store, recipe


# ----- 1 / 8: the two origins ----------------------------------------------------------------------------------
def test_1_replay_far_origin_is_head_hi_near_origin_is_today_and_they_bracket_the_tip(rig):
    """Spec test 1 (hub jam / eject). The replay: origin_far = head_hi_mm 1577 (the clear sensor proves the tip at
    most there); origin_near = 1577 + 35 - 135 = 1477; and origin_near <= the real 1539 <= origin_far."""
    c, p, tube, store, recipe = replay(rig)
    near = c._withdrawal_origin(A, HEAD, recipe)
    far = c._withdrawal_origin_far(A, recipe)
    assert near == pytest.approx(NEAR_ORIGIN), near
    assert far == pytest.approx(1577.0), far
    assert near <= REAL_TIP <= far
    # a second unload try (or a re-seat) grows `before`: the near origin moves toward rest, the far stays
    c.unload_status["attempts"].append({"motor": "ext", "mm": TRY, "outcome": "done"})
    assert c._withdrawal_origin(A, HEAD, recipe) == pytest.approx(NEAR_ORIGIN - TRY)
    assert c._withdrawal_origin_far(A, recipe) == pytest.approx(1577.0)


def test_2_without_head_hi_the_far_origin_is_head_mm_over_f(rig):
    """Spec test 2 (hub jam). With no head_hi_mm, a smaller-count route is the larger count's lower bound only to
    within f: origin_far = head_mm / f."""
    c, p, tube, store, recipe = replay(rig, head=1400, head_hi=None)
    assert c._withdrawal_origin_far(A, recipe) == pytest.approx(1400 / c._fraction(), abs=0.5)


def test_8_an_over_reading_route_far_uses_head_hi_near_uses_head_mm(rig):
    """Spec test 8 (hub jam / eject). head_hi_mm 1650 above head_mm 1577 (an over-reading slot): the far origin is
    1650; the near origin stays from head_mm (1477)."""
    c, p, tube, store, recipe = replay(rig, head_hi=1650)
    assert c._withdrawal_origin_far(A, recipe) == pytest.approx(1650.0)
    assert c._withdrawal_origin(A, HEAD, recipe) == pytest.approx(NEAR_ORIGIN)


# ----- 3 / 4: the records ----------------------------------------------------------------------------------------
def test_3_plan_hub_record_far_end_from_origin_far_near_end_from_origin_near(rig):
    """Spec test 3 (hub jam / eject). After a plan "hub" withdrawal of W_lo 1300 / W_hi 1350: the far end is
    origin_far + error - W_lo x f = 1577 - 1170 = 407 (rev 2b; today 177, from the near origin and the full count);
    the near end origin_near - max(W_hi, W_lo / f) = 33; the real tip (1539 - 1300 = 239) lies between them."""
    c, p, tube, store, recipe = replay(rig)
    recipe.update(clearance_observed_mm=1300.0, clearance_high_mm=1350.0,
                  rb25={"plan": "hub", "hub_mm": 1000, "head_mm": HEAD, "head_hi_mm": HEAD, "purpose": "swap"})
    c._record_withdrawal(recipe)
    record = c.loaded.parked(A)
    f = c._fraction()
    assert record["out_mm"] == pytest.approx(1577.0 - 1300.0 * f, abs=0.5), record
    assert record["low_mm"] == pytest.approx(NEAR_ORIGIN - max(1350.0, 1300.0 / f), abs=0.5), record
    assert record["low_mm"] <= REAL_TIP - 1300.0 <= record["out_mm"], record


def test_4_plan_rest_record_from_near_and_far_origins(rig):
    """Spec test 4 (hub jam). A plan "rest" withdrawal (head_mm 1577, head_hi_mm 1650): from_mm = origin_near 1477,
    from_hi_mm = origin_far 1650 (today the far one is 1650 + 35 - 135 = 1550); `_rest_upper` reads the far one."""
    c, p, tube, store, recipe = replay(rig, head_hi=1650)
    recipe.update(clearance_observed_mm=1300.0, clearance_high_mm=1350.0, path_clear_mm=1329,
                  rb25={"plan": "rest", "hub_mm": None, "head_mm": HEAD, "purpose": "rest"})
    c._record_withdrawal(recipe)
    record = c.loaded.parked(A)
    assert record["from_mm"] == pytest.approx(NEAR_ORIGIN), record
    assert record["from_hi_mm"] == pytest.approx(1650.0), record
    assert c._rest_upper(A) == pytest.approx(1650.0 - 1300.0 * F, abs=0.5)


# ----- 5: the to-rest command --------------------------------------------------------------------------------------
@pytest.mark.parametrize("ratio", [0.92, 1.0, 1.3])
def test_5_to_rest_command_from_the_near_origin_ends_short_of_rest(rig, ratio):
    """Spec test 5, an "as today" guard (eject). The to-rest command is `_to_rest_mm(origin_near)`. Credited by the
    smaller count (lo = min(encoder, motor), the motor the true travel), the true withdrawal is the command /
    min(ratio, 1); from the real tip 1539 it ends at or short of rest at encoder ratios 0.92 / 1.0 / 1.3."""
    c, p, tube, store, recipe = replay(rig)
    command = c._to_rest_mm(c._withdrawal_origin(A, HEAD, recipe))
    true = command / min(ratio, 1.0)
    assert true <= REAL_TIP, (command, true)


# ----- 6: the hub correction (B3) ----------------------------------------------------------------------------------
@pytest.mark.parametrize("w_lo,w_hi,true", [(920.0, 1000.0, 1000.0),      # encoder under-read 0.92
                                            (1000.0, 1300.0, 1000.0)])    # encoder over-read 1.3
def test_6_hub_correction_learns_a_short_hub_and_its_record_uses_the_far_origin(rig, w_lo, w_hi, true):
    """Spec test 6 (B3; hub jam). An occupant pulled back past its plan for the target to arrive corrects its hub:
    measured = origin_near - max(W_hi, W_lo / f) + margin, never beyond the real tip after the withdrawal plus
    the margin (the hub is learned short), at under-read 0.92 and over-read 1.3. The pending correction carries
    (source, measured, origin_near, origin_far, W_lo, W_hi); its parked record's far end is origin_far - W_lo x f."""
    c, p, tube, store, recipe = replay(rig)
    margin = float(c.config.hub_margin_mm)
    recipe.update(clearance_observed_mm=w_lo, clearance_high_mm=w_hi)
    rb = {"plan": "clear", "hub_mm": None, "head_mm": HEAD, "purpose": "swap"}
    c._adaptive_arrived(B, A, recipe, rb, (50.0, 50.0), True, True)
    pending = c._rb25_pending_hub
    assert pending is not None and len(pending) == 6, pending
    source, measured, near, far, lo, hi = pending
    assert source == A and lo == w_lo and hi == w_hi, pending
    assert near == pytest.approx(NEAR_ORIGIN) and far == pytest.approx(1577.0), pending
    assert measured == pytest.approx(NEAR_ORIGIN - max(w_hi, w_lo / F) + margin, abs=0.5), pending
    assert measured <= REAL_TIP - true + margin, (measured, REAL_TIP - true)
    c._distances_save_success(B)
    record = c.loaded.parked(A)
    # rev 2b: the far end is origin_far - W_lo x f (never from the near origin)
    assert record is not None and record["out_mm"] == pytest.approx(1577.0 - w_lo * c._fraction(), abs=0.5), record


# ----- 7: UX-07 pause then RESUME (B2) -----------------------------------------------------------------------------
def _retry(c, recipe, memory):
    """RESUME after a pause following the shape: `_automatic_unload` picks the shaped tip up (`memory` is the
    `_tip_shaped` entry); its steps are captured, nothing moves. Returns the recipe the retry ran with."""
    c.__dict__.setdefault("_tip_shaped", {})["h0"] = memory
    c._shaped_tip_target = lambda old: 5 if old == A else None
    seen = []

    def steps(rec, op, retry, clearance_only):
        seen.append((rec, retry))
        return ""
    c._automatic_unload_steps = steps
    c._automatic_unload(recipe, "op")
    assert seen and seen[0][1] is True, seen
    return seen[0][0]


def test_7_a_retry_restores_the_tip_shaping_net_from_the_shape_memory(rig):
    """Spec test 7 (B2; eject). The tip was shaped (net 110), the unload paused after the shape, then RESUME: the
    retry picks the shaped tip up from the `_tip_shaped` memory (old, target, e_position, net_mm) and restores the
    net, so origin_near equals the uninterrupted value (1477), not 1587 (110 mm too far out)."""
    c, p, tube, store, recipe = replay(rig, net=None)
    ran = _retry(c, recipe, (A, 5, 0.0, NET))
    assert ran.get("tip_net_mm") == pytest.approx(NET), ran
    assert c._withdrawal_origin(A, HEAD, ran) == pytest.approx(NEAR_ORIGIN)


def test_7_without_the_net_in_memory_the_frozen_tip_supplies_it(rig):
    """Spec test 7 (B2, rev 2b; eject). The memory entry lacks the net (an older entry), but the recipe's frozen tip
    (`recipe["tip"]["net_mm"]`, tip_shaping.py:84) has it: origin_near is again the uninterrupted 1477."""
    c, p, tube, store, recipe = replay(rig, net=None)
    recipe["tip"] = {"net_mm": NET}
    ran = _retry(c, recipe, (A, 5, 0.0))
    assert c._withdrawal_origin(A, HEAD, ran) == pytest.approx(NEAR_ORIGIN), ran


def test_7_with_both_missing_the_hub_correction_learns_nothing(rig):
    """Spec test 7 (B2, rev 2b; hub jam). Neither the memory nor the frozen tip carries the net (as after a
    restart): `before` is unknown, so the hub correction learns nothing from that withdrawal."""
    c, p, tube, store, recipe = replay(rig, net=None)
    recipe.update(clearance_observed_mm=1000.0, clearance_high_mm=1300.0)
    rb = {"plan": "clear", "hub_mm": None, "head_mm": HEAD, "purpose": "swap"}
    c._rb25_pending_hub = None
    c._adaptive_arrived(B, A, recipe, rb, (50.0, 50.0), True, True)
    assert getattr(c, "_rb25_pending_hub", None) is None, c._rb25_pending_hub


# ----- rev 2c (ruling c): ACE-counted reverse after the sensor cleared is credited x f -------------------------------
class _Window:
    """An unload try's counter window as `_finish_rollback_window` returns it (clean unless `gaps`)."""
    def __init__(self, decoder, length, gaps=0):
        self.decoder_lower_bound_mm = decoder
        self.length_lower_bound_mm = length
        self.gaps = gaps
        self.verdict = "verified" if not gaps else "gaps"
        self.reason = ""
        self.samples = []


def _try(c, recipe, window, sensor_before, sensor_after=False):
    """Record one unload try as `_auto_assisted_reverse` does, the head sensor reading `sensor_after` after it."""
    caps = c.printer.capabilities().heads[A.head]
    c.printer.set_sensor(A.head, sensor_after)
    edge_before = None if sensor_before else "clearing"
    c._record_try(A, caps, window, 25, 25, sensor_before, edge_before, None, recipe=recipe)


def _clear_edge(recipe):
    recipe["clear_since"] = True
    recipe["post_clear_lo"] = 0.0


def test_9_replay_a_post_clear_try_credits_its_ace_lo_times_f(rig):
    """Spec rev 2c test 9 (hub jam). The int-21 replay with an unload try that read ACE 3 / 9 after the edge: the far
    origin is head_hi - 3 f, and the plan "hub" record's far end is that less W_lo x f."""
    c, p, tube, store, recipe = replay(rig)
    _clear_edge(recipe)
    _try(c, recipe, _Window(3.0, 9.0), sensor_before=False)
    f = c._fraction()
    assert c._withdrawal_origin_far(A, recipe) == pytest.approx(1577.0 - 3.0 * f), recipe
    recipe.update(rb25={"plan": "hub", "hub_mm": 300, "head_mm": HEAD, "head_hi_mm": HEAD, "purpose": "swap"},
                  clearance_observed_mm=W_LO, clearance_high_mm=W_LO)
    c._record_withdrawal(recipe)
    upper = (c.loaded.parked(A) or {}).get("out_mm")
    assert upper == pytest.approx(1577.0 - 3.0 * f - W_LO * f, abs=0.5), c.loaded.parked(A)


def test_9_extruder_only_post_edge_travel_credits_nothing(rig):
    """Spec rev 2c test 9 (hub jam). Post-edge travel by the extruder alone (the try's ACE read 0): far = head_hi."""
    c, p, tube, store, recipe = replay(rig)
    _clear_edge(recipe)
    _try(c, recipe, _Window(0.0, 0.0), sensor_before=False)
    assert c._withdrawal_origin_far(A, recipe) == pytest.approx(1577.0)


def test_9_a_reseat_restarts_the_sum(rig):
    """Spec rev 2c test 9 (hub jam). A try after the edge credits its lo; then a re-seat (a try that starts with the
    sensor present again) restarts the sum at 0."""
    c, p, tube, store, recipe = replay(rig)
    _clear_edge(recipe)
    _try(c, recipe, _Window(20.0, 22.0), sensor_before=False)
    assert recipe.get("post_clear_lo") == pytest.approx(20.0), recipe
    _try(c, recipe, _Window(5.0, 6.0), sensor_before=True, sensor_after=True)     # re-seated: present again
    assert not recipe.get("post_clear_lo"), recipe
    assert c._withdrawal_origin_far(A, recipe) == pytest.approx(1577.0)


def test_9_a_torn_or_unclean_post_clear_try_credits_zero(rig):
    """Spec rev 2c test 9 (hub jam). A post-clear try whose counter window has gaps (no usable measurement, as a torn
    encoder count) credits 0."""
    c, p, tube, store, recipe = replay(rig)
    _clear_edge(recipe)
    _try(c, recipe, _Window(30.0, 31.0, gaps=1), sensor_before=False)
    assert c._withdrawal_origin_far(A, recipe) == pytest.approx(1577.0)


# ----- rev 2d (code review B1): take-home pulls are capped -------------------------------------------------------
def _home_rig(rig):
    c, u, p, tube, store = tube_rig(rig, head_at={0: 1577.0, 1: 1600.0}, hub_at={0: 161.0, 1: 300.0},
                                    under_read=1.0)
    seed_hi(c, store, A, hub=161, head=1577, head_hi=1577)
    p._active = "h0"
    p.set_sensor("h0", False)
    c.operation_manager.ensure("op", "h0", "test")
    return c, u, p, tube, store


def test_10_rest_plan_take_home_never_pulls_past_rest(rig):
    """Spec rev 2d test 10 (eject; code review B1). The Head 2 rest-plan replay: from_mm 1477 (near), from_hi_mm 1577
    (far), back 1329 by both counts, hub 161, the real tip 210 from rest. _rest_upper is 381 (past the hub), and the
    old pull (381 - 161) / f = 244 took the tip to -34, out of the ACE. Capped by the near end (1477 - 1477 = 0), it
    pulls nothing blind: the slot is localized instead, and never leaves its unit."""
    c, u, p, tube, store = _home_rig(rig)
    tube.pos[0] = 210.0
    c.loaded.set_parked(A, 0.0, exact=True, back_mm=1329.0, from_mm=1477.0, from_hi_mm=1577.0, back_hi_mm=1329.0)
    from openace.coordinator.slot_distances import REST
    c._pull_home(A, "op", REST, 0.0)
    assert not tube.out_of_unit, (tube.out_of_unit, tube.lowest)
    assert tube.lowest[0] >= 0.0, tube.lowest


def test_10_hub_plan_take_home_is_capped_at_the_near_end(rig):
    """Spec rev 2d test 10 (eject; code review B1). An EXACT approx record far 262 / near 33, hub 161, behind_hub_only:
    the old pull was 262 - (161 - 50) = 151 by the smaller count from a tip that may be 33 out. Capped at the near
    end, A is pulled at most 33 (then localized, the far end still past the hub), and never leaves its unit."""
    c, u, p, tube, store = _home_rig(rig)
    tube.pos[0] = 40.0
    c.loaded.set_parked(A, 262.0, exact=True, approx=True, low_mm=33.0)
    from openace.coordinator.slot_distances import EXACT
    before = len([m for m in u.moves if m[0] == "retract" and m[1] == 0])
    c._pull_home(A, "op", EXACT, 262.0, behind_hub_only=True)
    pulls = [m[2] for m in u.moves if m[0] == "retract" and m[1] == 0][before:]
    assert sum(abs(x) for x in pulls[:1]) <= 33.0 + 0.5, pulls
    assert not tube.out_of_unit, (tube.out_of_unit, tube.lowest)


# ----- code review L1 / L2 ---------------------------------------------------------------------------------------
def test_l1_a_route_whose_counts_agree_is_learned_equal_not_absent(rig):
    """Code review L1. A load whose two counts agree learns head_hi_mm equal to head_mm, so the far origin is that
    route, not head_mm / f (as with nothing larger learned)."""
    from openace.coordinator.slot_distances import CLEAN
    c, u, p, tube, store = tube_rig(rig)
    assert c._learn_head(A, 1577, CLEAN, None, measured_hi=1577)
    assert c._withdrawal_origin_far(A, {}) == pytest.approx(1577.0)


def test_l2_the_frozen_profile_net_is_used_only_for_a_shaped_tip(rig):
    """Code review L2. A recipe whose tip was never shaped (a clearance-only unload) carries the frozen profile but no
    shaped net: the net is unknown (the hub correction learns nothing), never the profile's."""
    c, p, tube, store, recipe = replay(rig, net=None)
    recipe["tip"] = {"net_mm": NET}
    assert c._tip_net(recipe) is None, recipe


# ----- rev 2e (ruling d on N1): a slot a selection finds at the sensor parks behind the hub ---------------------
def _n1_rig(rig, route=1650, clear=1400):
    """A (route 1577 from rest, hub 161) with clear_mm `clear` and the target's route `route` (U = route - 100, by the
    larger count, here the motor = the real travel); the encoder under-reads 0.95."""
    from tests.coordinator.test_rb25c_rev10 import labelled, target
    c, u, p, tube, store = tube_rig(rig, head_at={0: 1577.0, 1: 1600.0}, hub_at={0: 161.0, 1: 300.0},
                                    under_read=0.95)     # the encoder reads 0.95: the two counts differ
    candidate = store.slot_distance_candidate(A, c._slot_fingerprint(A), hub_mm=161, head_mm=1577,
                                              clear_mm=clear, head_hi_mm=1577)
    store.apply_slot_distances(candidate)
    labelled(c)
    target(p, routes={"A1": route})                      # U = route - 100
    p._active = "h0"
    p.set_sensor("h0", False)
    tube.pos[0] = 1000.0                                  # somewhere in the shared tube, record unknown
    c.loaded.set_parked(A, None)
    c.operation_manager.ensure("op", "h0", "test")
    return c, u, p, tube, store


def test_11_a_selection_localize_parks_clear_by_clear_mm_and_does_not_localize_again(rig):
    """Spec rev 2e test 11 (N1). The int-22 shape: a selection's hub-jam check finds A at the head's sensor (hub 161,
    clear_mm 1400, U 1550): A is withdrawn clear_mm by the smaller count and recorded CLEAR unproven with both counts,
    and the next check has nothing to localize (a rest record's far end of ~300 past a hub of 161 localized it on
    every action)."""
    from openace.coordinator.slot_distances import CLEAR
    c, u, p, tube, store = _n1_rig(rig)
    assert c._clear_path_for("h0", "op") == ""
    record = c.loaded.parked(A) or {}
    assert record.get("clear") and record.get("unproven"), record
    assert record.get("back_mm") == pytest.approx(1400.0, abs=11.0) and record.get("back_hi_mm") is not None, record
    assert c._position(A)[0] == CLEAR
    assert A not in [o for o, _k, _m in c._parked_in_the_way(B)]
    assert not tube.out_of_unit


def test_11_u_binding_first_gives_the_same_record(rig):
    """Spec rev 2e test 11 (N1). U (the rest-anchored max: head_mm 1577 - 100 = 1477, by the larger count) binds
    before clear_mm 1450 by the smaller (1526 real): the same CLEAR unproven record, the withdrawal at U."""
    c, u, p, tube, store = _n1_rig(rig, route=1500, clear=1450)
    bound = c._slot_bound(A)[0]
    assert bound is not None and bound < 1450.0 / 0.95, bound
    assert c._clear_path_for("h0", "op") == ""
    record = c.loaded.parked(A) or {}
    assert record.get("clear") and record.get("unproven"), record
    assert float(record.get("back_hi_mm") or record.get("back_mm") or 0.0) <= bound + 5.0, record
    assert not tube.out_of_unit


def test_11_without_clear_mm_it_goes_home_as_today(rig):
    """Spec rev 2e test 11 (N1), as-today guard. No clear_mm: the slot found at the sensor goes home by head_mm."""
    c, u, p, tube, store = _n1_rig(rig, clear=None)
    assert c._clear_path_for("h0", "op") == ""
    record = c.loaded.parked(A) or {}
    assert not record.get("clear") and record.get("out_mm") == 0.0, record


def test_11_an_explicit_unload_still_goes_home(rig):
    """Spec rev 2e test 11 (N1), as-today guard. An explicit Unload (home=True) takes the slot found at the sensor
    home, never parks it behind the hub (owner decision 2026-11-30 point 4)."""
    c, u, p, tube, store = _n1_rig(rig)
    c._clear_path_for("h0", "op", home=True)
    record = c.loaded.parked(A) or {}
    assert not record.get("clear"), record


# ----- code review lows: the RB-26 hub check parks too; an equal back_hi_mm is kept ------------------------------
def test_12_the_hub_check_parks_a_slot_it_finds_at_the_sensor_behind_the_hub(rig):
    """Code review low 1. The RB-26 hub check runs inside a selection: a slot it finds at the head's sensor parks
    behind the hub by its clear_mm (CLEAR unproven), as _clear_path_for's does, not home (which would send it back to
    the sensor on the next action)."""
    c, u, p, tube, store = _n1_rig(rig)
    tube.pos[0] = 1577.0                                  # A really is at the head's sensor
    c._probe_forward = lambda *a, **k: {"forward": 1400.0, "forward_hi": 1400.0, "arrived": True,
                                        "stalled": False, "held": False, "why": ""}
    c._presence = lambda head, caps: False
    outcome, why, _stall = c._hub_probe(B, A, "op", {}, (100.0, 150.0))
    assert outcome == "head" and not why, (outcome, why)
    record = c.loaded.parked(A) or {}
    assert record.get("clear") and record.get("unproven"), record


def test_12_an_equal_larger_count_is_kept_on_a_parked_record(rig):
    """Code review low 2 (consistent with L1). When the two counts agree, back_hi_mm equal to back_mm is kept, so a
    record says 'both counts known and equal', not 'larger count unknown'."""
    c = rig["coord"]
    c.loaded.set_parked(A, None, clear=True, back_mm=1400.0, back_hi_mm=1400.0)
    assert (c.loaded.parked(A) or {}).get("back_hi_mm") == 1400.0, c.loaded.parked(A)
