import json
from pathlib import Path

import pytest

from openace.coordinator.measure import MeasureTrial
from openace.coordinator.qualify import Trial
from openace.interfaces.faults import OpenACEFault, UNIT_COMMUNICATION, RETRY_AFTER_FIX
from openace.model.loaded import Evidence, FilamentIdentity, HeadLoad
from openace.model.topology import Destination
from tests.klipper.test_full_extra import Rig


FIXTURES = Path(__file__).with_name("fixtures") / "status"


def _shape(value):
    if isinstance(value, dict):
        return {str(k): _shape(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, list):
        return [_shape(v) for v in value]
    if value is None:
        return None
    return "<%s>" % type(value).__name__


def _contract(status):
    """Public keys and JSON types, plus exact state/provenance values that drive clients."""
    return {
        "shape": _shape(status),
        "facts": {
            "persistence": status["persistence"],
            "operation": status["operation"],
            "job": status["job"],
            "loaded": status["loaded"],
            "assist": status["assist"],
            "adaptive_swap": status["adaptive_swap"],
            "qualification": status["qualification"],
            "stop_pending": status["devices"]["stop_pending"],
            "paused": status["devices"]["paused"],
        },
    }


def _idle(r):
    pass


def _loaded_and_assisting(r):
    r.setup_map()
    d = Destination("h0", "ace0", 0)
    ident = FilamentIdentity("PLA", "#ffaa00", 210, 60)
    r.obj.store.loaded.set("h0", HeadLoad.loaded(d, ident, Evidence.BOTH))
    r.obj.coordinator.buffer_owners["h0"] = {
        "id": "buffer-1", "parent": "print", "head": "h0", "unit": "ace0", "slot": 0,
        "session": r.obj.coordinator.units["ace0"].snapshot().session, "state": "enabled",
        "reason": "", "destination": d, "qualification": False, "mode": "buffer",
        "direction": "feed", "regulation": "device buffer",
    }


def _held_for_recovery(r):
    c, op = r.obj.coordinator, "select-held"
    c.operation_manager.ensure(op, "h0"); c.operation_manager.track_slot(op, "ace0", 0)
    c.operation_manager.reservations.acquire(["head:h0", "unit:ace0", "printer:motion"], op)
    c.operation_manager.add_unresolved(op, "ace0"); c.operation_manager.hold(op, ("ace0",)); c._mark_stop_pending("ace0", op)
    c.last_error = "stop unconfirmed"
    r.obj.operation = "select h0"


def _job_fault(r):
    r.obj.job_active = True
    r.obj.job = {"source": "override", "file": "cube.gcode", "config_revision": 4,
                 "pairs": [[0, 0]], "active": True, "state": "paused", "restored_from": "none"}
    fault = OpenACEFault(UNIT_COMMUNICATION, "unit disconnected", RETRY_AFTER_FIX,
                         unit="ace0")
    r.obj._pending_fault = {"fault": fault, "generation": r.obj._job_generation,
                            "session": r.obj.session_id}


def _qualification_trial(r):
    c, d = r.obj.coordinator, Destination("h0", "ace0", 0)
    c._trial = Trial(7, "qualify#7", d, c.units["ace0"].snapshot().session,
                     "device", "PLA", 210, 10, 5, 1200, state="stopped",
                     note="stopped for operator")


def _measurement_trial(r):
    c, d = r.obj.coordinator, Destination("h0", "ace0", 0)
    c._trial = MeasureTrial(8, "measure#8", d, c.units["ace0"].snapshot().session,
                            "device", "PLA", 210, 10, 5, 1200, state="measure_probed",
                            sources=[d, Destination("h0", "ace0", 1)], coordinate=100,
                            candidate=120, probe_credit_initial=97, probe_credit_remaining=97)


def _disconnected_unit(r):
    runtime = r.obj.units["ace0"]
    runtime.driver._connected = False
    runtime.driver._fault = "connection lost"


def _adaptive_observation(r):
    r.obj.coordinator.adaptive_status = {
        "state": "failed", "source": "ace0:0", "learned": None,
        "reason": "contact before inlet", "attempts": [
            {"source": "ace0:0", "kind": "probe", "travel_mm": 48.0, "contact": True}
        ],
    }


CASES = {
    "ready_idle": _idle,
    "loaded_and_assisting": _loaded_and_assisting,
    "held_for_recovery": _held_for_recovery,
    "job_fault": _job_fault,
    "qualification_trial": _qualification_trial,
    "measurement_trial": _measurement_trial,
    "disconnected_unit": _disconnected_unit,
    "adaptive_observation": _adaptive_observation,
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_public_status_contract_snapshots(name, tmp_path, caplog):
    r = Rig(tmp_path)
    try:
        CASES[name](r)
        caplog.clear()
        status = r.obj.get_status(0.0)
        json.dumps(status)
        assert not [x for x in caplog.records if "dropped status path" in x.getMessage()]
        expected = json.loads((FIXTURES / (name + ".json")).read_text())
        assert _contract(status) == expected
    finally:
        r.close()
