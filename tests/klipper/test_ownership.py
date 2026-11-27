import pytest
from tests.klipper.fake_klippy import FakeCommandError
from tests.klipper.test_openace_load import CFG, boot
from tests.klipper.tool_helpers import define_tools, heads_of


def test_explicit_false_leaves_stock_tool_commands_alone(tmp_path):
    """`own_tool_commands: false` is the opt-out: stock tool changes and vendor heating stay untouched."""
    cfg = CFG.replace("own_tool_commands: auto\n", "own_tool_commands: false\n")
    printer, obj = boot(tmp_path, cfg)
    gcode = printer.lookup_object("gcode")
    st = obj.get_status(0.0)
    assert st["capabilities"]["owns_tool_commands"] is False and "own_tool_commands: false" in st["ownership_reason"]
    assert "_OPENACE_VENDOR_T0" not in gcode.registered_commands()
    gcode.run("T0")
    assert printer.lookup_object("gcode_macro T0").calls          # the vendor macro still runs
    assert st["heater_routing"] == "unavailable"
    reason = st["heater_routing_reason"]
    assert "vendor M104/M109 untouched" in reason
    assert "keeps the vendor's physical-head meaning" in reason
    assert "logical tool aliases are not temperature-routed" in reason


def test_auto_ownership_wraps_vendor_macros_and_registers_aliases(tmp_path):
    printer, obj = boot(tmp_path)
    gcode = printer.lookup_object("gcode")
    st = obj.get_status(0.0)
    assert st["capabilities"]["owns_tool_commands"] is True and "recognized" in st["ownership_reason"]
    names = gcode.registered_commands()
    assert "_OPENACE_VENDOR_T0" in names and "T7" in names and "T8" not in names
    # 2026-09-24: a tool IS the route; same tools the removed WIRE + MAP_DEFAULT pair made.
    define_tools(gcode, heads_of(obj), {"h0": [("ace0", 0)]})
    with pytest.raises(FakeCommandError, match="h0.*unit ace0 is unbound"):
        gcode.run("T0")
    with pytest.raises(FakeCommandError, match="T5 is unassigned"):
        gcode.run("T5")
    gcode.run("_OPENACE_VENDOR_T0")
    assert printer.lookup_object("gcode_macro T0").calls


def test_auto_declines_with_afc_present(tmp_path):
    printer, obj = boot(tmp_path, objects=[("AFC", object())])
    gcode = printer.lookup_object("gcode")
    assert obj.get_status(0.0)["capabilities"]["owns_tool_commands"] is False
    assert "T7" not in gcode.registered_commands() and "_OPENACE_VENDOR_T0" not in gcode.registered_commands()
    assert "OPENACE_SELECT" in gcode.registered_commands()


def test_forced_false_and_unrecognized(tmp_path):
    cfg = CFG.replace("own_tool_commands: auto", "own_tool_commands: false")
    printer, obj = boot(tmp_path, cfg)
    assert obj.get_status(0.0)["capabilities"]["owns_tool_commands"] is False
    cfg2 = CFG.replace("_CHANGE_TOOL T=0", "G28")
    printer2, obj2 = boot(tmp_path, cfg2)
    st = obj2.get_status(0.0)
    assert st["capabilities"]["owns_tool_commands"] is False and "T0" in st["ownership_reason"]


def test_an_alias_owned_by_another_add_on_refuses_ownership(tmp_path):
    """T5 already belongs to somebody else: openACE must refuse rather than overwrite it."""
    printer, config = None, None
    from tests.klipper.fake_klippy import make_printer
    from tests.klipper.loader import load_extra
    printer, config = make_printer(CFG.format(sv=tmp_path / "vars.cfg"),
                                   extruders=("extruder", "extruder1"))
    gcode = printer.lookup_object("gcode")
    marker = []
    gcode.register_command("T5", lambda g: marker.append("other"))
    mod = load_extra()
    from tests.binding.test_publisher import MemTransport
    t = MemTransport()
    mod.OpenACE._make_transport = lambda self: t
    mod.OpenACE._make_runner = lambda self: (lambda fn: fn())
    obj = mod.load_config(config)
    printer.add_object("openace", obj)
    printer.send_event("klippy:ready")
    st = obj.get_status(0.0)
    assert st["capabilities"]["owns_tool_commands"] is False
    assert st["ownership_conflicts"] == ["T5 (held by other)"] and "T5" in st["ownership_reason"]
    gcode.run("T5")
    assert marker == ["other"]                       # the other add-on's handler is intact
    gcode.run("T0")
    assert printer.lookup_object("gcode_macro T0").calls
