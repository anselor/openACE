"""T1 (TIP-01): the recipe document's JSON block is the shipped recipe file, and its stated nets are
what the moves add up to. WM+ mirrors the same JSON and runs its own drift test against its macros."""
import json
import os
import re

import openace
from openace.domain import tip_recipe as tr

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DOC = os.path.join(ROOT, "docs", "reference", "tip-shaping-recipe.md")


def _doc_json():
    text = open(DOC).read()
    blocks = re.findall(r"^```json\n(.*?)^```$", text, re.S | re.M)
    assert len(blocks) == 1, "the recipe document has exactly one JSON block"
    return blocks[0]


def test_document_json_equals_the_shipped_file():
    shipped = os.path.join(os.path.dirname(openace.__file__), "recipes", "tip_shaping.json")
    assert shipped == tr.RECIPE_PATH
    assert json.loads(_doc_json()) == json.load(open(shipped))
    assert _doc_json() == open(shipped).read()            # byte for byte


def test_document_version_header_matches_the_json():
    text = open(DOC).read()
    assert "| Recipe version | **%s** |" % json.loads(_doc_json())["recipe_version"] in text


def test_stated_totals_are_what_the_moves_add_up_to():
    recipe = tr.load_recipe()
    for cls in tr.CLASSES:
        stated = recipe["classes"][cls]
        total = tr.totals(tr.profile_from_class(recipe, cls))
        assert (total.forward_mm, total.reverse_mm, total.net_retract_mm) == (
            stated["forward_mm"], stated["reverse_mm"], stated["net_retract_mm"]), cls


def test_pla_net_is_110():
    assert tr.totals(tr.profile_from_class(tr.load_recipe(), "pla")).net_retract_mm == 110
