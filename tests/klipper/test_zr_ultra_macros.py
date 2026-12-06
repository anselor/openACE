"""The ZR-Ultra template's macros, RENDERED and dispatched (fix round 4).

`config/openace-zr_ultra.cfg` is rendered through jinja2 with Klipper's delimiters and context rules
(tests/klipper/macro_harness.py), together with the vendor's `_TIP_SHAPE_MOVES` captured verbatim on
2026-09-18 (tests/klipper/fixtures/zr_ultra_vendor_macros.cfg). What is asserted is what comes OUT:
the order of the state bracket, the E distances the extruder is commanded (commanded, not proven to
have moved filament), that every validation failure raises before any move line, and that the
adapter's net-retraction table equals the sum of the E moves the vendor body emits per class -- so the
table is pinned to the vendor's moves, not to its comments (the PETG branch's says -67; it moves -27).
"""
import os

import pytest
import jinja2

from tests.klipper.loader import ROOT, load_extra
from tests.klipper.macro_harness import MacroError, MacroHarness, default_printer, load_macros

TEMPLATE = os.path.join(ROOT, "config", "openace-zr_ultra.cfg")
VENDOR = os.path.join(ROOT, "tests", "klipper", "fixtures", "zr_ultra_vendor_macros.cfg")
MACROS = load_macros(TEMPLATE, VENDOR)


@pytest.fixture
def harness():
    return MacroHarness(MACROS, default_printer())


def caller_state(h):
    """A print's non-default modal state: absolute E, 50% speed, 200% flow."""
    h.script("M82\nM220 S50\nM221 S200")
    h.lines.clear()
    return h.state()


def bracket(name, *inner):
    return ["SAVE_GCODE_STATE NAME=_openace_%s" % name, "M220 S100", "M221 S100", "M83", "G92 E0"] + \
        list(inner) + ["M400", "RESTORE_GCODE_STATE NAME=_openace_%s" % name]


def refuses(h, line, fragment):
    h.lines.clear()
    h.moves.clear()
    with pytest.raises(MacroError) as excinfo:
        h.run(line)
    assert fragment in str(excinfo.value), str(excinfo.value)
    assert h.moves == [], "a refusal emitted motion: %s" % h.moves
    assert h.lines == [line]                       # nothing after the call line was dispatched
    return str(excinfo.value)


# ================================================================== _OPENACE_ZRU_EXTRUDE


def test_extrude_runs_the_bracket_and_commands_exactly_mm_then_restores_the_callers_state(harness):
    before = caller_state(harness)
    harness.run("_OPENACE_ZRU_EXTRUDE MM=5")
    assert harness.lines == ["_OPENACE_ZRU_EXTRUDE MM=5"] + bracket("extrude", "G1 E5.0 F390")
    assert harness.e_moves() == [5.0]
    move = harness.moves[0]
    assert move["absolute_extrude"] is False and move["speed_factor"] == 1.0 and move["extrude_factor"] == 1.0
    assert harness.state() == before == {"absolute_coordinates": True, "absolute_extrude": True,
                                         "speed_factor": 0.5, "extrude_factor": 2.0}


@pytest.mark.parametrize("mm", ["0", "11", "-3", "nan", "inf", "abc", ""])
def test_extrude_refuses_an_mm_outside_1_to_10_before_any_move(harness, mm):
    refuses(harness, "_OPENACE_ZRU_EXTRUDE MM=%s" % mm, "not a finite number in 1..10")


def test_extrude_refuses_a_missing_mm_and_a_cold_hotend(harness):
    refuses(harness, "_OPENACE_ZRU_EXTRUDE", "not a finite number in 1..10")
    harness.printer["extruder"]["temperature"] = 174.9
    refuses(harness, "_OPENACE_ZRU_EXTRUDE MM=5", "below min_extrude_temp 175")


def test_extrude_reads_the_limits_of_the_active_extruder(harness):
    harness.printer = default_printer(extruder="extruder2", temperature=200.0, min_extrude_temp=205)
    harness.printer["toolhead"]["homed_axes"] = "xyz"
    refuses(harness, "_OPENACE_ZRU_EXTRUDE MM=5", "extruder2 is at 200 C, below min_extrude_temp 205")


# ================================================================== _OPENACE_ZRU_RETRACT (qualification cleanup)


def test_retract_runs_the_bracket_and_commands_exactly_minus_mm_then_restores_the_callers_state(harness):
    before = caller_state(harness)
    harness.run("_OPENACE_ZRU_RETRACT MM=8")
    assert harness.lines == ["_OPENACE_ZRU_RETRACT MM=8"] + bracket("retract", "G1 E-8.0 F390")
    assert harness.e_moves() == [-8.0]
    move = harness.moves[0]
    assert move["absolute_extrude"] is False and move["speed_factor"] == 1.0 and move["extrude_factor"] == 1.0
    assert harness.state() == before == {"absolute_coordinates": True, "absolute_extrude": True,
                                         "speed_factor": 0.5, "extrude_factor": 2.0}


def test_retract_mirrors_extrude_up_to_its_own_bound(harness):
    harness.run("_OPENACE_ZRU_RETRACT MM=40")
    assert harness.e_moves() == [-40.0]
    harness.moves.clear()
    harness.lines.clear()
    harness.run("_OPENACE_ZRU_EXTRUDE MM=10")
    assert harness.e_moves() == [10.0]


@pytest.mark.parametrize("mm", ["0", "41", "-3", "nan", "inf", "abc", ""])
def test_retract_refuses_an_mm_outside_1_to_40_before_any_move(harness, mm):
    refuses(harness, "_OPENACE_ZRU_RETRACT MM=%s" % mm, "not a finite number in 1..40")


def test_retract_refuses_a_missing_mm_and_a_cold_hotend(harness):
    refuses(harness, "_OPENACE_ZRU_RETRACT", "not a finite number in 1..40")
    harness.printer["extruder"]["temperature"] = 174.9
    refuses(harness, "_OPENACE_ZRU_RETRACT MM=5", "below min_extrude_temp 175")


# ================================================================== _OPENACE_ZRU_PURGE


def test_purge_commands_load_mm_then_the_purge_volume_in_mm_inside_the_bracket(harness):
    before = caller_state(harness)
    harness.run("_OPENACE_ZRU_PURGE PURGE=48.1")                     # 48.1 mm^3 / 2.405 = 20.00 mm
    assert harness.lines == ["_OPENACE_ZRU_PURGE PURGE=48.1",
        "SET_GCODE_VARIABLE MACRO=_OPENACE_ZRU_PURGE VARIABLE=openace_extruded_mm VALUE=0"] + \
        bracket("purge", "G1 E100.0 F400",
                "SET_GCODE_VARIABLE MACRO=_OPENACE_ZRU_PURGE VARIABLE=openace_push_mm VALUE=100.0",
                "SET_GCODE_VARIABLE MACRO=_OPENACE_ZRU_PURGE VARIABLE=openace_extruded_mm VALUE=100.0",
                "G1 E20.00 F300",
                "SET_GCODE_VARIABLE MACRO=_OPENACE_ZRU_PURGE VARIABLE=openace_extruded_mm VALUE=120.0000")
    assert harness.e_moves() == [100.0, 20.0]
    assert harness.macros["_OPENACE_ZRU_PURGE"]["variables"]["openace_extruded_mm"] == 120.0
    assert all(m["absolute_extrude"] is False and m["extrude_factor"] == 1.0 for m in harness.moves)
    assert harness.state() == before


def test_a_first_load_purges_nothing_but_still_pushes_load_mm(harness):
    harness.run("_OPENACE_ZRU_PURGE PURGE=0")
    assert harness.e_moves() == [100.0]
    assert not any("F300" in line for line in harness.lines)
    assert harness.macros["_OPENACE_ZRU_PURGE"]["variables"]["openace_extruded_mm"] == 100


@pytest.mark.parametrize("purge,fragment", [("-1", "not a finite, non-negative volume"),
                                            ("nan", "not a finite, non-negative volume"),
                                            ("abc", "not a finite, non-negative volume"),
                                            ("inf", "exceeds max_extrude_only_distance"),
                                            ("2200", "exceeds max_extrude_only_distance")])   # 100 + 914.8
def test_purge_refuses_bad_or_oversized_volumes_before_any_move(harness, purge, fragment):
    refuses(harness, "_OPENACE_ZRU_PURGE PURGE=%s" % purge, fragment)


def test_purge_refuses_a_cold_hotend_and_a_missing_purge(harness):
    refuses(harness, "_OPENACE_ZRU_PURGE", "not a finite, non-negative volume")
    harness.printer["extruder"]["temperature"] = 100.0
    refuses(harness, "_OPENACE_ZRU_PURGE PURGE=0", "below min_extrude_temp 175")


def test_purge_declares_push_support_rev_2():
    """PURGE-02 §A: openACE calls PUSH/PURGE separately only on a macro that declares this."""
    variables = MACROS["_OPENACE_ZRU_PURGE"]["variables"]
    assert "openace_push_mm" in variables and variables["openace_rev"] == 2


def test_push_alone_moves_only_the_push(harness):
    harness.run("_OPENACE_ZRU_PURGE PUSH=37.00 PURGE=0")
    assert harness.e_moves() == [37.0]
    assert harness.macros["_OPENACE_ZRU_PURGE"]["variables"]["openace_extruded_mm"] == 37.0


def test_purge_with_push_0_moves_only_the_purge(harness):
    harness.run("_OPENACE_ZRU_PURGE PUSH=0 PURGE=48.1")
    assert harness.e_moves() == [20.0]
    assert harness.macros["_OPENACE_ZRU_PURGE"]["variables"]["openace_extruded_mm"] == 20.0


@pytest.mark.parametrize("push", ["-1", "x", "nan"])
def test_a_bad_push_is_refused_before_any_move(harness, push):
    refuses(harness, "_OPENACE_ZRU_PURGE PUSH=%s PURGE=0" % push, "is not a finite, non-negative length")


def test_the_envelope_is_push_plus_purge(harness):
    harness.run("_OPENACE_ZRU_PURGE PUSH=0 PURGE=2404")                # 999.6 mm: within the limit
    refuses(harness, "_OPENACE_ZRU_PURGE PUSH=1 PURGE=2404", "PUSH 1.0 + purge 999.6 mm exceeds")


# ================================================================== _OPENACE_ZRU_PARK


@pytest.mark.parametrize("hook", [False, True])
def test_park_never_homes_and_refuses_while_unhomed(harness, hook):
    """Owner, 2026-12-01: the printer target homes (through the printer's own homing) before it parks;
    the park macro itself never homes, with or without a screen's pre-home hook, and never moves
    unhomed."""
    harness.printer["toolhead"]["homed_axes"] = "x"
    if hook:
        harness.macros["_OPENACE_PRE_HOME"] = {"gcode": "RESPOND MSG=pre", "variables": {}}
        harness.printer["gcode_macro _OPENACE_PRE_HOME"] = {}
    refuses(harness, "_OPENACE_ZRU_PARK", "x and y are not homed")
    assert not any(line.startswith(("G28", "_OPENACE_PRE_HOME")) for line in harness.lines)


def test_park_needs_only_x_and_y_homed(harness):
    """Operator, 2026-09-20: filament operations must not require a Z home."""
    harness.printer["toolhead"]["homed_axes"] = "xy"
    harness.run("_OPENACE_ZRU_PARK")
    assert not any(line.startswith("G28") for line in harness.lines)


def test_park_declares_the_target_it_moves_to_as_variables(harness):
    """The park target is a contract of the park macro (C1 reads it back): the rendered move is the
    declared variables, not a literal that could drift away from them."""
    # REL-02: every shipped macro also declares its body revision, `openace_rev`.
    assert MACROS["_OPENACE_ZRU_PARK"]["variables"] == {"park_x": -13, "park_y": 285, "lane_y": 260,
                                                        "openace_rev": 1}
    harness.run("_OPENACE_ZRU_PARK")
    assert harness.moves[-1] == dict(X=-13.0, Y=285.0, F=15000.0, absolute_coordinates=True,
                                     absolute_extrude=True, speed_factor=1.0, extrude_factor=1.0)


def test_park_moves_to_the_purge_position_in_absolute_coordinates_and_restores_modal_state(harness):
    harness.script("G91")
    harness.lines.clear()
    harness.run("_OPENACE_ZRU_PARK")
    assert harness.lines == ["_OPENACE_ZRU_PARK", "SAVE_GCODE_STATE NAME=_openace_park", "G90",
                             "G0 X-13 F15000", "G0 X-13 Y285 F15000", "M400",
                             "RESTORE_GCODE_STATE NAME=_openace_park"]
    # The default spot is behind the lane: sideways in front of it, then straight back.
    assert [m.get("Y") for m in harness.moves] == [None, 285.0]
    assert all(m["absolute_coordinates"] and m["X"] == -13.0 for m in harness.moves)
    assert harness.state()["absolute_coordinates"] is False     # RESTORE without MOVE: modal only


# ================================================================== the vendor's _TIP_SHAPE_MOVES


def vendor_net(cls):
    h = MacroHarness(MACROS, default_printer())
    h.run("_TIP_SHAPE_MOVES CLASS=%s" % cls)
    return -sum(h.e_moves()), h


@pytest.mark.parametrize("cls", ["pla", "abs", "soft", "petg"])
def test_the_shared_recipe_moves_equal_the_vendors_rendered_e_moves(cls):
    """TIP-01: openACE runs its own tip shaping from the shared recipe; the captured vendor body is the
    other implementation of the same recipe. Same moves, same feed rates, same order, same net."""
    from openace.domain import tip_recipe as tr
    net, h = vendor_net(cls)
    profile = tr.profile_from_class(tr.load_recipe(), cls)
    assert [(m["E"], m["F"]) for m in h.moves] == [(m.e, m.f) for m in tr.moves_of(profile)]
    assert tr.totals(profile).net_retract_mm == net


def test_the_vendor_petg_branch_cycles_its_cooling_speed_list_and_stamps():
    net, h = vendor_net("petg")
    assert net == 27
    cooling = [(m["E"], m["F"]) for m in h.moves[3:9]]
    assert cooling == [(10.0, 300.0), (-10.0, 300.0), (10.0, 240.0), (-10.0, 240.0),
                       (10.0, 150.0), (-10.0, 150.0)]
    assert [(m["E"], m["F"]) for m in h.moves[9:]] == [(35.0, 1590.0), (-35.0, 3600.0), (-27.0, 1500.0)]
    assert h.lines[1:3] == ["M83", "G92 E0"] and h.lines[-1] == "M400"


def test_the_vendor_default_branch_is_pla_and_an_unknown_class_falls_into_it():
    assert vendor_net("pla")[0] == 110
    assert vendor_net("nylon")[0] == 110                         # the vendor's `{% else %}`
    assert vendor_net("PETG")[0] == 27                           # `|lower`


# ================================================================== class and temperature: openACE vs vendor


@pytest.mark.parametrize("material", ["PLA", "PLA+", "PETG", "PET", "PET-CF", "PCTG", "ABS", "ASA", "HIPS",
                                      "WOOD", "TPU", "TPE", "PC", "PA"])
def test_openace_chooses_the_vendors_class_and_unload_temperature(harness, material):
    """The recipe's selection and temperature rules (sections 3 and 4), as openACE applies them, agree
    with the captured vendor body for every material it names."""
    from openace.domain import tip_recipe as tr
    from openace.model.tip_profiles import TipProfileBook, unload_temperature
    harness.run('_TIP_SHAPE_RETRACT MATERIAL="%s"' % material)
    cls = harness.macros["_TIP_SHAPE_RETRACT"]["variables"]["result"]
    waits = [line for line in harness.lines if line.startswith("M109 ")]
    book = TipProfileBook(tr.load_recipe())
    profile = book.select("ace0:0", "h0", material, 0).profile
    assert profile.name == "recipe:" + cls
    max_temp = float(harness.printer["configfile"]["settings"]["extruder"].get("max_temp", 300))
    assert waits == ["M109 S%g T0" % unload_temperature(book.recipe, profile, material, max_temp)]


# Verbatim section from 3a00d12:config/openace-zr_ultra.cfg. No git/network needed by tests.
PRE_FIX_UNLOAD_PREP = r"""[gcode_macro _OPENACE_ZRU_UNLOAD_PREP]
description: openACE: use the operator's full material detection, unload temperatures and tip shaping.
gcode:
    {% set material = params.MATERIAL|default('')|string|trim %}
    {% if not material or "'" in material or '"' in material or '#' in material or '*' in material or ';' in material or '\\' in material %}
        { action_raise_error("openACE: unload MATERIAL is missing or cannot be quoted safely") }
    {% endif %}
    {% set extruder = printer.toolhead.extruder %}
    {% set min_temp = printer.configfile.settings[extruder].min_extrude_temp|default(170)|float %}
    {% if printer[extruder].temperature < min_temp %}
        { action_raise_error("openACE: unload below min_extrude_temp %g" % min_temp) }
    {% endif %}
    SAVE_GCODE_STATE NAME=_openace_unload_prep
    M220 S100
    M221 S100
    M83
    G92 E0
    _TIP_SHAPE_RETRACT MATERIAL="{material}"
    M400
    RESTORE_GCODE_STATE NAME=_openace_unload_prep
"""


def test_pre_fix_unload_template_fails_at_jinja_compile_after_config_read(tmp_path):
    path = tmp_path / "pre-fix.cfg"
    path.write_text(PRE_FIX_UNLOAD_PREP)
    macros = load_macros(path)
    h = MacroHarness(macros, default_printer())
    # Klipper compiles templates at startup, before any macro command can run.
    with pytest.raises(jinja2.TemplateSyntaxError):
        h.env.from_string(macros["_OPENACE_ZRU_UNLOAD_PREP"]["gcode"])
    assert h.moves == []


@pytest.mark.parametrize("line,expected", [
    ("G1 E5#comment", "G1 E5"),
    ("G1 E5 #comment", "G1 E5"),
    ("G1 E5 ;comment", "G1 E5"),
    ("G1 E5;not-an-inline-comment", "G1 E5;not-an-inline-comment"),
    ("{% set x = '#' %}", "{% set x = '"),
    ("{% set x = ';' %}", "{% set x = ';' %}"),
    ("{% set x = ' ;' %}", "{% set x = '"),
    ("{# Jinja comment #}", "{"),
    ("G1 E5\t;comment", "G1 E5"),
    ("; entire comment", ""),
])
def test_config_comments_match_klipper_before_template_compilation(tmp_path, line, expected):
    path = tmp_path / "comment.cfg"
    path.write_text("[gcode_macro TEST]\ngcode:\n    " + line + "\n")
    assert load_macros(path)["TEST"]["gcode"].strip() == expected


def test_jinja_comment_is_not_safe_inside_config_macro_body(tmp_path):
    path = tmp_path / "jinja-comment.cfg"
    path.write_text("[gcode_macro TEST]\ngcode:\n    {# editor note #}\n    {% set x = 1 %}\n    M400\n")
    macros = load_macros(path)
    h = MacroHarness(macros, default_printer())
    with pytest.raises(jinja2.TemplateSyntaxError):
        h.env.from_string(macros["TEST"]["gcode"])


def test_every_shipped_and_captured_macro_compiles_after_config_preprocessing(harness):
    for macro in harness.macros.values():
        harness.env.from_string(macro["gcode"])


def test_park_never_homes_inside_a_print(harness):
    """Codex, 2026-09-27: an XY home would move the print's reference. The macro never homes; the
    target refuses to home inside a print (tests/klipper/test_tip_independence.py)."""
    harness.printer["toolhead"]["homed_axes"] = ""
    harness.printer["print_stats"] = {"state": "printing"}
    refuses(harness, "_OPENACE_ZRU_PARK", "x and y are not homed")
