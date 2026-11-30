"""RB-25: learned slot distances are logged once, in the words a person uses ("A1: head 1650 mm"),
and persisted with the state document (persist first, then the cache)."""
import ast
import logging

from openace.model.topology import Destination
from tests.klipper.test_full_extra import rig  # noqa: F401


def test_learned_distance_log_lines(rig, caplog):
    r = rig()
    r.setup_map()
    with caplog.at_level(logging.INFO):
        r.run("OPENACE_SELECT TOOL=0")
    d = Destination("h0", "ace0", 0)
    c = r.obj.coordinator
    hub, head = r.obj.store.read_slot_distances(d, c._slot_fingerprint(d))
    assert head is not None and hub is None
    lines = [rec.getMessage() for rec in caplog.records if "head %d mm" % head in rec.getMessage()]
    assert lines == ["openace: A1: head %d mm" % head], lines
    saved = r.printer.lookup_object("save_variables")
    doc = ast.literal_eval(saved.allVariables["openace_state"]) if isinstance(
        saved.allVariables.get("openace_state"), str) else saved.allVariables["openace_state"]
    assert doc["slot_distances"]["h0<-ace0:0"]["head_mm"] == head
    # The status the screen reads carries the slot position (JSON text only).
    slots = r.obj._ui_content()["units"][0]["slots"]
    assert {s["position"] for s in slots} == {"rest"}
