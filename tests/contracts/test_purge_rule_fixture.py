"""PURGE-02 §D / PURGE-04: the colour/material rule against its fixture (purge-rule-v2), and the fixture against its generator."""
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


@pytest.mark.parametrize("vector", VECTORS, ids=[v["name"] for v in VECTORS])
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


@pytest.mark.parametrize("raw", ["#ff8000", "ff8000", "#FF8000", " FF8000 "])
def test_colour_normalisation_reaches_the_rule_as_bare_upper_case(raw):
    assert pr.normalise_colour(raw) == "FF8000"


@pytest.mark.parametrize("raw", [None, "", "#", "FF800", "FF80000", "GG8000", "#FF8000F", 0xFF8000, "##FF8000", "#FF8000FFF"])
def test_anything_else_is_unknown(raw):
    assert pr.normalise_colour(raw) is None


def test_status_shows_hash_form():
    assert pr.status_colour("FF8000") == "#FF8000"
    assert pr.status_colour(None) is None


@pytest.mark.parametrize("raw", ["#FF8000FF", "#ff800080", "FF800000"])
def test_orcas_rrggbbaa_drops_the_alpha_byte(raw):
    """Orca writes `filament_colour` as #RRGGBBAA; the alpha byte is not part of the rule."""
    assert pr.normalise_colour(raw) == "FF8000"
