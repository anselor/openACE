"""`openace_dryer.units[unit].policy`: the mixed-unit fixture the WM+ dialog is built against."""
import json
import os
from pathlib import Path

from openace.model.drying import policy

FIXTURES = Path(__file__).resolve().parents[2] / "docs" / "contracts" / "openace-status-v1"


def test_mixed_unit_fixture():
    """PLA + PETG + a present slot with no material set, idle and then with a print feeding."""
    slots = {"ace0:0": "PLA", "ace0:1": "PETG", "ace0:3": None}
    idle = policy(slots, 15, 65, 1440, feeding=False)
    feeding = policy(slots, 15, 65, 1440, feeding=True)
    doc = {"schema": 1, "session": "268000", "revision": 5, "units": {
        "ace0": {"state": "off", "target": 0, "temp": 29, "humidity": 38, "remaining_min": 0, "min": 15, "max": 65,
                 "max_min": 1440, "policy": idle},
        "ace1": {"state": "holding", "target": 40, "temp": 40, "humidity": None, "remaining_min": 431, "min": 15, "max": 65,
                 "max_min": 1440, "policy": feeding}}}
    path = FIXTURES / "openace_dryer.policy_mixed.json"
    text = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    if os.environ.get("OPENACE_WRITE_FIXTURES"):
        path.write_text(text)
    assert json.loads(path.read_text()) == doc, "regenerate with OPENACE_WRITE_FIXTURES=1"
    assert idle["limit"] == 45 and idle["limited_by"] == "ace0:0" and idle["recommended"] == "PLA"
    assert feeding["feeding_limit"] == 40
    assert all(c["effective"] <= 40 for c in feeding["choices"])


def test_the_published_dryer_row_carries_humidity_or_null():
    """Owner, 2026-11-28: "Humidity is not showing up and that is definitely something we need for
    R0." The unit driver already read it; the published object dropped it."""
    import types
    from tests.klipper.loader import load_extra
    cls = load_extra().OpenACE
    row = {"supported": True, "state": "stop", "target_c": 0, "temperature_c": 30.4, "humidity_percent": 37.6,
           "remaining_minutes": 0, "limits": {"minimum_c": 15, "maximum_c": 65, "maximum_minutes": 1440}}
    driver = types.SimpleNamespace(dryer_status=lambda: dict(row))
    host = types.SimpleNamespace(units={"ace0": None}, session_id=1, _DRYER_STATES=cls._DRYER_STATES,
                                 _dryer_driver=lambda unit: driver, _dryer_policy=lambda unit, limits=None: None,
                                 _drying_plans={})
    out = cls._dryer_content(host)
    assert out["units"]["ace0"]["humidity"] == 38 and out["units"]["ace0"]["temp"] == 30
    json.dumps(out)
    row["humidity_percent"] = None
    assert cls._dryer_content(host)["units"]["ace0"]["humidity"] is None
