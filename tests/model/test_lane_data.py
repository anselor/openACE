from openace.model.topology import Head, Unit, Destination, Topology
from openace.model.maps import DefaultToolMap
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.lane_data import identity_key, project_lane_data

AFC_KEYS = ("lane", "extruder_index", "material", "color", "bed_temp", "nozzle_temp", "spool_id", "weight")


def afc_view(row):
    return {k: row[k] for k in AFC_KEYS}


def build():
    t = Topology({"h0": Head("h0", "extruder"), "h1": Head("h1", "extruder1"),
                  "h2": Head("h2", "extruder2")},
                 {"ace0": Unit("ace0", "ace2", "usb_serial:X")})
    m = DefaultToolMap()
    m.assign(0, Destination("h0", "ace0", 0), t)
    m.assign(1, Destination("h1", "ace0", 3), t)
    m.assign(2, Destination("h2"), t)
    ids = {"ace0:0": FilamentIdentity("PLA", "#FF6600", 220, 60, spool_id=12, weight=850),
           "h2": FilamentIdentity("ABS", "#101010", 250, 100)}
    return t, m, ids


def test_projection_matches_afc_field_formats():
    t, m, ids = build()
    lanes = project_lane_data(m, t, ids)
    row = lanes["openace_tool_0"]
    assert afc_view(row) == {"lane": "0", "extruder_index": 0, "material": "PLA", "color": "#FF6600",
                             "bed_temp": 60, "nozzle_temp": 220, "spool_id": 12, "weight": 850}
    assert isinstance(row["lane"], str) and isinstance(row["extruder_index"], int)


def test_direct_head_and_empty_slot_rows():
    t, m, ids = build()
    lanes = project_lane_data(m, t, ids)
    assert lanes["openace_tool_2"]["extruder_index"] == 2
    assert lanes["openace_tool_2"]["material"] == "ABS"
    # T1 is assigned but its slot has no identity: row kept, material/color empty
    assert afc_view(lanes["openace_tool_1"]) == {"lane": "1", "extruder_index": 1, "material": "", "color": "",
                                                 "bed_temp": 0, "nozzle_temp": 0, "spool_id": None, "weight": None}


def test_unassigned_tools_are_omitted():
    t, m, ids = build()
    lanes = project_lane_data(m, t, ids)
    assert set(lanes) == {"openace_tool_0", "openace_tool_1", "openace_tool_2"}


def test_identity_key():
    assert identity_key(Destination("h0", "ace0", 2)) == "ace0:2"
    assert identity_key(Destination("h2")) == "h2"


def test_grouping_and_state_keys_added_for_orca(build_=build):
    """2026-09-24: the row is AFC's keys plus only what a filament list needs -- where the lane comes
    from (`unit` to group by, `unit_name` to show, `slot`), its display `name`, and `loaded` for a
    VERIFIED load of this source. Head ids, sensors and evidence live in printer.openace."""
    t, m, ids = build_()
    d0 = Destination("h0", "ace0", 0)
    lanes = project_lane_data(m, t, ids, unit_names={"ace0": "Left ACE"},
                              loads={"h0": HeadLoad.loaded(d0, ids["ace0:0"], Evidence.PERSISTED)})
    row = lanes["openace_tool_0"]
    assert (row["lane"], row["unit"], row["unit_name"], row["slot"], row["name"]) == \
        ("0", "ace0", "Left ACE", 0, "")
    assert row["loaded"] is False                                   # remembered, not verified
    for gone in ("map", "head", "extruder", "present", "load_evidence"):
        assert gone not in row
    verified = project_lane_data(m, t, ids, loads={"h0": HeadLoad.loaded(d0, ids["ace0:0"], Evidence.BOTH)})
    assert verified["openace_tool_0"]["loaded"] is True
    direct = lanes["openace_tool_2"]
    assert direct["unit"] is None and direct["unit_name"] is None and direct["slot"] is None
    assert direct["extruder_index"] == 2 and direct["lane"] == "2"
    plain = project_lane_data(m, t, ids)["openace_tool_0"]
    assert afc_view(plain) == afc_view(row) and plain["loaded"] is False and plain["unit_name"] == "ace0"


def test_the_name_is_built_from_its_parts_in_one_order():
    """Operator, 2026-09-24: <maker> <line> <material> <colour>, e.g. "Sunlu Basic PLA Green"."""
    from openace.model.loaded import FilamentIdentity
    assert FilamentIdentity("PLA", vendor="Sunlu", line="Basic", color_name="Green").display_name() \
        == "Sunlu Basic PLA Green"
    assert FilamentIdentity("PETG", vendor="Sunlu", color_name="Black").display_name() == "Sunlu PETG Black"
    assert FilamentIdentity("PLA", name="Pink_PLA").display_name() == "Pink_PLA"     # free-form still works
