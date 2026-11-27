"""Separation batch B (2026-09-21): the Klipper machinery every printer target shares lives in
openace_printer_base.py and names no printer; a target supplies only its own facts through hooks."""
import os
import re

import pytest

from openace.interfaces.printer import PrinterHead, PrinterHeads, missing_printer_methods
from openace.interfaces.types import EventKind
from openace.model.topology import Head, Topology, Unit
from tests.klipper.fake_klippy import FakeFilamentSwitchSensor, make_printer
from tests.klipper.loader import ROOT, load_extra
from tests.klipper.test_zr_ultra_printer import Host

BASE_PATH = os.path.join(ROOT, "klipper", "extras", "openace_printer_base.py")

# A different machine: its own macro names, a selection primitive that names the head by EXTRUDER=,
# no dock switch and no hall, a runout pause that is a plain delayed_gcode of its own name.
CONFIG = """
[save_variables]
filename: {sv}

[gcode_macro SWAP_HEAD]
gcode: RESPOND MSG="swapped"

[gcode_macro GO_PARK]
variable_park_x: 5
variable_park_y: 7
gcode: RESPOND MSG="parked"

[gcode_macro PUSH_IN]
variable_load_mm: 40
gcode: RESPOND MSG="purged"

[gcode_macro CLEAN]
gcode: RESPOND MSG="wiped"

[gcode_macro STEP_IN]
gcode: RESPOND MSG="extruded"

[gcode_macro STEP_OUT]
gcode: RESPOND MSG="retracted"

[gcode_macro RESPOND]
gcode:

[extruder]
min_extrude_temp: 175
max_extrude_only_distance: 1000

[extruder1]
min_extrude_temp: 175
max_extrude_only_distance: 1000
"""


def stub_class(base_module):
    class StubTarget(base_module.KlipperPrinterBase):
        EXTRUDE_MACRO = "STEP_IN"
        RETRACT_MACRO = "STEP_OUT"
        OPENACE_MACROS = ("GO_PARK", "PUSH_IN", "STEP_IN", "STEP_OUT")
        INSTALL_HINT = "install stub.cfg"

        def __init__(self, host, **kw):
            base_module.KlipperPrinterBase.__init__(self, host, **kw)
            self.mounted_heads = set()
            self.cancelled = []

        def _selection_command(self, head):
            return "SWAP_HEAD EXTRUDER=%s" % self._extruder_name(head)

        def _mount_check(self, head):
            if self._read_active_head() != head:
                return False, "stub: %s is not the active extruder" % head
            if head not in self.mounted_heads:
                return False, "stub: latch sensor for %s says loose" % head
            return True, "stub: latch sensor for %s says tight" % head

        def _mount_prerequisite_problems(self, head):
            return [] if head in self.mounted_heads else ["stub: latch sensor for %s not fitted" % head]

        def _cancel_vendor_runout_pause(self, head):
            self.cancelled.append(head)
            return True, ""
    return StubTarget


def build(tmp_path):
    printer, _config = make_printer(CONFIG.format(sv=tmp_path / "vars.cfg"), extruders=("extruder", "extruder1"))
    topology = Topology({"h0": Head("h0", "extruder", "filament_switch_sensor filament0"),
                         "h1": Head("h1", "extruder1", None)},
                        {"ace0": Unit("ace0", "ace2", "usb_serial:SN1")})
    printer.add_object("filament_switch_sensor filament0", FakeFilamentSwitchSensor(False))
    host = Host(printer, topology, {})
    base = load_extra("openace_printer_base")
    heads = PrinterHeads(PrinterHead(h.id, h.extruder, h.extruder_index, h.toolhead_sensor)
                         for h in topology.heads.values())
    target = stub_class(base)(host, macros={"change_tool": "SWAP_HEAD", "park": "GO_PARK", "purge": "PUSH_IN",
                                            "wipe": "CLEAN", "unload_prep": "CLEAN"},
                              capture_mm={"h0": 20}, heads=heads)
    events = []
    target.subscribe(events.append)
    target.start()
    return printer, target, events


def test_the_base_module_names_no_printer():
    source = open(BASE_PATH).read().replace("heat_while_docked", "")   # the token name is kept for config compatibility
    for word in ("ZRU", "zr_ultra", "ZR-Ultra", "custom_hall", "docked", "hall", "_TIP_SHAPE", "2.405",
                 "delayed_pause", "Wondermaker", "box_modify", "NET_RETRACT", "_CHANGE_TOOL", "U1", "Snapmaker"):
        assert word not in source, word


def test_printer_head_view_is_injected_and_does_not_follow_host_store(tmp_path):
    _printer, target, _events = build(tmp_path)
    assert target._heads() == ["h0", "h1"]
    target.host.store = object()
    assert target._heads() == ["h0", "h1"]
    assert target._extruder_name("h0") == "extruder"


def test_the_zr_ultra_printer_is_a_target_on_the_shared_base():
    base = load_extra("openace_printer_base")
    zr = load_extra("openace_printer_zr_ultra")
    assert issubclass(zr.ZrUltraPrinter, zr.KlipperPrinterBase)
    assert zr.KlipperPrinterBase.__name__ == base.KlipperPrinterBase.__name__
    assert zr.ZrUltraPrinter.EXTRUDE_MACRO == "_OPENACE_ZRU_EXTRUDE"
    assert zr.PARK_TOLERANCE_MM == base.PARK_TOLERANCE_MM == 0.5


def test_the_base_loads_from_an_installed_symlink_layout(tmp_path, monkeypatch):
    """The printer's klipper/extras holds symlinks to the repo files; the base is found next to the
    target through that layout, not through a package path."""
    import importlib.util
    import sys
    extras = tmp_path / "extras"
    extras.mkdir()
    for name in ("openace_printer_base", "openace_printer_zr_ultra"):
        os.symlink(os.path.join(ROOT, "klipper", "extras", name + ".py"), str(extras / (name + ".py")))
    monkeypatch.delitem(sys.modules, "openace_printer_base", raising=False)
    spec = importlib.util.spec_from_file_location("zr_installed", str(extras / "openace_printer_zr_ultra.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.KlipperPrinterBase is sys.modules["openace_printer_base"].KlipperPrinterBase
    assert os.path.realpath(sys.modules["openace_printer_base"].__file__) == os.path.realpath(BASE_PATH)


def test_a_stub_target_satisfies_the_contract_and_runs_the_shared_machinery(tmp_path):
    printer, target, events = build(tmp_path)
    assert missing_printer_methods(target) == []
    assert target.preflight() == []
    # selection: the target's own command, then the base's active-head and mount checks
    target.mounted_heads.add("h0")
    assert target.select_head("h0", "op:sel").ok
    assert printer.lookup_object("gcode_macro SWAP_HEAD").calls == [{"EXTRUDER": "extruder"}]
    assert [e.kind for e in events][-1] == EventKind.HEAD_SELECTED
    assert target.snapshot().mounted == {"h0": True, "h1": False}
    assert target.mount_evidence("h1") == "stub: h1 is not the active extruder"
    # park re-reads the mount evidence; the stub's latch decides
    assert target.park("h0", "op:park").ok and printer.lookup_object("gcode_macro GO_PARK").calls
    target.mounted_heads.discard("h0")
    target.park("h0", "op:park2")
    failed = [e for e in events if e.kind == EventKind.ACTION_FAILED]
    assert failed and "latch sensor for h0 says loose" in failed[-1].data["reason"]
    target.mounted_heads.add("h0")
    # load preflight: the base's numbers and the target's prerequisites, no dock/hall wording
    assert target.preflight_load("h0", 210.0, 12.0) == []
    problems = target.preflight_load("h1", 210.0, 12.0)
    assert problems == ["stub: latch sensor for h1 not fitted"]
    assert target.preflight_qualify("h0", 210.0) == []
    target.macros["park"] = "NO_SUCH"
    assert any("NO_SUCH" in p and "install stub.cfg" not in p for p in target.preflight_load("h0", 210.0, 12.0))
    target.macros["park"] = "GO_PARK"
    # finish_load: the openACE purge contract (PURGE=<mm3>) then the wipe
    assert target.finish_load("h0", 42.0, "op:fin").ok
    assert printer.lookup_object("gcode_macro PUSH_IN").calls[0].get("PURGE") == "42.0"
    assert printer.lookup_object("gcode_macro CLEAN").calls
    # extrude/retract through the target's helper names
    assert target.extrude("h0", 5, "op:ext").ok and printer.lookup_object("gcode_macro STEP_IN").calls == [{"MM": "5"}]
    assert target.retract("h0", 7, "op:ret").ok and printer.lookup_object("gcode_macro STEP_OUT").calls == [{"MM": "7"}]
    assert not target.assist_pull("h0", 5, "op:pull").ok          # the stub declares no assist-pull helper
    assert target.at_park("h0")[0] is False                          # position is not at X5 Y7 in the fake
    # sensor quiet/restore: the base disables and restores, the target cancels its own vendor pause
    sensor = printer.lookup_object("filament_switch_sensor filament0")
    assert target.quiet_sensor("h0") == (True, "")
    assert target.cancelled == ["h0"] and sensor.runout_helper.sensor_enabled is False
    assert target.restore_sensor("h0") == (True, "") and sensor.runout_helper.sensor_enabled is True
    assert target.quiet_sensor("h1") == (False, "head h1 has no toolhead_sensor to quiet")
    target.stop()


def test_a_target_without_a_selection_command_cannot_select(tmp_path):
    printer, target, events = build(tmp_path)
    base = load_extra("openace_printer_base")
    bare = type("Bare", (base.KlipperPrinterBase,), {})
    bare_target = bare(target.host, macros=target.macros, heads=target.heads)
    with pytest.raises(NotImplementedError, match="_selection_command"):
        bare_target.select_head("h0", "op")
    assert bare_target.mounted("h0") is False and "no mount evidence" in bare_target.mount_evidence("h0")
    target.stop()
