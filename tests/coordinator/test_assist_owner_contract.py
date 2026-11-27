"""Architecture step 2a: assist owns its transport, lease and abort scope."""
import pytest

from openace.interfaces.types import ASSIST_BUFFER, AssistCaps
from openace.model.topology import Destination
from tests.coordinator.test_measure_path import assist_probe, assist_ready


def _buffer(rig, rollback=True):
    rig["unit"].declare(assist=AssistCaps(
        kind=ASSIST_BUFFER, required_while_loading=True, rollback=rollback))
    return rig["coord"], rig["unit"]


def _start_calls(unit, kind="assist_on"):
    return [call for call in unit.calls if call[0] == kind]


def test_select_assist_transport_parent_is_owner_id(rig):
    c, unit = _buffer(rig)
    c.config.print_active = lambda: True
    out = c.select_tool(0)
    assert out.ok, out.reason
    owner = c.buffer_owners["h0"]
    assert _start_calls(unit)[-1][2] == owner.owner_id + ":start"
    assert owner.abort_scope is None


def test_adaptive_probe_assist_transport_parent_is_owner_id(rig):
    c, _printer, unit = assist_ready(rig)
    c.config.adaptive_probe_mode = "assist"
    trial = c.current_trial()
    d = Destination("h0", "ace0", 1)
    out = c._adaptive_assist_probe(d, trial.op, 0, time_s=0.1,
                                   frozen=c._adaptive_freeze(d), require_park=False)
    assert out["sub"].startswith("buffer-") and out["sub"].endswith(":start")
    assert _start_calls(unit)[-1][2] == out["sub"]


def test_measure_probe_assist_transport_parent_is_owner_id(rig):
    c, _printer, unit = assist_ready(rig)
    out = assist_probe(c, probe_time_s=1)
    assert out.ok, out.reason
    sub = c.current_trial().assist_observation["op_id"]
    assert sub.startswith("buffer-") and sub.endswith(":start")
    assert _start_calls(unit)[-1][2] == sub


def test_rollback_hook_assist_transport_parent_is_owner_id(rig):
    c, unit = _buffer(rig)
    old = Destination("h0", "ace0", 0)
    c._unload_in_progress = (old, "unload-workflow")
    c.unload_status = {}
    assert c.rollback_assist_on() == ""
    owner = c.buffer_owners["h0"]
    assert _start_calls(unit, "rollback_assist_on")[-1][2] == owner.owner_id + ":start"


@pytest.mark.parametrize(
    "owner_scope,abort_op,abort_head,stopped",
    [
        ("select-create", "select-create", None, True),
        (None, "other-head-op", "h1", False),
        (None, "same-head-op", "h0", True),
    ],
    ids=["creating-workflow", "unrelated-head", "same-head"],
)
def test_assist_abort_scope(owner_scope, abort_op, abort_head, stopped, rig, monkeypatch):
    c, _unit = _buffer(rig)
    c.buffer_owners.create(
        owner_id="buffer-owned", head="h0", unit="ace0", slot=0, session=1,
        state="enabled", reason="", destination=Destination("h0", "ace0", 0),
        abort_scope=owner_scope)
    seen = []
    monkeypatch.setattr(c, "_stop_buffer", lambda head: seen.append(head) or True)
    c.abort(abort_op, "test abort", abort_head)
    assert seen == (["h0"] if stopped else [])
