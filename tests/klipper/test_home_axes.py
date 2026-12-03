"""Owner, 2026-12-01 (Q2): an unhomed park homes through the printer target's own homing call, never a
refusal. The core asks the target (`home_axes`); the ZR-Ultra target calls its homing macro (a target
setting, default `_OPENACE_ZRU_HOME`) ONCE with the axes that need it; that macro runs one stock `G28 X Y`
through the vendor's [homing_override], with the screen software's bottom-Z reference first when it is
installed and not valid. Never inside a print."""
import pytest

from openace.interfaces.types import EventKind
from tests.klipper.macro_harness import MacroError, MacroHarness, default_printer
from tests.klipper.test_zr_ultra_macros import MACROS, refuses
from tests.klipper.test_zr_ultra_printer import build_rig


@pytest.fixture
def rig(tmp_path):
    r = build_rig(tmp_path)
    toolhead = r["printer"].lookup_object("toolhead")
    toolhead.homed_axes = ""
    r["lines"] = lines = []
    gcode = r["printer"].lookup_object("gcode")

    def home(gcmd):
        lines.append(gcmd.get_commandline())
        toolhead.homed_axes = "".join(sorted(set(toolhead.homed_axes) | set(gcmd.get("AXIS").lower())))
    gcode.register_command("_OPENACE_ZRU_HOME", home)
    yield r
    r["adapter"].stop()


def last(r):
    return [e for e in r["events"] if e.kind in (EventKind.ACTION_DONE, EventKind.ACTION_FAILED)][-1]


def test_the_target_homes_both_axes_in_one_call_of_its_homing_macro(rig):
    """TIP-01 review: one call, so the stock homing override's z_rise runs once."""
    assert rig["adapter"].home_axes("h0", ("x", "y"), "op:home").ok
    assert rig["lines"] == ["_OPENACE_ZRU_HOME AXIS=XY"]
    event = last(rig)
    assert event.kind == EventKind.ACTION_DONE and event.data["homed"] == ["x", "y"]


def test_a_homed_axis_is_left_alone_and_nothing_to_home_sends_nothing(rig):
    rig["printer"].lookup_object("toolhead").homed_axes = "x"
    assert rig["adapter"].home_axes("h0", ("x", "y"), "op:home").ok
    assert rig["lines"] == ["_OPENACE_ZRU_HOME AXIS=Y"]
    rig["lines"].clear()
    assert rig["adapter"].home_axes("h0", ("x", "y"), "op:home").ok
    assert rig["lines"] == [] and last(rig).data == {"op": "home", "head": "h0", "homed": []}


def test_never_inside_a_print(rig):
    rig["printer"].lookup_object("print_stats").note_start()
    assert rig["adapter"].home_axes("h0", ("x", "y"), "op:home").ok
    event = last(rig)
    assert event.kind == EventKind.ACTION_FAILED and "will not home mid-print" in event.data["reason"]
    assert rig["lines"] == []


def test_the_homing_command_is_a_target_setting(rig):
    gcode = rig["printer"].lookup_object("gcode")
    toolhead = rig["printer"].lookup_object("toolhead")
    def g28(gcmd):
        rig["lines"].append(gcmd.get_commandline())
        toolhead.homed_axes += "".join(a.lower() for a in "XY" if a in gcmd.get_command_parameters())
    gcode.register_command("G28", g28)
    rig["adapter"].macros["home"] = "G28"                     # a traditional command takes the letter
    assert rig["adapter"].home_axes("h0", ("x", "y"), "op:home").ok
    assert rig["lines"] == ["G28 X Y"]
    rig["adapter"].macros["home"] = "NOT_THERE"
    toolhead.homed_axes = ""
    result = rig["adapter"].home_axes("h0", ("x", "y"), "op:home")
    assert not result.ok and "NOT_THERE" in result.reason


def test_a_homing_that_leaves_an_axis_unhomed_fails_the_park(rig):
    gcode = rig["printer"].lookup_object("gcode")
    gcode.register_command("_OPENACE_ZRU_HOME", None)
    gcode.register_command("_OPENACE_ZRU_HOME", lambda gcmd: rig["lines"].append(gcmd.get_commandline()))
    assert rig["adapter"].home_axes("h0", ("x", "y"), "op:home").ok
    event = last(rig)
    assert event.kind == EventKind.ACTION_FAILED and "did not home X, Y" in event.data["reason"]


def test_the_default_is_the_zr_ultras_own_homing_macro():
    from tests.klipper.loader import load_extra
    adapter = load_extra("openace_adapter_zr_ultra").load_adapter()
    assert adapter.target_defaults().macros["home"] == "_OPENACE_ZRU_HOME"
    assert load_extra("openace_printer_zr_ultra").DEFAULT_MACROS["home"] == "_OPENACE_ZRU_HOME"
    assert "_OPENACE_ZRU_HOME" in MACROS                     # shipped in config/openace-zr_ultra.cfg


# ------------------------------------------------------------------ the shipped macro, rendered
@pytest.fixture
def harness():
    return MacroHarness(MACROS, default_printer())


def homing(h):
    return [l for l in h.lines if l.startswith(("G28", "_OPENACE_PRE_HOME"))]


def test_without_a_pre_home_hook_it_is_one_stock_g28_for_the_axes(harness):
    harness.printer["toolhead"]["homed_axes"] = ""
    harness.run("_OPENACE_ZRU_HOME AXIS=XY")
    assert homing(harness) == ["G28 X Y"]
    harness.lines.clear()
    harness.run("_OPENACE_ZRU_HOME AXIS=Y")
    assert homing(harness) == ["G28 Y"]
    assert "G28" not in harness.lines                          # never a bare G28 (it would change heads)


def with_pre_home(h, body="RESPOND MSG=pre_home_{params.AXIS}"):
    """A screen (or the user) defines the hook in its own config: openACE ships no such macro."""
    h.macros["_OPENACE_PRE_HOME"] = {"gcode": body, "variables": {}}
    h.printer["gcode_macro _OPENACE_PRE_HOME"] = {}
    return h


def test_a_pre_home_hook_runs_once_before_the_g28_with_the_axes(harness):
    with_pre_home(harness)
    harness.run("_OPENACE_ZRU_HOME AXIS=XY")
    assert homing(harness) == ["_OPENACE_PRE_HOME AXIS=XY", "G28 X Y"]
    assert "RESPOND MSG=pre_home_XY" in harness.lines
    harness.lines.clear()
    harness.run("_OPENACE_ZRU_HOME AXIS=X")
    assert homing(harness) == ["_OPENACE_PRE_HOME AXIS=X", "G28 X"]


def test_the_hook_name_is_exact_a_lower_case_section_is_never_called(harness):
    harness.macros["_openace_pre_home"] = {"gcode": "RESPOND MSG=lower", "variables": {}}
    harness.printer["gcode_macro _openace_pre_home"] = {}
    harness.run("_OPENACE_ZRU_HOME AXIS=Y")
    assert homing(harness) == ["G28 Y"]


def test_the_hook_never_runs_inside_a_print(harness):
    with_pre_home(harness)
    harness.printer["print_stats"] = {"state": "printing"}
    refuses(harness, "_OPENACE_ZRU_HOME AXIS=Y", "never home inside a print")
    assert not any(l.startswith("_OPENACE_PRE_HOME") for l in harness.lines)


@pytest.mark.parametrize("line,fragment", [("_OPENACE_ZRU_HOME", "needs AXIS=XY"),
                                           ("_OPENACE_ZRU_HOME AXIS=Z", "needs AXIS=XY"),
                                           ("_OPENACE_ZRU_HOME AXIS=XYZ", "needs AXIS=XY")])
def test_the_macro_homes_only_x_or_y(harness, line, fragment):
    refuses(harness, line, fragment)


def test_the_macro_never_homes_inside_a_print(harness):
    harness.printer["print_stats"] = {"state": "printing"}
    refuses(harness, "_OPENACE_ZRU_HOME AXIS=Y", "never home inside a print")
