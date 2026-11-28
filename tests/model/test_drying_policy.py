"""Drying policy (owner, 2026-11-27): the lowest-temperature material in the unit sets the ceiling."""
from openace.model.drying import family, policy, resolve


def test_families():
    assert family("Matte PLA") == "PLA" and family("PLA+") == "PLA" and family("PLA-CF") == "PLA"
    assert family("PCTG") == "PETG" and family("petg") == "PETG" and family("PA12") == "PA"
    assert family("") is None and family("Unobtainium") is None


def test_pla_beside_petg_holds_the_unit_at_pla():
    p = policy({"ace0:0": "PETG", "ace0:1": "PLA"}, 15, 65, 1440, feeding=False)
    assert p["limit"] == 45 and p["limited_by"] == "ace0:1" and p["recommended"] == "PLA"
    assert [c["material"] for c in p["choices"]] == ["PLA", "PVA"]
    assert resolve(p, temp=65)[2] == "limit" and resolve(p, material="PETG")[2]
    assert resolve(p) == (45, 45, "")


def test_all_abs_allows_choosing_a_lower_material():
    p = policy({"ace0:0": "ABS", "ace0:1": "ASA"}, 15, 65, 1440, feeding=False)
    assert p["limit"] == 65 and p["limited_by"] is None and p["recommended"] in ("ABS", "ASA")
    assert resolve(p, material="PLA") == (45, 45, "")


def test_a_print_feeding_from_the_unit_lowers_what_is_actually_set():
    p = policy({"ace0:0": "PETG"}, 15, 65, 1440, feeding=True)
    assert p["limit"] == 65 and p["feeding"] is True
    petg = next(c for c in p["choices"] if c["material"] == "PETG")
    assert petg["temp"] == 65 and petg["effective"] == 55
    assert resolve(p, material="PETG") == (65, 55, "")
    assert resolve(p, temp=60) == (60, 55, "") and p["feeding_limit"] == 55
    pla = policy({"ace0:0": "PLA"}, 15, 65, 1440, feeding=True)
    assert resolve(pla) == (45, 40, "")


def test_a_present_slot_with_no_material_is_treated_cautiously():
    p = policy({"ace0:0": "PETG", "ace0:3": None}, 15, 65, 1440, feeding=False)
    assert p["limit"] == 45 and p["limited_by"] == "ace0:3"


def test_an_empty_unit_allows_everything_up_to_its_cap():
    p = policy({}, 15, 65, 1440, feeding=False)
    assert p["limit"] == 65 and p["limited_by"] is None and len(p["choices"]) == 8
