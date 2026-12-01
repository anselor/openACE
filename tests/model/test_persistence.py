import json
import pytest
from openace.model.topology import Destination
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.persistence import (FEATURE_LEVEL, SCHEMA_VERSION, PersistenceError, RuntimeState,
                                       document_feature_level, from_document, to_document,
                                       unrecognized_document_paths)


def sample_state():
    return RuntimeState(
        wiring={("ace0", 0): "h0", ("ace0", 1): "h0"},
        default_map={0: Destination("h0", "ace0", 0), 1: Destination("h0", "ace0", 1), 2: Destination("h2")},
        identities={"ace0:0": FilamentIdentity("PLA", "#FF0000", 210, 60, spool_id=7),
                    "h2": FilamentIdentity("ABS", "#000000", 250, 100)},
        loads={"h0": HeadLoad.loaded(Destination("h0", "ace0", 0), FilamentIdentity("PLA"), Evidence.BOTH),
               "h2": HeadLoad.unknown()},
        layout="head_major",
    )


def test_round_trip_is_json_safe_and_lossless():
    doc = to_document(sample_state())
    text = json.dumps(doc)               # must be plain JSON
    back = from_document(json.loads(text))
    assert back.wiring == sample_state().wiring
    assert back.default_map == sample_state().default_map
    assert back.identities["ace0:0"].spool_id == 7
    assert back.loads["h0"].destination == Destination("h0", "ace0", 0)
    assert back.loads["h0"].evidence is Evidence.BOTH
    assert back.layout == "head_major"
    assert doc["schema"] == SCHEMA_VERSION and doc["features"] == FEATURE_LEVEL


def test_unreadable_document_raises():
    with pytest.raises(PersistenceError):
        from_document({"schema": SCHEMA_VERSION, "wiring": "not-a-list"})


def test_newer_schema_is_refused():
    with pytest.raises(PersistenceError, match="newer"):
        from_document({"schema": SCHEMA_VERSION + 1})


@pytest.mark.parametrize("name,value", [
    ("schema", True), ("schema", 1.0), ("schema", -1), ("schema", float("inf")),
    ("features", False), ("features", 1.5), ("features", -1), ("features", float("nan")),
])
def test_versions_are_strict_non_negative_integers(name, value):
    with pytest.raises(PersistenceError, match=name):
        from_document({"schema": SCHEMA_VERSION, name: value})


def test_missing_feature_counter_is_the_pre_counter_baseline():
    assert document_feature_level({"schema": SCHEMA_VERSION}) == 0
    assert from_document({"schema": SCHEMA_VERSION}).wiring == {}


def test_unknown_paths_are_named_without_calling_dynamic_map_keys_unknown():
    doc = to_document(sample_state())
    doc["future_root"] = 1
    doc["default_map"]["0"]["future_destination"] = 2
    doc["identities"]["ace0:0"]["future_identity"] = 3
    doc["loads"]["h0"]["identity"]["future_loaded_identity"] = 4
    assert unrecognized_document_paths(doc) == (
        "default_map.0.future_destination", "future_root", "identities.ace0:0.future_identity",
        "loads.h0.identity.future_loaded_identity")


def test_empty_document_yields_empty_state():
    s = from_document({"schema": SCHEMA_VERSION})
    assert s.wiring == {} and s.default_map == {} and s.loads == {} and s.layout == "head_major"


def test_unit_identities_round_trip_through_the_document():
    """Fix round 1 (review I4): the observed per-unit identity record (phase-3 R9) has to survive a
    restart, so it has to survive the JSON round trip, and nothing pinned that before."""
    state = sample_state()
    state.unit_identities = {"ace0": {"location": "p1", "adapter": "AAA", "device": "uid:000000010000"}}
    doc = to_document(state)
    assert doc["unit_identities"] == state.unit_identities
    back = from_document(json.loads(json.dumps(doc)))
    assert back.unit_identities == state.unit_identities


def test_unit_identities_tolerates_malformed_entries():
    """A record that is not a dict is dropped rather than raising (these run on a reactor callback's
    reply path in the caller), and an unrecognised key inside a record is dropped, never carried."""
    doc = {"schema": SCHEMA_VERSION,
          "unit_identities": {"ace0": "not-a-dict",
                              "ace1": {"location": "p2", "extra": "ignored"}}}
    back = from_document(doc)
    assert "ace0" not in back.unit_identities
    assert back.unit_identities["ace1"] == {"location": "p2", "adapter": None, "device": None}


def test_a_level_5_document_still_loads_with_the_later_fields_empty():
    """Session build (2026-12-01): levels 6 (tip_profiles), 7 (strands) and 8 (dryer_derated) are each
    optional on read, so a document written before any of them loads with those fields empty."""
    from openace.model.persistence import from_document
    doc = {"schema": SCHEMA_VERSION, "features": 5, "layout": "head_major", "wiring": [["ace0", 0, "h0"]],
           "default_map": {"0": {"head": "h0", "unit": "ace0", "slot": 0}}, "identities": {}, "loads": {},
           "units": [], "unit_identities": {}, "registrations": {}, "source_settings": {},
           "unit_letters": {}, "slot_distances": {}, "parked": {}}
    state = from_document(doc)
    assert state.wiring == {("ace0", 0): "h0"}
    assert state.tip_profiles == {} and state.strands == {} and state.dryer_derated == {}
    for level, field_name in ((6, "tip_profiles"), (7, "strands"), (8, "dryer_derated")):
        again = from_document(dict(doc, features=level))
        assert getattr(again, field_name) == {}
