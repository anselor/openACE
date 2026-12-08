"""RB-25C rev 11b (docs/design/2026-12-07-rb25-unknown-routes-converge.md §1.5, §3.4.1, §3.4.4, §3.4.5, test list
§6.4): the occupant bound U is the max of the rest-anchored sources (this load's run from REST x 0.92, head_mm - 100,
route_mm - 100) on the head sensor's basis, start-anchored sources only when none is known; U below E runs to U and
stops with E in the text; the incoming slot B may go up to F = min(80, U_B - back_mm) behind a parked pair start.

Hardware int-17 (2026-12-08, Head 2, rev 10b at 13b4b3a): A2's U came from its own run, which started at a
localization point ahead of rest, converted by `capture - before` (1550 -> 1450): below E 1477 and short of the
merge. A2 was pulled back 1433; A1, parked at its learned clear point, met A2 after 31 mm and could not back off
80 mm without going behind its start: "clearance".

The rig: rev 10's two-slot tube (slot 0 = A1, slot 1 = A2 on the rig's head h0) with its invariants. On hardware the
load pushes the filament past the gear nip to the nozzle, and tip shaping plus the reverse to the inlet clear bring
the tip back to the sensor: `NOZZLE_MM` models that push, so W in this rig is counted from the sensor as on the
printer (`swap`).
"""
import logging

import pytest

from tests.coordinator.test_rb25c_rev10 import (MARGIN, R, SPRING, assert_clean, extend, in_print, labelled, pair,
                                                swap_rig, target, words)
from tests.coordinator.test_slot_distances import A, B, distances, seed, tube_rig

NOZZLE_MM = 90.0      # the load's push from the gear nip to the nozzle (rig: capture 23, tip shaping 115 back)
RES = 5.0             # the reverse command resolution


def swap(c, tube, slot):
    """One selection; the loaded slot's filament is then pushed on to the nozzle, as the load macro does."""
    tube.pair_start = None
    tube.occupant = 1 - slot                       # the rig's invariants follow the slot in the head
    out = c.select_tool(slot)
    if out.ok:
        tube.pos[slot] += NOZZLE_MM
    return out


def int17(rig, hub_at, e=1500, routes=None, a1_start=40.0, a2_start=110.0, printing=False):
    """Head 2 in two slots: A1 (real route 1625) loaded from a CLEAR point `a1_start` ahead of rest (T1's stand-in);
    A2 (real route 1665) UNKNOWN at `a2_start`, left out of rest by a unit move. Shipped routes A1 1600, A2 1650."""
    c, u, p, tube, store = tube_rig(rig, head_at={0: 1625.0, 1: 1665.0}, hub_at=hub_at, under_read=1.0)
    extend(tube)
    labelled(c)
    in_print(c, printing)
    target(p, e=e, u=1700, routes=routes if routes is not None else {"A1": 1600, "A2": 1650})
    tube.pos[0] = a1_start
    c.loaded.set_parked(A, None, clear=True)
    out = swap(c, tube, 0)
    assert out.ok, out.reason
    tube.pos[1] = a2_start
    c.loaded.set_parked(B, None)                       # parked at an unknown point
    return c, u, p, tube, store


def assert_b_clear_at_steps(tube, b=1):
    """§6.3's invariant for the pair's own steps: before every occupant step B's real tip is behind its merge less
    the hub margin. (A B parked at its learned clear point lies inside that margin by design while the occupant's
    plan withdrawal runs: rev 11b's floor exists for the contact that may follow.)"""
    steps = [(op, pos) for op, pos in tube.occupant_cmds if ":pair:step:" in op]
    bad = [(op, pos) for op, pos in steps if pos[b] > tube.hub_at[b] - MARGIN + 0.5]
    assert not bad, bad
    return steps


def from_here(tube):
    """Track the lowest real positions from now on."""
    tube.lowest.update(tube.pos)


def pair_lines(caplog):
    return [r.getMessage() for r in caplog.records if "swap pair" in r.getMessage() and " E " in r.getMessage()]


# ----- V1: the int-17 replay ------------------------------------------------------------------------------------
@pytest.mark.parametrize("printing", [False, True])
def test_int17_head2_walk_replay(rig, caplog, printing):
    """T2 (A1 -> A2), then T1 again (A2 -> A1). One merge, 1440 mm from the sensor for both. A2's localization
    leaves it about 170 mm ahead of rest (its run about 1495). On 13b4b3a A2's U is 1495 + 23 - 115 = 1403, short
    of the 1438 it needs, and the third swap stops; here U = 1650 - 100 = 1550 (route) and it loads."""
    c, u, p, tube, store = int17(rig, hub_at={0: 185.0, 1: 225.0}, printing=printing)
    with caplog.at_level(logging.INFO):
        out = swap(c, tube, 1)
        assert out.ok, out.reason
        reach_a2 = c._routes(B)[1]
        assert min(tube.lowest.values()) >= 0.0, tube.lowest            # T1 and T2: nothing behind rest
        from_here(tube)
        out = swap(c, tube, 0)
    assert out.ok, out.reason
    assert not c.paused
    lines = pair_lines(caplog)
    assert "A1 into h0 past A2" in lines[-1] and "U 1550 (route)" in lines[-1], lines
    assert reach_a2 is not None and reach_a2 < 1550, reach_a2           # saved, start-anchored, not U's source
    assert float(c._selection_unload_recipe["clearance_observed_mm"]) >= 1456.0 - RES
    assert_clean(tube)
    # the 100 mm grip (N4): no slot ever behind its rest, and A2, withdrawn under U = 1650 - 100 by its count, stays
    # at least (real route 1665 - U 1550) ahead of rest less the tip's 2 mm past the sensor at the inlet clear
    assert min(tube.lowest.values()) >= 0.0, tube.lowest
    assert tube.lowest[1] >= 1665.0 - 1550.0 - 2.0 - RES, tube.lowest      # (in the third swap)


def test_int17_forced_contact_backs_off_behind_parked_start(rig, caplog):
    """V1b (S3): the merge lies further from the sensor than A2's plan point, so A2 there still blocks A1. A1 is
    parked at its learned W 1460 (U_B 1500): F = min(80, 1500 - 1460) = 40. It meets A2 about 47 mm out, backs
    off behind its parked start (within F) to 75-80 mm behind the contact, A2 steps on, and A1 passes. On
    13b4b3a this is int-17's stop: `clearance`."""
    c, u, p, tube, store = int17(rig, hub_at={0: 180.0, 1: 125.0}, e=1460)
    tube.check_occupant = False       # T2 is the set-up (A2's localization back-off is rev 10's 75 mm check)
    out = swap(c, tube, 1)
    assert out.ok, out.reason
    back = (c.loaded.parked(A) or {}).get("back_mm")
    assert back is not None and abs(back - 1460.0) <= RES, c.loaded.parked(A)
    start = tube.pos[0]
    tube.allow_behind = 40.0
    tube.pair_start = start
    tube.occupant = 1
    tube.check_occupant = False
    tube.occupant_cmds[:] = []
    from_here(tube)
    with caplog.at_level(logging.INFO):
        out = c.select_tool(0)
    assert out.ok, out.reason
    state = pair(c)
    assert not state.get("stop"), state
    rounds = state["rounds"]
    assert rounds and all(r["p_lo"] >= -40.0 - RES for r in rounds), rounds
    assert any(r["p_lo"] < -RES for r in rounds), rounds                # the floor was used
    assert all(r["clearance_min"] >= R - RES for r in rounds), rounds
    assert tube.lowest[0] >= start - 40.0 - RES - 1.0, (tube.lowest, start)
    assert c._routes(B)[0] is not None                                  # A2's clearance learned
    assert assert_b_clear_at_steps(tube, b=0)
    assert_clean(tube)


# ----- V2, V3, V5: U's sources and basis ------------------------------------------------------------------------
def u_rig(rig):
    c, u, p, tube, store = tube_rig(rig, under_read=1.0)
    labelled(c)
    target(p)
    return c, u, p, tube, store


@pytest.mark.parametrize("own, head, routes, expected", [
    ((1600.0, True), None, {}, (1472.0, "rest_run")),
    ((None, False), 1600, {}, (1500.0, "head_mm")),
    ((None, False), None, {"A1": 1650}, (1550.0, "route")),
    ((1550.0, False), None, {"A1": 1650}, (1550.0, "route")),           # a start-anchored run is not the source
    ((1700.0, False), None, {"A1": 1650}, (1550.0, "route")),           # ... and never raises U
    ((1550.0, False), None, {}, (1550.0, "start")),
    ((1425.0, True), None, {"A1": 1600}, (1500.0, "route")),            # B1: the max (a to-rest REST record)
    ((None, False), 1660, {"A1": 1500}, (1560.0, "head_mm")),
])
def test_U_prefers_rest_anchored_sources(rig, own, head, routes, expected):
    c, u, p, tube, store = u_rig(rig)
    target(p, routes=routes)
    if head is not None:
        seed(c, store, A, head=head)
    c._retract_bound = lambda d: own if own[0] is not None else (None, False)
    value, source = c._occupant_bound(A, {})
    assert (round(value, 1), source) == expected


def test_U_from_reach_and_interim_only_when_nothing_rest_anchored(rig):
    c, u, p, tube, store = u_rig(rig)
    c._write_routes(A, None, 1580, "test: reach")
    assert c._occupant_bound(A, {}) == (1580.0, "start")
    c._write_routes(A, None, None, "test: dropped")
    target(p, u=1700)
    assert c._occupant_bound(A, {}) == (1700.0, "interim")
    target(p)
    assert c._occupant_bound(A, {}) == (None, None)


def test_U_and_plan_cap_are_from_the_sensor(rig):
    """V3: capture 23, tip shaping 115: U from a start-anchored run of 1550 is 1550, not 1458, and the plan
    withdrawal's cap is the same U."""
    c, u, p, tube, store = u_rig(rig)
    c._retract_bound = lambda d: (1550.0, False)
    recipe = {"source": A, "rb25": {"plan": "fallback"}, "reverse_before_mm": 115.0}
    assert c._occupant_bound(A, recipe) == (1550.0, "start")
    cap, step_cap = c._rb25c_cap(recipe)
    assert cap == 1550.0 and step_cap == 1550.0, (cap, step_cap)
    rest = {"source": A, "rb25": {"plan": "rest"}, "reverse_before_mm": 115.0}
    assert c._rb25c_cap(rest) == (None, None)                           # a to-rest plan is bounded by rest


def test_U_is_never_widened_by_E_reach_or_pair(rig):
    """V5 (S2): reach does not move a rest-anchored U; a head_mm measured from REST does (the max)."""
    c, u, p, tube, store = u_rig(rig)
    target(p, routes={"A1": 1500})
    c._retract_bound = lambda d: (None, False)
    assert c._occupant_bound(A, {}) == (1400.0, "route")
    c._write_routes(A, 1700, 1700, "test: a long clear and reach")
    assert c._occupant_bound(A, {}) == (1400.0, "route")
    seed(c, store, A, head=1660)
    assert c._occupant_bound(A, {}) == (1560.0, "head_mm")


# ----- V4: U below E --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("printing", [False, True])
def test_U_below_E_steps_to_U_then_stops_with_E_in_the_text(rig, caplog, printing):
    """A1 (occupant) ships route 1500, so U 1400; E 1477 from A2's measured clearance; A2 blocked throughout by a
    snag. A1's steps end at W_max 1400 and the stop is the bound, naming where the other slots cleared."""
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1600.0, 1: 1600.0}, hub_at={0: 100.0, 1: 150.0})
    target(p, routes={"A1": 1500})
    in_print(c, printing)
    c._write_routes(B, 1477, None, "test: A2's clearance")
    tube.snag[1] = 100.0
    with caplog.at_level(logging.INFO):
        out = c.select_tool(1)
    assert not out.ok
    state = pair(c)
    assert state.get("stop") == "bound", state
    assert (state["u"], state["e"]) == (1400.0, 1477), state
    w_max = float(c._selection_unload_recipe["rb25c_w_max"])
    assert 1400.0 - RES <= w_max <= 1400.0 + 0.5, w_max
    text = words(c, out.reason)
    assert "as far as openACE pulls it back" in text and "needed about 1477 mm" in text, text
    assert "ace0" not in text and "h0" not in text, text
    assert any("U is below E" in line for line in pair_lines(caplog)), pair_lines(caplog)
    assert bool(c.paused) == printing
    assert_clean(tube)


def test_U_below_E_own_E_names_the_occupant_itself(rig):
    """S1 (review): E from the occupant's own clear_mm is not "the other slots"."""
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1600.0, 1: 1600.0}, hub_at={0: 100.0, 1: 150.0})
    target(p, routes={"A1": 1500})
    c._write_routes(A, 1477, None, "test: A1's own clearance, learned on another route state")
    tube.snag[1] = 100.0
    out = c.select_tool(1)
    assert not out.ok
    state = pair(c)
    assert state.get("stop") == "bound" and state.get("e_source") == "own", state
    text = words(c, out.reason)
    assert "A1 itself needed about 1477 mm last time" in text, text
    assert "other slots" not in text, text


def test_U_below_E_occupant_that_clears_before_U_passes(rig):
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1600.0, 1: 1600.0}, hub_at={0: 158.0, 1: 150.0})
    target(p, routes={"A1": 1500})
    c._write_routes(B, 1477, None, "test: A2's clearance")
    out = c.select_tool(1)
    assert out.ok, out.reason
    assert not pair(c).get("stop"), pair(c)
    assert c._routes(A)[0] is not None
    assert_clean(tube)


# ----- V6-V9, V11: B's floor -------------------------------------------------------------------------------------
def floor_rig(rig, routes, ratio=(1.0, "decoder"), behind=30.0):
    """A1 occupant (legacy, route 1650 -> U 1550) needs W >= 1358 (five steps past its 900 plan); A2 (B) parked
    CLEAR `behind` mm behind its merge (1000 from rest, real route 1400) with its count from the sensor."""
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1650.0, 1: 1400.0}, hub_at={0: 200.0, 1: 1000.0},
                                    b_pos=1000.0 - behind)
    target(p, routes=routes)
    c.loaded.set_parked(B, None, clear=True, back_mm=1400.0 - tube.pos[1])
    tube.rev[1] = [ratio]
    tube.pair_start = tube.pos[1]
    tube.check_occupant = False                   # checked at the pair's steps instead (assert_b_clear_at_steps)
    from_here(tube)
    return c, u, p, tube, store


MOTOR_TRUE_STOP = "clearance"   # (1.2, motor): the decoder over-reads; B's real start creeps until the 80 mm fails


@pytest.mark.parametrize("ratio", [(1.0, "decoder"), (1.08, "decoder"), (1.2, "decoder"), (1.2, "motor"),
                                   (0.92, "decoder")])
def test_incoming_floor_is_fixed_for_the_pair(rig, ratio):
    """V6: F = min(80, U_B - back_mm) = 80 (route 1400 -> U_B 1300, back 430); every retreat ends within F of the
    pair start by the larger count, five rounds do not compound it, and B passes (or, motor-true over-read, the
    creep or clearance stop ends it)."""
    c, u, p, tube, store = floor_rig(rig, {"A1": 1650, "A2": 1400}, ratio=ratio)
    start = tube.pos[1]
    tube.allow_behind = 80.0
    out = c.select_tool(1)
    state = pair(c)
    assert state.get("f") == 80.0, state
    rounds = state["rounds"]
    assert all(r["p_lo"] >= -80.0 - RES for r in rounds), rounds
    if ratio[1] == "motor" and ratio[0] > 1.0:
        assert not out.ok and state.get("stop") == MOTOR_TRUE_STOP, (out.reason, state)
    else:
        assert out.ok, out.reason
        assert len(rounds) >= 4, rounds
    assert tube.lowest[1] >= start - 80.0 - RES - 1.0, (tube.lowest, start)
    if out.ok:
        assert assert_b_clear_at_steps(tube)
    assert_clean(tube)


def test_incoming_floor_is_capped_by_its_own_U(rig):
    """S1: U_B - back_mm = 30 gives F = 30."""
    c, u, p, tube, store = floor_rig(rig, {"A1": 1650, "A2": 560})
    start = tube.pos[1]
    tube.allow_behind = 30.0
    out = c.select_tool(1)
    state = pair(c)
    assert state.get("f") == 30.0, state
    assert out.ok, out.reason
    assert tube.lowest[1] >= start - 30.0 - RES - 1.0, (tube.lowest, start)
    assert assert_b_clear_at_steps(tube)
    assert_clean(tube)


def test_clearance_stop_quotes_the_contact(rig):
    """V6 with no rest-anchored U_B (S1: F = 0) and V9: the pair stops on clearance as in rev 10, and the text
    quotes where B met resistance instead of 'did not get past'."""
    c, u, p, tube, store = floor_rig(rig, {"A1": 1650})
    out = c.select_tool(1)
    assert not out.ok
    state = pair(c)
    assert state.get("f") == 0.0 and state.get("stop") == "clearance", state
    text = words(c, out.reason)
    assert "A2 met resistance once at about 60 mm from where it started" in text, text
    assert "did not get past" not in text, text
    assert_clean(tube)


def test_floor_is_set_when_first_needed_without_a_prior_ratio(rig):
    """S2: no reverse ratio is known for B when the pair begins; F is set at the first round that needs it, from
    the ratio B's own retreat measured, and stays fixed for the rest of the pair."""
    c, u, p, tube, store = floor_rig(rig, {"A1": 1650, "A2": 1400})
    assert c._r_max(B) is None
    tube.allow_behind = 80.0
    seen = []
    original = c._pair_floor

    def floor(b):
        seen.append(c._r_max(b))
        return original(b)
    c._pair_floor = floor
    out = c.select_tool(1)
    assert out.ok, out.reason
    assert len(seen) == 1 and seen[0] is not None, seen                 # once, after a measured retreat
    assert pair(c).get("f") == 80.0, pair(c)


def test_floor_scales_back_mm_by_the_ratio_motor_true(rig):
    """S2: decoder 0.92 x motor, the motor physical (the larger count). back_mm 430 is a decoder count, so on the
    larger count it is 430 / 0.92 = 467; route 620 -> U_B 520: F = 520 - 467 = 53, not min(80, 90). B never goes
    further than that behind its start, really."""
    c, u, p, tube, store = floor_rig(rig, {"A1": 1650, "A2": 620}, ratio=(0.92, "motor"))
    start = tube.pos[1]
    tube.allow_behind = 53.0
    out = c.select_tool(1)
    assert out.ok, out.reason
    f = pair(c).get("f")
    assert f is not None and abs(f - (520.0 - 430.0 / 0.92)) < 1.0, pair(c)
    assert tube.lowest[1] >= start - f - RES - 1.0, (tube.lowest, start, f)
    assert assert_b_clear_at_steps(tube)
    assert_clean(tube)


def test_floor_values(rig):
    """V7/V8 (S1): F for each kind of pair start (B's ratio seen: 1.0)."""
    c, u, p, tube, store = u_rig(rig)
    target(p, routes={"A2": 1400})
    c._rb25c_start = (B, "clear", 430.0)
    assert c._pair_floor(B) == 0.0                                      # no ratio measured: nothing to scale by
    c._note_reverse(B, 100, 100.0, 100.0)
    assert c._pair_floor(B) == 80.0
    c._rb25c_start = (B, "clear", 1350.0)
    assert c._pair_floor(B) == 0.0                                      # already past its U_B
    c._rb25c_start = (B, "clear", None)                                 # a localization point
    assert c._pair_floor(B) == 0.0
    c._rb25c_start = (B, "rest", None)
    assert c._pair_floor(B) == 0.0
    c._rb25c_start = None                                               # in transit, unknown
    assert c._pair_floor(B) == 0.0
    target(p)
    c._rb25c_start = (B, "clear", 430.0)
    assert c._pair_floor(B) == 0.0                                      # no rest-anchored U_B


def test_a_load_that_used_the_floor_learns_no_head_mm(rig):
    """V11 (S5): B's pair went below its start; B loads; no head_mm, and B's own bound is start-anchored. Forced
    REST variant: the floor patched on for a REST start; the guard, not the start kind, keeps head_mm unlearned."""
    c, u, p, tube, store = floor_rig(rig, {"A1": 1650, "A2": 1400})
    tube.allow_behind = 80.0
    out = c.select_tool(1)
    assert out.ok, out.reason
    assert any(r["p_lo"] < -RES for r in pair(c)["rounds"]), pair(c)
    assert distances(c, store, B)[1] is None
    assert c._retract_bound(B)[1] is False


def test_the_floor_guard_drops_rest_learning(rig):
    """S5, the forced REST variant: whatever the start kind, a pair below its start leaves nothing to learn
    head_mm from, and the run is start-anchored. (A REST start gets F = 0, test_floor_values; a REST B against an
    unmeasured hub stages instead of pairing, so the guard is driven directly.)"""
    c, u, p, tube, store = u_rig(rig)
    c._rb25_attempt = (B, 0.0, 0.0, "clean", None)
    c._rb25_pending_head = (B, 1400.0, 1400.0, "clean", None)
    c._rb25c_start = (B, "rest", None)
    c._pair_no_learning(B)
    assert c._rb25_attempt is None and c._rb25_pending_head is None
    assert c._rb25c_start == (B, "clear", None)
    c._rb25c_start = (A, "rest", None)
    c._pair_no_learning(B)
    assert c._rb25c_start == (A, "rest", None)                         # another slot's start is untouched


# ----- V10: the target contract ---------------------------------------------------------------------------------
def test_shipped_route_bounds_cover_shipped_E():
    import importlib.util
    import os
    from tests.klipper.loader import load_extra
    table = load_extra("openace_printer_zr_ultra").ROUTE_DEFAULTS
    path = os.path.join(os.path.dirname(__file__), "..", "..", "tools", "deploy_check_rb25c.py")
    spec = importlib.util.spec_from_file_location("deploy_check_rb25c", path)
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    assert check.problems(table) == [], check.problems(table)
    short = {"h1": dict(table["h1"], route_mm={"A1": 1550, "A2": 1650, "A4": 1625})}
    found = check.problems(short)
    assert found and "A1" in found[0], found



def test_B_record_after_a_stop_behind_its_start(rig):
    """§3.4.1 "Where B ends": the pair stops (A1's bound, route 1100 -> U 1000) with B behind its parked start
    (F used); B's record is written from where it is, so the next pair starts from there."""
    c, u, p, tube, store = floor_rig(rig, {"A1": 1100, "A2": 1400})
    back = c.loaded.parked(B)["back_mm"]
    tube.allow_behind = 80.0
    out = c.select_tool(1)
    assert not out.ok
    state = pair(c)
    assert state.get("stop") == "bound", state
    below = 970.0 - tube.pos[1]
    assert below > RES, tube.pos
    record = c.loaded.parked(B) or {}
    assert record.get("clear") and abs(record.get("back_mm") - (back + below)) <= 1.0, (record, back, below)
    assert_clean(tube)


def test_B_record_after_a_non_stop_exit_behind_its_start(rig):
    """N2: an exit of the pair that is not a pair stop (here the attempt budget) after B went behind its start
    records B where it is, too."""
    c, u, p, tube, store = floor_rig(rig, {"A1": 1650, "A2": 1400})
    back = c.loaded.parked(B)["back_mm"]
    tube.allow_behind = 80.0
    c._pair_step = lambda *args, **kwargs: "adaptive attempt budget exhausted"
    out = c.select_tool(1)
    assert not out.ok
    assert not pair(c).get("stop"), pair(c)
    below = 970.0 - tube.pos[1]
    assert below > RES, tube.pos
    record = c.loaded.parked(B) or {}
    assert record.get("clear") and abs(record.get("back_mm") - (back + below)) <= 1.0, (record, back, below)


def test_contact_range_never_reads_negative(rig):
    """A contact behind the pair start (B below it after F) is quoted from 0, not as "-5-60 mm"."""
    c, u, p, tube, store = floor_rig(rig, {"A1": 1650, "A2": 1400}, ratio=(1.2, "motor"))
    out = c.select_tool(1)
    assert not out.ok
    assert "about -" not in words(c, out.reason), out.reason
