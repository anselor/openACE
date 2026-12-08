"""PURGE-02 §D / PURGE-04 / COLOR-01: the colour/material rule against its fixtures (purge-rule-v2, kept as
history, and purge-rule-v3, schema v4 with clear filament), and each fixture against its generator."""
import json
import os
import subprocess
import sys

import pytest

from openace.domain import purge_rule as pr

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HERE = os.path.join(ROOT, "docs", "contracts", "purge-rule-v2")
FIXTURE = os.path.join(HERE, "vectors.json")
VECTORS = json.load(open(FIXTURE))["vectors"]
HERE3 = os.path.join(ROOT, "docs", "contracts", "purge-rule-v3")
FIXTURE3 = os.path.join(HERE3, "vectors.json")
DOC3 = json.load(open(FIXTURE3))
VECTORS3 = DOC3["vectors"]


@pytest.mark.parametrize("vector", VECTORS + VECTORS3,
                         ids=["v2:" + v["name"] for v in VECTORS] + ["v3:" + v["name"] for v in VECTORS3])
def test_rule_matches_every_vector(vector):
    got = pr.purge_rule(vector["old"], vector["new"])
    expect = vector["expect"]
    assert got["case"] == expect["case"]
    assert (got["colour_mm3"], got["material_mm3"], got["purge_mm3"]) == (
        expect["colour_mm3"], expect["material_mm3"], expect["purge_mm3"])
    if expect["case"] == "formula":
        assert (got["old_colour_used"], got["new_colour_used"]) == (
            expect["old_colour_used"], expect["new_colour_used"])


def test_generator_reproduces_the_fixture_byte_for_byte(tmp_path):
    out = tmp_path / "vectors.json"
    subprocess.run([sys.executable, os.path.join(HERE, "generate_vectors.py"), str(out)],
                   check=True, stdout=subprocess.DEVNULL)
    assert out.read_bytes() == open(FIXTURE, "rb").read()


def test_v3_generator_reproduces_its_fixture_byte_for_byte(tmp_path):
    out = tmp_path / "vectors.json"
    subprocess.run([sys.executable, os.path.join(HERE3, "generate_vectors.py"), str(out)],
                   check=True, stdout=subprocess.DEVNULL)
    assert out.read_bytes() == open(FIXTURE3, "rb").read()


def test_v3_is_schema_v4_and_keeps_every_v2_vector():
    """COLOR-01 T11: purge-rule-v3 carries schema openace.purge-rule.v4, every v2 vector unchanged, plus
    the clear vectors."""
    assert DOC3["schema"] == "openace.purge-rule.v4"
    assert VECTORS3[:len(VECTORS)] == VECTORS
    added = VECTORS3[len(VECTORS):]
    assert added and all("clear" in v["name"] for v in added)
    assert "RRGGBB00" in DOC3["rule"]["colour_format"]
    assert "Alpha 0 = white is ported" in DOC3["rule"]["not_ported"]

@pytest.mark.parametrize("raw", ["#ff8000", "ff8000", "#FF8000", " FF8000 "])
def test_colour_normalisation_reaches_the_rule_as_bare_upper_case(raw):
    assert pr.normalise_colour(raw) == "FF8000"


@pytest.mark.parametrize("raw", [None, "", "#", "FF800", "FF80000", "GG8000", "#FF8000F", 0xFF8000, "##FF8000", "#FF8000FFF"])
def test_anything_else_is_unknown(raw):
    assert pr.normalise_colour(raw) is None


def test_status_shows_hash_form():
    assert pr.status_colour("FF8000") == "#FF8000"
    assert pr.status_colour(None) is None


@pytest.mark.parametrize("raw", ["#FF8000FF", "#ff800080", "FF8000FE", "ff800001"])
def test_orcas_rrggbbaa_drops_any_alpha_but_zero(raw):
    """Orca writes `filament_colour` as #RRGGBBAA; only alpha 0 (transparent) means anything to Orca."""
    assert pr.normalise_colour(raw) == "FF8000"


@pytest.mark.parametrize("raw", ["#FF800000", "ff800000", " #ff800000 "])
def test_alpha_zero_is_clear_and_kept(raw):
    """COLOR-01: Orca's alpha 0 is clear (transparent) filament; the canonical form keeps it."""
    assert pr.normalise_colour(raw) == "FF800000"
