"""PURGE-02: one purge resolver (§B), its temperatures (§C), last_through (§D) and the push (§A, §E)."""
import dataclasses

import pytest

from openace.domain.purge_rule import purge_rule
from openace.model.expectations import ExpectationSet
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad

BLACK = {"material": "PLA", "color": "000000"}           # rig: ace0:0
DARK_RED = {"material": "PLA", "color": "280000"}        # rig: ace0:1


def rule(old, new):
    return purge_rule(old, new)["purge_mm3"]


def in_print(rig, matrix=None, filaments=None, multipliers=None):
    coord = rig["coord"]
    coord.config.print_active = lambda: True
    exps = ExpectationSet()
    if matrix is not None:
        exps.set_purge_volumes(matrix, multipliers)
    if filaments is not None:
        exps.set_print_filaments(filaments)
    coord.set_job(None, exps)
    return exps


def with_caps(rig, head="h0", **changes):
    caps = rig["coord"].printer.capabilities().heads
    caps[head] = dataclasses.replace(caps[head], **changes)


# ------------------------------------------------------------------ §B outside a print


def test_first_load_outside_a_print_uses_the_rule_at_the_default_multiplier(rig):
    assert rig["coord"].select_tool(0).ok
    assert rig["printer"].last_purge_mm3 == rule(None, BLACK) == 210


def test_a_swap_outside_a_print_compares_last_through_with_the_new_filament(rig):
    coord = rig["coord"]
    assert coord.select_tool(0).ok
    assert coord.select_tool(1).ok
    assert rig["printer"].last_purge_mm3 == rule(BLACK, DARK_RED)


def test_last_through_is_kept_through_an_unload(rig):
    coord = rig["coord"]
    assert coord.select_tool(0).ok
    assert coord.unload_head("h0").ok
    assert rig["loaded"].last_through("h0")["color"] == "000000"
    assert coord.select_tool(1).ok
    assert rig["printer"].last_purge_mm3 == rule(BLACK, DARK_RED)


def test_reloading_the_same_filament_purges_the_minimum_prime(rig):
    coord = rig["coord"]
    assert coord.select_tool(0).ok
    assert coord.unload_head("h0").ok
    assert coord.select_tool(0).ok
    assert rig["printer"].last_purge_mm3 == 15


def test_last_through_is_set_by_the_load_commit(rig):
    assert rig["coord"].select_tool(0).ok
    assert rig["loaded"].last_through("h0") == {"material": "PLA", "color": "000000", "additional_colors": [],
                                                "appearance": None, "nozzle_temp": 210}


# ------------------------------------------------------------------ §B in a print


def test_in_a_print_the_flush_table_by_the_heads_filament_times_the_multiplier(rig):
    coord = rig["coord"]
    assert coord.select_tool(0).ok                      # outside: h0 now holds black PLA
    in_print(rig, matrix=[[0, 400], [300, 0]], filaments=[BLACK, DARK_RED], multipliers=[0.5])
    assert coord.select_tool(1).ok
    assert rig["printer"].last_purge_mm3 == 200.0


def test_two_print_filaments_alike_the_largest_entry_counts(rig):
    coord = rig["coord"]
    assert coord.select_tool(0).ok
    in_print(rig, matrix=[[0, 100, 0], [0, 0, 0], [0, 700, 0]], filaments=[BLACK, DARK_RED, dict(BLACK)])
    assert coord.select_tool(1).ok
    assert rig["printer"].last_purge_mm3 == 700.0


def test_a_print_filament_colour_is_normalised_before_matching(rig):
    coord = rig["coord"]
    assert coord.select_tool(0).ok
    in_print(rig, matrix=[[0, 400], [300, 0]],
             filaments=[{"material": "pla", "color": "#000000"}, DARK_RED])
    assert coord.select_tool(1).ok
    assert rig["printer"].last_purge_mm3 == 400.0


@pytest.mark.parametrize("matrix,filaments", [
    ([[0, 400], [300, 0]], [{"material": "PETG", "color": "000000"}, DARK_RED]),   # no match
    (None, [BLACK, DARK_RED]),                                                    # no table
])
def test_in_a_print_without_a_table_entry_openace_computes_with_its_own_multiplier(rig, matrix, filaments):
    """Owner (2026-12-05): the slicer's multiplier belongs to the slicer's table only."""
    coord = rig["coord"]
    assert coord.select_tool(0).ok
    exps = in_print(rig, matrix=matrix, filaments=filaments, multipliers=[2.0])
    if matrix is None:
        exps.set_purge_volumes(None, [2.0])
    coord.config.purge_multiplier = lambda head: 1.5
    assert coord.select_tool(1).ok
    assert rig["printer"].last_purge_mm3 == 1.5 * rule(BLACK, DARK_RED)


def test_in_a_print_the_table_purge_is_not_scaled_by_openaces_multiplier(rig):
    coord = rig["coord"]
    assert coord.select_tool(0).ok
    in_print(rig, matrix=[[0, 400], [300, 0]], filaments=[BLACK, DARK_RED], multipliers=[0.5])
    coord.config.purge_multiplier = lambda head: 3.0
    assert coord.select_tool(1).ok
    assert rig["printer"].last_purge_mm3 == 200.0


def test_outside_a_print_openaces_multiplier_scales_the_rule_then_the_minimum(rig):
    coord = rig["coord"]
    coord.config.purge_multiplier = lambda head: 2.0
    assert coord.select_tool(0).ok
    assert rig["printer"].last_purge_mm3 == 2.0 * rule(None, BLACK)
    coord.config.purge_multiplier = lambda head: 0.1
    assert coord.unload_head("h0").ok and coord.select_tool(0).ok       # identical: 15 x 0.1, floored
    assert rig["printer"].last_purge_mm3 == 15


def test_the_minimum_prime_holds_after_scaling(rig):
    coord = rig["coord"]
    assert coord.select_tool(0).ok
    in_print(rig, matrix=[[0, 10], [10, 0]], filaments=[BLACK, DARK_RED], multipliers=[0.5])
    assert coord.select_tool(1).ok
    assert rig["printer"].last_purge_mm3 == 15


def test_the_multiplier_does_not_outlive_its_job(rig):
    coord = rig["coord"]
    assert coord.select_tool(0).ok
    in_print(rig, matrix=[[0, 400], [300, 0]], filaments=[BLACK, DARK_RED], multipliers=[0.5])
    coord.set_job(None, ExpectationSet())                 # the next job declares nothing
    assert coord.select_tool(1).ok
    assert rig["printer"].last_purge_mm3 == rule(BLACK, DARK_RED)    # rule x 1.0
    coord.clear_job()
    assert coord.expectations.flush_multipliers == []


def test_preflight_and_the_load_use_the_same_volume(rig, monkeypatch):
    coord, printer = rig["coord"], rig["printer"]
    assert coord.select_tool(0).ok
    seen = []
    real = printer.preflight_load
    monkeypatch.setattr(printer, "preflight_load",
                        lambda head, t, mm3, capture_mm=None: (seen.append(mm3), real(head, t, mm3, capture_mm))[1])
    assert coord.select_tool(1).ok
    assert seen and set(seen) == {printer.last_purge_mm3}


# ------------------------------------------------------------------ §C temperatures


def hot_black(rig, temp=250):
    rig["identities"]["ace0:0"] = FilamentIdentity("PETG", "#000000", temp, 80)
    rig["units"]["ace0"].insert(0, rig["identities"]["ace0:0"])


def test_a_hotter_old_filament_purges_at_t_high_then_primes_at_t_new(rig, monkeypatch):
    coord, printer = rig["coord"], rig["printer"]
    hot_black(rig)
    assert coord.select_tool(0).ok
    targets = []
    real = printer.set_temp
    monkeypatch.setattr(printer, "set_temp", lambda h, t, op: (targets.append(float(t)), real(h, t, op))[1])
    assert coord.select_tool(1).ok
    assert printer.last_finish["temp"] == 250.0            # capture, push and whole purge at T_high
    assert printer.last_finish["step_down_c"] == 210.0 and printer.last_finish["prime_mm3"] == 15
    assert 250.0 in targets and targets[-1] == 210.0


def test_no_step_down_when_the_new_filament_is_as_hot(rig):
    coord, printer = rig["coord"], rig["printer"]
    assert coord.select_tool(0).ok
    assert coord.select_tool(1).ok
    assert printer.last_finish["step_down_c"] is None and printer.last_finish["temp"] == 210.0


def test_unknown_old_temperature_uses_t_new(rig):
    coord, printer = rig["coord"], rig["printer"]
    assert coord.select_tool(0).ok
    assert printer.last_finish["temp"] == 210.0 and printer.last_finish["step_down_c"] is None


def test_t_high_is_capped_at_heater_max_less_5(rig):
    coord, printer = rig["coord"], rig["printer"]
    hot_black(rig, temp=300)                                # sim heater max_temp 300
    assert coord.select_tool(0).ok
    assert coord.select_tool(1).ok
    assert printer.last_finish["temp"] == 295.0 and printer.last_finish["step_down_c"] == 210.0


# ------------------------------------------------------------------ §A the push


def test_without_sensor_to_nozzle_the_macro_load_mm_is_used(rig):
    assert rig["coord"].select_tool(0).ok
    assert rig["printer"].last_finish["push_mm"] is None


def test_the_push_is_sensor_to_nozzle_less_the_captured_length(rig):
    with_caps(rig, sensor_to_nozzle_mm=60)
    assert rig["coord"].select_tool(0).ok
    assert rig["printer"].last_finish["push_mm"] == 60 - 23              # rig capture_mm 23


def test_a_push_below_1_mm_falls_back_to_load_mm(rig):
    with_caps(rig, sensor_to_nozzle_mm=23)
    assert rig["coord"].select_tool(0).ok
    assert rig["printer"].last_finish["push_mm"] is None


def test_progress_shows_push_then_purge(rig):
    coord = rig["coord"]
    events = []
    coord.config.progress = lambda event, value: events.append((event, value))
    assert coord.select_tool(0).ok
    steps = [v[0] for e, v in events if e == "step" and isinstance(v, tuple)]
    assert steps[-2:] == ["push", "purge"]


# ------------------------------------------------------------------ §D unattributed occupants


def remembered(rig, head):
    rig["loaded"].commit_load(head, HeadLoad.loaded(rig["default"].get(0), FilamentIdentity("PLA", "#000000", 210),
                                                    Evidence.BOTH))
    rig["loaded"].set(head, HeadLoad.unknown())
    assert rig["loaded"].last_through(head) is not None


def test_an_occupant_settled_from_a_single_route_makes_last_through_unknown(rig):
    remembered(rig, "h2")                                  # h2: hand-fed, sensor reads filament
    assert rig["coord"].settle_single_route_heads()
    assert rig["loaded"].last_through("h2") is None


def test_an_identified_occupant_makes_last_through_unknown(rig, monkeypatch):
    coord = rig["coord"]
    remembered(rig, "h0")
    monkeypatch.setattr(coord, "_p1_route", lambda d, op: {})
    monkeypatch.setattr(coord, "_p1_verdict", lambda results: rig["default"].get(1))
    found, why = coord.identify_occupant("h0")
    assert found, why
    assert rig["loaded"].last_through("h0") is None


def test_a_step_down_that_did_not_finish_commits_the_load_with_a_warning(rig):
    """Review: the push and purge ran, so the load stands; a person is told the cool-down did not finish."""
    coord, printer = rig["coord"], rig["printer"]
    hot_black(rig)
    assert coord.select_tool(0).ok
    said = []
    coord.config.console = said.append
    printer.finish_load_step_down = {"done": False, "target": 210.0, "reason": "cooling failed"}
    out = coord.select_tool(1)
    assert out.ok, out.reason
    assert rig["loaded"].get("h0").destination == rig["default"].get(1)
    assert len([c for c in printer.calls if c[0] == "finish_load"]) == 2        # no retry
    assert any("h0" in line and "210" in line and "cooling failed" in line for line in said)
