"""PURGE-02 §D: the filament last through each head's nozzle (`last_through`)."""
import json

from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad, LoadedRegistry, last_through_status
from openace.model.persistence import FEATURE_LEVEL, RuntimeState, from_document, to_document
from openace.model.topology import Destination

D = Destination("h0", "ace0", 1)
PLA_RED = FilamentIdentity(material="PLA", color="#ff0000", nozzle_temp=210)


def test_set_at_a_verified_load_commit_with_normalised_colour():
    reg = LoadedRegistry(["h0"])
    reg.commit_load("h0", HeadLoad.loaded(D, PLA_RED, Evidence.BOTH))
    assert reg.last_through("h0") == {"material": "PLA", "color": "FF0000", "additional_colors": [],
                                      "appearance": None, "nozzle_temp": 210}


def test_kept_through_unload():
    reg = LoadedRegistry(["h0"])
    reg.commit_load("h0", HeadLoad.loaded(D, PLA_RED, Evidence.BOTH))
    reg.set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    reg.mark_unknown("h0", interrupted=True)
    assert reg.last_through("h0")["material"] == "PLA"


def test_persisted_in_the_same_save_as_the_commit():
    reg = LoadedRegistry(["h0"])
    seen = []
    reg.on_change = lambda head, load, interrupted: seen.append(reg.last_through(head)) or True
    reg.commit_load("h0", HeadLoad.loaded(D, PLA_RED, Evidence.BOTH))
    assert seen and seen[0]["color"] == "FF0000"


def test_unknown_after_a_failed_save():
    reg = LoadedRegistry(["h0"])
    reg.commit_load("h0", HeadLoad.loaded(D, PLA_RED, Evidence.BOTH))
    reg.on_change = lambda head, load, interrupted: False
    assert reg.commit_load("h0", HeadLoad.loaded(D, FilamentIdentity(material="PETG", color="00FF00"),
                                                 Evidence.BOTH)) is False
    assert reg.last_through("h0") is None


def test_unknown_after_an_unattributed_occupant():
    reg = LoadedRegistry(["h0"])
    reg.commit_load("h0", HeadLoad.loaded(D, PLA_RED, Evidence.BOTH))
    reg.forget_last_through("h0")
    assert reg.last_through("h0") is None


def test_a_bad_colour_is_unknown_but_the_record_is_kept():
    reg = LoadedRegistry(["h0"])
    reg.commit_load("h0", HeadLoad.loaded(D, FilamentIdentity(material="PLA", color="red"), Evidence.BOTH))
    assert reg.last_through("h0")["color"] is None


def test_status_is_json_with_hash_colour_and_known_flag():
    reg = LoadedRegistry(["h0"])
    assert last_through_status(reg.last_through("h0")) == {
        "material": None, "color": None, "transparent": None, "additional_colors": None, "appearance": None,
        "nozzle_temp": None, "known": False}
    reg.commit_load("h0", HeadLoad.loaded(D, PLA_RED, Evidence.BOTH))
    status = last_through_status(reg.last_through("h0"))
    assert status == {"material": "PLA", "color": "#FF0000", "transparent": False, "additional_colors": [],
                      "appearance": None, "nozzle_temp": 210, "known": True}
    json.dumps(status, allow_nan=False)


def test_round_trips_through_the_saved_document():
    record = {"material": "PLA", "color": "FF0000", "additional_colors": [], "appearance": None,
              "nozzle_temp": 210}
    doc = to_document(RuntimeState(last_through={"h0": record}))
    assert doc["features"] == FEATURE_LEVEL and FEATURE_LEVEL >= 11
    assert doc["last_through"] == {"h0": record}
    assert from_document(json.loads(json.dumps(doc))).last_through == {"h0": record}


def test_a_malformed_saved_record_is_dropped_not_corrupt():
    doc = to_document(RuntimeState())
    doc["last_through"] = {"h0": "garbage", "h1": {"material": 3, "color": "XYZ", "nozzle_temp": "hot"}}
    state = from_document(doc)
    assert "h0" not in state.last_through
    assert state.last_through["h1"] == {"material": None, "color": None, "additional_colors": [],
                                        "appearance": None, "nozzle_temp": None}


def test_forgetting_is_saved_by_itself_even_when_the_load_record_does_not_change():
    """Review: a reseat that sets the same load record saves nothing, so the forget must save itself."""
    reg = LoadedRegistry(["h0"])
    load = HeadLoad.loaded(D, PLA_RED, Evidence.BOTH)
    reg.commit_load("h0", load)
    saved = []
    reg.on_change = lambda head, l, interrupted: saved.append(reg.last_through_records()) or True
    reg.forget_last_through("h0")
    reg.set("h0", load)                               # unchanged: no save of its own
    assert saved == [{}]
    reg.forget_last_through("h0")                      # nothing to forget: no save
    assert saved == [{}]
