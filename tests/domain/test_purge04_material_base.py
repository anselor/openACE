"""PURGE-04: materials compare by base type (first word, split on whitespace and '+') in both purge
comparisons; recorded materials are unchanged."""
import pytest

from openace.coordinator.purge import _same_filament
from openace.domain.purge_rule import material_base, purge_rule


@pytest.mark.parametrize("text,base", [
    ("PLA Matte", "PLA"), ("PLA+", "PLA"), ("PLA Silk", "PLA"), (" pla ", "PLA"), ("PETG HF", "PETG"),
    ("PLA-S", "PLA-S"), ("PLA-CF", "PLA-CF"), ("PA-CF", "PA-CF"),
    ("", None), (None, None), ("Unknown", None), ("  ", None)])
def test_base_type(text, base):
    assert material_base(text) == base


@pytest.mark.parametrize("a,b,same", [
    ("PLA Matte", "PLA", True), ("PLA+", "PLA", True), ("PLA Silk", "PLA", True),
    ("PETG", "PLA", False), ("PLA-S", "PLA", False), ("PLA-CF", "PLA", False),
    ("Unknown", "Unknown", False), ("", "", False)])
def test_same_filament_by_base_type_and_colour(a, b, same):
    assert _same_filament({"material": a, "color": "000000"}, {"material": b, "color": "000000"}) is same
    assert _same_filament({"material": a, "color": "000000"}, {"material": b, "color": "FFFFFF"}) is False


def test_purge_rule_identical_and_material_term_use_the_base_type():
    assert purge_rule({"material": "PLA Matte", "color": "000000"},
                      {"material": "PLA", "color": "000000"})["case"] == "identical"
    assert purge_rule({"material": "PLA+", "color": "000000"},
                      {"material": "PLA Silk", "color": "FFFFFF"})["material_mm3"] == 0
    assert purge_rule({"material": "PLA-CF", "color": "000000"},
                      {"material": "PLA", "color": "000000"})["material_mm3"] == 150


def test_recorded_material_is_unchanged(rig):
    rig["identities"]["ace0:0"] = rig["identities"]["ace0:0"].__class__("PLA Matte", "#000000", 210, 60)
    rig["units"]["ace0"].insert(0, rig["identities"]["ace0:0"])
    assert rig["coord"].select_tool(0).ok
    assert rig["loaded"].last_through("h0")["material"] == "PLA Matte"


def test_in_a_print_pla_matte_finds_orcas_pla_row(rig):
    from openace.model.expectations import ExpectationSet
    coord = rig["coord"]
    rig["identities"]["ace0:0"] = rig["identities"]["ace0:0"].__class__("PLA Matte", "#000000", 210, 60)
    rig["units"]["ace0"].insert(0, rig["identities"]["ace0:0"])
    assert coord.select_tool(0).ok
    coord.config.print_active = lambda: True
    exps = ExpectationSet()
    exps.set_purge_volumes([[0, 400], [300, 0]])
    exps.set_print_filaments([{"material": "PLA", "color": "#000000"}, {"material": "PLA", "color": "#280000"}])
    coord.set_job(None, exps)
    assert coord.select_tool(1).ok
    assert rig["printer"].last_purge_mm3 == 400.0
