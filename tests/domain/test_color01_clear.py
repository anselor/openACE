"""COLOR-01: clear (transparent) filament. Orca's form: alpha byte 00 = clear, flushed as white."""
import pytest

from openace.binding.commands import normalize_color
from openace.domain import purge_rule as pr


# ------------------------------------------------------------------ T1 normalisation


@pytest.mark.parametrize("raw,want", [
    ("ffffff00", "#FFFFFF00"), ("#FFFFFF00", "#FFFFFF00"), ("FF000000", "#FF000000"),
    ("#FFFFFFFF", "#FFFFFF"), ("FFFFFF80", "#FFFFFF"), ("ffffff", "#FFFFFF"), ("", ""),
])
def test_command_colour_keeps_only_a_zero_alpha(raw, want):
    assert normalize_color(raw) == want


@pytest.mark.parametrize("raw", ["FFFFF", "FFFFFFF", "FFFFFF000", "GGGGGG", "clear", "#FFFFFF0"])
def test_command_colour_refuses_anything_else(raw):
    assert normalize_color(raw) is None


@pytest.mark.parametrize("raw,want", [
    ("ffffff00", "FFFFFF00"), ("#FFFFFFFF", "FFFFFF"), ("FFFFFF80", "FFFFFF"), ("FFFFFF", "FFFFFF"),
    ("FFFFF", None), ("FFFFFFF", None), ("FFFFFF000", None), ("GGGGGG00", None), ("", None), (None, None),
])
def test_rule_colour_normalisation(raw, want):
    assert pr.normalise_colour(raw) == want


# ------------------------------------------------------------------ T2 helpers


@pytest.mark.parametrize("raw,status,clear", [
    ("FFFFFF00", "#FFFFFF", True), ("#ff000000", "#FF0000", True), ("#FF0000", "#FF0000", False),
    ("FF0000FF", "#FF0000", False), (None, None, False), ("", None, False), ("nonsense", None, False),
])
def test_status_form_and_clear_flag(raw, status, clear):
    assert pr.status_colour(raw) == status
    assert pr.is_clear(raw) is clear


@pytest.mark.parametrize("raw,want", [
    ("#FFFFFF00", "#FFFFFF"), ("#FFFFFF", "#FFFFFF"), ("", ""), (None, None), ("FF000000", "FF0000"),
])
def test_opaque_part_removes_only_the_clear_byte(raw, want):
    """Status objects never carry 8 digits; an empty or opaque value is shown exactly as before."""
    assert pr.opaque_part(raw) == want


@pytest.mark.parametrize("raw,want", [("#FFFFFF00", "clear"), ("#FF6600", "#FF6600"), ("", "")])
def test_colour_text_names_clear(raw, want):
    assert pr.colour_text(raw) == want


# ------------------------------------------------------------------ T3 the rule


def f(material, color):
    return {"material": material, "color": color}


def test_clear_to_clear_same_material_is_identical():
    assert pr.purge_rule(f("PLA", "FFFFFF00"), f("PLA", "FFFFFF00"))["case"] == "identical"


def test_lower_case_hex_is_still_identical():
    assert pr.purge_rule(f("PLA", "1a1a1a"), f("PLA", "1A1A1A"))["case"] == "identical"
    assert pr.purge_rule(f("PLA", "ffffff00"), f("PLA", "FFFFFF00"))["case"] == "identical"


@pytest.mark.parametrize("old,new", [("FFFFFF", "FFFFFF00"), ("FFFFFF00", "FFFFFF")])
def test_white_and_clear_are_not_the_same_filament(old, new):
    got = pr.purge_rule(f("PLA", old), f("PLA", new))
    assert got["case"] == "formula"
    assert got["colour_mm3"] == 60 and got["purge_mm3"] == 60      # white -> white: the formula floor


def test_black_to_clear_is_black_to_white():
    assert pr.purge_rule(f("PLA", "000000"), f("PLA", "FFFFFF00")) == pr.purge_rule(f("PLA", "000000"),
                                                                                   f("PLA", "FFFFFF"))


def test_a_tinted_clear_flushes_as_white_on_either_side():
    """Orca calc_flush_vol: alpha 0 replaces the RGB with white before the formula."""
    white = pr.purge_rule(f("PLA", "FFFFFF"), f("PLA", "000000"))
    tinted = pr.purge_rule(f("PLA", "FF000000"), f("PLA", "000000"))
    assert (tinted["colour_mm3"], tinted["old_colour_used"]) == (white["colour_mm3"], "FFFFFF")
    into = pr.purge_rule(f("PLA", "000000"), f("PLA", "00FF0000"))
    assert into["new_colour_used"] == "FFFFFF" and into["colour_mm3"] == 560


def test_clear_with_another_material_adds_the_material_term():
    got = pr.purge_rule(f("PETG", "FFFFFF00"), f("PLA", "FFFFFF00"))
    assert got["case"] == "formula" and got["material_mm3"] == 150 and got["purge_mm3"] == 60 + 150


def test_unknown_old_to_clear_is_black_to_white():
    assert pr.purge_rule(None, f("PLA", "FFFFFF00"))["colour_mm3"] == 560


def test_the_hash_is_still_not_wire_format():
    """The v2 vector "old colour unparseable ('#' is not wire format)" keeps its meaning."""
    got = pr.purge_rule(f("PLA", "#FFFFFF"), f("PLA", "FFFFFF"))
    assert got["case"] == "formula" and got["old_colour_used"] == "000000"
