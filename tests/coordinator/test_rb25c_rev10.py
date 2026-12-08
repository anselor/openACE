"""RB-25C rev 8-10b (docs/design/2026-12-07-rb25-unknown-routes-converge.md §3.0.2, §3.0.3, §3.4.1-§3.4.4,
test list §6.3): the incoming slot of a swap pair is bounded by its own pair start and is 80 mm behind its
contact by the smaller of its two reverse counts before the occupant moves; the ACE slot-empty flag stops the
pair; the occupant's steps are clipped at its expected clear point E, judged over a 200 mm window past it,
and never take it past its bound U; an `in_transit_out` slot is localized while the slot found in the tube
still holds it; the stop text follows E.

Hardware int-15 (2026-12-07, Head 2): A4's reverse decoder read ~1.2x its motor; the retreats, commanded
from approach + spring, took A4 248 mm behind its start by the decoder and finally out of its unit.

The rig: `tube_rig`'s two-slot tube (h0 fed by ace0 slots 0 and 1), extended with
  * per-slot reverse readings: decoder = ratio x motor, the motor = the commanded length, and either count
    physical (the real travel);
  * a fixed obstruction (snag) in one slot's own path;
  * the invariant of §6.3, checked on every command: before every occupant command B's real tip is behind
    `merge_B - hub_margin_mm`; B's real tip is never behind its pair start; nothing leaves its unit.
Head ids and slot labels here are the rig's (h0, A1/A2); the ZR-Ultra target is tested on its own table.
"""
import pytest

from openace.binding.ui_status import user_text
from openace.model.labels import slot_label
from openace.model.loaded import HeadLoad
from tests.coordinator.test_slot_distances import A, B, OUT_BELOW, seed, tube_rig

MARGIN, SPRING, R = 50.0, 30.0, 80.0          # hub_margin_mm, hub_spring_mm, their sum (§3.4.1 R)


# ----- the rig --------------------------------------------------------------------------------------------
def extend(tube, occupant=0):
    """Reverse readings per slot, snags, and the §6.3 invariant."""
    tube.rev = {0: [(1.0, "decoder")], 1: [(1.0, "decoder")]}   # (decoder / motor, physical); the last repeats
    tube.snag = {}
    tube.occupant = occupant
    tube.pair_start = None          # B's real position at the occupant's first retract
    tube.allow_behind = 0.0         # rev 11 F: how far B may go behind its pair start (its floor)
    tube.arrived = set()
    tube.bad = []
    tube.check_occupant = True
    tube.occupant_cmds = []         # (W real so far, B pos) per occupant retract
    tube.b_reverse = []             # (commanded, decoder, motor) per B retract
    base_limit = tube.limit

    def limit(slot):
        lim = base_limit(slot)
        snag = tube.snag.get(slot)
        if lim is not None and snag is not None and tube.pos[slot] <= snag + 1e-6:
            lim = min(lim, snag)
        return lim
    tube.limit = limit
    base_script = tube.u.travel_script

    def script(kind, slot, op, commanded):
        if slot not in tube.pos:
            return None
        other = 1 - slot
        if kind == "retracting":
            if slot == tube.occupant:
                if tube.pair_start is None:
                    tube.pair_start = tube.pos[other]
                if (tube.check_occupant and other not in tube.arrived
                        and tube.pos[slot] > tube.hub_at[slot] + 1e-6
                        and tube.pos[other] > tube.hub_at[other] - MARGIN + 0.5):
                    tube.bad.append(("B not behind merge - margin before an occupant command", op, dict(tube.pos)))
                tube.occupant_cmds.append((op, dict(tube.pos)))
            asked = abs(float(commanded or 0.0))
            seq = tube.rev[slot]
            ratio, physical = seq.pop(0) if len(seq) > 1 else seq[0]
            motor, decoder = asked, asked * ratio
            real = decoder if physical == "decoder" else motor
            tube.pos[slot] -= real
            tube.lowest[slot] = min(tube.lowest[slot], tube.pos[slot])
            tube.retracts.append((slot, asked))
            if slot != tube.occupant:
                tube.b_reverse.append((asked, decoder, motor))
                if (tube.pair_start is not None and slot not in tube.arrived
                        and tube.pos[slot] < tube.pair_start - 5.5 - tube.allow_behind):
                    tube.bad.append(("B behind its pair start", op, dict(tube.pos), tube.pair_start))
            if tube.pos[slot] < OUT_BELOW and slot not in tube.out_of_unit:
                tube.out_of_unit.add(slot)
                tube.rig["clock"].schedule(tube.rig["clock"].now(), lambda: tube.u.remove(slot))
            return {"travel_mm": -decoder,
                    "detail": {"decoder_mm": -decoder, "motor_length_mm": motor, "motor_steps": int(motor * 10)}}
        out = base_script(kind, slot, op, commanded)
        if kind == "feeding" and tube.pos[slot] >= tube.head_at[slot] - 0.5:
            tube.arrived.add(slot)
        return out
    tube.u.travel_script = script
    return tube


def labelled(c):
    c.config.source_label = lambda d: slot_label({"ace0": "A"}, d.unit, d.slot)


def target(p, e=None, u=None, routes=None, head="h0"):
    """The ZR-Ultra target's hooks, as the rig's printer answers them (`routes`: label -> route_mm)."""
    p.expected_clear_mm = lambda h: e if h == head else None
    p.interim_occupant_bound_mm = lambda h: u if h == head else None
    p.route_mm = lambda h, label: (routes or {}).get(label) if h == head else None


def in_print(c, on):
    c.config.print_active = (lambda: True) if on else (lambda: False)
    c.config.job_active = (lambda: True) if on else None


def words(c, text):
    return user_text(text, ["ace0"], ["h0", "h1", "h2"], {"ace0": "A"})


def int15(rig, ratio=1.2, physical="decoder", e=1500, u=1700, needs=1500.0, b_start=100.0, hub_known=True,
          x_pos=600.0):
    """int-15 (§6.3): Head 2's A1 (slot 0) UNKNOWN, found at the sensor; A4 (slot 1, `hub_mm` 161, merge 211 from
    rest, reverse decoder `ratio` x motor) on the head's record `in_transit_out` with no count. A1 clears A4's
    merge at W = `needs`; one hub, so both routes share the merge-to-sensor stretch."""
    head_at = {0: 300.0 + needs, 1: 211.0 + needs}
    hub_at = {0: 300.0, 1: 211.0}
    c, u_, p, tube, store = tube_rig(rig, head_at=head_at, hub_at=hub_at, under_read=1.0)
    extend(tube)
    labelled(c)
    target(p, e=e, u=u)
    if hub_known:
        seed(c, store, B, hub=161)
    tube.rev[1] = [(ratio, physical)]
    tube.pos[0] = x_pos
    c.loaded.set_parked(A, None, back_mm=900.0)
    tube.pos[1] = b_start
    assert c.loaded.mark_in_transit("h0", B, c.identities["ace0:1"], outgoing=True) is not False
    p.set_sensor("h0", False)
    return c, u_, p, tube, store


def pair(c):
    return (c.adaptive_status or {}).get("pair") or {}


def occupant_steps(c):
    return [a for a in (c.adaptive_status or {}).get("attempts", []) if "clearance" in a]


def swap_rig(rig, head_at, hub_at, b_pos=0.0, legacy=True, **kw):
    """A (slot 0) loaded into the head from behind its merge, B (slot 1) at `b_pos` (REST when 0). `legacy`:
    A's head record has no run and its route no reach (no §3.4 bound of its own), so U comes from its
    measured route or the target."""
    c, u, p, tube, store = tube_rig(rig, head_at=head_at, hub_at=hub_at, under_read=1.0, **kw)
    extend(tube)
    labelled(c)
    tube.pos[0] = hub_at[0] - 80.0
    c.loaded.set_parked(A, None, clear=True)
    out = c.select_tool(0)
    assert out.ok, out.reason
    if legacy:
        load = c.loaded.get("h0")
        c.loaded.set("h0", HeadLoad.loaded(load.destination, load.identity, load.evidence))
        c._write_routes(A, None, None, "test: legacy")
    tube.pair_start = None
    tube.occupant_cmds[:] = []
    tube.b_reverse[:] = []
    tube.pos[1] = b_pos
    if b_pos:
        c.loaded.set_parked(B, None, clear=True)
    return c, u, p, tube, store


def assert_clean(tube):
    assert not tube.bad, tube.bad
    assert not tube.out_of_unit, (tube.out_of_unit, tube.lowest)


# ----- R8-1, R8-2: int-15 ---------------------------------------------------------------------------------
def test_int15_incoming_never_behind_its_start_and_ratio_does_not_stop(rig, caplog):
    c, u, p, tube, store = int15(rig)
    out = c.unload_head("h0")
    assert out.ok, out.reason
    assert_clean(tube)
    state = pair(c)
    assert state.get("rounds"), state
    for row in state["rounds"]:
        assert -5.0 <= row["p_lo"] <= 5.0, row             # each retreat ends at the pair start, by the max count
    assert any("A2" in str(a) for a in state.get("anomalies", [])), state        # the 1.2 ratio is recorded
    assert c._routes(A)[0] is not None and 1500 <= c._routes(A)[0] <= 1625, c._routes(A)
    assert tube.lowest[1] > -5, tube.lowest                                      # never behind rest


def test_int15_honest_counts_steps_unjudged_below_E_and_passes(rig):
    c, u, p, tube, store = int15(rig, ratio=1.0)
    out = c.unload_head("h0")
    assert out.ok, out.reason
    assert_clean(tube)
    walked = [float(a["clearance"].get("actual_mm") or 0.0) for a in occupant_steps(c)]
    assert walked, c.adaptive_status
    w = c.__dict__.get("_pair_recipe", {}).get("clearance_observed_mm")
    assert w is not None and abs(float(w) - 1500.0) <= 1.0, w                   # ended exactly at E (clipped)
    assert not pair(c).get("stop"), pair(c)


# ----- R8-3, R8-3b: the two-sided retreat and the command sizing -------------------------------------------
# When the larger count over-reads (the physical count is the smaller: decoder 0.85, motor under a 1.2 decoder), B's
# start creeps toward its contact and the 80 mm check stops the pair (§3.4.1's motor-true walk); otherwise B is
# back at its start every round and passes once A1 clears at 1500.
EXPECTED = {("decoder", 1.0): None, ("decoder", 1.08): None, ("decoder", 1.2): None, ("decoder", 0.85): "clearance",
            ("motor", 1.0): None, ("motor", 1.08): None, ("motor", 1.2): "clearance", ("motor", 0.85): None}


@pytest.mark.parametrize("ratio", [1.0, 1.08, 1.2, 0.85])
@pytest.mark.parametrize("physical", ["decoder", "motor"])
def test_retreat_targets_pair_start_and_clears_contact_by_min_count(rig, ratio, physical):
    c, u, p, tube, store = int15(rig, ratio=ratio, physical=physical)
    out = c.unload_head("h0")
    assert_clean(tube)
    state = pair(c)
    expected = EXPECTED[(physical, ratio)]
    assert state.get("stop") == expected, state
    assert out.ok == (expected is None), out.reason
    assert state.get("rounds"), state
    for row in state["rounds"]:
        assert -5.0 <= row["p_lo"] <= 5.0, row                         # back at the pair start, by the larger count
        if row.get("occupant_moved"):
            assert row["c_hi"] - row["p_hi"] >= R - 5.0 - 1e-6, row       # within the 5 mm command resolution
    # no B command is sized as approach + spring (the rev 7 retreat)
    for a in (c.adaptive_status or {}).get("attempts", []):
        assert "retreat_mm" not in a, a


def test_reverse_command_sizing(rig):
    c, u, p, tube, store = int15(rig)
    size = c._reverse_command_mm
    # first reverse of a slot with no ratio seen: at most 50 mm, commanded / 1.1
    # (review S2: sized for an unseen ratio up to 1.3, so it never overshoots its 50 mm share)
    assert size(150.0, None, main=True) == int(50 / 1.3)
    assert size(20.0, None, main=True) == int(20 / 1.3)
    # the main chunk is the remainder / (1.1 x r_max); top-ups the remainder / r_max
    assert size(150.0, 1.2, main=True) == int(150 / 1.32)
    assert size(10.0, 1.23, main=False) == int(10 / 1.23)
    # nothing under 5 mm is sent
    assert size(4.0, 1.0, main=False) == 0


def test_reverse_sizing_with_a_rising_ratio(rig):
    """A ratio rising across commands (int-15: 1.19 -> 1.23 -> 1.25) overshoots by at most 5 mm, no stop."""
    c, u, p, tube, store = int15(rig, ratio=1.19)
    tube.rev[1] = [(1.19, "decoder"), (1.19, "decoder"), (1.23, "decoder"), (1.25, "decoder")]
    out = c.unload_head("h0")
    assert out.ok, out.reason
    assert_clean(tube)
    for row in pair(c)["rounds"]:
        assert row["p_lo"] >= -5.0, row


@pytest.mark.parametrize("remainder", [37.0, 50.0, 58.0])
def test_unseen_ratio_first_command_does_not_overshoot_into_an_anomaly(rig, remainder):
    """Review S2: A4's 1.25 on a slot with no ratio seen yet. The first command is sized for 1.3, so the reverse
    by the larger count ends within 5 mm of its target: P_lo never goes below -5 (no false anomaly stop)."""
    c, u, p, tube, store = int15(rig, ratio=1.25)
    sent = []

    def once(d, op, index, mm, frozen, require_clear=True, rollback=False, timeout_s=None):
        sent.append(mm)                                   # the unit: decoder 1.25 x motor, motor = commanded
        return {"actual_mm": mm * 1.25, "reason": "", "telemetry": {"detail": {"motor_length_mm": mm}}}
    c._adaptive_backoff_once = once
    c._adaptive_freeze = lambda d: {}
    counts = {"max": 0.0}

    def account(decoder, motor, _commanded):
        counts["max"] += max(decoder, motor)
    why = c._sized_reverse(B, "op", "test", lambda: remainder - counts["max"], account, require_clear=False)
    assert not why, why
    assert sent[0] <= 50, sent
    assert remainder - 5.0 <= counts["max"] <= remainder + 5.0, (remainder, counts, sent)


# ----- R8-3c, R8-3d: no U; the converged park --------------------------------------------------------------
def test_occupant_without_bound_takes_no_steps_past_plan(rig):
    """A Head 4 slot after a fingerprint change: no run, head_mm, route or interim U. B blocked after the plan
    withdrawal: no occupant step; the pair stops, occupant first (replaces rev 7 test 8e)."""
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1650.0, 1: 1400.0}, hub_at={0: 412.0, 1: 380.0})
    out = c.select_tool(1)
    assert not out.ok
    assert not occupant_steps(c), occupant_steps(c)
    text = words(c, out.reason)
    assert "Possible causes: A1's filament still in the shared tube" in text, text
    assert_clean(tube)


def test_converged_park_uses_decoder_count(rig):
    """Guard: a learned `clear_mm` parks as one plan withdrawal by the decoder count, as rev 7 does."""
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1650.0, 1: 1400.0}, hub_at={0: 412.0, 1: 380.0},
                                    b_pos=300.0)
    c._write_routes(A, 1300, 1600, "test: learned")
    tube.rev[0] = [(1.1, "motor")]
    before = len(u.moves)
    out = c.select_tool(1)
    assert out.ok, out.reason
    recipe = c._selection_unload_recipe
    assert recipe["rb25"]["plan"] == "clear" and recipe["path_clear_mm"] == 1300, recipe
    # the rev 7 build (88da23e) on this rig: the same commands, and the decoder's count as the withdrawal
    assert [m[2] for m in u.moves[before:] if m[0] == "retract" and m[1] == 0] == [5, 300, 300, 300, 300, 100]
    # RB-34: the clearance is credited by the smaller count (the motor here); the decoder's larger is kept beside it
    assert float(recipe["clearance_high_mm"]) == 1430.0, recipe
    assert float(recipe["clearance_observed_mm"]) < 1430.0, recipe
    assert c._routes(A)[0] == 1300                                   # not raised: no steps past the plan


# ----- R8-4: the max count over-reads ----------------------------------------------------------------------
def test_over_read_max_count_creep_is_stopped(rig):
    c, u, p, tube, store = int15(rig, ratio=1.2, physical="motor", e=None, u=1700)
    out = c.unload_head("h0")
    assert not out.ok
    assert_clean(tube)
    assert pair(c).get("stop") in ("creep", "clearance"), pair(c)
    assert "more travel back than its motor did" in words(c, out.reason), out.reason


# ----- R8-5, R8-5b: slot-empty ------------------------------------------------------------------------------
def _flip_empty_after(tube, slot, retracts_of, count):
    """Make `slot` read empty after `retracts_of` has made `count` retracts in the pair; every unit command after
    that is listed in `tube.after_flip`."""
    original = tube.u.travel_script
    seen = []
    tube.after_flip = None

    def script(kind, s, op, commanded):
        if tube.after_flip is not None:
            tube.after_flip.append((kind, s, op))
        out = original(kind, s, op, commanded)
        if kind == "retracting" and s == retracts_of and tube.pair_start is not None:
            seen.append(op)
            if len(seen) == count:
                tube.rig["clock"].schedule(tube.rig["clock"].now(), lambda: tube.u.remove(slot))
                tube.after_flip = []
        return out
    tube.u.travel_script = script


@pytest.mark.parametrize("which", ["incoming", "occupant"])
@pytest.mark.parametrize("printing", [False, True])
def test_slot_empty_stops_the_pair(rig, which, printing):
    c, u, p, tube, store = int15(rig)
    in_print(c, printing)
    gone = 1 if which == "incoming" else 0
    _flip_empty_after(tube, gone, 1, 3)                     # after a retreat of B, before the next command
    out = c.unload_head("h0")
    assert not out.ok
    assert pair(c).get("stop") == "slot_empty", pair(c)
    assert not u.snapshot().slots[gone].present
    assert tube.after_flip == [], tube.after_flip           # no further command to either slot
    assert bool(c.paused) == printing, c.paused
    assert "%s's slot in ACE A now reads empty" % ("A2" if gone else "A1") in words(c, out.reason), out.reason


def test_resume_after_slot_empty_stop(rig):
    """A swap in a print; B's slot reads empty after a retreat. RESUME with B's slot still empty stays paused naming
    B's empty slot and moves nothing; after a reinsert (REST) RESUME starts the pair again from B's new start, and
    the occupant is not stepped before B's new contact."""
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1800.0, 1: 1711.0}, hub_at={0: 300.0, 1: 211.0})
    target(p, e=1500, u=1700)
    in_print(c, True)
    _flip_empty_after(tube, 1, 1, 3)
    out = c.select_tool(1)
    assert not out.ok and pair(c).get("stop") == "slot_empty", (out.reason, pair(c))
    assert c.paused
    before = len(u.moves)
    tool = c.resume()
    out = c.select_tool(tool) if tool is not None else None
    assert out is not None and not out.ok
    assert len(u.moves) == before, u.moves[before:]             # nothing moved
    # (the selection's own preflight refuses an empty slot before anything moves, naming it)
    assert "A2 is empty" in words(c, out.reason), out.reason
    # a reinsert: the slot reads present again, at REST
    tube.pos[1] = 0.0
    u.insert(1, c.identities["ace0:1"])
    c.note_slot_inserted("ace0", 1)
    steps_before = len(tube.occupant_cmds)
    b_fed = []
    early = []
    original = tube.u.travel_script

    def script(kind, s, op, commanded):
        if kind == "feeding" and s == 1:
            b_fed.append(op)
        if kind == "retracting" and s == 0 and ":pair:step:" in op and not b_fed:
            early.append(op)                    # a step past the plan before B fed (its plan withdrawal comes first)
        return original(kind, s, op, commanded)
    tube.u.travel_script = script
    tool = c.resume()
    out = c.select_tool(1 if tool is None else tool)
    assert not early, early
    assert_clean(tube)


# ----- R8-6, R8-7: progress and no-progress ----------------------------------------------------------------
def test_contact_that_moves_with_the_occupant_is_progress(rig):
    """Tip-contact mode: B meets the occupant's tip, which moves back with each occupant step; past E the
    contact advances about 100 mm per step, which is progress, and B passes."""
    c, u, p, tube, store = int15(rig, ratio=1.0, e=1100, u=1900, needs=1500.0)
    base = tube.limit

    def limit(slot):
        if slot == 1 and tube.occupied(1):
            withdrawn = tube.head_at[0] - tube.pos[0]
            tip = tube.hub_at[1] + SPRING + max(0.0, withdrawn - 1100.0)
            if tube.pos[1] <= tip + 1e-6:
                return tip
        return base(slot)
    tube.limit = limit
    out = c.unload_head("h0")
    assert out.ok, out.reason
    assert not pair(c).get("stop"), pair(c)


@pytest.mark.parametrize("e, u", [(1500, 1700), (None, 1700)])
def test_fixed_contact_below_E_keeps_stepping(rig, e, u):
    """int-13 replay: contacts fixed at the merge while the occupant goes 900 -> 1500; no stop; B passes on
    cycle 7; `clear_mm` learned."""
    c, u_, p, tube, store = int15(rig, ratio=1.0, e=e, u=u)
    out = c.unload_head("h0")
    assert out.ok, out.reason
    rounds = pair(c)["rounds"]
    assert sum(1 for r in rounds if r["occupant_moved"]) == 6, rounds          # 900 -> 1500 in 100 mm steps
    assert c._routes(A)[0] is not None
    assert_clean(tube)


def head4(rig, snag=None, printing=False, b1_head=1650.0, b1_hub=525.0, a3_head=1303.0, a3_hub=501.0):
    """Head 4 geometry: B1 (slot 0, the occupant) and A3 (slot 1, incoming), both measured from rest. E = max(
    1303 - 501 + 50, 1650 - 525 + 50) = 1175, derived in core."""
    head_at = {0: b1_head, 1: a3_head}
    hub_at = {0: b1_head - 1175.0 + 50.0, 1: a3_hub + MARGIN}
    c, u, p, tube, store = swap_rig(rig, head_at=head_at, hub_at=hub_at)
    in_print(c, printing)
    seed(c, store, A, hub=b1_hub, head=b1_head)
    seed(c, store, B, hub=a3_hub, head=a3_head)
    if snag is not None:
        tube.snag[1] = snag
    return c, u, p, tube, store


@pytest.mark.parametrize("printing", [False, True])
def test_fixed_contact_past_E_stops_after_the_window(rig, printing):
    c, u, p, tube, store = head4(rig, snag=300.0, printing=printing)
    out = c.select_tool(1)
    assert not out.ok
    state = pair(c)
    assert state.get("stop") == "no_progress", state
    w = float(c._selection_unload_recipe["clearance_observed_mm"])
    assert 1375.0 - 5.0 <= w <= 1375.0 + 0.5, w             # the reference at E = 1175, the window 200 (5 mm res.)
    assert tube.pos[1] <= 5.0, tube.pos                    # A3 back at its start
    assert bool(c.paused) == printing
    assert_clean(tube)


def test_chained_hub_does_not_stop_early(rig):
    """E is the larger of the occupant's own `clear_mm` (852, learned against A3) and the head's measured
    value (1175, from C's measured routes): C's contact stays fixed while B1 goes 852 -> 1175 unjudged."""
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1650.0, 1: 1650.0}, hub_at={0: 425.0, 1: 525.0},
                                    b_pos=300.0)
    seed(c, store, B, hub=475, head=1650)                  # C: 1650 - 475 + 50 = 1225 ... merge 1125 from sensor
    c._write_routes(A, 852, 1650, "test: learned against A3")
    expected, _source = c._expected_clear(A)
    assert expected == 1225, expected
    out = c.select_tool(1)
    assert out.ok, out.reason
    assert not pair(c).get("stop"), pair(c)
    assert c._routes(A)[0] > 852, c._routes(A)


def test_chained_hub_control_own_clear_alone_would_stop(rig):
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1650.0, 1: 1650.0}, hub_at={0: 425.0, 1: 525.0},
                                    b_pos=300.0)
    c._write_routes(A, 852, 1650, "test: learned against A3")
    expected, _source = c._expected_clear(A)
    assert expected == 852, expected                       # nothing else measured on the head
    out = c.select_tool(1)
    assert not out.ok and pair(c).get("stop") == "no_progress", (out.reason, pair(c))


def test_head2_snag_window_and_bound(rig):
    """Head 2 interim (E 1500, U 1700), A1's rig route 1800, a snag in A4's path: the steps are clipped at
    1500 and the stop comes at W = 1700 exactly; A1's slot never reads empty."""
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1800.0, 1: 1711.0}, hub_at={0: 300.0, 1: 211.0})
    target(p, e=1500, u=1700)
    tube.snag[1] = 150.0
    out = c.select_tool(1)
    assert not out.ok
    w = float(c._selection_unload_recipe["clearance_observed_mm"])
    assert 1700.0 - 5.0 <= w <= 1700.0 + 0.5, w
    assert u.snapshot().slots[0].present
    assert_clean(tube)


def test_head2_snag_h0_route_bound_stops_first(rig):
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1800.0, 1: 1711.0}, hub_at={0: 300.0, 1: 211.0})
    target(p, e=1500, u=1700, routes={"A1": 1550})
    tube.snag[1] = 150.0
    out = c.select_tool(1)
    assert not out.ok
    w = float(c._selection_unload_recipe["clearance_observed_mm"])
    assert 1450.0 - 5.0 <= w <= 1450.0 + 0.5, w
    assert pair(c).get("stop") == "bound", pair(c)
    assert words(c, out.reason).index("A1's filament still in the shared tube") < \
        words(c, out.reason).index("something in A2's path"), out.reason


def test_occupant_bound_cuts_the_window(rig):
    """The occupant A3 has `head_mm` 1303 (U = 1303 - 100 = 1203); E = 1175 comes from B1's measured routes. A
    snag in B1's path: the steps run past E and the stop is the bound at 1203, not the window's 1375."""
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1303.0, 1: 1650.0}, hub_at={0: 551.0, 1: 575.0})
    seed(c, store, A, hub=501, head=1303)
    seed(c, store, B, hub=525, head=1650)
    assert c._expected_clear(A) == (1175, "measured")
    tube.snag[1] = 300.0
    out = c.select_tool(1)
    assert not out.ok
    assert pair(c).get("stop") == "bound", pair(c)
    w_max = float(c._selection_unload_recipe["rb25c_w_max"])
    assert 1203.0 - 5.0 <= w_max <= 1203.0 + 0.5, w_max
    assert tube.lowest[0] >= -100.0
    assert_clean(tube)


# ----- R8-8: in_transit_out -----------------------------------------------------------------------------------
def test_in_transit_out_is_localized_while_X_is_at_the_sensor(rig):
    c, u, p, tube, store = int15(rig)
    order = []
    original = tube.u.travel_script

    def script(kind, s, op, commanded):
        order.append((kind, s, dict(tube.pos)))
        return original(kind, s, op, commanded)
    tube.u.travel_script = script
    out = c.unload_head("h0")
    assert out.ok, out.reason
    first_x_back = next(i for i, m in enumerate(order) if m[0] == "retracting" and m[1] == 0)
    y_before = [m for m in order[:first_x_back] if m[1] == 1]
    assert any(m[0] == "feeding" for m in y_before) and any(m[0] == "retracting" for m in y_before), y_before
    # Y's back-off: 150 by the max count (the decoder here), at least 80 by the min; never behind rest
    backoff = [r for r in tube.b_reverse[:len([m for m in y_before if m[0] == "retracting"])]]
    assert abs(sum(max(d, m) for _c, d, m in backoff) - 150.0) <= 5.0, backoff
    assert sum(min(d, m) for _c, d, m in backoff) >= 80.0, backoff
    assert tube.lowest[1] > -5.0


def test_in_transit_out_at_the_merge_with_hub_known_backs_off_and_pairs(rig):
    c, u, p, tube, store = int15(rig, b_start=211.0 + SPRING)
    out = c.unload_head("h0")
    assert out.ok, out.reason
    assert_clean(tube)


@pytest.mark.parametrize("printing", [False, True])
def test_in_transit_out_at_the_merge_with_hub_unknown_stops_before_X_moves(rig, printing):
    c, u, p, tube, store = int15(rig, b_start=211.0 + 5.0, hub_known=False)
    in_print(c, printing)
    x_before = None
    original = tube.u.travel_script
    x_moves = []

    def script(kind, s, op, commanded):
        if s == 0 and kind == "retracting":
            x_moves.append(op)
        return original(kind, s, op, commanded)
    tube.u.travel_script = script
    out = c.unload_head("h0")
    assert not out.ok
    assert not x_moves, x_moves                                 # X is not withdrawn
    assert tube.pos[0] >= tube.head_at[0] - 1.0
    assert bool(c.paused) == printing
    assert "A2" in words(c, out.reason), out.reason


def test_in_transit_out_slot_empty_mid_locate_stops(rig):
    c, u, p, tube, store = int15(rig)
    original = tube.u.travel_script
    fed = []

    def script(kind, s, op, commanded):
        out = original(kind, s, op, commanded)
        if kind == "feeding" and s == 1:
            fed.append(op)
            if len(fed) == 1:
                tube.rig["clock"].schedule(tube.rig["clock"].now(), lambda: tube.u.remove(1))
        return out
    tube.u.travel_script = script
    out = c.unload_head("h0")
    assert not out.ok
    assert tube.pos[0] >= tube.head_at[0] - 1.0                 # X not moved
    assert "empty" in out.reason, out.reason


def test_in_transit_out_sensor_outcome(rig):
    """X did not reach the sensor (it is CLEAR, parked by its learned clearance and not yet proven): Y, on the
    record `in_transit_out`, goes to the head's sensor with nothing at it and is unloaded as the slot in the head,
    with no pair; its arrival is passage past every merge, so X's record is proven."""
    c, u, p, tube, store = int15(rig)
    tube.pos[0] = 250.0
    c.loaded.set_parked(A, None, clear=True, back_mm=1550.0, unproven=True)
    out = c.unload_head("h0")
    assert out.ok, out.reason
    assert not pair(c).get("rounds"), pair(c)
    record = c.loaded.parked(A) or {}
    assert record.get("clear") and not record.get("unproven"), record
    assert c.loaded.get("h0").verified_empty
    assert_clean(tube)


def test_in_transit_Y_with_undercounted_fed_mm_stops_before_occupant_moves(rig):
    c, u, p, tube, store = int15(rig)
    tube.pos[1] = tube.lowest[1] = 211.0 + SPRING                 # Y's tip at its merge (real forward ~ 300)
    assert c.loaded.mark_in_transit("h0", B, c.identities["ace0:1"], fed_mm=40.0) is not False
    tube.check_occupant = False                                   # X's plan withdrawal runs with Y near the merge
    out = c.unload_head("h0")
    assert not out.ok
    assert not occupant_steps(c), occupant_steps(c)
    assert pair(c).get("stop") == "clearance", pair(c)
    assert tube.lowest[1] >= 211.0 + SPRING - 40.0 - 5.0, tube.lowest   # its count (an unseen ratio: < 5 mm over)


# ----- R8-9, R8-10: evidence order; RESUME after no-progress -------------------------------------------------
def test_evidence_order_follows_E_past(rig):
    c, u, p, tube, store = head4(rig, snag=300.0)
    out = c.select_tool(1)
    text = words(c, out.reason)
    causes = text[text.index("Possible causes:"):]
    assert causes.index("something in A2's path") < causes.index("A1's filament still in the shared tube"), text
    assert "fed about" not in text, text
    assert "ace0" not in text and "h0" not in text, text


def test_evidence_order_follows_E_below(rig):
    c, u, p, tube, store = int15(rig)
    _flip_empty_after(tube, 1, 1, 9)
    out = c.unload_head("h0")
    assert not out.ok
    text = words(c, out.reason)
    causes = text[text.index("Possible causes:"):]
    assert causes.index("A1's filament still in the shared tube") < causes.index("something in A2's path"), text
    assert "met resistance" in text and "from where it started" in text, text
    assert "more travel back than its motor did" in text, text
    assert "ace0" not in text and "h0" not in text, text


def test_resume_after_no_progress_does_not_step_the_occupant_again(rig):
    c, u, p, tube, store = head4(rig, snag=300.0, printing=True)
    assert not c.select_tool(1).ok
    assert c.paused
    # RB-33 rev 2c (ruling c): A's hub-plan record is a far end at the sensor less only ACE-counted post-clear
    # reverse; the rig's ~296 mm before the withdrawal is extruder / pre-clear travel, so it stays an upper bound
    # (>= the real tip) that no longer proves A behind its hub: RESUME takes A home by its near end (the hub-jam
    # rule) before anything else moves. What must not happen again is the pair stepping the occupant.
    record = c.loaded.parked(A) or {}
    assert record.get("out_mm") is not None and record["out_mm"] >= tube.pos[0], (record, tube.pos)
    steps_before = len(tube.occupant_cmds)
    tool = c.resume()
    out = c.select_tool(tool) if tool is not None else None
    assert out is None or not out.ok
    after = [op for op, _pos in tube.occupant_cmds[steps_before:]]
    assert not [op for op in after if ":pair:step" in op], after
    assert_clean(tube)


# ----- R8-11, R8-12: where E and U come from; interim values -------------------------------------------------
def test_E_and_U_prefer_measured_over_target(rig):
    calls = []
    # Head 4: E derived in core, no target call
    c, u, p, tube, store = head4(rig)
    p.expected_clear_mm = lambda h: calls.append(h) or 9999
    assert c._expected_clear(A) == (1175, "measured")
    assert not calls
    # Head 2 with nothing measured: E 1500 and U 1700 from the target (interim)
    c, u, p, tube, store = int15(rig)
    assert c._expected_clear(A) == (1500, "target")
    assert c._occupant_bound(A, {}) == (1700.0, "interim")
    # with H0 route lengths shipped, U = route_mm - 100
    target(p, e=1500, u=1700, routes={"A1": 1550})
    assert c._occupant_bound(A, {}) == (1450.0, "route")
    # one slot learns clear_mm: the target E is no longer consulted
    c._write_routes(B, 1400, None, "test")
    assert c._expected_clear(A)[1] == "measured"
    # a target without the hooks: E unknown, U from the occupant's own records only
    for name in ("expected_clear_mm", "interim_occupant_bound_mm", "route_mm"):
        delattr(p, name)
    c._write_routes(B, None, None, "test: dropped")
    assert c._expected_clear(A) == (None, None)
    assert c._occupant_bound(A, {}) == (None, None)


def test_interim_values_are_marked():
    from tests.klipper.loader import load_extra
    module = load_extra("openace_printer_zr_ultra")
    table = module.ROUTE_DEFAULTS
    head2 = table["h1"]
    assert head2["expected_clear_mm"] == 1500 and head2["interim"] is True, head2
    assert head2["occupant_bound_mm"] == 1700, head2
    printer = module.ZrUltraPrinter.__new__(module.ZrUltraPrinter)
    assert printer.expected_clear_mm("h1") == 1500
    assert printer.interim_occupant_bound_mm("h1") == 1700
    assert printer.route_mm("h1", "A1") == 1600 and printer.route_mm("h1", "A2") == 1650
    assert printer.route_mm("h1", "A4") == 1625
    assert printer.expected_clear_mm("h3") is None
    # H0's route lengths ship, so the deploy check passes; it fails while any is missing
    import importlib.util
    import os
    path = os.path.join(os.path.dirname(__file__), "..", "..", "tools", "deploy_check_rb25c.py")
    spec = importlib.util.spec_from_file_location("deploy_check_rb25c", path)
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    assert check.problems(table) == [], check.problems(table)
    assert check.problems({"h1": dict(head2, route_mm={})})
    # (rev 11b: each route - 100 must cover the head's shipped E 1500, §3.4.5)
    measured = {"h1": dict(head2, route_mm={"A1": 1625, "A2": 1600, "A4": 1650})}
    assert check.problems(measured) == [], check.problems(measured)
    partial = {"h1": dict(head2, route_mm={"A1": 1550})}
    assert check.problems(partial), partial


# ----- code review 2026-12-07 (S1, S3, S4, N1) ------------------------------------------------------------------
def test_a_reverse_that_reads_no_travel_twice_stops(rig):
    """S1: the occupant's gear slips (its decoder reads 0 mm): two pull-backs in a row without progress stop the
    pair, never a walk of the motor's count."""
    c, u, p, tube, store = int15(rig, ratio=1.0)
    original = tube.u.travel_script
    slipped = []

    def script(kind, s, op, commanded):
        out = original(kind, s, op, commanded)
        if kind == "retracting" and s == 0 and ":pair:step:" in op:
            slipped.append(op)
            tube.pos[0] += abs(float(commanded))                      # nothing really moved
            return {"travel_mm": -0.0, "detail": {"decoder_mm": -0.0, "motor_length_mm": abs(float(commanded)),
                                                  "motor_steps": 10}}
        return out
    tube.u.travel_script = script
    out = c.unload_head("h0")
    assert not out.ok
    assert pair(c).get("stop") == "slip", pair(c)
    assert len(slipped) == 2, slipped
    assert_clean(tube)


def test_an_overfeed_inside_the_pair_comes_back_by_the_larger_count(rig):
    """S3: B runs past its expected arrival without arriving; its withdrawal is the pair's retreat (both counts,
    sized) and the occupant's next step waits for the 80 mm check. The motor reads more than the decoder."""
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1800.0, 1: 5000.0}, hub_at={0: 1000.0, 1: 211.0})
    target(p, e=1500, u=1700)
    c.config.adaptive_arrival_cap_mm = 600
    tube.rev[1] = [(0.8, "motor")]
    out = c.select_tool(1)
    assert not out.ok
    assert pair(c).get("rounds"), pair(c)
    assert not [a for a in c.adaptive_status["attempts"] if "overfeed_retract" in a]
    assert_clean(tube)


@pytest.mark.parametrize("nth", [3, 5, 8, 12])
def test_every_exit_from_the_pair_takes_B_home(rig, nth):
    """S4: whatever ends the pair (here the adaptive check -- a deadline -- failing on its n-th call, often with B
    pressed against its contact), B goes back to its pair start first."""
    c, u, p, tube, store = int15(rig, ratio=1.2)
    original = c._adaptive_check
    calls = []

    def check(*args):
        if c.__dict__.get("_pair") is not None:
            calls.append(1)
            if len(calls) >= nth:
                return "adaptive swap time budget exhausted; inspect the filament paths"
        return original(*args)
    c._adaptive_check = check
    out = c.unload_head("h0")
    assert not out.ok
    assert tube.pair_start is not None
    assert tube.pos[1] <= tube.pair_start + 5.0, (tube.pos, tube.pair_start)
    assert_clean(tube)


def test_the_attempt_budget_takes_B_home(rig):
    c, u, p, tube, store = int15(rig, ratio=1.2)
    c.config.adaptive_attempts = 25
    out = c.unload_head("h0")
    assert not out.ok
    assert tube.pos[1] <= tube.pair_start + 5.0, (tube.pos, tube.pair_start)
    assert_clean(tube)


def test_the_pair_is_cleared_when_the_flow_returns(rig):
    """N3"""
    c, u, p, tube, store = int15(rig)
    c.unload_head("h0")
    assert c.__dict__.get("_pair") is None


def test_the_larger_count_never_starts_below_what_was_credited(rig):
    """N1: an unload that credited a 0 mm observation to the larger count leaves U's count no lower than W."""
    c, u, p, tube, store = int15(rig)
    recipe = {"source": A, "clearance_observed_mm": 900.0, "rb25c_w_max": 0.0}
    c._pair_begin(B, A, recipe, {"attempts": []}, "load")
    assert recipe["rb25c_w_max"] >= 900.0, recipe
