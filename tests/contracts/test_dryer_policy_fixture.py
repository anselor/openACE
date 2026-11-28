"""`openace_dryer.units[unit].policy`: the mixed-unit fixture the WM+ dialog is built against."""
import json
import os
from pathlib import Path

from openace.model.drying import policy

FIXTURES = Path(__file__).resolve().parents[2] / "docs" / "contracts" / "wmplus-status-v1"


def test_mixed_unit_fixture():
    """PLA + PETG + a present slot with no material set, idle and then with a print feeding."""
    slots = {"ace0:0": "PLA", "ace0:1": "PETG", "ace0:3": None}
    idle = policy(slots, 15, 65, 1440, feeding=False)
    feeding = policy(slots, 15, 65, 1440, feeding=True)
    doc = {"schema": 1, "session": "268000", "revision": 5, "units": {
        "ace0": {"state": "off", "target": 0, "temp": 29, "remaining_min": 0, "min": 15, "max": 65,
                 "max_min": 1440, "policy": idle},
        "ace1": {"state": "holding", "target": 40, "temp": 40, "remaining_min": 431, "min": 15, "max": 65,
                 "max_min": 1440, "policy": feeding}}}
    path = FIXTURES / "openace_dryer.policy_mixed.json"
    text = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    if os.environ.get("OPENACE_WRITE_FIXTURES"):
        path.write_text(text)
    assert json.loads(path.read_text()) == doc, "regenerate with OPENACE_WRITE_FIXTURES=1"
    assert idle["limit"] == 45 and idle["limited_by"] == "ace0:0" and idle["recommended"] == "PLA"
    assert feeding["feeding_limit"] == 40
    assert all(c["effective"] <= 40 for c in feeding["choices"])
