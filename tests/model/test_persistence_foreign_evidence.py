from openace.model.loaded import Evidence
from openace.model.persistence import from_document


def test_unknown_evidence_grade_reads_as_persisted_not_corrupt():
    doc = {"schema": 1, "features": 36, "wiring": [["ace0", 0, "h1"]],
           "default_map": {"1": {"head": "h1", "unit": "ace0", "slot": 0}},
           "loads": {"h1": {"state": "unknown", "destination": {"head": "h1", "unit": "ace0", "slot": 0},
                            "identity": None, "evidence": "arrived_purge_unverified"}}}
    state = from_document(doc)
    assert state.loads["h1"].evidence is Evidence.PERSISTED
    assert state.loads["h1"].state == "unknown"
    assert state.wiring == {("ace0", 0): "h1"}
