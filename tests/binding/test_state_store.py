import ast
import pytest
from openace.binding.config_model import build_topology, parse_config
from openace.binding.state_store import StateStore
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.persistence import FEATURE_LEVEL, RuntimeState, to_document
from openace.model.topology import Destination


def make_store():
    cfg, heads, units = parse_config({"printer_adapter": "zr_ultra"},
                                     {"h0": {"extruder": "extruder", "toolhead_sensor": "filament_switch_sensor filament0"},
                                      "h1": {"extruder": "extruder1", "toolhead_sensor": "filament_switch_sensor filament1"}},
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
    doc = to_document(RuntimeState(wiring={("ace0", 0): "h0"},
                                   default_map={0: Destination("h0", "ace0", 0)}))
    doc["features"] = FEATURE_LEVEL + 2
    doc["future_root"] = {"meaning": "unknown"}
    warnings = s.load_document(doc)
    assert s.document_status == "ok" and s.topology.head_for_slot("ace0", 0) == "h0"
    assert len(warnings) == 1 and "feature level" in warnings[0]
    assert "future_root" in warnings[0] and "will drop" in warnings[0]
    assert s.take_write_loss_warning() == warnings[0]
    assert s.take_write_loss_warning() is None


def test_stored_wiring_is_compatibility_data_not_authority():
    s = make_store()
    st = RuntimeState(wiring={("ace0", 0): "h1", ("ace0", 3): "h0"},
                      default_map={0: Destination("h0", "ace0", 0)})
    warnings = s.load_document(to_document(st))
    assert s.topology.wiring == {("ace0", 0): "h0"}
    assert s.default_map.get(0) == Destination("h0", "ace0", 0)
    assert any("ignored stored wiring ace0:0 -> h1" in w for w in warnings)
    assert any("no tool declares that route" in w for w in warnings)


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


def test_restart_drops_tools_for_a_head_removed_from_config_without_crashing():
    s = make_store()
    st = RuntimeState(wiring={("ace0", 0): "h9"},
                      default_map={0: Destination("h9", "ace0", 0),
                                   1: Destination("h0", "ace0", 1)},
                      loads={"h9": HeadLoad.loaded(Destination("h9", "ace0", 0),
                                                   FilamentIdentity("PLA"), Evidence.BOTH)})
    warnings = s.load_document(to_document(st))
    assert s.document_status == "ok"
    assert s.default_map.assigned() == {1: Destination("h0", "ace0", 1)}
    assert s.topology.wiring == {("ace0", 1): "h0"}
    assert s.loaded.get("h0").state == "unknown"
    assert any("dropped default map T0" in warning and "unknown head h9" in warning
               for warning in warnings)
    assert any("dropped loaded record for unknown head h9" in warning for warning in warnings)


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
                                     {"h0": {"extruder": "extruder", "toolhead_sensor": "filament_switch_sensor filament0"},
                                      "h1": {"extruder": "extruder1", "toolhead_sensor": "filament_switch_sensor filament1"}},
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


def test_only_a_deliberate_unknown_is_saved_and_it_stays_deliberate():
    """Codex review 2026-09-24: after a restart, a head with no saved entry must mean "never recorded",
    so an unknown nobody declared is not written; one that was declared survives as declared."""
    s = make_store()
    heads = list(s.topology.heads)
    # RB-28 Invariant S: an unknown with no source is never deliberate, so it is never written.
    s.loaded.mark_unknown(heads[0], interrupted=True)
    doc = to_document(s.snapshot())
    assert heads[0] not in doc["loads"] and heads[1] not in doc["loads"]
    # One that names its source (a change cut short) is saved and restored as deliberate.
    d = Destination(heads[0], sorted(s.topology.units)[0], 0)
    s.loaded.mark_in_transit(heads[0], d, None)
    fresh = make_store()
    fresh.load_document(to_document(s.snapshot()))
    assert fresh.loaded.is_held_unknown(heads[0]) and fresh.loaded.get(heads[0]).destination == d


def test_a_session_unknown_does_not_erase_the_saved_load_on_an_unrelated_write():
    """Codex review 2026-09-24: a disconnect makes a head unknown for the SESSION only. A later,
    unrelated write must keep saving the last verified record, or the restart would see the head as
    never recorded and settle it from the sensor."""
    s = make_store()
    head = list(s.topology.heads)[0]
    verified = HeadLoad.loaded(Destination(head, "ace0", 0), FilamentIdentity("PLA"), Evidence.TOOLHEAD_SENSOR)
    s.loaded.set(head, verified)
    s.loaded.mark_unknown(head)                                   # a disconnect: not a statement
    doc = to_document(s.snapshot())                               # an unrelated edit writes the document
    assert doc["loads"][head]["state"] == "loaded"
    assert doc["loads"][head]["destination"] == {"head": head, "unit": "ace0", "slot": 0}
    s.loaded.mark_in_transit(head, Destination(head, "ace0", 0), None)   # a change cut short: saved
    assert to_document(s.snapshot())["loads"][head]["state"] == "unknown"




def test_a_loose_strand_marker_is_saved_and_restored():
    """RB-28 P3: the marker is saved state, so a restart keeps probing that head's loads."""
    s = make_store()
    head = list(s.topology.heads)[0]
    s.loaded.set_strand(Destination(head, "ace0", 1))
    doc = to_document(s.snapshot())
    assert doc["strands"] == {head: {"unit": "ace0", "slot": 1}}
    fresh = make_store()
    fresh.load_document(doc)
    assert fresh.loaded.strand(head) == Destination(head, "ace0", 1)


def test_last_through_is_saved_with_the_store_and_restored():
    """PURGE-02 §D: persisted, and restored after a restart."""
    s = make_store()
    s.loaded.commit_load("h0", HeadLoad.loaded(Destination("h0", "ace0", 0),
                                               FilamentIdentity("PLA", "#ff0000", 210), Evidence.BOTH))
    doc = ast.literal_eval(s.to_literal())
    assert doc["last_through"]["h0"]["color"] == "FF0000"
    fresh = make_store()
    assert fresh.load_document(doc) == []
    assert fresh.loaded.last_through("h0")["material"] == "PLA"
    assert fresh.loaded.last_through("h1") is None
