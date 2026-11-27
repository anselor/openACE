"""Every split stop gets the same one-retry availability policy."""
from openace.interfaces.types import OpResult
from openace.model.topology import Destination
from tests.coordinator.test_measure_path import assist_ready, assist_probe
from tests.coordinator.test_rollback_unload import configured, edge_on_retract
from tests.coordinator.test_rollback_qualification import ready, arm
from tests.coordinator.test_qualify import stage

def _silence_first(unit, fragment):
    real = unit.stop
    calls = []
    def stop(slot, token):
        if fragment in token:
            calls.append(token)
            if len(calls) == 1:
                unit.calls.append(("stop", slot, token))
                return OpResult(True, token)
        return real(slot, token)
    unit.stop = stop
    return calls

def test_adaptive_urgent_stop_retries_once_and_probe_succeeds(rig):
    c, p, u = assist_ready(rig)
    c.config.adaptive_probe_mode = "assist"
    calls = _silence_first(u, "urgent-stop")
    d = Destination("h0", "ace0", 1)
    out = c._adaptive_assist_probe(d, c.current_trial().op, 0, time_s=.1, frozen=c._adaptive_freeze(d), require_park=False)
    assert not out["reason"], out
    assert len(calls) == 2 and calls[1] == calls[0] + ":retry"

def test_measure_urgent_stop_retries_once_and_probe_succeeds(rig):
    c, p, u = assist_ready(rig)
    calls = _silence_first(u, "immediate-stop")
    out = assist_probe(c, probe_time_s=1)
    assert out.ok, out.reason
    assert len(calls) == 2 and calls[1] == calls[0] + ":retry"

def test_unload_edge_stop_retries_once_and_swap_succeeds(rig):
    c, u, p = configured(rig)
    edge_on_retract(rig, p)
    calls = _silence_first(u, "rollback:edge-stop")
    out = c.select_tool(1)
    assert out.ok, out.reason
    assert len(calls) == 2 and calls[1] == calls[0] + ":retry"

def test_qualify_edge_stop_retries_once_and_pull_succeeds(rig):
    ready(rig); arm(rig)
    c, p, u = rig["coord"], rig["printer"], rig["unit"]
    calls = _silence_first(u, "rollback-edge")
    real = p.retract
    def retract(head, mm, op):
        p.set_sensor(head, False)
        return real(head, mm, op)
    p.retract = retract
    out = stage(rig, "rollback_pull", mm=1, confirm=True)
    assert out.ok, out.reason
    assert len(calls) == 2 and calls[1] == calls[0] + ":retry"

def test_qualify_edge_confirmation_survives_verdict_retention(rig):
    ready(rig); arm(rig)
    p = rig["printer"]
    real = p.retract
    def retract(head, mm, op):
        p.set_sensor(head, False)
        rig["clock"].advance(61)
        return real(head, mm, op)
    p.retract = retract
    out = stage(rig, "rollback_pull", mm=1, confirm=True)
    assert out.ok, out.reason
