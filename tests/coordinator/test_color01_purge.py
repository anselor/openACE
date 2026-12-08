"""COLOR-01 T4: the purge resolver tells clear from white (rig: h0 <- ace0:0 white, ace0:1 clear)."""
from openace.model.loaded import FilamentIdentity
from tests.coordinator.test_purge02 import in_print

WHITE = FilamentIdentity("PLA", "#FFFFFF", 210, 60)
CLEAR = FilamentIdentity("PLA", "#FFFFFF00", 210, 60)


def white_and_clear(rig):
    rig["identities"]["ace0:0"] = WHITE
    rig["identities"]["ace0:1"] = CLEAR
    said = []
    rig["coord"].config.console = said.append
    return said


def test_white_then_clear_outside_a_print_is_the_white_formula_not_the_minimum_prime(rig):
    said = white_and_clear(rig)
    coord = rig["coord"]
    assert coord.select_tool(0).ok
    assert coord.select_tool(1).ok
    assert rig["printer"].last_purge_mm3 == 60
    assert any("colour formula, clear, same material (PLA)" in s for s in said), said   # RB-35 wording


def test_clear_again_is_the_same_filament(rig):
    white_and_clear(rig)
    coord = rig["coord"]
    assert coord.select_tool(1).ok
    assert rig["loaded"].last_through("h0")["color"] == "FFFFFF00"
    assert coord.unload_head("h0").ok
    assert coord.select_tool(1).ok
    assert rig["printer"].last_purge_mm3 == 15


def test_the_zr_ultra_multiplier_gives_22_8_mm3_white_to_clear(rig):
    white_and_clear(rig)
    coord = rig["coord"]
    coord.config.purge_multiplier = lambda head: 0.38
    assert coord.select_tool(0).ok
    assert coord.select_tool(1).ok
    assert abs(rig["printer"].last_purge_mm3 - 22.8) < 1e-9


def test_in_a_print_white_residue_and_clear_filament_are_not_d1(rig):
    """PURGE-03 D1 (same filament = minimum prime) must not fire for white -> clear."""
    white_and_clear(rig)
    coord = rig["coord"]
    assert coord.select_tool(0).ok                                   # h0 holds white
    in_print(rig, matrix=[[0, 77], [55, 0]],
             filaments=[{"material": "PLA", "color": "#FFFFFF"}, {"material": "PLA", "color": "#FFFFFF00"}])
    assert coord.select_tool(1).ok
    assert rig["printer"].last_purge_mm3 == 77.0


def test_in_a_print_a_clear_header_colour_matches_a_clear_residue(rig):
    """The header's #FFFFFF00 keeps its alpha, so the head's clear residue finds its own table row."""
    white_and_clear(rig)
    coord = rig["coord"]
    assert coord.select_tool(1).ok                                   # h0 holds clear
    in_print(rig, matrix=[[0, 33], [44, 0]],
             filaments=[{"material": "PLA", "color": "#FFFFFF"}, {"material": "PLA", "color": "#FFFFFF00"}])
    assert coord.select_tool(0).ok
    assert rig["printer"].last_purge_mm3 == 44.0
