"""RB-25: per-slot hub and head distances, learned by discovery (docs/design/2026-11-29-slot-distances.md).

Hardware 2026-11-29: Unload of Head 4 after B1 loaded withdrew only the 25 mm tip-shaping pulls, recorded
the head empty, and A3 then jammed into B1 at the hub. These tests run the real coordinator against a
tube model (`tube_rig`): each slot's filament has a position measured from rest; a feed stalls at the
slot's hub point while the other slot's filament is past its own; a feed arrives at the head's sensor
at the slot's head point; every retract moves the filament back, and a slot pulled far below rest reads
empty (its filament came out of the unit).
"""
from tests.coordinator.rig_helpers import pairs_unload
import ast
import logging

import pytest

from openace.binding.state_store import StateStore
from openace.interfaces.types import ASSIST_BUFFER, AssistCaps
from openace.model.loaded import Evidence, HeadLoad, route_key
from openace.model.persistence import from_document, to_document
from openace.model.topology import Destination, Topology
from tests.coordinator.rig_helpers import observed_unit

HEAD_AT = {0: 1650.0, 1: 1400.0}    # where each slot's filament reaches h0's sensor, from rest
HUB_AT = {0: 1250.0, 1: 1000.0}     # where each slot's tube meets the shared hub, from rest
OUT_BELOW = -100.0                  # pulled past this below rest, the filament leaves its unit
                                    # (DEFAULT_FEEDER_HOLD_MM: the feeder grips the last 100 mm)
UNDER_READ = 0.95                   # the ACE reports ~95 % of the real reverse travel (independent of the
                                    # coordinator's rest_withdraw_fraction, which is 0.90)
UNDER_READS = [0.88, 0.90, 0.92, 0.95, 1.0]
HUB_SPRING = 30.0                   # a stall at the hub compresses the merger's spring this far
A, B = Destination("h0", "ace0", 0), Destination("h0", "ace0", 1)


class Tube:
    def __init__(self, rig, head_at=None, hub_at=None, under_read=UNDER_READ, spring=HUB_SPRING):
        self.rig = rig
        self.c, self.u, self.p = rig["coord"], rig["unit"], rig["printer"]
        self.head_at = dict(head_at or HEAD_AT)
        self.hub_at = dict(hub_at or HUB_AT)
        self.pos = {0: 0.0, 1: 0.0}
        self.feeds = []          # (slot, commanded, travel) per finished/stopped ACE feed
        self.retracts = []       # (slot, commanded) per ACE retract
        self.out_of_unit = set()
        self.under_read = under_read
        self.spring = spring
        self.lowest = {0: 0.0, 1: 0.0}

    def occupied(self, slot):
        other = 1 - slot
        return self.pos[other] > self.hub_at[other] + 1e-6

    def limit(self, slot):
        if self.pos[slot] >= self.head_at[slot]:
            return None                                  # past the sensor: into the extruder
        if self.occupied(slot) and self.pos[slot] <= self.hub_at[slot] + self.spring + 1e-6:
            return self.hub_at[slot] + self.spring       # it compresses the merger's spring, then stops
        return self.head_at[slot]

    def script(self, kind, slot, op, commanded):
        if slot not in self.pos:
            return None
        if kind == "feeding":
            asked = abs(float(commanded or 0.0))
            limit = self.limit(slot)
            travel = asked if limit is None else max(0.0, min(asked, limit - self.pos[slot]))
            self.pos[slot] += travel
            self.feeds.append((slot, asked, travel))
            return travel
        if kind == "retracting":
            asked = abs(float(commanded or 0.0))
            self.pos[slot] -= asked
            self.lowest[slot] = min(self.lowest[slot], self.pos[slot])
            self.retracts.append((slot, asked))
            if self.pos[slot] < OUT_BELOW and slot not in self.out_of_unit:
                self.out_of_unit.add(slot)
                self.rig["clock"].schedule(self.rig["clock"].now(), lambda: self.u.remove(slot))
            # The ACE reports both counts: the decoder (here `under_read` of the real travel) and the motor
            # length, which tracks the commanded length (RB-25C rev 10 reads both).
            return {"travel_mm": -asked * self.under_read,
                    "detail": {"decoder_mm": -asked * self.under_read, "motor_length_mm": asked,
                               "motor_steps": int(asked * 10)}}
        return None


def tube_rig(rig, head_at=None, hub_at=None, store=None, under_read=UNDER_READ, spring=HUB_SPRING,
             fast=False):
    """h0 fed by ace0 slots 0 and 1 through one hub; the unit measures every move; nothing configured."""
    c, u, p = rig["coord"], rig["unit"], rig["printer"]
    observed_unit(u, rig["clock"])
    u.declare(assist=AssistCaps(kind=ASSIST_BUFFER, required_while_loading=True, rollback=True))
    # An ACE 2 pays filament out for the tip-shape pulls (rollback assist); the reverse after the
    # tip shape keeps the paired steps these fixtures model.
    pairs_unload(c)
    c.config.path_clear_mm.clear()           # no [openace_path] sections (as on the printer)
    c.config.print_active = lambda: False    # idle, at the screen
    c.config.adaptive_probe_mode = "feed"    # 50 mm measured chunks, modelled by the tube
    c.config.fast_load_speed = 100 if fast else 0
    c.config.feed_to_sensor_mm = 3000
    tube = Tube(rig, head_at, hub_at, under_read, spring)
    c.loaded.on_change = lambda head, load, interrupted: True   # every record reaches the disk
    u.travel_script = tube.script
    original = u._move

    def move(slot, length_mm, timeout_s, op_id, kind):
        u.filament_reaches_head_at_mm.pop(slot, None)
        if kind == "feeding" and slot in tube.pos:
            limit = tube.limit(slot)
            if limit is not None and limit == tube.head_at[slot]:
                reach = tube.head_at[slot] - tube.pos[slot]
                if 0 < reach <= length_mm:
                    u.filament_reaches_head_at_mm[slot] = min(reach, length_mm - 0.5)
        return original(slot, length_mm, timeout_s, op_id, kind)
    u._move = move

    class Sensors:
        """The unit's view of the head sensor: a retract of one slot clears it only when no slot's
        filament is still at the sensor."""
        def set_sensor(self, head, present):
            if present:
                p.set_sensor(head, present)
                return
            # The unit reports a retract's end before its travel is applied to the model's positions:
            # judge "pulled back past the sensor" once it is.
            def clear():
                if not any(tube.pos[s] >= tube.head_at[s] - 0.5 for s in tube.pos):
                    p.set_sensor(head, False)
            rig["clock"].schedule(rig["clock"].now(), clear)
    u._printer = Sensors()
    shape = p.save_tip_state

    def tip_shape(head, op_id):
        # The tip shape's net pull takes the filament in the head back that far (the profile's own
        # net, which the coordinator also credits).
        net = c.tip_book.builtins["recipe:pla"]
        from openace.domain.tip_recipe import totals
        for slot in tube.pos:
            if tube.pos[slot] >= tube.head_at[slot] - 0.5:
                tube.pos[slot] -= float(totals(net).net_retract_mm)
        return shape(head, op_id)
    p.save_tip_state = tip_shape
    store = store or store_for(rig)
    wire_store(c, store)
    rig["tube"], rig["store"] = tube, store
    return c, u, p, tube, store


def store_for(rig):
    store = StateStore(rig["topo"], 32)
    for tool, d in rig["default"].assigned().items():
        store.default_map.assign(tool, d, store.topology)
    return store


def wire_store(c, store, disk=None):
    """The binding's callbacks (openace_runtime.build_coordinator); `disk` stands in for save_variables."""
    disk = {} if disk is None else disk

    def save(d, fingerprint, hub_mm, head_mm, **routes):
        candidate = store.slot_distance_candidate(d, fingerprint, hub_mm=hub_mm, head_mm=head_mm, **routes)
        disk["doc"] = repr(to_document(candidate))
        store.apply_slot_distances(candidate)
    def save_routes(d, fingerprint, clear_mm, reach_mm):
        hub, head = store.read_slot_distances(d, fingerprint)
        candidate = store.slot_distance_candidate(d, fingerprint, hub_mm=hub, head_mm=head, clear_mm=clear_mm,
                                                  reach_mm=reach_mm)
        disk["doc"] = repr(to_document(candidate))
        store.apply_slot_distances(candidate)
    c.config.read_slot_distances = lambda d, fingerprint: store.read_slot_distances(d, fingerprint)
    c.config.save_slot_distances = save
    # RB-25C: the binding's route callbacks (openace_runtime.build_coordinator), wired the same way
    c.config.read_slot_routes = lambda d, fingerprint: store.read_slot_routes(d, fingerprint)
    c.config.save_slot_routes = save_routes
    # RB-34: the route by the larger count (openace_runtime.build_coordinator wires it the same way)
    c.config.read_slot_head_hi = lambda d, fingerprint: store.read_slot_head_hi(d, fingerprint)
    return disk


def distances(c, store, d):
    return store.read_slot_distances(d, c._slot_fingerprint(d))


def seed(c, store, d, hub=None, head=None):
    candidate = store.slot_distance_candidate(d, c._slot_fingerprint(d), hub_mm=hub, head_mm=head)
    store.apply_slot_distances(candidate)


def ace(u, kind, slot):
    return [m[2] for m in u.moves if m[0] == kind and m[1] == slot]


def load_a(c, tube):
    out = c.select_tool(0)
    assert out.ok, out
    assert c.loaded.get("h0").destination == A
    return out


# ----- head_mm: only first-attempt, from-rest loads ---------------------------------------------------
def test_first_load_from_rest_saves_head_mm(rig, caplog):
    c, u, p, tube, store = tube_rig(rig)
    with caplog.at_level(logging.INFO):
        load_a(c, tube)
    assert distances(c, store, A) == (None, 1650)
    assert "ace0:0: head 1650 mm" in caplog.text


def test_retry_attempt_learns_from_the_first_attempts_arrival(rig):
    """RB-27 (was: a retry never learns): attempt 1 reached the sensor from rest, measured forward, and
    failed later (the purge); attempt 2 loads. Attempt 1's arrival is the route."""
    c, u, p, tube, store = tube_rig(rig)
    c.config.load_attempts = 2
    p.fail_next("finish_load")            # attempt 1 fails after arriving; attempt 2 loads
    load_a(c, tube)
    assert distances(c, store, A) == (None, 1650)


def test_reseat_or_stranded_feed_does_not_save_head_mm(rig):
    c, u, p, tube, store = tube_rig(rig)
    # An interrupted change left slot 0 1350 mm out, on record as on its way; the sensor is clear.
    tube.pos[0] = 1350.0
    assert c.loaded.mark_in_transit("h0", A, c.identities["ace0:0"]) is not False
    p.set_sensor("h0", False)
    load_a(c, tube)                       # feeds it on: 300 mm
    assert distances(c, store, A) == (None, None)


def test_hub_parked_load_never_changes_head_mm(rig):
    """Review 2026-11-30: a hub-parked position comes from a reverse reading (the ACE under-reads), so a
    load from it would ratchet head_mm upward swap after swap. It never changes head_mm."""
    c, u, p, tube, store = tube_rig(rig)
    seed(c, store, A, head=1500)
    c.loaded.set_parked(A, 1200.0, exact=True, approx=True)
    tube.pos[0] = 1200.0
    load_a(c, tube)                                       # 1200 + 450 would read 1650
    assert distances(c, store, A) == (None, 1500)
    assert c.loaded.parked(A) is None                     # it is the head's record now


def test_newer_from_rest_measurement_replaces_head_mm(rig):
    c, u, p, tube, store = tube_rig(rig)
    seed(c, store, A, head=1500)
    load_a(c, tube)                       # longer, from a near rest: grows
    assert distances(c, store, A) == (None, 1650)
    assert c.unload_head("h0").ok
    tube.head_at[0] = 1550.0              # the tube was shortened
    tube.pos[0] = 0.0
    load_a(c, tube)                       # shorter from a near rest (openACE's own withdrawal): ignored
    assert distances(c, store, A) == (None, 1650)
    assert c.unload_head("h0").ok
    tube.pos[0] = 0.0
    u.remove(0)
    u.insert(0, c.identities["ace0:0"])   # the ACE loaded a fresh spool: a clean rest
    load_a(c, tube)
    assert distances(c, store, A) == (None, 1550)


# ----- explicit Unload: all the way home, in steps, never 0 mm --------------------------------------
def test_unload_withdraws_head_mm_in_steps(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    u.moves.clear()
    out = c.unload_head("h0")
    assert out.ok, out
    pulls = ace(u, "retract", 0)
    assert pulls and max(pulls) <= 300, pulls
    assert c.loaded.get("h0").verified_empty
    assert c._position(A)[0] == "rest"     # at rest
    assert -50 < tube.pos[0] < 100, tube.pos      # at rest, within the reverse reading's error
    assert tube.lowest[0] > -100 and 0 not in tube.out_of_unit
    # and the other slot gets through the hub first time
    out = c.select_tool(1)
    assert out.ok, out


def test_unload_unknown_head_mm_uses_retract_mm_never_zero(rig):
    c, u, p, tube, store = tube_rig(rig)
    c.config.read_slot_distances = None        # nothing learned (persistence unavailable)
    c.config.save_slot_distances = None
    load_a(c, tube)
    c._route_hint = {}                         # ... and nothing measured this session (a restart)
    u.moves.clear()
    out = c.unload_head("h0")
    assert out.ok, out
    pulls = ace(u, "retract", 0)
    assert max(pulls) <= 300 and sum(pulls) >= 900, pulls
    assert c.loaded.get("h0").verified_empty
    # No route known and no clearance an older build learned for this head: the end of the normal
    # rollback is not known to be clear of the hub (review round 4, R2): an unknown position with how
    # far it came back from the sensor (which bounds a later localization).
    record = c.loaded.parked(A)
    assert record["out_mm"] is None and not record.get("clear") and record["back_mm"] >= 0.9 * 900, record


def test_unload_never_records_empty_after_zero_withdrawal(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    recipe_of = c._plan_withdrawal

    def zero(recipe, a, purpose):
        recipe_of(recipe, a, purpose)
        recipe["path_clear_mm"] = 0               # a plan that withdraws nothing beyond the tip
        recipe["to_rest"] = False
    c._plan_withdrawal = zero
    out = c.unload_head("h0")
    assert not out.ok
    load = c.loaded.get("h0")
    assert not load.verified_empty and load.destination == A


# ----- swaps: discovery and the planned withdrawal ----------------------------------------------------
def test_swap_learns_incoming_hub_by_stall_and_backs_off_margin(rig, caplog):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)                               # head_mm[A] = 1650
    with caplog.at_level(logging.INFO):
        out = c.select_tool(1)
    assert out.ok, out
    assert c.stage_status["result"] == "hub", c.stage_status
    hub_b, head_b = distances(c, store, B)
    # stalled at 1000 plus the hub's 30 mm spring, minus the 50 mm margin; head from rest
    assert hub_b == 980 and 1400 <= head_b <= 1410, (hub_b, head_b)
    assert "ace0:1: hub 980 mm" in caplog.text
    # backed off margin + spring: clear of the hub, waiting behind it
    staged = [m for m in u.moves if m[1] == 1 and m[0] == "retract" and "stage:margin" in m[3]]
    assert staged and sum(m[2] for m in staged) >= 80
    # A had no hub distance: it went home (a grip short of rest)
    assert c._position(A)[0] == "rest" and -50 < tube.pos[0] < 100
    assert c.loaded.get("h0").destination == B


def test_swap_with_both_known_withdraws_only_behind_hub(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    assert c.select_tool(1).ok                    # learns B's hub (950) and head (1400)
    start = len(u.moves)
    out = c.select_tool(0)                        # B -> A: B goes back only behind its hub
    assert out.ok, out
    hub_b, head_b = distances(c, store, B)
    pulled = sum(m[2] for m in u.moves[start:] if m[0] == "retract" and m[1] == 1)
    assert head_b - hub_b + 50 - 10 <= pulled <= head_b - hub_b + 50 + 60, u.moves[start:]
    record = c.loaded.parked(B)
    assert record["exact"] and record.get("approx") and record["out_mm"] >= tube.pos[1]
    assert tube.pos[1] < HUB_AT[1] - 30
    # the screen says B is waiting at the hub
    from openace.binding.ui_status import slot_position
    assert slot_position(c.loaded.parked_records(), "ace0", 1) == "hub"
    # A learned its own hub on this swap (staged against B): the next swap A -> B is behind the hub too
    hub_a, head_a = distances(c, store, A)
    assert hub_a is not None and hub_a < HUB_AT[0] and abs(head_a - 1650) <= 10
    start = len(u.moves)
    assert c.select_tool(1).ok
    pulled = sum(m[2] for m in u.moves[start:] if m[0] == "retract" and m[1] == 0)
    assert pulled <= 1650 - hub_a + 50 + 60, u.moves[start:]
    assert tube.pos[0] < HUB_AT[0]


def test_swap_with_head_only_withdraws_to_rest(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    seed(c, store, B, hub=950, head=1400)          # B's hub known: no staging
    u.moves.clear()
    out = c.select_tool(1)
    assert out.ok, out
    assert not [m for m in u.moves if m[0] == "feed" and m[1] == 1 and "stage" in m[3]]
    assert -50 < tube.pos[0] < 100 and tube.lowest[0] > -100
    assert c._position(A)[0] == "rest"


def test_swap_unknown_unknown_keeps_adaptive_rollback(rig):
    c, u, p, tube, store = tube_rig(rig)
    c.config.read_slot_distances = None
    c.config.save_slot_distances = None
    load_a(c, tube)
    u.moves.clear()
    out = c.select_tool(1)
    assert out.ok, out
    recipe = c._selection_unload_recipe
    assert recipe["rb25"]["plan"] == "fallback" and recipe["path_clear_mm"] == 900
    assert not recipe["clearance_known"]
    assert c.adaptive_status["path"] == "learn_clearance"
    assert c.loaded.parked(A)["out_mm"] is None    # where A ended up is not known


def test_short_hub_corrects_by_25mm_steps_and_saves(rig, caplog):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    # wrong: after the 110 mm PLA tip shape and the withdrawal, A stops ~1300 out, still in the hub
    seed(c, store, A, hub=1460, head=1650)
    seed(c, store, B, hub=950, head=1400)
    u.moves.clear()
    with caplog.at_level(logging.INFO):
        out = c.select_tool(1)
    assert out.ok, out
    extensions = c.adaptive_status.get("extensions") or []
    assert extensions and all(e["mm"] == 25 for e in extensions), extensions
    hub_a, _head = distances(c, store, A)
    assert hub_a < 1460, hub_a
    assert "hub corrected 1460 ->" in caplog.text
    assert c.loaded.parked(A)["exact"] and tube.pos[0] <= HUB_AT[0] <= c.loaded.parked(A)["out_mm"] + 10
    # next swap back and forth needs no correction
    assert c.select_tool(0).ok
    c.adaptive_status = {}
    assert c.select_tool(1).ok
    assert not c.adaptive_status.get("extensions")


def test_hub_correction_bounded_by_head_mm_then_retry_ladder(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    seed(c, store, A, hub=1400, head=1650)
    seed(c, store, B, hub=950, head=1400)
    tube.hub_at[0] = -1000.0                       # A blocks the hub wherever it is (a broken piece)
    out = c.select_tool(1)
    # RB-34 H2: B's retreats no longer leave the counts' disagreement on its track, so its stall reads where it
    # is, AT its hub (not "away from the hub", which the drift made it look before): the swap pair steps A back
    # and stops on no progress, naming A's filament in the shared tube. Idle, that stop is a refusal (no pause).
    assert not out.ok and out.stage == "pair", out
    assert "still in the shared tube" in str(out.reason), out.reason
    assert sum(ace(u, "retract", 0)) <= 1650 + 60
    assert 0 not in tube.out_of_unit


def test_early_stall_is_not_a_hub_and_learns_nothing(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    tube.hub_at[1] = 10.0                          # B stops 10 mm out: its own feeder, not the hub
    out = c.select_tool(1)
    assert c.stage_status["result"] == "early stall", c.stage_status
    assert distances(c, store, B)[0] is None


def test_stage_bound_without_stall_learns_nothing(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    plan = c._plan_stage

    def short(recipe, b, sources):
        stage = plan(recipe, b, sources)
        stage["bound"] = 600.0                     # B's own feed bound runs out before the hub
        return stage
    c._plan_stage = short
    out = c.select_tool(1)
    assert c.stage_status["result"] == "bound", c.stage_status
    assert distances(c, store, B)[0] is None
    assert out.ok, out


# ----- stops, link loss, restart -----------------------------------------------------------------------
def test_stop_during_stage_ends_feed_then_finishes_pull_backs(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    original = c._edge_feed
    seen = []

    def feed(d, op, **kw):
        if "stage" in op and not seen:
            seen.append(c.request_stop("stop pressed", finish_unload=True))
        return original(d, op, **kw)
    c._edge_feed = feed
    out = c.select_tool(1)
    assert seen == [True]
    assert not out.ok and out.stage == "stopped", out
    staged = [m for m in u.moves if m[0] == "feed" and m[1] == 1 and ":stage:" in m[3]]
    assert len(staged) <= 2, staged               # ended within one chunk
    assert tube.pos[1] <= 10                       # B pulled back where it was
    assert -50 < tube.pos[0] < 100                 # A's withdrawal finished
    assert c.loaded.get("h0").verified_empty


def test_second_stop_during_stage_aborts_at_once_and_records_b(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    original = c._edge_feed
    count = []

    def feed(d, op, **kw):
        if ":stage:" in op:
            count.append(op)
            if len(count) == 3:
                c.request_stop("stop pressed", finish_unload=True)
                c.request_stop("stop pressed again", finish_unload=True)
        return original(d, op, **kw)
    c._edge_feed = feed
    out = c.select_tool(1)
    assert not out.ok
    record = c.loaded.parked(B)
    assert record is not None and record["out_mm"] is not None and record["out_mm"] > 0


def test_link_loss_during_stage_keeps_parked_record(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    original = c._edge_feed
    count = []

    def feed(d, op, **kw):
        if ":stage:" in op:
            count.append(op)
            if len(count) == 4:
                u.disconnect()
        return original(d, op, **kw)
    c._edge_feed = feed
    out = c.select_tool(1)
    assert not out.ok
    record = c.loaded.parked(B)
    assert record is not None and (record["out_mm"] or 0) >= 100


def test_parked_record_survives_restart(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    assert c.select_tool(1).ok
    assert c.select_tool(0).ok                     # B parked behind the hub
    store.loaded.restore_parked(c.loaded.parked_records())
    doc = ast.literal_eval(store.to_literal())
    restarted = StateStore(Topology(dict(rig["topo"].heads), dict(rig["topo"].units)), 32)
    assert restarted.load_document(doc) == []
    assert restarted.loaded.parked(B) == c.loaded.parked(B)
    assert restarted.read_slot_distances(B, c._slot_fingerprint(B)) == distances(c, store, B)


def test_failed_parked_save_skips_learning_not_the_swap(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    original = c.loaded.set_parked

    def failing(d, out_mm, exact=False):
        original(d, out_mm, exact)
        return False if d == B else None           # the disk refused the write of B's position
    c.loaded.set_parked = failing
    out = c.select_tool(1)
    assert out.ok, out
    assert c.stage_status["result"].startswith("skipped"), c.stage_status
    assert distances(c, store, B)[0] is None


def test_failed_distance_save_never_blocks_the_swap(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)

    def broken(*args):
        raise RuntimeError("disk full")
    c.config.save_slot_distances = broken
    out = c.select_tool(1)
    assert out.ok, out


def test_rewire_or_replaced_unit_invalidates_distances(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    assert distances(c, store, A) == (None, 1650)
    u.set_device_key("another-ace")                # the unit behind the binding was replaced
    assert distances(c, store, A) == (None, None)
    u.set_device_key("ace0")
    assert distances(c, store, A) == (None, 1650)


def test_speed_or_budget_change_keeps_distances(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    before = c._slot_fingerprint(A)
    c.config.adaptive_attempts = 50
    c.config.fast_load_speed = 80
    c.config.adaptive_config_fingerprint = "changed"
    c.config.path_clear_mm["ace0:3"] = 77          # another slot's setting
    assert c._slot_fingerprint(A) == before


def test_non_measuring_unit_keeps_configured_recipe(rig):
    c, u = rig["coord"], rig["unit"]
    assert c.select_tool(0).ok
    out = c.select_tool(1)
    assert out.ok, out
    recipe = c._selection_unload_recipe
    assert "rb25" not in recipe and recipe["path_clear_mm"] == 50


def test_slot_inserted_clears_parked_record(rig):
    c, u, p, tube, store = tube_rig(rig)
    c.loaded.set_parked(B, 900.0, exact=True)
    u.remove(1)
    u.insert(1, c.identities["ace0:1"])
    assert c.loaded.parked(B)["clean"] and c._position(B) == ("rest", 0.0)
    assert c._rest_kind(B) == "clean"                     # saved with the records: survives a restart


# ----- binding ---------------------------------------------------------------------------------------
def test_slot_distances_persist_and_validate(rig):
    store = store_for(rig)
    fp = "f" * 64
    candidate = store.slot_distance_candidate(A, fp, hub_mm=1200, head_mm=1650)
    doc = to_document(candidate)
    assert doc["features"] == 14         # ... 10: RB-26, 11: PURGE-02, 12: RB-25C, 13: RB-34, 14: RB-36
    assert doc["slot_distances"]["h0<-ace0:0"] == {"head": "h0", "unit": "ace0", "slot": 0, "hub_mm": 1200,
                                                   "head_mm": 1650, "fingerprint": fp, "counts": 2}   # RB-34 rev 3d
    store.apply_slot_distances(candidate)
    assert store.read_slot_distances(A, fp) == (1200, 1650)
    assert store.read_slot_distances(A, "other") == (None, None)
    for hub, head in ((1700, 1650), (10, 1650), (1200.5, 1650), (None, 6000), (True, 1650)):
        with pytest.raises(Exception):
            store.slot_distance_candidate(A, fp, hub_mm=hub, head_mm=head)
    # a malformed entry is a cache miss, never a corrupt document
    doc["slot_distances"]["h0<-ace0:1"] = {"head": "h0", "unit": "ace0", "slot": 1, "hub_mm": "x"}
    doc["parked"] = {"h0<-ace0:1": {"head": "h0", "unit": "ace0", "slot": 1, "out_mm": "x"},
                     route_key("h0", "ace0", 0): {"head": "h0", "unit": "ace0", "slot": 0, "out_mm": 900.0,
                                                  "exact": True}}
    state = from_document(doc)
    assert "h0<-ace0:1" not in state.slot_distances
    assert state.parked["h0<-ace0:1"]["out_mm"] is None       # unreadable position: unknown, not rest
    assert state.parked["h0<-ace0:0"]["out_mm"] == 900.0


# ----- independent review 2026-11-30 (ported) and the interruption matrix ---------------------------
def watch_order(tube, occupant=0):
    """Retracts of the occupant (past its own hub point) while the other slot's tip is at or in the hub:
    the occupant moving while the incoming filament may meet it there (hub-jam rule). The incoming
    filament backing out first is the rule itself, and is not flagged."""
    original = tube.u.travel_script
    bad = []

    def script(kind, slot, op, commanded):
        if kind == "retracting" and slot == occupant:
            other = 1 - slot
            if tube.pos[other] >= tube.hub_at[other] - 1 and tube.pos[slot] > tube.hub_at[slot]:
                bad.append((op, slot, dict(tube.pos)))
        return original(kind, slot, op, commanded)
    tube.u.travel_script = script
    return bad


def interrupt_stage(c, tube, kind):
    """Interrupt B's staging when B reaches the hub: a second Stop, a lost link, or a restart."""
    original = c._edge_feed
    fired = []

    def feed(d, op, **kw):
        if ":stage:" in op and not fired and tube.pos[1] >= tube.hub_at[1] - 0.5:
            fired.append(kind)
            if kind == "second_stop":
                c.request_stop("stop pressed", finish_unload=True)
                c.request_stop("stop pressed again", finish_unload=True)
            elif kind == "link_loss":
                tube.u.disconnect()
            elif kind == "restart":
                raise RuntimeError("klipper restarted")
        return original(d, op, **kw)
    c._edge_feed = feed

    def restore():
        c._edge_feed = original
    return fired, restore


def after_interruption(rig, kind, under_read=UNDER_READ):
    """A loaded, then a swap to B interrupted while B was staged at the hub. Returns the rig state with
    everything back on line (the unit reconnected, or a restarted coordinator reading the records)."""
    c, u, p, tube, store = tube_rig(rig, under_read=under_read)
    load_a(c, tube)
    fired, restore = interrupt_stage(c, tube, kind)
    try:
        out = c.select_tool(1)
    except RuntimeError:
        out = None
    assert fired == [kind]
    assert out is None or not out.ok
    restore()
    if kind == "link_loss":
        u.reconnect()
        c.recover()                                   # the binding's automatic recovery on reconnect
    if kind == "restart":
        # What survives a restart is what was on disk: the head's record and B's bounded position.
        saved = c.loaded.parked_records()
        c.operation_manager.request_abort("", ())
        for op in list(getattr(c.operation_manager, "_ops", {}) or {}):
            c.abort(op, "restart", "h0")
        c.loaded.restore_parked(saved)
    p.set_sensor("h0", any(tube.pos[s] >= tube.head_at[s] - 0.5 for s in tube.pos))
    return c, u, p, tube, store


@pytest.mark.parametrize("under_read", UNDER_READS)
def test_underread_does_not_ratchet_distances_over_many_swaps(rig, under_read):
    c, u, p, tube, store = tube_rig(rig, under_read=under_read, fast=True)
    load_a(c, tube)
    for i in range(14):
        out = c.select_tool(1 if i % 2 == 0 else 0)
        assert out.ok, (i, out)
        assert tube.lowest[0] > -100 and tube.lowest[1] > -100, (i, tube.lowest)
    _hub_a, head_a = distances(c, store, A)
    _hub_b, head_b = distances(c, store, B)
    assert abs(head_a - 1650) <= 0.02 * 1650 and abs(head_b - 1400) <= 0.02 * 1400, (head_a, head_b)
    out = c.unload_head("h0")
    assert out.ok, out
    assert tube.lowest[0] > -100 and tube.lowest[1] > -100, tube.lowest
    assert not tube.out_of_unit
    # both home: at rest, or short of it by at most the withdrawal's own reading error
    assert all(-60 < tube.pos[s] < 200 for s in tube.pos), tube.pos
    assert c._position(A)[0] == "rest" and c._position(B)[0] == "rest"


@pytest.mark.parametrize("kind", ["second_stop", "link_loss", "restart"])
def test_interrupted_stage_then_load_takes_b_back_before_a_moves(rig, kind):
    c, u, p, tube, store = after_interruption(rig, kind)
    bad = watch_order(tube)
    u.moves.clear()
    out = c.select_tool(1)
    assert not bad, bad
    assert out.ok, out
    assert c.loaded.get("h0").destination == B
    assert tube.lowest[1] > -100 and not tube.out_of_unit


@pytest.mark.parametrize("kind", ["second_stop", "link_loss", "restart"])
def test_interrupted_stage_then_unload_takes_b_back_before_a_moves(rig, kind):
    c, u, p, tube, store = after_interruption(rig, kind)
    bad = watch_order(tube)
    out = c.unload_head("h0")
    assert not bad, bad
    assert out.ok, out
    assert all(-100 < tube.pos[s] < 250 for s in tube.pos), tube.pos
    assert tube.lowest[0] > -100 and tube.lowest[1] > -100 and not tube.out_of_unit


@pytest.mark.parametrize("kind", ["second_stop", "link_loss", "restart"])
def test_interrupted_stage_then_resume_to_a_takes_b_back_first(rig, kind):
    """RESUME re-selects the tool the print wanted; here the print goes back to A's tool."""
    c, u, p, tube, store = after_interruption(rig, kind)
    bad = watch_order(tube)
    out = c.select_tool(0)
    assert not bad, bad
    assert out.ok, out
    assert tube.pos[1] < tube.hub_at[1] and tube.lowest[1] > -100


@pytest.mark.parametrize("actual", [0.0, 300.0, 1015.0, 1030.0])
def test_wide_bound_after_a_restart_is_localized_never_pulled_blind(rig, actual):
    """Owner decision N10: a bound openACE cannot use (here 0..2000, as an older build wrote before
    motion) is found by a bounded forward probe; nothing asks for a hand, nothing is pulled blind, and
    A never moves while B may be in the hub."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    tube.pos[1] = actual
    c.loaded.set_parked(B, 2000.0, exact=False)
    bad = watch_order(tube)
    out = c.select_tool(1)
    assert out.ok, out
    assert not bad, bad
    assert "by hand" not in (out.reason or "")
    assert c.localize_status["result"] == "contact", c.localize_status
    assert tube.lowest[1] > -100 and not tube.out_of_unit
    assert c.loaded.get("h0").destination == B


def test_narrow_bounded_record_is_pulled_back_by_its_lower_bound_only(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    tube.pos[1] = 1020.0                                  # in the hub, between the recorded bounds
    c.loaded.set_parked(B, 1150.0, exact=False, low_mm=1000.0)
    out = c.select_tool(1)
    assert out.ok, out
    assert tube.lowest[1] > -100


def test_slot_empty_during_pull_home_is_a_stop_not_success(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    tube.pos[1] = 1030.0
    c.loaded.set_parked(B, 1030.0, exact=True)            # measured, past its (unknown) hub
    original = c._adaptive_backoff

    def backoff(d, op, index, mm, **kw):
        if d == B:
            u.remove(1)                                   # the slot's flag reads empty
        return original(d, op, index, mm, **kw)
    c._adaptive_backoff = backoff
    out = c.select_tool(0 if c.loaded.get("h0").destination != A else 1)
    assert not out.ok
    assert c.loaded.parked(B) is not None                 # never recorded home


def test_s4_retreat_drift_does_not_inflate_incoming_head_mm(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    seed(c, store, A, hub=1400, head=1650)                # wrong: A stops 1350 out, still in the hub
    seed(c, store, B, hub=950, head=1400)
    out = c.select_tool(1)
    assert out.ok, out
    assert distances(c, store, B)[1] <= 1410, distances(c, store, B)


def test_fallback_contact_retreat_does_not_inflate_incoming_head_mm(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    store.slot_distances.clear()                          # A: nothing known (upgrade) -> fallback 900
    seed(c, store, B, hub=950)                            # B's hub known: no staging
    tube.hub_at[0] = 500.0                                # A, 750 out after 900 mm, is still in the hub
    out = c.select_tool(1)
    assert out.ok, out
    head = distances(c, store, B)[1]
    assert head is None or head <= 1410, head


def test_rest_plan_snag_never_learns_a_hub(rig):
    """Review item 5: the hub correction runs only for a behind-the-hub plan. A to-rest occupant and a
    snag at the hub point must not teach A a tiny hub distance."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    seed(c, store, B, hub=950, head=1400)
    tube.hub_at[0] = -1000.0                              # something blocks the hub whatever A does
    out = c.select_tool(1)
    assert not out.ok
    assert distances(c, store, A)[0] is None


def test_unload_reserves_the_parked_slots_it_moves(rig):
    c, u, p, tube, store = tube_rig(rig)
    u.declare(concurrent_slots=True)                      # per-slot reservations
    load_a(c, tube)
    assert c.select_tool(1).ok
    assert c.select_tool(0).ok                            # B waits behind the hub
    held = []
    original = c.operation_manager.open

    def opened(op, head, kind, keys):
        held.extend(keys)
        return original(op, head, kind, keys)
    c.operation_manager.open = opened
    assert c.unload_head("h0").ok
    assert "unit:ace0:slot:1" in held, held
    assert c._position(B)[0] == "rest" and -100 < tube.pos[1] < 100


def test_staging_needs_its_position_on_disk(rig):
    """Review item 10: with nothing that can save (persistence not ok answers None), no staging."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    c.loaded.on_change = lambda head, load, interrupted: None
    out = c.select_tool(1)
    assert out.ok, out
    assert c.stage_status["result"].startswith("skipped")
    assert not [m for m in u.moves if ":stage:" in m[3]]


def test_slot_flag_empty_during_a_to_rest_withdrawal_is_a_stop(rig):
    """Review item 7: no bypass of the slot-empty stop; the unload fails (plainly) instead of calling
    the head unloaded on a flag that may be a real removal."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    count = []
    original = tube.script

    def script(kind, slot, op, commanded):
        r = original(kind, slot, op, commanded)
        if kind == "retracting" and slot == 0 and ":path:" in op:
            count.append(op)
            if len(count) == 3:
                rig["clock"].schedule(rig["clock"].now(), lambda: u.remove(0))
        return r
    u.travel_script = script
    out = c.unload_head("h0")
    assert not out.ok
    assert not c.loaded.get("h0").verified_empty


def test_a_load_after_an_unload_to_rest_may_grow_head_mm_but_not_shrink_it(rig):
    """Owner 2026-11-30: rest is the ACE's own resting position; an Unload aims at it, and the next load
    is a normal near-rest start: a longer measurement grows head_mm, a shorter one only from a clean
    rest. Review N2: from openACE's own withdrawal, growth within that withdrawal's possible under-read
    ((1 - rest_withdraw_fraction) of it) only confirms."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    assert c.unload_head("h0").ok
    assert c._position(A)[0] == "rest" and c._rest_kind(A) == "near"
    tube.head_at[0] = 1720.0                              # 70 mm longer: within the reading error
    load_a(c, tube)
    assert distances(c, store, A)[1] == 1650
    assert c.unload_head("h0").ok
    tube.head_at[0] = 2100.0                              # 450 mm longer: re-routed
    load_a(c, tube)
    head = distances(c, store, A)[1]
    assert 1900 < head <= 2110, head
    assert c.unload_head("h0").ok
    tube.head_at[0] = 2040.0                              # shorter: ignored from a near rest
    load_a(c, tube)
    assert distances(c, store, A)[1] == head
    assert c.unload_head("h0").ok
    u.remove(0)
    u.insert(0, c.identities["ace0:0"])                   # a clean ACE rest sets it either way
    tube.pos[0] = 0.0
    load_a(c, tube)
    assert distances(c, store, A)[1] == 2040
    assert tube.lowest[0] > -100



@pytest.mark.parametrize("under_read", UNDER_READS)
def test_unload_load_cycles_never_compound(rig, under_read):
    """Review N2: with any real under-read 0-12 %, Unload/Load cycles neither grow head_mm swap after
    swap nor drag the slot past rest; a single overshoot is within the ACE's own grip margin."""
    c, u, p, tube, store = tube_rig(rig, under_read=under_read, fast=True)
    seen = []
    for i in range(10):
        out = c.select_tool(0)
        assert out.ok, (i, out)
        assert c.unload_head("h0").ok
        seen.append(distances(c, store, A)[1])
    assert max(seen) - min(seen) <= 20, seen
    assert abs(seen[-1] - 1650) <= 0.03 * 1650, seen
    assert tube.lowest[0] > -100 and not tube.out_of_unit, tube.lowest


def test_under_read_is_logged_for_calibration(rig, caplog):
    c, u, p, tube, store = tube_rig(rig, under_read=0.92)
    load_a(c, tube)
    assert c.unload_head("h0").ok
    with caplog.at_level(logging.INFO):
        load_a(c, tube)
    row = c.under_read_log[-1]
    assert 0.88 <= row["counted_mm"] / row["real_mm"] <= 0.96, row
    # enough to tune rest_withdraw_fraction later: slot, commanded, counted (reported), inferred real
    assert row["source"] == "ace0:0" and row["commanded_mm"] and row["fraction"] == 0.90, row
    assert "reverse reads 9" in caplog.text


def test_fast_leg_from_a_hub_parked_start_never_reaches_the_head(rig):
    """Review N3: the fast leg covers a share of what is left from where the slot starts."""
    c, u, p, tube, store = tube_rig(rig, fast=True)
    load_a(c, tube)
    for i in range(6):
        before = dict(tube.pos)
        assert c.select_tool(1 if i % 2 == 0 else 0).ok
        slot = 1 if i % 2 == 0 else 0
        legs = [a["fast_leg"] for a in (c.adaptive_status.get("attempts") or []) if a.get("fast_leg")]
        for leg in legs:
            assert before[slot] + leg["mm"] < tube.head_at[slot], (i, before, leg)
            assert not leg["arrived"] or before[slot] + leg["travel_mm"] <= tube.head_at[slot] + 1


@pytest.mark.parametrize("under_read", UNDER_READS)
@pytest.mark.parametrize("kind", ["second_stop", "link_loss", "restart"])
def test_restage_after_interruption_uses_the_live_start(rig, kind, under_read):
    """Review N1: B taken back from the hub before the swap is staged from where it is NOW."""
    c, u, p, tube, store = after_interruption(rig, kind, under_read)
    out = c.select_tool(1)
    assert out.ok, out
    hub_b = distances(c, store, B)[0]
    assert hub_b is None or hub_b <= HUB_AT[1], hub_b
    assert tube.lowest[1] > -100


def test_restart_during_a_restage_leaves_a_true_bound(rig):
    c, u, p, tube, store = after_interruption(rig, "second_stop")
    original = c._edge_feed
    n = []

    def feed(d, op, **kw):
        if ":stage:" in op:
            n.append(op)
            if len(n) == 4:
                raise RuntimeError("klipper restarted")
        return original(d, op, **kw)
    c._edge_feed = feed
    with pytest.raises(RuntimeError):
        c.select_tool(1)
    c._edge_feed = original
    saved = c.loaded.parked_records()
    record = saved[route_key("h0", "ace0", 1)]
    assert record.get("low_mm", 0.0) - 1 <= tube.pos[1] <= record["out_mm"] + 1, (record, tube.pos)
    for op in list(getattr(c.operation_manager, "_ops", {}) or {}):
        c.abort(op, "restart", "h0")
    c.loaded.restore_parked(saved)
    p.set_sensor("h0", any(tube.pos[s] >= tube.head_at[s] - 0.5 for s in tube.pos))
    c.select_tool(1)
    assert tube.lowest[1] > -100 and not tube.out_of_unit


@pytest.mark.parametrize("under_read", UNDER_READS)
def test_restage_then_stop_then_load_a_then_unload_stays_in_the_unit(rig, under_read):
    c, u, p, tube, store = after_interruption(rig, "second_stop", under_read)
    original = tube.u.travel_script
    fired = []

    def script(kind, slot, op, commanded):
        if kind == "retracting" and slot == 0 and ":path:" in op and not fired:
            fired.append(op)
            c.request_stop("stop pressed", finish_unload=True)
        return original(kind, slot, op, commanded)
    tube.u.travel_script = script
    c.select_tool(1)
    tube.u.travel_script = original
    c.select_tool(0)
    c.unload_head("h0")
    assert tube.lowest[1] > -100 and not tube.out_of_unit


def test_approx_start_is_not_staged(rig):
    """Review N4: a reverse reading is no base for a hub distance."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    tube.pos[1] = 600.0
    c.loaded.set_parked(B, 620.0, exact=True, approx=True, low_mm=590.0)
    out = c.select_tool(1)
    assert out.ok, out
    assert not [m for m in u.moves if ":stage:" in m[3]]


def test_stop_during_the_pull_back_before_a_load_finishes_it_then_stops(rig):
    """Review N5: a pull-back already under way finishes, then the stop."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    tube.pos[1] = 1030.0
    c.loaded.set_parked(B, 1030.0, exact=True)            # left at its stall point, hub unknown
    original = c._pull_back
    seen = []

    def pull(d, op, mm, tag):
        if not seen:
            seen.append(c.request_stop("stop pressed", finish_unload=True))
        return original(d, op, mm, tag)
    c._pull_back = pull
    out = c.select_tool(1)
    assert seen == [True]
    assert not out.ok and out.stage == "stopped", out
    assert tube.pos[1] < HUB_AT[1]                         # its pull-back finished
    assert tube.pos[0] > 1600                              # nothing of A moved


def test_pull_back_failures_name_the_slot_in_plain_words(rig):
    """Review N6: no operation ids, no internal text; outside a print "try again"."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    tube.pos[1] = 1030.0
    c.loaded.set_parked(B, 1030.0, exact=True)
    original = c._adaptive_backoff

    def backoff(d, op, index, mm, **kw):
        if d == B:
            u.remove(1)
        return original(d, op, index, mm, **kw)
    c._adaptive_backoff = backoff
    out = c.select_tool(1)
    assert not out.ok
    assert "operation" not in out.reason and "unload-" not in out.reason and "select-" not in out.reason
    assert "slot reads empty" in out.reason and "try again" in out.reason, out.reason


def test_unload_of_an_empty_head_brings_its_parked_slots_home(rig):
    """Review N7 (owner decision 2026-11-30 point 4)."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    assert c.select_tool(1).ok
    assert c.select_tool(0).ok                             # B waits behind the hub
    assert c.unload_head("h0").ok                          # A home; B home too
    assert c._position(B)[0] == "rest"
    # Now an empty head with a slot left at the hub (a record from before):
    tube.pos[1] = 900.0
    c.loaded.set_parked(B, 930.0, exact=True, approx=True, low_mm=900.0)
    out = c.unload_head("h0")
    assert out.ok, out
    assert out.reason == "head h0 was empty; ace0:1 brought home", out
    assert c._position(B)[0] == "rest" and -60 < tube.pos[1] < 100
    assert c.unload_head("h0").reason == "head h0 is already empty"


def test_parked_validator_is_strict(rig):
    """Review N9: a combination this build never writes is an unknown position, never rest."""
    from openace.model.persistence import _parked_from
    key = route_key("h0", "ace0", 1)
    base = {"head": "h0", "unit": "ace0", "slot": 1}
    def read(**fields):
        return _parked_from({key: dict(base, **fields)})[key]
    # RB-34 (N3): an unmarked bounded record came from a reverse count: an unknown position; marked, it stands
    assert read(out_mm=1500.0, exact=False) == dict(base, out_mm=None, exact=False)
    assert read(out_mm=1500.0, exact=False, counts=2) == dict(base, out_mm=1500.0, exact=False, counts=2)
    assert read(out_mm=500.0, exact=True, clean=True)["out_mm"] is None
    assert read(out_mm=0.0, exact=True, back_mm=900.0)["out_mm"] is None
    assert read(out_mm=500.0, exact=True, low_mm=400.0)["out_mm"] is None
    assert read(out_mm=400.0, exact=False, low_mm=500.0)["out_mm"] is None
    assert read(out_mm=0.0, exact=True, approx=True)["out_mm"] is None
    assert read(out_mm=0.0, exact=True, clean=True) == dict(base, out_mm=0.0, exact=True, clean=True)


# ----- owner decision N10: unknown or wide positions are localized by a bounded forward probe ----------
def _unknown_b(c, tube, actual):
    tube.pos[1] = actual
    c.loaded.set_parked(B, None)                           # openACE moved it and does not know where


@pytest.mark.parametrize("actual", [0.0, 1020.0])
def test_unknown_record_is_localized_before_the_occupant_moves(rig, actual):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    _unknown_b(c, tube, actual)
    bad = watch_order(tube)
    out = c.select_tool(1)
    assert out.ok, out
    assert not bad, bad
    # in the hub: it meets A; at rest: the probe's budget (900 mm back from the sensor) ends first
    assert c.localize_status["result"] == ("contact" if actual else "bound"), c.localize_status
    assert tube.lowest[1] > -100 and not tube.out_of_unit
    probe = [m for m in u.moves if ":locate:" in m[3] and m[0] == "feed"]
    assert probe and all(m[2] <= 50 for m in probe)


def test_localized_slot_with_a_known_hub_is_recorded_behind_it(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    seed(c, store, B, hub=980, head=1404)
    _unknown_b(c, tube, 1020.0)
    out = c.select_tool(0 if False else 1)
    assert out.ok, out
    assert tube.lowest[1] > -100


def test_localization_without_an_occupant_finds_the_slot_at_the_sensor(rig):
    """Unload with nothing else in the head: a slot found at the sensor at a known head distance goes home."""
    c, u, p, tube, store = tube_rig(rig)
    seed(c, store, B, hub=980, head=1400)
    tube.pos[1] = 700.0
    c.loaded.set_parked(B, None, clear=True)               # behind the hub, distance unknown
    out = c.unload_head("h0")
    assert out.ok, out
    assert out.reason == "head h0 was empty; ace0:1 brought home", out
    assert c._position(B)[0] == "rest" and -60 < tube.pos[1] < 200 and tube.lowest[1] > -100


def test_stop_during_localization_ends_the_chunk_then_the_pull_back_finishes(rig):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    _unknown_b(c, tube, 300.0)
    original = c._probe_chunk
    seen = []

    def chunk(d, op, index, mm):
        if index == 3 and not seen:
            seen.append(c.request_stop("stop pressed", finish_unload=True))
        return original(d, op, index, mm)
    c._probe_chunk = chunk
    out = c.select_tool(1)
    assert seen == [True]
    assert not out.ok and out.stage == "stopped", out
    assert abs(tube.pos[1] - 300.0) <= 30                  # what was fed came back
    assert tube.pos[0] > 1600                              # nothing of A moved
    assert c.localize_status["result"] == "held stop"


@pytest.mark.parametrize("printing", [False, True])
def test_link_loss_during_localization_pauses_in_plain_words_then_retries(rig, printing):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    if printing:
        c.config.job_active = lambda: True
    _unknown_b(c, tube, 300.0)
    original = c._probe_chunk

    def chunk(d, op, index, mm):
        if index == 3:
            u.disconnect()
        return original(d, op, index, mm)
    c._probe_chunk = chunk
    out = c.select_tool(1)
    assert not out.ok and c.paused, out
    assert "by hand" not in out.reason and "operation" not in out.reason
    assert ("press Resume" if printing else "try again") in out.reason, out.reason
    assert c.loaded.parked(B) is not None                  # still on record
    c._probe_chunk = original
    u.reconnect()
    c.recover()
    c.config.job_active = None
    bad = watch_order(tube)
    out = c.select_tool(1)                                 # RESUME / the next press localizes again
    assert out.ok, out
    assert not bad, bad
    assert tube.lowest[1] > -100 and not tube.out_of_unit


def test_no_by_hand_text_anywhere_in_the_rb25_code():
    import inspect
    from openace.coordinator import slot_distances
    assert "by hand" not in inspect.getsource(slot_distances).replace('never "by hand"', "")


# ----- review round 3 ------------------------------------------------------------------------------------
def test_held_stop_during_localization_keeps_the_unknown_record(rig):
    """B1: a stop is no evidence: the record stays unknown, and the next Unload localizes B again before
    A moves (B's tip is in the hub)."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    tube.pos[1] = 1010.0
    c.loaded.set_parked(B, None)
    original = c._probe_chunk
    pressed = []

    def chunk(d, op, index, mm):
        if not pressed:
            pressed.append(c.request_stop("stop pressed", finish_unload=True))
        return original(d, op, index, mm)
    c._probe_chunk = chunk
    out = c.select_tool(1)
    c._probe_chunk = original
    assert not out.ok and out.stage == "stopped"
    record = c.loaded.parked(B)
    assert record["out_mm"] is None and not record.get("clear"), record
    bad = watch_order(tube)
    assert c.unload_head("h0").ok
    assert not bad, bad
    assert tube.lowest[1] > -100


def test_plain_probe_never_passes_the_head_when_the_occupant_is_only_a_tail(rig):
    """M1: the head says A is loaded and the sensor reads present, but A's filament is not through the
    hub; B's position is unknown: the probe is bounded by the withdrawal that left it unknown."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    tube.pos[0] = 0.0
    p.set_sensor("h0", True)
    tube.pos[1] = 300.0
    c.loaded.set_parked(B, None)
    u.moves.clear()
    c.select_tool(1)
    probe = [m for m in u.moves if m[1] == 1 and ":locate:" in m[3] and m[0] == "feed"]
    assert 300 + sum(m[2] for m in probe) <= HEAD_AT[1] + 50
    assert all(m[2] <= 50 for m in probe)


@pytest.mark.production_stall_moves
def test_plain_probe_against_the_occupant_is_one_command_per_chunk(rig):
    """M2: one command per chunk (no catch-ups against the occupant), even with 5 stall moves."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    tube.pos[1] = 900.0
    c.loaded.set_parked(B, None)
    u.moves.clear()
    out = c.select_tool(1)
    assert out.ok, out
    probe = [m for m in u.moves if m[1] == 1 and ":locate:" in m[3] and m[0] == "feed"]
    # 900 -> 1030 is three chunks with progress, then the stall and its confirmation
    assert len(probe) <= 6, probe
    assert c.localize_status["result"] == "contact"


def test_creeping_half_deliveries_count_as_contact(rig):
    """M2: a chunk that delivers under half of what it asked for is contact (creeping into the hub)."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    original = tube.script

    def script(kind, slot, op, commanded):
        r = original(kind, slot, op, commanded)
        if kind == "feeding" and slot == 1 and tube.pos[1] >= tube.hub_at[1] - 5 and r:
            return min(r, 20.0)
        return r
    u.travel_script = script
    out = c.select_tool(1)
    assert out.ok, out
    assert c.stage_status["result"] == "hub"


def test_upgraded_slot_found_at_the_head_is_taken_back_and_the_load_carries_on(rig):
    """M3: no "try again": B (no distances, unknown) is found at the sensor of the empty head, taken back
    the normal rollback, and the requested load of A continues in the same operation."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    assert c.unload_head("h0").ok
    store.slot_distances.clear()
    tube.pos[1] = 1000.0
    c.loaded.set_parked(B, None, back_mm=100.0)           # it came back only 100 mm from the sensor
    tube.pos[1] = tube.head_at[1] - 100.0
    out = c.select_tool(0)
    assert out.ok, out
    assert "try again" not in (out.reason or "")
    assert c.loaded.get("h0").destination == A
    assert tube.pos[1] < tube.hub_at[1] and tube.lowest[1] > -100


def test_contact_away_from_the_hub_is_recorded_where_it_was(rig):
    """L1: a contact inconsistent with the known hub point is recorded at the measured point (a bound),
    not as the hub."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    seed(c, store, B, hub=980, head=1404)
    tube.pos[1] = 300.0
    c.loaded.set_parked(B, 500.0, exact=False, low_mm=0.0)   # wide: 0..500 ... and it snags at 400
    c.config.adaptive_arrival_cap_mm = 2000
    original = tube.limit

    def limit(slot):
        if slot == 1 and tube.pos[1] < 400:
            return 400.0
        return original(slot)
    tube.limit = limit
    c.loaded.set_parked(B, 2000.0, exact=False, low_mm=0.0)
    c.select_tool(1)
    record = c.localize_status
    assert record["result"] == "contact"
    tube.limit = original
    if c.loaded.get("h0").destination == A:
        c.unload_head("h0")
    assert tube.lowest[1] > -100 and not tube.out_of_unit


@pytest.mark.parametrize("bounded", [False, True])
def test_an_early_snag_is_never_taken_for_the_hub(rig, bounded):
    """Review round 4, R1: a snag 300 mm out, with no (or a wide) bound, is not the hub; nothing later
    pulls B ~950 mm "home" out of its unit."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    seed(c, store, B, hub=980, head=1400)
    tube.pos[1] = 100.0
    if bounded:
        c.loaded.set_parked(B, 2000.0, exact=False, low_mm=0.0)
    else:
        c.loaded.set_parked(B, None)
    original = tube.limit

    def limit(slot):
        lim = original(slot)
        if slot == 1 and tube.pos[1] <= 300.0:
            return 300.0 if lim is None else min(lim, 300.0)
        return lim
    tube.limit = limit
    out = c.unload_head("h0")
    assert c.localize_status["result"] == "contact"
    assert c._position(B)[0] != "exact"
    tube.limit = original
    if not out.ok or c.loaded.get("h0").state != "empty":
        c.unload_head("h0")
    assert tube.lowest[1] > -100 and not tube.out_of_unit


def test_localized_at_the_hub_is_recorded_behind_it(rig):
    """L3: after the back-off the record says behind the hub, so nothing pulls it back again."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    seed(c, store, B, hub=980, head=1404)
    tube.pos[1] = 1000.0
    c.loaded.set_parked(B, 1150.0, exact=False, low_mm=950.0)     # narrow enough to tell the hub
    path = c._clear_path_for

    def once(head, op, **kw):
        why = path(head, op, **kw)
        kind, out = c._position(B)
        assert kind in ("exact", "bounded") and out <= 980, (kind, out)
        assert c._parked_in_the_way(B) == []
        return why
    c._clear_path_for = once
    assert c.select_tool(1).ok


@pytest.mark.parametrize("under_read", UNDER_READS)
def test_fast_leg_never_reaches_the_sensor(rig, under_read):
    """B2: the fast leg's end stays at least 150 mm short of the sensor from any start openACE leaves."""
    c, u, p, tube, store = tube_rig(rig, under_read=under_read, fast=True)
    load_a(c, tube)
    seq = [1, None, 0, 1, 0, None, 1, 0, 1]
    for t in seq:
        before = dict(tube.pos)
        if t is None:
            assert c.unload_head("h0").ok
            continue
        assert c.select_tool(t).ok
        for leg in [a["fast_leg"] for a in (c.adaptive_status.get("attempts") or []) if a.get("fast_leg")]:
            assert before[t] + leg["mm"] <= tube.head_at[t] - 100, (t, before, leg)
            assert not leg["arrived"]



@pytest.mark.parametrize("hub_b", [1000.0, 400.0])
def test_upgraded_slot_without_old_clearance_never_jams_the_next_load(rig, hub_b):
    """Review round 4 (R2 and the pre-existing gap): B, loaded by the old build, unloaded with nothing
    known (its end may be in the hub: here at 416 with its hub at 400); then A loads. B is localized at
    the empty head's sensor, the request is planned again as a change from B, and A loads first time;
    a stalled plain feed is pulled back, never left pressed in the hub."""
    c, u, p, tube, store = tube_rig(rig, hub_at={0: 1250.0, 1: hub_b})
    assert c.select_tool(1).ok
    store.slot_distances.clear()
    c._route_hint = {}                                    # as after a restart: nothing measured
    assert c.unload_head("h0").ok
    assert c.loaded.parked(B)["out_mm"] is None
    out = c.select_tool(0)
    assert out.ok, out
    assert c.loaded.get("h0").destination == A
    assert tube.pos[1] <= hub_b and tube.lowest[1] > -100 and not tube.out_of_unit
    assert c.select_tool(1).ok
    assert tube.lowest[0] > -100 and tube.lowest[1] > -100


def test_a_stalled_plain_feed_is_pulled_back_clear_of_the_hub(rig):
    """Pre-existing gap (review round 4): the plain measured feed left a stalled load pressed in the hub."""
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    assert c.unload_head("h0").ok
    tube.pos[1] = 1100.0                                  # something sits in the hub, unknown to openACE
    out = c.select_tool(0)
    assert not out.ok and out.stage == "feed", out
    assert tube.pos[0] < 300, tube.pos                    # A came back, not left at the hub


@pytest.mark.parametrize("under_read", [0.88, 0.90, 0.92, 0.95, 0.98, 1.0])
@pytest.mark.parametrize("seed_", [1, 2, 3, 4])
def test_random_sequences_never_eject_jam_or_hit_the_sensor_fast(rig, under_read, seed_):
    """Review round 4 stress (fixed seeds): 30 random loads, swaps and Unloads with the fast leg on."""
    import random
    c, u, p, tube, store = tube_rig(rig, under_read=under_read, fast=True)
    rnd = random.Random(seed_)
    load_a(c, tube)
    for i in range(30):
        out = c.unload_head("h0") if rnd.random() < 0.2 else c.select_tool(rnd.choice([0, 1]))
        assert out.ok, (i, out)
        for a in (c.adaptive_status or {}).get("attempts", []) or []:
            leg = a.get("fast_leg")
            assert not (leg and leg.get("arrived")), (i, leg)
        c.adaptive_status = {}
        assert tube.lowest[0] > -100 and tube.lowest[1] > -100 and not tube.out_of_unit, (i, tube.lowest)


# ----- review round 5: the re-plan and stops -------------------------------------------------------------
def _replan_scenario(rig, hub_b=400.0, print_active=False):
    c, u, p, tube, store = tube_rig(rig, hub_at={0: 1250.0, 1: hub_b})
    assert c.select_tool(1).ok
    store.slot_distances.clear()
    c._route_hint = {}                                    # as after a restart: nothing measured
    assert c.unload_head("h0").ok                         # fallback: B unknown, with back_mm
    tube.pos[1] = hub_b + 60.0                            # B's tip really in the hub
    if print_active:
        c.config.print_active = lambda: True
    return c, u, p, tube, store


def _watch_a_feeds(tube):
    """A feeding into the hub while B's tip is in it, or B backing out while A is in the hub. A staged
    against B as the head's occupant (S2, `:stage:`) is the design and is not flagged."""
    original = tube.u.travel_script
    bad = []

    def script(kind, slot, op, commanded):
        if kind == "feeding" and slot == 0 and ":stage:" not in op and tube.pos[1] > tube.hub_at[1] \
                and tube.pos[0] >= tube.hub_at[0] - 1:
            bad.append((op, dict(tube.pos)))
        if kind == "retracting" and slot == 1 and tube.pos[0] > tube.hub_at[0]:
            bad.append(("B back with A in hub", op, dict(tube.pos)))
        return original(kind, slot, op, commanded)
    tube.u.travel_script = script
    return bad


@pytest.mark.parametrize("print_active", [False, True])
def test_replan_found_at_head(rig, print_active):
    c, u, p, tube, store = _replan_scenario(rig, print_active=print_active)
    calls = []
    orig = c._select_destination_once

    def once(sel):
        calls.append(1)
        return orig(sel)
    c._select_destination_once = once
    bad = _watch_a_feeds(tube)
    out = c.select_tool(0)
    assert len(calls) <= 2
    assert out.ok and not bad and not tube.out_of_unit, (out, bad)


@pytest.mark.parametrize("when", ["probe", "replan_unload"])
@pytest.mark.parametrize("kind", ["stop", "second_stop", "link_loss"])
def test_interrupted_replan_then_the_next_press(rig, when, kind):
    c, u, p, tube, store = _replan_scenario(rig)
    fired = []
    orig_once = c._select_destination_once
    passes = []

    def once(sel):
        passes.append(1)
        return orig_once(sel)
    c._select_destination_once = once
    original = tube.u.travel_script

    def script(k, slot, op, commanded):
        hit = (when == "probe" and k == "feeding" and slot == 1 and ":locate:" in op and tube.pos[1] > 900) or \
              (when == "replan_unload" and k == "retracting" and slot == 1 and len(passes) == 2)
        if hit and not fired:
            fired.append(op)
            if kind == "link_loss":
                u.disconnect()
            else:
                c.request_stop("stop", finish_unload=True)
                if kind == "second_stop":
                    c.request_stop("stop again", finish_unload=True)
        return original(k, slot, op, commanded)
    tube.u.travel_script = script
    out = c.select_tool(0)
    assert fired and not out.ok, out
    tube.u.travel_script = original
    if kind == "link_loss":
        u.reconnect()
        c.recover()
    c._select_destination_once = orig_once
    out2 = c.select_tool(0)
    assert out2.ok, out2
    assert tube.lowest[1] > -100 and not tube.out_of_unit


def test_stop_on_the_arriving_chunk_is_obeyed(rig):
    """S1 (rule 4): a stop held while the probe's chunk reaches the sensor is obeyed; no re-plan runs
    the whole change over it."""
    c, u, p, tube, store = _replan_scenario(rig)
    original = tube.u.travel_script
    fired = []

    def script(k, slot, op, commanded):
        if k == "feeding" and slot == 1 and ":locate:" in op and tube.pos[1] >= 1355 and not fired:
            fired.append(op)
            c.request_stop("stop", finish_unload=True)
        return original(k, slot, op, commanded)
    tube.u.travel_script = script
    n = len(u.moves)
    out = c.select_tool(0)
    moved_after = [m for m in u.moves[n:] if ":locate:" not in m[3] and m[1] == 0]
    assert fired and not out.ok and out.stage == "stopped", out
    assert moved_after == [], moved_after                 # nothing of A moved
    # the next press settles it: B is the head's record, the change runs from it
    tube.u.travel_script = original
    out = c.select_tool(0)
    assert out.ok, out
    assert tube.lowest[1] > -100 and not tube.out_of_unit


def test_retry_words_follow_who_asked(rig):
    """Review round 6 (W2): "press Resume" only for the print's own change (printing or resuming); a
    person's own load or unload, also during a paused print, says "try again"."""
    from openace.coordinator.wording import retry_words
    c = rig["coord"]
    c.config.print_active = lambda: True
    assert retry_words(c) == "press Resume to try again"
    c.config.job_active = lambda: True
    c.config.print_active = lambda: False                 # paused: the person's own action
    assert retry_words(c) == "try again"




# ----- RB-27: a slot learns its distances even when its first attempt misses ----------------------------
def _miss_capture_at_the_default_position(c, p, tube):
    """Hardware 2026-11-30 (B1 into Head 4): attempt 1 reached the sensor at the default head position,
    the capture missed there, and attempt 2 at the alternate position loaded."""
    from openace.coordinator.select import _LoadFailure
    p.feed_position_count = 1
    c.config.load_attempts = 3
    original = c._capture

    def capture(unit, d, caps, load_temp, op):
        if not c._feed_at.get(d.head, 0):
            return _LoadFailure("capture", "the extruder did not take the filament", pause="capture")
        return original(unit, d, caps, load_temp, op)
    c._capture = capture


@pytest.mark.parametrize("under_read", [0.90, 0.95, 1.0, 1.02])
def test_a_first_load_whose_first_attempt_misses_still_learns_head_mm(rig, under_read):
    c, u, p, tube, store = tube_rig(rig, under_read=under_read)
    _miss_capture_at_the_default_position(c, p, tube)
    out = c.select_tool(0)
    assert out.ok, out
    assert "attempt 2" in (c.last_note or "") or out.reason, out
    head = distances(c, store, A)[1]
    assert head == 1650, head                      # attempt 1's arrival, measured forward from rest
    # the next Unload goes home, and the next load is a normal from-rest load
    assert c.unload_head("h0").ok
    assert c._position(A)[0] == "rest" and tube.lowest[0] > -100
    out = c.select_tool(0)
    assert out.ok, out
    assert distances(c, store, A)[1] == 1650


def test_a_retry_from_a_measured_pull_back_learns_the_safe_side(rig):
    """Attempt 1 stalls short of the sensor (a snag that then clears); the measured pull-back puts
    attempt 2's start in a range; head_mm is learned from the range's lower side when the range is
    narrow enough to be safe for every use of it, else not at all."""
    c, u, p, tube, store = tube_rig(rig, under_read=1.0)
    c.config.load_attempts = 2
    # A's hub is known, so a snag 200 mm out is in its own tube: no RB-26 hub check moves B here.
    seed(c, store, A, hub=1200)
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
        snag["on"] = False                          # the snag clears after the first attempt
        return result
    c._load_attempt = attempt
    out = c.select_tool(0)
    assert out.ok, out
    head = distances(c, store, A)[1]
    assert head is not None and 1600 <= head <= 1650, head   # the range's lower side: never above the truth


def test_an_unknown_route_unload_uses_the_loads_own_measurement(rig):
    """RB-27: with nothing learned (persistence off), the load's measured route still brings the Unload
    home this session instead of the blind normal rollback."""
    c, u, p, tube, store = tube_rig(rig)
    c.config.save_slot_distances = None
    load_a(c, tube)
    out = c.unload_head("h0")
    assert out.ok, out
    assert -60 < tube.pos[0] < 200, tube.pos         # home, not 900 mm back from the sensor
    assert c._position(A)[0] == "rest"


def test_calibration_line_for_an_over_reading_ace(rig, caplog):
    """Hardware 2026-11-30: this ACE reads reverse 102 %: the line says so, with what was commanded and
    how far short of rest the withdrawal ended."""
    c, u, p, tube, store = tube_rig(rig, under_read=1.02)
    load_a(c, tube)
    assert c.unload_head("h0").ok
    with caplog.at_level(logging.INFO):
        load_a(c, tube)
    row = c.under_read_log[-1]
    # RB-34: the over-reading encoder is no longer the credited count: the smaller (here the motor, the real
    # travel) is; the larger is kept beside it
    assert 0.98 < row["counted_mm"] / row["real_mm"] < 1.02, row
    assert row["counted_hi_mm"] >= row["counted_mm"], row
    assert "short of rest" in caplog.text and "reverse reads 10" in caplog.text


# ----- RB-27 review ---------------------------------------------------------------------------------------
def test_a_false_first_arrival_never_beats_the_real_one(rig):
    """X1: attempt 1's sensor tripped early (a glitch, a strand ahead) at 1200; attempt 2 arrives at the
    true 1650. 1200 must not be learned, and the next Unload must not leave the slot ~500 mm out."""
    c, u, p, tube, store = tube_rig(rig)
    c.config.load_attempts = 3
    tube.head_at[0] = 1200.0
    p.fail_next("finish_load")
    orig = c._pull_back_for_retry

    def pb(*a, **k):
        r = orig(*a, **k)
        tube.head_at[0] = 1650.0
        return r
    c._pull_back_for_retry = pb
    assert c.select_tool(0).ok
    head = distances(c, store, A)[1]
    assert head is None or 1600 <= head <= 1650, head
    assert c.unload_head("h0").ok
    # never recorded at rest while it is far out (the original bug), and never out of its unit
    assert not (c._position(A)[0] == "rest" and tube.pos[0] > 250), (c.loaded.parked(A), tube.pos)
    assert tube.lowest[0] > -100


def test_a_slot_with_nothing_known_rolls_back_by_its_heads_other_routes(rig):
    """X2: B knows nothing (upgrade or persistence loss); A's distances on the same head are learned. A
    swap from B withdraws the stretch they share from the hub to the head, plus the margin, not the bare
    900 mm normal rollback (and never another slot's whole route, which could be longer than B's)."""
    c, u, p, tube, store = tube_rig(rig, head_at={0: 1650.0, 1: 1600.0}, hub_at={0: 450.0, 1: 300.0})
    seed(c, store, A, hub=400, head=1650)                 # the shared hub-to-head stretch: 1250 mm
    assert c.select_tool(1).ok
    store.slot_distances.pop("h0<-ace0:1", None)          # B's own distances are gone
    c._route_hint = {}
    out = c.select_tool(0)
    assert out.ok, out
    recipe = c._selection_unload_recipe
    assert recipe["rb25"]["plan"] == "fallback" and recipe["path_clear_mm"] == 1250 + 50
    assert len(c.adaptive_status.get("extensions") or []) <= 2
    assert tube.lowest[1] > -100 and not tube.out_of_unit


def test_a_near_rest_with_a_wide_start_error_learns_nothing_when_no_head_is_known(rig):
    """X4: from a rest openACE's own withdrawal made, known only to within ~150 mm, a first measurement
    is not taken as the route (it could never heal)."""
    c, u, p, tube, store = tube_rig(rig)
    c.loaded.set_parked(A, 0.0, exact=True, back_mm=1500.0, from_mm=1600.0)
    load_a(c, tube)
    assert distances(c, store, A)[1] is None


def test_a_route_hint_is_dropped_when_the_route_changes(rig):
    """X5: a rewire or a replaced unit drops this session's measured route."""
    c, u, p, tube, store = tube_rig(rig)
    c.config.save_slot_distances = None
    load_a(c, tube)
    assert c._route_hint_for(A) is not None
    u.set_device_key("another-ace")
    assert c._route_hint_for(A) is None


def test_an_old_r0_document_with_learned_paths_still_loads(rig):
    import ast
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    doc = ast.literal_eval(store.to_literal())
    doc["learned_paths"] = {"h0": {"head": "h0", "clearance_mm": 1549.0, "fingerprint": "x" * 64}}
    fresh = store_for(rig)
    fresh.load_document(doc)
    assert fresh.document_status == "ok"
    assert "learned_paths" not in ast.literal_eval(fresh.to_literal())


@pytest.mark.parametrize("ur", [0.95, 1.0, 1.02, 1.05])
@pytest.mark.parametrize("miss", [False, True])
def test_unload_load_cycles_end_at_rest(rig, ur, miss):
    c, u, p, tube, store = tube_rig(rig, under_read=ur)
    c.config.load_attempts = 3
    for i in range(5):
        if miss and i == 0:
            p.fail_next("finish_load")
        assert c.select_tool(0).ok, i
        assert c.unload_head("h0").ok
        assert tube.pos[0] <= 200 and tube.lowest[0] > -100, (i, tube.pos)


@pytest.mark.parametrize("short", [0, 50, 100])
def test_a_short_learned_head_still_swaps(rig, short):
    c, u, p, tube, store = tube_rig(rig)
    load_a(c, tube)
    seed(c, store, A, hub=1230, head=1650 - short)
    seed(c, store, B, hub=980, head=1400)
    assert c.select_tool(1).ok


# ----- RB-27 review, round 2 ----------------------------------------------------------------------------
@pytest.mark.parametrize("variant", ["plain", "no_next_start", "attempt2_retreat"])
def test_a_false_first_arrival_never_commits_whatever_the_retry_records(rig, variant):
    """X1 gap: the attempt that loads records its own arrival or nothing; a stale exact value from
    attempt 1 is never committed on its own."""
    c, u, p, tube, store = tube_rig(rig)
    c.config.load_attempts = 3
    tube.head_at[0] = 1200.0
    p.fail_next("finish_load")
    orig = c._pull_back_for_retry

    def pb(*a, **k):
        r = orig(*a, **k)
        tube.head_at[0] = 1650.0
        if variant == "no_next_start":
            c._rb27_next_start = None
        return r
    c._pull_back_for_retry = pb
    if variant == "attempt2_retreat":
        orig_start = c._start_load_record

        def start(d, attempt):
            orig_start(d, attempt)
            if attempt > 1:
                c._rb25_retreat = 10000.0
        c._start_load_record = start
    assert c.select_tool(0).ok
    head = distances(c, store, A)[1]
    assert head is None or head >= 1600, head


@pytest.mark.parametrize("b_route", [1600.0, 1950.0, 2100.0])
def test_a_longer_slots_first_load_is_not_an_overfeed(rig, b_route):
    """The arrival bound with the slot's own route unknown is the general cap or the head's longest
    known route + margin, whichever is larger."""
    c, u, p, tube, store = tube_rig(rig, head_at={0: 1650.0, 1: b_route})
    load_a(c, tube)
    seed(c, store, A, hub=1230, head=1650)
    assert c.unload_head("h0").ok
    out = c.select_tool(1)
    assert out.ok, out


@pytest.mark.parametrize("b_route", [1600.0, 1950.0, 2100.0])
def test_a_first_swap_to_a_longer_slot_is_not_an_overfeed(rig, b_route):
    c, u, p, tube, store = tube_rig(rig, head_at={0: 1650.0, 1: b_route}, hub_at={0: 1250.0, 1: b_route - 400})
    load_a(c, tube)
    seed(c, store, A, hub=1230, head=1650)
    seed(c, store, B, hub=int(b_route - 420))
    out = c.select_tool(1)
    if b_route > c.config.adaptive_arrival_cap_mm:
        # Longer than the general cap (2000 mm) itself: the cap is the sanity bound for a route nothing
        # is known about; it pauses, the slot pulled back, never out of its unit.
        assert not out.ok and out.stage == "feed", out
        assert tube.lowest[1] > -15 and not tube.out_of_unit
        return
    assert out.ok, out


@pytest.mark.parametrize("under_read", [0.90, 0.95, 1.0])
def test_an_overfeed_never_pulls_the_slot_past_rest(rig, under_read):
    """Review (pre-existing): after an overfeed with no arrival, the pull-backs are bounded by the slot's
    own measured forward x rest_withdraw_fraction, so they never take it past where it started."""
    c, u, p, tube, store = tube_rig(rig, under_read=under_read, head_at={0: 1650.0, 1: 9000.0})
    load_a(c, tube)
    seed(c, store, A, hub=1230, head=1650)
    seed(c, store, B, hub=980, head=1400)                 # but B's sensor never trips: an overfeed
    out = c.select_tool(1)
    assert not out.ok
    assert tube.lowest[1] > -15, tube.lowest             # within the counters' resolution of rest
