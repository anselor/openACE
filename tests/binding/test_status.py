import json
from openace.binding.commands import Editor
from openace.binding.config_model import OpenACEConfig
from openace.binding.ownership import Ownership
from openace.binding.status import build_status
from tests.binding.test_state_store import make_store


def build(store, **kw):
    args = dict(config=OpenACEConfig("zr_ultra"), ownership=Ownership(True, "ok", {0: "_OPENACE_VENDOR_T0"}),
                session_id=3, state_revision=7, job=None, operation=None, last_error=None,
                inventory_publication="current", drivers_loaded=False, persistence="ok",
                heater_routing="routed", heater_routing_reason="", pending_temps={},
                expectations_declared=False)
    args.update(kw)
    return build_status(store, **args)


def test_status_shape_is_json_and_matches_spec():
    s = make_store()
    e = Editor(s, lambda: [], lambda: False)
    e.map_tool(0, "h0", "ace0", 0); e.map_tool(1, "h1", None, None)   # a tool IS the route
    e.set_filament("h0", "ace0", 0, "PLA", "#FF0000", 210, 60, "", None, False, False)
    e.rename_unit("ace0", "Left")
    st = build(s)
    json.dumps(st)
    assert st["api_version"] == 1 and st["session_id"] == 3 and st["config_revision"] == 4
    assert st["capabilities"]["owns_tool_commands"] is True and st["capabilities"]["drivers_loaded"] is False
    # `feed` is still PUBLISHED -- a front end wants to know -- but it is now derived from the wiring
    # rather than declared, so it is a fact about the machine's state rather than about its config.
    assert st["heads"][0] == {"id": "h0", "extruder": "extruder", "extruder_index": 0,
                              "feed": "unit", "toolhead_sensor": "filament_switch_sensor filament0", "hand_loaded": False, "sensor": None, "contents": "unknown",
                              "tip_profile": None}
    assert st["units"][0]["name"] == "Left" and st["units"][0]["slots"] == 4
    assert st["default_tool_map"]["0"] == {"head": "h0", "unit": "ace0", "slot": 0}
    assert st["default_tool_map"]["1"] == {"head": "h1", "unit": None, "slot": None}
    assert st["inventory"]["ace0:0"]["material"] == "PLA"
    assert st["loaded"]["h0"] == {"state": "unknown", "destination": None, "identity": None,
                                  "evidence": "none", "verified": False}
    assert st["inventory_publication"] == "current" and st["layout"] == "head_major"
    assert st["persistence"] == "ok" and st["heater_routing"] == "routed"
    assert st["pending_temps"] == {} and st["expectations_declared"] is False


def test_status_reports_degraded_modes():
    s = make_store()
    st = build(s, persistence="corrupt", heater_routing="unavailable",
               heater_routing_reason=("no rename_existing target for M104 was found; vendor M104/M109 "
                                      "untouched; T<n> on those commands keeps the vendor's physical-head "
                                      "meaning; logical tool aliases are not temperature-routed"),
               ownership=Ownership(False, "declined: T9 held by other", conflicts=["T9 (held by other)"]),
               pending_temps={"h0": 230.0}, expectations_declared=True)
    json.dumps(st)
    assert st["persistence"] == "corrupt"
    assert st["heater_routing"] == "unavailable" and "rename_existing" in st["heater_routing_reason"]
    assert "logical tool aliases are not temperature-routed" in st["heater_routing_reason"]
    assert st["ownership_conflicts"] == ["T9 (held by other)"]
    assert st["pending_temps"] == {"h0": 230.0} and st["expectations_declared"] is True
