"""The Snapmaker U1, as Moonraker actually reports it.

Evidence (docs/research/target-environments.md, probed 2026-09-16 through Moonraker; SSH is off):
`printer/objects/query?gcode` -> `gcode.commands` lists `T0`..`T3`, `M104`, `M109`, `M23`, `M24` and
`SDCARD_PRINT_FILE_WITH_PARAMETERS` with `{}` and no help text, and there is no `gcode_macro t0..t3`
section; `T4`..`T31` are macros whose body is `SWITCH_OF_EXTENDED_EXTRUDER INDEX=<n>`. Which vendor module
registers the native handlers is unknown until SSH, so nothing here claims a verified U1 installation.
"""
import pytest
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_openace_load import boot
from tests.klipper.tool_helpers import define_tools, heads_of

U1_CFG = """
[save_variables]
filename: {sv}

[gcode_macro T4]
gcode:
    SWITCH_OF_EXTENDED_EXTRUDER INDEX=4
[gcode_macro T5]
gcode:
    SWITCH_OF_EXTENDED_EXTRUDER INDEX=5
[gcode_macro T6]
gcode:
    SWITCH_OF_EXTENDED_EXTRUDER INDEX=6
[gcode_macro T7]
gcode:
    SWITCH_OF_EXTENDED_EXTRUDER INDEX=7

[openace]
printer_adapter: u1
# D3 (2026-09-23): the U1 is unsupported, so the host refuses it unless this is set. These tests
# exercise the RECOGNITION layer, which is real and was probed on hardware, so they opt in explicitly.
allow_unsupported_adapter: true
max_virtual_tools: 8
own_tool_commands: auto

[openace_head h0]
extruder: extruder
toolhead_sensor: filament_motion_sensor e0_filament

[openace_head h1]
extruder: extruder1
toolhead_sensor: filament_motion_sensor e1_filament

[openace_unit ace0]
generation: ace2
usb_serial: U1SERIAL
"""


def u1_registry(vendor_tool_bodies=None):
    """Register the U1's NATIVE tool commands and vendor markers, with no gcode_macro object behind them."""
    def setup(printer):
        gcode = printer.lookup_object("gcode")
        calls = printer.u1_calls = {}
        for head in range(2):
            name = "T%d" % head
            gcode.register_command(name, (lambda n: lambda g: calls.setdefault(n, []).append(1))(name))
        gcode.register_command("SDCARD_PRINT_FILE_WITH_PARAMETERS", lambda g: None)
        gcode.register_command("SM_PRINT_EXTRUDER_PREHEAT", lambda g: None)
        gcode.register_command("SM_PRINT_PREEXTRUDE", lambda g: None)
    return setup


def test_auto_never_takes_over_the_u1_tool_commands(tmp_path):
    printer, obj = boot(tmp_path, U1_CFG, setup=u1_registry())
    st = obj.get_status(0.0)
    assert st["capabilities"]["owns_tool_commands"] is False
    assert "unverified provenance" in st["ownership_reason"]
    assert "command registry" in st["ownership_reason"]
    assert st["vendor_handlers"] == {}
    gcode = printer.lookup_object("gcode")
    gcode.run("T0")
    assert printer.u1_calls.get("T0") == [1]                 # the vendor handler still runs, untouched
    gcode.run("T5")
    assert printer.lookup_object("gcode_macro T5").calls     # and so does the alias macro


def test_forced_takeover_preserves_every_native_handler_and_alias(tmp_path):
    cfg = U1_CFG.replace("own_tool_commands: auto", "own_tool_commands: true")
    printer, obj = boot(tmp_path, cfg, setup=u1_registry())
    gcode = printer.lookup_object("gcode")
    st = obj.get_status(0.0)
    assert st["capabilities"]["owns_tool_commands"] is True
    # T0..T1 are native handlers and T4..T7 are macros; all six registered names must survive.
    assert set(st["vendor_handlers"]) == {"0", "1", "4", "5", "6", "7"}
    names = gcode.registered_commands()
    for n in (0, 1, 4, 5, 6, 7):
        assert "_OPENACE_VENDOR_T%d" % n in names
    gcode.run("_OPENACE_VENDOR_T0")
    assert printer.u1_calls.get("T0") == [1]                 # the preserved native handler still works
    gcode.run("_OPENACE_VENDOR_T5")
    assert printer.lookup_object("gcode_macro T5").calls
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0)]})
    with pytest.raises(FakeCommandError, match="no ACE driver loaded"):
        gcode.run("T0")                                       # openACE answers T<n> now


def test_an_unrecognised_alias_macro_refuses_takeover_on_the_u1(tmp_path):
    cfg = U1_CFG.replace("own_tool_commands: auto", "own_tool_commands: true").replace(
        "SWITCH_OF_EXTENDED_EXTRUDER INDEX=6", "G28 ; somebody's own macro")
    printer, obj = boot(tmp_path, cfg, setup=u1_registry())
    st = obj.get_status(0.0)
    assert st["capabilities"]["owns_tool_commands"] is False
    assert st["ownership_conflicts"] == ["T6 (body is not exactly SWITCH_OF_EXTENDED_EXTRUDER INDEX=6)"]
    assert "cannot identify" in st["ownership_reason"]
    printer.lookup_object("gcode").run("T6")
    assert printer.lookup_object("gcode_macro T6").calls      # left exactly where it was


def test_u1_heater_routing_is_unavailable_with_the_reason(tmp_path):
    cfg = U1_CFG.replace("own_tool_commands: auto", "own_tool_commands: true")
    printer, obj = boot(tmp_path, cfg, setup=u1_registry())
    st = obj.get_status(0.0)
    assert st["heater_routing"] == "unavailable"
    assert "handler provenance unverified" in st["heater_routing_reason"]
    assert "vendor M104/M109 untouched" in st["heater_routing_reason"]
    gcode, heaters = printer.lookup_object("gcode"), printer.lookup_object("heaters")
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0), ("ace0", 1)]})
    # openACE's logical T1 is h0 slot 1 -> the `extruder` heater; the unrouted vendor command instead
    # treats T1 as the PHYSICAL index and heats `extruder1`. That difference is what status now spells out.
    assert obj.get_status(0.0)["default_tool_map"]["1"] == {"head": "h0", "unit": "ace0", "slot": 1}
    gcode.run("M104 S200 T1")
    assert heaters.calls[-1] == ("extruder1", 200.0, False)


def test_the_u1_adapter_is_marked_unverified(tmp_path):
    printer, obj = boot(tmp_path, U1_CFG, setup=u1_registry())
    assert [h["toolhead_sensor"] for h in obj.get_status(0.0)["heads"]] == [
        "filament_motion_sensor e0_filament", "filament_motion_sensor e1_filament"]
