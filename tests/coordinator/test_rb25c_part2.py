"""RB-25C Part 2 (docs/design/2026-12-07-rb25-unknown-routes-converge.md §3.1-§3.5, rev 6): measured retracts
until the hub clears. The occupant is retracted from the head's sensor in counted steps; the swap's own
incoming feed passing proves the hub clear; that retract plus a shipped margin is the slot's `clear_mm`.
Later swaps park by it and raise it when it falls short. A slot never retracts further back than where its
current load started (`run_mm`, `start_back_mm`, the route's `reach_mm`); steps past the plan stop at 0.92 of
that bound; with no bound known, today's alternation runs unchanged.

Reverse readings in the tests are the measured range, 0.92 to 1.02 (reported / real).

Hardware 2026-12-06/07 (int-13, Head 2): no slot ever learned (every start CLEAR or UNKNOWN), each swap
paid a ~60 s locate and the 900 mm fallback left the outgoing filament in the shared tube.
"""
import math

import pytest

from openace.model.loaded import Evidence, HeadLoad
from tests.coordinator.test_slot_distances import A, B, distances, tube_rig, watch_order

ZRU_HEAD = {0: 1650.0, 1: 1400.0}
ZRU_HUB = {0: 412.0, 1: 380.0}
MARGIN = 25                        # CLEAR_MARGIN_MM


def routes(c, d):
    return c._routes(d)


def head_rig(rig, **kw):
    """Nothing learned. A loaded into the empty head from CLEAR (behind its hub), B UNKNOWN 300 mm out."""
    c, u, p, tube, store = tube_rig(rig, head_at=ZRU_HEAD, hub_at=ZRU_HUB, **kw)
    tube.pos[0] = ZRU_HUB[0] - 80.0
    c.loaded.set_parked(A, None, clear=True)
    out = c.select_tool(0)
    assert out.ok, out
    tube.pos[1] = 300.0
    c.loaded.set_parked(B, None, back_mm=900.0)
    return c, u, p, tube, store


def swap_moves(u, start):
    return u.moves[start:]


def located(moves):
    return [m for m in moves if ":locate:" in m[3] or ":stage:" in m[3]]


def steps(c):
    return [a for a in (c.adaptive_status or {}).get("attempts", []) if "clearance" in a or "backoff" in a]


@pytest.mark.parametrize("under_read", [0.92, 1.0, 1.02])   # the measured reverse readings
@pytest.mark.parametrize("b_record", ["unknown", "clear"])
def test_unknown_routes_converge_to_hub_parking(rig, under_read, b_record):
    c, u, p, tube, store = head_rig(rig, under_read=under_read)
    if b_record == "clear":
        tube.pos[1] = ZRU_HUB[1] - 80.0
        c.loaded.set_parked(B, None, clear=True)
    bad = watch_order(tube)
    plans = []
    for i, tool in enumerate([1, 0, 1, 0, 1, 0]):
        start = len(u.moves)
        out = c.select_tool(tool)
        assert out.ok, (i, out)
        plans.append(c._selection_unload_recipe["rb25"]["plan"])
        if i >= 2:
            assert not located(swap_moves(u, start)), (i, located(swap_moves(u, start)))
            assert plans[-1] == "clear", plans
            assert not c.adaptive_status.get("extensions"), (i, c.adaptive_status.get("extensions"))
    assert routes(c, A)[0] is not None and routes(c, B)[0] is not None
    for d in (A, B):
        assert distances(c, store, d) == (None, None)       # nothing rest-anchored was invented
    assert not bad, bad
    assert tube.lowest[0] > -100 and tube.lowest[1] > -100 and not tube.out_of_unit


def test_clear_mm_is_the_retract_when_the_incoming_passed_plus_margin(rig):
    c, u, p, tube, store = head_rig(rig)
    out = c.select_tool(1)
    assert out.ok, out
    clear_a = routes(c, A)[0]
    withdrawn = float(c._selection_unload_recipe["clearance_observed_mm"])
    assert clear_a == int(math.ceil(withdrawn)) + MARGIN, (clear_a, withdrawn)
    # it cleared: A is behind its hub, and recorded so (passage)
    assert tube.pos[0] <= ZRU_HUB[0]
    record = c.loaded.parked(A)
    assert record.get("clear") and record.get("back_mm"), record


def test_a_clean_first_pass_saves_without_a_contact(rig):
    c, u, p, tube, store = tube_rig(rig)                    # short stretch: 900 mm clears the hub
    tube.pos[0] = 1250.0 - 80.0
    c.loaded.set_parked(A, None, clear=True)
    assert c.select_tool(0).ok
    c.loaded.set_parked(B, None, clear=True)
    tube.pos[1] = 1000.0 - 80.0
    assert c.select_tool(1).ok
    assert not c.adaptive_status.get("extensions")
    withdrawn = float(c._selection_unload_recipe["clearance_observed_mm"])
    assert routes(c, A)[0] == int(math.ceil(withdrawn)) + MARGIN


def test_a_later_block_raises_clear_mm_by_the_steps(rig):
    c, u, p, tube, store = head_rig(rig)
    assert c.select_tool(1).ok and c.select_tool(0).ok
    clear_a = routes(c, A)[0]
    c._write_routes(A, clear_a - 200, routes(c, A)[1], "test: short")
    assert c.select_tool(1).ok
    assert c.adaptive_status.get("extensions"), "the short value was met and stepped past"
    raised = routes(c, A)[0]
    assert raised > clear_a - 200, (raised, clear_a)
    assert tube.pos[0] <= ZRU_HUB[0]


@pytest.mark.parametrize("under_read", [0.92, 1.02])
def test_no_retract_goes_past_where_the_load_started(rig, under_read):
    """A wildly long `clear_mm` (the whole route and more) only costs travel: the retract stops where the
    occupant's load started, never out of its unit."""
    c, u, p, tube, store = head_rig(rig, under_read=under_read)
    assert c.select_tool(1).ok and c.select_tool(0).ok
    c._write_routes(A, 4000, routes(c, A)[1], "test: wildly long")
    c.select_tool(1)
    assert tube.lowest[0] > -100 and not tube.out_of_unit, tube.lowest


def test_steps_past_the_plan_stop_at_the_bound_from_a_merge_start(rig):
    """A snag in B's path: B never passes, A steps back, but never behind where its load started (behind a
    merge: the hub-to-unit length absorbs the reverse error, no 0.92), then the swap stops with the
    evidence (both slots named)."""
    c, u, p, tube, store = head_rig(rig)
    base = tube.limit
    tube.limit = lambda slot: (min(base(slot), 200.0) if slot == 1 and base(slot) is not None else base(slot))
    out = c.select_tool(1)
    assert not out.ok
    recipe = c._selection_unload_recipe
    assert float(recipe["clearance_observed_mm"]) <= recipe["rb25c_cap"] + 1, recipe    # never past its start
    assert tube.lowest[0] > -100 and not tube.out_of_unit
    assert c._label(A) in out.reason and c._label(B) in out.reason, out.reason
    # what was seen, not a claim it cannot prove; never behind the generic "broken piece" text
    assert "as far back as" not in out.reason and "broken piece" not in out.reason, out.reason


# Rev 7's test 8e (`test_no_bound_keeps_todays_alternation`: with no run, start or reach known the steps ran past
# 900 mm up to the adaptive caps) is replaced by rev 10b's R8-3c: an occupant with no bound U takes no steps past its
# plan withdrawal (tests/coordinator/test_rb25c_rev10.py::test_occupant_without_bound_takes_no_steps_past_plan).


def test_reverse_reading_changes_between_swaps(rig):
    c, u, p, tube, store = head_rig(rig, under_read=0.92)
    assert c.select_tool(1).ok and c.select_tool(0).ok
    tube.under_read = 1.02
    for tool in (1, 0, 1, 0):
        assert c.select_tool(tool).ok
    assert tube.lowest[0] > -100 and tube.lowest[1] > -100 and not tube.out_of_unit
    assert tube.pos[1] <= ZRU_HUB[1]


def test_load_started_in_the_shared_tube_uses_the_route_reach(rig):
    """§3.0.2 with a learned route: the slot found in the shared tube started its run INSIDE the tube (its own
    run would be short of the merge): its withdrawal and the pair's steps are bounded by the route's reach."""
    from tests.coordinator.test_rb25c_part1 import stranded
    c, u, p, tube, store = stranded(rig)
    fp = c._slot_fingerprint(A)
    c._write_routes(A, None, 1250, "test: reach")
    tube.u.moves.clear()
    out = c.unload_head("h0")
    pulls = sum(m[2] for m in tube.u.moves if m[0] == "retract" and m[1] == 0)
    assert pulls <= 1250 + 1, pulls
    assert tube.lowest[0] > -100 and not tube.out_of_unit


def test_unload_parks_by_clear_mm_silently(rig):
    c, u, p, tube, store = head_rig(rig)
    assert c.select_tool(1).ok and c.select_tool(0).ok
    from openace.binding.ui_status import slot_position
    before = slot_position(c.loaded.parked_records(), "ace0", 1)
    out = c.unload_head("h0")
    assert out.ok, out
    assert c._selection_unload_recipe["rb25"]["plan"] == "clear"
    record = c.loaded.parked(A)
    assert record.get("clear") and record.get("back_mm"), record
    assert tube.pos[0] <= ZRU_HUB[0]
    assert out.reason in ("", None) or "hub" not in out.reason, out.reason
    assert slot_position(c.loaded.parked_records(), "ace0", 1) == before


def test_clear_mm_never_becomes_hub_or_head_mm(rig):
    c, u, p, tube, store = head_rig(rig)
    for tool in (1, 0, 1):
        assert c.select_tool(tool).ok
    assert distances(c, store, A) == (None, None) and distances(c, store, B) == (None, None)


def test_run_start_back_and_routes_survive_a_restart(rig):
    import ast
    from openace.model.persistence import from_document, to_document
    c, u, p, tube, store = head_rig(rig)
    assert c.select_tool(1).ok
    doc = ast.literal_eval(repr(to_document(store.snapshot())))
    state = from_document(doc)
    entry = [v for k, v in state.slot_distances.items() if k.endswith("ace0:0")][0]
    assert entry.get("clear_mm") and entry.get("reach_mm"), entry


def test_rb25c_fields_validate(rig):
    from openace.model.persistence import PersistenceError, validated_slot_distance
    good = {"head": "h0", "unit": "ace0", "slot": 0, "hub_mm": None, "head_mm": None, "fingerprint": "x",
            "clear_mm": 1200, "reach_mm": 1300, "counts": 2}      # RB-34: as this build writes it
    assert validated_slot_distance("h0<-ace0:0", good)["clear_mm"] == 1200
    for bad in ({"clear_mm": 5}, {"reach_mm": "far"}, {"clear_mm": 1200.5}):
        with pytest.raises(PersistenceError):
            validated_slot_distance("h0<-ace0:0", dict(good, **bad))


def test_steps_past_the_plan_stop_at_092_of_a_bound_from_rest(rig):
    """A bound measured from REST has only the feeder's grip behind it: steps past the plan stop at 0.92 of
    it (rev 6 delta 1), at the worst measured under-read too."""
    c, u, p, tube, store = tube_rig(rig, head_at=ZRU_HEAD, hub_at=ZRU_HUB, under_read=0.92)
    c.config.read_slot_distances = None                    # no rest-anchored learning: the run is the bound
    c.config.save_slot_distances = None
    assert c.select_tool(0).ok                              # A from rest: run 1650
    load = c.loaded.get("h0")
    assert load.run_mm and load.start_back_mm is None, load
    tube.pos[1] = 150.0                                     # B behind its hub, a snag 150 mm on (rev 10: B
                                                            # must be 80 mm behind its contact before A steps)
    c.loaded.set_parked(B, None, clear=True)
    base = tube.limit
    tube.limit = lambda slot: (min(base(slot), 300.0) if slot == 1 and base(slot) is not None else base(slot))
    out = c.select_tool(1)
    assert not out.ok
    recipe = c._selection_unload_recipe
    withdrawn = float(recipe["clearance_observed_mm"])
    # rev 11b (§3.4.4): the cap IS U, the run from REST x 0.92 (source "rest_run"), from the head's sensor
    assert c._occupant_bound(A, recipe)[1] == "rest_run", c._occupant_bound(A, recipe)
    assert abs(recipe["rb25c_cap"] - 0.92 * load.run_mm) < 1, (recipe["rb25c_cap"], load.run_mm)
    assert withdrawn <= recipe["rb25c_cap"] + 1, withdrawn
    # it got there (the steps ran to the 0.92 cap): without the share it would have gone further. RB-34: U is
    # judged on the larger count (here the motor), so it is that count that reaches the cap
    assert float(recipe["rb25c_w_max"]) >= recipe["rb25c_cap"] - 105, (recipe["rb25c_w_max"], recipe["rb25c_cap"])
    assert tube.lowest[0] > -100 and 0 not in tube.out_of_unit, tube.lowest   # the occupant (A) stays in


@pytest.mark.parametrize("ur", [0.92, 1.02])
def test_converged_parking_is_not_cut_short(rig, ur):
    """Spec test 8: once converged, parking by `clear_mm` is the full value; the bound includes the count
    that brought the slot to its start (`start_back_mm`), so a reading change does not cut it short."""
    c, u, p, tube, store = head_rig(rig, under_read=0.92)
    for tool in (1, 0):
        assert c.select_tool(tool).ok
    tube.under_read = ur
    for i, tool in enumerate((1, 0, 1, 0)):
        load = c.loaded.get("h0")
        assert load.start_back_mm and load.start_back_mm > 900, (ur, i, load)   # captured before the clear
        clear = routes(c, load.destination)[0]          # the value this parking uses
        assert c.select_tool(tool).ok, (ur, i)
        recipe = c._selection_unload_recipe
        assert recipe["rb25"]["plan"] == "clear", recipe["rb25"]
        assert recipe["path_clear_mm"] >= clear - 1, (ur, i, recipe["path_clear_mm"], clear)   # not capped


@pytest.mark.parametrize("under_read", [0.92, 1.0, 1.02])
def test_clear_mm_does_not_creep(rig, under_read):
    """Raised only when steps past the plan ran (review 2026-12-07: it crept up on every swap)."""
    c, u, p, tube, store = head_rig(rig, under_read=under_read)
    assert c.select_tool(1).ok and c.select_tool(0).ok
    values = []
    for tool in (1, 0, 1, 0):
        assert c.select_tool(tool).ok
        values.append((routes(c, A)[0], routes(c, B)[0]))
    assert len(set(values)) == 1, values


@pytest.mark.parametrize("learn, run", [(0.92, 1.02)])
def test_an_unload_parking_is_unproven_until_a_passage(rig, learn, run):
    """Review 2026-12-07: learned at 0.92, an Unload at 1.02 parks A ~40 mm past its hub. Recorded unproven;
    the next load into the empty head that meets it steps A back (within its bound) and retries, and its
    passage proves A clear."""
    c, u, p, tube, store = head_rig(rig, under_read=learn)
    assert c.select_tool(1).ok and c.select_tool(0).ok
    tube.under_read = run
    assert c.unload_head("h0").ok
    record = c.loaded.parked(A)
    assert record.get("clear") and record.get("unproven"), record
    c.config.load_attempts = 5                              # the shipped default (the rig runs with 1)
    out = c.select_tool(1)
    assert out.ok, out.reason
    assert tube.pos[0] <= ZRU_HUB[0], tube.pos
    record = c.loaded.parked(A)
    assert record.get("clear") and not record.get("unproven"), record
    assert tube.lowest[0] > -100 and not tube.out_of_unit


def test_an_unproven_sibling_is_named_when_it_cannot_be_stepped(rig):
    c, u, p, tube, store = head_rig(rig, under_read=0.92)
    assert c.select_tool(1).ok and c.select_tool(0).ok
    tube.under_read = 1.02
    assert c.unload_head("h0").ok
    c._write_routes(A, routes(c, A)[0], None, "test: no reach")     # no bound to step it within
    c.config.load_attempts = 1
    out = c.select_tool(1)
    assert not out.ok
    assert c._label(A) in out.reason and "Possible causes" in out.reason, out.reason
    assert "broken piece" not in out.reason, out.reason


def test_run_and_fed_survive_a_restart(rig):
    import ast
    from openace.model.persistence import from_document, to_document
    c, u, p, tube, store = head_rig(rig)
    assert c.select_tool(1).ok
    doc = ast.literal_eval(repr(to_document(store.snapshot())))
    doc["loads"] = {"h0": {"state": "loaded", "destination": {"head": "h0", "unit": "ace0", "slot": 1},
                           "identity": None, "evidence": "toolhead_sensor", "run_mm": 1070.0,
                           "start_back_mm": 900.0, "counts": 2}}     # RB-34 M2: as this build writes it
    state = from_document(ast.literal_eval(repr(doc)))
    assert state.loads["h0"].run_mm == 1070.0 and state.loads["h0"].start_back_mm == 900.0
    doc["loads"] = {"h0": {"state": "unknown", "destination": {"head": "h0", "unit": "ace0", "slot": 1},
                           "identity": None, "evidence": "in_transit", "fed_mm": 140.0, "counts": 2}}   # RB-34 rev 3c
    state = from_document(ast.literal_eval(repr(to_document(from_document(doc)))))
    assert state.loads["h0"].fed_mm == 140.0


def test_a_known_clearance_is_not_raised_without_steps(rig):
    """Review 2026-12-07: a parking whose count read a little over its target, with no steps past it, does
    not raise `clear_mm` (it crept up on every swap)."""
    c, u, p, tube, store = head_rig(rig)
    assert c.select_tool(1).ok and c.select_tool(0).ok
    clear, reach = routes(c, A)
    recipe = {"source": A, "clearance_observed_mm": clear + 7.0, "rb25": {"plan": "clear"}}
    c._rb25c_note_passage(A, recipe, False)
    c._rb25c_after_commit(B)
    assert routes(c, A)[0] == clear
    c._rb25c_note_passage(A, dict(recipe, clearance_observed_mm=clear + 30.0), True)
    c._rb25c_after_commit(B)
    assert routes(c, A)[0] == clear + 30


def test_stepping_an_unproven_sibling_never_passes_its_reach(rig):
    """Delta review 2026-12-07: the unproven sibling's steps stop at its route's reach, however many presses
    meet resistance (a snag in B's own tube keeps failing the load)."""
    c, u, p, tube, store = head_rig(rig, under_read=0.92)
    assert c.select_tool(1).ok and c.select_tool(0).ok
    tube.under_read = 1.02
    assert c.unload_head("h0").ok
    back = float(c.loaded.parked(A)["back_mm"])
    reach = int(back) + 30
    c._write_routes(A, routes(c, A)[0], reach, "test: reach just above the parking")
    base = tube.limit
    tube.limit = lambda slot: (min(base(slot), 150.0) if slot == 1 and base(slot) is not None else base(slot))
    c.config.load_attempts = 5
    for _press in range(3):
        assert not c.select_tool(1).ok
        record = c.loaded.parked(A)
        assert float(record.get("back_mm") or 0.0) <= reach, (record, reach)
    assert tube.lowest[0] > -100 and not tube.out_of_unit
