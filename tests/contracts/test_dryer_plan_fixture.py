"""`openace_dryer.units[unit].plan` (DRY-01): the fixture the WM+ drying screen is built against."""
import json
import os
from pathlib import Path

from openace.model.drying import policy
from tests.model.drying_sim import Dryer, Rig, new_plan, settled_tracker

FIXTURES = Path(__file__).resolve().parents[2] / "docs" / "contracts" / "openace-status-v1"


def _plan_after(minutes, **kw):
    p = new_plan(**kw)
    r = Rig(p, Dryer(), tracker=settled_tracker())
    r.run(minutes)
    return p.status()


def test_plan_fixture():
    drying = _plan_after(90)
    keeping = _plan_after(1, mode="keep_dry")
    doc = {"schema": 1, "session": "268000", "revision": 7, "units": {
        "ace1": {"state": "holding", "target": 45, "temp": 45, "humidity": 15, "remaining_min": 50,
                 "remaining_s": 3000, "min": 15, "max": 65, "max_min": 1440,
                 "policy": policy({"ace1:0": "PLA"}, 15, 65, 1440, False), "plan": drying},
        "ace0": {"state": "heating", "target": 45, "temp": 30, "humidity": 41, "remaining_min": 120,
                 "remaining_s": None, "min": 15, "max": 65, "max_min": 1440,
                 "policy": policy({"ace0:0": "PLA"}, 15, 65, 1440, False), "plan": keeping}}}
    path = FIXTURES / "openace_dryer.plan.json"
    text = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    if os.environ.get("OPENACE_WRITE_FIXTURES"):
        path.write_text(text)
    assert json.loads(path.read_text()) == doc, "regenerate with OPENACE_WRITE_FIXTURES=1"
    assert drying["phase"] == "drying" and drying["humidity_room"] == 50 and drying["room_temp"] == 22
