"""RB-35 (docs/design/2026-12-08-rb35-purge-log.md rev 2): a purge is logged when it happens, not when it is
planned.

Hazard (misleading evidence): int-20 printed "purge 52 mm3" twice for a load that stopped at the pair and extruded
nothing, and every line appeared one load early, so the console said a purge happened that never did. At plan
time only a DEBUG log line is written; one console line follows each purge that ran, with what the macro reported.

The core's `config.console` receives raw text: heads appear as ids ("head h0"), which the host's `_say` turns into
"Head 1"; slots must already be labels (config.source_label), so no `ace0:` may appear (test 11).
"""
import logging
import re

import pytest

from openace.binding.ui_status import user_text
from openace.model.labels import slot_label
from openace.model.loaded import FilamentIdentity

STAGED = {"extruded_mm": 64.0, "pushed_mm": 44.9, "complete": True, "source": "purge_macro"}
SINGLE = {"extruded_mm": 64.0, "complete": True, "source": "purge_macro"}
UNREPORTED = {"extruded_mm": None, "complete": True, "source": "unsupported"}
FINISH = "<<finish_load>>"


def is_purge_line(line):
    """A console line about a purge: today's plan line ("purge N mm3") or an after-purge line."""
    text = str(line)
    return bool(re.search(r"\bpurge\b.*mm3|\bpurged\b|purge stopped|purge plan", text)) and FINISH not in text


def console(rig, report=STAGED, labels=True):
    """Capture the console in order, with a marker at every finish_load call; the fake printer reports `report`."""
    c, p = rig["coord"], rig["printer"]
    said = []
    c.config.console = said.append
    if labels:
        c.config.source_label = lambda d: slot_label({"ace0": "A"}, d.unit, d.slot)
    p.finish_load_report = dict(report) if report is not None else None
    real = p.finish_load

    def finish_load(*a, **k):
        said.append(FINISH)
        return real(*a, **k)
    p.finish_load = finish_load
    return said


def purge_lines(said):
    return [line for line in said if is_purge_line(line)]


def segments(said):
    """Purge lines grouped by the finish_load they follow: [before the first, after the 1st, after the 2nd, ...]."""
    groups = [[]]
    for line in said:
        if line == FINISH:
            groups.append([])
        elif is_purge_line(line):
            groups[-1].append(line)
    return groups


def name(c, colors):
    """Give rig slots colour names: {slot: (material, hex, color_name, name)}."""
    for slot, (material, hexc, color_name, label) in colors.items():
        c.identities["ace0:%d" % slot] = FilamentIdentity(material, hexc, 210, 60, name=label, color_name=color_name)


# ----- 1: no console line at plan time ------------------------------------------------------------------------
def test_1_no_console_purge_line_at_plan_time_a_debug_plan_record_exists(rig, caplog):
    """Spec test 1 (misleading evidence). A filament change writes nothing about its purge to the console before
    `finish_load`; the resolved plan is a DEBUG log record "purge plan"."""
    said = console(rig)
    with caplog.at_level(logging.DEBUG):
        assert rig["coord"].select_tool(0).ok
    groups = segments(said)
    assert groups[0] == [], ("a purge line before the purge ran", groups)
    assert any("purge plan" in r.getMessage() and r.levelno == logging.DEBUG for r in caplog.records), \
        [r.getMessage() for r in caplog.records if "purge" in r.getMessage()]


# ----- 2: no line on a re-plan ---------------------------------------------------------------------------------
def test_2_a_replan_writes_no_console_purge_line(rig, caplog):
    """Spec test 2 (misleading evidence). The int-20 shape: T1 finds A4 parked at an unknown point, locates it at
    the sensor and re-plans as a swap. The first plan and the re-plan write DEBUG lines only; the console has one
    purge line per purge that ran (per `finish_load`), never one per plan."""
    from tests.coordinator.test_rb25c_rev10 import extend, labelled, target
    from tests.coordinator.test_rb34_rev3c import a4_record, load_records, v1_fingerprint
    from tests.coordinator.test_slot_distances import A, B, tube_rig
    from openace.model.loaded import route_key
    head_at, hub_at = {0: 1600.0, 1: 1300.0}, {0: 460.0, 1: 160.0}
    c, u, p, tube, store = tube_rig(rig, head_at=head_at, hub_at=hub_at, under_read=1.0)
    extend(tube, occupant=1)
    tube.check_occupant = False
    tube.rev[1] = [(1.28, "motor")]
    labelled(c)
    target(p, e=1500, routes={"A2": 1625})
    load_records(store, {route_key(B.head, B.unit, B.slot): a4_record(B, v1_fingerprint(c, B))})
    tube.pos[1] = head_at[1] - 892.0
    c.loaded.set_parked(B, None, back_mm=892.0, back_hi_mm=1142.0)
    assert c.loaded.mark_in_transit("h0", A, c.identities["ace0:0"]) is not False
    p.set_sensor("h0", False)
    said = console(rig)
    with caplog.at_level(logging.DEBUG):
        c.select_tool(0)
    finishes = said.count(FINISH)
    groups = segments(said)
    assert groups[0] == [], ("purge lines before any purge ran", groups)
    assert len(purge_lines(said)) == finishes, (said, finishes)
    plans = [r for r in caplog.records if "purge plan" in r.getMessage()]
    assert plans and all(r.levelno == logging.DEBUG for r in plans), plans


# ----- 3: no line when the load stops before finish_load -------------------------------------------------------
def test_3_a_pair_stop_before_finish_load_writes_no_purge_line(rig):
    """Spec test 3 (misleading evidence). A swap whose pair stops (the occupant has no bound, B blocked after the
    plan withdrawal): `finish_load` never runs, so no purge line at all."""
    from tests.coordinator.test_rb25c_rev10 import swap_rig
    c, u, p, tube, store = swap_rig(rig, head_at={0: 1650.0, 1: 1400.0}, hub_at={0: 412.0, 1: 380.0})
    said = console(rig)
    out = c.select_tool(1)
    assert not out.ok
    assert said.count(FINISH) == 0, said
    assert purge_lines(said) == [], said


# ----- 4: one line after a staged purge -----------------------------------------------------------------------
def test_4_one_line_after_a_completed_staged_purge(rig):
    """Spec test 4 (misleading evidence). After a staged macro's purge: one console line, after `finish_load`,
    with N = extruded_mm - pushed_mm = 64.0 - 44.9 = 19.1 mm, "at the purge position", the planned mm3 and the
    rule; no other purge line for that load."""
    c = rig["coord"]
    said = console(rig)
    assert c.select_tool(0).ok
    groups = segments(said)
    assert groups[0] == [] and len(groups) == 2 and len(groups[1]) == 1, groups
    line = groups[1][0]
    assert "purged 19.1 mm" in line and "at the purge position" in line, line
    assert re.search(r"planned \d+(\.\d+)? mm3", line), line


# ----- 5: T1, T2, T1 -----------------------------------------------------------------------------------------
def test_5_three_loads_three_lines_each_after_its_own_purge(rig):
    """Spec test 5 (misleading evidence). T0, T1, T0: three lines, each right after its own `finish_load`, the
    last load's line included (today the last load of a walk showed none and each line came one load early)."""
    c = rig["coord"]
    said = console(rig)
    for tool in (0, 1, 0):
        assert c.select_tool(tool).ok
    groups = segments(said)
    assert groups[0] == [], groups
    assert [len(g) for g in groups[1:]] == [1, 1, 1], groups
    assert all("purged 19.1 mm" in g[0] for g in groups[1:]), groups


# ----- 6: a retry that purges twice ---------------------------------------------------------------------------
def test_6_a_load_retry_that_purges_twice_gives_two_lines(rig):
    """Spec test 6 (misleading evidence). The first attempt purges, then the head's sensor no longer confirms the
    load (`_inlet_continuity_lost` answers once) and the retry purges again: two purge lines, one after each
    `finish_load`."""
    c, p = rig["coord"], rig["printer"]
    c.config.load_attempts = 2
    said = console(rig)
    real = c._inlet_continuity_lost
    lost = {"n": 0}

    def continuity(d, caps):
        lost["n"] += 1
        if lost["n"] == 1:          # read once after the first purge: the sensor no longer confirms the load
            return "head h0: inlet sensor reads clear, so continuity is not established"
        return real(d, caps)
    c._inlet_continuity_lost = continuity
    c.select_tool(0)
    assert said.count(FINISH) == 2, said
    groups = segments(said)
    assert groups[0] == [] and [len(g) for g in groups[1:]] == [1, 1], groups


# ----- 7: blocker 1 -------------------------------------------------------------------------------------------
def test_7_a_failure_during_the_push_gives_no_purge_line(rig):
    """Spec test 7 (blocker 1). A staged macro that failed during the push (pushed_mm 0): no purge line; the
    existing failure text stands."""
    c, p = rig["coord"], rig["printer"]
    said = console(rig, report=None)
    p.fail_next("finish_load", reason="push failed",
                extrusion={"extruded_mm": 20.0, "pushed_mm": 0.0, "complete": False, "source": "purge_macro"})
    out = c.select_tool(0)
    assert not out.ok
    assert purge_lines(said) == [], said


def test_7_a_failure_after_the_push_says_where_the_purge_stopped(rig):
    """Spec test 7 (blocker 1). Failed after the push with extrusion past it (60.0 - 44.9): "purge stopped after
    15.1 mm"."""
    c, p = rig["coord"], rig["printer"]
    said = console(rig, report=None)
    p.fail_next("finish_load", reason="purge failed",
                extrusion={"extruded_mm": 60.0, "pushed_mm": 44.9, "complete": False, "source": "purge_macro"})
    c.select_tool(0)
    lines = purge_lines(said)
    assert len(lines) == 1 and "purge stopped after 15.1 mm" in lines[0], said


# ----- 8: blocker 2 -------------------------------------------------------------------------------------------
def test_8_a_single_call_macro_says_including_the_load_push(rig):
    """Spec test 8 (blocker 2). A single-call macro reports no pushed_mm: "purged 64 mm of filament including the
    load push at the purge position"."""
    said = console(rig, report=SINGLE)
    assert rig["coord"].select_tool(0).ok
    lines = purge_lines(said)
    assert len(lines) == 1 and "including the load push" in lines[0] and "64" in lines[0], lines
    assert "at the purge position" in lines[0], lines


def test_8_a_macro_without_reporting_says_so(rig):
    """Spec test 8 (blocker 2). A macro without `openace_extruded_mm`: "purged at the purge position (planned ...;
    the purge macro does not report what it extruded)"."""
    said = console(rig, report=UNREPORTED)
    assert rig["coord"].select_tool(0).ok
    lines = purge_lines(said)
    assert len(lines) == 1 and "does not report what it extruded" in lines[0], lines
    assert "at the purge position" in lines[0], lines


def test_8_a_prime_that_failed_partway_is_one_merged_line_amount_unknown(rig):
    """Spec test 8 (blocker 2). The step-down prime itself failed partway (extruded_mm None, step_down.done False):
    one merged line, "the last prime did not finish ... amount unknown", and no separate "cooling to ... did not
    finish" warning line."""
    c, p = rig["coord"], rig["printer"]
    said = console(rig, report=UNREPORTED)
    p.finish_load_step_down = {"done": False, "target": 210.0, "reason": "cooling failed"}
    assert c.select_tool(0).ok
    lines = [line for line in said if line != FINISH and ("purge" in line or "prime" in line or "cooling" in line)]
    assert len(lines) == 1, lines
    assert "last prime did not finish" in lines[0] and "amount unknown" in lines[0], lines
    assert "cooling to" not in lines[0], lines


def test_8_a_step_down_that_failed_before_the_prime_gives_the_real_amount(rig):
    """Spec test 8 (review addition). The step-down failed before the prime ran (the heater did not reach it), so
    the macro still reported what it extruded: "purged 19.1 mm of filament at the purge position (...); the last
    prime did not finish ..." with the real N = extruded_mm - pushed_mm, never "amount unknown"."""
    c, p = rig["coord"], rig["printer"]
    said = console(rig, report=STAGED)
    p.finish_load_step_down = {"done": False, "target": 210.0, "reason": "heater did not reach 210"}
    assert c.select_tool(0).ok
    lines = [line for line in said if line != FINISH and ("purge" in line or "prime" in line or "cooling" in line)]
    assert len(lines) == 1, lines
    assert "purged 19.1 mm" in lines[0] and "last prime did not finish" in lines[0], lines
    assert "amount unknown" not in lines[0], lines


# ----- 9: blocker 3, the tail purges --------------------------------------------------------------------------
def test_9_a_runout_tail_purge_has_its_line(rig):
    """Spec test 9 (blocker 3). A runout tail purge: "purged 100 mm of A1's filament at the purge position (runout
    tail)" (A1 here: the rig's slot 0)."""
    c, p = rig["coord"], rig["printer"]
    assert c.select_tool(0).ok
    said = console(rig)
    p.set_sensor("h0", False)
    out = c.purge_runout_tail("h0")
    assert out.ok, out
    lines = purge_lines(said)
    assert len(lines) == 1, said
    assert "purged 100 mm of A1's filament" in lines[0] and "at the purge position" in lines[0], lines
    assert "runout tail" in lines[0], lines


def test_9_a_retained_purge_has_its_line_and_a_labelled_note(rig):
    """Spec test 9 (blocker 3). Filament the slot did not pull back is purged (60 mm to clear the sensor, then the
    100 mm tail): "purged 160 mm of A1's filament ... (it did not pull back)"; `last_note` uses the same labelled
    text, not the id form ("head h0: ...")."""
    from tests.coordinator.test_p2_retained import measuring_rig, stuck_strand
    c, u, tube = measuring_rig(rig)
    said = console(rig)
    stuck_strand(rig, clear_after_mm=60)
    out = c.select_tool(1)
    assert out.ok, out
    retained = [line for line in purge_lines(said) if "did not pull back" in line]
    assert len(retained) == 1, said
    assert "purged 160 mm of A1's filament" in retained[0], retained
    note = c.last_note or ""
    assert "did not pull back" in note and "160" in note, note
    assert "head h0:" not in note and "ace0:" not in note, note


# ----- 10: wording --------------------------------------------------------------------------------------------
def _swap_line(rig, first, second, report=STAGED):
    """Load slot 0 then slot 1 into h0 and return the second load's purge line."""
    c = rig["coord"]
    said = console(rig, report=report)
    name(c, {0: first, 1: second})
    assert c.select_tool(0).ok
    assert c.select_tool(1).ok
    groups = segments(said)
    assert len(groups) == 3 and len(groups[2]) == 1, groups
    return groups[2][0]


def test_10_same_material_colour_change(rig):
    """Spec test 10 (misleading wording: "same PLA Matte" named the new filament). Same base material, a colour
    change: "same material (PLA), colour change: Cyan to Green", and "A1 to A2"."""
    line = _swap_line(rig, ("PLA", "#00CCCC", "Cyan", "Elegoo PLA Cyan"), ("PLA Matte", "#00AA00", "Green", "PLA G"))
    assert "same material (PLA), colour change: Cyan to Green" in line, line
    assert "A1 to A2" in line, line


def test_10_different_materials(rig):
    """Spec test 10. Different materials: "PLA to PETG, colour change: Cyan to Green"."""
    line = _swap_line(rig, ("PLA", "#00CCCC", "Cyan", ""), ("PETG", "#00AA00", "Green", ""))
    assert "PLA to PETG, colour change: Cyan to Green" in line, line


def test_10_same_filament(rig):
    """Spec test 10. An "as today" guard for the words: the identical filament reads "same filament"."""
    c = rig["coord"]
    said = console(rig)
    name(c, {0: ("PLA", "#00CCCC", "Cyan", ""), 1: ("PLA", "#00CCCC", "Cyan", "")})
    assert c.select_tool(0).ok and c.select_tool(1).ok
    assert any("same filament" in line for line in said), said


def test_10_last_filament_unknown(rig):
    """Spec test 10 (low item). The first load of a head: "last filament unknown, PLA (Green)"."""
    c = rig["coord"]
    said = console(rig)
    name(c, {0: ("PLA", "#00AA00", "Green", "")})
    assert c.select_tool(0).ok
    lines = purge_lines(said)
    assert lines and "last filament unknown, PLA (Green)" in lines[-1], lines


def test_10_from_is_the_hex_when_last_through_differs_from_the_outgoing_identity(rig):
    """Spec test 10 (low item). "From" is the rule's own last_through, named from the head record's identity (what was
    loaded) when its colour matches. Re-tagging the slot after it loaded (Navy) changes neither: the from part stays
    the filament that went through the head (Cyan, #00CCCC), never the slot's new tag."""
    c = rig["coord"]
    said = console(rig)
    name(c, {0: ("PLA", "#00CCCC", "Cyan", ""), 1: ("PLA", "#00AA00", "Green", "")})
    assert c.select_tool(0).ok
    name(c, {0: ("PLA", "#112233", "Navy", "")})                 # re-tagged after it loaded
    assert c.select_tool(1).ok
    line = segments(said)[2][0]
    assert "Navy" not in line and "#112233" not in line.upper(), line
    assert "Cyan to Green" in line or "#00CCCC TO GREEN" in line.upper(), line
    assert "to Green" in line, line


def test_10_from_is_the_hex_when_the_loaded_identity_disagrees_with_last_through(rig):
    """Spec test 10 (hex fallback). The rule's own last_through is what the volume came from. When the head's loaded
    identity disagrees with it (e.g. a save that left last_through from another filament), the from part is
    last_through's hex, never the loaded identity's name."""
    c = rig["coord"]
    said = console(rig)
    name(c, {0: ("PLA", "#00CCCC", "Cyan", ""), 1: ("PLA", "#00AA00", "Green", "")})
    assert c.select_tool(0).ok
    c.loaded.restore_last_through({"h0": dict(c.loaded.last_through("h0"), color="336699")})
    assert c.select_tool(1).ok
    line = segments(said)[2][0]
    assert "#336699" in line.upper() and "Cyan" not in line, line
    assert "to Green" in line, line


@pytest.mark.parametrize("second,expected", [
    (("PLA", "#00AA00", "", "Polymaker Green"), "to Polymaker Green"),
    (("PLA", "#00AA00", "", ""), "to #00AA00"),
])
def test_10_to_colour_label_fallbacks(rig, second, expected):
    """Spec test 10. The "to" colour label: color_name, else the filament name, else the hex colour."""
    line = _swap_line(rig, ("PLA", "#00CCCC", "Cyan", ""), second)
    assert expected.upper() in line.upper(), line


# ----- 11: labels ---------------------------------------------------------------------------------------------
def test_11_console_purge_lines_use_labels(rig):
    """Spec test 11 (labels only in user text). No `ace0:` or `ace0:N` in any console purge line; the head reaches
    the person as "Head 1" (the host's user_text over the raw "head h0"), never "h0"."""
    c = rig["coord"]
    said = console(rig)
    assert c.select_tool(0).ok and c.select_tool(1).ok
    lines = purge_lines(said)
    assert len(lines) == 2, said
    assert all("purged" in line for line in lines), lines                 # the after-purge lines
    assert "A1 to A2" in lines[1], lines                                  # slots named by their labels
    for line in lines:
        assert "ace0:" not in line and "ace0" not in line, line
        shown = user_text(line, ["ace0"], ["h0", "h1", "h2"], {"ace0": "A"})
        assert "Head 1" in shown and not re.search(r"\bh0\b", shown), shown


# ----- 12: preload --------------------------------------------------------------------------------------------
def test_12_preload_has_the_single_after_purge_line_and_no_plan_line(rig):
    """Spec test 12 (misleading evidence). The preload path (`load_gripped`): no purge line on the console before
    `finish_load`, and one after it with the reported amount."""
    from tests.coordinator.test_preload import HEAD, measured
    from openace.model.loaded import Evidence, HeadLoad
    c = rig["coord"]
    measured(rig)
    rig["loaded"].set(HEAD, HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    said = console(rig)
    result = c.load_gripped(HEAD, 15, 0)
    assert result.ok, result.reason
    groups = segments(said)
    assert groups[0] == [], groups
    assert len(groups) == 2 and len(groups[1]) == 1 and "purged 19.1 mm" in groups[1][0], groups


# ----- code review M1, L1, L2 -----------------------------------------------------------------------------------
def test_m1_a_retained_purge_that_stops_with_a_reason_uses_the_purged_form(rig):
    """Code review M1 (§3). A retained purge whose tail push stops with a reason prints the purged form, "purged N mm
    of A1's filament at the purge position (it did not pull back)", never "it did not pull back purge stopped ..."
    (the alert carries the reason)."""
    from tests.coordinator.test_p2_retained import measuring_rig, stuck_strand
    c, u, tube = measuring_rig(rig)
    said = console(rig)
    stuck_strand(rig, clear_after_mm=60)
    real = c._purge_tail
    calls = []

    def tail(head, op, total_mm, temp, stop_on_clear, **kw):
        calls.append(stop_on_clear)
        if not stop_on_clear:
            return 40, False, "head h0 did not reach 210 to purge the tail"
        return real(head, op, total_mm, temp, stop_on_clear, **kw)
    c._purge_tail = tail
    c.select_tool(1)
    retained = [line for line in purge_lines(said) if "did not pull back" in line]
    assert retained, said
    assert "purged 100 mm of A1's filament at the purge position (it did not pull back)" in retained[-1], retained
    assert "pull back purge stopped" not in " ".join(retained), retained


def test_l1_same_base_material_and_same_colour_says_no_colour_change():
    """Code review L1 (§5). Same base material and the same colour (e.g. PLA and PLA Matte, one hex): no "colour
    change: Cyan to Cyan"."""
    from openace.coordinator.purge import _change_words
    from openace.model.loaded import FilamentIdentity
    ident = FilamentIdentity("PLA Matte", "#00CCCC", 210, 60, name="", color_name="Cyan")
    words = _change_words({"material": "PLA", "color": "00CCCC"}, {"material": "PLA Matte", "color": "00CCCC"},
                          ident, None, True)
    assert "colour change" not in words and "same material (PLA)" in words, words


def test_l2_last_filament_unknown_names_the_base_material(rig):
    """Code review L2 (§5 example). The first load of a head with "PLA Matte": "last filament unknown, PLA (Green)"."""
    c = rig["coord"]
    said = console(rig)
    name(c, {0: ("PLA Matte", "#00AA00", "Green", "")})
    assert c.select_tool(0).ok
    lines = purge_lines(said)
    assert lines and "last filament unknown, PLA (Green)" in lines[-1], lines
