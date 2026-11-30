"""Automatic unload shapes the tip only; coordinated clearing belongs to the coordinator."""
import pytest
from openace.interfaces.types import EventKind
from tests.klipper.test_hw_fixes_2 import make  # noqa: F401
from tests.klipper.test_zr_ultra_printer import kinds
from tests.klipper.test_zr_ultra_macros import MACROS
from tests.klipper.macro_harness import MacroHarness, default_printer


def qualify(r, *classes):
    pass                                  # no tokens: every recipe class is usable (operator 2026-09-22)


def test_unload_prep_needs_no_token_and_unknown_material_covers_every_class(make):
    r = make()
    assert not r["adapter"].preflight_auto_unload("h0", "PLA+")
    assert not r["adapter"].preflight_auto_unload("h0", "Unknown")
    recipe, problems = r["adapter"].auto_unload_recipe("h0", "Unknown")
    assert not problems and set(recipe["classes"]) == {"pla", "abs", "soft", "petg"}


@pytest.mark.parametrize("material,cls,net,target", [("PLA", "pla", 110, 250), ("PETG", "petg", 27, 235)])
def test_rendered_full_vendor_tip_only_preserves_target_and_no_long_clear(make, material, cls, net, target):
    r = make()
    qualify(r, cls)
    h = MacroHarness(MACROS, default_printer())
    vendor = r["printer"].lookup_object("gcode_macro _TIP_SHAPE_RETRACT")
    prep = r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_UNLOAD_PREP")
    gcode = r["printer"].lookup_object("gcode")
    def run(gcmd):
        h.run("_OPENACE_ZRU_UNLOAD_PREP MATERIAL=" + material)
        vendor.variables["result"] = h.printer["gcode_macro _TIP_SHAPE_RETRACT"]["result"]
        gcode.run("M109 S%d T7" % target)
    prep.on_call = run
    old_handlers = {n: gcode._handlers[n] for n in ("M104", "M109")}
    assert r["adapter"].unload_prep("h0", material, "op").ok
    done = kinds(r["events"], EventKind.ACTION_DONE)[-1].data
    assert done["class"] == cls and done["net"] == net
    assert done["remainder"] == 133 - net and done["target"] == target
    assert sum(h.e_moves()) == -net
    assert any(line.startswith("M109 ") for line in h.lines)
    assert not any("_UNLOAD_CLEAR" in line for line in h.lines)
    assert not r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_UNLOAD_CLEAR").calls
    assert {n: gcode._handlers[n] for n in old_handlers} == old_handlers


def test_unexpected_vendor_class_fails_after_barrier_without_clear(make):
    r = make()
    qualify(r, "pla", "petg")
    vendor = r["printer"].lookup_object("gcode_macro _TIP_SHAPE_RETRACT")
    vendor.on_call = lambda gcmd: vendor.variables.update(result="petg")
    assert r["adapter"].unload_prep("h0", "PLA", "op").ok
    assert kinds(r["events"], EventKind.ACTION_FAILED)
    assert not kinds(r["events"], EventKind.ACTION_DONE)
    assert not r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_UNLOAD_CLEAR").calls


def test_all_class_remainders_validated_before_shaping(make):
    r = make(capture_mm={"h0": 1, "h1": 1})
    qualify(r, "pla")
    r["printer"].lookup_object("gcode_macro _OPENACE_ZRU_PURGE").variables["load_mm"] = 20
    assert r["adapter"].preflight_auto_unload("h0", "PLA")
    assert not r["adapter"].unload_prep("h0", "PLA", "op").ok
    assert r["printer"].lookup_object("gcode_move").log == []


@pytest.mark.parametrize("material", ["PLA+", "PETG", "PCTG", "PET", "ABS+", "ASA", "HIPS", "WOOD", "TPU95", "TPE", "PA", "Unknown"])
def test_preflight_class_set_contains_pinned_vendor_material_result(make, material):
    r = make()
    h = MacroHarness(MACROS, default_printer())
    h.run("_OPENACE_ZRU_UNLOAD_PREP MATERIAL=" + material)
    selected = h.printer["gcode_macro _TIP_SHAPE_RETRACT"]["result"]
    assert selected in r["adapter"]._tip_classes(material)
