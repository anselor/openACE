"""TIP-01 step 5: choosing a tip profile (T5), the unload temperature rules (T6, the arithmetic), and
saved profiles surviving a restart (T11, the model and the state document)."""
import pytest

from openace.binding.state_store import StateStore
from openace.domain import tip_recipe as tr
from openace.model.persistence import FEATURE_LEVEL, from_document, to_document
from openace.model.tip_profiles import TipProfileBook, class_for, material_key, unload_temperature
from openace.model.topology import Head, Topology, Unit


@pytest.fixture
def book():
    return TipProfileBook(tr.load_recipe())


def mine(name="mine", text="10@600,-80@1500", temp=None):
    return tr.Profile(name, tr.parse_moves(text), temp)


# ------------------------------------------------------------------ T5: precedence
def test_slot_override_beats_everything(book):
    book.user["mine"] = mine()
    book.slots["ace0:1"] = "mine"
    book.material_map["PETG"] = "recipe:abs"
    assert book.select("ace0:1", "h0", "PETG", 250).profile.name == "mine"
    assert book.select("ace0:1", "h0", "PETG", 250).why == "slot"


def test_user_material_entry_beats_the_default_map(book):
    book.material_map["PETG"] = "recipe:abs"
    choice = book.select("ace0:0", "h0", "PETG HF", 250)
    assert (choice.profile.name, choice.why) == ("recipe:abs", "material")
    assert book.select("ace0:0", "h0", "PETG HF", 250 if False else 250).profile.name == "recipe:abs"
    del book.material_map["PETG"]
    assert book.select("ace0:0", "h0", "PETG HF", 250).profile.name == "recipe:petg"


def test_class_rules_by_prefix_then_pla(book):
    # PCTG-X is not a map key (the key is the first word, "PCTG-X"), so the prefix rule decides.
    assert book.select("ace0:0", "h0", "PCTG-X", 0).profile.name == "recipe:petg"
    assert book.select("ace0:0", "h0", "PCTG-X", 0).why == "class"
    assert book.select("ace0:0", "h0", "Nylon CF", 0).profile.name == "recipe:pla"


@pytest.mark.parametrize("target,cls", [(230, "soft"), (225, "soft"), (235, "soft"), (255, "abs"),
                                        (260, "abs"), (210, "pla"), (240, "pla"), (0, "pla")])
def test_unknown_material_uses_the_temperature_fallback(book, target, cls):
    assert book.select("ace0:0", "h0", "Unknown", target).profile.name == "recipe:" + cls
    assert book.select("ace0:0", "h0", "", target).profile.name == "recipe:" + cls


def test_hand_fed_head_override(book):
    book.user["mine"] = mine()
    book.heads["h2"] = "mine"
    assert book.select(None, "h2", "PLA", 210).profile.name == "mine"
    assert book.select(None, "h1", "PLA", 210).profile.name == "recipe:pla"


def test_default_material_map_names_every_recipe_material(book):
    default = book.default_material_map()
    assert default["PLA"] == "recipe:pla" and default["PETG"] == "recipe:petg"
    assert default["PET"] == "recipe:petg" and default["WOOD"] == "recipe:abs"
    assert default["TPU"] == "recipe:soft" and default["ASA"] == "recipe:abs"
    assert material_key("PLA Silk") == "PLA"
    assert class_for(book.recipe, "PET", None) == "petg"


# ------------------------------------------------------------------ T6: temperature arithmetic
def test_unload_temperature_rules(book):
    recipe = book.recipe
    pla, abs_ = book.builtins["recipe:pla"], book.builtins["recipe:abs"]
    assert unload_temperature(recipe, pla, "PLA", 300) == 250
    assert unload_temperature(recipe, book.builtins["recipe:petg"], "PETG", 300) == 235
    assert unload_temperature(recipe, abs_, "ABS", 300) == 280
    assert unload_temperature(recipe, pla, "PCTG", 300) == 250              # not in the table
    assert unload_temperature(recipe, abs_, "", 300) == 280                 # ABS shape without material
    assert unload_temperature(recipe, pla, "", 300) == 250
    assert unload_temperature(recipe, book.builtins["recipe:pla"], "PC", 300) == 295   # capped
    assert unload_temperature(recipe, mine(temp=215), "PETG", 300) == 215  # profile TEMP wins


# ------------------------------------------------------------------ T11: persistence
def test_book_state_round_trips_and_drops_what_it_cannot_read(book):
    book.user["mine"] = mine(temp=240)
    book.material_map["PLA"] = "mine"
    book.slots["ace0:2"] = "recipe:abs"
    book.heads["h3"] = "mine"
    book.revision = 7
    state = book.to_state()
    again = TipProfileBook(tr.load_recipe())
    assert again.load_state(state) == []
    assert again.to_state() == state and again.user["mine"].temp_c == 240
    state["profiles"]["BAD NAME"] = {"moves": [[-1, 100]]}
    state["slots"]["ace0:3"] = "gone"
    warnings = TipProfileBook(tr.load_recipe()).load_state(state)
    assert any("BAD NAME" in w for w in warnings) and any("gone" in w for w in warnings)


def test_state_document_carries_tip_profiles(book):
    book.user["mine"] = mine()
    book.slots["ace0:0"] = "mine"
    topology = Topology({"h0": Head("h0", "extruder", None)}, {"ace0": Unit("ace0", "ace2", "usb_serial:X")})
    store = StateStore(topology, 4)
    candidate = store.tip_profiles_candidate(book.to_state())
    doc = to_document(candidate)
    assert doc["features"] == FEATURE_LEVEL == 11         # 7: RB-28 strands, 8: dryer_derated, 9: drying, 10: RB-26, 11: PURGE-02
    assert doc["tip_profiles"]["slots"] == {"ace0:0": "mine"}
    store.apply_tip_profiles(candidate)
    restarted = StateStore(topology, 4)
    assert restarted.load_document(eval(store.to_literal())) == []
    again = TipProfileBook(tr.load_recipe())
    assert again.load_state(restarted.tip_profiles) == []
    assert again.slots == {"ace0:0": "mine"} and "mine" in again.user
    assert from_document({"schema": 1, "tip_profiles": "junk"}).tip_profiles == {}


def test_uses_and_in_use_by(book):
    book.user["mine"] = mine()
    book.material_map["PLA"] = "mine"
    book.slots["ace0:1"] = "mine"
    assert book.uses_of("mine") == [("material", "PLA"), ("slot", "ace0:1")]
    uses = book.in_use_by("recipe:pla")
    assert ("material", "PLA") not in uses and ("material", "PVA") in uses


def test_a_missing_recipe_refuses_with_its_reason():
    book = TipProfileBook(None, "recipe version 'v9' is not one this build knows (v1)")
    with pytest.raises(ValueError, match="v9"):
        book.select("ace0:0", "h0", "PLA", 210)
