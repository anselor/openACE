"""RB-25C Part 1 (docs/design/2026-12-07-rb25-unknown-routes-converge.md §3.0): a slot not proven clear of
the hub stops its siblings; a slot found in the shared tube is withdrawn after the stranded slot backed
off by what it fed; messages name every slot that may be the cause; next-step words follow the context.

Hardware 2026-12-07 (int-13, Head 2): A1 UNKNOWN about 200 mm past the hub, A4 stranded by a stopped
feed. The Unload located A1 to the sensor, put it back where it was, then fed A4 into it and blamed A4.
"""
import pytest

from openace.model.topology import Destination
from tests.coordinator.test_slot_distances import A, B, tube_rig

ZRU_HEAD = {0: 1650.0, 1: 1400.0}
ZRU_HUB = {0: 412.0, 1: 380.0}
T = 55.0          # hub_spring_mm + HUB_BLOCK_SLACK_MM


def stranded(rig, fed=380.0, b_pos=None, a_past=200.0, **kw):
    """A: UNKNOWN (back_mm 900), its tip `a_past` past its hub, free to the sensor. B: in transit on the
    head record, `fed` mm fed by the stopped load, its tip at the merge (pressed against A)."""
    c, u, p, tube, store = tube_rig(rig, head_at=ZRU_HEAD, hub_at=ZRU_HUB, **kw)
    tube.pos[0] = ZRU_HUB[0] + a_past
    c.loaded.set_parked(A, None, back_mm=900.0)
    tube.pos[1] = ZRU_HUB[1] if b_pos is None else b_pos
    assert c.loaded.mark_in_transit("h0", B, c.identities["ace0:1"], fed_mm=fed) is not False
    p.set_sensor("h0", False)
    return c, u, p, tube, store


def order_watch(tube):
    """The hub-jam rule, the right way round (review of rev 2, finding 1): A (in the shared tube) never
    retracts while B's tip is within T of B's merge. (B probing forward against A is the pair's own
    measurement; each contact retreats B before A moves again.)"""
    original = tube.u.travel_script
    bad = []

    def script(kind, slot, op, commanded):
        if kind == "retracting" and slot == 0 and tube.pos[1] >= ZRU_HUB[1] - T and tube.pos[0] > ZRU_HUB[0]:
            bad.append(("A retract while B at the merge", op, dict(tube.pos)))
        return original(kind, slot, op, commanded)
    tube.u.travel_script = script
    return bad


def first_motion(u, slot):
    for m in u.moves:
        if m[1] == slot:
            return m
    return None


def test_unload_backs_off_the_stranded_slot_by_its_count_before_the_found_slot_moves(rig):
    c, u, p, tube, store = stranded(rig)
    # rev 10b: the found slot steps past its plan only within a bound U; with no route known on this head, the
    # target's interim bound (as the ZR-Ultra target ships for Head 2)
    p.interim_occupant_bound_mm = lambda head: 1700.0 if head == "h0" else None
    bad = order_watch(tube)
    u.moves.clear()
    out = c.unload_head("h0")
    assert out.ok, out
    assert not bad, bad
    move = first_motion(u, 1)
    assert move is not None and move[0] == "retract" and move[2] <= 105, u.moves[:6]
    # nothing in the shared tube afterwards, nothing out of its unit
    assert tube.pos[0] <= ZRU_HUB[0] and tube.pos[1] <= ZRU_HUB[1], tube.pos
    assert tube.lowest[0] > -100 and tube.lowest[1] > -100 and not tube.out_of_unit
    assert c.loaded.get("h0").verified_empty


def test_the_back_off_never_exceeds_what_the_stranded_load_fed(rig):
    c, u, p, tube, store = stranded(rig, fed=40.0, b_pos=40.0, a_past=200.0)
    u.moves.clear()
    c.unload_head("h0")
    move = first_motion(u, 1)
    assert move is not None and move[0] == "retract" and move[2] <= 40, u.moves[:6]
    assert tube.lowest[1] > -100, tube.lowest


def test_no_fed_count_means_the_stranded_slot_does_not_back_off(rig):
    c, u, p, tube, store = stranded(rig, fed=None, b_pos=0.0)
    u.moves.clear()
    c.unload_head("h0")
    move = first_motion(u, 1)
    assert move is None or move[0] == "feed", u.moves[:8]       # no blind back-off before anything
    assert tube.lowest[1] > -100


def test_alternation_budget_out_fails_naming_the_found_slot(rig):
    c, u, p, tube, store = stranded(rig)
    c.config.adaptive_corrections = 0
    out = c.unload_head("h0")
    assert not out.ok
    assert "A1" in out.reason or "ace0:0" in out.reason, out.reason
    assert tube.lowest[0] > -100 and tube.lowest[1] > -100


def test_in_a_print_the_same_order_and_a_failure_pauses(rig):
    c, u, p, tube, store = stranded(rig)
    c.config.print_active = lambda: True
    c.config.adaptive_corrections = 0
    bad = order_watch(tube)
    out = c.unload_head("h0")
    assert not out.ok
    assert not bad, bad
    assert c.paused, "a failure inside a print pauses"


def test_refusal_names_a_sibling_that_cannot_be_found(rig):
    """A sibling still UNKNOWN after its locate ran its whole budget with no contact and no sensor: no
    other slot of the head moves; idle the action is refused with what was fed, no pause left."""
    c, u, p, tube, store = tube_rig(rig, head_at=ZRU_HEAD, hub_at=ZRU_HUB)
    c.config.adaptive_arrival_cap_mm = 600
    tube.head_at[0] = 99999.0                          # A's sensor never trips: no contact, no sensor
    tube.pos[0] = 300.0
    c.loaded.set_parked(A, None, back_mm=900.0)
    u.moves.clear()
    out = c.select_tool(1)
    assert not out.ok
    assert "A1" in out.reason or "ace0:0" in out.reason, out.reason
    assert not [m for m in u.moves if m[1] == 1 and m[0] == "feed"], u.moves
    assert not c.paused


def test_resistance_names_every_sibling_not_proven_clear(rig):
    c, u, p, tube, store = stranded(rig)
    c.config.adaptive_corrections = 0
    out = c.unload_head("h0")
    assert not out.ok
    reason = out.reason
    for name in ("ace0:0", "ace0:1"):
        label = c._label(Destination("h0", "ace0", int(name[-1])))
        assert label in reason, (label, reason)
    assert "Possible causes" in reason or "possible causes" in reason, reason
    assert "Check %s's spool and tube" % c._label(B) not in reason, reason


@pytest.mark.parametrize("printing", [False, True])
def test_next_step_words_follow_the_context(rig, printing):
    from openace.coordinator.wording import job_retry_words
    c, u, p, tube, store = stranded(rig)
    c.config.print_active = (lambda: True) if printing else (lambda: False)
    c.config.job_active = (lambda: True) if printing else None
    c.config.adaptive_corrections = 0
    out = c.unload_head("h0")
    assert not out.ok
    if printing:
        assert "press Resume" in out.reason, out.reason
    else:
        assert "Resume" not in out.reason and "RESUME" not in out.reason, out.reason
        assert out.reason.rstrip(". ").endswith("try again"), out.reason
        assert out.reason.lower().count("try again") == 1, out.reason
    assert job_retry_words(c) in out.reason


def test_idle_unload_refusal_leaves_no_pause(rig):
    """§3.0.1 for an Unload: a sibling that cannot be found (its locate runs its whole budget with no contact
    and no sensor) stops it; idle, no pause is left behind."""
    c, u, p, tube, store = stranded(rig, b_pos=200.0)
    c.config.adaptive_arrival_cap_mm = 600
    tube.head_at[0] = 99999.0
    tube.pos[0] = 300.0
    out = c.unload_head("h0")
    assert not out.ok
    assert "A1" in out.reason or "ace0:0" in out.reason, out.reason
    assert not c.paused


def _stop_during_feed(c, after):
    """Press stop once the stranded-to-be load has fed `after` chunks."""
    original = c._adaptive_probe
    seen = []

    def probe(*args, **kwargs):
        seen.append(1)
        if len(seen) == after:
            c.request_stop("stop pressed")
        return original(*args, **kwargs)
    c._adaptive_probe = probe


def test_the_fed_count_is_on_disk_after_every_forward_command(rig):
    """§3.0.2 step 0: written after each forward command, so it is there even when nothing else runs
    (the abort's own write is not what keeps it)."""
    c, u, p, tube, store = tube_rig(rig, head_at=ZRU_HEAD, hub_at=ZRU_HUB)
    assert c.select_tool(0).ok
    tube.pos[1] = 0.0
    saved = []
    original = c.loaded.set_fed

    def set_fed(head, d, fed):
        saved.append(fed)
        return original(head, d, fed)
    c.loaded.set_fed = set_fed
    c._record_stranded_fed_at_abort = False             # only the per-command writes
    _stop_during_feed(c, 3)
    c.select_tool(1)
    assert len([f for f in saved if f]) >= 2, saved


def test_the_abort_lowers_the_fed_count_by_the_last_pull_back(rig):
    """The abort writes the count last: a retreat after the last forward command lowers it (never higher
    than the filament really is)."""
    c, u, p, tube, store = stranded(rig, fed=380.0)
    c.loaded.set_fed("h0", B, 380.0)
    c._feed_rows = lambda d=None: [{"source": str(B), "probe": {"travel_mm": 300.0}},
                                   {"source": str(B), "backoff": {"actual_mm": 200.0}}]
    c._record_stranded_fed("h0")
    assert c.loaded.get("h0").fed_mm <= 300.0 - 200.0 / 0.90 + 0.5, c.loaded.get("h0")


def test_the_abort_leaves_the_fed_count_when_nothing_else_wrote_it(rig):
    """The abort itself writes the count (recovery.abort): with the per-command writes off, a stopped load
    still leaves how far it fed."""
    c, u, p, tube, store = tube_rig(rig, head_at=ZRU_HEAD, hub_at=ZRU_HUB)
    assert c.select_tool(0).ok
    tube.pos[1] = 0.0
    c._rb25c_fed_now = lambda d: None
    _stop_during_feed(c, 3)
    out = c.select_tool(1)
    assert not out.ok
    load = c.loaded.get("h0")
    assert load.moving and load.destination == B and load.fed_mm, load
