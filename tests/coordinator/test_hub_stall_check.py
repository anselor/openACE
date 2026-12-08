"""RB-26: a load that stalls near the shared hub checks the head's other slots, one at a time
(docs/design/2026-12-02-hub-stall-check.md).

Owner 2026-11-29: "If feeding gets an interruption in the vicinity of the shared hub, try feeding each of
the other slots forward and pull back in sequence", "first you need to pull back A1 or it'll still be
jammed against A2", and "if multiple slots hit an obstruction without reaching the head in the vicinity
of the same distance then there's likely an obstruction in the tube". Acceptance: "Head 2 with A2 left
just past the hub: the next load finds it and clears it, or names the tube."

These run the real coordinator against the RB-25 tube model (`tube_rig`), extended with a blockage in
the shared tube (`block_short`: that far short of the head, for every slot) and a blockage in one slot's
own tube (`own_block`).
"""
import json
import math

import pytest

from openace.model.topology import Destination
from tests.coordinator.test_slot_distances import A, B, UNDER_READS, distances, seed, tube_rig


def blocked_tube(rig, block_short=None, own_block=None, **kw):
    c, u, p, tube, store = tube_rig(rig, **kw)
    base = tube.limit

    def limit(slot):
        lim = base(slot)
        if lim is None:
            return None
        if block_short is not None:
            lim = min(lim, tube.head_at[slot] - block_short)
        if own_block and slot in own_block:
            lim = min(lim, own_block[slot])
        return lim
    tube.limit = limit
    c.config.load_attempts = 3
    return c, u, p, tube, store


def feeds_of(tube, slot):
    return [f for f in tube.feeds if f[0] == slot]


def order_watch(tube):
    """B must never move forward while A's tip is past A's hub (owner: pull A1 back first)."""
    bad = []
    script = tube.script

    def watched(kind, slot, op, commanded):
        if kind == "feeding" and slot == 1 and tube.pos[0] > tube.hub_at[0]:
            bad.append(tube.pos[0])
        return script(kind, slot, op, commanded)
    tube.rig["unit"].travel_script = watched
    return bad


# ----- the acceptance case: another slot's filament left just past the hub, the record silent -------
def test_a_filament_left_past_the_hub_is_found_and_taken_home_and_the_load_goes_on(rig):
    c, u, p, tube, store = blocked_tube(rig)
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    tube.pos[1] = 1100.0                     # B left just past the hub; nothing on record names it
    bad = order_watch(tube)
    out = c.select_tool(0)
    assert out.ok, out
    assert not bad, bad
    assert c.loaded.get("h0").destination == A
    assert tube.pos[1] < tube.hub_at[1] and tube.lowest[1] > -100      # home, never out of its unit
    status = c.hub_check_status
    assert status["state"] == "done" and status["rows"][0]["result"] == "head", status
    assert "reached head h0 during the hub check and was taken home" in c.last_note, c.last_note
    json.dumps(status, allow_nan=False)


def test_a_found_filament_with_no_head_distance_is_unloaded_normally_in_the_same_command(rig):
    """No head distance for B: it is not pulled back a guessed length; the request is planned again as
    a change from B (RB-25 re-plan), so B is unloaded by the normal unload and A loads."""
    c, u, p, tube, store = blocked_tube(rig)
    seed(c, store, A, hub=1200, head=1650)
    tube.pos[1] = 1100.0
    out = c.select_tool(0)
    assert out.ok, out
    assert c.loaded.get("h0").destination == A
    assert tube.pos[1] < tube.hub_at[1] and tube.lowest[1] > -100


# ----- the shared tube --------------------------------------------------------------------------
def test_two_slots_stalling_the_same_distance_short_of_the_head_name_the_tube(rig):
    c, u, p, tube, store = blocked_tube(rig, block_short=300.0)
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    out = c.select_tool(0)
    assert not out.ok
    assert "both stopped about 300 mm short of head h0" in out.reason, out.reason
    assert "the tube they share after the hub" in out.reason, out.reason
    assert tube.pos[1] < tube.hub_at[1] and tube.lowest[1] > -100      # B went back what it was fed
    assert c.hub_check_status["verdict"], c.hub_check_status
    # once per selection: B was probed once (its stretches), not on every retry
    assert len({f[1] for f in feeds_of(tube, 1)}) >= 1
    assert c.hub_check_status["runs"] == 1


def test_retries_after_a_stall_never_pull_the_slot_out_of_its_unit(rig):
    """Each retry pull-back took the share the stalled feed's own pull-back leaves on purpose as a
    remainder, so with the ACE under-reading reverse travel every retry ended further behind rest; the
    third attempt found its slot out of the unit."""
    c, u, p, tube, store = blocked_tube(rig, block_short=300.0)
    c.config.load_attempts = 5
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    c.select_tool(0)
    assert tube.lowest[0] > -100 and not tube.out_of_unit, (tube.lowest, tube.retracts)


def test_the_tube_verdict_falls_back_to_the_hub_reference(rig):
    """No head distances learned: compared by how far past the hub each one stopped."""
    c, u, p, tube, store = blocked_tube(rig, block_short=300.0, head_at={0: 1650.0, 1: 1400.0})
    seed(c, store, A, hub=1200)
    seed(c, store, B, hub=950)
    out = c.select_tool(0)
    assert not out.ok
    assert "past the hub" in out.reason and "both stopped" in out.reason, out.reason


def test_stalls_at_different_places_are_reported_but_not_called_the_tube(rig):
    c, u, p, tube, store = blocked_tube(rig, own_block={0: 1350.0, 1: 1300.0})
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    out = c.select_tool(0)
    assert not out.ok
    assert "both stopped" not in out.reason, out.reason
    assert c.hub_check_status["rows"][0]["result"] == "contact", c.hub_check_status
    assert "during the hub check ace0:1 stopped about 1300 mm from its spool" in out.reason, out.reason
    assert not c.hub_check_status["verdict"]


# ----- when the check does not run ---------------------------------------------------------------
def test_a_stall_in_the_slots_own_tube_short_of_its_hub_moves_no_other_slot(rig):
    c, u, p, tube, store = blocked_tube(rig, own_block={0: 500.0})
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    out = c.select_tool(0)
    assert not out.ok
    assert not feeds_of(tube, 1)
    assert c.hub_check_status.get("runs", 0) == 0


def test_a_slot_reading_empty_is_never_moved(rig):
    c, u, p, tube, store = blocked_tube(rig, block_short=300.0)
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    u.remove(1)
    out = c.select_tool(0)
    assert not out.ok
    assert not feeds_of(tube, 1)
    assert c.hub_check_status["rows"][0]["skipped"], c.hub_check_status


def test_a_head_with_one_route_has_no_check(rig):
    c, u, p, tube, store = blocked_tube(rig, block_short=300.0)
    rig["topo"].rebuild_routes([A, Destination("h1", "ace0", 1)])
    seed(c, store, A, hub=1200, head=1650)
    out = c.select_tool(0)
    assert not out.ok
    assert not feeds_of(tube, 1)


# ----- a stop during the check ---------------------------------------------------------------------
def test_a_stop_while_another_slot_is_probed_leaves_it_on_record_and_the_next_press_takes_it_back(rig):
    c, u, p, tube, store = blocked_tube(rig, block_short=300.0)
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    script = tube.script
    count = {"n": 0}

    def stopping(kind, slot, op, commanded):
        moved = script(kind, slot, op, commanded)
        if kind == "feeding" and slot == 1:
            count["n"] += 1
            if count["n"] == 4:
                c.request_abort("stopped by the operator")
        return moved
    u.travel_script = stopping
    out = c.select_tool(0)
    assert not out.ok
    assert tube.pos[1] > 0
    assert c.loaded.parked(B) is not None                    # B's bound stands on record
    u.travel_script = script
    bad = order_watch(tube)
    out = c.select_tool(0)
    assert not bad, bad
    assert tube.pos[1] < tube.hub_at[1] and tube.lowest[1] > -100


def test_a_refused_save_before_another_slot_moves_stops_the_check(rig):
    c, u, p, tube, store = blocked_tube(rig, block_short=300.0)
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    original = c.loaded.set_parked

    def refuse(d, out_mm, exact=False, **extra):
        if d == B:
            return False
        return original(d, out_mm, exact, **extra)
    c.loaded.set_parked = refuse
    out = c.select_tool(0)
    assert not out.ok
    assert not feeds_of(tube, 1)
    assert "could not record" in out.reason, out.reason


def test_status_numbers_are_json(rig):
    c, u, p, tube, store = blocked_tube(rig, block_short=300.0)
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    c.select_tool(0)
    text = json.dumps(c.hub_check_status, allow_nan=False)
    assert "NaN" not in text and "Infinity" not in text


def test_a_second_found_filament_in_one_command_pauses_with_it_on_record_never_a_bare_failure(rig):
    """The re-plan runs once per command; a slot found at the sensor on the re-planned pass pauses with
    the head's record naming it, so the next press unloads it first."""
    c, u, p, tube, store = blocked_tube(rig)
    seed(c, store, A, hub=1200, head=1650)
    tube.pos[1] = 1100.0
    once = c._select_destination_once

    def as_replanned(selection):
        c._replan_pass = True
        return once(selection)
    c._select_destination_once = as_replanned
    out = c.select_tool(0)
    assert not out.ok and out.stage != "replan", out
    assert "reached head h0 during the hub check" in out.reason, out.reason
    load = c.loaded.get("h0")
    assert load.destination == B and load.moving, load


def test_with_no_hub_learned_a_snag_runs_the_check_and_a_free_slot_ends_home_and_the_load_goes_on(rig):
    """No hub distance: where the hub is cannot be told, so any stall short of the head runs the check. A
    free slot with no head distance reaches the sensor; the load is planned again as a change from it
    (its normal unload) and the requested slot then loads."""
    c, u, p, tube, store = tube_rig(rig, under_read=1.0)
    c.config.load_attempts = 2
    original = tube.limit
    snag = {"on": True}

    def limit(slot):
        lim = original(slot)
        if slot == 0 and snag["on"] and tube.pos[0] <= 200.0:
            return 200.0 if lim is None else min(lim, 200.0)
        return lim
    tube.limit = limit
    feed = c._load_attempt

    def attempt(*args, **kwargs):
        result = feed(*args, **kwargs)
        snag["on"] = False
        return result
    c._load_attempt = attempt
    out = c.select_tool(0)
    assert out.ok, out
    assert c.loaded.get("h0").destination == A
    assert tube.pos[1] < tube.hub_at[1] and tube.lowest[1] > -100 and not tube.out_of_unit


# ----- review of 9cb1de5 ---------------------------------------------------------------------------
def test_b1_a_parked_start_runs_the_check(rig):
    """A1 waiting behind its hub (as RB-25 leaves a departing slot): its start is a parked range, not rest.
    B silently past the hub. The check still runs and the load goes on."""
    c, u, p, tube, store = blocked_tube(rig)
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    tube.pos[0] = 1000.0
    c.loaded.set_parked(A, 1000.0, True, approx=True, low_mm=950.0)
    tube.pos[1] = 1100.0
    bad = order_watch(tube)
    out = c.select_tool(0)
    assert c.hub_check_status.get("runs", 0) == 1, c.hub_check_status
    assert not bad, bad
    assert out.ok, out
    assert tube.pos[1] < tube.hub_at[1]


def test_b1_parked_start_then_second_find_on_the_replanned_pass_pauses_with_it_on_record(rig):
    c, u, p, tube, store = blocked_tube(rig)
    seed(c, store, A, hub=1200, head=1650)
    tube.pos[0] = 1000.0
    c.loaded.set_parked(A, 1000.0, True, approx=True, low_mm=950.0)
    tube.pos[1] = 1100.0
    once = c._select_destination_once

    def as_replanned(selection):
        c._replan_pass = True
        return once(selection)
    c._select_destination_once = as_replanned
    out = c.select_tool(0)
    assert not out.ok and out.stage != "replan", out
    assert c.loaded.get("h0").destination == B
    assert c.loaded.parked(A) is not None                 # A1's range stays on record


def _pull_home_fails(tube, u):
    script = tube.script

    def failing(kind, slot, op, commanded):
        if kind != "feeding" and slot == 1 and "hub_check" not in op:
            return 0.0
        return script(kind, slot, op, commanded)
    u.travel_script = failing
    return script


def test_b2_a_failure_while_a_slot_is_at_the_head_leaves_the_head_naming_that_slot(rig):
    c, u, p, tube, store = blocked_tube(rig)
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    tube.pos[1] = 1100.0
    _pull_home_fails(tube, u)
    out = c.select_tool(0)
    assert not out.ok
    load = c.loaded.get("h0")
    assert load.destination == B and load.moving, load
    assert c.loaded.parked(A) is not None                 # A1's range, not a lost record


def test_b2_the_next_press_after_that_failure_takes_the_slot_out_and_loads(rig):
    c, u, p, tube, store = blocked_tube(rig)
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    tube.pos[1] = 1100.0
    script = _pull_home_fails(tube, u)
    assert not c.select_tool(0).ok
    u.travel_script = script
    out = c.select_tool(0)
    assert out.ok, out
    assert c.loaded.get("h0").destination == A
    assert tube.pos[1] < tube.hub_at[1] and tube.lowest[1] > -100 and tube.lowest[0] > -100


def test_s3_a_refused_save_when_a_slot_is_found_pauses_and_names_it(rig):
    c, u, p, tube, store = blocked_tube(rig)
    seed(c, store, A, hub=1200, head=1650)
    tube.pos[1] = 1100.0
    original = c.loaded.mark_in_transit

    def refuse(head, dest, ident, outgoing=False, **kw):
        if dest == B:
            return False
        return original(head, dest, ident, outgoing=outgoing, **kw)
    c.loaded.mark_in_transit = refuse
    out = c.select_tool(0)
    assert not out.ok and out.stage != "replan", out
    assert "could not be recorded" in out.reason, out.reason
    assert c.loaded.parked(B) is not None or c.loaded.get("h0").destination == B


def test_s4_wide_ranges_give_no_tube_verdict(rig):
    c, u, p, tube, store = blocked_tube(rig)
    c.config.shared_stall_band_mm = 30
    assert c._shared_tube_text(A, (1000.0, 1400.0), [(B, (800.0, 900.0))]) == ""
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    assert c._shared_tube_text(A, (1000.0, 1400.0), [(B, (800.0, 900.0))]) == ""
    assert c._shared_tube_text(A, (1345.0, 1355.0), [(B, (1095.0, 1105.0))])


def test_s5_a_probed_slot_is_brought_home_by_rest_rules_and_its_record_is_true(rig):
    """A probed slot goes back what it was fed, then home by its nearest-rest estimate (RB-25 `_pull_home`).
    Like every RB-25 withdrawal home it is commanded `rest_withdraw_fraction` of the way, so with the ACE
    under-reading reverse travel it ends short of rest by at most 1 - that fraction of its forward, never
    past rest, and its record brackets where it is."""
    c, u, p, tube, store = blocked_tube(rig, block_short=300.0)
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    c.select_tool(0)
    forward = 1100.0
    assert -10.0 <= tube.pos[1] <= (1 - c._fraction()) * forward + 10.0, tube.pos[1]
    record = c.loaded.parked(B)
    assert record is not None, record
    if "low_mm" in record:
        assert record["low_mm"] - 1 <= tube.pos[1] <= record["out_mm"] + 1, (record, tube.pos[1])
    else:
        assert record.get("back_mm") is not None, record      # RB-25's "home by openACE's withdrawal"


def test_s5_repeated_checks_never_take_a_slot_past_its_hub_or_out_of_its_unit(rig):
    """Each check may leave the slot a little further out (the withdrawal-home rule above); its record's
    upper end keeps the truth, and the hub-jam rule keeps that end behind the hub."""
    c, u, p, tube, store = blocked_tube(rig, block_short=300.0)
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    for _ in range(12):
        c.select_tool(0)
        record = c.loaded.parked(B)
        if record is not None and record.get("out_mm") is not None:
            assert tube.pos[1] <= record["out_mm"] + 1, (tube.pos[1], record)
        assert tube.pos[1] < tube.hub_at[1] and tube.lowest[1] > -100, (tube.pos[1], tube.lowest[1])


def test_s5_a_slot_of_unknown_distance_is_not_recorded_clear_after_a_clear_run(rig):
    c, u, p, tube, store = blocked_tube(rig, own_block={0: 1350.0})
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    c.loaded.set_parked(B, None, clear=True)              # behind the hub, distance unknown
    # B's own tube stops it short of the head; its start is unknown, so where it ends is unknown too
    tube.head_at[1] = 1400.0
    base = tube.limit
    tube.limit = lambda slot: (min(base(slot), 600.0) if slot == 1 and base(slot) is not None else base(slot))
    c.select_tool(0)
    record = c.loaded.parked(B)
    assert record is not None and not record.get("clear"), record


def test_s6_a_held_stop_during_a_probe_ends_as_a_normal_stop(rig):
    c, u, p, tube, store = blocked_tube(rig, block_short=300.0)
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    script = tube.script
    count = {"n": 0}

    def stopping(kind, slot, op, commanded):
        moved = script(kind, slot, op, commanded)
        if kind == "feeding" and slot == 1:
            count["n"] += 1
            if count["n"] == 3:
                assert c.request_stop("stopped by the operator", finish_unload=True)
        return moved
    u.travel_script = stopping
    out = c.select_tool(0)
    assert not out.ok and out.stage == "stopped", out
    assert "hub check" not in out.reason, out.reason
    assert tube.pos[1] < tube.hub_at[1]                   # what was fed came back first


def test_q1_a_tube_verdict_pauses_at_once_without_more_retries(rig):
    c, u, p, tube, store = blocked_tube(rig, block_short=300.0)
    c.config.load_attempts = 5
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    out = c.select_tool(0)
    assert not out.ok and "both stopped" in out.reason, out
    # attempt 1 and nothing after the check: A's position after attempt 1's pull-back is near rest
    assert tube.pos[0] < 300.0
    assert c.load_retry_status["attempt"] == 2, c.load_retry_status


def test_q3_no_hub_learned_for_the_slot_uses_the_heads_shortest_learned_hub(rig):
    c, u, p, tube, store = blocked_tube(rig, own_block={0: 1350.0})
    seed(c, store, B, hub=100, head=1400)          # the head's shortest learned hub: A must be behind 100
    stall = (1350.0, 1350.0)
    c._hub_next = (A, 0.0, 150.0)
    assert c._incoming_behind_hub(A, stall) is None
    c._hub_next = (A, 0.0, 80.0)
    assert c._incoming_behind_hub(A, stall) == (0.0, 80.0)


def test_q3_no_hub_learned_anywhere_needs_the_slot_near_rest(rig):
    c, u, p, tube, store = blocked_tube(rig)
    c._hub_next = (A, 0.0, 260.0)
    assert c._incoming_behind_hub(A, (1350.0, 1350.0)) is None      # over BOUNDED_SPAN_MAX_MM
    c._hub_next = (A, 0.0, 120.0)
    assert c._incoming_behind_hub(A, (200.0, 200.0)) is None        # over half the stall point
    c._hub_next = (A, 0.0, 90.0)
    assert c._incoming_behind_hub(A, (200.0, 200.0)) == (0.0, 90.0)


def test_nit8_running_past_the_head_distance_without_the_sensor_is_reported(rig):
    c, u, p, tube, store = blocked_tube(rig, own_block={0: 1350.0})
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    tube.head_at[1] = 5000.0                       # B's sensor never trips (in the model)
    out = c.select_tool(0)
    assert not out.ok
    assert "without the head sensor tripping" in out.reason, out.reason


def test_nit9_a_slot_from_a_clean_rest_that_reaches_the_sensor_learns_its_head_distance(rig):
    c, u, p, tube, store = blocked_tube(rig)
    seed(c, store, A, hub=1200, head=1650)
    tube.pos[1] = 1100.0                           # (the model's hidden strand, but its record says clean)
    c.note_slot_inserted("ace0", 1)
    out = c.select_tool(0)
    assert c.hub_check_status["runs"] == 1
    from tests.coordinator.test_slot_distances import distances
    assert distances(c, store, B)[1] is not None


# ----- re-review of 540de5a -------------------------------------------------------------------------
def _stop_when_b_arrives(c, tube, u):
    script = tube.script
    state = {"sent": False}

    def stopping(kind, slot, op, commanded):
        moved = script(kind, slot, op, commanded)
        if (kind == "feeding" and slot == 1 and "hub_check" in op and not state["sent"]
                and tube.pos[1] >= tube.head_at[1] - 0.5):
            state["sent"] = True
            assert c.request_stop("stopped by the operator", finish_unload=True)
        return moved
    u.travel_script = stopping


def test_r1_a_held_stop_in_the_arriving_chunk_is_obeyed_not_replanned_over(rig):
    """No head distance for B: B's arrival asks for a re-plan, but a stop held during that chunk comes
    first (RB-25 rule 4). The head names B, so the next press unloads it first."""
    c, u, p, tube, store = blocked_tube(rig)
    seed(c, store, A, hub=1200, head=1650)
    tube.pos[1] = 1100.0
    _stop_when_b_arrives(c, tube, u)
    out = c.select_tool(0)
    assert not out.ok and out.stage == "stopped", out
    assert c.loaded.get("h0").destination == B
    assert not getattr(c, "_rb25_replan", False)


def test_r1_a_held_stop_in_the_arriving_chunk_with_a_known_head_distance_is_obeyed(rig):
    c, u, p, tube, store = blocked_tube(rig)
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    tube.pos[1] = 1100.0
    _stop_when_b_arrives(c, tube, u)
    out = c.select_tool(0)
    assert not out.ok and out.stage == "stopped", out


def test_n1_a_near_rest_record_after_a_withdrawal_is_a_range_not_rest(rig):
    c, u, p, tube, store = blocked_tube(rig)
    c.loaded.set_parked(A, 0.0, True, back_mm=1500.0, from_mm=1500.0)
    lo, hi = c._parked_range(A)
    assert lo == 0.0 and abs(hi - (1 - c._fraction()) * 1500.0) < 1e-6, (lo, hi)
    c.loaded.clear_parked(A)
    assert c._parked_range(A) == (0.0, 0.0)


def test_n1_a_failed_return_to_the_purge_position_is_reported_with_the_stop(rig):
    c, u, p, tube, store = blocked_tube(rig, block_short=300.0)
    seed(c, store, A, hub=1200, head=1650)
    seed(c, store, B, hub=950, head=1400)
    script = tube.script
    count = {"n": 0}

    def stopping(kind, slot, op, commanded):
        moved = script(kind, slot, op, commanded)
        if kind == "feeding" and slot == 1:
            count["n"] += 1
            if count["n"] == 3:
                c.request_stop("stopped by the operator", finish_unload=True)
        return moved
    u.travel_script = stopping
    c._feed_home = lambda d, op, tag="home": "the head could not be returned to the purge position"
    out = c.select_tool(0)
    assert out.stage == "stopped", out
    assert "could not be returned to the purge position" in out.reason, out.reason


# ----- UX-11 review on wip/int-2: retries must not ratchet the slot past its hub ---------------------
NEVER = {0: 99999.0, 1: 1400.0}        # slot 0's filament never reaches the head's sensor
# RB-25's envelope: `rest_withdraw_fraction` (0.90) must stay at or below the worst reverse read. 0.88 is
# outside it (each 3000 mm pull-back then runs ~70 mm past rest, and retries add those up).
READS_IN_ENVELOPE = [r for r in UNDER_READS if r >= 0.90]


@pytest.mark.parametrize("under_read", READS_IN_ENVELOPE)
def test_retries_on_a_head_with_no_hub_learned_never_take_the_slot_out_of_its_unit(rig, under_read):
    c, u, p, tube, store = tube_rig(rig, head_at=NEVER, under_read=under_read)
    c.config.load_attempts = 5
    out = c.select_tool(0)
    assert not out.ok
    assert tube.lowest[0] > -100 and not tube.out_of_unit, tube.lowest[0]


@pytest.mark.parametrize("read", [0.90, 1.0, 1.02])
def test_n2_a_near_rest_records_upper_bound_covers_an_over_read(rig, read):
    """From a withdrawal home of `from_mm` read as `back_mm`: the real leftover is from - back / read, at
    most from - back x f for any read up to 1 / f."""
    c, u, p, tube, store = blocked_tube(rig)
    frm = 3000.0
    back = c._rest_command_mm(frm) * read                 # what the ACE reported for the commanded pull
    c.loaded.set_parked(A, 0.0, True, back_mm=back, from_mm=frm)
    lo, hi = c._parked_range(A)
    real = frm - back / read
    assert lo == 0.0 and hi >= real - 1e-6, (hi, real)
    assert abs(hi - (frm - back * c._fraction())) < 1e-6


# ----- int-2 findings (UX-11 implementer) ----------------------------------------------------------
@pytest.mark.parametrize("read", [0.90, 0.95, 1.0])
def test_b_a_widely_bounded_slot_found_at_the_sensor_is_unloaded_by_a_replan_not_backed_out(rig, read):
    """A's bound (200..1300) is too wide to pull back: it is localized, and with the head empty it runs to
    the sensor. With no head distance it is not backed out by what it was fed (that left it near the head and
    the next load met "inlet sensor already triggered"): the request is planned again as a change from it."""
    c, u, p, tube, store = tube_rig(rig, under_read=read)
    tube.pos[0] = 1100.0
    c.loaded.set_parked(A, 1300.0, False, low_mm=200.0)
    out = c.select_tool(1)
    assert out.ok, out
    assert c.loaded.get("h0").destination == B
    # never left further out than it started (backed out by 90 % of its forward, it ended at 1155)
    assert tube.pos[0] <= 1100.0 and tube.lowest[0] > -100, tube.pos[0]


def test_b_with_its_head_distance_known_it_is_taken_home(rig):
    c, u, p, tube, store = tube_rig(rig, under_read=1.0)
    seed(c, store, A, head=1650)
    tube.pos[0] = 1100.0
    c.loaded.set_parked(A, 1300.0, False, low_mm=200.0)
    out = c.select_tool(1)
    assert out.ok, out
    assert tube.pos[0] < tube.hub_at[0]


@pytest.mark.parametrize("read", [0.90, 1.0])
def test_a_a_slot_moved_by_the_strand_probe_does_not_learn_from_a_stale_rest(rig, read):
    """RB-28 P3 probes the incoming slot forward and back before the load. Its start was planned as rest
    before that probe; the probe leaves it up to 1 - f of its forward away from rest, so the load that
    follows must not learn its head distance from 'rest' (it learned 1430 for a 1400 route)."""
    c, u, p, tube, store = tube_rig(rig, under_read=read)
    c.loaded.set_strand(A)                         # a loose strand from A may be in the tube
    out = c.select_tool(1)
    assert out.ok, out
    head = distances(c, store, B)[1]
    assert head is None or abs(head - tube.head_at[1]) <= 1, head


def test_a_the_design_floor_is_the_withdraw_fraction_five_failed_attempts_at_that_read(rig):
    """The design floor for the reverse read is `rest_withdraw_fraction` (0.90): at that read five failed
    attempts never take the slot out of its unit, and the next slot learns its true route."""
    c, u, p, tube, store = tube_rig(rig, head_at=NEVER, under_read=c_fraction_floor())
    c.config.load_attempts = 5
    c.select_tool(0)
    assert tube.lowest[0] > -100 and not tube.out_of_unit, tube.lowest[0]
    c.select_tool(1)
    head = distances(c, store, B)[1]
    assert head is None or head <= tube.head_at[1] + 1, head


def c_fraction_floor():
    from openace.binding.config_model import OpenACEConfig
    return float(OpenACEConfig.__dataclass_fields__["rest_withdraw_fraction"].default)



# ----- rb26-review of 23d3d1b..4d7147a ------------------------------------------------------------
@pytest.mark.parametrize("read", [0.95, 1.0, 1.05])
def test_f1_the_full_retry_rule_runs_on_a_zru_like_route(rig, read):
    """Owner's feed retry rule: every attempt, with one lap of the alternate feed positions, then the
    pause. A hub 412, head 1650; something in A's path 150 mm short of the head on every try."""
    c, u, p, tube, store = blocked_tube(rig, own_block={0: 1500.0}, under_read=read,
                                        head_at={0: 1650.0, 1: 1400.0}, hub_at={0: 412.0, 1: 380.0})
    c.config.load_attempts = 5
    p.feed_position_count = 2
    seed(c, store, A, hub=412, head=1650)
    seed(c, store, B, hub=380, head=1400)
    starts, positions = [], []
    orig = c._load_attempt

    def attempt(*args, **kwargs):
        starts.append(tube.pos[0])
        positions.append(kwargs.get("alt", 0))
        return orig(*args, **kwargs)
    c._load_attempt = attempt
    out = c.select_tool(0)
    assert not out.ok
    assert len(starts) == 5, (starts, out.reason)
    assert set(positions) == {0, 1, 2}, positions               # one lap of the alternate positions
    assert "not fed again" not in out.reason


ZRU_HEAD = {0: 1650.0, 1: 1400.0}
ZRU_HUB = {0: 412.0, 1: 380.0}


@pytest.mark.parametrize("read", [0.90, 0.95, 1.0, 1.05])
@pytest.mark.parametrize("block", [1500.0, 600.0])
def test_f1_after_five_failed_attempts_the_next_slot_never_feeds_into_the_first(rig, read, block):
    """rb26-review probe 5: A blocked in its own tube on every try (past its hub), five attempts, then B is
    asked for, three presses. A's tip is never past its hub while B feeds. The failed load leaves A on the
    head's in-transit record (owner Auto-check); nothing parks it with a wide range for a localization to
    turn into a false `clear`."""
    c, u, p, tube, store = blocked_tube(rig, own_block={0: block}, under_read=read, head_at=ZRU_HEAD,
                                        hub_at=ZRU_HUB)
    c.config.load_attempts = 5
    seed(c, store, A, hub=412, head=1650)
    seed(c, store, B, hub=380, head=1400)
    assert not c.select_tool(0).ok
    load = c.loaded.get("h0")
    assert load.destination == A and load.moving, load
    bad = []
    script = tube.script

    def watched(kind, slot, op, commanded):
        if kind == "feeding" and slot == 1 and tube.pos[0] > tube.hub_at[0]:
            bad.append(tube.pos[0])
        return script(kind, slot, op, commanded)
    u.travel_script = watched
    for _ in range(3):
        if c.select_tool(1).ok:
            break
    assert not bad, bad
    assert tube.lowest[0] > -100 and not tube.out_of_unit


def test_rb25_a_contact_from_a_wide_bound_with_the_head_empty_is_not_recorded_clear(rig):
    """RB-25 localization from a bound too wide to pull back, head empty: a contact may be a blockage past
    the hub, so it is never recorded `clear` (behind the hub). Nothing else on the head moves: the press
    pauses with what was seen."""
    c, u, p, tube, store = blocked_tube(rig, own_block={0: 1300.0}, head_at=ZRU_HEAD, hub_at=ZRU_HUB)
    seed(c, store, A, hub=412, head=1650)
    seed(c, store, B, hub=380, head=1400)
    tube.pos[0] = 1100.0
    c.loaded.set_parked(A, 1300.0, False, low_mm=200.0)
    out = c.select_tool(1)
    assert not out.ok, out
    record = c.loaded.parked(A)
    assert record is not None and not record.get("clear"), record
    assert not [f for f in tube.feeds if f[0] == 1], tube.feeds
    assert "ace0:0" in out.reason and "hub" in out.reason, out.reason


def test_rb25_a_contact_with_another_filament_in_the_head_is_still_its_hub(rig):
    """With another slot's filament in the head, a contact of an unknown slot is that filament at the merge:
    backed off margin + spring it is behind the hub (`clear`), as RB-25 designed."""
    c, u, p, tube, store = tube_rig(rig)
    c.select_tool(0)
    assert c.loaded.get("h0").destination == A
    tube.pos[1] = 0.0
    c.loaded.set_parked(B, None)
    out = c.select_tool(1)
    assert out.ok, out


def _capture_miss_retry_start(rig, low):
    c, u, p, tube, store = blocked_tube(rig)
    c.config.load_attempts = 2
    seed(c, store, A, hub=1200, head=1650)
    tube.pos[0] = 1000.0
    c.loaded.set_parked(A, 1000.0, True, approx=True, low_mm=low)
    p.fail_next("finish_load")
    seen = []
    track = c._hub_track_attempt

    def record(d, attempt):
        if attempt == 2:
            seen.append(getattr(c, "_hub_next", None))
        return track(d, attempt)
    c._hub_track_attempt = record
    c.select_tool(0)
    assert seen and seen[0] is not None, seen
    return seen[0][1:]


def test_f1_a_capture_miss_retry_starts_from_the_sensor_not_from_start_plus_travel(rig):
    """After an arrival the tip was AT the sensor: the retry's start is anchored at the head distance, so
    how wide the first attempt's start was does not carry into the next (a 200 mm wide start and a 10 mm
    wide one give the same retry start)."""
    from tests.conftest import build_rig
    wide = _capture_miss_retry_start(rig, 800.0)
    narrow = _capture_miss_retry_start(build_rig(), 990.0)
    assert wide == pytest.approx(narrow, abs=1.0), (wide, narrow)


def test_f2_a_withdrawal_home_from_an_approximate_position_keeps_its_upper_start(rig):
    c, u, p, tube, store = blocked_tube(rig)
    seed(c, store, A, hub=1200, head=1650)
    tube.pos[0] = 300.0
    c.loaded.set_parked(A, 300.0, True, approx=True, low_mm=250.0)
    c._pull_back = lambda d, op, physical_mm, tag, full=False: (c._rest_command_mm(physical_mm), "")
    assert c._pull_home(A, "op", "exact", 300.0) == ""
    record = c.loaded.parked(A)
    assert record.get("from_hi_mm") == 300.0 and record.get("from_mm") == 250.0, record
    lo, hi = c._parked_range(A)
    assert abs(hi - (300.0 - record["back_mm"] * c._fraction())) < 1e-6, (hi, record)


def test_f2_from_hi_mm_round_trips_and_is_validated():
    from openace.model.persistence import PersistenceError, validated_parked
    entry = {"head": "h0", "unit": "ace0", "slot": 0, "out_mm": 0.0, "exact": True, "back_mm": 200.0,
             "from_mm": 250.0, "from_hi_mm": 300.0}
    assert validated_parked("h0<-ace0:0", entry)["from_hi_mm"] == 300.0
    bad = dict(entry, from_hi_mm=200.0)                     # below from_mm
    with pytest.raises(PersistenceError):
        validated_parked("h0<-ace0:0", bad)
    with pytest.raises(PersistenceError):
        validated_parked("h0<-ace0:0", {k: v for k, v in entry.items() if k != "from_mm"})


def test_f3_a_refused_save_when_a_localized_slot_is_found_at_the_sensor_pauses_and_keeps_its_record(rig):
    c, u, p, tube, store = tube_rig(rig, under_read=1.0)
    tube.pos[0] = 1100.0
    c.loaded.set_parked(A, 1300.0, False, low_mm=200.0)
    original = c.loaded.mark_in_transit

    def refuse(head, dest, ident, outgoing=False, **kw):
        if dest == A:
            return False
        return original(head, dest, ident, outgoing=outgoing, **kw)
    c.loaded.mark_in_transit = refuse
    out = c.select_tool(1)
    assert not out.ok, out
    assert "could not" in out.reason, out.reason
    assert c.loaded.parked(A) is not None


# ----- rb26-review of 65a2c9c ------------------------------------------------------------------------
def _failed_load_then_other_slot(rig, interrupted):
    c, u, p, tube, store = blocked_tube(rig, own_block={0: 600.0}, head_at=ZRU_HEAD, hub_at=ZRU_HUB)
    seed(c, store, A, hub=412, head=1650)
    seed(c, store, B, hub=380, head=1400)
    if interrupted:
        # An interrupted change: the record names A in transit and A sits out in its tube.
        tube.pos[0] = 550.0
        assert c.loaded.mark_in_transit("h0", A, c.identities.get("ace0:0")) is not False
    else:
        # UX-11: a failed load whose completed pull-back leaves A at a narrow, measured position records
        # the head empty (test_ux11_a_settled_failed_load_lets_the_other_slot_load below). Five attempts
        # leave no narrow position, so A stays in transit with cause "failed_load".
        c.config.load_attempts = 5
        assert not c.select_tool(0).ok
        assert c.loaded.get("h0").state != "empty", c.loaded.parked(A)
    out = c.select_tool(1)
    assert not out.ok
    return c, out


def test_ux11_a_settled_failed_load_lets_the_other_slot_load(rig):
    """The same failed load of A, settled by UX-11: its pull-back completed, the sensor reads clear and
    A's position is a narrow measured range that contains where it really is, so the head is empty and
    B loads without meeting A."""
    c, u, p, tube, store = blocked_tube(rig, own_block={0: 600.0}, head_at=ZRU_HEAD, hub_at=ZRU_HUB)
    seed(c, store, A, hub=412, head=1650)
    seed(c, store, B, hub=380, head=1400)
    c.config.load_attempts = 2
    assert not c.select_tool(0).ok
    assert c.loaded.get("h0").state == "empty"
    record = c.loaded.parked(A)
    assert record["low_mm"] - 10 <= tube.pos[0] <= record["out_mm"] + 10, (tube.pos[0], record)
    bad = order_watch(tube)
    assert c.select_tool(1).ok
    assert not bad and c.loaded.get("h0").destination == B


def test_s1_after_a_failed_load_the_reseat_pause_says_so_in_plain_words(rig):
    c, out = _failed_load_then_other_slot(rig, interrupted=False)
    assert c.loaded.get("h0").cause == "failed_load" or "did not reach" in out.reason
    assert ("ace0:0 did not reach head h0 on the last load and still cannot be brought to head h0's sensor "
            "(it met resistance about") in out.reason, out.reason
    assert "Nothing else on head h0 moves until ace0:0's tube is clear. Check ace0:0's spool and tube, then " \
        in out.reason, out.reason
    assert "interrupted change" not in out.reason
    for raw in ("edge feed", "no-progress", "commanded", "observed", "op_id", "select-"):
        assert raw not in out.reason, (raw, out.reason)


def test_s1_after_an_interrupted_change_the_reseat_pause_keeps_the_rb28_wording(rig):
    c, out = _failed_load_then_other_slot(rig, interrupted=True)
    assert "filament from ace0:0 was left in the tube by an interrupted change and could not be brought back to head h0" in out.reason, out.reason
    assert "did not reach head h0 on the last load" not in out.reason
    for raw in ("edge feed", "no-progress", "commanded", "observed", "select-"):
        assert raw not in out.reason, (raw, out.reason)


def test_s1_the_failed_load_cause_survives_a_restart():
    from openace.model.loaded import Evidence, HeadLoad
    from openace.model.persistence import RuntimeState, from_document, to_document
    load = HeadLoad("unknown", A, None, Evidence.IN_TRANSIT, cause="failed_load")
    doc = to_document(RuntimeState(wiring={("ace0", 0): "h0"}, default_map={}, identities={},
                                   loads={"h0": load}))
    assert doc["loads"]["h0"]["cause"] == "failed_load"
    back = from_document(doc)
    assert back.loads["h0"].cause == "failed_load"
    plain = to_document(RuntimeState(wiring={("ace0", 0): "h0"}, default_map={}, identities={},
                                     loads={"h0": HeadLoad.in_transit(A, None)}))
    assert "cause" not in plain["loads"]["h0"]


def test_nit_a_narrow_bound_contact_record_stays_a_true_upper_bound_at_an_over_read(rig):
    c, u, p, tube, store = blocked_tube(rig, head_at=ZRU_HEAD, hub_at=ZRU_HUB)
    seed(c, store, A, hub=412, head=1650)
    c._probe_forward = lambda *a, **k: {"forward": 100.0, "arrived": False, "stalled": True, "held": False,
                                        "why": ""}
    def backoff(d, op, tag, remaining, account, **kw):
        account(84.0, 80.0, 80)                  # the decoder's reading of an 80 mm real back-off (1.05)
        return ""
    c._sized_reverse = backoff
    assert c._localize(A, "op", 900.0, 1000.0) == ""
    record = c.loaded.parked(A)
    real_upper = 1000.0 + 100.0 - 84.0 / 1.05
    assert record["out_mm"] >= real_upper - 1e-6, (record, real_upper)


def test_s1_the_failed_load_words_hold_on_every_later_press(rig):
    """rb26-review: the next press re-marks the head in transit (outgoing) before its reseat; the failed-load
    cause stays with the same slot's in-transit record, so press 2 does not turn into 'interrupted change'.
    Precondition (merge with UX-11): A's range after the failed load is WIDE (it started anywhere in
    0..400 mm), so nothing can settle it as a near-rest position; the reseat is the only way on."""
    c, u, p, tube, store = blocked_tube(rig, own_block={0: 600.0}, under_read=1.0, head_at=ZRU_HEAD,
                                        hub_at=ZRU_HUB)
    c.config.load_attempts = 5
    seed(c, store, A, hub=412, head=1650)
    seed(c, store, B, hub=380, head=1400)
    tube.pos[0] = 200.0
    c.loaded.set_parked(A, 400.0, True, approx=True, low_mm=0.0)
    assert not c.select_tool(0).ok
    for press in (1, 2):
        out = c.select_tool(1)
        assert not out.ok
        assert "ace0:0 did not reach head h0 on the last load" in out.reason, (press, out.reason)
        assert "interrupted change" not in out.reason, (press, out.reason)


def test_s1_a_loaded_or_empty_record_ends_the_failed_load_cause(rig):
    from openace.model.loaded import Evidence, HeadLoad
    c, u, p, tube, store = blocked_tube(rig)
    c.loaded.mark_in_transit("h0", A, None, cause="failed_load")
    c.loaded.mark_in_transit("h0", A, None, outgoing=True)
    assert c.loaded.get("h0").cause == "failed_load"
    c.loaded.mark_in_transit("h0", B, None)
    assert c.loaded.get("h0").cause is None
    c.loaded.mark_in_transit("h0", A, None, cause="failed_load")
    c.loaded.set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    c.loaded.mark_in_transit("h0", A, None)
    assert c.loaded.get("h0").cause is None



# ----- near-rest records and a short hub (rb26-review on the int-2 merge) ------------------------------
def _near_rest(c, d, upper, frm=1650.0):
    back = (frm - upper) / c._fraction()          # a withdrawal home whose upper leftover is `upper`
    assert c.loaded.set_parked(d, 0.0, True, back_mm=back, from_mm=frm) is not False


@pytest.mark.parametrize("upper", [224.0, 285.0])
def test_a_near_rest_slot_whose_upper_end_may_be_past_a_short_hub_is_taken_back_first(rig, upper):
    """A withdrawal home leaves up to (1 - f / read) of what was fed out. With a hub of 200 mm that can be
    past the hub: it is taken back before the other slot feeds."""
    c, u, p, tube, store = blocked_tube(rig, head_at=ZRU_HEAD, hub_at={0: 200.0, 1: 380.0})
    seed(c, store, A, hub=200, head=1650)
    seed(c, store, B, hub=380, head=1400)
    tube.pos[0] = upper - 20.0
    _near_rest(c, A, upper)
    assert not c._behind_hub(A, "rest", 0.0)
    bad = order_watch(tube)
    out = c.select_tool(1)
    assert out.ok, out
    assert not bad, bad
    assert tube.lowest[0] > -100, tube.lowest[0]


def test_a_near_rest_slot_on_a_zru_hub_is_left_where_it_is(rig):
    c, u, p, tube, store = blocked_tube(rig, head_at=ZRU_HEAD, hub_at=ZRU_HUB)
    seed(c, store, A, hub=412, head=1650)
    seed(c, store, B, hub=380, head=1400)
    tube.pos[0] = 200.0
    _near_rest(c, A, 285.0)
    assert c._behind_hub(A, "rest", 0.0)
    out = c.select_tool(1)
    assert out.ok, out
    assert not [r for r in tube.retracts if r[0] == 0], tube.retracts
