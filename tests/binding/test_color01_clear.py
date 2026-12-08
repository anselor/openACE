"""COLOR-01 T5-T10: clear filament through the header, the commands, persistence, status, lane_data and
endless spool. Status objects carry `color` as #RRGGBB plus `transparent`; only lane_data carries 8 digits."""
import json
import re

from openace.binding.commands import Editor
from openace.binding.start_parsers import parse_orca_filaments
from openace.binding.ui_status import build_ui, same_filament_source
from openace.model.lane_data import project_lane_data
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad, last_through_status
from openace.model.persistence import RuntimeState, from_document, to_document
from openace.model.topology import Destination
from tests.binding.test_commands import editor
from tests.binding.test_status import build
from tests.binding.test_state_store import make_store

CLEAR = FilamentIdentity("PLA", "#FFFFFF00", 210, 60, "", None, None, "user", "Generic", "", "Clear")
WHITE = FilamentIdentity("PLA", "#FFFFFF", 210, 60, "", None, None, "user", "Generic", "", "White")
HEX6 = re.compile(r"^#[0-9A-F]{6}$")


# ------------------------------------------------------------------ T5 the Orca header


def test_the_header_keeps_orcas_clear_alpha():
    text = "; filament_type = PLA;PLA;PETG\n; filament_colour = #FFFFFF00;#ff0000;#00FF00FF\n"
    assert parse_orca_filaments(text) == [{"material": "PLA", "color": "FFFFFF00"},
                                          {"material": "PLA", "color": "FF0000"},
                                          {"material": "PETG", "color": "00FF00"}]


def test_an_empty_header_colour_is_unknown_not_clear():
    text = "; filament_type = PLA;PLA\n; filament_colour = ;#FFFFFF\n"
    assert parse_orca_filaments(text)[0]["color"] is None


# ------------------------------------------------------------------ T6 the commands (Editor)


def test_set_filament_records_clear_and_says_so():
    s, e, _ = editor()
    r = e.set_filament("h0", "ace0", 0, "PLA", "ffffff00", 210, 60, "", None, override=False, rfid_present=False)
    assert r.ok and s.identities["ace0:0"].color == "#FFFFFF00"
    assert "PLA clear 210C" in r.message and "FFFFFF00" not in r.message


def test_patch_colour_keeps_every_other_field_and_six_digits_make_it_opaque():
    s, e, _ = editor()
    assert e.set_filament("h0", "ace0", 0, "PETG", "123456", 240, 80, "", 7, False, False, vendor="Acme").ok
    r = e.patch_filament("h0", "ace0", 0, color="FFFFFF00")
    ident = s.identities["ace0:0"]
    assert r.ok and "clear" in r.message
    assert (ident.color, ident.material, ident.nozzle_temp, ident.bed_temp, ident.spool_id, ident.vendor) == \
        ("#FFFFFF00", "PETG", 240, 80, 7, "Acme")
    assert e.patch_filament("h0", "ace0", 0, color="FFFFFF").ok
    assert s.identities["ace0:0"].color == "#FFFFFF"


def test_a_bad_colour_names_both_forms():
    _, e, _ = editor()
    r = e.set_filament("h0", "ace0", 0, "PLA", "clear", 210, 60, "", None, False, False)
    assert not r.ok and "RRGGBB, or RRGGBB00 for clear filament" in r.message
    r = e.patch_filament("h0", "ace0", 0, color="FFFFFF0")
    assert not r.ok and "RRGGBB, or RRGGBB00 for clear filament" in r.message


# ------------------------------------------------------------------ T7 persistence


def test_a_clear_identity_and_last_through_survive_a_save():
    record = {"material": "PLA", "color": "FFFFFF00", "additional_colors": [], "appearance": None,
              "nozzle_temp": 210}
    doc = to_document(RuntimeState(identities={"ace0:0": CLEAR}, last_through={"h0": record}))
    back = from_document(json.loads(json.dumps(doc)))
    assert back.identities["ace0:0"].color == "#FFFFFF00"
    assert back.last_through == {"h0": record}


def test_an_old_six_digit_record_loads_unchanged():
    record = {"material": "PLA", "color": "FFFFFF", "additional_colors": [], "appearance": None,
              "nozzle_temp": 210}
    doc = to_document(RuntimeState(identities={"ace0:0": WHITE}, last_through={"h0": record}))
    back = from_document(json.loads(json.dumps(doc)))
    assert back.identities["ace0:0"].color == "#FFFFFF" and back.last_through == {"h0": record}


# ------------------------------------------------------------------ T8 status objects


def walk(node, found):
    """Every mapping in `node` that has a `color` key."""
    if isinstance(node, dict):
        if "color" in node:
            found.append(node)
        for value in node.values():
            walk(value, found)
    elif isinstance(node, list):
        for value in node:
            walk(value, found)
    return found


def check_colours(doc):
    rows = walk(doc, [])
    assert rows
    for row in rows:
        colour = row["color"]
        assert colour in ("", None) or HEX6.match(colour), row
        assert "transparent" in row, row
        if row.get("known") is False:
            assert row["transparent"] is None, row
        elif colour in ("", None):
            assert row["transparent"] is False, row
    return rows


def ui_store():
    """The contract fixtures' store (tests/contracts/conftest.py `ui_rig`): h1 fed by ace0 slots 0 and 1."""
    from openace.binding.config_model import build_topology, parse_config
    from openace.binding.state_store import StateStore
    cfg, heads, units = parse_config({"printer_adapter": "zr_ultra"},
                                     {"h0": {"extruder": "extruder", "toolhead_sensor": "filament_switch_sensor filament0"},
                                      "h1": {"extruder": "extruder1", "toolhead_sensor": "filament_switch_sensor filament1"}},
                                     {"ace0": {"generation": "ace2", "usb_serial": "X"}})
    store = StateStore(build_topology(heads, units), cfg.max_virtual_tools)
    store.load_document({
        "schema": 1, "features": 3, "layout": "head_major",
        "wiring": [["ace0", 0, "h1"], ["ace0", 1, "h1"]],
        "default_map": {"1": {"head": "h1", "unit": "ace0", "slot": 0},
                        "2": {"head": "h1", "unit": "ace0", "slot": 1}},
        "identities": {}, "loads": {}, "units": [{"id": "ace0", "name": "ACE 2"}]})
    return store


def test_openace_ui_splits_clear_into_colour_and_flag():
    store = ui_store()
    store.loaded.commit_load("h1", HeadLoad.loaded(Destination("h1", "ace0", 0), CLEAR, Evidence.BOTH))
    doc = build_ui(session="1", config_revision=1, store=store, operation=None, job_active=False, paused=None,
                   connected={"ace0": True}, presence={"ace0:0": True, "ace0:1": True},
                   sensors={"h0": False, "h1": True}, identities={"ace0:0": CLEAR, "ace0:1": WHITE},
                   dryer_units=["ace0"], alerts=[], editor_revision=1)
    json.dumps(doc)
    check_colours(doc)
    slots = doc["units"][0]["slots"]
    assert (slots[0]["color"], slots[0]["transparent"]) == ("#FFFFFF", True)
    assert (slots[1]["color"], slots[1]["transparent"]) == ("#FFFFFF", False)
    assert slots[2]["transparent"] is False                       # no identity: not clear
    heads = {h["id"]: h for h in doc["heads"]}
    assert heads["h1"]["last_through"]["color"] == "#FFFFFF" and heads["h1"]["last_through"]["transparent"] is True
    assert heads["h0"]["last_through"]["known"] is False and heads["h0"]["last_through"]["transparent"] is None


def test_last_through_with_an_unknown_colour_is_not_clear():
    status = last_through_status({"material": "PLA", "color": None, "additional_colors": [],
                                  "appearance": None, "nozzle_temp": None})
    assert status["known"] is True and status["transparent"] is False


def test_printer_openace_inventory_and_loads_split_clear():
    s = make_store()
    e = Editor(s, lambda: [], lambda: False)
    e.map_tool(0, "h0", "ace0", 0)
    e.set_filament("h0", "ace0", 0, "PLA", "FFFFFF00", 210, 60, "", None, False, False)
    e.set_filament("h0", "ace0", 1, "PLA", "", 210, 60, "", None, False, False)
    s.loaded.set("h0", HeadLoad.loaded(Destination("h0", "ace0", 0), s.identities["ace0:0"], Evidence.BOTH))
    st = build(s)
    json.dumps(st)
    check_colours(st)
    assert (st["inventory"]["ace0:0"]["color"], st["inventory"]["ace0:0"]["transparent"]) == ("#FFFFFF", True)
    assert (st["inventory"]["ace0:1"]["color"], st["inventory"]["ace0:1"]["transparent"]) == ("", False)
    assert st["loaded"]["h0"]["identity"]["transparent"] is True


# ------------------------------------------------------------------ T9 lane_data


def test_lane_data_publishes_orcas_eight_digit_form_for_clear_only():
    from tests.model.test_lane_data import build as lanes_build
    t, m, ids = lanes_build()
    ids = dict(ids, **{"ace0:0": CLEAR})
    lanes = project_lane_data(m, t, ids)
    assert lanes["openace_tool_0"]["color"] == "#FFFFFF00"
    assert lanes["openace_tool_2"]["color"] == "#101010"


# ------------------------------------------------------------------ T10 endless spool


def test_white_and_clear_of_the_same_maker_and_material_are_not_an_endless_pair():
    wiring = {("ace0", 0): "h1", ("ace0", 1): "h1"}
    presence = {"ace0:0": True, "ace0:1": True}
    assert same_filament_source("ace0:1", wiring, {"ace0:0": WHITE, "ace0:1": CLEAR}, presence) is None
    assert same_filament_source("ace0:1", wiring, {"ace0:0": CLEAR, "ace0:1": CLEAR}, presence) == "ace0:0"
