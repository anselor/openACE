from openace.model.topology import Head, Unit, Destination, Topology
from openace.model.maps import DefaultToolMap
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.lane_data import identity_key, project_lane_data

AFC_KEYS = ("lane", "extruder_index", "material", "color", "bed_temp", "nozzle_temp", "spool_id", "weight")


def afc_view(row):
    return {k: row[k] for k in AFC_KEYS}


def build():
    t = Topology({"h0": Head("h0", "extruder", "ace"), "h1": Head("h1", "extruder1", "ace"),
                  "h2": Head("h2", "extruder2", "direct")},
                 {"ace0": Unit("ace0", "ace2", "usb_serial:X")})
    t.wire("h0", "ace0", [0]); t.wire("h1", "ace0", [3])
    m = DefaultToolMap(); m.regenerate(t, "head_major")   # T0=h0<-ace0:0, T1=h1<-ace0:3, T2=h2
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
    """2026-09-22 (Orca interop): unit/slot/head/map/extruder/name for grouping; `loaded` only for a
    VERIFIED load of this destination, `load_evidence` for a remembered one; `present` from the ACE."""
    t, m, ids = build_()
    d0 = Destination("h0", "ace0", 0)
    lanes = project_lane_data(m, t, ids, unit_names={"ace0": "Left ACE"},
                              presence={"ace0:0": True, "ace0:3": False},
                              loads={"h0": HeadLoad.loaded(d0, ids["ace0:0"], Evidence.PERSISTED)})
    row = lanes["openace_tool_0"]
    assert (row["map"], row["unit"], row["unit_name"], row["slot"], row["head"], row["extruder"], row["name"]) == \
        ("T0", "ace0", "Left ACE", 0, "h0", "extruder", "")
    assert row["present"] is True and row["loaded"] is False and row["load_evidence"] == "persisted"
    verified = project_lane_data(m, t, ids, loads={"h0": HeadLoad.loaded(d0, ids["ace0:0"], Evidence.BOTH)})
    assert verified["openace_tool_0"]["loaded"] is True and verified["openace_tool_0"]["load_evidence"] == "both"
    direct = lanes["openace_tool_2"]
    assert direct["unit"] is None and direct["unit_name"] is None and direct["slot"] is None
    assert direct["present"] is None and direct["extruder"] == "extruder2" and direct["map"] == "T2"
    assert lanes["openace_tool_1"]["present"] is False and lanes["openace_tool_1"]["unit_name"] == "Left ACE"
    # the three-argument call still yields every AFC key with the old values, plus the new keys as None/derived
    plain = project_lane_data(m, t, ids)["openace_tool_0"]
    assert afc_view(plain) == afc_view(row) and plain["present"] is None and plain["loaded"] is False
    assert plain["unit_name"] == "ace0" and plain["load_evidence"] is None
