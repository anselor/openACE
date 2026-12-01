import pytest

from openace.binding.config_model import build_topology, parse_config
from openace.binding.state_store import StateStore


@pytest.fixture
def ui_rig():
    cfg, heads, units = parse_config({"printer_adapter": "zr_ultra"},
                                     {"h0": {"extruder": "extruder", "toolhead_sensor": "filament_switch_sensor filament0"}, "h1": {"extruder": "extruder1", "toolhead_sensor": "filament_switch_sensor filament1"}},
                                     {"ace0": {"generation": "ace2", "usb_serial": "X"}})
    store = StateStore(build_topology(heads, units), cfg.max_virtual_tools)
    warnings = store.load_document({
        "schema": 1, "features": 3, "layout": "head_major",
        "wiring": [["ace0", 0, "h1"], ["ace0", 1, "h1"]],
        "default_map": {"0": {"head": "h0", "unit": None, "slot": None},
                        "1": {"head": "h1", "unit": "ace0", "slot": 0},
                        "2": {"head": "h1", "unit": "ace0", "slot": 1}},
        "identities": {}, "loads": {}, "units": [{"id": "ace0", "name": "ACE 2"}]})
    assert store.default_map.assigned(), warnings
    return {"store": store}
