"""TIP-01: the `printer.openace.tip_shaping` contract as the producer emits it, for screen clients.
Regenerate with OPENACE_WRITE_FIXTURES=1."""
import json
import os
from pathlib import Path

from tests.klipper.test_full_extra import Rig

FIXTURE = (Path(__file__).resolve().parents[2] / "docs" / "contracts" / "openace-status-v1"
           / "openace.tip_shaping.json")


def test_tip_shaping_fixture(tmp_path):
    r = Rig(tmp_path)
    try:
        r.run('OPENACE_TIP_PROFILE_SET NAME=mine MOVES="10@600,|,-40@2000,-80@1500" TEMP=240')
        r.run("OPENACE_TIP_SELECT SLOT=A2 PROFILE=mine")
        r.run("OPENACE_TIP_SELECT HEAD=2 PROFILE=recipe:abs")
        r.obj.coordinator.tip_last = {"head": "h0", "head_label": "Head 1", "profile": "recipe:pla",
                                      "net_mm": 110, "target_c": 250.0, "result": "done", "reason": ""}
        doc = r.obj.get_status(0)["tip_shaping"]
        doc = json.loads(json.dumps(doc))
    finally:
        r.close()
    doc["profiles_revision"] = 2
    text = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    if os.environ.get("OPENACE_WRITE_FIXTURES"):
        FIXTURE.write_text(text)
    assert json.loads(FIXTURE.read_text()) == doc, "regenerate with OPENACE_WRITE_FIXTURES=1"
