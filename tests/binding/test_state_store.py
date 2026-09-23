import ast
import pytest
from openace.binding.config_model import build_topology, parse_config
from openace.binding.state_store import StateStore
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.persistence import FEATURE_LEVEL, RuntimeState, to_document
from openace.model.topology import Destination


def make_store():
    cfg, heads, units = parse_config({"printer_adapter": "zr_ultra"},
                                     {"h0": {"extruder": "extruder", "feed": "ace"},
                                      "h1": {"extruder": "extruder1", "feed": "direct"}},
                                     {"ace0": {"generation": "ace2", "usb_serial": "X"}})
    return StateStore(build_topology(heads, units), cfg.max_virtual_tools)


def test_fresh_store_is_empty_and_literal_roundtrips():
    s = make_store()
    assert s.default_map.assigned() == {} and s.config_revision == 0
    doc = ast.literal_eval(s.to_literal())
    assert doc["schema"] == 1 and doc["features"] == FEATURE_LEVEL
    assert doc["wiring"] == [] and doc["units"] == []


def test_newer_feature_document_loads_known_state_and_warns_again_before_first_write():
    s = make_store()
    doc = to_document(RuntimeState(wiring={("ace0", 0): "h0"}))
    doc["features"] = FEATURE_LEVEL + 2
    doc["future_root"] = {"meaning": "unknown"}
    warnings = s.load_document(doc)
    assert s.document_status == "ok" and s.topology.head_for_slot("ace0", 0) == "h0"
    assert len(warnings) == 1 and "feature level" in warnings[0]
    assert "future_root" in warnings[0] and "will drop" in warnings[0]
    assert s.take_write_loss_warning() == warnings[0]
    assert s.take_write_loss_warning() is None


def test_load_document_rewires_demotes_and_restores_unit_names():
    s = make_store()
    st = RuntimeState(wiring={("ace0", 0): "h0"}, default_map={0: Destination("h0", "ace0", 0)},
                      identities={"ace0:0": FilamentIdentity("PLA", "#FF0000", 210, 60)},
                      loads={"h0": HeadLoad.loaded(Destination("h0", "ace0", 0), FilamentIdentity("PLA"), Evidence.BOTH)},
                      layout="head_major", unit_names={"ace0": "Left ACE"})
    warnings = s.load_document(to_document(st))
    assert warnings == []
    assert s.topology.head_for_slot("ace0", 0) == "h0"
    assert s.default_map.get(0) == Destination("h0", "ace0", 0)
    assert s.loaded.get("h0").evidence is Evidence.PERSISTED
    assert s.unit_names == {"ace0": "Left ACE"} and s.document_status == "ok"


def test_load_document_drops_unknown_units_with_warning():
    s = make_store()
    st = RuntimeState(wiring={("ace9", 1): "h0"}, default_map={}, identities={}, loads={},
                      layout="head_major", unit_names={"ace9": "Ghost"})
    warnings = s.load_document(to_document(st))
    assert any("ace9" in w for w in warnings) and s.topology.wiring == {} and s.unit_names == {}


def test_unreadable_document_is_reported_not_guessed():
    s = make_store()
    warnings = s.load_document({"schema": 1, "wiring": "garbage"})
    assert warnings and "unreadable" in warnings[0]
    assert s.document_status == "corrupt" and s.loaded.get("h0").state == "unknown"


def test_a_genuinely_absent_key_is_empty_not_corrupt():
    """`None` is the one value `sv.allVariables.get(STATE_KEY)` returns when the key is truly absent (a
    fresh install, nothing saved yet)."""
    s = make_store()
    assert s.load_document(None) == [] and s.document_status == "empty"


@pytest.mark.parametrize("malformed", [[], False, 0, "", "x"])
def test_a_present_but_falsy_or_malformed_value_is_corrupt_not_empty(malformed):
    """A PRESENT value that is not the document openACE wrote -- however falsy -- must be reported
    "corrupt", exactly like any other malformed document, never silently treated as "nothing saved yet".
    Before this, `if not doc:` made every one of these compare equal to a genuinely absent key."""
    s = make_store()
    warnings = s.load_document(malformed)
    assert s.document_status == "corrupt"
    assert warnings and "unreadable" in warnings[0]
    assert repr(malformed) in warnings[0]                  # the evidence is kept in the reason


def make_store_with_max(max_virtual_tools):
    cfg, heads, units = parse_config({"printer_adapter": "zr_ultra", "max_virtual_tools": max_virtual_tools},
                                     {"h0": {"extruder": "extruder", "feed": "ace"},
                                      "h1": {"extruder": "extruder1", "feed": "direct"}},
                                     {"ace0": {"generation": "ace2", "usb_serial": "X"}})
    return StateStore(build_topology(heads, units), cfg.max_virtual_tools)


def test_a_persisted_assignment_above_max_virtual_tools_is_not_partially_restored():
    """T7 was assigned when max_virtual_tools was 8; reloading with max_virtual_tools=4 must not raise
    (the old behaviour: DefaultToolMap.assign's `_check_tool` let a bare MapError escape load_document) and
    must not restore anything else from the document either -- an assignment nothing in the current
    configuration can hold is reason to distrust the whole document."""
    s = make_store_with_max(4)
    st = RuntimeState(wiring={("ace0", 0): "h0", ("ace0", 1): "h0"},
                      default_map={0: Destination("h0", "ace0", 0), 7: Destination("h0", "ace0", 1)},
                      identities={"ace0:0": FilamentIdentity("PLA", "#FF0000", 210, 60)}, loads={},
                      layout="head_major", unit_names={"ace0": "Left ACE"})
    warnings = s.load_document(to_document(st))
    assert s.document_status == "incompatible"
    assert warnings and "T7" in warnings[0] and "max_virtual_tools=4" in warnings[0]
    assert "max_virtual_tools" in warnings[0] and "OPENACE_RESET_STATE FORCE=1" in warnings[0]
    # nothing from the document was restored, not even the parts that WOULD have fit
    assert s.default_map.assigned() == {} and s.topology.wiring == {} and s.identities == {}
    assert s.unit_names == {}
