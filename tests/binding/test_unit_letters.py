"""Unit letters: given at registration, saved with the state, stable from then on (owner, 2026-11-28)."""
import ast
import json

from openace.binding.commands import Editor
from openace.binding.state_store import StateStore
from openace.binding.ui_status import FEATURES, build_ui, user_text
from openace.binding.unit_settings import UnitSettingsEditor
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.persistence import from_document, to_document
from openace.model.topology import Destination, Head, Topology

HEADS = {"h0": Head("h0", "extruder"), "h1": Head("h1", "extruder1")}


def fresh(doc=None, load=True):
    store = StateStore(Topology(dict(HEADS), {}), 32, registration_overrides={}, source_overrides={})
    if load:
        assert store.load_document(doc) == []
    return store


def rig():
    store = fresh()
    writes = []
    save = lambda literal, revision: writes.append(ast.literal_eval(literal))
    units = UnitSettingsEditor(store, save, lambda: False, lambda uid: "", lambda previous, current: None)
    editor = Editor(store, lambda: [], lambda: False, persist=save)
    return store, units, editor, writes


def test_letters_are_given_at_registration_and_stay_put():
    store, units, _editor, writes = rig()
    out = units.add("ace0", {"usb_serial": "S0"})
    assert out.ok and out.message == "ACE A registered (ace0)"
    out = units.add("ace1", {"usb_serial": "S1"})
    assert out.ok and out.message == "ACE B registered (ace1)"
    assert store.unit_letters == {"ace0": "A", "ace1": "B"}
    assert writes[-1]["unit_letters"] == {"ace0": "A", "ace1": "B"}       # saved in the same write
    out = units.remove("ace0")
    assert out.ok and out.message == "ACE A removed (ace0)"
    assert store.unit_letters == {"ace1": "B"}                            # B stays B
    assert writes[-1]["unit_letters"] == {"ace1": "B"}
    out = units.add("ace2", {"usb_serial": "S2"})
    assert out.message == "ACE A registered (ace2)"                       # the freed letter is taken
    assert store.unit_letters == {"ace1": "B", "ace2": "A"}


def test_letters_survive_a_save_and_load_round_trip_a_rename_and_other_edits():
    store, units, editor, writes = rig()
    units.add("ace0", {"usb_serial": "S0"})
    units.add("ace1", {"usb_serial": "S1"})
    units.remove("ace0")
    out = editor.rename_unit("ace1", "Garage")
    assert out.ok and out.message == "ACE B named 'Garage'"
    assert editor.assign_slots(store.config_revision, [{"unit": "ace1", "slot": 1, "head": "h1"}]).message == "B2 -> h1"
    assert editor.assign_slots(store.config_revision, [{"unit": "ace1", "slot": 1, "head": None}]).message == "B2 unassigned"
    assert writes[-1]["unit_letters"] == {"ace1": "B"}                    # every kind of write carries them
    restored = fresh(writes[-1])
    assert restored.unit_letters == {"ace1": "B"} and restored.unit_names == {"ace1": "Garage"}
    assert from_document(to_document(restored.snapshot())).unit_letters == {"ace1": "B"}
    assert fresh(ast.literal_eval(restored.to_literal())).unit_letters == {"ace1": "B"}


def legacy_document():
    """What every install has saved today: registrations, no letters."""
    return {"schema": 1, "features": 3, "layout": "head_major", "wiring": [], "default_map": {},
            "identities": {}, "loads": {}, "units": [{"id": "ace1", "name": "Garage"}],
            "registrations": {"ace1": {"usb_serial": "S1"}, "ace0": {"usb_serial": "S0"}}}


def test_saved_state_without_letters_gets_them_in_sorted_id_order_and_keeps_them():
    store = fresh(legacy_document())
    assert store.unit_letters == {"ace0": "A", "ace1": "B"}
    assert store.document_status == "ok"
    writes = []
    units = UnitSettingsEditor(store, lambda literal, revision: writes.append(ast.literal_eval(literal)),
                               lambda: False, lambda uid: "", lambda previous, current: None)
    assert units.remove("ace0").ok
    assert store.unit_letters == {"ace1": "B"} and writes[-1]["unit_letters"] == {"ace1": "B"}
    assert fresh(writes[-1]).unit_letters == {"ace1": "B"}                # not re-lettered to A on restart


def test_a_malformed_saved_letter_never_makes_the_document_unreadable():
    doc = dict(legacy_document(), unit_letters={"ace0": "b", "ace1": 7, "gone": "C"})
    store = fresh(doc)
    assert store.document_status == "ok" and store.unit_letters == {"ace0": "A", "ace1": "B"}
    store = fresh(dict(legacy_document(), unit_letters="nonsense"))
    assert store.document_status == "ok" and store.unit_letters == {"ace0": "A", "ace1": "B"}


def test_config_declared_units_have_letters_too():
    from openace.binding.config_model import build_topology, parse_config
    cfg, heads, units = parse_config({"printer_adapter": "zr_ultra"}, {"h0": {"extruder": "extruder", "toolhead_sensor": "filament_switch_sensor filament0"}},
                                     {"ace1": {"generation": "ace2", "usb_serial": "Y"},
                                      "ace0": {"generation": "ace2", "usb_serial": "X"}})
    store = StateStore(build_topology(heads, units), cfg.max_virtual_tools)
    assert store.unit_letters == {"ace0": "A", "ace1": "B"}
    assert store.load_document(None) == [] and store.unit_letters == {"ace0": "A", "ace1": "B"}
    return store, cfg


def two_units():
    store = fresh(dict(legacy_document(), unit_letters={"ace0": "B", "ace1": "A"},
                       default_map={"1": {"head": "h1", "unit": "ace0", "slot": 1}},
                       wiring=[["ace0", 1, "h1"]]))
    assert store.unit_letters == {"ace0": "B", "ace1": "A"}               # saved letters win over id order
    return store


def ui(store, **over):
    args = dict(session="1", config_revision=1, store=store, operation=None, job_active=False, paused=None,
                connected={"ace0": True, "ace1": True}, presence={}, sensors={}, identities={})
    args.update(over)
    return build_ui(**args)


def test_the_screen_status_publishes_the_labels():
    store = two_units()
    store.loaded.set("h1", HeadLoad.loaded(Destination("h1", "ace0", 1), FilamentIdentity("PLA"), Evidence.BOTH))
    store.loaded.set("h0", HeadLoad.loaded(Destination("h0"), FilamentIdentity("PLA"), Evidence.TOOLHEAD_SENSOR))
    doc = ui(store)
    json.dumps(doc)
    assert "labels" in FEATURES and "labels" in doc["features"]
    by_id = {u["id"]: u for u in doc["units"]}
    assert by_id["ace0"]["label"] == "B" and by_id["ace1"]["label"] == "A"
    assert by_id["ace1"]["name"] == "Garage"                              # the name is beside the letter
    assert [s["label"] for s in by_id["ace0"]["slots"]] == ["B1", "B2", "B3", "B4"]
    heads = {h["id"]: h for h in doc["heads"]}
    assert heads["h1"]["source"] == "ace0:1" and heads["h1"]["source_label"] == "B2"
    assert heads["h0"]["source"] == "external:h0" and heads["h0"]["source_label"] is None
    store.loaded.set("h0", HeadLoad.empty(Evidence.TOOLHEAD_SENSOR))
    assert {h["id"]: h for h in ui(store)["heads"]}["h0"]["source_label"] is None


def test_attention_texts_name_units_and_slots_by_label():
    store = two_units()
    down = ui(store, connected={"ace0": False, "ace1": True})["attention"]
    assert down["message"] == "ACE B is not connected"
    both = ui(store, connected={})["attention"]
    assert both["message"] == "ACE B, ACE A are not connected"
    paused = {"tool": 1, "stage": "unload", "head": "h1", "unit_lost": "ace0", "reason": "ace0:1: connection lost"}
    lost = ui(store, job_active=True, paused=paused, connected={"ace0": False, "ace1": True})["attention"]
    assert lost["message"] == ("ACE B is disconnected. Check its USB cable and its power, then press Resume "
                               "once it is plugged back in.")
    assert lost["detail"] == "B2: connection lost" and lost["resume"] is False
    back = ui(store, job_active=True, paused=paused)["attention"]
    assert back["message"] == "ACE B reconnected. Press Resume to continue." and back["resume"] is True
    feed = ui(store, job_active=True, paused={"tool": 1, "stage": "feed", "head": "h1",
                                               "reason": "ace0:1 met resistance"})["attention"]
    assert feed["message"].startswith("Slot B2 is not feeding.") and feed["detail"] == "B2 met resistance"
    far = ui(store, job_active=True, paused={"tool": 1, "stage": "feed", "head": "h1",
                                              "reason": "selecting T1 failed at feed: the filament stopped about 1530 mm "
                                                        "from the unit; ace0:1 met resistance"})["attention"]
    # Owner, 2026-11-29: it reached the head, so "push the filament into the slot" was wrong; and no
    # tool numbers or console wording on the screen.
    assert far["message"] == ("B2 could not be loaded into Head 2: it stopped about 1530 mm out. Check B2's "
                              "tube and spool, then press Resume.")
    assert "T1" not in far["message"] and "openace" not in far["message"]
    for text in (down, both, lost, back, feed, far):
        assert "ace0" not in text["message"] and "ace0" not in text["detail"]


def test_user_text_uses_labels_when_given_the_letters():
    letters, units, heads = {"ace0": "A"}, ["ace0"], ["h0", "h1"]
    t = lambda text: user_text(text, units, heads, letters)
    assert t("load of h1<-ace0:1 failed") == "load of Head 2 from A2 failed"
    assert t("slot ace0:1 is empty") == "A2 is empty"
    assert t("unit ace0 has an unresolved stop on slots [1]; run OPENACE_RECOVER") == \
        "ACE A has an unresolved stop on slot 2; run OPENACE_RECOVER"
    assert t("run OPENACE_RECOVER HEAD=h1 UNIT=ace0 SLOT=1") == "run OPENACE_RECOVER HEAD=h1 UNIT=ace0 SLOT=1"
    assert t("openACE could not confirm ace0:0 stopped") == "openACE could not confirm A1 stopped"


def test_an_empty_name_removes_the_description():
    """Owner, 2026-11-29: the name is an optional description after the letter ("ACE A - left")."""
    store, units, editor, writes = rig()
    units.add("ace0", {"usb_serial": "S0"})
    assert editor.rename_unit("ace0", "left").message == "ACE A named 'left'"
    assert store.unit_names == {"ace0": "left"}
    out = editor.rename_unit("ace0", "  ")
    assert out.ok and out.message == "ACE A: description removed"
    assert "ace0" not in store.unit_names and "ace0" not in writes[-1].get("unit_names", {})
