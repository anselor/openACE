"""RB-36 (docs/design/2026-12-09-rb36-take-home-hub-unknown.md, rev 4): a take-home leaves the slot in the way while
the hub is unknown.

Hardware int-22 (2026-12-09, Head 2): an Unload located A1 at the sensor and took it home by head_mm (0.9 x 1577,
read 1416 / 1440): its near-rest record's far end is 303 mm, the real tip ~180-215, past the ~161 merge. With the
hub unknown, _behind_hub(REST) called it behind the hub; T4's A4 met it five times, and the failure text did not
name it.

Rev 3/4: only a record tagged `pulled_home` (a take-home from the sensor, or a failed load's pull-back home) is in
the way, and only where it can be parked (six conditions); every other near-rest record keeps today's behaviour.
The tag is written into the record directly by the rigs below, so the guards run unchanged on the base.
"""
import json

import pytest

from openace.model.loaded import destination_key
from openace.model.persistence import (PersistenceError, RuntimeState, from_document, to_document,
                                       unrecognized_document_paths, validated_parked)
from openace.coordinator.slot_distances import REST
from tests.coordinator.test_rb25c_rev10 import labelled, target
from tests.coordinator.test_slot_distances import A, B, tube_rig

HEAD, CLEAR_MM = 1577, 1642


def tag(c, d):
    """The `pulled_home` tag on `d`'s record, written as the store holds it (the base ignores the key)."""
    c.loaded._parked[destination_key(d)]["pulled_home"] = True


def take_home_rig(rig, clear=CLEAR_MM, route=1700, tip=200.0, sibling_rb25=True, tagged=True):
    """Head h0 with A (slot 0, route 1577 from rest, merge 161) near rest after a take-home: {out 0, exact, back 1416 /
    1440, from 1577, pulled_home}; its real tip `tip` mm from rest. Hub unknown everywhere. `clear`: A's clear_mm
    (None: unknown)."""
    c, u, p, tube, store = tube_rig(rig, head_at={0: float(HEAD), 1: 1600.0}, hub_at={0: 161.0, 1: 300.0},
                                    under_read=1.0)
    candidate = store.slot_distance_candidate(A, c._slot_fingerprint(A), hub_mm=None, head_mm=HEAD,
                                              clear_mm=clear, head_hi_mm=HEAD)
    store.apply_slot_distances(candidate)
    if not sibling_rb25:
        c.config.path_clear_mm["ace0:1"] = 50          # B not an RB-25 route: A is the head's only RB-25 slot
    labelled(c)
    target(p, routes={"A1": route})
    p._active = "h0"
    p.set_sensor("h0", False)
    tube.pos[0] = tip
    c.loaded.set_parked(A, 0.0, exact=True, back_mm=1416.0, from_mm=float(HEAD), back_hi_mm=1440.0)
    if tagged:
        tag(c, A)
    return c, u, p, tube, store


def located(u, slot=0):
    return [m for m in u.moves if m[0] == "feed" and m[1] == slot]


def in_the_way(c, d):
    return [o for o, _k, _m in c._parked_in_the_way(d)]


# ----- 1: the replay --------------------------------------------------------------------------------------------
def test_1_replay_a_selection_takes_the_tagged_slot_back_and_parks_it_behind_the_hub(rig):
    """Spec test 1 (hub jam). Today's run: A1 tagged near rest (far end 303) with the hub unknown, then a load of A2
    into the empty head: A1 is in the way, the selection localizes it to the sensor and parks it CLEAR unproven by
    its clear_mm (U-bounded); A2 then loads without meeting it."""
    c, u, p, tube, store = take_home_rig(rig)
    out = c.select_tool(1)
    record = c.loaded.parked(A) or {}
    # parked CLEAR by clear_mm 1642, stopped by U 1600 (route 1700 - 100); A2's passage then proved it (no unproven)
    assert record.get("clear") and record.get("back_hi_mm") == pytest.approx(1600.0, abs=1.0), record
    assert not record.get("unproven"), record
    assert located(u), "A1 was not taken back before A2 moved"
    assert out.ok, out.reason
    assert not tube.out_of_unit


# ----- 2: in the way --------------------------------------------------------------------------------------------
def test_2_the_tagged_record_is_in_the_way_while_the_hub_is_unknown(rig):
    """Spec test 2 (hub jam). The tagged near-rest record (far end 303) with the hub unknown is listed by
    _parked_in_the_way for another slot's load."""
    c, u, p, tube, store = take_home_rig(rig)
    assert A in in_the_way(c, B)


# ----- 3: the failure text --------------------------------------------------------------------------------------
def test_3_the_resistance_text_names_the_near_rest_sibling(rig):
    """Spec test 3, (i) (report evidence). With A1 near rest, the resistance text names it: "taken home and may still
    be up to 303 mm out; the merge distance is not known" (1577 - 1416 x 0.9 = 302.6)."""
    c, u, p, tube, store = take_home_rig(rig)
    text = c._resistance_text("h0", B, "met resistance") or ""
    assert "A1 was taken home and may still be up to 303 mm out; the merge distance is not known" in text, text


def test_3_the_text_with_the_hub_known_names_the_merge(rig):
    """Spec (i): hub known, far end past it: "..., past its merge at 161 mm"."""
    c, u, p, tube, store = take_home_rig(rig, tagged=False)
    store.apply_slot_distances(store.slot_distance_candidate(A, c._slot_fingerprint(A), hub_mm=161, head_mm=HEAD))
    text = c._resistance_text("h0", B, "met resistance") or ""
    assert "A1 was taken home and may still be up to 303 mm out, past its merge at 161 mm" in text, text


# ----- 4: guard: every other near-rest record keeps today's behaviour --------------------------------------------
@pytest.mark.parametrize("record", ["clean", "zero", "untagged"])
def test_4_guard_a_clean_rest_a_zero_and_an_untagged_near_rest_record_are_not_in_the_way(rig, record):
    """Spec test 4 (guard, today's behaviour). A clean-rest mark, an exact 0 with no back_mm and an untagged near-rest
    record are behind the hub with the hub unknown: nothing localizes them."""
    c, u, p, tube, store = take_home_rig(rig, tagged=False)
    if record == "clean":
        c.loaded.set_parked(A, 0.0, exact=True, clean=True)
    elif record == "zero":
        c.loaded.set_parked(A, 0.0, exact=True)
    assert c._behind_hub(A, REST, 0.0) is True
    assert A not in in_the_way(c, B)


# ----- 5: no clear_mm, a sibling clear_mm -----------------------------------------------------------------------
def test_5_no_clear_mm_parks_by_the_siblings_clear_over_f(rig):
    """Spec test 5 (hub jam; L2). A1 has no clear_mm; its sibling A2 has clear_mm 1300: the selection parks A1 CLEAR
    unproven by A2's clear / f (1444), U-bounded."""
    c, u, p, tube, store = take_home_rig(rig, clear=None, route=1800)
    sib = store.slot_distance_candidate(B, c._slot_fingerprint(B), hub_mm=None, head_mm=None, clear_mm=1300)
    store.apply_slot_distances(sib)
    c.loaded.set_parked(B, None, clear=True, back_mm=1300.0)
    p.set_sensor("h0", False)
    c.operation_manager.ensure("op", "h0", "test")
    assert c._clear_path_for("h0", "op", requested=B) == ""
    record = c.loaded.parked(A) or {}
    assert record.get("clear") and record.get("unproven"), record
    assert float(record.get("back_mm") or 0.0) == pytest.approx(1300.0 / c._fraction(), abs=12.0), record


# ----- 6: an explicit Unload ------------------------------------------------------------------------------------
def test_6_an_explicit_unload_still_goes_home_and_writes_the_tag(rig):
    """Spec test 6 (owner 2026-11-30 point 4). An explicit Unload's take-home of a sibling found at the sensor still
    goes home (a near-rest record), never parks it; the record carries the tag."""
    c, u, p, tube, store = take_home_rig(rig, tagged=False)
    c.loaded.set_parked(A, None, clear=True)                 # behind the hub, distance unknown: taken home
    c.operation_manager.ensure("op", "h0", "test")
    c._pull_home_head("h0", "op")
    record = c.loaded.parked(A) or {}
    assert not record.get("clear") and record.get("out_mm") == 0.0, record
    assert record.get("pulled_home") is True, record


# ----- 7: guard (B1) --------------------------------------------------------------------------------------------
def test_7_guard_a_single_slot_head_reloads_its_tagged_slot_without_localizing(rig):
    """Spec test 7 (B1 i, guard). With A the head's only RB-25 slot, its tagged record is never in the way."""
    c, u, p, tube, store = take_home_rig(rig, sibling_rb25=False)
    assert A not in in_the_way(c, A)
    assert A not in in_the_way(c, B)


def test_7_guard_loading_the_tagged_slot_into_an_empty_head_does_not_localize_it_first(rig):
    """Spec test 7 (B1 ii, guard). With the head empty, the requested slot's own tagged record is not in the way of
    its own load: its load finds it at the sensor."""
    c, u, p, tube, store = take_home_rig(rig)
    assert A not in in_the_way(c, A)


# ----- 8: no usable distance ------------------------------------------------------------------------------------
def test_8_no_usable_distance_no_localize_no_stop_and_the_text_names_it(rig):
    """Spec test 8 (condition 4). No clear_mm and no sibling stretch: the tagged record is not in the way; the
    selection's clear-path check moves nothing and does not stop; (i) still names it."""
    c, u, p, tube, store = take_home_rig(rig, clear=None)
    c.operation_manager.ensure("op", "h0", "test")
    assert A not in in_the_way(c, B)
    assert c._clear_path_for("h0", "op", requested=B) == ""
    assert not located(u)
    text = c._resistance_text("h0", B, "met resistance") or ""
    assert "A1 was taken home and may still be up to 303 mm out" in text, text


# ----- 9: head occupied -----------------------------------------------------------------------------------------
def test_9_with_another_slots_filament_in_the_head_the_tagged_record_is_not_in_the_way(rig):
    """Spec test 9 (condition 6). A2 in the head (on record as moving): the tagged A1 is not in the way (no
    localize, no guard stop), and (i) names it."""
    c, u, p, tube, store = take_home_rig(rig)
    c.loaded.mark_in_transit("h0", B, None)
    assert A not in in_the_way(c, B.__class__("h0", None, None))
    text = c._resistance_text("h0", B, "met resistance") or ""
    assert "A1 was taken home and may still be up to 303 mm out" in text, text


# ----- 10: side fix ---------------------------------------------------------------------------------------------
def test_10_a_staged_swap_whose_replan_drops_the_stage_does_not_raise(rig):
    """Spec side fix. `_stage_incoming`'s re-plan may set the stage to None: the failure still names B."""
    c, u, p, tube, store = take_home_rig(rig, tagged=False)
    recipe = {"stage": {"target": B}}

    def stage(r, op):
        r["stage"] = None
        return "it met resistance"
    c._automatic_unload = lambda *a, **k: ""
    c._stage_incoming = stage
    why = c._unload_and_withdraw(recipe, "op")
    assert "while staging A2 at the hub" in str(why), why


# ----- 11: R1 ---------------------------------------------------------------------------------------------------
def test_11_a_held_stop_during_the_localize_keeps_the_tag_and_the_larger_count(rig):
    """Spec test 11 (R1). A held stop during the localize of the tagged A1: restore() keeps `pulled_home` and
    `back_hi_mm`, so A1 is still in the way at the next selection."""
    c, u, p, tube, store = take_home_rig(rig)
    c.operation_manager.ensure("op", "h0", "test")
    c._probe_forward = lambda *a, **k: {"forward": 0.0, "forward_hi": 0.0, "arrived": False, "stalled": False,
                                        "held": True, "why": ""}
    assert c._localize(A, "op", 0.0, None) == ""
    record = c.loaded.parked(A) or {}
    assert record.get("pulled_home") is True and record.get("back_hi_mm") == 1440.0, record
    assert A in in_the_way(c, B)


# ----- 12: the failed-load writer -------------------------------------------------------------------------------
def test_12_a_failed_load_pulled_back_home_is_localized_and_parked_before_the_sibling_feeds(rig):
    """Spec test 12 (int-22's A4). A2's load fails (never reaches the sensor) and is pulled back home: its near-rest
    record is tagged. Then T1: A2 is localized once and parked CLEAR before A1 feeds, and A1 loads."""
    c, u, p, tube, store = tube_rig(rig, head_at={0: float(HEAD), 1: 99999.0}, hub_at={0: 161.0, 1: 100.0},
                                    under_read=1.0)
    store.apply_slot_distances(store.slot_distance_candidate(A, c._slot_fingerprint(A), hub_mm=None, head_mm=HEAD,
                                                             clear_mm=CLEAR_MM, head_hi_mm=HEAD))
    store.apply_slot_distances(store.slot_distance_candidate(B, c._slot_fingerprint(B), hub_mm=None, head_mm=1600))
    labelled(c)
    target(p, routes={"A1": 1700, "A2": 1700})
    c.config.load_attempts = 1
    out = c.select_tool(1)
    assert not out.ok, out
    record = c.loaded.parked(B) or {}
    assert record.get("out_mm") == 0.0 and record.get("pulled_home") is True, record
    assert c.loaded.get("h0").state == "empty"
    tube.head_at[1] = 1600.0                       # (A2's tube passes again)
    u.moves.clear()
    out = c.select_tool(0)
    record = c.loaded.parked(B) or {}
    # parked CLEAR by A1's clear / f (1824), stopped by U 1600; A1's passage then proved it (no unproven)
    assert record.get("clear") and record.get("back_hi_mm") == pytest.approx(1600.0, abs=1.0), record
    assert not record.get("unproven"), record
    first_a = next(i for i, m in enumerate(u.moves) if m[0] == "feed" and m[1] == 0)
    assert any(m[0] == "feed" and m[1] == 1 for m in u.moves[:first_a]), "A2 was not taken back before A1 fed"
    assert out.ok, out.reason
    assert not tube.out_of_unit


# ----- 13: L1 persistence ---------------------------------------------------------------------------------------
def test_13_the_tag_survives_a_restart_and_belongs_only_on_a_near_rest_record(rig):
    """Spec test 13 (L1). `set_parked(pulled_home=True)` writes the tag on an exact at-rest record with back_mm and
    from_mm; it round-trips through the saved document (a known key); elsewhere it is a PersistenceError."""
    c, u, p, tube, store = take_home_rig(rig, tagged=False)
    c.loaded.set_parked(A, 0.0, exact=True, back_mm=1416.0, from_mm=float(HEAD), back_hi_mm=1440.0, pulled_home=True)
    record = c.loaded.parked(A)
    assert record.get("pulled_home") is True, record
    key = destination_key(A)
    doc = to_document(RuntimeState(wiring={("ace0", 0): "h0"}, parked={key: dict(record)}))
    assert unrecognized_document_paths(doc) == ()
    back = from_document(json.loads(json.dumps(doc)))
    assert back.parked[key].get("pulled_home") is True, back.parked[key]
    base = {"head": "h0", "unit": "ace0", "slot": 0, "counts": 2}
    for bad in ({"out_mm": 5.0, "exact": True, "pulled_home": True},
                {"out_mm": 0.0, "exact": True, "pulled_home": True},
                {"out_mm": 0.0, "exact": True, "back_mm": 10.0, "from_mm": 20.0, "pulled_home": "yes"}):
        with pytest.raises(PersistenceError):
            validated_parked(key, dict(base, **bad))


# ----- 14: L2 ---------------------------------------------------------------------------------------------------
def test_14_the_park_distance_own_clear_first_then_sibling_stretch_without_f_or_sibling_clear_over_f(rig):
    """Spec test 14 (L2). The slot's own clear_mm wins; else a sibling's head_hi - hub + margin as is (no / f); else
    a sibling's clear_mm / f."""
    c, u, p, tube, store = take_home_rig(rig)
    assert c._take_home_park_mm(A) == CLEAR_MM
    c2, u2, p2, tube2, store2 = take_home_rig(rig, clear=None)
    store2.apply_slot_distances(store2.slot_distance_candidate(B, c2._slot_fingerprint(B), hub_mm=300, head_mm=1600,
                                                               head_hi_mm=1640))
    assert c2._take_home_park_mm(A) == pytest.approx(1640 - 300 + float(c2.config.hub_margin_mm))
    store2.apply_slot_distances(store2.slot_distance_candidate(B, c2._slot_fingerprint(B), hub_mm=None, head_mm=None,
                                                               clear_mm=1300))
    assert c2._take_home_park_mm(A) == pytest.approx(1300 / c2._fraction())


# ----- review L1: an Unload leaves a tagged sibling for the next selection --------------------------------------
@pytest.mark.parametrize("loaded", [True, False])
def test_l1_an_unload_does_not_localize_a_tagged_sibling_and_keeps_the_tag(rig, loaded):
    """Code review L1 (spec (iii): "an explicit Unload goes home and (iii) handles the record on the next selection").
    A tagged A1 and an Unload of the head (A2 loaded, or the head empty): A1 is not localized, and keeps its tag."""
    c, u, p, tube, store = take_home_rig(rig, tagged=False)
    if loaded:
        tube.pos[0] = 0.0                            # (A1 out of the way while A2 loads)
        assert c.select_tool(1).ok
        c.loaded.set_parked(A, 0.0, exact=True, back_mm=1416.0, from_mm=float(HEAD), back_hi_mm=1440.0)
        tube.pos[0] = 200.0
    tag(c, A)
    u.moves.clear()
    out = c.unload_head("h0")
    assert out.ok, out.reason
    assert not located(u), u.moves
    assert (c.loaded.parked(A) or {}).get("pulled_home") is True, c.loaded.parked(A)


# ----- int-23 wording: the take-back line of a pulled-home record ------------------------------------------------
def test_the_take_back_line_of_a_pulled_home_record_gives_its_far_end(rig, caplog):
    """int-23 (lead): "A1 is parked 0 mm out" misled for a pulled-home record whose far end is ~303 mm. The line says
    "A1 was taken home and may still be up to 303 mm out; taking it back before anything else moves"."""
    import logging
    c, u, p, tube, store = take_home_rig(rig)
    c.operation_manager.ensure("op", "h0", "test")
    with caplog.at_level(logging.INFO):
        c._clear_path_for("h0", "op", requested=B)
    text = caplog.text
    assert "A1 was taken home and may still be up to 303 mm out; taking it back before anything else moves" in text, text
    assert "A1 is parked 0 mm out" not in text, text


def test_the_take_back_line_of_other_records_is_unchanged(rig, caplog):
    """Other records keep "A1 is parked N mm out; taking it back before anything else moves"."""
    import logging
    c, u, p, tube, store = take_home_rig(rig, tagged=False)
    c.loaded.set_parked(A, 400.0, exact=True)
    c.operation_manager.ensure("op", "h0", "test")
    with caplog.at_level(logging.INFO):
        c._clear_path_for("h0", "op", requested=B)
    assert "A1 is parked 400 mm out; taking it back before anything else moves" in caplog.text, caplog.text
